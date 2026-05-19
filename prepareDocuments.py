import json
import logging
import mimetypes
import os
import re
import shutil
import time
from collections.abc import Sized
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import extract_msg
import requests
from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential

from authorizeZoho import auth as get_zoho_token

logger = logging.getLogger(__name__)


# =========================
# Config
# =========================

WORKDRIVE_BASE_URL = "https://www.zohoapis.eu/workdrive/api/v1"
CRM_BASE_URL = "https://www.zohoapis.eu/crm/v8"

OUTPUT_DIR = Path("workdrive_markdown2")

DEFAULT_DOCINTEL_ENDPOINT = "https://di-furnley-stg.cognitiveservices.azure.com/"

CRM_CLIENT_MODULE = "Contacts"
CRM_PLANS_MODULE = "Plans"
CRM_PLANS_X_CLIENTS_MODULE = "Plans_X_Clients"

CRM_PLAN_LOOKUP_FIELD = "Plans"
CRM_CLIENT_LOOKUP_FIELD = "Client_Owners"

CLIENT_INFO_MD_FILENAME = "client_info.md"
CLIENT_PLAN_MD_FILENAME = "client_plan.md"
CLIENT_INFO_JSON_FILENAME = "client_info.json"
CLIENT_PLAN_JSON_FILENAME = "client_plan.json"
TEMPLATE_HTML_FILENAME = "template.html"

DOCINTEL_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".pptx",
    ".xlsx",
    ".html",
    ".htm",
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".tiff",
    ".tif",
    ".webp",
}

TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".csv",
    ".xml",
    ".json",
}

EMAIL_EXTENSIONS = {
    ".msg",
}

SUPPORTED_EXTENSIONS = DOCINTEL_EXTENSIONS | TEXT_EXTENSIONS | EMAIL_EXTENSIONS


@dataclass(frozen=True)
class ConversionResult:
    converted: bool
    page_count: int


# =========================
# Logging helpers
# =========================

def log_error(message: str, error: Exception, phase: str) -> None:
    logger.error(
        message,
        extra={
            "errorType": type(error).__name__,
            "phase": phase,
        },
    )


# =========================
# Env helpers
# =========================

def get_env_any(
    *names: str,
    required: bool = True,
    default: str | None = None,
) -> str:
    for name in names:
        value = os.getenv(name)
        if value:
            return value

    if default is not None:
        return default

    if required:
        raise RuntimeError(
            f"Missing required environment variable. Tried: {', '.join(names)}"
        )

    return ""


# =========================
# Azure Document Intelligence
# =========================

def get_docintel_client() -> DocumentIntelligenceClient:
    endpoint = get_env_any(
        "AZURE_DOCINTEL_ENDPOINT",
        "DOCINTEL_ENDPOINT",
        required=False,
        default=DEFAULT_DOCINTEL_ENDPOINT,
    )

    key = get_env_any(
        "AZURE_DOCINTEL_API_KEY",
        "DOCUMENTINTELLIGENCE_API_KEY",
        "DOCINTEL_API_KEY",
        "DOCINTEL-API-KEY",
    )

    return DocumentIntelligenceClient(
        endpoint=endpoint,
        credential=AzureKeyCredential(key),
    )


def docintel_page_count(result: Any) -> int:
    pages = getattr(result, "pages", None)

    if isinstance(pages, Sized):
        return len(pages)

    if isinstance(result, dict):
        dict_pages = result.get("pages")
        if isinstance(dict_pages, Sized):
            return len(dict_pages)

    return 0


def docintel_content(result: Any) -> str:
    raw_content = getattr(result, "content", None)

    if raw_content is None and isinstance(result, dict):
        raw_content = result.get("content")

    if raw_content is None:
        return ""

    return str(raw_content)


def convert_file_to_markdown_with_docintel(
    client: DocumentIntelligenceClient,
    input_path: Path,
    output_path: Path,
) -> ConversionResult:
    """
    Converts a supported file to Markdown using Azure Document Intelligence prebuilt-layout.
    """
    content_type = mimetypes.guess_type(str(input_path))[0] or "application/octet-stream"

    with input_path.open("rb") as file:
        poller = client.begin_analyze_document(
            model_id="prebuilt-layout",
            body=file,
            output_content_format="markdown",
            content_type=content_type,
        )

        result = poller.result()

    markdown_content = docintel_content(result)
    page_count = docintel_page_count(result)

    if not markdown_content.strip():
        return ConversionResult(converted=False, page_count=page_count)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(markdown_content, encoding="utf-8")

    return ConversionResult(
        converted=True,
        page_count=page_count,
    )


# =========================
# Text conversion
# =========================

def code_fence_language(ext: str) -> str:
    return {
        ".csv": "csv",
        ".xml": "xml",
        ".json": "json",
        ".txt": "",
        ".md": "",
    }.get(ext.lower(), "")


def convert_text_file_to_markdown(
    input_path: Path,
    output_path: Path,
) -> ConversionResult:
    content = input_path.read_text(encoding="utf-8", errors="replace")

    if not content.strip():
        return ConversionResult(converted=False, page_count=0)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    if input_path.suffix.lower() == ".md":
        output_path.write_text(content, encoding="utf-8")
        return ConversionResult(converted=True, page_count=1)

    lang = code_fence_language(input_path.suffix)

    markdown = (
        f"# File: {input_path.name}\n\n"
        f"```{lang}\n"
        f"{content.rstrip()}\n"
        f"```\n"
    )

    output_path.write_text(markdown, encoding="utf-8")

    return ConversionResult(converted=True, page_count=1)


# =========================
# MSG conversion
# =========================

def safe_name(name: str) -> str:
    name = name or "unknown"
    return re.sub(r'[<>:"/\\|?*]', "_", name)


def normalise_msg_value(value: Any) -> str:
    if value is None:
        return ""

    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")

    return str(value)


def get_msg_body(msg: extract_msg.Message) -> str:
    body = normalise_msg_value(getattr(msg, "body", None)).strip()

    if body:
        return body

    html_body = normalise_msg_value(getattr(msg, "htmlBody", None)).strip()

    if html_body:
        return html_body

    return ""


def convert_msg_to_markdown(
    msg_path: Path,
    md_path: Path,
) -> ConversionResult:
    """
    Converts Outlook .msg email to Markdown.
    Attachments are intentionally ignored.
    """
    msg = extract_msg.Message(str(msg_path))

    try:
        subject = normalise_msg_value(getattr(msg, "subject", "")).strip()
        sender = normalise_msg_value(getattr(msg, "sender", "")).strip()
        to = normalise_msg_value(getattr(msg, "to", "")).strip()
        cc = normalise_msg_value(getattr(msg, "cc", "")).strip()
        date = normalise_msg_value(getattr(msg, "date", "")).strip()
        body = get_msg_body(msg)

        attachment_count = len(list(getattr(msg, "attachments", []) or []))

        parts = [
            f"# Email: {subject or msg_path.stem}",
            "",
            f"**From:** {sender}",
            f"**To:** {to}",
            f"**Cc:** {cc}",
            f"**Date:** {date}",
            "",
            "## Body",
            "",
            body if body else "_No email body found._",
            "",
        ]

        if attachment_count:
            parts.extend(
                [
                    "",
                    "## Attachments",
                    "",
                    f"{attachment_count} attachment(s) present but intentionally ignored.",
                    "",
                ]
            )

        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text("\n".join(parts), encoding="utf-8")

        return ConversionResult(converted=True, page_count=1)

    finally:
        try:
            msg.close()
        except Exception as error:
            logger.critical(
                "MSG cleanup failed",
                extra={
                    "errorType": type(error).__name__,
                    "phase": "cleanup",
                },
            )


def convert_any_file_to_markdown(
    input_path: Path,
    output_md_path: Path,
    docintel_client: DocumentIntelligenceClient,
) -> ConversionResult:
    ext = input_path.suffix.lower()

    if ext == ".msg":
        return convert_msg_to_markdown(
            msg_path=input_path,
            md_path=output_md_path,
        )

    if ext in TEXT_EXTENSIONS:
        return convert_text_file_to_markdown(
            input_path=input_path,
            output_path=output_md_path,
        )

    if ext in DOCINTEL_EXTENSIONS:
        return convert_file_to_markdown_with_docintel(
            client=docintel_client,
            input_path=input_path,
            output_path=output_md_path,
        )

    raise ValueError(f"Unsupported file extension: {ext or '[none]'}")


# =========================
# Local template file
# =========================

def local_function_dir() -> Path:
    """
    Returns the directory where this Python file lives.

    template.html is expected to live in this same directory.
    """
    return Path(__file__).resolve().parent


def copy_template_html_to_output(output_dir: Path) -> Path:
    """
    Copies the raw local template.html into the prepared output directory.

    The file is intentionally not converted to Markdown and is not downloaded
    from WorkDrive. It is copied unchanged so the downstream vector-store upload
    can include the raw HTML file together with the generated Markdown files.
    """
    source_path = local_function_dir() / TEMPLATE_HTML_FILENAME
    destination_path = output_dir / TEMPLATE_HTML_FILENAME

    if not source_path.exists():
        raise FileNotFoundError(
            f"Required local template file not found: {source_path}"
        )

    if not source_path.is_file():
        raise RuntimeError(
            f"Required local template path is not a file: {source_path}"
        )

    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        if source_path.resolve() == destination_path.resolve():
            logger.info(
                "Local template.html already in output directory",
                extra={
                    "templatePath": str(destination_path),
                },
            )
            return destination_path
    except FileNotFoundError:
        pass

    shutil.copyfile(source_path, destination_path)

    logger.info(
        "Copied raw template.html for vector-store upload",
        extra={
            "sourcePath": str(source_path),
            "destinationPath": str(destination_path),
        },
    )

    return destination_path


# =========================
# Zoho auth
# =========================

def get_token() -> str:
    """
    Always gets a fresh Zoho token from authorizeZoho.auth().
    Does not read, check, or save ZOHO_OAUTH_TOKEN.
    """
    return get_zoho_token()


def zoho_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Zoho-oauthtoken {token}",
    }


# =========================
# Zoho WorkDrive
# =========================

def safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def item_attributes(item: dict[str, Any]) -> dict[str, Any]:
    attrs = item.get("attributes")
    if isinstance(attrs, dict):
        return attrs

    return {}


def workdrive_file_size(attributes: dict[str, Any]) -> int:
    for key in ("size", "file_size", "content_length"):
        parsed = safe_int(attributes.get(key))
        if parsed:
            return parsed

    storage_info = attributes.get("storage_info")

    if isinstance(storage_info, dict):
        for key in ("size", "file_size", "content_length"):
            parsed = safe_int(storage_info.get(key))
            if parsed:
                return parsed

    return 0


def list_folder(token: str, folder_id: str) -> list[dict[str, Any]]:
    url = f"{WORKDRIVE_BASE_URL}/files/{folder_id}/files"

    items: list[dict[str, Any]] = []
    offset = 0
    page_size = 50

    while True:
        resp = requests.get(
            url,
            headers=zoho_headers(token),
            timeout=30,
            params={
                "page[offset]": offset,
                "page[limit]": page_size,
            },
        )

        if resp.status_code != 200:
            logger.error(
                "Could not list WorkDrive folder",
                extra={
                    "errorType": "HTTPError",
                    "phase": "list_folder",
                    "statusCode": resp.status_code,
                },
            )
            return []

        data = resp.json()
        page = data.get("data", []) if isinstance(data, dict) else []

        if isinstance(page, list):
            items.extend(page)

        if not isinstance(page, list) or len(page) < page_size:
            break

        offset += page_size

    return items


def extract_download_url(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""

    data = payload.get("data")
    if not isinstance(data, dict):
        return ""

    attributes = data.get("attributes")
    if not isinstance(attributes, dict):
        return ""

    download_url = attributes.get("download_url")
    if not download_url:
        return ""

    return str(download_url)


def download_file(token: str, file_id: str, dest_path: Path) -> bool:
    meta = requests.get(
        f"{WORKDRIVE_BASE_URL}/files/{file_id}",
        headers=zoho_headers(token),
        timeout=30,
    )

    if meta.status_code != 200:
        logger.error(
            "Could not get file metadata",
            extra={
                "errorType": "HTTPError",
                "phase": "file_metadata",
                "statusCode": meta.status_code,
            },
        )
        return False

    download_url = extract_download_url(meta.json())

    if not download_url:
        logger.error(
            "Download URL missing",
            extra={
                "errorType": "MissingDownloadUrl",
                "phase": "file_metadata",
            },
        )
        return False

    resp = requests.get(
        download_url,
        headers=zoho_headers(token),
        stream=True,
        timeout=120,
    )

    if resp.status_code != 200:
        logger.error(
            "File download failed",
            extra={
                "errorType": "HTTPError",
                "phase": "file_download",
                "statusCode": resp.status_code,
            },
        )
        return False

    dest_path.parent.mkdir(parents=True, exist_ok=True)

    with dest_path.open("wb") as file:
        for chunk in resp.iter_content(chunk_size=8192):
            if chunk:
                file.write(chunk)

    return True


def supported_top_level_files(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []

    for item in items:
        attrs = item_attributes(item)
        item_type = str(attrs.get("type") or "")
        name = safe_name(str(attrs.get("name") or "unknown"))
        ext = Path(name).suffix.lower()

        if item_type == "folder":
            logger.warning(
                "Subfolder found in WorkDrive folder; subfolders are not recursed into",
                extra={"subfolderName": name, "phase": "list_folder"},
            )
            continue

        if ext not in SUPPORTED_EXTENSIONS:
            continue

        files.append(item)

    return files


def process_folder(
    token: str,
    folder_id: str,
    local_dir: Path,
    docintel_client: DocumentIntelligenceClient,
    source_label: str = "primary_client",
    filename_prefix: str = "",
) -> bool:
    items = list_folder(token, folder_id)
    supported_files = supported_top_level_files(items)

    total_bytes = sum(
        workdrive_file_size(item_attributes(item))
        for item in supported_files
    )

    logger.info(
        "WorkDrive folder files discovered",
        extra={
            "sourceLabel": source_label,
            "folderId": folder_id,
            "fileCount": len(supported_files),
            "totalBytes": total_bytes,
        },
    )

    temp_files_deleted = True

    for item in supported_files:
        attrs = item_attributes(item)
        original_name = safe_name(str(attrs.get("name") or "unknown"))
        local_name = safe_name(f"{filename_prefix}{original_name}")
        item_id = str(item.get("id") or "")

        raw_path = local_dir / local_name
        md_path = local_dir / f"{Path(local_name).stem}.md"

        if not download_file(token, item_id, raw_path):
            continue

        file_bytes = raw_path.stat().st_size if raw_path.exists() else 0
        start = time.perf_counter()

        try:
            result = convert_any_file_to_markdown(
                input_path=raw_path,
                output_md_path=md_path,
                docintel_client=docintel_client,
            )

            duration_ms = int((time.perf_counter() - start) * 1000)

            if result.converted:
                logger.info(
                    "File converted",
                    extra={
                        "sourceLabel": source_label,
                        "folderId": folder_id,
                        "fileName": original_name,
                        "localFileName": local_name,
                        "fileBytes": file_bytes,
                        "pageCount": result.page_count,
                        "durationMs": duration_ms,
                    },
                )
            else:
                logger.warning(
                    "File conversion produced empty output",
                    extra={
                        "errorType": "EmptyConversionOutput",
                        "phase": "document_conversion",
                        "sourceLabel": source_label,
                        "folderId": folder_id,
                        "fileName": original_name,
                    },
                )

        except Exception as error:
            log_error(
                "File conversion failed",
                error=error,
                phase="document_conversion",
            )

        finally:
            try:
                raw_path.unlink(missing_ok=True)
            except Exception as error:
                temp_files_deleted = False
                logger.critical(
                    "Temporary file cleanup failed",
                    extra={
                        "errorType": type(error).__name__,
                        "phase": "cleanup",
                    },
                )

    return temp_files_deleted


# =========================
# Zoho CRM client / plan Markdown
# =========================

def validate_zoho_record_id(record_id: str) -> str:
    record_id = str(record_id or "").strip()

    if not re.fullmatch(r"\d+", record_id):
        raise ValueError(f"Invalid Zoho CRM record ID: {record_id!r}")

    return record_id


def crm_request_json(
    token: str,
    method: str,
    url: str,
    phase: str,
    **kwargs: Any,
) -> dict[str, Any]:
    logger.info(url)

    resp = requests.request(
        method=method,
        url=url,
        headers=zoho_headers(token),
        timeout=30,
        **kwargs,
    )

    if resp.status_code == 204:
        if phase == "crm_coql":
            logger.info(
                "Zoho CRM COQL returned 204 No Content; treating as no records",
                extra={
                    "phase": phase,
                    "statusCode": resp.status_code,
                },
            )
            return {
                "data": [],
                "info": {
                    "more_records": False,
                    "no_content": True,
                },
            }

        raise RuntimeError(
            f"Zoho CRM returned 204 No Content during {phase}"
        )

    if resp.status_code < 200 or resp.status_code >= 300:
        logger.error(
            "Zoho CRM request failed with status code "
            + str(resp.status_code)
            + " and resp was "
            + resp.text,
            extra={
                "errorType": "HTTPError",
                "phase": phase,
                "statusCode": resp.status_code,
            },
        )
        raise RuntimeError(
            f"Zoho CRM request failed during {phase}: "
            f"{resp.status_code} {resp.text[:1000]}"
        )

    if not resp.text.strip():
        if phase == "crm_coql":
            logger.info(
                "Zoho CRM COQL returned empty response; treating as no records",
                extra={
                    "phase": phase,
                    "statusCode": resp.status_code,
                },
            )
            return {
                "data": [],
                "info": {
                    "more_records": False,
                    "empty_response": True,
                },
            }

        raise RuntimeError(
            f"Zoho CRM returned empty response during {phase}: "
            f"HTTP {resp.status_code}"
        )

    try:
        payload = resp.json()
    except ValueError as error:
        log_error(
            "Zoho CRM response was not valid JSON, response:" + resp.text,
            error=error,
            phase=phase,
        )
        raise

    if not isinstance(payload, dict):
        raise RuntimeError(f"Unexpected Zoho CRM JSON response during {phase}")

    return payload


def crm_get_record(
    token: str,
    module_api_name: str,
    record_id: str,
) -> dict[str, Any]:
    record_id = validate_zoho_record_id(record_id)
    return crm_request_json(
        token=token,
        method="GET",
        url=f"{CRM_BASE_URL}/{module_api_name}/{record_id}",
        phase=f"crm_get_{module_api_name}",
    )


def crm_coql_query(
    token: str,
    select_query: str,
) -> dict[str, Any]:
    return crm_request_json(
        token=token,
        method="POST",
        url=f"{CRM_BASE_URL}/coql",
        phase="crm_coql",
        json={
            "select_query": select_query,
        },
    )


def crm_payload_records(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data")

    if isinstance(data, list):
        return [
            item
            for item in data
            if isinstance(item, dict)
        ]

    return []


def list_plans_x_clients_for_client(
    token: str,
    client_id: str,
) -> list[dict[str, Any]]:
    client_id = validate_zoho_record_id(client_id)

    records: list[dict[str, Any]] = []
    offset = 0
    limit = 200

    while True:
        query = (
            f"select id, {CRM_PLAN_LOOKUP_FIELD}, {CRM_CLIENT_LOOKUP_FIELD} "
            f"from {CRM_PLANS_X_CLIENTS_MODULE} "
            f"where {CRM_CLIENT_LOOKUP_FIELD} = '{client_id}' "
            f"limit {offset}, {limit}"
        )

        payload = crm_coql_query(
            token=token,
            select_query=query,
        )

        records.extend(crm_payload_records(payload))

        info = payload.get("info")
        more_records = (
            isinstance(info, dict)
            and bool(info.get("more_records"))
        )

        if not more_records:
            break

        offset += limit

    return records


def lookup_record_id(record: dict[str, Any], field_name: str) -> str:
    value = record.get(field_name)

    if isinstance(value, dict):
        lookup_id = value.get("id")
        if lookup_id:
            return str(lookup_id)

    return ""


def extract_plan_ids_from_links(
    plans_x_clients_records: list[dict[str, Any]],
) -> list[str]:
    plan_ids: list[str] = []
    seen: set[str] = set()

    for record in plans_x_clients_records:
        plan_id = lookup_record_id(record, CRM_PLAN_LOOKUP_FIELD)

        if plan_id and plan_id not in seen:
            seen.add(plan_id)
            plan_ids.append(plan_id)

    return plan_ids


def write_json_markdown(
    title: str,
    payload: dict[str, Any],
    output_path: Path,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    markdown = (
        f"# {title}\n\n"
        f"```json\n"
        f"{json.dumps(payload, indent=2, ensure_ascii=False)}\n"
        f"```\n"
    )

    output_path.write_text(markdown, encoding="utf-8")


def write_json_file(
    payload: dict[str, Any],
    output_path: Path,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def prepare_client_crm_markdown(
    token: str,
    client_id: str,
    output_dir: Path,
    filename_prefix: str = "",
) -> None:
    client_id = validate_zoho_record_id(client_id)

    client_payload = crm_get_record(
        token=token,
        module_api_name=CRM_CLIENT_MODULE,
        record_id=client_id,
    )

    write_json_markdown(
        title="Zoho CRM Client",
        payload=client_payload,
        output_path=output_dir / f"{filename_prefix}{CLIENT_INFO_MD_FILENAME}",
    )
    write_json_file(
        payload=client_payload,
        output_path=output_dir / f"{filename_prefix}{CLIENT_INFO_JSON_FILENAME}",
    )

    plans_x_clients_records = list_plans_x_clients_for_client(
        token=token,
        client_id=client_id,
    )

    if not plans_x_clients_records:
        plan_md_path = output_dir / f"{filename_prefix}{CLIENT_PLAN_MD_FILENAME}"

        try:
            plan_md_path.unlink(missing_ok=True)
        except Exception as error:
            logger.warning(
                "Could not delete stale client plan markdown file",
                extra={
                    "errorType": type(error).__name__,
                    "phase": "crm_client_plan_skip",
                    "path": str(plan_md_path),
                },
            )

        logger.info(
            "No Plans_X_Clients records found; skipping client_plan.md creation",
            extra={
                "clientId": client_id,
            },
        )

        return

    plan_ids = extract_plan_ids_from_links(plans_x_clients_records)

    if not plan_ids:
        plan_md_path = output_dir / f"{filename_prefix}{CLIENT_PLAN_MD_FILENAME}"

        try:
            plan_md_path.unlink(missing_ok=True)
        except Exception as error:
            logger.warning(
                "Could not delete stale client plan markdown file",
                extra={
                    "errorType": type(error).__name__,
                    "phase": "crm_client_plan_skip",
                    "path": str(plan_md_path),
                },
            )

        logger.info(
            "Plans_X_Clients records found but no plan IDs were linked; skipping client_plan.md creation",
            extra={
                "clientId": client_id,
            },
        )

        return

    plan_payloads: list[dict[str, Any]] = []

    for plan_id in plan_ids:
        plan_payloads.append(
            {
                "plan_id": plan_id,
                "response": crm_get_record(
                    token=token,
                    module_api_name=CRM_PLANS_MODULE,
                    record_id=plan_id,
                ),
            }
        )

    combined_plan_payload = {
        "client_id": client_id,
        "plans_x_clients": {
            "module": CRM_PLANS_X_CLIENTS_MODULE,
            "lookup_field_to_client": CRM_CLIENT_LOOKUP_FIELD,
            "lookup_field_to_plan": CRM_PLAN_LOOKUP_FIELD,
            "records": plans_x_clients_records,
        },
        "plan_ids": plan_ids,
        "plans": plan_payloads,
    }

    write_json_markdown(
        title="Zoho CRM Client Plan",
        payload=combined_plan_payload,
        output_path=output_dir / f"{filename_prefix}{CLIENT_PLAN_MD_FILENAME}",
    )
    write_json_file(
        payload=combined_plan_payload,
        output_path=output_dir / f"{filename_prefix}{CLIENT_PLAN_JSON_FILENAME}",
    )


# =========================
# External entry point
# =========================

def prepare_documents(
    folder_id: str,
    client_id: str | None = None,
    markdown_dir: str | Path = OUTPUT_DIR,
    second_client_folder_id: str | None = None,
    second_client_id: str | None = None,
) -> Path:
    """
    Downloads top-level files from the given Zoho WorkDrive folder,
    optionally also downloads top-level files from a second client's WorkDrive
    folder, converts them to Markdown, writes Zoho CRM client metadata Markdown
    when client_id is provided, copies the local raw template.html into the
    output directory, and returns the output directory path.

    Second client files are written into the same output directory with a
    second_client_ filename prefix to avoid overwriting primary client files.
    When second_client_id is provided, CRM metadata for the second client is
    also fetched and written with the same prefix.
    """
    temp_files_deleted = False

    try:
        output_dir = Path(markdown_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        logger.info("Authenticating with Zoho")
        token = get_token()

        if client_id:
            logger.info(
                "Preparing Zoho CRM client metadata markdown",
                extra={
                    "clientId": client_id,
                },
            )

            prepare_client_crm_markdown(
                token=token,
                client_id=client_id,
                output_dir=output_dir,
            )
        else:
            logger.info("No client_id provided; skipping Zoho CRM client metadata")

        if second_client_id:
            logger.info(
                "Preparing Zoho CRM metadata for second client",
                extra={"secondClientId": second_client_id},
            )
            prepare_client_crm_markdown(
                token=token,
                client_id=second_client_id,
                output_dir=output_dir,
                filename_prefix="second_client_",
            )
        else:
            logger.info("No second_client_id provided; skipping second client CRM metadata")

        logger.info("Creating Azure Document Intelligence client")
        docintel_client = get_docintel_client()

        primary_temp_files_deleted = process_folder(
            token=token,
            folder_id=folder_id,
            local_dir=output_dir,
            docintel_client=docintel_client,
            source_label="primary_client",
        )

        second_client_temp_files_deleted = True

        if second_client_folder_id:
            logger.info(
                "Second client folder ID provided; processing second client files",
                extra={
                    "secondClientFolderId": second_client_folder_id,
                },
            )

            second_client_temp_files_deleted = process_folder(
                token=token,
                folder_id=second_client_folder_id,
                local_dir=output_dir,
                docintel_client=docintel_client,
                source_label="second_client",
                filename_prefix="second_client_",
            )
        else:
            logger.info("No second_client_folder_id provided; skipping second client files")

        temp_files_deleted = (
            primary_temp_files_deleted and second_client_temp_files_deleted
        )

        logger.info("Copying raw template.html for vector-store upload")
        copy_template_html_to_output(output_dir)

        logger.info("Document preparation completed")

        return output_dir

    except Exception as error:
        log_error(
            "Document preparation failed",
            error=error,
            phase="document_preparation",
        )
        raise

    finally:
        logger.info(
            "Cleanup",
            extra={
                "vectorStoreDeleted": False,
                "tempFilesDeleted": temp_files_deleted,
            },
        )
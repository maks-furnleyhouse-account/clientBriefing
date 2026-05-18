from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, cast

import requests
from dotenv import load_dotenv
from openai import OpenAI

from authorizeZoho import auth

load_dotenv()

logger = logging.getLogger(__name__)

AZURE_ENDPOINT = os.getenv(
    "AZURE_OPENAI_ENDPOINT",
    "https://fh-openai-std-resource.services.ai.azure.com/openai/v1/",
)
AZURE_DEPLOYMENT = os.getenv("AZURE_OPENAI_DEPLOYMENT") or "gpt-4.1"
AZURE_API_KEY = os.getenv("AZURE_OPENAI_API_KEY") or os.getenv("API_KEY_PRIVATE_AI")

ZOHO_WORKDRIVE_BASE_URL = "https://www.zohoapis.eu/workdrive/api/v1"
ZOHO_CRM_BASE_URL = "https://www.zohoapis.eu/crm/v8"

TEMPLATE_HTML_FILENAME = "template.html"
VECTOR_STORE_EXTENSIONS = {".md", ".html"}

AttachMode = Literal["file", "link"]
_ZOHO_TOKEN: str | None = None

client: Any = OpenAI(base_url=AZURE_ENDPOINT, api_key=AZURE_API_KEY or "")


@dataclass
class VectorStoreResources:
    vector_store_id: str | None = None
    file_ids: list[str] = field(default_factory=list)


# =========================
# Logging helpers
# =========================

def log_error(message: str, error: Exception, phase: str) -> None:
    logger.error(
        f"{message}: {error}",
        extra={
            "errorType": type(error).__name__,
            "phase": phase,
            "errorMessage": str(error),
        },
    )


def log_warning_error(message: str, error: Exception, phase: str) -> None:
    logger.warning(
        message,
        extra={
            "errorType": type(error).__name__,
            "phase": phase,
        },
    )


# =========================
# General helpers
# =========================

def safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def require_env() -> None:
    if not AZURE_API_KEY:
        raise RuntimeError("Missing AZURE_OPENAI_API_KEY or API_KEY_PRIVATE_AI")


def clean_html(text: str) -> str:
    text = text.strip()

    if not text.startswith("```"):
        return text

    lines = text.splitlines()

    if lines:
        lines = lines[1:]

    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]

    return "\n".join(lines).strip()


def resolve_path(path: str | Path, base: Path) -> Path:
    resolved = Path(path)
    return resolved if resolved.is_absolute() else base / resolved


def vector_store_files(folder: str | Path) -> list[Path]:
    """
    Return files eligible for vector-store upload from the prepared output
    directory. Includes Markdown evidence files and the raw template.html so
    the model can retrieve the template via file_search.
    """
    path = Path(folder)

    if not path.exists():
        raise FileNotFoundError("Prepared documents folder does not exist")

    if not path.is_dir():
        raise NotADirectoryError("Prepared documents path is not a folder")

    files = sorted(
        item
        for item in path.rglob("*")
        if item.is_file() and item.suffix.lower() in VECTOR_STORE_EXTENSIONS
    )

    if not files:
        raise ValueError("No Markdown or HTML files found for vector store")

    return files


def vector_store_file_stats(folder: str | Path) -> tuple[list[Path], int]:
    files = vector_store_files(folder)
    total_bytes = sum(path.stat().st_size for path in files)
    return files, total_bytes


def response_usage_value(usage: Any, *keys: str) -> int:
    if usage is None:
        return 0

    for key in keys:
        if isinstance(usage, dict):
            value = usage.get(key)
        else:
            value = getattr(usage, key, None)

        parsed = safe_int(value)

        if parsed:
            return parsed

    return 0


def response_tokens(response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage", None)

    tokens_in = response_usage_value(
        usage,
        "input_tokens",
        "prompt_tokens",
    )
    tokens_out = response_usage_value(
        usage,
        "output_tokens",
        "completion_tokens",
    )

    return tokens_in, tokens_out


# =========================
# Zoho helpers
# =========================

def zoho_token(force_refresh: bool = False) -> str:
    global _ZOHO_TOKEN

    if _ZOHO_TOKEN and not force_refresh:
        return _ZOHO_TOKEN

    token = auth()

    if not token:
        raise RuntimeError("Zoho auth returned an empty token")

    _ZOHO_TOKEN = token
    os.environ["ZOHO_OAUTH_TOKEN"] = token

    return token


def zoho_auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Zoho-oauthtoken {token}"}


def zoho_request(
    send: Callable[[str], requests.Response],
    label: str,
) -> requests.Response:
    token = zoho_token()
    response = send(token)

    if response.status_code == 401:
        logger.warning(
            "Zoho request returned 401; refreshing token and retrying once",
            extra={
                "phase": "zoho_request",
            },
        )

        token = zoho_token(force_refresh=True)
        response = send(token)

    if response.status_code not in (200, 201):
        raise RuntimeError(f"{label} failed with status {response.status_code}")

    return response


def response_json_dict(response: requests.Response, phase: str) -> dict[str, Any]:
    payload = response.json()

    if not isinstance(payload, dict):
        raise RuntimeError(f"{phase} returned a non-object JSON response")

    return cast(dict[str, Any], payload)


def workdrive_file_id(upload_response: dict[str, Any]) -> str:
    data = upload_response.get("data")

    if not isinstance(data, list) or not data:
        raise RuntimeError("WorkDrive upload response did not contain file data")

    first_item = data[0]

    if not isinstance(first_item, dict):
        raise RuntimeError("WorkDrive upload response data was malformed")

    raw_attributes = first_item.get("attributes")
    attributes = raw_attributes if isinstance(raw_attributes, dict) else {}

    for key in ("resource_id", "RESOURCE_ID", "id"):
        value = attributes.get(key)

        if value:
            return str(value)

    raw_info = attributes.get("File INFO") or attributes.get("file_info")

    if raw_info:
        try:
            info = json.loads(str(raw_info))

            if isinstance(info, dict):
                for key in ("RESOURCE_ID", "resource_id", "id"):
                    value = info.get(key)

                    if value:
                        return str(value)

        except json.JSONDecodeError:
            pass

    raise RuntimeError("Could not extract WorkDrive file ID from upload response")


def upload_html_to_workdrive(
    html_path: str | Path,
    folder_id: str,
    file_name: str | None = None,
) -> dict[str, Any]:
    path = Path(html_path)

    if not path.is_file():
        raise FileNotFoundError("HTML file not found")

    upload_name = file_name or path.name
    url = f"{ZOHO_WORKDRIVE_BASE_URL}/upload"
    data = {
        "filename": upload_name,
        "parent_id": folder_id,
        "override-name-exist": "true",
    }

    def send(token: str) -> requests.Response:
        with path.open("rb") as file:
            return requests.post(
                url,
                headers=zoho_auth_header(token),
                data=data,
                files={"content": (upload_name, file, "text/html")},
                timeout=120,
            )

    logger.info("WorkDrive HTML upload started")

    payload = response_json_dict(
        zoho_request(send, "WorkDrive upload"),
        phase="workdrive_upload",
    )
    file_id = workdrive_file_id(payload)

    logger.info("WorkDrive HTML upload completed")

    return {
        "workdrive_file_id": file_id,
        "upload_response": payload,
    }


def response_attributes(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}

    data = payload.get("data")

    if not isinstance(data, dict):
        return {}

    attributes = data.get("attributes")

    if not isinstance(attributes, dict):
        return {}

    return cast(dict[str, Any], attributes)


def get_workdrive_url(file_id: str) -> str | None:
    url = f"{ZOHO_WORKDRIVE_BASE_URL}/files/{file_id}"

    for attempt in range(1, 6):
        token = zoho_token(force_refresh=attempt == 2)
        response = requests.get(
            url,
            headers=zoho_auth_header(token),
            timeout=30,
        )

        if response.status_code == 401 and attempt == 1:
            logger.warning(
                "WorkDrive URL lookup returned 401; retrying with refreshed token",
                extra={
                    "phase": "workdrive_url_lookup",
                },
            )
            continue

        if response.status_code != 200:
            time.sleep(2)
            continue

        attributes = response_attributes(response.json())

        for key in (
            "permalink",
            "Permalink",
            "web_url",
            "webUrl",
            "open_url",
            "openUrl",
            "download_url",
            "downloadUrl",
        ):
            value = attributes.get(key)

            if value:
                return str(value)

        time.sleep(2)

    logger.warning(
        "WorkDrive URL was not available after retries",
        extra={
            "phase": "workdrive_url_lookup",
        },
    )

    return None


def attach_file_to_deal(
    deal_id: str,
    file_path: str | Path,
    title: str | None = None,
) -> dict[str, Any]:
    path = Path(file_path)

    if not path.is_file():
        raise FileNotFoundError("Attachment file not found")

    url = f"{ZOHO_CRM_BASE_URL}/Deals/{deal_id}/Attachments"
    data = {"title": title} if title else {}

    def send(token: str) -> requests.Response:
        with path.open("rb") as file:
            return requests.post(
                url,
                headers=zoho_auth_header(token),
                data=data,
                files={"file": (path.name, file, "text/html")},
                timeout=120,
            )

    logger.info("CRM file attachment started")

    payload = response_json_dict(
        zoho_request(send, "CRM file attachment"),
        phase="crm_file_attachment",
    )

    logger.info("CRM file attachment completed")

    return payload


def attach_url_to_deal(
    deal_id: str,
    url_to_attach: str,
    title: str,
) -> dict[str, Any]:
    url = f"{ZOHO_CRM_BASE_URL}/Deals/{deal_id}/Attachments"

    def send(token: str) -> requests.Response:
        return requests.post(
            url,
            headers=zoho_auth_header(token),
            files={
                "attachmentUrl": (None, url_to_attach),
                "title": (None, title),
            },
            timeout=60,
        )

    logger.info("CRM URL attachment started")

    payload = response_json_dict(
        zoho_request(send, "CRM URL attachment"),
        phase="crm_url_attachment",
    )

    logger.info("CRM URL attachment completed")

    return payload


def find_deal_attachment_by_title(
    deal_id: str,
    title: str,
) -> dict[str, Any] | None:
    url = f"{ZOHO_CRM_BASE_URL}/Deals/{deal_id}/Attachments"

    def send(token: str) -> requests.Response:
        return requests.get(
            url,
            headers=zoho_auth_header(token),
            timeout=30,
        )

    token = zoho_token()
    response = send(token)

    if response.status_code == 401:
        token = zoho_token(force_refresh=True)
        response = send(token)

    if response.status_code == 204:
        return None

    if response.status_code not in (200, 201):
        logger.warning(
            "CRM attachments lookup returned unexpected status; proceeding without dedup check",
            extra={
                "phase": "crm_attachments_lookup",
                "statusCode": response.status_code,
                "responseBody": response.text[:500],
            },
        )
        return None

    try:
        payload = response_json_dict(response, phase="crm_attachments_lookup")
    except RuntimeError:
        return None

    data = payload.get("data")

    if not isinstance(data, list):
        return None

    for attachment in data:
        if isinstance(attachment, dict) and attachment.get("File_Name") == title:
            return attachment

    return None


# =========================
# Vector store
# =========================

def create_vector_store(
    folder: str | Path,
    resources: VectorStoreResources | None = None,
    files: list[Path] | None = None,
) -> tuple[str, list[str]]:
    created_local_resources = resources is None

    if resources is None:
        resources = VectorStoreResources()

    root = Path(folder)
    file_list = files if files is not None else vector_store_files(root)

    store_name = f"client-briefing-{uuid.uuid4().hex}"
    file_ids: list[str] = []

    try:
        store = client.vector_stores.create(
            name=store_name,
            expires_after={
                "anchor": "last_active_at",
                "days": 1,
            },
        )

        vector_store_id = str(getattr(store, "id", "") or "")

        if not vector_store_id:
            raise RuntimeError("Vector store creation returned no ID")

        resources.vector_store_id = vector_store_id

        logger.info(
            "Vector store created",
            extra={
                "vectorStoreId": vector_store_id,
            },
        )

        for path in file_list:
            with path.open("rb") as file:
                uploaded = client.files.create(
                    file=file,
                    purpose="assistants",
                )

            uploaded_file_id = str(getattr(uploaded, "id", "") or "")

            if not uploaded_file_id:
                raise RuntimeError("AOAI file upload returned no ID")

            file_ids.append(uploaded_file_id)
            resources.file_ids.append(uploaded_file_id)

        batch = client.vector_stores.file_batches.create_and_poll(
            vector_store_id=vector_store_id,
            file_ids=file_ids,
        )

        batch_status = str(getattr(batch, "status", "") or "")

        if batch_status != "completed":
            raise RuntimeError("Vector store ingestion failed")

        logger.info("Vector store ingestion completed")

        return vector_store_id, file_ids

    except Exception:
        if created_local_resources:
            cleanup_vector_store(
                vector_store_id=resources.vector_store_id,
                file_ids=resources.file_ids,
            )

        raise


def cleanup_vector_store(
    vector_store_id: str | None,
    file_ids: list[str],
) -> dict[str, bool]:
    vector_store_deleted = False
    temp_files_deleted = True

    if vector_store_id:
        try:
            client.vector_stores.delete(vector_store_id=vector_store_id)
            vector_store_deleted = True
        except Exception as error:
            logger.critical(
                "Vector store cleanup failed",
                extra={
                    "errorType": type(error).__name__,
                    "phase": "cleanup",
                },
            )

    for file_id in file_ids:
        try:
            client.files.delete(file_id)
        except Exception as error:
            temp_files_deleted = False
            logger.critical(
                "AOAI temporary file cleanup failed",
                extra={
                    "errorType": type(error).__name__,
                    "phase": "cleanup",
                },
            )

    cleanup_result = {
        "vectorStoreDeleted": vector_store_deleted,
        "tempFilesDeleted": temp_files_deleted,
    }

    logger.info(
        "Cleanup",
        extra=cleanup_result,
    )

    return cleanup_result


# =========================
# AOAI generation
# =========================

def log_file_search_evidence(response: Any) -> None:
    try:
        data = response.model_dump()
    except AttributeError as error:
        log_warning_error(
            "Could not inspect file search evidence",
            error=error,
            phase="file_search",
        )
        return

    if not isinstance(data, dict):
        logger.warning(
            "Could not inspect file search evidence",
            extra={
                "phase": "file_search",
            },
        )
        return

    output = data.get("output", [])

    if not isinstance(output, list):
        output = []

    calls = [
        item
        for item in output
        if isinstance(item, dict) and item.get("type") == "file_search_call"
    ]

    result_count = 0

    for call in calls:
        results = call.get("results") or []

        if isinstance(results, list):
            result_count += len(results)

    logger.info(
        "File search evidence inspected",
        extra={
            "fileSearchCallCount": len(calls),
            "fileSearchResultCount": result_count,
        },
    )

    if not calls:
        logger.warning(
            "The model did not call file_search",
            extra={
                "phase": "file_search",
            },
        )
    elif result_count == 0:
        logger.warning(
            "file_search was called but returned no results",
            extra={
                "phase": "file_search",
            },
        )


def joint_deal_directive(is_joint_deal: bool) -> str:
    """
    Authoritative joint-deal directive from the caller. The orchestrator knows
    whether a second client folder was provided, so the model must trust this
    flag rather than re-detecting joint status from the evidence.
    """
    if is_joint_deal:
        return (
            "BRIEFING SCOPE: This is a JOINT-DEAL briefing for two clients. "
            "The vector store contains evidence from two client folders. Files "
            "for the second client are prefixed with 'second_client_'. Produce "
            "one combined joint-deal briefing that distinguishes each client's "
            "individual facts from shared or joint facts, per the system "
            "instructions. Do NOT treat this as a single-client briefing."
        )

    return (
        "BRIEFING SCOPE: This is a SINGLE-CLIENT briefing. The vector store "
        "contains evidence for one client only. Do NOT invent a second client "
        "or joint context. Do NOT treat this as a joint deal."
    )


def generate_html(
    vector_store_id: str,
    system_prompt: str,
    is_joint_deal: bool,
) -> str:
    scope_directive = joint_deal_directive(is_joint_deal)

    user_prompt = (
        f"{scope_directive}\n\n"
        "Generate the complete HTML client briefing document now.\n\n"
        "Use the file_search tool to retrieve:\n"
        "- template.html (the base layout, styling, and section order)\n"
        "- client_info.md and client_plan.md (for the CRM/client-plan sections)\n"
        "- the remaining evidence files (for all other briefing sections)\n\n"
        "Follow all rules in the system instructions exactly. Return only the "
        "raw HTML, starting with <!DOCTYPE html>."
    )

    start = time.perf_counter()

    try:
        response = client.responses.create(
            model=AZURE_DEPLOYMENT,
            instructions=system_prompt,
            input=user_prompt,
            tools=[
                {
                    "type": "file_search",
                    "vector_store_ids": [vector_store_id],
                    "max_num_results": 20,
                }
            ],
            tool_choice={
                "type": "file_search",
            },
            include=[
                "file_search_call.results",
            ],
        )
    except Exception as error:
        log_error(
            "AOAI request failed",
            error=error,
            phase="aoai_response",
        )
        raise

    duration_ms = int((time.perf_counter() - start) * 1000)
    tokens_in, tokens_out = response_tokens(response)

    logger.info(
        "AOAI response received",
        extra={
            "tokensIn": tokens_in,
            "tokensOut": tokens_out,
            "durationMs": duration_ms,
            "isJointDeal": is_joint_deal,
        },
    )

    log_file_search_evidence(response)

    output_text = str(getattr(response, "output_text", "") or "")

    return clean_html(output_text)


# =========================
# External entry point
# =========================

def generate_client_briefing_html(
    markdown_dir: str | Path,
    deal_id: str,
    workdrive_folder_id: str,
    output_path: str | Path = "AI generated client briefing (in test).html",
    system_prompt_path: str | Path = "System Prompt.txt",
    cleanup_after_run: bool = True,
    upload_to_workdrive: bool = True,
    attach_to_deal: bool = True,
    attach_to_deal_as: AttachMode = "file",
    attachment_title: str | None = None,
    second_client_folder_id: str | None = None,
) -> dict[str, Any]:
    require_env()

    if attach_to_deal_as not in {"file", "link"}:
        raise ValueError('attach_to_deal_as must be "file" or "link"')

    base = Path(__file__).resolve().parent
    docs_dir = resolve_path(markdown_dir, base)
    save_path = resolve_path(output_path, base)
    prompt_path = resolve_path(system_prompt_path, base)
    is_joint_deal = bool(second_client_folder_id)

    if not prompt_path.is_file():
        raise FileNotFoundError("System prompt not found")

    resources = VectorStoreResources()
    result: dict[str, Any] | None = None
    cleanup_result = {
        "vectorStoreDeleted": False,
        "tempFilesDeleted": False,
    }

    try:
        files, total_bytes = vector_store_file_stats(docs_dir)

        template_present = any(
            path.name == TEMPLATE_HTML_FILENAME for path in files
        )

        if not template_present:
            raise FileNotFoundError(
                f"{TEMPLATE_HTML_FILENAME} was not found in {docs_dir}. "
                "prepareDocuments should copy it into the prepared folder."
            )

        logger.info(
            "Request received",
            extra={
                "fileCount": len(files),
                "totalBytes": total_bytes,
                "isJointDeal": is_joint_deal,
                "secondClientFolderIdProvided": bool(second_client_folder_id),
                "templatePresent": template_present,
            },
        )

        system_prompt = prompt_path.read_text(encoding="utf-8")

        vector_store_id, _ = create_vector_store(
            folder=docs_dir,
            resources=resources,
            files=files,
        )

        html = generate_html(
            vector_store_id=vector_store_id,
            system_prompt=system_prompt,
            is_joint_deal=is_joint_deal,
        )

        if not html.startswith("<!DOCTYPE html>"):
            logger.warning(
                "Generated output does not start with <!DOCTYPE html>",
                extra={
                    "phase": "html_generation",
                },
            )

        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_text(html, encoding="utf-8")

        logger.info("HTML briefing saved")

        workdrive_id: str | None = None
        workdrive_url: str | None = None
        workdrive_response: dict[str, Any] | None = None
        crm_response: dict[str, Any] | None = None

        if upload_to_workdrive:
            upload = upload_html_to_workdrive(
                html_path=save_path,
                folder_id=workdrive_folder_id,
                file_name=save_path.name,
            )

            workdrive_id = str(upload["workdrive_file_id"])
            workdrive_response = cast(dict[str, Any], upload["upload_response"])
            workdrive_url = get_workdrive_url(workdrive_id)

        if attach_to_deal:
            title = attachment_title or f"Client Briefing - Deal {deal_id}"

            existing = find_deal_attachment_by_title(deal_id, title)

            if existing is not None:
                logger.info(
                    "CRM attachment already exists; skipping to avoid duplicates",
                    extra={
                        "dealId": deal_id,
                        "attachmentTitle": title,
                        "existingAttachmentId": existing.get("id"),
                    },
                )
                crm_response = {
                    "skipped": True,
                    "reason": "attachment_already_exists",
                    "existing_attachment_id": existing.get("id"),
                    "title": title,
                }
            elif attach_to_deal_as == "file":
                crm_response = attach_file_to_deal(
                    deal_id=deal_id,
                    file_path=save_path,
                    title=title,
                )
            else:
                if not workdrive_url:
                    raise RuntimeError(
                        "No WorkDrive URL was found. Use attach_to_deal_as='file'."
                    )

                crm_response = attach_url_to_deal(
                    deal_id=deal_id,
                    url_to_attach=workdrive_url,
                    title=title,
                )

        result = {
            "html_path": str(save_path),
            "deal_id": deal_id,
            "workdrive_folder_id": workdrive_folder_id,
            "second_client_folder_id": second_client_folder_id,
            "is_joint_deal": is_joint_deal,
            "workdrive_file_id": workdrive_id,
            "workdrive_file_url": workdrive_url,
            "workdrive_upload_response": workdrive_response,
            "crm_attachment_response": crm_response,
        }

        logger.info(
            "Client briefing completed",
            extra={
                "workdriveFileCreated": bool(workdrive_id),
                "crmAttachmentCreated": bool(crm_response),
                "isJointDeal": is_joint_deal,
            },
        )

    except Exception as error:
        log_error(
            "Client briefing generation failed",
            error=error,
            phase="client_briefing",
        )
        raise

    finally:
        if cleanup_after_run:
            cleanup_result = cleanup_vector_store(
                vector_store_id=resources.vector_store_id,
                file_ids=resources.file_ids,
            )
        else:
            logger.info(
                "Cleanup",
                extra=cleanup_result,
            )

        if result is not None:
            result.update(cleanup_result)

    if result is None:
        raise RuntimeError("Client briefing generation did not produce a result")

    return result
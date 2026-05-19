from __future__ import annotations

import json
import logging
import os
import time
from datetime import date
from pathlib import Path
from typing import Any, Literal, cast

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
BRIEFING_STATE_BLOB_CONTAINER_DEFAULT = "briefing-pipeline-state"

AttachMode = Literal["file", "link"]
_ZOHO_TOKEN: str | None = None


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


def resolve_path(path: str | Path, base: Path) -> Path:
    resolved = Path(path)
    return resolved if resolved.is_absolute() else base / resolved


def _should_resume() -> bool:
    """Return True only when explicitly enabled via env var or job body."""
    return os.getenv("BRIEFING_RESUME_FROM_STAGE", "").lower() in ("1", "true", "yes")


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
    tokens_in = response_usage_value(usage, "input_tokens", "prompt_tokens")
    tokens_out = response_usage_value(usage, "output_tokens", "completion_tokens")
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
    send: Any,
    label: str,
) -> requests.Response:
    token = zoho_token()
    response = send(token)
    if response.status_code == 401:
        logger.warning(
            "Zoho request returned 401; refreshing token and retrying once",
            extra={"phase": "zoho_request"},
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


def find_workdrive_file_by_name(folder_id: str, file_name: str) -> str | None:
    """
    Return the WorkDrive file resource_id if a file with this name exists
    in the given folder. Returns None if not found or on any error.
    Paginates through the folder in case of large listings.
    """
    url = f"{ZOHO_WORKDRIVE_BASE_URL}/files/{folder_id}/files"
    offset = 0
    page_size = 50

    while True:
        token = zoho_token()
        response = requests.get(
            url,
            headers=zoho_auth_header(token),
            params={"page[offset]": offset, "page[limit]": page_size},
            timeout=30,
        )

        if response.status_code == 401:
            token = zoho_token(force_refresh=True)
            response = requests.get(
                url,
                headers=zoho_auth_header(token),
                params={"page[offset]": offset, "page[limit]": page_size},
                timeout=30,
            )

        if response.status_code != 200:
            logger.warning(
                "WorkDrive folder list failed during file name check",
                extra={"status": response.status_code, "folderId": folder_id},
            )
            return None

        payload = response.json()
        items = payload.get("data", []) if isinstance(payload, dict) else []

        for item in (items if isinstance(items, list) else []):
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes")
            if not isinstance(attrs, dict):
                continue
            if attrs.get("name") == file_name:
                file_id = str(item.get("id", "") or "")
                return file_id if file_id else None

        if not isinstance(items, list) or len(items) < page_size:
            break

        offset += page_size

    return None


def upload_html_to_workdrive(
    html_path: str | Path,
    folder_id: str,
    file_name: str | None = None,
    skip_if_exists: bool = True,
) -> dict[str, Any]:
    path = Path(html_path)
    if not path.is_file():
        raise FileNotFoundError("HTML file not found")
    upload_name = file_name or path.name

    if skip_if_exists:
        existing_id = find_workdrive_file_by_name(folder_id, upload_name)
        if existing_id:
            logger.info(
                "WorkDrive file already exists; skipping upload to avoid silent overwrite",
                extra={"fileName": upload_name, "existingFileId": existing_id},
            )
            return {
                "workdrive_file_id": existing_id,
                "upload_response": {"skipped": True, "reason": "file_already_exists"},
            }

    url = f"{ZOHO_WORKDRIVE_BASE_URL}/upload"
    data = {
        "filename": upload_name,
        "parent_id": folder_id,
        "override-name-exist": "false",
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
    token = zoho_token()
    response = requests.get(url, headers=zoho_auth_header(token), timeout=30)
    if response.status_code == 401:
        logger.warning(
            "WorkDrive URL lookup returned 401; retrying with refreshed token",
            extra={"phase": "workdrive_url_lookup"},
        )
        token = zoho_token(force_refresh=True)
        response = requests.get(url, headers=zoho_auth_header(token), timeout=30)
    if response.status_code != 200:
        logger.warning(
            "WorkDrive URL was not available",
            extra={"phase": "workdrive_url_lookup", "status": response.status_code},
        )
        return None
    attributes = response_attributes(response.json())
    for key in (
        "permalink", "Permalink", "web_url", "webUrl",
        "open_url", "openUrl", "download_url", "downloadUrl",
    ):
        value = attributes.get(key)
        if value:
            return str(value)
    logger.warning(
        "WorkDrive URL attributes not found in response",
        extra={"phase": "workdrive_url_lookup"},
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
        return requests.get(url, headers=zoho_auth_header(token), timeout=30)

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
# Pipeline state persistence
# =========================

def _persist_pipeline_state_to_blob(
    pipeline_state_dir: Path,
    request_id: str,
) -> None:
    """
    Upload all files in pipeline_state_dir to Azure Blob Storage for audit
    and replay. Silently skips if no connection string or container is configured.
    Files are stored under <request_id>/<filename> and retained for 7 days
    (configure via blob lifecycle management policy on the container).
    """
    container_name = os.getenv(
        "BRIEFING_PIPELINE_STATE_CONTAINER",
        BRIEFING_STATE_BLOB_CONTAINER_DEFAULT,
    )
    conn_str = os.getenv("AzureWebJobsStorage", "")

    if not conn_str:
        logger.info("AzureWebJobsStorage not set; skipping pipeline state blob persistence")
        return

    try:
        from azure.storage.blob import BlobServiceClient, ContentSettings  # type: ignore[import]

        blob_service = BlobServiceClient.from_connection_string(conn_str)
        container_client = blob_service.get_container_client(container_name)

        try:
            container_client.create_container()
        except Exception:
            pass

        uploaded = 0
        for path in sorted(pipeline_state_dir.rglob("*")):
            if not path.is_file():
                continue
            blob_name = f"{request_id}/{path.name}"
            content_type = (
                "application/json" if path.suffix == ".json" else "text/html"
            )
            with path.open("rb") as file_data:
                container_client.upload_blob(
                    blob_name,
                    file_data,
                    overwrite=True,
                    content_settings=ContentSettings(content_type=content_type),
                )
            uploaded += 1

        logger.info(
            "Pipeline state persisted to blob",
            extra={
                "requestId": request_id,
                "container": container_name,
                "filesUploaded": uploaded,
            },
        )

    except ImportError:
        logger.warning(
            "azure-storage-blob not installed; pipeline state not persisted to blob"
        )
    except Exception as exc:
        logger.warning(
            "Pipeline state blob persistence failed",
            extra={"error": str(exc), "errorType": type(exc).__name__},
        )


# =========================
# Pipeline orchestration
# =========================

def _run_pipeline(
    docs_dir: Path,
    is_joint_deal: bool,
    pipeline_state_dir: Path,
    resume: bool = False,
) -> tuple[str, dict[str, Any]]:
    """
    Run stages A through E and return (assembled_html, pipeline_metrics).
    Writes stage outputs to pipeline_state_dir for audit and replay.
    When resume=True, any stage whose output already exists in pipeline_state_dir
    is loaded from disk instead of being re-run. Default is False (always re-run).
    """
    from pipeline.stage_a_crm import extract_crm, ClientCRM
    from pipeline.stage_b_evidence import extract_evidence, ClientEvidence
    from pipeline.stage_c_joint import synthesize_joint, JointSynthesis
    from pipeline.stage_d_sections import write_all_sections, SECTION_SPECS, write_section
    from pipeline.stage_e_assemble import assemble, validate_html

    pipeline_state_dir.mkdir(parents=True, exist_ok=True)
    metrics: dict[str, Any] = {}

    # ── Stage A: CRM extraction (deterministic, no LLM) ──────────────────────
    t0 = time.perf_counter()

    crm_a_path = pipeline_state_dir / "client_a_crm.json"
    crm_b_path = pipeline_state_dir / "client_b_crm.json"

    a_cache_hit = (
        resume
        and crm_a_path.exists()
        and (not is_joint_deal or crm_b_path.exists())
    )

    if a_cache_hit:
        logger.info("Stage A: loading cached CRM output (resume mode)")
        crm_a = ClientCRM.model_validate_json(crm_a_path.read_text())
        crm_b: ClientCRM | None = (
            ClientCRM.model_validate_json(crm_b_path.read_text())
            if is_joint_deal
            else None
        )
    else:
        logger.info("Stage A: extracting CRM data")
        crm_a = extract_crm(
            client_info_path=docs_dir / "client_info.json",
            client_plan_path=docs_dir / "client_plan.json",
        )
        crm_a_path.write_text(crm_a.model_dump_json(indent=2), encoding="utf-8")

        crm_b = None
        if is_joint_deal:
            crm_b = extract_crm(
                client_info_path=docs_dir / "second_client_client_info.json",
                client_plan_path=docs_dir / "second_client_client_plan.json",
            )
            crm_b_path.write_text(crm_b.model_dump_json(indent=2), encoding="utf-8")

    metrics["stage_a_ms"] = int((time.perf_counter() - t0) * 1000)
    metrics["stage_a_cached"] = a_cache_hit
    logger.info("Stage A complete", extra={"durationMs": metrics["stage_a_ms"], "cached": a_cache_hit})

    # ── Stage B: Evidence extraction (LLM, structured output) ────────────────
    t0 = time.perf_counter()

    ev_a_path = pipeline_state_dir / "client_a_evidence.json"
    ev_b_path = pipeline_state_dir / "client_b_evidence.json"

    b_a_cache_hit = resume and ev_a_path.exists()
    if b_a_cache_hit:
        logger.info("Stage B: loading cached evidence for client A (resume mode)")
        evidence_a = ClientEvidence.model_validate_json(ev_a_path.read_text())
    else:
        logger.info("Stage B: extracting evidence for client A")
        evidence_a = extract_evidence(docs_dir, "primary_client")
        ev_a_path.write_text(evidence_a.model_dump_json(indent=2), encoding="utf-8")

    evidence_b: ClientEvidence | None = None
    b_b_cache_hit = False
    if is_joint_deal:
        b_b_cache_hit = resume and ev_b_path.exists()
        if b_b_cache_hit:
            logger.info("Stage B: loading cached evidence for client B (resume mode)")
            evidence_b = ClientEvidence.model_validate_json(ev_b_path.read_text())
        else:
            logger.info("Stage B: extracting evidence for client B")
            evidence_b_fresh = extract_evidence(docs_dir, "second_client")
            ev_b_path.write_text(evidence_b_fresh.model_dump_json(indent=2), encoding="utf-8")
            evidence_b = evidence_b_fresh

    metrics["stage_b_ms"] = int((time.perf_counter() - t0) * 1000)
    metrics["stage_b_cached"] = b_a_cache_hit and b_b_cache_hit
    logger.info("Stage B complete", extra={"durationMs": metrics["stage_b_ms"]})

    # ── Stage C: Joint synthesis (joint deals only) ───────────────────────────
    t0 = time.perf_counter()
    joint: JointSynthesis | None = None
    c_cache_hit = False

    if is_joint_deal and crm_b is not None and evidence_b is not None:
        joint_path = pipeline_state_dir / "joint_synthesis.json"
        c_cache_hit = resume and joint_path.exists()

        if c_cache_hit:
            logger.info("Stage C: loading cached joint synthesis (resume mode)")
            joint = JointSynthesis.model_validate_json(joint_path.read_text())
        else:
            logger.info("Stage C: synthesising joint evidence")
            fresh_joint = synthesize_joint(crm_a, evidence_a, crm_b, evidence_b)
            joint_path.write_text(fresh_joint.model_dump_json(indent=2), encoding="utf-8")
            joint = fresh_joint
    else:
        logger.info("Stage C: skipped (single-client deal)")

    metrics["stage_c_ms"] = int((time.perf_counter() - t0) * 1000)
    metrics["stage_c_cached"] = c_cache_hit

    # ── Stage D: Per-section writers (parallel) ───────────────────────────────
    t0 = time.perf_counter()

    # Per-section resume: load any section fragment already on disk
    if resume:
        sections: dict[str, str] = {}
        specs_to_run = []
        for spec in SECTION_SPECS:
            frag_path = pipeline_state_dir / f"section_{spec.template_placeholder}.html"
            if frag_path.exists():
                logger.info(
                    "Stage D: loading cached section (resume mode)",
                    extra={"section": spec.name},
                )
                sections[spec.template_placeholder] = frag_path.read_text(encoding="utf-8")
            else:
                specs_to_run.append(spec)

        if specs_to_run:
            resume_llm_client = _make_llm_client()
            for spec in specs_to_run:
                facts = spec.fact_slice_fn(crm_a, evidence_a, crm_b, evidence_b, joint, is_joint_deal)
                try:
                    html_frag = write_section(spec, facts, resume_llm_client)
                except Exception as exc:
                    logger.error(
                        "Stage D section failed",
                        extra={"section": spec.name, "error": str(exc)},
                    )
                    html_frag = '<p class="not-available">Section unavailable — generation error</p>'
                sections[spec.template_placeholder] = html_frag
                frag_path = pipeline_state_dir / f"section_{spec.template_placeholder}.html"
                frag_path.write_text(html_frag, encoding="utf-8")
    else:
        logger.info("Stage D: writing all sections")
        sections = write_all_sections(
            crm_a=crm_a,
            evidence_a=evidence_a,
            crm_b=crm_b,
            evidence_b=evidence_b,
            joint=joint,
            is_joint=is_joint_deal,
        )
        for placeholder, fragment in sections.items():
            frag_path = pipeline_state_dir / f"section_{placeholder}.html"
            frag_path.write_text(fragment, encoding="utf-8")

    metrics["stage_d_ms"] = int((time.perf_counter() - t0) * 1000)
    logger.info("Stage D complete", extra={"durationMs": metrics["stage_d_ms"]})

    # ── Stage E: Assembly and validation ─────────────────────────────────────
    t0 = time.perf_counter()

    template_path = Path(__file__).resolve().parent / "template.html"
    fragments = {
        **sections,
        "generated_date": date.today().strftime("%d %B %Y"),
    }

    html = assemble(template_path, fragments)

    errors = validate_html(html)
    if errors:
        logger.warning(
            "Stage E validation errors",
            extra={"validationErrors": errors, "errorCount": len(errors)},
        )

    metrics["stage_e_ms"] = int((time.perf_counter() - t0) * 1000)
    metrics["validation_errors"] = errors

    total_ms = sum(
        v for k, v in metrics.items() if k.endswith("_ms") and isinstance(v, int)
    )
    metrics["total_ms"] = total_ms

    logger.info(
        "Pipeline complete",
        extra={"pipelineMetrics": metrics},
    )

    return html, metrics


def _make_llm_client() -> Any:
    return OpenAI(base_url=AZURE_ENDPOINT, api_key=AZURE_API_KEY or "")


# =========================
# External entry point
# =========================

def generate_client_briefing_html(
    markdown_dir: str | Path,
    deal_id: str,
    workdrive_folder_id: str,
    output_path: str | Path = "AI generated client briefing (in test).html",
    cleanup_after_run: bool = True,
    upload_to_workdrive: bool = True,
    attach_to_deal: bool = True,
    attach_to_deal_as: str = "file",
    attachment_title: str | None = None,
    second_client_folder_id: str | None = None,
    pipeline_state_dir: Path | None = None,
    request_id: str | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    require_env()

    if attach_to_deal_as not in {"file", "link"}:
        raise ValueError('attach_to_deal_as must be "file" or "link"')

    base = Path(__file__).resolve().parent
    docs_dir = resolve_path(markdown_dir, base)
    save_path = resolve_path(output_path, base)
    is_joint_deal = bool(second_client_folder_id)

    # Determine pipeline state dir: use provided, or deterministic if resuming,
    # or co-located with the temp docs dir.
    if pipeline_state_dir is None:
        if resume and request_id:
            import tempfile
            pipeline_state_dir = Path(tempfile.gettempdir()) / f"briefing-state-{request_id}"
        else:
            pipeline_state_dir = docs_dir.parent / "pipeline_state"

    result: dict[str, Any] | None = None

    try:
        workdrive_id: str | None = None
        workdrive_url: str | None = None
        workdrive_response: dict[str, Any] | None = None
        crm_response: dict[str, Any] | None = None
        pipeline_metrics: dict[str, Any] = {}
        pipeline_skipped = False

        # Task 45: check if output already exists in WorkDrive before running pipeline.
        if upload_to_workdrive:
            existing_id = find_workdrive_file_by_name(workdrive_folder_id, save_path.name)
            if existing_id:
                logger.info(
                    "Output file already exists in WorkDrive; skipping pipeline regeneration",
                    extra={
                        "fileName": save_path.name,
                        "existingFileId": existing_id,
                        "phase": "pre_flight_check",
                    },
                )
                workdrive_id = existing_id
                workdrive_url = get_workdrive_url(existing_id)
                pipeline_skipped = True

        if not pipeline_skipped:
            logger.info(
                "Pipeline started",
                extra={
                    "isJointDeal": is_joint_deal,
                    "secondClientFolderIdProvided": bool(second_client_folder_id),
                    "resume": resume,
                },
            )

            html, pipeline_metrics = _run_pipeline(
                docs_dir=docs_dir,
                is_joint_deal=is_joint_deal,
                pipeline_state_dir=pipeline_state_dir,
                resume=resume,
            )

            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_text(html, encoding="utf-8")
            logger.info("HTML briefing saved")

            # Persist pipeline state to blob if configured (Task 51)
            _persist_pipeline_state_to_blob(
                pipeline_state_dir=pipeline_state_dir,
                request_id=request_id or deal_id,
            )

            if upload_to_workdrive:
                upload = upload_html_to_workdrive(
                    html_path=save_path,
                    folder_id=workdrive_folder_id,
                    file_name=save_path.name,
                    skip_if_exists=True,
                )
                _wdrive_id = str(upload["workdrive_file_id"])
                workdrive_id = _wdrive_id
                workdrive_response = cast(dict[str, Any], upload["upload_response"])
                workdrive_url = get_workdrive_url(_wdrive_id)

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
                if save_path.is_file():
                    crm_response = attach_file_to_deal(
                        deal_id=deal_id,
                        file_path=save_path,
                        title=title,
                    )
                else:
                    logger.warning(
                        "HTML file not present on disk; cannot attach to CRM as file. "
                        "Pipeline was skipped because output already existed in WorkDrive.",
                        extra={"phase": "crm_attachment"},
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
            "pipeline_skipped": pipeline_skipped,
            "pipeline_metrics": pipeline_metrics,
            "vectorStoreDeleted": False,
            "tempFilesDeleted": False,
        }

        logger.info(
            "Client briefing completed",
            extra={
                "workdriveFileCreated": bool(workdrive_id),
                "crmAttachmentCreated": bool(crm_response),
                "isJointDeal": is_joint_deal,
                "pipelineSkipped": pipeline_skipped,
                "pipelineMetrics": pipeline_metrics,
            },
        )

    except Exception as error:
        log_error(
            "Client briefing generation failed",
            error=error,
            phase="client_briefing",
        )
        raise

    if result is None:
        raise RuntimeError("Client briefing generation did not produce a result")

    return result

import json
import logging
import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

import azure.functions as func

from prepareDocuments import prepare_documents
from clientBriefing import generate_client_briefing_html


app = func.FunctionApp()
logger = logging.getLogger(__name__)


def json_response(payload: dict, status_code: int = 200) -> func.HttpResponse:
    return func.HttpResponse(
        body=json.dumps(payload, default=str),
        status_code=status_code,
        mimetype="application/json",
    )


def get_required(value: dict, key: str) -> str:
    result = value.get(key)

    if not result:
        raise ValueError(f"Missing required field: {key}")

    return str(result)


def get_optional_str(value: dict, *keys: str) -> str | None:
    for key in keys:
        result = value.get(key)

        if result:
            return str(result)

    return None


def safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def make_request_id(body: dict, deal_id: str) -> str:
    request_id = body.get("request_id")

    if request_id:
        return str(request_id)

    return f"{deal_id}-{uuid.uuid4().hex}"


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


def validate_shared_secret(req: func.HttpRequest) -> None:
    expected_secret = os.environ.get("FUNCTION_SHARED_SECRET")

    if not expected_secret:
        raise RuntimeError("FUNCTION_SHARED_SECRET is not configured")

    received_secret = req.headers.get("X-Furnley-Shared-Secret")

    if received_secret != expected_secret:
        raise PermissionError("Invalid or missing X-Furnley-Shared-Secret header")


def run_briefing_job(body: dict) -> None:
    temp_root: Path | None = None
    temp_files_deleted = False

    try:
        folder_id = get_required(body, "folder_id")
        deal_id = get_required(body, "deal_id")
        client_id = body.get("client_id")
        deal_folder_id = get_required(body, "deal_folder_id")

        second_client_folder_id = get_optional_str(
            body,
            "second_client_folder_id",
            "secondClientFolderId",
        )

        second_client_id = get_optional_str(
            body,
            "second_client_id",
            "secondClientId",
        )

        resume_from_stage = str(body.get("resume_from_stage") or "").lower() in (
            "1", "true", "yes"
        )

        output_workdrive_folder_id = str(
            body.get("output_workdrive_folder_id") or deal_folder_id
        )

        request_id = make_request_id(body, deal_id)

        temp_path = Path(tempfile.mkdtemp(prefix=f"client-briefing-{request_id}-"))
        temp_root = temp_path

        markdown_dir = temp_path / "markdown"
        html_path = temp_path / "AI generated client briefing.html"

        logger.info(
            "Briefing job started",
            extra={
                "requestId": request_id,
                "secondClientFolderIdProvided": bool(second_client_folder_id),
                "secondClientIdProvided": bool(second_client_id),
                "resumeFromStage": resume_from_stage,
            },
        )

        markdown_dir = prepare_documents(
            folder_id=folder_id,
            client_id=client_id,
            markdown_dir=markdown_dir,
            second_client_folder_id=second_client_folder_id,
            second_client_id=second_client_id,
        )

        result = generate_client_briefing_html(
            markdown_dir=markdown_dir,
            deal_id=deal_id,
            workdrive_folder_id=output_workdrive_folder_id,
            output_path=html_path,
            attach_to_deal_as="file",
            cleanup_after_run=True,
            second_client_folder_id=second_client_folder_id,
            request_id=request_id,
            resume=resume_from_stage,
        )

        logger.info(
            "Briefing job completed",
            extra={
                "requestId": request_id,
                "workdriveFileCreated": bool(
                    isinstance(result, dict) and result.get("workdrive_file_id")
                ),
                "crmAttachmentCreated": bool(
                    isinstance(result, dict) and result.get("crm_attachment_response")
                ),
            },
        )

    except Exception as error:
        log_error(
            "Briefing job failed",
            error=error,
            phase="briefing_job",
        )
        raise

    finally:
        if temp_root is not None:
            try:
                shutil.rmtree(temp_root, ignore_errors=False)
                temp_files_deleted = not temp_root.exists()
            except Exception as error:
                logger.critical(
                    "Temporary file cleanup failed",
                    extra={
                        "errorType": type(error).__name__,
                        "phase": "cleanup",
                    },
                )

        logger.info(
            "Cleanup",
            extra={
                "tempFilesDeleted": temp_files_deleted,
            },
        )


@app.route(
    route="generate-briefing",
    methods=["POST"],
    auth_level=func.AuthLevel.ANONYMOUS,
)
@app.queue_output(
    arg_name="briefingqueue",
    queue_name="briefing-jobs",
    connection="AzureWebJobsStorage",
)
def generate_briefing(
    req: func.HttpRequest,
    briefingqueue: func.Out[str],
) -> func.HttpResponse:
    try:
        validate_shared_secret(req)

        try:
            body = req.get_json()
        except ValueError as error:
            log_warning_error(
                "Request body must be valid JSON",
                error=error,
                phase="parse_request",
            )

            return json_response(
                {
                    "ok": False,
                    "error": "Request body must be valid JSON",
                },
                status_code=400,
            )

        second_client_folder_id = get_optional_str(
            body,
            "second_client_folder_id",
            "secondClientFolderId",
        )

        second_client_id = get_optional_str(
            body,
            "second_client_id",
            "secondClientId",
        )

        logger.info(
            "Request received",
            extra={
                "dealId": body.get("deal_id"),
                "secondClientFolderIdProvided": bool(second_client_folder_id),
                "secondClientIdProvided": bool(second_client_id),
            },
        )

        deal_id = get_required(body, "deal_id")
        deal_folder_id = get_required(body, "deal_folder_id")
        folder_id = get_required(body, "folder_id")

        request_id = make_request_id(body, deal_id)

        body["request_id"] = request_id
        body["second_client_folder_id"] = second_client_folder_id
        body["second_client_id"] = second_client_id

        briefingqueue.set(json.dumps(body, default=str))

        logger.info(
            "Briefing job queued",
            extra={
                "requestId": request_id,
                "secondClientFolderIdProvided": bool(second_client_folder_id),
                "secondClientIdProvided": bool(second_client_id),
            },
        )

        return json_response(
            {
                "ok": True,
                "status": "started",
                "message": "Client briefing generation started. The file will be attached to the deal when complete.",
                "deal_id": deal_id,
                "folder_id": folder_id,
                "second_client_folder_id": second_client_folder_id,
                "second_client_id": second_client_id,
                "request_id": request_id,
                "deal_folder_id": deal_folder_id,
            },
            status_code=202,
        )

    except PermissionError as error:
        logger.warning(
            "Unauthorized request",
            extra={
                "errorType": type(error).__name__,
                "phase": "authentication",
            },
        )

        return json_response(
            {
                "ok": False,
                "error": str(error),
            },
            status_code=401,
        )

    except ValueError as error:
        log_warning_error(
            "Bad request",
            error=error,
            phase="validate_request",
        )

        return json_response(
            {
                "ok": False,
                "error": str(error),
            },
            status_code=400,
        )

    except Exception as error:
        log_error(
            "generate-briefing failed",
            error=error,
            phase="generate_briefing",
        )

        return json_response(
            {
                "ok": False,
                "error": "Internal server error",
            },
            status_code=500,
        )


MAX_DELIVERY_COUNT = 3


@app.queue_trigger(
    arg_name="msg",
    queue_name="briefing-jobs",
    connection="AzureWebJobsStorage",
)
def process_briefing(msg: func.QueueMessage) -> None:
    dequeue_count = msg.dequeue_count or 0
    if dequeue_count > MAX_DELIVERY_COUNT:
        logger.critical(
            "Briefing job exceeded maximum delivery count; routing to poison queue",
            extra={
                "dequeueCount": dequeue_count,
                "maxDeliveryCount": MAX_DELIVERY_COUNT,
                "messageId": msg.id,
            },
        )
        return

    body = json.loads(msg.get_body().decode("utf-8"))
    run_briefing_job(body)
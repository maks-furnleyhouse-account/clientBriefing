import json
import logging
import os
import shutil
import tempfile
import threading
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


def request_total_bytes(req: func.HttpRequest, body: dict) -> int:
    """
    Best-effort request byte count.

    If the caller sends totalBytes / total_bytes in the JSON body, that value wins.
    Otherwise this falls back to the HTTP Content-Length header, which is the request
    payload size, not the total size of WorkDrive documents.
    """
    explicit_total_bytes = body.get("totalBytes", body.get("total_bytes"))

    if explicit_total_bytes is not None:
        return safe_int(explicit_total_bytes)

    return safe_int(req.headers.get("Content-Length"))


def request_file_count(body: dict) -> int:
    """
    Best-effort file count.

    Exact WorkDrive source file counts should be logged inside prepare_documents(),
    because this HTTP request only contains folder/deal identifiers.
    """
    return safe_int(body.get("fileCount", body.get("file_count")))


def log_error(message: str, error: Exception, phase: str) -> None:
    logger.error(
        message,
        extra={
            "errorType": type(error).__name__,
            "phase": phase,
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
    vector_store_deleted = False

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

        output_workdrive_folder_id = str(
            body.get("output_workdrive_folder_id") or deal_folder_id
        )

        request_id = make_request_id(body, deal_id)

        temp_path = Path(tempfile.mkdtemp(prefix=f"client-briefing-{request_id}-"))
        temp_root = temp_path

        markdown_dir = temp_path / "markdown"
        html_path = temp_path / "AI generated client briefing (in test).html"

        logger.info(
            "Briefing job started",
            extra={
                "requestId": request_id,
                "secondClientFolderIdProvided": bool(second_client_folder_id),
            },
        )

        markdown_dir = prepare_documents(
            folder_id=folder_id,
            client_id=client_id,
            markdown_dir=markdown_dir,
            second_client_folder_id=second_client_folder_id,
        )

        result = generate_client_briefing_html(
            markdown_dir=markdown_dir,
            deal_id=deal_id,
            workdrive_folder_id=output_workdrive_folder_id,
            output_path=html_path,
            attach_to_deal_as="file",
            cleanup_after_run=True,
        )

        if isinstance(result, dict):
            vector_store_deleted = bool(result.get("vectorStoreDeleted", False))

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
                "vectorStoreDeleted": vector_store_deleted,
                "tempFilesDeleted": temp_files_deleted,
            },
        )


@app.route(
    route="generate-briefing",
    methods=["POST"],
    auth_level=func.AuthLevel.ANONYMOUS,
)
def generate_briefing(req: func.HttpRequest) -> func.HttpResponse:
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

        logger.info(
            "Request received",
            extra={
                "fileCount": request_file_count(body),
                "totalBytes": request_total_bytes(req, body),
            },
        )

        deal_id = get_required(body, "deal_id")
        deal_folder_id = get_required(body, "deal_folder_id")
        folder_id = get_required(body, "folder_id")

        second_client_folder_id = get_optional_str(
            body,
            "second_client_folder_id",
            "secondClientFolderId",
        )

        request_id = make_request_id(body, deal_id)

        body["request_id"] = request_id
        body["second_client_folder_id"] = second_client_folder_id

        # thread = threading.Thread(
        #     target=run_briefing_job,
        #     args=(body,),
        #     name=f"client-briefing-{request_id}",
        # )
        # thread.start()
        #
        # logger.info(
        #     "Briefing job accepted",
        #     extra={
        #         "requestId": request_id,
        #         "secondClientFolderIdProvided": bool(second_client_folder_id),
        #     },
        # )
        #
        # return json_response(
        #     {
        #         "ok": True,
        #         "status": "started",
        #         "message": "Client briefing generation started. The file will be attached to the deal when complete.",
        #         "deal_id": deal_id,
        #         "folder_id": folder_id,
        #         "second_client_folder_id": second_client_folder_id,
        #         "request_id": request_id,
        #         "deal_folder_id": deal_folder_id,
        #     },
        #     status_code=202,
        # )

        run_briefing_job(body)

        logger.info(
            "Briefing job completed synchronously",
            extra={
                "requestId": request_id,
                "secondClientFolderIdProvided": bool(second_client_folder_id),
            },
        )

        return json_response(
            {
                "ok": True,
                "status": "completed",
                "message": "Client briefing generation completed.",
                "deal_id": deal_id,
                "folder_id": folder_id,
                "second_client_folder_id": second_client_folder_id,
                "request_id": request_id,
                "deal_folder_id": deal_folder_id,
            },
            status_code=200,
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
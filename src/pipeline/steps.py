"""Workflow steps: MarkUploaded, Promote, Finalize. Each step is idempotent (safe to retry)."""
from __future__ import annotations

import json
from datetime import date
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from docsvc_common.aws import client, s3_client
from docsvc_common.errors import ErrorCode, StateConflict
from docsvc_common.keys import document_key
from docsvc_common.models import ACTIVE_STATUSES, DocumentRecord, Status
from docsvc_common.repository import DocumentRepository
from docsvc_common.settings import Settings
from docsvc_common.util import iso, utc_now

logger = Logger()
settings = Settings.from_env()
repo = DocumentRepository(settings.table_name)
s3 = s3_client()

_OUTCOMES = {"REJECTED": Status.REJECTED, "INFECTED": Status.INFECTED,
             "SCAN_FAILED": Status.SCAN_FAILED, "FAILED": Status.FAILED}


def _source(event: dict[str, Any]) -> dict[str, str]:
    """The pinned quarantine object version processed by this execution."""
    source = {"Bucket": event["bucket"], "Key": event["key"]}
    if event.get("versionId"):
        source["VersionId"] = event["versionId"]
    return source


def _delete_source(event: dict[str, Any]) -> None:
    s3.delete_object(**_source(event))  # with VersionId: permanent and idempotent


@logger.inject_lambda_context
def mark_uploaded(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Pin the uploaded object version to the document: PENDING_UPLOAD → UPLOADED."""
    document_id = event["documentId"]
    logger.append_keys(documentId=document_id)
    record = repo.get(document_id, consistent=True)
    if record is None or record.quarantine_key != event["key"]:
        logger.warning("Object has no matching document record; deleting")
        _delete_source(event)
        return {"outcome": "IGNORE", "reason": "ORPHAN"}
    version_id = event.get("versionId")
    if record.status is Status.UPLOADED and record.source_version_id == version_id:
        return {"outcome": "PROCEED"}  # retry of this step
    if record.status is not Status.PENDING_UPLOAD:
        return {"outcome": "IGNORE", "reason": f"status={record.status.value}"}
    size = int(event.get("size") or 0)
    if record.declared_size and size != record.declared_size:
        return {"outcome": "REJECT", "error": {"code": ErrorCode.SIZE_MISMATCH.value,
                                               "message": f"Received {size} bytes, declared {record.declared_size}"}}
    repo.transition(
        document_id, expected=[Status.PENDING_UPLOAD], new=Status.UPLOADED,
        set_attrs={"sizeBytes": size, "sourceVersionId": version_id, "uploadedAt": iso(utc_now())},
        remove=["ttl"],
    )
    return {"outcome": "PROCEED"}


@logger.inject_lambda_context
def promote(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Copy the scanned version to users/{uid}/{yyyy}/{MM}/{dd}/{docId}.{ext} and catalog it."""
    document_id = event["documentId"]
    logger.append_keys(documentId=document_id)
    record = repo.get(document_id, consistent=True)
    if record is None:
        raise StateConflict(f"{document_id}: record missing")
    if record.status is Status.STORED:
        return {"objectKey": record.object_key, "versionId": record.version_id}
    if record.status is not Status.SCANNING or event["scan"].get("verdict") != "CLEAN":
        raise StateConflict(f"{document_id}: not promotable (status={record.status.value})")

    target_key = document_key(record.owner_id, date.fromisoformat(record.ingest_date),
                              record.document_id, record.extension)
    s3.copy(  # managed copy: switches to multipart copy for large objects
        CopySource=_source(event), Bucket=settings.documents_bucket, Key=target_key,
        ExtraArgs={
            "ContentType": record.declared_content_type or "application/octet-stream",
            "Metadata": {"document-id": record.document_id, "sha256": record.sha256 or "",
                         "original-filename": quote(record.original_file_name)},
            "MetadataDirective": "REPLACE",
            "Tagging": f"scan-status=CLEAN&type-id={record.type_id}",
            "TaggingDirective": "REPLACE",
        },
    )
    head = s3.head_object(Bucket=settings.documents_bucket, Key=target_key)
    if record.size_bytes is not None and head["ContentLength"] != record.size_bytes:
        raise RuntimeError(f"{document_id}: size mismatch after copy")
    repo.transition(
        document_id, expected=[Status.SCANNING], new=Status.STORED,
        set_attrs={"bucket": settings.documents_bucket, "objectKey": target_key,
                   "versionId": head.get("VersionId"), "scan": event["scan"], "storedAt": iso(utc_now())},
    )
    _delete_source(event)
    logger.info("Document stored", extra={"objectKey": target_key})
    return {"objectKey": target_key, "versionId": head.get("VersionId")}


@logger.inject_lambda_context
def finalize(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Record a terminal non-success outcome and dispose of the quarantined object."""
    document_id = event["documentId"]
    logger.append_keys(documentId=document_id)
    status = _OUTCOMES[event["outcome"]]
    record = repo.get(document_id, consistent=True)
    if record is None:
        logger.error("Finalize for unknown document")
        return {"status": "MISSING"}
    if status is Status.INFECTED:
        _isolate_infected(event, record)
    elif status is Status.REJECTED:
        _delete_source(event)
    # SCAN_FAILED / FAILED: fail closed. The object stays in quarantine (never promoted)
    # for investigation or redrive; the bucket lifecycle removes it eventually.
    attrs: dict[str, Any] = {"error": event.get("error") or {"code": ErrorCode.PROCESSING_FAILED.value,
                                                             "message": "Processing failed"}}
    if event.get("scan"):
        attrs["scan"] = event["scan"]
    try:
        repo.transition(document_id, expected=[*ACTIVE_STATUSES, status], new=status,
                        set_attrs=attrs, remove=["ttl"])
    except StateConflict:
        logger.warning("Document already in a different terminal state", extra={"status": record.status.value})
    return {"status": status.value}


def _isolate_infected(event: dict[str, Any], record: DocumentRecord) -> None:
    target = f"infected/{record.ingest_date}/{record.document_id}"
    try:
        s3.copy(CopySource=_source(event), Bucket=settings.forensics_bucket, Key=target,
                ExtraArgs={"Tagging": "scan-status=INFECTED", "TaggingDirective": "REPLACE"})
    except ClientError as err:
        if err.response["Error"]["Code"] not in ("404", "NoSuchKey", "NoSuchVersion"):
            raise
        s3.head_object(Bucket=settings.forensics_bucket, Key=target)  # isolated by an earlier attempt?
    _delete_source(event)
    if settings.alert_topic_arn:
        client("sns").publish(
            TopicArn=settings.alert_topic_arn,
            Subject="Malware detected in uploaded document",
            Message=json.dumps({"documentId": record.document_id, "ownerId": record.owner_id,
                                "clientId": record.client_id, "forensicsKey": target,
                                "signature": (event.get("scan") or {}).get("signature")}),
        )


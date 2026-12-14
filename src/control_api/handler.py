"""Control plane: pre-signed upload initiation (internal clients), status, downloads, config."""
from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from datetime import timedelta
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import APIGatewayRestResolver, CORSConfig, Response, content_types
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.logging import correlation_paths
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from docsvc_common.auth import Principal
from docsvc_common.aws import s3_client
from docsvc_common.errors import DocumentRejected, IdempotencyInProgress, IdempotencyMismatch, PolicyUnavailable
from docsvc_common.keys import quarantine_key
from docsvc_common.models import Channel, DocumentRecord, Status, to_public
from docsvc_common.policy import DocumentTypePolicy, policy_source_from_env
from docsvc_common.repository import DocumentRepository, IdempotencyStore
from docsvc_common.settings import Settings
from docsvc_common.util import iso, new_id, utc_now
from docsvc_common.validation import check_declared

logger = Logger()
settings = Settings.from_env()
repo = DocumentRepository(settings.table_name)
idempotency = IdempotencyStore(settings.idempotency_table) if settings.idempotency_table else None
policies = policy_source_from_env()
s3 = s3_client()

app = APIGatewayRestResolver(
    cors=CORSConfig(
        allow_origin=os.getenv("CORS_ALLOW_ORIGIN", "*"),
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
)


class _Input(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class InitiateFile(_Input):
    file_name: str = Field(min_length=1, max_length=1024)
    content_type: str | None = Field(default=None, max_length=255)
    size: int = Field(gt=0, le=5 * 1024**3)


class InitiateRequest(_Input):
    files: list[InitiateFile] = Field(min_length=1, max_length=100)
    client_reference: str | None = Field(default=None, max_length=256)


def _principal() -> Principal:
    return Principal.from_claims(app.current_event.request_context.authorizer.claims or {})


def _base_url() -> str:
    if settings.api_base_url:
        return settings.api_base_url
    ctx = app.current_event.request_context
    return f"https://{ctx.domain_name}/{ctx.stage}"


def _json(status: int, body: Any, headers: dict[str, str] | None = None) -> Response:
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, default=str),
        headers=headers,
    )


def _header(name: str) -> str | None:
    headers = {k.lower(): v for k, v in (app.current_event.headers or {}).items()}
    return headers.get(name.lower())


@app.post("/v1/uploads")
def initiate_uploads() -> Response:
    principal = _principal()
    raw = app.current_event.body or "{}"
    try:
        request = InitiateRequest.model_validate_json(raw)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        return _json(400, {"code": "INVALID_REQUEST", "errors": errors})
    policy = policies.current()
    if len(request.files) > policy.max_files_per_request:
        return _json(400, {"code": "TOO_MANY_FILES",
                           "message": f"At most {policy.max_files_per_request} files per request"})

    idem_key = _header("Idempotency-Key")
    if idem_key and idempotency:
        fingerprint = hashlib.sha256(raw.encode()).hexdigest()
        cached = idempotency.begin(principal.owner_id, idem_key, fingerprint, settings.presign_expiry_seconds)
        if cached:
            return _json(cached["statusCode"], cached["body"], {"Idempotent-Replayed": "true"})
    try:
        status, body = _initiate(principal, policy, request)
    except Exception:
        if idem_key and idempotency:
            idempotency.release(principal.owner_id, idem_key)
        raise
    if idem_key and idempotency:
        idempotency.complete(principal.owner_id, idem_key, {"statusCode": status, "body": body})
    return _json(status, body)


def _initiate(principal: Principal, policy: DocumentTypePolicy, request: InitiateRequest) -> tuple[int, dict]:
    now, batch_id, base = utc_now(), new_id(), _base_url()
    expires_at = iso(now + timedelta(seconds=settings.presign_expiry_seconds))
    records: list[DocumentRecord] = []
    results: list[dict[str, Any]] = []
    for index, file in enumerate(request.files):
        try:  # L1 before any upload URL is issued
            declared = check_declared(policy, principal.tenant_id, file.file_name, file.content_type, file.size)
        except DocumentRejected as exc:
            results.append({"index": index, "fileName": file.file_name,
                            "status": Status.REJECTED.value, "error": exc.as_dict()})
            continue
        document_id = new_id()
        key = quarantine_key(principal.owner_id, document_id)
        content_type = declared.rule.canonical_mime_type
        record = DocumentRecord.new(
            principal=principal, batch_id=batch_id, document_id=document_id, channel=Channel.PRESIGNED_POST,
            file_name=declared.file_name, now=now, ttl_seconds=settings.pending_ttl_seconds,
            client_reference=request.client_reference, extension=declared.extension,
            type_id=declared.rule.type_id, declared_content_type=content_type, declared_size=file.size,
            quarantine_key=key,
        )
        # L2: the POST policy pins key, content type and the *exact* declared size.
        post = s3.generate_presigned_post(
            Bucket=settings.quarantine_bucket,
            Key=key,
            Fields={"Content-Type": content_type},
            Conditions=[{"Content-Type": content_type}, ["content-length-range", file.size, file.size]],
            ExpiresIn=settings.presign_expiry_seconds,
        )
        records.append(record)
        results.append({"index": index, **to_public(record, base),
                        "upload": {"method": "POST", "url": post["url"], "fields": post["fields"],
                                   "expiresAt": expires_at}})
    if records:
        repo.create_many(records)
    status = 201 if len(records) == len(request.files) else 422 if not records else 207
    return status, {"batchId": batch_id, "documents": results, "links": {"batch": f"{base}/v1/batches/{batch_id}"}}


def _owned(document_id: str) -> DocumentRecord:
    record = repo.get(document_id)
    if record is None or record.owner_id != _principal().owner_id:
        raise NotFoundError("Document not found")  # 404 also for foreign ids: no enumeration
    return record


@app.get("/v1/documents/<document_id>")
def get_document(document_id: str) -> Response:
    return _json(200, to_public(_owned(document_id), _base_url()))


@app.get("/v1/documents/<document_id>/content")
def get_content(document_id: str) -> Response:
    record = _owned(document_id)
    if record.status is not Status.STORED:
        return _json(409, {"code": "NOT_AVAILABLE", "message": f"Document status is {record.status.value}"})
    params = {
        "Bucket": record.bucket,
        "Key": record.object_key,
        "ResponseContentDisposition": f"attachment; filename*=UTF-8''{quote(record.original_file_name)}",
    }
    if record.version_id:
        params["VersionId"] = record.version_id
    url = s3.generate_presigned_url("get_object", Params=params, ExpiresIn=300)
    return Response(status_code=302, headers={"Location": url, "Cache-Control": "no-store"})


@app.get("/v1/batches/<batch_id>")
def get_batch(batch_id: str) -> Response:
    owner = _principal().owner_id
    records = sorted((r for r in repo.list_batch(batch_id) if r.owner_id == owner), key=lambda r: r.document_id)
    if not records:
        raise NotFoundError("Batch not found")
    base = _base_url()
    return _json(200, {
        "batchId": batch_id,
        "complete": all(r.status.is_terminal for r in records),
        "counts": dict(Counter(r.status.value for r in records)),
        "documents": [to_public(r, base) for r in records],
    })


@app.get("/v1/document-types")
def document_types() -> Response:
    policy = policies.current()
    return _json(200, {
        "maxFilesPerRequest": policy.max_files_per_request,
        "maxRequestSizeBytes": policy.max_request_size_bytes,
        "types": [
            {"typeId": r.type_id, "extensions": r.extensions, "mimeTypes": r.mime_types,
             "maxSizeBytes": r.max_size_bytes}
            for r in policy.types_for(_principal().tenant_id)
        ],
    })


@app.exception_handler(IdempotencyInProgress)
def _idempotency_in_progress(exc: Exception) -> Response:
    return _json(409, {"code": "IDEMPOTENCY_IN_PROGRESS", "message": str(exc)})


@app.exception_handler(IdempotencyMismatch)
def _idempotency_mismatch(exc: Exception) -> Response:
    return _json(422, {"code": "IDEMPOTENCY_KEY_REUSED", "message": str(exc)})


@app.exception_handler(PolicyUnavailable)
def _policy_unavailable(exc: Exception) -> Response:
    return _json(503, {"code": "POLICY_UNAVAILABLE", "message": "Service temporarily unavailable"})


@logger.inject_lambda_context(correlation_id_path=correlation_paths.API_GATEWAY_REST)
def handler(event: dict, context: Any) -> dict:
    return app.resolve(event, context)


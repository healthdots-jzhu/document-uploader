"""Managed upload channel: one multipart POST uploads 1..N documents (sync or async)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from docsvc_common.auth import Principal
from docsvc_common.aws import s3_client
from docsvc_common.errors import (DocumentRejected, ErrorCode, IdempotencyInProgress, IdempotencyMismatch,
                                  PolicyUnavailable, StateConflict)
from docsvc_common.keys import quarantine_key
from docsvc_common.logconfig import configure_logging
from docsvc_common.models import TERMINAL_STATUSES, Channel, DocumentRecord, Status, to_public
from docsvc_common.policy import DocumentTypePolicy, policy_source_from_env
from docsvc_common.repository import DocumentRepository, IdempotencyStore
from docsvc_common.settings import Settings
from docsvc_common.util import new_id, utc_now
from docsvc_common.validation import HEAD_BYTES, check_declared, check_magic

from .jwt_auth import CognitoJwtVerifier, InvalidToken
from .limits import BodySizeLimitMiddleware

configure_logging()
log = logging.getLogger("upload_service")

WRITE_SCOPE = "docs/write"
MULTIPART_OVERHEAD = 1024 * 1024
IDEMPOTENCY_TTL = 86_400

settings = Settings.from_env()
repo = DocumentRepository(settings.table_name)
idempotency = IdempotencyStore(settings.idempotency_table) if settings.idempotency_table else None
policies = policy_source_from_env()
verifier = CognitoJwtVerifier.from_env()
s3 = s3_client()

app = FastAPI(title="Document Upload Service", version="1.0.0")
app.add_middleware(BodySizeLimitMiddleware,
                   limit=lambda: policies.current().max_request_size_bytes + MULTIPART_OVERHEAD)
_bearer = HTTPBearer(auto_error=False)


def require_scope(scope: str) -> Callable[..., Principal]:
    # Runs before the body is read: unauthenticated uploads cost us nothing.
    def dependency(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
        if credentials is None:
            raise HTTPException(401, "Missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        try:
            principal = verifier.verify(credentials.credentials)
        except InvalidToken as exc:
            raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"}) from exc
        if scope not in principal.scopes:
            raise HTTPException(403, f"Token lacks scope '{scope}'",
                                headers={"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{scope}"'})
        return principal
    return dependency


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/documents")
async def upload_documents(
    request: Request,
    principal: Principal = Depends(require_scope(WRITE_SCOPE)),
    prefer: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    policy = policies.current()
    respond_async = "respond-async" in (prefer or "").lower()
    use_idempotency = bool(idempotency_key and idempotency)

    async with request.form(max_files=policy.max_files_per_request, max_fields=20) as form:
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        if not files:
            raise HTTPException(400, "Send one or more files in the multipart field 'files'")
        reference = form.get("clientReference")
        client_reference = reference[:256] if isinstance(reference, str) else None
        if use_idempotency:
            fingerprint = hashlib.sha256(
                json.dumps([[f.filename, f.size] for f in files] + [client_reference]).encode()
            ).hexdigest()
            cached = await run_in_threadpool(idempotency.begin, principal.owner_id, idempotency_key,
                                             fingerprint, IDEMPOTENCY_TTL)
            if cached:
                return JSONResponse(cached["body"], status_code=cached["statusCode"],
                                    headers={"Idempotent-Replayed": "true"})
        try:
            batch_id, records = await _ingest(principal, policy, files, client_reference)
        except BaseException:
            if use_idempotency:
                await run_in_threadpool(idempotency.release, principal.owner_id, idempotency_key)
            raise
    # Spooled temp files are released here; the optional sync wait holds no file handles.
    if not respond_async:
        try:
            records = await _await_pipeline(records)
        except Exception:
            log.exception("Sync wait failed; answering asynchronously")
    status_code, body = _response(batch_id, records)
    if use_idempotency:
        await run_in_threadpool(idempotency.complete, principal.owner_id, idempotency_key,
                                {"statusCode": status_code, "body": body})
    headers: dict[str, str] = {"Preference-Applied": "respond-async"} if respond_async else {}
    if status_code == 202:
        headers |= {"Location": body["links"]["batch"], "Retry-After": "2"}
    return JSONResponse(body, status_code=status_code, headers=headers)


async def _ingest(principal: Principal, policy: DocumentTypePolicy, files: list[UploadFile],
                  client_reference: str | None) -> tuple[str, list[DocumentRecord]]:
    now, batch_id = utc_now(), new_id()
    candidates = policy.types_for(principal.tenant_id)
    records: list[DocumentRecord] = []
    to_store: list[tuple[DocumentRecord, UploadFile]] = []
    for upload in files:
        document_id = new_id()
        record = DocumentRecord.new(
            principal=principal, batch_id=batch_id, document_id=document_id, channel=Channel.MULTIPART_POST,
            file_name=(upload.filename or "")[:255], now=now, ttl_seconds=settings.pending_ttl_seconds,
            client_reference=client_reference, declared_size=upload.size,
        )
        try:
            declared = check_declared(policy, principal.tenant_id, upload.filename, upload.content_type, upload.size)
            head = await upload.read(HEAD_BYTES)
            await upload.seek(0)
            check_magic(declared.rule, head, candidates)  # L3 inline: mismatching content is never stored
            record = record.model_copy(update={
                "original_file_name": declared.file_name,
                "extension": declared.extension,
                "type_id": declared.rule.type_id,
                "declared_content_type": declared.rule.canonical_mime_type,
                "quarantine_key": quarantine_key(principal.owner_id, document_id),
            })
            to_store.append((record, upload))
        except DocumentRejected as exc:
            record = record.model_copy(update={"status": Status.REJECTED, "error": exc.as_dict(), "ttl": None})
        records.append(record)

    # Records exist before the bytes land, so the pipeline always finds its document.
    await run_in_threadpool(repo.create_many, records)

    semaphore = asyncio.Semaphore(settings.upload_concurrency)

    async def store(record: DocumentRecord, upload: UploadFile) -> DocumentRecord:
        async with semaphore:
            try:
                await run_in_threadpool(_put_quarantine, record, upload)
                return record
            except Exception:
                log.exception("Upload to quarantine failed", extra={"documentId": record.document_id})
                try:
                    return await run_in_threadpool(
                        repo.transition, record.document_id, expected=[Status.PENDING_UPLOAD], new=Status.FAILED,
                        set_attrs={"error": {"code": ErrorCode.UPLOAD_FAILED.value,
                                             "message": "Storing the upload failed; please retry"}},
                        remove=["ttl"],
                    )
                except StateConflict:
                    return record

    stored = {r.document_id: r for r in await asyncio.gather(*(store(r, u) for r, u in to_store))}
    return batch_id, [stored.get(r.document_id, r) for r in records]


def _put_quarantine(record: DocumentRecord, upload: UploadFile) -> None:
    upload.file.seek(0)
    s3.upload_fileobj(  # multipart above 8 MB, handled by the transfer manager
        upload.file, settings.quarantine_bucket, record.quarantine_key,
        ExtraArgs={"ContentType": record.declared_content_type, "Metadata": {"document-id": record.document_id}},
    )


async def _await_pipeline(records: list[DocumentRecord]) -> list[DocumentRecord]:
    """Sync mode = async + wait: poll until terminal or until the sync budget is spent."""
    remaining = {r.document_id for r in records if r.status not in TERMINAL_STATUSES}
    if not remaining:
        return records
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.sync_wait_seconds
    latest: dict[str, DocumentRecord] = {}
    delay = 0.25
    while remaining and (left := deadline - loop.time()) > 0:
        await asyncio.sleep(min(delay, left))
        for record in await run_in_threadpool(repo.batch_get, list(remaining)):
            latest[record.document_id] = record
            if record.status in TERMINAL_STATUSES:
                remaining.discard(record.document_id)
        delay = min(delay * 1.5, 2.0)
    return [latest.get(r.document_id, r) for r in records]


def _response(batch_id: str, records: list[DocumentRecord]) -> tuple[int, dict]:
    statuses = [r.status for r in records]
    if any(s not in TERMINAL_STATUSES for s in statuses):
        code = 202  # still processing (async requested, or sync budget exceeded)
    elif all(s is Status.STORED for s in statuses):
        code = 201
    elif Status.STORED in statuses:
        code = 207
    else:
        code = 422
    base = settings.api_base_url
    return code, {
        "batchId": batch_id,
        "documents": [to_public(r, base) for r in records],
        "links": {"batch": f"{base}/v1/batches/{batch_id}"},
    }


@app.exception_handler(IdempotencyInProgress)
async def _in_progress(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"code": "IDEMPOTENCY_IN_PROGRESS", "message": str(exc)}, status_code=409)


@app.exception_handler(IdempotencyMismatch)
async def _mismatch(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"code": "IDEMPOTENCY_KEY_REUSED", "message": str(exc)}, status_code=422)


@app.exception_handler(PolicyUnavailable)
async def _policy_unavailable(_: Request, __: Exception) -> JSONResponse:
    return JSONResponse({"code": "POLICY_UNAVAILABLE", "message": "Service temporarily unavailable"},
                        status_code=503)


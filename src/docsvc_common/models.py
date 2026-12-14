from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from .auth import Principal
from .util import iso


class Status(StrEnum):
    PENDING_UPLOAD = "PENDING_UPLOAD"
    UPLOADED = "UPLOADED"
    VALIDATING = "VALIDATING"
    SCANNING = "SCANNING"
    STORED = "STORED"
    REJECTED = "REJECTED"
    INFECTED = "INFECTED"
    SCAN_FAILED = "SCAN_FAILED"
    FAILED = "FAILED"

    @property
    def is_terminal(self) -> bool:
        return self in TERMINAL_STATUSES


TERMINAL_STATUSES = frozenset(
    {Status.STORED, Status.REJECTED, Status.INFECTED, Status.SCAN_FAILED, Status.FAILED}
)
ACTIVE_STATUSES = frozenset(Status) - TERMINAL_STATUSES


class Channel(StrEnum):
    PRESIGNED_POST = "PRESIGNED_POST"
    MULTIPART_POST = "MULTIPART_POST"


def _plain(value: Any) -> Any:
    """DynamoDB returns numbers as Decimal; convert back to int/float."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


class DocumentRecord(BaseModel):
    """One item of the Documents table (DynamoDB attribute names are camelCase)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    document_id: str
    batch_id: str
    owner_id: str
    client_id: str | None = None
    tenant_id: str | None = None
    status: Status
    channel: Channel
    original_file_name: str
    extension: str | None = None
    type_id: str | None = None
    declared_content_type: str | None = None
    declared_size: int | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    detected_type_id: str | None = None
    deep_validated: bool | None = None
    quarantine_key: str | None = None
    source_version_id: str | None = None  # pinned quarantine object version
    bucket: str | None = None              # final location (set when STORED)
    object_key: str | None = None
    version_id: str | None = None
    scan: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    client_reference: str | None = None
    created_at: str
    updated_at: str
    uploaded_at: str | None = None
    stored_at: str | None = None
    ingest_date: str
    ttl: int | None = None

    @classmethod
    def new(
        cls,
        *,
        principal: Principal,
        batch_id: str,
        document_id: str,
        channel: Channel,
        file_name: str,
        now: datetime,
        ttl_seconds: int | None = None,
        **attrs: Any,
    ) -> DocumentRecord:
        ts = iso(now)
        return cls(
            document_id=document_id,
            batch_id=batch_id,
            owner_id=principal.owner_id,
            client_id=principal.client_id,
            tenant_id=principal.tenant_id,
            status=Status.PENDING_UPLOAD,
            channel=channel,
            original_file_name=file_name,
            created_at=ts,
            updated_at=ts,
            ingest_date=now.date().isoformat(),
            ttl=int(now.timestamp()) + ttl_seconds if ttl_seconds else None,
            **attrs,
        )

    def to_item(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> DocumentRecord:
        return cls.model_validate(_plain(item))


def to_public(record: DocumentRecord, base_url: str = "") -> dict[str, Any]:
    """Client-facing representation. Storage locations stay internal."""
    links = {"self": f"{base_url}/v1/documents/{record.document_id}"}
    if record.status is Status.STORED:
        links["content"] = f"{base_url}/v1/documents/{record.document_id}/content"
    doc = {
        "documentId": record.document_id,
        "batchId": record.batch_id,
        "fileName": record.original_file_name,
        "status": record.status.value,
        "typeId": record.type_id,
        "sizeBytes": record.size_bytes or record.declared_size,
        "sha256": record.sha256,
        "clientReference": record.client_reference,
        "createdAt": record.created_at,
        "updatedAt": record.updated_at,
        "error": record.error,
        "scan": {"verdict": record.scan.get("verdict"), "scannedAt": record.scan.get("scannedAt")}
        if record.scan
        else None,
        "links": links,
    }
    return {k: v for k, v in doc.items() if v is not None}


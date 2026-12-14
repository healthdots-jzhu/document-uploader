"""S3 key layout. Keys never contain client-supplied file names."""
from __future__ import annotations

import hashlib
import re
from datetime import date

QUARANTINE_PREFIX = "incoming"
DOCUMENTS_PREFIX = "users"
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_DOCUMENT_ID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")  # ULID


def owner_segment(owner_id: str) -> str:
    """Cognito subs (UUIDs) are used verbatim; anything that could break the key layout
    (e.g. federated ids like 'auth0|123') is replaced by a stable hash."""
    if _SAFE_SEGMENT.fullmatch(owner_id):
        return owner_id
    return "h-" + hashlib.sha256(owner_id.encode()).hexdigest()[:40]


def quarantine_key(owner_id: str, document_id: str) -> str:
    return f"{QUARANTINE_PREFIX}/{owner_segment(owner_id)}/{document_id}"


def document_key(owner_id: str, ingest_date: date, document_id: str, extension: str) -> str:
    """users/{userId}/{yyyy}/{MM}/{dd}/{documentId}.{ext} (UTC ingestion date)."""
    return f"{DOCUMENTS_PREFIX}/{owner_segment(owner_id)}/{ingest_date:%Y/%m/%d}/{document_id}.{extension}"


def document_id_from_quarantine_key(key: str) -> str:
    parts = key.split("/")
    if len(parts) != 3 or parts[0] != QUARANTINE_PREFIX or not _DOCUMENT_ID.fullmatch(parts[2]):
        raise ValueError(f"not an ingest key: {key!r}")
    return parts[2]


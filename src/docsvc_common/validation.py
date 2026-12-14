"""Layer L1 (declared metadata) and L3 (content sniffing) checks."""
from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from .errors import DocumentRejected, ErrorCode
from .policy import DocumentTypePolicy, DocumentTypeRule

HEAD_BYTES = 8192
MAX_FILENAME_BYTES = 255
GENERIC_CONTENT_TYPES = frozenset({"", "application/octet-stream", "binary/octet-stream", "application/unknown"})
EXECUTABLE_EXTENSIONS = frozenset({
    "exe", "dll", "com", "bat", "cmd", "scr", "pif", "msi", "msp", "js", "jse", "vbs", "vbe",
    "wsf", "wsh", "ps1", "psm1", "hta", "jar", "sh", "lnk", "cpl", "reg", "iso", "dmg", "app",
})


@dataclass(frozen=True)
class DeclaredFile:
    file_name: str
    extension: str
    rule: DocumentTypeRule


def sanitize_filename(raw: str | None) -> str:
    if not raw or not raw.strip():
        raise DocumentRejected(ErrorCode.INVALID_FILENAME, "A file name is required")
    name = unicodedata.normalize("NFC", raw).replace("\\", "/").rsplit("/", 1)[-1]
    # Drop control and format characters, including bidi overrides used to disguise extensions.
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = name.strip().strip(".").strip()
    if not name:
        raise DocumentRejected(ErrorCode.INVALID_FILENAME, "File name is empty after sanitization")
    if len(name.encode()) > MAX_FILENAME_BYTES:
        raise DocumentRejected(ErrorCode.INVALID_FILENAME, "File name exceeds 255 bytes")
    return name


def normalize_content_type(value: str | None) -> str:
    return (value or "").split(";", 1)[0].strip().lower()


def check_declared(
    policy: DocumentTypePolicy,
    tenant_id: str | None,
    raw_name: str | None,
    declared_content_type: str | None,
    size: int | None,
) -> DeclaredFile:
    """L1: name, extension, declared MIME type and size against the policy."""
    name = sanitize_filename(raw_name)
    stem, dot, extension = name.rpartition(".")
    extension = extension.lower()
    if not dot or not stem:
        raise DocumentRejected(ErrorCode.TYPE_NOT_ALLOWED, "File has no extension")
    inner = stem.rpartition(".")[2].lower() if "." in stem else ""
    if inner in EXECUTABLE_EXTENSIONS:
        raise DocumentRejected(ErrorCode.TYPE_NOT_ALLOWED, f"Suspicious double extension '.{inner}.{extension}'")
    rule = policy.rule_for_extension(extension, tenant_id)
    if rule is None:
        raise DocumentRejected(ErrorCode.TYPE_NOT_ALLOWED, f"File type '.{extension}' is not accepted")
    content_type = normalize_content_type(declared_content_type)
    if content_type not in GENERIC_CONTENT_TYPES and content_type not in rule.mime_types:
        raise DocumentRejected(
            ErrorCode.CONTENT_TYPE_MISMATCH, f"Content type '{content_type}' does not match '.{extension}'"
        )
    if size is not None:
        if size <= 0:
            raise DocumentRejected(ErrorCode.EMPTY_FILE, "File is empty")
        if size > rule.max_size_bytes:
            raise DocumentRejected(
                ErrorCode.FILE_TOO_LARGE, f"File exceeds the {rule.max_size_mb} MB limit for '{rule.type_id}'"
            )
    return DeclaredFile(file_name=name, extension=extension, rule=rule)


def check_magic(rule: DocumentTypeRule, head: bytes, candidates: Iterable[DocumentTypeRule] = ()) -> None:
    """L3: the leading bytes must match the configured signatures of the declared type."""
    if rule.matches_magic(head):
        return
    detected = next((r.type_id for r in candidates if r.type_id != rule.type_id and r.matches_magic(head)), None)
    hint = f"; content looks like '{detected}'" if detected else ""
    raise DocumentRejected(ErrorCode.CONTENT_MISMATCH, f"File content is not a valid '{rule.type_id}' document{hint}")


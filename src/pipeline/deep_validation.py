"""Layer L4: structural validation of container formats (PDF, Office Open XML)."""
from __future__ import annotations

import zipfile
from typing import Any

from pypdf import PdfReader

from docsvc_common.errors import DocumentRejected, ErrorCode
from docsvc_common.policy import DocumentTypeRule

MB = 1024 * 1024
_ACTIVE_ACTIONS = frozenset({"/JavaScript", "/Launch"})


def validate_file(rule: DocumentTypeRule, path: str) -> None:
    if rule.deep_validator == "pdf":
        _validate_pdf(path, rule.rules)
    elif rule.deep_validator == "ooxml":
        _validate_ooxml(path, rule.rules)


# --- PDF --------------------------------------------------------------------------------
def _resolve(obj: Any) -> Any:
    return obj.get_object() if hasattr(obj, "get_object") else obj


def _has_name_tree(root: Any, name: str) -> bool:
    names = _resolve(root.get("/Names"))
    return names is not None and name in names


def _action(obj: Any) -> str | None:
    action = _resolve(obj)
    if hasattr(action, "get") and action.get("/S") is not None:
        return str(action.get("/S"))
    return None


def _pdf_active_content(reader: PdfReader, root: Any) -> str | None:
    if _has_name_tree(root, "/JavaScript"):
        return "document-level JavaScript"
    if _action(root.get("/OpenAction")) in _ACTIVE_ACTIONS:
        return "OpenAction"
    if "/AA" in root:
        return "document additional actions"
    acroform = _resolve(root.get("/AcroForm"))
    if acroform is not None and "/XFA" in acroform:
        return "XFA form"
    for number, page in enumerate(reader.pages, start=1):
        if "/AA" in page:
            return f"page {number} additional actions"
        for annotation in _resolve(page.get("/Annots")) or []:
            annotation = _resolve(annotation)
            if _action(annotation.get("/A")) in _ACTIVE_ACTIONS or "/AA" in annotation:
                return f"annotation action on page {number}"
    return None


def _validate_pdf(path: str, rules: dict[str, Any]) -> None:
    try:
        reader = PdfReader(path, strict=False)
        if reader.is_encrypted:
            if not rules.get("allowEncrypted", False):
                raise DocumentRejected(ErrorCode.ENCRYPTED_NOT_ALLOWED,
                                       "Password-protected or encrypted PDFs are not accepted")
            return
        root = _resolve(reader.trailer["/Root"])
        if not rules.get("allowJavaScript", False) and (finding := _pdf_active_content(reader, root)):
            raise DocumentRejected(ErrorCode.ACTIVE_CONTENT_NOT_ALLOWED, f"PDF contains active content: {finding}")
        if not rules.get("allowEmbeddedFiles", False) and _has_name_tree(root, "/EmbeddedFiles"):
            raise DocumentRejected(ErrorCode.ACTIVE_CONTENT_NOT_ALLOWED, "PDF contains embedded files")
        if len(reader.pages) == 0:
            raise DocumentRejected(ErrorCode.CORRUPT_FILE, "PDF has no pages")
    except DocumentRejected:
        raise
    except Exception as exc:  # pypdf raises many error types on malformed input
        raise DocumentRejected(ErrorCode.CORRUPT_FILE, "PDF structure could not be parsed") from exc


# --- Office Open XML (docx/xlsx/pptx) ----------------------------------------------------
def _validate_ooxml(path: str, rules: dict[str, Any]) -> None:
    max_entries = int(rules.get("maxEntries", 10_000))
    max_total = int(rules.get("maxUncompressedMb", 1024)) * MB
    max_ratio = float(rules.get("maxCompressionRatio", 100))
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise DocumentRejected(ErrorCode.CORRUPT_FILE, "Not a readable Office Open XML package") from exc

    if len(entries) > max_entries:
        raise DocumentRejected(ErrorCode.ARCHIVE_LIMITS_EXCEEDED, f"Package has more than {max_entries} entries")
    total = 0
    for entry in entries:
        name = entry.filename
        if name.startswith("/") or "\\" in name or ".." in name.split("/"):
            raise DocumentRejected(ErrorCode.ARCHIVE_LIMITS_EXCEEDED, "Package contains unsafe entry paths")
        if entry.flag_bits & 0x1:
            raise DocumentRejected(ErrorCode.ENCRYPTED_NOT_ALLOWED, "Package contains encrypted entries")
        total += entry.file_size
        if entry.file_size > MB and entry.file_size / max(entry.compress_size, 1) > max_ratio:
            raise DocumentRejected(ErrorCode.ARCHIVE_LIMITS_EXCEEDED, "Suspicious compression ratio (zip bomb)")
    if total > max_total:
        raise DocumentRejected(ErrorCode.ARCHIVE_LIMITS_EXCEEDED, "Uncompressed size exceeds the limit")

    names = {e.filename for e in entries}
    lowered = {n.lower() for n in names}
    if "[Content_Types].xml" not in names:
        raise DocumentRejected(ErrorCode.CONTENT_MISMATCH, "Not a valid Office Open XML package")
    if missing := [e for e in rules.get("requiredEntries", []) if e not in names]:
        raise DocumentRejected(ErrorCode.CONTENT_MISMATCH, f"Package is not of the declared type (missing {missing[0]})")
    if not rules.get("allowMacros", False) and any(n.endswith("vbaproject.bin") for n in lowered):
        raise DocumentRejected(ErrorCode.MACROS_NOT_ALLOWED, "Documents with macros are not accepted")
    if not rules.get("allowEmbeddedObjects", True) and any("/embeddings/" in n or "/activex/" in n for n in lowered):
        raise DocumentRejected(ErrorCode.ACTIVE_CONTENT_NOT_ALLOWED, "Embedded objects are not accepted")


from datetime import date

import pytest

from docsvc_common.errors import DocumentRejected, ErrorCode
from docsvc_common.keys import document_id_from_quarantine_key, document_key, owner_segment
from docsvc_common.validation import check_declared, check_magic, sanitize_filename

PNG = bytes.fromhex("89504E470D0A1A0A") + b"\0" * 16


def _code(fn, *args) -> ErrorCode:
    with pytest.raises(DocumentRejected) as exc:
        fn(*args)
    return exc.value.code


@pytest.mark.parametrize("raw, expected", [
    ("report.pdf", "report.pdf"),
    ("C:\\Users\\me\\report.pdf", "report.pdf"),
    ("../../etc/report.pdf", "report.pdf"),
    ("  .hidden.pdf. ", "hidden.pdf"),
])
def test_sanitize_filename(raw, expected):
    assert sanitize_filename(raw) == expected


def test_bidi_override_cannot_disguise_executable(policy):
    # Rendered as "invoiceexe.pdf", really "invoice<RLO>fdp.exe"
    assert _code(check_declared, policy, None, "invoice\u202efdp.exe", None, 10) is ErrorCode.TYPE_NOT_ALLOWED


def test_double_extension_rejected(policy):
    assert _code(check_declared, policy, None, "invoice.exe.pdf", None, 10) is ErrorCode.TYPE_NOT_ALLOWED


def test_declared_checks(policy):
    assert check_declared(policy, None, "Scan.PDF", "application/pdf; charset=binary", 10).rule.type_id == "pdf"
    assert check_declared(policy, None, "a.pdf", "application/octet-stream", 10).rule.type_id == "pdf"
    assert _code(check_declared, policy, None, "a.pdf", "image/png", 10) is ErrorCode.CONTENT_TYPE_MISMATCH
    assert _code(check_declared, policy, None, "a.png", None, 51 * 1024 * 1024) is ErrorCode.FILE_TOO_LARGE
    assert _code(check_declared, policy, None, "a.svg", None, 10) is ErrorCode.TYPE_NOT_ALLOWED
    assert _code(check_declared, policy, None, "a.pdf", None, 0) is ErrorCode.EMPTY_FILE


def test_tenant_override_restricts_types(policy):
    assert _code(check_declared, policy, "acme", "a.docx", None, 10) is ErrorCode.TYPE_NOT_ALLOWED
    assert check_declared(policy, "acme", "a.pdf", None, 10).rule.type_id == "pdf"


def test_magic_mismatch_names_detected_type(policy):
    pdf_rule = policy.rule_by_id("pdf", None)
    with pytest.raises(DocumentRejected) as exc:
        check_magic(pdf_rule, PNG, policy.allowed_types)
    assert exc.value.code is ErrorCode.CONTENT_MISMATCH and "png" in exc.value.message
    check_magic(policy.rule_by_id("png", None), PNG)


def test_key_layout():
    doc_id = "01J9ZK6Q4A0S2H7N3W9P1F8G5K"
    key = document_key("7f3c9a2e-1111-2222-3333-444455556666", date(2025, 1, 5), doc_id, "pdf")
    assert key == f"users/7f3c9a2e-1111-2222-3333-444455556666/2025/01/05/{doc_id}.pdf"
    assert owner_segment("auth0|123").startswith("h-")
    assert document_id_from_quarantine_key(f"incoming/u1/{doc_id}") == doc_id
    with pytest.raises(ValueError):
        document_id_from_quarantine_key("incoming/u1/../x")


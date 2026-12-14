import zipfile

import pytest
from pypdf import PdfWriter

from docsvc_common.errors import DocumentRejected, ErrorCode
from pipeline.deep_validation import validate_file

MB = 1024 * 1024


def _ooxml(path, main_part="word/document.xml", extra=()):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(main_part, "<document/>")
        for name, data in extra:
            archive.writestr(name, data)
    return str(path)


def _pdf(path, *, javascript=None, password=None):
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    if javascript:
        writer.add_js(javascript)
    if password:
        writer.encrypt(password)
    writer.write(path)
    return str(path)


def _code(rule, path) -> ErrorCode:
    with pytest.raises(DocumentRejected) as exc:
        validate_file(rule, path)
    return exc.value.code


def test_valid_documents(policy, tmp_path):
    validate_file(policy.rule_by_id("docx", None), _ooxml(tmp_path / "a.docx"))
    validate_file(policy.rule_by_id("pdf", None), _pdf(tmp_path / "a.pdf"))


def test_docx_with_macros_rejected(policy, tmp_path):
    path = _ooxml(tmp_path / "m.docx", extra=[("word/vbaProject.bin", b"x")])
    assert _code(policy.rule_by_id("docx", None), path) is ErrorCode.MACROS_NOT_ALLOWED


def test_xlsx_renamed_to_docx_rejected(policy, tmp_path):
    path = _ooxml(tmp_path / "x.docx", main_part="xl/workbook.xml")
    assert _code(policy.rule_by_id("docx", None), path) is ErrorCode.CONTENT_MISMATCH


def test_zip_bomb_rejected(policy, tmp_path):
    path = _ooxml(tmp_path / "b.docx", extra=[("word/media/big.bin", b"\0" * (5 * MB))])
    assert _code(policy.rule_by_id("docx", None), path) is ErrorCode.ARCHIVE_LIMITS_EXCEEDED


def test_pdf_with_javascript_rejected(policy, tmp_path):
    path = _pdf(tmp_path / "js.pdf", javascript="app.alert('hi');")
    assert _code(policy.rule_by_id("pdf", None), path) is ErrorCode.ACTIVE_CONTENT_NOT_ALLOWED


def test_encrypted_pdf_rejected(policy, tmp_path):
    path = _pdf(tmp_path / "enc.pdf", password="secret")
    assert _code(policy.rule_by_id("pdf", None), path) is ErrorCode.ENCRYPTED_NOT_ALLOWED


def test_garbage_pdf_rejected(policy, tmp_path):
    path = tmp_path / "bad.pdf"
    path.write_bytes(b"%PDF-1.7\n" + b"\x00garbage" * 100)
    assert _code(policy.rule_by_id("pdf", None), str(path)) is ErrorCode.CORRUPT_FILE


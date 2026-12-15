"""Phase 7 M1: file names, content-based type detection and the content checks.

These call analysis.analyse directly (in this process) so they are fast and
can lower limits; test_documents_api.py covers the same checks through the
separate checking process.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.models import document as doc
from backend.app.services.documents import analysis, detect, ole2
from backend.tests import document_helpers as h


def check(tmp_path: Path, data: bytes, expected: str) -> dict:
    path = tmp_path / "upload.part"
    path.write_bytes(data)
    return analysis.analyse(str(path), expected)


def refused(tmp_path: Path, data: bytes, expected: str) -> str:
    result = check(tmp_path, data, expected)
    assert result["ok"] is False, result
    assert "upload" not in result["message"]  # never echoes paths or names
    return str(result["code"])


# --- names ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("report.pdf", "report.pdf"),
        ("C:\\Users\\Ama\\Desktop\\CV final.docx", "CV final.docx"),
        ("../../etc/passwd.txt", "passwd.txt"),
        ("cv\u202efdp.exe", "cvfdp.exe"),  # right-to-left override removed
        ("  two   spaces .pdf ", "two spaces .pdf"),
        ("trailing dots.pdf...", "trailing dots.pdf"),
        ("tab\tand\nnewline.pdf", "tab and newline.pdf"),
    ],
)
def test_names_are_cleaned(raw: str, clean: str) -> None:
    assert detect.clean_name(raw) == clean


@pytest.mark.parametrize("raw", ["", "   ", "\u202e", "folder/", "x" * 256 + ".pdf"])
def test_unusable_names_are_refused(raw: str) -> None:
    with pytest.raises(detect.FileNameError) as raised:
        detect.clean_name(raw)
    assert raised.value.code == "invalid_file_name"


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("a.PDF", doc.PDF),
        ("photo.JPG", doc.JPEG),
        ("photo.jpeg", doc.JPEG),
        ("scan.png", doc.PNG),
        ("letter.docx", doc.DOCX),
        ("sums.xlsx", doc.XLSX),
        ("talk.pptx", doc.PPTX),
        ("old.doc", doc.DOC),
        ("old.xls", doc.XLS),
        ("old.ppt", doc.PPT),
        ("notes.rtf", doc.RTF),
        ("notes.txt", doc.TXT),
    ],
)
def test_supported_extensions(name: str, kind: str) -> None:
    assert detect.expected_type(name) == kind


@pytest.mark.parametrize("name", ["setup.exe", "macro.docm", "book.xlsm", "deck.pptm", "page.html", "a.zip", "noext", ".pdf"])
def test_other_extensions_are_refused_by_name(name: str) -> None:
    with pytest.raises(detect.FileNameError) as raised:
        detect.expected_type(name)
    assert raised.value.code == "unsupported_type"


# --- accepted files ------------------------------------------------------------------------------


def test_pdf_page_count_and_sizes(tmp_path: Path) -> None:
    result = check(tmp_path, h.pdf_bytes(3), doc.PDF)
    assert result == {
        "ok": True,
        "type": "pdf",
        "page_count": 3,
        "analysis": {
            "page_sizes": [
                {"width_mm": 210, "height_mm": 297, "pages": 2},
                {"width_mm": 297, "height_mm": 210, "pages": 1},
            ],
            "repaired": False,
        },
    }


@pytest.mark.parametrize(("data", "kind"), [(h.png_bytes(40, 30), doc.PNG), (h.jpeg_bytes(40, 30), doc.JPEG)])
def test_images_report_their_size(tmp_path: Path, data: bytes, kind: str) -> None:
    result = check(tmp_path, data, kind)
    assert result["ok"] and result["type"] == kind and result["page_count"] is None
    assert (result["analysis"]["width_px"], result["analysis"]["height_px"]) == (40, 30)


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pptx"])
def test_office_open_xml_files(tmp_path: Path, kind: str) -> None:
    result = check(tmp_path, h.ooxml_bytes(kind), kind)
    assert result["ok"] and result["type"] == kind


def test_web_hyperlinks_are_allowed(tmp_path: Path) -> None:
    data = h.ooxml_bytes("docx", part_rels=h.external_rel("hyperlink", "https://example.invalid/"))
    assert check(tmp_path, data, doc.DOCX)["ok"]


@pytest.mark.parametrize(
    ("data", "kind"),
    [(h.doc_file(), doc.DOC), (h.xls_file(), doc.XLS), (h.ppt_file(), doc.PPT)],
)
def test_older_office_files(tmp_path: Path, data: bytes, kind: str) -> None:
    result = check(tmp_path, data, kind)
    assert result["ok"] and result["type"] == kind


def test_small_word_stream_is_read_from_the_mini_stream(tmp_path: Path) -> None:
    data = h.compound_file(h.stream("WordDocument", h.word_fib(size=200)))
    assert check(tmp_path, data, doc.DOC)["ok"]
    assert refused(tmp_path, h.compound_file(h.stream("WordDocument", h.word_fib(encrypted=True, size=200))), doc.DOC) == (
        "encrypted_file"
    )


def test_rtf(tmp_path: Path) -> None:
    assert check(tmp_path, rb"{\rtf1\ansi Hello \b bold\b0 .}", doc.RTF)["ok"]


@pytest.mark.parametrize(
    ("data", "encoding"),
    [
        ("Hello\nw\u00f6rld\n".encode(), "utf-8"),
        ("\ufeffwith BOM\n".encode(), "utf-8"),
        ("caf\u00e9\r\n".encode("cp1252"), "windows-1252"),
        ("Unicode\n".encode("utf-16"), "utf-16"),
        (b"page one\fpage two\tend\x1a", "utf-8"),
    ],
)
def test_text_encodings(tmp_path: Path, data: bytes, encoding: str) -> None:
    result = check(tmp_path, data, doc.TXT)
    assert result["ok"] and result["analysis"]["encoding"] == encoding


# --- disguised files ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "claimed"),
    [
        (b"MZ\x90\x00" + b"\x00" * 200, doc.PDF),  # a Windows program renamed .pdf
        (b"MZ\x90\x00" + b"\x00" * 200, doc.TXT),
        (h.pdf_bytes(), doc.DOCX),
        (h.pdf_bytes(), doc.TXT),
        (h.png_bytes(), doc.JPEG),
        (h.jpeg_bytes(), doc.PNG),
        (h.ooxml_bytes("docx"), doc.XLSX),
        (h.ooxml_bytes("pptx"), doc.DOCX),
        (h.ooxml_bytes("docx"), doc.DOC),
        (h.doc_file(), doc.DOCX),
        (h.ppt_file(), doc.DOC),
        (h.xls_file(), doc.PPT),
        (rb"{\rtf1 hi}", doc.DOC),  # Word can save RTF named .doc; staff must rename it
        (b"%PDF-1.7 but really text", doc.TXT),
        (b"<html><script>alert(1)</script></html>", doc.PDF),
    ],
)
def test_content_must_match_the_name(tmp_path: Path, data: bytes, claimed: str) -> None:
    assert refused(tmp_path, data, claimed) == "type_mismatch"


def test_zip_that_is_not_an_office_file(tmp_path: Path) -> None:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")  # e.g. a Java program
    assert refused(tmp_path, buffer.getvalue(), doc.DOCX) == "type_mismatch"


def test_compound_file_that_is_not_an_office_document(tmp_path: Path) -> None:
    # e.g. a Windows installer (.msi) is also a compound file
    data = h.compound_file(h.stream("SummaryInformation", b"x" * 300))
    assert refused(tmp_path, data, doc.DOC) == "type_mismatch"


# --- dangerous, damaged and protected files --------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "claimed", "code"),
    [
        (h.ooxml_bytes("docx", main_type=h.DOCM_MAIN), doc.DOCX, "macros_not_allowed"),
        (
            h.ooxml_bytes("xlsx", main_type="application/vnd.ms-excel.sheet.macroEnabled.main+xml"),
            doc.XLSX,
            "macros_not_allowed",
        ),
        (h.ooxml_bytes("docx", extra={"word/vbaProject.bin": b"\x00"}), doc.DOCX, "macros_not_allowed"),
        (h.ooxml_bytes("pptx", extra={"ppt/embeddings/inner.docm": b"\x00"}), doc.PPTX, "macros_not_allowed"),
        (h.ooxml_bytes("docx", extra={"word/activeX/activeX1.xml": b"<a/>"}), doc.DOCX, "dangerous_content"),
        (h.ooxml_bytes("docx", part_rels=h.external_rel("attachedTemplate")), doc.DOCX, "dangerous_content"),
        (h.ooxml_bytes("docx", part_rels=h.external_rel("oleObject", "\\\\server\\share\\x")), doc.DOCX, "dangerous_content"),
        (h.ooxml_bytes("docx", part_rels=h.external_rel("image")), doc.DOCX, "dangerous_content"),
        (
            h.ooxml_bytes("docx", content_types_prefix='<!DOCTYPE t [<!ENTITY a "aaaa">]>'),
            doc.DOCX,
            "dangerous_content",
        ),
        (h.zip_bomb_docx(40), doc.DOCX, "zip_bomb"),
        (h.encrypted_entry_zip(), doc.DOCX, "encrypted_file"),
        (
            h.compound_file(h.stream("EncryptionInfo", b"x" * 200), h.stream("EncryptedPackage", b"y" * 5000)),
            doc.DOCX,
            "encrypted_file",
        ),
        (
            h.compound_file(
                h.stream("WordDocument", h.word_fib()), h.storage("Macros", h.storage("VBA", h.stream("dir", b"x" * 10)))
            ),
            doc.DOC,
            "macros_not_allowed",
        ),
        (
            h.compound_file(h.stream("Workbook", h.workbook_stream()), h.storage("_VBA_PROJECT_CUR")),
            doc.XLS,
            "macros_not_allowed",
        ),
        (h.xls_file(sheet_kinds=(0, 1)), doc.XLS, "macros_not_allowed"),  # Excel 4.0 macro sheet
        (h.xls_file(sheet_kinds=(6,)), doc.XLS, "macros_not_allowed"),
        (h.doc_file(encrypted=True), doc.DOC, "encrypted_file"),
        (h.xls_file(encrypted=True), doc.XLS, "encrypted_file"),
        (h.compound_file(h.stream("WordDocument", h.word_fib()), loop_fat=True), doc.DOC, "damaged_file"),
        (h.doc_file()[:600], doc.DOC, "damaged_file"),
        (rb"{\rtf1 {\object\objemb{\*\objdata 01050000}}}", doc.RTF, "dangerous_content"),
        (rb"{\rtf1{\*\template http://example.invalid/a.dot} hi}", doc.RTF, "dangerous_content"),
        (rb"{\rtf1 unfinished", doc.RTF, "damaged_file"),
        (h.encrypted_pdf_bytes(), doc.PDF, "encrypted_file"),
        (h.zero_page_pdf_bytes(), doc.PDF, "no_pages"),
        (b"%PDF-1.7\n" + b"\x00garbage" * 50, doc.PDF, "damaged_file"),
        (h.huge_png_header(), doc.PNG, "image_too_large"),
        (h.png_bytes(400, 300)[:200], doc.PNG, "damaged_file"),
        (h.jpeg_bytes(400, 300)[:300], doc.JPEG, "damaged_file"),
        (b"abc\x00def", doc.TXT, "not_text"),
        (b"bell\x07", doc.TXT, "not_text"),
        (b"\xff\xfe" + b"\x00\xd8", doc.TXT, "not_text"),  # broken UTF-16
        (b" \r\n\t ", doc.TXT, "empty_file"),
        (b"", doc.PDF, "empty_file"),
    ],
)
def test_refused(tmp_path: Path, data: bytes, claimed: str, code: str) -> None:
    assert refused(tmp_path, data, claimed) == code


def test_zip_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analysis, "ZIP_MAX_ENTRIES", 3)
    assert refused(tmp_path, h.ooxml_bytes("docx", extra={"a.xml": b"<a/>"}), doc.DOCX) == "zip_bomb"
    monkeypatch.setattr(analysis, "ZIP_MAX_ENTRIES", 10_000)
    monkeypatch.setattr(analysis, "ZIP_MAX_UNPACKED_BYTES", 500)
    assert refused(tmp_path, h.ooxml_bytes("docx"), doc.DOCX) == "zip_bomb"


def test_image_pixel_limit_is_checked_before_decoding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analysis, "MAX_IMAGE_PIXELS", 40 * 30 - 1)
    assert refused(tmp_path, h.png_bytes(40, 30), doc.PNG) == "image_too_large"
    monkeypatch.setattr(analysis, "MAX_IMAGE_PIXELS", 40 * 30)
    assert check(tmp_path, h.png_bytes(40, 30), doc.PNG)["ok"]


def test_any_parser_failure_is_a_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(path: Path) -> dict:
        raise RuntimeError("parser bug with a secret path C:/Users/x/cv.pdf")

    monkeypatch.setattr(analysis, "_pdf", explode)
    result = check(tmp_path, h.pdf_bytes(), doc.PDF)
    assert result["ok"] is False and result["code"] == "damaged_file"
    assert "cv.pdf" not in result["message"]


# --- the compound-file reader on its own ------------------------------------------------------------


def test_compound_file_reader_lists_entries_and_reads_streams() -> None:
    fib = h.word_fib(size=6000)
    compound = ole2.CompoundFile(
        h.compound_file(h.stream("WordDocument", fib), h.storage("ObjectPool", h.stream("small", b"abc" * 10)))
    )
    assert compound.names_anywhere() == {"Root Entry", "WordDocument", "ObjectPool", "small"}
    assert set(compound.root_children()) == {"WordDocument", "ObjectPool"}
    assert compound.read_stream(compound.root_children()["WordDocument"]) == fib
    small = next(e for e in compound.entries if e.name == "small")
    assert compound.read_stream(small) == b"abc" * 10


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not a compound file",
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",  # signature only
        h.doc_file()[:512],  # header only
        h.compound_file(h.stream("WordDocument", h.word_fib()), loop_fat=True),
    ],
)
def test_compound_file_reader_refuses_broken_files(data: bytes) -> None:
    with pytest.raises(ole2.Ole2Error):
        ole2.CompoundFile(data)


def test_text_that_happens_to_start_like_a_program_is_still_text(tmp_path: Path) -> None:
    assert check(tmp_path, b"MZ Consulting - meeting notes\n", doc.TXT)["ok"]
    assert check(tmp_path, b"#!important notes\n", doc.TXT)["ok"]

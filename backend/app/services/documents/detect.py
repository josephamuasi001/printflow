"""What kind of file is this? Decided from the CONTENT, never trusted from the
name or from what the browser says.

Two steps:

1. ``sniff`` reads the first bytes and recognises a format signature
   ("magic number"): ``%PDF-`` for PDF, ``FF D8 FF`` for JPEG, the PNG
   signature, ``PK`` for ZIP-based Office files, ``D0 CF 11 E0`` for older
   Office files, ``{\\rtf`` for RTF. A file without a signature can only be
   a text file.
2. The full check (backend/app/services/documents/analysis.py, run in a
   separate process) opens the file and confirms the exact type, e.g. that a
   ZIP really is a Word document and not some other ZIP.

The name's extension must AGREE with the detected type: "report.pdf" that is
really a Word file, or a program renamed to ".pdf", is refused.
"""

from __future__ import annotations

import re
import unicodedata

from backend.app.models import document as doc

# Extension -> the only type a file with that extension may contain.
EXTENSION_TYPES: dict[str, str] = {
    "pdf": doc.PDF,
    "jpg": doc.JPEG,
    "jpeg": doc.JPEG,
    "png": doc.PNG,
    "docx": doc.DOCX,
    "xlsx": doc.XLSX,
    "pptx": doc.PPTX,
    "doc": doc.DOC,
    "xls": doc.XLS,
    "ppt": doc.PPT,
    "rtf": doc.RTF,
    "txt": doc.TXT,
}

SUPPORTED_EXTENSIONS_TEXT = "PDF, JPG, PNG, DOC, DOCX, XLS, XLSX, PPT, PPTX, RTF or TXT"

# Signature families found by sniff().
FAMILY_PDF = "pdf"
FAMILY_JPEG = "jpeg"
FAMILY_PNG = "png"
FAMILY_ZIP = "zip"  # docx, xlsx, pptx
FAMILY_OLE2 = "ole2"  # doc, xls, ppt
FAMILY_RTF = "rtf"
FAMILY_NONE = "none"  # no signature: may be text

FAMILY_OF_TYPE: dict[str, str] = {
    doc.PDF: FAMILY_PDF,
    doc.JPEG: FAMILY_JPEG,
    doc.PNG: FAMILY_PNG,
    doc.DOCX: FAMILY_ZIP,
    doc.XLSX: FAMILY_ZIP,
    doc.PPTX: FAMILY_ZIP,
    doc.DOC: FAMILY_OLE2,
    doc.XLS: FAMILY_OLE2,
    doc.PPT: FAMILY_OLE2,
    doc.RTF: FAMILY_RTF,
    doc.TXT: FAMILY_NONE,
}

FAMILY_LABELS = {
    FAMILY_PDF: "a PDF",
    FAMILY_JPEG: "a JPEG image",
    FAMILY_PNG: "a PNG image",
    FAMILY_ZIP: "a ZIP-based file",
    FAMILY_OLE2: "an older Office file",
    FAMILY_RTF: "a Rich Text file",
}

SNIFF_BYTES = 16

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
OLE2_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# Common signatures of things that must never be accepted, recognised only to
# give a clearer message. Everything unrecognised is refused anyway.
_DANGEROUS_SIGNATURES = (
    b"MZ",  # Windows programs (.exe, .dll, .scr)
    b"\x7fELF",
    b"#!",
)


def sniff(head: bytes) -> str:
    """The signature family of a file from its first bytes."""
    if head.startswith(b"%PDF-"):
        return FAMILY_PDF
    if head.startswith(b"\xff\xd8\xff"):
        return FAMILY_JPEG
    if head.startswith(PNG_SIGNATURE):
        return FAMILY_PNG
    if head.startswith(b"PK\x03\x04"):
        return FAMILY_ZIP
    if head.startswith(OLE2_SIGNATURE):
        return FAMILY_OLE2
    if head.startswith(b"{\\rtf"):
        return FAMILY_RTF
    return FAMILY_NONE


def looks_like_a_program(head: bytes) -> bool:
    return head.startswith(_DANGEROUS_SIGNATURES)


# --- file names --------------------------------------------------------------------------------

NAME_MAX_LENGTH = doc.ORIGINAL_NAME_MAX_LENGTH
_SPACES = re.compile(r"\s+")


class FileNameError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def clean_name(raw: str) -> str:
    """The display name to store for an uploaded file.

    Keeps only the last part of a path ("C:\\Users\\Ama\\cv.pdf" -> "cv.pdf"),
    and removes control and invisible formatting characters, including the
    right-to-left override that can make "cv\\u202Efdp.exe" display as
    "cvexe.pdf". The result is only ever shown to staff; it is never used to
    build a path on disk.
    """
    name = unicodedata.normalize("NFC", raw)
    name = re.split(r"[\\/]", name)[-1]
    name = _SPACES.sub(" ", name)  # tabs and line breaks become spaces
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    name = _SPACES.sub(" ", name).strip().rstrip(". ")
    if not name:
        raise FileNameError("invalid_file_name", "The file has no usable name.")
    if len(name) > NAME_MAX_LENGTH:
        raise FileNameError("invalid_file_name", f"The file name is longer than {NAME_MAX_LENGTH} characters.")
    return name


def expected_type(name: str) -> str:
    """The document type that a file with this (cleaned) name must contain."""
    stem, dot, extension = name.rpartition(".")
    if not dot or not stem.strip():
        raise FileNameError(
            "unsupported_type", f"The file name has no extension. Upload a {SUPPORTED_EXTENSIONS_TEXT} file."
        )
    found = EXTENSION_TYPES.get(extension.lower())
    if found is None:
        raise FileNameError(
            "unsupported_type",
            f"This type of file is not accepted. Upload a {SUPPORTED_EXTENSIONS_TEXT} file, "
            "or save it as PDF first.",
        )
    return found

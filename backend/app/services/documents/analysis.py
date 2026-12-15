"""Full content checks of one uploaded file.

Runs INSIDE a separate, short-lived process (see isolation.py): parsing an
untrusted file is the riskiest thing PrintFlow does, so a file that crashes
or hangs a parser only takes that process down, never the backend.

``analyse(path, expected_type)`` returns a plain dict:

    {"ok": True, "type": "pdf", "page_count": 3, "analysis": {...}}
    {"ok": False, "code": "macros_not_allowed", "message": "..."}

Messages are written for staff and never contain the file's name or
content. What is checked, per type:

- PDF          opens with PyMuPDF; refuses password-protected, damaged and
               page-less files; records page count and page sizes (mm).
- JPEG, PNG    reads the size from the header first and refuses huge
               images before decoding ("decompression bombs"), then decodes
               the whole image to prove it is not damaged.
- DOCX/XLSX/   a ZIP checked with Python's own ``zipfile``: entry count,
  PPTX         total unpacked size and compression ratio are capped (ZIP
               bombs), encrypted entries refused, every entry's checksum
               verified; the content types must say Word / Excel /
               PowerPoint; macro-enabled content, macro projects, ActiveX
               controls and links to outside content (remote templates,
               remote objects) are refused. Only web hyperlinks may point
               outside the file.
- DOC/XLS/PPT  the compound-file directory (ole2.py): the main stream must
               match the type; macro storages, encrypted files and Excel 4
               macro sheets are refused.
- RTF          refuses embedded objects (\\object, \\objdata...) and remote
               templates, the usual ways RTF files carry attacks.
- TXT          UTF-8, UTF-16 (with a byte order mark) or Windows-1252 text,
               without binary control characters.
"""

from __future__ import annotations

import re
import struct
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from backend.app.models import document as doc
from backend.app.services.documents import detect, ole2

Result = dict[str, Any]

# --- limits (technical safety limits, not business rules) --------------------------------------

MAX_IMAGE_PIXELS = 100_000_000  # e.g. an A3 page scanned at 600 dpi is ~70 million
MAX_IMAGE_SIDE = 30_000
ZIP_MAX_ENTRIES = 10_000
ZIP_MAX_UNPACKED_BYTES = 1024 * 1024 * 1024  # 1 GiB
ZIP_MAX_RATIO = 200  # Office XML compresses ~5-20x; bombs compress 1000x+
ZIP_RATIO_CHECK_FROM = 1024 * 1024  # only judge the ratio of entries over 1 MiB
XML_PART_MAX_BYTES = 20 * 1024 * 1024
MAX_PAGE_SIZE_GROUPS = 50

POINTS_PER_INCH = 72
MM_PER_INCH = 25.4


class Refused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _damaged(what: str = "file") -> Refused:
    return Refused("damaged_file", f"The {what} is damaged or incomplete and cannot be used.")


def _encrypted() -> Refused:
    return Refused(
        "encrypted_file", "The file is password-protected. Ask the customer for a copy without a password."
    )


def _macros() -> Refused:
    return Refused(
        "macros_not_allowed",
        "The file contains macros, which can run programs, so it is not accepted. "
        "Ask the customer to save it without macros (e.g. as .docx, .xlsx or .pptx) or as PDF.",
    )


def _dangerous(what: str) -> Refused:
    return Refused("dangerous_content", f"The file is not accepted because it contains {what}. Ask for a PDF.")


def _ok(kind: str, page_count: int | None = None, **analysis: Any) -> Result:
    return {"ok": True, "type": kind, "page_count": page_count, "analysis": analysis}


# --- entry point -------------------------------------------------------------------------------


def analyse(path: str, expected_type: str) -> Result:
    try:
        return _analyse(Path(path), expected_type)
    except Refused as refused:
        return {"ok": False, "code": refused.code, "message": refused.message}
    except MemoryError:
        return {"ok": False, "code": "damaged_file", "message": "The file is too complex to check safely."}
    except Exception:  # noqa: BLE001 - any parser failure means "cannot be trusted"
        return {"ok": False, "code": "damaged_file", "message": "The file is damaged or incomplete and cannot be used."}


def _analyse(path: Path, expected_type: str) -> Result:
    with path.open("rb") as handle:
        head = handle.read(detect.SNIFF_BYTES)
    if not head:
        raise Refused("empty_file", "The file is empty.")
    family = detect.sniff(head)
    wanted_family = detect.FAMILY_OF_TYPE[expected_type]
    if family != wanted_family:
        if wanted_family == detect.FAMILY_ZIP and family == detect.FAMILY_OLE2:
            _refuse_if_encrypted_package(path)
        raise _mismatch(expected_type, family, head)

    if expected_type == doc.PDF:
        return _pdf(path)
    if expected_type in (doc.JPEG, doc.PNG):
        return _image(path, expected_type)
    if expected_type in (doc.DOCX, doc.XLSX, doc.PPTX):
        return _ooxml(path, expected_type)
    if expected_type in (doc.DOC, doc.XLS, doc.PPT):
        return _ole2(path, expected_type)
    if expected_type == doc.RTF:
        return _rtf(path)
    return _text(path)


def _mismatch(expected_type: str, family: str, head: bytes) -> Refused:
    label = doc.TYPE_LABELS[expected_type]
    if detect.looks_like_a_program(head) or family == detect.FAMILY_NONE:
        found = "not a document PrintFlow accepts"
    else:
        found = detect.FAMILY_LABELS[family]
    return Refused(
        "type_mismatch",
        f"The file's name says it is a {label}, but its content is {found}. "
        "Check the file, or ask the customer to save it again.",
    )


# --- PDF ---------------------------------------------------------------------------------------


def _quiet_pymupdf() -> Any:
    import pymupdf  # noqa: PLC0415 - imported only inside the checking process

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    return pymupdf


def _mm(points: float) -> int:
    return int(round(points * MM_PER_INCH / POINTS_PER_INCH))


def _pdf(path: Path) -> Result:
    pymupdf = _quiet_pymupdf()
    try:
        document = pymupdf.open(path, filetype="pdf")
    except Exception as error:  # noqa: BLE001
        raise _damaged("PDF") from error
    with document:
        if document.needs_pass:
            raise _encrypted()
        if not document.is_pdf:
            raise _damaged("PDF")
        count = document.page_count
        if count < 1:
            raise Refused("no_pages", "The PDF has no pages.")
        sizes: Counter[tuple[int, int]] = Counter()
        for number in range(count):
            rect = document.load_page(number).rect
            width, height = _mm(rect.width), _mm(rect.height)
            if width < 1 or height < 1:
                raise _damaged("PDF")
            sizes[(width, height)] += 1
        repaired = bool(document.is_repaired)
    groups = [{"width_mm": w, "height_mm": h, "pages": n} for (w, h), n in sizes.most_common(MAX_PAGE_SIZE_GROUPS)]
    return _ok(doc.PDF, count, page_sizes=groups, repaired=repaired)


# --- images ------------------------------------------------------------------------------------

_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[12:16] != b"IHDR":
        raise _damaged("image")
    return struct.unpack(">II", data[16:24])


def _jpeg_size(data: bytes) -> tuple[int, int]:
    """Width and height from the main image's frame header. The image must
    also END (marker FF D9) after that header: MuPDF quietly fills in a
    truncated JPEG, so completeness is checked here. (A thumbnail inside the
    file's metadata comes before the frame header and does not count.)"""
    position = 2
    while position + 4 <= len(data):
        if data[position] != 0xFF:
            raise _damaged("image")
        marker = data[position + 1]
        if marker == 0xFF:  # fill byte
            position += 1
            continue
        if marker in (0x01, *range(0xD0, 0xD8)):  # markers without a length
            position += 2
            continue
        if marker == 0xD9:
            break
        length = struct.unpack(">H", data[position + 2 : position + 4])[0]
        if length < 2:
            raise _damaged("image")
        if marker in _JPEG_SOF:
            if position + 9 > len(data):
                break
            height, width = struct.unpack(">HH", data[position + 5 : position + 9])
            if data.rfind(b"\xff\xd9") < position:
                raise _damaged("image")
            return width, height
        position += 2 + length
    raise _damaged("image")


def _image(path: Path, kind: str) -> Result:
    data = path.read_bytes()
    width, height = _png_size(data) if kind == doc.PNG else _jpeg_size(data)
    if width < 1 or height < 1:
        raise _damaged("image")
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
        raise Refused(
            "image_too_large",
            f"The image is too large ({width} x {height} pixels). Ask the customer for a smaller copy.",
        )
    pymupdf = _quiet_pymupdf()
    try:
        pixmap = pymupdf.Pixmap(str(path))  # decodes every pixel: proves the image is complete
    except Exception as error:  # noqa: BLE001
        raise _damaged("image") from error
    if (pixmap.width, pixmap.height) != (width, height):
        raise _damaged("image")
    return _ok(kind, None, width_px=width, height_px=height, dpi_x=int(pixmap.xres), dpi_y=int(pixmap.yres))


# --- Office Open XML (docx, xlsx, pptx) ---------------------------------------------------------

_MAIN_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml": doc.DOCX,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml": doc.XLSX,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml": doc.PPTX,
}
_MACRO_EXTENSIONS = (".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".xlsb", ".pptm", ".potm", ".ppsm", ".ppam")
_CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _parse_xml(data: bytes) -> ElementTree.Element:
    # A DTD can define entities that expand enormously ("billion laughs") or
    # point at outside files. Office parts never contain one.
    lowered = data[:4096].lower()
    if b"<!doctype" in lowered or b"<!entity" in data.lower():
        raise _dangerous("unexpected XML definitions")
    return ElementTree.fromstring(data)


def _read_part(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    if info.file_size > XML_PART_MAX_BYTES:
        raise Refused("zip_bomb", "A part of the file is unusually large, so it is not accepted.")
    return archive.read(info)


def _ooxml(path: Path, expected: str) -> Result:
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError) as error:
        raise _damaged() from error
    with archive:
        infos = archive.infolist()
        if not infos or len(infos) > ZIP_MAX_ENTRIES:
            raise Refused("zip_bomb", "The file has an unsafe number of parts, so it is not accepted.")
        total = 0
        seen: set[str] = set()
        for info in infos:
            name = info.filename.lower()
            if name in seen:
                raise _damaged()
            seen.add(name)
            if info.flag_bits & 0x1:
                raise _encrypted()
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise _damaged()
            total += info.file_size
            if info.file_size > ZIP_RATIO_CHECK_FROM and info.file_size > ZIP_MAX_RATIO * max(info.compress_size, 1):
                raise Refused("zip_bomb", "The file unpacks to an unsafe size, so it is not accepted.")
            if name.endswith("vbaproject.bin") or name.endswith("vbadata.xml") or name.endswith(_MACRO_EXTENSIONS):
                raise _macros()
            if "/activex/" in f"/{name}":
                raise _dangerous("ActiveX controls")
        if total > ZIP_MAX_UNPACKED_BYTES:
            raise Refused("zip_bomb", "The file unpacks to an unsafe size, so it is not accepted.")

        by_name = {info.filename: info for info in infos}
        content_types = by_name.get("[Content_Types].xml")
        if content_types is None:
            raise _mismatch(expected, detect.FAMILY_ZIP, b"PK")
        found: set[str] = set()
        for element in _parse_xml(_read_part(archive, content_types)).iter():
            if element.tag in (f"{_CT}Override", f"{_CT}Default"):
                value = (element.get("ContentType") or "").strip().lower()
                if "macroenabled" in value or "vbaproject" in value:
                    raise _macros()
                if value in _MAIN_TYPES:
                    found.add(_MAIN_TYPES[value])
        if found != {expected}:
            if found:
                other = sorted(found)[0]
                raise Refused(
                    "type_mismatch",
                    f"The file's name says it is a {doc.TYPE_LABELS[expected]}, "
                    f"but its content is a {doc.TYPE_LABELS[other]}. Check the file, or rename it.",
                )
            raise Refused(
                "type_mismatch",
                f"The file's name says it is a {doc.TYPE_LABELS[expected]}, but its content is not. "
                "Check the file, or ask the customer to save it again.",
            )

        for info in infos:
            if info.filename.lower().endswith(".rels"):
                for element in _parse_xml(_read_part(archive, info)).iter(f"{_REL}Relationship"):
                    if (element.get("TargetMode") or "").lower() == "external":
                        kind = (element.get("Type") or "").rsplit("/", 1)[-1].lower()
                        if kind != "hyperlink":
                            raise _dangerous("links to content outside the file (such as a remote template)")

        try:
            broken = archive.testzip()  # reads every entry and checks its CRC
        except Exception as error:  # noqa: BLE001
            raise _damaged() from error
        if broken is not None:
            raise _damaged()
    return _ok(expected, None, parts=len(infos))


def _refuse_if_encrypted_package(path: Path) -> None:
    """A password-protected .docx/.xlsx/.pptx is stored as a compound file
    holding an ``EncryptedPackage``; say so instead of "wrong type"."""
    try:
        names = ole2.CompoundFile(path.read_bytes()).names_anywhere()
    except ole2.Ole2Error:
        return
    if "EncryptedPackage" in names:
        raise _encrypted()


# --- older Office files (doc, xls, ppt) --------------------------------------------------------

_OLE2_MAIN = {doc.DOC: ("WordDocument",), doc.XLS: ("Workbook", "Book"), doc.PPT: ("PowerPoint Document",)}
_OLE2_MACRO_NAMES = {"Macros", "_VBA_PROJECT_CUR", "_VBA_PROJECT", "VBA", "PROJECT", "PROJECTwm"}
_OLE2_ENCRYPTED_NAMES = {"EncryptedPackage", "EncryptionInfo", "EncryptedSummary"}

_BIFF_BOF = 0x0809
_BIFF_EOF = 0x000A
_BIFF_FILEPASS = 0x002F
_BIFF_BOUNDSHEET = 0x0085
_SHEET_MACRO = 0x01  # Excel 4.0 macro sheet
_SHEET_VBA = 0x06


def _ole2(path: Path, expected: str) -> Result:
    try:
        compound = ole2.CompoundFile(path.read_bytes())
    except ole2.Ole2Error as error:
        raise _damaged() from error
    names = compound.names_anywhere()
    if names & _OLE2_ENCRYPTED_NAMES:
        raise _encrypted()
    if names & _OLE2_MACRO_NAMES:
        raise _macros()
    children = compound.root_children()
    main = next((children[n] for n in _OLE2_MAIN[expected] if n in children), None)
    if main is None or main.kind != ole2.TYPE_STREAM:
        for other, streams in _OLE2_MAIN.items():
            if other != expected and any(n in children for n in streams):
                raise Refused(
                    "type_mismatch",
                    f"The file's name says it is a {doc.TYPE_LABELS[expected]}, "
                    f"but its content is a {doc.TYPE_LABELS[other]}. Check the file, or rename it.",
                )
        raise Refused(
            "type_mismatch",
            f"The file's name says it is a {doc.TYPE_LABELS[expected]}, but its content is not.",
        )
    try:
        if expected == doc.DOC:
            _check_word_header(compound.read_stream(main, 64))
        elif expected == doc.XLS:
            _check_workbook(compound.read_stream(main))
    except ole2.Ole2Error as error:
        raise _damaged() from error
    return _ok(expected, None)


def _check_word_header(fib: bytes) -> None:
    if len(fib) < 12:
        raise _damaged()
    ident, flags = struct.unpack_from("<H", fib, 0)[0], struct.unpack_from("<H", fib, 10)[0]
    if ident not in (0xA5EC, 0xA5DC):
        raise _damaged()
    if flags & 0x0100:  # fEncrypted
        raise _encrypted()


def _check_workbook(stream: bytes) -> None:
    position = 0
    first = True
    while position + 4 <= len(stream):
        record, length = struct.unpack_from("<HH", stream, position)
        data = stream[position + 4 : position + 4 + length]
        if first and record != _BIFF_BOF:
            raise _damaged()
        first = False
        if record == _BIFF_FILEPASS:
            raise _encrypted()
        if record == _BIFF_BOUNDSHEET and len(data) >= 6 and data[5] in (_SHEET_MACRO, _SHEET_VBA):
            raise _macros()
        if record == _BIFF_EOF:  # end of the workbook's global part (the sheet list)
            return
        position += 4 + length
    raise _damaged()


# --- RTF ---------------------------------------------------------------------------------------

_RTF_OBJECT = re.compile(rb"\\obj[a-z]*", re.IGNORECASE)
_RTF_TEMPLATE = re.compile(rb"\\template(?![a-z])", re.IGNORECASE)


def _rtf(path: Path) -> Result:
    data = path.read_bytes()
    if _RTF_OBJECT.search(data):
        raise _dangerous("embedded objects")
    if _RTF_TEMPLATE.search(data):
        raise _dangerous("a link to an outside template")
    if b"}" not in data[-64:]:
        raise _damaged()
    return _ok(doc.RTF, None)


# --- plain text --------------------------------------------------------------------------------

# Control characters other than tab, line feed, form feed, carriage return
# and the old end-of-file mark mean "binary data", not text.
_BINARY_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0e-\x19\x1b-\x1f\x7f]")


def _text(path: Path) -> Result:
    data = path.read_bytes()
    text: str | None = None
    encoding = ""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text, encoding = _decode(data, "utf-16"), "utf-16"
    elif b"\x00" not in data:
        text, encoding = _decode(data, "utf-8-sig"), "utf-8"
        if text is None:
            text, encoding = _decode(data, "cp1252"), "windows-1252"
    if text is None or _BINARY_CONTROLS.search(text):
        if detect.looks_like_a_program(data[: detect.SNIFF_BYTES]):
            raise _mismatch(doc.TXT, detect.FAMILY_NONE, data[: detect.SNIFF_BYTES])
        raise Refused("not_text", "The file is not a plain text file.")
    if not text.strip():
        raise Refused("empty_file", "The text file is empty.")
    return _ok(doc.TXT, None, encoding=encoding, lines=text.count("\n") + 1)


def _decode(data: bytes, encoding: str) -> str | None:
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        return None

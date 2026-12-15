"""Sample files for document tests, generated in code (no binary fixtures).

Includes a small writer for OLE2 compound files (version 3, 512-byte
sectors) so tests can build .doc/.xls/.ppt-like files, with or without
macros, encryption or deliberate damage.
"""

from __future__ import annotations

import io
import struct
import zipfile
from dataclasses import dataclass, field

import pymupdf

# --- PDF and images -------------------------------------------------------------------------------


def pdf_bytes(pages: int = 2, *, landscape_last: bool = True) -> bytes:
    document = pymupdf.open()
    for number in range(pages):
        if landscape_last and number == pages - 1 and pages > 1:
            page = document.new_page(width=842, height=595)
        else:
            page = document.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Page {number + 1}")
    data = document.tobytes()
    document.close()
    return bytes(data)


def encrypted_pdf_bytes() -> bytes:
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), "secret")
    data = document.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="open-sesame", owner_pw="owner-pw")
    document.close()
    return bytes(data)


def zero_page_pdf_bytes() -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [] /Count 0 >>",
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _pixmap(width: int, height: int) -> pymupdf.Pixmap:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pixmap.clear_with(200)
    return pixmap


def png_bytes(width: int = 40, height: int = 30) -> bytes:
    return bytes(_pixmap(width, height).tobytes("png"))


def jpeg_bytes(width: int = 40, height: int = 30) -> bytes:
    return bytes(_pixmap(width, height).tobytes("jpg"))


def huge_png_header(width: int = 50_000, height: int = 50_000) -> bytes:
    """A PNG whose header claims an enormous size; never decoded."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    chunk = struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + chunk + b"\x00" * 64


# --- Office Open XML -----------------------------------------------------------------------------

MAIN = {
    "docx": ("word/document.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"),
    "xlsx": ("xl/workbook.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"),
    "pptx": ("ppt/presentation.xml", "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"),
}
DOCM_MAIN = "application/vnd.ms-word.document.macroEnabled.main+xml"


def ooxml_bytes(
    kind: str = "docx",
    *,
    main_type: str | None = None,
    extra: dict[str, bytes] | None = None,
    part_rels: str = "",
    content_types_prefix: str = "",
) -> bytes:
    part, default_type = MAIN[kind]
    content_type = main_type or default_type
    content_types = (
        f'{content_types_prefix}<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/{part}" ContentType="{content_type}"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
        f'officeDocument" Target="{part}"/>'
        "</Relationships>"
    )
    folder, _, file_name = part.rpartition("/")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr(part, "<root>Hello</root>" * 20)
        if part_rels:
            archive.writestr(
                f"{folder}/_rels/{file_name}.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f"{part_rels}</Relationships>",
            )
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def external_rel(kind: str, target: str = "http://example.invalid/x") -> str:
    return (
        f'<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{kind}" '
        f'Target="{target}" TargetMode="External"/>'
    )


def zip_bomb_docx(unpacked_mb: int = 40) -> bytes:
    base = io.BytesIO(ooxml_bytes("docx"))
    with zipfile.ZipFile(base, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/media/padding.bin", b"\x00" * (unpacked_mb * 1024 * 1024))
    return base.getvalue()


def encrypted_entry_zip() -> bytes:
    """A docx whose one entry is flagged as encrypted (bit 0)."""
    data = bytearray(ooxml_bytes("docx"))
    # Set the flag in every local header and central directory record.
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = 0
        while (found := data.find(signature, start)) != -1:
            data[found + offset] |= 0x01
            start = found + 4
    return bytes(data)


# --- OLE2 compound files ---------------------------------------------------------------------------

FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
FATSECT = 0xFFFFFFFD
NOSTREAM = 0xFFFFFFFF
SECTOR = 512
MINI = 64


@dataclass
class Node:
    name: str
    data: bytes | None = None  # None = storage
    children: list[Node] = field(default_factory=list)


def stream(name: str, data: bytes) -> Node:
    return Node(name, data)


def storage(name: str, *children: Node) -> Node:
    return Node(name, None, list(children))


def compound_file(*children: Node, loop_fat: bool = False) -> bytes:
    """Build a version 3 compound file holding ``children`` under the root."""
    root = Node("Root Entry", None, list(children))
    flat: list[Node] = []

    def walk(node: Node) -> None:
        flat.append(node)
        for child in node.children:
            walk(child)

    walk(root)
    sectors: list[bytes] = []
    fat: dict[int, int] = {}

    def chain(data: bytes) -> int:
        if not data:
            return ENDOFCHAIN
        first = len(sectors)
        count = (len(data) + SECTOR - 1) // SECTOR
        for i in range(count):
            sectors.append(data[i * SECTOR : (i + 1) * SECTOR].ljust(SECTOR, b"\x00"))
            fat[first + i] = first + i + 1 if i < count - 1 else ENDOFCHAIN
        return first

    starts: dict[int, int] = {}
    mini = bytearray()
    minifat: list[int] = []
    for index, node in enumerate(flat):
        if node.data is None or index == 0:
            continue
        if len(node.data) >= 4096:
            starts[index] = chain(node.data)
        else:
            first = len(mini) // MINI
            count = max(1, (len(node.data) + MINI - 1) // MINI)
            mini += node.data.ljust(count * MINI, b"\x00")
            for i in range(count):
                minifat.append(first + i + 1 if i < count - 1 else ENDOFCHAIN)
            starts[index] = first
    root_start = chain(bytes(mini))
    minifat_bytes = b"".join(struct.pack("<I", v) for v in minifat)
    minifat_start = chain(minifat_bytes)

    position = {id(node): i for i, node in enumerate(flat)}
    entries = bytearray()
    for index, node in enumerate(flat):
        name = node.name.encode("utf-16-le") + b"\x00\x00"
        kind = 5 if index == 0 else (1 if node.data is None else 2)
        child = position[id(node.children[0])] if node.children else NOSTREAM
        right = NOSTREAM
        parent = next((p for p in flat if node in p.children), None)
        if parent is not None:
            siblings = parent.children
            at = siblings.index(node)
            if at + 1 < len(siblings):
                right = position[id(siblings[at + 1])]
        if index == 0:
            start, size = root_start, len(mini)
        elif node.data is None:
            start, size = 0, 0
        else:
            start, size = starts[index], len(node.data)
        entries += name.ljust(64, b"\x00")
        entries += struct.pack("<HBB", len(name), kind, 1)
        entries += struct.pack("<III", NOSTREAM, right, child)
        entries += b"\x00" * 16 + b"\x00" * 4 + b"\x00" * 16
        entries += struct.pack("<IQ", start, size)
    while len(entries) % SECTOR:
        entries += b"\x00" * 64 + struct.pack("<HBB", 0, 0, 0) + struct.pack("<III", NOSTREAM, NOSTREAM, NOSTREAM)
        entries += b"\x00" * 36 + struct.pack("<IQ", 0, 0)
    directory_start = chain(bytes(entries))

    fat_sectors = 1
    while len(sectors) + fat_sectors > fat_sectors * (SECTOR // 4):
        fat_sectors += 1
    fat_locations = list(range(len(sectors), len(sectors) + fat_sectors))
    for location in fat_locations:
        fat[location] = FATSECT
    total = len(sectors) + fat_sectors
    table = [fat.get(i, FREESECT) for i in range(fat_sectors * (SECTOR // 4))]
    if loop_fat:
        table[directory_start] = directory_start  # a chain that points at itself
    fat_bytes = b"".join(struct.pack("<I", v) for v in table)
    for i in range(fat_sectors):
        sectors.append(fat_bytes[i * SECTOR : (i + 1) * SECTOR])
    assert len(sectors) == total

    header = bytearray(SECTOR)
    header[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHHH", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into(
        "<IIIIIIII",
        header,
        44,
        fat_sectors,
        directory_start,
        0,
        4096,
        minifat_start,
        (len(minifat_bytes) + SECTOR - 1) // SECTOR,
        ENDOFCHAIN,
        0,
    )
    difat = fat_locations + [FREESECT] * (109 - len(fat_locations))
    struct.pack_into("<109I", header, 76, *difat)
    return bytes(header) + b"".join(sectors)


def word_fib(*, encrypted: bool = False, size: int = 5000) -> bytes:
    flags = 0x0100 if encrypted else 0
    return (struct.pack("<HHHHHH", 0xA5EC, 0xC1, 0, 0, 0, flags)).ljust(size, b"\x00")


def biff_record(record: int, data: bytes = b"") -> bytes:
    return struct.pack("<HH", record, len(data)) + data


def workbook_stream(*, sheet_kinds: tuple[int, ...] = (0,), encrypted: bool = False, size: int = 5000) -> bytes:
    body = biff_record(0x0809, b"\x00\x06\x05\x00" + b"\x00" * 12)
    if encrypted:
        body += biff_record(0x002F, b"\x01\x00" + b"\x00" * 52)
    for kind in sheet_kinds:
        body += biff_record(0x0085, struct.pack("<IBB", 0, 0, kind) + b"\x05\x00Sheet")
    body += biff_record(0x000A)
    return body.ljust(size, b"\x00")


def doc_file(**options: bool) -> bytes:
    return compound_file(stream("WordDocument", word_fib(**options)), stream("1Table", b"\x00" * 100))


def xls_file(**options: object) -> bytes:
    return compound_file(stream("Workbook", workbook_stream(**options)))  # type: ignore[arg-type]


def ppt_file() -> bytes:
    return compound_file(stream("PowerPoint Document", b"\x00" * 5000), stream("Current User", b"\x00" * 40))

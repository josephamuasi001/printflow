"""Make print-ready PDFs and page previews (Phase 7 M2).

Runs INSIDE the separate checking process (checker.py ``--prepare``), like
analysis.py: the source file is untrusted even after it passed its checks.

``prepare(source, type, encoding, out_dir)`` writes into ``out_dir``:

- ``prepared.pdf``  for images and text files (the preparation worker also
                    stores a verified copy for PDFs; the original is untouched);
- ``previews/<n>.png`` for the first ``MAX_PREVIEW_PAGES`` pages,

and returns ``{"ok": True, "page_count": n, "preview_pages": k}`` or
``{"ok": False, "code": ..., "message": ...}``.

Layout choices (technical defaults, not business rules; the paper actually
used is chosen when printing, Phase 8):

- An image becomes one A4 page, portrait or landscape to match the image,
  scaled to fit inside 10 mm margins and centred. JPEG data is embedded
  as it is (no quality loss). The photo's own orientation flag is honoured.
- A text file is set in Courier 10 pt on A4 with 15 mm margins; long lines
  wrap, tabs become 4 spaces, a form feed starts a new page. The built-in
  Courier font covers Latin characters only; others print as "?".
"""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Any

from backend.app.models import document as doc

MAX_PREVIEW_PAGES = 20
PREVIEW_LONG_SIDE_PX = 1000

MM = 72 / 25.4
IMAGE_MARGIN = 10 * MM
TEXT_MARGIN = 15 * MM
TEXT_FONT_SIZE = 10
TEXT_LINE_HEIGHT = 12
TEXT_CHAR_WIDTH = 6  # Courier: 0.6 em

ENCODINGS = {"utf-8": "utf-8-sig", "utf-16": "utf-16", "windows-1252": "cp1252"}


class _Failed(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def prepare(source: str, kind: str, encoding: str, out_dir: str) -> dict[str, Any]:
    try:
        return _prepare(Path(source), kind, encoding, Path(out_dir))
    except _Failed as failed:
        return {"ok": False, "code": failed.code, "message": failed.message}
    except Exception:  # noqa: BLE001
        return {"ok": False, "code": "conversion_error", "message": "PrintFlow could not prepare this file."}


def _pymupdf() -> Any:
    import pymupdf  # noqa: PLC0415

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    return pymupdf


def _prepare(source: Path, kind: str, encoding: str, out_dir: Path) -> dict[str, Any]:
    pymupdf = _pymupdf()
    if kind == doc.PDF:
        document = pymupdf.open(source, filetype="pdf")
    elif kind in (doc.JPEG, doc.PNG):
        document = _image_pdf(pymupdf, source)
    elif kind == doc.TXT:
        document = _text_pdf(pymupdf, source, encoding)
    else:
        raise _Failed("not_convertible", "PrintFlow cannot prepare this type of file; staff must prepare it.")
    with document:
        if document.page_count < 1:
            raise _Failed("conversion_error", "The prepared file has no pages.")
        if kind != doc.PDF:
            document.save(out_dir / "prepared.pdf", garbage=3, deflate=True)
        previews = _previews(pymupdf, document, out_dir / "previews")
        return {"ok": True, "page_count": document.page_count, "preview_pages": previews}


def _image_pdf(pymupdf: Any, source: Path) -> Any:
    with pymupdf.open(source) as image:  # an image opened as a one-page document
        width, height = image[0].rect.width, image[0].rect.height
        picture = pymupdf.open("pdf", image.convert_to_pdf())
    a4 = pymupdf.paper_rect("a4")
    page_width, page_height = (a4.width, a4.height) if height >= width else (a4.height, a4.width)
    room_w, room_h = page_width - 2 * IMAGE_MARGIN, page_height - 2 * IMAGE_MARGIN
    scale = min(room_w / width, room_h / height)
    w, h = width * scale, height * scale
    x, y = (page_width - w) / 2, (page_height - h) / 2
    output = pymupdf.open()
    page = output.new_page(width=page_width, height=page_height)
    page.show_pdf_page(pymupdf.Rect(x, y, x + w, y + h), picture, 0)
    picture.close()
    return output


def _text_pdf(pymupdf: Any, source: Path, encoding: str) -> Any:
    codec = ENCODINGS.get(encoding)
    if codec is None:
        raise _Failed("conversion_error", "The text file's encoding is unknown.")
    text = source.read_bytes().decode(codec).replace("\r\n", "\n").replace("\r", "\n")
    a4 = pymupdf.paper_rect("a4")
    columns = int((a4.width - 2 * TEXT_MARGIN) // TEXT_CHAR_WIDTH)
    rows = int((a4.height - 2 * TEXT_MARGIN) // TEXT_LINE_HEIGHT)
    pages: list[list[str]] = []
    for block in text.split("\f"):
        lines: list[str] = []
        for line in block.expandtabs(4).split("\n"):
            lines.extend(textwrap.wrap(line, columns, drop_whitespace=False, replace_whitespace=False) or [""])
        while lines and not lines[-1].strip():
            lines.pop()
        pages.extend(lines[i : i + rows] for i in range(0, len(lines), rows))  # empty blocks add no page
    output = pymupdf.open()
    for page_lines in pages:
        page = output.new_page(width=a4.width, height=a4.height)
        y = TEXT_MARGIN + TEXT_FONT_SIZE
        for line in page_lines:
            if line.strip():
                page.insert_text((TEXT_MARGIN, y), line, fontname="cour", fontsize=TEXT_FONT_SIZE)
            y += TEXT_LINE_HEIGHT
    return output


THUMBNAIL_LONG_SIDE_PX = 240  # D1: the small first-page picture on a customer's file card


def thumbnail(source: str, kind: str, out_file: str) -> dict[str, Any]:
    """D1: draw only the first page, small, as a PNG (in the checking process)."""
    try:
        pymupdf = _pymupdf()
        if kind == doc.PDF:
            document = pymupdf.open(Path(source), filetype="pdf")
        elif kind in (doc.JPEG, doc.PNG):
            document = _image_pdf(pymupdf, Path(source))
        else:
            return {"ok": False, "code": "not_convertible", "message": "No picture for this type of file."}
        with document:
            if document.page_count < 1:
                return {"ok": False, "code": "conversion_error", "message": "The file has no pages."}
            page = document.load_page(0)
            zoom = THUMBNAIL_LONG_SIDE_PX / max(page.rect.width, page.rect.height, 1)
            page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).save(out_file)
        return {"ok": True}
    except Exception:  # noqa: BLE001
        return {"ok": False, "code": "conversion_error", "message": "No picture could be made."}


def _previews(pymupdf: Any, document: Any, folder: Path) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    count = min(document.page_count, MAX_PREVIEW_PAGES)
    for number in range(count):
        page = document.load_page(number)
        zoom = PREVIEW_LONG_SIDE_PX / max(page.rect.width, page.rect.height, 1)
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        pixmap.save(folder / f"{number + 1}.png")
    return count

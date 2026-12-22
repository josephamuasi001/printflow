"""Page lists such as "1, 3, 7-9" (K1: some pages in colour).

A customer or staff member types the pages that should print in colour. The
list is stored in its canonical form ("1,3,7-9": ascending, no spaces,
neighbouring pages joined into ranges), so the same choice is always saved
the same way, whatever was typed.

``parse`` checks the text only (numbers, ranges, size limits). The check
against the real page count (``check_against``) happens where the page count
is known: when the line or file is priced.
"""

from __future__ import annotations

import re

TEXT_MAX_LENGTH = 300
MAX_PARTS = 100
MAX_PAGE = 100_000  # the engine's page limit

_PART = re.compile(r"^(\d{1,6})(?:\s*[-\u2013]\s*(\d{1,6}))?$")


class PageSetError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


EXAMPLE = "for example 1, 3, 7-9"


def parse(text: str) -> tuple[int, ...]:
    """The pages in ``text``, ascending and without repeats. Raises PageSetError."""
    if not isinstance(text, str) or len(text) > TEXT_MAX_LENGTH:
        raise PageSetError("invalid_pages", f"Type the colour pages in at most {TEXT_MAX_LENGTH} characters.")
    parts = [part.strip() for part in text.replace(";", ",").split(",")]
    parts = [part for part in parts if part]
    if not parts:
        raise PageSetError("pages_missing", f"Type the pages to print in colour, {EXAMPLE}.")
    if len(parts) > MAX_PARTS:
        raise PageSetError("invalid_pages", f"Use at most {MAX_PARTS} page numbers or ranges.")
    pages: set[int] = set()
    for part in parts:
        match = _PART.match(part)
        if match is None:
            raise PageSetError("invalid_pages", f"“{part[:20]}” is not a page number. Type pages {EXAMPLE}.")
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else first
        if first < 1 or last < 1:
            raise PageSetError("invalid_pages", "Page numbers start at 1.")
        if last < first:
            raise PageSetError("invalid_pages", f"Write the range {first}-{last} as {last}-{first}.")
        if last > MAX_PAGE:
            raise PageSetError("invalid_pages", f"Page numbers go up to {MAX_PAGE:,}.")
        pages.update(range(first, last + 1))
    return tuple(sorted(pages))


def ranges(pages: tuple[int, ...]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for page in pages:
        if out and page == out[-1][1] + 1:
            out[-1] = (out[-1][0], page)
        else:
            out.append((page, page))
    return out


def canonical(pages: tuple[int, ...]) -> str:
    """"1,3,7-9": the stored form."""
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges(pages))


def label(pages: tuple[int, ...]) -> str:
    """"1, 3, 7–9": the form shown to people."""
    return ", ".join(str(a) if a == b else f"{a}\u2013{b}" for a, b in ranges(pages))


def normalise(text: str) -> str:
    return canonical(parse(text))


def check_against(pages: tuple[int, ...], page_count: int) -> None:
    """The list must fit the file: every page exists, and not every page
    (that is plain colour printing)."""
    if pages[-1] > page_count:
        raise PageSetError(
            "colour_pages_out_of_range",
            f"The file has {page_count} page{'s' if page_count != 1 else ''}: page {pages[-1]} does not exist.",
        )
    if len(pages) >= page_count:
        raise PageSetError("colour_pages_all", "Every page is in colour: choose Colour instead.")


def sheets_with(pages: tuple[int, ...], double_sided: bool) -> tuple[int, ...]:
    """Double-sided: the sheets (1, 2, ...) that carry at least one of
    ``pages``. Single-sided: each page is its own sheet."""
    if not double_sided:
        return pages
    return tuple(sorted({(page + 1) // 2 for page in pages}))


def print_split(colour: tuple[int, ...], page_count: int, double_sided: bool) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """The pages of the colour job and of the black-and-white job (owner's
    decision K4): double-sided, a whole sheet goes to the colour job when
    either of its sides is a colour page, so the two stacks interleave by
    sheet. Every page is printed exactly once."""
    if double_sided:
        sheets = set(sheets_with(colour, True))
        colour_job = tuple(p for p in range(1, page_count + 1) if (p + 1) // 2 in sheets)
    else:
        colour_job = tuple(p for p in colour if p <= page_count)
    chosen = set(colour_job)
    return colour_job, tuple(p for p in range(1, page_count + 1) if p not in chosen)

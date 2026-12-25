"""Small types shared by the print watch modules."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PageColours:
    """What the printed pages themselves show (V2)."""

    pages: int
    colour_pages: tuple[int, ...]  # page numbers with colour, from 1

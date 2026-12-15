"""A small, strict reader for OLE2 / Compound File Binary files.

Word 97-2003 (.doc), Excel 97-2003 (.xls) and PowerPoint 97-2003 (.ppt)
files are "compound files": a tiny file system inside one file, with named
storages (folders) and streams (files). PrintFlow only needs to:

- list the entries, to see which program made the file (a ``WordDocument``,
  ``Workbook`` or ``PowerPoint Document`` stream) and whether it carries
  macros (``Macros``, ``_VBA_PROJECT_CUR``, ``VBA`` storages) or is an
  encrypted package;
- read the start of a stream (Word's header flags, Excel's sheet list).

Written here (about 200 lines, standard library only) instead of adding a
dependency. The format is documented by Microsoft as [MS-CFB].

The input is untrusted, so every number read from the file is checked:
sector numbers must be inside the file, chains of sectors may not loop, and
sizes are capped. Any inconsistency raises ``Ole2Error`` and the file is
refused as damaged. Nothing here ever executes or interprets content.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
HEADER_SIZE = 512

FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
MAXREGSECT = 0xFFFFFFFA
NOSTREAM = 0xFFFFFFFF

TYPE_STORAGE = 1
TYPE_STREAM = 2
TYPE_ROOT = 5

MAX_DIRECTORY_ENTRIES = 50_000


class Ole2Error(ValueError):
    """Not a valid compound file (damaged or deliberately malformed)."""


@dataclass(frozen=True)
class Entry:
    index: int
    name: str
    kind: int
    start: int
    size: int
    parent: int  # index of the containing storage; -1 for the root


class CompoundFile:
    def __init__(self, data: bytes) -> None:
        if len(data) < HEADER_SIZE or not data.startswith(SIGNATURE):
            raise Ole2Error("not a compound file")
        self._data = data
        (
            _minor,
            major,
            byte_order,
            sector_shift,
            mini_shift,
        ) = struct.unpack_from("<HHHHH", data, 24)
        if byte_order != 0xFFFE:
            raise Ole2Error("bad byte order mark")
        if (major, sector_shift) not in ((3, 9), (4, 12)) or mini_shift != 6:
            raise Ole2Error("unsupported sector size")
        self.sector_size = 1 << sector_shift
        self.mini_sector_size = 1 << mini_shift
        (fat_sectors, self._first_dir, _sig, self.mini_cutoff, first_minifat, minifat_count, first_difat, difat_count) = (
            struct.unpack_from("<IIIIIIII", data, 44)
        )
        if self.mini_cutoff != 4096:
            raise Ole2Error("unexpected mini stream cutoff")
        self._sector_count = max(0, (len(data) - self.sector_size) // self.sector_size)
        if self._sector_count == 0:
            raise Ole2Error("no sectors")
        self._fat = self._read_fat(fat_sectors, first_difat, difat_count)
        self._minifat = self._read_minifat(first_minifat, minifat_count)
        self.entries = self._read_directory()
        self._mini_stream: bytes | None = None

    # --- low level ---------------------------------------------------------------------------

    def _sector(self, number: int) -> bytes:
        if number > MAXREGSECT or number >= self._sector_count:
            raise Ole2Error("sector outside the file")
        offset = (number + 1) * self.sector_size
        return self._data[offset : offset + self.sector_size]

    def _ints(self, block: bytes) -> list[int]:
        return list(struct.unpack(f"<{len(block) // 4}I", block))

    def _read_fat(self, fat_sectors: int, first_difat: int, difat_count: int) -> list[int]:
        if fat_sectors > self._sector_count:
            raise Ole2Error("too many FAT sectors")
        locations = self._ints(self._data[76:HEADER_SIZE])
        next_difat, seen = first_difat, 0
        while next_difat not in (ENDOFCHAIN, FREESECT) and len(locations) < fat_sectors + 109:
            seen += 1
            if seen > difat_count or seen > self._sector_count:
                raise Ole2Error("DIFAT chain too long")
            values = self._ints(self._sector(next_difat))
            locations.extend(values[:-1])
            next_difat = values[-1]
        fat: list[int] = []
        for location in locations[:fat_sectors]:
            fat.extend(self._ints(self._sector(location)))
        return fat

    def _chain(self, start: int, table: list[int], limit: int) -> list[int]:
        chain: list[int] = []
        current = start
        while current != ENDOFCHAIN:
            if current > MAXREGSECT or current >= len(table) or len(chain) >= limit:
                raise Ole2Error("broken or looping sector chain")
            chain.append(current)
            current = table[current]
        return chain

    def _read_chain(self, start: int, size_limit: int | None = None) -> bytes:
        parts: list[bytes] = []
        total = 0
        for sector in self._chain(start, self._fat, self._sector_count):
            parts.append(self._sector(sector))
            total += self.sector_size
            if size_limit is not None and total >= size_limit:
                break
        return b"".join(parts)

    def _read_minifat(self, first: int, count: int) -> list[int]:
        if first in (ENDOFCHAIN, FREESECT) or count == 0:
            return []
        if count > self._sector_count:
            raise Ole2Error("too many mini FAT sectors")
        return self._ints(self._read_chain(first)[: count * self.sector_size])

    def _read_directory(self) -> list[Entry]:
        raw = self._read_chain(self._first_dir)
        count = min(len(raw) // 128, MAX_DIRECTORY_ENTRIES)
        records = []
        for index in range(count):
            record = raw[index * 128 : (index + 1) * 128]
            name_length = struct.unpack_from("<H", record, 64)[0]
            kind = record[66]
            left, right, child = struct.unpack_from("<III", record, 68)
            start = struct.unpack_from("<I", record, 116)[0]
            size = struct.unpack_from("<Q", record, 120)[0]
            if self.sector_size == 512:
                size &= 0xFFFFFFFF  # version 3: the high half is undefined
            if name_length > 64 or name_length % 2:
                raise Ole2Error("bad entry name")
            name = record[: max(0, name_length - 2)].decode("utf-16-le", errors="replace")
            records.append((name, kind, left, right, child, start, size))
        if not records or records[0][1] != TYPE_ROOT:
            raise Ole2Error("no root entry")
        # Walk the tree from the root (each storage's children form a binary
        # tree through left/right siblings), recording each entry's parent.
        parents: dict[int, int] = {0: -1}
        pending = [(records[0][4], 0)]
        while pending:
            node, parent = pending.pop()
            if node == NOSTREAM:
                continue
            if node >= count or node in parents:
                raise Ole2Error("broken directory tree")
            parents[node] = parent
            name, kind, left, right, child, _start, _size = records[node]
            pending.append((left, parent))
            pending.append((right, parent))
            if kind == TYPE_STORAGE:
                pending.append((child, node))
        return [
            Entry(index, records[index][0], records[index][1], records[index][5], records[index][6], parent)
            for index, parent in sorted(parents.items())
        ]

    # --- public ------------------------------------------------------------------------------

    def names_anywhere(self) -> set[str]:
        return {entry.name for entry in self.entries}

    def root_children(self) -> dict[str, Entry]:
        return {entry.name: entry for entry in self.entries if entry.parent == 0}

    def read_stream(self, entry: Entry, max_bytes: int | None = None) -> bytes:
        """The content of a stream, or its first ``max_bytes``."""
        if entry.kind != TYPE_STREAM:
            raise Ole2Error("not a stream")
        wanted = entry.size if max_bytes is None else min(entry.size, max_bytes)
        if entry.size < self.mini_cutoff:
            mini = self._mini()
            parts: list[bytes] = []
            limit = len(mini) // self.mini_sector_size + 1
            for sector in self._chain(entry.start, self._minifat, limit):
                offset = sector * self.mini_sector_size
                if offset + self.mini_sector_size > len(mini):
                    raise Ole2Error("mini sector outside the mini stream")
                parts.append(mini[offset : offset + self.mini_sector_size])
                if len(parts) * self.mini_sector_size >= wanted:
                    break
            data = b"".join(parts)
        else:
            data = self._read_chain(entry.start, wanted)
        if len(data) < wanted:
            raise Ole2Error("stream shorter than its size")
        return data[:wanted]

    def _mini(self) -> bytes:
        if self._mini_stream is None:
            root = self.entries[0]
            if root.start in (ENDOFCHAIN, FREESECT):
                self._mini_stream = b""
            else:
                self._mini_stream = self._read_chain(root.start)[: root.size]
        return self._mini_stream

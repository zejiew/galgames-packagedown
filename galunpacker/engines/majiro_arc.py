"""Majiro Engine (.arc) archive parser (MajiroArcV1 / V2 / V3)."""

from __future__ import annotations

from contextlib import contextmanager
import struct
from pathlib import Path
from typing import BinaryIO, Iterator, List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import ArchiveSession, BaseArchiveEngine, ThreadLocalFileSession


class MajiroArchiveEngine(BaseArchiveEngine):
    engine_id = "majiro_arc"
    name = "Majiro Engine (ARC)"
    extensions = (".arc",)
    description = "Majiro 引擎封包（支持 MajiroArcV1.000 / V2.000 / V3.000）"
    priority = 22

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith(b"MajiroArcV")

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            sig = f.read(16)
            if not sig.startswith(b"MajiroArcV"):
                return entries
            ver_char = chr(sig[10])
            count, name_offset, data_offset = struct.unpack("<III", f.read(12))

            if ver_char == "3":
                index_records = [struct.unpack("<QII", f.read(16)) for _ in range(count)]
                # (hash64, offset, size)
                offsets_sizes = [(r[1], r[2]) for r in index_records]
            else:
                # V1/V2: (hash32, offset) — sizes computed from consecutive offsets
                raw_recs = [struct.unpack("<II", f.read(8)) for _ in range(count)]
                offsets_sizes = []
                file_size = path.stat().st_size
                for i, (_h, off) in enumerate(raw_recs):
                    next_off = raw_recs[i + 1][1] if i + 1 < count else file_size
                    offsets_sizes.append((off, max(0, next_off - off)))

            f.seek(name_offset)
            names_blob = f.read(max(0, data_offset - name_offset))
            raw_names = names_blob.split(b"\x00")

            for i, (off, size) in enumerate(offsets_sizes):
                if i < len(raw_names) and raw_names[i]:
                    name = raw_names[i].decode("cp932", errors="replace").replace("\\", "/").lstrip("/")
                else:
                    name = f"entry_{i:05d}.bin"
                entries.append(
                    ArchiveEntry(
                        name=name,
                        size=size,
                        offset=off,
                        compressed_size=size,
                        archive_path=str(path),
                        engine_id=self.engine_id,
                    )
                )
        return entries

    def read_entry_from_file(self, fh: BinaryIO, path: Path, entry: ArchiveEntry) -> bytes:
        fh.seek(entry.offset)
        return fh.read(entry.size)

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        with path.open("rb") as f:
            return self.read_entry_from_file(f, path, entry)

    @contextmanager
    def open_session(self, path: Path) -> Iterator[ArchiveSession]:
        session = ThreadLocalFileSession(self, path)
        try:
            yield session
        finally:
            session.close()

"""CatSystem2 (.int KIF) archive parser."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine


class CatSystem2Engine(BaseArchiveEngine):
    engine_id = "catsystem_int"
    name = "CatSystem2 (INT / KIF)"
    extensions = (".int",)
    description = "CatSystem2 引擎封包（支持未加密 KIF 索引解析）"
    priority = 25

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith(b"KIF\x00")

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            if f.read(4) != b"KIF\x00":
                return entries
            count = struct.unpack("<I", f.read(4))[0]
            for _ in range(count):
                rec = f.read(72)
                if len(rec) < 72:
                    break
                raw_name = rec[:64].split(b"\x00", 1)[0]
                name = raw_name.decode("cp932", errors="replace").replace("\\", "/").lstrip("/")
                if name == "__key__.dat":
                    continue
                offset, size = struct.unpack_from("<II", rec, 64)
                entries.append(
                    ArchiveEntry(
                        name=name,
                        size=size,
                        offset=offset,
                        compressed_size=size,
                        archive_path=str(path),
                        engine_id=self.engine_id,
                    )
                )
        return entries

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        with path.open("rb") as f:
            f.seek(entry.offset)
            return f.read(entry.size)

"""Ren'Py (.rpa) archive engine parser (RPA-2.0, RPA-3.0, RPA-3.2)."""

from __future__ import annotations

import pickle
import zlib
from pathlib import Path
from typing import Any, Dict, List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine


class RenPyRPAEngine(BaseArchiveEngine):
    engine_id = "renpy_rpa"
    name = "Ren'Py (RPA)"
    extensions = (".rpa",)
    description = "Ren'Py 引擎封包（支持 RPA-2.0 / RPA-3.0 / RPA-3.2 及混淆索引解密）"
    priority = 10

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith((b"RPA-2.0 ", b"RPA-3.0 ", b"RPA-3.2 "))

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            header_line = f.readline().decode("ascii", errors="ignore").strip()
            parts = header_line.split(" ")
            magic = parts[0]

            key = 0
            if magic == "RPA-2.0" and len(parts) >= 2:
                offset = int(parts[1], 16)
            elif magic == "RPA-3.0" and len(parts) >= 3:
                offset = int(parts[1], 16)
                key = int(parts[2], 16)
            elif magic == "RPA-3.2" and len(parts) >= 4:
                offset = int(parts[1], 16)
                key = int(parts[3], 16)
            else:
                return entries

            f.seek(offset)
            raw_index = zlib.decompress(f.read())
            index: Dict[Any, Any] = pickle.loads(raw_index)

        for raw_name, records in index.items():
            name = raw_name.decode("utf-8", errors="replace") if isinstance(raw_name, bytes) else str(raw_name)
            name = name.replace("\\", "/").lstrip("/")
            if not records:
                continue
            first = records[0]
            if len(first) == 2:
                ent_offset, ent_len = first
                prefix = b""
            else:
                ent_offset, ent_len, prefix = first[0], first[1], first[2]
                if isinstance(prefix, str):
                    prefix = prefix.encode("latin-1")

            ent_offset ^= key
            ent_len ^= key

            entries.append(
                ArchiveEntry(
                    name=name,
                    size=ent_len + len(prefix),
                    offset=ent_offset,
                    compressed_size=ent_len,
                    is_compressed=False,
                    is_encrypted=bool(key),
                    archive_path=str(path),
                    engine_id=self.engine_id,
                    extra={"prefix": prefix, "raw_len": ent_len},
                )
            )
        return entries

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        prefix: bytes = entry.extra.get("prefix", b"")
        raw_len: int = entry.extra.get("raw_len", entry.size)
        with path.open("rb") as f:
            f.seek(entry.offset)
            body = f.read(raw_len)
        return prefix + body

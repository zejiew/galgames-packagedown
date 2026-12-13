"""YU-RIS (.ypf) archive parser."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine


class YurisYPFEngine(BaseArchiveEngine):
    engine_id = "yuris_ypf"
    name = "YU-RIS Engine (YPF)"
    extensions = (".ypf",)
    description = "YU-RIS 引擎封包（支持常见版本 YPF 索引解析与 zlib 解压）"
    priority = 24

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith(b"YPF\x00")

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            magic = f.read(4)
            if magic != b"YPF\x00":
                return entries
            version, count, index_size = struct.unpack("<III", f.read(12))
            f.seek(32)  # Standard 32-byte YPF header
            index_data = f.read(index_size)

        pos = 0
        total = len(index_data)
        for _ in range(count):
            if pos + 5 > total:
                break
            _hash = struct.unpack_from("<I", index_data, pos)[0]
            pos += 4
            name_len = index_data[pos] ^ 0xFF
            pos += 1
            if pos + name_len + 18 > total:
                break
            raw_name = bytes(b ^ 0xFF for b in index_data[pos : pos + name_len])
            pos += name_len
            name = raw_name.decode("cp932", errors="replace").replace("\\", "/").lstrip("/")

            _file_type = index_data[pos]
            is_comp = index_data[pos + 1] != 0
            orig_size, comp_size = struct.unpack_from("<II", index_data, pos + 2)
            if version >= 0x1D6:
                offset = struct.unpack_from("<Q", index_data, pos + 10)[0]
                pos += 22
            else:
                offset = struct.unpack_from("<I", index_data, pos + 10)[0]
                pos += 18

            entries.append(
                ArchiveEntry(
                    name=name,
                    size=orig_size,
                    offset=offset,
                    compressed_size=comp_size,
                    is_compressed=is_comp,
                    archive_path=str(path),
                    engine_id=self.engine_id,
                )
            )
        return entries

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        with path.open("rb") as f:
            f.seek(entry.offset)
            raw = f.read(entry.compressed_size)
        if entry.is_compressed:
            try:
                return zlib.decompress(raw)
            except zlib.error:
                return raw
        return raw

"""Standard ZIP / APK / PK archive parser."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine


class StandardZipEngine(BaseArchiveEngine):
    engine_id = "standard_zip"
    name = "ZIP / APK / 标准压缩包"
    extensions = (".zip", ".apk", ".pak", ".dat", ".pk3")
    description = "标准 ZIP 及其衍生封包（大量独立游戏、Steam Galgame、手机移植版）"
    priority = 40

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith((b"PK\x03\x04", b"PK\x05\x06")) and zipfile.is_zipfile(path)

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                entries.append(
                    ArchiveEntry(
                        name=info.filename.replace("\\", "/").lstrip("/"),
                        size=info.file_size,
                        compressed_size=info.compress_size,
                        is_compressed=info.compress_type != zipfile.ZIP_STORED,
                        is_encrypted=bool(info.flag_bits & 0x1),
                        archive_path=str(path),
                        engine_id=self.engine_id,
                        extra={"zip_name": info.filename},
                    )
                )
        return entries

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        zip_name = entry.extra.get("zip_name", entry.name)
        with zipfile.ZipFile(path, "r") as zf:
            return zf.read(zip_name)

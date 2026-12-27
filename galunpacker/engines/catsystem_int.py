"""CatSystem2 (.int KIF) archive parser with encrypted-archive detection."""

from __future__ import annotations

from contextlib import contextmanager
import struct
from pathlib import Path
from typing import BinaryIO, Iterator, List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import (
    ArchiveEncryptionError,
    ArchiveSession,
    BaseArchiveEngine,
    ThreadLocalFileSession,
)


class CatSystem2Engine(BaseArchiveEngine):
    engine_id = "catsystem_int"
    name = "CatSystem2 (INT / KIF)"
    extensions = (".int",)
    description = "CatSystem2 引擎封包（支持未加密 KIF 解析，加密封包自动识别并交由 GARbro 兜底）"
    priority = 25

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith(b"KIF\x00")

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        has_key_entry = False
        raw_items = []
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
                    has_key_entry = True
                    continue
                offset, size = struct.unpack_from("<II", rec, 64)
                raw_items.append((name, offset, size))

        for name, offset, size in raw_items:
            entries.append(
                ArchiveEntry(
                    name=name,
                    size=size,
                    offset=offset,
                    compressed_size=size,
                    is_encrypted=has_key_entry,
                    archive_path=str(path),
                    engine_id=self.engine_id,
                )
            )
        return entries

    def read_entry_from_file(self, fh: BinaryIO, path: Path, entry: ArchiveEntry) -> bytes:
        if entry.is_encrypted:
            raise ArchiveEncryptionError(
                f"{path.name} 为加密 CatSystem2 KIF 封包（含 __key__.dat），需通过 GARbro 桥接解包"
            )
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

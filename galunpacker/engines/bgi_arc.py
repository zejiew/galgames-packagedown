"""BGI / Ethornell (.arc) archive parser (PackFile & BURIKO ARC20)."""

from __future__ import annotations

from contextlib import contextmanager
import struct
from pathlib import Path
from typing import BinaryIO, Iterator, List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import ArchiveSession, BaseArchiveEngine, ThreadLocalFileSession

BGI_V1_MAGIC = b"PackFile    "
BGI_V2_MAGIC = b"BURIKO ARC20"


class BGIArchiveEngine(BaseArchiveEngine):
    engine_id = "bgi_arc"
    name = "BGI / Ethornell (ARC)"
    extensions = (".arc",)
    description = "BGI / Ethornell 引擎封包（支持 PackFile v1 与 BURIKO ARC20 v2）"
    priority = 20

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith((BGI_V1_MAGIC, BGI_V2_MAGIC))

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            magic = f.read(12)
            count = struct.unpack("<I", f.read(4))[0]
            if magic == BGI_V1_MAGIC:
                entry_size = 32
                name_len = 16
            elif magic == BGI_V2_MAGIC:
                entry_size = 128
                name_len = 96
            else:
                return entries

            data_base = 16 + count * entry_size
            for _ in range(count):
                rec = f.read(entry_size)
                if len(rec) < entry_size:
                    break
                raw_name = rec[:name_len].split(b"\x00", 1)[0]
                name = raw_name.decode("cp932", errors="replace").replace("\\", "/").lstrip("/")
                offset, size = struct.unpack_from("<II", rec, name_len)
                entries.append(
                    ArchiveEntry(
                        name=name,
                        size=size,
                        offset=data_base + offset,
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

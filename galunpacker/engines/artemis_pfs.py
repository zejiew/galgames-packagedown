"""Artemis Engine (.pfs) archive parser (pf2 / pf6 / pf8 with SHA-1 XOR decryption)."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import struct
from pathlib import Path
from typing import BinaryIO, Iterator, List

from galunpacker.core.crypto import xor_repeating_key
from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import ArchiveSession, BaseArchiveEngine, ThreadLocalFileSession


class ArtemisPFSEngine(BaseArchiveEngine):
    engine_id = "artemis_pfs"
    name = "Artemis Engine (PFS)"
    extensions = (".pfs",)
    description = "Artemis 引擎封包（支持 pf2 / pf6 / pf8 格式及 SHA-1 密钥流自动解密）"
    priority = 12

    def can_handle(self, path: Path, header: bytes) -> bool:
        return len(header) >= 7 and header[:2] == b"pf" and header[2:3] in (b"2", b"6", b"8")

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            sig = f.read(3)
            if len(sig) < 3 or sig[:2] != b"pf":
                return entries
            version = chr(sig[2])
            index_size = struct.unpack("<I", f.read(4))[0]
            index_bytes = f.read(index_size)

        key: bytes = hashlib.sha1(index_bytes).digest() if version == "8" else b""
        pos = 0
        if len(index_bytes) < 4:
            return entries

        file_count = struct.unpack_from("<I", index_bytes, pos)[0]
        pos += 4

        for _ in range(file_count):
            if pos + 4 > len(index_bytes):
                break
            name_len = struct.unpack_from("<I", index_bytes, pos)[0]
            pos += 4
            min_meta = 20 if version == "2" else 12
            if pos + name_len + min_meta > len(index_bytes):
                break
            raw_name = index_bytes[pos : pos + name_len]
            pos += name_len
            try:
                name = raw_name.decode("utf-8")
            except UnicodeDecodeError:
                name = raw_name.decode("cp932", errors="replace")
            name = name.replace("\\", "/").lstrip("/")

            if version == "2":
                # pf2 stores 3 extra uint32 header/metadata fields before offset & size (20 bytes total)
                if pos + 20 > len(index_bytes):
                    break
                _u1, _u2, _u3, offset, size = struct.unpack_from("<IIIII", index_bytes, pos)
                pos += 20
            else:
                if pos + 12 > len(index_bytes):
                    break
                _unk, offset, size = struct.unpack_from("<III", index_bytes, pos)
                pos += 12

            entries.append(
                ArchiveEntry(
                    name=name,
                    size=size,
                    offset=offset,
                    compressed_size=size,
                    is_compressed=False,
                    is_encrypted=bool(key),
                    archive_path=str(path),
                    engine_id=self.engine_id,
                    extra={"key": key},
                )
            )
        return entries

    def read_entry_from_file(self, fh: BinaryIO, path: Path, entry: ArchiveEntry) -> bytes:
        fh.seek(entry.offset)
        data = fh.read(entry.size)
        key: bytes = entry.extra.get("key", b"")
        if key:
            return xor_repeating_key(data, key)
        return data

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

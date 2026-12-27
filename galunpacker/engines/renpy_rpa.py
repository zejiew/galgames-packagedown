"""Ren'Py (.rpa) archive engine parser (RPA-2.0, RPA-3.0, RPA-3.2)."""

from __future__ import annotations

import codecs
from contextlib import contextmanager
import io
import pickle
import zlib
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import ArchiveSession, BaseArchiveEngine, ThreadLocalFileSession


def _safe_codecs_encode(obj: Any, encoding: str = "latin1") -> bytes:
    if encoding.lower().replace("-", "") not in ("latin1", "iso88591", "utf8", "ascii"):
        raise pickle.UnpicklingError(f"Blocked unsupported codec in RPA index: {encoding}")
    return codecs.encode(obj, encoding)


class _RestrictedRPAUnpickler(pickle.Unpickler):
    """Safe unpickler for Ren'Py RPA indices preventing arbitrary code execution.

    RPA index payloads are pure dicts of lists/tuples/ints/strings/bytes.
    Protocol-2 pickled bytes may reference `_codecs.encode` or `__builtin__.bytes`.
    """

    _SAFE_GLOBALS = {
        ("_codecs", "encode"): _safe_codecs_encode,
        ("__builtin__", "bytes"): bytes,
        ("builtins", "bytes"): bytes,
        ("__builtin__", "bytearray"): bytearray,
        ("builtins", "bytearray"): bytearray,
    }

    def find_class(self, module: str, name: str) -> Any:
        allowed = self._SAFE_GLOBALS.get((module, name))
        if allowed is not None:
            return allowed
        raise pickle.UnpicklingError(f"Blocked unsafe global in RPA index: {module}.{name}")


def _safe_loads_rpa_index(raw_index: bytes) -> Dict[Any, Any]:
    unpickler = _RestrictedRPAUnpickler(io.BytesIO(raw_index), encoding="latin1")
    obj = unpickler.load()
    if not isinstance(obj, dict):
        raise pickle.UnpicklingError("RPA index root object is not a dict")
    return obj


class RenPyRPAEngine(BaseArchiveEngine):
    engine_id = "renpy_rpa"
    name = "Ren'Py (RPA)"
    extensions = (".rpa",)
    description = "Ren'Py 引擎封包（支持 RPA-2.0 / RPA-3.0 / RPA-3.2 及安全索引反混淆）"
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
            index = _safe_loads_rpa_index(raw_index)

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

    def read_entry_from_file(self, fh: BinaryIO, path: Path, entry: ArchiveEntry) -> bytes:
        prefix: bytes = entry.extra.get("prefix", b"")
        raw_len: int = entry.extra.get("raw_len", entry.size)
        fh.seek(entry.offset)
        body = fh.read(raw_len)
        return prefix + body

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

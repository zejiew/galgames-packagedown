"""KiriKiri2 / KiriKiriZ (.xp3 & self-extracting .exe) archive engine parser."""

from __future__ import annotations

from contextlib import contextmanager
import mmap
import struct
import zlib
from pathlib import Path
from typing import BinaryIO, Iterator, List, Optional

from galunpacker.core.crypto import xor_single_byte
from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import (
    ArchiveEncryptionError,
    ArchiveSession,
    BaseArchiveEngine,
    ThreadLocalFileSession,
)

XP3_MAGIC = b"XP3\r\n \n\x1a\x8b\x67\x01"


def _read_xp3_index_offset(fh: BinaryIO, base_offset: int, file_size: int) -> Optional[int]:
    """Read relative index offset for XP3 v1 or v2 starting at `base_offset`."""
    if base_offset + 19 > file_size:
        return None
    fh.seek(base_offset + 11)
    first_qword = struct.unpack("<Q", fh.read(8))[0]
    if first_qword == 0x17:
        if base_offset + 40 > file_size:
            return None
        _minor_ver, _flags, _index_size, index_offset = struct.unpack("<IBQQ", fh.read(21))
    else:
        index_offset = first_qword
    abs_idx = base_offset + index_offset
    if not (base_offset + 19 <= abs_idx < file_size):
        return None
    return index_offset


def _find_xp3_base_offset(path: Path, header: Optional[bytes] = None) -> Optional[int]:
    """Return byte offset where XP3 archive starts (0 for .xp3, >0 for self-extracting .exe)."""
    try:
        file_size = path.stat().st_size
    except OSError:
        return None
    if file_size < 32:
        return None

    if header is None:
        with path.open("rb") as f:
            header = f.read(16)

    if header.startswith(XP3_MAGIC):
        return 0

    # Support KiriKiri self-extracting .exe (PE stub followed by embedded XP3 archive)
    if path.suffix.lower() == ".exe" and header.startswith(b"MZ") and file_size >= 4096:
        try:
            with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                pos = 0x200
                while True:
                    hit = mm.find(XP3_MAGIC, pos)
                    if hit == -1:
                        return None
                    if _read_xp3_index_offset(f, hit, file_size) is not None:
                        return hit
                    pos = hit + len(XP3_MAGIC)
        except (OSError, ValueError):
            return None
    return None


class KiriKiriXP3Engine(BaseArchiveEngine):
    engine_id = "kirikiri_xp3"
    name = "KiriKiri2 / KiriKiriZ (XP3)"
    extensions = (".xp3", ".exe")
    description = "吉里吉里引擎封包（支持 XP3 v1/v2、EXE 内嵌 XP3、链式索引、分段 zlib 及加密检测）"
    priority = 10

    def can_handle(self, path: Path, header: bytes) -> bool:
        if header.startswith(XP3_MAGIC):
            return True
        if path.suffix.lower() == ".exe" and header.startswith(b"MZ"):
            return _find_xp3_base_offset(path, header) is not None
        return False

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        base_offset = _find_xp3_base_offset(path)
        if base_offset is None:
            return entries

        file_size = path.stat().st_size
        index_chunks = bytearray()

        with path.open("rb") as f:
            index_offset = _read_xp3_index_offset(f, base_offset, file_size)
            if index_offset is None:
                return entries

            cur_abs = base_offset + index_offset
            seen_offsets = set()
            while cur_abs not in seen_offsets and cur_abs < file_size:
                seen_offsets.add(cur_abs)
                f.seek(cur_abs)
                flag_byte = f.read(1)
                if not flag_byte:
                    break
                index_flags = flag_byte[0]

                if index_flags & 0x01:
                    sizes_raw = f.read(16)
                    if len(sizes_raw) < 16:
                        break
                    comp_size, _orig_size = struct.unpack("<QQ", sizes_raw)
                    index_chunks.extend(zlib.decompress(f.read(comp_size)))
                else:
                    size_raw = f.read(8)
                    if len(size_raw) < 8:
                        break
                    orig_size = struct.unpack("<Q", size_raw)[0]
                    index_chunks.extend(f.read(orig_size))

                # Bit 7 (0x80) signals a chained continuation index offset
                if index_flags & 0x80:
                    next_raw = f.read(8)
                    if len(next_raw) < 8:
                        break
                    next_rel = struct.unpack("<Q", next_raw)[0]
                    cur_abs = base_offset + next_rel
                else:
                    break

        pos = 0
        total_len = len(index_chunks)
        mv = memoryview(index_chunks)

        while pos + 12 <= total_len:
            chunk_sig = bytes(mv[pos : pos + 4])
            chunk_size = struct.unpack_from("<Q", mv, pos + 4)[0]
            pos += 12
            chunk_end = pos + chunk_size
            if chunk_end > total_len:
                break

            if chunk_sig == b"File":
                entry = self._parse_file_chunk(mv[pos:chunk_end], path, base_offset)
                if entry is not None:
                    entries.append(entry)
            pos = chunk_end

        return entries

    def _parse_file_chunk(self, chunk: memoryview, archive_path: Path, base_offset: int) -> ArchiveEntry | None:
        pos = 0
        end = len(chunk)
        name = ""
        orig_size = 0
        comp_size = 0
        is_encrypted = False
        adler32 = 0
        segments = []

        while pos + 12 <= end:
            sub_sig = bytes(chunk[pos : pos + 4])
            sub_size = struct.unpack_from("<Q", chunk, pos + 4)[0]
            pos += 12
            sub_end = pos + sub_size
            if sub_end > end:
                break

            if sub_sig == b"info":
                flags, orig_size, comp_size, name_len = struct.unpack_from("<IQQH", chunk, pos)
                is_encrypted = bool(flags & 0x80000000)
                name_bytes = bytes(chunk[pos + 22 : pos + 22 + name_len * 2])
                name = name_bytes.decode("utf-16-le", errors="replace").replace("\\", "/")
            elif sub_sig == b"segm":
                seg_pos = pos
                while seg_pos + 28 <= sub_end:
                    seg_flags, seg_offset, seg_orig, seg_comp = struct.unpack_from("<IQQQ", chunk, seg_pos)
                    segments.append({
                        "flags": seg_flags,
                        "offset": base_offset + seg_offset,
                        "orig_size": seg_orig,
                        "comp_size": seg_comp,
                    })
                    seg_pos += 28
            elif sub_sig == b"adlr":
                if sub_size >= 4:
                    adler32 = struct.unpack_from("<I", chunk, pos)[0]

            pos = sub_end

        if not name or not segments:
            return None

        return ArchiveEntry(
            name=name.lstrip("/"),
            size=orig_size,
            offset=segments[0]["offset"],
            compressed_size=comp_size,
            is_compressed=any(bool(s["flags"] & 0x07) for s in segments),
            is_encrypted=is_encrypted,
            archive_path=str(archive_path),
            engine_id=self.engine_id,
            extra={"segments": segments, "adler32": adler32},
        )

    def read_entry_from_file(self, fh: BinaryIO, path: Path, entry: ArchiveEntry) -> bytes:
        segments = entry.extra.get("segments", [])
        adler32 = entry.extra.get("adler32", 0)
        parts: List[bytes] = []

        for seg in segments:
            fh.seek(seg["offset"])
            raw = fh.read(seg["comp_size"])
            if seg["flags"] & 0x07:
                try:
                    raw = zlib.decompress(raw)
                except zlib.error as exc:
                    if entry.is_encrypted:
                        raise ArchiveEncryptionError(
                            f"{path.name} 使用商业加密（如 cxdec/TPM），需通过 GARbro 桥接解包"
                        ) from exc
                    raise
            parts.append(raw)

        data = b"".join(parts)
        if entry.is_encrypted:
            if adler32:
                key = adler32 & 0xFF
                candidate = xor_single_byte(data, key) if key else data
                if (zlib.adler32(candidate) & 0xFFFFFFFF) == adler32:
                    return candidate
                # Some archives mark the encrypted flag without transforming plaintext
                if (zlib.adler32(data) & 0xFFFFFFFF) == adler32:
                    return data
                raise ArchiveEncryptionError(
                    f"{path.name} 校验失败（疑似 cxdec / 厂商定制 XP3 加密），需通过 GARbro 桥接解包"
                )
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

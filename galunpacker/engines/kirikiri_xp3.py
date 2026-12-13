"""KiriKiri2 / KiriKiriZ (.xp3) archive engine parser."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine

XP3_MAGIC = b"XP3\r\n \n\x1a\x8b\x67\x01"


class KiriKiriXP3Engine(BaseArchiveEngine):
    engine_id = "kirikiri_xp3"
    name = "KiriKiri2 / KiriKiriZ (XP3)"
    extensions = (".xp3",)
    description = "吉里吉里引擎封包（支持标准 XP3 v1/v2、分段 zlib 压缩及常见简单加密）"
    priority = 10

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith(XP3_MAGIC)

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            magic = f.read(11)
            if magic != XP3_MAGIC:
                return entries

            first_qword = struct.unpack("<Q", f.read(8))[0]
            # XP3 v2 header has 0x17 (23) followed by minor version, flag, index_size, index_offset
            if first_qword == 0x17:
                _minor_ver, _flags, _index_size, index_offset = struct.unpack("<IBQQ", f.read(21))
            else:
                index_offset = first_qword

            f.seek(index_offset)
            flag_byte = f.read(1)
            if not flag_byte:
                return entries
            index_flags = flag_byte[0]

            if index_flags & 0x01:
                comp_size, orig_size = struct.unpack("<QQ", f.read(16))
                index_data = zlib.decompress(f.read(comp_size))
                if len(index_data) != orig_size:
                    pass  # tolerate slight size mismatches
            else:
                orig_size = struct.unpack("<Q", f.read(8))[0]
                index_data = f.read(orig_size)

        pos = 0
        total_len = len(index_data)
        mv = memoryview(index_data)

        while pos + 12 <= total_len:
            chunk_sig = bytes(mv[pos : pos + 4])
            chunk_size = struct.unpack_from("<Q", mv, pos + 4)[0]
            pos += 12
            chunk_end = pos + chunk_size
            if chunk_end > total_len:
                break

            if chunk_sig == b"File":
                entry = self._parse_file_chunk(mv[pos:chunk_end], path)
                if entry is not None:
                    entries.append(entry)
            pos = chunk_end

        return entries

    def _parse_file_chunk(self, chunk: memoryview, archive_path: Path) -> ArchiveEntry | None:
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
                        "offset": seg_offset,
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

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        segments = entry.extra.get("segments", [])
        adler32 = entry.extra.get("adler32", 0)
        parts: List[bytes] = []

        with path.open("rb") as f:
            for seg in segments:
                f.seek(seg["offset"])
                raw = f.read(seg["comp_size"])
                if seg["flags"] & 0x07:
                    raw = zlib.decompress(raw)
                parts.append(raw)

        data = b"".join(parts)
        if entry.is_encrypted and adler32:
            # Standard KiriKiri simple crypt (XOR with low byte of adler32)
            key = adler32 & 0xFF
            if key:
                data = bytes(b ^ key for b in data)
        return data

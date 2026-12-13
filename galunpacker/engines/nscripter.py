"""NScripter / ONScripter (.nsa / .sar / nscript.dat) archive & script parser."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine


def _decompress_lzss(data: bytes, expected_size: int) -> bytes:
    """NScripter LZSS decompression (256-byte ring buffer, 8-bit offset, 4-bit length)."""
    ring = bytearray(256)
    ring_pos = 239
    out = bytearray()
    bit_buf = 0
    bit_count = 0
    pos = 0
    n = len(data)

    def read_bits(count: int) -> int:
        nonlocal bit_buf, bit_count, pos
        while bit_count < count:
            if pos >= n:
                return 0
            bit_buf = (bit_buf << 8) | data[pos]
            pos += 1
            bit_count += 8
        bit_count -= count
        val = (bit_buf >> bit_count) & ((1 << count) - 1)
        return val

    while len(out) < expected_size and pos <= n:
        flag = read_bits(1)
        if flag:
            byte = read_bits(8)
            out.append(byte)
            ring[ring_pos] = byte
            ring_pos = (ring_pos + 1) & 0xFF
        else:
            offset = read_bits(8)
            length = read_bits(4) + 2
            for i in range(length):
                if len(out) >= expected_size:
                    break
                byte = ring[(offset + i) & 0xFF]
                out.append(byte)
                ring[ring_pos] = byte
                ring_pos = (ring_pos + 1) & 0xFF

    return bytes(out)


class NScripterEngine(BaseArchiveEngine):
    engine_id = "nscripter"
    name = "NScripter / ONScripter (NSA / SAR / nscript.dat)"
    extensions = (".nsa", ".sar", ".dat")
    description = "NScripter / ONScripter 封包及 nscript.dat 剧本解密"
    priority = 18

    def can_handle(self, path: Path, header: bytes) -> bool:
        name_lower = path.name.lower()
        if name_lower == "nscript.dat":
            return True
        ext = path.suffix.lower()
        if ext in (".nsa", ".sar") and len(header) >= 6:
            count, base_offset = struct.unpack_from(">HI", header, 0)
            return 0 < count < 100000 and 6 <= base_offset < path.stat().st_size
        return False

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        if path.name.lower() == "nscript.dat":
            size = path.stat().st_size
            return [
                ArchiveEntry(
                    name="nscript_decrypted.txt",
                    size=size,
                    offset=0,
                    compressed_size=size,
                    is_encrypted=True,
                    archive_path=str(path),
                    engine_id=self.engine_id,
                    extra={"mode": "nscript_dat"},
                )
            ]

        is_nsa = path.suffix.lower() == ".nsa"
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            count, base_offset = struct.unpack(">HI", f.read(6))
            for _ in range(count):
                name_bytes = bytearray()
                while True:
                    ch = f.read(1)
                    if not ch or ch == b"\x00":
                        break
                    name_bytes.extend(ch)
                name = name_bytes.decode("cp932", errors="replace").replace("\\", "/").lstrip("/")
                if is_nsa:
                    comp_type = struct.unpack(">B", f.read(1))[0]
                    offset, comp_size, orig_size = struct.unpack(">III", f.read(12))
                else:
                    comp_type = 0
                    offset, comp_size = struct.unpack(">II", f.read(8))
                    orig_size = comp_size

                entries.append(
                    ArchiveEntry(
                        name=name,
                        size=orig_size,
                        offset=base_offset + offset,
                        compressed_size=comp_size,
                        is_compressed=comp_type != 0,
                        archive_path=str(path),
                        engine_id=self.engine_id,
                        extra={"mode": "archive", "comp_type": comp_type},
                    )
                )
        return entries

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        mode = entry.extra.get("mode", "archive")
        if mode == "nscript_dat":
            raw = path.read_bytes()
            return bytes(b ^ 0x84 for b in raw)

        with path.open("rb") as f:
            f.seek(entry.offset)
            raw = f.read(entry.compressed_size)

        comp_type = entry.extra.get("comp_type", 0)
        if comp_type == 2:
            return _decompress_lzss(raw, entry.size)
        return raw

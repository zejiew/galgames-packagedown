"""NScripter / ONScripter (.nsa / .sar / nscript.dat) archive & script parser."""

from __future__ import annotations

import bz2
from contextlib import contextmanager
import struct
from pathlib import Path
from typing import BinaryIO, Iterator, List

from galunpacker.core.crypto import xor_single_byte
from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import ArchiveSession, BaseArchiveEngine, ThreadLocalFileSession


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


def _decompress_spb(data: bytes) -> bytes:
    """Decode NScripter SPB lossless bitmap stream into a standard 24-bit BMP."""
    if len(data) < 4:
        return data
    width, height = struct.unpack_from(">HH", data, 0)
    if width == 0 or height == 0:
        return data

    width_pad = (4 - (width * 3) % 4) % 4
    stride = width * 3 + width_pad
    total_size = stride * height + 54
    out = bytearray(total_size)

    # 24-bit BMP header
    out[0:2] = b"BM"
    struct.pack_into("<I", out, 2, total_size)
    out[10] = 54
    out[14] = 40
    struct.pack_into("<II", out, 18, width, height)
    out[26] = 1
    out[28] = 24

    pos = 4
    n = len(data)
    bit_buf = 0
    bit_count = 0

    def get_bits(cnt: int) -> int:
        nonlocal pos, bit_buf, bit_count
        while bit_count < cnt:
            if pos >= n:
                return -1
            bit_buf = (bit_buf << 8) | data[pos]
            pos += 1
            bit_count += 8
        bit_count -= cnt
        return (bit_buf >> bit_count) & ((1 << cnt) - 1)

    plane_pixels = width * height
    decomp = bytearray(plane_pixels + 8)

    for ch in range(3):
        count = 0
        c = get_bits(8)
        if c == -1:
            break
        decomp[count] = c & 0xFF
        count += 1

        while count < plane_pixels:
            nbit = get_bits(3)
            if nbit == -1:
                break
            if nbit == 0:
                val = c & 0xFF
                for _ in range(4):
                    if count < plane_pixels:
                        decomp[count] = val
                        count += 1
                continue
            if nbit == 7:
                b = get_bits(1)
                if b == -1:
                    break
                m = b + 1
            else:
                m = nbit + 2

            for _ in range(4):
                if m == 8:
                    nv = get_bits(8)
                    if nv == -1:
                        break
                    c = nv
                else:
                    k = get_bits(m)
                    if k == -1:
                        break
                    if k & 1:
                        c = (c + (k >> 1) + 1) & 0xFF
                    else:
                        c = (c - (k >> 1)) & 0xFF
                if count < plane_pixels:
                    decomp[count] = c & 0xFF
                    count += 1

        pbuf = stride * (height - 1) + ch + 54
        psbuf = 0
        for row in range(height):
            if row & 1:
                for _ in range(width):
                    out[pbuf] = decomp[psbuf]
                    psbuf += 1
                    pbuf -= 3
                pbuf -= stride - 3
            else:
                for _ in range(width):
                    out[pbuf] = decomp[psbuf]
                    psbuf += 1
                    pbuf += 3
                pbuf -= stride + 3

    return bytes(out)


class NScripterEngine(BaseArchiveEngine):
    engine_id = "nscripter"
    name = "NScripter / ONScripter (NSA / SAR / nscript.dat)"
    extensions = (".nsa", ".sar", ".dat")
    description = "NScripter / ONScripter 封包（支持 SPB / LZSS / NBZ 解压）及 nscript.dat 剧本解密"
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
                    meta = f.read(13)
                    if len(meta) < 13:
                        break
                    comp_type, offset, comp_size, orig_size = struct.unpack(">BIII", meta)
                else:
                    comp_type = 0
                    meta = f.read(8)
                    if len(meta) < 8:
                        break
                    offset, comp_size = struct.unpack(">II", meta)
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

    def read_entry_from_file(self, fh: BinaryIO, path: Path, entry: ArchiveEntry) -> bytes:
        mode = entry.extra.get("mode", "archive")
        if mode == "nscript_dat":
            fh.seek(0)
            return xor_single_byte(fh.read(), 0x84)

        fh.seek(entry.offset)
        raw = fh.read(entry.compressed_size)

        comp_type = entry.extra.get("comp_type", 0)
        if comp_type == 1:
            return _decompress_spb(raw)
        if comp_type == 2:
            return _decompress_lzss(raw, entry.size)
        if comp_type == 4 and len(raw) > 4:
            try:
                return bz2.decompress(raw[4:])
            except OSError:
                return raw
        return raw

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

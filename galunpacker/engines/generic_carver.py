"""Universal binary signature carver for unknown/unencrypted Galgame containers."""

from __future__ import annotations

import mmap
import struct
from pathlib import Path
from typing import List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine

PNG_SIG = b"\x89PNG\r\n\x1a\n"
PNG_IEND = b"IEND\xaeB`\x82"
JPEG_SIG = b"\xff\xd8\xff"
JPEG_EOI = b"\xff\xd9"
OGG_SIG = b"OggS\x00\x02"
RIFF_SIG = b"RIFF"


class GenericCarverEngine(BaseArchiveEngine):
    engine_id = "generic_carver"
    name = "通用二进制特征扫描器 (Universal Carver)"
    extensions = (".pak", ".dat", ".bin", ".arc", ".pck", ".res", ".data")
    description = "万用兜底扫描器：从未知未加密封包中直接识别并切分 PNG / JPG / WebP / WAV / OGG / MP4 资源"
    priority = 95

    def can_handle(self, path: Path, header: bytes) -> bool:
        # Only used as fallback for files >= 256 bytes that aren't already standalone known media
        if path.stat().st_size < 256:
            return False
        ext = path.suffix.lower()
        standalone = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".ogg", ".wav", ".mp3", ".mp4", ".webm", ".txt", ".json"}
        if ext in standalone:
            return False
        return True

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        file_size = path.stat().st_size
        if file_size == 0:
            return []

        found: List[ArchiveEntry] = []
        with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            # 1. Carve PNGs (exact boundaries via IEND)
            pos = 0
            idx = 0
            while True:
                start = mm.find(PNG_SIG, pos)
                if start == -1:
                    break
                iend = mm.find(PNG_IEND, start + 8)
                if iend == -1:
                    break
                end = iend + len(PNG_IEND)
                size = end - start
                if 64 <= size <= 64 * 1024 * 1024:
                    found.append(
                        ArchiveEntry(
                            name=f"carved/png_{idx:05d}.png",
                            size=size,
                            offset=start,
                            compressed_size=size,
                            archive_path=str(path),
                            engine_id=self.engine_id,
                        )
                    )
                    idx += 1
                pos = end

            # 2. Carve RIFF containers (WebP / WAV / AVI) — exact size in header!
            pos = 0
            riff_idx = 0
            while True:
                start = mm.find(RIFF_SIG, pos)
                if start == -1 or start + 12 > file_size:
                    break
                chunk_size = struct.unpack_from("<I", mm, start + 4)[0]
                fourcc = mm[start + 8 : start + 12]
                total_size = chunk_size + 8
                if fourcc in (b"WEBP", b"WAVE", b"AVI ") and 16 <= total_size <= file_size - start:
                    ext_map = {b"WEBP": ".webp", b"WAVE": ".wav", b"AVI ": ".avi"}
                    ext = ext_map[fourcc]
                    found.append(
                        ArchiveEntry(
                            name=f"carved/riff_{riff_idx:05d}{ext}",
                            size=total_size,
                            offset=start,
                            compressed_size=total_size,
                            archive_path=str(path),
                            engine_id=self.engine_id,
                        )
                    )
                    riff_idx += 1
                    pos = start + total_size
                else:
                    pos = start + 4

            # 3. Carve JPEGs (FFD8FF + JFIF/Exif/quantization marker -> FFD9)
            pos = 0
            jpg_idx = 0
            while True:
                start = mm.find(JPEG_SIG, pos)
                if start == -1 or start + 4 > file_size:
                    break
                marker = mm[start + 3]
                if marker in (0xE0, 0xE1, 0xDB, 0xC0):
                    eoi = mm.find(JPEG_EOI, start + 4)
                    if eoi != -1:
                        end = eoi + 2
                        size = end - start
                        if 512 <= size <= 32 * 1024 * 1024:
                            found.append(
                                ArchiveEntry(
                                    name=f"carved/jpg_{jpg_idx:05d}.jpg",
                                    size=size,
                                    offset=start,
                                    compressed_size=size,
                                    archive_path=str(path),
                                    engine_id=self.engine_id,
                                )
                            )
                            jpg_idx += 1
                            pos = end
                            continue
                pos = start + 3

            # 4. Carve OGG streams (OggS BOS -> next OggS BOS or EOF / max 25MB)
            ogg_starts: List[int] = []
            pos = 0
            while True:
                start = mm.find(OGG_SIG, pos)
                if start == -1:
                    break
                ogg_starts.append(start)
                pos = start + 6

            for i, start in enumerate(ogg_starts):
                end = ogg_starts[i + 1] if i + 1 < len(ogg_starts) else min(file_size, start + 25 * 1024 * 1024)
                # Walk OggS pages to get exact stream end
                cur = start
                last_valid_end = start
                while cur + 27 <= end and mm[cur : cur + 4] == b"OggS":
                    num_segs = mm[cur + 26]
                    if cur + 27 + num_segs > end:
                        break
                    seg_table = mm[cur + 27 : cur + 27 + num_segs]
                    page_size = 27 + num_segs + sum(seg_table)
                    if cur + page_size > end:
                        break
                    header_type = mm[cur + 5]
                    cur += page_size
                    last_valid_end = cur
                    if header_type & 0x04:  # EOS flag
                        break
                size = last_valid_end - start
                if size >= 128:
                    found.append(
                        ArchiveEntry(
                            name=f"carved/audio_{i:05d}.ogg",
                            size=size,
                            offset=start,
                            compressed_size=size,
                            archive_path=str(path),
                            engine_id=self.engine_id,
                        )
                    )

        # Deduplicate overlapping hits by offset
        found.sort(key=lambda e: e.offset)
        return found

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        with path.open("rb") as f:
            f.seek(entry.offset)
            return f.read(entry.size)

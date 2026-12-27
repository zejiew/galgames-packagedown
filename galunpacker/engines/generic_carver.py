"""Universal binary signature carver for unknown/unencrypted Galgame containers."""

from __future__ import annotations

from contextlib import contextmanager
import mmap
import struct
from pathlib import Path
from typing import BinaryIO, Iterator, List, Optional

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import ArchiveSession, BaseArchiveEngine, ThreadLocalFileSession

PNG_SIG = b"\x89PNG\r\n\x1a\n"
PNG_IEND = b"IEND\xaeB`\x82"
JPEG_SIG = b"\xff\xd8\xff"
OGG_SIG = b"OggS\x00\x02"
RIFF_SIG = b"RIFF"
FTYP_SIG = b"ftyp"

_MP4_BOX_TYPES = {
    b"ftyp",
    b"moov",
    b"mdat",
    b"free",
    b"skip",
    b"wide",
    b"pnot",
    b"udta",
    b"meta",
    b"uuid",
    b"styp",
    b"sidx",
    b"moof",
    b"mfra",
    b"pdin",
    b"mehd",
}


def _find_jpeg_end(mm: mmap.mmap, start: int, file_size: int, max_size: int = 32 * 1024 * 1024) -> Optional[int]:
    """Walk JPEG segment headers accurately so embedded Exif thumbnail EOI markers do not truncate."""
    limit = min(file_size, start + max_size)
    cur = start + 2  # past SOI (FF D8)

    while cur + 2 <= limit:
        if mm[cur] != 0xFF:
            return None
        while cur < limit and mm[cur] == 0xFF:
            cur += 1
        if cur >= limit:
            return None

        marker = mm[cur]
        cur += 1

        if marker == 0xD9:  # EOI
            return cur
        if marker == 0xD8:  # Unexpected nested SOI outside APPn
            return None
        if marker in (0x00, 0x01) or 0xD0 <= marker <= 0xD7:
            continue

        if cur + 2 > limit:
            return None
        seg_len = (mm[cur] << 8) | mm[cur + 1]
        if seg_len < 2 or cur + seg_len > limit:
            return None
        cur += seg_len

        if marker == 0xDA:  # Start of Scan (SOS) -> scan entropy-coded data for real marker
            while cur < limit:
                ff = mm.find(b"\xff", cur, limit)
                if ff == -1 or ff + 1 >= limit:
                    return None
                nxt = mm[ff + 1]
                if nxt == 0x00 or nxt == 0xFF or (0xD0 <= nxt <= 0xD7):
                    cur = ff + 2
                    continue
                cur = ff
                break
    return None


def _carve_mp4_end(mm: mmap.mmap, start: int, file_size: int) -> Optional[tuple[int, str]]:
    """Walk top-level ISO BMFF boxes starting at `start` (ftyp box) and return (end, ext)."""
    if start < 0 or start + 16 > file_size:
        return None
    ftyp_size = struct.unpack_from(">I", mm, start)[0]
    if not (16 <= ftyp_size <= 256) or start + ftyp_size > file_size:
        return None
    brand = mm[start + 8 : start + 12]
    if not all(32 <= b <= 126 for b in brand):
        return None

    cur = start
    has_moov = False
    has_mdat = False
    box_count = 0

    while cur + 8 <= file_size:
        box_size = struct.unpack_from(">I", mm, cur)[0]
        box_type = mm[cur + 4 : cur + 8]
        if box_type not in _MP4_BOX_TYPES:
            break
        if box_size == 1:
            if cur + 16 > file_size:
                break
            box_size = struct.unpack_from(">Q", mm, cur + 8)[0]
            if box_size < 16:
                break
        elif box_size == 0:
            box_size = file_size - cur
        elif box_size < 8:
            break

        if cur + box_size > file_size:
            break
        if box_type == b"moov":
            has_moov = True
        elif box_type == b"mdat":
            has_mdat = True
        cur += box_size
        box_count += 1
        if box_count > 10000:
            break

    if not (has_moov and has_mdat) or (cur - start) < 128:
        return None
    ext = ".m4a" if brand == b"M4A " else ".mp4"
    return cur, ext


class GenericCarverEngine(BaseArchiveEngine):
    engine_id = "generic_carver"
    name = "通用二进制特征扫描器 (Universal Carver)"
    extensions = (".pak", ".dat", ".bin", ".arc", ".pck", ".res", ".data")
    description = "万用兜底扫描器：从未知未加密封包中直接识别并切分 PNG / JPG / WebP / WAV / AVI / OGG / MP4 资源"
    priority = 95

    def can_handle(self, path: Path, header: bytes) -> bool:
        # Only used as fallback for files >= 256 bytes that aren't already standalone known media
        if path.stat().st_size < 256:
            return False
        ext = path.suffix.lower()
        standalone = {
            ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif",
            ".ogg", ".wav", ".mp3", ".mp4", ".m4a", ".webm", ".txt", ".json",
        }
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

            # 2. Carve RIFF containers (WebP / WAV / AVI) — exact size in header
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

            # 3. Carve ISO BMFF MP4 / M4A containers
            pos = 4
            mp4_idx = 0
            while True:
                ftyp_pos = mm.find(FTYP_SIG, pos)
                if ftyp_pos == -1:
                    break
                start = ftyp_pos - 4
                carved = _carve_mp4_end(mm, start, file_size)
                if carved is not None:
                    end, ext = carved
                    size = end - start
                    found.append(
                        ArchiveEntry(
                            name=f"carved/video_{mp4_idx:05d}{ext}",
                            size=size,
                            offset=start,
                            compressed_size=size,
                            archive_path=str(path),
                            engine_id=self.engine_id,
                        )
                    )
                    mp4_idx += 1
                    pos = end + 4
                else:
                    pos = ftyp_pos + 4

            # 4. Carve JPEGs via accurate segment walking (handles Exif thumbnails safely)
            pos = 0
            jpg_idx = 0
            while True:
                start = mm.find(JPEG_SIG, pos)
                if start == -1 or start + 4 > file_size:
                    break
                marker = mm[start + 3]
                if marker in (0xE0, 0xE1, 0xE2, 0xDB, 0xC0, 0xC2):
                    end = _find_jpeg_end(mm, start, file_size)
                    if end is not None:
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

            # 5. Carve OGG streams (OggS BOS -> walk pages to EOS)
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

        # True interval deduplication: keep outer/earlier containers, drop nested overlapping hits
        found.sort(key=lambda e: (e.offset, -e.size))
        deduped: List[ArchiveEntry] = []
        last_end = 0
        for entry in found:
            if entry.offset < last_end:
                continue
            deduped.append(entry)
            last_end = entry.offset + entry.size
        return deduped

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

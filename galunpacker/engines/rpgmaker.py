"""RPG Maker archive & encrypted asset parser (RGSSAD / RGSS2A / RGSS3A / MV / MZ)."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine

RGSSAD_MAGIC = b"RGSSAD\x00"
RPGMV_MAGIC = b"RPGMV\x00\x00\x00"
PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _advance_key(key: int) -> int:
    return (key * 7 + 3) & 0xFFFFFFFF


def _decrypt_rgss_bytes(data: bytes, key: int) -> bytes:
    out = bytearray(data)
    cur_key = key
    i = 0
    n = len(out)
    while i < n:
        key_bytes = struct.pack("<I", cur_key)
        for j in range(4):
            if i + j >= n:
                break
            out[i + j] ^= key_bytes[j]
        cur_key = _advance_key(cur_key)
        i += 4
    return bytes(out)


class RPGMakerEngine(BaseArchiveEngine):
    engine_id = "rpgmaker"
    name = "RPG Maker (RGSSAD / MV / MZ)"
    extensions = (".rgssad", ".rgss2a", ".rgss3a", ".rpgmvp", ".png_", ".rpgmvo", ".ogg_", ".rpgmvm", ".m4a_")
    description = "RPG Maker XP/VX/Ace 封包及 MV/MZ 加密图片音频资源"
    priority = 15

    def can_handle(self, path: Path, header: bytes) -> bool:
        if header.startswith(RGSSAD_MAGIC):
            return True
        ext = path.suffix.lower()
        if ext in (".rpgmvp", ".png_", ".rpgmvo", ".ogg_", ".rpgmvm", ".m4a_"):
            return header.startswith(RPGMV_MAGIC) or len(header) >= 32
        return False

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        with path.open("rb") as f:
            header = f.read(16)

        if header.startswith(RGSSAD_MAGIC):
            version = header[7]
            if version in (1, 2):
                return self._list_rgss_v1(path)
            if version == 3:
                return self._list_rgss_v3(path)
            return []

        # Single encrypted MV/MZ file
        ext_map = {
            ".rpgmvp": ".png",
            ".png_": ".png",
            ".rpgmvo": ".ogg",
            ".ogg_": ".ogg",
            ".rpgmvm": ".m4a",
            ".m4a_": ".m4a",
        }
        out_name = path.stem + ext_map.get(path.suffix.lower(), ".bin")
        size = max(0, path.stat().st_size - 16)
        return [
            ArchiveEntry(
                name=out_name,
                size=size,
                offset=16,
                compressed_size=size,
                is_compressed=False,
                is_encrypted=True,
                archive_path=str(path),
                engine_id=self.engine_id,
                extra={"mode": "mv_single", "orig_ext": path.suffix.lower()},
            )
        ]

    def _list_rgss_v1(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        key = 0xDEADCAFE
        file_size = path.stat().st_size

        with path.open("rb") as f:
            f.seek(8)
            while f.tell() + 4 <= file_size:
                name_len = struct.unpack("<I", f.read(4))[0] ^ key
                key = _advance_key(key)
                if name_len == 0 or name_len > 1024:
                    break
                raw_name = bytearray(f.read(name_len))
                for i in range(name_len):
                    raw_name[i] ^= key & 0xFF
                    key = _advance_key(key)
                name = raw_name.decode("utf-8", errors="replace").replace("\\", "/").lstrip("/")

                size = struct.unpack("<I", f.read(4))[0] ^ key
                key = _advance_key(key)
                offset = f.tell()
                entries.append(
                    ArchiveEntry(
                        name=name,
                        size=size,
                        offset=offset,
                        compressed_size=size,
                        is_encrypted=True,
                        archive_path=str(path),
                        engine_id=self.engine_id,
                        extra={"mode": "rgss", "key": key},
                    )
                )
                f.seek(offset + size)
        return entries

    def _list_rgss_v3(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with path.open("rb") as f:
            f.seek(8)
            base_key = struct.unpack("<I", f.read(4))[0]
            key = (base_key * 9 + 3) & 0xFFFFFFFF

            while True:
                chunk = f.read(16)
                if len(chunk) < 16:
                    break
                offset, size, file_key, name_len = struct.unpack("<IIII", chunk)
                offset ^= key
                size ^= key
                file_key ^= key
                name_len ^= key
                if offset == 0:
                    break
                raw_name = bytearray(f.read(name_len))
                key_bytes = struct.pack("<I", key)
                for i in range(name_len):
                    raw_name[i] ^= key_bytes[i % 4]
                name = raw_name.decode("utf-8", errors="replace").replace("\\", "/").lstrip("/")
                entries.append(
                    ArchiveEntry(
                        name=name,
                        size=size,
                        offset=offset,
                        compressed_size=size,
                        is_encrypted=True,
                        archive_path=str(path),
                        engine_id=self.engine_id,
                        extra={"mode": "rgss", "key": file_key},
                    )
                )
        return entries

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        mode = entry.extra.get("mode", "rgss")
        if mode == "mv_single":
            return self._decrypt_mv_single(path, entry.extra.get("orig_ext", ""))

        with path.open("rb") as f:
            f.seek(entry.offset)
            raw = f.read(entry.size)
        return _decrypt_rgss_bytes(raw, entry.extra.get("key", 0))

    @staticmethod
    def _decrypt_mv_single(path: Path, orig_ext: str) -> bytes:
        raw = path.read_bytes()
        if len(raw) < 32:
            return raw
        body = bytearray(raw[16:])
        if orig_ext in (".rpgmvp", ".png_"):
            # First 16 bytes of a PNG are deterministic: \x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR
            body[:16] = PNG_HEADER
        else:
            # Try locating System.json encryptionKey in parent directories
            key_bytes = RPGMakerEngine._find_mv_key(path)
            if key_bytes and len(key_bytes) == 16:
                for i in range(16):
                    body[i] ^= key_bytes[i]
        return bytes(body)

    @staticmethod
    def _find_mv_key(path: Path) -> bytes | None:
        import json

        for parent in path.parents:
            sys_json = parent / "data" / "System.json"
            if sys_json.is_file():
                try:
                    data = json.loads(sys_json.read_text(encoding="utf-8"))
                    hex_key = data.get("encryptionKey", "")
                    if len(hex_key) == 32:
                        return bytes.fromhex(hex_key)
                except Exception:
                    return None
        return None

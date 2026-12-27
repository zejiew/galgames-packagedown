"""RPG Maker archive & encrypted asset parser (RGSSAD / RGSS2A / RGSS3A / MV / MZ)."""

from __future__ import annotations

from contextlib import contextmanager
import struct
from pathlib import Path
from typing import BinaryIO, Iterator, List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import (
    ArchiveEncryptionError,
    ArchiveSession,
    BaseArchiveEngine,
    ThreadLocalFileSession,
)

RGSSAD_MAGIC = b"RGSSAD\x00"
RPGMV_MAGIC = b"RPGMV\x00\x00\x00"
PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _advance_key(key: int) -> int:
    return (key * 7 + 3) & 0xFFFFFFFF


def _decrypt_rgss_bytes(data: bytes, key: int) -> bytes:
    n = len(data)
    if n == 0:
        return data
    num_words = (n + 3) // 4
    ks = bytearray(num_words * 4)
    cur_key = key & 0xFFFFFFFF
    pack_into = struct.pack_into
    for pos in range(0, num_words * 4, 4):
        pack_into("<I", ks, pos, cur_key)
        cur_key = (cur_key * 7 + 3) & 0xFFFFFFFF

    out = bytearray(n)
    mv_d = memoryview(data)
    mv_k = memoryview(ks)
    chunk = 65536
    for off in range(0, n, chunk):
        end = min(off + chunk, n)
        size = end - off
        d_int = int.from_bytes(mv_d[off:end], "little")
        k_int = int.from_bytes(mv_k[off:end], "little")
        out[off:end] = (d_int ^ k_int).to_bytes(size, "little")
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

        # Single encrypted MV/MZ file — preserve meaningful RPG Maker subfolder path (img/*, audio/*)
        ext_map = {
            ".rpgmvp": ".png",
            ".png_": ".png",
            ".rpgmvo": ".ogg",
            ".ogg_": ".ogg",
            ".rpgmvm": ".m4a",
            ".m4a_": ".m4a",
        }
        out_name = path.stem + ext_map.get(path.suffix.lower(), ".bin")
        rel_parts = list(path.parts)
        for anchor in ("img", "audio", "movies"):
            for i in range(len(rel_parts) - 2, -1, -1):
                if rel_parts[i].lower() == anchor:
                    out_name = "/".join((*rel_parts[i:-1], out_name))
                    break
            else:
                continue
            break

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

    def read_entry_from_file(self, fh: BinaryIO, path: Path, entry: ArchiveEntry) -> bytes:
        mode = entry.extra.get("mode", "rgss")
        if mode == "mv_single":
            return self._decrypt_mv_single(
                path,
                entry.extra.get("orig_ext", ""),
                custom_hex_key=entry.extra.get("rpgmaker_key"),
            )

        fh.seek(entry.offset)
        raw = fh.read(entry.size)
        return _decrypt_rgss_bytes(raw, entry.extra.get("key", 0))

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        mode = entry.extra.get("mode", "rgss")
        if mode == "mv_single":
            return self._decrypt_mv_single(
                path,
                entry.extra.get("orig_ext", ""),
                custom_hex_key=entry.extra.get("rpgmaker_key"),
            )

        with path.open("rb") as f:
            return self.read_entry_from_file(f, path, entry)

    @contextmanager
    def open_session(self, path: Path) -> Iterator[ArchiveSession]:
        if path.suffix.lower() in (".rgssad", ".rgss2a", ".rgss3a"):
            session: ArchiveSession = ThreadLocalFileSession(self, path)
        else:
            session = ArchiveSession(self, path)
        try:
            yield session
        finally:
            session.close()

    @staticmethod
    def _decrypt_mv_single(path: Path, orig_ext: str, custom_hex_key: str | None = None) -> bytes:
        raw = path.read_bytes()
        if len(raw) < 32:
            return raw
        body = bytearray(raw[16:])
        if orig_ext in (".rpgmvp", ".png_"):
            # First 16 bytes of a PNG are deterministic: \x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR
            body[:16] = PNG_HEADER
        else:
            key_bytes = None
            if custom_hex_key and len(custom_hex_key.strip()) == 32:
                try:
                    key_bytes = bytes.fromhex(custom_hex_key.strip())
                except ValueError:
                    key_bytes = None
            if key_bytes is None:
                key_bytes = RPGMakerEngine._find_mv_key(path)
            if key_bytes and len(key_bytes) == 16:
                for i in range(16):
                    body[i] ^= key_bytes[i]
            else:
                raise ArchiveEncryptionError(
                    f"RPG Maker MV/MZ 加密音频 {path.name} 缺少 System.json encryptionKey"
                )
        return bytes(body)

    @staticmethod
    def _find_mv_key(path: Path) -> bytes | None:
        import json

        for parent in path.parents:
            for rel_sys in (Path("data") / "System.json", Path("www") / "data" / "System.json"):
                sys_json = parent / rel_sys
                if sys_json.is_file():
                    try:
                        data = json.loads(sys_json.read_text(encoding="utf-8"))
                        hex_key = data.get("encryptionKey", "")
                        if len(hex_key) == 32:
                            return bytes.fromhex(hex_key)
                    except Exception:
                        continue
        return None

"""Standard ZIP / APK / PK archive parser with thread-local handle reuse & CJK filename recovery."""

from __future__ import annotations

from contextlib import contextmanager
import threading
import zipfile
from pathlib import Path
from typing import Iterator, List

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import ArchiveSession, BaseArchiveEngine


def _decode_zip_filename(info: zipfile.ZipInfo) -> str:
    """Recover CP932/GB18030 filenames from non-UTF8 ZIP entries that Python decoded as CP437."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name.replace("\\", "/").lstrip("/")
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name.replace("\\", "/").lstrip("/")
    for enc in ("utf-8", "cp932", "gb18030"):
        try:
            decoded = raw.decode(enc)
            return decoded.replace("\\", "/").lstrip("/")
        except UnicodeDecodeError:
            continue
    return name.replace("\\", "/").lstrip("/")


class _ThreadLocalZipSession(ArchiveSession):
    """Caches one opened ZipFile per worker thread so the Central Directory is parsed once per thread."""

    def __init__(self, engine: BaseArchiveEngine, path: Path) -> None:
        super().__init__(engine, path)
        self._local = threading.local()
        self._handles: List[zipfile.ZipFile] = []
        self._lock = threading.Lock()

    def _get_zf(self) -> zipfile.ZipFile:
        zf = getattr(self._local, "zf", None)
        if zf is None:
            zf = zipfile.ZipFile(self.path, "r")
            self._local.zf = zf
            with self._lock:
                self._handles.append(zf)
        return zf

    def read_entry(self, entry: ArchiveEntry) -> bytes:
        zip_name = entry.extra.get("zip_name", entry.name)
        return self._get_zf().read(zip_name)

    def close(self) -> None:
        with self._lock:
            for zf in self._handles:
                try:
                    zf.close()
                except Exception:
                    pass
            self._handles.clear()


class StandardZipEngine(BaseArchiveEngine):
    engine_id = "standard_zip"
    name = "ZIP / APK / 标准压缩包"
    extensions = (".zip", ".apk", ".pak", ".dat", ".pk3")
    description = "标准 ZIP 及其衍生封包（大量独立游戏、Steam Galgame、手机移植版，支持日/中文名修复）"
    priority = 40

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith((b"PK\x03\x04", b"PK\x05\x06")) and zipfile.is_zipfile(path)

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        entries: List[ArchiveEntry] = []
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                entries.append(
                    ArchiveEntry(
                        name=_decode_zip_filename(info),
                        size=info.file_size,
                        compressed_size=info.compress_size,
                        is_compressed=info.compress_type != zipfile.ZIP_STORED,
                        is_encrypted=bool(info.flag_bits & 0x1),
                        archive_path=str(path),
                        engine_id=self.engine_id,
                        extra={"zip_name": info.filename},
                    )
                )
        return entries

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        zip_name = entry.extra.get("zip_name", entry.name)
        with zipfile.ZipFile(path, "r") as zf:
            return zf.read(zip_name)

    @contextmanager
    def open_session(self, path: Path) -> Iterator[ArchiveSession]:
        session = _ThreadLocalZipSession(self, path)
        try:
            yield session
        finally:
            session.close()

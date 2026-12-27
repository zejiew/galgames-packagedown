"""Base class for all Galgame archive engine plugins."""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
import threading
from typing import BinaryIO, Iterator, List, Tuple

from galunpacker.core.models import ArchiveEntry, EngineInfo


class ArchiveEncryptionError(Exception):
    """Raised when an archive entry uses unsupported commercial encryption (triggers GARbro fallback)."""


class ArchiveSession:
    """Per-archive extraction session allowing handle/index reuse across entries."""

    def __init__(self, engine: "BaseArchiveEngine", path: Path) -> None:
        self.engine = engine
        self.path = path

    def read_entry(self, entry: ArchiveEntry) -> bytes:
        return self.engine.read_entry(self.path, entry)

    def close(self) -> None:
        pass


class ThreadLocalFileSession(ArchiveSession):
    """Thread-safe session caching one read-only binary handle per worker thread."""

    def __init__(self, engine: "BaseArchiveEngine", path: Path) -> None:
        super().__init__(engine, path)
        self._local = threading.local()
        self._handles: List[BinaryIO] = []
        self._lock = threading.Lock()

    def get_file(self) -> BinaryIO:
        fh = getattr(self._local, "fh", None)
        if fh is None or fh.closed:
            fh = self.path.open("rb")
            self._local.fh = fh
            with self._lock:
                self._handles.append(fh)
        return fh

    def read_entry(self, entry: ArchiveEntry) -> bytes:
        return self.engine.read_entry_from_file(self.get_file(), self.path, entry)

    def close(self) -> None:
        with self._lock:
            for fh in self._handles:
                try:
                    fh.close()
                except Exception:
                    pass
            self._handles.clear()


class BaseArchiveEngine(ABC):
    """Interface every archive parser plugin implements."""

    engine_id: str = ""
    name: str = ""
    extensions: Tuple[str, ...] = ()
    description: str = ""
    priority: int = 50  # Lower number = higher priority during auto-detection
    is_external: bool = False
    prefer_streaming: bool = False  # True = extract via single-pass iter_entries_data()

    def info(self) -> EngineInfo:
        return EngineInfo(
            id=self.engine_id,
            name=self.name,
            extensions=list(self.extensions),
            description=self.description,
            priority=self.priority,
            is_external=self.is_external,
            available=self.is_available(),
            note=self.availability_note(),
        )

    def is_available(self) -> bool:
        return True

    def availability_note(self) -> str:
        return ""

    @abstractmethod
    def can_handle(self, path: Path, header: bytes) -> bool:
        """Fast check using file extension and first 64 bytes of the file."""

    @abstractmethod
    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        """Parse archive index and return all entries."""

    @abstractmethod
    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        """Read and decompress/decrypt a single entry's raw bytes."""

    def read_entry_from_file(self, fh: BinaryIO, path: Path, entry: ArchiveEntry) -> bytes:
        """Fast path reading from an already-open binary handle when supported."""
        return self.read_entry(path, entry)

    def iter_entries_data(self, path: Path) -> Iterator[Tuple[ArchiveEntry, bytes]]:
        """Yield (entry, data) pairs. Engines can override for streaming speed."""
        with self.open_session(path) as session:
            for entry in self.list_entries(path):
                yield entry, session.read_entry(entry)

    @contextmanager
    def open_session(self, path: Path) -> Iterator[ArchiveSession]:
        """Open a reusable session for reading multiple entries from `path`."""
        session = ArchiveSession(self, path)
        try:
            yield session
        finally:
            session.close()

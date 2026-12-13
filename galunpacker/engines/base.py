"""Base class for all Galgame archive engine plugins."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterator, List, Tuple

from galunpacker.core.models import ArchiveEntry, EngineInfo


class BaseArchiveEngine(ABC):
    """Interface every archive parser plugin implements."""

    engine_id: str = ""
    name: str = ""
    extensions: Tuple[str, ...] = ()
    description: str = ""
    priority: int = 50  # Lower number = higher priority during auto-detection
    is_external: bool = False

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

    def iter_entries_data(self, path: Path) -> Iterator[Tuple[ArchiveEntry, bytes]]:
        """Yield (entry, data) pairs. Engines can override for streaming speed."""
        for entry in self.list_entries(path):
            yield entry, self.read_entry(path, entry)

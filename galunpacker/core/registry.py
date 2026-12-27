"""Plugin registry and automatic engine detection."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Dict, List, Optional, Type

from galunpacker.core.logging_utils import get_logger
from galunpacker.core.models import EngineInfo
from galunpacker.engines.base import BaseArchiveEngine

logger = get_logger("registry")


class EngineRegistry:
    """Central registry for built-in and user-supplied engine plugins."""

    def __init__(self) -> None:
        self._engines: Dict[str, BaseArchiveEngine] = {}

    def register(self, engine: BaseArchiveEngine) -> None:
        self._engines[engine.engine_id] = engine

    def get(self, engine_id: str) -> Optional[BaseArchiveEngine]:
        return self._engines.get(engine_id)

    def all_engines(self) -> List[BaseArchiveEngine]:
        return sorted(self._engines.values(), key=lambda e: (e.priority, e.engine_id))

    def list_info(self) -> List[EngineInfo]:
        return [e.info() for e in self.all_engines()]

    def detect(
        self,
        path: Path,
        allow_carver: bool = True,
        allow_external: bool = False,
    ) -> Optional[BaseArchiveEngine]:
        """Detect the highest-priority engine capable of parsing `path`."""
        if not path.is_file():
            return None
        try:
            with path.open("rb") as f:
                header = f.read(64)
        except OSError:
            return None

        for engine in self.all_engines():
            if not engine.is_available():
                continue
            if engine.engine_id == "generic_carver" and not allow_carver:
                continue
            if engine.is_external and not allow_external:
                continue
            try:
                if engine.can_handle(path, header):
                    return engine
            except Exception as exc:
                logger.debug("Engine %s can_handle(%s) failed: %s", engine.engine_id, path.name, exc)
                continue
        return None

    def load_external_plugins(self, plugin_dir: Path) -> int:
        """Dynamically load custom `.py` engine plugins from a directory."""
        if not plugin_dir.is_dir():
            logger.warning("External plugin directory does not exist: %s", plugin_dir)
            return 0
        loaded = 0
        for py_file in sorted(plugin_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            try:
                spec = importlib.util.spec_from_file_location(f"galunpacker_plugin_{py_file.stem}", py_file)
                if not spec or not spec.loader:
                    continue
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                for attr in vars(module).values():
                    if (
                        isinstance(attr, type)
                        and issubclass(attr, BaseArchiveEngine)
                        and attr is not BaseArchiveEngine
                        and getattr(attr, "engine_id", "")
                    ):
                        inst = attr()
                        self.register(inst)
                        logger.info("Loaded external plugin engine: %s (%s)", inst.engine_id, py_file.name)
                        loaded += 1
            except Exception as exc:
                logger.warning("Failed to load plugin %s: %s", py_file, exc)
        return loaded


registry = EngineRegistry()

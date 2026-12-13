"""Built-in archive engine parsers registration."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from galunpacker.engines.artemis_pfs import ArtemisPFSEngine
from galunpacker.engines.bgi_arc import BGIArchiveEngine
from galunpacker.engines.catsystem_int import CatSystem2Engine
from galunpacker.engines.generic_carver import GenericCarverEngine
from galunpacker.engines.kirikiri_xp3 import KiriKiriXP3Engine
from galunpacker.engines.majiro_arc import MajiroArchiveEngine
from galunpacker.engines.nscripter import NScripterEngine
from galunpacker.engines.renpy_rpa import RenPyRPAEngine
from galunpacker.engines.rpgmaker import RPGMakerEngine
from galunpacker.engines.standard_archive import StandardZipEngine
from galunpacker.engines.unity_engine import UnityArchiveEngine
from galunpacker.engines.yuris_ypf import YurisYPFEngine

_REGISTERED = False


def register_builtin_engines(extra_plugin_dir: Optional[Path] = None) -> None:
    """Register all built-in Galgame engine parsers into the global registry."""
    from galunpacker.core.registry import registry

    global _REGISTERED
    if not _REGISTERED:
        for engine in (
            KiriKiriXP3Engine(),
            RenPyRPAEngine(),
            ArtemisPFSEngine(),
            RPGMakerEngine(),
            NScripterEngine(),
            BGIArchiveEngine(),
            MajiroArchiveEngine(),
            YurisYPFEngine(),
            CatSystem2Engine(),
            UnityArchiveEngine(),
            StandardZipEngine(),
            GenericCarverEngine(),
        ):
            registry.register(engine)
        _REGISTERED = True

    if extra_plugin_dir is not None:
        registry.load_external_plugins(extra_plugin_dir)

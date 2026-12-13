"""Unity engine (.assets / .unity3d / .bundle / .resource) extractor via optional UnityPy."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Iterator, List, Tuple

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine

try:
    import UnityPy  # type: ignore

    HAS_UNITYPY = True
except ImportError:
    HAS_UNITYPY = False


class UnityArchiveEngine(BaseArchiveEngine):
    engine_id = "unity_assets"
    name = "Unity Engine (AssetBundle / .assets)"
    extensions = (".assets", ".unity3d", ".bundle", ".ab")
    description = "Unity 引擎资源包（提取 Texture2D / Sprite / AudioClip / TextAsset，需可选依赖 UnityPy）"
    priority = 30

    def is_available(self) -> bool:
        return HAS_UNITYPY

    def availability_note(self) -> str:
        return "" if HAS_UNITYPY else "未安装 UnityPy，运行 pip install UnityPy 即可启用"

    def can_handle(self, path: Path, header: bytes) -> bool:
        if not HAS_UNITYPY:
            return False
        if header.startswith((b"UnityFS", b"UnityWeb", b"UnityRaw")):
            return True
        return path.suffix.lower() in self.extensions

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        if not HAS_UNITYPY:
            return []
        env = UnityPy.load(str(path))
        entries: List[ArchiveEntry] = []
        idx = 0
        for obj in env.objects:
            if obj.type.name not in ("Texture2D", "Sprite", "AudioClip", "TextAsset"):
                continue
            try:
                data = obj.read()
                name = getattr(data, "m_Name", "") or getattr(data, "name", "") or f"unity_{obj.type.name}_{idx}"
                ext = {
                    "Texture2D": ".png",
                    "Sprite": ".png",
                    "AudioClip": ".wav",
                    "TextAsset": ".txt",
                }[obj.type.name]
                entries.append(
                    ArchiveEntry(
                        name=f"{obj.type.name.lower()}/{name}{ext}",
                        size=0,
                        archive_path=str(path),
                        engine_id=self.engine_id,
                        extra={"path_id": obj.path_id, "obj_type": obj.type.name},
                    )
                )
                idx += 1
            except Exception:
                continue
        return entries

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        for ent, data in self.iter_entries_data(path):
            if ent.extra.get("path_id") == entry.extra.get("path_id"):
                return data
        return b""

    def iter_entries_data(self, path: Path) -> Iterator[Tuple[ArchiveEntry, bytes]]:
        if not HAS_UNITYPY:
            return
        env = UnityPy.load(str(path))
        idx = 0
        for obj in env.objects:
            if obj.type.name not in ("Texture2D", "Sprite", "AudioClip", "TextAsset"):
                continue
            try:
                data = obj.read()
                name = getattr(data, "m_Name", "") or getattr(data, "name", "") or f"unity_{obj.type.name}_{idx}"
                idx += 1
                if obj.type.name in ("Texture2D", "Sprite"):
                    buf = io.BytesIO()
                    data.image.save(buf, format="PNG")
                    payload = buf.getvalue()
                    ext = ".png"
                elif obj.type.name == "TextAsset":
                    raw_script = getattr(data, "m_Script", "")
                    payload = raw_script.encode("utf-8") if isinstance(raw_script, str) else bytes(raw_script)
                    ext = ".txt"
                elif obj.type.name == "AudioClip":
                    samples = getattr(data, "samples", {})
                    if not samples:
                        continue
                    sample_name, payload = next(iter(samples.items()))
                    ext = Path(sample_name).suffix or ".wav"
                else:
                    continue

                entry = ArchiveEntry(
                    name=f"{obj.type.name.lower()}/{name}{ext}",
                    size=len(payload),
                    archive_path=str(path),
                    engine_id=self.engine_id,
                )
                yield entry, payload
            except Exception:
                continue

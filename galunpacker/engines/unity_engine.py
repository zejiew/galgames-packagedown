"""Unity engine (.assets / .unity3d / .bundle / .resource) extractor via optional UnityPy."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Iterator, List, Optional, Tuple

from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine

try:
    import UnityPy  # type: ignore

    HAS_UNITYPY = True
except ImportError:
    HAS_UNITYPY = False

_SUPPORTED_TYPES = ("Texture2D", "Sprite", "AudioClip", "TextAsset")


class UnityArchiveEngine(BaseArchiveEngine):
    engine_id = "unity_assets"
    name = "Unity Engine (AssetBundle / .assets)"
    extensions = (".assets", ".unity3d", ".bundle", ".ab")
    description = "Unity 引擎资源包（提取 Texture2D / Sprite / AudioClip / TextAsset，需可选依赖 UnityPy）"
    priority = 30
    prefer_streaming = True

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

    @staticmethod
    def _extract_object_payload(obj: Any, idx: int) -> Optional[Tuple[str, bytes]]:
        """Decode a single supported UnityPy object into (virtual_name, payload)."""
        obj_type = obj.type.name
        data = obj.read()
        name = getattr(data, "m_Name", "") or getattr(data, "name", "") or f"unity_{obj_type}_{idx}"

        if obj_type in ("Texture2D", "Sprite"):
            img = getattr(data, "image", None)
            if img is None:
                return None
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return f"{obj_type.lower()}/{name}.png", buf.getvalue()

        if obj_type == "TextAsset":
            raw_script = getattr(data, "m_Script", "")
            payload = raw_script.encode("utf-8") if isinstance(raw_script, str) else bytes(raw_script)
            return f"{obj_type.lower()}/{name}.txt", payload

        if obj_type == "AudioClip":
            samples = getattr(data, "samples", {})
            if not samples:
                return None
            sample_name, payload = next(iter(samples.items()))
            ext = Path(sample_name).suffix or ".wav"
            return f"{obj_type.lower()}/{name}{ext}", payload

        return None

    def list_entries(self, path: Path) -> List[ArchiveEntry]:
        if not HAS_UNITYPY:
            return []
        env = UnityPy.load(str(path))
        entries: List[ArchiveEntry] = []
        idx = 0
        for obj in env.objects:
            if obj.type.name not in _SUPPORTED_TYPES:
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
        if not HAS_UNITYPY:
            return b""
        target_id = entry.extra.get("path_id")
        env = UnityPy.load(str(path))
        idx = 0
        for obj in env.objects:
            if obj.type.name not in _SUPPORTED_TYPES:
                continue
            if target_id is not None and obj.path_id != target_id:
                idx += 1
                continue
            try:
                extracted = self._extract_object_payload(obj, idx)
                if extracted is not None:
                    return extracted[1]
            except Exception:
                return b""
            idx += 1
        return b""

    def iter_entries_data(self, path: Path) -> Iterator[Tuple[ArchiveEntry, bytes]]:
        if not HAS_UNITYPY:
            return
        env = UnityPy.load(str(path))
        idx = 0
        for obj in env.objects:
            if obj.type.name not in _SUPPORTED_TYPES:
                continue
            try:
                extracted = self._extract_object_payload(obj, idx)
                idx += 1
                if extracted is None:
                    continue
                virtual_name, payload = extracted
                entry = ArchiveEntry(
                    name=virtual_name,
                    size=len(payload),
                    archive_path=str(path),
                    engine_id=self.engine_id,
                    extra={"path_id": obj.path_id, "obj_type": obj.type.name},
                )
                yield entry, payload
            except Exception:
                continue

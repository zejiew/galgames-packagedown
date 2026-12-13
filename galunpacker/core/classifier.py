"""Smart heuristic classifier for Galgame assets (CG / Sprite / BG / Video / Audio / Script / UI)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from galunpacker.core.models import AssetCategory

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tga", ".tlg", ".dds", ".gif", ".tif", ".tiff", ".pcx"}
VIDEO_EXTS = {".mp4", ".webm", ".mpg", ".mpeg", ".wmv", ".avi", ".ogv", ".mkv", ".mov", ".m4v", ".flv", ".bik", ".usm"}
AUDIO_EXTS = {".ogg", ".wav", ".mp3", ".flac", ".m4a", ".opus", ".aac", ".wma", ".nwa", ".adx", ".hca", ".mid"}
SCRIPT_EXTS = {".ks", ".tjs", ".rpy", ".rpyc", ".ast", ".scn", ".ws2", ".snr", ".mes", ".mjo", ".txt"}

_UI_TOKENS = re.compile(
    r"(^|[/\\_\-])(ui|sys|system|gui|button|btn|icon|cursor|window|frame|config|menu|font|logo|thumb|thumbnail|thum|mask|rule|effect|eff|part|bar|slider|check)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_SPRITE_TOKENS = re.compile(
    r"(^|[/\\_\-])(fg|fgimage|chara|char|stand|st|tachi|sprite|bust|face|pose|chr|ch|body|head|dress|cloth|costume|npc|actor)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_CG_TOKENS = re.compile(
    r"(^|[/\\_\-])(cg|ev|event|evcg|eventcg|scene|still|gallery|hcg|ending|edcg|opcg|visual|illust|cutin|cgimage)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_BG_TOKENS = re.compile(
    r"(^|[/\\_\-])(bg|bgimage|background|haikei|stage|back|place|room|sky|street|school)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_SCRIPT_PATH_TOKENS = re.compile(
    r"(^|[/\\_\-])(scenario|script|scripts|story|text|ks|ast|data|map\d+|commonevents)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)


def classify_asset(
    virtual_path: str,
    width: Optional[int] = None,
    height: Optional[int] = None,
    has_alpha: Optional[bool] = None,
) -> AssetCategory:
    """Classify an asset into CG, Sprite (立绘), BG, Video (OP/ED), Audio, Script, UI, or Other."""
    norm = virtual_path.replace("\\", "/")
    p = Path(norm)
    ext = p.suffix.lower()
    name_lower = p.name.lower()

    if ext in VIDEO_EXTS:
        return AssetCategory.VIDEO

    if ext in AUDIO_EXTS:
        return AssetCategory.AUDIO

    if ext in SCRIPT_EXTS:
        # Exclude obvious non-story metadata text files
        if name_lower in ("readme.txt", "license.txt", "changelog.txt", "version.txt", "credits.txt"):
            return AssetCategory.OTHER
        return AssetCategory.SCRIPT

    if ext == ".json":
        if _SCRIPT_PATH_TOKENS.search(norm) or name_lower.startswith(("map", "commonevents", "actors", "dialog", "story")):
            return AssetCategory.SCRIPT
        return AssetCategory.OTHER

    if ext in IMAGE_EXTS:
        # 1. Strong path/name keyword signals
        if _UI_TOKENS.search(norm):
            return AssetCategory.UI
        if _CG_TOKENS.search(norm):
            return AssetCategory.CG
        if _SPRITE_TOKENS.search(norm):
            return AssetCategory.SPRITE
        if _BG_TOKENS.search(norm):
            return AssetCategory.BG

        # 2. Visual property heuristics
        if width is not None and height is not None:
            area = width * height
            if max(width, height) <= 256 or area < 45_000:
                return AssetCategory.UI
            if has_alpha is True:
                return AssetCategory.SPRITE
            ratio = width / max(height, 1)
            if width >= 640 and height >= 360 and 1.15 <= ratio <= 2.45:
                return AssetCategory.CG
            if height > width:
                return AssetCategory.SPRITE
            return AssetCategory.CG

        # Fallback for unclassified images without dimensions
        return AssetCategory.CG

    return AssetCategory.OTHER

"""Smart heuristic classifier for Galgame assets (CG / Sprite / BG / Video / Audio BGM·Voice·SE / Script / UI)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Set

from galunpacker.core.models import AssetCategory

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tga", ".tlg", ".dds", ".gif", ".tif", ".tiff", ".pcx"}
VIDEO_EXTS = {".mp4", ".webm", ".mpg", ".mpeg", ".wmv", ".avi", ".ogv", ".mkv", ".mov", ".m4v", ".flv", ".bik", ".usm"}
AUDIO_EXTS = {".ogg", ".wav", ".mp3", ".flac", ".m4a", ".opus", ".aac", ".wma", ".nwa", ".adx", ".hca", ".mid"}
SCRIPT_EXTS = {".ks", ".tjs", ".rpy", ".rpyc", ".ast", ".scn", ".ws2", ".snr", ".mes", ".mjo", ".txt"}
IMAGE_CATEGORIES: Set[AssetCategory] = {
    AssetCategory.CG,
    AssetCategory.SPRITE,
    AssetCategory.BG,
    AssetCategory.UI,
}

# Tightened UI tokens (avoid false positives on scene names like `bar` or chapter folders like `part1`)
_UI_TOKENS = re.compile(
    r"(^|[/\\_\-])(ui|sys|gui|button|btn|icon|cursor|window|msgbox|textbox|config|menu|font|logo|thumb|thumbnail|thum|mask|slider|check|gauge|dialogbox|titlebtn|sysimage)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_SPRITE_TOKENS = re.compile(
    r"(^|[/\\_\-])(fg|fgimage|chara|char|stand|tachi|sprite|bust|face|pose|chr|body|head|dress|cloth|costume|npc|actor|pictures_ch)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_CG_TOKENS = re.compile(
    r"(^|[/\\_\-])(cg|ev|event|evcg|eventcg|scene|still|gallery|hcg|ending|edcg|opcg|visual|illust|cutin|cgimage)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_BG_TOKENS = re.compile(
    r"(^|[/\\_\-])(bg|bgimage|background|haikei|stage|back|place|room|sky|street|school|battleback\d*)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_SCRIPT_PATH_TOKENS = re.compile(
    r"(^|[/\\_\-])(scenario|script|scripts|story|text|ks|ast|map\d+|commonevents)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)

# Audio subcategory heuristics (BGM / Voice / SE)
_VOICE_TOKENS = re.compile(
    r"(^|[/\\_\-])(voice|vo|cv|koe|speech|serif|talk|charavo|v\d{2,})([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_BGM_TOKENS = re.compile(
    r"(^|[/\\_\-])(bgm|music|song|track|soundtrack|ost|opening|ending|theme|title_?bgm|op_?song|ed_?song)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)
_SE_TOKENS = re.compile(
    r"(^|[/\\_\-])(se|sfx|sound|sysse|systemse|bgs|me|ambient|env|click|hover|cancel|cursor_?se)([/\\_\-.0-9]|$)",
    re.IGNORECASE,
)


def classify_audio_subcategory(virtual_path: str) -> Optional[str]:
    """Classify an audio path into 'voice', 'bgm', 'se', or None."""
    norm = virtual_path.replace("\\", "/")
    if _VOICE_TOKENS.search(norm):
        return "voice"
    if _BGM_TOKENS.search(norm):
        return "bgm"
    if _SE_TOKENS.search(norm):
        return "se"
    return None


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
        # 1. Strong path/name keyword signals (explicit CG/BG/Sprite take precedence over ambiguous folder names)
        if _CG_TOKENS.search(norm):
            return AssetCategory.CG
        if _SPRITE_TOKENS.search(norm):
            return AssetCategory.SPRITE
        if _BG_TOKENS.search(norm):
            return AssetCategory.BG
        if _UI_TOKENS.search(norm):
            return AssetCategory.UI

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


def predict_possible_categories(virtual_path: str) -> Set[AssetCategory]:
    """Return the set of categories an asset could possibly land in before reading its bytes.

    Used to pre-filter archive entries before expensive extraction/decoding.
    """
    norm = virtual_path.replace("\\", "/")
    p = Path(norm)
    ext = p.suffix.lower()
    name_lower = p.name.lower()

    if ext in VIDEO_EXTS:
        return {AssetCategory.VIDEO}

    if ext in AUDIO_EXTS:
        return {AssetCategory.AUDIO}

    if ext in SCRIPT_EXTS:
        if name_lower in ("readme.txt", "license.txt", "changelog.txt", "version.txt", "credits.txt"):
            return {AssetCategory.OTHER}
        return {AssetCategory.SCRIPT}

    if ext == ".json":
        if _SCRIPT_PATH_TOKENS.search(norm) or name_lower.startswith(("map", "commonevents", "actors", "dialog", "story")):
            return {AssetCategory.SCRIPT}
        return {AssetCategory.OTHER}

    if ext in IMAGE_EXTS:
        if _CG_TOKENS.search(norm):
            return {AssetCategory.CG}
        if _SPRITE_TOKENS.search(norm):
            return {AssetCategory.SPRITE}
        if _BG_TOKENS.search(norm):
            return {AssetCategory.BG}
        if _UI_TOKENS.search(norm):
            return {AssetCategory.UI}
        return set(IMAGE_CATEGORIES)

    # Extensionless or generic binary blobs could carry raw TLG headers or be OTHER
    if ext in ("", ".bin", ".dat", ".img"):
        return set(IMAGE_CATEGORIES) | {AssetCategory.OTHER}
    return {AssetCategory.OTHER}


def might_match_categories(virtual_path: str, allowed_cats: Optional[Set[AssetCategory]]) -> bool:
    """Fast pre-filter check before reading/decoding an archive entry or loose file."""
    if allowed_cats is None:
        return True
    return bool(predict_possible_categories(virtual_path) & allowed_cats)

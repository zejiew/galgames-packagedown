"""Core data structures for GalUnpacker."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


class AssetCategory(str, Enum):
    """High-level Galgame resource classification."""

    CG = "cg"              # Event CG / Scene CG
    SPRITE = "sprite"      # 立绘 (Character standing art / expressions)
    BG = "bg"              # 背景 (Backgrounds)
    VIDEO = "video"        # OP / ED / Movie cutscenes
    AUDIO = "audio"        # BGM / SE / Voice
    SCRIPT = "script"      # 剧情文本 / Scenario scripts
    UI = "ui"              # System UI / Icons / Buttons
    OTHER = "other"        # Uncategorized assets

    @property
    def label_zh(self) -> str:
        mapping = {
            AssetCategory.CG: "CG 插画",
            AssetCategory.SPRITE: "角色立绘",
            AssetCategory.BG: "场景背景",
            AssetCategory.VIDEO: "OP / ED 视频",
            AssetCategory.AUDIO: "BGM / 语音 / 音效",
            AssetCategory.SCRIPT: "剧情文本",
            AssetCategory.UI: "界面素材",
            AssetCategory.OTHER: "其他资源",
        }
        return mapping[self]


@dataclass(slots=True)
class EngineInfo:
    """Metadata describing a supported Galgame engine parser."""

    id: str
    name: str
    extensions: List[str]
    description: str
    priority: int = 50
    is_external: bool = False
    available: bool = True
    note: str = ""


@dataclass(slots=True)
class ArchiveEntry:
    """A single file entry inside a Galgame archive or game directory."""

    name: str
    size: int
    offset: int = 0
    compressed_size: int = 0
    is_compressed: bool = False
    is_encrypted: bool = False
    archive_path: str = ""
    engine_id: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DialogueLine:
    """A single parsed dialogue or narration line from a scenario script."""

    speaker: str
    text: str
    source_file: str = ""
    line_number: int = 0


@dataclass(slots=True)
class ExtractedAsset:
    """Record of an extracted and optionally converted/classified asset."""

    original_name: str
    output_path: str
    category: AssetCategory
    size: int
    engine_id: str
    subcategory: Optional[str] = None
    converted_from: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    has_alpha: Optional[bool] = None
    dialogue_count: int = 0


@dataclass(slots=True)
class ExtractOptions:
    """Configuration for an extraction run."""

    output_dir: str
    categories: Optional[List[AssetCategory]] = None  # None = all categories
    convert_images: bool = True         # Convert TLG/BMP/TGA/RPGMVP/DDS -> PNG
    parse_scripts: bool = True          # Parse scenario scripts into readable TXT/JSON
    transcode_video: bool = False       # Optional FFmpeg transcoding to MP4
    organize_by_category: bool = True   # Place into cg/, sprite/, bg/, video/, audio/, script/
    use_external_bridge: bool = True    # Allow GARbro fallback for unknown encrypted archives
    use_carver_fallback: bool = True    # Fallback to binary signature carving if no engine matches
    max_workers: int = 8
    overwrite: bool = True
    garbro_path: Optional[str] = None
    ffmpeg_path: Optional[str] = None
    rpgmaker_key: Optional[str] = None  # Optional 32-hex-char MV/MZ encryptionKey override


@dataclass(slots=True)
class ProgressEvent:
    """Live progress payload emitted during scan or extraction."""

    stage: str              # "scan", "extract", "decode", "script", "done", "error"
    current: int
    total: int
    message: str
    current_file: str = ""


ProgressCallback = Callable[[ProgressEvent], None]


@dataclass(slots=True)
class ScanResult:
    """Result of inspecting a file or game directory before extraction."""

    target_path: str
    detected_engines: List[str] = field(default_factory=list)
    archive_files: List[Dict[str, Any]] = field(default_factory=list)
    total_entries: int = 0
    total_size: int = 0
    entries_preview: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


@dataclass(slots=True)
class ExtractResult:
    """Summary of a completed extraction job."""

    target_path: str
    output_dir: str
    engines_used: List[str] = field(default_factory=list)
    assets: List[ExtractedAsset] = field(default_factory=list)
    category_counts: Dict[str, int] = field(default_factory=dict)
    total_dialogue_lines: int = 0
    script_export_txt: Optional[str] = None
    script_export_json: Optional[str] = None
    elapsed_seconds: float = 0.0
    cancelled: bool = False
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target_path": self.target_path,
            "output_dir": self.output_dir,
            "engines_used": self.engines_used,
            "total_assets": len(self.assets),
            "category_counts": self.category_counts,
            "total_dialogue_lines": self.total_dialogue_lines,
            "script_export_txt": self.script_export_txt,
            "script_export_json": self.script_export_json,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "cancelled": self.cancelled,
            "errors": self.errors,
            "assets": [
                {
                    "original_name": a.original_name,
                    "output_path": a.output_path,
                    "category": a.category.value,
                    "category_zh": a.category.label_zh,
                    "subcategory": a.subcategory,
                    "size": a.size,
                    "engine_id": a.engine_id,
                    "converted_from": a.converted_from,
                    "width": a.width,
                    "height": a.height,
                    "has_alpha": a.has_alpha,
                    "dialogue_count": a.dialogue_count,
                }
                for a in self.assets
            ],
        }

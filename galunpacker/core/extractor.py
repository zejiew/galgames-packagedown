"""High-speed parallel Galgame asset scanner and extraction orchestrator."""

from __future__ import annotations

import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from galunpacker.bridges.external_tools import ExternalToolBridge
from galunpacker.core.classifier import (
    AUDIO_EXTS,
    IMAGE_EXTS,
    SCRIPT_EXTS,
    VIDEO_EXTS,
    classify_asset,
)
from galunpacker.core.models import (
    ArchiveEntry,
    AssetCategory,
    DialogueLine,
    ExtractedAsset,
    ExtractOptions,
    ExtractResult,
    ProgressCallback,
    ProgressEvent,
    ScanResult,
)
from galunpacker.core.registry import registry
from galunpacker.decoders.image_decoder import decode_image_bytes, inspect_image_bytes
from galunpacker.decoders.script_parser import export_dialogues, parse_script_bytes
from galunpacker.engines import register_builtin_engines

LOOSE_MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | SCRIPT_EXTS | {".json"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules", "savedata", "save", "saves", "logs"}


def _safe_rel_path(name: str) -> Path:
    """Sanitize archive entry name to prevent path traversal."""
    cleaned = name.replace("\\", "/").lstrip("/")
    parts = [p for p in cleaned.split("/") if p not in ("", ".", "..")]
    # Sanitize Windows-illegal characters
    safe_parts = []
    for part in parts:
        for ch in '<>:"|?*':
            part = part.replace(ch, "_")
        safe_parts.append(part)
    return Path(*safe_parts) if safe_parts else Path("unnamed.bin")


def _emit(cb: Optional[ProgressCallback], stage: str, current: int, total: int, message: str, current_file: str = "") -> None:
    if cb is not None:
        try:
            cb(ProgressEvent(stage=stage, current=current, total=total, message=message, current_file=current_file))
        except Exception:
            pass


def _discover_targets(target: Path, allow_carver: bool) -> Tuple[List[Tuple[Path, str]], List[Path]]:
    """Return (detected_archives: [(path, engine_id)], loose_files: [path])."""
    register_builtin_engines()
    archives: List[Tuple[Path, str]] = []
    loose_files: List[Path] = []

    if target.is_file():
        eng = registry.detect(target, allow_carver=allow_carver)
        if eng is not None:
            archives.append((target, eng.engine_id))
        elif target.suffix.lower() in LOOSE_MEDIA_EXTS:
            loose_files.append(target)
        return archives, loose_files

    for item in sorted(target.rglob("*")):
        if any(part.lower() in SKIP_DIR_NAMES for part in item.parts):
            continue
        if not item.is_file():
            continue
        ext = item.suffix.lower()
        # First check dedicated engines (without generic carver)
        eng = registry.detect(item, allow_carver=False)
        if eng is not None:
            archives.append((item, eng.engine_id))
            continue
        if ext in LOOSE_MEDIA_EXTS:
            loose_files.append(item)
        elif allow_carver and ext in (".pak", ".dat", ".bin", ".arc", ".pck", ".res", ".data"):
            carver = registry.detect(item, allow_carver=True)
            if carver is not None:
                archives.append((item, carver.engine_id))

    return archives, loose_files


def scan_target(target_path: str, allow_carver: bool = True, max_preview: int = 200) -> ScanResult:
    """Inspect a file or game directory and return detected engines and entry preview."""
    register_builtin_engines()
    target = Path(target_path).resolve()
    result = ScanResult(target_path=str(target))
    if not target.exists():
        result.warnings.append(f"路径不存在: {target}")
        return result

    archives, loose_files = _discover_targets(target, allow_carver=allow_carver)
    engines_seen: Set[str] = set()

    for arc_path, engine_id in archives:
        eng = registry.get(engine_id)
        if eng is None:
            continue
        try:
            entries = eng.list_entries(arc_path)
        except Exception as exc:
            result.warnings.append(f"解析 {arc_path.name} 失败 ({engine_id}): {exc}")
            continue

        if not entries and engine_id == "generic_carver":
            continue

        engines_seen.add(eng.name)
        arc_size = sum(e.size for e in entries)
        result.archive_files.append({
            "path": str(arc_path),
            "name": arc_path.name,
            "engine_id": engine_id,
            "engine_name": eng.name,
            "entry_count": len(entries),
            "size": arc_size,
        })
        result.total_entries += len(entries)
        result.total_size += arc_size

        for entry in entries:
            if len(result.entries_preview) >= max_preview:
                break
            cat = classify_asset(entry.name)
            result.entries_preview.append({
                "name": entry.name,
                "size": entry.size,
                "category": cat.value,
                "category_zh": cat.label_zh,
                "engine_id": engine_id,
                "archive": arc_path.name,
                "encrypted": entry.is_encrypted,
            })

    if loose_files:
        engines_seen.add("散装游戏资源 (Loose Files)")
        loose_size = sum(p.stat().st_size for p in loose_files)
        result.total_entries += len(loose_files)
        result.total_size += loose_size
        result.archive_files.append({
            "path": str(target),
            "name": "散装文件目录",
            "engine_id": "loose_files",
            "engine_name": "散装游戏资源",
            "entry_count": len(loose_files),
            "size": loose_size,
        })
        for lf in loose_files:
            if len(result.entries_preview) >= max_preview:
                break
            rel = str(lf.relative_to(target)) if target.is_dir() else lf.name
            cat = classify_asset(rel)
            result.entries_preview.append({
                "name": rel.replace("\\", "/"),
                "size": lf.stat().st_size,
                "category": cat.value,
                "category_zh": cat.label_zh,
                "engine_id": "loose_files",
                "archive": target.name,
                "encrypted": False,
            })

    result.detected_engines = sorted(engines_seen)
    return result


def extract_target(
    target_path: str,
    options: ExtractOptions,
    progress_cb: Optional[ProgressCallback] = None,
) -> ExtractResult:
    """Extract, decode, classify, and parse assets from a file or entire game directory."""
    t0 = time.perf_counter()
    register_builtin_engines()
    target = Path(target_path).resolve()
    out_root = Path(options.output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    res = ExtractResult(target_path=str(target), output_dir=str(out_root))
    if not target.exists():
        res.errors.append(f"目标路径不存在: {target}")
        return res

    bridge = ExternalToolBridge(
        garbro_path=options.garbro_path,
        ffmpeg_path=options.ffmpeg_path,
    )
    allowed_cats: Optional[Set[AssetCategory]] = set(options.categories) if options.categories else None

    _emit(progress_cb, "scan", 0, 1, "正在扫描游戏封包与资源目录...")
    archives, loose_files = _discover_targets(target, allow_carver=options.use_carver_fallback)

    # Build unified work queue
    archive_tasks: List[Tuple[Path, str, ArchiveEntry]] = []
    engines_used: Set[str] = set()
    garbro_fallback_archives: List[Path] = []

    for arc_path, engine_id in archives:
        eng = registry.get(engine_id)
        if eng is None:
            continue
        try:
            entries = eng.list_entries(arc_path)
        except Exception as exc:
            res.errors.append(f"索引解析失败 {arc_path.name}: {exc}")
            if options.use_external_bridge and bridge.garbro_exe:
                garbro_fallback_archives.append(arc_path)
            continue

        if not entries:
            if options.use_external_bridge and bridge.garbro_exe and engine_id == "generic_carver":
                garbro_fallback_archives.append(arc_path)
            continue

        engines_used.add(eng.name)
        for entry in entries:
            archive_tasks.append((arc_path, engine_id, entry))

    # If single unknown archive couldn't be parsed natively, try GARbro bridge
    if target.is_file() and not archive_tasks and not loose_files and options.use_external_bridge and bridge.garbro_exe:
        garbro_fallback_archives.append(target)

    total_items = len(archive_tasks) + len(loose_files)
    done_count = 0
    lock = threading.Lock()
    all_dialogues: List[DialogueLine] = []

    def process_payload(
        virtual_name: str,
        raw_bytes: bytes,
        engine_id: str,
    ) -> Optional[ExtractedAsset]:
        rel = _safe_rel_path(virtual_name)
        ext = rel.suffix.lower()
        converted_from: Optional[str] = None
        width = height = None
        has_alpha = None
        payload = raw_bytes

        # Image decoding / inspection
        if ext in IMAGE_EXTS or raw_bytes.startswith((b"TLG5.0\x00raw\x1a", b"TLG0.0\x00sds\x1a")):
            dec = decode_image_bytes(raw_bytes, ext, convert_to_png=options.convert_images)
            payload = dec.data
            if dec.ext and dec.ext != ext:
                rel = rel.with_suffix(dec.ext)
                converted_from = dec.converted_from or ext
            width, height, has_alpha = dec.width, dec.height, dec.has_alpha
        elif ext == ".png" and len(raw_bytes) > 24:
            width, height, has_alpha = inspect_image_bytes(raw_bytes)

        category = classify_asset(str(rel), width=width, height=height, has_alpha=has_alpha)
        if allowed_cats is not None and category not in allowed_cats:
            return None

        if options.organize_by_category:
            dest_path = out_root / category.value / rel
        else:
            dest_path = out_root / rel

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.exists() and not options.overwrite:
            return None
        dest_path.write_bytes(payload)

        # Optional video transcoding via FFmpeg
        if (
            options.transcode_video
            and category == AssetCategory.VIDEO
            and dest_path.suffix.lower() in (".mpg", ".mpeg", ".wmv", ".avi", ".ogv")
            and bridge.ffmpeg_exe
        ):
            mp4_path = dest_path.with_suffix(".mp4")
            if bridge.transcode_video_to_mp4(dest_path, mp4_path):
                converted_from = dest_path.suffix.lower()
                dest_path = mp4_path

        # Scenario script dialogue extraction
        dlg_count = 0
        if options.parse_scripts and category == AssetCategory.SCRIPT:
            dialogues = parse_script_bytes(payload, str(rel))
            if dialogues:
                dlg_count = len(dialogues)
                with lock:
                    all_dialogues.extend(dialogues)

        return ExtractedAsset(
            original_name=virtual_name,
            output_path=str(dest_path),
            category=category,
            size=len(payload),
            engine_id=engine_id,
            converted_from=converted_from,
            width=width,
            height=height,
            has_alpha=has_alpha,
            dialogue_count=dlg_count,
        )

    def run_archive_task(task: Tuple[Path, str, ArchiveEntry]) -> Optional[ExtractedAsset]:
        arc_path, engine_id, entry = task
        eng = registry.get(engine_id)
        if eng is None:
            return None
        raw = eng.read_entry(arc_path, entry)
        return process_payload(entry.name, raw, engine_id)

    def run_loose_task(file_path: Path) -> Optional[ExtractedAsset]:
        rel_name = str(file_path.relative_to(target)) if target.is_dir() else file_path.name
        rel_name = rel_name.replace("\\", "/")
        ext = file_path.suffix.lower()

        # Stream large videos directly without loading into RAM
        if ext in VIDEO_EXTS and file_path.stat().st_size > 20 * 1024 * 1024:
            category = AssetCategory.VIDEO
            if allowed_cats is not None and category not in allowed_cats:
                return None
            dest = (out_root / category.value / _safe_rel_path(rel_name)) if options.organize_by_category else (out_root / _safe_rel_path(rel_name))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file_path, dest)
            return ExtractedAsset(
                original_name=rel_name,
                output_path=str(dest),
                category=category,
                size=dest.stat().st_size,
                engine_id="loose_files",
            )

        raw = file_path.read_bytes()
        return process_payload(rel_name, raw, "loose_files")

    workers = max(1, min(options.max_workers, 16))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for t in archive_tasks:
            futures[pool.submit(run_archive_task, t)] = t[2].name
        for lf in loose_files:
            engines_used.add("散装游戏资源 (Loose Files)")
            futures[pool.submit(run_loose_task, lf)] = lf.name

        for fut in as_completed(futures):
            fname = futures[fut]
            done_count += 1
            try:
                asset = fut.result()
                if asset is not None:
                    res.assets.append(asset)
                    cat_key = asset.category.value
                    res.category_counts[cat_key] = res.category_counts.get(cat_key, 0) + 1
            except Exception as exc:
                res.errors.append(f"提取失败 {fname}: {exc}")
            if done_count == total_items or done_count % 5 == 0 or total_items <= 30:
                _emit(progress_cb, "extract", done_count, max(total_items, 1), f"已处理 {done_count}/{total_items}", fname)

    # Optional GARbro external fallback
    for g_arc in garbro_fallback_archives:
        _emit(progress_cb, "extract", done_count, max(total_items, 1), f"正在调用 GARbro 桥接解包 {g_arc.name}...", g_arc.name)
        tmp_garbro = out_root / "_garbro_raw" / g_arc.stem
        extracted_files = bridge.extract_with_garbro(g_arc, tmp_garbro)
        if extracted_files:
            engines_used.add("GARbro 外部引擎桥接")
            for ef in extracted_files:
                try:
                    rel_name = str(ef.relative_to(tmp_garbro)).replace("\\", "/")
                    asset = process_payload(rel_name, ef.read_bytes(), "garbro_bridge")
                    if asset is not None:
                        res.assets.append(asset)
                        cat_key = asset.category.value
                        res.category_counts[cat_key] = res.category_counts.get(cat_key, 0) + 1
                except Exception as exc:
                    res.errors.append(f"GARbro 后处理失败 {ef.name}: {exc}")

    # Export consolidated scenario script dialogues
    if options.parse_scripts and all_dialogues:
        _emit(progress_cb, "script", 1, 1, f"正在导出 {len(all_dialogues)} 条剧情对话...")
        all_dialogues.sort(key=lambda d: (d.source_file, d.line_number))
        txt_path, json_path = export_dialogues(all_dialogues, out_root)
        res.total_dialogue_lines = len(all_dialogues)
        res.script_export_txt = txt_path
        res.script_export_json = json_path

    res.engines_used = sorted(engines_used)
    res.elapsed_seconds = time.perf_counter() - t0
    _emit(progress_cb, "done", total_items, max(total_items, 1), f"解包完成，共提取 {len(res.assets)} 个资源，耗时 {res.elapsed_seconds:.2f}s")
    return res

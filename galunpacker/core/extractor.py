"""High-speed parallel Galgame asset scanner and extraction orchestrator."""

from __future__ import annotations

from contextlib import ExitStack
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
    classify_audio_subcategory,
    might_match_categories,
)
from galunpacker.core.logging_utils import get_logger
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
from galunpacker.decoders.image_decoder import TLG_MAGICS, decode_image_bytes, inspect_image_bytes
from galunpacker.decoders.script_parser import export_dialogues, parse_script_bytes
from galunpacker.engines import register_builtin_engines
from galunpacker.engines.base import ArchiveEncryptionError, ArchiveSession

logger = get_logger("extractor")

LOOSE_MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | SCRIPT_EXTS | {".json"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules", "savedata", "save", "saves", "logs"}
_CONVERTIBLE_PILLOW_EXTS = {".bmp", ".tga", ".dds", ".tif", ".tiff", ".webp", ".pcx"}
COMMON_ARCHIVE_EXTS = {
    ".pak", ".dat", ".bin", ".arc", ".pck", ".res", ".data",
    ".pac", ".gxp", ".cpk", ".vfs", ".med", ".mpk", ".rpf",
    ".hxp", ".gyu", ".ns2", ".fpk", ".epk", ".bgi", ".isa",
    ".link", ".maj", ".ypf", ".int", ".pfs", ".xp3", ".rpa",
}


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


def _is_cancelled(cancel_event: Optional[threading.Event]) -> bool:
    return cancel_event is not None and cancel_event.is_set()


def _discover_targets(
    target: Path,
    allow_carver: bool,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[List[Tuple[Path, str]], List[Path]]:
    """Return (detected_archives: [(path, engine_id)], loose_files: [path])."""
    register_builtin_engines()
    archives: List[Tuple[Path, str]] = []
    loose_files: List[Path] = []

    if _is_cancelled(cancel_event):
        return archives, loose_files

    if target.is_file():
        eng = registry.detect(target, allow_carver=allow_carver)
        if eng is not None:
            archives.append((target, eng.engine_id))
        elif target.suffix.lower() in LOOSE_MEDIA_EXTS:
            loose_files.append(target)
        return archives, loose_files

    for item in sorted(target.rglob("*")):
        if _is_cancelled(cancel_event):
            break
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
        elif ext in COMMON_ARCHIVE_EXTS or (len(item.suffixes) >= 2 and item.suffixes[-2].lower() in COMMON_ARCHIVE_EXTS):
            if allow_carver:
                carver = registry.detect(item, allow_carver=True)
                if carver is not None:
                    archives.append((item, carver.engine_id))
                    continue
            # Keep unknown commercial archive container so GARbro bridge can take over during extraction
            archives.append((item, "unknown_archive"))

    return archives, loose_files


def scan_target(
    target_path: str,
    allow_carver: bool = True,
    max_preview: int = 200,
    cancel_event: Optional[threading.Event] = None,
) -> ScanResult:
    """Inspect a file or game directory and return detected engines and entry preview."""
    register_builtin_engines()
    target = Path(target_path).resolve()
    result = ScanResult(target_path=str(target))
    if not target.exists():
        result.warnings.append(f"路径不存在: {target}")
        return result

    archives, loose_files = _discover_targets(target, allow_carver=allow_carver, cancel_event=cancel_event)
    engines_seen: Set[str] = set()

    for arc_path, engine_id in archives:
        if _is_cancelled(cancel_event):
            result.warnings.append("扫描已被用户取消")
            break
        if engine_id == "unknown_archive":
            result.warnings.append(f"发现未知/可能加密封包 {arc_path.name}（若已配置 GARbro，解包时将自动桥接处理）")
            continue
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

    if loose_files and not _is_cancelled(cancel_event):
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
    cancel_event: Optional[threading.Event] = None,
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
    logger.info("Starting extraction: target=%s output=%s", target, out_root)
    archives, loose_files = _discover_targets(
        target,
        allow_carver=options.use_carver_fallback,
        cancel_event=cancel_event,
    )
    logger.info("Discovered %d archive(s) and %d loose file(s)", len(archives), len(loose_files))

    if _is_cancelled(cancel_event):
        res.cancelled = True
        res.elapsed_seconds = time.perf_counter() - t0
        _emit(progress_cb, "cancelled", 0, 1, "解包任务已取消")
        return res

    # Build unified work queue split between random-access archives and streaming archives (e.g. Unity)
    archive_tasks: List[Tuple[Path, str, ArchiveEntry]] = []
    archive_entry_counts: Dict[Tuple[Path, str], int] = {}
    streaming_archives: List[Tuple[Path, str, int]] = []
    engines_used: Set[str] = set()
    garbro_fallback_archives: List[Path] = []

    for arc_path, engine_id in archives:
        if _is_cancelled(cancel_event):
            break
        if engine_id == "unknown_archive":
            if options.use_external_bridge and bridge.garbro_exe:
                garbro_fallback_archives.append(arc_path)
            continue
        eng = registry.get(engine_id)
        if eng is None:
            continue

        if eng.prefer_streaming:
            # Single-pass extraction engines (like UnityPy) avoid loading/decoding bundles twice
            engines_used.add(eng.name)
            streaming_archives.append((arc_path, engine_id, 1))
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
        matched_for_arc = 0
        for entry in entries:
            if options.rpgmaker_key and engine_id == "rpgmaker":
                entry.extra["rpgmaker_key"] = options.rpgmaker_key
            if not might_match_categories(entry.name, allowed_cats):
                continue
            archive_tasks.append((arc_path, engine_id, entry))
            matched_for_arc += 1
        if matched_for_arc:
            archive_entry_counts[(arc_path, engine_id)] = matched_for_arc

    # Pre-filter loose files before submitting to thread pool
    filtered_loose: List[Path] = []
    for lf in loose_files:
        rel_name = (str(lf.relative_to(target)) if target.is_dir() else lf.name).replace("\\", "/")
        if might_match_categories(rel_name, allowed_cats):
            filtered_loose.append(lf)

    # If single unknown archive couldn't be parsed natively, try GARbro bridge
    if (
        target.is_file()
        and not archives
        and not loose_files
        and options.use_external_bridge
        and bridge.garbro_exe
    ):
        garbro_fallback_archives.append(target)

    total_items = len(archive_tasks) + len(filtered_loose) + len(streaming_archives)
    done_count = 0
    lock = threading.Lock()
    write_lock = threading.Lock()
    all_dialogues: List[DialogueLine] = []

    def _record_asset(asset: Optional[ExtractedAsset]) -> None:
        if asset is None:
            return
        with lock:
            res.assets.append(asset)
            cat_key = asset.category.value
            res.category_counts[cat_key] = res.category_counts.get(cat_key, 0) + 1

    def process_payload(
        virtual_name: str,
        raw_bytes: bytes,
        engine_id: str,
    ) -> Optional[ExtractedAsset]:
        if _is_cancelled(cancel_event):
            return None
        rel = _safe_rel_path(virtual_name)
        ext = rel.suffix.lower()
        converted_from: Optional[str] = None
        width = height = None
        has_alpha = None
        payload = raw_bytes

        is_tlg = ext == ".tlg" or raw_bytes.startswith(TLG_MAGICS)
        is_image = ext in IMAGE_EXTS or is_tlg

        # Check category before expensive Pillow PNG re-encoding when possible
        if is_image and not is_tlg and allowed_cats is not None and options.convert_images and ext in _CONVERTIBLE_PILLOW_EXTS:
            width, height, has_alpha = inspect_image_bytes(raw_bytes)
            pre_cat = classify_asset(str(rel), width=width, height=height, has_alpha=has_alpha)
            if pre_cat not in allowed_cats:
                return None

        # Image decoding / inspection
        if is_image:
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

        subcategory: Optional[str] = None
        if category == AssetCategory.AUDIO:
            subcategory = classify_audio_subcategory(str(rel))

        if options.organize_by_category:
            if category == AssetCategory.AUDIO and subcategory and (not rel.parts or rel.parts[0].lower() != subcategory):
                dest_path = out_root / category.value / subcategory / rel
            else:
                dest_path = out_root / category.value / rel
        else:
            dest_path = out_root / rel

        with write_lock:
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
            subcategory=subcategory,
            size=dest_path.stat().st_size if dest_path.is_file() else len(payload),
            engine_id=engine_id,
            converted_from=converted_from,
            width=width,
            height=height,
            has_alpha=has_alpha,
            dialogue_count=dlg_count,
        )

    def run_loose_task(file_path: Path) -> Optional[ExtractedAsset]:
        if _is_cancelled(cancel_event):
            return None
        rel_name = str(file_path.relative_to(target)) if target.is_dir() else file_path.name
        rel_name = rel_name.replace("\\", "/")
        ext = file_path.suffix.lower()

        # Stream large videos directly without loading into RAM
        if ext in VIDEO_EXTS and file_path.stat().st_size > 20 * 1024 * 1024:
            category = AssetCategory.VIDEO
            if allowed_cats is not None and category not in allowed_cats:
                return None
            dest = (out_root / category.value / _safe_rel_path(rel_name)) if options.organize_by_category else (out_root / _safe_rel_path(rel_name))
            with write_lock:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists() and not options.overwrite:
                    return None
            shutil.copy2(file_path, dest)

            converted_from: Optional[str] = None
            if (
                options.transcode_video
                and dest.suffix.lower() in (".mpg", ".mpeg", ".wmv", ".avi", ".ogv")
                and bridge.ffmpeg_exe
            ):
                mp4_path = dest.with_suffix(".mp4")
                if bridge.transcode_video_to_mp4(dest, mp4_path):
                    converted_from = dest.suffix.lower()
                    dest = mp4_path

            return ExtractedAsset(
                original_name=rel_name,
                output_path=str(dest),
                category=category,
                size=dest.stat().st_size,
                engine_id="loose_files",
                converted_from=converted_from,
            )

        raw = file_path.read_bytes()
        return process_payload(rel_name, raw, "loose_files")

    # 1. Extract random-access archives & loose files using reusable per-archive sessions
    workers = max(1, min(options.max_workers, 16))
    with ExitStack() as session_stack:
        sessions: Dict[Tuple[Path, str], ArchiveSession] = {}
        for (arc_path, engine_id), count in archive_entry_counts.items():
            # Only cache handles when an archive has multiple matched entries to avoid FD exhaustion
            if count >= 2:
                eng = registry.get(engine_id)
                if eng is not None:
                    sessions[(arc_path, engine_id)] = session_stack.enter_context(eng.open_session(arc_path))

        encrypted_archives_seen: Set[Path] = set()

        def run_archive_task(task: Tuple[Path, str, ArchiveEntry]) -> Optional[ExtractedAsset]:
            if _is_cancelled(cancel_event):
                return None
            arc_path, engine_id, entry = task
            with lock:
                if arc_path in encrypted_archives_seen:
                    return None
            sess = sessions.get((arc_path, engine_id))
            try:
                if sess is not None:
                    raw = sess.read_entry(entry)
                else:
                    eng = registry.get(engine_id)
                    if eng is None:
                        return None
                    raw = eng.read_entry(arc_path, entry)
            except ArchiveEncryptionError as exc:
                logger.warning("Encrypted archive detected (%s): %s", arc_path.name, exc)
                with lock:
                    if arc_path not in encrypted_archives_seen:
                        encrypted_archives_seen.add(arc_path)
                        if options.use_external_bridge and bridge.garbro_exe:
                            logger.info("Queueing %s for GARbro external fallback", arc_path.name)
                            if arc_path not in garbro_fallback_archives:
                                garbro_fallback_archives.append(arc_path)
                        else:
                            res.errors.append(str(exc))
                return None
            return process_payload(entry.name, raw, engine_id)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            for t in archive_tasks:
                if _is_cancelled(cancel_event):
                    break
                futures[pool.submit(run_archive_task, t)] = t[2].name
            for lf in filtered_loose:
                if _is_cancelled(cancel_event):
                    break
                engines_used.add("散装游戏资源 (Loose Files)")
                futures[pool.submit(run_loose_task, lf)] = lf.name

            for fut in as_completed(futures):
                fname = futures[fut]
                done_count += 1
                try:
                    asset = fut.result()
                    _record_asset(asset)
                except Exception as exc:
                    res.errors.append(f"提取失败 {fname}: {exc}")
                if _is_cancelled(cancel_event):
                    for pending_fut in futures:
                        pending_fut.cancel()
                    break
                if done_count == total_items or done_count % 5 == 0 or total_items <= 30:
                    _emit(progress_cb, "extract", done_count, max(total_items, 1), f"已处理 {done_count}/{total_items}", fname)

    # 2. Extract single-pass streaming archives (e.g. UnityPy AssetBundles)
    for arc_path, engine_id, _ in streaming_archives:
        if _is_cancelled(cancel_event):
            break
        eng = registry.get(engine_id)
        if eng is None:
            continue
        _emit(progress_cb, "extract", done_count, max(total_items, 1), f"正在流式解包 {arc_path.name}...", arc_path.name)
        try:
            for entry, raw in eng.iter_entries_data(arc_path):
                if _is_cancelled(cancel_event):
                    break
                if not might_match_categories(entry.name, allowed_cats):
                    continue
                try:
                    asset = process_payload(entry.name, raw, engine_id)
                    _record_asset(asset)
                except Exception as exc:
                    res.errors.append(f"提取失败 {entry.name}: {exc}")
        except Exception as exc:
            res.errors.append(f"流式解析失败 {arc_path.name}: {exc}")
        done_count += 1
        _emit(progress_cb, "extract", done_count, max(total_items, 1), f"已处理 {done_count}/{total_items}", arc_path.name)

    # 3. Optional GARbro external fallback (with automatic staging cleanup)
    garbro_staging_root = out_root / "_garbro_raw"
    for g_arc in garbro_fallback_archives:
        if _is_cancelled(cancel_event):
            break
        _emit(progress_cb, "extract", done_count, max(total_items, 1), f"正在调用 GARbro 桥接解包 {g_arc.name}...", g_arc.name)
        tmp_garbro = garbro_staging_root / g_arc.stem
        try:
            extracted_files = bridge.extract_with_garbro(g_arc, tmp_garbro)
            if extracted_files:
                engines_used.add("GARbro 外部引擎桥接")
                for ef in extracted_files:
                    if _is_cancelled(cancel_event):
                        break
                    try:
                        rel_name = str(ef.relative_to(tmp_garbro)).replace("\\", "/")
                        if not might_match_categories(rel_name, allowed_cats):
                            continue
                        asset = process_payload(rel_name, ef.read_bytes(), "garbro_bridge")
                        _record_asset(asset)
                    except Exception as exc:
                        res.errors.append(f"GARbro 后处理失败 {ef.name}: {exc}")
        finally:
            shutil.rmtree(tmp_garbro, ignore_errors=True)
    if garbro_staging_root.is_dir():
        try:
            garbro_staging_root.rmdir()
        except OSError:
            pass

    # 4. Export consolidated scenario script dialogues
    if options.parse_scripts and all_dialogues and not _is_cancelled(cancel_event):
        _emit(progress_cb, "script", 1, 1, f"正在导出 {len(all_dialogues)} 条剧情对话...")
        all_dialogues.sort(key=lambda d: (d.source_file, d.line_number))
        txt_path, json_path = export_dialogues(all_dialogues, out_root)
        res.total_dialogue_lines = len(all_dialogues)
        res.script_export_txt = txt_path
        res.script_export_json = json_path

    res.engines_used = sorted(engines_used)
    res.elapsed_seconds = time.perf_counter() - t0
    if _is_cancelled(cancel_event):
        res.cancelled = True
        logger.info("Extraction cancelled after %.2fs (%d assets extracted)", res.elapsed_seconds, len(res.assets))
        _emit(progress_cb, "cancelled", done_count, max(total_items, 1), f"已取消解包（已提取 {len(res.assets)} 个资源）")
    else:
        logger.info("Extraction finished in %.2fs: %d assets, %d dialogues, %d errors", res.elapsed_seconds, len(res.assets), res.total_dialogue_lines, len(res.errors))
        _emit(progress_cb, "done", total_items, max(total_items, 1), f"解包完成，共提取 {len(res.assets)} 个资源，耗时 {res.elapsed_seconds:.2f}s")
    return res

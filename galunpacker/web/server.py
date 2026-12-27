"""FastAPI backend for GalUnpacker Web GUI."""

from __future__ import annotations

from collections import deque
from functools import lru_cache
import io
import json
import shutil
import sys
import tempfile
import threading
import uuid
import webbrowser
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from PIL import Image
import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from galunpacker.bridges.external_tools import ExternalToolBridge
from galunpacker.core.extractor import extract_target, scan_target
from galunpacker.core.models import AssetCategory, ExtractOptions, ProgressEvent
from galunpacker.core.registry import registry
from galunpacker.engines import register_builtin_engines

if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    STATIC_DIR = Path(sys._MEIPASS) / "galunpacker" / "web" / "static"
else:
    STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="GalUnpacker Web Studio", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# In-memory job store with bounded retention, cancel events, and path allowlist
_MAX_JOBS = 50
_MAX_UPLOAD_DIRS = 10
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOB_ORDER: Deque[str] = deque()
_JOB_CANCEL_EVENTS: Dict[str, threading.Event] = {}
_ALLOWED_ROOTS: Set[Path] = set()
_UPLOAD_DIRS: Deque[Path] = deque()
_JOBS_LOCK = threading.Lock()


def _register_allowed_root(path: Path) -> None:
    resolved = path.resolve()
    with _JOBS_LOCK:
        _ALLOWED_ROOTS.add(resolved)


def _is_path_allowed(path: Path) -> bool:
    resolved = path.resolve()
    with _JOBS_LOCK:
        roots = tuple(_ALLOWED_ROOTS)
    for root in roots:
        if resolved == root or resolved.is_relative_to(root):
            return True
    return False


def _prune_old_jobs() -> None:
    """Evict oldest finished jobs when job store exceeds `_MAX_JOBS` (caller holds `_JOBS_LOCK`)."""
    while len(_JOB_ORDER) > _MAX_JOBS:
        oldest = _JOB_ORDER[0]
        job = _JOBS.get(oldest)
        if job and job.get("status") == "running":
            break
        _JOB_ORDER.popleft()
        _JOBS.pop(oldest, None)
        _JOB_CANCEL_EVENTS.pop(oldest, None)


def _track_upload_dir(staging: Path) -> None:
    """Keep bounded temp staging directories and clean up oldest unused ones."""
    to_delete: List[Path] = []
    with _JOBS_LOCK:
        _UPLOAD_DIRS.append(staging)
        while len(_UPLOAD_DIRS) > _MAX_UPLOAD_DIRS:
            old_dir = _UPLOAD_DIRS.popleft()
            _ALLOWED_ROOTS.discard((old_dir / "extracted").resolve())
            to_delete.append(old_dir)
    for old_dir in to_delete:
        shutil.rmtree(old_dir, ignore_errors=True)


class ScanRequest(BaseModel):
    target_path: str
    allow_carver: bool = True


class ExtractRequest(BaseModel):
    target_path: str
    output_dir: str
    categories: Optional[List[str]] = None
    convert_images: bool = True
    parse_scripts: bool = True
    transcode_video: bool = False
    organize_by_category: bool = True
    use_external_bridge: bool = True
    use_carver_fallback: bool = True
    max_workers: int = 8
    overwrite: bool = True
    garbro_path: Optional[str] = None
    ffmpeg_path: Optional[str] = None
    rpgmaker_key: Optional[str] = None


@app.get("/", response_class=HTMLResponse)
def index_page() -> HTMLResponse:
    html_file = STATIC_DIR / "index.html"
    return HTMLResponse(html_file.read_text(encoding="utf-8"))


@app.get("/api/engines")
def api_engines() -> Dict[str, Any]:
    register_builtin_engines()
    bridge = ExternalToolBridge().status()
    return {
        "engines": [
            {
                "id": info.id,
                "name": info.name,
                "extensions": info.extensions,
                "description": info.description,
                "available": info.available,
                "note": info.note,
            }
            for info in registry.list_info()
        ],
        "bridge": bridge,
    }


@app.post("/api/scan")
def api_scan(req: ScanRequest) -> Dict[str, Any]:
    res = scan_target(req.target_path, allow_carver=req.allow_carver)
    return {
        "target_path": res.target_path,
        "detected_engines": res.detected_engines,
        "archive_files": res.archive_files,
        "total_entries": res.total_entries,
        "total_size": res.total_size,
        "entries_preview": res.entries_preview,
        "warnings": res.warnings,
    }


@app.post("/api/upload")
async def api_upload(file: UploadFile = File(...)) -> Dict[str, Any]:
    """Accept a dragged/dropped archive file from the browser and store in a temp staging dir."""
    staging = Path(tempfile.gettempdir()) / "galunpacker_uploads" / uuid.uuid4().hex[:8]
    staging.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "archive.bin").name
    dest = staging / safe_name
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    _track_upload_dir(staging)
    scan = scan_target(str(dest))
    return {
        "uploaded_path": str(dest),
        "default_output": str(staging / "extracted"),
        "scan": {
            "target_path": scan.target_path,
            "detected_engines": scan.detected_engines,
            "archive_files": scan.archive_files,
            "total_entries": scan.total_entries,
            "total_size": scan.total_size,
            "entries_preview": scan.entries_preview,
            "warnings": scan.warnings,
        },
    }


@app.post("/api/extract")
def api_extract(req: ExtractRequest) -> Dict[str, Any]:
    job_id = uuid.uuid4().hex[:12]
    cats: Optional[List[AssetCategory]] = None
    if req.categories:
        cats = []
        for c in req.categories:
            try:
                cats.append(AssetCategory(c.lower()))
            except ValueError:
                raise HTTPException(status_code=400, detail=f"无效的资源分类: {c}")

    workers = max(1, min(req.max_workers, 16))
    opts = ExtractOptions(
        output_dir=req.output_dir,
        categories=cats,
        convert_images=req.convert_images,
        parse_scripts=req.parse_scripts,
        transcode_video=req.transcode_video,
        organize_by_category=req.organize_by_category,
        use_external_bridge=req.use_external_bridge,
        use_carver_fallback=req.use_carver_fallback,
        max_workers=workers,
        overwrite=req.overwrite,
        garbro_path=req.garbro_path,
        ffmpeg_path=req.ffmpeg_path,
        rpgmaker_key=req.rpgmaker_key,
    )

    out_resolved = Path(opts.output_dir).resolve()
    _register_allowed_root(out_resolved)
    cancel_event = threading.Event()

    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "progress": {"stage": "scan", "current": 0, "total": 1, "message": "正在启动解包任务..."},
            "result": None,
            "error": None,
        }
        _JOB_ORDER.append(job_id)
        _JOB_CANCEL_EVENTS[job_id] = cancel_event
        _prune_old_jobs()

    def worker() -> None:
        def on_prog(ev: ProgressEvent) -> None:
            with _JOBS_LOCK:
                if job_id in _JOBS:
                    _JOBS[job_id]["progress"] = {
                        "stage": ev.stage,
                        "current": ev.current,
                        "total": ev.total,
                        "message": ev.message,
                        "current_file": ev.current_file,
                    }

        try:
            result = extract_target(
                req.target_path,
                opts,
                progress_cb=on_prog,
                cancel_event=cancel_event,
            )
            _register_allowed_root(Path(result.output_dir))
            with _JOBS_LOCK:
                if job_id in _JOBS:
                    _JOBS[job_id]["status"] = "cancelled" if result.cancelled else "done"
                    _JOBS[job_id]["result"] = result.to_dict()
        except Exception as exc:
            with _JOBS_LOCK:
                if job_id in _JOBS:
                    _JOBS[job_id]["status"] = "error"
                    _JOBS[job_id]["error"] = str(exc)

    threading.Thread(target=worker, daemon=True).start()
    return {"job_id": job_id}


@app.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str) -> Dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        ev = _JOB_CANCEL_EVENTS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if ev is not None:
            ev.set()
        if job.get("status") == "running":
            job["progress"]["message"] = "正在取消解包任务..."
    return {"job_id": job_id, "cancelling": True}


@app.get("/api/jobs/{job_id}")
def api_job_status(job_id: str) -> Dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@lru_cache(maxsize=512)
def _build_thumbnail_cached(path_str: str, mtime_ns: int, size: int) -> Optional[Tuple[bytes, str]]:
    """Generate and cache a compact WebP/PNG thumbnail preserving alpha transparency."""
    _ = mtime_ns  # part of cache key for invalidation
    try:
        with Image.open(path_str) as img:
            img.thumbnail((size, size), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            has_alpha = img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)
            try:
                if has_alpha and img.mode != "RGBA":
                    img = img.convert("RGBA")
                elif not has_alpha and img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img.save(buf, format="WEBP", quality=82, method=4)
                return buf.getvalue(), "image/webp"
            except Exception:
                buf = io.BytesIO()
                img.save(buf, format="PNG", compress_level=3)
                return buf.getvalue(), "image/png"
    except Exception:
        return None


@app.get("/api/asset")
def api_serve_asset(path: str = Query(..., description="Absolute path to extracted asset")) -> FileResponse:
    p = Path(path).resolve()
    if not _is_path_allowed(p):
        raise HTTPException(status_code=403, detail="Access denied: path outside extracted output directories")
    if not p.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(p)


@app.get("/api/thumb")
def api_serve_thumbnail(
    path: str = Query(..., description="Absolute path to extracted image"),
    size: int = Query(360, ge=64, le=1024),
) -> Response:
    p = Path(path).resolve()
    if not _is_path_allowed(p):
        raise HTTPException(status_code=403, detail="Access denied: path outside extracted output directories")
    if not p.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    thumb = _build_thumbnail_cached(str(p), p.stat().st_mtime_ns, size)
    if thumb is None:
        return FileResponse(p)
    payload, media_type = thumb
    return Response(
        content=payload,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.get("/api/dialogues")
def api_dialogues(
    json_path: str = Query(...),
    q: str = Query(""),
    offset: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=5000),
) -> Dict[str, Any]:
    p = Path(json_path).resolve()
    if not _is_path_allowed(p):
        raise HTTPException(status_code=403, detail="Access denied: path outside extracted output directories")
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Dialogue file not found")
    data = json.loads(p.read_text(encoding="utf-8"))
    if q:
        ql = q.lower()
        data = [d for d in data if ql in d.get("text", "").lower() or ql in d.get("speaker", "").lower()]
    return {"total": len(data), "offset": offset, "items": data[offset : offset + limit]}


def run_web_server(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    url = f"http://{host}:{port}"
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    kwargs: Dict[str, Any] = {"host": host, "port": port, "log_level": "info"}
    if sys.stdout is None or sys.stderr is None:
        kwargs["log_config"] = None
    uvicorn.run(app, **kwargs)

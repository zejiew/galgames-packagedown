"""FastAPI backend for GalUnpacker Web GUI."""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import uuid
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from galunpacker.bridges.external_tools import ExternalToolBridge
from galunpacker.core.extractor import extract_target, scan_target
from galunpacker.core.models import AssetCategory, ExtractOptions, ProgressEvent
from galunpacker.core.registry import registry
from galunpacker.engines import register_builtin_engines

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="GalUnpacker Web Studio", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# In-memory job store for async extraction progress & results
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()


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
    garbro_path: Optional[str] = None
    ffmpeg_path: Optional[str] = None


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
    cats = [AssetCategory(c.lower()) for c in req.categories] if req.categories else None
    opts = ExtractOptions(
        output_dir=req.output_dir,
        categories=cats,
        convert_images=req.convert_images,
        parse_scripts=req.parse_scripts,
        transcode_video=req.transcode_video,
        organize_by_category=req.organize_by_category,
        use_external_bridge=req.use_external_bridge,
        use_carver_fallback=req.use_carver_fallback,
        max_workers=req.max_workers,
        garbro_path=req.garbro_path,
        ffmpeg_path=req.ffmpeg_path,
    )

    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "progress": {"stage": "scan", "current": 0, "total": 1, "message": "正在启动解包任务..."},
            "result": None,
            "error": None,
        }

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
            result = extract_target(req.target_path, opts, progress_cb=on_prog)
            with _JOBS_LOCK:
                _JOBS[job_id]["status"] = "done"
                _JOBS[job_id]["result"] = result.to_dict()
        except Exception as exc:
            with _JOBS_LOCK:
                _JOBS[job_id]["status"] = "error"
                _JOBS[job_id]["error"] = str(exc)

    threading.Thread(target=worker, daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def api_job_status(job_id: str) -> Dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.get("/api/asset")
def api_serve_asset(path: str = Query(..., description="Absolute path to extracted asset")) -> FileResponse:
    p = Path(path).resolve()
    if not p.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(p)


@app.get("/api/dialogues")
def api_dialogues(json_path: str = Query(...), q: str = Query(""), limit: int = Query(500)) -> Dict[str, Any]:
    p = Path(json_path).resolve()
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Dialogue file not found")
    data = json.loads(p.read_text(encoding="utf-8"))
    if q:
        ql = q.lower()
        data = [d for d in data if ql in d.get("text", "").lower() or ql in d.get("speaker", "").lower()]
    return {"total": len(data), "items": data[:limit]}


def run_web_server(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    url = f"http://{host}:{port}"
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="info")

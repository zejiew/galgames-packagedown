"""Optional external engine bridge for GARbro (400+ commercial VN formats) and FFmpeg."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from galunpacker.core.logging_utils import get_logger

logger = get_logger("bridge")


class ExternalToolBridge:
    """Auto-detects and invokes optional GARbro.Console.exe and FFmpeg binaries."""

    def __init__(
        self,
        garbro_path: Optional[str] = None,
        ffmpeg_path: Optional[str] = None,
    ) -> None:
        self.garbro_exe = self._find_garbro(garbro_path)
        self.ffmpeg_exe = self._find_ffmpeg(ffmpeg_path)

    @staticmethod
    def _find_garbro(custom_path: Optional[str]) -> Optional[Path]:
        if custom_path and Path(custom_path).is_file():
            return Path(custom_path)
        env_path = os.environ.get("GARBRO_CONSOLE_PATH")
        if env_path and Path(env_path).is_file():
            return Path(env_path)
        for name in ("GARbro.Console.exe", "GARbro.Console"):
            found = shutil.which(name)
            if found:
                return Path(found)
        # Check common local tools folder
        local_candidates = [
            Path("tools/GARbro/GARbro.Console.exe"),
            Path("GARbro/GARbro.Console.exe"),
        ]
        for cand in local_candidates:
            if cand.is_file():
                return cand.resolve()
        return None

    @staticmethod
    def _find_ffmpeg(custom_path: Optional[str]) -> Optional[Path]:
        if custom_path and Path(custom_path).is_file():
            return Path(custom_path)
        found = shutil.which("ffmpeg")
        if found:
            return Path(found)
        # Fallback to imageio-ffmpeg bundled binary if installed!
        try:
            import imageio_ffmpeg  # type: ignore

            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and Path(exe).is_file():
                return Path(exe)
        except Exception:
            pass
        return None

    def status(self) -> Dict[str, object]:
        return {
            "garbro_available": self.garbro_exe is not None,
            "garbro_path": str(self.garbro_exe) if self.garbro_exe else None,
            "ffmpeg_available": self.ffmpeg_exe is not None,
            "ffmpeg_path": str(self.ffmpeg_exe) if self.ffmpeg_exe else None,
        }

    def extract_with_garbro(self, archive_path: Path, output_dir: Path) -> List[Path]:
        """Delegate an obscure/heavily-encrypted commercial archive to GARbro.Console.exe."""
        if not self.garbro_exe:
            return []
        output_dir.mkdir(parents=True, exist_ok=True)
        before = set(output_dir.rglob("*"))
        cmd = [str(self.garbro_exe), "x", str(archive_path), "-o", str(output_dir), "-y"]
        logger.info("Invoking GARbro CLI on %s", archive_path.name)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc.returncode != 0:
            logger.warning("GARbro CLI exited with code %s for %s: %s", proc.returncode, archive_path.name, (proc.stderr or proc.stdout).strip()[:300])
            return []
        after = set(output_dir.rglob("*"))
        return sorted(p for p in (after - before) if p.is_file())

    def transcode_video_to_mp4(self, src_path: Path, dst_path: Path) -> bool:
        """Transcode legacy Galgame video (mpg/wmv/ogv/avi) to modern H.264 MP4 via FFmpeg."""
        if not self.ffmpeg_exe:
            return False
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(self.ffmpeg_exe),
            "-y",
            "-i",
            str(src_path),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(dst_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=600)
        return proc.returncode == 0 and dst_path.is_file()

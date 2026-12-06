"""Thin helpers around the ffmpeg binary (bundled via imageio-ffmpeg)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW: no console flash


def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        exe = shutil.which("ffmpeg")
        if not exe:
            raise RuntimeError("ffmpeg not found. Install it with: pip install imageio-ffmpeg")
        return exe


def run(args: list[str]) -> None:
    proc = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *args],
                          capture_output=True, creationflags=_NO_WINDOW)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="replace")[-2000:])


class VideoWriter:
    """Pipe raw BGR frames into ffmpeg -> H.264 MP4."""

    def __init__(self, path: str | Path, width: int, height: int, fps: float,
                 crf: int = 18, preset: str = "ultrafast", audio: str | Path | None = None,
                 audio_offset: float = 0.0, duration: float | None = None):
        self.width, self.height = width, height
        args = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}",
                "-r", f"{fps}", "-i", "-"]
        if audio:
            if audio_offset > 0:
                args += ["-ss", f"{audio_offset:.3f}"]
            args += ["-i", str(audio)]
        args += ["-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                 "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p"]
        if audio:
            args += ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k", "-shortest"]
        if duration:
            args += ["-t", f"{duration:.3f}"]
        args += ["-movflags", "+faststart", str(path)]
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=_NO_WINDOW)

    def write(self, frame: np.ndarray) -> None:
        if frame.shape[1] != self.width or frame.shape[0] != self.height:
            import cv2
            frame = cv2.resize(frame, (self.width, self.height))
        self.proc.stdin.write(np.ascontiguousarray(frame).tobytes())

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        # not communicate(): on Python <= 3.11 it flushes the already-closed stdin and raises
        err = self.proc.stderr.read() if self.proc.stderr else b""
        self.proc.wait()
        if self.proc.returncode not in (0, None):
            raise RuntimeError(f"ffmpeg failed: {err.decode(errors='replace')[-1500:]}")

"""Render the edited project to a finished MP4."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Optional

from ..recorder.ffmpeg import VideoWriter
from .compositor import compose_frame
from .media import VideoReader
from .project import Project, load_cursor_track


def export_project(project: Project, out_path: str | Path,
                   progress: Optional[Callable[[float], None]] = None,
                   cancel: Optional[threading.Event] = None) -> Path:
    out_path = Path(out_path)
    ex = project.export
    screen = VideoReader(project.screen_file)
    camera = VideoReader(project.camera_file) if project.has_camera and project.camera.visible else None
    cursor = load_cursor_track(project)

    start, end = project.trim_start, project.end_time
    total = max(1, int((end - start) * ex.fps))
    writer = VideoWriter(out_path, ex.width, ex.height, ex.fps, crf=ex.crf, preset="medium",
                         audio=project.audio_file if project.has_audio else None,
                         audio_offset=start, duration=end - start)
    try:
        for i in range(total):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Export cancelled")
            t = start + i / ex.fps
            s = screen.frame_at(t)
            if s is None:
                break
            c = camera.frame_at(t) if camera else None
            writer.write(compose_frame(project, s, c, t, ex.width, ex.height, cursor))
            if progress and i % 5 == 0:
                progress(i / total)
    except BaseException:
        writer.proc.kill()
        writer.proc.wait()
        out_path.unlink(missing_ok=True)
        raise
    finally:
        screen.close()
        if camera:
            camera.close()
    writer.close()
    if progress:
        progress(1.0)
    return out_path

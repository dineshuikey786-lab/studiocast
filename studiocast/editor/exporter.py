"""Render the edited project to a finished MP4 (+ optional .srt subtitles)."""
from __future__ import annotations

import tempfile
import threading
from pathlib import Path
from typing import Callable, Optional

from ..recorder.ffmpeg import VideoWriter
from .ai import captions_to_srt
from .audio import render_audio
from .compositor import RenderContext, compose_frame
from .media import VideoReader
from .project import Project
from .timemap import TimeMap


def export_project(project: Project, out_path: str | Path,
                   progress: Optional[Callable[[float], None]] = None,
                   cancel: Optional[threading.Event] = None) -> Path:
    out_path = Path(out_path)
    ex = project.export
    tm = TimeMap(project)
    if tm.duration <= 0:
        raise ValueError("Nothing to export: everything is trimmed or cut.")

    def report(f: float):
        if progress:
            progress(f)

    # 1) soundtrack: enhancement + system audio + cuts/speed, rendered once
    tmpdir = Path(tempfile.mkdtemp(prefix="studiocast_"))
    audio = render_audio(project, tmpdir / "audio.wav", apply_edits=True, timemap=tm)
    report(0.05)

    # 2) video frames
    screen = VideoReader(project.screen_file)
    use_cam = project.has_camera and project.camera.visible
    camera = VideoReader(project.camera_file) if use_cam else None
    mask = (VideoReader(project.camera_mask_file)
            if use_cam and project.camera.bg_effect != "none" and project.camera_mask_file.exists() else None)
    ctx = RenderContext(project)
    if not ex.burn_captions:
        project = _without_captions(project)

    total = max(1, int(round(tm.duration * ex.fps)))
    writer = VideoWriter(out_path, ex.width, ex.height, ex.fps, crf=ex.crf, preset="medium",
                         audio=audio, duration=tm.duration)
    try:
        for i in range(total):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Export cancelled")
            t = tm.out_to_src(i / ex.fps)
            s = screen.frame_at(t)
            if s is None:
                break
            c = camera.frame_at(t) if camera else None
            m = mask.frame_at(t) if mask else None
            writer.write(compose_frame(project, s, c, t, ex.width, ex.height, ctx, cam_mask=m))
            if i % 5 == 0:
                report(0.05 + 0.95 * i / total)
    except BaseException:
        writer.proc.kill()
        writer.proc.wait()
        out_path.unlink(missing_ok=True)
        raise
    finally:
        for r in (screen, camera, mask):
            if r:
                r.close()
    writer.close()
    for f in tmpdir.iterdir():
        f.unlink(missing_ok=True)
    tmpdir.rmdir()

    if ex.write_srt and project_captions(ctx.project):
        out_path.with_suffix(".srt").write_text(captions_to_srt(ctx.project.captions, tm), encoding="utf-8")
    report(1.0)
    return out_path


def project_captions(project: Project) -> bool:
    return bool(project.captions)


def _without_captions(project: Project) -> Project:
    import dataclasses
    style = dataclasses.replace(project.caption_style, show=False)
    return dataclasses.replace(project, caption_style=style)

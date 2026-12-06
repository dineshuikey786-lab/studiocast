"""Webcam background removal: compute a person mask video once, reuse it for preview + export."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

from ..recorder.ffmpeg import VideoWriter
from .media import VideoReader
from .project import Project

MODEL = Path(__file__).resolve().parent.parent / "models" / "selfie_segmenter.tflite"


def segmentation_available() -> tuple[bool, str]:
    try:
        import mediapipe  # noqa: F401
        from mediapipe.tasks.python import vision  # noqa: F401
    except Exception as e:  # pragma: no cover - depends on install
        return False, f"mediapipe is not installed ({e}). Run: pip install mediapipe"
    if not MODEL.exists():
        return False, f"Model file missing: {MODEL}"
    return True, ""


def process_camera_background(project: Project, progress: Optional[Callable[[float], None]] = None,
                              cancel: Optional[threading.Event] = None) -> Path:
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    reader = VideoReader(project.camera_file)
    fps = reader.fps or 30
    total = max(1, reader.frame_count)
    mw, mh = max(2, reader.width // 2) // 2 * 2, max(2, reader.height // 2) // 2 * 2
    tmp = project.camera_mask_file.with_suffix(".tmp.mp4")
    writer = VideoWriter(tmp, mw, mh, fps, crf=16, preset="veryfast")
    opts = vision.ImageSegmenterOptions(
        base_options=BaseOptions(model_asset_path=str(MODEL)),
        running_mode=vision.RunningMode.VIDEO, output_confidence_masks=True)
    seg = vision.ImageSegmenter.create_from_options(opts)
    prev = None
    try:
        cap = reader.cap
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        i = 0
        while True:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("cancelled")
            ok, frame = cap.read()
            if not ok:
                break
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            res = seg.segment_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), int(i * 1000 / fps))
            m = res.confidence_masks[0].numpy_view()
            m = m[..., 0] if m.ndim == 3 else m
            m = cv2.resize(m, (mw, mh), interpolation=cv2.INTER_LINEAR)
            prev = m if prev is None else prev * 0.35 + m * 0.65   # temporal smoothing: less flicker
            g = (np.clip(prev, 0, 1) * 255).astype(np.uint8)
            writer.write(cv2.cvtColor(g, cv2.COLOR_GRAY2BGR))
            i += 1
            if progress and i % 10 == 0:
                progress(min(0.99, i / total))
    except BaseException:
        writer.proc.kill()
        writer.proc.wait()
        tmp.unlink(missing_ok=True)
        raise
    finally:
        seg.close()
        reader.close()
    writer.close()
    tmp.replace(project.camera_mask_file)
    if progress:
        progress(1.0)
    return project.camera_mask_file

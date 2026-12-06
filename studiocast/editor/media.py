"""Frame-accurate-enough random access into the recorded MP4s."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import cv2
import numpy as np


class VideoReader:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.cap = cv2.VideoCapture(self.path)
        if not self.cap.isOpened():
            raise IOError(f"Cannot open {self.path}")
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.frame_count = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self.width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self._next_index = 0
        self._last_index = -1
        self._last_frame: Optional[np.ndarray] = None

    @property
    def duration(self) -> float:
        return self.frame_count / self.fps if self.fps else 0.0

    def frame_at(self, t: float) -> Optional[np.ndarray]:
        idx = int(round(t * self.fps))
        idx = max(0, min(idx, self.frame_count - 1)) if self.frame_count > 0 else max(0, idx)
        if idx == self._last_index and self._last_frame is not None:
            return self._last_frame
        # short forward jumps: decode through (faster and more exact than seeking)
        if not (self._next_index <= idx <= self._next_index + 15):
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            self._next_index = idx
        frame = None
        while self._next_index <= idx:
            ok, f = self.cap.read()
            if not ok:
                break
            frame = f
            self._next_index += 1
        if frame is None:
            return self._last_frame
        self._last_index, self._last_frame = idx, frame
        return frame

    def close(self) -> None:
        self.cap.release()

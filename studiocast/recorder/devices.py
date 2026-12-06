"""Discover monitors, cameras and microphones."""
from __future__ import annotations

import sys
from dataclasses import dataclass


@dataclass
class Device:
    index: int
    name: str


def enable_dpi_awareness() -> None:
    """On Windows, make screen + cursor coordinates use real pixels (fixes 125%/150% scaling)."""
    if sys.platform != "win32":
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def list_monitors() -> list[Device]:
    try:
        import mss
        with mss.mss() as sct:
            return [Device(i, f"Display {i}  ({m['width']}x{m['height']})")
                    for i, m in enumerate(sct.monitors) if i > 0]
    except Exception:
        return []


def list_cameras(max_index: int = 5) -> list[Device]:
    import cv2
    found = []
    backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
    for i in range(max_index):
        cap = cv2.VideoCapture(i, backend)
        ok = cap.isOpened() and cap.read()[0]
        cap.release()
        if ok:
            found.append(Device(i, f"Camera {i}"))
    return found


def list_microphones() -> list[Device]:
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        default_api = sd.default.hostapi
    except Exception:
        return []
    mics = []
    for i, d in enumerate(devices):
        # Windows lists every mic once per audio API; keep only the default API's copy
        if d["max_input_channels"] > 0 and d["hostapi"] == default_api:
            mics.append(Device(i, d["name"]))
    return mics


def default_microphone() -> int | None:
    try:
        import sounddevice as sd
        idx = sd.default.device[0]
        return idx if idx is not None and idx >= 0 else None
    except Exception:
        return None

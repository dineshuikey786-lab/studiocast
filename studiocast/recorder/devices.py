"""Discover monitors, cameras and microphones."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Optional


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


# ---------------------------------------------------------------- windows (Win32)
@dataclass
class WindowInfo:
    handle: int
    title: str


def list_windows() -> list[WindowInfo]:
    """Visible top-level application windows (Windows only; empty elsewhere)."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes
    user32, dwmapi = ctypes.windll.user32, ctypes.windll.dwmapi
    own_pid = __import__("os").getpid()
    found: list[WindowInfo] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        if user32.GetWindow(hwnd, 4):  # GW_OWNER: skip owned popups / tool windows
            return True
        cloaked = wintypes.DWORD()
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))  # DWMWA_CLOAKED
        if cloaked.value:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own_pid:
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value.strip()
        r = window_rect(int(hwnd))
        if title and title != "Program Manager" and r and r["width"] > 100 and r["height"] > 80:
            found.append(WindowInfo(int(hwnd), title))
        return True

    user32.EnumWindows(cb, 0)
    return found


def window_rect(handle: int) -> Optional[dict]:
    """Visible bounds of a window in physical pixels (without the invisible resize border)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    rect = wintypes.RECT()
    ok = ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(handle), 9, ctypes.byref(rect),
                                                     ctypes.sizeof(rect)) == 0  # DWMWA_EXTENDED_FRAME_BOUNDS
    if not ok and not ctypes.windll.user32.GetWindowRect(wintypes.HWND(handle), ctypes.byref(rect)):
        return None
    return {"left": rect.left, "top": rect.top, "width": rect.right - rect.left, "height": rect.bottom - rect.top}


def focus_window(handle: int) -> None:
    if sys.platform != "win32":
        return
    import ctypes
    try:
        ctypes.windll.user32.ShowWindow(handle, 9)  # SW_RESTORE
        ctypes.windll.user32.SetForegroundWindow(handle)
    except Exception:
        pass

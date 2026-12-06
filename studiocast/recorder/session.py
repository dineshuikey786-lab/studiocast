"""Recording session: screen + webcam + microphone on one shared clock, with pause/resume."""
from __future__ import annotations

import json
import queue
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

from ..editor.project import Project
from .ffmpeg import VideoWriter


class RecordingClock:
    """Wall clock that can be paused. elapsed() = recorded seconds (pauses excluded)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._start: Optional[float] = None
        self._paused_at: Optional[float] = None
        self._paused_total = 0.0
        self.stopped = False

    def start(self) -> None:
        with self._lock:
            self._start = time.perf_counter()

    @property
    def running(self) -> bool:
        return self._start is not None and self._paused_at is None and not self.stopped

    @property
    def paused(self) -> bool:
        return self._paused_at is not None

    def pause(self) -> None:
        with self._lock:
            if self._paused_at is None:
                self._paused_at = time.perf_counter()

    def resume(self) -> None:
        with self._lock:
            if self._paused_at is not None:
                self._paused_total += time.perf_counter() - self._paused_at
                self._paused_at = None

    def elapsed(self) -> float:
        with self._lock:
            if self._start is None:
                return 0.0
            now = self._paused_at if self._paused_at is not None else time.perf_counter()
            return now - self._start - self._paused_total


# ---------------------------------------------------------------- cursor
class CursorSampler:
    """Reads the global mouse position and left-click state (Windows; no-op elsewhere)."""

    def __init__(self, monitor: dict):
        self.mon = monitor
        self.points: list[tuple[float, float, float]] = []
        self.clicks: list[tuple[float, float, float]] = []
        self._was_down = False
        self._api = None
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            self._api = ctypes.windll.user32
            self._pt = wintypes.POINT()
            self._byref = ctypes.byref

    def sample(self, t: float) -> None:
        if self._api is None:
            return
        self._api.GetCursorPos(self._byref(self._pt))
        x = (self._pt.x - self.mon["left"]) / self.mon["width"]
        y = (self._pt.y - self.mon["top"]) / self.mon["height"]
        if not self.points or (abs(self.points[-1][1] - x) + abs(self.points[-1][2] - y)) > 1e-4 \
                or t - self.points[-1][0] > 0.5:
            self.points.append((round(t, 4), round(x, 5), round(y, 5)))
        down = bool(self._api.GetAsyncKeyState(0x01) & 0x8000)
        if down and not self._was_down and 0 <= x <= 1 and 0 <= y <= 1:
            self.clicks.append((round(t, 4), round(x, 5), round(y, 5)))
        self._was_down = down


# ---------------------------------------------------------------- screen
class ScreenRecorder(threading.Thread):
    """Captures a screen rectangle ({left, top, width, height} in physical pixels)."""

    def __init__(self, rect: dict, path: Path, clock: RecordingClock, fps: int = 30,
                 max_height: int = 1440):
        super().__init__(daemon=True, name="screen")
        self.rect, self.path, self.clock, self.fps = rect, path, clock, fps
        self.max_height = max_height
        self.stop_event = threading.Event()
        self.cursor: Optional[CursorSampler] = None
        self.frames_written = 0
        self.error: Optional[BaseException] = None

    def run(self) -> None:
        import mss
        try:
            with mss.mss() as sct:
                mon = even_rect(self.rect)
                self.cursor = CursorSampler(mon)
                w, h = mon["width"], mon["height"]
                if h > self.max_height:  # keep 4K screens real-time; 1440p is plenty for zooming
                    w, h = int(w * self.max_height / h) // 2 * 2, self.max_height
                writer = VideoWriter(self.path, w, h, self.fps, crf=18, preset="ultrafast")
                frame = None
                try:
                    while not self.stop_event.is_set():
                        if self.clock.paused:
                            time.sleep(0.01)
                            continue
                        t = self.clock.elapsed()
                        raw = np.asarray(sct.grab(mon))[:, :, :3]
                        frame = raw if raw.shape[0] == h else cv2.resize(raw, (w, h), interpolation=cv2.INTER_AREA)
                        self.cursor.sample(t)
                        # constant frame rate: repeat the frame if we fell behind the clock
                        target = int(t * self.fps) + 1
                        while self.frames_written < target:
                            writer.write(frame)
                            self.frames_written += 1
                        next_t = self.frames_written / self.fps
                        delay = next_t - self.clock.elapsed()
                        if delay > 0:
                            time.sleep(delay)
                    if frame is not None:  # pad to the final clock time
                        target = int(self.clock.elapsed() * self.fps)
                        while self.frames_written < target:
                            writer.write(frame)
                            self.frames_written += 1
                finally:
                    writer.close()
        except BaseException as e:  # surfaced to the UI by the session
            self.error = e


# ---------------------------------------------------------------- camera
class CameraSource(threading.Thread):
    """Runs the webcam continuously (for the live bubble); writes to disk while recording."""

    def __init__(self, index: int, width: int = 1280, height: int = 720,
                 on_frame: Optional[Callable[[np.ndarray], None]] = None):
        super().__init__(daemon=True, name="camera")
        self.index, self.req_w, self.req_h = index, width, height
        self.on_frame = on_frame
        self.latest: Optional[np.ndarray] = None
        self.stop_event = threading.Event()
        self._lock = threading.Lock()
        self._writer: Optional[VideoWriter] = None
        self._clock: Optional[RecordingClock] = None
        self._fps = 30
        self.frames_written = 0
        self.opened = threading.Event()
        self.error: Optional[str] = None

    def run(self) -> None:
        backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
        cap = cv2.VideoCapture(self.index, backend)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.req_w)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.req_h)
        if not cap.isOpened():
            self.error = f"Could not open camera {self.index}"
            self.opened.set()
            return
        self.opened.set()
        try:
            while not self.stop_event.is_set():
                ok, frame = cap.read()
                if not ok:
                    time.sleep(0.01)
                    continue
                self.latest = frame
                if self.on_frame:
                    self.on_frame(frame)
                with self._lock:
                    if self._writer is not None and self._clock is not None and not self._clock.paused:
                        target = int(self._clock.elapsed() * self._fps) + 1
                        while self.frames_written < target:
                            self._writer.write(frame)
                            self.frames_written += 1
        finally:
            cap.release()

    def frame_size(self, timeout: float = 5.0) -> Optional[tuple[int, int]]:
        end = time.time() + timeout
        while self.latest is None and time.time() < end and not self.error:
            time.sleep(0.02)
        return None if self.latest is None else (self.latest.shape[1], self.latest.shape[0])

    def begin_recording(self, path: Path, clock: RecordingClock, fps: int = 30) -> bool:
        size = self.frame_size()
        if size is None:
            return False
        with self._lock:
            self._writer = VideoWriter(path, size[0], size[1], fps, crf=20, preset="ultrafast")
            self._clock, self._fps, self.frames_written = clock, fps, 0
        return True

    def end_recording(self) -> None:
        with self._lock:
            if self._writer is not None:
                if self.latest is not None and self._clock is not None:
                    target = int(self._clock.elapsed() * self._fps)
                    while self.frames_written < target:
                        self._writer.write(self.latest)
                        self.frames_written += 1
                self._writer.close()
            self._writer, self._clock = None, None

    def stop(self) -> None:
        self.stop_event.set()


# ---------------------------------------------------------------- audio
class AudioRecorder:
    def __init__(self, device: Optional[int], path: Path, clock: RecordingClock):
        import sounddevice as sd
        import soundfile as sf
        info = sd.query_devices(device, "input")
        self.samplerate = int(info["default_samplerate"]) or 48000
        self.channels = 1 if info["max_input_channels"] < 2 else 2
        self.clock = clock
        self.level = 0.0  # 0..1 for the VU meter
        self._q: "queue.Queue[Optional[np.ndarray]]" = queue.Queue()
        self._file = sf.SoundFile(str(path), mode="w", samplerate=self.samplerate,
                                  channels=self.channels, subtype="PCM_16")
        self._stream = sd.InputStream(device=device, channels=self.channels, samplerate=self.samplerate,
                                      dtype="float32", callback=self._callback)
        self._thread = threading.Thread(target=self._drain, daemon=True, name="audio-writer")

    def _callback(self, indata, frames, time_info, status) -> None:
        self.level = float(np.sqrt(np.mean(indata ** 2))) * 4
        if self.clock.running:
            self._q.put(indata.copy())

    def _drain(self) -> None:
        while True:
            block = self._q.get()
            if block is None:
                break
            self._file.write(block)

    def start(self) -> None:
        self._thread.start()
        self._stream.start()

    def stop(self) -> None:
        self._stream.stop()
        self._stream.close()
        self._q.put(None)
        self._thread.join()
        self._file.close()


# ---------------------------------------------------------------- session
@dataclass
class SessionOptions:
    monitor_index: int = 1
    # what to capture: "display" (whole monitor), "area" (region), "window", or "camera" (camera only)
    capture: str = "display"
    region: Optional[dict] = None       # absolute {left, top, width, height} for "area"
    window_handle: Optional[int] = None  # HWND for "window" (Windows)
    record_screen: bool = True
    microphone: Optional[int] = None
    record_audio: bool = True
    fps: int = 30
    record_system_audio: bool = False
    record_keys: bool = True
    output_root: Path = Path.home() / "Videos" / "StudioCast"


class RecordingSession:
    def __init__(self, options: SessionOptions, camera: Optional[CameraSource] = None):
        self.options = options
        self.camera = camera
        self.clock = RecordingClock()
        stamp = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
        self.folder = Path(options.output_root) / f"Recording {stamp}"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.screen: Optional[ScreenRecorder] = None
        self.audio: Optional[AudioRecorder] = None
        self.system_audio = None
        self.inputs = None

    def start(self) -> None:
        o = self.options
        if o.record_audio:
            try:
                self.audio = AudioRecorder(o.microphone, self.folder / "audio.wav", self.clock)
            except Exception as e:
                print(f"[audio] disabled: {e}")
                self.audio = None
        camera_only = o.capture == "camera"
        if camera_only and self.camera is None:
            raise RuntimeError("Camera-only recording needs a camera.")
        monitor = None if camera_only else capture_rect(o)
        if monitor is not None:
            self.screen = ScreenRecorder(monitor, self.folder / "screen.mp4", self.clock, o.fps)
        elif not camera_only:
            raise RuntimeError("Could not find the display, area or window to record.")
        if o.record_system_audio:
            from .system_audio import SystemAudioRecorder
            self.system_audio = SystemAudioRecorder(self.folder / "system.wav", self.clock)
        if monitor is not None:
            from .inputs import InputRecorder
            # on Windows the cursor sampler already tracks the mouse; elsewhere use pynput for it
            self.inputs = InputRecorder(self.clock, monitor, record_keys=o.record_keys,
                                        record_mouse=sys.platform != "win32")
            self.inputs.start()
        if self.audio:
            self.audio.start()
        if self.system_audio:
            self.system_audio.start()
        self.clock.start()
        if self.screen:
            self.screen.start()
        if self.camera is not None and not self.camera.begin_recording(self.folder / "camera.mp4", self.clock, o.fps):
            self.camera = None
            if camera_only:
                self.stop()
                raise RuntimeError("The camera did not deliver any frames.")

    def pause(self) -> None:
        self.clock.pause()

    def resume(self) -> None:
        self.clock.resume()

    @property
    def elapsed(self) -> float:
        return self.clock.elapsed()

    def stop(self) -> Project:
        duration = self.clock.elapsed()
        self.clock.stopped = True
        if self.screen:
            self.screen.stop_event.set()
            self.screen.join()
            if self.screen.error:
                raise RuntimeError(f"Screen capture failed: {self.screen.error}")
        if self.camera is not None:
            self.camera.end_recording()
        if self.audio:
            self.audio.stop()
        if self.system_audio:
            self.system_audio.stop_event.set()
            self.system_audio.join(timeout=3)
            if self.system_audio.error or self.system_audio.written == 0:
                (self.folder / "system.wav").unlink(missing_ok=True)
        points, clicks = [], []
        if self.screen and self.screen.cursor:
            points, clicks = self.screen.cursor.points, self.screen.cursor.clicks
        if self.inputs:
            self.inputs.stop()
            if not points:
                points, clicks = self.inputs.points, self.inputs.clicks
            if self.options.record_keys:
                (self.folder / "keys.json").write_text(json.dumps(self.inputs.result()))
        if points:
            (self.folder / "cursor.json").write_text(json.dumps({"points": points, "clicks": clicks}))
        if self.screen:
            duration = self.screen.frames_written / self.options.fps
        elif self.camera is not None and (self.folder / "camera.mp4").exists():
            # camera-only: the camera recording doubles as the "screen" track
            duration = self.camera.frames_written / self.options.fps
            shutil.copyfile(self.folder / "camera.mp4", self.folder / "screen.mp4")
        project = Project(folder=str(self.folder), fps=self.options.fps, duration=duration)
        project.export.fps = self.options.fps
        if not self.screen:
            project.camera.mode = "camera_only"
            project.camera.mirror = True
        project.save()
        return project


def even_rect(r: dict) -> dict:
    """H.264 needs even dimensions."""
    return {"left": int(r["left"]), "top": int(r["top"]),
            "width": max(2, int(r["width"]) // 2 * 2), "height": max(2, int(r["height"]) // 2 * 2)}


def capture_rect(o: SessionOptions) -> Optional[dict]:
    """Resolve the session's capture target to an absolute screen rectangle."""
    if o.capture == "area" and o.region:
        return even_rect(o.region)
    if o.capture == "window" and o.window_handle:
        from .devices import focus_window, window_rect
        r = window_rect(o.window_handle)
        if r:
            focus_window(o.window_handle)
            mon = _monitor_rect(0)  # virtual screen: clip windows that hang off-screen
            if mon:
                left, top = max(r["left"], mon["left"]), max(r["top"], mon["top"])
                right = min(r["left"] + r["width"], mon["left"] + mon["width"])
                bottom = min(r["top"] + r["height"], mon["top"] + mon["height"])
                r = {"left": left, "top": top, "width": right - left, "height": bottom - top}
            if r["width"] >= 64 and r["height"] >= 64:
                return even_rect(r)
        return None
    m = _monitor_rect(o.monitor_index)
    return even_rect(m) if m else None


def _monitor_rect(index: int) -> Optional[dict]:
    try:
        import mss
        with mss.mss() as sct:
            return dict(sct.monitors[index])
    except Exception:
        return None

"""Recorder logic tests that don't need real devices."""
import time
from types import SimpleNamespace as K

from studiocast.recorder.inputs import ShortcutTracker, key_label
from studiocast.recorder.session import RecordingClock


def key(name=None, vk=None, char=None):
    return K(name=name, vk=vk, char=char)


def test_shortcuts_and_privacy():
    tr = ShortcutTracker()
    ctrl, shift = key(name="ctrl_l"), key(name="shift")
    # typing "hi" -> only timestamps, no characters
    tr.press(key(vk=72, char="h"), 0.10)
    tr.press(key(vk=73, char="i"), 0.20)
    # Ctrl+C (Windows delivers a control character)
    tr.press(ctrl, 1.0)
    tr.press(key(vk=67, char="\x03"), 1.05)
    tr.release(ctrl)
    # Ctrl+Shift+P
    tr.press(ctrl, 2.0)
    tr.press(shift, 2.01)
    tr.press(key(vk=80, char="\x10"), 2.05)
    tr.release(shift)
    tr.release(ctrl)
    # F5 alone, Shift+Tab
    tr.press(key(name="f5"), 3.0)
    tr.press(shift, 4.0)
    tr.press(key(name="tab"), 4.1)
    tr.release(shift)
    # plain Enter is typing, not a shortcut
    tr.press(key(name="enter"), 5.0)
    assert tr.shortcuts == [(1.05, "Ctrl+C"), (2.05, "Ctrl+Shift+P"), (3.0, "F5"), (4.1, "Shift+Tab")]
    assert tr.typing == [0.1, 0.2, 5.0]
    assert all(isinstance(t, float) for t in tr.typing)   # nothing but timestamps


def test_key_labels():
    assert key_label(key(name="up")) == "↑"
    assert key_label(key(name="ctrl_l")) is None
    assert key_label(key(char="\x01")) == "A"
    assert key_label(key(vk=191)) == "/"


def test_clock_pause():
    c = RecordingClock()
    c.start()
    time.sleep(0.05)
    c.pause()
    t = c.elapsed()
    time.sleep(0.05)
    assert abs(c.elapsed() - t) < 1e-6 and not c.running
    c.resume()
    assert c.running


def test_app_hotkeys_not_recorded():
    tr = ShortcutTracker()
    alt, shift = key(name="alt_l"), key(name="shift")
    tr.press(alt, 1.0)
    tr.press(shift, 1.0)
    tr.press(key(vk=82, char="R"), 1.1)
    assert tr.shortcuts == []


def test_capture_rect_even_and_area():
    from studiocast.recorder.session import SessionOptions, capture_rect, even_rect
    assert even_rect({"left": 5, "top": 7, "width": 101, "height": 77}) == \
        {"left": 5, "top": 7, "width": 100, "height": 76}
    r = capture_rect(SessionOptions(capture="area", region={"left": 10, "top": 20, "width": 333, "height": 201}))
    assert r == {"left": 10, "top": 20, "width": 332, "height": 200}


class FakeCamera:
    """Stands in for CameraSource: writes solid frames on the recording clock."""

    def __init__(self):
        import threading
        self.frames_written = 0
        self._stop = threading.Event()

    def begin_recording(self, path, clock, fps=30):
        import threading

        import numpy as np

        from studiocast.recorder.ffmpeg import VideoWriter
        self._w = VideoWriter(path, 320, 240, fps)
        self._clock, self._fps = clock, fps
        frame = np.full((240, 320, 3), 90, np.uint8)

        def loop():
            while not self._stop.is_set():
                target = int(self._clock.elapsed() * fps) + 1
                while self.frames_written < target:
                    self._w.write(frame)
                    self.frames_written += 1
                time.sleep(0.005)
        self._t = threading.Thread(target=loop, daemon=True)
        self._t.start()
        return True

    def end_recording(self):
        self._stop.set()
        self._t.join()
        self._w.close()


def test_camera_only_session(tmp_path):
    from studiocast.editor.project import Project
    from studiocast.recorder.session import RecordingSession, SessionOptions
    s = RecordingSession(SessionOptions(capture="camera", record_audio=False, output_root=tmp_path),
                         FakeCamera())
    s.start()
    time.sleep(0.6)
    p = s.stop()
    loaded = Project.load(p.folder)
    assert loaded.camera.mode == "camera_only" and loaded.duration > 0.3
    assert loaded.screen_file.exists() and loaded.has_camera

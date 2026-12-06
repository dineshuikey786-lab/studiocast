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

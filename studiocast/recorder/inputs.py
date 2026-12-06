"""Keyboard + mouse capture during recording (via pynput).

Privacy: typed characters are never stored. We keep only
  * keyboard *shortcuts* (a key pressed while Ctrl / Alt / Win is held, or F-keys), e.g. "Ctrl+Shift+P"
  * timestamps of ordinary key presses, to detect typing sections (no key identity)
"""
from __future__ import annotations

import threading
from typing import Optional

MODIFIERS = {
    "ctrl": "Ctrl", "ctrl_l": "Ctrl", "ctrl_r": "Ctrl",
    "alt": "Alt", "alt_l": "Alt", "alt_r": "Alt", "alt_gr": "Alt",
    "shift": "Shift", "shift_l": "Shift", "shift_r": "Shift",
    "cmd": "Win", "cmd_l": "Win", "cmd_r": "Win",
}
MOD_ORDER = ["Ctrl", "Alt", "Shift", "Win"]
SPECIAL = {
    "enter": "Enter", "tab": "Tab", "esc": "Esc", "space": "Space", "backspace": "Backspace",
    "delete": "Del", "up": "↑", "down": "↓", "left": "←", "right": "→", "home": "Home", "end": "End",
    "page_up": "PgUp", "page_down": "PgDn", "insert": "Ins", "print_screen": "PrtSc",
}


def key_label(key) -> Optional[str]:
    """Human label for a pynput key, or None for modifiers."""
    name = getattr(key, "name", None)
    if name is not None:
        if name in MODIFIERS:
            return None
        if name.startswith("f") and name[1:].isdigit():
            return name.upper()
        return SPECIAL.get(name, name.replace("_", " ").title())
    vk = getattr(key, "vk", None)
    if vk is not None:
        if 65 <= vk <= 90 or 48 <= vk <= 57:
            return chr(vk)
        if 96 <= vk <= 105:
            return f"Num{vk - 96}"
        oem = {186: ";", 187: "=", 188: ",", 189: "-", 190: ".", 191: "/", 192: "`", 219: "[", 220: "\\",
               221: "]", 222: "'"}
        if vk in oem:
            return oem[vk]
    ch = getattr(key, "char", None)
    if ch:
        if len(ch) == 1 and ord(ch) < 32:   # Ctrl+letter arrives as a control character
            return chr(ord(ch) + 64)
        return ch.upper()
    return None


APP_HOTKEY_LABELS = {"Alt+Shift+R", "Shift+Alt+R", "Alt+Shift+P", "Shift+Alt+P"}


class ShortcutTracker:
    """Pure logic (testable without a keyboard): feed press/release events with timestamps."""

    def __init__(self) -> None:
        self.held: set[str] = set()
        self.shortcuts: list[tuple[float, str]] = []
        self.typing: list[float] = []

    def press(self, key, t: float) -> None:
        name = getattr(key, "name", None)
        if name in MODIFIERS:
            self.held.add(MODIFIERS[name])
            return
        label = key_label(key)
        if label is None:
            return
        mods = [m for m in MOD_ORDER if m in self.held]
        strong = any(m in self.held for m in ("Ctrl", "Alt", "Win"))
        is_fkey = label.startswith("F") and label[1:].isdigit()
        if strong or is_fkey or (mods == ["Shift"] and label in ("Tab", "Enter", "Del")):
            combo = "+".join(mods + [label])
            if combo in APP_HOTKEY_LABELS:  # StudioCast's own start/stop/pause keys
                return
            if not self.shortcuts or self.shortcuts[-1][1] != combo or t - self.shortcuts[-1][0] > 0.25:
                self.shortcuts.append((round(t, 3), combo))
        else:
            self.typing.append(round(t, 3))

    def release(self, key) -> None:
        name = getattr(key, "name", None)
        if name in MODIFIERS:
            self.held.discard(MODIFIERS[name])


class InputRecorder:
    """Global keyboard (and, off Windows, mouse) listener tied to the recording clock."""

    def __init__(self, clock, monitor: dict, record_keys: bool = True, record_mouse: bool = False):
        self.clock = clock
        self.mon = monitor
        self.tracker = ShortcutTracker()
        self.clicks: list[tuple[float, float, float]] = []
        self.points: list[tuple[float, float, float]] = []
        self._listeners = []
        self._lock = threading.Lock()
        self.record_keys, self.record_mouse = record_keys, record_mouse
        self.error: Optional[str] = None

    def start(self) -> None:
        try:
            from pynput import keyboard, mouse
        except Exception as e:  # no display / not installed
            self.error = str(e)
            return
        try:
            if self.record_keys:
                kl = keyboard.Listener(on_press=self._on_press, on_release=self._on_release)
                kl.daemon = True
                kl.start()
                self._listeners.append(kl)
            if self.record_mouse:
                ml = mouse.Listener(on_click=self._on_click, on_move=self._on_move)
                ml.daemon = True
                ml.start()
                self._listeners.append(ml)
        except Exception as e:
            self.error = str(e)

    def stop(self) -> None:
        for l in self._listeners:
            try:
                l.stop()
            except Exception:
                pass

    def _on_press(self, key) -> None:
        if self.clock.running:
            with self._lock:
                self.tracker.press(key, self.clock.elapsed())
        else:
            # still track modifiers while paused so combos stay correct
            name = getattr(key, "name", None)
            if name in MODIFIERS:
                self.tracker.held.add(MODIFIERS[name])

    def _on_release(self, key) -> None:
        with self._lock:
            self.tracker.release(key)

    def _norm(self, x, y):
        return (x - self.mon["left"]) / self.mon["width"], (y - self.mon["top"]) / self.mon["height"]

    def _on_click(self, x, y, button, pressed) -> None:
        if pressed and self.clock.running and getattr(button, "name", "") == "left":
            nx, ny = self._norm(x, y)
            if 0 <= nx <= 1 and 0 <= ny <= 1:
                self.clicks.append((round(self.clock.elapsed(), 4), round(nx, 5), round(ny, 5)))

    def _on_move(self, x, y) -> None:
        if self.clock.running:
            t = self.clock.elapsed()
            if not self.points or t - self.points[-1][0] >= 1 / 60:
                nx, ny = self._norm(x, y)
                self.points.append((round(t, 4), round(nx, 5), round(ny, 5)))

    def result(self) -> dict:
        return {"shortcuts": self.tracker.shortcuts, "typing": self.tracker.typing}


# ---------------------------------------------------------------- global hotkeys
HOTKEYS = {"record": "<alt>+<shift>+r", "pause": "<alt>+<shift>+p"}


class GlobalHotkeys:
    """System-wide hotkeys (work while another app has focus). Callbacks run on a listener thread."""

    def __init__(self, on_record, on_pause):
        self._listener = None
        try:
            from pynput import keyboard
            self._listener = keyboard.GlobalHotKeys({HOTKEYS["record"]: on_record, HOTKEYS["pause"]: on_pause})
            self._listener.daemon = True
        except Exception as e:  # no pynput / no display server
            print(f"[hotkeys] disabled: {e}")

    @property
    def available(self) -> bool:
        return self._listener is not None

    def start(self) -> None:
        if self._listener:
            try:
                self._listener.start()
            except Exception as e:
                print(f"[hotkeys] disabled: {e}")
                self._listener = None

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()

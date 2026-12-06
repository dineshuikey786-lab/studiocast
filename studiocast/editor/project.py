"""Project data model: everything the editor can change, saved as project.json.

A recording session folder looks like:

    my_recording/
        screen.mp4        screen capture (no audio)
        camera.mp4        webcam capture (optional)
        camera_mask.mp4   person mask for webcam background blur/replace (made in the editor)
        audio.wav         microphone (optional)
        system.wav        computer sound (optional)
        cursor.json       cursor positions + clicks over time
        keys.json         keyboard shortcuts + typing activity (no typed characters are stored)
        transcript.json   speech recognition result (made in the editor)
        project.json      edit decisions (this file)

All times stored in the project are *source* times (seconds into the recording).
Cuts and speed changes are applied on top by editor.timemap.
"""
from __future__ import annotations

import dataclasses
import json
import typing
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

# Built-in wallpapers: name -> (kind, colors).  "gradient" uses two colors top-left -> bottom-right.
WALLPAPERS: dict[str, tuple[str, tuple]] = {
    "Sunset": ("gradient", ("#ff7e5f", "#feb47b")),
    "Ocean": ("gradient", ("#2193b0", "#6dd5ed")),
    "Purple Haze": ("gradient", ("#7f00ff", "#e100ff")),
    "Midnight": ("gradient", ("#0f2027", "#2c5364")),
    "Mint": ("gradient", ("#11998e", "#38ef7d")),
    "Peach": ("gradient", ("#ffecd2", "#fcb69f")),
    "Charcoal": ("solid", ("#1e1e1e",)),
    "White": ("solid", ("#ffffff",)),
}

ANNOTATION_KINDS = ["arrow", "rect", "ellipse", "callout", "spotlight", "blur", "pixelate", "highlight"]


@dataclass
class Background:
    kind: str = "gradient"          # "solid" | "gradient" | "image"
    color1: str = "#7f00ff"
    color2: str = "#e100ff"
    image_path: str = ""
    padding: float = 0.08           # fraction of output size around the screen
    corner_radius: int = 18         # px at 1080p
    shadow: bool = True


@dataclass
class ZoomSegment:
    start: float                    # seconds
    end: float
    scale: float = 2.0              # 1.0 = no zoom
    cx: float = 0.5                 # zoom focus, normalised 0..1 of the screen recording
    cy: float = 0.5
    follow_cursor: bool = False     # smooth auto-pan that follows the cursor
    reason: str = ""                # "click" | "typing" | "" (manual)


@dataclass
class TextOverlay:
    start: float
    end: float
    text: str = "Your text"
    x: float = 0.5                  # centre, normalised 0..1 of output frame
    y: float = 0.1
    size: int = 48                  # px at 1080p
    color: str = "#ffffff"
    background: bool = True         # draw a rounded pill behind the text


@dataclass
class Annotation:
    """Drawn on the screen recording itself, so it stays attached to content when zooming.

    Coordinates are normalised 0..1 of the screen recording.
    * arrow / callout:  (x0, y0) = tip / pointer,  (x1, y1) = tail / bubble centre
    * other kinds:      (x0, y0)-(x1, y1) = box
    """
    start: float
    end: float
    kind: str = "arrow"
    x0: float = 0.35
    y0: float = 0.35
    x1: float = 0.55
    y1: float = 0.55
    color: str = "#ff3b5c"
    thickness: int = 6              # px at 1080p screen height
    text: str = "Click here"        # callout text
    strength: float = 0.6           # blur/pixelate amount, spotlight darkness


@dataclass
class CameraLayout:
    visible: bool = True
    # "overlay" = bubble on top of the screen; "side" = camera beside screen;
    # "camera_only" = full frame camera; "screen_only" = hide the camera.
    mode: str = "overlay"
    position: str = "bottom-right"  # top-left | top-right | bottom-left | bottom-right
    size: float = 0.22              # bubble size as a fraction of the output's short side
    shape: str = "circle"           # circle | rounded | square
    mirror: bool = True
    border: bool = True
    # virtual background (needs camera_mask.mp4, made by "Process background")
    bg_effect: str = "none"         # none | blur | color | image
    bg_blur: int = 25
    bg_color: str = "#2b2d42"
    bg_image: str = ""


@dataclass
class CameraLayoutChange:
    """Switch camera layout from `start` seconds onwards (cross-fades between layouts)."""
    start: float
    mode: str = "overlay"


@dataclass
class DynamicLayout:
    avoid_cursor: bool = True       # bubble hops to the other side when the cursor comes near
    shrink_on_zoom: bool = True     # bubble gets smaller while zoomed in
    intro_camera: float = 0.0       # seconds of full-screen camera at the start
    outro_camera: float = 0.0       # ... and at the end
    transition: float = 0.4         # cross-fade length between layouts


@dataclass
class CursorSettings:
    style: str = "arrow"            # arrow | dot | hidden
    size: float = 1.0
    highlight: str = "halo"         # none | halo | ring
    highlight_color: str = "#ffd60a"
    click_effect: str = "ripple"    # none | ripple
    smoothing: float = 0.5          # 0 = raw movement, 1 = very smooth
    hide_idle: bool = True          # fade out after 2s without movement


@dataclass
class MotionSettings:
    enabled: bool = False           # 3D tilt
    intensity: float = 0.5          # 0..1  (max ~14 degrees)
    follow_cursor: bool = True
    tilt_x: float = 0.3             # fixed tilt when not following the cursor (-1..1)
    tilt_y: float = -0.2


@dataclass
class KeystrokeSettings:
    show: bool = True
    position: str = "bottom"        # bottom | top
    size: int = 40


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class Caption:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


@dataclass
class CaptionSettings:
    show: bool = True
    size: int = 46
    y: float = 0.86
    style: str = "pill"             # pill | outline
    highlight_words: bool = True
    highlight_color: str = "#ffd60a"
    language: str = "auto"
    model: str = "small"


@dataclass
class Range:
    start: float
    end: float
    reason: str = ""                # "pause" | "filler" | "typing" | "" (manual)


@dataclass
class SpeedSegment:
    start: float
    end: float
    speed: float = 2.0
    reason: str = ""


@dataclass
class AudioSettings:
    noise_reduction: str = "off"    # off | standard | ai | ai_strong
    voice_enhance: bool = False     # EQ + de-ess + compression: "studio voice"
    reduce_breaths: bool = False    # gentle gate for breaths / mouth noise between words
    normalize: bool = True          # EBU R128 loudness -16 LUFS
    mic_volume: float = 1.0
    system_volume: float = 0.6


@dataclass
class ExportSettings:
    width: int = 1920
    height: int = 1080
    fps: int = 30
    crf: int = 20                   # lower = better quality
    burn_captions: bool = True
    write_srt: bool = True
    format: str = "mp4"             # mp4 | gif | mp3 (audio only)
    gif_fps: int = 15
    gif_width: int = 960


@dataclass
class Project:
    folder: str = ""
    fps: float = 30.0
    duration: float = 0.0
    trim_start: float = 0.0
    trim_end: Optional[float] = None
    background: Background = field(default_factory=Background)
    zooms: list[ZoomSegment] = field(default_factory=list)
    texts: list[TextOverlay] = field(default_factory=list)
    annotations: list[Annotation] = field(default_factory=list)
    camera: CameraLayout = field(default_factory=CameraLayout)
    layout_changes: list[CameraLayoutChange] = field(default_factory=list)
    dynamic: DynamicLayout = field(default_factory=DynamicLayout)
    cursor: CursorSettings = field(default_factory=CursorSettings)
    motion: MotionSettings = field(default_factory=MotionSettings)
    keystrokes: KeystrokeSettings = field(default_factory=KeystrokeSettings)
    captions: list[Caption] = field(default_factory=list)
    caption_style: CaptionSettings = field(default_factory=CaptionSettings)
    cuts: list[Range] = field(default_factory=list)
    speeds: list[SpeedSegment] = field(default_factory=list)
    audio: AudioSettings = field(default_factory=AudioSettings)
    export: ExportSettings = field(default_factory=ExportSettings)

    # ---- paths -----------------------------------------------------------
    @property
    def path(self) -> Path:
        return Path(self.folder)

    @property
    def screen_file(self) -> Path:
        return self.path / "screen.mp4"

    @property
    def camera_file(self) -> Path:
        return self.path / "camera.mp4"

    @property
    def camera_mask_file(self) -> Path:
        return self.path / "camera_mask.mp4"

    @property
    def audio_file(self) -> Path:
        return self.path / "audio.wav"

    @property
    def system_audio_file(self) -> Path:
        return self.path / "system.wav"

    @property
    def cursor_file(self) -> Path:
        return self.path / "cursor.json"

    @property
    def keys_file(self) -> Path:
        return self.path / "keys.json"

    @property
    def transcript_file(self) -> Path:
        return self.path / "transcript.json"

    @property
    def has_camera(self) -> bool:
        return self.camera_file.exists()

    @property
    def has_audio(self) -> bool:
        return self.audio_file.exists()

    @property
    def has_system_audio(self) -> bool:
        return self.system_audio_file.exists()

    @property
    def end_time(self) -> float:
        return self.duration if self.trim_end is None else min(self.trim_end, self.duration)

    def base_mode_at(self, t: float) -> str:
        mode = self.camera.mode
        for change in sorted(self.layout_changes, key=lambda c: c.start):
            if change.start <= t:
                mode = change.mode
        return mode

    def camera_mode_at(self, t: float) -> str:
        if not self.camera.visible:
            return "screen_only"
        d = self.dynamic
        if d.intro_camera > 0 and t < self.trim_start + d.intro_camera:
            return "camera_only"
        if d.outro_camera > 0 and t > self.end_time - d.outro_camera:
            return "camera_only"
        return self.base_mode_at(t)

    # ---- persistence -----------------------------------------------------
    def save(self) -> None:
        data = asdict(self)
        data.pop("folder")
        (self.path / "project.json").write_text(json.dumps(data, indent=1))

    @classmethod
    def load(cls, folder: str | Path) -> "Project":
        folder = Path(folder)
        file = folder / "project.json"
        data = json.loads(file.read_text()) if file.exists() else {}
        if "show_cursor_highlight" in data:  # older projects
            data.setdefault("cursor", {})["highlight"] = "halo" if data.pop("show_cursor_highlight") else "none"
        p = _from_dict(cls, data)
        p.folder = str(folder)
        return p


def _from_dict(cls, data):
    """Build a (nested) dataclass from a dict, ignoring unknown keys (forward compatible)."""
    hints = typing.get_type_hints(cls)
    kwargs = {}
    for f in dataclasses.fields(cls):
        if f.name not in data:
            continue
        kwargs[f.name] = _convert(hints[f.name], data[f.name])
    return cls(**kwargs)


def _convert(tp, value):
    origin = typing.get_origin(tp)
    if dataclasses.is_dataclass(tp) and isinstance(value, dict):
        return _from_dict(tp, value)
    if origin is list:
        (inner,) = typing.get_args(tp)
        return [_convert(inner, v) for v in value]
    return value


# ---------------------------------------------------------------- input tracks
def load_cursor_track(project: Project) -> list[tuple[float, float, float]]:
    """Return [(t, x_norm, y_norm), ...] sorted by time, or [] if not recorded."""
    if not project.cursor_file.exists():
        return []
    raw = json.loads(project.cursor_file.read_text())
    return [tuple(p) for p in raw.get("points", [])]


def load_clicks(project: Project) -> list[tuple[float, float, float]]:
    if not project.cursor_file.exists():
        return []
    return sorted(tuple(c) for c in json.loads(project.cursor_file.read_text()).get("clicks", []))


def load_keys(project: Project) -> tuple[list[tuple[float, str]], list[float]]:
    """(shortcuts [(t, 'Ctrl+C'), ...], typing key timestamps [t, ...])."""
    if not project.keys_file.exists():
        return [], []
    raw = json.loads(project.keys_file.read_text())
    return [tuple(s) for s in raw.get("shortcuts", [])], list(raw.get("typing", []))


def cursor_at(track: list[tuple[float, float, float]], t: float) -> Optional[tuple[float, float]]:
    """Linear interpolation of the cursor position at time t."""
    if not track:
        return None
    if t <= track[0][0]:
        return track[0][1], track[0][2]
    if t >= track[-1][0]:
        return track[-1][1], track[-1][2]
    lo, hi = 0, len(track) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if track[mid][0] <= t:
            lo = mid
        else:
            hi = mid
    t0, x0, y0 = track[lo]
    t1, x1, y1 = track[hi]
    a = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
    return x0 + (x1 - x0) * a, y0 + (y1 - y0) * a


def auto_zoom_from_clicks(project: Project, scale: float = 1.8, hold: float = 1.5) -> list[ZoomSegment]:
    """Kept for compatibility; see editor.ai.auto_zoom for clicks + typing."""
    from .ai import auto_zoom
    return auto_zoom(project, scale=scale, hold=hold, use_typing=False)

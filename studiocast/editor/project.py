"""Project data model: everything the editor can change, saved as project.json.

A recording session folder looks like:

    my_recording/
        screen.mp4      screen capture (no audio)
        camera.mp4      webcam capture (optional)
        audio.wav       microphone (optional)
        cursor.json     cursor positions over time (optional, used for auto-zoom)
        project.json    edit decisions (this file)
"""
from __future__ import annotations

import json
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


@dataclass
class Background:
    kind: str = "gradient"          # "solid" | "gradient" | "image"
    color1: str = "#7f00ff"
    color2: str = "#e100ff"
    image_path: str = ""
    padding: float = 0.08           # fraction of output size around the screen
    corner_radius: int = 18         # px at output resolution
    shadow: bool = True


@dataclass
class ZoomSegment:
    start: float                    # seconds
    end: float
    scale: float = 2.0              # 1.0 = no zoom
    cx: float = 0.5                 # zoom focus, normalised 0..1 of the screen recording
    cy: float = 0.5
    follow_cursor: bool = False     # use recorded cursor position instead of cx/cy


@dataclass
class TextOverlay:
    start: float
    end: float
    text: str = "Your text"
    x: float = 0.5                  # centre, normalised 0..1 of output frame
    y: float = 0.1
    size: int = 48                  # px at 1080p, scaled for other sizes
    color: str = "#ffffff"
    background: bool = True         # draw a rounded pill behind the text


@dataclass
class CameraLayout:
    visible: bool = True
    # "overlay" = bubble on top of the screen; "side" = camera beside screen;
    # "camera_only" = full frame camera; "screen_only" = hide the camera.
    mode: str = "overlay"
    position: str = "bottom-right"  # top-left | top-right | bottom-left | bottom-right
    size: float = 0.22              # bubble size as a fraction of output height
    shape: str = "circle"           # circle | rounded | square
    mirror: bool = True
    border: bool = True


@dataclass
class CameraLayoutChange:
    """Switch camera layout from `start` seconds onwards (Loom-style scene changes)."""
    start: float
    mode: str = "overlay"


@dataclass
class ExportSettings:
    width: int = 1920
    height: int = 1080
    fps: int = 30
    crf: int = 20                   # lower = better quality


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
    camera: CameraLayout = field(default_factory=CameraLayout)
    layout_changes: list[CameraLayoutChange] = field(default_factory=list)
    export: ExportSettings = field(default_factory=ExportSettings)
    show_cursor_highlight: bool = True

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
    def audio_file(self) -> Path:
        return self.path / "audio.wav"

    @property
    def cursor_file(self) -> Path:
        return self.path / "cursor.json"

    @property
    def has_camera(self) -> bool:
        return self.camera_file.exists()

    @property
    def has_audio(self) -> bool:
        return self.audio_file.exists()

    @property
    def end_time(self) -> float:
        return self.duration if self.trim_end is None else min(self.trim_end, self.duration)

    def camera_mode_at(self, t: float) -> str:
        mode = self.camera.mode
        for change in sorted(self.layout_changes, key=lambda c: c.start):
            if change.start <= t:
                mode = change.mode
        if not self.camera.visible:
            mode = "screen_only"
        return mode

    # ---- persistence -----------------------------------------------------
    def save(self) -> None:
        data = asdict(self)
        data.pop("folder")
        (self.path / "project.json").write_text(json.dumps(data, indent=2))

    @classmethod
    def load(cls, folder: str | Path) -> "Project":
        folder = Path(folder)
        file = folder / "project.json"
        data = json.loads(file.read_text()) if file.exists() else {}
        p = cls(folder=str(folder))
        for key in ("fps", "duration", "trim_start", "trim_end", "show_cursor_highlight"):
            if key in data:
                setattr(p, key, data[key])
        if "background" in data:
            p.background = Background(**data["background"])
        if "camera" in data:
            p.camera = CameraLayout(**data["camera"])
        if "export" in data:
            p.export = ExportSettings(**data["export"])
        p.zooms = [ZoomSegment(**z) for z in data.get("zooms", [])]
        p.texts = [TextOverlay(**t) for t in data.get("texts", [])]
        p.layout_changes = [CameraLayoutChange(**c) for c in data.get("layout_changes", [])]
        return p


def load_cursor_track(project: Project) -> list[tuple[float, float, float]]:
    """Return [(t, x_norm, y_norm), ...] sorted by time, or [] if not recorded."""
    if not project.cursor_file.exists():
        return []
    raw = json.loads(project.cursor_file.read_text())
    return [tuple(p) for p in raw.get("points", [])]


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
    """Screen Studio-style auto zoom: create a zoom segment around every recorded click."""
    if not project.cursor_file.exists():
        return []
    raw = json.loads(project.cursor_file.read_text())
    clicks = sorted(raw.get("clicks", []))
    segments: list[ZoomSegment] = []
    for t, x, y in clicks:
        start, end = max(0.0, t - 0.4), min(project.duration, t + hold)
        if segments and start <= segments[-1].end + 0.5:
            # merge with previous zoom so the camera doesn't bounce in and out
            segments[-1].end = end
            continue
        segments.append(ZoomSegment(start=start, end=end, scale=scale, cx=x, cy=y, follow_cursor=True))
    return segments

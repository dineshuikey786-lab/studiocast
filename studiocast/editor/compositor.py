"""Renders one output frame from the raw recordings + the project's edit settings.

The same code drives the live editor preview (at a small size) and the final export
(at full size), so what you see in the editor is what you get in the MP4.
All frames are BGR uint8 numpy arrays (OpenCV convention). All times are source times.

Layers, back to front:
  wallpaper -> screen (annotations, zoom/pan, cursor effects, 3D tilt, shadow)
  -> camera (bubble / side / full, virtual background) -> titles -> keystrokes -> captions
"""
from __future__ import annotations

import math
import os
import sys
from functools import lru_cache
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .project import Annotation, Caption, Project, TextOverlay, ZoomSegment, load_clicks, load_cursor_track, load_keys

ZOOM_RAMP = 0.45       # seconds to ease in/out of a zoom
TEXT_FADE = 0.25       # seconds to fade text / annotations in and out
CLICK_RIPPLE = 0.5     # seconds a click ripple lasts
KEY_SHOW = 1.6         # seconds a keyboard shortcut stays on screen
IDLE_HIDE = 2.0        # seconds without movement before the cursor fades out
MAX_TILT_DEG = 14.0


# ================================================================ small helpers
def hex_to_bgr(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    return b, g, r


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    b, g, r = hex_to_bgr(color)
    return r, g, b


def ease_in_out(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def rounded_mask(w: int, h: int, radius: int) -> np.ndarray:
    """Float mask 0..1 (h, w, 1) with anti-aliased rounded corners."""
    return _rounded_mask(int(w), int(h), int(max(0, min(radius, w // 2, h // 2))))


@lru_cache(maxsize=48)
def _rounded_mask(w: int, h: int, r: int) -> np.ndarray:
    ss = 4  # supersample for smooth edges
    m = np.zeros((h * ss, w * ss), np.uint8)
    R = r * ss
    if R == 0:
        m[:] = 255
    else:
        cv2.rectangle(m, (R, 0), (w * ss - R - 1, h * ss - 1), 255, -1)
        cv2.rectangle(m, (0, R), (w * ss - 1, h * ss - R - 1), 255, -1)
        for cx, cy in ((R, R), (w * ss - R - 1, R), (R, h * ss - R - 1), (w * ss - R - 1, h * ss - R - 1)):
            cv2.circle(m, (cx, cy), R, 255, -1, lineType=cv2.LINE_AA)
    m = cv2.resize(m, (w, h), interpolation=cv2.INTER_AREA)
    return (m.astype(np.float32) / 255.0)[..., None]


def blend(dst: np.ndarray, src: np.ndarray, mask: np.ndarray, x: int, y: int, opacity: float = 1.0) -> None:
    """Alpha-blend src onto dst at (x, y) in place, clipping to dst bounds."""
    h, w = src.shape[:2]
    H, W = dst.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x0 >= x1 or y0 >= y1:
        return
    s = src[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)
    a = mask[y0 - y:y1 - y, x0 - x:x1 - x]
    if a.ndim == 2:
        a = a[..., None]
    a = a * opacity
    d = dst[y0:y1, x0:x1].astype(np.float32)
    dst[y0:y1, x0:x1] = (s * a + d * (1 - a)).astype(np.uint8)


def draw_shadow(dst: np.ndarray, x: int, y: int, w: int, h: int, radius: int, strength: float = 0.45) -> None:
    blur = max(9, int(min(dst.shape[:2]) * 0.03)) | 1
    pad = blur
    m = np.zeros((h + 2 * pad, w + 2 * pad, 1), np.float32)
    m[pad:pad + h, pad:pad + w] = rounded_mask(w, h, radius)
    m = cv2.GaussianBlur(m, (blur * 2 + 1, blur * 2 + 1), 0)[..., None] * strength
    black = np.zeros((m.shape[0], m.shape[1], 3), np.uint8)
    blend(dst, black, m, x - pad, y - pad + blur // 3)


def fit_rect(src_w: int, src_h: int, box_x: int, box_y: int, box_w: int, box_h: int) -> tuple[int, int, int, int]:
    """Largest rect with the source aspect ratio, centred in the box."""
    scale = min(box_w / src_w, box_h / src_h)
    w, h = max(2, int(src_w * scale)), max(2, int(src_h * scale))
    return box_x + (box_w - w) // 2, box_y + (box_h - h) // 2, w, h


def cover_crop(img: np.ndarray, w: int, h: int) -> np.ndarray:
    """Resize + centre-crop img to exactly fill w x h."""
    ih, iw = img.shape[:2]
    scale = max(w / iw, h / ih)
    nw, nh = max(w, int(round(iw * scale))), max(h, int(round(ih * scale)))
    r = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    x, y = (nw - w) // 2, (nh - h) // 2
    return r[y:y + h, x:x + w]


def fast_blur(img: np.ndarray, strength: int) -> np.ndarray:
    """Strong blur cheaply: downscale, blur, upscale."""
    h, w = img.shape[:2]
    f = 4
    small = cv2.resize(img, (max(1, w // f), max(1, h // f)), interpolation=cv2.INTER_AREA)
    k = max(1, int(strength) // f) * 2 + 1
    small = cv2.GaussianBlur(small, (k, k), 0)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


# ================================================================ fonts / text
@lru_cache(maxsize=24)
def _font(px: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    candidates = []
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        names = ("segoeuib.ttf", "arialbd.ttf", "segoeui.ttf", "arial.ttf") if bold else ("segoeui.ttf", "arial.ttf")
        candidates += [os.path.join(windir, "Fonts", f) for f in names]
        candidates += [os.path.join(windir, "Fonts", f) for f in ("Nirmala.ttf", "msyh.ttc", "YuGothB.ttc")]
    candidates += ["/System/Library/Fonts/Helvetica.ttc",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
                   else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                   "DejaVuSans-Bold.ttf", "arial.ttf"]
    for c in candidates:
        try:
            return ImageFont.truetype(c, px)
        except OSError:
            continue
    return ImageFont.load_default(size=px)


def _rgba_to_layer(img: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    arr = np.asarray(img)
    return arr[..., 2::-1].copy(), arr[..., 3:4].astype(np.float32) / 255.0


@lru_cache(maxsize=64)
def _text_pill(text: str, px: int, color: str, background: bool) -> tuple[np.ndarray, np.ndarray]:
    font = _font(px)
    l, t, r, b = font.getbbox(text)
    tw, th = r - l, b - t
    pad_x, pad_y = int(px * 0.6), int(px * 0.35)
    bw, bh = tw + 2 * pad_x, th + 2 * pad_y
    layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    if background:
        d.rounded_rectangle((0, 0, bw - 1, bh - 1), radius=bh // 2, fill=(0, 0, 0, 160))
    d.text((pad_x - l, pad_y - t), text, font=font, fill=(*hex_to_rgb(color), 255),
           stroke_width=0 if background else max(1, px // 18), stroke_fill=(0, 0, 0, 200))
    return _rgba_to_layer(layer)


def draw_text(img: np.ndarray, ov: TextOverlay, opacity: float) -> None:
    H, W = img.shape[:2]
    px = max(8, int(ov.size * min(W, H) / 1080))
    src, mask = _text_pill(ov.text, px, ov.color, ov.background)
    bh, bw = src.shape[:2]
    blend(img, src, mask, int(ov.x * W - bw / 2), int(ov.y * H - bh / 2), opacity)


# ================================================================ render context
class RenderContext:
    """Per-project data that is expensive to compute per frame: smoothed cursor + camera pan,
    cursor idle state, clicks, keyboard shortcuts, and the dynamic bubble position."""

    DT = 1 / 60

    def __init__(self, project: Project):
        self.project = project
        self.track = load_cursor_track(project)
        self.clicks = load_clicks(project)
        self.shortcuts, self.typing = load_keys(project)
        self._smooth_key = None
        self._bubble_key = None
        self._bubble_switches: list[tuple[float, int]] = []
        n = int(max(project.duration, 0.1) / self.DT) + 2
        self.grid = np.arange(n) * self.DT
        if self.track:
            ts = np.array([p[0] for p in self.track])
            self.raw_x = np.interp(self.grid, ts, [p[1] for p in self.track])
            self.raw_y = np.interp(self.grid, ts, [p[2] for p in self.track])
            moving = np.hypot(np.diff(self.raw_x, prepend=self.raw_x[0]), np.diff(self.raw_y, prepend=self.raw_y[0])) > 1e-4
            last = np.where(moving, self.grid, -1e9)
            self.last_move = np.maximum.accumulate(last)
            self.last_move[self.grid < (ts[0] + 0.5)] = self.grid[self.grid < (ts[0] + 0.5)]
        self.pan_x = self.pan_y = self.cur_x = self.cur_y = None

    @property
    def has_cursor(self) -> bool:
        return bool(self.track)

    @staticmethod
    def _zero_phase(x: np.ndarray, tau: float, dt: float) -> np.ndarray:
        """Forward + backward exponential smoothing: smooth like a spring, with no lag."""
        if tau <= 1e-4 or len(x) < 2:
            return x
        a = 1 - math.exp(-dt / tau)
        y = np.empty_like(x)
        acc = x[0]
        for i in range(len(x)):
            acc += a * (x[i] - acc)
            y[i] = acc
        acc = y[-1]
        for i in range(len(y) - 1, -1, -1):
            acc += a * (y[i] - acc)
            y[i] = acc
        return y

    def _ensure_smooth(self):
        key = round(self.project.cursor.smoothing, 3)
        if key == self._smooth_key or not self.track:
            return
        self._smooth_key = key
        tau = 0.01 + key * 0.12
        self.cur_x = self._zero_phase(self.raw_x, tau, self.DT)
        self.cur_y = self._zero_phase(self.raw_y, tau, self.DT)
        if self.pan_x is None:
            self.pan_x = self._zero_phase(self.raw_x, 0.45, self.DT)
            self.pan_y = self._zero_phase(self.raw_y, 0.45, self.DT)

    def cursor(self, t: float) -> Optional[tuple[float, float]]:
        if not self.track:
            return None
        self._ensure_smooth()
        return float(np.interp(t, self.grid, self.cur_x)), float(np.interp(t, self.grid, self.cur_y))

    def pan(self, t: float) -> Optional[tuple[float, float]]:
        """Heavily smoothed cursor, used for zoom panning and 3D tilt."""
        if not self.track:
            return None
        self._ensure_smooth()
        return float(np.interp(t, self.grid, self.pan_x)), float(np.interp(t, self.grid, self.pan_y))

    def cursor_opacity(self, t: float) -> float:
        if not self.track or not self.project.cursor.hide_idle:
            return 1.0
        i = min(len(self.grid) - 1, max(0, int(t / self.DT)))
        idle = t - self.last_move[i]
        return 1.0 - ease_in_out((idle - IDLE_HIDE) / 0.35)

    # ---------------------------------------------------- dynamic camera bubble
    def bubble_flip(self, t: float, out_w: int, out_h: int, screen_wh: tuple[int, int]) -> float:
        """0 = configured corner, 1 = mirrored corner (bubble dodges the cursor)."""
        p = self.project
        if not (p.dynamic.avoid_cursor and self.track):
            return 0.0
        c = p.camera
        key = (c.position, c.size, c.shape, p.background.padding, out_w, out_h, screen_wh,
               tuple((z.start, z.end, z.scale, z.cx, z.cy, z.follow_cursor) for z in p.zooms),
               p.dynamic.shrink_on_zoom)
        if key != self._bubble_key:
            self._bubble_key = key
            self._bubble_switches = self._compute_bubble(out_w, out_h, screen_wh)
        state, since, prev = 0, -1e9, 0
        for ts, s in self._bubble_switches:
            if ts > t:
                break
            prev, state, since = state, s, ts
        k = ease_in_out((t - since) / 0.45)
        return prev + (state - prev) * k

    def _compute_bubble(self, out_w, out_h, screen_wh) -> list[tuple[float, int]]:
        p = self.project
        sw, sh = screen_wh
        x, y, w, h = screen_rect(p, "overlay", sw, sh, out_w, out_h)
        switches: list[tuple[float, int]] = []
        state = 0
        last_switch = -10.0
        for t in np.arange(0, p.duration, 0.1):
            if p.camera_mode_at(t) != "overlay":
                continue
            pos = self.cursor(t)
            scale, cx, cy, _ = zoom_state(p, t, self)
            _, (zx, zy, zw, zh) = zoom_crop_rect(scale, cx, cy)
            ox = x + (pos[0] - zx) / zw * w
            oy = y + (pos[1] - zy) / zh * h
            bx, by, bw, bh = bubble_rect(p, out_w, out_h, state, 1.0)
            m = max(bw, bh) * 0.35
            if bx - m <= ox <= bx + bw + m and by - m <= oy <= by + bh + m and t - last_switch > 0.8:
                state = 1 - state
                last_switch = t
                switches.append((float(t), state))
        return switches


# ================================================================ background
@lru_cache(maxsize=8)
def _background(kind: str, c1: str, c2: str, image_path: str, w: int, h: int) -> np.ndarray:
    if kind == "image" and image_path and os.path.exists(image_path):
        img = cv2.imdecode(np.fromfile(image_path, np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            return cover_crop(img, w, h)
    a = np.array(hex_to_bgr(c1), np.float32)
    if kind == "solid":
        return np.full((h, w, 3), a, np.uint8)
    b = np.array(hex_to_bgr(c2), np.float32)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    t = ((xx / max(w - 1, 1)) + (yy / max(h - 1, 1))) / 2.0
    return (a * (1 - t[..., None]) + b * t[..., None]).astype(np.uint8)


def render_background(project: Project, w: int, h: int) -> np.ndarray:
    bg = project.background
    return _background(bg.kind, bg.color1, bg.color2, bg.image_path, w, h).copy()


# ================================================================ zoom + pan
def zoom_state(project: Project, t: float, ctx=None) -> tuple[float, float, float, float]:
    """Return (scale, cx, cy, k) at time t; k = 0..1 how far into the zoom we are (eased)."""
    seg: Optional[ZoomSegment] = None
    for z in project.zooms:
        if z.start - 1e-6 <= t <= z.end + 1e-6:
            seg = z
            break
    if seg is None:
        return 1.0, 0.5, 0.5, 0.0
    ramp = min(ZOOM_RAMP, (seg.end - seg.start) / 2)
    k = 1.0 if ramp <= 0 else min(ease_in_out((t - seg.start) / ramp), ease_in_out((seg.end - t) / ramp))
    cx, cy = seg.cx, seg.cy
    if seg.follow_cursor and isinstance(ctx, RenderContext) and ctx.has_cursor:
        pos = ctx.pan(t)
        if pos:
            cx, cy = pos
    elif seg.follow_cursor and isinstance(ctx, list) and ctx:   # raw cursor track (legacy callers)
        from .project import cursor_at
        pos = cursor_at(ctx, t)
        if pos:
            cx, cy = pos
    # glide the focus point in from the centre while zooming in, for a smooth "camera move"
    cx = 0.5 + (cx - 0.5) * k
    cy = 0.5 + (cy - 0.5) * k
    return 1.0 + (seg.scale - 1.0) * k, cx, cy, k


def zoom_crop_rect(scale: float, cx: float, cy: float):
    if scale <= 1.001:
        return None, (0.0, 0.0, 1.0, 1.0)
    cw = ch = 1.0 / scale
    x = min(max(cx - cw / 2, 0.0), 1.0 - cw)
    y = min(max(cy - ch / 2, 0.0), 1.0 - ch)
    return None, (x, y, cw, ch)


def zoom_crop(frame: np.ndarray, scale: float, cx: float, cy: float):
    """Crop the frame for the zoom. Returns crop and the crop rect (normalised x, y, w, h)."""
    _, (x, y, cw, ch) = zoom_crop_rect(scale, cx, cy)
    if cw >= 1.0:
        return frame, (0.0, 0.0, 1.0, 1.0)
    h, w = frame.shape[:2]
    # sub-pixel accurate crop via affine warp, so slow pans don't jitter by whole pixels
    out_w, out_h = max(2, int(round(cw * w))), max(2, int(round(ch * h)))
    M = np.float32([[1, 0, -x * w], [0, 1, -y * h]])
    crop = cv2.warpAffine(frame, M, (out_w, out_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return crop, (x, y, cw, ch)


# ================================================================ annotations
def annotation_opacity(a: Annotation, t: float) -> float:
    if not (a.start <= t <= a.end):
        return 0.0
    fade = min(TEXT_FADE, (a.end - a.start) / 2) or 1e-3
    return max(0.0, min(1.0, (t - a.start) / fade, (a.end - t) / fade))


def _box(a: Annotation, W: int, H: int) -> tuple[int, int, int, int]:
    x0, x1 = sorted((a.x0, a.x1))
    y0, y1 = sorted((a.y0, a.y1))
    return int(x0 * W), int(y0 * H), max(int(x0 * W) + 2, int(x1 * W)), max(int(y0 * H) + 2, int(y1 * H))


def draw_annotation(img: np.ndarray, a: Annotation) -> None:
    H, W = img.shape[:2]
    k = H / 1080
    th = max(1, int(a.thickness * k))
    col = hex_to_bgr(a.color)
    if a.kind in ("rect", "ellipse", "highlight", "blur", "pixelate", "spotlight"):
        x0, y0, x1, y1 = _box(a, W, H)
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
        if x1 <= x0 or y1 <= y0:
            return
        if a.kind == "rect":
            r = int(12 * k)
            _rounded_rect_outline(img, x0, y0, x1, y1, r, col, th)
        elif a.kind == "ellipse":
            cv2.ellipse(img, ((x0 + x1) // 2, (y0 + y1) // 2), ((x1 - x0) // 2, (y1 - y0) // 2), 0, 0, 360,
                        col, th, cv2.LINE_AA)
        elif a.kind == "highlight":
            roi = img[y0:y1, x0:x1]
            tint = np.full_like(roi, col)
            cv2.addWeighted(tint, 0.35, roi, 0.65, 0, dst=roi)
        elif a.kind == "blur":
            roi = img[y0:y1, x0:x1]
            img[y0:y1, x0:x1] = fast_blur(roi, int(10 + 90 * a.strength))
        elif a.kind == "pixelate":
            roi = img[y0:y1, x0:x1]
            block = max(4, int((6 + 40 * a.strength) * k))
            small = cv2.resize(roi, (max(1, (x1 - x0) // block), max(1, (y1 - y0) // block)), interpolation=cv2.INTER_AREA)
            img[y0:y1, x0:x1] = cv2.resize(small, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST)
        elif a.kind == "spotlight":
            m = np.zeros((H, W), np.float32)
            cv2.ellipse(m, ((x0 + x1) // 2, (y0 + y1) // 2), ((x1 - x0) // 2, (y1 - y0) // 2), 0, 0, 360, 1.0, -1,
                        cv2.LINE_AA)
            feather = max(3, int(30 * k)) | 1
            m = cv2.GaussianBlur(m, (feather * 2 + 1, feather * 2 + 1), 0)
            dark = 1.0 - a.strength * 0.85 * (1.0 - m)
            img[:] = (img.astype(np.float32) * dark[..., None]).astype(np.uint8)
    elif a.kind == "arrow":
        tip = np.array([a.x0 * W, a.y0 * H])
        tail = np.array([a.x1 * W, a.y1 * H])
        _draw_arrow(img, tail, tip, col, th)
    elif a.kind == "callout":
        _draw_callout(img, a, W, H, k, col)


def _rounded_rect_outline(img, x0, y0, x1, y1, r, col, th):
    r = max(0, min(r, (x1 - x0) // 2, (y1 - y0) // 2))
    cv2.line(img, (x0 + r, y0), (x1 - r, y0), col, th, cv2.LINE_AA)
    cv2.line(img, (x0 + r, y1), (x1 - r, y1), col, th, cv2.LINE_AA)
    cv2.line(img, (x0, y0 + r), (x0, y1 - r), col, th, cv2.LINE_AA)
    cv2.line(img, (x1, y0 + r), (x1, y1 - r), col, th, cv2.LINE_AA)
    for cx, cy, ang in ((x0 + r, y0 + r, 180), (x1 - r, y0 + r, 270), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90)):
        cv2.ellipse(img, (cx, cy), (r, r), ang, 0, 90, col, th, cv2.LINE_AA)


def _draw_arrow(img, tail, tip, col, th):
    d = tip - tail
    length = float(np.hypot(*d))
    if length < 4:
        return
    u = d / length
    n = np.array([-u[1], u[0]])
    head = min(length * 0.45, th * 4.5)
    base = tip - u * head
    tri = np.array([tip, base + n * head * 0.6, base - n * head * 0.6], np.int32)
    shadow_off = np.array([th * 0.4, th * 0.6])
    # soft shadow for contrast on any background
    sh = img.copy()
    cv2.line(sh, tuple((tail + shadow_off).astype(int)), tuple((base + shadow_off).astype(int)), (0, 0, 0), th, cv2.LINE_AA)
    cv2.fillPoly(sh, [(tri + shadow_off).astype(np.int32)], (0, 0, 0), cv2.LINE_AA)
    cv2.addWeighted(sh, 0.35, img, 0.65, 0, dst=img)
    cv2.line(img, tuple(tail.astype(int)), tuple(base.astype(int)), col, th, cv2.LINE_AA)
    cv2.fillPoly(img, [tri], col, cv2.LINE_AA)


def _draw_callout(img, a: Annotation, W, H, k, col):
    px = max(10, int(30 * k))
    font = _font(px)
    text = a.text or " "
    l, t, r, b = font.getbbox(text)
    pad_x, pad_y = int(px * 0.7), int(px * 0.45)
    bw, bh = (r - l) + 2 * pad_x, (b - t) + 2 * pad_y
    cx, cy = a.x1 * W, a.y1 * H
    bx, by = int(cx - bw / 2), int(cy - bh / 2)
    tip = np.array([a.x0 * W, a.y0 * H])
    # pointer: triangle from the bubble centre towards the tip
    d = tip - np.array([cx, cy])
    dist = float(np.hypot(*d))
    if dist > 1:
        u = d / dist
        n = np.array([-u[1], u[0]])
        w2 = min(bw, bh) * 0.28
        tri = np.array([tip, np.array([cx, cy]) + n * w2, np.array([cx, cy]) - n * w2], np.int32)
        cv2.fillPoly(img, [tri], col, cv2.LINE_AA)
        cv2.circle(img, tuple(tip.astype(int)), max(3, int(6 * k)), col, -1, cv2.LINE_AA)
    layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    dr = ImageDraw.Draw(layer)
    dr.rounded_rectangle((0, 0, bw - 1, bh - 1), radius=int(bh * 0.3), fill=(*hex_to_rgb(a.color), 255))
    # pick black or white text for contrast with the bubble colour
    rr, gg, bb_ = hex_to_rgb(a.color)
    txt = (20, 20, 20, 255) if (0.299 * rr + 0.587 * gg + 0.114 * bb_) > 160 else (255, 255, 255, 255)
    dr.text((pad_x - l, pad_y - t), text, font=font, fill=txt)
    src, mask = _rgba_to_layer(layer)
    blend(img, src, mask, bx, by)


def apply_annotations(frame: np.ndarray, annotations: list[Annotation], t: float) -> np.ndarray:
    active = [(a, annotation_opacity(a, t)) for a in annotations]
    active = [(a, o) for a, o in active if o > 0]
    if not active:
        return frame
    out = frame.copy()
    for a, op in active:
        if op >= 0.999:
            draw_annotation(out, a)
        else:
            before = out.copy()
            draw_annotation(out, a)
            cv2.addWeighted(out, op, before, 1 - op, 0, dst=out)
    return out


# ================================================================ cursor effects
def _cursor_shape(size: float) -> np.ndarray:
    s = size / 22.0
    return np.array([(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)], np.float32) * s


def draw_cursor_fx(img: np.ndarray, x: float, y: float, size: float, project: Project, opacity: float,
                   ripples: list[tuple[float, float, float]]) -> None:
    """Draw ripples, highlight and the cursor itself onto img (in place)."""
    cs = project.cursor
    H, W = img.shape[:2]
    reach = int(size * 4)
    x0, y0 = max(0, int(x) - reach), max(0, int(y) - reach)
    x1, y1 = min(W, int(x) + reach), min(H, int(y) + reach)
    # click ripples (each: px, py, age 0..1)
    for rx, ry, age in ripples:
        r = int(size * (0.6 + 1.8 * age))
        alpha = (1 - age) * 0.8
        ov = img.copy()
        cv2.circle(ov, (int(rx), int(ry)), r, hex_to_bgr(cs.highlight_color), max(2, int(size * 0.18)), cv2.LINE_AA)
        cv2.addWeighted(ov, alpha, img, 1 - alpha, 0, dst=img)
    if cs.style == "hidden" or opacity <= 0.01 or x1 <= x0 or y1 <= y0:
        return
    roi = img[y0:y1, x0:x1]
    layer = roi.copy()
    lx, ly = x - x0, y - y0
    hc = hex_to_bgr(cs.highlight_color)
    if cs.highlight == "halo":
        ov = layer.copy()
        cv2.circle(ov, (int(lx), int(ly)), int(size * 1.5), hc, -1, cv2.LINE_AA)
        cv2.addWeighted(ov, 0.32, layer, 0.68, 0, dst=layer)
    elif cs.highlight == "ring":
        cv2.circle(layer, (int(lx), int(ly)), int(size * 1.4), hc, max(2, int(size * 0.16)), cv2.LINE_AA)
    if cs.style == "dot":
        cv2.circle(layer, (int(lx), int(ly)), max(3, int(size * 0.45)), (255, 255, 255), -1, cv2.LINE_AA)
        cv2.circle(layer, (int(lx), int(ly)), max(3, int(size * 0.45)), (30, 30, 30), max(1, int(size * 0.08)), cv2.LINE_AA)
    else:
        pts = (_cursor_shape(size) + (lx, ly)).astype(np.int32)
        cv2.fillPoly(layer, [pts], (255, 255, 255), lineType=cv2.LINE_AA)
        cv2.polylines(layer, [pts], True, (0, 0, 0), max(1, int(size / 22 * 1.3)), lineType=cv2.LINE_AA)
    cv2.addWeighted(layer, opacity, roi, 1 - opacity, 0, dst=roi)


# ================================================================ 3D tilt
def tilt_quad(x: int, y: int, w: int, h: int, rx_deg: float, ry_deg: float) -> np.ndarray:
    """Project the rect (x, y, w, h) rotated by rx (around X) and ry (around Y), fitted in the rect."""
    rx, ry = math.radians(rx_deg), math.radians(ry_deg)
    f = 1.8 * max(w, h)
    pts = []
    for X, Y in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)):
        Z = X * math.sin(ry) + Y * math.sin(rx)
        Xp, Yp = X * math.cos(ry), Y * math.cos(rx)
        pts.append((f * Xp / (f + Z), f * Yp / (f + Z)))
    pts = np.array(pts, np.float32)
    span = pts.max(axis=0) - pts.min(axis=0)
    s = min(w * 0.97 / span[0], h * 0.97 / span[1], 1.0)
    pts = (pts - (pts.max(axis=0) + pts.min(axis=0)) / 2) * s
    return pts + np.array([x + w / 2, y + h / 2], np.float32)


def tilt_angles(project: Project, ctx: RenderContext, t: float, zoom_k: float) -> tuple[float, float]:
    m = project.motion
    max_deg = MAX_TILT_DEG * m.intensity
    if m.follow_cursor and ctx.has_cursor:
        px, py = ctx.pan(t)
        rx, ry = -(py - 0.5) * 2 * max_deg, -(px - 0.5) * 2 * max_deg
    else:
        rx, ry = m.tilt_y * max_deg, m.tilt_x * max_deg
    damp = 1.0 - 0.75 * zoom_k   # flatten while zoomed in, so text stays readable
    return rx * damp, ry * damp


def blend_tilted(out: np.ndarray, layer: np.ndarray, mask: np.ndarray, x: int, y: int, quad: np.ndarray,
                 shadow: bool) -> None:
    h, w = layer.shape[:2]
    H, W = out.shape[:2]
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    M = cv2.getPerspectiveTransform(src, quad)
    warped = cv2.warpPerspective(layer, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    wmask = cv2.warpPerspective(mask[..., 0] if mask.ndim == 3 else mask, M, (W, H), flags=cv2.INTER_LINEAR)
    if shadow:
        sm = cv2.resize(wmask, (W // 4, H // 4), interpolation=cv2.INTER_AREA)
        k = max(3, int(min(W, H) * 0.03 / 4)) * 2 + 1
        sm = cv2.GaussianBlur(sm, (k, k), 0)
        sm = cv2.resize(sm, (W, H), interpolation=cv2.INTER_LINEAR)
        shift = int(min(W, H) * 0.012)
        sm = np.roll(sm, shift, axis=0) * 0.5
        out[:] = (out.astype(np.float32) * (1 - sm[..., None])).astype(np.uint8)
    a = wmask[..., None]
    out[:] = (warped.astype(np.float32) * a + out.astype(np.float32) * (1 - a)).astype(np.uint8)


# ================================================================ camera
def apply_camera_background(cam: np.ndarray, mask: Optional[np.ndarray], project: Project) -> np.ndarray:
    c = project.camera
    if c.bg_effect == "none" or mask is None:
        return cam
    h, w = cam.shape[:2]
    m = cv2.resize(mask[..., 0] if mask.ndim == 3 else mask, (w, h), interpolation=cv2.INTER_LINEAR)
    m = cv2.GaussianBlur(m.astype(np.float32) / 255.0, (7, 7), 0)[..., None]
    if c.bg_effect == "blur":
        bg = fast_blur(cam, max(8, c.bg_blur * 2))
    elif c.bg_effect == "image" and c.bg_image and os.path.exists(c.bg_image):
        bg = _camera_bg_image(c.bg_image, w, h)
    else:
        bg = np.full_like(cam, hex_to_bgr(c.bg_color))
    return (cam.astype(np.float32) * m + bg.astype(np.float32) * (1 - m)).astype(np.uint8)


@lru_cache(maxsize=4)
def _camera_bg_image(path: str, w: int, h: int) -> np.ndarray:
    img = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    return cover_crop(img, w, h) if img is not None else np.zeros((h, w, 3), np.uint8)


def camera_tile(cam: np.ndarray, w: int, h: int, shape: str, mirror: bool, border: bool) -> tuple[np.ndarray, np.ndarray]:
    tile = cover_crop(cam, w, h)
    if mirror:
        tile = cv2.flip(tile, 1)
    if shape == "circle":
        r = min(w, h) // 2
    elif shape == "rounded":
        r = int(min(w, h) * 0.12)
    else:
        r = 0
    mask = rounded_mask(w, h, r)
    if border:
        thick = max(2, min(w, h) // 45)
        inner = np.zeros_like(mask)
        inner[thick:h - thick, thick:w - thick] = rounded_mask(w - 2 * thick, h - 2 * thick, max(0, r - thick))
        ring = np.clip(mask - inner, 0, 1)
        tile = (tile.astype(np.float32) * (1 - ring) + 255.0 * ring).astype(np.uint8)
    return tile, mask


def bubble_rect(project: Project, out_w: int, out_h: int, flip: float, size_mult: float) -> tuple[int, int, int, int]:
    cl = project.camera
    pad = int(min(out_w, out_h) * project.background.padding)
    d = max(16, int(min(out_w, out_h) * cl.size * size_mult))
    cw, ch = (d, d) if cl.shape in ("circle", "square") else (int(d * 1.33), d)
    margin = max(pad // 2, int(min(out_w, out_h) * 0.03))
    right = "right" in cl.position
    bottom = "bottom" in cl.position
    x_base = out_w - margin - cw if right else margin
    x_flip = margin if right else out_w - margin - cw
    x = int(x_base + (x_flip - x_base) * flip)
    y = out_h - margin - ch if bottom else margin
    return x, y, cw, ch


# ================================================================ layout
def screen_rect(project: Project, mode: str, sw: int, sh: int, out_w: int, out_h: int) -> tuple[int, int, int, int]:
    """Where the screen recording sits in the output frame (x, y, w, h)."""
    pad = int(min(out_w, out_h) * project.background.padding)
    box_x, box_y, box_w, box_h = pad, pad, out_w - 2 * pad, out_h - 2 * pad
    if mode == "side":
        if out_h > out_w:   # portrait (e.g. 9:16): screen on top, camera below
            gap = max(pad // 2, int(out_h * 0.015))
            box_h = box_h - int(box_h * 0.40) - gap
            x, _, w, h = fit_rect(sw, sh, box_x, box_y, box_w, box_h)
            return x, box_y + (box_h - h), w, h
        gap = max(pad // 2, int(out_w * 0.015))
        box_w = box_w - int(box_w * 0.30) - gap
    return fit_rect(sw, sh, box_x, box_y, box_w, box_h)


def _mode_transition(project: Project, t: float) -> tuple[str, Optional[str], float]:
    """(current mode, previous mode or None, progress 0..1 of the cross-fade)."""
    cur = project.camera_mode_at(t)
    dur = project.dynamic.transition
    if dur <= 0:
        return cur, None, 1.0
    d = project.dynamic
    bounds = [c.start for c in project.layout_changes]
    if d.intro_camera > 0:
        bounds.append(project.trim_start + d.intro_camera)
    if d.outro_camera > 0:
        bounds.append(project.end_time - d.outro_camera)
    best = None
    for b in bounds:
        if b <= t < b + dur and project.camera_mode_at(b - 1e-3) != project.camera_mode_at(b + 1e-3):
            if best is None or b > best:
                best = b
    if best is None:
        return cur, None, 1.0
    prev = project.camera_mode_at(best - 1e-3)
    return cur, prev, ease_in_out((t - best) / dur)


# ================================================================ overlays
@lru_cache(maxsize=32)
def _key_badge(combo: str, px: int) -> tuple[np.ndarray, np.ndarray]:
    font = _font(px)
    keys = [k for k in combo.split("+") if k]
    pad = int(px * 0.45)
    gap = int(px * 0.35)
    plus_w = int(font.getlength("+"))
    sizes = []
    for k in keys:
        l, t, r, b = font.getbbox(k)
        sizes.append((max(r - l, int(px * 0.7)), b - t, l, t))
    key_h = int(px * 1.55)
    width = sum(s[0] + 2 * pad for s in sizes) + (len(keys) - 1) * (plus_w + 2 * gap) + 2 * pad
    height = key_h + 2 * pad
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, width - 1, height - 1), radius=int(height * 0.3), fill=(18, 18, 22, 215))
    x = pad
    for i, (k, (kw, kh, l, t)) in enumerate(zip(keys, sizes)):
        bw = kw + 2 * pad
        d.rounded_rectangle((x, pad, x + bw, pad + key_h), radius=int(px * 0.3), fill=(250, 250, 252, 255),
                            outline=(170, 170, 180, 255), width=max(1, px // 14))
        d.text((x + (bw - kw) / 2 - l, pad + (key_h - kh) / 2 - t - px * 0.05), k, font=font, fill=(25, 25, 30, 255))
        x += bw
        if i < len(keys) - 1:
            d.text((x + gap, pad + (key_h - px) / 2 - px * 0.1), "+", font=font, fill=(235, 235, 240, 255))
            x += plus_w + 2 * gap
    return _rgba_to_layer(img)


def draw_keystrokes(out: np.ndarray, project: Project, ctx: RenderContext, t: float) -> None:
    ks = project.keystrokes
    if not ks.show or not ctx.shortcuts:
        return
    current = None
    for ts, combo in ctx.shortcuts:
        if ts > t:
            break
        if t - ts < KEY_SHOW:
            current = (ts, combo)
    if current is None:
        return
    ts, combo = current
    age = t - ts
    op = min(1.0, age / 0.1, (KEY_SHOW - age) / 0.3)
    H, W = out.shape[:2]
    px = max(10, int(ks.size * min(W, H) / 1080))
    src, mask = _key_badge(combo, px)
    bh, bw = src.shape[:2]
    pop = 1.0 + 0.08 * (1 - ease_in_out(age / 0.15))
    if pop > 1.001:
        src = cv2.resize(src, (int(bw * pop), int(bh * pop)))
        mask = cv2.resize(mask, (int(bw * pop), int(bh * pop)))[..., None]
        bh, bw = src.shape[:2]
    y = int(H * 0.06) if ks.position == "top" else int(H * 0.94) - bh
    if ks.position != "top" and project.captions and project.caption_style.show:
        y = int(H * 0.04)   # keep clear of subtitles
    blend(out, src, mask, (W - bw) // 2, y, max(0.0, op))


def _wrap(words: list[str], font, max_w: float) -> list[list[int]]:
    lines, cur, cur_w = [], [], 0.0
    space = font.getlength(" ")
    for i, w in enumerate(words):
        ww = font.getlength(w)
        if cur and cur_w + space + ww > max_w:
            lines.append(cur)
            cur, cur_w = [], 0.0
        cur_w += (space if cur else 0) + ww
        cur.append(i)
    if cur:
        lines.append(cur)
    return lines


@lru_cache(maxsize=64)
def _caption_layer(words: tuple[str, ...], active: int, px: int, max_w: int, style: str,
                   hl: str) -> tuple[np.ndarray, np.ndarray]:
    font = _font(px)
    lines = _wrap(list(words), font, max_w)
    space = font.getlength(" ")
    line_h = int(px * 1.3)
    widths = [sum(font.getlength(words[i]) for i in ln) + space * (len(ln) - 1) for ln in lines]
    pad_x, pad_y = int(px * 0.6), int(px * 0.35)
    W = int(max(widths)) + 2 * pad_x
    H = line_h * len(lines) + 2 * pad_y
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if style == "pill":
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=int(px * 0.45), fill=(0, 0, 0, 170))
    asc = font.getbbox("Hg")[1]
    for li, ln in enumerate(lines):
        x = (W - widths[li]) / 2
        y = pad_y + li * line_h + (line_h - px) / 2 - asc * 0.5
        for i in ln:
            col = (*hex_to_rgb(hl), 255) if i == active else (255, 255, 255, 255)
            d.text((x, y), words[i], font=font, fill=col,
                   stroke_width=0 if style == "pill" else max(2, px // 12), stroke_fill=(0, 0, 0, 255))
            x += font.getlength(words[i]) + space
    return _rgba_to_layer(img)


def active_caption(project: Project, t: float) -> Optional[Caption]:
    for c in project.captions:
        if c.start <= t <= c.end + 0.15:
            return c
    return None


def draw_caption(out: np.ndarray, project: Project, t: float) -> None:
    cs = project.caption_style
    if not cs.show:
        return
    cap = active_caption(project, t)
    if cap is None or not cap.text.strip():
        return
    H, W = out.shape[:2]
    px = max(10, int(cs.size * min(W, H) / 1080))
    if cap.words:
        words = tuple(w.text for w in cap.words)
        active = -1
        if cs.highlight_words:
            for i, w in enumerate(cap.words):
                if w.start <= t:
                    active = i
    else:
        words = tuple(cap.text.split())
        active = -1
    src, mask = _caption_layer(words, active, px, int(W * 0.86), cs.style, cs.highlight_color)
    bh, bw = src.shape[:2]
    y = int(cs.y * H - bh / 2)
    y = min(max(0, y), H - bh)
    blend(out, src, mask, (W - bw) // 2, y)


def _draw_texts(out: np.ndarray, project: Project, t: float) -> None:
    for ov in project.texts:
        if ov.start <= t <= ov.end and ov.text.strip():
            fade = min(TEXT_FADE, (ov.end - ov.start) / 2) or 1e-3
            opacity = min(1.0, (t - ov.start) / fade, (ov.end - t) / fade)
            draw_text(out, ov, max(0.0, opacity))


# ================================================================ main entry
def compose_frame(project: Project, screen: np.ndarray, cam: Optional[np.ndarray], t: float,
                  out_w: int, out_h: int, ctx: Optional[RenderContext] = None,
                  cam_mask: Optional[np.ndarray] = None, plain: bool = False) -> np.ndarray:
    """Render the output frame at source time t.

    plain=True renders the screen without zoom or 3D tilt (used by the editor while you
    position zooms and annotations, so clicks map 1:1 onto the recording).
    """
    if ctx is None or not isinstance(ctx, RenderContext):
        ctx = RenderContext(project)
    if cam is not None:
        cam = apply_camera_background(cam, cam_mask, project)
    cur, prev, k = _mode_transition(project, t) if cam is not None else ("screen_only", None, 1.0)
    out = _render_mode(project, ctx, cur, screen, cam, t, out_w, out_h, plain)
    if prev is not None and k < 1.0:
        old = _render_mode(project, ctx, prev, screen, cam, t, out_w, out_h, plain)
        cv2.addWeighted(out, k, old, 1 - k, 0, dst=out)
    _draw_texts(out, project, t)
    draw_keystrokes(out, project, ctx, t)
    draw_caption(out, project, t)
    return out


def _render_mode(project: Project, ctx: RenderContext, mode: str, screen: np.ndarray, cam, t: float,
                 out_w: int, out_h: int, plain: bool) -> np.ndarray:
    out = render_background(project, out_w, out_h)
    bg = project.background
    radius = int(bg.corner_radius * min(out_w, out_h) / 1080)
    pad = int(min(out_w, out_h) * bg.padding)

    if mode == "camera_only":
        x, y, w, h = pad, pad, out_w - 2 * pad, out_h - 2 * pad
        tile, mask = camera_tile(cam, w, h, "rounded" if radius else "square", project.camera.mirror, False)
        if bg.shadow and pad:
            draw_shadow(out, x, y, w, h, radius)
        blend(out, tile, rounded_mask(w, h, radius) if pad else mask, x, y)
        return out

    # --- screen: annotations -> zoom/pan -> cursor -> (3D) -> composite
    sh, sw = screen.shape[:2]
    shown = apply_annotations(screen, project.annotations, t)
    scale, cx, cy, zk = (1.0, 0.5, 0.5, 0.0) if plain else zoom_state(project, t, ctx)
    crop, (zx, zy, zw, zh) = zoom_crop(shown, scale, cx, cy)
    x, y, w, h = screen_rect(project, mode, sw, sh, out_w, out_h)
    scaled = cv2.resize(crop, (w, h), interpolation=cv2.INTER_AREA if crop.shape[1] > w else cv2.INTER_LINEAR)
    if scaled is crop:
        scaled = scaled.copy()

    if ctx.has_cursor:
        size = max(8.0, h * 0.028 * min(scale, 1.6) * project.cursor.size)
        ripples = []
        if project.cursor.click_effect == "ripple":
            for ct, cx_, cy_ in ctx.clicks:
                age = (t - ct) / CLICK_RIPPLE
                if 0 <= age <= 1:
                    ripples.append(((cx_ - zx) / zw * w, (cy_ - zy) / zh * h, age))
        pos = ctx.cursor(t)
        if pos:
            px = (pos[0] - zx) / zw * w
            py = (pos[1] - zy) / zh * h
            if -size < px < w + size and -size < py < h + size:
                draw_cursor_fx(scaled, px, py, size, project, ctx.cursor_opacity(t), ripples)

    mask = rounded_mask(w, h, radius if pad else 0)
    if project.motion.enabled and not plain:
        rx, ry = tilt_angles(project, ctx, t, zk)
        quad = tilt_quad(x, y, w, h, rx, ry)
        blend_tilted(out, scaled, mask, x, y, quad, bg.shadow)
    else:
        if pad and bg.shadow:
            draw_shadow(out, x, y, w, h, radius)
        blend(out, scaled, mask, x, y)

    # --- camera
    if cam is not None and mode == "side":
        if out_h > out_w:
            gap = max(pad // 2, int(out_h * 0.015))
            camy = y + h + gap
            ch = max(2, out_h - pad - camy)
            cw = min(out_w - 2 * pad, int(ch * 1.0))
            camx = (out_w - cw) // 2
        else:
            cw = max(2, out_w - pad - (x + w) - max(pad // 2, int(out_w * 0.015)))
            ch = min(h, int(cw * 1.25))
            camx = out_w - pad - cw
            camy = y + (h - ch) // 2
        tile, _ = camera_tile(cam, cw, ch, "rounded", project.camera.mirror, False)
        if bg.shadow:
            draw_shadow(out, camx, camy, cw, ch, radius)
        blend(out, tile, rounded_mask(cw, ch, radius), camx, camy)
    elif cam is not None and mode == "overlay":
        cl = project.camera
        size_mult = 1.0 - (0.35 * zk if project.dynamic.shrink_on_zoom else 0.0)
        flip = ctx.bubble_flip(t, out_w, out_h, (sw, sh))
        camx, camy, cw_, ch_ = bubble_rect(project, out_w, out_h, flip, size_mult)
        tile, m = camera_tile(cam, cw_, ch_, cl.shape, cl.mirror, cl.border)
        if bg.shadow:
            draw_shadow(out, camx, camy, cw_, ch_, cw_ // 2 if cl.shape == "circle" else int(min(cw_, ch_) * 0.12))
        blend(out, tile, m, camx, camy)
    return out

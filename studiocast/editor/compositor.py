"""Renders one output frame from the raw recordings + the project's edit settings.

The same code drives the live editor preview (at a small size) and the final export
(at full size), so what you see in the editor is what you get in the MP4.
All frames are BGR uint8 numpy arrays (OpenCV convention).
"""
from __future__ import annotations

import os
import sys
from functools import lru_cache
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .project import Project, TextOverlay, ZoomSegment, cursor_at

ZOOM_RAMP = 0.45      # seconds to ease in/out of a zoom
TEXT_FADE = 0.25      # seconds to fade text in/out


# ---------------------------------------------------------------- helpers
def hex_to_bgr(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    return b, g, r


def ease_in_out(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def rounded_mask(w: int, h: int, radius: int) -> np.ndarray:
    """Float mask 0..1 with anti-aliased rounded corners."""
    return _rounded_mask(int(w), int(h), int(max(0, min(radius, w // 2, h // 2))))


@lru_cache(maxsize=32)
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
    a = mask[y0 - y:y1 - y, x0 - x:x1 - x] * opacity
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


# ---------------------------------------------------------------- background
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


# ---------------------------------------------------------------- zoom
def zoom_state(project: Project, t: float, cursor_track) -> tuple[float, float, float]:
    """Return (scale, cx, cy) at time t with smooth ease in/out."""
    seg: Optional[ZoomSegment] = None
    for z in project.zooms:
        if z.start - 1e-6 <= t <= z.end + 1e-6:
            seg = z
            break
    if seg is None:
        return 1.0, 0.5, 0.5
    ramp = min(ZOOM_RAMP, (seg.end - seg.start) / 2)
    if ramp <= 0:
        k = 1.0
    else:
        k = min(ease_in_out((t - seg.start) / ramp), ease_in_out((seg.end - t) / ramp))
    cx, cy = seg.cx, seg.cy
    if seg.follow_cursor and cursor_track:
        pos = cursor_at(cursor_track, t)
        if pos:
            cx, cy = pos
    scale = 1.0 + (seg.scale - 1.0) * k
    return scale, cx, cy


def zoom_crop(frame: np.ndarray, scale: float, cx: float, cy: float) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """Crop the frame for the zoom. Returns crop and the crop rect (normalised x, y, w, h)."""
    if scale <= 1.001:
        return frame, (0.0, 0.0, 1.0, 1.0)
    h, w = frame.shape[:2]
    cw, ch = 1.0 / scale, 1.0 / scale
    x = min(max(cx - cw / 2, 0.0), 1.0 - cw)
    y = min(max(cy - ch / 2, 0.0), 1.0 - ch)
    px, py = int(x * w), int(y * h)
    pw, ph = max(2, int(cw * w)), max(2, int(ch * h))
    return frame[py:py + ph, px:px + pw], (x, y, cw, ch)


# ---------------------------------------------------------------- cursor
def draw_cursor(img: np.ndarray, x: int, y: int, size: int, highlight: bool) -> None:
    if highlight:
        r = int(size * 1.4)
        overlay = img.copy()
        cv2.circle(overlay, (x, y), r, (0, 220, 255), -1, lineType=cv2.LINE_AA)
        cv2.addWeighted(overlay, 0.28, img, 0.72, 0, dst=img)
    s = size / 22.0
    pts = np.array([(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)], np.float32) * s
    pts = (pts + (x, y)).astype(np.int32)
    cv2.fillPoly(img, [pts], (255, 255, 255), lineType=cv2.LINE_AA)
    cv2.polylines(img, [pts], True, (0, 0, 0), max(1, int(s * 1.2)), lineType=cv2.LINE_AA)


# ---------------------------------------------------------------- text
@lru_cache(maxsize=16)
def _font(px: int) -> ImageFont.FreeTypeFont:
    candidates = []
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        candidates += [os.path.join(windir, "Fonts", f) for f in ("segoeuib.ttf", "segoeui.ttf", "arialbd.ttf", "arial.ttf")]
    candidates += ["/System/Library/Fonts/Helvetica.ttc",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                   "DejaVuSans-Bold.ttf", "arial.ttf"]
    for c in candidates:
        try:
            return ImageFont.truetype(c, px)
        except OSError:
            continue
    return ImageFont.load_default(size=px)


def draw_text(img: np.ndarray, ov: TextOverlay, opacity: float) -> None:
    H, W = img.shape[:2]
    px = max(8, int(ov.size * min(W, H) / 1080))
    font = _font(px)
    l, t, r, b = font.getbbox(ov.text)
    tw, th = r - l, b - t
    pad_x, pad_y = int(px * 0.6), int(px * 0.35)
    bw, bh = tw + 2 * pad_x, th + 2 * pad_y
    layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    if ov.background:
        d.rounded_rectangle((0, 0, bw - 1, bh - 1), radius=bh // 2, fill=(0, 0, 0, 160))
    bgr = hex_to_bgr(ov.color)
    d.text((pad_x - l, pad_y - t), ov.text, font=font, fill=(bgr[2], bgr[1], bgr[0], 255))
    arr = np.asarray(layer)
    src = arr[..., 2::-1].copy()                      # RGBA -> BGR
    mask = (arr[..., 3:4].astype(np.float32) / 255.0)
    x = int(ov.x * W - bw / 2)
    y = int(ov.y * H - bh / 2)
    blend(img, src, mask, x, y, opacity)


# ---------------------------------------------------------------- camera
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


# ---------------------------------------------------------------- main entry
def screen_rect(project: Project, mode: str, sw: int, sh: int, out_w: int, out_h: int) -> tuple[int, int, int, int]:
    """Where the screen recording sits in the output frame (x, y, w, h)."""
    pad = int(min(out_w, out_h) * project.background.padding)
    box_x, box_y, box_w, box_h = pad, pad, out_w - 2 * pad, out_h - 2 * pad
    if mode == "side":
        if out_h > out_w:   # portrait (e.g. 9:16): screen on top, camera below
            gap = max(pad // 2, int(out_h * 0.015))
            box_h = box_h - int(box_h * 0.40) - gap
            x, _, w, h = fit_rect(sw, sh, box_x, box_y, box_w, box_h)
            return x, box_y + (box_h - h), w, h   # push the screen down towards the camera
        gap = max(pad // 2, int(out_w * 0.015))
        box_w = box_w - int(box_w * 0.30) - gap
    return fit_rect(sw, sh, box_x, box_y, box_w, box_h)


def compose_frame(project: Project, screen: np.ndarray, cam: Optional[np.ndarray], t: float,
                  out_w: int, out_h: int, cursor_track=None) -> np.ndarray:
    out = render_background(project, out_w, out_h)
    bg = project.background
    mode = project.camera_mode_at(t) if cam is not None else "screen_only"
    radius = int(bg.corner_radius * min(out_w, out_h) / 1080)
    pad = int(min(out_w, out_h) * bg.padding)

    if mode == "camera_only":
        x, y, w, h = pad, pad, out_w - 2 * pad, out_h - 2 * pad
        tile, mask = camera_tile(cam, w, h, "rounded" if radius else "square", project.camera.mirror, False)
        if bg.shadow and pad:
            draw_shadow(out, x, y, w, h, radius)
        blend(out, tile, rounded_mask(w, h, radius) if pad else mask, x, y)
        _draw_texts(out, project, t)
        return out

    # --- screen, with zoom
    scale, cx, cy = zoom_state(project, t, cursor_track)
    crop, (zx, zy, zw, zh) = zoom_crop(screen, scale, cx, cy)
    sh, sw = screen.shape[:2]
    x, y, w, h = screen_rect(project, mode, sw, sh, out_w, out_h)
    scaled = cv2.resize(crop, (w, h), interpolation=cv2.INTER_AREA if crop.shape[1] > w else cv2.INTER_LINEAR)

    # --- cursor (screen grabbers don't capture it, so we draw our own)
    if cursor_track:
        pos = cursor_at(cursor_track, t)
        if pos:
            px = int((pos[0] - zx) / zw * w)
            py = int((pos[1] - zy) / zh * h)
            if 0 <= px < w and 0 <= py < h:
                scaled = scaled.copy()
                draw_cursor(scaled, px, py, max(10, int(h * 0.028 * min(scale, 1.6))), project.show_cursor_highlight)

    if pad and bg.shadow:
        draw_shadow(out, x, y, w, h, radius)
    blend(out, scaled, rounded_mask(w, h, radius if pad else 0), x, y)

    # --- camera
    if cam is not None and mode == "side":
        if out_h > out_w:
            gap = max(pad // 2, int(out_h * 0.015))
            camy = y + h + gap
            ch = max(2, out_h - pad - camy)
            cw = min(out_w - 2 * pad, int(ch * 1.0))
            camx = (out_w - cw) // 2
        else:
            cw = out_w - pad - (x + w) - max(pad // 2, int(out_w * 0.015))
            cw = max(cw, 2)
            ch = min(h, int(cw * 1.25))
            camx = out_w - pad - cw
            camy = y + (h - ch) // 2
        tile, _ = camera_tile(cam, cw, ch, "rounded", project.camera.mirror, False)
        if bg.shadow:
            draw_shadow(out, camx, camy, cw, ch, radius)
        blend(out, tile, rounded_mask(cw, ch, radius), camx, camy)
    elif cam is not None and mode == "overlay":
        cl = project.camera
        d = max(16, int(min(out_w, out_h) * cl.size))
        cw_, ch_ = (d, d) if cl.shape in ("circle", "square") else (int(d * 1.33), d)
        margin = max(pad // 2, int(min(out_w, out_h) * 0.03))
        right = "right" in cl.position
        bottom = "bottom" in cl.position
        camx = out_w - margin - cw_ if right else margin
        camy = out_h - margin - ch_ if bottom else margin
        tile, mask = camera_tile(cam, cw_, ch_, cl.shape, cl.mirror, cl.border)
        if bg.shadow:
            draw_shadow(out, camx, camy, cw_, ch_, cw_ // 2 if cl.shape == "circle" else int(min(cw_, ch_) * 0.12))
        blend(out, tile, mask, camx, camy)

    _draw_texts(out, project, t)
    return out


def _draw_texts(out: np.ndarray, project: Project, t: float) -> None:
    for ov in project.texts:
        if ov.start <= t <= ov.end and ov.text.strip():
            fade = min(TEXT_FADE, (ov.end - ov.start) / 2) or 1e-3
            opacity = min(1.0, (t - ov.start) / fade, (ov.end - t) / fade)
            draw_text(out, ov, max(0.0, opacity))

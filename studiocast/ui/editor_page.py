"""Editor: live preview, timeline, and the inspector sidebar."""
from __future__ import annotations

import copy
import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QMessageBox, QPushButton, QSizePolicy, QSplitter, QStackedWidget,
                               QVBoxLayout, QWidget)

from ..editor import ai
from ..editor.audio import preview_audio_path, render_audio
from ..editor.compositor import RenderContext, compose_frame, screen_rect, zoom_crop_rect, zoom_state
from ..editor.exporter import export_project
from ..editor.media import VideoReader
from ..editor.project import ANNOTATION_KINDS, Annotation, CameraLayoutChange, Project
from ..editor.timemap import TimeMap
from .common import bgr_to_pixmap, fmt_time
from .jobs import run_job
from .panels import ANNO_COLORS, PANEL_FOR_KIND, PANELS
from .timeline import Timeline, items_of, new_item

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
except Exception:  # QtMultimedia missing -> silent playback
    QMediaPlayer = None

BOX_KINDS = {"rect", "ellipse", "highlight", "blur", "pixelate", "spotlight"}


# ====================================================================== preview
class PreviewView(QWidget):
    """Shows the rendered frame; reports mouse presses/drags in normalised frame coordinates."""
    pressed = Signal(float, float)
    dragged = Signal(float, float)
    released = Signal()

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 200)
        self.pix: Optional[QPixmap] = None
        self.guides: list[tuple] = []   # ("rect", QRectF) | ("line", QPointF, QPointF), normalised
        self._down = False

    def target_rect(self) -> QRectF:
        if self.pix is None:
            return QRectF()
        pw, ph = self.pix.width(), self.pix.height()
        return QRectF((self.width() - pw) / 2, (self.height() - ph) / 2, pw, ph)

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0e0e11"))
        if self.pix is None:
            p.setPen(QColor("#666"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No recording loaded")
            return
        r = self.target_rect()
        p.drawPixmap(r.toRect(), self.pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#7c5cff"), 2, Qt.PenStyle.DashLine))
        p.setBrush(QColor(124, 92, 255, 30))
        for g in self.guides:
            if g[0] == "rect":
                q = g[1]
                p.drawRoundedRect(QRectF(r.x() + q.x() * r.width(), r.y() + q.y() * r.height(),
                                         q.width() * r.width(), q.height() * r.height()), 5, 5)
            elif g[0] == "line":
                a, b = g[1], g[2]
                pa = QPointF(r.x() + a.x() * r.width(), r.y() + a.y() * r.height())
                pb = QPointF(r.x() + b.x() * r.width(), r.y() + b.y() * r.height())
                p.drawLine(pa, pb)
                p.drawEllipse(pa, 5, 5)

    def _norm(self, pos: QPointF):
        r = self.target_rect()
        if r.isEmpty():
            return None
        return (pos.x() - r.x()) / r.width(), (pos.y() - r.y()) / r.height()

    def mousePressEvent(self, e):
        n = self._norm(e.position())
        if n and 0 <= n[0] <= 1 and 0 <= n[1] <= 1:
            self._down = True
            self.pressed.emit(*n)

    def mouseMoveEvent(self, e):
        if self._down:
            n = self._norm(e.position())
            if n:
                self.dragged.emit(min(max(n[0], 0), 1), min(max(n[1], 0), 1))

    def mouseReleaseEvent(self, e):
        if self._down:
            self._down = False
            self.released.emit()


def _hint(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("subtitle")
    lab.setWordWrap(True)
    return lab


# ====================================================================== editor page
class EditorPage(QWidget):
    back_requested = Signal()

    def __init__(self):
        super().__init__()
        self.project: Optional[Project] = None
        self.screen: Optional[VideoReader] = None
        self.camera: Optional[VideoReader] = None
        self.mask: Optional[VideoReader] = None
        self.ctx: Optional[RenderContext] = None
        self.timemap: Optional[TimeMap] = None
        self.playhead = 0.0
        self.sel_kind, self.sel_index = "", -1
        self._undo: list[Project] = []
        self._redo: list[Project] = []
        self._committed: Optional[Project] = None
        self._pending = False
        self._playing = False
        self._last_wall = 0.0
        self._render_wh = (1, 1)
        self._press = None
        self._audio_preview_sig: Optional[str] = None
        self._audio_source = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)

        # top bar
        top = QHBoxLayout()
        back = QPushButton("←  Library")
        back.clicked.connect(self._back)
        self.title = QLabel("")
        self.title.setStyleSheet("font-weight:600;")
        self.undo_btn = QPushButton("↶ Undo")
        self.redo_btn = QPushButton("↷ Redo")
        self.undo_btn.clicked.connect(self.undo)
        self.redo_btn.clicked.connect(self.redo)
        export = QPushButton("Export")
        export.setObjectName("primary")
        export.clicked.connect(self.export)
        top.addWidget(back)
        top.addSpacing(10)
        top.addWidget(self.title, 1)
        top.addWidget(self.undo_btn)
        top.addWidget(self.redo_btn)
        top.addWidget(export)
        root.addLayout(top)

        # preview + inspector (nav list + panel stack)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.preview = PreviewView()
        self.preview.pressed.connect(self._preview_press)
        self.preview.dragged.connect(self._preview_drag)
        self.preview.released.connect(lambda: setattr(self, "_press", None))
        split.addWidget(self.preview)
        inspector = QWidget()
        il = QHBoxLayout(inspector)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setFixedWidth(150)
        self.stack = QStackedWidget()
        self.panels = {}
        for key, label, cls in PANELS:
            self.panels[key] = cls(self)
            self.stack.addWidget(self.panels[key])
            self.nav.addItem(label)
        self.nav.currentRowChanged.connect(self._nav_changed)
        il.addWidget(self.nav)
        il.addWidget(self.stack, 1)
        inspector.setMinimumWidth(500)
        split.addWidget(inspector)
        split.setStretchFactor(0, 1)
        split.setSizes([860, 520])
        root.addWidget(split, 1)

        # transport
        tr = QHBoxLayout()
        self.play_btn = QPushButton("▶")
        self.play_btn.setFixedWidth(48)
        self.play_btn.clicked.connect(self.toggle_play)
        self.time_lab = QLabel("00:00.0 / 00:00.0")
        self.time_lab.setStyleSheet("font-family: Consolas, monospace;")
        tr.addWidget(self.play_btn)
        tr.addWidget(self.time_lab)
        tr.addStretch(1)
        tr.addWidget(_hint("Space play · Del delete · Ctrl+Z/Y undo/redo · Ctrl+wheel zoom timeline"))
        root.addLayout(tr)

        self.timeline = Timeline()
        self.timeline.seek.connect(self.seek)
        self.timeline.selected.connect(self._on_select)
        self.timeline.changed.connect(self.on_changed)
        self.timeline.add_requested.connect(self.add_item)
        root.addWidget(self.timeline)

        self.player = None
        if QMediaPlayer is not None:
            try:
                self.player = QMediaPlayer(self)
                self.audio_out = QAudioOutput(self)
                self.player.setAudioOutput(self.audio_out)
            except Exception:
                self.player = None
        self.play_timer = QTimer(self, interval=16, timeout=self._tick)
        self.idle_timer = QTimer(self, singleShot=True, interval=700, timeout=self._commit)
        self.save_timer = QTimer(self, singleShot=True, interval=1000, timeout=self._save)

        for seq, fn in (("Space", self.toggle_play), ("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo),
                        ("Ctrl+Shift+Z", self.redo), ("Delete", self.delete_selected),
                        ("Left", lambda: self.seek(self.playhead - 1 / self._fps())),
                        ("Right", lambda: self.seek(self.playhead + 1 / self._fps()))):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
        self.nav.setCurrentRow(0)

    # ------------------------------------------------------------ loading
    def load(self, folder: str) -> None:
        self.stop()
        self._close_media()
        self.project = Project.load(folder)
        self.screen = VideoReader(self.project.screen_file)
        if self.project.duration <= 0:
            self.project.duration = self.screen.duration
        self.camera = VideoReader(self.project.camera_file) if self.project.has_camera else None
        self._open_mask()
        self.ctx = RenderContext(self.project)
        self.timemap = TimeMap(self.project)
        self.title.setText(Path(folder).name)
        self._audio_preview_sig = None
        self._set_audio_source(self._raw_audio())
        self._undo.clear()
        self._redo.clear()
        self._committed = copy.deepcopy(self.project)
        self.sel_kind, self.sel_index = "", -1
        self.timeline.set_project(self.project)
        self.timeline.set_markers([c[0] for c in self.ctx.clicks], ai.typing_sections(self.ctx.typing))
        self.seek(self.project.trim_start)
        self._refresh_panels()
        self._update_undo_buttons()

    def _open_mask(self):
        if self.mask:
            self.mask.close()
        self.mask = VideoReader(self.project.camera_mask_file) if self.project.camera_mask_file.exists() else None

    def _close_media(self):
        for r in (self.screen, self.camera, self.mask):
            if r:
                r.close()
        self.screen = self.camera = self.mask = None

    def _fps(self) -> float:
        return self.project.fps if self.project else 30.0

    # ------------------------------------------------------------ rendering
    def _editing_geometry(self) -> bool:
        """Show the plain (un-zoomed, un-tilted) screen so the user can place things precisely."""
        if self._playing:
            return False
        key = PANELS[self.nav.currentRow()][0] if self.nav.currentRow() >= 0 else ""
        return (self.sel_kind == "zoom" and key == "zoom") or (self.sel_kind == "anno" and key == "annotate")

    def render(self) -> None:
        if not self.project or not self.screen:
            return
        t = self.playhead
        s = self.screen.frame_at(t)
        if s is None:
            return
        c = self.camera.frame_at(t) if (self.camera and self.project.camera.visible) else None
        m = self.mask.frame_at(t) if (self.mask and c is not None and self.project.camera.bg_effect != "none") else None
        ex = self.project.export
        avail_w = max(160, self.preview.width() - 16)
        avail_h = max(90, self.preview.height() - 16)
        scale = min(avail_w / ex.width, avail_h / ex.height, 1280 / max(ex.width, ex.height))
        w, h = max(2, int(ex.width * scale)) // 2 * 2, max(2, int(ex.height * scale)) // 2 * 2
        self._render_wh = (w, h)
        plain = self._editing_geometry()
        frame = compose_frame(self.project, s, c, t, w, h, self.ctx, cam_mask=m, plain=plain)
        self.preview.pix = bgr_to_pixmap(frame)
        self.preview.guides = self._guides(s.shape[1], s.shape[0], w, h, t) if plain else []
        self.preview.update()
        tm = self.timemap
        self.time_lab.setText(f"{fmt_time(tm.src_to_out(t))} / {fmt_time(tm.duration)}" if tm else fmt_time(t))

    def _screen_box(self, sw, sh, w, h):
        mode = self.project.camera_mode_at(self.playhead) if self.camera else "screen_only"
        if mode == "camera_only":
            mode = "screen_only"
        return screen_rect(self.project, mode, sw, sh, w, h)

    def _guides(self, sw, sh, w, h, t) -> list:
        sx, sy, bw, bh = self._screen_box(sw, sh, w, h)

        def to_view(u, v):
            return QPointF((sx + u * bw) / w, (sy + v * bh) / h)

        z = self.selected_item("zoom")
        if z is not None:
            _, cx, cy, _ = zoom_state(dataclasses.replace(self.project, zooms=[dataclasses.replace(
                z, start=-1e9, end=1e9)]), min(max(t, z.start), z.end), self.ctx)
            _, (zx, zy, zw, zh) = zoom_crop_rect(z.scale, cx, cy)
            a, b = to_view(zx, zy), to_view(zx + zw, zy + zh)
            return [("rect", QRectF(a, b))]
        a = self.selected_item("anno")
        if a is not None:
            if a.kind in BOX_KINDS:
                return [("rect", QRectF(to_view(min(a.x0, a.x1), min(a.y0, a.y1)),
                                        to_view(max(a.x0, a.x1), max(a.y0, a.y1))))]
            return [("line", to_view(a.x0, a.y0), to_view(a.x1, a.y1))]
        return []

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self.render)

    # ------------------------------------------------------------ preview mouse
    def _to_screen(self, x: float, y: float) -> tuple[float, float]:
        w, h = self._render_wh
        sx, sy, bw, bh = self._screen_box(self.screen.width, self.screen.height, w, h)
        return min(max((x * w - sx) / bw, 0.0), 1.0), min(max((y * h - sy) / bh, 0.0), 1.0)

    def _preview_press(self, x: float, y: float) -> None:
        if not self.project:
            return
        t = self.selected_item("text")
        if t is not None:
            t.x, t.y = round(x, 4), round(y, 4)
            self.on_changed()
            return
        u, v = self._to_screen(x, y)
        z = self.selected_item("zoom")
        if z is not None and self._editing_geometry():
            z.cx, z.cy, z.follow_cursor = round(u, 4), round(v, 4), False
            self.on_changed()
            return
        a = self.selected_item("anno")
        if a is not None and self._editing_geometry():
            x0, x1 = sorted((a.x0, a.x1))
            y0, y1 = sorted((a.y0, a.y1))
            inside = a.kind in BOX_KINDS and x0 <= u <= x1 and y0 <= v <= y1
            near = a.kind not in BOX_KINDS and min(abs(u - a.x1) + abs(v - a.y1), abs(u - a.x0) + abs(v - a.y0)) < 0.04
            mode = "move" if (inside or near) else "draw"
            self._press = (mode, u, v, (a.x0, a.y0, a.x1, a.y1))

    def _preview_drag(self, x: float, y: float) -> None:
        if not self.project:
            return
        if self.selected_item("text") is not None or (self.selected_item("zoom") is not None and self._editing_geometry()):
            self._preview_press(x, y)
            return
        a = self.selected_item("anno")
        if a is None or self._press is None:
            return
        mode, pu, pv, orig = self._press
        u, v = self._to_screen(x, y)
        if mode == "move":
            du, dv = u - pu, v - pv
            a.x0, a.y0, a.x1, a.y1 = orig[0] + du, orig[1] + dv, orig[2] + du, orig[3] + dv
        else:
            if abs(u - pu) + abs(v - pv) < 0.01:
                return
            a.x0, a.y0, a.x1, a.y1 = round(pu, 4), round(pv, 4), round(u, 4), round(v, 4)
        self.on_changed()

    # ------------------------------------------------------------ playback
    def seek(self, t: float) -> None:
        if not self.project:
            return
        self.playhead = min(max(t, 0.0), self.project.duration)
        self.timeline.set_playhead(self.playhead)
        if self._playing:
            self._sync_audio(force=True)
        self.render()

    def toggle_play(self) -> None:
        self.stop() if self._playing else self.play()

    def play(self) -> None:
        if not self.project or not self.timemap or not self.timemap.pieces:
            return
        if self.playhead >= self.project.end_time - 0.05 or self.playhead < self.project.trim_start:
            self.playhead = self.project.trim_start
        nk = self.timemap.next_kept(self.playhead)
        self.playhead = nk if nk is not None else self.project.trim_start
        self._playing = True
        self._last_wall = time.perf_counter()
        if self.player is not None and self._audio_source:
            self._sync_audio(force=True)
            self.player.play()
        self.play_btn.setText("❚❚")
        self.play_timer.start()

    def stop(self) -> None:
        if not self._playing:
            return
        self._playing = False
        self.play_timer.stop()
        if self.player is not None:
            self.player.pause()
        self.play_btn.setText("▶")
        self.render()

    def _sync_audio(self, force: bool = False) -> None:
        if self.player is None or not self._audio_source:
            return
        piece = self.timemap.piece_at(self.playhead) if self.timemap else None
        rate = piece.speed if piece else 1.0
        if abs(self.player.playbackRate() - rate) > 1e-3:
            self.player.setPlaybackRate(rate)
        pos = self.player.position() / 1000
        if force or abs(pos - self.playhead) > 0.15:
            self.player.setPosition(int(self.playhead * 1000))

    def _tick(self) -> None:
        now = time.perf_counter()
        dt, self._last_wall = now - self._last_wall, now
        tm = self.timemap
        piece = tm.piece_at(self.playhead)
        t = self.playhead + dt * (piece.speed if piece else 1.0)
        nk = tm.next_kept(t)
        if nk is None or t >= self.project.end_time:
            self.playhead = min(t, self.project.end_time)
            self.timeline.set_playhead(self.playhead)
            self.stop()
            return
        jumped = nk > t + 1e-6
        self.playhead = nk
        self.timeline.set_playhead(nk)
        self._sync_audio(force=jumped)
        self.render()

    # ------------------------------------------------------------ audio preview
    def _raw_audio(self) -> str:
        p = self.project
        if p.has_audio:
            return str(p.audio_file)
        if p.has_system_audio:
            return str(p.system_audio_file)
        return ""

    def _set_audio_source(self, path: str) -> None:
        self._audio_source = path
        if self.player is not None:
            self.player.setSource(QUrl.fromLocalFile(path) if path else QUrl())

    def _audio_sig(self) -> str:
        return json.dumps(dataclasses.asdict(self.project.audio), sort_keys=True)

    def audio_preview_status(self) -> str:
        if not self.project or not (self.project.has_audio or self.project.has_system_audio):
            return "This recording has no audio."
        if self._audio_preview_sig == self._audio_sig():
            return "▶ Preview is playing the processed audio."
        if self._audio_preview_sig is not None:
            return "Settings changed: preview is playing the original audio. Click above to update."
        return "Preview plays the original microphone; the export always uses these settings."

    def build_audio_preview(self) -> None:
        if not self.project or not self._raw_audio():
            return
        self.stop()
        proj = copy.deepcopy(self.project)
        out = preview_audio_path(self.project)
        sig = self._audio_sig()
        self._set_audio_source("")   # release the file before overwriting it

        def done(_):
            self._audio_preview_sig = sig
            self._set_audio_source(str(out))
            self._refresh_panels()

        run_job(self, "Audio", "Processing audio…",
                lambda prog, cancel: render_audio(proj, out, apply_edits=False), done,
                lambda msg: (self._set_audio_source(self._raw_audio()),
                             msg and QMessageBox.critical(self, "Audio processing failed", msg)))

    # ------------------------------------------------------------ AI jobs
    def generate_captions(self) -> None:
        if not self.project:
            return
        if not self.project.has_audio:
            QMessageBox.information(self, "Captions", "This recording has no microphone audio.")
            return
        if not _has_whisper(self):
            return
        cs = self.project.caption_style
        proj = self.project

        def done(tr):
            self.project.captions = ai.make_captions(tr)
            self.select("", -1)
            self.on_changed()
            self.show_panel("captions")

        run_job(self, "Captions", f"Recognising speech ({cs.model} model)…\nThe model downloads on first use.",
                lambda prog, cancel: ai.transcribe(proj, cs.model, cs.language, prog, cancel), done)

    def remove_fillers(self) -> None:
        if not self.project or not self.project.has_audio:
            return
        tr = ai.load_transcript(self.project)

        def apply(tr):
            fillers = ai.detect_fillers(tr)
            self.project.cuts = [c for c in self.project.cuts if c.reason != "filler"] + fillers
            self.on_changed()
            QMessageBox.information(self, "Smart Cut", f"Removed {len(fillers)} filler word(s)."
                                    if fillers else "No filler words found.")

        if tr is not None:
            apply(tr)
            return
        if not _has_whisper(self):
            return
        cs = self.project.caption_style
        proj = self.project
        run_job(self, "Smart Cut", "Listening for filler words…",
                lambda prog, cancel: ai.transcribe(proj, cs.model, cs.language, prog, cancel), apply)

    def remove_pauses(self) -> None:
        if not self.project or not self.project.has_audio:
            QMessageBox.information(self, "Smart Cut", "This recording has no microphone audio.")
            return
        panel = self.panels["smartcut"]
        min_pause, keep = panel.min_pause.value(), panel.keep_activity.isChecked()
        proj = self.project

        def done(pauses):
            self.project.cuts = [c for c in self.project.cuts if c.reason != "pause"] + pauses
            self.on_changed()
            QMessageBox.information(self, "Smart Cut", f"Removed {len(pauses)} pause(s), "
                                    f"{sum(p.end - p.start for p in pauses):.1f} s in total.")

        run_job(self, "Smart Cut", "Finding pauses…",
                lambda prog, cancel: ai.detect_pauses(proj, min_pause, keep_activity=keep), done)

    def process_background(self) -> None:
        if not self.project or not self.project.has_camera:
            return
        from ..editor.segmentation import process_camera_background, segmentation_available
        ok, msg = segmentation_available()
        if not ok:
            QMessageBox.warning(self, "Background", msg)
            return
        proj = self.project
        if self.mask:
            self.mask.close()
            self.mask = None

        def done(_):
            self._open_mask()
            if self.project.camera.bg_effect == "none":
                self.project.camera.bg_effect = "blur"
            self.on_changed()

        run_job(self, "Background", "Finding you in the webcam video…",
                lambda prog, cancel: process_camera_background(proj, prog, cancel), done)

    # ------------------------------------------------------------ selection / editing
    def selected_item(self, kind: str):
        if self.sel_kind == kind and self.project:
            items = items_of(self.project, kind)
            if 0 <= self.sel_index < len(items):
                return items[self.sel_index]
        return None

    def select(self, kind: str, index: int) -> None:
        self.timeline.select(kind, index)   # emits selected -> _on_select

    def _on_select(self, kind: str, index: int) -> None:
        self.sel_kind, self.sel_index = kind, index
        if kind in PANEL_FOR_KIND:
            self.show_panel(PANEL_FOR_KIND[kind])
        self._refresh_panels()
        self.render()

    def show_panel(self, key: str) -> None:
        idx = [k for k, _, _ in PANELS].index(key)
        if self.nav.currentRow() != idx:
            self.nav.setCurrentRow(idx)

    def _nav_changed(self, row: int) -> None:
        self.stack.setCurrentIndex(row)
        self.render()

    def add_item(self, kind: str, t: float) -> None:
        if not self.project:
            return
        if kind == "layout":
            mode = self.panels["camera"].switch_mode.currentData()
            self.project.layout_changes.append(CameraLayoutChange(t, mode))
            self.project.layout_changes.sort(key=lambda c: c.start)
            idx = next(i for i, c in enumerate(self.project.layout_changes) if c.start == t)
        elif kind == "anno":
            return self.add_annotation("arrow", t)
        else:
            idx = new_item(self.project, kind, t)
        self.on_changed()
        self.select(kind, idx)

    def add_annotation(self, kind: str, t: Optional[float] = None) -> None:
        if not self.project:
            return
        t = self.playhead if t is None else t
        a = Annotation(start=t, end=min(self.project.duration, t + 3.0), kind=kind)
        a.color = ANNO_COLORS.get(kind, a.color)
        pos = self.ctx.cursor(t) if self.ctx else None
        if kind in ("arrow", "callout") and pos:
            a.x0, a.y0 = pos
            a.x1 = min(0.95, max(0.05, pos[0] + (0.15 if pos[0] < 0.6 else -0.15)))
            a.y1 = min(0.95, max(0.05, pos[1] - 0.15 if pos[1] > 0.3 else pos[1] + 0.15))
        elif kind in BOX_KINDS:
            cx, cy = pos if pos else (0.5, 0.5)
            a.x0, a.y0, a.x1, a.y1 = cx - 0.12, cy - 0.08, cx + 0.12, cy + 0.08
        assert kind in ANNOTATION_KINDS
        self.project.annotations.append(a)
        self.on_changed()
        self.select("anno", len(self.project.annotations) - 1)

    def delete_selected(self) -> None:
        if not self.project or not self.sel_kind:
            return
        items = items_of(self.project, self.sel_kind)
        if 0 <= self.sel_index < len(items):
            del items[self.sel_index]
        self.select("", -1)
        self.on_changed()

    def on_changed(self) -> None:
        """Called after any edit: re-render, autosave, and record an undo step."""
        if not self.project:
            return
        if not self._pending and self._committed is not None:
            self._undo.append(self._committed)
            self._redo.clear()
            self._pending = True
        self.timemap = TimeMap(self.project)
        self.idle_timer.start()
        self.save_timer.start()
        self.timeline.update()
        self._refresh_panels(skip_focus=True)
        self.render()
        self._update_undo_buttons()

    def _commit(self) -> None:
        self._committed = copy.deepcopy(self.project)
        self._pending = False
        self._update_undo_buttons()

    def _restore(self, state: Project) -> None:
        for f in dataclasses.fields(Project):
            if f.name != "folder":
                setattr(self.project, f.name, copy.deepcopy(getattr(state, f.name)))
        self._committed = copy.deepcopy(self.project)
        self._pending = False
        self.timemap = TimeMap(self.project)
        self.select("", -1)
        self.save_timer.start()
        self._refresh_panels()
        self.timeline.update()
        self.render()
        self._update_undo_buttons()

    def undo(self) -> None:
        if self._pending:
            self.idle_timer.stop()
            self._commit()
        if self._undo:
            self._redo.append(copy.deepcopy(self.project))
            self._restore(self._undo.pop())

    def redo(self) -> None:
        if self._redo:
            self._undo.append(copy.deepcopy(self.project))
            self._restore(self._redo.pop())

    def _update_undo_buttons(self) -> None:
        self.undo_btn.setEnabled(bool(self._undo))
        self.redo_btn.setEnabled(bool(self._redo))

    def _refresh_panels(self, skip_focus: bool = False) -> None:
        if not self.project:
            return
        focus = QApplication.focusWidget() if skip_focus else None
        for panel in self.panels.values():
            # don't fight the user while they are typing in a field of this panel
            if focus is not None and panel.isAncestorOf(focus) and isinstance(focus, (QLineEdit, QDoubleSpinBox)):
                continue
            panel.refresh()

    def _save(self) -> None:
        if self.project:
            self.project.save()

    # ------------------------------------------------------------ export
    def export(self) -> None:
        if not self.project:
            return
        self.stop()
        self._save()
        from ..editor.exporter import EXPORT_FORMATS
        name, ext = EXPORT_FORMATS.get(self.project.export.format, EXPORT_FORMATS["mp4"])
        default = str(Path(self.project.folder) / f"{Path(self.project.folder).name}{ext}")
        out, _ = QFileDialog.getSaveFileName(self, "Export", default, f"{name} (*{ext})")
        if not out:
            return
        if not out.lower().endswith(ext):
            out += ext
        proj = copy.deepcopy(self.project)

        def done(path):
            box = QMessageBox(self)
            box.setWindowTitle("Export complete")
            box.setText(f"Saved to:\n{path}")
            show = box.addButton("Show in folder", QMessageBox.ButtonRole.ActionRole)
            box.addButton(QMessageBox.StandardButton.Ok)
            box.exec()
            if box.clickedButton() is show:
                _reveal(str(path))

        run_job(self, "Exporting", "Rendering video…",
                lambda prog, cancel: export_project(proj, out, prog, cancel), done)

    def export_to(self, out: str) -> None:  # used by tests / automation
        export_project(copy.deepcopy(self.project), out)

    def _back(self) -> None:
        self.stop()
        self._save()
        self.back_requested.emit()

    def shutdown(self) -> None:
        self.stop()
        self._save()
        self._close_media()


def _has_whisper(parent) -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        QMessageBox.warning(parent, "Speech recognition not installed",
                            "Install it with:\n\npip install faster-whisper")
        return False


def _reveal(path: str) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", str(Path(path).parent)])

"""Editor: live preview, timeline, and inspector (background, camera, zoom, text, export)."""
from __future__ import annotations

import copy
import dataclasses
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QMessageBox, QProgressDialog, QPushButton, QScrollArea,
                               QSizePolicy, QSlider, QSplitter, QTabWidget, QVBoxLayout, QWidget)

from ..editor.compositor import compose_frame, screen_rect, zoom_crop
from ..editor.exporter import export_project
from ..editor.media import VideoReader
from ..editor.project import (WALLPAPERS, CameraLayoutChange, Project, auto_zoom_from_clicks,
                              cursor_at, load_cursor_track)
from .common import bgr_to_pixmap, fmt_time
from .timeline import Timeline, insert_text, insert_zoom

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
except Exception:  # QtMultimedia missing -> silent playback
    QMediaPlayer = None

LAYOUT_MODES = [("overlay", "Camera bubble"), ("side", "Side by side"),
                ("camera_only", "Camera only"), ("screen_only", "Screen only")]
EXPORT_PRESETS = [("1080p  ·  16:9", 1920, 1080), ("720p  ·  16:9", 1280, 720), ("4K  ·  16:9", 3840, 2160),
                  ("Vertical  ·  9:16", 1080, 1920), ("Square  ·  1:1", 1080, 1080), ("Classic  ·  4:3", 1440, 1080)]


# ====================================================================== preview
class PreviewView(QWidget):
    """Shows the rendered frame; reports clicks/drags in normalised frame coordinates."""
    pressed = Signal(float, float)
    dragged = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 200)
        self.pix: Optional[QPixmap] = None
        self.guide: Optional[QRectF] = None  # normalised rect drawn on top (zoom area)
        self._down = False

    def target_rect(self) -> QRectF:
        if self.pix is None:
            return QRectF()
        pw, ph = self.pix.width() / self.pix.devicePixelRatio(), self.pix.height() / self.pix.devicePixelRatio()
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
        if self.guide is not None:
            g = self.guide
            gr = QRectF(r.x() + g.x() * r.width(), r.y() + g.y() * r.height(), g.width() * r.width(), g.height() * r.height())
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor("#7c5cff"), 2, Qt.PenStyle.DashLine))
            p.setBrush(QColor(124, 92, 255, 40))
            p.drawRoundedRect(gr, 6, 6)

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
        self._down = False


# ====================================================================== helpers
def _slider(lo: int, hi: int, val: int) -> QSlider:
    s = QSlider(Qt.Orientation.Horizontal)
    s.setRange(lo, hi)
    s.setValue(val)
    return s


def _section(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("section")
    return lab


def _hint(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("subtitle")
    lab.setWordWrap(True)
    return lab


class Panel(QScrollArea):
    def __init__(self, editor: "EditorPage"):
        super().__init__()
        self.editor = editor
        self.setWidgetResizable(True)
        inner = QWidget()
        self.lay = QVBoxLayout(inner)
        self.lay.setContentsMargins(14, 10, 14, 14)
        self.lay.setSpacing(8)
        self.setWidget(inner)
        self._loading = False

    @property
    def p(self) -> Project:
        return self.editor.project

    def changed(self):
        if not self._loading:
            self.editor.on_changed()

    def refresh(self):
        self._loading = True
        try:
            self.load()
        finally:
            self._loading = False

    def load(self):
        pass


# ====================================================================== background
class BackgroundPanel(Panel):
    def __init__(self, editor):
        super().__init__(editor)
        self.lay.addWidget(_section("Wallpaper"))
        grid = QGridLayout()
        grid.setSpacing(6)
        for i, (name, (kind, colors)) in enumerate(WALLPAPERS.items()):
            b = QPushButton()
            b.setFixedHeight(46)
            b.setToolTip(name)
            if kind == "gradient":
                css = f"qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 {colors[0]}, stop:1 {colors[1]})"
            else:
                css = colors[0]
            b.setStyleSheet(f"background:{css}; border:2px solid #2c2c35; border-radius:8px;")
            b.clicked.connect(lambda _=False, k=kind, c=colors: self._preset(k, c))
            grid.addWidget(b, i // 4, i % 4)
        self.lay.addLayout(grid)

        row = QHBoxLayout()
        self.c1 = QPushButton("Color 1")
        self.c2 = QPushButton("Color 2")
        self.c1.clicked.connect(lambda: self._pick("color1"))
        self.c2.clicked.connect(lambda: self._pick("color2"))
        img = QPushButton("Image…")
        img.clicked.connect(self._image)
        row.addWidget(self.c1)
        row.addWidget(self.c2)
        row.addWidget(img)
        self.lay.addLayout(row)
        self.kind = QComboBox()
        self.kind.addItems(["solid", "gradient", "image"])
        self.kind.currentTextChanged.connect(self._set_kind)
        f = QFormLayout()
        f.addRow("Type", self.kind)
        self.lay.addLayout(f)

        self.lay.addWidget(_section("Frame"))
        f = QFormLayout()
        self.padding = _slider(0, 25, 8)
        self.radius = _slider(0, 60, 18)
        self.shadow = QCheckBox("Drop shadow")
        self.cursor = QCheckBox("Highlight cursor")
        self.padding.valueChanged.connect(lambda v: self._set("padding", v / 100))
        self.radius.valueChanged.connect(lambda v: self._set("corner_radius", v))
        self.shadow.toggled.connect(lambda v: self._set("shadow", v))
        self.cursor.toggled.connect(self._set_cursor)
        f.addRow("Padding", self.padding)
        f.addRow("Corners", self.radius)
        self.lay.addLayout(f)
        self.lay.addWidget(self.shadow)
        self.lay.addWidget(self.cursor)
        self.lay.addStretch(1)

    def load(self):
        bg = self.p.background
        self.kind.setCurrentText(bg.kind)
        self.padding.setValue(int(round(bg.padding * 100)))
        self.radius.setValue(bg.corner_radius)
        self.shadow.setChecked(bg.shadow)
        self.cursor.setChecked(self.p.show_cursor_highlight)
        self.c1.setStyleSheet(f"border-left: 14px solid {bg.color1};")
        self.c2.setStyleSheet(f"border-left: 14px solid {bg.color2};")

    def _set(self, attr, value):
        if self._loading:
            return
        setattr(self.p.background, attr, value)
        self.changed()

    def _set_cursor(self, v):
        if not self._loading:
            self.p.show_cursor_highlight = v
            self.changed()

    def _set_kind(self, kind):
        if self._loading:
            return
        if kind == "image" and not self.p.background.image_path:
            self._image()
            return
        self._set("kind", kind)

    def _preset(self, kind, colors):
        bg = self.p.background
        bg.kind = kind
        bg.color1 = colors[0]
        bg.color2 = colors[1] if len(colors) > 1 else colors[0]
        self.refresh()
        self.changed()

    def _pick(self, attr):
        c = QColorDialog.getColor(QColor(getattr(self.p.background, attr)), self, "Pick color")
        if c.isValid():
            setattr(self.p.background, attr, c.name())
            if self.p.background.kind == "image":
                self.p.background.kind = "gradient"
            self.refresh()
            self.changed()

    def _image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose wallpaper", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if path:
            self.p.background.image_path = path
            self.p.background.kind = "image"
            self.changed()
        self.refresh()


# ====================================================================== camera
class CameraPanel(Panel):
    def __init__(self, editor):
        super().__init__(editor)
        self.no_cam = _hint("This recording has no camera track.")
        self.lay.addWidget(self.no_cam)
        self.visible = QCheckBox("Show camera")
        self.visible.toggled.connect(lambda v: self._set("visible", v))
        self.lay.addWidget(self.visible)

        self.lay.addWidget(_section("Layout"))
        self.mode = QComboBox()
        for key, label in LAYOUT_MODES:
            self.mode.addItem(label, key)
        self.mode.currentIndexChanged.connect(lambda _: self._set("mode", self.mode.currentData()))
        self.lay.addWidget(self.mode)

        self.lay.addWidget(_section("Bubble position"))
        grid = QGridLayout()
        self.pos_btns = {}
        for i, pos in enumerate(["top-left", "top-right", "bottom-left", "bottom-right"]):
            b = QPushButton(pos.replace("-", " ").title())
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, p=pos: self._set_pos(p))
            grid.addWidget(b, i // 2, i % 2)
            self.pos_btns[pos] = b
        self.lay.addLayout(grid)

        f = QFormLayout()
        self.size = _slider(10, 45, 22)
        self.size.valueChanged.connect(lambda v: self._set("size", v / 100))
        self.shape = QComboBox()
        self.shape.addItems(["circle", "rounded", "square"])
        self.shape.currentTextChanged.connect(lambda v: self._set("shape", v))
        f.addRow("Size", self.size)
        f.addRow("Shape", self.shape)
        self.lay.addLayout(f)
        self.mirror = QCheckBox("Mirror camera")
        self.mirror.toggled.connect(lambda v: self._set("mirror", v))
        self.border = QCheckBox("White border")
        self.border.toggled.connect(lambda v: self._set("border", v))
        self.lay.addWidget(self.mirror)
        self.lay.addWidget(self.border)

        self.lay.addWidget(_section("Layout switches"))
        self.lay.addWidget(_hint("Change the layout part-way through, e.g. start full-camera for the intro, "
                                 "then switch to the bubble."))
        row = QHBoxLayout()
        self.switch_mode = QComboBox()
        for key, label in LAYOUT_MODES:
            self.switch_mode.addItem(label, key)
        add = QPushButton("Add at playhead")
        add.clicked.connect(self._add_switch)
        row.addWidget(self.switch_mode, 1)
        row.addWidget(add)
        self.lay.addLayout(row)
        self.switches = QListWidget()
        self.switches.setMaximumHeight(130)
        self.switches.currentRowChanged.connect(self._switch_selected)
        self.lay.addWidget(self.switches)
        rm = QPushButton("Remove selected switch")
        rm.setObjectName("danger")
        rm.clicked.connect(self._remove_switch)
        self.lay.addWidget(rm)
        self.lay.addStretch(1)

    def load(self):
        c = self.p.camera
        self.no_cam.setVisible(not self.p.has_camera)
        self.visible.setChecked(c.visible)
        self.mode.setCurrentIndex(max(0, self.mode.findData(c.mode)))
        for pos, b in self.pos_btns.items():
            b.setChecked(pos == c.position)
        self.size.setValue(int(round(c.size * 100)))
        self.shape.setCurrentText(c.shape)
        self.mirror.setChecked(c.mirror)
        self.border.setChecked(c.border)
        self.switches.clear()
        names = dict(LAYOUT_MODES)
        for ch in self.p.layout_changes:
            self.switches.addItem(f"{fmt_time(ch.start)}  →  {names.get(ch.mode, ch.mode)}")
        if self.editor.sel_kind == "layout":
            self.switches.setCurrentRow(self.editor.sel_index)

    def _set(self, attr, v):
        if self._loading:
            return
        setattr(self.p.camera, attr, v)
        self.changed()

    def _set_pos(self, pos):
        self.p.camera.position = pos
        if self.p.camera.mode != "overlay":
            self.p.camera.mode = "overlay"
        self.refresh()
        self.changed()

    def _add_switch(self):
        self.p.layout_changes.append(CameraLayoutChange(self.editor.playhead, self.switch_mode.currentData()))
        self.p.layout_changes.sort(key=lambda c: c.start)
        self.changed()
        self.refresh()

    def _switch_selected(self, row):
        if not self._loading and row >= 0:
            self.editor.timeline.select("layout", row)

    def _remove_switch(self):
        row = self.switches.currentRow()
        if 0 <= row < len(self.p.layout_changes):
            del self.p.layout_changes[row]
            self.editor.timeline.select("", -1)
            self.changed()
            self.refresh()


# ====================================================================== zoom
class ZoomPanel(Panel):
    def __init__(self, editor):
        super().__init__(editor)
        add = QPushButton("+  Add zoom at playhead")
        add.setObjectName("primary")
        add.clicked.connect(lambda: self.editor.add_item("zoom", self.editor.playhead))
        auto = QPushButton("✨  Auto-zoom on clicks")
        auto.clicked.connect(self._auto)
        self.lay.addWidget(add)
        self.lay.addWidget(auto)
        self.lay.addWidget(_hint("Double-click the Zoom row in the timeline to add one there. "
                                 "With a zoom selected, click or drag on the preview to choose what to zoom into."))
        self.box = QWidget()
        f = QFormLayout(self.box)
        f.setContentsMargins(0, 8, 0, 0)
        self.scale = _slider(110, 400, 200)
        self.scale_lab = QLabel("2.0x")
        srow = QHBoxLayout()
        srow.addWidget(self.scale, 1)
        srow.addWidget(self.scale_lab)
        self.scale.valueChanged.connect(self._scale)
        self.follow = QCheckBox("Follow cursor")
        self.follow.toggled.connect(lambda v: self._set("follow_cursor", v))
        self.start = QDoubleSpinBox(decimals=2, singleStep=0.1, suffix=" s", maximum=1e6)
        self.end = QDoubleSpinBox(decimals=2, singleStep=0.1, suffix=" s", maximum=1e6)
        self.start.valueChanged.connect(lambda v: self._set("start", v))
        self.end.valueChanged.connect(lambda v: self._set("end", v))
        f.addRow(_section("Selected zoom"))
        f.addRow("Zoom", srow)
        f.addRow("", self.follow)
        f.addRow("Start", self.start)
        f.addRow("End", self.end)
        rm = QPushButton("Delete zoom")
        rm.setObjectName("danger")
        rm.clicked.connect(self.editor.delete_selected)
        f.addRow(rm)
        self.lay.addWidget(self.box)
        self.lay.addStretch(1)

    def _sel(self):
        e = self.editor
        if e.sel_kind == "zoom" and 0 <= e.sel_index < len(self.p.zooms):
            return self.p.zooms[e.sel_index]
        return None

    def load(self):
        z = self._sel()
        self.box.setVisible(z is not None)
        if z:
            self.scale.setValue(int(z.scale * 100))
            self.scale_lab.setText(f"{z.scale:.1f}x")
            self.follow.setChecked(z.follow_cursor)
            self.follow.setEnabled(self.editor.cursor_track != [])
            self.start.setValue(z.start)
            self.end.setValue(z.end)

    def _scale(self, v):
        self.scale_lab.setText(f"{v / 100:.1f}x")
        self._set("scale", v / 100)

    def _set(self, attr, v):
        z = self._sel()
        if self._loading or z is None:
            return
        setattr(z, attr, v)
        self.changed()

    def _auto(self):
        segs = auto_zoom_from_clicks(self.p)
        if not segs:
            QMessageBox.information(self, "Auto-zoom", "No mouse clicks were recorded for this video "
                                    "(click tracking works on Windows).")
            return
        self.p.zooms = segs
        self.changed()
        self.editor.timeline.update()


# ====================================================================== text
class TextPanel(Panel):
    def __init__(self, editor):
        super().__init__(editor)
        add = QPushButton("+  Add text at playhead")
        add.setObjectName("primary")
        add.clicked.connect(lambda: self.editor.add_item("text", self.editor.playhead))
        self.lay.addWidget(add)
        self.lay.addWidget(_hint("With a text selected, click or drag on the preview to move it."))
        self.box = QWidget()
        f = QFormLayout(self.box)
        f.setContentsMargins(0, 8, 0, 0)
        self.text = QLineEdit()
        self.text.textChanged.connect(lambda v: self._set("text", v))
        self.size = _slider(16, 160, 48)
        self.size.valueChanged.connect(lambda v: self._set("size", v))
        self.color = QPushButton("Text color")
        self.color.clicked.connect(self._color)
        self.bg = QCheckBox("Dark pill behind text")
        self.bg.toggled.connect(lambda v: self._set("background", v))
        self.start = QDoubleSpinBox(decimals=2, singleStep=0.1, suffix=" s", maximum=1e6)
        self.end = QDoubleSpinBox(decimals=2, singleStep=0.1, suffix=" s", maximum=1e6)
        self.start.valueChanged.connect(lambda v: self._set("start", v))
        self.end.valueChanged.connect(lambda v: self._set("end", v))
        f.addRow(_section("Selected text"))
        f.addRow("Text", self.text)
        f.addRow("Size", self.size)
        f.addRow("", self.color)
        f.addRow("", self.bg)
        f.addRow("Start", self.start)
        f.addRow("End", self.end)
        rm = QPushButton("Delete text")
        rm.setObjectName("danger")
        rm.clicked.connect(self.editor.delete_selected)
        f.addRow(rm)
        self.lay.addWidget(self.box)
        self.lay.addStretch(1)

    def _sel(self):
        e = self.editor
        if e.sel_kind == "text" and 0 <= e.sel_index < len(self.p.texts):
            return self.p.texts[e.sel_index]
        return None

    def load(self):
        t = self._sel()
        self.box.setVisible(t is not None)
        if t:
            if self.text.text() != t.text:
                self.text.setText(t.text)
            self.size.setValue(t.size)
            self.color.setStyleSheet(f"border-left: 14px solid {t.color};")
            self.bg.setChecked(t.background)
            self.start.setValue(t.start)
            self.end.setValue(t.end)

    def _set(self, attr, v):
        t = self._sel()
        if self._loading or t is None:
            return
        setattr(t, attr, v)
        self.changed()
        if attr == "text":
            self.editor.timeline.update()

    def _color(self):
        t = self._sel()
        if t is None:
            return
        c = QColorDialog.getColor(QColor(t.color), self, "Text color")
        if c.isValid():
            t.color = c.name()
            self.refresh()
            self.changed()


# ====================================================================== export
class ExportWorker(QObject):
    progress = Signal(float)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, project: Project, out: str):
        super().__init__()
        self.project, self.out = project, out
        self.cancel = threading.Event()

    def run(self):
        try:
            export_project(self.project, self.out, self.progress.emit, self.cancel)
            self.done.emit(self.out)
        except InterruptedError:
            self.failed.emit("")
        except Exception as e:
            self.failed.emit(str(e))


class ExportPanel(Panel):
    def __init__(self, editor):
        super().__init__(editor)
        self.lay.addWidget(_section("Trim"))
        f = QFormLayout()
        self.trim_s = QDoubleSpinBox(decimals=2, singleStep=0.1, suffix=" s", maximum=1e6)
        self.trim_e = QDoubleSpinBox(decimals=2, singleStep=0.1, suffix=" s", maximum=1e6)
        self.trim_s.valueChanged.connect(self._trim_s)
        self.trim_e.valueChanged.connect(self._trim_e)
        bs = QPushButton("⇤ Playhead")
        be = QPushButton("Playhead ⇥")
        bs.clicked.connect(lambda: self.trim_s.setValue(self.editor.playhead))
        be.clicked.connect(lambda: self.trim_e.setValue(self.editor.playhead))
        r1, r2 = QHBoxLayout(), QHBoxLayout()
        r1.addWidget(self.trim_s, 1)
        r1.addWidget(bs)
        r2.addWidget(self.trim_e, 1)
        r2.addWidget(be)
        f.addRow("Start", r1)
        f.addRow("End", r2)
        self.lay.addLayout(f)

        self.lay.addWidget(_section("Output"))
        f = QFormLayout()
        self.preset = QComboBox()
        for name, w, h in EXPORT_PRESETS:
            self.preset.addItem(f"{name}  ({w}×{h})", (w, h))
        self.preset.currentIndexChanged.connect(self._preset)
        self.fps = QComboBox()
        self.fps.addItems(["30", "60"])
        self.fps.currentTextChanged.connect(lambda v: self._set_export("fps", int(v)))
        self.quality = QComboBox()
        for name, crf in (("High", 18), ("Balanced", 23), ("Small file", 28)):
            self.quality.addItem(name, crf)
        self.quality.currentIndexChanged.connect(lambda _: self._set_export("crf", self.quality.currentData()))
        f.addRow("Format", self.preset)
        f.addRow("FPS", self.fps)
        f.addRow("Quality", self.quality)
        self.lay.addLayout(f)
        btn = QPushButton("Export MP4")
        btn.setObjectName("primary")
        btn.clicked.connect(self.editor.export)
        self.lay.addSpacing(8)
        self.lay.addWidget(btn)
        self.lay.addStretch(1)

    def load(self):
        p = self.p
        self.trim_s.setValue(p.trim_start)
        self.trim_e.setValue(p.end_time)
        idx = self.preset.findData((p.export.width, p.export.height))
        self.preset.setCurrentIndex(max(0, idx))
        self.fps.setCurrentText(str(p.export.fps))
        self.quality.setCurrentIndex(max(0, self.quality.findData(p.export.crf)))

    def _trim_s(self, v):
        if not self._loading:
            self.p.trim_start = min(max(0.0, v), self.p.end_time - 0.2)
            self.changed()

    def _trim_e(self, v):
        if not self._loading:
            self.p.trim_end = None if v >= self.p.duration else max(v, self.p.trim_start + 0.2)
            self.changed()

    def _preset(self, _):
        if self._loading:
            return
        w, h = self.preset.currentData()
        self.p.export.width, self.p.export.height = w, h
        self.changed()

    def _set_export(self, attr, v):
        if not self._loading:
            setattr(self.p.export, attr, v)
            self.changed()


# ====================================================================== editor page
class EditorPage(QWidget):
    back_requested = Signal()

    def __init__(self):
        super().__init__()
        self.project: Optional[Project] = None
        self.screen: Optional[VideoReader] = None
        self.camera: Optional[VideoReader] = None
        self.cursor_track: list = []
        self.playhead = 0.0
        self.sel_kind, self.sel_index = "", -1
        self._undo: list[Project] = []
        self._redo: list[Project] = []
        self._committed: Optional[Project] = None
        self._pending = False
        self._playing = False
        self._play_t0 = 0.0
        self._play_wall = 0.0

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

        # preview + inspector
        split = QSplitter(Qt.Orientation.Horizontal)
        self.preview = PreviewView()
        self.preview.pressed.connect(self._preview_point)
        self.preview.dragged.connect(self._preview_point)
        split.addWidget(self.preview)
        self.tabs = QTabWidget()
        self.panels = {
            "background": BackgroundPanel(self), "camera": CameraPanel(self), "zoom": ZoomPanel(self),
            "text": TextPanel(self), "export": ExportPanel(self)}
        for key, label in (("background", "Background"), ("camera", "Camera"), ("zoom", "Zoom"),
                           ("text", "Text"), ("export", "Export")):
            self.tabs.addTab(self.panels[key], label)
        self.tabs.currentChanged.connect(lambda _: self.render())
        self.tabs.setMinimumWidth(370)
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 370])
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
        tr.addWidget(_hint("Space: play/pause · Del: delete selected · Ctrl+Z / Ctrl+Y: undo/redo"))
        root.addLayout(tr)

        self.timeline = Timeline()
        self.timeline.seek.connect(self.seek)
        self.timeline.selected.connect(self._on_select)
        self.timeline.changed.connect(self.on_changed)
        self.timeline.add_requested.connect(self.add_item)
        root.addWidget(self.timeline)

        # audio playback + timers
        self.player = None
        if QMediaPlayer is not None:
            try:
                self.player = QMediaPlayer(self)
                self.audio_out = QAudioOutput(self)
                self.player.setAudioOutput(self.audio_out)
            except Exception:
                self.player = None
        self.play_timer = QTimer(self, interval=33, timeout=self._tick)
        self.idle_timer = QTimer(self, singleShot=True, interval=700, timeout=self._commit)
        self.save_timer = QTimer(self, singleShot=True, interval=1000, timeout=self._save)

        for seq, fn in (("Space", self.toggle_play), ("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo),
                        ("Ctrl+Shift+Z", self.redo), ("Delete", self.delete_selected),
                        ("Left", lambda: self.seek(self.playhead - 1 / self._fps())),
                        ("Right", lambda: self.seek(self.playhead + 1 / self._fps()))):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

    # ------------------------------------------------------------ loading
    def load(self, folder: str) -> None:
        self.stop()
        self._close_media()
        self.project = Project.load(folder)
        self.screen = VideoReader(self.project.screen_file)
        if self.project.duration <= 0:
            self.project.duration = self.screen.duration
        self.camera = VideoReader(self.project.camera_file) if self.project.has_camera else None
        self.cursor_track = load_cursor_track(self.project)
        self.title.setText(Path(folder).name)
        if self.player is not None:
            if self.project.has_audio:
                self.player.setSource(QUrl.fromLocalFile(str(self.project.audio_file)))
            else:
                self.player.setSource(QUrl())
        self._undo.clear()
        self._redo.clear()
        self._committed = copy.deepcopy(self.project)
        self.sel_kind, self.sel_index = "", -1
        self.timeline.set_project(self.project)
        self.seek(self.project.trim_start)
        self._refresh_panels()
        self._update_undo_buttons()

    def _close_media(self):
        for r in (self.screen, self.camera):
            if r:
                r.close()
        self.screen = self.camera = None

    def _fps(self) -> float:
        return self.project.fps if self.project else 30.0

    # ------------------------------------------------------------ rendering
    def render(self) -> None:
        if not self.project or not self.screen:
            return
        t = self.playhead
        s = self.screen.frame_at(t)
        if s is None:
            return
        c = self.camera.frame_at(t) if (self.camera and self.project.camera.visible) else None
        ex = self.project.export
        avail_w = max(160, self.preview.width() - 16)
        avail_h = max(90, self.preview.height() - 16)
        scale = min(avail_w / ex.width, avail_h / ex.height, 1280 / max(ex.width, ex.height))
        w, h = max(2, int(ex.width * scale)) // 2 * 2, max(2, int(ex.height * scale)) // 2 * 2

        # editing a zoom: show the whole screen plus a guide box instead of the zoomed result
        project = self.project
        guide = None
        zoom = self._selected_zoom()
        if zoom is not None and self.tabs.currentWidget() is self.panels["zoom"] and not self._playing:
            project = dataclasses.replace(self.project, zooms=[])
            mode = self.project.camera_mode_at(t) if c is not None else "screen_only"
            if mode != "camera_only":
                sx, sy, sw, sh = screen_rect(self.project, mode, s.shape[1], s.shape[0], w, h)
                _, (zx, zy, zw, zh) = zoom_crop(s, zoom.scale, *self._zoom_focus(zoom, t))
                guide = QRectF((sx + zx * sw) / w, (sy + zy * sh) / h, zw * sw / w, zh * sh / h)

        frame = compose_frame(project, s, c, t, w, h, self.cursor_track)
        self.preview.pix = bgr_to_pixmap(frame)
        self.preview.guide = guide
        self.preview.update()
        self.time_lab.setText(f"{fmt_time(t)} / {fmt_time(self.project.duration)}")

    def _zoom_focus(self, z, t):
        if z.follow_cursor and self.cursor_track:
            pos = cursor_at(self.cursor_track, min(max(t, z.start), z.end))
            if pos:
                return pos
        return z.cx, z.cy

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self.render)

    # ------------------------------------------------------------ playback
    def seek(self, t: float) -> None:
        if not self.project:
            return
        self.playhead = min(max(t, 0.0), self.project.duration)
        self.timeline.set_playhead(self.playhead)
        if self._playing:
            self._play_t0, self._play_wall = self.playhead, time.perf_counter()
            if self.player is not None and self.project.has_audio:
                self.player.setPosition(int(self.playhead * 1000))
        self.render()

    def toggle_play(self) -> None:
        if self._playing:
            self.stop()
        else:
            self.play()

    def play(self) -> None:
        if not self.project:
            return
        if self.playhead >= self.project.end_time - 0.05 or self.playhead < self.project.trim_start:
            self.playhead = self.project.trim_start
        self._playing = True
        self._play_t0, self._play_wall = self.playhead, time.perf_counter()
        if self.player is not None and self.project.has_audio:
            self.player.setPosition(int(self.playhead * 1000))
            self.player.play()
        self.play_btn.setText("❚❚")
        self.play_timer.setInterval(int(1000 / self._fps()))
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

    def _tick(self) -> None:
        t = self._play_t0 + (time.perf_counter() - self._play_wall)
        if t >= self.project.end_time:
            self.playhead = self.project.end_time
            self.timeline.set_playhead(self.playhead)
            self.stop()
            return
        self.playhead = t
        self.timeline.set_playhead(t)
        self.render()

    # ------------------------------------------------------------ selection / editing
    def _selected_zoom(self):
        if self.sel_kind == "zoom" and self.project and 0 <= self.sel_index < len(self.project.zooms):
            return self.project.zooms[self.sel_index]
        return None

    def _on_select(self, kind: str, index: int) -> None:
        self.sel_kind, self.sel_index = kind, index
        tab = {"zoom": "zoom", "text": "text", "layout": "camera"}.get(kind)
        if tab:
            self.tabs.setCurrentWidget(self.panels[tab])
        self._refresh_panels()
        self.render()

    def add_item(self, kind: str, t: float) -> None:
        if not self.project:
            return
        if kind == "zoom":
            idx = insert_zoom(self.project, t)
        elif kind == "text":
            idx = insert_text(self.project, t)
        else:
            mode = self.panels["camera"].switch_mode.currentData()
            self.project.layout_changes.append(CameraLayoutChange(t, mode))
            self.project.layout_changes.sort(key=lambda c: c.start)
            idx = next(i for i, c in enumerate(self.project.layout_changes) if c.start == t)
        self.on_changed()
        self.timeline.select(kind, idx)

    def delete_selected(self) -> None:
        if not self.project or not self.sel_kind:
            return
        items = {"zoom": self.project.zooms, "text": self.project.texts,
                 "layout": self.project.layout_changes}[self.sel_kind]
        if 0 <= self.sel_index < len(items):
            del items[self.sel_index]
        self.timeline.select("", -1)
        self.on_changed()

    def _preview_point(self, x: float, y: float) -> None:
        if not self.project:
            return
        if self.sel_kind == "text" and 0 <= self.sel_index < len(self.project.texts):
            ov = self.project.texts[self.sel_index]
            ov.x, ov.y = round(x, 4), round(y, 4)
            self.on_changed()
            return
        z = self._selected_zoom()
        if z is not None and self.screen:
            ex = self.project.export
            s = self.screen
            mode = self.project.camera_mode_at(self.playhead) if self.camera else "screen_only"
            sx, sy, sw, sh = screen_rect(self.project, mode, s.width, s.height, ex.width, ex.height)
            u = (x * ex.width - sx) / sw
            v = (y * ex.height - sy) / sh
            z.cx, z.cy = round(min(max(u, 0), 1), 4), round(min(max(v, 0), 1), 4)
            z.follow_cursor = False
            self.on_changed()

    def on_changed(self) -> None:
        """Called after any edit: re-render, autosave, and record an undo step."""
        if not self.project:
            return
        if not self._pending and self._committed is not None:
            self._undo.append(self._committed)
            self._redo.clear()
            self._pending = True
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
        self.timeline.select("", -1)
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
        default = str(Path(self.project.folder) / f"{Path(self.project.folder).name}.mp4")
        out, _ = QFileDialog.getSaveFileName(self, "Export video", default, "MP4 video (*.mp4)")
        if not out:
            return
        dlg = QProgressDialog("Rendering video…", "Cancel", 0, 1000, self)
        dlg.setWindowTitle("Exporting")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        thread = QThread(self)
        worker = ExportWorker(copy.deepcopy(self.project), out)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(lambda f: dlg.setValue(int(f * 1000)))
        dlg.canceled.connect(worker.cancel.set)

        def finish(msg: str, ok: bool):
            dlg.reset()
            thread.quit()
            thread.wait()
            if ok:
                box = QMessageBox(self)
                box.setWindowTitle("Export complete")
                box.setText(f"Saved to:\n{msg}")
                show = box.addButton("Show in folder", QMessageBox.ButtonRole.ActionRole)
                box.addButton(QMessageBox.StandardButton.Ok)
                box.exec()
                if box.clickedButton() is show:
                    _reveal(msg)
            elif msg:
                QMessageBox.critical(self, "Export failed", msg)

        worker.done.connect(lambda p: finish(p, True))
        worker.failed.connect(lambda m: finish(m, False))
        self._export_refs = (thread, worker)  # keep alive
        thread.start()

    def _back(self) -> None:
        self.stop()
        self._save()
        self.back_requested.emit()

    def shutdown(self) -> None:
        self.stop()
        self._save()
        self._close_media()


def _reveal(path: str) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", str(Path(path).parent)])

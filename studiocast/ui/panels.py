"""Inspector panels for the editor sidebar."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox,
                               QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget)

from ..editor import ai
from ..editor.project import WALLPAPERS, Project, Word
from .common import fmt_time

if TYPE_CHECKING:
    from .editor_page import EditorPage

LAYOUT_MODES = [("overlay", "Camera bubble"), ("side", "Side by side"),
                ("camera_only", "Camera only"), ("screen_only", "Screen only")]
EXPORT_PRESETS = [("1080p  ·  16:9", 1920, 1080), ("720p  ·  16:9", 1280, 720), ("4K  ·  16:9", 3840, 2160),
                  ("Vertical  ·  9:16", 1080, 1920), ("Square  ·  1:1", 1080, 1080), ("Classic  ·  4:3", 1440, 1080)]
ANNO_BUTTONS = [("arrow", "➜ Arrow"), ("rect", "▢ Box"), ("ellipse", "◯ Circle"), ("callout", "💬 Callout"),
                ("spotlight", "🔦 Spotlight"), ("blur", "💧 Blur"), ("pixelate", "▦ Pixelate"),
                ("highlight", "🖍 Highlight")]
ANNO_COLORS = {"highlight": "#ffd60a", "callout": "#ffffff", "spotlight": "#000000"}


# ====================================================================== widgets
def slider(lo: int, hi: int, val: int = 0) -> QSlider:
    s = QSlider(Qt.Orientation.Horizontal)
    s.setRange(lo, hi)
    s.setValue(val)
    return s


def section(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("section")
    return lab


def hint(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("subtitle")
    lab.setWordWrap(True)
    return lab


def combo(items: list[tuple]) -> QComboBox:
    c = QComboBox()
    for data, label in items:
        c.addItem(label, data)
    return c


def secs() -> QDoubleSpinBox:
    return QDoubleSpinBox(decimals=2, singleStep=0.1, suffix=" s", maximum=1e6)


class ColorButton(QPushButton):
    color_changed = Signal(str)

    def __init__(self, text: str = "Color"):
        super().__init__(text)
        self._color = "#ffffff"
        self.clicked.connect(self._pick)

    def color(self) -> str:
        return self._color

    def set_color(self, c: str) -> None:
        self._color = c
        self.setStyleSheet(f"border-left: 16px solid {c};")

    def _pick(self):
        c = QColorDialog.getColor(QColor(self._color), self, self.text())
        if c.isValid():
            self.set_color(c.name())
            self.color_changed.emit(c.name())


# ====================================================================== base
class Panel(QScrollArea):
    title = ""

    def __init__(self, editor: "EditorPage"):
        super().__init__()
        self.editor = editor
        self.setWidgetResizable(True)
        inner = QWidget()
        self.lay = QVBoxLayout(inner)
        self.lay.setContentsMargins(14, 10, 14, 14)
        self.lay.setSpacing(7)
        self.setWidget(inner)
        self._loading = False
        self._bindings: list[tuple[QWidget, Callable, str, float]] = []

    @property
    def p(self) -> Project:
        return self.editor.project

    def changed(self):
        if not self._loading:
            self.editor.on_changed()

    # ---- bindings: widget <-> attribute of target() -----------------------
    def bind(self, w: QWidget, attr: str, target: Optional[Callable] = None, scale: float = 1.0) -> QWidget:
        target = target or (lambda: self.p)

        def apply(value):
            obj = target()
            if self._loading or obj is None:
                return
            if isinstance(w, QSlider):
                value = value / scale if scale != 1.0 else int(value)
            setattr(obj, attr, value)
            self.changed()

        if isinstance(w, QCheckBox):
            w.toggled.connect(apply)
        elif isinstance(w, QSlider):
            w.valueChanged.connect(apply)
        elif isinstance(w, QComboBox):
            w.currentIndexChanged.connect(lambda _: apply(w.currentData()))
        elif isinstance(w, QDoubleSpinBox):
            w.valueChanged.connect(apply)
        elif isinstance(w, QLineEdit):
            w.textChanged.connect(apply)
        elif isinstance(w, ColorButton):
            w.color_changed.connect(apply)
        self._bindings.append((w, target, attr, scale))
        return w

    def refresh(self):
        self._loading = True
        try:
            for w, target, attr, scale in self._bindings:
                obj = target()
                if obj is None:
                    continue
                v = getattr(obj, attr)
                w.blockSignals(True)
                if isinstance(w, QCheckBox):
                    w.setChecked(bool(v))
                elif isinstance(w, QSlider):
                    w.setValue(int(round(v * scale)))
                elif isinstance(w, QComboBox):
                    w.setCurrentIndex(max(0, w.findData(v)))
                elif isinstance(w, QDoubleSpinBox):
                    w.setValue(float(v))
                elif isinstance(w, QLineEdit):
                    if w.text() != v:
                        w.setText(v)
                elif isinstance(w, ColorButton):
                    w.set_color(v)
                w.blockSignals(False)
            self.load()
        finally:
            self._loading = False

    def load(self):
        """Extra refresh logic for subclasses."""

    def form(self) -> QFormLayout:
        f = QFormLayout()
        f.setContentsMargins(0, 0, 0, 0)
        self.lay.addLayout(f)
        return f

    def selected(self, kind: str):
        e = self.editor
        if e.sel_kind == kind and self.p is not None:
            from .timeline import items_of
            items = items_of(self.p, kind)
            if 0 <= e.sel_index < len(items):
                return items[e.sel_index]
        return None


# ====================================================================== background
class BackgroundPanel(Panel):
    title = "Background"

    def __init__(self, editor):
        super().__init__(editor)
        self.lay.addWidget(section("Wallpaper"))
        grid = QGridLayout()
        grid.setSpacing(6)
        for i, (name, (kind, colors)) in enumerate(WALLPAPERS.items()):
            b = QPushButton()
            b.setFixedHeight(44)
            b.setToolTip(name)
            css = (f"qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 {colors[0]}, stop:1 {colors[1]})"
                   if kind == "gradient" else colors[0])
            b.setStyleSheet(f"background:{css}; border:2px solid #2c2c35; border-radius:8px;")
            b.clicked.connect(lambda _=False, k=kind, c=colors: self._preset(k, c))
            grid.addWidget(b, i // 4, i % 4)
        self.lay.addLayout(grid)
        bg = lambda: self.p.background  # noqa: E731
        f = self.form()
        f.addRow("Type", self.bind(combo([("solid", "Solid"), ("gradient", "Gradient"), ("image", "Image")]),
                                   "kind", bg))
        row = QHBoxLayout()
        row.addWidget(self.bind(ColorButton("Color 1"), "color1", bg))
        row.addWidget(self.bind(ColorButton("Color 2"), "color2", bg))
        img = QPushButton("Image…")
        img.clicked.connect(self._image)
        row.addWidget(img)
        self.lay.addLayout(row)
        self.lay.addWidget(section("Frame"))
        f = self.form()
        f.addRow("Padding", self.bind(slider(0, 25), "padding", bg, 100))
        f.addRow("Corners", self.bind(slider(0, 60), "corner_radius", bg))
        self.lay.addWidget(self.bind(QCheckBox("Drop shadow"), "shadow", bg))
        self.lay.addStretch(1)

    def _preset(self, kind, colors):
        b = self.p.background
        b.kind, b.color1, b.color2 = kind, colors[0], colors[-1]
        self.changed()

    def _image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose wallpaper", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if path:
            self.p.background.image_path, self.p.background.kind = path, "image"
            self.changed()


# ====================================================================== camera
class CameraPanel(Panel):
    title = "Camera"

    def __init__(self, editor):
        super().__init__(editor)
        cam = lambda: self.p.camera  # noqa: E731
        dyn = lambda: self.p.dynamic  # noqa: E731
        self.no_cam = hint("This recording has no camera track.")
        self.lay.addWidget(self.no_cam)
        self.lay.addWidget(self.bind(QCheckBox("Show camera"), "visible", cam))
        f = self.form()
        f.addRow("Layout", self.bind(combo(LAYOUT_MODES), "mode", cam))
        self.lay.addWidget(section("Bubble"))
        grid = QGridLayout()
        self.pos_btns = {}
        for i, pos in enumerate(["top-left", "top-right", "bottom-left", "bottom-right"]):
            b = QPushButton(pos.replace("-", " ").title())
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, p=pos: self._set_pos(p))
            grid.addWidget(b, i // 2, i % 2)
            self.pos_btns[pos] = b
        self.lay.addLayout(grid)
        f = self.form()
        f.addRow("Size", self.bind(slider(10, 45), "size", cam, 100))
        f.addRow("Shape", self.bind(combo([("circle", "Circle"), ("rounded", "Rounded"), ("square", "Square")]),
                                    "shape", cam))
        self.lay.addWidget(self.bind(QCheckBox("Mirror camera"), "mirror", cam))
        self.lay.addWidget(self.bind(QCheckBox("White border"), "border", cam))

        self.lay.addWidget(section("Background (no green screen needed)"))
        f = self.form()
        f.addRow("Effect", self.bind(combo([("none", "Original"), ("blur", "Blur"), ("color", "Color"),
                                            ("image", "Image")]), "bg_effect", cam))
        f.addRow("Blur", self.bind(slider(5, 60), "bg_blur", cam))
        row = QHBoxLayout()
        row.addWidget(self.bind(ColorButton("Color"), "bg_color", cam))
        img = QPushButton("Image…")
        img.clicked.connect(self._bg_image)
        row.addWidget(img)
        self.lay.addLayout(row)
        self.mask_status = hint("")
        self.lay.addWidget(self.mask_status)
        self.process_btn = QPushButton("Process background (AI person detection)")
        self.process_btn.clicked.connect(self.editor.process_background)
        self.lay.addWidget(self.process_btn)

        self.lay.addWidget(section("Dynamic layout"))
        self.lay.addWidget(self.bind(QCheckBox("Bubble moves out of the cursor's way"), "avoid_cursor", dyn))
        self.lay.addWidget(self.bind(QCheckBox("Shrink bubble while zoomed in"), "shrink_on_zoom", dyn))
        f = self.form()
        intro, outro, trans = secs(), secs(), secs()
        intro.setMaximum(30)
        outro.setMaximum(30)
        trans.setMaximum(2)
        f.addRow("Camera intro", self.bind(intro, "intro_camera", dyn))
        f.addRow("Camera outro", self.bind(outro, "outro_camera", dyn))
        f.addRow("Transition", self.bind(trans, "transition", dyn))

        self.lay.addWidget(section("Layout switches"))
        self.lay.addWidget(hint("Change the layout part-way through, e.g. camera only for the intro, "
                                "then the bubble. Layouts cross-fade."))
        row = QHBoxLayout()
        self.switch_mode = combo(LAYOUT_MODES)
        add = QPushButton("Add at playhead")
        add.clicked.connect(lambda: self.editor.add_item("layout", self.editor.playhead))
        row.addWidget(self.switch_mode, 1)
        row.addWidget(add)
        self.lay.addLayout(row)
        self.switches = QListWidget()
        self.switches.setMaximumHeight(110)
        self.switches.currentRowChanged.connect(
            lambda r: (not self._loading and r >= 0) and self.editor.select("layout", r))
        self.lay.addWidget(self.switches)
        rm = QPushButton("Remove selected switch")
        rm.setObjectName("danger")
        rm.clicked.connect(self.editor.delete_selected)
        self.lay.addWidget(rm)
        self.lay.addStretch(1)

    def load(self):
        c = self.p.camera
        self.no_cam.setVisible(not self.p.has_camera)
        for pos, b in self.pos_btns.items():
            b.setChecked(pos == c.position)
        has_mask = self.p.camera_mask_file.exists()
        if c.bg_effect == "none":
            self.mask_status.setText("Blur or replace your webcam background in post-production.")
        elif has_mask:
            self.mask_status.setText("✓ Background processed.")
        else:
            self.mask_status.setText("⚠ Click “Process background” once to detect you in the webcam video.")
        self.process_btn.setText("Re-process background" if has_mask else "Process background (AI person detection)")
        self.process_btn.setEnabled(self.p.has_camera)
        self.switches.clear()
        names = dict(LAYOUT_MODES)
        for ch in self.p.layout_changes:
            self.switches.addItem(f"{fmt_time(ch.start)}  →  {names.get(ch.mode, ch.mode)}")
        if self.editor.sel_kind == "layout":
            self.switches.setCurrentRow(self.editor.sel_index)

    def _set_pos(self, pos):
        self.p.camera.position = pos
        if self.p.camera.mode != "overlay":
            self.p.camera.mode = "overlay"
        self.changed()

    def _bg_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Background image", "", "Images (*.png *.jpg *.jpeg *.webp)")
        if path:
            self.p.camera.bg_image, self.p.camera.bg_effect = path, "image"
            self.changed()


# ====================================================================== cursor & keys
class CursorPanel(Panel):
    title = "Cursor & Keys"

    def __init__(self, editor):
        super().__init__(editor)
        cur = lambda: self.p.cursor  # noqa: E731
        ks = lambda: self.p.keystrokes  # noqa: E731
        self.no_data = hint("No cursor data was recorded for this video (cursor tracking works on Windows).")
        self.lay.addWidget(self.no_data)
        self.lay.addWidget(section("Cursor"))
        f = self.form()
        f.addRow("Style", self.bind(combo([("arrow", "Arrow"), ("dot", "Dot"), ("hidden", "Hidden")]), "style", cur))
        f.addRow("Size", self.bind(slider(50, 300), "size", cur, 100))
        f.addRow("Smoothing", self.bind(slider(0, 100), "smoothing", cur, 100))
        self.lay.addWidget(self.bind(QCheckBox("Hide when not moving"), "hide_idle", cur))
        self.lay.addWidget(section("Effects"))
        f = self.form()
        f.addRow("Highlight", self.bind(combo([("none", "None"), ("halo", "Halo"), ("ring", "Ring")]), "highlight", cur))
        f.addRow("Clicks", self.bind(combo([("none", "No effect"), ("ripple", "Ripple")]), "click_effect", cur))
        f.addRow("Color", self.bind(ColorButton("Highlight color"), "highlight_color", cur))

        self.lay.addWidget(section("Keyboard shortcuts"))
        self.keys_info = hint("")
        self.lay.addWidget(self.keys_info)
        self.lay.addWidget(self.bind(QCheckBox("Show shortcuts on screen"), "show", ks))
        f = self.form()
        f.addRow("Position", self.bind(combo([("bottom", "Bottom"), ("top", "Top")]), "position", ks))
        f.addRow("Size", self.bind(slider(20, 80), "size", ks))
        self.lay.addStretch(1)

    def load(self):
        ctx = self.editor.ctx
        self.no_data.setVisible(not (ctx and ctx.has_cursor))
        n = len(ctx.shortcuts) if ctx else 0
        self.keys_info.setText(f"{n} shortcut(s) recorded, e.g. {ctx.shortcuts[0][1]}." if n else
                               "No keyboard shortcuts were recorded in this video.")


# ====================================================================== zoom & 3D
class ZoomPanel(Panel):
    title = "Zoom & 3D"

    def __init__(self, editor):
        super().__init__(editor)
        self.lay.addWidget(section("Automatic zoom"))
        self.lay.addWidget(hint("Zooms in on clicks and typing, then pans smoothly with your cursor. "
                                "No keyframes needed."))
        self.auto_clicks = QCheckBox("Clicks")
        self.auto_clicks.setChecked(True)
        self.auto_typing = QCheckBox("Typing")
        self.auto_typing.setChecked(True)
        row = QHBoxLayout()
        row.addWidget(self.auto_clicks)
        row.addWidget(self.auto_typing)
        row.addStretch(1)
        self.lay.addLayout(row)
        f = self.form()
        self.auto_scale = slider(120, 300, 180)
        f.addRow("Depth", self.auto_scale)
        auto = QPushButton("✨  Apply auto zoom")
        auto.setObjectName("primary")
        auto.clicked.connect(self._auto)
        self.lay.addWidget(auto)

        self.lay.addWidget(section("Manual zoom"))
        add = QPushButton("+  Add zoom at playhead")
        add.clicked.connect(lambda: self.editor.add_item("zoom", self.editor.playhead))
        self.lay.addWidget(add)
        self.lay.addWidget(hint("Select a zoom, then click on the preview to choose what to zoom into."))
        self.box = QWidget()
        f = QFormLayout(self.box)
        f.setContentsMargins(0, 4, 0, 0)
        z = lambda: self.selected("zoom")  # noqa: E731
        f.addRow("Zoom", self.bind(slider(110, 400), "scale", z, 100))
        f.addRow("", self.bind(QCheckBox("Follow cursor (smooth pan)"), "follow_cursor", z))
        f.addRow("Start", self.bind(secs(), "start", z))
        f.addRow("End", self.bind(secs(), "end", z))
        rm = QPushButton("Delete zoom")
        rm.setObjectName("danger")
        rm.clicked.connect(self.editor.delete_selected)
        f.addRow(rm)
        self.lay.addWidget(self.box)

        m = lambda: self.p.motion  # noqa: E731
        self.lay.addWidget(section("3D motion"))
        self.lay.addWidget(hint("Cinematic tilt and perspective that follows your cursor."))
        self.lay.addWidget(self.bind(QCheckBox("Enable 3D motion"), "enabled", m))
        f = self.form()
        f.addRow("Intensity", self.bind(slider(0, 100), "intensity", m, 100))
        f.addRow("", self.bind(QCheckBox("Follow cursor"), "follow_cursor", m))
        f.addRow("Fixed tilt ↔", self.bind(slider(-100, 100), "tilt_x", m, 100))
        f.addRow("Fixed tilt ↕", self.bind(slider(-100, 100), "tilt_y", m, 100))
        self.lay.addStretch(1)

    def load(self):
        self.box.setVisible(self.selected("zoom") is not None)

    def _auto(self):
        segs = ai.auto_zoom(self.p, scale=self.auto_scale.value() / 100, use_clicks=self.auto_clicks.isChecked(),
                            use_typing=self.auto_typing.isChecked())
        if not segs:
            QMessageBox.information(self, "Auto zoom", "No clicks or typing were recorded in this video "
                                    "(recorded automatically on Windows).")
            return
        manual = [z for z in self.p.zooms if not z.reason]
        self.p.zooms = sorted(manual + segs, key=lambda z: z.start)
        self.editor.select("", -1)
        self.changed()


# ====================================================================== annotations
class AnnotatePanel(Panel):
    title = "Annotate"

    def __init__(self, editor):
        super().__init__(editor)
        self.lay.addWidget(hint("Add an element, then drag on the preview to draw it. Elements stick to the "
                                "screen content when zooming, and can be stacked."))
        grid = QGridLayout()
        for i, (kind, label) in enumerate(ANNO_BUTTONS):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, k=kind: self.editor.add_annotation(k))
            grid.addWidget(b, i // 2, i % 2)
        self.lay.addLayout(grid)
        self.box = QWidget()
        f = QFormLayout(self.box)
        f.setContentsMargins(0, 8, 0, 0)
        a = lambda: self.selected("anno")  # noqa: E731
        f.addRow(section("Selected element"))
        f.addRow("Type", self.bind(combo([(k, lab) for k, lab in ANNO_BUTTONS]), "kind", a))
        self.text = self.bind(QLineEdit(), "text", a)
        f.addRow("Text", self.text)
        f.addRow("Color", self.bind(ColorButton("Color"), "color", a))
        f.addRow("Thickness", self.bind(slider(1, 24), "thickness", a))
        f.addRow("Strength", self.bind(slider(0, 100), "strength", a, 100))
        f.addRow("Start", self.bind(secs(), "start", a))
        f.addRow("End", self.bind(secs(), "end", a))
        row = QHBoxLayout()
        dup = QPushButton("Duplicate")
        dup.clicked.connect(self._duplicate)
        rm = QPushButton("Delete")
        rm.setObjectName("danger")
        rm.clicked.connect(self.editor.delete_selected)
        row.addWidget(dup)
        row.addWidget(rm)
        f.addRow(row)
        self.lay.addWidget(self.box)
        self.lay.addStretch(1)

    def load(self):
        a = self.selected("anno")
        self.box.setVisible(a is not None)

    def _duplicate(self):
        import copy
        a = self.selected("anno")
        if a:
            b = copy.deepcopy(a)
            b.x0, b.x1, b.y0, b.y1 = b.x0 + 0.03, b.x1 + 0.03, b.y0 + 0.03, b.y1 + 0.03
            self.p.annotations.append(b)
            self.editor.select("anno", len(self.p.annotations) - 1)
            self.changed()


# ====================================================================== text
class TextPanel(Panel):
    title = "Text"

    def __init__(self, editor):
        super().__init__(editor)
        add = QPushButton("+  Add title at playhead")
        add.setObjectName("primary")
        add.clicked.connect(lambda: self.editor.add_item("text", self.editor.playhead))
        self.lay.addWidget(add)
        self.lay.addWidget(hint("With a title selected, click or drag on the preview to move it."))
        self.box = QWidget()
        f = QFormLayout(self.box)
        f.setContentsMargins(0, 8, 0, 0)
        t = lambda: self.selected("text")  # noqa: E731
        f.addRow("Text", self.bind(QLineEdit(), "text", t))
        f.addRow("Size", self.bind(slider(16, 160), "size", t))
        f.addRow("Color", self.bind(ColorButton("Text color"), "color", t))
        f.addRow("", self.bind(QCheckBox("Dark pill behind text"), "background", t))
        f.addRow("Start", self.bind(secs(), "start", t))
        f.addRow("End", self.bind(secs(), "end", t))
        rm = QPushButton("Delete title")
        rm.setObjectName("danger")
        rm.clicked.connect(self.editor.delete_selected)
        f.addRow(rm)
        self.lay.addWidget(self.box)
        self.lay.addStretch(1)

    def load(self):
        self.box.setVisible(self.selected("text") is not None)


# ====================================================================== captions
class CaptionsPanel(Panel):
    title = "Captions"

    def __init__(self, editor):
        super().__init__(editor)
        cs = lambda: self.p.caption_style  # noqa: E731
        self.lay.addWidget(hint("Automatic subtitles with speech recognition in 99 languages "
                                "(Whisper, runs on your PC; the model downloads on first use)."))
        f = self.form()
        f.addRow("Language", self.bind(combo(list(ai.LANGUAGES.items())), "language", cs))
        f.addRow("Accuracy", self.bind(combo([("tiny", "Fastest (tiny)"), ("base", "Fast (base)"),
                                              ("small", "Balanced (small)"), ("medium", "Accurate (medium)"),
                                              ("large-v3", "Best (large-v3)")]), "model", cs))
        gen = QPushButton("✨  Generate captions")
        gen.setObjectName("primary")
        gen.clicked.connect(self.editor.generate_captions)
        self.lay.addWidget(gen)
        self.status = hint("")
        self.lay.addWidget(self.status)

        self.lay.addWidget(section("Style"))
        self.lay.addWidget(self.bind(QCheckBox("Show captions"), "show", cs))
        f = self.form()
        f.addRow("Style", self.bind(combo([("pill", "Dark box"), ("outline", "Outlined text")]), "style", cs))
        f.addRow("Size", self.bind(slider(20, 100), "size", cs))
        f.addRow("Position", self.bind(slider(5, 95), "y", cs, 100))
        f.addRow("", self.bind(QCheckBox("Highlight the spoken word"), "highlight_words", cs))
        f.addRow("Highlight", self.bind(ColorButton("Highlight color"), "highlight_color", cs))

        self.lay.addWidget(section("Edit captions"))
        self.list = QListWidget()
        self.list.setMinimumHeight(160)
        self.list.currentRowChanged.connect(self._row)
        self.lay.addWidget(self.list)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Select a caption to fix its text")
        self.edit.editingFinished.connect(self._edit)
        self.lay.addWidget(self.edit)
        row = QHBoxLayout()
        rm = QPushButton("Delete caption")
        rm.setObjectName("danger")
        rm.clicked.connect(self.editor.delete_selected)
        srt = QPushButton("Save .srt…")
        srt.clicked.connect(self._srt)
        row.addWidget(rm)
        row.addWidget(srt)
        self.lay.addLayout(row)
        self.lay.addStretch(1)

    def load(self):
        caps = self.p.captions
        tr = ai.load_transcript(self.p)
        lang = ai.LANGUAGES.get(tr["language"], tr["language"]) if tr else None
        n = f"{len(caps)} caption{'s' if len(caps) != 1 else ''}"
        self.status.setText(f"{n} · language: {lang}" if caps and lang else
                            (n if caps else "No captions yet."))
        self.list.blockSignals(True)
        self.list.clear()
        for c in caps:
            self.list.addItem(f"{fmt_time(c.start)}   {c.text}")
        if self.editor.sel_kind == "caption":
            self.list.setCurrentRow(self.editor.sel_index)
            cap = self.selected("caption")
            if cap and not self.edit.hasFocus():
                self.edit.setText(cap.text)
        self.list.blockSignals(False)

    def _row(self, r):
        if r >= 0:
            self.editor.select("caption", r)
            self.editor.seek(self.p.captions[r].start + 0.01)

    def _edit(self):
        cap = self.selected("caption")
        text = self.edit.text().strip()
        if cap is None or text == cap.text:
            return
        cap.text = text
        words = text.split()
        if [w.text for w in cap.words] != words:   # re-time words evenly when the wording changes
            n = max(1, len(words))
            step = (cap.end - cap.start) / n
            cap.words = [Word(cap.start + i * step, cap.start + (i + 1) * step, w) for i, w in enumerate(words)]
        self.changed()

    def _srt(self):
        if not self.p.captions:
            return
        default = str(self.p.path / f"{self.p.path.name}.srt")
        out, _ = QFileDialog.getSaveFileName(self, "Save subtitles", default, "SubRip subtitles (*.srt)")
        if out:
            Path(out).write_text(ai.captions_to_srt(self.p.captions, self.editor.timemap), encoding="utf-8")


# ====================================================================== smart cut
class SmartCutPanel(Panel):
    title = "Smart Cut"

    def __init__(self, editor):
        super().__init__(editor)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-size:14px; font-weight:600;")
        self.lay.addWidget(self.summary)

        self.lay.addWidget(section("Awkward pauses"))
        f = self.form()
        self.min_pause = secs()
        self.min_pause.setRange(0.3, 10)
        self.min_pause.setValue(0.8)
        f.addRow("Longer than", self.min_pause)
        self.keep_activity = QCheckBox("Keep pauses where I'm clicking or typing")
        self.keep_activity.setChecked(True)
        self.lay.addWidget(self.keep_activity)
        b = QPushButton("✂  Remove pauses")
        b.clicked.connect(self.editor.remove_pauses)
        self.lay.addWidget(b)

        self.lay.addWidget(section("Filler words"))
        self.lay.addWidget(hint("Finds “um”, “uh”, “euh”, “äh”… with speech recognition and cuts them."))
        b = QPushButton("✂  Remove filler words")
        b.clicked.connect(self.editor.remove_fillers)
        self.lay.addWidget(b)

        self.lay.addWidget(section("Typing"))
        f = self.form()
        self.factor = combo([(2.0, "2×"), (3.0, "3×"), (4.0, "4×"), (8.0, "8×")])
        self.factor.setCurrentIndex(1)
        f.addRow("Speed", self.factor)
        b = QPushButton("⏩  Speed up typing sections")
        b.clicked.connect(self._typing)
        self.lay.addWidget(b)

        self.lay.addWidget(section("Manual"))
        row = QHBoxLayout()
        c = QPushButton("Cut at playhead")
        c.clicked.connect(lambda: self.editor.add_item("cut", self.editor.playhead))
        s = QPushButton("Speed at playhead")
        s.clicked.connect(lambda: self.editor.add_item("speed", self.editor.playhead))
        row.addWidget(c)
        row.addWidget(s)
        self.lay.addLayout(row)
        self.box = QWidget()
        f = QFormLayout(self.box)
        f.setContentsMargins(0, 4, 0, 0)
        sel = lambda: self.selected(self.editor.sel_kind) if self.editor.sel_kind in ("cut", "speed") else None  # noqa
        self.speed_spin = QDoubleSpinBox(decimals=2, singleStep=0.25, minimum=0.25, maximum=16, suffix="×")
        self.bind(self.speed_spin, "speed", lambda: self.selected("speed"))
        self.speed_row_label = QLabel("Speed")
        f.addRow(self.speed_row_label, self.speed_spin)
        f.addRow("Start", self.bind(secs(), "start", sel))
        f.addRow("End", self.bind(secs(), "end", sel))
        rm = QPushButton("Delete")
        rm.setObjectName("danger")
        rm.clicked.connect(self.editor.delete_selected)
        f.addRow(rm)
        self.lay.addWidget(self.box)
        row = QHBoxLayout()
        cc = QPushButton("Clear cuts")
        cc.clicked.connect(lambda: self._clear("cuts"))
        cs = QPushButton("Clear speed changes")
        cs.clicked.connect(lambda: self._clear("speeds"))
        row.addWidget(cc)
        row.addWidget(cs)
        self.lay.addLayout(row)
        self.lay.addStretch(1)

    def load(self):
        tm = self.editor.timemap
        orig = self.p.end_time - self.p.trim_start
        if tm:
            saved = orig - tm.duration
            n_cut = len(self.p.cuts)
            self.summary.setText(f"Length {fmt_time(tm.duration)}  (was {fmt_time(orig)})"
                                 + (f"\n{n_cut} cut(s), {saved:.1f} s shorter" if saved > 0.05 else ""))
        kind = self.editor.sel_kind
        self.box.setVisible(kind in ("cut", "speed") and self.selected(kind) is not None)
        self.speed_spin.setVisible(kind == "speed")
        self.speed_row_label.setVisible(kind == "speed")

    def _typing(self):
        segs = ai.speed_up_typing(self.p, self.factor.currentData())
        if not segs:
            QMessageBox.information(self, "Typing", "No typing was recorded in this video.")
            return
        self.p.speeds = [s for s in self.p.speeds if s.reason != "typing"] + segs
        self.changed()

    def _clear(self, attr):
        setattr(self.p, attr, [])
        self.editor.select("", -1)
        self.changed()


# ====================================================================== audio
class AudioPanel(Panel):
    title = "Audio"

    def __init__(self, editor):
        super().__init__(editor)
        au = lambda: self.p.audio  # noqa: E731
        self.info = hint("")
        self.lay.addWidget(self.info)
        self.lay.addWidget(section("Voice"))
        f = self.form()
        f.addRow("Noise reduction", self.bind(combo([
            ("off", "Off"), ("standard", "Standard (hum, hiss)"), ("ai", "AI noise reduction"),
            ("ai_strong", "AI strong (wind, fans, keyboard)")]), "noise_reduction", au))
        self.lay.addWidget(self.bind(QCheckBox("AI voice enhancement (clear, full, studio sound)"),
                                     "voice_enhance", au))
        self.lay.addWidget(self.bind(QCheckBox("Reduce breaths && mouth noises"), "reduce_breaths", au))
        self.lay.addWidget(self.bind(QCheckBox("Even out loudness (-16 LUFS)"), "normalize", au))
        self.lay.addWidget(section("Mix"))
        f = self.form()
        f.addRow("Microphone", self.bind(slider(0, 200), "mic_volume", au, 100))
        self.sys_slider = self.bind(slider(0, 200), "system_volume", au, 100)
        f.addRow("System sound", self.sys_slider)
        self.preview_btn = QPushButton("▶  Hear the processed audio in preview")
        self.preview_btn.clicked.connect(self.editor.build_audio_preview)
        self.lay.addWidget(self.preview_btn)
        self.status = hint("")
        self.lay.addWidget(self.status)
        self.lay.addStretch(1)

    def load(self):
        p = self.p
        parts = [("✓" if p.has_audio else "✗") + " microphone", ("✓" if p.has_system_audio else "✗") + " system sound"]
        self.info.setText("Tracks: " + ",  ".join(parts))
        self.sys_slider.setEnabled(p.has_system_audio)
        self.status.setText(self.editor.audio_preview_status())


# ====================================================================== export
class ExportPanel(Panel):
    title = "Export"

    def __init__(self, editor):
        super().__init__(editor)
        ex = lambda: self.p.export  # noqa: E731
        self.lay.addWidget(section("Trim"))
        f = self.form()
        self.trim_s, self.trim_e = secs(), secs()
        self.trim_s.valueChanged.connect(self._trim_s)
        self.trim_e.valueChanged.connect(self._trim_e)
        bs, be = QPushButton("⇤ Playhead"), QPushButton("Playhead ⇥")
        bs.clicked.connect(lambda: self.trim_s.setValue(self.editor.playhead))
        be.clicked.connect(lambda: self.trim_e.setValue(self.editor.playhead))
        r1, r2 = QHBoxLayout(), QHBoxLayout()
        r1.addWidget(self.trim_s, 1)
        r1.addWidget(bs)
        r2.addWidget(self.trim_e, 1)
        r2.addWidget(be)
        f.addRow("Start", r1)
        f.addRow("End", r2)

        self.lay.addWidget(section("Output"))
        f = self.form()
        self.preset = QComboBox()
        for name, w, h in EXPORT_PRESETS:
            self.preset.addItem(f"{name}  ({w}×{h})", (w, h))
        self.preset.currentIndexChanged.connect(self._preset)
        self.ftype = self.bind(combo([("mp4", "MP4 video"), ("gif", "Animated GIF"), ("mp3", "MP3 (audio only)")]),
                               "format", ex)
        self.ftype.currentIndexChanged.connect(self._format_changed)
        f.addRow("File type", self.ftype)
        f.addRow("Format", self.preset)
        f.addRow("FPS", self.bind(combo([(30, "30"), (60, "60")]), "fps", ex))
        self.gif_fps = self.bind(combo([(10, "10"), (15, "15"), (20, "20"), (25, "25")]), "gif_fps", ex)
        self.gif_w = self.bind(combo([(480, "480 px"), (640, "640 px"), (960, "960 px"), (1280, "1280 px")]),
                               "gif_width", ex)
        f.addRow("GIF FPS", self.gif_fps)
        f.addRow("GIF width", self.gif_w)
        self._form = f
        f.addRow("Quality", self.bind(combo([(18, "High"), (23, "Balanced"), (28, "Small file")]), "crf", ex))
        self.lay.addWidget(self.bind(QCheckBox("Burn captions into the video"), "burn_captions", ex))
        self.lay.addWidget(self.bind(QCheckBox("Also save captions as .srt"), "write_srt", ex))
        self.length = hint("")
        self.lay.addWidget(self.length)
        self.export_btn = QPushButton("Export MP4")
        self.export_btn.setObjectName("primary")
        self.export_btn.clicked.connect(self.editor.export)
        self.lay.addWidget(self.export_btn)
        self.lay.addStretch(1)

    def _format_changed(self, *_):
        fmt = self.p.export.format if self.p else "mp4"
        gif = fmt == "gif"
        for w in (self.gif_fps, self.gif_w):
            w.setVisible(gif)
            lbl = self._form.labelForField(w)
            if lbl:
                lbl.setVisible(gif)
        self.preset.setEnabled(fmt != "mp3")
        self.export_btn.setText({"mp4": "Export MP4", "gif": "Export GIF", "mp3": "Export MP3"}.get(fmt, "Export"))

    def load(self):
        p = self.p
        for w, v in ((self.trim_s, p.trim_start), (self.trim_e, p.end_time)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.preset.blockSignals(True)
        self.preset.setCurrentIndex(max(0, self.preset.findData((p.export.width, p.export.height))))
        self.preset.blockSignals(False)
        if self.editor.timemap:
            self.length.setText(f"Final length: {fmt_time(self.editor.timemap.duration)}")
        self._format_changed()

    def _trim_s(self, v):
        self.p.trim_start = min(max(0.0, v), self.p.end_time - 0.2)
        self.changed()

    def _trim_e(self, v):
        self.p.trim_end = None if v >= self.p.duration else max(v, self.p.trim_start + 0.2)
        self.changed()

    def _preset(self, _):
        self.p.export.width, self.p.export.height = self.preset.currentData()
        self.changed()


PANELS = [("background", "🎨  Background", BackgroundPanel), ("camera", "📷  Camera", CameraPanel),
          ("cursor", "🖱  Cursor & Keys", CursorPanel), ("zoom", "🔍  Zoom & 3D", ZoomPanel),
          ("annotate", "✏  Annotate", AnnotatePanel), ("text", "T   Titles", TextPanel),
          ("captions", "💬  Captions", CaptionsPanel), ("smartcut", "✂  Smart Cut", SmartCutPanel),
          ("audio", "🎙  Audio", AudioPanel), ("export", "⬆  Export", ExportPanel)]
PANEL_FOR_KIND = {"zoom": "zoom", "text": "text", "layout": "camera", "anno": "annotate", "cut": "smartcut",
                  "speed": "smartcut", "caption": "captions"}

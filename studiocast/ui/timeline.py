"""Timeline: playhead, trim, cuts/speed, zooms, annotations, text, captions, camera layout switches.

Interactions
  * click empty area / ruler          -> seek
  * drag a segment                    -> move it;  drag its edges -> resize
  * double-click an empty row         -> add an item of that row's kind there
  * drag the white handles on Clip    -> trim
  * mouse wheel                       -> scroll;  Ctrl + wheel -> zoom the timeline
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..editor.project import Annotation, Project, Range, SpeedSegment, TextOverlay, ZoomSegment

LABEL_W = 86
RULER_H = 22
ROW_H = 25
EDGE = 6
MIN_LEN = 0.1

# (label, kinds shown in the row, kind created by double-click)
ROWS = [("Clip", [], None), ("Cut / Speed", ["cut", "speed"], "cut"), ("Zoom", ["zoom"], "zoom"),
        ("Annotate", ["anno"], "anno"), ("Text", ["text"], "text"), ("Captions", ["caption"], None),
        ("Camera", ["layout"], "layout")]
ROW_OF = {k: i for i, (_, kinds, _) in enumerate(ROWS) for k in kinds}
ATTR = {"zoom": "zooms", "text": "texts", "layout": "layout_changes", "anno": "annotations",
        "cut": "cuts", "speed": "speeds", "caption": "captions"}
COLORS = {"zoom": "#7c5cff", "text": "#2fa4ff", "layout": "#ffb020", "anno": "#ff5c8a",
          "cut": "#e5484d", "speed": "#f59e0b", "caption": "#14b8a6"}
LAYOUT_NAMES = {"overlay": "Bubble", "side": "Side by side", "camera_only": "Camera", "screen_only": "Screen"}


def items_of(project: Project, kind: str) -> list:
    return getattr(project, ATTR[kind])


class Timeline(QWidget):
    seek = Signal(float)
    selected = Signal(str, int)          # kind ("" for none), index
    changed = Signal()
    add_requested = Signal(str, float)   # kind, time

    def __init__(self) -> None:
        super().__init__()
        self.project: Optional[Project] = None
        self.playhead = 0.0
        self.sel_kind, self.sel_index = "", -1
        self.zoom = 1.0          # horizontal zoom factor
        self.offset = 0.0        # first visible second
        self.clicks: list[float] = []
        self.typing: list[tuple[float, float]] = []
        self._drag = None
        self.setMinimumHeight(RULER_H + ROW_H * len(ROWS) + 8)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    # ---------------------------------------------------------- geometry
    def _visible(self) -> float:
        dur = self.project.duration if self.project and self.project.duration > 0 else 1.0
        return dur / self.zoom

    def _scale(self) -> float:
        return (self.width() - LABEL_W - 12) / self._visible()

    def t2x(self, t: float) -> float:
        return LABEL_W + (t - self.offset) * self._scale()

    def x2t(self, x: float) -> float:
        dur = self.project.duration if self.project else 0.0
        return min(max(self.offset + (x - LABEL_W) / self._scale(), 0.0), dur)

    def _row_y(self, row: int) -> int:
        return RULER_H + row * ROW_H

    def _row_at(self, y: float) -> int:
        return -1 if y < RULER_H else int((y - RULER_H) // ROW_H)

    def _seg_rect(self, kind: str, item) -> QRectF:
        y = self._row_y(ROW_OF[kind]) + 3
        if kind == "layout":
            return QRectF(self.t2x(item.start) - 4, y, 92, ROW_H - 6)
        x0, x1 = self.t2x(item.start), self.t2x(item.end)
        return QRectF(x0, y, max(4.0, x1 - x0), ROW_H - 6)

    # ---------------------------------------------------------- API
    def set_project(self, p: Project) -> None:
        self.project = p
        self.sel_kind, self.sel_index = "", -1
        self.zoom, self.offset = 1.0, 0.0
        self.update()

    def set_markers(self, clicks: list[float], typing: list[tuple[float, float]]) -> None:
        self.clicks, self.typing = clicks, typing
        self.update()

    def set_playhead(self, t: float) -> None:
        self.playhead = t
        vis = self._visible()
        if self.zoom > 1 and not (self.offset <= t <= self.offset + vis):   # follow the playhead
            self.offset = max(0.0, min(t - vis * 0.1, (self.project.duration if self.project else 0) - vis))
        self.update()

    def select(self, kind: str, index: int) -> None:
        self.sel_kind, self.sel_index = kind, index
        self.update()
        self.selected.emit(kind, index)

    # ---------------------------------------------------------- painting
    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#121215"))
        if not self.project:
            return
        pr = self.project
        dur = pr.duration
        f = QFont()
        f.setPointSize(8)
        p.setFont(f)

        # rows
        for i, (name, _, _) in enumerate(ROWS):
            y = self._row_y(i)
            p.fillRect(0, y, self.width(), ROW_H - 1, QColor("#18181d" if i % 2 else "#1b1b21"))
        p.setClipRect(LABEL_W, 0, self.width() - LABEL_W, self.height())

        # ruler
        steps = (0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600)
        step = next((s for s in steps if s * self._scale() > 60), 600)
        t = (int(self.offset / step)) * step
        p.setPen(QColor("#6b6b78"))
        while t <= min(dur, self.offset + self._visible()) + 1e-6:
            x = self.t2x(t)
            p.drawLine(int(x), RULER_H - 6, int(x), RULER_H)
            m, s = divmod(t, 60)
            p.drawText(int(x) + 3, 14, f"{int(m)}:{s:04.1f}" if step < 1 else f"{int(m)}:{int(s):02d}")
            t += step

        # clip with trim, cut shading, click/typing markers
        y = self._row_y(0) + 3
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#3b3b46"))
        p.drawRoundedRect(QRectF(self.t2x(0), y, self.t2x(dur) - self.t2x(0), ROW_H - 6), 4, 4)
        ts, te = pr.trim_start, pr.end_time
        p.setBrush(QColor("#4c8f6a"))
        p.drawRoundedRect(QRectF(self.t2x(ts), y, self.t2x(te) - self.t2x(ts), ROW_H - 6), 4, 4)
        for c in pr.cuts:
            p.fillRect(QRectF(self.t2x(c.start), y, self.t2x(c.end) - self.t2x(c.start), ROW_H - 6),
                       QColor(20, 20, 24, 200))
        p.setBrush(QColor(255, 255, 255, 60))
        for s_, e_ in self.typing:
            p.drawRect(QRectF(self.t2x(s_), y + ROW_H - 11, self.t2x(e_) - self.t2x(s_), 4))
        p.setBrush(QColor("#ffd60a"))
        for c in self.clicks:
            p.drawEllipse(QRectF(self.t2x(c) - 2, y + 2, 4, 4))
        p.setBrush(QColor("white"))
        for tx in (ts, te):
            p.drawRoundedRect(QRectF(self.t2x(tx) - 3, y - 2, 6, ROW_H - 2), 2, 2)

        # segments
        for kind in ATTR:
            for i, it in enumerate(items_of(pr, kind)):
                r = self._seg_rect(kind, it)
                if r.right() < LABEL_W or r.left() > self.width():
                    continue
                c = QColor(COLORS[kind])
                sel = kind == self.sel_kind and i == self.sel_index
                if not sel:
                    c.setAlpha(165)
                p.setBrush(c)
                p.setPen(QPen(QColor("white"), 2) if sel else Qt.PenStyle.NoPen)
                p.drawRoundedRect(r, 4, 4)
                p.setPen(QColor("white"))
                label = self._label(kind, it)
                p.drawText(r.adjusted(5, 0, -3, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                           p.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, max(0, int(r.width()) - 8)))

        # playhead
        x = self.t2x(self.playhead)
        p.setPen(QPen(QColor("#ff3b5c"), 2))
        p.drawLine(int(x), 0, int(x), self.height())
        p.setBrush(QColor("#ff3b5c"))
        p.drawEllipse(QRectF(x - 5, 2, 10, 10))

        # row labels on top
        p.setClipping(False)
        p.fillRect(0, RULER_H, LABEL_W, ROW_H * len(ROWS), QColor("#15151a"))
        p.setPen(QColor("#9a9aa8"))
        for i, (name, _, _) in enumerate(ROWS):
            p.drawText(8, self._row_y(i) + ROW_H // 2 + 4, name)

    @staticmethod
    def _label(kind: str, it) -> str:
        if kind == "zoom":
            tag = {"click": " · click", "typing": " · typing", "mixed": " · auto"}.get(it.reason, "")
            return f"{it.scale:.1f}x" + (" ⌖" if it.follow_cursor else "") + tag
        if kind == "text":
            return it.text
        if kind == "anno":
            return it.text if it.kind == "callout" else it.kind.title()
        if kind == "cut":
            return "✂ " + (it.reason or "cut")
        if kind == "speed":
            return f"{it.speed:g}×" + (f" {it.reason}" if it.reason else "")
        if kind == "caption":
            return it.text
        return LAYOUT_NAMES.get(it.mode, it.mode)

    # ---------------------------------------------------------- mouse
    def _hit(self, pos):
        """(mode, kind, index): mode is move/left/right/trim_start/trim_end."""
        if not self.project or pos.x() < LABEL_W:
            return None
        row = self._row_at(pos.y())
        if row == 0:
            for name, t in (("trim_start", self.project.trim_start), ("trim_end", self.project.end_time)):
                if abs(pos.x() - self.t2x(t)) <= EDGE + 2:
                    return name, "", -1
            return None
        if not (0 <= row < len(ROWS)):
            return None
        for kind in reversed(ROWS[row][1]):
            items = items_of(self.project, kind)
            for i in range(len(items) - 1, -1, -1):   # topmost (last drawn) first
                r = self._seg_rect(kind, items[i])
                if r.adjusted(-2, 0, 2, 0).contains(pos):
                    if kind != "layout" and abs(pos.x() - r.left()) <= EDGE:
                        return "left", kind, i
                    if kind != "layout" and abs(pos.x() - r.right()) <= EDGE:
                        return "right", kind, i
                    return "move", kind, i
        return None

    def mousePressEvent(self, e) -> None:
        if not self.project or e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position()
        hit = self._hit(pos)
        t = self.x2t(pos.x())
        if hit:
            mode, kind, i = hit
            if kind:
                self.select(kind, i)
                it = items_of(self.project, kind)[i]
                self._drag = (mode, kind, i, t, it.start, getattr(it, "end", it.start))
            else:
                self._drag = (mode, "", -1, t, 0, 0)
        else:
            self.select("", -1)
            self._drag = ("seek", "", -1, t, 0, 0)
            self.playhead = t
            self.seek.emit(t)
        self.update()

    def mouseMoveEvent(self, e) -> None:
        pos = e.position()
        if self._drag is None:
            hit = self._hit(pos)
            shape = Qt.CursorShape.ArrowCursor
            if hit and hit[0] in ("left", "right", "trim_start", "trim_end"):
                shape = Qt.CursorShape.SizeHorCursor
            elif hit:
                shape = Qt.CursorShape.OpenHandCursor
            self.setCursor(shape)
            return
        mode, kind, i, grab, s0, e0 = self._drag
        t = self.x2t(pos.x())
        dur = self.project.duration
        if mode == "seek":
            self.playhead = t
            self.seek.emit(t)
        elif mode == "trim_start":
            self.project.trim_start = min(t, self.project.end_time - MIN_LEN)
            self.changed.emit()
        elif mode == "trim_end":
            self.project.trim_end = max(t, self.project.trim_start + MIN_LEN)
            self.changed.emit()
        else:
            it = items_of(self.project, kind)[i]
            d = t - grab
            if mode == "move":
                length = e0 - s0
                it.start = min(max(s0 + d, 0.0), max(0.0, dur - length))
                if kind != "layout":
                    it.end = it.start + length
            elif mode == "left":
                it.start = min(max(s0 + d, 0.0), it.end - MIN_LEN)
            elif mode == "right":
                it.end = max(min(e0 + d, dur), it.start + MIN_LEN)
            self.changed.emit()
        self.update()

    def mouseReleaseEvent(self, e) -> None:
        if self._drag and self._drag[1] == "caption" and self._drag[0] == "move":
            # keep word timings attached to a moved caption
            _, kind, i, _, s0, _ = self._drag
            cap = items_of(self.project, kind)[i]
            d = cap.start - s0
            for w in cap.words:
                w.start += d
                w.end += d
        if self._drag and self._drag[1] == "layout":
            self.project.layout_changes.sort(key=lambda c: c.start)
        self._drag = None

    def mouseDoubleClickEvent(self, e) -> None:
        if not self.project:
            return
        row = self._row_at(e.position().y())
        if self._hit(e.position()) is None and 0 <= row < len(ROWS) and ROWS[row][2]:
            self.add_requested.emit(ROWS[row][2], self.x2t(e.position().x()))

    def wheelEvent(self, e) -> None:
        if not self.project:
            return
        dy = e.angleDelta().y()
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            t_mouse = self.x2t(e.position().x())
            self.zoom = min(200.0, max(1.0, self.zoom * (1.25 if dy > 0 else 0.8)))
            vis = self._visible()
            self.offset = min(max(0.0, t_mouse - (e.position().x() - LABEL_W) / self._scale()),
                              max(0.0, self.project.duration - vis))
        else:
            vis = self._visible()
            self.offset = min(max(0.0, self.offset - dy / 120 * vis * 0.1), max(0.0, self.project.duration - vis))
        self.update()


# ---------------------------------------------------------------- item factories
def new_item(project: Project, kind: str, t: float):
    """Create a sensible default item of `kind` at time t; returns its index."""
    dur = project.duration
    t = min(max(0.0, t), max(0.0, dur - MIN_LEN))
    lst = items_of(project, kind)
    if kind == "zoom":
        item = ZoomSegment(start=t, end=min(dur, t + 2.0))
    elif kind == "text":
        item = TextOverlay(start=t, end=min(dur, t + 3.0))
    elif kind == "anno":
        item = Annotation(start=t, end=min(dur, t + 3.0))
    elif kind == "cut":
        item = Range(start=t, end=min(dur, t + 1.0))
    elif kind == "speed":
        item = SpeedSegment(start=t, end=min(dur, t + 3.0))
    else:
        raise ValueError(kind)
    lst.append(item)
    return len(lst) - 1

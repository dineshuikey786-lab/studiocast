"""Timeline: playhead, trim handles, zoom/text segments and camera layout markers.

Interactions
  * click empty area / ruler         -> seek
  * drag a segment                   -> move it;  drag its edges -> resize
  * double-click empty zoom/text row -> add a segment there
  * drag the trim handles on the clip row to trim start/end
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..editor.project import Project, TextOverlay, ZoomSegment

LABEL_W = 78
RULER_H = 22
ROW_H = 30
ROWS = ["Clip", "Zoom", "Text", "Camera"]
EDGE = 6
MIN_LEN = 0.2

COLORS = {"zoom": QColor("#7c5cff"), "text": QColor("#2fa4ff"), "layout": QColor("#ffb020")}


class Timeline(QWidget):
    seek = Signal(float)
    selected = Signal(str, int)        # kind ("zoom" | "text" | "layout" | ""), index
    changed = Signal()
    add_requested = Signal(str, float)  # kind, time

    def __init__(self) -> None:
        super().__init__()
        self.project: Optional[Project] = None
        self.playhead = 0.0
        self.sel_kind, self.sel_index = "", -1
        self._drag = None  # (mode, kind, index, grab_time, orig_start, orig_end)
        self.setMinimumHeight(RULER_H + ROW_H * len(ROWS) + 10)
        self.setMouseTracking(True)

    # ---------------------------------------------------------- geometry
    def _scale(self) -> float:
        dur = self.project.duration if self.project and self.project.duration > 0 else 1.0
        return (self.width() - LABEL_W - 12) / dur

    def t2x(self, t: float) -> float:
        return LABEL_W + t * self._scale()

    def x2t(self, x: float) -> float:
        dur = self.project.duration if self.project else 0.0
        return min(max((x - LABEL_W) / self._scale(), 0.0), dur)

    def _row_y(self, row: int) -> int:
        return RULER_H + row * ROW_H

    def _row_at(self, y: float) -> int:
        if y < RULER_H:
            return -1
        return int((y - RULER_H) // ROW_H)

    def _items(self, kind: str) -> list:
        if not self.project:
            return []
        return {"zoom": self.project.zooms, "text": self.project.texts,
                "layout": self.project.layout_changes}[kind]

    def _seg_rect(self, kind: str, item) -> QRectF:
        row = {"zoom": 1, "text": 2, "layout": 3}[kind]
        y = self._row_y(row) + 4
        if kind == "layout":
            x = self.t2x(item.start)
            return QRectF(x - 5, y, 92, ROW_H - 8)
        return QRectF(self.t2x(item.start), y, max(4.0, self.t2x(item.end) - self.t2x(item.start)), ROW_H - 8)

    # ---------------------------------------------------------- API
    def set_project(self, p: Project) -> None:
        self.project = p
        self.sel_kind, self.sel_index = "", -1
        self.update()

    def set_playhead(self, t: float) -> None:
        self.playhead = t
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

        # ruler
        step = next(s for s in (0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600) if s * self._scale() > 60 or s == 600)
        t = 0.0
        p.setPen(QColor("#6b6b78"))
        while t <= dur + 1e-6:
            x = self.t2x(t)
            p.drawLine(int(x), RULER_H - 6, int(x), RULER_H)
            m, s = divmod(t, 60)
            label = f"{int(m)}:{s:04.1f}" if step < 1 else f"{int(m)}:{int(s):02d}"
            p.drawText(int(x) + 3, 14, label)
            t += step

        # rows
        for i, name in enumerate(ROWS):
            y = self._row_y(i)
            p.fillRect(0, y, self.width(), ROW_H - 1, QColor("#18181d" if i % 2 else "#1b1b21"))
            p.setPen(QColor("#9a9aa8"))
            p.drawText(10, y + ROW_H // 2 + 4, name)

        # clip + trim
        y = self._row_y(0) + 4
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#3b3b46"))
        p.drawRoundedRect(QRectF(self.t2x(0), y, self.t2x(dur) - self.t2x(0), ROW_H - 8), 5, 5)
        ts, te = pr.trim_start, pr.end_time
        p.setBrush(QColor("#4c8f6a"))
        p.drawRoundedRect(QRectF(self.t2x(ts), y, self.t2x(te) - self.t2x(ts), ROW_H - 8), 5, 5)
        p.setBrush(QColor("white"))
        for tx in (ts, te):
            p.drawRoundedRect(QRectF(self.t2x(tx) - 3, y - 2, 6, ROW_H - 4), 2, 2)

        # segments
        for kind in ("zoom", "text", "layout"):
            for i, it in enumerate(self._items(kind)):
                r = self._seg_rect(kind, it)
                c = QColor(COLORS[kind])
                sel = kind == self.sel_kind and i == self.sel_index
                if not sel:
                    c.setAlpha(170)
                p.setBrush(c)
                p.setPen(QPen(QColor("white"), 2) if sel else Qt.PenStyle.NoPen)
                p.drawRoundedRect(r, 5, 5)
                p.setPen(QColor("white"))
                if kind == "zoom":
                    label = f"{it.scale:.1f}x" + (" ⌖" if it.follow_cursor else "")
                elif kind == "text":
                    label = it.text
                else:
                    label = {"overlay": "Bubble", "side": "Side by side", "camera_only": "Camera",
                             "screen_only": "Screen"}.get(it.mode, it.mode)
                p.drawText(r.adjusted(6, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                           p.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, int(r.width()) - 10))

        # playhead
        x = self.t2x(self.playhead)
        p.setPen(QPen(QColor("#ff3b5c"), 2))
        p.drawLine(int(x), 0, int(x), self.height())
        p.setBrush(QColor("#ff3b5c"))
        p.drawEllipse(QRectF(x - 5, 2, 10, 10))

    # ---------------------------------------------------------- mouse
    def _hit(self, pos):
        """Return (mode, kind, index) under the mouse; mode is move/left/right/trim_start/trim_end."""
        if not self.project:
            return None
        row = self._row_at(pos.y())
        if row == 0:
            for name, t in (("trim_start", self.project.trim_start), ("trim_end", self.project.end_time)):
                if abs(pos.x() - self.t2x(t)) <= EDGE + 2:
                    return name, "", -1
        for kind in ("zoom", "text", "layout"):
            for i, it in enumerate(self._items(kind)):
                r = self._seg_rect(kind, it)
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
                it = self._items(kind)[i]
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
            it = self._items(kind)[i]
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
        self._drag = None

    def mouseDoubleClickEvent(self, e) -> None:
        if not self.project:
            return
        row = self._row_at(e.position().y())
        if self._hit(e.position()) is None and row in (1, 2, 3):
            self.add_requested.emit({1: "zoom", 2: "text", 3: "layout"}[row], self.x2t(e.position().x()))

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.sel_kind:
            del self._items(self.sel_kind)[self.sel_index]
            self.select("", -1)
            self.changed.emit()
        else:
            super().keyPressEvent(e)


# make segments sortable by start for overlap-free insertion helpers
def insert_zoom(project: Project, t: float, length: float = 2.0) -> int:
    t = min(t, max(0.0, project.duration - MIN_LEN))
    z = ZoomSegment(start=t, end=min(project.duration, t + length))
    project.zooms.append(z)
    project.zooms.sort(key=lambda s: s.start)
    return project.zooms.index(z)


def insert_text(project: Project, t: float, length: float = 3.0) -> int:
    t = min(t, max(0.0, project.duration - MIN_LEN))
    ov = TextOverlay(start=t, end=min(project.duration, t + length))
    project.texts.append(ov)
    return len(project.texts) - 1

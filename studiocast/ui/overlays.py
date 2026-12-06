"""Floating windows shown while recording: camera bubble, control bar, countdown."""
from __future__ import annotations

from typing import Optional

import cv2
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from .common import bgr_to_qimage, exclude_from_capture, floating_flags, fmt_time


class _Draggable(QWidget):
    def __init__(self) -> None:
        super().__init__(None, floating_flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._drag: Optional[QPoint] = None

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):
        self._drag = None

    def showEvent(self, e):
        super().showEvent(e)
        exclude_from_capture(self)


class CameraBubble(_Draggable):
    """Loom-style draggable round webcam preview. Scroll wheel resizes it."""

    def __init__(self, camera_source, mirror: bool = True):
        super().__init__()
        self.camera = camera_source
        self.mirror = mirror
        self.diameter = 220
        self.setFixedSize(self.diameter, self.diameter)
        self._img = None
        self._timer = QTimer(self, interval=33, timeout=self._tick)
        self._timer.start()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.move(screen.left() + 40, screen.bottom() - self.diameter - 40)

    def _tick(self):
        f = self.camera.latest if self.camera else None
        if f is None:
            return
        h, w = f.shape[:2]
        side = min(h, w)
        sq = f[(h - side) // 2:(h + side) // 2, (w - side) // 2:(w + side) // 2]
        sq = cv2.resize(sq, (self.diameter, self.diameter))
        if self.mirror:
            sq = cv2.flip(sq, 1)
        self._img = bgr_to_qimage(sq)
        self.update()

    def wheelEvent(self, e):
        self.diameter = max(120, min(480, self.diameter + (20 if e.angleDelta().y() > 0 else -20)))
        self.setFixedSize(self.diameter, self.diameter)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addEllipse(QRectF(2, 2, self.width() - 4, self.height() - 4))
        p.setClipPath(path)
        if self._img is not None:
            p.drawImage(self.rect(), self._img)
        else:
            p.fillRect(self.rect(), QColor("#222"))
        p.setClipping(False)
        p.setPen(QPen(QColor("white"), 3))
        p.drawEllipse(QRectF(2, 2, self.width() - 4, self.height() - 4))

    def stop(self):
        self._timer.stop()
        self.close()


class ControlBar(_Draggable):
    """Floating recording controls: timer, pause/resume, stop, discard."""
    stop_clicked = Signal()
    pause_toggled = Signal(bool)
    discard_clicked = Signal()

    def __init__(self, session, audio_level=None):
        super().__init__()
        self.session = session
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(8)
        self.dot = QLabel("●")
        self.dot.setStyleSheet("color:#ff3b5c; font-size:16px; background:transparent;")
        self.time = QLabel("00:00.0")
        self.time.setStyleSheet("font-size:15px; font-weight:600; background:transparent; min-width:64px;")
        self.level = QLabel()
        self.level.setFixedSize(40, 6)
        self.pause = QPushButton("Pause")
        self.pause.setCheckable(True)
        self.pause.toggled.connect(self._on_pause)
        stop = QPushButton("■ Stop")
        stop.setObjectName("record")
        stop.setStyleSheet("padding:6px 14px; font-size:13px;")
        stop.clicked.connect(self.stop_clicked)
        discard = QPushButton("✕")
        discard.setToolTip("Discard recording")
        discard.clicked.connect(self.discard_clicked)
        for w in (self.dot, self.time, self.level, self.pause, stop, discard):
            lay.addWidget(w)
        self.adjustSize()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.move(screen.center().x() - self.width() // 2, screen.bottom() - self.height() - 30)
        self._timer = QTimer(self, interval=100, timeout=self._tick)
        self._timer.start()
        self._blink = True

    def _on_pause(self, paused: bool):
        self.pause.setText("Resume" if paused else "Pause")
        self.pause_toggled.emit(paused)

    def _tick(self):
        self.time.setText(fmt_time(self.session.elapsed))
        self._blink = not self._blink if self.pause.isChecked() else True
        self.dot.setStyleSheet(f"color:{'#ff3b5c' if self._blink else 'transparent'}; font-size:16px; background:transparent;")
        lvl = min(1.0, self.session.audio.level) if self.session.audio else 0.0
        self.level.setStyleSheet(
            f"background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #38ef7d, stop:{lvl:.2f} #38ef7d, "
            f"stop:{min(1.0, lvl + 0.01):.2f} #383843, stop:1 #383843); border-radius:3px;")

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(22, 22, 26, 235))
        p.setPen(QPen(QColor("#383843"), 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 14, 14)

    def stop(self):
        self._timer.stop()
        self.close()


class Countdown(QWidget):
    """Full-screen 3-2-1 countdown, then emits finished."""
    finished = Signal()

    def __init__(self, seconds: int = 3):
        super().__init__(None, floating_flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.n = seconds
        geo = QGuiApplication.primaryScreen().geometry()
        self.setGeometry(geo.center().x() - 120, geo.center().y() - 120, 240, 240)
        self._timer = QTimer(self, interval=1000, timeout=self._tick)

    def start(self):
        if self.n <= 0:
            self.finished.emit()
            return
        exclude_from_capture(self)
        self.show()
        self._timer.start()

    def _tick(self):
        self.n -= 1
        if self.n <= 0:
            self._timer.stop()
            self.close()
            # give the window manager a moment to remove us before capture begins
            QTimer.singleShot(150, self.finished.emit)
        else:
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(20, 20, 24, 220))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(self.rect().adjusted(10, 10, -10, -10))
        p.setPen(QColor("white"))
        f = QFont()
        f.setPointSize(72)
        f.setBold(True)
        p.setFont(f)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, str(self.n))


# ---------------------------------------------------------------- area selection
def qscreen_for_monitor(mon: dict):
    """The QScreen showing an mss monitor rect (physical pixels), matched by position."""
    best, best_d = QGuiApplication.primaryScreen(), None
    for s in QGuiApplication.screens():
        g, dpr = s.geometry(), s.devicePixelRatio()
        # Qt may report the origin in native or in scaled pixels depending on version / setup
        d = min(abs(g.x() - mon["left"]) + abs(g.y() - mon["top"]),
                abs(g.x() * dpr - mon["left"]) + abs(g.y() * dpr - mon["top"]))
        d += abs(g.width() * dpr - mon["width"]) * 0.01
        if best_d is None or d < best_d:
            best, best_d = s, d
    return best


class AreaSelector(QWidget):
    """Dims one display; drag a rectangle to choose the recording area. Enter/release = done, Esc = cancel.

    Emits `selected` with an absolute rect in physical pixels (mss coordinates)."""
    selected = Signal(dict)
    cancelled = Signal()

    def __init__(self, monitor: dict, initial: Optional[dict] = None):
        super().__init__(None, floating_flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.mon = monitor
        screen = qscreen_for_monitor(monitor)
        self.setGeometry(screen.geometry())
        self.sx = monitor["width"] / max(1, screen.geometry().width())
        self.sy = monitor["height"] / max(1, screen.geometry().height())
        self._a: Optional[QPoint] = None
        self._b: Optional[QPoint] = None
        if initial:
            self._a = QPoint(round((initial["left"] - monitor["left"]) / self.sx),
                             round((initial["top"] - monitor["top"]) / self.sy))
            self._b = self._a + QPoint(round(initial["width"] / self.sx), round(initial["height"] / self.sy))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def start(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def _rect(self):
        from PySide6.QtCore import QRect
        if self._a is None or self._b is None:
            return None
        a, b = self._a, self._b
        return QRect(min(a.x(), b.x()), min(a.y(), b.y()), abs(b.x() - a.x()), abs(b.y() - a.y()))

    def result(self) -> Optional[dict]:
        r = self._rect()
        if r is None or r.width() < 32 or r.height() < 32:
            return None
        return {"left": round(self.mon["left"] + r.x() * self.sx), "top": round(self.mon["top"] + r.y() * self.sy),
                "width": round(r.width() * self.sx), "height": round(r.height() * self.sy)}

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._a = self._b = e.position().toPoint()
            self.update()
        elif e.button() == Qt.MouseButton.RightButton:
            self._cancel()

    def mouseMoveEvent(self, e):
        if self._a is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self._b = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.result():
            self._finish()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self._cancel()
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.result():
            self._finish()

    def _finish(self):
        r = self.result()
        self.close()
        self.selected.emit(r)

    def _cancel(self):
        self.close()
        self.cancelled.emit()

    def paintEvent(self, e):
        from PySide6.QtGui import QRegion
        p = QPainter(self)
        r = self._rect()
        full = QRegion(self.rect())
        p.setClipRegion(full.subtracted(QRegion(r)) if r else full)
        p.fillRect(self.rect(), QColor(0, 0, 0, 120))
        p.setClipping(False)
        if r:
            p.fillRect(r, QColor(255, 255, 255, 1))  # keeps the hole clickable on Windows
            p.setPen(QPen(QColor("#7c5cff"), 2))
            p.drawRect(r)
            res = self.result()
            if res:
                label = f"{res['width']} × {res['height']}"
                p.setPen(QColor("white"))
                p.drawText(r.x() + 6, max(16, r.y() - 6), label)
        p.setPen(QColor("white"))
        f = QFont()
        f.setPointSize(13)
        p.setFont(f)
        p.drawText(self.rect().adjusted(0, 24, 0, 0), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                   "Drag to select the area to record  ·  Esc to cancel")

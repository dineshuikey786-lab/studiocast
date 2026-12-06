"""Shared UI helpers: theme, numpy<->Qt conversion, Windows capture exclusion."""
from __future__ import annotations

import sys

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QWidget

ACCENT = "#7c5cff"

STYLESHEET = f"""
QWidget {{ background: #16161a; color: #e8e8ee; font-family: 'Segoe UI', 'Inter', sans-serif; font-size: 13px; }}
QMainWindow, QStackedWidget {{ background: #16161a; }}
QLabel, QCheckBox {{ background: transparent; }}
QLabel#title {{ font-size: 26px; font-weight: 700; }}
QLabel#subtitle {{ color: #9a9aa8; }}
QLabel#section {{ color: #9a9aa8; font-size: 11px; font-weight: 700; text-transform: uppercase; margin-top: 8px; }}
QFrame#card {{ background: #1f1f25; border: 1px solid #2c2c35; border-radius: 12px; }}
QPushButton {{ background: #2a2a33; border: 1px solid #383843; border-radius: 8px; padding: 7px 14px; }}
QPushButton:hover {{ background: #33333e; }}
QPushButton:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QPushButton:disabled {{ color: #666; }}
QPushButton#primary {{ background: {ACCENT}; border: none; font-weight: 600; }}
QPushButton#primary:hover {{ background: #8f73ff; }}
QPushButton#record {{ background: #ff3b5c; border: none; font-size: 16px; font-weight: 700; padding: 14px; border-radius: 12px; }}
QPushButton#record:hover {{ background: #ff5573; }}
QPushButton#danger {{ background: #3a1f26; border-color: #5a2a35; color: #ff8fa3; }}
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{ background: #24242b; border: 1px solid #383843; border-radius: 6px; padding: 5px 8px; }}
QComboBox QAbstractItemView {{ background: #24242b; selection-background-color: {ACCENT}; }}
QSlider::groove:horizontal {{ height: 4px; background: #383843; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: white; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; padding: 8px 12px; color: #9a9aa8; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: white; border-bottom: 2px solid {ACCENT}; }}
QCheckBox::indicator {{ width: 16px; height: 16px; }}
QListWidget {{ background: #1f1f25; border: 1px solid #2c2c35; border-radius: 8px; }}
QListWidget::item {{ padding: 8px; }}
QListWidget::item:selected {{ background: #2e2a4a; }}
QProgressBar {{ background: #24242b; border: none; border-radius: 4px; height: 8px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QScrollArea {{ border: none; }}
"""


def bgr_to_qimage(frame: np.ndarray) -> QImage:
    frame = np.ascontiguousarray(frame)
    h, w = frame.shape[:2]
    img = QImage(frame.data, w, h, frame.strides[0], QImage.Format.Format_BGR888)
    return img.copy()  # detach from the numpy buffer


def bgr_to_pixmap(frame: np.ndarray) -> QPixmap:
    return QPixmap.fromImage(bgr_to_qimage(frame))


def exclude_from_capture(widget: QWidget) -> None:
    """Hide our own floating windows (camera bubble, controls) from the screen recording.

    The camera is recorded separately and composited in the editor, so it must not
    also appear burned into the screen capture. Requires Windows 10 2004+.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        WDA_EXCLUDEFROMCAPTURE = 0x11
        ctypes.windll.user32.SetWindowDisplayAffinity(int(widget.winId()), WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


def fmt_time(t: float) -> str:
    t = max(0.0, t)
    m, s = divmod(t, 60)
    return f"{int(m):02d}:{s:04.1f}"


def floating_flags() -> Qt.WindowType:
    return Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool

"""Home screen: pick display / camera / microphone, start recording, open past recordings."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QListWidget, QListWidgetItem, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..recorder import devices
from ..recorder.session import SessionOptions


class RecordPage(QWidget):
    record_requested = Signal(object, object, int)   # SessionOptions, camera index or None, countdown secs
    open_requested = Signal(str)                      # project folder
    camera_preview_changed = Signal(object)           # camera index or None

    def __init__(self, output_root: Path):
        super().__init__()
        self.output_root = output_root
        root = QHBoxLayout(self)
        root.setContentsMargins(40, 32, 40, 32)
        root.setSpacing(28)

        # ---------- left: sources
        left = QVBoxLayout()
        title = QLabel("StudioCast")
        title.setObjectName("title")
        sub = QLabel("Record your screen, camera and voice — then make it beautiful.")
        sub.setObjectName("subtitle")
        left.addWidget(title)
        left.addWidget(sub)
        left.addSpacing(12)

        card = QFrame(objectName="card")
        g = QGridLayout(card)
        g.setContentsMargins(20, 18, 20, 18)
        g.setVerticalSpacing(12)

        self.display = QComboBox()
        self.cam_enabled = QCheckBox("Camera")
        self.cam_enabled.setChecked(True)
        self.camera = QComboBox()
        self.mic_enabled = QCheckBox("Microphone")
        self.mic_enabled.setChecked(True)
        self.mic = QComboBox()
        self.fps = QComboBox()
        self.fps.addItems(["30 fps", "60 fps"])
        self.countdown = QSpinBox(suffix=" s", minimum=0, maximum=10, value=3)
        self.system_audio = QCheckBox("Record system sound (what your computer plays)")
        self.system_audio.setChecked(sys.platform == "win32")
        self.keys = QCheckBox("Record keyboard shortcuts && typing activity (no text is stored)")
        self.keys.setChecked(True)

        g.addWidget(QLabel("Display"), 0, 0)
        g.addWidget(self.display, 0, 1)
        g.addWidget(self.cam_enabled, 1, 0)
        g.addWidget(self.camera, 1, 1)
        g.addWidget(self.mic_enabled, 2, 0)
        g.addWidget(self.mic, 2, 1)
        g.addWidget(QLabel("Frame rate"), 3, 0)
        g.addWidget(self.fps, 3, 1)
        g.addWidget(QLabel("Countdown"), 4, 0)
        g.addWidget(self.countdown, 4, 1)
        g.addWidget(self.system_audio, 5, 0, 1, 2)
        g.addWidget(self.keys, 6, 0, 1, 2)
        g.setColumnStretch(1, 1)
        left.addWidget(card)

        refresh = QPushButton("↻ Refresh devices")
        refresh.clicked.connect(self.refresh_devices)
        left.addWidget(refresh, alignment=Qt.AlignmentFlag.AlignLeft)

        self.status = QLabel("")
        self.status.setObjectName("subtitle")
        left.addWidget(self.status)
        left.addStretch(1)

        self.record_btn = QPushButton("●  Start recording")
        self.record_btn.setObjectName("record")
        self.record_btn.clicked.connect(self._start)
        left.addWidget(self.record_btn)
        hint = QLabel("Tip: drag the camera bubble anywhere; scroll on it to resize. "
                      "It is hidden from the screen capture and added back in the editor.")
        hint.setObjectName("subtitle")
        hint.setWordWrap(True)
        left.addWidget(hint)
        root.addLayout(left, 3)

        # ---------- right: library
        right = QVBoxLayout()
        lib_title = QLabel("Recent recordings")
        lib_title.setStyleSheet("font-size:16px; font-weight:600;")
        right.addWidget(lib_title)
        self.library = QListWidget()
        self.library.itemDoubleClicked.connect(lambda it: self.open_requested.emit(it.data(Qt.ItemDataRole.UserRole)))
        right.addWidget(self.library, 1)
        row = QHBoxLayout()
        open_btn = QPushButton("Open in editor")
        open_btn.setObjectName("primary")
        open_btn.clicked.connect(self._open_selected)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row.addWidget(open_btn)
        row.addWidget(browse)
        right.addLayout(row)
        root.addLayout(right, 2)

        self.cam_enabled.toggled.connect(self._camera_changed)
        self.camera.currentIndexChanged.connect(self._camera_changed)
        self.mic_enabled.toggled.connect(self.mic.setEnabled)

        QTimer.singleShot(0, self.refresh_devices)
        self.refresh_library()

    # ------------------------------------------------------------------
    def refresh_devices(self) -> None:
        self.status.setText("Looking for devices…")
        self.repaint()
        self.display.clear()
        for d in devices.list_monitors():
            self.display.addItem(d.name, d.index)
        self.camera.blockSignals(True)
        self.camera.clear()
        cams = devices.list_cameras()
        for d in cams:
            self.camera.addItem(d.name, d.index)
        self.camera.blockSignals(False)
        if not cams:
            self.camera.addItem("No camera found", None)
            self.cam_enabled.setChecked(False)
        self.mic.clear()
        default_mic = devices.default_microphone()
        for d in devices.list_microphones():
            self.mic.addItem(d.name, d.index)
            if d.index == default_mic:
                self.mic.setCurrentIndex(self.mic.count() - 1)
        if self.mic.count() == 0:
            self.mic.addItem("No microphone found", None)
            self.mic_enabled.setChecked(False)
        self.status.setText(f"{self.display.count()} display(s), {len(cams)} camera(s), "
                            f"{self.mic.count() if self.mic.currentData() is not None else 0} microphone(s)")
        self._camera_changed()

    def selected_camera(self):
        return self.camera.currentData() if self.cam_enabled.isChecked() else None

    def _camera_changed(self, *_):
        self.camera.setEnabled(self.cam_enabled.isChecked())
        self.camera_preview_changed.emit(self.selected_camera())

    def _start(self) -> None:
        if self.display.count() == 0:
            self.status.setText("No display found to record.")
            return
        opts = SessionOptions(
            monitor_index=self.display.currentData(),
            microphone=self.mic.currentData(),
            record_audio=self.mic_enabled.isChecked() and self.mic.currentData() is not None,
            fps=60 if self.fps.currentIndex() == 1 else 30,
            record_system_audio=self.system_audio.isChecked(),
            record_keys=self.keys.isChecked(),
            output_root=self.output_root,
        )
        self.record_requested.emit(opts, self.selected_camera(), self.countdown.value())

    # ------------------------------------------------------------------
    def refresh_library(self) -> None:
        self.library.clear()
        if not self.output_root.exists():
            return
        folders = sorted((p for p in self.output_root.iterdir() if (p / "screen.mp4").exists()),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        for f in folders:
            extras = [n for n, fn in (("camera", "camera.mp4"), ("mic", "audio.wav"), ("system sound", "system.wav"))
                      if (f / fn).exists()]
            item = QListWidgetItem(f"{f.name}\n" + ("screen + " + " + ".join(extras) if extras else "screen"))
            item.setData(Qt.ItemDataRole.UserRole, str(f))
            self.library.addItem(item)

    def _open_selected(self) -> None:
        it = self.library.currentItem()
        if it:
            self.open_requested.emit(it.data(Qt.ItemDataRole.UserRole))

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Open recording folder", str(self.output_root))
        if d and (Path(d) / "screen.mp4").exists():
            self.open_requested.emit(d)
        elif d:
            self.status.setText("That folder has no screen.mp4 recording.")

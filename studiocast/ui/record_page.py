"""Home screen: pick display / camera / microphone, start recording, open past recordings."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QListWidget, QListWidgetItem, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..recorder import devices
from ..recorder.session import SessionOptions


CAPTURE_MODES = [("display", "Full display"), ("area", "Custom area"), ("window", "A window"),
                 ("camera", "Camera only")]


def _select_data(combo: QComboBox, value) -> None:
    if value is None:
        return
    i = combo.findData(value)
    if i >= 0:
        combo.setCurrentIndex(i)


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

        self.capture = QComboBox()
        for key, label in CAPTURE_MODES:
            self.capture.addItem(label, key)
        self.display = QComboBox()
        self.area_btn = QPushButton("Select area…")
        self.area_btn.clicked.connect(self._select_area)
        self.area_label = QLabel("")
        self.area_label.setObjectName("subtitle")
        self.win_combo = QComboBox()
        self.region: dict | None = None
        self._selector = None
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

        area_row = QHBoxLayout()
        area_row.setContentsMargins(0, 0, 0, 0)
        area_row.addWidget(self.area_btn)
        area_row.addWidget(self.area_label, 1)
        self.area_box = QWidget()
        self.area_box.setLayout(area_row)
        g.addWidget(QLabel("Record"), 0, 0)
        g.addWidget(self.capture, 0, 1)
        self.display_label = QLabel("Display")
        g.addWidget(self.display_label, 1, 0)
        g.addWidget(self.display, 1, 1)
        self.area_lbl2 = QLabel("Area")
        g.addWidget(self.area_lbl2, 2, 0)
        g.addWidget(self.area_box, 2, 1)
        self.window_label = QLabel("Window")
        g.addWidget(self.window_label, 3, 0)
        g.addWidget(self.win_combo, 3, 1)
        g.addWidget(self.cam_enabled, 4, 0)
        g.addWidget(self.camera, 4, 1)
        g.addWidget(self.mic_enabled, 5, 0)
        g.addWidget(self.mic, 5, 1)
        g.addWidget(QLabel("Frame rate"), 6, 0)
        g.addWidget(self.fps, 6, 1)
        g.addWidget(QLabel("Countdown"), 7, 0)
        g.addWidget(self.countdown, 7, 1)
        g.addWidget(self.system_audio, 8, 0, 1, 2)
        g.addWidget(self.keys, 9, 0, 1, 2)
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
        hint = QLabel("Hotkeys work from any app: Alt+Shift+R start/stop · Alt+Shift+P pause/resume. "
                      "Drag the camera bubble anywhere; scroll on it to resize. "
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
        self.capture.currentIndexChanged.connect(self._capture_changed)
        self.display.currentIndexChanged.connect(self._display_changed)

        self.settings = QSettings("StudioCast", "StudioCast")
        self._restore_settings()
        self._capture_changed()
        QTimer.singleShot(0, self.refresh_devices)
        self.refresh_library()

    # ------------------------------------------------------------------
    def refresh_devices(self) -> None:
        self.status.setText("Looking for devices…")
        self.repaint()
        st = self.settings
        self.display.blockSignals(True)
        self.display.clear()
        for d in devices.list_monitors():
            self.display.addItem(d.name, d.index)
        _select_data(self.display, st.value("display", type=int))
        self.display.blockSignals(False)
        self.refresh_windows()
        self.camera.blockSignals(True)
        self.camera.clear()
        cams = devices.list_cameras()
        for d in cams:
            self.camera.addItem(d.name, d.index)
        _select_data(self.camera, st.value("camera", type=int))
        self.camera.blockSignals(False)
        if not cams:
            self.camera.addItem("No camera found", None)
            self.cam_enabled.setChecked(False)
        self.mic.clear()
        default_mic = devices.default_microphone()
        saved_mic = st.value("microphone_name", "", type=str)
        for d in devices.list_microphones():
            self.mic.addItem(d.name, d.index)
            if d.index == default_mic and not saved_mic:
                self.mic.setCurrentIndex(self.mic.count() - 1)
            if saved_mic and d.name == saved_mic:
                self.mic.setCurrentIndex(self.mic.count() - 1)
        if self.mic.count() == 0:
            self.mic.addItem("No microphone found", None)
            self.mic_enabled.setChecked(False)
        self.status.setText(f"{self.display.count()} display(s), {len(cams)} camera(s), "
                            f"{self.mic.count() if self.mic.currentData() is not None else 0} microphone(s)")
        self._camera_changed()

    def refresh_windows(self) -> None:
        current = self.win_combo.currentText()
        self.win_combo.clear()
        for w in devices.list_windows():
            self.win_combo.addItem(w.title[:80], w.handle)
        if self.win_combo.count() == 0:
            self.win_combo.addItem("No windows found (Windows only)", None)
        i = self.win_combo.findText(current)
        if i >= 0:
            self.win_combo.setCurrentIndex(i)

    def capture_mode(self) -> str:
        return self.capture.currentData()

    def _capture_changed(self, *_):
        mode = self.capture_mode()
        for w in (self.display_label, self.display):
            w.setVisible(mode in ("display", "area"))
        for w in (self.area_lbl2, self.area_box):
            w.setVisible(mode == "area")
        for w in (self.window_label, self.win_combo):
            w.setVisible(mode == "window")
        if mode == "window":
            self.refresh_windows()
        if mode == "camera" and not self.cam_enabled.isChecked() and self.camera.currentData() is not None:
            self.cam_enabled.setChecked(True)
        self._update_area_label()

    def _display_changed(self, *_):
        self.region = None  # an area belongs to one display
        self._update_area_label()

    def _update_area_label(self):
        r = self.region
        self.area_label.setText(f"{r['width']} × {r['height']} at ({r['left']}, {r['top']})" if r
                                else "No area chosen yet")

    def _monitor(self):
        from ..recorder.session import _monitor_rect
        return _monitor_rect(self.display.currentData() or 1)

    def _select_area(self):
        mon = self._monitor()
        if not mon:
            self.status.setText("No display found.")
            return
        from .overlays import AreaSelector
        win = self.window()
        win.showMinimized()

        def done(r):
            self.region = r
            self._update_area_label()
            win.showNormal()
            win.activateWindow()

        def cancelled():
            win.showNormal()

        def open_selector():
            self._selector = AreaSelector(mon, self.region)
            self._selector.selected.connect(done)
            self._selector.cancelled.connect(cancelled)
            self._selector.start()
        QTimer.singleShot(250, open_selector)

    def _restore_settings(self):
        st = self.settings
        _select_data(self.capture, st.value("capture", "display", type=str))
        self.cam_enabled.setChecked(st.value("camera_on", True, type=bool))
        self.mic_enabled.setChecked(st.value("mic_on", True, type=bool))
        self.fps.setCurrentIndex(1 if st.value("fps", 30, type=int) == 60 else 0)
        self.countdown.setValue(st.value("countdown", 3, type=int))
        self.system_audio.setChecked(st.value("system_audio", sys.platform == "win32", type=bool))
        self.keys.setChecked(st.value("keys", True, type=bool))
        r = st.value("region", "", type=str)
        if r:
            try:
                import json
                self.region = json.loads(r)
            except Exception:
                self.region = None

    def _save_settings(self):
        import json
        st = self.settings
        st.setValue("capture", self.capture_mode())
        st.setValue("display", self.display.currentData())
        st.setValue("camera_on", self.cam_enabled.isChecked())
        if self.camera.currentData() is not None:
            st.setValue("camera", self.camera.currentData())
        st.setValue("mic_on", self.mic_enabled.isChecked())
        if self.mic.currentData() is not None:
            st.setValue("microphone_name", self.mic.currentText())
        st.setValue("fps", 60 if self.fps.currentIndex() == 1 else 30)
        st.setValue("countdown", self.countdown.value())
        st.setValue("system_audio", self.system_audio.isChecked())
        st.setValue("keys", self.keys.isChecked())
        st.setValue("region", json.dumps(self.region) if self.region else "")

    def selected_camera(self):
        return self.camera.currentData() if self.cam_enabled.isChecked() else None

    def _camera_changed(self, *_):
        self.camera.setEnabled(self.cam_enabled.isChecked())
        self.camera_preview_changed.emit(self.selected_camera())

    def _start(self) -> None:
        mode = self.capture_mode()
        if mode in ("display", "area") and self.display.count() == 0:
            self.status.setText("No display found to record.")
            return
        if mode == "area" and not self.region:
            self.status.setText("Choose the area to record first.")
            self._select_area()
            return
        if mode == "window" and self.win_combo.currentData() is None:
            self.status.setText("Choose a window to record.")
            return
        if mode == "camera" and self.selected_camera() is None:
            self.status.setText("Camera-only recording needs a camera.")
            return
        self._save_settings()
        opts = SessionOptions(
            monitor_index=self.display.currentData() or 1,
            capture=mode,
            region=self.region if mode == "area" else None,
            window_handle=self.win_combo.currentData() if mode == "window" else None,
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

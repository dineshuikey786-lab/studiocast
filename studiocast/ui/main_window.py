"""Main window: switches between the record page and the editor; drives a recording session."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QMainWindow, QMessageBox, QStackedWidget

from ..recorder.session import CameraSource, RecordingSession, SessionOptions
from .editor_page import EditorPage
from .overlays import CameraBubble, ControlBar, Countdown
from .record_page import RecordPage

OUTPUT_ROOT = Path.home() / "Videos" / "StudioCast"


class _HotkeyBridge(QObject):
    """Moves hotkey callbacks from the listener thread onto the Qt thread."""
    record = Signal()
    pause = Signal()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("StudioCast")
        self.resize(1360, 860)
        OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)

        self.stack = QStackedWidget()
        self.record_page = RecordPage(OUTPUT_ROOT)
        self.editor = EditorPage()
        self.stack.addWidget(self.record_page)
        self.stack.addWidget(self.editor)
        self.setCentralWidget(self.stack)

        self.record_page.record_requested.connect(self.start_countdown)
        self.record_page.open_requested.connect(self.open_editor)
        self.record_page.camera_preview_changed.connect(self.set_camera)
        self.editor.back_requested.connect(self.show_home)

        self.camera: Optional[CameraSource] = None
        self.camera_index: Optional[int] = None
        self.bubble: Optional[CameraBubble] = None
        self.controls: Optional[ControlBar] = None
        self.session: Optional[RecordingSession] = None
        self._countdown: Optional[Countdown] = None

        # global hotkeys: Alt+Shift+R start/stop, Alt+Shift+P pause/resume
        self._bridge = _HotkeyBridge()
        self._bridge.record.connect(self.toggle_recording)
        self._bridge.pause.connect(self.toggle_pause)
        from ..recorder.inputs import GlobalHotkeys
        self.hotkeys = GlobalHotkeys(self._bridge.record.emit, self._bridge.pause.emit)
        self.hotkeys.start()

    # ------------------------------------------------------------ hotkeys
    def toggle_recording(self) -> None:
        if self.session:
            self.stop_recording()
        elif self._countdown is None and self.stack.currentWidget() is self.record_page:
            self.record_page._start()

    def toggle_pause(self) -> None:
        if self.session and self.controls:
            self.controls.pause.toggle()

    # ------------------------------------------------------------ camera
    def set_camera(self, index: Optional[int]) -> None:
        """Keep one webcam stream open while on the record page (for an instant bubble)."""
        if index == self.camera_index and (self.camera is not None) == (index is not None):
            return
        self._close_camera()
        self.camera_index = index
        if index is not None:
            self.camera = CameraSource(index)
            self.camera.start()

    def _close_camera(self) -> None:
        if self.bubble:
            self.bubble.stop()
            self.bubble = None
        if self.camera:
            self.camera.stop()
            self.camera.join(timeout=2)
            self.camera = None
        self.camera_index = None

    # ------------------------------------------------------------ recording
    def start_countdown(self, options: SessionOptions, camera_index, seconds: int) -> None:
        self.set_camera(camera_index)
        if self.camera is not None:
            self.camera.opened.wait(5)
            if self.camera.error:
                QMessageBox.warning(self, "Camera", self.camera.error + "\nRecording without camera.")
                self._close_camera()
        self._options = options
        self.showMinimized()
        if self.camera is not None:
            self.bubble = CameraBubble(self.camera)
            self.bubble.show()
        self._countdown = Countdown(seconds)
        self._countdown.finished.connect(self._begin)
        self._countdown.finished.connect(lambda: setattr(self, "_countdown", None))
        QTimer.singleShot(300, self._countdown.start)  # let the window minimise first

    def _begin(self) -> None:
        try:
            self.session = RecordingSession(self._options, self.camera)
            self.session.start()
        except Exception as e:
            self._teardown_overlays()
            self.showNormal()
            QMessageBox.critical(self, "Could not start recording", str(e))
            return
        self.controls = ControlBar(self.session)
        self.controls.stop_clicked.connect(self.stop_recording)
        self.controls.pause_toggled.connect(lambda p: self.session.pause() if p else self.session.resume())
        self.controls.discard_clicked.connect(self.discard_recording)
        self.controls.show()

    def _teardown_overlays(self) -> None:
        if self.controls:
            self.controls.stop()
            self.controls = None
        if self.bubble:
            self.bubble.stop()
            self.bubble = None

    def stop_recording(self) -> None:
        if not self.session:
            return
        self._teardown_overlays()
        session, self.session = self.session, None
        try:
            project = session.stop()
        except Exception as e:
            self.showNormal()
            QMessageBox.critical(self, "Recording failed", str(e))
            return
        self.showNormal()
        self.activateWindow()
        self.open_editor(project.folder)

    def discard_recording(self) -> None:
        if not self.session:
            return
        if QMessageBox.question(None, "Discard recording", "Throw away this recording?") \
                != QMessageBox.StandardButton.Yes:
            return
        self._teardown_overlays()
        session, self.session = self.session, None
        try:
            session.stop()
        finally:
            shutil.rmtree(session.folder, ignore_errors=True)
        self.showNormal()

    # ------------------------------------------------------------ navigation
    def open_editor(self, folder: str) -> None:
        self._close_camera()  # release the webcam while editing
        try:
            self.editor.load(folder)
        except Exception as e:
            QMessageBox.critical(self, "Could not open recording", str(e))
            return
        self.stack.setCurrentWidget(self.editor)

    def show_home(self) -> None:
        self.record_page.refresh_library()
        self.stack.setCurrentWidget(self.record_page)
        self.set_camera(self.record_page.selected_camera())

    def closeEvent(self, e) -> None:
        if self.session:
            self.stop_recording()
        self.editor.shutdown()
        self._close_camera()
        self.hotkeys.stop()
        super().closeEvent(e)

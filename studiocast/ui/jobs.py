"""Run slow work (export, speech recognition, background removal…) off the UI thread."""
from __future__ import annotations

import threading
import traceback
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import QMessageBox, QProgressDialog, QWidget


class _Worker(QObject):
    progress = Signal(float)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[Callable[[float], None], threading.Event], Any]):
        super().__init__()
        self.fn = fn
        self.cancel = threading.Event()

    def run(self):
        try:
            self.done.emit(self.fn(self.progress.emit, self.cancel))
        except InterruptedError:
            self.failed.emit("")
        except Exception as e:
            traceback.print_exc()
            self.failed.emit(f"{type(e).__name__}: {e}")


_running: list = []  # keep threads alive until they finish


def run_job(parent: QWidget, title: str, label: str,
            fn: Callable[[Callable[[float], None], threading.Event], Any],
            on_done: Optional[Callable[[Any], None]] = None,
            on_error: Optional[Callable[[str], None]] = None) -> None:
    """fn(progress, cancel_event) runs in a worker thread; on_done(result) runs on the UI thread."""
    dlg = QProgressDialog(label, "Cancel", 0, 1000, parent)
    dlg.setWindowTitle(title)
    dlg.setWindowModality(Qt.WindowModality.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.setAutoClose(False)
    dlg.setAutoReset(False)
    dlg.setValue(0)
    thread = QThread(parent)
    worker = _Worker(fn)
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.progress.connect(lambda f: dlg.setValue(int(max(0.0, min(1.0, f)) * 1000)))
    dlg.canceled.connect(worker.cancel.set)
    entry = (thread, worker)
    _running.append(entry)

    def finish():
        dlg.reset()
        dlg.close()
        thread.quit()
        thread.wait()
        if entry in _running:
            _running.remove(entry)

    def ok(result):
        finish()
        if on_done:
            on_done(result)

    def bad(msg: str):
        finish()
        if on_error:
            on_error(msg)
        elif msg:
            QMessageBox.critical(parent, f"{title} failed", msg)

    worker.done.connect(ok)
    worker.failed.connect(bad)
    thread.start()

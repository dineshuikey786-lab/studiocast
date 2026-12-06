"""StudioCast entry point."""
import sys


def main() -> int:
    import os
    # download speech models over plain HTTPS (works behind more firewalls than the Xet protocol)
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    from .recorder.devices import enable_dpi_awareness
    enable_dpi_awareness()  # must happen before Qt creates any window

    from PySide6.QtWidgets import QApplication
    from .ui.common import STYLESHEET
    from .ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("StudioCast")
    app.setStyleSheet(STYLESHEET)
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

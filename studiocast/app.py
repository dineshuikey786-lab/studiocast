"""StudioCast entry point."""
import sys


def main() -> int:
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

"""Entry point: `app-intel-gui`."""

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app_intel.gui.window import MainWindow
from app_intel.settings import load_settings


def main(argv: list[str] | None = None) -> int:
    app = QApplication(sys.argv if argv is None else argv)
    # Resolve data/ relative to the repository, not to wherever the app was launched from.
    settings = load_settings(project_dir=Path(__file__).resolve().parents[3])
    window = MainWindow(settings)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

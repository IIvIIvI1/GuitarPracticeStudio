# Copyright (C) 2026 Dmitriy Makarenko / IIvIIvII1
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).

from __future__ import annotations

import os
import sys
from PySide6.QtWidgets import QApplication

from storage.app_storage import AppStorage
from ui.main_window import MainWindow


def get_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def main() -> None:
    app = QApplication(sys.argv)
    storage = AppStorage(os.path.join(get_base_dir(), "storage"))
    win = MainWindow(storage=storage)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

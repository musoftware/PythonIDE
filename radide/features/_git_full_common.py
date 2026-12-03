"""Small helpers shared by the parts of the Git client (git_full.py)."""
from __future__ import annotations

import re
from PyQt6.QtWidgets import QApplication, QMessageBox, QToolButton
from PyQt6.QtCore import Qt


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


LANE_COLORS = ["#2F72D6", "#D13438", "#2E9E4F", "#C27C0E", "#8E44AD", "#0F9DB3", "#C2185B", "#6D8B00"]


ROW_H = 22


LANE_W = 14


def clean(text: str) -> str:
    return ANSI.sub("", text or "").strip()


class Busy:
    def __enter__(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

    def __exit__(self, *exc):
        QApplication.restoreOverrideCursor()


def _btn(text: str, tip: str, slot) -> QToolButton:
    b = QToolButton(text=text)
    b.setToolTip(tip)
    b.clicked.connect(slot)
    return b


def _ask_yes(parent, title: str, text: str) -> bool:
    return QMessageBox.question(parent, title, text) == QMessageBox.StandardButton.Yes

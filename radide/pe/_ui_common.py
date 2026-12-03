"""Helpers shared by the parts of the PE workbench (ui.py)."""
from __future__ import annotations

import re
from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtCore import Qt


ROLE = Qt.ItemDataRole.UserRole


def mono() -> QFont:
    f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    f.setPointSize(9)
    return f


def _int(text: str) -> int:
    t = text.strip().lower().replace("_", "")
    if t.endswith("h") and re.fullmatch(r"[0-9a-f]+h", t):
        return int(t[:-1], 16)
    return int(t, 0)


def _res_name(text: str):
    t = text.strip()
    try:
        return _int(t)
    except ValueError:
        return t.strip('"').upper()


# ============================================================================ dialog designer
KINDS = [("PushButton", 0x80, 0x50010000, 50, 14, "Button"), ("DefPushButton", 0x80, 0x50010001, 50, 14, "OK"),
         ("CheckBox", 0x80, 0x50010003, 60, 10, "Check"), ("RadioButton", 0x80, 0x50000009, 60, 10, "Radio"),
         ("GroupBox", 0x80, 0x50000007, 100, 50, "Group"), ("Label", 0x82, 0x50020000, 60, 8, "Label"),
         ("Edit", 0x81, 0x50810080, 80, 14, ""), ("ComboBox", 0x85, 0x50010003, 80, 60, ""),
         ("ListBox", 0x83, 0x50A10001, 80, 40, ""), ("Picture", 0x82, 0x5000000E, 30, 20, "")]

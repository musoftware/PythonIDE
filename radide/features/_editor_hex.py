"""The simple hex editor (editor_extras.py)."""
from __future__ import annotations

import re
import struct
from pathlib import Path
from PyQt6.QtWidgets import (QAbstractScrollArea, QComboBox, QFileDialog, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QToolBar, QVBoxLayout, QWidget)
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter
from PyQt6.QtCore import QEvent, QPoint, Qt, pyqtSignal
from ._editor_common import _style_toolbar, _theme_mod
from ._editor_keys import key_text


# ============================================================================ Hex editor
BINARY_EXT = {".exe", ".dll", ".bin", ".dat", ".obj", ".o", ".a", ".lib", ".so", ".dylib", ".class", ".pyc", ".pyd",
              ".zip", ".7z", ".gz", ".tar", ".rar", ".jar", ".apk", ".ocx", ".sys", ".iso", ".img", ".wasm",
              ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".wav", ".ogg", ".mp4", ".avi", ".res", ".frx",
              ".ctx", ".pak", ".dex", ".cab", ".msi", ".pdb", ".exp", ".ilk", ".idb", ".beam", ".rlib"}


NOT_HEX_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg", ".tif", ".tiff",
               ".db", ".sqlite", ".sqlite3", ".db3", ".sdb", ".pdf"}


def is_binary(path: Path) -> bool:
    p = Path(path)
    if p.suffix.lower() in BINARY_EXT:
        return True
    try:
        with open(p, "rb") as f:
            head = f.read(8192)
    except OSError:
        return False
    return b"\0" in head


def should_open_hex(path) -> bool:
    p = Path(path)
    return p.is_file() and p.suffix.lower() not in NOT_HEX_EXT and is_binary(p)


def parse_hex(text: str) -> bytes:
    t = re.sub(r"0x", "", text.strip(), flags=re.I)
    t = re.sub(r"[\s,;:\-]", "", t)
    if len(t) % 2:
        raise ValueError("odd number of hex digits")
    return bytes.fromhex(t)


def parse_offset(text: str) -> int:
    t = text.strip().lower().replace("_", "")
    if t.startswith("0x"):
        return int(t[2:], 16)
    if t.endswith("h"):
        return int(t[:-1], 16)
    if re.fullmatch(r"[0-9]+", t):
        return int(t)
    return int(t, 16)


class HexView(QAbstractScrollArea):
    """Offset / hex / ASCII view with editing (overwrite or insert), selection, undo / redo."""
    changed = pyqtSignal()
    cursorMoved = pyqtSignal(int)
    requestFind = pyqtSignal()
    requestGoto = pyqtSignal()
    requestSave = pyqtSignal()
    findNext = pyqtSignal(bool)

    def __init__(self, data: bytes = b"", parent=None):
        super().__init__(parent)
        self.data = bytearray(data)
        self.cols = 16
        self.cursor = 0
        self.nibble = 0                  # 0 = high, 1 = low (hex pane)
        self.anchor: int | None = None
        self.pane = "hex"
        self.insert_mode = False
        self.undo_stack: list = []
        self.redo_stack: list = []
        self.saved_level = 0
        f = QFont("Consolas", 10)
        f.setStyleHint(QFont.StyleHint.Monospace)
        self.setFont(f)
        self.viewport().setFont(f)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        self._metrics()
        _theme_mod().changed.connect(lambda *_: self.viewport().update())

    # ---------------------------------------------------------------- geometry
    def _metrics(self):
        fm = QFontMetrics(self.font())
        self.cw = fm.horizontalAdvance("0")
        self.lh = fm.height() + 2
        self.ascent = fm.ascent()
        self.x_off = 6
        self.x_hex = self.x_off + 10 * self.cw
        self.x_ascii = self.x_hex + (self.cols * 3 + 2) * self.cw
        self.header = self.lh + 4

    def rows(self) -> int:
        return len(self.data) // self.cols + 1

    def visible_rows(self) -> int:
        return max(1, (self.viewport().height() - self.header) // self.lh)

    def _update_scroll(self):
        sb = self.verticalScrollBar()
        sb.setRange(0, max(0, self.rows() - self.visible_rows()))
        sb.setPageStep(self.visible_rows())
        w = self.x_ascii + self.cols * self.cw + 12
        self.horizontalScrollBar().setRange(0, max(0, w - self.viewport().width()))
        self.horizontalScrollBar().setPageStep(self.viewport().width())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_scroll()

    def hex_x(self, col: int) -> int:
        return self.x_hex + col * 3 * self.cw + (self.cw if col >= 8 else 0)

    def sizeHint(self):
        from PyQt6.QtCore import QSize
        return QSize(self.x_ascii + self.cols * self.cw + 30, 400)

    # ---------------------------------------------------------------- painting
    def paintEvent(self, _e):
        T = _theme_mod()
        p = QPainter(self.viewport())
        p.setFont(self.font())
        vw, vh = self.viewport().width(), self.viewport().height()
        p.fillRect(0, 0, vw, vh, QColor(T.color("base")))
        dx = -self.horizontalScrollBar().value()
        p.translate(dx, 0)
        text, muted = QColor(T.color("text")), QColor(T.color("muted"))
        hl, hl_text = QColor(T.color("highlight")), QColor(T.color("highlight_text"))
        alt = QColor(T.color("alt_base"))
        p.fillRect(-dx, 0, vw, self.header - 2, QColor(T.color("header")))
        p.setPen(QColor(T.color("header_text")))
        p.drawText(self.x_off, self.ascent + 2, "Offset")
        for c in range(self.cols):
            p.drawText(self.hex_x(c), self.ascent + 2, f"{c:02X}")
        p.drawText(self.x_ascii, self.ascent + 2, "ASCII")
        first = self.verticalScrollBar().value()
        sel = self.selection()
        n = len(self.data)
        for r in range(self.visible_rows() + 1):
            row = first + r
            base = row * self.cols
            if base > n:
                break
            y = self.header + r * self.lh
            if row % 2:
                p.fillRect(-dx, y, vw, self.lh, alt)
            p.setPen(muted)
            p.drawText(self.x_off, y + self.ascent, f"{base:08X}")
            for c in range(self.cols):
                i = base + c
                if i > n or (i == n and i != self.cursor):
                    break
                hx, ax = self.hex_x(c), self.x_ascii + c * self.cw
                if sel and sel[0] <= i < sel[1]:
                    p.fillRect(hx - 1, y, 2 * self.cw + 2, self.lh, hl)
                    p.fillRect(ax, y, self.cw, self.lh, hl)
                if i == self.cursor:
                    cur = QColor(T.color("accent"))
                    if self.pane == "hex":
                        p.fillRect(hx + self.nibble * self.cw, y + self.lh - 3, self.cw, 2, cur)
                        p.setPen(cur)
                        p.drawRect(ax, y, self.cw - 1, self.lh - 1)
                    else:
                        p.fillRect(ax, y + self.lh - 3, self.cw, 2, cur)
                        p.setPen(cur)
                        p.drawRect(hx - 1, y, 2 * self.cw + 1, self.lh - 1)
                if i == n:
                    continue
                b = self.data[i]
                selected = bool(sel and sel[0] <= i < sel[1])
                p.setPen(hl_text if selected else (muted if b == 0 else text))
                p.drawText(hx, y + self.ascent, f"{b:02X}")
                ch = chr(b) if 32 <= b < 127 else "."
                p.setPen(hl_text if selected else (text if 32 <= b < 127 else muted))
                p.drawText(ax, y + self.ascent, ch)
        p.setPen(QColor(T.color("border")))
        p.drawLine(self.x_hex - self.cw, 0, self.x_hex - self.cw, vh)
        p.drawLine(self.x_ascii - self.cw, 0, self.x_ascii - self.cw, vh)
        p.end()

    # ---------------------------------------------------------------- selection / cursor
    def selection(self):
        if self.anchor is None or self.anchor == self.cursor:
            return None
        a, b = sorted((self.anchor, self.cursor))
        return (a, b + 1) if b < len(self.data) else (a, b)

    def set_cursor(self, i: int, extend: bool = False, nibble: int = 0):
        i = max(0, min(i, len(self.data)))
        if extend:
            if self.anchor is None:
                self.anchor = self.cursor
        else:
            self.anchor = None
        self.cursor = i
        self.nibble = nibble
        self.ensure_visible()
        self.viewport().update()
        self.cursorMoved.emit(i)

    def select(self, start: int, length: int):
        self.anchor = start
        self.cursor = max(start, start + length - 1)
        self.ensure_visible()
        self.viewport().update()
        self.cursorMoved.emit(self.cursor)

    def ensure_visible(self):
        row = self.cursor // self.cols
        sb = self.verticalScrollBar()
        self._update_scroll()
        if row < sb.value():
            sb.setValue(row)
        elif row >= sb.value() + self.visible_rows():
            sb.setValue(row - self.visible_rows() + 1)

    def _hit(self, pos: QPoint):
        x = pos.x() + self.horizontalScrollBar().value()
        row = self.verticalScrollBar().value() + max(0, (pos.y() - self.header)) // self.lh
        if x >= self.x_ascii - self.cw // 2:
            col = max(0, min(self.cols - 1, (x - self.x_ascii) // self.cw))
            return row * self.cols + col, "ascii", 0
        for c in range(self.cols):
            hx = self.hex_x(c)
            if x < hx + 2 * self.cw + self.cw // 2:
                return row * self.cols + c, "hex", 1 if x >= hx + self.cw else 0
        return row * self.cols + self.cols - 1, "hex", 0

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        i, pane, nib = self._hit(e.position().toPoint())
        self.pane = pane
        self.set_cursor(i, bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier), nib)

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            i, _pane, _nib = self._hit(e.position().toPoint())
            self.set_cursor(i, True)

    def wheelEvent(self, e):
        sb = self.verticalScrollBar()
        sb.setValue(sb.value() - e.angleDelta().y() // 40)

    def scrollContentsBy(self, dx, dy):
        self.viewport().update()

    # ---------------------------------------------------------------- editing
    def replace(self, offset: int, old_len: int, new: bytes, merge: bool = False):
        old = bytes(self.data[offset:offset + old_len])
        if old == new:
            return
        self.data[offset:offset + old_len] = new
        self.undo_stack.append((offset, old, bytes(new)))
        self.redo_stack.clear()
        self._update_scroll()
        self.viewport().update()
        self.changed.emit()

    def undo(self):
        if not self.undo_stack:
            return
        off, old, new = self.undo_stack.pop()
        self.data[off:off + len(new)] = old
        self.redo_stack.append((off, old, new))
        self.set_cursor(off)
        self._update_scroll()
        self.changed.emit()

    def redo(self):
        if not self.redo_stack:
            return
        off, old, new = self.redo_stack.pop()
        self.data[off:off + len(old)] = new
        self.undo_stack.append((off, old, new))
        self.set_cursor(off + len(new))
        self._update_scroll()
        self.changed.emit()

    def is_modified(self) -> bool:
        return len(self.undo_stack) != self.saved_level or bool(self.redo_stack and self.saved_level > len(self.undo_stack))

    def mark_saved(self):
        self.saved_level = len(self.undo_stack)
        self.changed.emit()

    def delete_selection(self) -> bool:
        s = self.selection()
        if not s:
            return False
        self.replace(s[0], s[1] - s[0], b"")
        self.set_cursor(s[0])
        return True

    def type_hex(self, digit: int):
        if self.delete_selection() and not self.insert_mode:
            pass
        i = self.cursor
        if i >= len(self.data) or (self.insert_mode and self.nibble == 0):
            self.replace(i, 0, bytes([digit << 4]))
            self.set_cursor(i, nibble=1)
            return
        b = self.data[i]
        nb = (digit << 4) | (b & 0x0F) if self.nibble == 0 else (b & 0xF0) | digit
        self.replace(i, 1, bytes([nb]))
        if self.nibble == 0:
            self.set_cursor(i, nibble=1)
        else:
            self.set_cursor(i + 1, nibble=0)

    def type_char(self, ch: str):
        bs = ch.encode("latin-1", errors="replace")[:1]
        if not bs:
            return
        self.delete_selection()
        i = self.cursor
        if self.insert_mode or i >= len(self.data):
            self.replace(i, 0, bs)
        else:
            self.replace(i, 1, bs)
        self.set_cursor(i + 1)

    def selected_bytes(self) -> bytes:
        s = self.selection()
        return bytes(self.data[s[0]:s[1]]) if s else b""

    def copy(self):
        b = self.selected_bytes()
        if not b and self.cursor < len(self.data):
            b = bytes(self.data[self.cursor:self.cursor + 1])
        QGuiApplication.clipboard().setText(" ".join(f"{x:02X}" for x in b) if self.pane == "hex"
                                            else b.decode("latin-1"))

    def paste(self):
        t = QGuiApplication.clipboard().text()
        if not t:
            return
        try:
            bs = parse_hex(t) if self.pane == "hex" else t.encode("latin-1", errors="replace")
        except ValueError:
            bs = t.encode("utf-8")
        self.delete_selection()
        i = self.cursor
        if self.insert_mode:
            self.replace(i, 0, bs)
        else:
            self.replace(i, min(len(bs), len(self.data) - i), bs)
        self.set_cursor(i + len(bs))

    _OWN_KEYS = {"Ctrl+Z", "Ctrl+Y", "Ctrl+Shift+Z", "Ctrl+C", "Ctrl+V", "Ctrl+X", "Ctrl+A", "Ctrl+G", "Ctrl+F",
                 "F3", "Shift+F3", "Ctrl+S", "Ins", "Del", "Backspace", "Tab", "Home", "End", "Ctrl+Home", "Ctrl+End"}

    def event(self, e):
        if e.type() == QEvent.Type.ShortcutOverride and key_text(e) in self._OWN_KEYS:
            e.accept()
            return True
        return super().event(e)

    def focusNextPrevChild(self, _next):
        return False

    def keyPressEvent(self, e):
        k = key_text(e)
        cols = self.cols
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        nav = {"Left": -1, "Right": 1, "Up": -cols, "Down": cols,
               "PgUp": -cols * self.visible_rows(), "PgDown": cols * self.visible_rows()}
        base = k.replace("Shift+", "")
        if base in nav:
            if self.pane == "hex" and base in ("Left", "Right") and not shift:
                if base == "Right" and self.nibble == 0 and self.cursor < len(self.data):
                    self.set_cursor(self.cursor, nibble=1)
                    return
                if base == "Left" and self.nibble == 1:
                    self.set_cursor(self.cursor, nibble=0)
                    return
            self.set_cursor(self.cursor + nav[base], shift)
            return
        if base == "Home":
            self.set_cursor(self.cursor - self.cursor % cols, shift)
        elif base == "End":
            self.set_cursor(min(len(self.data), self.cursor - self.cursor % cols + cols - 1), shift)
        elif base == "Ctrl+Home":
            self.set_cursor(0, shift)
        elif base == "Ctrl+End":
            self.set_cursor(len(self.data), shift)
        elif k == "Tab":
            self.pane = "ascii" if self.pane == "hex" else "hex"
            self.nibble = 0
            self.viewport().update()
        elif k == "Ins":
            self.insert_mode = not self.insert_mode
            self.cursorMoved.emit(self.cursor)
        elif k in ("Del", "Backspace"):
            if self.delete_selection():
                return
            if k == "Backspace" and self.cursor > 0:
                self.replace(self.cursor - 1, 1, b"")
                self.set_cursor(self.cursor - 1)
            elif k == "Del" and self.cursor < len(self.data):
                self.replace(self.cursor, 1, b"")
                self.set_cursor(self.cursor)
        elif k in ("Ctrl+Z",):
            self.undo()
        elif k in ("Ctrl+Y", "Ctrl+Shift+Z"):
            self.redo()
        elif k == "Ctrl+C":
            self.copy()
        elif k == "Ctrl+X":
            self.copy()
            self.delete_selection()
        elif k == "Ctrl+V":
            self.paste()
        elif k == "Ctrl+A":
            self.anchor = 0
            self.set_cursor(len(self.data), True)
        elif k == "Ctrl+F":
            self.requestFind.emit()
        elif k == "Ctrl+G":
            self.requestGoto.emit()
        elif k == "Ctrl+S":
            self.requestSave.emit()
        elif k in ("F3", "Shift+F3"):
            self.findNext.emit(k == "Shift+F3")
        else:
            t = e.text()
            if t and not (e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
                if self.pane == "hex":
                    if t.lower() in "0123456789abcdef" and len(t) == 1:
                        self.type_hex(int(t, 16))
                elif t.isprintable():
                    self.type_char(t)
                return
            super().keyPressEvent(e)

    # ---------------------------------------------------------------- search
    def find(self, pattern: bytes, start: int | None = None, backwards: bool = False) -> int:
        if not pattern:
            return -1
        data = bytes(self.data)
        if backwards:
            s = self.cursor - 1 if start is None else start
            i = data.rfind(pattern, 0, max(0, s) + len(pattern) - 1) if s >= 0 else -1
            if i < 0:
                i = data.rfind(pattern)
        else:
            s = (self.cursor + 1 if self.selection() else self.cursor) if start is None else start
            i = data.find(pattern, s)
            if i < 0:
                i = data.find(pattern)
        if i >= 0:
            self.select(i, len(pattern))
        return i


class HexEditorView(QWidget):
    """Hex editor tab (File > Open in Hex Editor...). Has save() / maybe_close() for the IDE's File menu."""
    modificationChanged = pyqtSignal(bool)

    def __init__(self, win, path: Path):
        super().__init__()
        self.win = win
        self.path = Path(path)
        data = self.path.read_bytes()
        self.hex = HexView(data)
        tb = QToolBar()
        _style_toolbar(tb)
        tb.addAction("Save", self.save).setToolTip("Save (Ctrl+S)")
        tb.addAction("Save As...", self.save_as)
        tb.addSeparator()
        tb.addAction("Undo", self.hex.undo).setToolTip("Undo (Ctrl+Z)")
        tb.addAction("Redo", self.hex.redo).setToolTip("Redo (Ctrl+Y)")
        tb.addSeparator()
        tb.addAction("Go to Offset...", self.goto).setToolTip("Go to offset (Ctrl+G): 0x1F0, 1F0h or 496")
        tb.addSeparator()
        tb.addWidget(QLabel(" Find: "))
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("DE AD BE EF  or text")
        self.find_edit.setMaximumWidth(220)
        self.find_edit.returnPressed.connect(lambda: self.find_next(False))
        tb.addWidget(self.find_edit)
        self.find_mode = QComboBox()
        self.find_mode.addItems(["Hex bytes", "Text (UTF-8)", "Text (UTF-16 LE)"])
        tb.addWidget(self.find_mode)
        tb.addAction("Next", lambda: self.find_next(False)).setToolTip("Find next (F3)")
        tb.addAction("Previous", lambda: self.find_next(True)).setToolTip("Find previous (Shift+F3)")
        tb.addSeparator()
        self.a_insert = tb.addAction("Insert Mode")
        self.a_insert.setCheckable(True)
        self.a_insert.setToolTip("Overwrite or insert bytes (Ins)")
        self.a_insert.toggled.connect(self._set_insert)
        self.status = QLabel()
        self.status.setContentsMargins(6, 2, 6, 2)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        _theme_mod().role(self.status, "help")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(self.hex, 1)
        lay.addWidget(self.status)
        self.hex.cursorMoved.connect(self._update_status)
        self.hex.changed.connect(self._on_changed)
        self.hex.requestFind.connect(lambda: (self.find_edit.setFocus(), self.find_edit.selectAll()))
        self.hex.requestGoto.connect(self.goto)
        self.hex.requestSave.connect(self.save)
        self.hex.findNext.connect(self.find_next)
        self._was_modified = False
        self._update_status()

    def _set_insert(self, on):
        self.hex.insert_mode = on
        self._update_status()

    def _on_changed(self):
        m = self.hex.is_modified()
        if m != self._was_modified:
            self._was_modified = m
            self.modificationChanged.emit(m)
        i = self.win.tabs.indexOf(self)
        if i >= 0:
            self.win.tabs.setTabText(i, f"{self.path.name} [Hex]" + ("*" if m else ""))
        self._update_status()

    def _update_status(self, *_):
        h = self.hex
        i = h.cursor
        d = bytes(h.data[i:i + 8])
        parts = [f"Offset 0x{i:08X} ({i})", f"Size {len(h.data):,} bytes"]
        s = h.selection()
        if s:
            parts.append(f"Selected {s[1] - s[0]} (0x{s[0]:X}-0x{s[1] - 1:X})")
        if len(d) >= 1:
            parts.append(f"u8 {d[0]}  i8 {struct.unpack('<b', d[:1])[0]}")
        if len(d) >= 2:
            parts.append(f"u16 {struct.unpack('<H', d[:2])[0]}  i16 {struct.unpack('<h', d[:2])[0]}")
        if len(d) >= 4:
            parts.append(f"u32 {struct.unpack('<I', d[:4])[0]}  i32 {struct.unpack('<i', d[:4])[0]}  "
                         f"f32 {struct.unpack('<f', d[:4])[0]:.6g}")
        if len(d) >= 8:
            parts.append(f"i64 {struct.unpack('<q', d[:8])[0]}  f64 {struct.unpack('<d', d[:8])[0]:.6g}")
        parts.append("INS" if h.insert_mode else "OVR")
        self.status.setText("   |   ".join(parts) + "   (little endian)")
        if self.a_insert.isChecked() != h.insert_mode:
            self.a_insert.blockSignals(True)
            self.a_insert.setChecked(h.insert_mode)
            self.a_insert.blockSignals(False)

    def pattern(self) -> bytes:
        t = self.find_edit.text()
        mode = self.find_mode.currentIndex()
        if mode == 0:
            return parse_hex(t)
        return t.encode("utf-8" if mode == 1 else "utf-16-le")

    def find_next(self, backwards: bool = False) -> int:
        try:
            pat = self.pattern()
        except ValueError as e:
            self.win.statusBar().showMessage(f"Find: {e}", 4000)
            return -1
        i = self.hex.find(pat, backwards=backwards)
        self.win.statusBar().showMessage(f"Found at 0x{i:X}" if i >= 0 else "Not found", 3000)
        self.hex.setFocus()
        return i

    def goto(self, offset: int | None = None):
        if offset is None:
            t, ok = QInputDialog.getText(self, "Go to Offset", f"Offset (0 - 0x{len(self.hex.data):X}): 0x1F0, 1F0h or 496")
            if not ok or not t.strip():
                return
            try:
                offset = parse_offset(t)
            except ValueError:
                QMessageBox.warning(self, "Go to Offset", f"Not an offset: {t}")
                return
        self.hex.set_cursor(offset)
        self.hex.setFocus()

    def is_modified(self) -> bool:
        return self.hex.is_modified()

    def save(self) -> bool:
        try:
            self.path.write_bytes(bytes(self.hex.data))
        except OSError as e:
            QMessageBox.warning(self, "Hex Editor", f"Cannot save {self.path}:\n{e}")
            return False
        self.hex.mark_saved()
        self.win.statusBar().showMessage(f"Saved {self.path}", 3000)
        return True

    def save_as(self):
        f, _ = QFileDialog.getSaveFileName(self, "Save As", str(self.path), "All files (*)")
        if f:
            self.path = Path(f)
            self.save()
            self._on_changed()

    def maybe_close(self) -> bool:
        if not self.is_modified():
            return True
        r = QMessageBox.question(self, "Hex Editor", f"Save changes to {self.path.name}?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                 QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Cancel:
            return False
        return self.save() if r == QMessageBox.StandardButton.Save else True


def open_hex(win, path: Path) -> HexEditorView | None:
    path = Path(path).resolve()
    views = win.__dict__.setdefault("_hex_views", {})
    v = views.get(str(path))
    from PyQt6 import sip
    if v is None or sip.isdeleted(v) or win.tabs.indexOf(v) < 0:
        size = path.stat().st_size
        if size > 512 * 1024 * 1024:
            QMessageBox.warning(win, "Hex Editor", f"{path.name} is {size / 2**20:.0f} MB - too big for the hex editor.")
            return None
        v = HexEditorView(win, path)
        views[str(path)] = v
    if hasattr(win, "_show_tab"):
        win._show_tab(v, f"{path.name} [Hex]")
    else:
        win.tabs.setCurrentIndex(win.tabs.addTab(v, f"{path.name} [Hex]"))
    win.tabs.setTabToolTip(win.tabs.indexOf(v), str(path))
    v.hex.setFocus()
    return v

"""Macros and keyboard maps (editor_extras.py)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from PyQt6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter,
    QVBoxLayout, QWidget)
from PyQt6.QtCore import QEvent, QObject, Qt, pyqtSignal
from PyQt6.QtGui import QFont, QKeySequence
from ._editor_common import _monaco_class, current_editor, is_monaco, rx, rx_eval, user_dir


# ============================================================================ macros
def macros_file() -> Path:
    return user_dir() / "macros.json"


def load_macros() -> dict:
    try:
        data = json.loads(macros_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_macros(data: dict) -> None:
    macros_file().write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def describe_step(e: dict) -> str:
    t = e.get("t")
    if t == "type":
        return "Type " + json.dumps(e.get("text", ""), ensure_ascii=False)
    if t == "paste":
        return "Paste " + json.dumps(e.get("text", "")[:60], ensure_ascii=False)
    if t in ("cut", "copy"):
        return t.capitalize()
    if t == "cmd":
        return "Command " + str(e.get("id")) + (f" {json.dumps(e['args'])}" if e.get("args") else "")
    return json.dumps(e)


class Macros(QObject):
    """Temporary macro (Ctrl+Shift+R / Ctrl+Shift+Alt+P, as in Visual Studio) and named macros."""
    recordingChanged = pyqtSignal(bool)
    recorded = pyqtSignal(list)

    def __init__(self, ext):
        super().__init__(ext.win)
        self.ext = ext
        self.temp: list = []
        self.rec_editor = None

    def recording(self) -> bool:
        from PyQt6 import sip
        if self.rec_editor is not None and sip.isdeleted(self.rec_editor):
            self.rec_editor = None
        return self.rec_editor is not None

    def toggle(self):
        if self.recording():
            self.stop()
        else:
            self.start()

    def start(self, ed=None):
        ed = ed or current_editor(self.ext.win)
        if not is_monaco(ed):
            self.ext.win.statusBar().showMessage("Macros need the Monaco editor: open a code file first", 4000)
            return False
        rx(ed, "radex.macroStart();")
        self.rec_editor = ed
        self.ext.rec_label.setText("  ● Recording macro (Ctrl+Shift+R to stop)  ")
        self.ext.rec_label.show()
        self.recordingChanged.emit(True)
        return True

    def stop(self, callback=None):
        ed = self.rec_editor
        if not self.recording():
            return
        self.rec_editor = None
        self.ext.rec_label.hide()

        def done(res):
            try:
                self.temp = json.loads(res or "[]")
            except ValueError:
                self.temp = []
            self.ext.win.statusBar().showMessage(f"Macro recorded: {len(self.temp)} step(s). "
                                                 "Ctrl+Shift+Alt+P runs it; Tools > Macros > Save Temporary Macro keeps it.", 6000)
            self.recordingChanged.emit(False)
            self.recorded.emit(self.temp)
            if callback:
                callback(self.temp)
        rx_eval(ed, "radex.macroStop()", done)

    def play(self, events: list | None = None, times: int = 1, ed=None):
        events = self.temp if events is None else events
        ed = ed or current_editor(self.ext.win)
        if not events:
            self.ext.win.statusBar().showMessage("No macro recorded yet (Tools > Macros > Record, Ctrl+Shift+R)", 4000)
            return False
        if not is_monaco(ed):
            return False
        rx(ed, f"radex.macroPlay({json.dumps(events)}, {int(max(1, times))});")
        return True

    def save_temp(self, name: str | None = None) -> str | None:
        if not self.temp:
            QMessageBox.information(self.ext.win, "Macros", "Record a macro first (Ctrl+Shift+R).")
            return None
        if name is None:
            name, ok = QInputDialog.getText(self.ext.win, "Save Temporary Macro", "Macro name:")
            if not ok or not name.strip():
                return None
        data = load_macros()
        data[name.strip()] = {"steps": self.temp, "saved": time.strftime("%Y-%m-%d %H:%M")}
        save_macros(data)
        return name.strip()


class MacroExplorer(QDialog):
    def __init__(self, ext):
        super().__init__(ext.win)
        self.ext = ext
        self.setWindowTitle("Macro Explorer")
        self.resize(720, 440)
        self.list = QListWidget()
        self.steps = QPlainTextEdit()
        self.steps.setReadOnly(True)
        self.steps.setFont(QFont("Consolas", 9))
        self.times = QSpinBox()
        self.times.setRange(1, 10000)
        self.times.setPrefix("x ")
        btns = QVBoxLayout()
        for text, fn in (("Run", self.run), ("Save Temporary As...", self.save_temp), ("Rename...", self.rename),
                         ("Delete", self.delete), ("Import...", self.import_file), ("Export...", self.export_file)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            btns.addWidget(b)
            if text == "Run":
                btns.addWidget(self.times)
        btns.addStretch(1)
        split = QSplitter()
        split.addWidget(self.list)
        split.addWidget(self.steps)
        split.setSizes([240, 420])
        lay = QHBoxLayout(self)
        lay.addWidget(split, 1)
        lay.addLayout(btns)
        self.list.currentRowChanged.connect(self._show)
        self.list.itemDoubleClicked.connect(lambda *_: self.run())
        self.refresh()

    def refresh(self, select: str | None = None):
        self.list.clear()
        QListWidgetItem("(Temporary macro)", self.list).setData(Qt.ItemDataRole.UserRole, None)
        for name in sorted(load_macros()):
            it = QListWidgetItem(name, self.list)
            it.setData(Qt.ItemDataRole.UserRole, name)
            if name == select:
                self.list.setCurrentItem(it)
        if self.list.currentRow() < 0:
            self.list.setCurrentRow(0)

    def _steps_of(self, name):
        return self.ext.macros.temp if name is None else load_macros().get(name, {}).get("steps", [])

    def _current(self):
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _show(self, *_):
        steps = self._steps_of(self._current())
        self.steps.setPlainText("\n".join(f"{i + 1:3}. {describe_step(e)}" for i, e in enumerate(steps)) or "(empty)")

    def run(self):
        steps = self._steps_of(self._current())
        self.ext.macros.play(steps, self.times.value())

    def save_temp(self):
        name = self.ext.macros.save_temp()
        if name:
            self.refresh(name)

    def rename(self):
        old = self._current()
        if old is None:
            return
        new, ok = QInputDialog.getText(self, "Rename Macro", "New name:", text=old)
        if ok and new.strip() and new.strip() != old:
            data = load_macros()
            data[new.strip()] = data.pop(old)
            save_macros(data)
            self.refresh(new.strip())

    def delete(self):
        name = self._current()
        if name is None:
            self.ext.macros.temp = []
        else:
            data = load_macros()
            data.pop(name, None)
            save_macros(data)
        self.refresh()

    def import_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Import Macros", "", "RAD IDE macros (*.json)")
        if f:
            try:
                new = json.loads(Path(f).read_text(encoding="utf-8"))
                data = load_macros()
                data.update({k: v for k, v in new.items() if isinstance(v, dict) and "steps" in v})
                save_macros(data)
            except (OSError, ValueError, AttributeError) as e:
                QMessageBox.warning(self, "Import Macros", str(e))
            self.refresh()

    def export_file(self):
        f, _ = QFileDialog.getSaveFileName(self, "Export Macros", "macros.json", "RAD IDE macros (*.json)")
        if f:
            Path(f).write_text(json.dumps(load_macros(), indent=2, ensure_ascii=False), encoding="utf-8")


# ============================================================================ keymaps
# keys the focused editor must get even when an IDE menu has the same shortcut (ShortcutOverride)
_MULTI = {"Ctrl+Alt+Up", "Ctrl+Alt+Down", "Shift+Alt+.", "Shift+Alt+;", "Shift+Alt+,", "Shift+Alt+I",
          "Ctrl+\\"}


RESERVED = {
    "vscode": _MULTI | {"Ctrl+D", "Ctrl+Shift+L", "Ctrl+U", "Ctrl+L", "Ctrl+Shift+K", "Ctrl+/", "Ctrl+]", "Ctrl+[",
                        "Ctrl+Shift+\\", "Ctrl+Return", "Ctrl+Shift+Return", "Ctrl+K", "Ctrl+I"},
    "vs": _MULTI | {"Ctrl+K", "Ctrl+M", "Ctrl+E", "Ctrl+L", "Ctrl+Shift+L", "Ctrl+D", "Ctrl+]", "Ctrl+U", "Ctrl+Shift+U",
                    "Ctrl+Return", "Ctrl+Shift+Return", "Ctrl+J", "Ctrl+I", "Shift+Alt+Up", "Shift+Alt+Down",
                    "Shift+Alt+Left", "Shift+Alt+Right", "Ctrl+G"},
    "vim": {"Esc", "Ctrl+R", "Ctrl+V", "Ctrl+D", "Ctrl+U", "Ctrl+F", "Ctrl+B", "Ctrl+O", "Ctrl+I", "Ctrl+W",
            "Ctrl+E", "Ctrl+Y", "Ctrl+A", "Ctrl+X", "Ctrl+N", "Ctrl+P", "Ctrl+[", "Ctrl+]", "Ctrl+H", "Ctrl+T",
            "Ctrl+G", "Ctrl+J", "Ctrl+K", "Ctrl+L", "Ctrl+M", "Ctrl+S"},
    "emacs": _MULTI | {"Ctrl+F", "Ctrl+B", "Ctrl+N", "Ctrl+P", "Ctrl+A", "Ctrl+E", "Ctrl+V", "Ctrl+D", "Ctrl+K",
                       "Ctrl+W", "Ctrl+Y", "Ctrl+Space", "Ctrl+G", "Ctrl+/", "Ctrl+X", "Ctrl+S", "Ctrl+R", "Ctrl+L",
                       "Ctrl+O", "Ctrl+T", "Ctrl+Shift+-", "Alt+F", "Alt+B", "Alt+V", "Alt+D", "Alt+W", "Alt+X",
                       "Alt+G", "Alt+U", "Alt+L", "Alt+;", "Alt+Backspace", "Shift+Alt+,", "Shift+Alt+.",
                       "Shift+Alt+5"},
}


# first keys of two-key chords: the second key then belongs to the editor too (Ctrl+K Ctrl+S ...)
CHORD_PREFIX = {"vscode": {"Ctrl+K"}, "vs": {"Ctrl+K", "Ctrl+M", "Ctrl+E"}, "vim": set(),
                "emacs": {"Ctrl+X", "Alt+G"}}


KEYMAP_DOCS = {
    "common": [("Add caret above / below", "Ctrl+Alt+Up / Ctrl+Alt+Down"),
               ("Add caret with the mouse", "Alt+Click"), ("Box (column) selection", "Shift+Alt+Drag"),
               ("Add caret at next match", "Shift+Alt+."), ("Carets at all matches", "Shift+Alt+;"),
               ("Remove last caret", "Shift+Alt+,"), ("Carets at line ends", "Shift+Alt+I"),
               ("Back to one caret", "Esc"), ("Split editor right", "Ctrl+\\")],
    "vscode": [("Add next match (VS Code)", "Ctrl+D"), ("Select all matches", "Ctrl+Shift+L"),
               ("Undo last cursor", "Ctrl+U"), ("Toggle comment", "Ctrl+/"), ("Delete line", "Ctrl+Shift+K"),
               ("Move line", "Alt+Up / Alt+Down"), ("Copy line", "Shift+Alt+Up / Down"),
               ("Command palette (editor)", "F1")],
    "vs": [("Comment / uncomment", "Ctrl+K Ctrl+C / Ctrl+K Ctrl+U"), ("Format document", "Ctrl+K Ctrl+D"),
           ("Line cut / delete", "Ctrl+L / Ctrl+Shift+L"), ("Duplicate", "Ctrl+D"), ("Matching brace", "Ctrl+]"),
           ("Outlining", "Ctrl+M Ctrl+M / Ctrl+M Ctrl+L / Ctrl+M Ctrl+O"), ("Lower / upper case", "Ctrl+U / Ctrl+Shift+U"),
           ("Open line above / below", "Ctrl+Enter / Ctrl+Shift+Enter"), ("List members", "Ctrl+J"),
           ("Insert snippet", "Ctrl+K Ctrl+X"), ("Snippets manager", "Ctrl+K Ctrl+B"),
           ("Box selection", "Shift+Alt+Arrows")],
    "vim": [("Normal / insert / visual", "Esc / i a o / v V Ctrl+V"), ("Save, quit", ":w  :q  :wq  :x"),
            ("Split", ":vs  :sp  :only"), ("Undo / redo", "u / Ctrl+R"), ("Search", "/ ? n N * #"),
            ("Macros (Vim)", "q{reg} ... q, @{reg}"), ("Multi-cursor", "not in Vim mode (use visual block)")],
    "emacs": [("Move", "C-f C-b C-n C-p, M-f M-b, C-a C-e"), ("Page / buffer", "C-v M-v, M-< M->"),
              ("Mark / region", "C-SPC, C-w kill, M-w copy, C-y yank"), ("Kill line", "C-k (repeat appends)"),
              ("Cancel", "C-g"), ("Undo", "C-/  C-x u"), ("Save / kill buffer", "C-x C-s / C-x k"),
              ("Windows", "C-x 2, C-x 3, C-x 1, C-x o"), ("Search / replace", "C-s C-r / M-%"),
              ("M-x / goto line", "M-x / M-g g"), ("Case / comment", "M-u M-l / M-;")],
}


_SHIFTED = {">": ".", "<": ",", ":": ";", '"': "'", "?": "/", "{": "[", "}": "]", "|": "\\", "_": "-", "+": "=",
            "~": "`", "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9",
            ")": "0"}


_MOD_KEYS = {Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Meta, Qt.Key.Key_AltGr}


def key_text(ev) -> str:
    """'Ctrl+Shift+L', 'Shift+Alt+.' ... for a QKeyEvent (shifted punctuation folded back to its key)."""
    key = ev.key()
    if key in _MOD_KEYS or key == 0:
        return ""
    mods = ev.modifiers()
    if key == Qt.Key.Key_Backtab:
        key = Qt.Key.Key_Tab
    name = QKeySequence(int(key)).toString(QKeySequence.SequenceFormat.PortableText)
    if mods & Qt.KeyboardModifier.ShiftModifier and name in _SHIFTED:
        name = _SHIFTED[name]
    if name == "Enter":
        name = "Return"
    parts = []
    if mods & Qt.KeyboardModifier.ControlModifier:
        parts.append("Ctrl")
    if mods & Qt.KeyboardModifier.ShiftModifier:
        parts.append("Shift")
    if mods & Qt.KeyboardModifier.AltModifier:
        parts.append("Alt")
    if mods & Qt.KeyboardModifier.MetaModifier:
        parts.append("Meta")
    return "+".join(parts + [name])


class _KeyFilter(QObject):
    """Gives the focused Monaco editor the keys of its keymap even when an IDE shortcut has them."""

    def __init__(self, ext):
        super().__init__(ext.win)
        self.ext = ext
        self.chord_until = 0.0

    def _in_editor(self, obj) -> bool:
        cls = _monaco_class()
        if cls is None:
            return False
        w = obj if isinstance(obj, QWidget) else None
        n = 0
        while w is not None and n < 6:
            if isinstance(w, cls):
                return True
            w = w.parentWidget()
            n += 1
        return False

    def eventFilter(self, obj, ev):
        et = ev.type()
        if et != QEvent.Type.ShortcutOverride and et != QEvent.Type.KeyPress:
            return False
        fw = QApplication.focusWidget()
        if fw is None or obj is not fw or not self._in_editor(fw):
            return False
        try:
            if fw.window() is not self.ext.win:
                return False
        except RuntimeError:
            return False
        k = key_text(ev)
        if not k:
            return False
        km = self.ext.keymap
        now = time.monotonic()
        if et == QEvent.Type.KeyPress:
            if k in CHORD_PREFIX.get(km, ()):
                self.chord_until = now + 2.0
            elif self.chord_until:
                self.chord_until = 0.0
            return False
        if self.chord_until and now < self.chord_until:
            ev.accept()                    # second key of an editor chord (Ctrl+K Ctrl+S ...)
            return True
        if k in RESERVED.get(km, ()):
            ev.accept()
            return True
        return False

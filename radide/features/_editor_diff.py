"""Diff view and file comparison (editor_extras.py)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from PyQt6.QtGui import QAction, QGuiApplication, QKeySequence
from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QMessageBox, QToolBar, QVBoxLayout, QWidget
from PyQt6.QtCore import QObject, QUrl, Qt, pyqtSignal, pyqtSlot
from dataclasses import dataclass
from ._editor_common import DIFF_HTML, _language, _read_text, _style_toolbar, _theme_mod, _write_text, current_editor


# ============================================================================ Diff tool
@dataclass
class DiffSide:
    text: str
    title: str
    path: Path | None = None
    editable: bool = False
    editor: object = None          # the open editor of this buffer (changes can be applied back to it)
    crlf: bool = False


class _DiffBridge(QObject):
    def __init__(self, view):
        super().__init__()
        self.view = view

    @pyqtSlot()
    def jsReady(self):
        self.view._on_ready()

    @pyqtSlot(str, str)
    def jsChanged(self, side, text):
        self.view._on_changed(side, text)

    @pyqtSlot(str)
    def jsStats(self, js):
        self.view._on_stats(js)


class DiffView(QWidget):
    """A Diff tab: Monaco diff editor with side by side / inline, next / previous change and hunk copy."""
    statsChanged = pyqtSignal(dict)
    ready = pyqtSignal()

    def __init__(self, win, left: DiffSide, right: DiffSide, language: str = "plaintext"):
        super().__init__()
        from PyQt6.QtWebChannel import QWebChannel
        from PyQt6.QtWebEngineWidgets import QWebEngineView
        self.win = win
        self.left, self.right = left, right
        self.language = language
        self.modified = {"left": False, "right": False}
        self.stats = {"count": 0, "current": -1, "added": 0, "removed": 0}
        self._ready = False
        self._pending: list[str] = []
        tb = QToolBar()
        _style_toolbar(tb)
        self.toolbar = tb
        self.a_side = self._act(tb, "Side by Side", self.set_side_by_side, checkable=True, checked=True,
                                tip="Side by side or inline view")
        self.a_ws = self._act(tb, "Ignore Whitespace", lambda on: self.js(f"rdIgnoreWs({json.dumps(on)});"),
                              checkable=True, tip="Ignore leading/trailing whitespace changes")
        tb.addSeparator()
        self._act(tb, "↑ Previous", lambda: self.js("rdNav('previous');"), "Shift+Alt+F5", "Previous change")
        self._act(tb, "↓ Next", lambda: self.js("rdNav('next');"), "Alt+F5", "Next change")
        tb.addSeparator()
        self.a_revert = self._act(tb, "Revert Change →", lambda: self.copy_hunk("toRight"), "Ctrl+Alt+Right",
                                  "Revert this change on the right side (copy the left text to the right)")
        self.a_accept = self._act(tb, "← Accept Change", lambda: self.copy_hunk("toLeft"), "Ctrl+Alt+Left",
                                  "Accept this change into the left side (copy the right text to the left)")
        tb.addSeparator()
        self._act(tb, "Swap Sides", self.swap, tip="Exchange the left and right side")
        self.a_save_left = self._act(tb, "Save Left", lambda: self.save_side("left"), tip="Write the left side to its file")
        self.a_save_right = self._act(tb, "Save Right", lambda: self.save_side("right"),
                                      tip="Write the right side to its file / apply it to the open editor")
        self.info = QLabel()
        self.info.setContentsMargins(8, 0, 8, 0)
        self.titles = QLabel()
        self.titles.setContentsMargins(6, 2, 6, 2)
        _theme_mod().role(self.titles, "muted")
        self.view = QWebEngineView()
        self.bridge = _DiffBridge(self)
        self.channel = QWebChannel(self)
        self.channel.registerObject("radDiff", self.bridge)
        self.view.page().setWebChannel(self.channel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addWidget(tb, 1)
        bar.addWidget(self.info)
        lay.addLayout(bar)
        lay.addWidget(self.titles)
        lay.addWidget(self.view, 1)
        self._update_titles()
        self.view.load(QUrl.fromLocalFile(str(DIFF_HTML)))
        _theme_mod().changed.connect(self._on_theme)

    def _act(self, tb, text, fn, shortcut=None, tip="", checkable=False, checked=False):
        a = QAction(text, self)
        a.setCheckable(checkable)
        if checkable:
            a.setChecked(checked)
            a.toggled.connect(fn)
        else:
            a.triggered.connect(lambda *_: fn())
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
            a.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            tip = f"{tip} ({shortcut})"
        a.setToolTip(tip or text)
        tb.addAction(a)
        self.addAction(a)
        return a

    # ---------------------------------------------------------------- js plumbing
    def js(self, code: str, callback=None):
        if not self._ready:
            self._pending.append(code)
            return
        if callback is None:
            self.view.page().runJavaScript(code)
        else:
            self.view.page().runJavaScript(code, callback)

    def _on_ready(self):
        self._ready = True
        page = self.view.page()
        page.runJavaScript(f"rdSet({json.dumps(self.left.text)}, {json.dumps(self.right.text)}, "
                           f"{json.dumps(self.language)}, {json.dumps(self.left.editable)}, "
                           f"{json.dumps(self.right.editable)});")
        self._on_theme()
        try:
            from .settings import get
            fam, size = get(self.win, "editor_font"), get(self.win, "editor_font_size")
            page.runJavaScript(f"rdFont({json.dumps(fam)}, {int(size) + 3});")
        except Exception:  # noqa: BLE001
            pass
        for c in self._pending:
            page.runJavaScript(c)
        self._pending.clear()
        self.ready.emit()

    def _on_theme(self, *_):
        from PyQt6 import sip
        if sip.isdeleted(self) or not self._ready:
            return
        self.view.page().runJavaScript(f"rdTheme({json.dumps(_theme_mod().monaco_theme())});")

    def _on_changed(self, side, text):
        s = self.left if side == "left" else self.right
        if s.text == text:
            return
        s.text = text
        self.modified[side] = True
        self._update_titles()

    def _on_stats(self, js):
        try:
            self.stats = json.loads(js)
        except ValueError:
            return
        n, cur = self.stats.get("count", 0), self.stats.get("current", -1)
        where = f"change {cur + 1} of {n}" if n and cur >= 0 else ("no differences" if not n else f"{n} changes")
        self.info.setText(f"{where}   +{self.stats.get('added', 0)} -{self.stats.get('removed', 0)}")
        self.statsChanged.emit(self.stats)

    def _update_titles(self):
        def t(s, side):
            mark = "*" if self.modified[side] else ""
            ro = "" if s.editable else " (read-only)"
            return f"{s.title}{mark}{ro}"
        self.titles.setText(f"Left: {t(self.left, 'left')}      ↔      Right: {t(self.right, 'right')}")
        self.a_save_left.setEnabled(self.left.editable and (self.left.path is not None or self.left.editor is not None))
        self.a_save_right.setEnabled(self.right.editable and (self.right.path is not None or self.right.editor is not None))
        i = self.win.tabs.indexOf(self)
        if i >= 0:
            base = self.win.tabs.tabText(i).rstrip("*")
            self.win.tabs.setTabText(i, base + ("*" if self.is_modified() else ""))

    # ---------------------------------------------------------------- commands
    def set_side_by_side(self, on: bool):
        self.js(f"rdSideBySide({json.dumps(bool(on))});")

    def copy_hunk(self, direction: str, index: int | None = None):
        dst = self.right if direction == "toRight" else self.left
        if not dst.editable:
            if direction == "toLeft":            # read-only left (HEAD / saved): accept = keep it, go on
                self.js("rdNav('next');")
            return
        self.js(f"rdHunk({json.dumps(direction)}, {json.dumps(index)});")

    def swap(self):
        self.left, self.right = self.right, self.left
        self.modified = {"left": self.modified["right"], "right": self.modified["left"]}
        self.js(f"rdSet({json.dumps(self.left.text)}, {json.dumps(self.right.text)}, {json.dumps(self.language)}, "
                f"{json.dumps(self.left.editable)}, {json.dumps(self.right.editable)});")
        self._update_titles()

    def set_texts(self, left: str | None = None, right: str | None = None):
        if left is not None:
            self.left.text = left
            self.js(f"rdSetSide('left', {json.dumps(left)});")
        if right is not None:
            self.right.text = right
            self.js(f"rdSetSide('right', {json.dumps(right)});")

    def save_side(self, side: str) -> bool:
        s = self.left if side == "left" else self.right
        if not s.editable:
            return False
        ed = s.editor
        from PyQt6 import sip
        if ed is not None and not sip.isdeleted(ed):
            if ed.toPlainText() != s.text:
                bps = ed.breakpoints() if hasattr(ed, "breakpoints") else []
                ed.setText(s.text)
                if hasattr(ed, "set_breakpoints"):
                    ed.set_breakpoints([b for b in bps if b < ed.lines()])
            self.modified[side] = False
            self._update_titles()
            self.win.statusBar().showMessage(f"Applied to the editor of {s.title} (save it with Ctrl+S)", 4000)
            return True
        if s.path is None:
            return False
        try:
            _write_text(s.path, s.text, s.crlf)
        except OSError as e:
            QMessageBox.warning(self, "Diff", f"Cannot save {s.path}:\n{e}")
            return False
        self.modified[side] = False
        self._update_titles()
        self.win.statusBar().showMessage(f"Saved {s.path}", 3000)
        return True

    def is_modified(self) -> bool:
        return any(self.modified[k] and (self.left if k == "left" else self.right).editable for k in self.modified)

    def save(self):
        for side in ("left", "right"):
            if self.modified[side]:
                self.save_side(side)

    def maybe_close(self) -> bool:
        if not self.is_modified():
            return True
        r = QMessageBox.question(self, "Diff", "Save the changes made in the comparison?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                 QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Cancel:
            return False
        if r == QMessageBox.StandardButton.Save:
            self.save()
        return True


def git_head_text(path: Path) -> tuple[str | None, str]:
    """(text of the file at HEAD, error)."""
    path = Path(path).resolve()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run(["git", "-C", str(path.parent), "rev-parse", "--show-toplevel"], capture_output=True,
                           text=True, timeout=15, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"git is not available: {e}"
    if r.returncode != 0:
        return None, "This file is not in a Git repository."
    root = Path(r.stdout.strip()).resolve()
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        return None, "The file is outside the repository."
    r = subprocess.run(["git", "-C", str(root), "show", f"HEAD:{rel}"], capture_output=True, timeout=15,
                       creationflags=flags)
    if r.returncode != 0:
        return None, (r.stderr.decode("utf-8", "replace").strip() or "The file is not in HEAD (new file?).")
    raw = r.stdout
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n"), ""


def open_diff(win, left: DiffSide, right: DiffSide, title: str | None = None, language: str | None = None) -> DiffView:
    lang = language or _language(right.path or left.path or "x.txt")
    view = DiffView(win, left, right, lang)
    title = title or f"{left.title} ↔ {right.title}"
    if hasattr(win, "_show_tab"):
        win._show_tab(view, title)
    else:
        win.tabs.setCurrentIndex(win.tabs.addTab(view, title))
    win.tabs.setTabToolTip(win.tabs.indexOf(view), f"Diff: {left.title}  ↔  {right.title}")
    return view


def _editor_path(ed):
    p = getattr(ed, "path", None)
    return Path(p) if p else None


def _buffer_side(ed, title_suffix=" (editor)") -> DiffSide:
    p = _editor_path(ed)
    return DiffSide(ed.toPlainText(), (p.name if p else "editor") + title_suffix, p, True, ed)


def compare_files(win, a: Path | None = None, b: Path | None = None):
    if a is None:
        start = str(win.project.folder) if getattr(win, "project", None) is not None else ""
        f1, _ = QFileDialog.getOpenFileName(win, "Compare Files - first (left) file", start, "All files (*)")
        if not f1:
            return None
        f2, _ = QFileDialog.getOpenFileName(win, "Compare Files - second (right) file", str(Path(f1).parent), "All files (*)")
        if not f2:
            return None
        a, b = Path(f1), Path(f2)
    ta, ca = _read_text(a)
    tb, cb = _read_text(b)
    return open_diff(win, DiffSide(ta, a.name, a, True, None, ca), DiffSide(tb, b.name, b, True, None, cb))


def _need_editor(win):
    ed = current_editor(win)
    if ed is None:
        QMessageBox.information(win, "Compare", "Open a code file in the editor first.")
    return ed


def compare_with_clipboard(win, clip: str | None = None):
    ed = _need_editor(win)
    if ed is None:
        return None
    clip = QGuiApplication.clipboard().text() if clip is None else clip
    return open_diff(win, DiffSide(clip.replace("\r\n", "\n"), "Clipboard", None, True), _buffer_side(ed),
                     title=f"Clipboard ↔ {(_editor_path(ed) or Path('editor')).name}")


def compare_with_saved(win):
    ed = _need_editor(win)
    if ed is None:
        return None
    p = _editor_path(ed)
    if p is None or not p.is_file():
        QMessageBox.information(win, "Compare", "This file has not been saved yet.")
        return None
    text, crlf = _read_text(p)
    return open_diff(win, DiffSide(text, f"{p.name} (saved)", p, False, None, crlf), _buffer_side(ed),
                     title=f"{p.name}: saved ↔ editor")


def compare_with_head(win):
    ed = _need_editor(win)
    if ed is None:
        return None
    p = _editor_path(ed)
    if p is None:
        return None
    text, err = git_head_text(p)
    if text is None:
        QMessageBox.information(win, "Compare with Git HEAD", err)
        return None
    return open_diff(win, DiffSide(text, f"{p.name} (HEAD)", None, False), _buffer_side(ed),
                     title=f"{p.name}: HEAD ↔ editor")


def compare_with_file(win, other: Path | None = None):
    ed = _need_editor(win)
    if ed is None:
        return None
    if other is None:
        p = _editor_path(ed)
        f, _ = QFileDialog.getOpenFileName(win, "Compare With...", str(p.parent) if p else "", "All files (*)")
        if not f:
            return None
        other = Path(f)
    text, crlf = _read_text(other)
    return open_diff(win, DiffSide(text, other.name, other, True, None, crlf), _buffer_side(ed))

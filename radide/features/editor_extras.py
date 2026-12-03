"""Editor extras: split editor, Diff tool, Hex editor, Snippets manager, macros and keymaps.

- **Split editor** (Window > Split Editor Right / Down, Ctrl+\\ in the editor): the same file in two views of
  one Monaco page. Both views share one text model, so typing in one shows in the other at once.
- **Diff tool** (Tools > Compare): two files, file vs clipboard, file vs saved, file vs Git HEAD, file vs
  another file. Monaco diff editor (radide/web/diff.html): side by side or inline, next / previous change,
  copy a change to the other side (revert / accept hunk), save either side, apply back to the open editor.
- **Hex editor** (File > Open in Hex Editor..., and binary files open there automatically): offset / hex / ASCII
  columns, overwrite or insert, undo / redo, find bytes or text, go to offset, data inspector, save.
- **Snippets** (Tools > Code Snippets Manager...): user snippets per language and global ones in the VS Code
  snippet JSON format (import / export, tab stops $1, placeholders ${1:name}, choices ${1|a,b|}, $0);
  project snippets from <project>/.vscode/*.code-snippets are used too. Edit > Insert Snippet... picks one.
- **Macros** (Tools > Macros): record the keystrokes / editor commands (Ctrl+Shift+R), run the temporary
  macro (Ctrl+Shift+Alt+P), save named macros, Macro Explorer.
- **Keymaps** (Tools > Options > Keyboard): Visual Studio, VS Code, Vim (monaco-vim, bundled in
  radide/web/monaco-vim) and basic Emacs. The multi-cursor keys are the same in every keymap except Vim.

JavaScript side: radide/web/editor_extras.js (window.radex), injected into every Monaco editor page.
"""
from __future__ import annotations

import json
import weakref
from pathlib import Path

from PyQt6.QtCore import QObject, QPoint, Qt, QTimer, pyqtSlot
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFormLayout, QHeaderView, QLabel, QMenu,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from ._editor_common import (KEYMAPS, KEYMAP_KEY, _WINS, _editors, _ext, _js_text, _language, _monaco_class, _tab_widget_of,
    _theme_mod, _win_for, current_editor, is_monaco, rx, rx_eval, user_dir)
from ._editor_snippets import Snippet, SnippetsDialog, parse_snippets, snippet_map, snippets_for, snippets_to_json
from ._editor_keys import KEYMAP_DOCS, MacroExplorer, Macros, _KeyFilter, key_text
from ._editor_diff import (DiffSide, DiffView, _editor_path, compare_files, compare_with_clipboard,
    compare_with_file, compare_with_head, compare_with_saved, git_head_text, open_diff)  # noqa: F401 - re-exported
from ._editor_hex import HexEditorView, HexView, is_binary, open_hex, parse_hex, parse_offset, should_open_hex


# ============================================================================ channel object for editor pages
class _RadxBridge(QObject):
    """Published to each Monaco editor page as `radex` (editor_extras.js -> Python)."""

    def __init__(self, editor):
        super().__init__()
        self._ed = weakref.ref(editor)

    @pyqtSlot(str)
    def jsCommand(self, command):
        ed = self._ed()
        win = _win_for(ed)
        ext = _ext(win) if win is not None else None
        if ed is None or ext is None:
            return
        QTimer.singleShot(0, lambda: ext.command(ed, command))


# ============================================================================ the feature object
class EditorExtras(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.keymap = str(win.settings.value(KEYMAP_KEY, "vscode") or "vscode")
        if self.keymap not in dict(KEYMAPS):
            self.keymap = "vscode"
        self.macros = Macros(self)
        self.rec_label = QLabel()
        T = _theme_mod()
        T.role(self.rec_label, "error")
        self.rec_label.hide()
        win.statusBar().addPermanentWidget(self.rec_label)
        self.filter = _KeyFilter(self)
        QApplication.instance().installEventFilter(self.filter)
        win.destroyed.connect(lambda *_: self._uninstall())

    def _uninstall(self):
        try:
            QApplication.instance().removeEventFilter(self.filter)
        except RuntimeError:
            pass

    # ---------------------------------------------------------------- editor pages
    def config(self, ed=None) -> dict:
        proj = getattr(self.win, "project", None)
        folder = getattr(proj, "folder", None) if proj is not None else None
        return {"keymap": self.keymap, "snippets": snippet_map(folder)}

    def inject(self, ed):
        try:
            ed.page().runJavaScript(_js_text() + f"\n;window.radex && radex.init({json.dumps(self.config(ed))});")
        except Exception as e:  # noqa: BLE001 - extras must never break the editor
            self.win.log(f"[editor extras] {e}")

    def push_snippets(self):
        proj = getattr(self.win, "project", None)
        m = json.dumps(snippet_map(getattr(proj, "folder", None) if proj is not None else None))
        for ed in _editors(self.win):
            rx(ed, f"radex.setSnippets({m});")

    def set_keymap(self, name: str):
        if name not in dict(KEYMAPS):
            name = "vscode"
        self.keymap = name
        self.win.settings.setValue(KEYMAP_KEY, name)
        for ed in _editors(self.win):
            rx(ed, f"radex.setKeymap({json.dumps(name)});")
        self.win.statusBar().showMessage(f"Keymap: {dict(KEYMAPS)[name]}", 3000)

    def command(self, ed, command: str):
        win = self.win
        if command == "save":
            view = _tab_widget_of(win, ed)
            if view is not None:
                win.tabs.setCurrentWidget(view)
                win.save_current()
        elif command == "close":
            view = _tab_widget_of(win, ed)
            if view is not None:
                win._close_tab(win.tabs.indexOf(view))
        elif command == "insertSnippet":
            self.insert_snippet(ed)
        elif command == "snippetsManager":
            self.snippets_manager()
        elif command == "macroToggle":
            self.macros.toggle()
        elif command == "macroPlay":
            self.macros.play()

    # ---------------------------------------------------------------- commands
    def split(self, mode: str):
        ed = current_editor(self.win)
        if not is_monaco(ed):
            self.win.statusBar().showMessage("Split needs the Monaco editor and an open code file", 4000)
            return
        rx(ed, f"radex.setSplit({json.dumps(mode)});")

    def insert_snippet(self, ed=None):
        ed = ed or current_editor(self.win)
        if not is_monaco(ed):
            return
        proj = getattr(self.win, "project", None)
        items = snippets_for(ed.language_id(), getattr(proj, "folder", None) if proj is not None else None)
        m = QMenu(self.win)
        if not items:
            m.addAction("(no snippets for this language)").setEnabled(False)
        for s in items:
            a = m.addAction(f"{s['prefix']}\t{s['name']}")
            a.setToolTip(s["body"])
            a.triggered.connect(lambda _c=False, b=s["body"]: rx(ed, f"radex.insertSnippet({json.dumps(b)});"))
        m.addSeparator()
        m.addAction("Code Snippets Manager...", lambda: self.snippets_manager(ed.language_id()))
        self._snippet_menu = m

        def show(pt):
            x, y, h = (pt or [0, 0, 18]) if isinstance(pt, list) else (0, 0, 18)
            m.popup(ed.mapToGlobal(QPoint(int(x), int(y) + int(h))))
        rx_eval(ed, "radCaretPoint()", show)

    def snippets_manager(self, lang: str | None = None):
        if lang is None:
            ed = current_editor(self.win)
            lang = ed.language_id() if is_monaco(ed) else None
        dlg = SnippetsDialog(self, lang)
        self.win._snippets_dialog = dlg
        dlg.exec()

    def macro_explorer(self):
        dlg = MacroExplorer(self)
        self.win._macro_explorer = dlg
        dlg.exec()

    def open_hex_dialog(self):
        start = str(self.win.project.folder) if getattr(self.win, "project", None) is not None else ""
        f, _ = QFileDialog.getOpenFileName(self.win, "Open in Hex Editor", start, "All files (*)")
        if f:
            open_hex(self.win, Path(f))

    def open_current_hex(self):
        ed = current_editor(self.win)
        p = _editor_path(ed) if ed is not None else None
        w = self.win.tabs.currentWidget()
        p = p or (Path(w.path) if getattr(w, "path", None) else None)
        if p is None or not Path(p).is_file():
            self.open_hex_dialog()
            return
        open_hex(self.win, Path(p))


# ============================================================================ Options page
def _options_page(dlg):
    win = dlg.win
    ext = _ext(win)
    if ext is None:
        return None
    w = QWidget()
    lay = QVBoxLayout(w)
    f = QFormLayout()
    combo = QComboBox()
    for kid, title in KEYMAPS:
        combo.addItem(title, kid)
    combo.setCurrentIndex(max(0, combo.findData(ext.keymap)))
    f.addRow("Editor keymap:", combo)
    lay.addLayout(f)
    note = QLabel("Visual Studio adds the VS 2005-2022 editor keys (Ctrl+K Ctrl+D, Ctrl+L, Ctrl+M Ctrl+M ...). "
                  "VS Code is Monaco's own set. Vim uses monaco-vim (:w saves, :vs splits). Emacs is a basic set. "
                  "While the editor has focus its keymap keys win over IDE menu shortcuts.")
    note.setWordWrap(True)
    _theme_mod().role(note, "muted")
    lay.addWidget(note)
    table = QTableWidget(0, 2)
    table.setHorizontalHeaderLabels(["Command", "Keys"])
    table.verticalHeader().setVisible(False)
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    lay.addWidget(table, 1)

    def fill(*_):
        km = combo.currentData()
        rows = ([] if km == "vim" else [("Multi-cursor: " + a, b) for a, b in KEYMAP_DOCS["common"]]) + KEYMAP_DOCS[km]
        table.setRowCount(len(rows))
        for r, (a, b) in enumerate(rows):
            table.setItem(r, 0, QTableWidgetItem(a))
            table.setItem(r, 1, QTableWidgetItem(b))
    combo.currentIndexChanged.connect(fill)
    fill()
    dlg._keymap_combo = combo

    def apply():
        if combo.currentData() != ext.keymap:
            ext.set_keymap(combo.currentData())
    return w, "Keyboard", apply


# ============================================================================ install
def _find_menu(win, name: str):
    for a in win.menuBar().actions():
        if a.text().replace("&", "").lower() == name.lower() and a.menu() is not None:
            return a.menu()
    return None


class HexFallback:
    """DocumentProvider (radide/extension_points.py, priority FALLBACK): a binary file nobody else opens
    (File > Open, Solution Explorer) goes to the hex editor. Every file type's own editor is asked first -
    a .cur cursor is the image editor's. Like before, the hex editor returns None (the tab is opened)."""

    def __init__(self, win):
        self.win = win

    def can_open(self, path: Path) -> bool:
        try:
            return should_open_hex(path)
        except OSError:
            return False

    def open_document(self, path: Path):
        open_hex(self.win, Path(path))
        return None

    def save_documents(self) -> None:
        return None

    def has_modified_documents(self) -> bool:
        return False


def _on_editor_ready(ed):
    win = _win_for(ed)
    ext = _ext(win) if win is not None else None
    if ext is not None:
        ext.inject(ed)


def install(win) -> None:
    cls = _monaco_class()
    ext = EditorExtras(win)
    win._editor_extras = ext
    _WINS.append(weakref.ref(win))
    if cls is not None:
        if "radex" not in cls.channel_objects:
            cls.channel_objects["radex"] = lambda ed: _RadxBridge(ed)
        if _on_editor_ready not in cls.ready_hooks:
            cls.ready_hooks.append(_on_editor_ready)
        for ed in _editors(win):                       # editors that were ready before this feature
            if getattr(ed, "_ready", False):
                ext.inject(ed)

    from . import settings as S
    if _options_page not in S.PAGE_HOOKS:
        S.PAGE_HOOKS.append(_options_page)

    mb = win.menuBar()
    # Window menu (Visual Studio): split
    wm = _find_menu(win, "Window")
    if wm is None:
        help_menu = _find_menu(win, "Help")
        wm = QMenu("&Window", win)
        if help_menu is not None:
            mb.insertMenu(help_menu.menuAction(), wm)
        else:
            mb.addMenu(wm)
    else:
        wm.addSeparator()
    ext.a_split_right = wm.addAction("Split Editor &Right\tCtrl+\\", lambda: ext.split("right"))
    ext.a_split_down = wm.addAction("Split Editor &Down", lambda: ext.split("down"))
    ext.a_unsplit = wm.addAction("&Remove Split", lambda: ext.split("none"))

    # File: hex editor
    fm = getattr(win, "file_menu", None) or _find_menu(win, "File")
    if fm is not None:
        before = next((a for a in fm.actions() if a.menu() is getattr(win, "recent_menu", None)), None)
        hm = QMenu("Open in &Hex Editor", fm)
        hm.addAction("File...", ext.open_hex_dialog)
        hm.addAction("Current File", ext.open_current_hex)
        if before is not None:
            fm.insertMenu(before, hm)
        else:
            fm.addMenu(hm)
        ext.hex_menu = hm

    # Edit: snippets
    em = _find_menu(win, "Edit")
    if em is not None:
        em.addSeparator()
        em.addAction("Insert Snippet...", lambda: ext.insert_snippet())

    tools = _find_menu(win, "Tools")
    if tools is not None:
        cm = tools.addMenu("&Compare (Diff)")
        cm.addAction("Compare Files...", lambda: compare_files(win))
        cm.addAction("Compare Current File with Saved", lambda: compare_with_saved(win))
        cm.addAction("Compare Current File with Git HEAD", lambda: compare_with_head(win))
        cm.addAction("Compare Current File with Clipboard", lambda: compare_with_clipboard(win))
        cm.addAction("Compare Current File with...", lambda: compare_with_file(win))
        mm = tools.addMenu("&Macros")
        a = mm.addAction("&Record Temporary Macro / Stop", ext.macros.toggle)
        a.setShortcut(QKeySequence("Ctrl+Shift+R"))
        a.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        ext.a_macro_record = a
        a = mm.addAction("R&un Temporary Macro", lambda: ext.macros.play())
        a.setShortcut(QKeySequence("Ctrl+Shift+Alt+P"))
        a.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        ext.a_macro_play = a
        mm.addAction("&Save Temporary Macro...", lambda: ext.macros.save_temp())
        mm.addAction("Macro &Explorer...", ext.macro_explorer)
        tools.addAction("Code &Snippets Manager...", lambda: ext.snippets_manager())
        kmm = tools.addMenu("&Keymap")
        grp = []
        for kid, title in KEYMAPS:
            act = kmm.addAction(title)
            act.setCheckable(True)
            act.setChecked(kid == ext.keymap)
            act.triggered.connect(lambda _c=False, k=kid: ext.set_keymap(k))
            grp.append((kid, act))

        def sync():
            for kid, act in grp:
                act.setChecked(kid == ext.keymap)
        kmm.aboutToShow.connect(sync)
    from ..extension_points import FALLBACK
    win.extension_points.add_document_provider(HexFallback(win), FALLBACK, links=True)


__all__ = ["install", "DiffView", "DiffSide", "open_diff", "compare_files", "compare_with_clipboard",
           "compare_with_saved", "compare_with_head", "compare_with_file", "HexView", "HexEditorView", "open_hex",
           "SnippetsDialog", "Snippet", "parse_snippets", "snippets_to_json", "snippet_map", "Macros",
           "MacroExplorer", "KEYMAPS", "key_text", "git_head_text", "is_binary", "parse_hex", "parse_offset",
           "user_dir", "rx", "rx_eval"]
__all__ += ["_language"]

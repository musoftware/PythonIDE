"""PE / MFC Resource Workbench (a tab in the IDE; radide/features/pe_workbench.py opens it).

Tabs: Resources (tree + editors: dialog designer, menu, string table, accelerators, version, icons /
bitmaps, text, toolbar, dialog init, hex), Code (functions, disassembly with names / strings / callers,
Edit Instruction - same size or smaller, Ghidra pseudo-C when Ghidra is installed), MFC Events (message
maps per class, retarget / remove / add-in-free-slot), Patches (list + revert) and Info.

Every save writes a new file (default <name>_edited.exe); a file that is replaced gets a .bak first.
"""
from __future__ import annotations

import re
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
    QSpinBox, QSplitter, QStackedWidget, QTabWidget, QToolBar, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget)

from . import mfc as M
from . import rc as RC
from . import resources as R
from .document import EditError, PeDocument
from ._ui_common import ROLE, _int, _res_name, mono
from ._ui_dialogs import DialogEditor
from ._protections_ui import ProtectionsPanel
from ._ui_panels import (EditInstructionDialog, FunctionPicker, HexPanel, ImagePanel, MenuEditorPanel,
    TableEditor, TextPanel)


# ============================================================================ the workbench
class PeWorkbench(QWidget):
    modifiedChanged = pyqtSignal(bool)
    message = pyqtSignal(str)
    saved = pyqtSignal(str)

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = Path(path)
        self.doc = PeDocument.open(self.path)
        self.save_path: Path | None = None
        self._was_modified = False
        self._ghidra = {}
        self.doc.listeners.append(self._doc_changed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        tb = QToolBar()
        self.toolbar = tb
        self.a_save = tb.addAction("Save As...", self.save)
        self.a_undo = tb.addAction("Undo", self.undo)
        self.a_redo = tb.addAction("Redo", self.redo)
        tb.addSeparator()
        tb.addAction("Export .rc...", self.export_rc)
        tb.addAction("Import .rc...", self.import_rc)
        tb.addSeparator()
        tb.addAction("Add Resource...", self.add_resource)
        tb.addAction("Delete Resource", self.delete_resource)
        lay.addWidget(tb)
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("padding: 3px")
        lay.addWidget(self.banner)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self._build_resources()
        self._build_code()
        self._build_mfc()
        self._build_protections()
        self._build_patches()
        self._build_info()
        self.tabs.currentChanged.connect(self._tab_changed)
        self.fill_tree()
        self._banner()
        self._update_actions()

    # ---------------------------------------------------------------- doc glue
    def maps(self) -> list:
        try:
            return self.doc.message_maps()
        except Exception:  # noqa: BLE001
            return []

    def analysis_if_ready(self):
        return self.doc._analysis

    def ensure_analysis(self):
        if self.doc._analysis is None:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self.doc.analysis(lambda m: self.message.emit(m))
            finally:
                QApplication.restoreOverrideCursor()
            self.fill_functions()
        return self.doc._analysis

    def is_modified(self) -> bool:
        return self.doc.is_modified()

    def _doc_changed(self) -> None:
        m = self.doc.is_modified()
        if m != self._was_modified:
            self._was_modified = m
            self.modifiedChanged.emit(m)
        self._update_actions()

    def _update_actions(self) -> None:
        self.a_undo.setEnabled(self.doc.can_undo())
        self.a_redo.setEnabled(self.doc.can_redo())

    def after_edit(self, desc: str, reload_tree: bool = False) -> None:
        self.message.emit(desc)
        if reload_tree:
            self.fill_tree(keep=True)
        self.fill_patches()
        self._doc_changed()

    def _banner(self) -> None:
        img = self.doc.img
        parts = [f"{self.path.name}: {img.machine_name} {'DLL' if img.is_dll else 'EXE'}, "
                 f"{len(self.doc.resources)} resources, {len(self.maps())} MFC message maps"]
        warn = []
        if img.has_certificate():
            warn.append("signed - saving removes the digital signature")
        if img.dll_characteristics & 0x4000:
            warn.append("Control Flow Guard is on")
        if img.directory(14)[0]:
            warn.append(".NET assembly - resources only, use the .NET tools for code")
        try:
            prot = self.doc.protections()
            if prot.musoft_profile or any(f.category in ("Protector", "Packer", "Obfuscator") for f in prot.findings):
                warn.append(prot.summary_line())
        except Exception:  # noqa: BLE001
            pass
        self.banner.setText("  |  ".join(parts + warn))

    def undo(self) -> None:
        if self.doc.undo():
            self._reload_views()

    def redo(self) -> None:
        if self.doc.redo():
            self._reload_views()

    def _reload_views(self) -> None:
        self.fill_tree(keep=True)
        self.fill_mfc()
        self.fill_patches()
        if self.tabs.currentWidget() is self.protections_panel:
            self.protections_panel.load(refresh=True)
        self._update_actions()

    # ---------------------------------------------------------------- resources tab
    def _build_resources(self) -> None:
        w = QSplitter()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Resource", "Size"])
        self.tree.setColumnWidth(0, 220)
        self.tree.currentItemChanged.connect(lambda cur, _p: self._open_item(cur))
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        w.addWidget(self.tree)
        self.stack = QStackedWidget()
        self.empty = QLabel("Select a resource on the left.\n\nDialogs open in the designer: drag to move, drag the "
                            "corner to resize, double-click a control to see its MFC event handler code.")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.dlg_editor = DialogEditor(self)
        self.menu_editor = MenuEditorPanel(self)
        self.str_editor = TableEditor(self, ["ID", "Text"], self._apply_strings,
                                      "String table of one language (all blocks). Edit, add or delete rows, then Apply.")
        self.acc_editor = TableEditor(self, ["Key", "Command ID"], self._apply_accel,
                                      "Keys like Ctrl+Shift+F5, Alt+X, Delete, \"a\" (ASCII). Apply writes the table.")
        self.ver_editor = TableEditor(self, ["Name", "Value"], self._apply_version, "Version information.")
        self.ver_file = QLineEdit()
        self.ver_prod = QLineEdit()
        self.ver_editor.extra.addRow("File version:", self.ver_file)
        self.ver_editor.extra.addRow("Product version:", self.ver_prod)
        self.tb_editor = TableEditor(self, ["Button command ID (0 = separator)"], self._apply_toolbar,
                                     "MFC toolbar (RT_TOOLBAR 241): button order of the toolbar bitmap.")
        self.tb_w = QSpinBox()
        self.tb_h = QSpinBox()
        for s in (self.tb_w, self.tb_h):
            s.setRange(1, 256)
        self.tb_editor.extra.addRow("Button width:", self.tb_w)
        self.tb_editor.extra.addRow("Button height:", self.tb_h)
        self.init_editor = TableEditor(self, ["Control ID", "Message", "Text"], self._apply_dlginit,
                                       "MFC dialog init data (RT_DLGINIT 240): strings MFC adds to combo / list boxes "
                                       "(0x403 = CB_ADDSTRING, 0x180 = LB_ADDSTRING).")
        self.img_panel = ImagePanel(self)
        self.text_panel = TextPanel(self)
        self.hex_panel = HexPanel(self)
        for p in (self.empty, self.dlg_editor, self.menu_editor, self.str_editor, self.acc_editor, self.ver_editor,
                  self.tb_editor, self.init_editor, self.img_panel, self.text_panel, self.hex_panel):
            self.stack.addWidget(p)
        w.addWidget(self.stack)
        w.setSizes([240, 900])
        self.tabs.addTab(w, "Resources")

    def fill_tree(self, keep: bool = False) -> None:
        cur = self.tree.currentItem()
        sel = cur.data(0, ROLE) if cur is not None else None
        self.tree.blockSignals(True)
        self.tree.clear()
        groups: dict = {}
        for e in sorted(self.doc.resources, key=lambda e: (R._sort_key(e.type), R._sort_key(e.name), e.lang)):
            groups.setdefault(e.type, []).append(e)
        target = None
        for t, ents in groups.items():
            ti = QTreeWidgetItem([R.type_label(t), str(len(ents))])
            self.tree.addTopLevelItem(ti)
            names: dict = {}
            for e in ents:
                names.setdefault(e.name, []).append(e)
            for n, items in names.items():
                multi = len(items) > 1
                ni = QTreeWidgetItem([R.name_label(n), "" if multi else str(len(items[0].data))])
                ti.addChild(ni)
                if not multi:
                    ni.setData(0, ROLE, items[0].key)
                    ni.setToolTip(0, f"Language {R.lang_label(items[0].lang)}")
                    if sel == items[0].key:
                        target = ni
                    continue
                for e in items:
                    li = QTreeWidgetItem([R.lang_label(e.lang), str(len(e.data))])
                    li.setData(0, ROLE, e.key)
                    ni.addChild(li)
                    if sel == e.key:
                        target = li
        self.tree.blockSignals(False)
        if keep and target is not None:
            self.tree.setCurrentItem(target)
            self._open_item(target)
        elif keep and sel is not None:
            self.stack.setCurrentWidget(self.empty)

    def entry_of(self, key) -> R.ResEntry | None:
        return next((e for e in self.doc.resources if e.key == key), None) if key else None

    def select_resource(self, rtype, name, lang=None) -> bool:
        it = self._find_item(rtype, name, lang)
        if it is None:
            return False
        self.tabs.setCurrentIndex(0)
        self.tree.setCurrentItem(it)
        return True

    def _find_item(self, rtype, name, lang=None):
        def walk(item):
            k = item.data(0, ROLE)
            if k and k[0] == rtype and k[1] == name and (lang is None or k[2] == lang):
                return item
            for i in range(item.childCount()):
                r = walk(item.child(i))
                if r is not None:
                    return r
            return None
        return walk(self.tree.invisibleRootItem())

    def _open_item(self, item) -> None:
        e = self.entry_of(item.data(0, ROLE)) if item is not None else None
        if e is None:
            self.stack.setCurrentWidget(self.empty)
            return
        try:
            self._open_entry(e)
        except Exception as ex:  # noqa: BLE001 - undecodable resource: hex view
            self.message.emit(f"Cannot decode {R.type_label(e.type)} {R.name_label(e.name)} ({ex}); hex view")
            self.hex_panel.load(e)
            self.stack.setCurrentWidget(self.hex_panel)

    def _open_entry(self, e: R.ResEntry) -> None:
        t = e.type
        if t == R.RT_DIALOG:
            self.dlg_editor.load(e)
            self.stack.setCurrentWidget(self.dlg_editor)
        elif t == R.RT_MENU:
            self.menu_editor.load(e)
            self.stack.setCurrentWidget(self.menu_editor)
        elif t == R.RT_STRING:
            self.str_editor.entry = e
            strings = self.doc.strings(e.lang).get(e.lang, {})
            self.str_editor.set_rows([[str(k), v] for k, v in sorted(strings.items())])
            self.stack.setCurrentWidget(self.str_editor)
        elif t == R.RT_ACCELERATOR:
            self.acc_editor.entry = e
            self.acc_editor.set_rows([[a.key_text(), str(a.cmd)] for a in R.parse_accel(e.data)])
            self.stack.setCurrentWidget(self.acc_editor)
        elif t == R.RT_VERSION:
            v = R.parse_version(e.data)
            self.ver_editor.entry = e
            self.ver_file.setText(R.version_string(v.file_version))
            self.ver_prod.setText(R.version_string(v.product_version))
            rows = [[k, val] for items in v.strings.values() for k, val in items.items()]
            self.ver_editor.set_rows(rows)
            self.stack.setCurrentWidget(self.ver_editor)
        elif t == R.RT_TOOLBAR:
            tb = R.parse_toolbar(e.data)
            self.tb_editor.entry = e
            self.tb_w.setValue(tb.width)
            self.tb_h.setValue(tb.height)
            self.tb_editor.set_rows([[str(i)] for i in tb.ids])
            self.stack.setCurrentWidget(self.tb_editor)
        elif t == R.RT_DLGINIT:
            self.init_editor.entry = e
            self.init_editor.set_rows([[str(i.ctrl_id), f"0x{i.msg:X}", i.text] for i in R.parse_dlginit(e.data)])
            self.stack.setCurrentWidget(self.init_editor)
        elif t in (R.RT_GROUP_ICON, R.RT_GROUP_CURSOR, R.RT_BITMAP, R.RT_ICON) or R.png_or_ico_image(e.data):
            self.img_panel.load(e)
            self.stack.setCurrentWidget(self.img_panel)
        elif t in (R.RT_MANIFEST, R.RT_HTML, R.RT_DLGINCLUDE) or (isinstance(t, str) and t in ("XML", "TEXT", "JSON")):
            self.text_panel.load(e)
            self.stack.setCurrentWidget(self.text_panel)
        else:
            self.hex_panel.load(e)
            self.stack.setCurrentWidget(self.hex_panel)

    def _apply_strings(self, ed: TableEditor) -> None:
        out = {}
        for sid, text in ed.rows():
            if not sid.strip():
                continue
            k = _int(sid)
            if not 0 <= k <= 0xFFFF:
                raise ValueError(f"String ID {k} must be 0..65535.")
            if k in out:
                raise ValueError(f"String ID {k} is listed twice.")
            out[k] = text
        self.doc.set_strings(ed.entry.lang, out)
        self.after_edit("String table edited", reload_tree=True)

    def _apply_accel(self, ed: TableEditor) -> None:
        items = []
        for key, cmd in ed.rows():
            if not key.strip():
                continue
            flags, k = R.parse_key_text(key)
            items.append(R.Accel(flags, k, _int(cmd)))
        e = ed.entry
        self.doc.set_resource(e.type, e.name, e.lang, R.build_accel(items))
        self.after_edit("Accelerators edited")

    def _apply_version(self, ed: TableEditor) -> None:
        e = ed.entry
        v = R.parse_version(e.data)
        v.file_version = R.parse_version_string(self.ver_file.text())
        v.product_version = R.parse_version_string(self.ver_prod.text())
        table = next(iter(v.strings), "040904b0")
        v.strings = {table: {k: val for k, val in ed.rows() if k.strip()}}
        self.doc.set_resource(e.type, e.name, e.lang, R.build_version(v))
        self.after_edit("Version information edited")

    def _apply_toolbar(self, ed: TableEditor) -> None:
        e = ed.entry
        ids = [_int(r[0]) for r in ed.rows() if r[0].strip()]
        self.doc.set_resource(e.type, e.name, e.lang, R.build_toolbar(R.Toolbar(self.tb_w.value(), self.tb_h.value(), ids)))
        self.after_edit("Toolbar edited")

    def _apply_dlginit(self, ed: TableEditor) -> None:
        e = ed.entry
        items = [R.text_item(_int(c), t, _int(m)) for c, m, t in ed.rows() if c.strip()]
        self.doc.set_resource(e.type, e.name, e.lang, R.build_dlginit(items))
        self.after_edit("Dialog init data edited")

    def _tree_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        e = self.entry_of(item.data(0, ROLE)) if item is not None else None
        m = QMenu(self)
        if e is not None:
            m.addAction("Export...", lambda: self.export_entry(e))
            m.addAction("Delete Resource", self.delete_resource)
            m.addAction("Copy to Language...", lambda: self.copy_language(e))
        m.addAction("Add Resource...", self.add_resource)
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def current_entry(self) -> R.ResEntry | None:
        it = self.tree.currentItem()
        return self.entry_of(it.data(0, ROLE)) if it is not None else None

    def export_entry(self, e, path: str | None = None) -> Path | None:
        if e is None:
            return None
        data, ext = self.img_panel.file_bytes(e) if e.type in (R.RT_GROUP_ICON, R.RT_GROUP_CURSOR, R.RT_BITMAP,
                                                              R.RT_ICON) else (e.data, ".bin")
        if e.type == R.RT_MANIFEST:
            ext = ".manifest"
        if path is None:
            tname = re.sub(r"[^\w]", "_", R.type_label(e.type))
            default = str(self.path.with_name(f"{tname}_{e.name}{ext}"))
            path, _ = QFileDialog.getSaveFileName(self, "Export Resource", default, f"*{ext};;All files (*.*)")
        if not path:
            return None
        Path(path).write_bytes(data)
        self.message.emit(f"Exported {Path(path).name}")
        return Path(path)

    def delete_resource(self) -> None:
        e = self.current_entry()
        if e is None:
            return
        if QMessageBox.question(self, "Delete Resource", f"Delete {R.type_label(e.type)} {R.name_label(e.name)}?") \
                != QMessageBox.StandardButton.Yes:
            return
        self.doc.remove_resource(e.type, e.name, e.lang)
        self.after_edit("Resource deleted", reload_tree=True)

    def copy_language(self, e) -> None:
        text, ok = QInputDialog.getText(self, "Copy to Language", "Language ID (for example 0x401 Arabic, 0xC01 "
                                        "Arabic - Egypt, 0x409 English):", text="0x401")
        if ok and text.strip():
            try:
                lang = _int(text)
            except ValueError:
                return
            self.doc.set_resource(e.type, e.name, lang, e.data)
            self.after_edit(f"Copied to language {lang}", reload_tree=True)

    def add_resource(self, path: str | None = None, rtype=None, name=None) -> None:
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, "Add Resource from File", "",
                                                  "Icons (*.ico);;Cursors (*.cur);;Bitmaps (*.bmp);;All files (*.*)")
        if not path:
            return
        data = Path(path).read_bytes()
        ext = Path(path).suffix.lower()
        lang = (self.doc.languages() or [0x409])[0]
        if name is None:
            text, ok = QInputDialog.getText(self, "Add Resource", "Resource name or number:",
                                            text=str(self.doc.next_id(R.RT_GROUP_ICON if ext == ".ico" else
                                                                      R.RT_BITMAP if ext == ".bmp" else R.RT_RCDATA)))
            if not ok or not text.strip():
                return
            name = _res_name(text)
        try:
            if ext in (".ico", ".cur") and rtype is None:
                self.doc.add_icon_group(name, lang, data, cursor=ext == ".cur")
            elif ext == ".bmp" and rtype is None:
                self.doc.set_resource(R.RT_BITMAP, name, lang, R.bmp_to_dib(data))
            else:
                self.doc.set_resource(rtype if rtype is not None else R.RT_RCDATA, name, lang, data)
        except ValueError as ex:
            QMessageBox.warning(self, "Add Resource", str(ex))
            return
        self.after_edit("Resource added", reload_tree=True)

    def export_rc(self, folder: str | None = None) -> Path | None:
        if folder is None:
            folder = QFileDialog.getExistingDirectory(self, "Export Resources (.rc) to Folder",
                                                      str(self.path.parent))
        if not folder:
            return None
        p = RC.export_rc(self.doc.resources, folder, self.path.stem)
        self.message.emit(f"Exported {p}")
        return p

    def import_rc(self, path: str | None = None) -> bool:
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, "Import Resources (.rc)", str(self.path.parent),
                                                  "Resource scripts (*.rc);;All files (*.*)")
        if not path:
            return False
        try:
            entries = RC.import_rc(path)
        except (RC.RcError, ValueError, OSError) as e:
            QMessageBox.warning(self, "Import .rc", f"Cannot import {Path(path).name}:\n{e}")
            return False
        self.doc.replace_all_resources(entries)
        self.after_edit(f"Imported {len(entries)} resources from {Path(path).name}", reload_tree=True)
        return True

    # ---------------------------------------------------------------- code tab
    def _build_code(self) -> None:
        w = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.func_filter = QLineEdit()
        self.func_filter.setPlaceholderText("Filter functions (name or address)")
        self.func_filter.textChanged.connect(self._filter_funcs)
        ll.addWidget(self.func_filter)
        self.funcs = QTreeWidget()
        self.funcs.setHeaderLabels(["Address", "Name", "Size"])
        self.funcs.setProperty("i18n_skip_items", True)
        self.funcs.setColumnWidth(0, 110)
        self.funcs.setColumnWidth(1, 220)
        self.funcs.currentItemChanged.connect(lambda cur, _p: cur is not None and self.show_code(cur.data(0, ROLE),
                                                                                                 switch=False))
        ll.addWidget(self.funcs, 1)
        self.side = QTabWidget()
        self.imports_list = QListWidget()
        self.strings_list = QListWidget()
        self.xrefs_list = QListWidget()
        for lw in (self.imports_list, self.strings_list, self.xrefs_list):
            lw.setProperty("i18n_skip_items", True)
            lw.itemDoubleClicked.connect(self._side_activated)
        self.side.addTab(self.xrefs_list, "Called From")
        self.side.addTab(self.imports_list, "Imports")
        self.side.addTab(self.strings_list, "Strings")
        ll.addWidget(self.side, 1)
        w.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.goto = QLineEdit()
        self.goto.setPlaceholderText("Go to address / name")
        self.goto.returnPressed.connect(self._goto)
        bar.addWidget(self.goto)
        for text, fn in (("Edit Instruction...", self.edit_instruction), ("NOP Instruction", self.nop_instruction),
                         ("Follow", self.follow), ("Rename...", self.rename_function),
                         ("Decompile (Ghidra)", self.decompile)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        rl.addLayout(bar)
        self.code_view = QPlainTextEdit()
        self.code_view.setReadOnly(True)
        self.code_view.setFont(mono())
        self.code_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.code_view.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.code_view.mouseDoubleClickEvent = self._code_dbl
        rl.addWidget(self.code_view, 3)
        self.pseudo = QPlainTextEdit()
        self.pseudo.setReadOnly(True)
        self.pseudo.setFont(mono())
        self.pseudo.setPlaceholderText("Pseudo-C (Decompile with Ghidra, when Ghidra is installed)")
        self.pseudo.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        rl.addWidget(self.pseudo, 1)
        w.addWidget(right)
        w.setSizes([340, 800])
        self.code_tab = w
        self.current_func = 0
        self.tabs.addTab(w, "Code")

    def fill_functions(self) -> None:
        an = self.doc._analysis
        if an is None:
            return
        self.funcs.blockSignals(True)
        self.funcs.clear()
        handlers = {e.pfn for m in self.maps() for e in m.entries}
        for va in sorted(an.functions, key=lambda v: (v not in handlers, v)):
            f = an.functions[va]
            it = QTreeWidgetItem([f"{va:08X}", f.name, str(f.size)])
            it.setData(0, ROLE, va)
            if va in handlers:
                it.setForeground(1, QBrush(QColor("#2e7d32")))
            self.funcs.addTopLevelItem(it)
        self.funcs.blockSignals(False)
        self.imports_list.clear()
        for slot, label in sorted(an.imports.items(), key=lambda kv: kv[1].lower()):
            it = QListWidgetItem(f"{label}   [0x{slot:X}]")
            it.setData(ROLE, ("import", slot))
            self.imports_list.addItem(it)
        self.strings_list.clear()
        for va, s in list(sorted(an.strings.items()))[:20000]:
            it = QListWidgetItem(f"{va:08X}  {'L' if s.wide else ''}{s.text[:120]!r}")
            it.setData(ROLE, ("string", va))
            self.strings_list.addItem(it)

    def _filter_funcs(self, text: str) -> None:
        t = text.lower()
        for i in range(self.funcs.topLevelItemCount()):
            it = self.funcs.topLevelItem(i)
            it.setHidden(bool(t) and t not in it.text(0).lower() and t not in it.text(1).lower())

    def show_code(self, va: int, switch: bool = True) -> None:
        an = self.ensure_analysis()
        if va not in an.functions and an.function_at(va) is None:
            an.add_function(va, None, "user")
            an.reclose()
        f = an.function_at(va) or an.functions.get(va)
        self.current_func = f.va if f else va
        self.code_view.setPlainText(an.listing_text(va))
        if f is not None and f.va != va:
            self._select_line(va)
        self.xrefs_list.clear()
        for src in an.xrefs_to(self.current_func)[:500]:
            it = QListWidgetItem(f"{src:08X}  {an.name_of(src)}")
            it.setData(ROLE, ("code", src))
            self.xrefs_list.addItem(it)
        for m in self.maps():
            for e in m.entries:
                if e.pfn == self.current_func:
                    it = QListWidgetItem(f"message map {m.label}: {e.macro()}")
                    it.setData(ROLE, ("mfc", m.va))
                    self.xrefs_list.addItem(it)
        c = self._ghidra.get(self.current_func)
        self.pseudo.setPlainText(c or "")
        if switch:
            self.tabs.setCurrentWidget(self.code_tab)
            self.side.setCurrentWidget(self.xrefs_list)
        self.message.emit(f"{an.name_of(self.current_func)} at 0x{self.current_func:X}")

    def _select_line(self, va: int) -> None:
        doc = self.code_view.document()
        key = f"{va:08X}"
        for i in range(doc.blockCount()):
            b = doc.findBlockByNumber(i)
            if b.text().startswith(key):
                cur = self.code_view.textCursor()
                cur.setPosition(b.position())
                cur.movePosition(cur.MoveOperation.EndOfBlock, cur.MoveMode.KeepAnchor)
                self.code_view.setTextCursor(cur)
                self.code_view.centerCursor()
                return

    def selected_va(self) -> int | None:
        line = self.code_view.textCursor().block().text()
        m = re.match(r"([0-9A-F]{8,16})\s", line)
        return int(m.group(1), 16) if m else None

    def _line_target(self) -> int | None:
        va = self.selected_va()
        if va is None:
            return None
        ln = next(iter(self.doc.analysis().disasm(va, 16, max_lines=1)), None)
        return ln.target if ln is not None else None

    def _code_dbl(self, e) -> None:
        QPlainTextEdit.mouseDoubleClickEvent(self.code_view, e)
        self.follow()

    def follow(self) -> None:
        t = self._line_target()
        if t is not None and self.doc.img.is_code_va(t):
            self.show_code(t)

    def _goto(self) -> None:
        text = self.goto.text().strip()
        an = self.ensure_analysis()
        try:
            va = _int(text)
        except ValueError:
            va = next((v for v, n in an.names.items() if n.lower() == text.lower()), None) or \
                next((v for v, n in an.names.items() if text.lower() in n.lower()), None)
        if va is None or not self.doc.img.valid_va(va):
            self.message.emit(f"Not found: {text}")
            return
        self.show_code(va)
        self._select_line(va)

    def _side_activated(self, item) -> None:
        data = item.data(ROLE)
        if not data:
            return
        kind, va = data
        if kind == "code":
            self.show_code(va)
            self._select_line(va)
        elif kind == "mfc":
            self.tabs.setCurrentWidget(self.mfc_tab)
        else:
            refs = self.doc.analysis().xrefs_to(va)
            if refs:
                self.show_code(refs[0])
                self._select_line(refs[0])
            else:
                self.message.emit("No code reference found.")

    def edit_instruction(self, va: int | None = None, asm: str | None = None, count: int = 1) -> bool:
        va = va if va is not None else self.selected_va()
        if va is None:
            self.message.emit("Click an instruction line first.")
            return False
        if asm is not None:                            # programmatic (tests / scripts)
            self.doc.patch_instructions(va, asm, count)
        else:
            dlg = EditInstructionDialog(self, va)
            if not dlg.exec():
                return False
        self.after_edit(f"Instruction at 0x{va:X} edited")
        self.show_code(self.current_func, switch=False)
        self._select_line(va)
        return True

    def nop_instruction(self) -> None:
        va = self.selected_va()
        if va is None:
            return
        if QMessageBox.question(self, "NOP Instruction", f"Replace the instruction at 0x{va:X} with NOPs?") != \
                QMessageBox.StandardButton.Yes:
            return
        try:
            self.doc.nop_instructions(va, 1)
        except EditError as e:
            QMessageBox.warning(self, "NOP Instruction", str(e))
            return
        self.after_edit(f"NOP at 0x{va:X}")
        self.show_code(self.current_func, switch=False)

    def rename_function(self) -> None:
        an = self.ensure_analysis()
        if not self.current_func:
            return
        text, ok = QInputDialog.getText(self, "Rename Function", "Name:", text=an.name_of(self.current_func))
        if ok and text.strip():
            an.rename(self.current_func, text.strip())
            self.fill_functions()
            self.show_code(self.current_func, switch=False)

    def decompile(self) -> None:
        try:
            from ..firmware.analysis import ghidra
        except Exception:  # noqa: BLE001
            QMessageBox.information(self, "Decompile", "Ghidra support is not available in this IDE build.")
            return
        ok, info = ghidra.available()
        if not ok:
            QMessageBox.information(self, "Decompile", info)
            return
        va = self.current_func
        if not va:
            return
        import tempfile
        import threading
        work = Path(tempfile.mkdtemp(prefix="radpe_ghidra_"))
        self.pseudo.setPlainText("Running Ghidra headless (this can take a few minutes) ...")
        result = {}

        def run():
            result["r"] = ghidra.analyze(self.path, work, raw=False, entries=[va], max_decompile=400)
        t = threading.Thread(target=run, daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(500, poll)
                return
            r = result.get("r")
            if r is None or r.error:
                self.pseudo.setPlainText(f"Ghidra: {r.error if r else 'failed'}")
                return
            for f in r.functions:
                c = r.decompiled.get(f.name)
                if c:
                    self._ghidra[f.address] = c
            self.pseudo.setPlainText(self._ghidra.get(va) or "Ghidra did not decompile this function.")
        QTimer.singleShot(500, poll)

    # ---------------------------------------------------------------- MFC tab
    def _build_mfc(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        info = QLabel("MFC message maps found in the program (class names from RTTI). Each entry links a Windows "
                      "message / control notification / menu command to a handler function. Retarget points an entry "
                      "at another existing function; entries can be removed, and added again only where a removal "
                      "freed a slot (the table is never moved or enlarged).")
        info.setWordWrap(True)
        lay.addWidget(info)
        self.mfc_tree = QTreeWidget()
        self.mfc_tree.setHeaderLabels(["Class / event", "ID", "Handler", "Macro"])
        self.mfc_tree.setProperty("i18n_skip_items", True)
        self.mfc_tree.setColumnWidth(0, 260)
        self.mfc_tree.setColumnWidth(1, 90)
        self.mfc_tree.setColumnWidth(2, 260)
        self.mfc_tree.itemDoubleClicked.connect(lambda it, _c: self._mfc_show(it))
        lay.addWidget(self.mfc_tree, 1)
        row = QHBoxLayout()
        for text, fn in (("Show Handler Code", lambda: self._mfc_show(self.mfc_tree.currentItem())),
                         ("Retarget Handler...", self._mfc_retarget), ("Remove Entry", self._mfc_remove),
                         ("Add Entry...", self._mfc_add), ("Find Dialog", self._mfc_dialog)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        self.mfc_tab = w
        self.tabs.addTab(w, "MFC Events")

    def fill_mfc(self) -> None:
        an = self.doc._analysis
        self.mfc_tree.clear()
        cmds = {}
        for e in self.doc.find(R.RT_MENU):
            try:
                cmds.update(dict(R.menu_commands(R.parse_menu(e.data).items)))
            except Exception:  # noqa: BLE001
                pass
        for m in self.maps():
            base = next((b.label for b in self.maps() if b.va == m.base_map_va), m.base_label or "")
            label = m.label + (" (name guessed)" if m.name_guessed else "")
            free = self.doc.free_slots(m)
            ti = QTreeWidgetItem([label, "", f"base: {base}" if base else "",
                                  f"{len(m.entries)} entries" + (f", {free} free slot(s)" if free else "")])
            ti.setData(0, ROLE, ("map", m.va))
            self.mfc_tree.addTopLevelItem(ti)
            for e in m.entries:
                name = an.name_of(e.pfn) if an else f"sub_{e.pfn:X}"
                idtext = (str(e.id) if e.id == e.last_id else f"{e.id}-{e.last_id}") if e.id or e.last_id else ""
                if e.id in cmds:
                    idtext += f"  ({cmds[e.id]})"
                ci = QTreeWidgetItem([e.event_text(), idtext, name, e.macro(name.split("::")[-1])])
                ci.setData(0, ROLE, ("entry", m.va, e.index))
                ti.addChild(ci)
            ti.setExpanded(bool(m.entries) and not m.name_guessed)

    def _mfc_sel(self, item=None):
        item = item or self.mfc_tree.currentItem()
        if item is None:
            return None, None
        d = item.data(0, ROLE)
        if not d:
            return None, None
        m = next((x for x in self.maps() if x.va == d[1]), None)
        if m is None:
            return None, None
        if d[0] == "entry" and d[2] < len(m.entries):
            return m, m.entries[d[2]]
        return m, None

    def _mfc_show(self, item) -> None:
        m, e = self._mfc_sel(item)
        if e is not None:
            self.show_code(e.pfn)

    def retarget_dialog(self, e: M.MsgEntry, new_pfn: int | None = None) -> bool:
        if new_pfn is None:
            dlg = FunctionPicker(self, f"Retarget {e.event_text()} (ID {e.id})", e.pfn)
            if not dlg.exec() or dlg.value() is None:
                return False
            new_pfn = dlg.value()
            if QMessageBox.question(
                    self, "Retarget Handler",
                    f"Point {e.macro()} at {self.doc.analysis().name_of(new_pfn)}?\n\nThe new function receives the "
                    "same arguments as the old one; pick a handler of the same kind (for example another "
                    "BN_CLICKED / ON_COMMAND handler), or the program may crash. You can Undo, and the original "
                    "file is never changed.") != QMessageBox.StandardButton.Yes:
                return False
        try:
            self.doc.mfc_retarget(e, new_pfn)
        except EditError as ex:
            QMessageBox.warning(self, "Retarget Handler", str(ex))
            return False
        self.after_edit(f"Handler of {e.event_text()} {e.id} -> 0x{new_pfn:X}")
        self.fill_mfc()
        return True

    def _mfc_retarget(self) -> None:
        _m, e = self._mfc_sel()
        if e is not None:
            self.retarget_dialog(e)

    def _mfc_remove(self) -> None:
        m, e = self._mfc_sel()
        if e is None:
            return
        if QMessageBox.question(self, "Remove Entry", f"Remove {e.macro()} from the message map of {m.label}?\n"
                                "The event will no longer be handled by this class.") != QMessageBox.StandardButton.Yes:
            return
        self.doc.mfc_remove_entry(m, e.index)
        self.after_edit(f"Removed {e.macro()}")
        self.fill_mfc()

    def _mfc_add(self) -> None:
        m, _e = self._mfc_sel()
        if m is None:
            return
        if self.doc.free_slots(m) < 1:
            QMessageBox.information(self, "Add Entry", f"The message map of {m.label} has no free slot. An entry can "
                                    "only be added where one was removed before (the table is not moved or enlarged).")
            return
        text, ok = QInputDialog.getText(self, "Add Entry", "Control or command ID (BN_CLICKED / ON_COMMAND):")
        if not ok or not text.strip():
            return
        try:
            cid = _int(text)
        except ValueError:
            return
        dlg = FunctionPicker(self, f"Handler for ID {cid}")
        if not dlg.exec() or dlg.value() is None:
            return
        try:
            self.doc.mfc_add_entry(m, M.WM_COMMAND, 0, cid, None, M.command_signature(self.maps()), dlg.value())
        except EditError as ex:
            QMessageBox.warning(self, "Add Entry", str(ex))
            return
        self.after_edit(f"Added ON_COMMAND({cid})")
        self.fill_mfc()

    def _mfc_dialog(self) -> None:
        m, _e = self._mfc_sel()
        if m is None:
            return
        for e in self.doc.find(R.RT_DIALOG):
            try:
                d = R.parse_dialog(e.data)
            except Exception:  # noqa: BLE001
                continue
            if M.guess_dialog_owner([m], {c.id for c in d.controls}) is m:
                self.select_resource(e.type, e.name, e.lang)
                return
        self.message.emit(f"No dialog matches the controls handled by {m.label}.")

    # ---------------------------------------------------------------- protections / patches / info
    def _build_protections(self) -> None:
        self.protections_panel = ProtectionsPanel(self)
        self.tabs.addTab(self.protections_panel, "Protections")

    def _build_patches(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QLabel("Code and message-map changes in this session (resources are listed in the tree). "
                             "Undo works for every change; Revert undoes one patch."))
        self.patch_list = QListWidget()
        self.patch_list.setProperty("i18n_skip_items", True)
        lay.addWidget(self.patch_list, 1)
        b = QPushButton("Revert Patch")
        b.clicked.connect(self._revert)
        lay.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
        self.tabs.addTab(w, "Patches")

    def fill_patches(self) -> None:
        self.patch_list.clear()
        for p in self.doc.patches:
            it = QListWidgetItem(f"0x{p.va:X}  {p.desc}")
            it.setData(ROLE, id(p))
            self.patch_list.addItem(it)

    def _revert(self) -> None:
        it = self.patch_list.currentItem()
        if it is None:
            return
        rec = next((p for p in self.doc.patches if id(p) == it.data(ROLE)), None)
        if rec is not None:
            self.doc.revert_patch(rec)
            self.doc.refresh_maps()
            self.after_edit("Patch reverted")
            self.fill_mfc()

    def _build_info(self) -> None:
        self.info_view = QPlainTextEdit()
        self.info_view.setReadOnly(True)
        self.info_view.setFont(mono())
        self.info_view.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.tabs.addTab(self.info_view, "Info")

    def fill_info(self) -> None:
        img = self.doc.img
        lines = [f"File: {self.path}", f"Machine: {img.machine_name}   {'PE32+ (64-bit)' if img.is64 else 'PE32 (32-bit)'}"
                 f"   {'DLL' if img.is_dll else 'EXE'}",
                 f"Image base: 0x{img.image_base:X}   Entry point: 0x{img.entry_va:X}   Subsystem: {img.subsystem}",
                 f"DllCharacteristics: 0x{img.dll_characteristics:04X}"
                 f"{'  ASLR' if img.dll_characteristics & 0x40 else ''}{'  NX' if img.dll_characteristics & 0x100 else ''}"
                 f"{'  CFG' if img.dll_characteristics & 0x4000 else ''}",
                 f"Checksum: 0x{img.checksum:08X} (computed 0x{img.compute_checksum():08X})",
                 f"Signed: {'yes' if img.has_certificate() else 'no'}   Overlay: {len(img.overlay())} bytes", "",
                 "Sections:", f"  {'Name':<9}{'VA':>10}{'VSize':>10}{'Raw':>10}{'RawSize':>10}  Flags"]
        for s in img.sections:
            lines.append(f"  {s.name:<9}{s.vaddr:>10X}{s.vsize:>10X}{s.raw_ptr:>10X}{s.raw_size:>10X}  {s.flags_text()}")
        lines += ["", f"Imports ({len(img.imports())}):"]
        last = None
        for im in img.imports():
            if im.dll != last:
                lines.append(f"  {im.dll}{' (delay-load)' if im.delay else ''}")
                last = im.dll
            lines.append(f"      {im.name}")
        ex = img.exports()
        if ex:
            lines += ["", f"Exports ({len(ex)}):"] + [f"  {e.ordinal:>5}  0x{e.rva:08X}  {e.name}"
                                                      + (f" -> {e.forwarder}" if e.forwarder else "") for e in ex]
        self.info_view.setPlainText("\n".join(lines))

    def _tab_changed(self, i: int) -> None:
        w = self.tabs.widget(i)
        if w is self.code_tab:
            self.ensure_analysis()
            if self.funcs.topLevelItemCount() == 0:
                self.fill_functions()
        elif w is self.mfc_tab:
            self.ensure_analysis()
            self.fill_mfc()
        elif w is self.protections_panel:
            self.protections_panel.load()
        elif w is self.info_view:
            self.fill_info()

    # ---------------------------------------------------------------- save
    def save(self) -> bool:
        default = str(self.save_path or self.doc.default_save_path())
        path, _ = QFileDialog.getSaveFileName(self, "Save Edited Program As", default,
                                              "Programs (*.exe *.dll *.ocx *.cpl);;All files (*.*)")
        if not path:
            return False
        if Path(path).resolve() == self.path.resolve():
            if QMessageBox.question(self, "Save", "Replace the original file? A copy is kept as "
                                    f"{self.path.name}.bak.") != QMessageBox.StandardButton.Yes:
                return False
        try:
            target, notes = self.save_to(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Save", f"Cannot save:\n{e}")
            return False
        QMessageBox.information(self, "Save", f"Saved {target.name}." + ("\n\n" + "\n".join(notes) if notes else ""))
        return True

    def save_to(self, path) -> tuple[Path, list[str]]:
        target, notes = self.doc.save(path)
        self.save_path = target
        self.saved.emit(str(target))
        self._doc_changed()
        self.message.emit(f"Saved {target}")
        return target, notes

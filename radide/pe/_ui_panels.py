"""Menu, table, image, text and hex panels of the PE workbench (ui.py)."""
from __future__ import annotations

import struct
from pathlib import Path
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget)
from PyQt6.QtGui import QPixmap
from PyQt6.QtCore import Qt

from .document import EditError
from . import mfc as M, resources as R
from ._ui_common import ROLE, _int, mono
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ui import PeWorkbench


# ============================================================================ menu editor
class MenuEditorPanel(QWidget):
    def __init__(self, wb: "PeWorkbench"):
        super().__init__()
        self.wb = wb
        self.entry = None
        self.menu: R.Menu | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.info = QLabel()
        lay.addWidget(self.info)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Text", "ID", "Flags", "MFC handler"])
        self.tree.setColumnWidth(0, 260)
        self.tree.setProperty("i18n_skip_items", True)
        self.tree.itemDoubleClicked.connect(self._dbl)
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        for text, fn in (("Add Item", self.add_item), ("Add Submenu", self.add_popup),
                         ("Add Separator", self.add_sep), ("Delete", self.delete), ("Move Up", lambda: self.move(-1)),
                         ("Move Down", lambda: self.move(1)), ("Apply", self.apply), ("Show Handler", self.show_handler)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

    def load(self, entry) -> None:
        self.entry = entry
        self.menu = R.parse_menu(entry.data)
        self.info.setText(("MENUEX" if self.menu.extended else "MENU") + " - edit Text and ID in place, then Apply."
                          " Grey/check flags are kept.")
        self.tree.clear()
        an = self.wb.analysis_if_ready()

        def add(parent, items):
            for it in items:
                hs = M.handlers_for_command(self.wb.maps(), it.id) if it.id and not it.is_popup else []
                hname = ", ".join((an.name_of(e.pfn) if an else f"sub_{e.pfn:X}") for _m, e in hs)
                w = QTreeWidgetItem([("-" * 12) if it.is_separator else it.text,
                                     "" if it.is_popup else str(it.id), f"0x{it.flags:X}", hname])
                w.setData(0, ROLE, it)
                w.setFlags(w.flags() | Qt.ItemFlag.ItemIsEditable)
                (parent.addChild(w) if parent else self.tree.addTopLevelItem(w))
                if it.is_popup:
                    add(w, it.children or [])
        add(None, self.menu.items)
        self.tree.expandAll()

    def _collect(self) -> list:
        def walk(w) -> R.MenuItem:
            old: R.MenuItem = w.data(0, ROLE) or R.MenuItem()
            it = R.MenuItem(old.text, old.id, old.flags, old.state, old.help_id, None)
            if not old.is_separator or w.childCount():
                it.text = w.text(0)
                try:
                    it.id = _int(w.text(1)) if w.text(1).strip() else 0
                except ValueError:
                    raise EditError(f"'{w.text(1)}' is not a number (menu ID of '{w.text(0)}').") from None
            if old.is_popup or w.childCount():
                it.children = [walk(w.child(i)) for i in range(w.childCount())]
            return it
        return [walk(self.tree.topLevelItem(i)) for i in range(self.tree.topLevelItemCount())]

    def apply(self) -> None:
        try:
            self.menu.items = self._collect()
        except EditError as e:
            QMessageBox.warning(self, "Menu", str(e))
            return
        self.wb.doc.set_menu(self.entry.name, self.entry.lang, self.menu)
        self.wb.after_edit("Menu edited")
        self.load(self.wb.doc.get(R.RT_MENU, self.entry.name, self.entry.lang))

    def _new(self, item: R.MenuItem) -> None:
        cur = self.tree.currentItem()
        w = QTreeWidgetItem([item.text, "" if item.is_popup else str(item.id), "0x0", ""])
        w.setData(0, ROLE, item)
        w.setFlags(w.flags() | Qt.ItemFlag.ItemIsEditable)
        if cur is None:
            self.tree.addTopLevelItem(w)
        else:
            data = cur.data(0, ROLE)
            if data is not None and data.is_popup:
                cur.addChild(w)
                cur.setExpanded(True)
            else:
                parent = cur.parent()
                if parent is None:
                    self.tree.insertTopLevelItem(self.tree.indexOfTopLevelItem(cur) + 1, w)
                else:
                    parent.insertChild(parent.indexOfChild(cur) + 1, w)
        self.tree.setCurrentItem(w)

    def _next_id(self) -> int:
        ids = [cid for cid, _p in R.menu_commands(self.menu.items)] if self.menu else []
        return max(ids + [40000]) + 1

    def add_item(self):
        self._new(R.MenuItem("New Item", self._next_id()))

    def add_popup(self):
        self._new(R.MenuItem("New Menu", 0, 0, children=[]))

    def add_sep(self):
        self._new(R.MenuItem("", 0, R.MFT_SEPARATOR if self.menu and self.menu.extended else 0))

    def delete(self):
        cur = self.tree.currentItem()
        if cur is not None:
            (cur.parent() or self.tree.invisibleRootItem()).removeChild(cur)

    def move(self, step: int):
        cur = self.tree.currentItem()
        if cur is None:
            return
        parent = cur.parent() or self.tree.invisibleRootItem()
        i = parent.indexOfChild(cur)
        j = i + step
        if 0 <= j < parent.childCount():
            parent.takeChild(i)
            parent.insertChild(j, cur)
            self.tree.setCurrentItem(cur)

    def _dbl(self, item, col):
        if col == 3:
            self.show_handler()

    def show_handler(self):
        cur = self.tree.currentItem()
        if cur is None:
            return
        try:
            cid = _int(cur.text(1))
        except ValueError:
            return
        hs = M.handlers_for_command(self.wb.maps(), cid)
        if hs:
            self.wb.show_code(hs[0][1].pfn)
        else:
            self.wb.message.emit(f"No MFC ON_COMMAND handler for {cid}.")


# ============================================================================ simple table editors
class TableEditor(QWidget):
    """Two-or-more-column grid with Add / Delete / Apply (strings, accelerators, version strings, dlginit)."""

    def __init__(self, wb, headers: list[str], apply_fn, info: str = ""):
        super().__init__()
        self.wb = wb
        self.apply_fn = apply_fn
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.info = QLabel(info)
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.extra = QFormLayout()
        lay.addLayout(self.extra)
        self.table = QTableWidget(0, len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Stretch)
        self.table.setProperty("i18n_skip_items", True)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, fn in (("Add Row", self.add_row), ("Delete Row", self.del_row), ("Apply", self._apply)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        self.entry = None

    def set_rows(self, rows: list[list[str]]) -> None:
        self.table.setRowCount(0)
        for r in rows:
            self.add_row(r)

    def add_row(self, values=None) -> None:
        i = self.table.rowCount()
        self.table.insertRow(i)
        for c in range(self.table.columnCount()):
            v = values[c] if values and c < len(values) else ""
            self.table.setItem(i, c, QTableWidgetItem(str(v)))

    def del_row(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)

    def rows(self) -> list[list[str]]:
        return [[(self.table.item(r, c).text() if self.table.item(r, c) else "") for c in range(self.table.columnCount())]
                for r in range(self.table.rowCount())]

    def _apply(self) -> None:
        try:
            self.apply_fn(self)
        except (ValueError, EditError) as e:
            QMessageBox.warning(self, "Resources", str(e))


class ImagePanel(QWidget):
    def __init__(self, wb):
        super().__init__()
        self.wb = wb
        self.entry = None
        lay = QVBoxLayout(self)
        self.info = QLabel()
        lay.addWidget(self.info)
        self.view = QLabel()
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setMinimumHeight(160)
        self.view.setStyleSheet("background: #c8c8c8; border: 1px solid #999")
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        self.b_replace = QPushButton("Replace from File...")
        self.b_replace.clicked.connect(self.replace)
        self.b_export = QPushButton("Export...")
        self.b_export.clicked.connect(lambda: self.wb.export_entry(self.entry))
        row.addWidget(self.b_replace)
        row.addWidget(self.b_export)
        row.addStretch()
        lay.addLayout(row)

    def file_bytes(self, e) -> tuple[bytes, str]:
        if e.type in (R.RT_GROUP_ICON, R.RT_GROUP_CURSOR):
            return self.wb.doc.icon_file(e), ".cur" if e.type == R.RT_GROUP_CURSOR else ".ico"
        if e.type == R.RT_BITMAP:
            return R.dib_to_bmp(e.data), ".bmp"
        if e.type == R.RT_ICON:
            return R.group_to_file(struct.pack("<HHHBBBBHHIH", 0, 1, 1, 0, 0, 0, 0, 1, 32, len(e.data), 1),
                                   {1: e.data}), ".ico"
        return e.data, ".png" if R.png_or_ico_image(e.data) else ".bin"

    def load(self, e) -> None:
        self.entry = e
        data, ext = self.file_bytes(e)
        pm = QPixmap()
        ok = pm.loadFromData(data)
        if e.type in (R.RT_GROUP_ICON, R.RT_GROUP_CURSOR):
            sizes = ", ".join(f"{g['w']}x{g['h']} {g['bits']}-bit" for g in R.group_entries(e.data))
            self.info.setText(f"{R.type_label(e.type)} {R.name_label(e.name)}: {sizes}")
        else:
            self.info.setText(f"{R.type_label(e.type)} {R.name_label(e.name)}: {len(e.data)} bytes"
                              + (f", {pm.width()} x {pm.height()}" if ok else ""))
        if ok:
            if pm.width() < 96:
                pm = pm.scaled(pm.width() * 3, pm.height() * 3, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.FastTransformation)
            self.view.setPixmap(pm)
        else:
            self.view.setText("(no preview)")
        self.b_replace.setEnabled(e.type in (R.RT_GROUP_ICON, R.RT_GROUP_CURSOR, R.RT_BITMAP) or ext == ".png")

    def replace(self, path: str | None = None) -> None:
        e = self.entry
        if e is None:
            return
        flt = {R.RT_GROUP_ICON: "Icons (*.ico)", R.RT_GROUP_CURSOR: "Cursors (*.cur)",
               R.RT_BITMAP: "Bitmaps (*.bmp)"}.get(e.type, "Images (*.png)")
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, "Replace Resource", "", flt + ";;All files (*.*)")
        if not path:
            return
        data = Path(path).read_bytes()
        try:
            if e.type in (R.RT_GROUP_ICON, R.RT_GROUP_CURSOR):
                self.wb.doc.replace_icon_group(e, data)
            elif e.type == R.RT_BITMAP:
                self.wb.doc.set_resource(e.type, e.name, e.lang, R.bmp_to_dib(data))
            else:
                self.wb.doc.set_resource(e.type, e.name, e.lang, data)
        except ValueError as ex:
            QMessageBox.warning(self, "Replace", str(ex))
            return
        self.wb.after_edit(f"{R.type_label(e.type)} {R.name_label(e.name)} replaced", reload_tree=True)


class TextPanel(QWidget):
    def __init__(self, wb):
        super().__init__()
        self.wb = wb
        self.entry = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.edit = QPlainTextEdit()
        self.edit.setFont(mono())
        lay.addWidget(self.edit, 1)
        b = QPushButton("Apply")
        b.clicked.connect(self.apply)
        lay.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)

    def load(self, e) -> None:
        self.entry = e
        raw = e.data
        if raw[:2] in (b"\xff\xfe",):
            self.edit.setPlainText(raw[2:].decode("utf-16-le", "replace"))
        else:
            self.edit.setPlainText(raw.decode("utf-8-sig", "replace"))

    def apply(self) -> None:
        e = self.entry
        data = self.edit.toPlainText().encode("utf-8")
        if e.data.startswith(b"\xef\xbb\xbf"):
            data = b"\xef\xbb\xbf" + data
        self.wb.doc.set_resource(e.type, e.name, e.lang, data)
        self.wb.after_edit(f"{R.type_label(e.type)} {R.name_label(e.name)} edited")


class HexPanel(QWidget):
    def __init__(self, wb):
        super().__init__()
        self.wb = wb
        self.entry = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.info = QLabel()
        lay.addWidget(self.info)
        try:
            from ..retro.rom.buffer import HexBuffer
            from ..retro.rom.hexview import HexView
            self._buf_cls = HexBuffer
            self.view = HexView(HexBuffer(b""))
        except Exception:  # noqa: BLE001 - fall back to a read-only dump
            self._buf_cls = None
            self.view = QPlainTextEdit()
            self.view.setReadOnly(True)
            self.view.setFont(mono())
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        b = QPushButton("Apply")
        b.clicked.connect(self.apply)
        row.addWidget(b)
        b2 = QPushButton("Replace from File...")
        b2.clicked.connect(self.replace)
        row.addWidget(b2)
        b3 = QPushButton("Export...")
        b3.clicked.connect(lambda: self.wb.export_entry(self.entry))
        row.addWidget(b3)
        row.addStretch()
        lay.addLayout(row)

    def load(self, e) -> None:
        self.entry = e
        self.info.setText(f"{R.type_label(e.type)} {R.name_label(e.name)} - {len(e.data)} bytes (hex editor)")
        if self._buf_cls is not None:
            self.buf = self._buf_cls(bytes(e.data))
            self.view.set_buffer(self.buf)
        else:
            self.view.setPlainText("\n".join(f"{i:08X}  {e.data[i:i + 16].hex(' ')}" for i in range(0, len(e.data), 16)))

    def current_bytes(self) -> bytes:
        if self._buf_cls is not None:
            return bytes(self.buf.read(0, len(self.buf)))
        return self.entry.data

    def apply(self) -> None:
        e = self.entry
        data = self.current_bytes()
        if data != e.data:
            self.wb.doc.set_resource(e.type, e.name, e.lang, data)
            self.wb.after_edit(f"{R.type_label(e.type)} {R.name_label(e.name)} edited")

    def replace(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Replace Resource", "", "All files (*.*)")
        if path:
            e = self.entry
            self.wb.doc.set_resource(e.type, e.name, e.lang, Path(path).read_bytes())
            self.wb.after_edit(f"{R.type_label(e.type)} {R.name_label(e.name)} replaced", reload_tree=True)


# ============================================================================ code dialogs
class EditInstructionDialog(QDialog):
    def __init__(self, wb: "PeWorkbench", va: int):
        super().__init__(wb)
        self.wb = wb
        self.va = va
        self.setWindowTitle("Edit Instruction")
        self.resize(560, 360)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Address 0x{va:X}. The new code must fit in the instructions it replaces "
                             "(same size or smaller; the rest is filled with NOPs). No code is added to the program."))
        form = QFormLayout()
        self.count = QSpinBox()
        self.count.setRange(1, 16)
        self.count.valueChanged.connect(self._update)
        form.addRow("Instructions to replace:", self.count)
        lay.addLayout(form)
        self.orig = QPlainTextEdit()
        self.orig.setReadOnly(True)
        self.orig.setFont(mono())
        self.orig.setMaximumHeight(90)
        lay.addWidget(QLabel("Original:"))
        lay.addWidget(self.orig)
        lay.addWidget(QLabel("New assembly (one instruction per line):"))
        self.asm = QPlainTextEdit()
        self.asm.setFont(mono())
        self.asm.setMaximumHeight(90)
        self.asm.textChanged.connect(self._update)
        lay.addWidget(self.asm)
        self.preview = QLabel()
        self.preview.setFont(mono())
        self.preview.setWordWrap(True)
        lay.addWidget(self.preview)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        self.ok_btn = bb.button(QDialogButtonBox.StandardButton.Ok)
        lay.addWidget(bb)
        lines = wb.doc.analysis().disasm(va, 32, max_lines=1)
        if lines:
            self.asm.setPlainText(f"{lines[0].mnemonic} {lines[0].op_str}".strip())
        self._update()

    def _update(self) -> None:
        an = self.wb.doc.analysis()
        lines = an.disasm(self.va, 16 * self.count.value() + 16, max_lines=self.count.value())
        self.orig.setPlainText("\n".join(ln.text() for ln in lines))
        try:
            new, old, _l = self.wb.doc.plan_instruction_patch(self.va, self.asm.toPlainText(), self.count.value())
            self.preview.setText(f"{old.hex(' ').upper()}\n-> {new.hex(' ').upper()}")
            self.preview.setStyleSheet("")
            self.ok_btn.setEnabled(True)
        except EditError as e:
            self.preview.setText(str(e))
            self.preview.setStyleSheet("color: #b00020")
            self.ok_btn.setEnabled(False)

    def _ok(self) -> None:
        try:
            self.wb.doc.patch_instructions(self.va, self.asm.toPlainText(), self.count.value())
        except EditError as e:
            QMessageBox.warning(self, "Edit Instruction", str(e))
            return
        self.accept()


class FunctionPicker(QDialog):
    def __init__(self, wb: "PeWorkbench", title: str, current: int = 0):
        super().__init__(wb)
        self.setWindowTitle(title)
        self.resize(520, 460)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Pick an existing function (MFC handlers are listed first). Only functions that "
                             "already exist in the program can be used."))
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter (name or address)")
        lay.addWidget(self.filter)
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        an = wb.doc.analysis()
        handlers = {e.pfn for m in wb.maps() for e in m.entries}
        funcs = sorted(wb.doc.valid_handler_targets(), key=lambda va: (va not in handlers, va))
        for va in funcs:
            it = QListWidgetItem(f"0x{va:X}  {an.name_of(va)}")
            it.setData(ROLE, va)
            self.list.addItem(it)
            if va == current:
                self.list.setCurrentItem(it)
        self.filter.textChanged.connect(self._filter)
        self.list.itemDoubleClicked.connect(lambda _i: self.accept())
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _filter(self, text: str) -> None:
        t = text.lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(t) and t not in it.text().lower())

    def value(self) -> int | None:
        it = self.list.currentItem()
        return it.data(ROLE) if it is not None else None

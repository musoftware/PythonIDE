"""Table data, schema and query views of the database tools (databases.py)."""
from __future__ import annotations

import re
from pathlib import Path
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
    QMessageBox, QPlainTextEdit, QSplitter, QTabWidget, QTableView, QTableWidget,
    QTableWidgetItem, QToolBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, pyqtSignal
from PyQt6.QtGui import QFont, QKeySequence

from ..web_site import databases as D
from ._databases_dialogs import AddColumnDialog
from ._databases_worker import BusyBar, DbWorker, ERROR_COLOR, NULL_BRUSH, SqlHighlighter, _role, _role_clear, _std_icon
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .databases import DatabasesPanel


# =============================================================================== grid model
class TableModel(QAbstractTableModel):
    """One page of a table, editable in place: setData = UPDATE, insert_row = INSERT, delete_rows = DELETE.
    Errors go to the ``error`` signal (and the edit is refused).

    The SQL runs in ``worker`` (a background thread on its own connection). Methods take ``wait``:
    True (the default, for code) = return when done, with the result; False (for buttons) = return at
    once, the grid updates when the data arrives."""
    error = pyqtSignal(str)
    loaded = pyqtSignal()

    def __init__(self, db: D.Database, table: str, page_size: int = 200, parent=None,
                 worker: DbWorker | None = None):
        super().__init__(parent)
        self.db = db                        # helpers (quoting, coerce); the SQL runs on worker.session
        self.worker = worker or DbWorker(db, owns=False, name=table)
        self.table = table
        self.page_size = page_size
        self.offset = 0
        self.where = ""
        self.order_by = ""
        self.descending = False
        self.data_: D.TableData | None = None

    # ------------------------------------------------------------------ loading
    def _select(self, s: D.Database, offset: int, last_page: bool = False) -> D.TableData:
        """Worker thread: one page (``last_page``: the last one, or the page before when ``offset`` is past
        the end)."""
        data = s.select(self.table, self.page_size, offset, self.order_by, self.descending, self.where)
        if last_page and data.total and data.total > offset + self.page_size or (offset and offset >= data.total):
            last = max(0, (max(1, data.total) - 1) // self.page_size * self.page_size)
            if last != offset:
                data = s.select(self.table, self.page_size, last, self.order_by, self.descending, self.where)
        return data

    def _apply(self, data: D.TableData):
        self.beginResetModel()
        self.data_ = data
        self.offset = data.offset
        self.endResetModel()
        self.loaded.emit()

    def _failed(self, e: BaseException):
        self.error.emit(str(e) if isinstance(e, D.DatabaseError) else f"{type(e).__name__}: {e}")

    def load(self, wait: bool = True) -> bool:
        offset = self.offset
        t = self.worker.call(lambda s: self._select(s, offset), self._apply, self._failed, wait=wait,
                             label=f"Loading {self.table}")
        return t.ok if wait else not t.done

    @property
    def columns(self) -> list[D.Column]:
        return self.data_.columns if self.data_ else []

    @property
    def total(self) -> int:
        return self.data_.total if self.data_ else 0

    @property
    def editable(self) -> bool:
        return bool(self.data_ and self.data_.editable)

    def page_count(self) -> int:
        return max(1, (self.total + self.page_size - 1) // self.page_size)

    def page(self) -> int:
        return self.offset // self.page_size + 1

    def go_page(self, page: int, wait: bool = True) -> None:
        page = max(1, min(page, self.page_count()))
        self.offset = (page - 1) * self.page_size
        self.load(wait)

    # ------------------------------------------------------------------ Qt model
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or not self.data_ else len(self.data_.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or not self.data_ else len(self.data_.columns)

    def value(self, row: int, col: int):
        return self.data_.rows[row][col]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not self.data_:
            return None
        v = self.data_.rows[index.row()][index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return D.display_value(v)
        if role == Qt.ItemDataRole.EditRole:
            return "" if v is None else (D.display_value(v) if isinstance(v, (bytes, bytearray, memoryview)) else str(v))
        if role == Qt.ItemDataRole.ForegroundRole and v is None:
            return NULL_BRUSH
        if role == Qt.ItemDataRole.FontRole and v is None:
            f = QFont()
            f.setItalic(True)
            return f
        if role == Qt.ItemDataRole.TextAlignmentRole and isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole and isinstance(v, str) and len(v) > 60:
            return v[:2000]
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if not self.data_:
            return None
        if orientation == Qt.Orientation.Horizontal:
            c = self.data_.columns[section]
            if role == Qt.ItemDataRole.DisplayRole:
                mark = " ▲" if c.name == self.order_by and not self.descending else (
                    " ▼" if c.name == self.order_by else "")
                return ("\U0001F511 " if c.pk else "") + c.name + mark
            if role == Qt.ItemDataRole.ToolTipRole:
                bits = [c.type or "(no type)"]
                if c.pk:
                    bits.append("primary key")
                if c.autoinc:
                    bits.append("auto")
                if c.notnull:
                    bits.append("not null")
                if c.default is not None:
                    bits.append(f"default {c.default}")
                return f"{c.name}: " + ", ".join(bits)
        elif role == Qt.ItemDataRole.DisplayRole:
            return str(self.offset + section + 1)
        return None

    def flags(self, index):
        f = super().flags(index)
        if index.isValid() and self.editable:
            v = self.data_.rows[index.row()][index.column()]
            if not isinstance(v, (bytes, bytearray, memoryview)):
                f |= Qt.ItemFlag.ItemIsEditable
        return f

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or not index.isValid() or not self.editable:
            return False
        r, c = index.row(), index.column()
        col = self.data_.columns[c]
        old = self.data_.rows[r][c]
        if value is None:
            new = None
        else:
            if old is not None and str(value) == str(old):
                return False
            new = self.db.coerce(col, str(value))
        return self._update(r, {col.name: new})

    def set_null(self, index) -> bool:
        if not index.isValid():
            return False
        col = self.data_.columns[index.column()]
        if col.notnull:
            self.error.emit(f"{col.name} cannot be NULL")
            return False
        return self._update(index.row(), {col.name: None})

    def _update(self, r: int, values: dict) -> bool:
        """UPDATE one row (waits: the grid editor needs the answer) and show the stored values."""
        if self.worker.busy:
            self.error.emit("Busy - wait until the current operation has finished (or cancel it)")
            return False
        data = self.data_
        key = data.keys[r]
        names = data.column_names
        new_key = {k: values.get(k, v) for k, v in key.items()} if D.KEY_ALIAS not in key else key

        def work(s: D.Database):
            s.update_row(self.table, key, values)
            # read the row back: types/defaults/triggers applied by the database
            try:
                where, params = s._key_where(new_key)
                cols = ", ".join(s.q(n) for n in names)
                return s._rows(f"SELECT {cols} FROM {s.q(self.table)} WHERE {where}", params)
            except D.DatabaseError:
                return []
        t = self.worker.call(work, wait=True, label=f"Saving {self.table}")
        if not t.ok:
            self.error.emit(t.message)
            return False
        if self.data_ is not data:          # reloaded meanwhile
            return True
        rows = t.value
        if rows and D.KEY_ALIAS not in key:
            data.rows[r] = list(rows[0])
            data.keys[r] = {k: data.rows[r][names.index(k)] for k in key if k in names}
            self.dataChanged.emit(self.index(r, 0), self.index(r, len(names) - 1))
        else:
            self.load()                         # ctid changes after an update: read the page again
        return True

    def insert_row(self, values: dict, wait: bool = True) -> bool:
        """INSERT, then show the last page (where a new row normally is)."""
        offset, last = self.offset, not self.order_by

        def work(s: D.Database):
            s.insert_row(self.table, values)
            return self._select(s, offset, last_page=last)
        t = self.worker.call(work, self._apply, self._failed, wait=wait, label=f"Inserting into {self.table}")
        return t.ok if wait else not t.done

    def delete_rows(self, rows: list[int], wait: bool = True, then=None) -> int:
        """DELETE the rows (by their keys) and reload; ``then(n)`` is called when done (n = rows deleted)."""
        keys = [self.data_.keys[r] for r in sorted(set(rows)) if 0 <= r < len(self.data_.keys)]
        if not keys:
            return 0
        offset = self.offset
        box = {"n": 0}

        def work(s: D.Database):
            box["n"] = s.delete_rows(self.table, keys)
            return self._select(s, offset)

        def ok(data):
            self._apply(data)
            if then is not None:
                then(box["n"])

        def err(e):
            self._failed(e)
            self.load(wait=False)
            if then is not None:
                then(0)
        t = self.worker.call(work, ok, err, wait=wait, label=f"Deleting from {self.table}")
        return box["n"] if wait and t.ok else 0

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        self.sort_by(column, order)

    def sort_by(self, column, order=Qt.SortOrder.AscendingOrder, wait: bool = True):
        if not self.data_ or column < 0:
            return
        self.order_by = self.data_.columns[column].name
        self.descending = order == Qt.SortOrder.DescendingOrder
        self.offset = 0
        self.load(wait)


# =============================================================================== row dialog
class RowDialog(QDialog):
    """New row: one field per column; empty = the column's default (or auto value), NULL box = NULL."""

    def __init__(self, columns: list[D.Column], parent=None, title="New Row"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.columns = columns
        self.edits: dict[str, tuple[QLineEdit, QCheckBox]] = {}
        form = QFormLayout()
        for c in columns:
            e = QLineEdit()
            hint = "auto" if c.autoinc else (f"default {c.default}" if c.default is not None else
                                             ("required" if c.notnull else "empty = NULL"))
            e.setPlaceholderText(hint)
            null = QCheckBox("NULL")
            null.setEnabled(not c.notnull)
            null.toggled.connect(lambda on, e=e: e.setEnabled(not on))
            row = QHBoxLayout()
            row.addWidget(e, 1)
            row.addWidget(null)
            lab = f"{c.name} ({c.type})" if c.type else c.name
            form.addRow(("\U0001F511 " if c.pk else "") + lab + ":", row)
            self.edits[c.name] = (e, null)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(QLabel("Leave a field empty to use the column's default value."))
        lay.addWidget(bb)
        self.resize(460, min(700, 120 + 32 * len(columns)))

    def set_text(self, name: str, text: str) -> None:
        self.edits[name][0].setText(text)

    def values(self, db: D.Database) -> dict:
        out = {}
        for c in self.columns:
            e, null = self.edits[c.name]
            if null.isChecked():
                out[c.name] = None
            elif e.text() != "":
                out[c.name] = db.coerce(c, e.text())
        return out


# =============================================================================== table data view
class TableDataView(QWidget):
    """Document tab with the data of one table (WebMatrix "Data" view)."""

    def __init__(self, panel: "DatabasesPanel", conn: str, db: D.Database, table: str, wait: bool = True):
        super().__init__()
        self.panel, self.conn, self.db, self.table = panel, conn, db, table
        self.worker = DbWorker(db.clone(), name=f"data-{table}")      # own connection for this tab
        self.destroyed.connect(lambda *_a, w=self.worker: w.shutdown())
        self.model = TableModel(db, table, int(panel.settings_value("databases/page_size", 200) or 200), self,
                                worker=self.worker)
        self.model.error.connect(self._error)
        self.model.loaded.connect(self._update_status)
        self.model.loaded.connect(self._first_load)
        self._sized = False
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setSortingEnabled(False)
        self.view.horizontalHeader().setSectionsClickable(True)
        self.view.horizontalHeader().sectionClicked.connect(lambda c: self._sort_by(c, wait=False))
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                  | QAbstractItemView.EditTrigger.EditKeyPressed
                                  | QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.view.setAlternatingRowColors(True)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._menu)
        self.view.verticalHeader().setDefaultSectionSize(22)

        tb = QToolBar()
        tb.setIconSize(tb.iconSize() * 0.8)
        self.a_refresh = tb.addAction(_std_icon(self, "SP_BrowserReload"), "Refresh", lambda: self.refresh(wait=False))
        self.a_refresh.setShortcut(QKeySequence("F5"))
        self.a_refresh.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.addAction(self.a_refresh)
        tb.addSeparator()
        self.a_new = tb.addAction(_std_icon(self, "SP_FileDialogNewFolder"), "New Row",
                                  lambda: self.new_row(wait=False))
        self.a_del = tb.addAction(_std_icon(self, "SP_TrashIcon"), "Delete", lambda: self.delete_selected(wait=False))
        self.a_del.setShortcut(QKeySequence("Ctrl+Delete"))
        self.a_del.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.addAction(self.a_del)
        self.a_null = tb.addAction("Set NULL", lambda: self.set_null())
        tb.addSeparator()
        tb.addAction("Schema", lambda: panel.open_schema(conn, table, wait=False))
        tb.addAction("Query", lambda: panel.open_query(conn, f"SELECT * FROM {db.q(table)}"))
        tb.addAction("Export CSV...", lambda: panel.export_csv(conn, table, wait=False))
        tb.addSeparator()
        tb.addWidget(QLabel(" Filter (WHERE): "))
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("e.g. Price > 10 AND Name LIKE 'A%'  (Enter)")
        self.filter.setMinimumWidth(220)
        self.filter.returnPressed.connect(lambda: self.apply_filter(wait=False))
        tb.addWidget(self.filter)
        bar = QToolBar()
        self.a_first = bar.addAction("|<", lambda: self.model.go_page(1, wait=False))
        self.a_prev = bar.addAction("<", lambda: self.model.go_page(self.model.page() - 1, wait=False))
        self.page_label = QLabel()
        bar.addWidget(self.page_label)
        self.a_next = bar.addAction(">", lambda: self.model.go_page(self.model.page() + 1, wait=False))
        self.a_last = bar.addAction(">|", lambda: self.model.go_page(self.model.page_count(), wait=False))
        bar.addWidget(QLabel("  Rows per page: "))
        self.size = QComboBox()
        self.size.addItems(["50", "100", "200", "500", "1000"])
        self.size.setCurrentText(str(self.model.page_size))
        self.size.currentTextChanged.connect(lambda text: self._page_size(text, wait=False))
        bar.addWidget(self.size)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.busy = BusyBar(self)
        self.busy.attach(self.worker)
        self.worker.busy_changed.connect(self._busy)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(self.busy)
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        row.addWidget(bar)
        row.addWidget(self.status, 1)
        lay.addLayout(row)
        self.status.setText("  Loading...")
        self.model.load(wait)

    def maybe_close(self) -> bool:
        """Closing the tab cancels what is running and closes this tab's connection."""
        return self.panel.view_closing(self)

    def _first_load(self):
        if self._sized or not self.model.columnCount():
            return
        self._sized = True
        self.view.resizeColumnsToContents()
        for i in range(self.model.columnCount()):
            if self.view.columnWidth(i) > 320:
                self.view.setColumnWidth(i, 320)

    def _busy(self, on: bool):
        for a in (self.a_refresh, self.a_new, self.a_del, self.a_null, self.a_first, self.a_prev, self.a_next,
                  self.a_last):
            a.setEnabled(not on)
        self.filter.setEnabled(not on)
        self.size.setEnabled(not on)
        if not on:
            self._update_actions()

    def refresh(self, wait: bool = True):
        self.model.load(wait)

    def apply_filter(self, wait: bool = True):
        self.model.where = self.filter.text().strip()
        self.model.offset = 0
        self.model.load(wait)

    def _page_size(self, text, wait: bool = True):
        try:
            self.model.page_size = max(1, int(text))
        except ValueError:
            return
        self.model.offset = 0
        self.model.load(wait)
        self.panel.set_setting("databases/page_size", self.model.page_size)

    def _sort_by(self, col, wait: bool = True):
        m = self.model
        name = m.columns[col].name if 0 <= col < len(m.columns) else ""
        desc = (not m.descending) if name == m.order_by else False
        m.sort_by(col, Qt.SortOrder.DescendingOrder if desc else Qt.SortOrder.AscendingOrder, wait)

    def _update_status(self):
        m = self.model
        if m.data_ is None:
            return
        first = m.offset + 1 if m.rowCount() else 0
        self.page_label.setText(f"  Page {m.page()} of {m.page_count()}  ")
        ro = "" if m.editable else "  (read-only view)"
        _role_clear(self.status)
        self.status.setText(f"  Rows {first}-{m.offset + m.rowCount()} of {m.total}{ro}")
        self._update_actions()

    def _update_actions(self):
        m = self.model
        if self.worker.busy or m.data_ is None:
            return
        for a in (self.a_new, self.a_del, self.a_null):
            a.setEnabled(m.editable)
        self.a_prev.setEnabled(m.page() > 1)
        self.a_first.setEnabled(m.page() > 1)
        self.a_next.setEnabled(m.page() < m.page_count())
        self.a_last.setEnabled(m.page() < m.page_count())

    def _error(self, text):
        _role(self.status, "error")
        self.status.setText("  " + text)
        self.panel.log(f"[{self.conn}] {self.table}: {text}")

    def selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self.view.selectionModel().selectedIndexes()})

    def new_row(self, values: dict | None = None, wait: bool = True):
        if values is None:
            dlg = RowDialog(self.model.columns, self, f"New Row - {self.table}")
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False
            values = dlg.values(self.db)
        return self.model.insert_row(values, wait)

    def delete_selected(self, confirm: bool = True, wait: bool = True):
        rows = self.selected_rows()
        if not rows:
            return 0
        if confirm and QMessageBox.question(self, "Delete rows", f"Delete {len(rows)} row(s) from {self.table}?") \
                != QMessageBox.StandardButton.Yes:
            return 0

        def done(n):
            if n:
                self.status.setText(f"  {n} row(s) deleted - {self.model.total} left")
        return self.model.delete_rows(rows, wait, then=done)

    def set_null(self):
        for i in self.view.selectionModel().selectedIndexes():
            self.model.set_null(i)

    def _menu(self, pos):
        m = QMenu(self)
        ix = self.view.indexAt(pos)
        idle = not self.worker.busy
        if ix.isValid():
            m.addAction("Copy", lambda: QApplication.clipboard().setText(
                "\n".join("\t".join(self.model.data(self.model.index(r, c)) or "" for c in sorted(
                    {i.column() for i in self.view.selectedIndexes()})) for r in self.selected_rows())))
            m.addAction("Set to NULL", lambda: self.set_null()).setEnabled(self.model.editable and idle)
            m.addSeparator()
        m.addAction("New Row...", lambda: self.new_row(wait=False)).setEnabled(self.model.editable and idle)
        m.addAction("Delete Selected Rows", lambda: self.delete_selected(wait=False)).setEnabled(
            self.model.editable and ix.isValid() and idle)
        m.addSeparator()
        m.addAction("Refresh", lambda: self.refresh(wait=False)).setEnabled(idle)
        m.exec(self.view.viewport().mapToGlobal(pos))


# =============================================================================== schema view
class SchemaView(QWidget):
    def __init__(self, panel: "DatabasesPanel", conn: str, db: D.Database, table: str, wait: bool = True):
        super().__init__()
        self.panel, self.conn, self.db, self.table = panel, conn, db, table
        self.worker = DbWorker(db.clone(), name=f"schema-{table}")    # own connection for this tab
        self.destroyed.connect(lambda *_a, w=self.worker: w.shutdown())
        tb = QToolBar()
        self.a_refresh = tb.addAction(_std_icon(self, "SP_BrowserReload"), "Refresh", lambda: self.refresh(wait=False))
        tb.addSeparator()
        self.a_add = tb.addAction("Add Column...", lambda: self.add_column(wait=False))
        self.a_drop = tb.addAction("Drop Column", lambda: self.drop_column(wait=False))
        tb.addSeparator()
        tb.addAction("Data", lambda: panel.open_table(conn, table, wait=False))
        tb.addAction("Export SQL...", lambda: panel.export_sql(conn, table, wait=False))
        self.busy = BusyBar(self)
        self.busy.attach(self.worker)
        self.worker.busy_changed.connect(self._busy)
        self._view = False
        self.cols = QTableWidget(0, 6)
        self.cols.setHorizontalHeaderLabels(["Column", "Type", "Primary Key", "Not Null", "Default", "Auto"])
        self.cols.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cols.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cols.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.cols.horizontalHeader().setStretchLastSection(True)
        self.idx = QTreeWidget()
        self.idx.setHeaderLabels(["Index / Foreign key", "Columns", "Details"])
        self.idx.setRootIsDecorated(False)
        self.sql = QPlainTextEdit()
        self.sql.setReadOnly(True)
        self.sql.setFont(QFont("Consolas", 10))
        SqlHighlighter(self.sql.document())
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.cols)
        split.addWidget(self.idx)
        split.addWidget(self.sql)
        split.setSizes([300, 120, 160])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(tb)
        lay.addWidget(self.busy)
        lay.addWidget(split, 1)
        self.refresh(wait)

    def maybe_close(self) -> bool:
        """Closing the tab cancels what is running and closes this tab's connection."""
        return self.panel.view_closing(self)

    def _busy(self, on: bool):
        self.a_refresh.setEnabled(not on)
        self.a_add.setEnabled(not on and not self._view)
        self.a_drop.setEnabled(not on and not self._view)

    def refresh(self, wait: bool = True) -> bool:
        table = self.table

        def work(s: D.Database):
            cols = s.columns(table)
            view = s.is_view(table)
            ixs = [] if view else s.indexes(table)
            fks = [] if view else s.foreign_keys(table)
            return cols, view, ixs, fks, s.create_sql(table)
        t = self.worker.call(work, self._show, lambda e: self.sql.setPlainText(f"-- error: {e}"), wait=wait,
                             label=f"Reading the schema of {table}")
        return t.ok if wait else True

    def _show(self, info):
        cols, view, ixs, fks, create = info
        self._view = view
        self.a_add.setEnabled(not view)
        self.a_drop.setEnabled(not view)
        self.cols.setRowCount(len(cols))
        for r, c in enumerate(cols):
            vals = [c.name, c.type, f"yes ({c.pk})" if c.pk > 1 or sum(1 for x in cols if x.pk) > 1 else
                    ("yes" if c.pk else ""), "yes" if c.notnull else "", "" if c.default is None else c.default,
                    "yes" if c.autoinc else ""]
            for k, v in enumerate(vals):
                self.cols.setItem(r, k, QTableWidgetItem(v))
        self.idx.clear()
        for ix in ixs:
            QTreeWidgetItem(self.idx, [ix.name, ", ".join(ix.columns),
                                       "primary key" if ix.primary else ("unique" if ix.unique else "index")])
        for fk in fks:
            QTreeWidgetItem(self.idx, ["FOREIGN KEY", ", ".join(fk.columns),
                                       f"-> {fk.ref_table}({', '.join(fk.ref_columns)})"
                                       + (f" ON DELETE {fk.on_delete}" if fk.on_delete and fk.on_delete != "NO ACTION"
                                          else "")])
        self.sql.setPlainText(create)

    def _ddl(self, title: str, fn, wait: bool):
        def ok(sql):
            self.panel.log(f"[{self.conn}] {sql}")
            self.refresh(wait)
            self.panel.table_changed(self.conn, self.table, wait)
        t = self.worker.call(fn, ok, lambda e: QMessageBox.warning(self, title, str(e)), wait=wait, label=title)
        return t.ok if wait else None

    def add_column(self, wait: bool = True):
        dlg = AddColumnDialog(self.db, self.table, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            col, table = dlg.column(), self.table
            return self._ddl("Add Column", lambda s: s.add_column(table, col), wait)
        return False

    def drop_column(self, wait: bool = True):
        r = self.cols.currentRow()
        if r < 0:
            return False
        name, table = self.cols.item(r, 0).text(), self.table
        if QMessageBox.question(self, "Drop Column", f"Drop column {name} from {self.table}? Its data is lost.") \
                != QMessageBox.StandardButton.Yes:
            return False
        return self._ddl("Drop Column", lambda s: s.drop_column(table, name), wait)


# =============================================================================== query view
class QueryView(QWidget):
    """SQL window: editor + results (one grid per result set) + messages."""

    def __init__(self, panel: "DatabasesPanel", conn: str, db: D.Database, sql: str = ""):
        super().__init__()
        self.panel, self.conn, self.db = panel, conn, db
        # the query window is a session of its own (like SSMS): BEGIN / temp tables / SET survive between runs
        self.worker = DbWorker(db.clone(), name="query")
        self.destroyed.connect(lambda *_a, w=self.worker: w.shutdown())
        self.path: Path | None = None
        self.results: list[D.Result] = []
        self.editor = QPlainTextEdit()
        self.editor.setFont(QFont("Consolas", 10))
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setPlaceholderText("Type SQL here.  F5 / Ctrl+Enter = run (the selection only, if any).  "
                                       "Esc = cancel a running query.")
        self.editor.setPlainText(sql)
        SqlHighlighter(self.editor.document())
        tb = QToolBar()
        a = tb.addAction(_std_icon(self, "SP_MediaPlay"), "Run", lambda: self.run(wait=False))
        a.setShortcuts([QKeySequence("F5"), QKeySequence("Ctrl+Return"), QKeySequence("Ctrl+Enter")])
        a.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.addAction(a)
        self.a_run = a
        self.a_cancel = tb.addAction(_std_icon(self, "SP_MediaStop"), "Cancel", self.cancel)
        self.a_cancel.setShortcut(QKeySequence("Esc"))
        self.a_cancel.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.a_cancel.setEnabled(False)
        self.addAction(self.a_cancel)
        self.busy = BusyBar(self, keep_last=True)
        self.busy.attach(self.worker)
        self.worker.busy_changed.connect(self._busy)
        tb.addSeparator()
        tb.addAction(_std_icon(self, "SP_DialogOpenButton"), "Open .sql...", self.open_file)
        tb.addAction(_std_icon(self, "SP_DialogSaveButton"), "Save .sql...", self.save_file)
        tb.addSeparator()
        self.stop_on_error = QCheckBox("Stop on first error")
        self.stop_on_error.setChecked(True)
        tb.addWidget(self.stop_on_error)
        tb.addWidget(QLabel(f"   Connection: {conn}  ({db.info.describe(panel.base_of(conn))})"))
        self.tabs = QTabWidget()
        self.messages = QPlainTextEdit()
        self.messages.setReadOnly(True)
        self.messages.setFont(QFont("Consolas", 9))
        self.tabs.addTab(self.messages, "Messages")
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.editor)
        split.addWidget(self.tabs)
        split.setSizes([220, 320])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(tb)
        lay.addWidget(self.busy)
        lay.addWidget(split, 1)

    def maybe_close(self) -> bool:
        """Closing the tab cancels what is running and closes this tab's connection."""
        return self.panel.view_closing(self)

    def _busy(self, on: bool):
        self.a_run.setEnabled(not on)
        self.a_cancel.setEnabled(on)

    @property
    def running(self) -> bool:
        return self.worker.busy

    def cancel(self) -> str:
        """Stop the running query (SQLite interrupt / PostgreSQL cancel / MySQL KILL QUERY)."""
        if not self.worker.busy:
            return "idle"
        self.messages.appendPlainText("Cancelling...")
        return self.worker.cancel()

    def sql_to_run(self) -> tuple[str, int]:
        cur = self.editor.textCursor()
        if cur.hasSelection():
            doc = self.editor.document()
            first = doc.findBlock(cur.selectionStart()).blockNumber()
            return cur.selectedText().replace(" ", "\n"), first
        return self.editor.toPlainText(), 0

    def run(self, wait: bool = True) -> list[D.Result]:
        """Run the script (or the selection) in the background. ``wait`` = return the results when done
        (the IDE stays responsive meanwhile); False = return [] at once, the results are shown later."""
        if self.worker.busy:
            if not wait:
                return []                   # one run at a time (Run is disabled meanwhile)
            self.worker.wait_idle()
        sql, line_offset = self.sql_to_run()
        if not sql.strip():
            return []
        stop = self.stop_on_error.isChecked()
        out: list[D.Result] = []

        def ok(results):
            out.extend(self._ran(results, line_offset, wait))

        def err(e):                         # e.g. cannot connect
            r = D.Result(sql.strip(), line=1 + line_offset, error=str(e) or type(e).__name__)
            out.extend(self._ran([r], 0, wait))
        self.messages.setPlainText("Running...")
        self.worker.call(lambda s: s.execute(sql, stop_on_error=stop), ok, err, wait=wait, label="Running the query")
        return out

    def _ran(self, results: list[D.Result], line_offset: int, wait: bool) -> list[D.Result]:
        for r in results:
            r.line += line_offset
        self.show_results(results)
        if any(not re.match(r"\s*(SELECT|PRAGMA|SHOW|EXPLAIN|WITH|DESCRIBE|VALUES)\b", r.statement, re.IGNORECASE)
               for r in results if r.ok):
            self.panel.refresh_connection(self.conn, wait)  # tables may have changed
        return results

    def show_results(self, results: list[D.Result]):
        self.results = results
        while self.tabs.count() > 1:
            w = self.tabs.widget(1)
            self.tabs.removeTab(1)
            w.deleteLater()
        lines = []
        err = None
        for n, r in enumerate(results, 1):
            lines.append(r.message())
            if r.error and err is None:
                err = r
            if r.is_query:
                grid = QTableWidget(len(r.rows), len(r.columns))
                grid.setHorizontalHeaderLabels(r.columns)
                grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
                for i, row in enumerate(r.rows):
                    for j, v in enumerate(row):
                        it = QTableWidgetItem(D.display_value(v))
                        if v is None:
                            it.setForeground(NULL_BRUSH)
                        grid.setItem(i, j, it)
                grid.resizeColumnsToContents()
                self.tabs.addTab(grid, f"Result {n} ({len(r.rows)}{'+' if r.truncated else ''})")
        self.messages.setPlainText("\n".join(lines) or "Nothing to run.")
        if err is not None:
            self.messages.appendHtml(f"<p style='color:{ERROR_COLOR}'><b>Error</b> in the statement at line "
                                     f"{err.line}:<br>{_html(err.error)}<br><code>{_html(err.statement[:300])}</code></p>")
            self.tabs.setCurrentIndex(0)
            self._goto_line(err.line)
        elif self.tabs.count() > 1:
            self.tabs.setCurrentIndex(self.tabs.count() - 1 if len(results) == 1 else 1)
        else:
            self.tabs.setCurrentIndex(0)

    def _goto_line(self, line: int):
        block = self.editor.document().findBlockByNumber(max(0, line - 1))
        if block.isValid():
            cur = self.editor.textCursor()
            cur.setPosition(block.position())
            self.editor.setTextCursor(cur)

    def open_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Open SQL script", str(self.panel.base_of(self.conn) or ""),
                                           "SQL (*.sql);;All files (*.*)")
        if f:
            self.path = Path(f)
            self.editor.setPlainText(D._read_text_file(self.path))

    def save_file(self):
        f, _ = QFileDialog.getSaveFileName(self, "Save SQL script", str(self.path or self.panel.base_of(self.conn)
                                                                        or ""), "SQL (*.sql)")
        if f:
            self.path = Path(f)
            self.path.write_text(self.editor.toPlainText(), encoding="utf-8")


def _html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")

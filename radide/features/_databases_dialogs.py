"""Dialogs of the database tools (databases.py)."""
from __future__ import annotations

import re
from pathlib import Path
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox,
    QStackedWidget, QTableWidget, QTableWidgetItem, QToolBar, QVBoxLayout, QWidget)
from PyQt6.QtGui import QDesktopServices, QFont
from PyQt6.QtCore import QUrl, Qt

from ..web_site import databases as D
from ._databases_worker import SqlHighlighter, _role, _role_clear, _std_icon, run_in_thread
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .databases import DatabasesPanel


# =============================================================================== dialogs
class CreateTableDialog(QDialog):
    """New Table: name + column grid (name, type, PK, auto, not null, unique, default) + SQL preview."""
    HEAD = ["Name", "Type", "Primary Key", "Auto Increment", "Not Null", "Unique", "Default"]

    def __init__(self, db: D.Database, parent=None, name: str = ""):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("New Table")
        self.name = QLineEdit(name or "NewTable")
        self.grid = QTableWidget(0, len(self.HEAD))
        self.grid.setHorizontalHeaderLabels(self.HEAD)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.grid.horizontalHeader().setStretchLastSection(True)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFont("Consolas", 9))
        SqlHighlighter(self.preview.document())
        self.error = QLabel()
        _role(self.error, "error")
        add = QPushButton("Add Column")
        add.clicked.connect(lambda: self.add_column())
        rem = QPushButton("Remove Column")
        rem.clicked.connect(self.remove_column)
        up = QPushButton("Up")
        up.clicked.connect(lambda: self._move(-1))
        down = QPushButton("Down")
        down.clicked.connect(lambda: self._move(1))
        btns = QHBoxLayout()
        for b in (add, rem, up, down):
            btns.addWidget(b)
        btns.addStretch(1)
        self.bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setText("Create")
        self.bb.accepted.connect(self._accept)
        self.bb.rejected.connect(self.reject)
        form = QFormLayout()
        form.addRow("Table name:", self.name)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(self.grid, 1)
        lay.addLayout(btns)
        lay.addWidget(QLabel("SQL:"))
        lay.addWidget(self.preview)
        lay.addWidget(self.error)
        lay.addWidget(self.bb)
        self.name.textChanged.connect(self.update_preview)
        self.grid.itemChanged.connect(self.update_preview)
        auto_type = {"sqlite": "INTEGER", "mysql": "INT", "postgresql": "integer"}.get(db.dialect, "INTEGER")
        text_type = {"sqlite": "TEXT", "mysql": "VARCHAR(255)", "postgresql": "text"}.get(db.dialect, "TEXT")
        self.add_column(D.ColumnDef("Id", auto_type, pk=True, autoinc=True))
        self.add_column(D.ColumnDef("Name", text_type, notnull=True))
        self.resize(780, 520)
        self.update_preview()

    def add_column(self, c: D.ColumnDef | None = None):
        c = c or D.ColumnDef(f"Column{self.grid.rowCount() + 1}",
                             {"mysql": "VARCHAR(255)", "postgresql": "text"}.get(self.db.dialect, "TEXT"))
        self.grid.blockSignals(True)
        r = self.grid.rowCount()
        self.grid.insertRow(r)
        self.grid.setItem(r, 0, QTableWidgetItem(c.name))
        combo = QComboBox()
        combo.setEditable(True)
        combo.addItems(self.db.types)
        combo.setCurrentText(c.type)
        combo.currentTextChanged.connect(self.update_preview)
        self.grid.setCellWidget(r, 1, combo)
        for k, on in ((2, c.pk), (3, c.autoinc), (4, c.notnull), (5, c.unique)):
            it = QTableWidgetItem()
            it.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            self.grid.setItem(r, k, it)
        d = QTableWidgetItem(c.default)
        d.setToolTip("Default value: 0, abc (quoted for you), 'text', CURRENT_TIMESTAMP, (expression)")
        self.grid.setItem(r, 6, d)
        self.grid.blockSignals(False)
        self.update_preview()

    def remove_column(self):
        r = self.grid.currentRow()
        if r >= 0:
            self.grid.removeRow(r)
            self.update_preview()

    def _move(self, delta: int):
        r = self.grid.currentRow()
        defs = self.columns()
        t = r + delta
        if r < 0 or not (0 <= t < len(defs)):
            return
        defs[r], defs[t] = defs[t], defs[r]
        self.grid.setRowCount(0)
        for c in defs:
            self.add_column(c)
        self.grid.setCurrentCell(t, 0)

    def columns(self) -> list[D.ColumnDef]:
        out = []
        for r in range(self.grid.rowCount()):
            def chk(k):
                it = self.grid.item(r, k)
                return it is not None and it.checkState() == Qt.CheckState.Checked
            name = self.grid.item(r, 0).text().strip() if self.grid.item(r, 0) else ""
            combo = self.grid.cellWidget(r, 1)
            default = self.grid.item(r, 6).text() if self.grid.item(r, 6) else ""
            out.append(D.ColumnDef(name, combo.currentText().strip() if combo else "TEXT", chk(2), chk(4), chk(3),
                                   chk(5), default))
        return out

    def sql(self) -> str:
        return self.db.ddl_create_table(self.name.text().strip(), self.columns())

    def update_preview(self, *_):
        try:
            self.preview.setPlainText(self.sql())
            self.error.setText("")
            ok = True
        except D.DatabaseError as e:
            self.preview.setPlainText("")
            self.error.setText(str(e))
            ok = False
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ok)

    def _accept(self):
        try:
            self.sql()
        except D.DatabaseError as e:
            self.error.setText(str(e))
            return
        self.accept()


class AddColumnDialog(QDialog):
    def __init__(self, db: D.Database, table: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle(f"Add Column - {table}")
        self.name = QLineEdit()
        self.type = QComboBox()
        self.type.setEditable(True)
        self.type.addItems(db.types)
        self.type.setCurrentText({"mysql": "VARCHAR(255)", "postgresql": "text"}.get(db.dialect, "TEXT"))
        self.notnull = QCheckBox("Not Null (needs a default when the table has rows)")
        self.unique = QCheckBox("Unique")
        self.unique.setVisible(db.dialect != "sqlite")      # SQLite cannot ADD a UNIQUE column
        self.default = QLineEdit()
        self.default.setPlaceholderText("none  (0, text, 'text', CURRENT_TIMESTAMP ...)")
        self.preview = QLabel()
        self.preview.setStyleSheet("font-family: Consolas;")
        self.preview.setWordWrap(True)
        form = QFormLayout(self)
        form.addRow("Name:", self.name)
        form.addRow("Type:", self.type)
        form.addRow("", self.notnull)
        form.addRow("", self.unique)
        form.addRow("Default:", self.default)
        form.addRow("SQL:", self.preview)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self.table = table
        for w in (self.name, self.default):
            w.textChanged.connect(self._preview)
        self.type.currentTextChanged.connect(self._preview)
        self.notnull.toggled.connect(self._preview)
        self.unique.toggled.connect(self._preview)
        self.resize(480, 260)
        self._preview()

    def column(self) -> D.ColumnDef:
        return D.ColumnDef(self.name.text().strip(), self.type.currentText().strip(), False,
                           self.notnull.isChecked(), False, self.unique.isChecked(), self.default.text())

    def _preview(self, *_):
        self.preview.setText(self.db.ddl_add_column(self.table, self.column()) if self.name.text().strip() else "")


class ConnectionDialog(QDialog):
    """Add / edit a connection: SQLite file (existing or new), MySQL or PostgreSQL server."""

    def __init__(self, panel: "DatabasesPanel", info: D.ConnectionInfo | None = None, base: Path | None = None,
                 parent=None):
        super().__init__(parent)
        self.panel = panel
        self.base = base
        self.setWindowTitle("Database Connection")
        self.kind = QComboBox()
        for k, label in D.KINDS.items():
            avail = "" if D.driver_available(k) else f"  (needs {D.ADAPTERS[k].install_hint})"
            self.kind.addItem(label + avail, k)
        self.name = QLineEdit()
        self.stack = QStackedWidget()
        # sqlite page
        sp = QWidget()
        sf = QFormLayout(sp)
        self.path = QLineEdit()
        self.path.setPlaceholderText("App_Data/site.db")
        browse = QPushButton("Open...")
        browse.clicked.connect(self._browse)
        new = QPushButton("New...")
        new.clicked.connect(self._new_file)
        row = QHBoxLayout()
        row.addWidget(self.path, 1)
        row.addWidget(browse)
        row.addWidget(new)
        sf.addRow("Database file:", row)
        sf.addRow("", QLabel("A file that does not exist yet is created when you connect."))
        # server page
        vp = QWidget()
        vf = QFormLayout(vp)
        self.host = QLineEdit("127.0.0.1")
        self.port = QSpinBox()
        self.port.setRange(0, 65535)
        self.port.setSpecialValueText("default")
        self.user = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.database = QComboBox()
        self.database.setEditable(True)
        self.schema = QLineEdit()
        self.schema.setPlaceholderText("public")
        self.remember = QCheckBox("Remember the password (in the IDE settings, never in the project)")
        store = panel.passwords
        self.remember_note = QLabel("Encrypted for your Windows account (DPAPI)." if store.secure else
                                    "Warning: only obfuscated on this system - anyone with your settings file "
                                    "can read it.")
        self.remember_note.setWordWrap(True)
        _role(self.remember_note, "muted" if store.secure else "error")
        vf.addRow("Server:", self.host)
        vf.addRow("Port:", self.port)
        vf.addRow("User:", self.user)
        vf.addRow("Password:", self.password)
        vf.addRow("Database:", self.database)
        self.schema_label = QLabel("Schema:")
        vf.addRow(self.schema_label, self.schema)
        vf.addRow("", self.remember)
        vf.addRow("", self.remember_note)
        self.stack.addWidget(sp)
        self.stack.addWidget(vp)
        self.status = QLabel()
        self.status.setWordWrap(True)
        test = QPushButton("Test Connection")
        test.clicked.connect(self.test)
        list_db = QPushButton("List Databases")
        list_db.clicked.connect(self.list_databases)
        self.list_db = list_db
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        top = QFormLayout()
        top.addRow("Type:", self.kind)
        top.addRow("Name:", self.name)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.stack)
        brow = QHBoxLayout()
        brow.addWidget(test)
        brow.addWidget(list_db)
        brow.addStretch(1)
        lay.addLayout(brow)
        lay.addWidget(self.status)
        lay.addWidget(bb)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        if info is not None:
            self.kind.setCurrentIndex(max(0, self.kind.findData(info.kind)))
            self.name.setText(info.name)
            self.path.setText(info.path)
            self.host.setText(info.host)
            self.port.setValue(info.port or 0)
            self.user.setText(info.user)
            self.database.setCurrentText(info.database)
            self.schema.setText(info.schema)
            self.remember.setChecked(info.remember_password)
            if info.needs_password:
                self.password.setText(panel.passwords.get(info, panel.key_folder(base)) or "")
        self._kind_changed()
        self.resize(560, 360)

    def _kind_changed(self, *_):
        k = self.kind.currentData()
        self.stack.setCurrentIndex(0 if k == "sqlite" else 1)
        self.schema.setVisible(k == "postgresql")
        self.schema_label.setVisible(k == "postgresql")
        self.list_db.setVisible(k != "sqlite")
        if k == "mysql" and not self.user.text():
            self.user.setText("root")
        if k == "postgresql" and self.user.text() in ("", "root"):
            self.user.setText("postgres")

    def _browse(self):
        f, _ = QFileDialog.getOpenFileName(self, "SQLite database", str(self.base or ""),
                                           "SQLite (*.db *.sqlite *.sqlite3 *.db3 *.sdb);;All files (*.*)")
        if f:
            self.path.setText(f)
            if not self.name.text():
                self.name.setText(Path(f).stem)

    def _new_file(self):
        start = str((self.base / "App_Data" / "site.db") if self.base else "site.db")
        f, _ = QFileDialog.getSaveFileName(self, "New SQLite database", start, "SQLite (*.db *.sqlite)")
        if f:
            self.path.setText(f)
            if not self.name.text():
                self.name.setText(Path(f).stem)

    def info(self) -> D.ConnectionInfo:
        k = self.kind.currentData()
        name = self.name.text().strip() or (Path(self.path.text()).stem if k == "sqlite" else
                                            (self.database.currentText() or k))
        return D.ConnectionInfo(name, k, self.path.text().strip(), self.host.text().strip() or "127.0.0.1",
                                self.port.value(), self.user.text().strip(), self.database.currentText().strip(),
                                self.schema.text().strip(), {}, self.remember.isChecked() and k != "sqlite")

    def _open(self) -> D.Database:
        info = self.info()
        if info.kind == "sqlite" and not info.path:
            raise D.DatabaseError("Choose a database file")
        return D.open_database(info, self.base, self.password.text())

    def _in_thread(self, fn, label: str):
        """Run ``fn()`` in a thread (a slow / unreachable server does not freeze the IDE)."""
        self.status.setText(label + "...")
        buttons = [b for b in self.findChildren(QPushButton) if b.isEnabled()]
        for b in buttons:
            b.setEnabled(False)
        try:
            return run_in_thread(fn, label)
        finally:
            for b in buttons:
                b.setEnabled(True)

    def test(self) -> bool:
        info, base, pw = self.info(), self.base, self.password.text()

        def work():
            if info.kind == "sqlite" and not info.path:
                raise D.DatabaseError("Choose a database file")
            db = D.open_database(info, base, pw)
            try:
                return db.server_version(), len(db.tables())
            finally:
                db.close()
        try:
            ver, n = self._in_thread(work, "Connecting")
        except D.DatabaseError as e:
            _role(self.status, "error")
            self.status.setText(str(e))
            return False
        _role(self.status, "success")
        self.status.setText(f"Connected: {ver}, {n} table(s).")
        return True

    def list_databases(self):
        info = self.info()
        info.database = info.database if info.kind == "mysql" else (info.database or "postgres")
        if info.kind == "mysql":
            info.database = ""
        base, pw = self.base, self.password.text()

        def work():
            db = D.open_database(info, base, pw)
            try:
                return db.databases()
            finally:
                db.close()
        try:
            names = self._in_thread(work, "Reading the databases")
        except D.DatabaseError as e:
            _role(self.status, "error")
            self.status.setText(str(e))
            return
        cur = self.database.currentText()
        self.database.clear()
        self.database.addItems(names)
        self.database.setCurrentText(cur or (names[0] if names else ""))
        _role_clear(self.status)
        self.status.setText(f"{len(names)} database(s).")

    def _accept(self):
        info = self.info()
        if info.kind == "sqlite" and not info.path:
            self.status.setText("Choose a database file")
            return
        self.accept()


class ImportCsvDialog(QDialog):
    def __init__(self, db: D.Database, parent=None, table: str = "", path: str = "", tables: list | None = None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Import CSV")
        self.file = QLineEdit(path)
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        self.table = QComboBox()
        self.table.setEditable(True)
        if tables is None:                  # (the panel reads them in its worker and passes them)
            try:
                tables = db.tables()
            except D.DatabaseError:
                tables = []
        self.table.addItems(tables)
        self.table.setCurrentText(table)
        self.header = QCheckBox("First row has the column names")
        self.header.setChecked(True)
        self.delim = QComboBox()
        for label, d in (("Detect", None), ("Comma ,", ","), ("Semicolon ;", ";"), ("Tab", "\t"), ("Pipe |", "|")):
            self.delim.addItem(label, d)
        self.empty_null = QCheckBox("Empty cells are NULL")
        self.empty_null.setChecked(True)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFont("Consolas", 9))
        self.preview.setMaximumHeight(150)
        row = QHBoxLayout()
        row.addWidget(self.file, 1)
        row.addWidget(browse)
        form = QFormLayout(self)
        form.addRow("CSV file:", row)
        form.addRow("Into table:", self.table)
        form.addRow("", QLabel("A new table name creates the table (column types are guessed)."))
        form.addRow("Delimiter:", self.delim)
        form.addRow("", self.header)
        form.addRow("", self.empty_null)
        form.addRow("Preview:", self.preview)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Import")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self.file.textChanged.connect(self._preview)
        self.resize(560, 420)
        self._preview()

    def _browse(self):
        f, _ = QFileDialog.getOpenFileName(self, "CSV file", "", "CSV (*.csv *.txt *.tsv);;All files (*.*)")
        if f:
            self.file.setText(f)
            if not self.table.currentText():
                self.table.setCurrentText(re.sub(r"\W+", "_", Path(f).stem))

    def _preview(self, *_):
        p = Path(self.file.text())
        try:
            text = D._read_text_file(p) if p.is_file() else ""
        except OSError:
            text = ""
        self.preview.setPlainText("\n".join(text.splitlines()[:8]))

    def options(self) -> dict:
        return dict(table=self.table.currentText().strip(), path=Path(self.file.text().strip()),
                    header=self.header.isChecked(), delimiter=self.delim.currentData(),
                    empty_as_null=self.empty_null.isChecked())


# =============================================================================== Adminer tab
class AdminerTab(QWidget):
    """Adminer in a QWebEngineView (used when there is no web Preview dock)."""

    def __init__(self, url: str):
        super().__init__()
        from PyQt6.QtWebEngineWidgets import QWebEngineView
        self.view = QWebEngineView()
        tb = QToolBar()
        tb.addAction(_std_icon(self, "SP_ArrowBack"), "Back", self.view.back)
        tb.addAction(_std_icon(self, "SP_ArrowForward"), "Forward", self.view.forward)
        tb.addAction(_std_icon(self, "SP_BrowserReload"), "Reload", self.view.reload)
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        tb.addWidget(self.address)
        tb.addAction("Open in Browser", lambda: QDesktopServices.openUrl(self.view.url()))
        self.view.urlChanged.connect(lambda u: self.address.setText(u.toString()))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(self.view, 1)
        self.load(url)

    def load(self, url: str):
        self.view.setUrl(QUrl(url))

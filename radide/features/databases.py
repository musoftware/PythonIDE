"""Databases workspace (WebMatrix "Databases") - docs/CONTRACTS.md section 8.3.

* **Databases** dock: the connections of every open project (``project.radproj`` "databases") and SQLite
  files found in the project folders; tables and views as a tree; right-click menus for everything.
* Document tabs: **table data** (editable grid: edit cells, new row, delete rows, set NULL, filter, sort,
  pages), **schema** (columns, indexes, foreign keys, CREATE statement, add/drop column), **SQL query**
  (run all / selection, several result grids, messages with errors and line numbers, open/save .sql).
* Dialogs: connection (SQLite / MySQL / PostgreSQL, test, remember password encrypted in the IDE settings),
  create table, add column, import CSV. Export table to CSV / SQL, whole database to SQL.
* **Open in Adminer**: the bundled Adminer (radide/web/adminer/) served by ``php -S`` on a private port and
  logged in automatically - shown in the web Preview dock when there is one, else in a tab.

Threads: no SQL runs on the UI thread. Every document tab has a ``DbWorker`` with its own connection
(``db.clone()``), the tree/DDL of a connection use the connection's worker, exports/imports get a connection
of their own. A ``BusyBar`` shows the job, the elapsed time and a Cancel button (``Database.cancel``). Methods
take ``wait``: True (default, for code and tests) returns the result after a local event loop (the IDE keeps
painting); toolbar/menu actions pass False and the result is shown when it arrives.

Engine (no Qt): ``radide/web_site/databases.py``. Other features can use ``win.databases`` (DatabasesPanel):
``add_sqlite(path, project=None)``, ``open_table(conn, table)``, ``open_query(conn, sql="")``,
``open_adminer(conn)``, ``connection(name)``.
"""
from __future__ import annotations

import atexit
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QCursor, QDesktopServices, QKeySequence
from PyQt6.QtWidgets import (QApplication, QDialog, QDockWidget, QFileDialog, QInputDialog, QLabel, QLineEdit,
    QMenu, QMessageBox, QToolBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..web_site import databases as D
from ._databases_worker import BusyBar, DbWorker, ROLE, _std_icon, _task_error, _wait_cursor, run_in_thread
from ._databases_views import QueryView, SchemaView, TableDataView
from ._databases_dialogs import AdminerTab, ConnectionDialog, CreateTableDialog, ImportCsvDialog


# =============================================================================== the panel
KIND_CONN, KIND_TABLE, KIND_VIEW, KIND_FOLDER, KIND_DETECTED, KIND_PROJECT, KIND_LOADING = range(7)


class DatabasesPanel(QWidget):
    """The Databases dock."""
    _log_line = pyqtSignal(str)              # log() from worker threads -> the UI thread

    def __init__(self, win):
        super().__init__()
        self.win = win
        self._log_line.connect(self._log_now)
        settings = getattr(win, "settings", None)
        self.passwords = D.PasswordStore(settings if settings is not None else _MemSettings())
        self.open_dbs: dict[str, D.Database] = {}         # conn id -> connected adapter
        self.session_passwords: dict[str, str] = {}       # conn id -> password typed this session
        self.adminer: D.AdminerServer | None = None
        self.adminer_tab: AdminerTab | None = None
        self.views: dict[tuple, QWidget] = {}             # (kind, conn id, name) -> document widget
        self._query_no = 0
        self.managers: dict[str, D.ConnectionManager] = {}  # project key -> manager
        self.loose: D.ConnectionManager = D.ConnectionManager(None, None)   # connections without a project
        # threads: every open connection has a worker (tree, DDL); exports/imports get a worker with a
        # connection of their own; every document tab has its own worker + connection too.
        self.workers: dict[str, DbWorker] = {}            # conn id -> worker on open_dbs[cid]
        self._jobs: set[DbWorker] = set()                 # running one-off workers (export / import)
        self._connecting: dict[str, DbWorker] = {}
        self.busy = BusyBar(self)

        tb = QToolBar()
        tb.setIconSize(tb.iconSize() * 0.8)
        add = QAction(_std_icon(self, "SP_FileDialogNewFolder"), "New", self)
        menu = QMenu(self)
        menu.addAction("New SQLite Database...", self.new_sqlite_dialog)
        menu.addAction("Add Connection (SQLite / MySQL / PostgreSQL)...", self.add_connection_dialog)
        add.setMenu(menu)
        add.triggered.connect(self.add_connection_dialog)
        tb.addAction(add)
        tb.addAction(_std_icon(self, "SP_BrowserReload"), "Refresh", self.refresh)
        self.a_query = tb.addAction(_std_icon(self, "SP_FileDialogDetailedView"), "New Query",
                                    lambda: self._with_conn(self.open_query))
        self.a_table = tb.addAction(_std_icon(self, "SP_FileDialogListView"), "New Table",
                                    lambda: self._with_conn(lambda c: self.create_table_dialog(c, wait=False)))
        self.a_adminer = tb.addAction(_std_icon(self, "SP_ComputerIcon"), "Open in Adminer",
                                      lambda: self._with_conn(self.open_adminer))
        # local MariaDB / PostgreSQL servers started on demand (radide/web_site/dbservers.py)
        self._local_servers: dict | None = None
        self.a_servers = QAction(_std_icon(self, "SP_DriveNetIcon"), "Local Servers", self)
        self.a_servers.setToolTip("Start / stop a local MariaDB (MySQL) or PostgreSQL server (no Windows service)")
        self.servers_menu = QMenu("Local Servers", self)
        self.servers_menu.aboutToShow.connect(lambda: self.fill_servers_menu(self.servers_menu))
        self.a_servers.setMenu(self.servers_menu)
        self.a_servers.triggered.connect(lambda: self.servers_menu.exec(QCursor.pos()))
        tb.addAction(self.a_servers)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)     # long names keep their extension
        self.tree.itemDoubleClicked.connect(self._dclick)
        self.tree.itemExpanded.connect(self._expanded)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setProperty("radRole", "muted")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(self.tree, 1)
        lay.addWidget(self.busy)
        lay.addWidget(self.info)
        self.refresh()

    # ------------------------------------------------------------------ helpers
    def log(self, text: str):
        # the local database servers (web_site/dbservers.py) log from run_in_thread's worker thread: writing
        # the Output widget from there crashed the IDE (access violation, found by the action crawler)
        if threading.current_thread() is not threading.main_thread():
            try:
                self._log_line.emit(text)
            except RuntimeError:             # the panel is gone
                pass
            return
        self._log_now(text)

    def _log_now(self, text: str):
        try:
            self.win.log(text)
        except Exception:  # noqa: BLE001
            pass

    def settings_value(self, key, default=None):
        s = getattr(self.win, "settings", None)
        return s.value(key, default) if s is not None else default

    def set_setting(self, key, value):
        s = getattr(self.win, "settings", None)
        if s is not None:
            s.setValue(key, value)

    def _projects(self) -> list:
        fn = getattr(self.win, "projects", None)
        try:
            ps = list(fn()) if callable(fn) else []
        except Exception:  # noqa: BLE001
            ps = []
        if not ps and getattr(self.win, "project", None) is not None:
            ps = [self.win.project]
        return ps

    def _pkey(self, project) -> str:
        return str(Path(project.folder).resolve()).lower()

    def manager_for(self, project) -> D.ConnectionManager:
        if project is None:
            return self.loose
        k = self._pkey(project)
        m = self.managers.get(k)
        if m is None or m.project is not project:
            m = self.managers[k] = D.ConnectionManager(project)
        return m

    @staticmethod
    def conn_id(manager: D.ConnectionManager, name: str) -> str:
        return f"{manager.folder or ''}|{name}".lower()

    def _split_id(self, cid: str) -> tuple[D.ConnectionManager, D.ConnectionInfo] | None:
        for m in list(self.managers.values()) + [self.loose]:
            for c in m.connections:
                if self.conn_id(m, c.name) == cid:
                    return m, c
        return None

    def connection(self, name: str, project=None) -> str | None:
        """The id of a connection by name (in ``project`` or any open project)."""
        ms = [self.manager_for(project)] if project is not None else list(self.managers.values()) + [self.loose]
        for m in ms:
            c = m.find(name)
            if c is not None:
                return self.conn_id(m, c.name)
        return None

    def base_of(self, cid: str) -> Path | None:
        s = self._split_id(cid)
        return s[0].folder if s else None

    @staticmethod
    def key_folder(base) -> Path | None:
        return Path(base) if base else None

    def _resolve(self, conn) -> str:
        """Accept a connection id or a connection name."""
        if self._split_id(conn) is not None:
            return conn
        cid = self.connection(conn)
        if cid is None:
            raise D.DatabaseError(f"No connection named {conn!r}")
        return cid

    # ------------------------------------------------------------------ tree
    def refresh(self):
        """Rebuild the tree from the open projects (keeps connections that are open)."""
        expanded = {self._item_key(it) for it in self._all_items() if it.isExpanded()}
        self.tree.clear()
        projects = self._projects()
        keys = {self._pkey(p) for p in projects}
        for k in list(self.managers):
            if k not in keys:
                m = self.managers.pop(k)
                for c in m.connections:
                    self._close_db(self.conn_id(m, c.name))
        groups = [(p, self.manager_for(p)) for p in projects]
        if self.loose.connections:
            groups.append((None, self.loose))
        multi = len(groups) > 1
        found = 0
        for p, m in groups:
            m.load() if p is not None else None
            self._auto_add_site_databases(p, m)
            parent = self.tree.invisibleRootItem()
            if multi:
                parent = QTreeWidgetItem(self.tree, [p.name if p is not None else "Other connections"])
                parent.setData(0, ROLE, (KIND_PROJECT, ""))
                parent.setIcon(0, _std_icon(self, "SP_DirIcon"))
                f = parent.font(0)
                f.setBold(True)
                parent.setFont(0, f)
                parent.setExpanded(True)
            for c in m.connections:
                self._add_conn_item(parent, m, c)
            for path in m.detect_sqlite_files():
                found += 1
                it = QTreeWidgetItem(parent, [path.name])
                it.setData(0, ROLE, (KIND_DETECTED, str(path)))
                it.setToolTip(0, f"{path}\nFound in the project - double-click to add it to the project's "
                                 "connections")
                it.setIcon(0, _std_icon(self, "SP_FileIcon"))
                f = it.font(0)
                f.setItalic(True)
                it.setFont(0, f)
                it.setData(1, ROLE, (p.folder if p is not None else None))
        for it in self._all_items():
            if self._item_key(it) in expanded:
                it.setExpanded(True)
        n = sum(len(m.connections) for _p, m in groups)
        self.info.setText(self.status_text(n, found, bool(projects)))

    @staticmethod
    def status_text(connections: int, found: int = 0, project_open: bool = True) -> str:
        if not project_open:
            return "No project open - connections added now are kept for this session only."
        parts = []
        if connections:
            parts.append(f"{connections} connection{'s' if connections != 1 else ''}. "
                         "Expand one and double-click a table to edit its data.")
        else:
            parts.append("No connections yet - add one with New.")
        if found:
            parts.append(f"{found} database file{'s' if found != 1 else ''} found in the project (in italics): "
                         "double-click to add.")
        return " ".join(parts)

    # --- WebMatrix: a web site's own database is a connection as soon as the site is open
    DISMISSED_KEY = "databases/dismissed"

    def _dismissed(self) -> set[str]:
        v = self.settings_value(self.DISMISSED_KEY, []) or []
        return {str(x) for x in (v if isinstance(v, (list, tuple)) else [v])}

    def _auto_add_site_databases(self, project, m) -> list:
        """SQLite files of a web site project (data/app.sqlite, App_Data/*.db ...) are added to its connections
        automatically (once: a connection the user removes is not added again)."""
        if project is None:
            return []
        try:
            from ..web_site.project import is_website
            if not is_website(project):
                return []
            found = m.detect_sqlite_files()
        except Exception:  # noqa: BLE001 - never break the tree
            return []
        dismissed = self._dismissed()
        added = []
        for path in found:
            try:
                if str(Path(path).resolve()).lower() in dismissed or Path(path).stat().st_size == 0:
                    continue
                info = m.add(D.ConnectionInfo(Path(path).stem, "sqlite", str(path)))
            except Exception as e:  # noqa: BLE001
                self.log(f"[databases] cannot add {path}: {e}")
                continue
            added.append(info)
            self.log(f"[databases] Web site '{project.name}': added its database {Path(path).name} as the "
                     f"connection '{info.name}'.")
        return added

    def site_request(self, info: dict) -> None:
        """The first page of a web site was served (its database may have just been created): look again."""
        srv = self.sender()
        if srv is None or getattr(srv, "_radide_db_checked", False):
            return
        if str(info.get("type", "")).startswith("text/html"):
            srv._radide_db_checked = True
            try:
                srv.request.disconnect(self.site_request)
            except (TypeError, RuntimeError):
                pass
            QTimer.singleShot(300, self.refresh)

    def _add_conn_item(self, parent, m: D.ConnectionManager, c: D.ConnectionInfo):
        cid = self.conn_id(m, c.name)
        it = QTreeWidgetItem(parent, [c.name])
        it.setData(0, ROLE, (KIND_CONN, cid))
        it.setToolTip(0, c.describe(m.folder))
        it.setIcon(0, _std_icon(self, "SP_DriveHDIcon"))
        it.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        if cid in self.open_dbs:
            self._fill_conn(it, wait=False)
        return it

    def _all_items(self):
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            it = stack.pop()
            yield it
            stack += [it.child(i) for i in range(it.childCount())]

    @staticmethod
    def _item_key(it) -> tuple:
        d = it.data(0, ROLE) or (None, "")
        return (d[0], d[1], it.text(0))

    def conn_item(self, cid: str):
        for it in self._all_items():
            d = it.data(0, ROLE)
            if d and d[0] == KIND_CONN and d[1] == cid:
                return it
        return None

    def worker(self, conn) -> DbWorker | None:
        """The worker of a connection (connects first, may ask for the password)."""
        cid = self._resolve(conn)
        if self.db(cid) is None:
            return None
        return self.workers.get(cid)

    def _fill_conn(self, it, wait: bool = True) -> bool:
        """Read the tables and views of a connection (in its worker) and show them under ``it``."""
        cid = it.data(0, ROLE)[1]
        w = self.worker(cid)
        if w is None:
            return False
        if not wait and it.childCount() == 0:
            x = QTreeWidgetItem(it, ["Loading..."])
            x.setData(0, ROLE, (KIND_LOADING, cid))
            x.setDisabled(True)

        def work(s: D.Database):
            return s.tables(), s.views(), s.server_version()

        def failed(e):
            self.log(f"[databases] {e}")
            item = self.conn_item(cid)
            if item is not None:
                for k in reversed(range(item.childCount())):
                    d = item.child(k).data(0, ROLE)
                    if d and d[0] == KIND_LOADING:
                        item.takeChild(k)
                if item.childCount() == 0:
                    item.setExpanded(False)
        t = w.call(work, lambda v: self._show_tables(cid, *v), failed, wait=wait, label="Reading the tables")
        return t.ok if wait else True

    def _show_tables(self, cid: str, tables: list, views: list, version: str):
        it = self.conn_item(cid)            # the tree may have been rebuilt meanwhile
        if it is None:
            return
        it.takeChildren()
        tf = QTreeWidgetItem(it, [f"Tables ({len(tables)})"])
        tf.setData(0, ROLE, (KIND_FOLDER, cid))
        tf.setIcon(0, _std_icon(self, "SP_DirIcon"))
        for t in tables:
            x = QTreeWidgetItem(tf, [t])
            x.setData(0, ROLE, (KIND_TABLE, cid))
            x.setIcon(0, _std_icon(self, "SP_FileDialogListView"))
        if views:
            vf = QTreeWidgetItem(it, [f"Views ({len(views)})"])
            vf.setData(0, ROLE, (KIND_FOLDER, cid))
            vf.setIcon(0, _std_icon(self, "SP_DirIcon"))
            for v in views:
                x = QTreeWidgetItem(vf, [v])
                x.setData(0, ROLE, (KIND_VIEW, cid))
                x.setIcon(0, _std_icon(self, "SP_FileDialogContentsView"))
        tf.setExpanded(True)
        it.setToolTip(0, it.toolTip(0).split("\n")[0] + f"\n{version}")

    def refresh_connection(self, cid: str, wait: bool = True):
        it = self.conn_item(cid)
        if it is not None and cid in self.open_dbs:
            self._fill_conn(it, wait)
            it.setExpanded(True)

    def table_changed(self, cid: str, table: str, wait: bool = True):
        v = self.views.get(("data", cid, table))
        if isinstance(v, TableDataView):
            v.model.load(wait)
        self.refresh_connection(cid, wait)

    def _expanded(self, it):
        d = it.data(0, ROLE)
        if d and d[0] == KIND_CONN and it.childCount() == 0:
            if not self._fill_conn(it, wait=False):
                it.setExpanded(False)

    def _selected(self):
        it = self.tree.currentItem()
        if it is None:
            return None, None
        d = it.data(0, ROLE)
        return it, d

    def _with_conn(self, fn):
        it, d = self._selected()
        cid = None
        if d and d[0] in (KIND_CONN, KIND_TABLE, KIND_VIEW, KIND_FOLDER):
            cid = d[1]
        if cid is None:
            ids = [self.conn_id(m, c.name) for m in list(self.managers.values()) + [self.loose] for c in m.connections]
            if len(ids) == 1:
                cid = ids[0]
        if cid is None:
            QMessageBox.information(self, "Databases", "Select a connection first (or add one with New).")
            return
        fn(cid)

    def _dclick(self, it, _col):
        d = it.data(0, ROLE)
        if not d:
            return
        if d[0] in (KIND_TABLE, KIND_VIEW):
            self.open_table(d[1], it.text(0), wait=False)
        elif d[0] == KIND_DETECTED:
            self.add_detected(it)

    # ------------------------------------------------------------------ connections
    def db(self, cid: str, ask: bool = True) -> D.Database | None:
        """The connected adapter of a connection (asks for the password if needed)."""
        cid = self._resolve(cid)
        db = self.open_dbs.get(cid)
        if db is not None:
            return db
        if cid in self._connecting:         # already connecting (a second double-click meanwhile): ignore
            return None
        m, c = self._split_id(cid)
        pw = ""
        if c.needs_password:
            pw = self.session_passwords.get(cid)
            if pw is None and c.remember_password:
                pw = self.passwords.get(c, self.key_folder(m.folder))
            if pw is None:
                if not ask:
                    return None
                pw, ok = QInputDialog.getText(self, f"Connect to {c.name}", f"Password for {c.describe()}:",
                                              QLineEdit.EchoMode.Password)
                if not ok:
                    return None
        try:
            db = D.open_database(c, m.folder, pw, connect=False)
        except D.DatabaseError as e:
            QMessageBox.warning(self, f"Connect to {c.name}", str(e))
            return None
        w = DbWorker(db, name=c.name)
        self.busy.attach(w)
        self._connecting[cid] = w
        try:                                # connect in the worker: a slow server does not freeze the IDE
            t = w.call(lambda s: (s.connect(), s.server_version())[1], wait=True, label=f"Connecting to {c.name}")
        finally:
            self._connecting.pop(cid, None)
        if not t.ok:
            self.busy.detach(w)
            w.shutdown()
            self.session_passwords.pop(cid, None)
            QMessageBox.warning(self, f"Connect to {c.name}", t.message)
            return None
        if c.needs_password:
            self.session_passwords[cid] = pw
        self.open_dbs[cid] = db
        self.workers[cid] = w
        self.log(f"[databases] connected to {c.describe(m.folder)} ({t.value})")
        return db

    def _close_db(self, cid: str):
        db = self.open_dbs.pop(cid, None)
        w = self.workers.pop(cid, None)
        if w is not None:
            self.busy.detach(w)
            w.shutdown(close=True)           # cancels what runs; closes in the worker thread when done
        elif db is not None:
            db.close()
        for key in [k for k in self.views if k[1] == cid]:
            v = self.views.pop(key)
            i = self.win.tabs.indexOf(v) if hasattr(self.win, "tabs") else -1
            if i >= 0:
                self.win.tabs.removeTab(i)
            self._dispose_view(v)

    @staticmethod
    def _dispose_view(v):
        w = getattr(v, "worker", None)
        if isinstance(w, DbWorker):
            w.shutdown()
        v.deleteLater()

    def view_closing(self, v) -> bool:
        """A document tab is closed by the user (MainWindow._close_tab -> maybe_close): stop its query,
        close its connection and forget it."""
        for key in [k for k, x in self.views.items() if x is v]:
            self.views.pop(key)
        self._dispose_view(v)
        return True

    def disconnect(self, cid: str):
        self._close_db(cid)
        it = self.conn_item(cid)
        if it is not None:
            it.takeChildren()
            it.setExpanded(False)

    def _target_manager(self) -> D.ConnectionManager:
        p = getattr(self.win, "project", None)
        it, d = self._selected()
        if d and d[0] == KIND_PROJECT:
            for m in self.managers.values():
                if m.project is not None and m.project.name == it.text(0):
                    return m
        if d and d[0] in (KIND_CONN, KIND_TABLE, KIND_VIEW, KIND_FOLDER):
            s = self._split_id(d[1])
            if s:
                return s[0]
        return self.manager_for(p)

    def add_connection(self, info: D.ConnectionInfo, password: str = "", project=None,
                       manager: D.ConnectionManager | None = None) -> str:
        m = manager or (self.manager_for(project) if project is not None else self._target_manager())
        info = m.add(info)
        cid = self.conn_id(m, info.name)
        if info.needs_password:
            self.session_passwords[cid] = password
            if info.remember_password:
                self.passwords.set(info, password, self.key_folder(m.folder))
        self.refresh()
        return cid

    def add_sqlite(self, path, project=None, name: str = "") -> str:
        """Add (and create if missing) a SQLite file as a connection; returns its id."""
        m = self.manager_for(project) if project is not None else self._target_manager()
        target = Path(path).resolve()
        for c in m.connections:
            if c.kind == "sqlite" and c.resolved_path(m.folder).resolve() == target:
                return self.conn_id(m, c.name)
        return self.add_connection(D.ConnectionInfo(name or target.stem, "sqlite", str(target)), manager=m)

    def add_detected(self, it):
        path = Path(it.data(0, ROLE)[1])
        folder = it.data(1, ROLE)
        m = self.loose
        for mm in self.managers.values():
            if folder is not None and mm.folder is not None and Path(folder) == mm.folder:
                m = mm
        cid = self.add_connection(D.ConnectionInfo(path.stem, "sqlite", str(path)), manager=m)
        ci = self.conn_item(cid)
        if ci is not None:
            if ci.childCount() == 0:
                self._fill_conn(ci)
            ci.setExpanded(True)
            self.tree.setCurrentItem(ci)
        return cid

    def add_connection_dialog(self, info: D.ConnectionInfo | None = None):
        m = self._target_manager()
        dlg = ConnectionDialog(self, info, m.folder, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        return self.add_connection(dlg.info(), dlg.password.text(), manager=m)

    def new_sqlite_dialog(self):
        m = self._target_manager()
        start = (m.folder / "App_Data" / "site.db") if m.folder else Path("site.db")
        f, _ = QFileDialog.getSaveFileName(self, "New SQLite database", str(start), "SQLite (*.db *.sqlite)")
        if not f:
            return None
        D.SQLiteDatabase(f).connect().close()           # creates the file
        cid = self.add_sqlite(f)
        it = self.conn_item(cid)
        if it is not None:
            it.setExpanded(True)
        return cid

    def edit_connection(self, cid: str):
        m, c = self._split_id(cid)
        dlg = ConnectionDialog(self, c, m.folder, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new = dlg.info()
        self._close_db(cid)
        m.replace(c.name, new)
        ncid = self.conn_id(m, new.name)
        if new.needs_password:
            self.session_passwords[ncid] = dlg.password.text()
            if new.remember_password:
                self.passwords.set(new, dlg.password.text(), self.key_folder(m.folder))
            else:
                self.passwords.forget(new, self.key_folder(m.folder))
        self.refresh()

    def remove_connection(self, cid: str, confirm: bool = True):
        m, c = self._split_id(cid)
        if confirm and QMessageBox.question(self, "Remove connection",
                                            f"Remove the connection {c.name} from the project?\n"
                                            "(The database itself is not deleted.)") != QMessageBox.StandardButton.Yes:
            return
        self._close_db(cid)
        self.passwords.forget(c, self.key_folder(m.folder))
        if c.kind == "sqlite" and c.path:
            try:            # removed on purpose: do not add it back automatically
                key = str(c.resolved_path(m.folder).resolve()).lower()
                self.set_setting(self.DISMISSED_KEY, sorted(self._dismissed() | {key}))
            except Exception:  # noqa: BLE001
                pass
        m.remove(c.name)
        self.refresh()

    # ------------------------------------------------------------------ documents
    def _show(self, key: tuple, factory, title: str):
        w = self.views.get(key)
        tabs = getattr(self.win, "tabs", None)
        if w is not None and tabs is not None and tabs.indexOf(w) < 0:
            self.views.pop(key, None)
            self._dispose_view(w)
            w = None
        if w is None:
            w = factory()
            self.views[key] = w
        show = getattr(self.win, "_show_tab", None)
        if callable(show):
            show(w, title)
        elif tabs is not None:
            i = tabs.indexOf(w)
            tabs.setCurrentIndex(i if i >= 0 else tabs.addTab(w, title))
        return w

    def _label(self, cid: str) -> str:
        s = self._split_id(cid)
        return s[1].name if s else cid

    def open_table(self, conn, table: str, wait: bool = True):
        """The data tab of a table (``wait`` = return when the first page is loaded)."""
        cid = self._resolve(conn)
        db = self.db(cid)
        if db is None:
            return None
        return self._show(("data", cid, table), lambda: TableDataView(self, cid, db, table, wait),
                          f"{table} [{self._label(cid)}]")

    def open_schema(self, conn, table: str, wait: bool = True):
        cid = self._resolve(conn)
        db = self.db(cid)
        if db is None:
            return None
        return self._show(("schema", cid, table), lambda: SchemaView(self, cid, db, table, wait),
                          f"{table} [Schema - {self._label(cid)}]")

    def open_query(self, conn, sql: str = ""):
        cid = self._resolve(conn)
        db = self.db(cid)
        if db is None:
            return None
        self._query_no += 1
        n = self._query_no
        return self._show(("query", cid, n), lambda: QueryView(self, cid, db, sql), f"SQLQuery{n} [{self._label(cid)}]")

    # ------------------------------------------------------------------ table operations
    def _on_conn(self, cid: str, title: str, fn, on_ok, wait: bool, label: str):
        """Run ``fn(adapter)`` in the connection's worker; errors -> warning box titled ``title``."""
        w = self.worker(cid)
        if w is None:
            return None
        return w.call(fn, on_ok, lambda e: QMessageBox.warning(self, title, _task_error(e)), wait=wait, label=label)

    def _job(self, cid: str, title: str, fn, on_ok, wait: bool, label: str):
        """Run ``fn(adapter)`` on a NEW connection of its own (exports / imports: long, cancellable, and
        they do not block the tree or the tabs). Errors -> warning box titled ``title``."""
        db = self.db(cid)
        if db is None:
            return None
        w = DbWorker(db.clone(), name="job")
        self._jobs.add(w)
        self.busy.attach(w)

        def end():
            self.busy.detach(w)
            self._jobs.discard(w)
            w.shutdown()

        def ok(v):
            end()
            on_ok(v)

        def err(e):
            end()
            QMessageBox.warning(self, title, _task_error(e))
        return w.call(fn, ok, err, wait=wait, label=label)

    def create_table_dialog(self, conn, name: str = "", wait: bool = True):
        cid = self._resolve(conn)
        db = self.db(cid)
        if db is None:
            return None
        dlg = CreateTableDialog(db, self, name)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        table, cols = dlg.name.text().strip(), dlg.columns()

        def ok(sql):
            self.log(f"[{self._label(cid)}] {sql}")
            self.refresh_connection(cid, wait)
            self.open_table(cid, table, wait)
        t = self._on_conn(cid, "New Table", lambda s: s.create_table(table, cols), ok, wait, f"Creating {table}")
        return table if t is not None and (t.ok or not wait) else None

    def add_column_dialog(self, conn, table: str, wait: bool = True):
        v = self.open_schema(conn, table, wait)
        if v is not None:
            v.add_column(wait)

    def drop_table(self, conn, table: str, confirm: bool = True, wait: bool = True) -> bool:
        cid = self._resolve(conn)
        db = self.db(cid)
        if db is None:
            return False
        if confirm and QMessageBox.question(self, "Delete table", f"Delete {table} and all its data?") \
                != QMessageBox.StandardButton.Yes:
            return False

        def ok(sql):
            self.log(f"[{self._label(cid)}] {sql}")
            for kind in ("data", "schema"):
                v = self.views.pop((kind, cid, table), None)
                if v is not None:
                    i = self.win.tabs.indexOf(v)
                    if i >= 0:
                        self.win.tabs.removeTab(i)
                    self._dispose_view(v)
            self.refresh_connection(cid, wait)
        t = self._on_conn(cid, "Delete table", lambda s: s.drop_table(table), ok, wait, f"Deleting {table}")
        return bool(t is not None and (t.ok or not wait))

    def rename_table(self, conn, table: str, new: str | None = None, wait: bool = True):
        cid = self._resolve(conn)
        db = self.db(cid)
        if db is None:
            return None
        if new is None:
            new, ok = QInputDialog.getText(self, "Rename table", "New name:", text=table)
            if not ok:
                return None
        new = new.strip()
        if not new or new == table:
            return None

        def done(sql):
            self.log(f"[{self._label(cid)}] {sql}")
            self.refresh_connection(cid, wait)
        t = self._on_conn(cid, "Rename table", lambda s: s.rename_table(table, new), done, wait,
                          f"Renaming {table}")
        return new if t is not None and (t.ok or not wait) else None

    def export_csv(self, conn, table: str, path=None, wait: bool = True):
        """Export a table to CSV (on a connection of its own, cancellable). Returns the row count (``wait``)."""
        cid = self._resolve(conn)
        if self.db(cid) is None:
            return 0
        if path is None:
            path, _ = QFileDialog.getSaveFileName(self, f"Export {table} to CSV",
                                                  str((self.base_of(cid) or Path.cwd()) / f"{table}.csv"),
                                                  "CSV (*.csv)")
            if not path:
                return 0
        path = Path(path)

        def ok(n):
            self.log(f"[{self._label(cid)}] exported {n} row(s) of {table} to {path}")
        t = self._job(cid, "Export CSV", lambda s: s.export_csv(table, path), ok, wait, f"Exporting {table}")
        return t.value if t is not None and wait and t.ok else 0

    def export_sql(self, conn, table: str | None = None, path=None, wait: bool = True):
        """Export a table (or the whole database) to SQL. Returns the table count (``wait``)."""
        cid = self._resolve(conn)
        if self.db(cid) is None:
            return 0
        if path is None:
            stem = table or self._label(cid)
            path, _ = QFileDialog.getSaveFileName(self, f"Export {stem} to SQL",
                                                  str((self.base_of(cid) or Path.cwd()) / f"{stem}.sql"), "SQL (*.sql)")
            if not path:
                return 0
        path = Path(path)

        def ok(n):
            self.log(f"[{self._label(cid)}] exported {n} table(s) to {path}")
        t = self._job(cid, "Export SQL", lambda s: s.export_sql(table, path), ok, wait,
                      f"Exporting {table or 'the database'}")
        return t.value if t is not None and wait and t.ok else 0

    def import_csv_dialog(self, conn, table: str = "", wait: bool = True):
        cid = self._resolve(conn)
        w = self.worker(cid)
        if w is None:
            return 0
        t = w.call(lambda s: s.tables(), wait=True, label="Reading the tables")
        dlg = ImportCsvDialog(self.open_dbs[cid], self, table, tables=t.value if t.ok else [])
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return 0
        o = dlg.options()
        if not o["table"] or not o["path"].is_file():
            QMessageBox.warning(self, "Import CSV", "Choose a CSV file and a table")
            return 0

        def ok(n):
            self.log(f"[{self._label(cid)}] imported {n} row(s) into {o['table']}")
            self.table_changed(cid, o["table"], wait)
            self.open_table(cid, o["table"], wait)

        def work(s: D.Database):
            return s.import_csv(o["table"], o["path"], header=o["header"], create=True, delimiter=o["delimiter"],
                                empty_as_null=o["empty_as_null"])
        t = self._job(cid, "Import CSV", work, ok, wait, f"Importing into {o['table']}")
        return t.value if t is not None and wait and t.ok else 0

    # ------------------------------------------------------------------ Adminer
    def adminer_server(self) -> D.AdminerServer:
        if self.adminer is None:
            php = ""
            s = getattr(self.win, "settings", None)
            if s is not None:
                php = s.value("interpreter/php-web", "") or s.value("interpreter/php", "") or ""
            self.adminer = D.AdminerServer(php)
            atexit.register(self.adminer.stop)
        return self.adminer

    def adminer_url(self, conn=None) -> str:
        srv = self.adminer_server()
        if conn is None:
            return srv.url_for(None)
        cid = self._resolve(conn)
        m, c = self._split_id(cid)
        pw = ""
        if c.needs_password:
            if self.db(cid) is None:              # makes sure we know the password
                raise D.DatabaseError("Not connected")
            pw = self.session_passwords.get(cid, "")
        return srv.url_for(c, m.folder, pw)

    def open_adminer(self, conn=None, in_tab: bool = False):
        try:
            with _wait_cursor():
                url = self.adminer_url(conn)
        except D.DatabaseError as e:
            QMessageBox.warning(self, "Adminer", str(e))
            return None
        self.log(f"[databases] Adminer: {self.adminer.base_url}")
        preview = getattr(self.win, "web_preview", None)
        if not in_tab and preview is not None and hasattr(preview, "open_url"):
            preview.open_url(url)
            if hasattr(preview, "show_dock"):
                preview.show_dock()
            return preview
        try:
            if self.adminer_tab is None or self.win.tabs.indexOf(self.adminer_tab) < 0:
                self.adminer_tab = AdminerTab(url)
            else:
                self.adminer_tab.load(url)
        except ImportError:
            QDesktopServices.openUrl(QUrl(url))
            return None
        self.win._show_tab(self.adminer_tab, "Adminer")
        return self.adminer_tab

    # ------------------------------------------------------------------ local servers (on demand, no services)
    LOCAL_LABELS = {"mysql": "MariaDB/MySQL", "postgresql": "PostgreSQL"}

    def local_servers(self) -> dict:
        """{"mysql": MariaDBServer, "postgresql": PostgresServer} (radide/web_site/dbservers.py)."""
        if self._local_servers is None:
            from ..web_site import dbservers
            self._local_servers = dbservers.servers(log=self.log)
            atexit.register(self._stop_local_servers)
        return self._local_servers

    def local_server(self, kind: str):
        kind = {"mariadb": "mysql", "postgres": "postgresql", "pgsql": "postgresql"}.get(kind.lower(), kind.lower())
        return self.local_servers()[kind]

    def fill_servers_menu(self, menu: QMenu) -> QMenu:
        menu.clear()
        for kind, label in self.LOCAL_LABELS.items():
            srv = self.local_server(kind)
            if not srv.available:
                menu.addAction(f"Start local {label} (not installed)...",
                               lambda s=srv: QMessageBox.information(self, "Local Servers", s.install_hint))
                menu.addSeparator()
                continue
            running = srv.is_running()
            menu.addAction(f"Start local {label}", lambda k=kind: self.start_local_server(k)).setEnabled(not running)
            menu.addAction(f"Stop local {label}", lambda k=kind: self.stop_local_server(k)).setEnabled(running)
            menu.addAction(f"Copy {label} Password", lambda k=kind: self.copy_local_password(k)).setEnabled(
                srv.initialized)
            menu.addSeparator()
        menu.addAction("Server Status...", self.show_servers_status)
        return menu

    def local_connection(self, kind: str) -> str | None:
        """The id of an existing connection to the local server of ``kind`` (any open project or loose)."""
        from ..web_site import dbservers
        srv = self.local_server(kind)
        for m in list(self.managers.values()) + [self.loose]:
            for c in m.connections:
                if (c.kind == srv.kind and c.host in ("127.0.0.1", "localhost") and c.user == dbservers.USER
                        and c.effective_port() == srv.port):
                    return self.conn_id(m, c.name)
        return None

    def start_local_server(self, kind: str, add_connection: bool = True) -> str | None:
        """Start (first time: initialize) the local server and add / refresh its connection; returns its id."""
        srv = self.local_server(kind)
        try:
            run_in_thread(srv.start, label=f"Starting local {srv.title}", bar=self.busy)
            pw = srv.password()
        except Exception as e:  # noqa: BLE001
            self.log(f"[databases] local {srv.title}: {e}")
            QMessageBox.warning(self, f"Local {srv.title}", str(e))
            return None
        if not add_connection:
            return ""
        cid = self.local_connection(kind)
        if cid is None:
            cid = self.add_connection(srv.connection_info(), pw)
        else:
            m, c = self._split_id(cid)
            self.session_passwords[cid] = pw
            if c.remember_password:
                self.passwords.set(c, pw, self.key_folder(m.folder))
            self.refresh()
        self.log(f"[databases] {srv.status()}")
        return cid

    def stop_local_server(self, kind: str) -> bool:
        srv = self.local_server(kind)
        for cid in list(self.open_dbs):         # close our connections to it first
            s = self._split_id(cid)
            if s and s[1].kind == srv.kind and s[1].host in ("127.0.0.1", "localhost") and \
                    s[1].effective_port() == srv.port:
                self.disconnect(cid)
        try:
            return bool(run_in_thread(srv.stop, label=f"Stopping local {srv.title}", bar=self.busy))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, f"Local {srv.title}", str(e))
            return False

    def copy_local_password(self, kind: str) -> str:
        srv = self.local_server(kind)
        try:
            pw = srv.password()
        except D.DatabaseError as e:
            QMessageBox.warning(self, f"Local {srv.title}", str(e))
            return ""
        QApplication.clipboard().setText(pw)
        self.log(f"[databases] the password of the local {srv.title} user '{srv.connection_info().user}' "
                 "was copied to the clipboard")
        return pw

    def servers_status(self) -> str:
        lines = []
        for kind in self.LOCAL_LABELS:
            srv = self.local_server(kind)
            lines.append(srv.status())
            if srv.initialized:
                lines.append(f"    data: {srv.data_dir}")
        return "\n".join(lines)

    def show_servers_status(self):
        QMessageBox.information(self, "Local Database Servers", self.servers_status() +
                                "\n\nThe servers listen on 127.0.0.1 only and are stopped when RAD IDE exits. "
                                "Login: user 'radide', database 'radide' (password: Copy ... Password).")

    def _stop_local_servers(self):
        for srv in (self._local_servers or {}).values():
            srv.stop_if_started_here()

    def shutdown(self):
        for v in list(self.views.values()):     # running queries of the tabs: cancel, close connections
            w = getattr(v, "worker", None)
            if isinstance(w, DbWorker):
                try:
                    w.shutdown()
                except RuntimeError:            # already deleted with the window
                    pass
        for w in list(self._jobs):
            w.shutdown()
        self._jobs.clear()
        for cid in list(self.open_dbs):
            db = self.open_dbs.pop(cid)
            w = self.workers.pop(cid, None)
            if w is not None:
                w.shutdown(close=True)
            else:
                db.close()
        if self.adminer is not None:
            self.adminer.stop()
        self._stop_local_servers()               # only servers this IDE started

    # ------------------------------------------------------------------ context menu
    def _menu(self, pos):
        it = self.tree.itemAt(pos)
        m = QMenu(self)
        d = it.data(0, ROLE) if it is not None else None
        kind = d[0] if d else None
        if kind in (KIND_TABLE, KIND_VIEW):
            cid, t = d[1], it.text(0)
            m.addAction("Open Data", lambda: self.open_table(cid, t, wait=False))
            m.addAction("Schema", lambda: self.open_schema(cid, t, wait=False))
            m.addAction("New Query", lambda: self.open_query(cid, f"SELECT * FROM {self.db(cid).q(t)}"))
            m.addSeparator()
            if kind == KIND_TABLE:
                m.addAction("Add Column...", lambda: self.add_column_dialog(cid, t, wait=False))
                m.addAction("Import CSV...", lambda: self.import_csv_dialog(cid, t, wait=False))
            m.addAction("Export to CSV...", lambda: self.export_csv(cid, t, wait=False))
            m.addAction("Export to SQL...", lambda: self.export_sql(cid, t, wait=False))
            m.addSeparator()
            if kind == KIND_TABLE:
                m.addAction("Rename...", lambda: self.rename_table(cid, t, wait=False))
            m.addAction("Delete", lambda: self.drop_table(cid, t, wait=False))
        elif kind in (KIND_CONN, KIND_FOLDER):
            cid = d[1]
            m.addAction("New Query", lambda: self.open_query(cid))
            m.addAction("New Table...", lambda: self.create_table_dialog(cid, wait=False))
            m.addAction("Database Diagram",                 # radide/web_site/db_diagram.py
                        lambda: __import__("radide.web_site.db_diagram", fromlist=["x"]).open_diagram(self, cid))
            m.addAction("Import CSV into New Table...", lambda: self.import_csv_dialog(cid, wait=False))
            m.addAction("Export Database to SQL...", lambda: self.export_sql(cid, wait=False))
            m.addSeparator()
            m.addAction("Open in Adminer", lambda: self.open_adminer(cid))
            m.addAction("Open in Adminer (new tab)", lambda: self.open_adminer(cid, in_tab=True))
            m.addSeparator()
            m.addAction("Refresh", lambda: (self.refresh_connection(cid, wait=False) if cid in self.open_dbs
                                            else None))
            if kind == KIND_CONN:
                if cid in self.open_dbs:
                    m.addAction("Disconnect", lambda: self.disconnect(cid))
                m.addAction("Properties...", lambda: self.edit_connection(cid))
                m.addAction("Remove Connection", lambda: self.remove_connection(cid))
        elif kind == KIND_DETECTED:
            m.addAction("Add to Project Connections", lambda: self.add_detected(it))
        else:
            m.addAction("New SQLite Database...", self.new_sqlite_dialog)
            m.addAction("Add Connection...", self.add_connection_dialog)
            m.addAction("Adminer (login page)", lambda: self.open_adminer(None))
            self.fill_servers_menu(m.addMenu("Local Servers"))
            m.addAction("Refresh", self.refresh)
        m.exec(self.tree.viewport().mapToGlobal(pos))


class _MemSettings(dict):
    def value(self, k, d=None):
        return self.get(k, d)

    def setValue(self, k, v):
        self[k] = v

    def remove(self, k):
        self.pop(k, None)


# =============================================================================== install
def install(win) -> None:
    panel = DatabasesPanel(win)
    win.databases = panel
    dock = QDockWidget("Databases", win)
    dock.setObjectName("Databases")
    dock.setWidget(panel)
    win.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)
    tb_dock = getattr(win, "dock_toolbox", None)
    if tb_dock is not None:
        win.tabifyDockWidget(tb_dock, dock)
        tb_dock.raise_()
    win.dock_databases = dock

    def show_databases():
        dock.show()
        dock.raise_()
        panel.refresh()
    a = QAction("&Databases", win)
    a.setShortcut(QKeySequence("Ctrl+Alt+D"))
    a.triggered.connect(show_databases)
    win.a_databases = a

    def menu_named(title):
        return next((x.menu() for x in win.menuBar().actions()
                     if x.menu() is not None and x.text().replace("&", "") == title), None)
    view = menu_named("View")
    if view is not None:
        view.addAction(a)
    tools = menu_named("Tools")
    if tools is not None:
        sub = tools.addMenu("&Databases")
        sub.addAction(a)
        sub.addAction("New SQLite Database...", lambda: (show_databases(), panel.new_sqlite_dialog()))
        sub.addAction("Add Connection...", lambda: (show_databases(), panel.add_connection_dialog()))
        sub.addAction("New Query", lambda: panel._with_conn(panel.open_query))
        sub.addAction("Open in Adminer", lambda: panel._with_conn(panel.open_adminer))
        sub.addSeparator()
        sub.addAction("Start local MariaDB/MySQL", lambda: (show_databases(), panel.start_local_server("mysql")))
        sub.addAction("Start local PostgreSQL", lambda: (show_databases(), panel.start_local_server("postgresql")))
        srv_menu = sub.addMenu("Local Servers")
        srv_menu.aboutToShow.connect(lambda: panel.fill_servers_menu(srv_menu))

    # the web workspace (installed after us) creates win.site_menu: add our entries there too
    def add_to_site_menu():
        sm = getattr(win, "site_menu", None)
        if sm is not None and not getattr(win, "_db_site_menu", False):
            win._db_site_menu = True
            sm.addSeparator()
            sm.addAction(a)
            sm.addAction("Open Database in Adminer", lambda: panel._with_conn(panel.open_adminer))
    QTimer.singleShot(0, add_to_site_menu)

    # a web site's database usually appears with its first request (data/app.sqlite): look again then
    def follow_web_server():
        sig = getattr(win, "web_signals", None)
        if sig is not None and hasattr(sig, "serverStarted"):
            sig.serverStarted.connect(lambda srv: srv.request.connect(panel.site_request))
    QTimer.singleShot(0, follow_web_server)

    # follow the open projects (open / close / add to solution all refill Solution Explorer)
    win.extension_points.add_solution_contributor(lambda: panel.refresh(), "databases")

    app = QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(panel.shutdown)
    win.destroyed.connect(lambda *_: panel.shutdown())

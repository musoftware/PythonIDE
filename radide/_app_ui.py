"""Status bar, docks and actions of the main window (app.py)."""
from __future__ import annotations

import sys
from PyQt6.QtGui import QAction, QFont, QKeySequence
from PyQt6.QtWidgets import QDockWidget, QLabel, QListWidget, QMessageBox, QPlainTextEdit, QStyle, QTreeWidget
from PyQt6.QtCore import QTimer, Qt

from . import APP_NAME, __version__
from .immediate_window import ImmediateWindow
from .properties import PropertiesPanel
from .toolbox import Toolbox
from ._app_common import _vs_view_menu


class UiSetupMixin:
    """Methods of MainWindow, mixed into it."""

    # ---------------------------------------------------------------- status bar
    def _make_status(self):
        sb = self.statusBar()
        self.status_ready = QLabel("Ready")
        self.status_ready.setMinimumWidth(60)
        sb.addWidget(self.status_ready, 1)
        self.status_pos = QLabel("")
        self.status_pos.setToolTip("Line and column of the cursor (Ctrl+G: Go to Line)")
        self.status_pos.setMinimumWidth(self.status_pos.fontMetrics().horizontalAdvance("Ln 99999, Col 999") + 12)
        self.status_pos.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_pos.hide()
        sb.addPermanentWidget(self.status_pos)
        from .progress import install_status_progress
        install_status_progress(self)       # background tasks (radide/progress.py)
        self._pos_timer = QTimer(self, interval=250)
        self._pos_timer.timeout.connect(self._update_cursor_pos)
        self._pos_timer.start()

    def _update_cursor_pos(self):
        """Ln / Col of the active editor (Monaco or the built-in one). The VS Code / Agent layouts show
        their own position item, so ours is hidden there."""
        lbl = self.status_pos
        wb = getattr(self, "workbench", None)
        ed = None
        if wb is None or getattr(wb, "mode", "vs") == "vs":
            w = self.tabs.currentWidget()
            ed = getattr(w, "editor", None) or w
            if not hasattr(ed, "getCursorPosition"):
                ed = None
        if ed is None:
            if lbl.isVisible():
                lbl.hide()
            return
        try:
            line, col = ed.getCursorPosition()
        except Exception:  # noqa: BLE001 - an editor being destroyed
            return
        text = f"Ln {line + 1}, Col {col + 1}"
        if lbl.text() != text:
            lbl.setText(text)
        if not lbl.isVisible():
            lbl.show()

    # ---------------------------------------------------------------- default dock sizes
    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_rad_first_show", False):
            self._rad_first_show = True
            if not self._had_saved_layout:
                QTimer.singleShot(0, self.apply_default_dock_sizes)

    def apply_default_dock_sizes(self):
        """Visual Studio defaults for the window's real size: a slim Output panel, the Toolbox wide
        enough for its names, Solution Explorer above a tall Properties window."""
        wb = getattr(self, "workbench", None)
        if wb is not None and getattr(wb, "mode", "vs") != "vs":
            return
        H, V = Qt.Orientation.Horizontal, Qt.Orientation.Vertical
        out = max(140, min(180, int(self.height() * 0.18)))
        right = max(300, min(380, int(self.width() * 0.23)))
        if not self.dock_toolbox.isFloating() and self.dock_toolbox.isVisible():
            self.resizeDocks([self.dock_toolbox], [200], H)
        if not self.dock_solution.isFloating():
            self.resizeDocks([self.dock_solution], [right], H)
        if not self.dock_output.isFloating():
            self.resizeDocks([self.dock_output], [out], V)
        from .screenfit import apply_small_screen_layout
        apply_small_screen_layout(self)         # small screens only: tab group / lower Output

        def split():
            sol, props = self.dock_solution, self.dock_props
            if sol.isFloating() or props.isFloating() or not (sol.isVisible() and props.isVisible()):
                return
            if self.dockWidgetArea(sol) != self.dockWidgetArea(props):
                return
            total = sol.height() + props.height()
            top = max(170, int(total * 0.36))
            self.resizeDocks([sol, props], [top, max(200, total - top)], V)
        QTimer.singleShot(0, split)

    # ================================================================ UI setup
    def _dock(self, title: str, widget, area) -> QDockWidget:
        d = QDockWidget(title, self)
        d.setObjectName(title)
        d.setWidget(widget)
        self.addDockWidget(area, d)
        return d

    def _make_docks(self):
        self.toolbox = Toolbox()
        self.toolbox.itemDoubleClicked.connect(self._toolbox_dclick)
        self.solution = QTreeWidget()
        self.solution.setHeaderHidden(True)
        self.solution.itemDoubleClicked.connect(self._on_solution_dclick)
        self.solution.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.solution.customContextMenuRequested.connect(self._solution_menu)
        self.properties = PropertiesPanel()
        self.properties.code_provider = self._code_text
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(QFont("Consolas", 9))
        self.locals = QTreeWidget()
        self.locals.setHeaderLabels(["Name", "Value", "Type"])
        self.locals.setColumnWidth(0, 160)
        self.locals.setColumnWidth(1, 320)
        self.locals.setRootIsDecorated(False)
        self.callstack = QListWidget()
        self.callstack.itemDoubleClicked.connect(self._on_frame_dclick)
        self.immediate = ImmediateWindow(self)
        L, R, B = (Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea,
                   Qt.DockWidgetArea.BottomDockWidgetArea)
        self.dock_toolbox = self._dock("Toolbox", self.toolbox, L)
        self.dock_solution = self._dock("Solution Explorer", self.solution, R)
        self.dock_props = self._dock("Properties", self.properties, R)
        self.dock_output = self._dock("Output", self.output, B)
        self.dock_locals = self._dock("Locals", self.locals, B)
        self.dock_stack = self._dock("Call Stack", self.callstack, B)
        self.dock_immediate = self._dock("Immediate", self.immediate, B)
        self.splitDockWidget(self.dock_solution, self.dock_props, Qt.Orientation.Vertical)
        self.tabifyDockWidget(self.dock_output, self.dock_locals)
        self.tabifyDockWidget(self.dock_locals, self.dock_stack)
        self.tabifyDockWidget(self.dock_stack, self.dock_immediate)
        self.dock_output.raise_()
        # stable widths: opening a code editor (Monaco) must not squeeze the tool windows
        self.toolbox.setMinimumWidth(180)
        self.solution.setMinimumWidth(220)
        self.properties.setMinimumWidth(240)
        self.resizeDocks([self.dock_toolbox], [170], Qt.Orientation.Horizontal)
        self.resizeDocks([self.dock_solution, self.dock_props], [260, 300], Qt.Orientation.Horizontal)
        self.resizeDocks([self.dock_solution, self.dock_props], [330, 380], Qt.Orientation.Vertical)
        self.resizeDocks([self.dock_output], [170], Qt.Orientation.Vertical)

    def _act(self, text, slot, shortcut=None, icon=None) -> QAction:
        a = QAction(text, self)
        if icon is not None:
            a.setIcon(self.style().standardIcon(icon))
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.triggered.connect(slot)
        return a

    def _make_actions(self):
        SP = QStyle.StandardPixmap
        A = self._act
        self.a_new = A("&New Project...", self.new_project, "Ctrl+Shift+N", SP.SP_FileIcon)
        self.a_open = A("&Open Project...", self.open_project_dialog, "Ctrl+Shift+O", SP.SP_DirOpenIcon)
        self.a_save = A("Save &All", self.save_all, "Ctrl+S", SP.SP_DialogSaveButton)
        self.a_save.setToolTip("Save All (Ctrl+S)")
        from . import icons
        self.a_open_file = A("Open &File...", self.open_file_dialog, "Ctrl+O")
        self.a_open_file.setIcon(icons.icon("open_file"))
        self.a_new_window = A("New &Window", self.new_window, "Ctrl+Alt+N")
        self.a_new_window.setToolTip("Open another RAD IDE window (Ctrl+Alt+N)")
        self.a_open_folder = A("Open Fol&der...", self.open_folder_dialog, "Ctrl+K, Ctrl+O", SP.SP_DirIcon)
        self.a_open_folder.setToolTip("Open any folder: a RAD IDE project, a Visual Studio/VB6/... project "
                                      "or just a folder of files (Ctrl+K Ctrl+O)")
        self.a_save_file = A("&Save", self.save_current)
        self.a_save_file.setIcon(icons.icon("save"))
        self.a_close_sln = A("Close Solutio&n", self.close_solution)
        self.a_close_sln.setIcon(icons.icon("close_solution"))
        self.a_add_form = A("Add Windows &Form...", self.add_form)
        self.a_exit = A("E&xit", self.close)
        # edit
        self.a_undo = A("&Undo", self.edit_undo, "Ctrl+Z", SP.SP_ArrowBack)
        self.a_redo = A("&Redo", self.edit_redo, "Ctrl+Y", SP.SP_ArrowForward)
        self.a_cut = A("Cu&t", lambda: self._edit("cut"), "Ctrl+X")
        self.a_copy = A("&Copy", lambda: self._edit("copy"), "Ctrl+C")
        self.a_paste = A("&Paste", lambda: self._edit("paste"), "Ctrl+V")
        self.a_delete = A("&Delete", lambda: self._edit("delete"))
        self.a_select_all = A("Select A&ll", lambda: self._edit("select_all"), "Ctrl+A")
        # view
        self.a_code = A("&Code", self.view_code, "F7")
        self.a_design = A("&Designer", self.view_designer, "Shift+F7")
        # debug
        self.a_run = A("&Start Debugging / Continue", self.start_or_continue, "F5", SP.SP_MediaPlay)
        self.a_run_nodebug = A("Start &Without Debugging", lambda: self.run_project(debug=False), "Ctrl+F5")
        self.a_stop = A("Stop &Debugging", self.stop_project, "Shift+F5", SP.SP_MediaStop)
        self.a_step_into = A("Step &Into", lambda: self.session and self.session.step_into(), "F11")
        self.a_step_over = A("Step &Over", lambda: self.session and self.session.step_over(), "F10")
        self.a_step_out = A("Step O&ut", lambda: self.session and self.session.step_out(), "Shift+F11")
        self.a_bp = A("Toggle &Breakpoint", self.toggle_breakpoint, "F9")
        self.a_interp = A("&Interpreter Path...", self.choose_interpreter)
        for a in (self.a_cut, self.a_copy, self.a_paste, self.a_delete, self.a_select_all,
                  self.a_undo, self.a_redo):
            a.setShortcutContext(Qt.ShortcutContext.WindowShortcut)

        mb = self.menuBar()
        m = mb.addMenu("&File")
        self.file_menu = m
        for a in (self.a_new, self.a_new_window, None, self.a_open, self.a_open_file, self.a_open_folder, None,
                  self.a_close_sln, None,
                  self.a_save_file, self.a_save, None):
            m.addSeparator() if a is None else m.addAction(a)
        self.recent_menu = m.addMenu("Recent &Projects and Solutions")
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        self._fill_recent_menu()
        m.addSeparator()
        imp = m.addMenu("&Import")
        imp.addAction("Python GUI Program (Tkinter / Qt)...", self.import_python)
        imp.addAction("Visual Basic 6 Project (.vbp / .frm)...", self.import_vb6)
        m.addSeparator()
        m.addAction(self.a_exit)
        m = mb.addMenu("&Edit")
        for a in (self.a_undo, self.a_redo, None, self.a_cut, self.a_copy, self.a_paste,
                  self.a_delete, None, self.a_select_all):
            m.addSeparator() if a is None else m.addAction(a)
        m = mb.addMenu("&View")
        m.addActions([self.a_code, self.a_design])
        m.addSeparator()
        for d in (self.dock_toolbox, self.dock_solution, self.dock_props, self.dock_output,
                  self.dock_locals, self.dock_stack, self.dock_immediate):
            m.addAction(d.toggleViewAction())
        m.aboutToShow.connect(lambda m_=m: _vs_view_menu(m_))
        m = mb.addMenu("&Project")
        m.addAction(self.a_add_form)
        m.addAction("Add &Module...", self.add_module)
        m.addAction("Add &Existing Item...", self.add_existing)
        m.addSeparator()
        m.addAction("Open Project &Folder", self.open_folder)
        m.addAction("Project &Properties...", self.project_properties)
        # Format menu (Visual Studio 2005 / 2022 WinForms designer); each command is greyed out unless it
        # applies to the selection (FormDocument.can_format)
        self.format_menu = m = mb.addMenu("F&ormat")
        self.format_actions: dict[str, QAction] = {}
        for title, items in (
                ("&Align", (("&Lefts", "left"), ("&Centers", "center_v"), ("&Rights", "right"), None,
                            ("&Tops", "top"), ("&Middles", "middle"), ("&Bottoms", "bottom"), None,
                            ("to &Grid", "to_grid"))),
                ("&Make Same Size", (("&Width", "same_width"), ("&Size to Grid", "size_to_grid"),
                                     ("&Height", "same_height"), ("&Both", "same_size"))),
                ("&Horizontal Spacing", (("&Make Equal", "hspace_equal"), ("&Increase", "hspace_inc"),
                                         ("&Decrease", "hspace_dec"), ("&Remove", "hspace_remove"))),
                ("&Vertical Spacing", (("&Make Equal", "vspace_equal"), ("&Increase", "vspace_inc"),
                                       ("&Decrease", "vspace_dec"), ("&Remove", "vspace_remove"))),
                ("&Center in Form", (("&Horizontally", "center_form_h"), ("&Vertically", "center_form_v")))):
            sub = m.addMenu(title)
            for it in items:
                if it is None:
                    sub.addSeparator()
                    continue
                self.format_actions[it[1]] = sub.addAction(it[0], lambda m_=it[1]: self._align(m_))
        m.addSeparator()
        sub = m.addMenu("&Order")
        self.a_bring_front = sub.addAction("Bring to &Front", lambda: self._order(True))
        self.a_send_back = sub.addAction("Send to &Back", lambda: self._order(False))
        m.aboutToShow.connect(self._sync_format_menu)
        m = mb.addMenu("&Debug")
        for a in (self.a_run, self.a_run_nodebug, self.a_stop, None, self.a_step_into,
                  self.a_step_over, self.a_step_out, None, self.a_bp):
            m.addSeparator() if a is None else m.addAction(a)
        m = mb.addMenu("&Tools")
        m.addAction(self.a_interp)
        m = mb.addMenu("&Help")
        m.addAction(self._act("&About", lambda: QMessageBox.about(
            self, APP_NAME,
            f"<h3>{APP_NAME} {__version__}</h3>"
            "<p>A Visual Basic 2005 style IDE for scripting languages.</p>"
            "<p>© 2026 Musoftware - <a href='https://musoftwares.com'>musoftwares.com</a></p>"
            "<p>Free and open source under the MIT License: anyone may use, copy and modify it, "
            "as long as the credit to Musoftware (musoftwares.com) is kept. "
            "See LICENSE and THIRD_PARTY_NOTICES.md.</p>")))
        m.addAction(self._act("Check for &Updates...", self.check_ide_updates))
        try:
            from .features import ide_update
            ide_update.install_menu(self, m)
            ide_update.schedule_startup_check(self)
        except Exception as e:  # noqa: BLE001 - the updater must never stop the IDE from starting
            print(f"[update] {e}", file=sys.stderr)

        tb = self.addToolBar("Standard")
        tb.setObjectName("Standard")
        tb.addActions([self.a_new, self.a_open, self.a_save])
        tb.addSeparator()
        tb.addActions([self.a_undo, self.a_redo])
        tb.addSeparator()
        tb.addActions([self.a_run, self.a_stop])
        tb2 = self.addToolBar("Debug")
        tb2.setObjectName("Debug")
        for a, text, ic in ((self.a_step_into, "Step Into", "step_into"), (self.a_step_over, "Step Over", "step_over"),
                            (self.a_step_out, "Step Out", "step_out"), (self.a_bp, "Toggle Breakpoint", "breakpoint")):
            a.setIconText(text)
            a.setIcon(icons.icon(ic))
            tb2.addAction(a)
        for a in (self.a_new, self.a_open, self.a_undo, self.a_redo, self.a_run, self.a_run_nodebug, self.a_stop,
                  self.a_step_into, self.a_step_over, self.a_step_out, self.a_bp, self.a_open_file):
            self._tip(a)

    @staticmethod
    def _tip(a: QAction) -> None:
        """Tool tip = the command name + its shortcut, e.g. "Step Over (F10)"."""
        text = a.text().replace("&", "").replace("...", "")
        keys = a.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
        a.setToolTip(f"{text} ({keys})" if keys else text)

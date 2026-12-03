"""Main IDE window: menus, toolbar, docks (Toolbox, Solution Explorer,
Properties, Output, Locals, Call Stack, Immediate), designer/code tabs,
run and debug."""
from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

from PyQt6.QtCore import QCoreApplication, QSettings, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMessageBox, QTabWidget

from .debugger import Session, StopInfo
from .designer import DesignerView
from .dialogs import AddItemDialog
from .document import FormDocument
from .editor import CodeView
from .extension_points import ExtensionPoints
from .interpreters import project_venv_python
from .module_view import ModuleView
from .run_controller import RunController
from .solution_controller import SolutionController
from .start_page import StartPage
from .languages import get_plugin
from .model import Project, write_text_safe
from .properties import valid_identifier
from .solution import Solution
from .workspace import create_form

from . import APP_NAME  # noqa: E402,F401 - the name in titles and message boxes (radide/__init__.py)
from ._app_common import _show_tool_window
from ._app_ui import UiSetupMixin
from ._app_documents import DocumentsMixin
from ._app_files import FilesMixin

# defined in the part modules, used by other files through this module
__all__ = ["_show_tool_window"]


def ide_settings() -> QSettings:
    """The IDE's settings. Tests set QCoreApplication.setOrganizationName("RADIDE-TEST...")
    before creating the window so that they never touch the user's real "RADIDE" settings."""
    org = QCoreApplication.organizationName()
    if org.upper().startswith("RADIDE-TEST"):
        return QSettings(org, QCoreApplication.applicationName() or org)
    from .paths import qsettings      # an INI file in <install>\settings for a portable build
    return qsettings()

STYLE = """
QMainWindow, QDockWidget { background: #F0F0EA; }
QDockWidget::title { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #F6F7F9, stop:1 #D8DFEA);
                     padding: 4px; border: 1px solid #A0AFC3; font-weight: bold; }
QTabBar::tab:selected { background: #ffffff; }
QToolBar { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #FAFAFA, stop:1 #E3E3DC);
           border-bottom: 1px solid #C0C0B8; spacing: 2px; }
"""


class MainWindow(UiSetupMixin, DocumentsMixin, FilesMixin, QMainWindow):
    _hub_log = pyqtSignal(str)          # RAD Hub output (emitted from its threads)
    _log_from_thread = pyqtSignal(str)  # log() called from a worker thread -> appended on the UI thread

    def __init__(self):
        super().__init__()
        self.hub = None                  # radide.runtimes.radhub.RadHub while a program runs
        self._hub_log.connect(self._append_output)
        self._log_from_thread.connect(self.log)
        self.settings = ide_settings()
        try:        # the theme's application style sheet before any widget exists: each widget is polished once
            from . import theme as _theme    # (Tools > Options applies it again at the end: then a no-op)
            _theme.apply(str(self.settings.value("options/theme", "Light") or "Light"))
        except Exception:  # noqa: BLE001 - the options code applies the theme anyway
            pass
        # A solution holds several projects; self.project / self.plugin (and docs, designers,
        # codeviews, modviews, breakpoints) always mean the *active* project - the one whose
        # document is focused. Each project keeps its own state in self._pstates.
        self.sln: Solution | None = None
        self._pstates: dict[str, dict] = {}
        self._active_key: str | None = None
        self.project: Project | None = None
        self.plugin = None
        self.docs: dict[str, FormDocument] = {}
        self.designers: dict[str, DesignerView] = {}
        self.codeviews: dict[str, CodeView] = {}
        self.modviews: dict[str, ModuleView] = {}        # module file -> view
        self.breakpoints: dict[str, set[int]] = {}      # code file name -> 0-based lines
        self.session: Session | None = None
        self.stopped_at: tuple[str, int] | None = None
        self._no_save_questions = 0      # > 0: no "Save changes?" question (see no_save_questions)
        self.temp_breakpoints: list[tuple[str, int, str]] = []   # (file, 1-based line, condition): Run to Cursor
        self.run_controller = RunController(self)       # run / debug (radide/run_controller.py)
        self.solution_controller = SolutionController(self)
        # how features take part in File > Open / Save All / Solution Explorer ... (radide/extension_points.py)
        self.extension_points = ExtensionPoints(lambda text: self.log(text))

        from . import screenfit         # every window and dialog stays on small screens / high scaling
        screenfit.install()
        self.resize(1280, 800)
        self.setStyleSheet(STYLE)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self._tab_menu)
        self.setCentralWidget(self.tabs)

        # a layout the user arranged (saved by the workbench) wins over our default dock sizes
        self._had_saved_layout = self.settings.contains("workbench/state/vs")
        self._make_docks()
        self._make_actions()
        if self.option("show_start_page", True):
            self.tabs.addTab(StartPage(self), "Start Page")
        self._make_status()
        self._update_title()
        self._update_actions()
        from .tools import install_tools
        install_tools(self)
        from .features import install_all
        install_all(self)

    def restoreState(self, state, version: int = 0) -> bool:  # noqa: N802 - Qt API
        ok = super().restoreState(state, version)
        if hasattr(self, "extension_points"):
            self.extension_points.emit("layout_restored")      # auto-hide docks, dock tab bars ...
        return ok

    def option(self, name: str, default=None):
        """A Tools > Options value ("options/<name>"), bools and ints converted."""
        v = self.settings.value("options/" + name, default)
        if isinstance(default, bool):
            return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes")
        if isinstance(default, int):
            try:
                return int(v)
            except (TypeError, ValueError):
                return default
        return v

    def show_options(self):
        from .features.settings import show_options
        show_options(self)

    def _fill_recent_menu(self):
        return self.solution_controller._fill_recent_menu()

    def _refresh_recent(self):
        return self.solution_controller._refresh_recent()

    # ================================================================ project
    def recent_projects(self) -> list[str]:
        return self.solution_controller.recent_projects()

    def _remember(self, path: Path):
        return self.solution_controller._remember(path)

    def new_project(self):
        return self.solution_controller.new_project()

    def open_project_dialog(self):
        return self.solution_controller.open_project_dialog()

    def new_window(self):
        return self.solution_controller.new_window()

    def open_folder_dialog(self):
        return self.solution_controller.open_folder_dialog()

    def open_file_dialog(self):
        return self.solution_controller.open_file_dialog()

    def open_file(self, path, line: int | None = None):
        """Open a file from a link - Error List, Find Results, Go to Definition, the web Solution Explorer -
        optionally at *line* (1-based); a relative path is relative to the active project. Providers registered
        with links=True (hex view, ROM workbench, text-mode / retro graphics designers, notebooks, Flutter
        screens) take their files; everything else opens in the window's editors (CONTRACTS 8.1).
        Returns the editor (None for images / binaries)."""
        p = Path(path)
        if not p.is_absolute() and self.project is not None:
            p = Path(self.project.folder) / p
        if p.is_file():
            handled, editor = self.extension_points.open_document(p, links=True)
            if handled:
                return editor
        from .features.web_workspace import open_file as open_in_editor     # TODO(stage B): into the window
        return open_in_editor(self, path, line)

    def open_any_file(self, path: Path):
        handled, editor = self.extension_points.open_document(Path(path))    # image editor, designers ...
        if handled:
            return editor
        path = Path(path).resolve()
        from .safeio import SaveError, check_open_size
        try:
            check_open_size(path)               # a 1 GB file is never read into an editor (safeio.py)
        except SaveError as e:
            self.statusBar().showMessage(str(e).splitlines()[0], 8000)
            if not os.environ.get("RADIDE_TEST_NO_DIALOGS"):
                QMessageBox.warning(self, APP_NAME, str(e))
            return None
        if self.project is not None and callable(getattr(self, "open_file", None)):
            return self.open_file(path)                # web_workspace: project/web files, images ...
        for w in (self.tabs.widget(i) for i in range(self.tabs.count())):
            if isinstance(w, ModuleView) and Path(w.path).resolve() == path:
                self.tabs.setCurrentWidget(w)
                return w.editor
        from .languages import all_plugins
        ext = path.suffix.lower()
        plugin = next((p for p in all_plugins() if p.code_ext == ext), None) or get_plugin("python-tk")
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="cp1252", errors="replace")
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Cannot open the file:\n{e}")
            return None
        mv = ModuleView(plugin, path)
        mv.editor.setText(text)
        mv.editor.setModified(False)
        mv.setToolTip(str(path))
        self._show_tab(mv, path.name)
        mv.editor.modificationChanged.connect(
            lambda m, v=mv: self.tabs.indexOf(v) >= 0 and self.tabs.setTabText(
                self.tabs.indexOf(v), v.path.name + ("*" if m else "")))
        return mv.editor

    def save_current(self) -> bool:
        """File > Save <file>: only the document of the current tab. A failed write (disk full, read-only,
        locked by another program) shows why and keeps the document modified; the file on disk is unchanged
        (radide/safeio.py)."""
        try:
            ok = self._save_current()
        except OSError as e:
            self.show_save_error(e)
            ok = False
        self.extension_points.emit("file_saved", ok)
        return ok

    def show_save_error(self, e: OSError) -> None:
        from .safeio import SaveError, describe
        text = str(e) if isinstance(e, SaveError) else describe(e, getattr(e, "filename", None))
        try:                                    # Arabic UI: each sentence of the message (radide/i18n)
            from .i18n import tr
            text = "\n".join(tr(line) for line in text.splitlines())
        except Exception:  # noqa: BLE001
            pass
        self.log("*** " + " ".join(text.splitlines()))
        self.statusBar().showMessage(text.splitlines()[0], 8000)
        if not os.environ.get("RADIDE_TEST_NO_DIALOGS"):
            QMessageBox.warning(self, "Save failed", text)

    def _save_current(self) -> bool:
        w = self.tabs.currentWidget()
        if w is None or isinstance(w, StartPage):
            return False
        owner = self.project_of_widget(w)
        if owner is not None and owner is not self.project:
            self.activate_project(owner)
        form = next((n for n, v in {**self.designers, **self.codeviews}.items() if v is w), None)
        mod = next((m for m, v in self.modviews.items() if v is w), None)
        if form is not None and self.project is not None:
            self._save_form(form)
            self.project.save()
            self._save_breakpoints()
            name = self.plugin_for_form(form).code_file(form)
        elif mod is not None and self.project is not None:
            if w.editor.isModified():
                writer = getattr(self.project, "write_code", None)     # foreign projects: same encoding
                if callable(writer):
                    writer(self.project.folder / mod, w.editor.text())
                else:
                    write_text_safe(self.project.folder / mod, w.editor.text())
                w.editor.setModified(False)
                self._update_module_title(mod)
            name = mod
        elif isinstance(w, ModuleView):                     # a file opened without a project
            write_text_safe(w.path, w.editor.text())
            w.editor.setModified(False)
            name = w.path.name
        elif callable(getattr(w, "save", None)):           # Design View and other documents
            w.save()
            name = self.tabs.tabText(self.tabs.currentIndex()).rstrip("*")
        else:
            return False
        self.statusBar().showMessage(f"Saved {name}", 3000)
        return True

    def close_solution(self):
        return self.solution_controller.close_solution()

    def open_project(self, folder: Path, ask: bool = True, activate=None):
        """Open a solution (.radsln), a project (project.radproj) or a folder that holds one.
        A bare project opens as a one-project solution. *activate* = folder or name of the
        project to make active (default: the startup project). Emits project_opening / project_opened
        (radide/extension_points.py)."""
        self.extension_points.emit("project_opening", Path(folder))
        result = self._open_project(folder, ask, activate)
        self.extension_points.emit("project_opened")
        return result

    def _open_project(self, folder: Path, ask: bool, activate):
        return self.solution_controller._open_project(folder, ask, activate)

    def _reset(self):
        self.extension_points.emit("projects_reset")      # language servers, diagnostics ... first
        self.properties.set_document(None, None)
        while self.tabs.count():
            w = self.tabs.widget(0)
            self.tabs.removeTab(0)
            w.deleteLater()
        self._pstates = {}
        self._active_key = None
        self.docs, self.designers, self.codeviews, self.modviews = {}, {}, {}, {}
        self.breakpoints = {}

    # ---------------------------------------------------------- solution: projects and the active one
    @staticmethod
    def _pkey(project) -> str:
        return os.path.normcase(str(Path(project.folder).resolve()))

    def _state_for(self, project) -> dict:
        return self.solution_controller._state_for(project)

    def project_states(self) -> list[dict]:
        return self.solution_controller.project_states()

    def projects(self) -> list[Project]:
        return self.solution_controller.projects()

    def activate_project(self, project) -> bool:
        """Make *project* (a Project, or a project name of the solution) the active project:
        self.project, self.plugin, docs, designers, codeviews, modviews and breakpoints then
        belong to it. Returns False when it is not part of the open solution. Emits project_activated."""
        result = self._activate_project(project)
        self.extension_points.emit("project_activated")
        return result

    def _activate_project(self, project) -> bool:
        return self.solution_controller._activate_project(project)

    def project_of_widget(self, w) -> Project | None:
        return self.solution_controller.project_of_widget(w)

    def startup_project(self) -> Project | None:
        return self.solution_controller.startup_project()

    def _forget_project(self, project) -> None:
        return self.solution_controller._forget_project(project)

    # ---------------------------------------------------------- languages (multi-language projects)
    def plugin_for_form(self, name: str):
        return self.solution_controller.plugin_for_form(name)

    def plugin_for_file(self, filename: str):
        return self.solution_controller.plugin_for_file(filename)

    def run_plugin(self):
        return self.solution_controller.run_plugin()

    def is_multi_language(self) -> bool:
        return self.solution_controller.is_multi_language()

    @contextlib.contextmanager
    def no_save_questions(self):
        """Inside this block the IDE does not ask "Save changes?" (a project opened in place without asking,
        the automation channel's forced quit)."""
        self._no_save_questions += 1
        try:
            yield
        finally:
            self._no_save_questions -= 1

    def _confirm_close_project(self) -> bool:
        if self._no_save_questions:
            return True
        ok = self._confirm_close_inner()
        if ok:              # saved or discarded on purpose: the crash recovery snapshot is not needed any more
            try:
                from .features.recovery import discard_open
                discard_open(self)
            except Exception:  # noqa: BLE001
                pass
        return ok

    def _confirm_close_inner(self) -> bool:
        if not self._any_modified():
            return True
        if not self.option("confirm_unsaved", True):      # Tools > Options: save without asking
            return bool(self.save_all())               # a failed save keeps the project open
        r = QMessageBox.question(self, APP_NAME, "Save changes to the current project?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                 QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Cancel:
            return False
        if r == QMessageBox.StandardButton.Save:
            return bool(self.save_all())               # a failed save (disk full, locked) cancels the close
        return True

    def _any_modified(self) -> bool:
        if self.extension_points.any_modified():
            return True
        states =self._pstates.values() or [{"docs": self.docs, "codeviews": self.codeviews,
                                              "modviews": self.modviews}]
        return any(any(d.modified for d in st["docs"].values()) or
                   any(cv.editor.isModified() for cv in st["codeviews"].values()) or
                   any(mv.editor.isModified() for mv in st["modviews"].values()) for st in states)

    def add_form(self):
        if not self.project:
            return
        i = len(self.project.forms) + 1
        while f"Form{i}" in self.project.forms:
            i += 1
        dlg = AddItemDialog(self, "Add Windows Form", f"Form{i}", self.plugin.id, forms=True)
        if not dlg.exec():
            return
        name, language = dlg.name(), dlg.language()
        if not valid_identifier(name) or name.lower() in (f.lower() for f in self.project.forms) or \
                name.lower() in (os.path.splitext(m)[0].lower() for m in self.project.modules):
            QMessageBox.warning(self, APP_NAME, f"'{name}' is not a valid new form name.")
            return
        self.save_all()
        create_form(self.project, name, language)
        self._reload_startup_code()        # the startup file may now import/load the new form
        self._fill_solution()
        self.open_designer(name)

    def _fill_solution(self):
        """Solution Explorer: Solution 'X' > projects (startup bold) > References > forms/modules
        (radide/features/solution_ui.py)."""
        from .features.solution_ui import fill_tree
        fill_tree(self)
        self.extension_points.fill_solution()

    def _on_solution_dclick(self, item, _col):
        from .features.solution_ui import PROJECT_ROLE
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        key = item.data(0, PROJECT_ROLE)
        if key and key in self._pstates:
            self.activate_project(self._pstates[key]["project"])
        kind, name = data[0], data[1]
        if str(kind).startswith("foreign"):           # foreign project trees (radide/features/foreign_projects.py)
            from .features.foreign_projects import on_tree_activate
            on_tree_activate(self, item, kind, name)
            return
        if kind == "reference":
            from .features.solution_ui import open_reference
            open_reference(self, name)
            return
        if kind == "proxy":
            from .features.solution_ui import open_proxy
            open_proxy(self, name)
            return
        if kind in ("webfile", "webfolder"):              # website folder tree (CONTRACTS 8.1)
            from .features.web_workspace import on_tree_activate
            on_tree_activate(self, kind, name)
            return
        if kind == "design":
            self.open_designer(name)
        elif kind == "code":
            self.open_code(name)
        elif kind == "module":
            self.open_module(name)
        elif kind == "generated":
            self.open_generated(name)

    def log(self, text: str):
        import threading
        if threading.current_thread() is not threading.main_thread():
            # Qt widgets only from the UI thread: features log from worker threads (e.g. the local database
            # servers) and appendPlainText there crashed the IDE (access violation - action crawler)
            self._log_from_thread.emit(text)
            return
        self.output.appendPlainText(text)
        self._output_after_log = True        # program output starts on a new line
        self.extension_points.emit("output_logged", text)

    # ================================================================ breakpoints
    def _bp_key(self) -> str:
        return "breakpoints/" + str(self.project.folder).replace("\\", "/").replace("/", "|")

    def _load_breakpoints(self):
        raw = self.settings.value(self._bp_key(), "") or ""
        self.breakpoints = {}
        for part in filter(None, str(raw).split(";")):
            form, _, line = part.rpartition(":")
            if line.isdigit():
                self.breakpoints.setdefault(form, set()).add(int(line))

    def _save_breakpoints(self):
        if not self.project:
            return
        self._sync_breakpoints()
        raw = ";".join(f"{f}:{ln}" for f, lines in self.breakpoints.items() for ln in sorted(lines))
        self.settings.setValue(self._bp_key(), raw)

    def toggle_breakpoint(self):
        cv = self._current_code()
        if cv is not None:
            cv.editor.toggle_breakpoint()

    def _sync_breakpoints(self):
        for name, cv in self.codeviews.items():
            self.breakpoints[self.plugin_for_form(name).code_file(name)] = set(cv.editor.breakpoints())
        for mod, mv in self.modviews.items():
            self.breakpoints[mod] = set(mv.editor.breakpoints())

    def _on_bp_toggled(self, filename: str, line: int, on: bool):
        lines = self.breakpoints.setdefault(filename, set())
        (lines.add if on else lines.discard)(line)
        if self.session is not None:
            self.session.set_breakpoint(filename, line + 1, on,
                                        getattr(self, "bp_conditions", {}).get((filename, line), ""))

    def _all_breakpoints(self) -> list[tuple[str, int]]:
        self._sync_breakpoints()
        conds = getattr(self, "bp_conditions", {})
        return [(f, ln + 1, conds.get((f, ln), "")) for f, lines in self.breakpoints.items() for ln in lines] + \
            list(self.temp_breakpoints)

    # ================================================================ run / debug
    def project_venv_python(self, project=None) -> str:
        """python.exe of the project's own virtual environment (<project>/.venv), or ""."""
        project = project or self.project
        if project is None:
            return ""
        return project_venv_python(Path(project.folder))

    def _configured_interpreter(self, plugin, project=None) -> str:
        """Python projects run with their .venv first, then Tools > Options / Interpreter Path."""
        if plugin is not None and plugin.id.startswith("python"):
            venv = self.project_venv_python(project)
            if venv:
                return venv
        return self.settings.value(f"interpreter/{plugin.id}", "") or "" if plugin is not None else ""

    def _interpreter(self) -> str:
        rp = self.run_plugin()
        found = rp.find_interpreter(self._configured_interpreter(rp))
        if not found:
            found = self.choose_interpreter()
        return found

    def check_ide_updates(self) -> None:
        """Help > Check for Updates: the latest GitHub release of RAD IDE (radide/features/ide_update.py)."""
        from .features.ide_update import check_for_updates
        check_for_updates(self)

    def choose_interpreter(self) -> str:
        rp = self.run_plugin()
        if not rp:
            return ""
        f, _ = QFileDialog.getOpenFileName(self, f"Locate {rp.display_name} interpreter",
                                           "", "Programs (*.exe);;All files (*)")
        if f:
            self.settings.setValue(f"interpreter/{rp.id}", f)
        return f


    def _effective_startup(self, rp) -> str | None:
        return self.run_controller._effective_startup(rp)

    def start_or_continue(self):
        if self.session is not None and self.session.paused:
            self.session.cont()
        else:
            self.run_project(debug=True)

    def run_project(self, debug: bool = True):
        """F5 / Ctrl+F5: a feature may run the project itself (Expo, flutter run, Godot's debug adapter, a VS
        Code debugger: radide/extension_points.py run handlers); otherwise the window runs it."""
        if self.extension_points.run(debug):
            return None
        return self._run_project(debug)

    def _run_project(self, debug: bool = True):
        return self.run_controller._run_project(debug)

    def _make_session(self, spec, debug, plugin, interp, startup=None):
        """The session that runs / debugs the program (emits session_created: assembly / DOS / retro tools
        add their views)."""
        s = self._create_session(spec, debug, plugin, interp, startup)
        if s is not None:
            self.extension_points.emit("session_created", s, debug, plugin)
        return s

    def _create_session(self, spec, debug, plugin, interp, startup=None):
        return self.run_controller._create_session(spec, debug, plugin, interp, startup)

    def _install_debugpy(self, python: str) -> bool:
        return self.run_controller._install_debugpy(python)

    # ---------------------------------------------------------- RAD Hub (cross-language calls)
    def _start_hub(self, spec):
        return self.run_controller._start_hub(spec)

    def _copy_clients(self):
        return self.run_controller._copy_clients()

    def _stop_hub(self):
        return self.run_controller._stop_hub()

    def _append_output(self, text: str):
        return self.run_controller._append_output(text)

    def _form_for_file(self, file: str) -> str | None:
        return self.run_controller._form_for_file(file)

    def _on_stopped(self, info: StopInfo):
        self.extension_points.emit("debug_pausing", info)
        self._show_stopped(info)
        self.extension_points.emit("debug_paused", info)      # Watch, CPU view, native windows ...

    def _show_stopped(self, info: StopInfo):
        return self.run_controller._show_stopped(info)

    def _on_frame_dclick(self, item):
        return self.run_controller._on_frame_dclick(item)

    def _clear_current_line(self):
        return self.run_controller._clear_current_line()

    def _set_run_state(self, text: str) -> None:
        return self.run_controller._set_run_state(text)

    def _on_resumed(self):
        self.extension_points.emit("debug_resuming")
        self._show_resumed()
        self.extension_points.emit("debug_resumed")

    def _show_resumed(self):
        return self.run_controller._show_resumed()

    def stop_project(self):
        return self.run_controller.stop_project()

    def _on_finished(self, code, session=None):
        if session is None:
            snd = self.sender()
            session = snd if snd is not None and hasattr(snd, "user_stopped") else None
        self._show_finished(code, session)
        self.extension_points.emit("program_finished", code, session)

    def _show_finished(self, code, session=None):
        return self.run_controller._show_finished(code, session)

    def closeEvent(self, e):
        # features first (agent tasks running, remote files ...: radide/extension_points.py), then the save question
        if not self.extension_points.confirm_close() or not self._confirm_close_project():
            e.ignore()
            return
        active = self.project
        for st in list(self._pstates.values()):
            self.activate_project(st["project"])
            self._save_breakpoints()
        if active is not None:
            self.activate_project(active)
        self.stop_project()
        self._stop_hub()
        e.accept()
        self.extension_points.shutdown()      # language servers, terminal, layout ... (in registration order)


def parse_command_line(args: list[str]):
    """python -m radide [path ...] [--line N] [--new-window] [--register | --unregister | --shell-status]
    [--quiet] [--desktop | --no-desktop] [--no-uninstall-entry]. Unknown options (Qt's) are ignored."""
    import argparse
    ap = argparse.ArgumentParser(prog="radide", add_help=False)
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--line", "-l", type=int, default=None)
    ap.add_argument("--new-window", "-n", action="store_true")
    ap.add_argument("--register", action="store_true")
    ap.add_argument("--unregister", action="store_true")
    ap.add_argument("--shell-status", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--desktop", dest="desktop", action="store_true", default=None)
    ap.add_argument("--no-desktop", dest="desktop", action="store_false")
    ap.add_argument("--no-uninstall-entry", action="store_true")
    ap.add_argument("--shell-options", default=None)     # e.g. file_assoc,open_with,context_menu (installer tasks)
    ap.add_argument("--if-owner", action="store_true")   # --unregister only a registration of this exe (uninstaller)
    ap.add_argument("--automation", default=None)       # opt-in test automation pipe name (radide/automation)
    ns, _unknown = ap.parse_known_args(args)
    ns.paths = [p for p in ns.paths if p and Path(p).exists()]
    return ns


def main(argv=None):
    argv = sys.argv if argv is None else argv
    from . import agent_cli                  # --check / --build / --run / --publish / --info: headless (agents)
    if agent_cli.wants(list(argv[1:])):
        return agent_cli.main(list(argv[1:]))
    opts = parse_command_line(list(argv[1:]))
    if opts.register or opts.unregister or opts.shell_status:     # Windows integration, no window
        from .shell_integration import cli
        return cli(opts.register, opts.unregister, opts.shell_status, opts.quiet, opts.desktop,
                   not opts.no_uninstall_entry, opts.shell_options, opts.if_owner)
    try:                               # QtWebEngine must be imported before QApplication
        __import__("PyQt6.QtWebEngineWidgets")
    except ImportError:
        pass
    try:                              # DevTools port for debugging JavaScript in the Preview (before QApplication)
        from .web_site.browser_debug import enable_remote_debugging
        enable_remote_debugging(ide_settings())
    except Exception:  # noqa: BLE001 - optional
        pass
    app = QApplication(argv)
    try:                              # the DevTools port is the IDE's own: programs started from it must not inherit it
        from .web_site.browser_debug import seal_child_environment
        seal_child_environment()
    except Exception:  # noqa: BLE001
        pass
    if getattr(sys, "frozen", False):  # release build: children must not inherit the bundled Qt's paths
        from .paths import clean_child_environment
        clean_child_environment()
    app.setApplicationName(APP_NAME)
    test_org = os.environ.get("RADIDE_SETTINGS_ORG", "")    # automation runs from source: test settings only
    if test_org.upper().startswith("RADIDE-TEST") and os.environ.get("RADIDE_AUTOMATION"):
        app.setOrganizationName(test_org)
    app.setStyle("Fusion")
    try:      # one consistent theme: Light unless Tools > Options says Dark (not Windows' dark mode)
        app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    except AttributeError:
        pass
    app.setFont(QFont("Segoe UI", 9))
    win = None

    def excepthook(etype, value, tb):
        # PyQt6 aborts the whole process on an exception escaping a slot unless a hook is set:
        # report it (stderr + Output window) and keep the IDE running.
        import traceback
        text = "".join(traceback.format_exception(etype, value, tb))
        sys.__stderr__ and sys.__stderr__.write(text)
        try:
            if win is not None:
                win.log("*** Internal error (the IDE keeps running):\n" + text.rstrip())
        except Exception:  # noqa: BLE001
            pass
    sys.excepthook = excepthook
    lock = None
    single = not opts.new_window and str(ide_settings().value("options/single_instance", True)).lower() \
        not in ("false", "0", "no")
    if single:                         # one window: a later launch hands its paths over (single_instance.py)
        try:
            from .single_instance import acquire_primary, send
            lock = acquire_primary()
            if lock is None and opts.paths and send(opts.paths, opts.line):
                return 0
        except Exception as e:  # noqa: BLE001 - never stop the IDE from starting
            sys.__stderr__ and sys.__stderr__.write(f"[single instance] {e}\n")
            lock = None
    win = MainWindow()
    if lock is not None:
        try:
            from .single_instance import start_server
            start_server(win, lock)
        except Exception as e:  # noqa: BLE001
            win.log(f"[single instance] {e}")
    if opts.paths:
        from .single_instance import open_target
        for p in opts.paths:
            try:
                open_target(win, Path(p), opts.line)
            except Exception as e:  # noqa: BLE001
                win.log(f"*** cannot open {p}: {e}")
    elif win.option("reopen_last", False) and win.recent_projects():
        win.open_project(Path(win.recent_projects()[0]), ask=False)
    win.show()
    if not opts.paths:                 # unsaved work of a session that crashed / was killed (features/recovery.py)
        def _offer_recovery():
            try:
                from .features.recovery import offer_at_startup
                offer_at_startup(win)
            except Exception as e:  # noqa: BLE001
                win.log(f"[recovery] {e}")
        QTimer.singleShot(300, _offer_recovery)
    # smoke tests of release builds: run a script with win/app - only in test runs (RADIDE-TEST settings),
    # never in a normal user session
    try:                               # opt-in automation channel (RADIDE_AUTOMATION / --automation), off by default
        from .automation import maybe_start, requested
        if requested(opts.automation):
            maybe_start(win, app, opts.automation)
    except Exception as e:  # noqa: BLE001
        win.log(f"*** [automation] {e}")
    hook = os.environ.get("RADIDE_STARTUP_SCRIPT")
    if hook and Path(hook).is_file() and QCoreApplication.organizationName().upper().startswith("RADIDE-TEST"):
        QTimer.singleShot(0, lambda: exec(compile(Path(hook).read_text(encoding="utf-8"), hook, "exec"),  # noqa: S102
                                          {"win": win, "app": app, "__file__": hook}))
    return app.exec()

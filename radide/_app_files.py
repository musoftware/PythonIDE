"""Project files, context menus, imports and saving (app.py)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from PyQt6.QtGui import QAction, QFont
from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog, QLabel, QMenu, QMessageBox
from PyQt6.QtCore import Qt

from . import APP_NAME
from .dialogs import AddItemDialog
from .module_view import ModuleView
from .workspace import add_module, delete_form, delete_module
from .languages import code_extensions, language_label
from .properties import valid_identifier
from .model import write_text_safe


class FilesMixin:
    """Methods of MainWindow, mixed into it."""

    # ================================================================ files & menus
    def _code_text(self, form_name: str) -> str:
        if form_name in self.codeviews:
            return self.codeviews[form_name].editor.text()
        if self.project:
            p = self.project.folder / self.plugin_for_form(form_name).code_file(form_name)
            if p.exists():
                return p.read_text(encoding="utf-8")
        return ""

    def _editor_for_file(self, file: str):
        """Open the editor of a code file (a name of the active project, or a path of any project
        of the solution - that project becomes active)."""
        if self.project is None:
            return None
        hook = getattr(self.sln, "editor_for_file", None)     # foreign solutions: nested paths, many projects
        if callable(hook):
            ed = hook(self, file)
            if ed is not None:
                return ed
        if len(self._pstates) > 1:
            p = Path(file)
            owner = None
            if p.is_absolute():
                owner = next((st["project"] for st in self._pstates.values()
                              if self._pkey(st["project"]) == os.path.normcase(str(p.resolve().parent))), None)
            elif not self._has_file(self.project, p.name):
                owner = next((st["project"] for st in self._pstates.values()
                              if self._has_file(st["project"], p.name)), None)
            if owner is not None and owner is not self.project:
                self.activate_project(owner)
        base = Path(file).name.lower()
        for name in self.project.forms:
            if self.plugin_for_form(name).code_file(name).lower() == base:
                self.open_code(name)
                return self.codeviews[name].editor
        for mod in self.project.modules:
            if mod.lower() == base:
                self.open_module(mod)
                return self.modviews[mod].editor
        if getattr(self.project, "kind", "") == "website" and Path(file).is_absolute() and \
                Path(file).is_file() and callable(getattr(self, "open_file", None)):
            return self.open_file(Path(file))       # web site debugging: .php / .js files of the site
        # the debugger stopped in another source file (Step Into a client library, a designer file, the caller
        # of an event handler...): open it like Visual Studio does, so the current line is shown
        # (open_any_file -> web_workspace.open_file asks _editor_for_file again: not twice)
        if getattr(self, "_opening_debug_file", False):
            return None
        p = Path(file) if Path(file).is_absolute() else Path(self.project.folder) / file
        self._opening_debug_file = True
        try:
            if file and p.is_file() and p.suffix.lower() not in (".exe", ".dll", ".so", ".o", ".obj", ".pyc"):
                ed = self.open_any_file(p)
                return ed if hasattr(ed, "set_current_line") else None
        except OSError:
            pass
        finally:
            self._opening_debug_file = False
        return None

    @staticmethod
    def _has_file(project, filename: str) -> bool:
        from .languages import plugin_for_form
        base = filename.lower()
        if any(m.lower() == base for m in project.modules):
            return True
        return any(plugin_for_form(project, f).code_file(f).lower() == base for f in project.forms)

    def open_module(self, filename: str):
        if self.project is not None:          # a report / scene ... listed as a project file: its own editor
            handled, editor = self.extension_points.open_document(Path(self.project.folder) / filename)
            if handled:
                return editor
        if filename not in self.modviews:
            path = self.project.folder / filename
            mv = ModuleView(self.plugin_for_file(filename), path)
            reader = getattr(self.project, "read_code", None)    # foreign projects: keep the file's encoding
            mv.editor.setText(reader(path) if callable(reader) else
                              (path.read_text(encoding="utf-8") if path.exists() else ""))
            mv.editor.setModified(False)
            mv.editor.set_breakpoints(sorted(self.breakpoints.get(filename, set())))
            mv.editor.modificationChanged.connect(lambda _m, f=filename: self._update_module_title(f))
            mv.editor.breakpointToggled.connect(lambda line, on, f=filename: self._on_bp_toggled(f, line, on))
            mv.editor.contextMenuAboutToShow.connect(lambda m: self._editor_menu(m, None))
            mv.editor.hoverWord.connect(lambda w, pos, ed=mv.editor: self._hover(ed, w, pos))
            self.modviews[filename] = mv
        self._show_tab(self.modviews[filename], filename)
        self._update_module_title(filename)
        self.modviews[filename].editor.setFocus()
        self.extension_points.emit("module_view_shown", filename, self.modviews[filename])

    def _hover(self, editor, word, pos):
        from .tools import hover_value
        hover_value(self, editor, word, pos)

    def _update_module_title(self, filename: str):
        mv = self.modviews.get(filename)
        if mv is not None:
            i = self.tabs.indexOf(mv)
            if i >= 0:
                self.tabs.setTabText(i, filename + ("*" if mv.editor.isModified() else ""))

    def open_generated(self, form_name: str):
        """Show the generated designer code read-only."""
        self.save_all()
        fp = self.plugin_for_form(form_name)
        path = self.project.folder / fp.designer_file(form_name)
        native = getattr(fp, "native_designer_file", None)     # C# native mode: <Form>.Designer.cs (WinForms code)
        if callable(native):
            try:
                path = native(self.project.folder, form_name) or path
            except Exception as e:  # noqa: BLE001 - show the RadControl designer instead
                self.log(f"*** {form_name}.Designer.cs: {e}")
        from .editor import make_editor
        ed = make_editor(fp, path)
        ed.setText(path.read_text(encoding="utf-8") if path.exists() else "")
        ed.setReadOnly(True)
        self._show_tab(ed, path.name + " [read-only]")

    def add_module(self):
        if not self.project:
            return
        i = 1
        stems = {os.path.splitext(m)[0].lower() for m in self.project.modules}
        while f"module{i}" in stems:
            i += 1
        dlg = AddItemDialog(self, "Add Module", f"Module{i}", self.plugin.id, forms=False)
        if not dlg.exec():
            return
        name, language = dlg.name(), dlg.language()
        if not valid_identifier(name) or name.lower() in (f.lower() for f in self.project.forms) or \
                name.lower() in stems:
            QMessageBox.warning(self, APP_NAME, f"'{name}' is not a valid new module name.")
            return
        self.save_all()
        path = add_module(self.project, name, language)
        self._reload_startup_code()
        self._fill_solution()
        self.open_module(path.name)

    def add_existing(self):
        if not self.project:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Add Existing Item", str(self.project.folder),
                                                "Code files (" + " ".join(f"*{e}" for e in code_extensions()) +
                                                ");;All files (*)")
        if not files:
            return
        import shutil
        self.save_all()
        for f in files:
            src = Path(f)
            dst = self.project.folder / src.name
            if src.resolve() != dst.resolve():
                if dst.exists():
                    QMessageBox.warning(self, APP_NAME, f"'{src.name}' already exists in the project folder.")
                    continue
                shutil.copy2(src, dst)
            if src.stem not in self.project.forms:
                add_module(self.project, src.stem, filename=src.name)
        self._reload_startup_code()
        self._fill_solution()

    def _reload_startup_code(self):
        startup = self.project.startup
        if startup in self.codeviews:
            path = self.project.folder / self.plugin_for_form(startup).code_file(startup)
            if path.exists():
                self.codeviews[startup].editor.setText(path.read_text(encoding="utf-8"))
                self.codeviews[startup].editor.setModified(False)

    def delete_form_dialog(self, name: str):
        if QMessageBox.question(self, APP_NAME, f"Delete form '{name}' and its code?\n"
                                "(The files are moved to the project's _deleted folder.)") \
                != QMessageBox.StandardButton.Yes:
            return
        self.save_all()
        for d in (self.designers.pop(name, None), self.codeviews.pop(name, None)):
            if d is not None:
                i = self.tabs.indexOf(d)
                if i >= 0:
                    self.tabs.removeTab(i)
                d.deleteLater()
        if self.properties.doc is self.docs.get(name):
            self.properties.set_document(None, None)
        self.docs.pop(name, None)
        self.breakpoints.pop(self.plugin_for_form(name).code_file(name), None)
        delete_form(self.project, name)
        self._reload_startup_code()
        self._fill_solution()
        self.log(f"Deleted form '{name}'")

    def delete_module_dialog(self, filename: str):
        if QMessageBox.question(self, APP_NAME, f"Delete '{filename}'?\n"
                                "(The file is moved to the project's _deleted folder.)") \
                != QMessageBox.StandardButton.Yes:
            return
        self.save_all()
        mv = self.modviews.pop(filename, None)
        if mv is not None:
            i = self.tabs.indexOf(mv)
            if i >= 0:
                self.tabs.removeTab(i)
            mv.deleteLater()
        delete_module(self.project, filename)
        self._reload_startup_code()
        self._fill_solution()

    def rename_form_dialog(self, name: str):
        new, ok = QInputDialog.getText(self, "Rename Form", "New name:", text=name)
        if ok and new and new != name:
            self._on_form_rename(name, new)

    def set_startup(self, name: str):
        self.project.startup = name
        self.project.save()
        self._fill_solution()
        self.log(f"Startup form: {name}")

    def open_folder(self):
        if self.project:
            import os
            os.startfile(str(self.project.folder))  # noqa: S606 - Windows Explorer

    def project_properties(self):
        if not self.project:
            return
        if self.extension_points.show_properties(self.project):    # e.g. a VB6 mirror project's own dialog
            return
        if getattr(self.project, "kind", "") == "website":
            from .features.web_workspace import site_settings
            site_settings(self, self.project)
            return
        from PyQt6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{self.project.name} Properties")
        lay = QFormLayout(dlg)
        lay.addRow("Project name:", QLabel(self.project.name))
        lay.addRow("Language:", QLabel(self.plugin.display_name))
        lay.addRow("Folder:", QLabel(str(self.project.folder)))
        lay.addRow("Output type:", QLabel("Class Library" if self.project.is_library else "Application"))
        lay.addRow("References:", QLabel(", ".join(self.project.references) or "(none)"))
        if self.sln is not None and len(self.sln.projects) > 1:
            lay.addRow("Solution:", QLabel(f"{self.sln.name}   (StartUp Project: {self.sln.startup or '-'})"))
        startup = QComboBox()
        startup.addItems(self.project.forms)
        startup.setCurrentText(self.project.startup)
        lay.addRow("Startup form:", startup)
        rp = self.run_plugin()
        if self.is_multi_language():
            used = sorted({language_label(self.plugin_for_form(f)) for f in self.project.forms} |
                          {language_label(self.plugin_for_file(m)) for m in self.project.modules})
            lay.addRow("Languages used:", QLabel(", ".join(used)))
        interp = QLabel(rp.find_interpreter(self._configured_interpreter(rp)) or "(not found)")
        lay.addRow(f"Interpreter ({language_label(rp)}):", interp)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        lay.addRow(box)
        if dlg.exec() and startup.currentText():
            self.set_startup(startup.currentText())

    def _solution_menu(self, pos):
        try:
            from .features.solution_ui import solution_menu
        except ImportError:
            solution_menu = None
        if solution_menu is not None and self.project:
            return solution_menu(self, pos)
        self._basic_solution_menu(pos)

    def _basic_solution_menu(self, pos):
        if not self.project:
            m = QMenu(self)
            m.addAction(self.a_new)
            m.addAction(self.a_open)
            m.exec(self.solution.viewport().mapToGlobal(pos))
            return
        item = self.solution.itemAt(pos)
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else ("project", "")
        kind, name = data or ("project", "")
        m = QMenu(self)
        if kind == "project":
            add = m.addMenu("Add")
            add.addAction("Windows Form...", self.add_form)
            add.addAction("Module...", self.add_module)
            add.addAction("Existing Item...", self.add_existing)
            m.addSeparator()
            m.addAction(self.a_run)
            m.addAction(self.a_run_nodebug)
            m.addSeparator()
            m.addAction("Save All", self.save_all)
            m.addAction("Open Folder in File Explorer", self.open_folder)
            m.addSeparator()
            m.addAction("Properties", self.project_properties)
        elif kind in ("design", "code", "generated"):
            m.addAction("Open (Designer)", lambda: self.open_designer(name))
            m.addAction("View Code", lambda: self.open_code(name))
            m.addAction("View Generated Code", lambda: self.open_generated(name))
            m.addSeparator()
            a = m.addAction("Set as Startup Form", lambda: self.set_startup(name))
            a.setEnabled(name != self.project.startup)
            m.addSeparator()
            m.addAction("Rename...", lambda: self.rename_form_dialog(name))
            m.addAction("Delete", lambda: self.delete_form_dialog(name))
            m.addSeparator()
            m.addAction("Add Windows Form...", self.add_form)
        elif kind == "module":
            m.addAction("Open", lambda: self.open_module(name))
            m.addSeparator()
            m.addAction("Delete", lambda: self.delete_module_dialog(name))
        try:                                    # project actions of the clicked file (features/project_menus.py)
            from .features.solution_ui import apply_menu_hooks
            apply_menu_hooks(self, item, m)
        except ImportError:
            pass
        m.exec(self.solution.viewport().mapToGlobal(pos))

    def _tab_menu(self, pos):
        bar = self.tabs.tabBar()
        idx = bar.tabAt(pos)
        if idx < 0:
            return
        w = self.tabs.widget(idx)
        m = QMenu(self)
        m.addAction("Close", lambda: self._close_tab(self.tabs.indexOf(w)))
        m.addAction("Close All But This", lambda: self._close_others(w))
        m.addAction("Close All", lambda: self._close_others(None))
        form = next((n for n, d in {**self.designers, **self.codeviews}.items() if d is w), None)
        if form:
            m.addSeparator()
            m.addAction("View Code", lambda: self.open_code(form))
            m.addAction("View Designer", lambda: self.open_designer(form))
        m.exec(bar.mapToGlobal(pos))

    def _close_others(self, keep):
        for i in reversed(range(self.tabs.count())):
            if self.tabs.widget(i) is not keep:
                self._close_tab(i)

    def _designer_menu(self, form_name: str, m, c):
        """Extra items for the designer's right-click menu."""
        doc = self._doc(form_name)
        code = self._code_text(form_name)
        fp = self.plugin_for_form(form_name)
        events = fp.events_for(c)
        if events:
            sub = QMenu("Events", m)
            bold = QFont()
            bold.setBold(True)
            for ev in events:
                handler = fp.handler_for(doc.form, c, ev)
                label = f"{ev}.Click" if c is not None and c.type in ("MenuStrip", "ToolStrip") else ev
                a = sub.addAction(label, lambda e=ev: doc.eventRequested.emit(c, e))
                if fp.find_handler(code, handler) >= 0:
                    a.setFont(bold)
            m.insertMenu(m.actions()[1] if len(m.actions()) > 1 else None, sub)
        if c is not None and not c.ctype.nonvisual and len(doc.selection) > 1:
            al = QMenu("Align", m)
            for text, mode in (("Lefts", "left"), ("Centers", "center_v"), ("Rights", "right"),
                               ("Tops", "top"), ("Middles", "middle"), ("Bottoms", "bottom"),
                               ("Same Size", "same_size")):
                al.addAction(text, lambda m_=mode: doc.align(m_)).setEnabled(doc.can_format(mode))
            m.addMenu(al)
        m.addSeparator()
        if c is None:
            m.addAction("Add Windows Form...", self.add_form)
            m.addAction("Select All", lambda: doc.select_many(doc.form.ordered()))
        m.addAction("Properties", lambda: (self.dock_props.show(), self.dock_props.raise_(),
                                           self.properties.tabs.setCurrentIndex(0)))
        self.extension_points.emit("designer_menu", form_name, m, c)     # animations, variants ...

    def _editor_menu(self, m, form_name):
        first = m.actions()[0] if m.actions() else None
        extra = []
        if form_name:
            extra.append(("View Designer", lambda: self.open_designer(form_name)))
        if self.run_plugin() is not None and self.run_plugin().supports_debug:
            extra.append(("Toggle Breakpoint", self.toggle_breakpoint))
        extra.append(("Run (F5)", self.start_or_continue))
        for text, slot in extra:
            a = QAction(text, m)
            a.triggered.connect(slot)
            m.insertAction(first, a)
        if first is not None:
            m.insertSeparator(first)
        self.extension_points.emit("editor_menu", m, form_name)

    # ================================================================ import
    def _ask_import_target(self, src: Path, suffix: str) -> Path | None:
        default = src.parent / f"{src.stem}{suffix}"
        d = QFileDialog.getExistingDirectory(self, "Folder for the new RAD IDE project", str(src.parent))
        if not d:
            return None
        target = Path(d) / f"{src.stem}{suffix}"
        if target.exists() and any(target.iterdir()):
            QMessageBox.warning(self, APP_NAME, f"The folder already exists and is not empty:\n{target}")
            return None
        return target if d else default

    def _show_import_report(self, rep, title: str):
        self.log(rep.text())
        if rep.project is None:
            QMessageBox.warning(self, title, rep.text())
            return
        QMessageBox.information(self, title, rep.text() + f"\n\nProject: {rep.project.folder}")
        self.open_project(rep.project.folder, ask=False)

    def import_python(self):
        if not self._confirm_close_project():
            return
        f, _ = QFileDialog.getOpenFileName(self, "Import Python GUI Program", "", "Python files (*.py *.pyw)")
        if not f:
            return
        src = Path(f)
        target = self._ask_import_target(src, "_RAD")
        if target is None:
            return
        from .importers.python_import import detect_toolkit, import_python_program
        src_text = src.read_text(encoding="utf-8-sig", errors="replace")
        interp = sys.executable
        if detect_toolkit(src_text) == "qt":
            interp = QFileDialog.getOpenFileName(
                self, "Python interpreter that has PySide6/PyQt installed (Cancel = use the IDE's)",
                str(src.parent), "python.exe (python*.exe)")[0] or sys.executable
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.statusBar().showMessage(f"Importing {src.name} (running it to read its windows)...")
        try:
            from .progress import run_blocking      # runs the program to read its windows: worker thread
            rep = run_blocking(self, f"Importing {src.name}", lambda r: import_python_program(src, target, interp))
        finally:
            QApplication.restoreOverrideCursor()
            self.statusBar().clearMessage()
        self._show_import_report(rep, "Import Python Program")

    def import_vb6(self):
        if not self._confirm_close_project():
            return
        f, _ = QFileDialog.getOpenFileName(self, "Import Visual Basic 6 Project", "",
                                           "VB6 project or form (*.vbp *.frm)")
        if not f:
            return
        src = Path(f)
        target = self._ask_import_target(src, "_RAD")
        if target is None:
            return
        from .languages import all_plugins
        from .importers.vb6_import import import_vb6
        langs = [p.display_name for p in all_plugins()]
        ids = [p.id for p in all_plugins()]
        default = ids.index("vb-basic") if "vb-basic" in ids else 0
        choice, ok = QInputDialog.getItem(self, "Import VB6", "Target language:", langs, default, False)
        if not ok:
            return
        rep = import_vb6(src, target, ids[langs.index(choice)])
        self._show_import_report(rep, "Import VB6 Project")

    # ================================================================ save
    def save_all(self) -> bool:
        """Save every open document of every project of the solution (and of every DocumentProvider);
        the extension points' save listeners run before and afterwards, whatever the result. The Save All
        command and Ctrl+S call this method too: every way of saving goes through the same steps."""
        ep = self.extension_points
        ep.before_save_all()
        ok = False
        try:
            providers_ok = ep.save_documents()     # image editor, designers ... (any project)
            ok = self._save_projects(providers_ok)
            return ok
        finally:
            ep.after_save_all(ok)

    def _save_projects(self, providers_ok: bool) -> bool:
        if not self.project:             # loose files only (an image, a notebook ...): their save is the result -
            return providers_ok          # False here kept the IDE open after "Save changes?" -> Save
        active = self.project
        saved_libs = []
        try:
            for st in list(self._pstates.values()) or [None]:
                if st is not None:
                    self.activate_project(st["project"])
                if self._save_active_project() and self.project.is_library:
                    saved_libs.append(self.project)
        except OSError as e:            # disk full / read-only / locked: nothing truncated, documents stay dirty
            self.activate_project(active)
            self.show_save_error(e)
            return False
        self.activate_project(active)
        if saved_libs and self.sln is not None:   # consumers see the library's new functions
            from .features.solution_ui import refresh_consumers
            refresh_consumers(self, saved_libs)
        try:                            # everything is on disk: drop the crash recovery snapshot
            from .features.recovery import snapshot
            snapshot(self)
        except Exception:  # noqa: BLE001
            pass
        if not providers_ok:
            self.statusBar().showMessage("Some files were not saved - see the Output window", 8000)
            return False
        self.statusBar().showMessage("All files saved", 3000)
        return True

    def _save_form(self, name: str) -> bool:
        """Save one form (code file, .form and generated designer code); True when code was written.
        Emits form_saving before and form_saved(name, completed) after (format on save, resources ...)."""
        self.extension_points.emit("form_saving", name)
        completed = False
        try:
            result = self._write_form(name)
            completed = True
            return result
        finally:
            self.extension_points.emit("form_saved", name, completed)

    def _write_form(self, name: str) -> bool:
        wrote = False
        doc = self._doc(name)
        fp = self.plugin_for_form(name)
        code_path = self.project.folder / fp.code_file(name)
        saver = getattr(self.project, "save_form", None)      # foreign projects write their native files
        if callable(saver):
            cv = self.codeviews.get(name)
            code = cv.editor.text() if cv is not None else None
            changed = bool(cv is not None and cv.editor.isModified())
            new_code = saver(name, doc.form, code, changed, doc.modified)
            if cv is not None:
                if isinstance(new_code, str) and new_code != code:
                    self._replace_code(cv, new_code)
                cv.editor.setModified(False)
            doc.set_modified(False)
            self._update_tab_titles(name)
            return changed or isinstance(new_code, str)
        if name in self.codeviews:
            cv = self.codeviews[name]
            code = cv.editor.text()
            if cv.editor.isModified() or not code_path.exists():
                write_text_safe(code_path, code)
                cv.editor.setModified(False)
                wrote = True
        else:
            code = code_path.read_text(encoding="utf-8")
        doc.save()
        designer_path = self.project.folder / fp.designer_file(name)
        write_text_safe(designer_path, fp.generate_designer(doc.form, code))
        self._update_tab_titles(name)
        return wrote

    def _save_active_project(self) -> bool:
        """Save the active project's documents; True when a code file was written. Emits project_saving
        before and project_saved(completed) after (format on save, VB6 mirror write-back ...)."""
        self.extension_points.emit("project_saving")
        completed = False
        try:
            result = self._write_active_project()
            completed = True
            return result
        finally:
            self.extension_points.emit("project_saved", completed)

    def _write_active_project(self) -> bool:
        wrote = False
        names = set(self.docs) | set(self.codeviews)
        for name in names:
            wrote = self._save_form(name) or wrote
        for mod, mv in self.modviews.items():
            if mv.editor.isModified():
                writer = getattr(self.project, "write_code", None)     # foreign projects: same encoding
                if callable(writer):
                    writer(self.project.folder / mod, mv.editor.text())
                else:
                    write_text_safe(self.project.folder / mod, mv.editor.text())
                mv.editor.setModified(False)
                self._update_module_title(mod)
                wrote = True
        self.project.save()
        self._save_breakpoints()
        return wrote

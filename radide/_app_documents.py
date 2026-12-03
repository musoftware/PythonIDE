"""Document tabs, designers, code views and the Edit menu (app.py)."""
from __future__ import annotations

from PyQt6.QtWidgets import QApplication, QLineEdit, QMenu, QMessageBox, QPlainTextEdit
from PyQt6.QtCore import Qt

from . import APP_NAME
from .controls import CONTROL_TYPES, event_args
from .editor import CodeView
from .designer import DesignerView
from .model import FORM_LOAD_ERRORS, Form
from .document import FormDocument
from .module_view import ModuleView
from .start_page import StartPage
from .toolbox import TOOL_STATE
from .workspace import rename_form
from .properties import valid_identifier


class DocumentsMixin:
    """Methods of MainWindow, mixed into it."""

    # ================================================================ documents
    def _doc(self, name: str) -> FormDocument:
        if name not in self.docs:
            loader = getattr(self.project, "load_form", None)    # foreign projects: native form file
            doc = FormDocument(loader(name) if callable(loader) else Form.load(self.project.form_path(name)),
                               self.project.form_path(name))
            doc.eventRequested.connect(lambda owner, ev, n=name: self.goto_event(n, owner, ev))
            doc.modifiedChanged.connect(lambda _m, n=name: self._update_tab_titles(n))
            doc.renamed.connect(lambda old, new, n=name: self._on_control_renamed(n, old, new))
            doc.codeRenamed.connect(lambda old, new, n=name: self._on_control_renamed(n, old, new))
            doc.formRenameRequested.connect(self._on_form_rename)
            doc.undoStateChanged.connect(self._update_actions)
            doc.selectionChanged.connect(lambda _c: self._update_actions())
            self.docs[name] = doc
        return self.docs[name]

    def _show_tab(self, widget, title: str):
        idx = self.tabs.indexOf(widget)
        if idx < 0:
            if self._active_key and widget.property("radProject") is None:
                widget.setProperty("radProject", self._active_key)      # the project it belongs to
                if self.project is not None and len(self._pstates) > 1:
                    widget.setToolTip(f"{self.project.name}: {title}")
            idx = self.tabs.addTab(widget, title)
            if self.project is not None and len(self._pstates) > 1:
                self.tabs.setTabToolTip(idx, f"{title}  ({self.project.name})")
        self.tabs.setCurrentIndex(idx)

    def open_designer(self, name: str):
        """Open (or show) the designer of a form. Emits designer_opening, then form_opened + designer_opened;
        a damaged .form goes to the form_load_failed handlers (radide/extension_points.py)."""
        self.extension_points.emit("designer_opening", name)
        opened, result = self._open_form_view(self._open_designer, name)
        if opened:
            self.extension_points.emit("designer_opened", name)
        return result

    def _open_form_view(self, opener, name: str):
        """(opened, result) of opener(name); a damaged .form is reported, not raised, when a feature
        handles form_load_failed (file_integrity: "Cannot open form ... the file was not changed")."""
        known = name in self.docs
        try:
            result = opener(name)
        except FORM_LOAD_ERRORS as e:
            if not self.extension_points.has_handlers("form_load_failed"):
                raise
            self.extension_points.emit("form_load_failed", name, e)
            return False, None
        self.extension_points.emit("form_opened", name, not known and name in self.docs)
        return True, result

    def _open_designer(self, name: str):
        if name not in self.docs and self.project is not None and not self.project.form_path(name).is_file():
            self.log(f"*** The form file was not found: {self.project.form_path(name)}")
            self.statusBar().showMessage(f"{name}.form is missing", 5000)
            return
        doc = self._doc(name)
        if name not in self.designers:
            self.designers[name] = DesignerView(doc)
            self.designers[name].contextActions.connect(lambda m, c, n=name: self._designer_menu(n, m, c))
        self._show_tab(self.designers[name], f"{name}.form [Design]")
        self._update_tab_titles(name)
        self.designers[name].overlay.setFocus()

    def _codeview(self, name: str) -> CodeView:
        if name not in self.codeviews:
            fp = self.plugin_for_form(name)
            path = self.project.folder / fp.code_file(name)
            cv = CodeView(self._doc(name), fp, path)
            reader = getattr(self.project, "read_code", None)    # foreign projects: keep the file's encoding
            cv.editor.setText(reader(path) if callable(reader) else
                              (path.read_text(encoding="utf-8") if path.exists() else ""))
            cv.editor.setModified(False)
            fname = fp.code_file(name)
            cv.editor.set_breakpoints(sorted(self.breakpoints.get(fname, set())))
            cv.editor.contextMenuAboutToShow.connect(lambda m, n=name: self._editor_menu(m, n))
            cv.editor.hoverWord.connect(lambda w, pos, ed=cv.editor: self._hover(ed, w, pos))
            cv.editor.modificationChanged.connect(lambda _m, n=name: self._update_tab_titles(n))
            cv.editor.breakpointToggled.connect(lambda line, on, f=fname: self._on_bp_toggled(f, line, on))
            self.codeviews[name] = cv
        cv = self.codeviews[name]
        self.extension_points.emit("code_view_requested", name, cv)      # language servers ...
        return cv

    def open_code(self, name: str):
        """Open (or show) the code of a form (emits form_opened; a damaged .form: form_load_failed)."""
        return self._open_form_view(self._open_code, name)[1]

    def _open_code(self, name: str):
        if name not in self.docs and self.project is not None and not self.project.form_path(name).is_file():
            self.log(f"*** The form file was not found: {self.project.form_path(name)}")
            return
        cv = self._codeview(name)
        self._show_tab(cv, self.plugin_for_form(name).code_file(name))
        self._update_tab_titles(name)
        cv.editor.setFocus()

    def goto_event(self, form_name: str, owner, event: str):
        """Double-click on a control: jump to (or create) its event handler."""
        doc = self._doc(form_name)
        cv = self._codeview(form_name)
        self.open_code(form_name)
        if not event:
            return
        fp = self.plugin_for_form(form_name)
        handler = fp.handler_for(doc.form, owner, event)
        code = cv.editor.text()
        line = fp.find_handler(code, handler)
        if line < 0:
            args = None if owner is not None and owner.type in ("MenuStrip", "ToolStrip") else event_args(event)
            code, line = fp.add_handler(code, handler, doc.form, args)
            self._replace_code(cv, code)
            doc.set_modified()   # designer code must be regenerated (Ring binds events)
        else:
            line += 1
        cv.editor.goto_line(line)

    @staticmethod
    def _replace_code(cv: CodeView, code: str):
        ed = cv.editor
        line, col = ed.getCursorPosition()
        ed.beginUndoAction()
        ed.selectAll()
        ed.replaceSelectedText(code)
        ed.endUndoAction()
        ed.setCursorPosition(min(line, ed.lines() - 1), col)

    def _on_control_renamed(self, form_name: str, old: str, new: str):
        cv = self._codeview(form_name)
        code = cv.editor.text()
        fp = self.plugin_for_form(form_name)
        rename = getattr(fp, "rename_control", None) or fp.rename_symbol    # code only, not strings / comments
        updated = rename(code, old, new)
        if updated != code:
            self._replace_code(cv, updated)
            self.log(f"Renamed '{old}' to '{new}' in {fp.code_file(form_name)}")

    def _on_form_rename(self, old: str, new: str):
        if callable(getattr(self.project, "load_form", None)):     # foreign project: native names stay
            QMessageBox.information(self, APP_NAME, "Renaming the form of a project opened in place is not "
                                    "supported here - rename it in its own IDE (the files keep their names).")
            self.properties.refresh()
            return
        if not valid_identifier(new) or new.lower() in (f.lower() for f in self.project.forms if f != old):
            QMessageBox.warning(self, APP_NAME, f"'{new}' is not a valid form name.")
            self.properties.refresh()
            return
        if QMessageBox.question(self, APP_NAME, f"Rename form '{old}' to '{new}'?\n"
                                "All files are saved and renamed.") != QMessageBox.StandardButton.Yes:
            self.properties.refresh()
            return
        self.save_all()
        rename_form(self.project, old, new)
        self.breakpoints.pop(old, None)
        self.open_project(self.solution_path(), ask=False, activate=self.project.folder)
        self.open_designer(new)
        self.log(f"Form '{old}' renamed to '{new}'")

    def _current_form(self) -> str | None:
        w = self.tabs.currentWidget()
        for name, d in self.designers.items():
            if d is w:
                return name
        for name, c in self.codeviews.items():
            if c is w:
                return name
        return None

    def _current_designer(self) -> DesignerView | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, DesignerView) else None

    def _current_code(self) -> CodeView | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, (CodeView, ModuleView)) else None

    def view_code(self):
        name = self._current_form()
        if name:
            self.open_code(name)

    def view_designer(self):
        name = self._current_form()
        if name:
            self.open_designer(name)

    def _on_tab_changed(self, _idx):
        owner = self.project_of_widget(self.tabs.currentWidget())
        if owner is not None and owner is not self.project:
            self.activate_project(owner)          # the focused document decides the active project
        d = self._current_designer()
        if d is not None and self.project is not None:
            self.properties.set_document(d.doc, self.plugin_for_form(d.doc.form.name)
                                         if d.doc.form.name in self.project.forms else self.plugin)
            self.toolbox.setEnabled(True)
        else:
            self.toolbox.setEnabled(False)
            TOOL_STATE.set(None)
        self._update_actions()

    def _close_tab(self, idx: int):
        w = self.tabs.widget(idx)
        if hasattr(w, "maybe_close") and not w.maybe_close():     # e.g. Design View: "Save changes?"
            return
        self.tabs.removeTab(idx)
        if isinstance(w, StartPage):
            w.deleteLater()

    def _update_tab_titles(self, name: str):
        doc = self.docs.get(name)
        if name in self.designers:
            i = self.tabs.indexOf(self.designers[name])
            if i >= 0:
                self.tabs.setTabText(i, f"{name}.form [Design]" + ("*" if doc and doc.modified else ""))
        if name in self.codeviews:
            cv = self.codeviews[name]
            i = self.tabs.indexOf(cv)
            if i >= 0:
                self.tabs.setTabText(i, self.plugin_for_form(name).code_file(name) +
                                     ("*" if cv.editor.isModified() else ""))

    def _update_title(self):
        self._set_title()
        if hasattr(self, "extension_points"):
            self.extension_points.emit("title_updated")

    def _set_title(self):
        title = f"{self.project.name} - {APP_NAME}" if self.project else APP_NAME
        if self.project and self.sln is not None and (len(self.sln.projects) > 1 or not self.sln.implicit) \
                and self.sln.name != self.project.name:
            title = f"{self.project.name} - Solution '{self.sln.name}' - {APP_NAME}"
        if self.session is not None:
            title += " [break]" if self.session.paused else " [run]"
        self.setWindowTitle(title)

    def _update_actions(self):
        has = self.project is not None
        d, cv = self._current_designer(), self._current_code()
        running = self.session is not None and self.session.running()
        paused = running and self.session.paused
        for a in (self.a_save, self.a_add_form, self.a_code, self.a_design, self.a_close_sln):
            a.setEnabled(has)
        cur = self.tabs.currentWidget()
        title = self.tabs.tabText(self.tabs.currentIndex()).rstrip("*") if cur is not None else ""
        savable = cur is not None and not isinstance(cur, StartPage) and (
            d is not None or cv is not None or callable(getattr(cur, "save", None)))
        self.a_save_file.setEnabled(savable)
        self.a_save_file.setText(f"&Save {title}" if savable and title else "&Save")
        self.a_run.setEnabled(has and (not running or paused))
        self.a_run_nodebug.setEnabled(has and not running)
        self.a_stop.setEnabled(running or getattr(self, "web_server", None) is not None)
        for a in (self.a_step_into, self.a_step_over, self.a_step_out):
            a.setEnabled(paused)
        cvp = getattr(getattr(cv, "editor", None), "plugin", None) or self.plugin
        self.a_bp.setEnabled(cv is not None and cvp is not None and cvp.supports_debug)
        self.a_undo.setEnabled(bool(d and d.doc.can_undo()) or cv is not None)
        self.a_redo.setEnabled(bool(d and d.doc.can_redo()) or cv is not None)
        sel = bool(d and d.doc.selection)
        for a in (self.a_cut, self.a_copy, self.a_delete):
            a.setEnabled(sel or cv is not None)
        self.a_paste.setEnabled(d is not None or cv is not None)
        self.a_select_all.setEnabled(d is not None or cv is not None)
        self.format_menu.setEnabled(d is not None)
        self._update_title()
        if hasattr(self, "extension_points"):
            self.extension_points.emit("actions_updated")     # features' own commands / Edit commands

    # ================================================================ edit
    @staticmethod
    def _focused_text_widget():
        """A plain text field with focus (Properties cell, Immediate input...)
        gets the Edit commands instead of the designer/editor."""
        w = QApplication.focusWidget()
        if isinstance(w, (QLineEdit, QPlainTextEdit)):
            return w
        return None

    def edit_undo(self):
        tw = self._focused_text_widget()
        if tw is not None:
            return tw.undo()
        d, cv = self._current_designer(), self._current_code()
        if d:
            d.doc.undo()
        elif cv:
            cv.editor.undo()

    def edit_redo(self):
        tw = self._focused_text_widget()
        if tw is not None:
            return tw.redo()
        d, cv = self._current_designer(), self._current_code()
        if d:
            d.doc.redo()
        elif cv:
            cv.editor.redo()

    def _edit(self, op: str):
        tw = self._focused_text_widget()
        if tw is not None:
            fn = {"cut": "cut", "copy": "copy", "paste": "paste", "select_all": "selectAll",
                  "delete": "del_" if isinstance(tw, QLineEdit) else "cut"}[op]
            if hasattr(tw, fn):
                getattr(tw, fn)()
            return
        d, cv = self._current_designer(), self._current_code()
        if d is not None:
            doc = d.doc
            if op == "cut":
                doc.cut()
            elif op == "copy":
                doc.copy()
            elif op == "paste":
                doc.paste()
            elif op == "delete":
                doc.remove_controls(list(doc.selection))
            elif op == "select_all":
                doc.select_many(doc.form.ordered())
            self._update_actions()
        elif cv is not None:
            ed = cv.editor
            {"cut": ed.cut, "copy": ed.copy, "paste": ed.paste,
             "delete": ed.removeSelectedText, "select_all": ed.selectAll}[op]()

    def _align(self, mode: str):
        d = self._current_designer()
        if d:
            d.doc.align(mode)

    def _order(self, front: bool):
        d = self._current_designer()
        if d and d.doc.selection:
            d.doc.reorder(list(d.doc.selection), front)    # VS: every selected control

    def _toolbox_dclick(self, item):
        """Toolbox double-click (VS): the control is added to the shown form at once."""
        name = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        d = self._current_designer()
        if d is None or not name or name not in CONTROL_TYPES:
            return
        TOOL_STATE.set(None)
        d.add_default(name)

    def _sync_format_menu(self):
        """Grey out the Format commands that do not apply to the selection (as Visual Studio does)."""
        d = self._current_designer()
        doc = d.doc if d is not None else None
        for mode, a in getattr(self, "format_actions", {}).items():
            a.setEnabled(bool(doc is not None and doc.can_format(mode)))
        for menu in self.format_menu.findChildren(QMenu):
            acts = [a for a in menu.actions() if not a.isSeparator()]
            if acts and all(a in self.format_actions.values() for a in acts):
                menu.setEnabled(any(a.isEnabled() for a in acts))
        visual = bool(doc is not None and any(not c.ctype.nonvisual for c in doc.selection))
        for a in (getattr(self, "a_bring_front", None), getattr(self, "a_send_back", None)):
            if a is not None:
                a.setEnabled(visual)

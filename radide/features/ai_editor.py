"""AI in the editor and the designers (docs/CONTRACTS.md 9.4).

* Inline completions (ghost text) in Monaco: radide/web/editor.html registers an inline
  completions provider that asks Python through the `rad` QWebChannel bridge; the request goes
  to ai.default("complete").  Debounced, Tab accepts, Esc dismisses, Alt+\\ asks explicitly.
  The "AI" button of the status bar turns it on/off.  CLI agents (they spend the user's quota and
  are slow) are only asked on Alt+\\; local models and API keys are asked automatically.
* Ctrl+I inline edit: a prompt box over the selection -> the streamed replacement is shown as a
  diff in the box -> Accept (Ctrl+Enter) / Reject (Esc) / Review in the side-by-side diff view.
* Editor right-click "AI" submenu: Explain, Fix, Refactor, Add comments, Generate docs,
  Generate tests, Translate to another language of the IDE.
* Error List "Fix with AI" / "Explain with AI", Git Changes "Generate commit message",
  form designer "Generate Form with AI..." and "Generate Event Handler with AI...".

Explanations go to the AI Chat panel when it is installed (radide/features/ai_chat.py), else to
a result window.  Everything uses radide.ai (9.1) and radide.ai.diffview (9.3)."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QObject, QPoint, Qt, QTimer
from PyQt6.QtGui import QAction, QKeySequence, QShortcut
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QToolButton

from .. import ai
from ._ai_editor_text import (ACTIONS, INLINE_KEY, _ask_system, _fence, _log, _remember_win, _settings, _status, _win_of,
    caret_point, edit_prompt, editor_language, editor_lines, editor_path, fit_replacement,
    full_lines, get_selection, inline_delay, inline_enabled, is_monaco, ready, selection_scope,
    strip_fences, text_of_range)
from ._ai_editor_inline import InlineCompleter, InlineEditBox, ResultDialog
from ._ai_editor_forms import (GenerateFormDialog, HandlerDialog, apply_generated_form, clean_commit_message, form_prompt,
    sanitize_form)


# ============================================================================ the controller
class AIEditor(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.box: InlineEditBox | None = None
        self.prompts: list[str] = []
        self.last_applied = None
        self.inline = InlineCompleter(self)
        self.windows: list = []
        self._hooked = set()
        self.button = None
        self.route_to_chat = True        # Explain -> the AI Chat panel when it exists

    # ------------------------------------------------------------ editor hooks
    def hook_editor(self, ed):
        if id(ed) in self._hooked:
            return
        self._hooked.add(id(ed))
        ed.destroyed.connect(lambda *_a, k=id(ed): self._hooked.discard(k))
        ed.contextMenuAboutToShow.connect(lambda m, e=ed: self.add_menu(m, e))
        if is_monaco(ed):
            ed.inlineEditRequested.connect(lambda x, y, h, e=ed: self.inline_edit(e, anchor=QPoint(x, y), line_h=h))
        else:
            sc = QShortcut(QKeySequence("Ctrl+I"), ed, lambda e=ed: self.inline_edit(e))
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)

    def add_menu(self, m: QMenu, ed):
        sub = m.addMenu("AI")
        sub.setObjectName("radAiMenu")
        sub.addAction("Edit with AI...\tCtrl+I", lambda: self.inline_edit(ed))
        if is_monaco(ed):
            sub.addAction("Suggest Completion\tAlt+\\", ed.trigger_inline_suggest)
        sub.addSeparator()
        for aid in ("explain", "fix", "refactor", "comments", "docs", "tests"):
            sub.addAction(ACTIONS[aid][0], lambda a=aid: self.run_action(ed, a))
        tr = sub.addMenu("Translate To")
        for title, plugin in self.translate_targets(ed):
            tr.addAction(title, lambda p=plugin: self.translate(ed, p))
        return sub

    # ------------------------------------------------------------ status bar button
    def make_button(self):
        b = QToolButton()
        b.setObjectName("radAiStatus")
        b.setAutoRaise(True)
        b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        # no menu arrow (it was drawn clipped over the text as "AI,"); a fixed width that fits the longest
        # state so the status bar does not jump and nothing is cut in any theme / font
        b.setStyleSheet("QToolButton#radAiStatus { padding: 0px 8px; }"
                        "QToolButton#radAiStatus::menu-indicator { image: none; width: 0px; }")
        fm = b.fontMetrics()
        b.setMinimumWidth(max(fm.horizontalAdvance(s) for s in ("AI ✓", "AI off", "AI …")) + 22)
        menu = QMenu(b)
        self.a_inline = menu.addAction("Inline Completions (ghost text)")
        self.a_inline.setCheckable(True)
        self.a_inline.toggled.connect(self.set_inline)
        menu.addAction("Suggest Now\tAlt+\\", self.suggest_now)
        menu.addSeparator()
        self.a_prov = menu.addAction("")
        self.a_prov.setEnabled(False)
        menu.addAction("AI Settings...", self.open_settings)
        menu.aboutToShow.connect(self.update_button)
        b.setMenu(menu)
        self.button = b
        self.update_button()
        return b

    def set_busy(self, on: bool):
        self._busy = on
        self.update_button()

    def update_button(self):
        b = self.button
        if b is None:
            return
        on = inline_enabled()
        self.a_inline.blockSignals(True)
        self.a_inline.setChecked(on)
        self.a_inline.blockSignals(False)
        try:
            p, model = ai.default("complete")
            prov = f"{p.name}" + (f" - {model}" if model else "")
            auto = p.kind not in ("cli", "web")
        except Exception:  # noqa: BLE001
            prov, auto = "(no provider)", False
        self.a_prov.setText(f"Completions: {prov}")
        busy = getattr(self, "_busy", False)
        b.setText("AI …" if busy else ("AI ✓" if on else "AI off"))
        tip = [f"Inline AI completions: {'on' if on else 'off'}", f"Provider: {prov}"]
        if on and not auto:
            tip.append("This provider is asked only with Alt+\\ (CLI agents are slow and use your quota).")
        if self.inline.last_error:
            tip.append(f"Last error: {self.inline.last_error.splitlines()[0][:160]}")
        tip.append("Tab = accept, Esc = dismiss, Ctrl+I = edit with AI")
        b.setToolTip("\n".join(tip))

    def set_inline(self, on: bool):
        _settings().setValue(INLINE_KEY, bool(on))
        self.inline.backoff_until = 0
        self.push_inline_state()
        self.update_button()
        _status(self.win, f"AI inline completions {'on' if on else 'off'}", 3000)

    def push_inline_state(self, ed=None):
        from ..monaco_editor import MonacoEditor
        eds = [ed] if ed is not None else self.win.findChildren(MonacoEditor)
        for e in eds:
            try:
                e.set_inline_enabled(inline_enabled(), inline_delay())
            except Exception:  # noqa: BLE001
                pass

    def suggest_now(self):
        ed = self.current_editor()
        if ed is not None and is_monaco(ed):
            ed.trigger_inline_suggest()

    def open_settings(self):
        try:
            from .ai_settings import show_ai_settings
            show_ai_settings(self.win)
        except Exception as e:  # noqa: BLE001
            _log(self.win, f"[ai] cannot open the AI settings: {e}")

    # ------------------------------------------------------------ helpers
    def current_editor(self):
        from ..ai.context import current_editor
        ed, _p = current_editor(self.win)
        return ed if ed is not None and hasattr(ed, "contextMenuAboutToShow") else None

    def remember_prompt(self, text: str):
        if text in self.prompts:
            self.prompts.remove(text)
        self.prompts.insert(0, text)
        del self.prompts[30:]

    def translate_targets(self, ed):
        from ..languages import all_plugins
        cur = getattr(getattr(ed, "plugin", None), "id", "")
        seen, out = set(), []
        for p in sorted(all_plugins(), key=lambda p: (p.display_name or p.id).lower()):
            title = p.display_name or p.id
            if p.id == cur or not p.code_ext or title in seen:
                continue
            seen.add(title)
            out.append((title, p))
        return out

    def offer_add_to_project(self, path: Path):
        win = self.win
        proj = getattr(win, "project", None)
        if proj is None:
            return
        try:
            if path.parent.resolve() != Path(proj.folder).resolve() or path.name in proj.modules:
                return
        except OSError:
            return
        if getattr(proj, "kind", "") == "website":
            return
        if QMessageBox.question(win, "AI", f"Add {path.name} to the project '{proj.name}'?") \
                == QMessageBox.StandardButton.Yes:
            proj.modules.append(path.name)
            proj.save()
            try:
                win._fill_solution()
                win.open_module(path.name)
            except Exception as e:  # noqa: BLE001
                _log(win, f"[ai] {e}")

    # ------------------------------------------------------------ Ctrl+I
    def inline_edit(self, ed, instruction: str = "", rng=None, extra: str = "", title: str = "",
                    auto: bool = False, anchor: QPoint | None = None, line_h: int = 18):
        if ed is None:
            ed = self.current_editor()
            if ed is None:
                _status(self.win, "Open a code file first", 3000)
                return None
        if ed.isReadOnly():
            _status(self.win, "The editor is read-only", 3000)
            return None
        if self.box is not None:
            self.box.reject()
        if rng is None:
            l1, c1, l2, c2 = get_selection(ed)
            if (l1, c1) == (l2, c2):
                rng = (l1, c1, l1, c1)               # nothing selected: insert at the cursor
            else:
                if l2 > l1 and c2 == 0:
                    l2 -= 1
                rng = full_lines(ed, l1, l2)

        def open_at(pt, h):
            self.box = InlineEditBox(self, ed, rng, instruction, extra, title, pt, h)
            if auto and instruction:
                self.box.generate()
        if anchor is not None:
            open_at(anchor, line_h)
        else:
            caret_point(ed, open_at)
        return True

    # ------------------------------------------------------------ editor commands
    def run_action(self, ed, aid: str, extra: str = ""):
        title, kind, instruction = ACTIONS[aid]
        rng, scope = selection_scope(ed)
        if kind == "edit":
            if aid == "fix":
                probs = self.problems_for(ed)
                if probs:
                    extra = (extra + "\n" if extra else "") + "Problems reported by the IDE for this file:\n" + probs
            self.inline_edit(ed, instruction, rng=rng, extra=extra, title=f"AI: {title}", auto=True)
            return
        code = text_of_range(ed, rng)
        lang = editor_language(ed)
        name = Path(editor_path(ed)).name or "untitled"
        what = "the selected code" if scope == "selection" else f"the file {name}" if scope == "file" else \
            f"this part of {name}"
        prompt = f"{instruction}\n\nThis is {what} (language: {lang}):\n{_fence(lang, code)}"
        if aid == "explain" and self.ask_chat(ed, prompt, title="Explain"):
            return
        suggest = ""
        if aid == "tests":
            p = Path(editor_path(ed) or "code.txt")
            suggest = f"test_{p.stem}{p.suffix}" if p.suffix == ".py" else f"{p.stem}Test{p.suffix}"
        self.show_result(f"AI: {title} - {name}", prompt, ed=ed, suggest_name=suggest)

    def show_result(self, title: str, prompt: str, ed=None, suggest_name: str = "", purpose: str = "chat"):
        dlg = ResultDialog(self, title, [ai.Message("user", prompt)], _ask_system, ed=ed,
                           suggest_name=suggest_name, purpose=purpose)
        dlg.show()
        self.windows = [w for w in self.windows if _alive(w)] + [dlg]
        return dlg

    def translate(self, ed, plugin):
        rng, scope = selection_scope(ed, whole_limit=2000)
        code = text_of_range(ed, rng)
        src = editor_language(ed)
        dst = plugin.display_name or plugin.id
        prompt = (f"Translate this {src} code to {dst} (file extension {plugin.code_ext}). Keep the same behaviour, "
                  f"use idiomatic {dst} code and its standard library. Put the complete translated code in one "
                  f"fenced code block, then list briefly anything that could not be translated exactly.\n\n"
                  f"{_fence(src, code)}")
        stem = Path(editor_path(ed) or "code").stem
        self.show_result(f"AI: Translate to {dst}", prompt, ed=ed, suggest_name=f"{stem}{plugin.code_ext}")

    def ask_chat(self, ed=None, prompt: str | None = None, title: str = "") -> bool:
        """Send *prompt* to the AI Chat panel (9.3, radide/features/ai_chat.py) when it is installed
        (and route_to_chat is on).  Returns False when it is not - the caller shows a result window."""
        if getattr(self.win, "ai_chat", None) is None or not self.route_to_chat:
            return False
        try:
            from .ai_chat import ask
            return ask(self.win, prompt or "", send=bool(prompt)) is not None
        except Exception as e:  # noqa: BLE001
            _log(self.win, f"[ai] AI Chat: {e}")
            return False

    def problems_for(self, ed) -> str:
        from ..ai.context import problems
        name = Path(editor_path(ed)).name.lower()
        out = [f"- line {p['line']}: {p['severity']}: {p['message']}" for p in problems(self.win)
               if name and Path(p.get("file", "")).name.lower() == name]
        return "\n".join(out[:50])

    # ------------------------------------------------------------ Error List
    def error_list_menu(self, pos):
        tree = self.win.error_list
        it = tree.itemAt(pos)
        if it is None:
            return
        m = QMenu(tree)
        m.addAction("Fix with AI", lambda: self.fix_problem(it.text(0), it.text(1), it.text(2), it.text(3)))
        m.addAction("Explain with AI", lambda: self.explain_problem(it.text(0), it.text(1), it.text(2), it.text(3)))
        m.addSeparator()
        m.addAction("Copy", lambda: QApplication.clipboard().setText(
            f"{it.text(0)}: {it.text(1)} ({it.text(2)}:{it.text(3)})"))
        m.exec(tree.viewport().mapToGlobal(pos))

    def _open_problem(self, file: str, line: str):
        try:
            n = max(0, int(line) - 1)
        except ValueError:
            n = 0
        ed = self.win._editor_for_file(file) if file and getattr(self.win, "project", None) else None
        if ed is None:
            _status(self.win, f"Cannot open {file}", 4000)
            return None, n
        ed.goto_line(n)
        return ed, n

    def fix_problem(self, severity: str, message: str, file: str, line: str):
        ed, n = self._open_problem(file, line)
        if ed is None:
            return
        lines = editor_lines(ed)
        # a window around the problem (rewriting a whole file invites small models to drop code)
        a, b = max(0, n - 8), min(len(lines) - 1, n + 8)
        for _i in range(15):                         # widen to blank-line boundaries (whole blocks)
            if a > 0 and lines[a - 1].strip():
                a -= 1
            if b < len(lines) - 1 and lines[b + 1].strip():
                b += 1
        rng = full_lines(ed, a, b)
        instruction = f"Fix this {severity.lower() or 'problem'} reported at line {n + 1}: {message}"
        extra = f"The line with the problem:\n{_fence('', lines[n] if n < len(lines) else '')}"

        def later():
            self.inline_edit(ed, instruction, rng=rng, extra=extra, title="AI: Fix problem", auto=True)
        QTimer.singleShot(120, later)              # let the editor scroll to the line first

    def explain_problem(self, severity: str, message: str, file: str, line: str):
        ed, n = self._open_problem(file, line)
        code = ""
        if ed is not None:
            lines = editor_lines(ed)
            a, b = max(0, n - 15), min(len(lines), n + 16)
            code = "\n".join(f"{i + 1:4}: {lines[i]}" for i in range(a, b))
        lang = editor_language(ed) if ed is not None else ""
        prompt = (f"The IDE reports this {severity.lower() or 'problem'} in {file} at line {line}:\n\n"
                  f"    {message}\n\nExplain what it means and how to fix it.\n\n"
                  + (f"The code around it:\n{_fence(lang, code)}" if code else ""))
        if not self.ask_chat(ed, prompt, title="Explain problem"):
            self.show_result("AI: Explain problem", prompt, ed=ed)

    # ------------------------------------------------------------ Git
    def hook_git(self):
        panel = getattr(self.win, "git_panel", None)
        if panel is None or getattr(panel, "_ai_hooked", False):
            return
        panel._ai_hooked = True
        b = QToolButton(text="Generate Message with AI")
        b.setObjectName("radAiCommit")
        b.setToolTip("Write the commit message from the staged changes (or from all changes when nothing is "
                     "staged) with AI - click again to stop")
        b.clicked.connect(lambda: self.generate_commit_message(panel))
        lay = panel.b_commit.parentWidget().layout()
        lay.insertWidget(lay.indexOf(panel.msg), b)
        panel.b_ai_message = b
        self._git_job = None
        orig = panel._update_buttons

        def update_buttons(repo, remote=False):
            orig(repo, remote)
            b.setEnabled(repo)
        panel._update_buttons = update_buttons
        b.setEnabled(panel.b_commit.isEnabled())

    def commit_prompt(self, git) -> tuple[str, str] | None:
        _c, staged = git.run("diff", "--cached", "--no-color", "--stat", "--patch")
        note = ""
        if not staged.strip():
            _c, staged = git.run("diff", "HEAD", "--no-color", "--stat", "--patch")
            if not staged.strip():
                _c, staged = git.run("diff", "--no-color", "--stat", "--patch")
            note = "Nothing is staged; these are all the changes of the working tree.\n"
        _c, status = git.run("status", "--short")
        untracked = [ln[3:] for ln in status.splitlines() if ln.startswith("??")]
        if not staged.strip() and not untracked:
            return None
        diff = staged[:14000] + ("\n... (diff truncated)" if len(staged) > 14000 else "")
        user = note + (f"New untracked files: {', '.join(untracked[:40])}\n" if untracked and note else "")
        user += f"\n{_fence('diff', diff)}\n\nWrite the commit message for these changes."
        system = ("You write git commit messages. Format: one summary line in the imperative mood, at most 72 "
                  "characters (for example 'Add login form validation'), then if useful a blank line and a few "
                  "short '- ' bullet points with the important details. Reply with ONLY the commit message - no "
                  "code fences, no quotes, no introduction.")
        return system, user

    def generate_commit_message(self, panel):
        job = getattr(self, "_git_job", None)
        if job is not None:
            self._git_job = None
            job.cancel()
            return
        if panel.git is None or not panel.git.is_repo():
            QMessageBox.information(panel, "Git", "The project is not a git repository.")
            return
        pr = self.commit_prompt(panel.git)
        if pr is None:
            QMessageBox.information(panel, "Git", "There are no changes to describe.")
            return
        p, model = ai.default("commit")
        ok, why = ready(p)
        if not ok:
            QMessageBox.information(panel, "Git", f"{p.name}: {why}\n\nSet up an AI provider in Tools > Options > AI.")
            return
        old = panel.msg.toPlainText()
        panel.msg.setPlainText("")
        panel.msg.setPlaceholderText(f"Writing the message with {p.name}...")
        b = panel.b_ai_message
        b.setText("Stop")
        job = p.chat([ai.Message("user", pr[1])], model=model or None, system=pr[0], temperature=0.3,
                     purpose="commit", cwd=str(panel.git.folder) if hasattr(panel.git, "folder") else None)
        self._git_job = job

        def delta(_s):
            if self._git_job is job:
                panel.msg.setPlainText(clean_commit_message(job.text, partial=True))

        def end(text, ok):
            if self._git_job is job:
                self._git_job = None
            b.setText("Generate Message with AI")
            panel.msg.setPlaceholderText("Commit message (Ctrl+Enter to commit)")
            if ok:
                panel.msg.setPlainText(clean_commit_message(text))
                panel.msg.setFocus()
            else:
                if not panel.msg.toPlainText().strip():
                    panel.msg.setPlainText(old)
                if text != "Cancelled":
                    QMessageBox.warning(panel, "Git", f"AI commit message failed:\n{text}")
        job.delta.connect(delta)
        job.finished.connect(lambda t: end(t, True))
        job.failed.connect(lambda e: end(e, False))
        return job

    # ------------------------------------------------------------ designer
    def hook_designers(self, *_a):
        for name, view in list(getattr(self.win, "designers", {}).items()):
            if getattr(view, "_ai_hooked", False):
                continue
            view._ai_hooked = True
            view.contextActions.connect(lambda m, c, v=view: self.designer_menu(v, m, c))

    def form_name_of(self, view) -> str | None:
        for name, v in getattr(self.win, "designers", {}).items():
            if v is view:
                return name
        return None

    def designer_menu(self, view, m: QMenu, c):
        name = self.form_name_of(view)
        if name is None:
            return
        sub = m.addMenu("AI")
        if c is not None and c.type not in ("MenuStrip", "ToolStrip"):
            sub.addAction(f"Generate Event Handler for {c.name}...", lambda: self.generate_handler(name, c))
        elif c is None:
            sub.addAction(f"Generate Event Handler for {name}...", lambda: self.generate_handler(name, None))
        sub.addAction("Redesign This Form with AI...", lambda: self.generate_form(name))
        sub.addAction("Generate New Form with AI...", lambda: self.generate_form(None))

    def generate_form(self, replace_form: str | None = None):
        win = self.win
        if getattr(win, "project", None) is None or getattr(win.project, "kind", "") == "website":
            QMessageBox.information(win, "AI", "Open a forms project first (File > New Project).")
            return None
        dlg = GenerateFormDialog(self, replace_form)
        dlg.show()
        self.windows = [w for w in self.windows if _alive(w)] + [dlg]
        return dlg

    def generate_handler(self, form_name: str, ctrl):
        dlg = HandlerDialog(self, form_name, ctrl)
        dlg.show()
        self.windows = [w for w in self.windows if _alive(w)] + [dlg]
        return dlg


def _alive(w) -> bool:
    try:
        w.isVisible()
        return True
    except RuntimeError:
        return False


# ============================================================================ install
def _menu(win, title: str):
    for a in win.menuBar().actions():
        if a.menu() is not None and a.text().replace("&", "") == title:
            return a.menu()
    return None


def install(win) -> None:
    _remember_win(win)
    ctl = AIEditor(win)
    win._ai_editor = ctl
    win.ai_editor = ctl
    from .. import editor as editor_mod
    from ..monaco_editor import MonacoEditor

    def hook(ed):
        w = _win_of(ed)
        if w is not None and getattr(w, "_ai_editor", None) is not None:
            w._ai_editor.hook_editor(ed)
    if not any(getattr(h, "_rad_ai", False) for h in editor_mod.EDITOR_HOOKS):
        hook._rad_ai = True
        editor_mod.EDITOR_HOOKS.append(hook)

    def provider(ed, req, line, col, explicit):
        w = _win_of(ed)
        c = getattr(w, "_ai_editor", None) if w is not None else None
        if c is None:
            ed.resolve_inline(req, None)
            return
        c.inline.request(ed, req, line, col, explicit)

    def cancel(ed, req):
        w = _win_of(ed)
        c = getattr(w, "_ai_editor", None) if w is not None else None
        if c is not None:
            c.inline.cancel(ed, req)
    MonacoEditor.inline_provider = provider
    MonacoEditor.inline_cancel = cancel
    if not any(getattr(h, "_rad_ai", False) for h in MonacoEditor.ready_hooks):
        def ready(ed):
            ed.set_inline_enabled(inline_enabled(), inline_delay())
        ready._rad_ai = True
        MonacoEditor.ready_hooks.append(ready)

    # status bar button
    try:
        win.statusBar().addPermanentWidget(ctl.make_button())
        ai.hub().defaults_changed.connect(lambda *_a: ctl.update_button())
    except Exception as e:  # noqa: BLE001
        _log(win, f"[ai_editor] status button: {e}")

    # Edit > AI menu (no shortcuts on the actions: Ctrl+I / Alt+\ belong to the editors)
    edit = _menu(win, "Edit")
    if edit is not None:
        sub = edit.addMenu("AI")
        sub.addAction("Edit with AI...\tCtrl+I", lambda: ctl.inline_edit(None))
        sub.addAction("Suggest Inline Completion\tAlt+\\", ctl.suggest_now)
        sub.addSeparator()
        for aid in ("explain", "fix", "refactor", "comments", "docs", "tests"):
            sub.addAction(ACTIONS[aid][0], lambda a=aid: (lambda e: e is not None and ctl.run_action(e, a))(
                ctl.current_editor()))
        sub.addSeparator()
        a = sub.addAction("Inline Completions")
        a.setCheckable(True)
        a.setChecked(inline_enabled())
        a.toggled.connect(ctl.set_inline)
        sub.aboutToShow.connect(lambda a=a: (a.blockSignals(True), a.setChecked(inline_enabled()),
                                             a.blockSignals(False)))
        win.menu_ai_edit = sub
    proj = _menu(win, "Project")
    act = QAction("Generate Form with AI...", win)
    act.triggered.connect(lambda: ctl.generate_form(None))
    win.a_ai_generate_form = act
    if proj is not None:
        proj.addAction(act)

    # Error List, Git panel and designers exist / are created later
    def later():
        el = getattr(win, "error_list", None)
        if el is not None and el.contextMenuPolicy() != Qt.ContextMenuPolicy.CustomContextMenu:
            el.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            el.customContextMenuRequested.connect(ctl.error_list_menu)
        ctl.hook_git()
        ctl.hook_designers()
    QTimer.singleShot(0, later)
    win.tabs.currentChanged.connect(ctl.hook_designers)


__all__ = ["AIEditor", "InlineEditBox", "ResultDialog", "GenerateFormDialog", "HandlerDialog", "sanitize_form",
           "form_prompt", "apply_generated_form", "clean_commit_message", "edit_prompt", "fit_replacement",
           "strip_fences", "inline_enabled", "install"]

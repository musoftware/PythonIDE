"""Inline completion, inline edit box and result window (ai_editor.py)."""
from __future__ import annotations

import difflib
import time
from collections import OrderedDict
from pathlib import Path
from PyQt6.QtWidgets import (QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTextBrowser, QToolButton,
    QVBoxLayout)
from PyQt6.QtGui import QColor, QFont, QKeySequence, QShortcut, QSyntaxHighlighter, QTextCharFormat
from PyQt6.QtCore import QObject, QPoint, QTimer, Qt

from .. import ai, theme
from ._ai_editor_text import ANSWER_LANGS, ANSWER_LANG_KEY, LANG_NOTE, _settings, _status, answer_language, edit_prompt, editor_language, editor_lines, editor_path, fit_replacement, get_cursor, indent_of, inline_enabled, offset_of, partial_code, ready, replace_range, strip_fences, text_of_range
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ai_editor import AIEditor


# ============================================================================ inline completions
class InlineCompleter(QObject):
    """Answers the Monaco inline completion requests (MonacoEditor.inline_provider)."""

    def __init__(self, ctl: "AIEditor"):
        super().__init__(ctl)
        self.ctl = ctl
        self.jobs: dict = {}                 # (id(editor), req) -> ChatJob
        self.cache: OrderedDict = OrderedDict()
        self.backoff_until = 0.0
        self.last_error = ""
        self.requests = 0                    # statistics (tests / tooltip)
        self.answers = 0

    def provider(self, explicit: bool):
        p, model = ai.default("complete")
        ok, why = ready(p)
        if not ok:
            return None, model, why or f"{p.name} is not available"
        if not explicit and p.kind in ("cli", "web"):
            return None, model, f"{p.name} is asked only with Alt+\\ (it is slow and uses your quota)"
        return p, model, ""

    def request(self, ed, req: int, line: int, col: int, explicit: bool):
        if not explicit and (not inline_enabled() or time.time() < self.backoff_until):
            ed.resolve_inline(req, None)
            return
        p, model, why = self.provider(explicit)
        if p is None:
            if explicit:
                _status(self.ctl.win, f"AI completion: {why}", 8000)
            ed.resolve_inline(req, None)
            return
        text = ed.toPlainText()
        off = offset_of(text, line, col)
        prefix, suffix = text[:off], text[off:]
        key = (p.id, model, prefix[-2000:], suffix[:400])
        if key in self.cache:
            self.cache.move_to_end(key)
            ed.resolve_inline(req, self.cache[key] or None)
            return
        for k in [k for k in self.jobs if k[0] == id(ed)]:          # only the newest request matters
            self._cancel_key(k)
        self.requests += 1
        try:
            job = p.complete(prefix, suffix, editor_language(ed), model=model or None)
        except Exception as e:  # noqa: BLE001
            ed.resolve_inline(req, None)
            self._failed(str(e), explicit)
            return
        k = (id(ed), req)
        self.jobs[k] = job
        self.ctl.set_busy(True)
        limit = QTimer(self)
        limit.setSingleShot(True)
        limit.timeout.connect(lambda: self._cancel_key(k))
        limit.start(60000 if explicit else 20000)

        def done(t, ok=True):
            limit.stop()
            if self.jobs.pop(k, None) is None:
                return
            self.ctl.set_busy(bool(self.jobs))
            if not ok:
                ed.resolve_inline(req, None)
                if t != "Cancelled":
                    self._failed(t, explicit)
                return
            t = t or ""
            core = prefix.rsplit("\n", 1)[-1].lstrip()
            if core and t.startswith(core) and len(t) > len(core):
                t = t[len(core):]                 # the model repeated what is already typed on the line
            if not t.strip():
                t = ""
            self.cache[key] = t
            while len(self.cache) > 200:
                self.cache.popitem(last=False)
            self.answers += 1 if t else 0
            self.last_error = ""
            ed.resolve_inline(req, t or None)
            if explicit and not t:
                _status(self.ctl.win, "AI completion: no suggestion here", 4000)
        job.finished.connect(lambda t: done(t, True))
        job.failed.connect(lambda e: done(e, False))

    def _cancel_key(self, k):
        job = self.jobs.get(k)
        if job is not None:
            job.cancel()            # failed("Cancelled") -> done() resolves the request

    def cancel(self, ed, req: int):
        self._cancel_key((id(ed), req))

    def _failed(self, msg: str, explicit: bool):
        self.last_error = msg
        self.backoff_until = time.time() + (5 if explicit else 60)
        first = msg.strip().splitlines()[0] if msg.strip() else "failed"
        _status(self.ctl.win, f"AI completion failed: {first[:200]}", 10000)
        self.ctl.update_button()


# ============================================================================ inline edit (Ctrl+I)
class DiffHighlighter(QSyntaxHighlighter):
    def highlightBlock(self, text: str):
        try:
            from ..ai.diffview import colors
            c = colors()
            add, rem = c["add"], c["del"]
        except Exception:  # noqa: BLE001
            add, rem = QColor("#d7f5dc"), QColor("#f9d6d5")
        fmt = QTextCharFormat()
        if text.startswith("+"):
            fmt.setBackground(add)
        elif text.startswith("-"):
            fmt.setBackground(rem)
        else:
            return
        self.setFormat(0, max(1, len(text)), fmt)


def diff_lines(old: str, new: str, partial: bool = False) -> str:
    a, b = old.split("\n"), new.split("\n")
    if partial:                       # still streaming: compare with the same number of old lines
        a = a[:max(len(b), 1)] if len(b) < len(a) else a
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            out += ["  " + x for x in a[i1:i2]]
        else:
            out += ["- " + x for x in a[i1:i2]]
            out += ["+ " + x for x in b[j1:j2]]
    return "\n".join(out)


class InlineEditBox(QFrame):
    """The Ctrl+I box: instruction -> streamed diff -> Accept / Reject."""

    def __init__(self, ctl: "AIEditor", ed, rng, instruction: str = "", extra: str = "", title: str = "",
                 anchor: QPoint | None = None, line_h: int = 18):
        super().__init__(ed)
        self.ctl, self.ed, self.rng, self.extra = ctl, ed, rng, extra
        self.original = text_of_range(ed, rng)
        self.insert = rng[:2] == rng[2:]
        lines = editor_lines(ed)
        self.cur_indent = indent_of(lines[rng[0]])[:rng[1]] if rng[0] < len(lines) else ""
        self.job = None
        self.result = None
        self._last_render = 0.0
        self.setObjectName("radAiInlineEdit")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setAutoFillBackground(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 6)
        lay.setSpacing(4)
        top = QHBoxLayout()
        self.caption = QLabel(title or ("AI: insert code" if self.insert else "AI: edit selection"))
        f = self.caption.font()
        f.setBold(True)
        self.caption.setFont(f)
        top.addWidget(self.caption)
        self.provider = QLabel()
        theme.role(self.provider, "muted")
        top.addWidget(self.provider, 1)
        close = QToolButton(text="x")
        close.setAutoRaise(True)
        close.setToolTip("Close (Esc)")
        close.clicked.connect(self.reject)
        top.addWidget(close)
        lay.addLayout(top)
        row = QHBoxLayout()
        self.prompt = QLineEdit(instruction)
        self.prompt.setPlaceholderText("Describe the change - e.g. 'add error handling'  (Enter = generate)")
        self.prompt.setClearButtonEnabled(True)
        self.prompt.returnPressed.connect(self.generate)
        row.addWidget(self.prompt, 1)
        self.b_go = QPushButton("Generate")
        self.b_go.clicked.connect(self.generate)
        row.addWidget(self.b_go)
        lay.addLayout(row)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(QFont("Consolas", 9))
        self._hl = DiffHighlighter(self.view.document())
        self.view.hide()
        lay.addWidget(self.view, 1)
        self.state = QLabel()
        theme.role(self.state, "muted")
        self.state.hide()
        lay.addWidget(self.state)
        btns = QHBoxLayout()
        self.b_accept = QPushButton("Accept")
        self.b_accept.setToolTip("Replace the code (Ctrl+Enter)")
        self.b_accept.clicked.connect(self.accept)
        self.b_reject = QPushButton("Reject")
        self.b_reject.setToolTip("Keep the original code (Esc)")
        self.b_reject.clicked.connect(self.reject)
        self.b_review = QPushButton("Review Diff...")
        self.b_review.setToolTip("Open the side-by-side diff view (accept single changes, edit the result)")
        self.b_review.clicked.connect(self.review)
        self.b_stop = QPushButton("Stop")
        self.b_stop.clicked.connect(self.stop)
        for b in (self.b_accept, self.b_reject, self.b_review, self.b_stop):
            btns.addWidget(b)
            b.hide()
        btns.addStretch(1)
        lay.addLayout(btns)
        QShortcut(QKeySequence("Esc"), self, self.reject, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(seq), self, self._ctrl_enter, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._restyle()
        theme.changed.connect(self._restyle)
        p, model = ai.default("edit")
        self.provider.setText(f"{p.name}" + (f" - {model}" if model else ""))
        self.anchor, self.line_h = anchor or QPoint(40, 40), line_h
        self._place(compact=True)
        self.show()
        self.raise_()
        self.prompt.setFocus()

    def _restyle(self, *_a):
        try:
            self.setStyleSheet(f"#radAiInlineEdit {{ background: {theme.color('base')}; "
                               f"border: 1px solid {theme.color('accent')}; border-radius: 4px; }}")
        except Exception:  # noqa: BLE001
            pass

    def _place(self, compact: bool):
        ed = self.ed
        w = max(320, min(ed.width() - 24, 760))
        h = 74 if compact else max(150, min(int(ed.height() * 0.55), 160 + 16 * self.view.blockCount()))
        x = max(8, min(self.anchor.x() - 30, ed.width() - w - 16))
        below = self.anchor.y() + self.line_h + 2
        y = below if below + h <= ed.height() - 4 or self.anchor.y() < h + 8 else self.anchor.y() - h - 4
        y = max(2, min(y, max(2, ed.height() - h - 4)))
        self.setGeometry(x, y, w, h)

    # ------------------------------------------------------------ flow
    def generate(self):
        instr = self.prompt.text().strip()
        if not instr:
            self.prompt.setFocus()
            return
        self.stop(silent=True)
        self.ctl.remember_prompt(instr)
        system, user = edit_prompt(self.ed, self.rng, instr, self.extra)
        p, model = ai.default("edit")
        ok, why = ready(p)
        if not ok:
            self._show_state(f"{p.name}: {why}  (Tools > Options > AI)", error=True)
            return
        self.result = None
        self.view.clear()
        self.view.show()
        self._show_state(f"Generating with {p.name}...")
        for b in (self.b_accept, self.b_review):
            b.hide()
        self.b_stop.show()
        self.b_reject.show()
        self.b_go.setText("Regenerate")
        self._place(compact=False)
        win = self.ctl.win
        self.job = p.chat([ai.Message("user", user)], model=model or None, system=system, temperature=0.2,
                          purpose="edit", cwd=str(Path(editor_path(self.ed)).parent) if editor_path(self.ed) else None)
        self.job.delta.connect(self._delta)
        self.job.finished.connect(self._finished)
        self.job.failed.connect(self._failed)
        _status(win, f"AI edit: asking {p.name}...", 3000)

    def _delta(self, _s):
        now = time.time()
        if now - self._last_render < 0.12:
            return
        self._last_render = now
        code = partial_code(self.job.text if self.job is not None else "")
        if code:
            self._render(code, partial=True)

    def _render(self, new: str, partial: bool):
        sb = self.view.verticalScrollBar()
        at_end = sb.value() >= sb.maximum() - 4
        self.view.setPlainText(diff_lines(self.original.rstrip("\n"), new.rstrip("\n"), partial) if not self.insert
                               else "\n".join("+ " + x for x in new.rstrip("\n").split("\n")))
        if at_end and partial:
            sb.setValue(sb.maximum())
        self._place(compact=False)

    def _finished(self, text: str):
        self.job = None
        self.b_stop.hide()
        new = fit_replacement(self.original, strip_fences(text), self.insert, self.cur_indent)
        if not new.strip() and not self.original.strip():
            self._show_state("The AI returned no code. Try another instruction.", error=True)
            return
        self.result = new
        self._render(new, partial=False)
        same = new == self.original
        self._show_state("No changes." if same else
                         "Ctrl+Enter = Accept, Esc = Reject.  Review Diff... picks single changes.")
        self.b_accept.setVisible(not same)
        self.b_review.setVisible(not same)
        self.b_reject.show()
        self.b_accept.setDefault(True)
        self.b_accept.setFocus()

    def _failed(self, msg: str):
        self.job = None
        self.b_stop.hide()
        if msg != "Cancelled":
            self._show_state(msg.strip().splitlines()[0][:300] if msg.strip() else "Failed", error=True)

    def _show_state(self, text: str, error: bool = False):
        theme.role(self.state, "error" if error else "muted")
        self.state.setText(text)
        self.state.setWordWrap(True)
        self.state.show()
        if error:
            self.b_reject.show()

    def _ctrl_enter(self):
        if self.result is not None and self.b_accept.isVisible():
            self.accept()
        else:
            self.generate()

    def stop(self, silent: bool = False):
        if self.job is not None:
            job, self.job = self.job, None
            job.cancel()
            if not silent:
                self._show_state("Stopped.")
        self.b_stop.hide()

    def _apply(self, new: str) -> bool:
        cur = text_of_range(self.ed, self.rng)
        rng = self.rng
        if cur != self.original:                 # the text moved meanwhile: find the original again
            full = self.ed.toPlainText()
            k = full.find(self.original) if self.original else -1
            if k < 0:
                QMessageBox.warning(self, "AI edit", "The code was changed while the AI was working - "
                                    "the result was not applied.")
                return False
            before = full[:k]
            l1 = before.count("\n")
            c1 = len(before) - (before.rfind("\n") + 1)
            end = full[:k + len(self.original)]
            rng = (l1, c1, end.count("\n"), len(end) - (end.rfind("\n") + 1))
        replace_range(self.ed, rng, new)
        self.ctl.last_applied = (editor_path(self.ed), rng, new)
        return True

    def accept(self):
        if self.result is None:
            return
        if self._apply(self.result):
            _status(self.ctl.win, "AI edit applied (Ctrl+Z to undo)", 4000)
            self.close_box()

    def review(self):
        if self.result is None:
            return
        try:
            from ..ai.diffview import DiffReview
        except Exception:  # noqa: BLE001
            return
        text = DiffReview(self.ctl.win, editor_path(self.ed) or "selection", self.original, self.result,
                          title="Review AI edit").exec()
        if text is not None and self._apply(text):
            self.close_box()

    def reject(self):
        self.stop(silent=True)
        self.close_box()

    def close_box(self):
        try:
            theme.changed.disconnect(self._restyle)
        except Exception:  # noqa: BLE001
            pass
        if self.ctl.box is self:
            self.ctl.box = None
        ed = self.ed
        self.hide()
        self.deleteLater()
        try:
            ed.setFocus()
        except Exception:  # noqa: BLE001
            pass


# ============================================================================ result window
class ResultDialog(QDialog):
    """Streams a Markdown answer (Explain, Generate tests, Translate ...) with code actions."""

    def __init__(self, ctl: "AIEditor", title: str, messages, system: str, ed=None, suggest_name: str = "",
                 purpose: str = "chat", rerun_on_language: bool = True):
        super().__init__(ctl.win)
        self.ctl, self.ed, self.suggest_name = ctl, ed, suggest_name
        self.messages, self.system_fn, self.purpose = messages, system, purpose
        self.setWindowTitle(title)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(820, 620)
        self.setSizeGripEnabled(True)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.info = QLabel()
        theme.role(self.info, "muted")
        top.addWidget(self.info, 1)
        if rerun_on_language:
            top.addWidget(QLabel("Answer in:"))
            self.lang = QComboBox()
            for key, label in ANSWER_LANGS:
                self.lang.addItem(label, key)
            self.lang.setCurrentIndex(max(0, self.lang.findData(answer_language())))
            self.lang.currentIndexChanged.connect(self._lang_changed)
            top.addWidget(self.lang)
        lay.addLayout(top)
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        self.b_stop = QPushButton("Stop")
        self.b_stop.clicked.connect(self.stop)
        self.b_again = QPushButton("Regenerate")
        self.b_again.clicked.connect(self.run)
        self.b_copy = QPushButton("Copy Code")
        self.b_copy.clicked.connect(self.copy_code)
        self.b_insert = QPushButton("Insert at Cursor")
        self.b_insert.clicked.connect(self.insert_code)
        self.b_save = QPushButton("Save as New File...")
        self.b_save.clicked.connect(self.save_code)
        self.b_close = QPushButton("Close")
        self.b_close.clicked.connect(self.close)
        for b in (self.b_stop, self.b_again, self.b_copy, self.b_insert, self.b_save):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.b_close)
        lay.addLayout(row)
        self.job = None
        self.text = ""
        self._t = QTimer(self, interval=150, singleShot=True)
        self._t.timeout.connect(self._render)
        self.run()

    def _system(self) -> str:
        return self.system_fn() if callable(self.system_fn) else self.system_fn

    def _lang_changed(self):
        _settings().setValue(ANSWER_LANG_KEY, self.lang.currentData())
        self.run()

    def run(self):
        self.stop()
        p, model = ai.default(self.purpose)
        ok, why = ready(p)
        self.text = ""
        if not ok:
            self.info.setText(f"{p.name}: {why}")
            theme.role(self.info, "error")
            self.view.setPlainText("No AI provider is ready.  Open Tools > Options > AI to set one up "
                                   "(Ollama, a CLI agent signed in with your account, or an API key).")
            self._buttons()
            return
        theme.role(self.info, "muted")
        self.info.setText(f"{p.name}" + (f" - {model}" if model else "") + "   (streaming...)")
        self.view.setPlainText("...")
        msgs = list(self.messages)
        note = LANG_NOTE.get(answer_language(), "")
        if note and msgs:                  # small models follow the last line better than the system prompt
            last = ai.Message.of(msgs[-1])
            msgs[-1] = ai.Message(last.role, f"{last.content}\n\n{note}")
        self.job = p.chat(msgs, model=model or None, system=self._system(), purpose=self.purpose)
        self.job.delta.connect(lambda _s: self._t.isActive() or self._t.start())
        self.job.finished.connect(self._done)
        self.job.failed.connect(self._fail)
        self._buttons()

    def _render(self):
        if self.job is not None:
            self.text = self.job.text
        sb = self.view.verticalScrollBar()
        at_end = sb.value() >= sb.maximum() - 4
        self.view.setMarkdown(self.text or "...")
        if at_end:
            sb.setValue(sb.maximum())

    def _done(self, text):
        self.job = None
        self.text = text
        self._render()
        p, model = ai.default(self.purpose)
        self.info.setText(f"{p.name}" + (f" - {model}" if model else ""))
        self._buttons()

    def _fail(self, msg):
        self.job = None
        if msg != "Cancelled":
            theme.role(self.info, "error")
            self.info.setText(msg.strip().splitlines()[0][:300] if msg.strip() else "Failed")
            if not self.text:
                self.view.setPlainText(msg)
        self._buttons()

    def _buttons(self):
        busy = self.job is not None
        code = bool(ai.extract_code_blocks(self.text))
        self.b_stop.setEnabled(busy)
        self.b_again.setEnabled(not busy)
        for b in (self.b_copy, self.b_save):
            b.setEnabled(code and not busy)
        self.b_insert.setEnabled(code and not busy and self.ed is not None)

    def stop(self):
        if self.job is not None:
            job, self.job = self.job, None
            job.cancel()
        self._buttons()

    def code(self) -> str:
        blocks = ai.extract_code_blocks(self.text)
        return max(blocks, key=lambda b: len(b[1]))[1] if blocks else ""

    def copy_code(self):
        QApplication.clipboard().setText(self.code())
        _status(self.ctl.win, "Code copied", 2000)

    def insert_code(self):
        if self.ed is None:
            return
        line, col = get_cursor(self.ed)
        replace_range(self.ed, (line, col, line, col), self.code())

    def save_code(self):
        base = Path(editor_path(self.ed)).parent if self.ed is not None and editor_path(self.ed) else \
            (self.ctl.win.project.folder if getattr(self.ctl.win, "project", None) else Path.home())
        f, _ = QFileDialog.getSaveFileName(self, "Save code as", str(Path(base) / (self.suggest_name or "untitled.txt")))
        if not f:
            return
        Path(f).write_text(self.code() + "\n", encoding="utf-8")
        _status(self.ctl.win, f"Saved {f}", 4000)
        self.ctl.offer_add_to_project(Path(f))

    def closeEvent(self, e):
        self.stop()
        super().closeEvent(e)

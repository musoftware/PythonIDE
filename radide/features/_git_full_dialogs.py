"""Merge resolver, blame, compare and .gitignore windows of the Git client (git_full.py)."""
from __future__ import annotations

from pathlib import Path
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
    QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QTextCursor, QTextFormat
from PyQt6.QtCore import QPointF, QRectF, QSize, QTimer, Qt

from .. import git_ops as go, theme
from ._git_full_common import _ask_yes, _btn
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .git_full import GitFull


# ===================================================================== 3-way merge resolver
class MergeResolver(QDialog):
    """Incoming (theirs) | Base | Current (ours) on top, the editable Result below."""

    def __init__(self, parent, git: go.GitX, path: str):
        super().__init__(parent)
        self.git, self.path = git, path
        self.setWindowTitle(f"Merge - {path}")
        self.segs, self.eol = go.merge_segments(git, path)
        self.conflicts = [s for s in self.segs if isinstance(s, go.Conflict)]
        self.cur = 0
        self.panes = {}
        self.ranges = {}
        top = QSplitter()
        for side, title in (("theirs", "Incoming (theirs)"), ("base", "Base (common ancestor)"),
                            ("ours", "Current (ours)")):
            w = QWidget()
            l = QVBoxLayout(w)
            l.setContentsMargins(0, 0, 0, 0)
            lab = QLabel(title)
            lab.setStyleSheet("font-weight:bold;")
            ed = QPlainTextEdit()
            ed.setReadOnly(True)
            ed.setFont(QFont("Consolas", 10))
            ed.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            lines, ranges = go.side_text(self.segs, side)
            ed.setPlainText("\n".join(lines))
            self.panes[side], self.ranges[side] = ed, ranges
            l.addWidget(lab)
            l.addWidget(ed, 1)
            top.addWidget(w)
            if side == "base":
                self.base_box = w
        self.base_box.setVisible(False)
        self.result = QPlainTextEdit()
        self.result.setFont(QFont("Consolas", 10))
        self.result.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.result.setPlainText("\n".join(go.initial_result(self.segs)))
        self.result.textChanged.connect(self._update)
        bar = QHBoxLayout()
        self.pos = QLabel()
        bar.addWidget(_btn("▲ Prev", "Previous conflict", lambda: self.go_to(self.cur - 1)))
        bar.addWidget(_btn("▼ Next", "Next conflict", lambda: self.go_to(self.cur + 1)))
        bar.addWidget(self.pos)
        bar.addSpacing(12)
        self.b_left = _btn("Take Incoming ◀", "Use the incoming (left) version of this conflict",
                           lambda: self.take("theirs"))
        self.b_right = _btn("▶ Take Current", "Use the current (right) version of this conflict",
                            lambda: self.take("ours"))
        self.b_both = _btn("Take Both", "Current first, then incoming", lambda: self.take("both"))
        self.b_both2 = _btn("Both (incoming first)", "Incoming first, then current", lambda: self.take("both2"))
        self.b_base = _btn("Take Base", "Use the common ancestor", lambda: self.take("base"))
        for b in (self.b_left, self.b_right, self.b_both, self.b_both2, self.b_base):
            bar.addWidget(b)
        self.show_base = QCheckBox("Show base")
        self.show_base.toggled.connect(self.base_box.setVisible)
        bar.addWidget(self.show_base)
        bar.addStretch(1)
        bar.addWidget(_btn("All Incoming", "Take the incoming side for every remaining conflict",
                           lambda: self.take_all("theirs")))
        bar.addWidget(_btn("All Current", "Take the current side for every remaining conflict",
                           lambda: self.take_all("ours")))
        bar.addWidget(_btn("Reset", "Start again from the conflicts", self.reset))
        self.status = QLabel()
        theme.role(self.status, "note")
        res_lab = QLabel("Result (editable)")
        res_lab.setStyleSheet("font-weight:bold;")
        res_box = QWidget()
        rl = QVBoxLayout(res_box)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(res_lab)
        rl.addWidget(self.result, 1)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(top)
        split.addWidget(res_box)
        split.setSizes([360, 320])
        bb = QDialogButtonBox()
        self.b_accept = bb.addButton("Accept Merge", QDialogButtonBox.ButtonRole.AcceptRole)
        self.b_accept.setToolTip("Write the result to the file and mark it resolved (git add)")
        bb.addButton(QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept_merge)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(bar)
        lay.addWidget(split, 1)
        lay.addWidget(self.status)
        lay.addWidget(bb)
        self.resize(1200, 780)
        for ed in self.panes.values():
            ed.verticalScrollBar().valueChanged.connect(self._sync_scroll)
        self._syncing = False
        self._update()
        QTimer.singleShot(0, lambda: self.go_to(0))

    # ---------------------------------------------------------------- navigation / highlight
    def _sync_scroll(self, v):
        if self._syncing:
            return
        self._syncing = True
        for ed in self.panes.values():
            if ed.verticalScrollBar().value() != v:
                ed.verticalScrollBar().setValue(v)
        self._syncing = False

    def go_to(self, k: int):
        if not self.conflicts:
            return
        self.cur = max(0, min(len(self.conflicts) - 1, k))
        self._highlight()
        for side, ed in self.panes.items():
            a, _b = self.ranges[side][self.cur]
            self._reveal(ed, a)
        blk = go.find_block(self.result.toPlainText().split("\n"), self.cur + 1)
        if blk:
            self._reveal(self.result, blk[0])
        self._update()

    @staticmethod
    def _reveal(ed: QPlainTextEdit, line: int):
        b = ed.document().findBlockByNumber(max(0, line))
        c = QTextCursor(b)
        ed.setTextCursor(c)
        ed.centerCursor()

    def _sel(self, ed, a, b, colour: QColor):
        out = []
        doc = ed.document()
        for ln in range(a, max(b, a + 1) if b > a else a + 1):
            blk = doc.findBlockByNumber(ln)
            if not blk.isValid():
                break
            s = QTextEdit.ExtraSelection()
            s.format.setBackground(colour)
            s.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            s.cursor = QTextCursor(blk)
            out.append(s)
        return out

    def _highlight(self):
        hues = {"theirs": QColor(47, 114, 214), "base": QColor(128, 128, 128), "ours": QColor(46, 158, 79)}
        for side, ed in self.panes.items():
            sels = []
            for k, (a, b) in enumerate(self.ranges[side]):
                c = QColor(hues[side])
                c.setAlpha(110 if k == self.cur else 45)
                sels += self._sel(ed, a, b, c)
            ed.setExtraSelections(sels)
        lines = self.result.toPlainText().split("\n")
        sels = []
        for k in range(len(self.conflicts)):
            blk = go.find_block(lines, k + 1)
            if blk:
                c = QColor(211, 84, 0)
                c.setAlpha(110 if k == self.cur else 50)
                sels += self._sel(self.result, blk[0], blk[1], c)
        self.result.setExtraSelections(sels)

    def _update(self):
        text = self.result.toPlainText()
        left = go.remaining_conflicts(text)
        n = len(self.conflicts)
        self.pos.setText(f"Conflict {self.cur + 1 if n else 0} of {n}")
        open_cur = n and go.find_block(text.split("\n"), self.cur + 1) is not None
        for b in (self.b_left, self.b_right, self.b_both, self.b_both2, self.b_base):
            b.setEnabled(bool(open_cur))
        self.status.setText(f"{left} unresolved conflict(s) left in the result." if left else
                            "All conflicts are resolved - review the result and click Accept Merge.")
        if hasattr(self, "_hl_timer"):
            self._hl_timer.start()
        else:
            self._hl_timer = QTimer(self, singleShot=True, interval=150)
            self._hl_timer.timeout.connect(self._highlight)

    # ---------------------------------------------------------------- taking sides
    def _choice(self, c: go.Conflict, how: str) -> list[str]:
        return {"theirs": c.theirs, "ours": c.ours, "base": c.base, "both": c.ours + c.theirs,
                "both2": c.theirs + c.ours}[how]

    def take(self, how: str, k: int | None = None) -> bool:
        k = self.cur if k is None else k
        lines = self.result.toPlainText().split("\n")
        blk = go.find_block(lines, k + 1)
        if blk is None:
            return False
        lines[blk[0]:blk[1]] = self._choice(self.conflicts[k], how)
        self._set_result(lines)
        nxt = next((j for j in range(len(self.conflicts))
                    if go.find_block(self.result.toPlainText().split("\n"), j + 1)), None)
        if k == self.cur and nxt is not None:
            self.go_to(nxt)
        else:
            self._highlight()
        return True

    def take_all(self, how: str):
        for k in range(len(self.conflicts)):
            self.take(how, k)
        self._highlight()

    def reset(self):
        if _ask_yes(self, "Reset", "Discard your choices and edits in the result?"):
            self._set_result(go.initial_result(self.segs))
            self.go_to(0)

    def _set_result(self, lines: list[str]):
        sb = self.result.verticalScrollBar().value()
        self.result.setPlainText("\n".join(lines))
        self.result.verticalScrollBar().setValue(sb)

    # ---------------------------------------------------------------- accept
    def accept_merge(self):
        text = self.result.toPlainText()
        if go.remaining_conflicts(text) and not _ask_yes(
                self, "Accept Merge", "The result still contains conflict markers.\nSave it anyway?"):
            return
        top = self.git.toplevel() or self.git.folder
        data = text if text.endswith("\n") or not text else text + "\n"
        if self.eol == "\r\n":
            data = data.replace("\n", "\r\n")
        try:
            (top / self.path).write_bytes(data.encode("utf-8"))
        except OSError as e:
            QMessageBox.warning(self, "Merge", str(e))
            return
        code, out = self.git.stage([self.path])
        if code != 0:
            QMessageBox.warning(self, "Merge", f"Could not mark the file resolved:\n{out}")
            return
        self.accept()


def resolve_file(parent, git: go.GitX, path: str) -> bool:
    """Open the right resolver for one conflicted file; True when it was resolved."""
    top = git.toplevel() or git.folder
    have = {k: git.raw("cat-file", "-e", f":{k}:{path}")[0] == 0 for k in (1, 2, 3)}
    binary = False
    for k in (2, 3):
        if have[k]:
            binary = binary or b"\0" in git.raw("show", f":{k}:{path}")[1][:8000]
    if not (have[2] and have[3]) or binary:            # deleted on one side, or a binary file
        msg = (f"'{path}' is a binary file." if binary else
               f"'{path}' was {'deleted in the incoming branch' if have[2] else 'deleted in the current branch'}"
               " and changed in the other one.")
        box = QMessageBox(parent)
        box.setWindowTitle("Resolve conflict")
        box.setText(msg + "\nWhich version do you want to keep?")
        b_cur = box.addButton("Keep Current" if have[2] else "Delete (current)",
                              QMessageBox.ButtonRole.AcceptRole)
        b_inc = box.addButton("Keep Incoming" if have[3] else "Delete (incoming)",
                              QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        side = {b_cur: 2, b_inc: 3}.get(box.clickedButton())
        if side is None:
            return False
        if have[side]:
            git.run("checkout", "--ours" if side == 2 else "--theirs", "--", str(top / path))
            return git.stage([path])[0] == 0
        return git.run("rm", "-q", "--", str(top / path))[0] == 0
    dlg = MergeResolver(parent, git, path)
    return dlg.exec() == QDialog.DialogCode.Accepted


# ===================================================================== blame
class _BlameMargin(QWidget):
    def __init__(self, view: "BlameEdit"):
        super().__init__(view)
        self.view = view

    def sizeHint(self):
        return QSize(self.view.margin_width(), 0)

    def paintEvent(self, e):
        self.view.paint_margin(e)


class BlameEdit(QPlainTextEdit):
    """Read-only text with author / date / commit painted beside every line (new chunk = new label)."""

    def __init__(self, lines: list[go.BlameLine]):
        super().__init__()
        self.lines = lines
        self.setReadOnly(True)
        self.setFont(QFont("Consolas", 10))
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setPlainText("\n".join(l.text for l in lines))
        self.margin = _BlameMargin(self)
        self.blockCountChanged.connect(lambda _n: self.setViewportMargins(self.margin_width(), 0, 0, 0))
        self.updateRequest.connect(self._on_update)
        self.setViewportMargins(self.margin_width(), 0, 0, 0)
        shas = list(dict.fromkeys(l.sha for l in lines))
        self.shade = {s: i % 2 for i, s in enumerate(shas)}

    def margin_width(self) -> int:
        return self.fontMetrics().horizontalAdvance("0" * 46)

    def label(self, i: int) -> str:
        l = self.lines[i]
        if l.uncommitted:
            return "Not committed yet"
        return f"{l.sha[:7]} {l.date} {l.author[:18]}"

    def _on_update(self, rect, dy):
        if dy:
            self.margin.scroll(0, dy)
        else:
            self.margin.update(0, rect.y(), self.margin.width(), rect.height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        cr = self.contentsRect()
        self.margin.setGeometry(QRectF(cr.left(), cr.top(), self.margin_width(), cr.height()).toRect())

    def paint_margin(self, e):
        p = QPainter(self.margin)
        base = QColor(theme.color("alt_base"))
        alt = QColor(theme.color("window"))
        p.fillRect(e.rect(), base)
        muted = QColor(theme.color("muted"))
        text = QColor(theme.color("text"))
        block = self.firstVisibleBlock()
        n = block.blockNumber()
        geo = self.blockBoundingGeometry(block).translated(self.contentOffset())
        top, h = geo.top(), geo.height()
        while block.isValid() and top <= e.rect().bottom():
            if n < len(self.lines):
                ln = self.lines[n]
                r = QRectF(0, top, self.margin.width(), h)
                if self.shade.get(ln.sha):
                    p.fillRect(r, alt)
                first = n == 0 or self.lines[n - 1].sha != ln.sha
                if first:
                    p.setPen(text if not ln.uncommitted else muted)
                    p.drawText(r.adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter, self.label(n))
                    p.setPen(QPen(muted, 0.5))
                    p.drawLine(QPointF(0, top), QPointF(self.margin.width(), top))
            block = block.next()
            n += 1
            top += h
        p.setPen(QPen(muted, 1))
        p.drawLine(self.margin.width() - 1, e.rect().top(), self.margin.width() - 1, e.rect().bottom())


class BlameDialog(QDialog):
    def __init__(self, ctl: "GitFull", git: go.GitX, path: Path, lines: list[go.BlameLine], line: int = 0):
        super().__init__(ctl.win)
        self.ctl, self.git = ctl, git
        self.setWindowTitle(f"Blame - {path.name}")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.view = BlameEdit(lines)
        self.view.cursorPositionChanged.connect(self._info)
        self.info = QLabel()
        theme.role(self.info, "info")
        self.info.setWordWrap(True)
        bar = QHBoxLayout()
        bar.addWidget(_btn("Show commit", "Show the commit of the current line", self._show_commit))
        bar.addWidget(_btn("Blame before this commit", "Blame the parent of this line's commit",
                           self._older))
        bar.addStretch(1)
        lay = QVBoxLayout(self)
        lay.addLayout(bar)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.info)
        self.path = path
        self.resize(1100, 700)
        QTimer.singleShot(0, lambda: MergeResolver._reveal(self.view, line))

    def _cur(self) -> go.BlameLine | None:
        n = self.view.textCursor().blockNumber()
        return self.view.lines[n] if 0 <= n < len(self.view.lines) else None

    def _info(self):
        l = self._cur()
        if l:
            self.info.setText("Not committed yet (changed in the editor / working copy)" if l.uncommitted else
                              f"{l.sha[:10]}  {l.author}  {l.date}\n{l.summary}")

    def _show_commit(self):
        l = self._cur()
        if l and not l.uncommitted:
            self.ctl.show_commit(l.sha)

    def _older(self):
        l = self._cur()
        if not l or l.uncommitted:
            return
        top = self.git.toplevel() or self.git.folder
        rel = self.path.resolve().relative_to(top.resolve()).as_posix()
        code, text = self.git.run("blame", "--porcelain", f"{l.sha}^", "--", rel)
        if code != 0:
            QMessageBox.information(self, "Blame", "There is no older version of this line.")
            return
        self.view.lines = go.parse_blame(text)
        self.view.setPlainText("\n".join(x.text for x in self.view.lines))
        self.setWindowTitle(f"Blame - {self.path.name} @ {l.sha[:7]}^")


# ===================================================================== compare with commit
class CompareDialog(QDialog):
    def __init__(self, ctl: "GitFull", git: go.GitX, rel: str):
        super().__init__(ctl.win)
        self.git, self.rel = git, rel
        self.setWindowTitle(f"Compare - {rel}")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.ref = QComboBox()
        self.ref.setEditable(True)
        self.ref.addItems(git.refs_for_compare())
        self.ref.lineEdit().setPlaceholderText("any commit, branch or tag")
        self.mode = QComboBox()
        self.mode.addItems(["Commit → working copy", "Changes made in that commit"])
        self.hist = QTreeWidget()
        self.hist.setHeaderLabels(["Commit", "Date", "Author", "Message"])
        self.hist.setRootIsDecorated(False)
        for h in git.file_log(rel):
            QTreeWidgetItem(self.hist, list(h))
        self.hist.currentItemChanged.connect(lambda it, _p: it and self.ref.setCurrentText(it.text(0)))
        self.diff = QPlainTextEdit()
        self.diff.setReadOnly(True)
        self.diff.setFont(QFont("Consolas", 9))
        self.diff.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        from .git_panel import DiffHighlighter
        self._hl = DiffHighlighter(self.diff.document())
        self.ref.currentTextChanged.connect(lambda _t: self.update_diff())
        self.mode.currentIndexChanged.connect(lambda _i: self.update_diff())
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Compare with:"))
        bar.addWidget(self.ref, 1)
        bar.addWidget(self.mode)
        split = QSplitter()
        split.addWidget(self.hist)
        split.addWidget(self.diff)
        split.setSizes([360, 700])
        lay = QVBoxLayout(self)
        lay.addLayout(bar)
        lay.addWidget(split, 1)
        self.resize(1150, 680)
        self.update_diff()

    def update_diff(self):
        ref = self.ref.currentText().strip()
        if not ref:
            return
        if self.mode.currentIndex() == 0:
            text = self.git.compare_with(self.rel, ref)
        else:
            text = self.git.run("show", "--stat", "-p", ref, "--", self.rel)[1]
        self.diff.setPlainText(text or "(no differences)")


# ===================================================================== .gitignore
class GitignoreDialog(QDialog):
    def __init__(self, ctl: "GitFull", git: go.GitX, extra: list[str] | None = None):
        super().__init__(ctl.win)
        self.top = git.toplevel() or git.folder
        self.git = git
        self.setWindowTitle(".gitignore")
        self.templates = QListWidget()
        for name in go.GITIGNORE_TEMPLATES:
            it = QListWidgetItem(name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            self.templates.addItem(it)
        add = QPushButton("Add checked templates →")
        add.clicked.connect(self.add_templates)
        self.edit = QPlainTextEdit()
        self.edit.setFont(QFont("Consolas", 10))
        try:
            self.edit.setPlainText((self.top / ".gitignore").read_text(encoding="utf-8"))
        except OSError:
            pass
        if extra:
            self._append(extra, "added from Git Changes")
        self.check = QLineEdit()
        self.check.setPlaceholderText("Test a path: is it ignored? (e.g. build/out.exe)")
        self.check.returnPressed.connect(self.test_path)
        self.check_res = QLabel()
        theme.role(self.check_res, "muted")
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel("Templates"))
        ll.addWidget(self.templates, 1)
        ll.addWidget(add)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel(str(self.top / ".gitignore")))
        rl.addWidget(self.edit, 1)
        rl.addWidget(self.check)
        rl.addWidget(self.check_res)
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([220, 520])
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(split, 1)
        lay.addWidget(bb)
        self.resize(780, 520)

    def _append(self, patterns: list[str], header: str):
        have = {l.strip() for l in self.edit.toPlainText().splitlines()}
        new = [p for p in patterns if p.strip() and p.strip() not in have]
        if not new:
            return
        text = self.edit.toPlainText()
        if text and not text.endswith("\n"):
            text += "\n"
        text += ("\n" if text else "") + f"# {header}\n" + "\n".join(new) + "\n"
        self.edit.setPlainText(text)

    def add_templates(self):
        for i in range(self.templates.count()):
            it = self.templates.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                self._append(go.GITIGNORE_TEMPLATES[it.text()].splitlines(), it.text())
                it.setCheckState(Qt.CheckState.Unchecked)

    def test_path(self):
        p = self.check.text().strip()
        if not p:
            return
        self.save(close=False)
        code, text = self.git.run("check-ignore", "-v", "--no-index", "--", p)
        self.check_res.setText(f"ignored by: {text.strip()}" if code == 0 else "not ignored")

    def save(self, close: bool = True):
        try:
            (self.top / ".gitignore").write_text(self.edit.toPlainText(), encoding="utf-8")
        except OSError as e:
            QMessageBox.warning(self, ".gitignore", str(e))
            return
        if close:
            self.accept()

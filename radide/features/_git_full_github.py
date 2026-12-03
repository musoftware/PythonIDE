"""GitHub view of the Git client (git_full.py)."""
from __future__ import annotations

import subprocess
import threading
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget)
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtCore import QObject, QUrl, Qt, pyqtSignal

from .. import git_ops as go
from ._git_full_common import Busy, _ask_yes, _btn
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .git_full import GitFull


# ===================================================================== GitHub
class _Signals(QObject):
    done = pyqtSignal(object)
    progress = pyqtSignal(int, int)


class GitHubView(QWidget):
    def __init__(self, ctl: "GitFull"):
        super().__init__()
        self.ctl = ctl
        self.sig = _Signals()
        self.sig.done.connect(lambda f: f())
        self.sig.progress.connect(self._progress)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.b_get = _btn("Download GitHub CLI", "Download the official portable gh zip from github.com/cli/cli "
                          "into %LOCALAPPDATA%\\RADIDE\\tools\\gh (no admin rights)", self.download)
        self.b_login = _btn("Sign in...", "gh auth login (opens a console window and your browser)", self.login)
        self.prog = QProgressBar()
        self.prog.setMaximumHeight(14)
        self.prog.hide()
        top = QHBoxLayout()
        top.setContentsMargins(2, 2, 2, 2)
        top.addWidget(self.info, 1)
        top.addWidget(self.prog)
        top.addWidget(self.b_get)
        top.addWidget(self.b_login)
        self.kind = QComboBox()
        self.kind.addItems(["Pull Requests", "Issues"])
        self.state = QComboBox()
        self.state.addItems(["open", "closed", "all"])
        self.kind.currentIndexChanged.connect(lambda _i: self.reload())
        self.state.currentIndexChanged.connect(lambda _i: self.reload())
        bar = QHBoxLayout()
        bar.setContentsMargins(2, 0, 2, 2)
        bar.addWidget(self.kind)
        bar.addWidget(self.state)
        for text, tip, slot in (("Refresh", "Reload from GitHub", self.reload),
                                ("Create PR...", "Create a pull request for the current branch", self.create_pr),
                                ("Checkout PR", "Checkout the selected pull request locally (gh pr checkout)",
                                 self.checkout),
                                ("Open in Browser", "Open the selected item on github.com", self.open_web)):
            bar.addWidget(_btn(text, tip, slot))
        bar.addStretch(1)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["#", "Title", "Author", "Branch / Labels", "State"])
        self.list.setRootIsDecorated(False)
        self.list.setColumnWidth(0, 50)
        self.list.setColumnWidth(1, 330)
        self.list.itemDoubleClicked.connect(lambda _i, _c: self.open_web())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(top)
        lay.addLayout(bar)
        lay.addWidget(self.list, 1)

    def gh(self) -> go.GitHub | None:
        g = self.ctl.gx()
        return go.GitHub(g.toplevel() or g.folder) if g else None

    def _bg(self, work, done):
        """Run work() in a thread, done(result) on the UI thread."""
        def target():
            try:
                res = work()
            except Exception as e:  # noqa: BLE001
                res = e
            self.sig.done.emit(lambda: done(res))
        threading.Thread(target=target, daemon=True).start()

    def update_info(self):
        exe = go.find_gh()
        self.b_get.setVisible(not exe)
        self.b_login.setVisible(bool(exe))
        if not exe:
            self.info.setText("The GitHub CLI (gh) is not installed. Download it (official open-source zip, "
                              "about 12 MB) to list and create pull requests and issues from the IDE.")
            return False
        gh = self.gh()
        if gh is None:
            self.info.setText("Open a project in a git repository.")
            return False
        self.info.setText(f"gh: {exe} - checking sign-in...")
        self._bg(gh.auth_status, lambda r: self.info.setText(
            f"gh: {exe}\n" + ("Signed in. " + (r[1].splitlines()[1].strip() if len(r[1].splitlines()) > 1 else "")
                             if isinstance(r, tuple) and r[0] else
                             "Not signed in - click 'Sign in...' (gh auth login).")))
        return True

    def reload(self):
        self.list.clear()
        if not self.update_info():
            return
        gh = self.gh()
        kind = self.kind.currentIndex()
        state = self.state.currentText()
        self.list.addTopLevelItem(QTreeWidgetItem(["", "Loading..."]))
        self._bg(lambda: gh.prs(state) if kind == 0 else gh.issues(state), lambda r: self._fill(r, kind))

    def _fill(self, res, kind):
        self.list.clear()
        if isinstance(res, Exception):
            res = ([], str(res))
        items, err = res
        if err:
            hint = go.explain_gh_error(err)
            QTreeWidgetItem(self.list, ["", (hint or err.splitlines()[0] if err else "error")])
            self.ctl.win.log(f"[github] {err}")
            return
        for d in items:
            author = (d.get("author") or {}).get("login", "")
            extra = (f"{d.get('headRefName', '')} → {d.get('baseRefName', '')}" if kind == 0 else
                     ", ".join(l.get("name", "") for l in d.get("labels", [])))
            st = d.get("state", "") + (" (draft)" if d.get("isDraft") else "")
            it = QTreeWidgetItem(self.list, [str(d.get("number", "")), d.get("title", ""), author, extra, st])
            it.setData(0, Qt.ItemDataRole.UserRole, d)
        if not items:
            QTreeWidgetItem(self.list, ["", "(none)"])

    def selected(self) -> dict | None:
        it = self.list.currentItem()
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        return d if isinstance(d, dict) else None

    def open_web(self):
        d = self.selected()
        if d and d.get("url"):
            QDesktopServices.openUrl(QUrl(d["url"]))

    def checkout(self):
        d = self.selected()
        if not d or self.kind.currentIndex() != 0:
            QMessageBox.information(self, "GitHub", "Select a pull request first.")
            return
        gh = self.gh()
        with Busy():
            code, text = gh.checkout_pr(int(d["number"]))
        self.ctl.report(code, text, f"Checkout PR #{d['number']}", gh=True)
        self.ctl.refresh_all()

    def create_pr(self):
        g = self.ctl.gx()
        gh = self.gh()
        if gh is None or not gh.exe:
            self.update_info()
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Create Pull Request")
        form = QFormLayout(dlg)
        branch = g.branch()
        title = QLineEdit(g.stdout("log", "-1", "--pretty=%s").strip())
        base = QComboBox()
        base.setEditable(True)
        locals_ = [b.name for b in g.branches() if not b.remote and b.name != branch]
        base.addItems(sorted(locals_, key=lambda n: (n not in ("main", "master", "develop"), n)))
        body = QPlainTextEdit()
        body.setPlaceholderText("Describe the change...")
        draft = QCheckBox("Draft")
        form.addRow("Branch:", QLabel(branch))
        form.addRow("Into (base):", base)
        form.addRow("Title:", title)
        form.addRow("Description:", body)
        form.addRow("", draft)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        dlg.resize(560, 380)
        if dlg.exec() != QDialog.DialogCode.Accepted or not title.text().strip():
            return
        if not g.upstream() and _ask_yes(self, "Create PR", f"'{branch}' is not on the remote yet. Push it first?"):
            self.ctl.push(branch=branch, confirm=False,
                          after=lambda ok: ok and self._create(gh, title.text(), body.toPlainText(),
                                                               base.currentText(), draft.isChecked()))
            return
        self._create(gh, title.text(), body.toPlainText(), base.currentText(), draft.isChecked())

    def _create(self, gh, title, body, base, draft):
        with Busy():
            code, text = gh.create_pr(title.strip(), body, base.strip(), draft=draft)
        if self.ctl.report(code, text, "Create pull request", gh=True):
            url = next((l for l in text.splitlines() if l.startswith("https://")), "")
            if url and _ask_yes(self, "Pull request created", f"{url}\n\nOpen it in the browser?"):
                QDesktopServices.openUrl(QUrl(url))
        self.reload()

    def login(self):
        exe = go.find_gh()
        if not exe:
            return
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        try:
            subprocess.Popen([exe, "auth", "login", "--web", "--git-protocol", "https"], creationflags=flags)
        except OSError as e:
            QMessageBox.warning(self, "GitHub", str(e))
            return
        QMessageBox.information(self, "GitHub", "A console window opened: follow its steps (it shows a code and "
                                "opens github.com in your browser). Click Refresh here when you are done.")

    def download(self):
        if not _ask_yes(self, "GitHub CLI", "Download the official GitHub CLI (open source, MIT licence) from\n"
                        "https://github.com/cli/cli/releases\ninto " + str(go.tools_dir() / "gh") + " ?"):
            return
        self.b_get.setEnabled(False)
        self.prog.show()
        self.prog.setRange(0, 0)
        from .. import progress
        task = progress.track("Downloading GitHub CLI", self.ctl.win)     # status bar too (radide/progress.py)

        def work():
            try:
                return go.download_gh(progress=lambda d, t: (self.sig.progress.emit(d, t),
                                                             task.reporter.bytes(d, t, "gh")))
            finally:
                task.complete()

        def done(res):
            self.prog.hide()
            self.b_get.setEnabled(True)
            if isinstance(res, Exception):
                QMessageBox.warning(self, "GitHub CLI", f"Download failed:\n{res}")
                return
            self.ctl.win.log(f"[github] gh installed: {res}")
            self.reload()
        self._bg(work, done)

    def _progress(self, done: int, total: int):
        if total:
            self.prog.setRange(0, total)
            self.prog.setValue(done)

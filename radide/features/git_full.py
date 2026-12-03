"""The full Git client (Visual Studio "Git" menu + Git Changes window).

Extends the Git Changes panel of git_panel.py - it never replaces it:
  * Git menu: Fetch / Pull / Push / Sync with a progress bar and plain-language explanations of
    authentication and network errors, New Branch, Manage Branches, Merge, Rebase, Continue / Abort,
    Stash, History graph, Blame, Compare with commit, Tags, Cherry-pick / Revert / Reset (graph menu),
    Amend (checkbox next to Commit), Undo last commit, .gitignore editor, Git settings, GitHub (gh).
  * new tabs beside Diff / History: Graph (commit graph with branch lanes), Branches (local + remote,
    ahead / behind, track), Stashes, Tags, GitHub (pull requests, issues, create / checkout a PR).
  * a banner while a merge / rebase / cherry-pick / revert is in progress with Resolve / Continue / Abort.
  * a 3-way merge conflict resolver: Incoming (theirs) | Base | Current (ours) panes, take left / right /
    both / base per conflict, an editable Result, Accept = write the file and mark it resolved (git add).
  * Blame: a blame window with the author / date / commit beside every line, and inline blame
    annotations at the end of the lines in the code editor (Monaco).
  * the branch picker in the status bar (click it: switch / new branch, like Visual Studio).
Logic lives in radide/git_ops.py (tested without a window)."""
from __future__ import annotations

import re
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, Qt
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QProgressBar,
    QPushButton, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import git_ops as go
from .. import theme
from ._git_full_common import Busy, _ask_yes, _btn, clean
from ._git_full_views import BranchesView, GraphView, StashView, TagsView
from ._git_full_github import GitHubView
from ._git_full_dialogs import BlameDialog, CompareDialog, GitignoreDialog, MergeResolver, resolve_file


# ===================================================================== controller
class GitFull(QObject):
    def __init__(self, win, panel):
        super().__init__(panel)
        self.win, self.panel = win, panel
        self.proc: QProcess | None = None
        self._inline_on: set[int] = set()
        self._build_panel()
        self._build_menu()
        self._build_status()
        panel.network = self.network                 # the panel's Pull / Push buttons use the new runner
        panel.commit_override = self.commit_override
        panel.refreshed.connect(self.on_refreshed)
        theme.changed.connect(lambda _n: self.graph.tree.viewport().update())

    # ---------------------------------------------------------------- helpers
    def gx(self) -> go.GitX | None:
        g = self.panel.git
        if g is None or not g.exe:
            return None
        return go.GitX(g.folder, g.exe)

    def repo(self) -> go.GitX | None:
        g = self.gx()
        if g is None or not g.is_repo():
            QMessageBox.information(self.win, "Git", "Open a project that is in a git repository "
                                    "(Git Changes > Init Repository creates one).")
            return None
        return g

    def report(self, code: int, text: str, what: str, gh: bool = False) -> bool:
        text = clean(text)
        if code != 0:
            hint = go.explain_gh_error(text) if gh else go.explain_error(text)
            self.win.log(f"[git] {what} failed:\n{text}")
            box = QMessageBox(QMessageBox.Icon.Warning, "Git", f"{what} failed.", parent=self.win)
            box.setInformativeText(hint or text[:600])
            box.setDetailedText(text)
            box.exec()
            return False
        if text:
            self.win.log(f"[git] {what}: {text}")
        self.win.statusBar().showMessage(f"{what}: done", 4000)
        return True

    def do(self, res: tuple[int, str], what: str) -> bool:
        ok = self.report(res[0], res[1], what)
        self.refresh_all()
        return ok

    def refresh_all(self):
        try:
            self.panel.refresh()
        except Exception as e:  # noqa: BLE001
            self.win.log(f"[git] {e}")
        idx = self.panel.right.currentIndex()
        w = self.panel.right.widget(idx)
        if hasattr(w, "reload") and w is not self.github:
            w.reload()
        try:
            self.win._fill_solution()
            self._reload_open_editors()
        except Exception:  # noqa: BLE001
            pass

    def _reload_open_editors(self):
        """After checkout / merge / stash the files on disk changed: reload unmodified editors."""
        for views in (getattr(self.win, "codeviews", {}), getattr(self.win, "modviews", {})):
            for v in list(views.values()):
                ed = getattr(v, "editor", None)
                path = getattr(ed, "path", None) or getattr(v, "path", None)
                if ed is None or path is None or ed.isModified():
                    continue
                try:
                    disk = Path(path).read_text(encoding="utf-8").replace("\r\n", "\n")
                except (OSError, UnicodeDecodeError):
                    continue
                if disk != ed.text():
                    ed.setText(disk)
                    ed.setModified(False)

    def show_text(self, title: str, text: str):
        self.panel.diff.setPlainText(clean(text) or "(nothing)")
        self.panel.right.setCurrentWidget(self.panel.diff)
        self.win.statusBar().showMessage(title, 4000)
        try:
            self.win.dock_git.show()
            self.win.dock_git.raise_()
        except Exception:  # noqa: BLE001
            pass

    def show_commit(self, sha: str):
        g = self.gx()
        if g and sha:
            self.show_text(f"Commit {sha[:8]}", g.run("show", "--stat", "-p", sha)[1])

    # ---------------------------------------------------------------- panel additions
    def _build_panel(self):
        p = self.panel
        lay = p.layout()
        # banner: merge / rebase in progress
        self.banner = QWidget()
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(6, 3, 6, 3)
        self.banner_text = QLabel()
        self.b_resolve = QPushButton("Resolve Conflicts...")
        self.b_resolve.clicked.connect(self.resolve_conflicts)
        self.b_continue = QPushButton("Continue")
        self.b_continue.clicked.connect(self.continue_op)
        self.b_abort = QPushButton("Abort")
        self.b_abort.clicked.connect(self.abort_op)
        bl.addWidget(self.banner_text, 1)
        for b in (self.b_resolve, self.b_continue, self.b_abort):
            bl.addWidget(b)
        theme.role(self.banner, "banner")
        self.banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.banner.hide()
        lay.insertWidget(1, self.banner)
        # tool bar: Fetch / Sync, branch menu, progress
        bar = lay.itemAt(0).layout()
        self.b_fetch = _btn("Fetch", "Download new commits and branches from the remote (does not change your "
                            "files)", self.fetch)
        self.b_sync = _btn("Sync", "Pull, then push", self.sync)
        self.b_branch = QToolButton(text="Branches ▾")
        self.b_branch.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.b_branch.setToolTip("Switch / create branches")
        self.branch_menu = QMenu(self.b_branch)
        self.branch_menu.aboutToShow.connect(lambda: self._fill_branch_menu(self.branch_menu))
        self.b_branch.setMenu(self.branch_menu)
        self.b_stash = _btn("Stash", "Stash all changes (save them aside and clean the working folder)",
                            self.stash_save)
        self.prog = QProgressBar()
        self.prog.setMaximumWidth(160)
        self.prog.setMaximumHeight(16)
        self.prog.setTextVisible(True)
        self.prog.hide()
        self.b_cancel = _btn("✕", "Cancel the running git command", self.cancel_net)
        self.b_cancel.hide()
        pos = bar.count() - 1                           # before the stretch
        for w in (self.b_fetch, self.b_sync, self.b_branch, self.b_stash, self.prog, self.b_cancel):
            bar.insertWidget(pos, w)
            pos += 1
        # amend checkbox above the Commit button
        cl = p.b_commit.parentWidget().layout()
        row = QHBoxLayout()
        self.amend = QCheckBox("Amend")
        self.amend.setToolTip("Replace the last commit (message and/or content) instead of making a new one")
        self.amend.toggled.connect(self._on_amend)
        row.addWidget(self.amend)
        row.addStretch(1)
        cl.insertLayout(cl.indexOf(p.b_commit), row)
        # new tabs
        self.graph = GraphView(self)
        self.branches = BranchesView(self)
        self.stashes = StashView(self)
        self.tags = TagsView(self)
        self.github = GitHubView(self)
        for w, title in ((self.graph, "Graph"), (self.branches, "Branches"), (self.stashes, "Stashes"),
                         (self.tags, "Tags"), (self.github, "GitHub")):
            p.right.addTab(w, title)
        p.right.currentChanged.connect(self._tab_changed)
        # changes context menu + double click on a conflict
        p.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        p.tree.customContextMenuRequested.connect(self._changes_menu)
        p.tree.itemDoubleClicked.connect(self._changes_double)

    def _tab_changed(self, i: int):
        w = self.panel.right.widget(i)
        if w is self.github:
            self.github.reload()
        elif hasattr(w, "reload"):
            w.reload()

    @staticmethod
    def _state_of(d) -> str:
        """GitX.state() from a known git dir (file checks only)."""
        if d is None:
            return ""
        if (d / "rebase-merge").is_dir() or (d / "rebase-apply").is_dir():
            return "rebase"
        for name, st in (("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
            if (d / name).exists():
                return st
        return ""

    def on_refreshed(self):
        g = self.gx()
        # the panel's last query (run in its worker thread, every 5 s) already knows the repository, remotes,
        # branch and git dir: asking git again here blocked the UI 4-5 times per refresh
        res = getattr(self.panel, "last_query", None)
        if g is not None and isinstance(res, dict) and res.get("folder") == g.folder \
                and (res.get("top") is None or "git_dir" in res):
            repo = res.get("top") is not None
            remote = repo and bool(res.get("remotes"))
            st = self._state_of(res.get("git_dir")) if repo else ""
            branch = res.get("branch", "") if repo else ""
        else:
            repo = g is not None and g.is_repo()
            remote = repo and bool(g.remotes())
            st = g.state() if repo else ""
            branch = None
        for b in (self.b_fetch, self.b_sync):
            b.setVisible(bool(remote))
        for b in (self.b_branch, self.b_stash, self.amend):
            b.setVisible(bool(repo))
        self.banner.setVisible(bool(st))
        if st:
            n = len(g.conflicts())
            names = {"merge": "Merge", "rebase": "Rebase", "cherry-pick": "Cherry-pick", "revert": "Revert"}
            self.banner_text.setText(f"{names[st]} in progress - " + (
                f"{n} file(s) with conflicts. Resolve them, then Continue." if n else
                "all conflicts are resolved. Click Continue to finish (or commit)."))
            self.b_resolve.setVisible(n > 0)
            self.b_continue.setEnabled(n == 0)
            if st == "merge" and not self.panel.msg.toPlainText().strip():
                self.panel.msg.setPlainText(g.merge_message())
        try:
            self.status_btn.setVisible(bool(repo))
            if repo:
                self.status_btn.setText(f" ⎇ {g.branch() if branch is None else branch} ")
                self.panel.status_label.hide()
        except RuntimeError:
            pass

    # ---------------------------------------------------------------- menus
    def _build_menu(self):
        w = self.win
        m = QMenu("&Git", w)
        self.menu = m

        def act(menu, text, slot, shortcut=None, tip=""):
            a = QAction(text, w)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            if tip:
                a.setStatusTip(tip)
            a.triggered.connect(lambda _c=False: self._safe(slot))
            menu.addAction(a)
            return a
        act(m, "&Git Changes", lambda: self._show_tab(None), tip="The Git Changes window")
        act(m, "&Commit All...", lambda: self._show_tab(None) or self.panel.msg.setFocus())
        m.addSeparator()
        act(m, "&Fetch", self.fetch)
        act(m, "&Pull", lambda: self.network("pull"))
        act(m, "Pull (&rebase)", lambda: self.network("pull", rebase=True))
        act(m, "P&ush", lambda: self.network("push"))
        act(m, "Force Push (with lease)...", self.force_push)
        act(m, "&Sync (pull, then push)", self.sync)
        m.addSeparator()
        act(m, "&New Branch...", self.new_branch, "Ctrl+Shift+Alt+B")
        act(m, "Manage &Branches", lambda: self._show_tab(self.branches))
        act(m, "&Merge into current branch...", lambda: self.merge(None))
        act(m, "R&ebase current branch onto...", lambda: self.rebase(None))
        act(m, "Resolve &Conflicts...", self.resolve_conflicts)
        act(m, "Continue merge / rebase", self.continue_op)
        act(m, "Abort merge / rebase", self.abort_op)
        m.addSeparator()
        act(m, "S&tash All...", self.stash_save)
        act(m, "Stas&hes", lambda: self._show_tab(self.stashes))
        act(m, "&Tags", lambda: self._show_tab(self.tags))
        m.addSeparator()
        act(m, "View &History (graph)", lambda: self._show_tab(self.graph), "Ctrl+Alt+H")
        act(m, "B&lame current file", self.blame_current)
        act(m, "Toggle &inline blame in the editor", self.toggle_inline_blame)
        act(m, "Compare current file with &commit...", self.compare_current)
        m.addSeparator()
        act(m, "&Amend last commit", lambda: (self._show_tab(None), self.amend.setChecked(True)))
        act(m, "&Undo last commit (keep changes)", self.undo_commit)
        m.addSeparator()
        gh = m.addMenu("Git&Hub")
        act(gh, "Pull Requests and Issues", lambda: self._show_tab(self.github))
        act(gh, "Create Pull Request...", lambda: (self._show_tab(self.github), self.github.create_pr()))
        act(gh, "Sign in (gh auth login)...", self.github.login)
        act(gh, "Download GitHub CLI...", self.github.download)
        m.addSeparator()
        act(m, "Edit .&gitignore...", self.edit_gitignore)
        act(m, "&Remotes...", self.manage_remotes)
        act(m, "Git &Settings...", self.settings_dialog)
        bar = w.menuBar()
        view = next((a for a in bar.actions() if a.text().replace("&", "") == "View"), None)
        acts = bar.actions()
        nxt = acts[acts.index(view) + 1] if view is not None and acts.index(view) + 1 < len(acts) else None
        if nxt is not None:
            bar.insertMenu(nxt, m)
        else:
            bar.addMenu(m)

    def _safe(self, slot):
        try:
            slot()
        except Exception as e:  # noqa: BLE001 - git must never break the IDE
            import traceback
            self.win.log(f"[git] {e}\n{traceback.format_exc()}")

    def _show_tab(self, w):
        try:
            self.win.dock_git.show()
            self.win.dock_git.raise_()
        except Exception:  # noqa: BLE001
            pass
        if w is not None:
            self.panel.right.setCurrentWidget(w)
            self._tab_changed(self.panel.right.currentIndex())
        self.panel.refresh()

    def _build_status(self):
        self.status_btn = QToolButton()
        self.status_btn.setAutoRaise(True)
        self.status_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.status_btn.setToolTip("Current git branch - click to switch or create a branch")
        menu = QMenu(self.status_btn)
        menu.aboutToShow.connect(lambda: self._fill_branch_menu(menu))
        self.status_btn.setMenu(menu)
        self.status_btn.hide()
        self.win.statusBar().addPermanentWidget(self.status_btn)

    def _fill_branch_menu(self, menu: QMenu):
        menu.clear()
        g = self.gx()
        if g is None or not g.is_repo():
            menu.addAction("(not a git repository)").setEnabled(False)
            return
        menu.addAction("New Branch...", lambda: self._safe(self.new_branch))
        menu.addAction("Manage Branches", lambda: self._show_tab(self.branches))
        menu.addSeparator()
        cur = g.branch()
        bs = g.branches()
        for b in [x for x in bs if not x.remote]:
            a = menu.addAction(("✓ " if b.head else "    ") + b.name + (f"   [{b.track}]" if b.track else ""))
            a.triggered.connect(lambda _c=False, n=b.name: self._safe(lambda: self.switch_branch(n)))
            a.setEnabled(b.name != cur)
        remotes = [x for x in bs if x.remote]
        if remotes:
            rm = menu.addMenu("Remote branches")
            for b in remotes:
                rm.addAction(b.name, lambda n=b.name: self._safe(lambda: self.switch_branch(n, True)))

    # ---------------------------------------------------------------- branch actions
    def new_branch(self, start: str = ""):
        g = self.repo()
        if g is None:
            return
        if not g.has_commits():
            QMessageBox.information(self.win, "New branch", "Make the first commit before creating branches.")
            return
        dlg = QDialog(self.win)
        dlg.setWindowTitle("Create a new branch")
        form = QFormLayout(dlg)
        name = QLineEdit()
        name.setPlaceholderText("feature/my-change")
        base = QComboBox()
        base.setEditable(True)
        refs = g.refs_for_compare()
        cur = g.branch()
        base.addItems([cur] + [r for r in refs if r != cur])
        if start:
            base.setCurrentText(start)
        checkout = QCheckBox("Checkout branch")
        checkout.setChecked(True)
        form.addRow("Branch name:", name)
        form.addRow("Based on:", base)
        form.addRow("", checkout)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        dlg.resize(420, 150)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        n = re.sub(r"\s+", "-", name.text().strip())
        if not n:
            return
        b = base.currentText().strip()
        remote = any(x.remote and x.name == b for x in g.branches())
        self.do(g.create_branch(n, b if b != cur else "", checkout.isChecked(), track=remote), "Create branch")

    def switch_branch(self, name: str, remote: bool = False):
        g = self.repo()
        if g is None:
            return
        try:
            self.win.save_all()
        except Exception:  # noqa: BLE001
            pass
        with Busy():
            code, text = g.switch(name, remote)
        if code != 0 and re.search(r"would be overwritten|commit your changes or stash", text, re.I):
            box = QMessageBox(QMessageBox.Icon.Question, "Switch branch",
                              f"You have uncommitted changes that conflict with '{name}'.", parent=self.win)
            box.setInformativeText("Stash them (save aside) and switch? You can bring them back from the Stashes "
                                   "tab (Pop) on any branch.")
            b_stash = box.addButton("Stash and Switch", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() is b_stash:
                g.stash_save(f"before switching to {name}")
                code, text = g.switch(name, remote)
        self.do((code, text), f"Switch to {name}")

    def checkout_ref(self, ref: str):
        g = self.repo()
        if g and _ask_yes(self.win, "Checkout", f"Checkout {ref[:12]}?\n\nYou will be in 'detached HEAD' state: "
                          "create a branch there if you want to keep new commits."):
            self.do(g.run("checkout", ref), f"Checkout {ref[:12]}")

    def delete_branch(self, b: go.Branch):
        g = self.repo()
        if g is None:
            return
        if b.head:
            QMessageBox.information(self.win, "Delete branch", "You cannot delete the current branch. "
                                    "Switch to another branch first.")
            return
        if b.remote:
            remote, _, br = b.name.partition("/")
            if _ask_yes(self.win, "Delete remote branch", f"Delete '{br}' on the server '{remote}'?"):
                self.run_net(["push", remote, "--delete", br], f"Delete {b.name}")
            return
        if not _ask_yes(self.win, "Delete branch", f"Delete the local branch '{b.name}'?"):
            return
        code, text = g.delete_branch(b.name)
        if code != 0 and "not fully merged" in text:
            if _ask_yes(self.win, "Delete branch", f"'{b.name}' has commits that are not merged anywhere.\n"
                        "Delete it anyway (those commits will be lost)?"):
                code, text = g.delete_branch(b.name, force=True)
            else:
                return
        self.do((code, text), f"Delete {b.name}")

    def _pick_ref(self, title: str, label: str) -> str:
        g = self.repo()
        if g is None:
            return ""
        cur = g.branch()
        refs = [b.name for b in g.branches() if b.name != cur]
        if not refs:
            QMessageBox.information(self.win, title, "There is no other branch.")
            return ""
        ref, ok = QInputDialog.getItem(self.win, title, label, refs, 0, True)
        return ref.strip() if ok else ""

    def merge(self, ref: str | None):
        g = self.repo()
        if g is None:
            return
        ref = ref or self._pick_ref("Merge", f"Merge which branch into '{g.branch()}'?")
        if not ref:
            return
        try:
            self.win.save_all()
        except Exception:  # noqa: BLE001
            pass
        with Busy():
            code, text = g.merge(ref)
        self._after_op(g, code, text, f"Merge {ref}")

    def rebase(self, ref: str | None):
        g = self.repo()
        if g is None:
            return
        ref = ref or self._pick_ref("Rebase", f"Rebase '{g.branch()}' onto which branch?")
        if not ref or not _ask_yes(self.win, "Rebase", f"Replay the commits of '{g.branch()}' on top of '{ref}'?\n"
                                   "(Do not rebase commits that you already pushed and others use.)"):
            return
        with Busy():
            code, text = g.rebase(ref)
        self._after_op(g, code, text, f"Rebase onto {ref}")

    def _after_op(self, g: go.GitX, code: int, text: str, what: str):
        if code != 0 and g.conflicts():
            self.win.log(f"[git] {what}: conflicts\n{clean(text)}")
            self.refresh_all()
            if _ask_yes(self.win, what, f"{what} stopped because of conflicts in {len(g.conflicts())} file(s).\n"
                        "Resolve them now?"):
                self.resolve_conflicts()
            return
        self.do((code, text), what)

    def resolve_conflicts(self):
        g = self.repo()
        if g is None:
            return
        files = g.conflicts()
        if not files:
            QMessageBox.information(self.win, "Conflicts", "There are no conflicts.")
            self.refresh_all()
            return
        if len(files) == 1:
            path = files[0]
        else:
            path, ok = QInputDialog.getItem(self.win, "Resolve conflicts", f"{len(files)} files have conflicts. "
                                            "Resolve:", files, 0, False)
            if not ok:
                return
        if resolve_file(self.win, g, path):
            self.win.statusBar().showMessage(f"{path}: resolved", 4000)
        self.refresh_all()
        left = g.conflicts()
        if left and _ask_yes(self.win, "Conflicts", f"{len(left)} file(s) still have conflicts. Resolve the next?"):
            self.resolve_conflicts()
        elif not left and g.state():
            if _ask_yes(self.win, "Conflicts", f"All conflicts are resolved. Finish the {g.state()} now?"):
                self.continue_op()

    def continue_op(self):
        g = self.repo()
        if g is None:
            return
        st = g.state()
        if st == "merge" and self.panel.msg.toPlainText().strip():
            code, text = g.commit(self.panel.msg.toPlainText().strip())
            if code == 0:
                self.panel.msg.clear()
            self.do((code, text), "Finish merge")
            return
        with Busy():
            code, text = g.continue_()
        self._after_op(g, code, text, f"Continue {st or 'operation'}")

    def abort_op(self):
        g = self.repo()
        if g and g.state() and _ask_yes(self.win, "Abort", f"Abort the {g.state()} and go back to how things "
                                        "were before it started?"):
            self.do(g.abort(), f"Abort {g.state()}")

    # ---------------------------------------------------------------- commits
    def _on_amend(self, on: bool):
        g = self.gx()
        if on and g and not self.panel.msg.toPlainText().strip():
            self.panel.msg.setPlainText(g.last_message())
        self.panel.b_commit.setText("Amend Commit" if on else "Commit")

    def commit_override(self, message: str | None):
        if not self.amend.isChecked():
            return None
        g = self.gx()
        if g is None or not g.has_commits():
            return None
        if g.head_is_pushed() and not _ask_yes(self.win, "Amend", "The last commit is already pushed. Amending "
                                               "rewrites it and you will need a force push.\nAmend anyway?"):
            return False
        try:
            self.win.save_all()
        except Exception:  # noqa: BLE001
            pass
        msg = (message if message is not None else self.panel.msg.toPlainText()).strip()
        ok = self.do(g.commit_amend(msg), "Amend commit")
        if ok:
            self.panel.msg.clear()
            self.amend.setChecked(False)
        return ok

    def undo_commit(self):
        g = self.repo()
        if g and g.has_commits() and _ask_yes(self.win, "Undo last commit",
                                              f"Undo '{g.last_message().splitlines()[0][:60]}'?\n"
                                              "Its changes stay in your files (staged)."):
            self.do(g.undo_last_commit(), "Undo last commit")

    def cherry_pick(self, sha: str):
        g = self.repo()
        if g and _ask_yes(self.win, "Cherry-pick", f"Apply commit {sha[:8]} to '{g.branch()}'?"):
            code, text = g.cherry_pick(sha)
            self._after_op(g, code, text, f"Cherry-pick {sha[:8]}")

    def revert(self, sha: str):
        g = self.repo()
        if g and _ask_yes(self.win, "Revert", f"Create a new commit that undoes {sha[:8]}?"):
            code, text = g.revert(sha)
            self._after_op(g, code, text, f"Revert {sha[:8]}")

    def reset(self, sha: str, mode: str):
        g = self.repo()
        if g is None:
            return
        warn = "\n\nAll uncommitted changes will be DELETED." if mode == "hard" else ""
        if _ask_yes(self.win, "Reset", f"Move '{g.branch()}' to {sha[:8]} ({mode})?{warn}"):
            self.do(g.reset(sha, mode), f"Reset to {sha[:8]}")

    def new_tag(self, commit: str = ""):
        g = self.repo()
        if g is None or not g.has_commits():
            return
        dlg = QDialog(self.win)
        dlg.setWindowTitle("New tag")
        form = QFormLayout(dlg)
        name = QLineEdit()
        name.setPlaceholderText("v1.0")
        msg = QLineEdit()
        msg.setPlaceholderText("optional message (makes an annotated tag)")
        form.addRow("Tag name:", name)
        form.addRow("Commit:", QLabel(commit[:10] if commit else "HEAD (current commit)"))
        form.addRow("Message:", msg)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() == QDialog.DialogCode.Accepted and name.text().strip():
            self.do(g.create_tag(name.text().strip(), commit, msg.text().strip()), "Create tag")
            self.tags.reload()

    def stash_save(self):
        g = self.repo()
        if g is None:
            return
        if not g.status():
            QMessageBox.information(self.win, "Stash", "There are no changes to stash.")
            return
        try:
            self.win.save_all()
        except Exception:  # noqa: BLE001
            pass
        msg, ok = QInputDialog.getText(self.win, "Stash all changes", "Message (optional):")
        if ok:
            self.do(g.stash_save(msg.strip()), "Stash")
            self.stashes.reload()

    # ---------------------------------------------------------------- network
    def fetch(self):
        self.run_net(["fetch", "--all", "--prune"], "Fetch")

    def sync(self):
        self.network("pull", after=lambda ok: ok and self.network("push", confirm=False))

    def force_push(self):
        self.push(force=True)

    def network(self, op: str, rebase: bool = False, after=None, confirm: bool = True):
        if op == "push":
            return self.push(confirm=confirm, after=after)
        g = self.repo()
        if g is None:
            return
        if not g.remotes():
            QMessageBox.information(self.win, "Pull", "This repository has no remote. Add one in Git > Remotes.")
            return
        if not g.upstream():
            QMessageBox.information(self.win, "Pull", f"'{g.branch()}' does not track a remote branch yet. "
                                    "Push it first, or set its upstream in Branches > Track.")
            return
        try:
            self.win.save_all()
        except Exception:  # noqa: BLE001
            pass
        self.run_net(["pull"] + (["--rebase"] if rebase else []), "Pull", after)

    def push(self, branch: str = "", force: bool = False, confirm: bool = True, after=None):
        g = self.repo()
        if g is None:
            return
        remotes = g.remotes()
        if not remotes:
            QMessageBox.information(self.win, "Push", "This repository has no remote. Add one in Git > Remotes "
                                    "(for GitHub: create an empty repository there and paste its URL).")
            return
        cur = g.branch()
        branch = branch or cur
        up = g.upstream() if branch == cur else next((b.upstream for b in g.branches()
                                                      if b.name == branch and not b.remote), "")
        if up:
            remote, _, rbranch = up.partition("/")
            args = ["push", remote, f"{branch}:{rbranch}"]
        else:
            remote = remotes[0]
            if len(remotes) > 1:
                remote, ok = QInputDialog.getItem(self.win, "Push", "Remote:", remotes, 0, False)
                if not ok:
                    return
            args = ["push", "-u", remote, branch]
        if force:
            args.insert(1, "--force-with-lease")
            if not _ask_yes(self.win, "Force push", f"Overwrite '{branch}' on {remote} with your version?\n"
                            "(--force-with-lease refuses if someone else pushed meanwhile.)"):
                return
        elif confirm and not _ask_yes(self.win, "Push", f"Push '{branch}' to {remote}"
                                      f"{'' if up else ' (publish: creates the branch there)'}?"):
            return
        self.run_net(args, "Push", after)

    def run_net(self, args: list[str], what: str, after=None):
        g = self.repo()
        if g is None:
            return
        if self.proc is not None:
            QMessageBox.information(self.win, "Git", "Another git command is still running.")
            return
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        p.setWorkingDirectory(str(g.folder))
        env = QProcessEnvironment.systemEnvironment()
        env.insert("GIT_TERMINAL_PROMPT", "0")
        env.insert("GIT_EDITOR", "true")
        env.insert("GIT_MERGE_AUTOEDIT", "no")
        p.setProcessEnvironment(env)
        self.proc = p
        self._net_out = ""
        full = ["-c", "color.ui=never", args[0], "--progress", *args[1:]]
        self.prog.setRange(0, 0)
        self.prog.setFormat(what)
        self.prog.show()
        self.b_cancel.show()
        for b in (self.panel.b_pull, self.panel.b_push, self.b_fetch, self.b_sync):
            b.setEnabled(False)
        self.win.log(f"[git] git {' '.join(args)}")
        self.win.statusBar().showMessage(f"git {args[0]}...")
        from .. import progress
        task = progress.track_process(p, f"git {args[0]}", self.win)    # status bar too (radide/progress.py)

        def read():
            chunk = bytes(p.readAll()).decode("utf-8", errors="replace")
            self._net_out += chunk
            pr = go.parse_progress(chunk)
            if pr:
                self.prog.setRange(0, 100)
                self.prog.setValue(pr[1])
                self.prog.setFormat(f"{pr[0]} %p%")
                task.reporter.update(pr[1], 100, str(pr[0]))

        def done(code, _st):
            read()
            self.proc = None
            p.deleteLater()
            self.prog.hide()
            self.b_cancel.hide()
            for b in (self.panel.b_pull, self.panel.b_push, self.b_fetch, self.b_sync):
                b.setEnabled(True)
            text = "\n".join(l.split("\r")[-1] for l in self._net_out.replace("\r\n", "\n").split("\n"))
            ok = self.report(code, text, what)
            if not ok and g.conflicts():
                self.refresh_all()
                if _ask_yes(self.win, what, "The pull produced conflicts. Resolve them now?"):
                    self.resolve_conflicts()
            self.refresh_all()
            if after:
                after(ok)
        p.readyRead.connect(read)
        p.finished.connect(done)
        p.start(g.exe, full)
        self.last_args = full

    def cancel_net(self):
        if self.proc is not None:
            self.proc.kill()

    # ---------------------------------------------------------------- remotes / settings / ignore
    def manage_remotes(self):
        g = self.repo()
        if g is None:
            return
        dlg = QDialog(self.win)
        dlg.setWindowTitle("Remotes")
        lst = QTreeWidget()
        lst.setHeaderLabels(["Name", "URL"])
        lst.setRootIsDecorated(False)
        lst.setColumnWidth(0, 100)

        def fill():
            lst.clear()
            for n, u in g.remote_urls().items():
                QTreeWidgetItem(lst, [n, u])

        def add():
            name, ok = QInputDialog.getText(dlg, "Add remote", "Name:", text="origin" if not g.remotes() else "")
            if not ok or not name.strip():
                return
            url, ok = QInputDialog.getText(dlg, "Add remote", "URL (https://github.com/you/repo.git):")
            if ok and url.strip():
                self.report(*g.add_remote(name.strip(), url.strip()), "Add remote")
                fill()

        def remove():
            it = lst.currentItem()
            if it and _ask_yes(dlg, "Remove remote", f"Remove '{it.text(0)}'? (Nothing is deleted on the server.)"):
                self.report(*g.remove_remote(it.text(0)), "Remove remote")
                fill()

        def edit():
            it = lst.currentItem()
            if it is None:
                return
            url, ok = QInputDialog.getText(dlg, "Change URL", f"URL of '{it.text(0)}':", text=it.text(1))
            if ok and url.strip():
                self.report(*g.run("remote", "set-url", it.text(0), url.strip()), "Change URL")
                fill()
        bar = QHBoxLayout()
        for text, slot in (("Add...", add), ("Change URL...", edit), ("Remove", remove)):
            bar.addWidget(_btn(text, text, slot))
        bar.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        lay = QVBoxLayout(dlg)
        lay.addLayout(bar)
        lay.addWidget(lst, 1)
        lay.addWidget(bb)
        dlg.resize(620, 300)
        fill()
        dlg.exec()
        self.refresh_all()

    def settings_dialog(self):
        g = self.gx()
        if g is None:
            QMessageBox.information(self.win, "Git", "git was not found.")
            return
        repo = g.is_repo()
        dlg = QDialog(self.win)
        dlg.setWindowTitle("Git Settings")
        form = QFormLayout(dlg)
        scope = QComboBox()
        scope.addItems(["Global (all repositories)"] + (["This repository only"] if repo else []))
        name, email = QLineEdit(), QLineEdit()
        pull = QComboBox()
        pull.addItems(["merge (default)", "rebase"])
        default_branch = QLineEdit()

        def load():
            flag = "--global" if scope.currentIndex() == 0 else "--local"
            name.setText(g.stdout("config", flag, "user.name").strip())
            email.setText(g.stdout("config", flag, "user.email").strip())
            pull.setCurrentIndex(1 if g.stdout("config", flag, "pull.rebase").strip() == "true" else 0)
            default_branch.setText(g.stdout("config", "--global", "init.defaultBranch").strip() or "main")
        scope.currentIndexChanged.connect(lambda _i: load())
        form.addRow("Scope:", scope)
        form.addRow("User name:", name)
        form.addRow("E-mail:", email)
        form.addRow("Pull:", pull)
        form.addRow("Default branch for new repositories:", default_branch)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        load()
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        flag = "--global" if scope.currentIndex() == 0 else "--local"
        for key, val in (("user.name", name.text().strip()), ("user.email", email.text().strip()),
                         ("pull.rebase", "true" if pull.currentIndex() == 1 else "false")):
            if val:
                g.run("config", flag, key, val)
        if default_branch.text().strip():
            g.run("config", "--global", "init.defaultBranch", default_branch.text().strip())
        self.win.statusBar().showMessage("Git settings saved", 4000)

    def edit_gitignore(self, extra: list[str] | None = None):
        g = self.repo()
        if g is not None:
            GitignoreDialog(self, g, extra).exec()
            self.refresh_all()

    # ---------------------------------------------------------------- changes context menu
    def _changes_double(self, item, _col=0):
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if data and item.text(1) == "Conflict":
            g = self.gx()
            if g and resolve_file(self.win, g, data[0]):
                self.refresh_all()

    def _changes_menu(self, pos):
        p = self.panel
        it = p.tree.itemAt(pos)
        data = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if not data:
            return
        sel = p.selected() or [data]
        path, staged, untracked = data
        g = self.gx()
        top = g.toplevel() or g.folder
        m = QMenu(p)
        if it.text(1) == "Conflict":
            m.addAction("Resolve conflict...", lambda: self._changes_double(it))
            m.addAction("Keep current (ours)", lambda: self.do((g.run("checkout", "--ours", "--", str(top / path))[0]
                                                               or g.stage([path])[0], ""), "Take ours"))
            m.addAction("Keep incoming (theirs)", lambda: self.do((g.run("checkout", "--theirs", "--",
                                                                         str(top / path))[0]
                                                                  or g.stage([path])[0], ""), "Take theirs"))
            m.addSeparator()
        if staged:
            m.addAction("Unstage", p.unstage_selected)
        else:
            m.addAction("Stage", p.stage_selected)
            m.addAction("Discard changes...", lambda: self.discard(sel))
        m.addSeparator()
        m.addAction("Open", lambda: p._open_file(it))
        if not untracked:
            m.addAction("Blame", lambda: self.blame_path(top / path))
            m.addAction("Compare with commit...", lambda: self.compare_path(top / path))
        m.addSeparator()
        ext = Path(path).suffix
        m.addAction(f"Ignore this file ({path})", lambda: self.edit_gitignore(["/" + path]))
        if ext:
            m.addAction(f"Ignore all *{ext} files", lambda: self.edit_gitignore([f"*{ext}"]))
        m.addAction("Copy path", lambda: QApplication.clipboard().setText(str(top / path)))
        m.exec(p.tree.viewport().mapToGlobal(pos))

    def discard(self, sel):
        g = self.repo()
        if g is None:
            return
        tracked = [p for p, staged, u in sel if not staged and not u]
        new = [p for p, staged, u in sel if not staged and u]
        names = "\n".join(tracked + new)[:800]
        if not (tracked or new) or not _ask_yes(self.win, "Discard changes",
                                                f"Throw away the changes in:\n{names}\n\nThis cannot be undone."):
            return
        if tracked:
            self.report(*g.discard(tracked), "Discard changes")
        if new:
            self.report(*g.discard(new, untracked=True), "Delete new files")
        self.refresh_all()

    # ---------------------------------------------------------------- blame / compare
    def _current_file(self) -> tuple[Path | None, object, int]:
        v = self.win._current_code()
        ed = getattr(v, "editor", None) if v is not None else None
        path = getattr(ed, "path", None) or getattr(v, "path", None)
        line = 0
        try:
            line = ed.getCursorPosition()[0]
        except Exception:  # noqa: BLE001
            pass
        if path is None:
            QMessageBox.information(self.win, "Git", "Open a code file in the editor first.")
            return None, None, 0
        return Path(path), ed, line

    def _git_for(self, path: Path) -> tuple[go.GitX | None, str]:
        g = go.GitX(path.parent, self.panel.git.exe if self.panel.git else None)
        top = g.toplevel()
        if top is None:
            QMessageBox.information(self.win, "Git", f"{path.name} is not in a git repository.")
            return None, ""
        try:
            rel = path.resolve().relative_to(top.resolve()).as_posix()
        except ValueError:
            return None, ""
        g.folder = top
        if not g.stdout("ls-files", "--", rel).strip():
            QMessageBox.information(self.win, "Git", f"{path.name} is not committed to git yet.")
            return None, ""
        return g, rel

    def blame_current(self):
        path, ed, line = self._current_file()
        if path:
            self.blame_path(path, ed, line)

    def blame_path(self, path: Path, ed=None, line: int = 0):
        g, rel = self._git_for(Path(path))
        if g is None:
            return
        contents = ed.text() if ed is not None and hasattr(ed, "text") else None
        with Busy():
            lines = g.blame(rel, contents)
        if not lines:
            QMessageBox.information(self.win, "Blame", "git blame returned nothing for this file.")
            return
        dlg = BlameDialog(self, g, Path(path), lines, line)
        dlg.show()
        self._blame_dlg = dlg

    def toggle_inline_blame(self):
        path, ed, _line = self._current_file()
        if path is None:
            return
        if not hasattr(ed, "_js"):
            self.blame_path(path, ed, _line)          # classic editor: the blame window
            return
        key = id(ed)
        if key in self._inline_on:
            self._inline_on.discard(key)
            ed._js("if(window.radEditor){window._radBlame=window.radEditor.deltaDecorations(window._radBlame||[],[]);}")
            self.win.statusBar().showMessage("Inline blame off", 3000)
            return
        g, rel = self._git_for(path)
        if g is None:
            return
        with Busy():
            lines = g.blame(rel, ed.text())
        ed._js(inline_blame_js(lines))
        self._inline_on.add(key)
        self.win.statusBar().showMessage("Inline blame on (Git > Toggle inline blame to hide)", 4000)

    def compare_current(self):
        path, _ed, _line = self._current_file()
        if path:
            self.compare_path(path)

    def compare_path(self, path: Path):
        g, rel = self._git_for(Path(path))
        if g is not None:
            dlg = CompareDialog(self, g, rel)
            dlg.show()
            self._compare_dlg = dlg

    def compare_commit_worktree(self, sha: str):
        g = self.gx()
        if g:
            self.show_text(f"{sha[:8]} vs working copy", g.run("diff", "--stat", "-p", sha)[1])


def inline_blame_js(lines: list[go.BlameLine]) -> str:
    """JavaScript that shows 'author, date - summary' after the first line of every blame chunk in Monaco."""
    import json
    data = []
    for i, l in enumerate(lines):
        if i and lines[i - 1].sha == l.sha:
            continue
        j = i                              # annotate the first non-blank line of the chunk
        while j < len(lines) and lines[j].sha == l.sha and not lines[j].text.strip():
            j += 1
        if j >= len(lines) or lines[j].sha != l.sha:
            continue
        i = j
        label = "You - not committed yet" if l.uncommitted else f"{l.author}, {l.date} • {l.summary[:60]}"
        hover = "Not committed yet" if l.uncommitted else f"**{l.sha[:10]}** {l.author} {l.date}\n\n{l.summary}"
        data.append([i + 1, "    " + label, hover])
    colour = theme.color("muted")
    return ("(function(){const ed=window.radEditor;if(!ed)return;"
            "let s=document.getElementById('rad-blame-css');if(!s){s=document.createElement('style');"
            "s.id='rad-blame-css';document.head.appendChild(s);}"
            f"s.textContent='.rad-blame-after{{color:{colour};opacity:.75;font-style:italic;}}';"
            f"const D={json.dumps(data)};const m=ed.getModel();"
            "window._radBlame=ed.deltaDecorations(window._radBlame||[],D.filter(d=>d[0]<=m.getLineCount()).map(d=>{"
            "const c=m.getLineMaxColumn(d[0]);return {range:new monaco.Range(d[0],1,d[0],c),"
            "options:{after:{content:d[1],inlineClassName:'rad-blame-after'},hoverMessage:{value:d[2]}}};}));})();")


# ===================================================================== install
def attach(win) -> GitFull | None:
    panel = getattr(win, "git_panel", None)
    if panel is None or getattr(win, "git_full", None) is not None:
        return getattr(win, "git_full", None)
    ctl = GitFull(win, panel)
    win.git_full = ctl
    return ctl


def install(win) -> None:
    # git_full sorts before git_panel: attach right after the Git Changes panel is installed
    from . import git_panel
    if getattr(win, "git_panel", None) is not None:
        attach(win)
        return
    orig = git_panel.install
    if getattr(orig, "_git_full_wrapped", False):
        return

    def wrapped(w):
        orig(w)
        try:
            attach(w)
        except Exception:  # noqa: BLE001 - never break the IDE
            import traceback
            w.log(f"[git] full client failed to load:\n{traceback.format_exc()}")
    wrapped._git_full_wrapped = True
    git_panel.install = wrapped


__all__ = ["GitFull", "MergeResolver", "BlameDialog", "CompareDialog", "GitignoreDialog", "GraphView",
           "BranchesView", "StashView", "TagsView", "GitHubView", "resolve_file", "inline_blame_js", "attach"]

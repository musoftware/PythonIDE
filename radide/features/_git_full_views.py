"""Commit graph, branches, stashes and tags views of the Git client (git_full.py)."""
from __future__ import annotations

from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QHBoxLayout, QInputDialog, QLineEdit,
    QMenu, QMessageBox, QPlainTextEdit, QSplitter, QStyledItemDelegate, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget)
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PyQt6.QtCore import QPointF, QSize, Qt

from .. import git_ops as go, theme
from ._git_full_common import Busy, LANE_COLORS, LANE_W, ROW_H, _ask_yes, _btn
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .git_full import GitFull


# ===================================================================== commit graph
class GraphDelegate(QStyledItemDelegate):
    """Paints the lanes of one GraphRow in column 0."""

    def paint(self, painter: QPainter, option, index):
        row = index.data(Qt.ItemDataRole.UserRole)
        super().paint(painter, option, index)
        if not isinstance(row, go.GraphRow):
            return
        r = option.rect
        top, bottom, mid = r.top(), r.bottom() + 1, r.center().y()

        def x(i):
            return r.left() + 6 + i * LANE_W + LANE_W / 2

        def pen(i):
            p = QPen(QColor(LANE_COLORS[i % len(LANE_COLORS)]), 2)
            p.setCapStyle(Qt.PenCapStyle.RoundCap)
            return p
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        sha = row.commit.sha
        for i, h in enumerate(row.before):                      # lanes passing by
            if h is not None and h != sha:
                painter.setPen(pen(i))
                painter.drawLine(QPointF(x(i), top), QPointF(x(i), bottom))
        for i in row.incoming:                                  # children above -> this commit
            painter.setPen(pen(i))
            painter.drawLine(QPointF(x(i), top), QPointF(x(row.col), mid))
        for pc in row.parent_cols:                              # this commit -> parents below
            painter.setPen(pen(pc if pc != row.col else row.col))
            painter.drawLine(QPointF(x(row.col), mid), QPointF(x(pc), bottom))
        c = QColor(LANE_COLORS[row.col % len(LANE_COLORS)])
        painter.setPen(QPen(QColor(theme.color("base")), 1.5))
        painter.setBrush(QBrush(c))
        rad = 5 if len(row.commit.parents) < 2 else 6
        painter.drawEllipse(QPointF(x(row.col), mid), rad, rad)
        painter.restore()

    def sizeHint(self, option, index):
        row = index.data(Qt.ItemDataRole.UserRole)
        w = 12 + (row.width if isinstance(row, go.GraphRow) else 1) * LANE_W
        return QSize(w, ROW_H)


class GraphView(QWidget):
    PAGE = 400

    def __init__(self, ctl: "GitFull"):
        super().__init__()
        self.ctl = ctl
        self.rows: list[go.GraphRow] = []
        self.all_refs = QCheckBox("All branches")
        self.all_refs.setChecked(True)
        self.all_refs.toggled.connect(lambda _v: self.reload())
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter (message, author, commit)")
        self.filter.textChanged.connect(self._apply_filter)
        bar = QHBoxLayout()
        bar.setContentsMargins(2, 2, 2, 2)
        bar.addWidget(self.all_refs)
        bar.addWidget(self.filter, 1)
        bar.addWidget(_btn("Refresh", "Reload the history", self.reload))
        self.more = _btn("Load more", "Show older commits", self.load_more)
        bar.addWidget(self.more)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Graph", "Refs", "Message", "Author", "Date", "Commit"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setItemDelegateForColumn(0, GraphDelegate(self.tree))
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self.ctl.show_commit(self.sha(it)))
        for col, w in ((0, 90), (1, 130), (2, 340), (3, 110), (4, 115)):
            self.tree.setColumnWidth(col, w)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.tree, 1)

    def sha(self, it) -> str:
        row = it.data(0, Qt.ItemDataRole.UserRole) if it is not None else None
        return row.commit.sha if isinstance(row, go.GraphRow) else ""

    def reload(self):
        self.rows = []
        self.tree.clear()
        self.load_more()

    def load_more(self):
        g = self.ctl.gx()
        if g is None or not g.has_commits():
            return
        with Busy():
            # lanes need the whole prefix: recompute over everything loaded so far
            n = len(self.rows) + self.PAGE
            self.rows = g.graph(n=n, all_refs=self.all_refs.isChecked())
        self.more.setEnabled(len(self.rows) >= n)
        self._fill()

    def _fill(self):
        self.tree.clear()
        width = max((r.width for r in self.rows), default=1)
        self.tree.setColumnWidth(0, min(12 + width * LANE_W, 260))
        head_font = QFont()
        head_font.setBold(True)
        items = []
        for r in self.rows:
            c = r.commit
            refs = ", ".join(x.replace("HEAD -> ", "HEAD → ") for x in c.refs.split(", ") if x)
            it = QTreeWidgetItem(["", refs, c.subject, c.author, c.date, c.short])
            it.setData(0, Qt.ItemDataRole.UserRole, r)
            it.setSizeHint(0, QSize(10, ROW_H))
            it.setToolTip(2, f"{c.sha}\n{c.author}  {c.date}\n\n{c.subject}")
            if refs:
                it.setForeground(1, QBrush(QColor(theme.color("link"))))
            if "HEAD" in c.refs:
                for col in range(1, 6):
                    it.setFont(col, head_font)
            items.append(it)
        self.tree.addTopLevelItems(items)
        self._apply_filter(self.filter.text())

    def _apply_filter(self, text: str):
        t = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            hay = " ".join(it.text(c) for c in range(1, 6)).lower() + " " + self.sha(it)
            it.setHidden(bool(t) and t not in hay)

    def _menu(self, pos):
        it = self.tree.itemAt(pos)
        sha = self.sha(it)
        if not sha:
            return
        short = sha[:8]
        m = QMenu(self)
        c = self.ctl
        m.addAction("View commit details", lambda: c.show_commit(sha))
        m.addAction("Compare with working copy", lambda: c.compare_commit_worktree(sha))
        m.addSeparator()
        m.addAction(f"Checkout {short} (detached)", lambda: c.checkout_ref(sha))
        m.addAction("New branch from here...", lambda: c.new_branch(start=sha))
        m.addAction("New tag here...", lambda: c.new_tag(sha))
        m.addSeparator()
        m.addAction("Cherry-pick into the current branch", lambda: c.cherry_pick(sha))
        m.addAction("Revert (new commit that undoes it)", lambda: c.revert(sha))
        rs = m.addMenu("Reset current branch to here")
        rs.addAction("Keep changes (--mixed)", lambda: c.reset(sha, "mixed"))
        rs.addAction("Keep changes staged (--soft)", lambda: c.reset(sha, "soft"))
        rs.addAction("Delete changes (--hard)", lambda: c.reset(sha, "hard"))
        m.addSeparator()
        m.addAction("Copy commit id", lambda: QApplication.clipboard().setText(sha))
        m.exec(self.tree.viewport().mapToGlobal(pos))


# ===================================================================== branches
class BranchesView(QWidget):
    def __init__(self, ctl: "GitFull"):
        super().__init__()
        self.ctl = ctl
        c = ctl
        bar = QHBoxLayout()
        bar.setContentsMargins(2, 2, 2, 2)
        for text, tip, slot in (
                ("New...", "Create a branch (from the selected one)", lambda: c.new_branch(start=self.current())),
                ("Switch", "Checkout the selected branch (a remote branch gets a local tracking branch)",
                 self.switch),
                ("Merge into current", "Merge the selected branch into the current branch", self.merge),
                ("Rebase onto", "Rebase the current branch onto the selected branch", self.rebase),
                ("Rename...", "Rename the selected local branch", self.rename),
                ("Delete", "Delete the selected branch", self.delete),
                ("Track...", "Set the remote branch the selected local branch tracks (upstream)", self.track),
                ("Remotes...", "Add / remove remotes (GitHub, GitLab ... URLs)", c.manage_remotes),
                ("Refresh", "Reload", self.reload)):
            bar.addWidget(_btn(text, tip, slot))
        bar.addStretch(1)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Branch", "Tracking", "Ahead / behind", "Last commit", "Date"])
        self.tree.setColumnWidth(0, 200)
        self.tree.setColumnWidth(1, 140)
        self.tree.setColumnWidth(2, 120)
        self.tree.setColumnWidth(3, 260)
        self.tree.itemDoubleClicked.connect(lambda _i, _c: self.switch())
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.tree, 1)

    def reload(self):
        self.tree.clear()
        g = self.ctl.gx()
        if g is None:
            return
        bold = QFont()
        bold.setBold(True)
        local = QTreeWidgetItem(self.tree, ["Local"])
        remote = QTreeWidgetItem(self.tree, ["Remotes"])
        for top in (local, remote):
            top.setFont(0, bold)
        groups: dict[str, QTreeWidgetItem] = {}
        for b in g.branches():
            if b.remote:
                rname = b.name.split("/", 1)[0]
                parent = groups.get(rname)
                if parent is None:
                    parent = groups[rname] = QTreeWidgetItem(remote, [rname])
            else:
                parent = local
            it = QTreeWidgetItem(parent, [("✓ " if b.head else "") + b.name, b.upstream, b.track,
                                          b.subject, b.date])
            it.setData(0, Qt.ItemDataRole.UserRole, b)
            it.setToolTip(0, f"{b.name}  {b.sha}" + (f"\ntracks {b.upstream}" if b.upstream else ""))
            if b.head:
                for col in range(5):
                    it.setFont(col, bold)
            if b.track == "gone":
                it.setForeground(2, QBrush(QColor(theme.color("error"))))
        self.tree.expandAll()

    def branch(self) -> go.Branch | None:
        it = self.tree.currentItem()
        b = it.data(0, Qt.ItemDataRole.UserRole) if it is not None else None
        return b if isinstance(b, go.Branch) else None

    def current(self) -> str:
        b = self.branch()
        return b.name if b else ""

    def _need(self) -> go.Branch | None:
        b = self.branch()
        if b is None:
            QMessageBox.information(self, "Branches", "Select a branch first.")
        return b

    def switch(self):
        b = self._need()
        if b:
            self.ctl.switch_branch(b.name, b.remote)

    def merge(self):
        b = self._need()
        if b:
            self.ctl.merge(b.name)

    def rebase(self):
        b = self._need()
        if b:
            self.ctl.rebase(b.name)

    def rename(self):
        b = self._need()
        if b is None or b.remote:
            return
        new, ok = QInputDialog.getText(self, "Rename branch", f"New name for '{b.name}':", text=b.name)
        if ok and new.strip() and new.strip() != b.name:
            self.ctl.do(self.ctl.gx().rename_branch(b.name, new.strip()), "Rename branch")

    def delete(self):
        b = self._need()
        if b:
            self.ctl.delete_branch(b)

    def track(self):
        b = self._need()
        if b is None or b.remote:
            return
        g = self.ctl.gx()
        remotes = [x.name for x in g.branches() if x.remote]
        if not remotes:
            QMessageBox.information(self, "Track", "There are no remote branches. Fetch first or add a remote.")
            return
        choices = ["(none - stop tracking)"] + remotes
        guess = next((i for i, r in enumerate(choices) if r.endswith("/" + b.name)), 0)
        up, ok = QInputDialog.getItem(self, "Track remote branch", f"'{b.name}' tracks:", choices, guess, False)
        if ok:
            if up.startswith("("):
                self.ctl.do(g.unset_upstream(b.name), "Unset upstream")
            else:
                self.ctl.do(g.set_upstream(b.name, up), "Set upstream")

    def _menu(self, pos):
        b = self.branch()
        if b is None:
            return
        m = QMenu(self)
        m.addAction("Switch to this branch", self.switch)
        m.addAction("New branch from here...", lambda: self.ctl.new_branch(start=b.name))
        m.addAction("Merge into current branch", self.merge)
        m.addAction("Rebase current branch onto this", self.rebase)
        m.addAction("Compare with current (diff)", lambda: self.ctl.show_text(
            f"Diff HEAD...{b.name}", self.ctl.gx().run("diff", f"HEAD...{b.name}")[1]))
        if not b.remote:
            m.addSeparator()
            m.addAction("Rename...", self.rename)
            m.addAction("Track remote branch...", self.track)
            m.addAction("Push (publish)", lambda: self.ctl.push(branch=b.name))
        m.addSeparator()
        m.addAction("Delete", self.delete)
        m.exec(self.tree.viewport().mapToGlobal(pos))


# ===================================================================== stashes / tags
class StashView(QWidget):
    def __init__(self, ctl: "GitFull"):
        super().__init__()
        self.ctl = ctl
        bar = QHBoxLayout()
        bar.setContentsMargins(2, 2, 2, 2)
        for text, tip, slot in (("Stash All...", "Save every change (also new files) and clean the folder",
                                 ctl.stash_save),
                                ("Apply", "Apply the selected stash and keep it", lambda: self._act("apply")),
                                ("Pop", "Apply the selected stash and remove it", lambda: self._act("pop")),
                                ("Drop", "Delete the selected stash", lambda: self._act("drop")),
                                ("Refresh", "Reload", self.reload)):
            bar.addWidget(_btn(text, tip, slot))
        bar.addStretch(1)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Stash", "When", "Message"])
        self.list.setRootIsDecorated(False)
        self.list.setColumnWidth(0, 90)
        self.list.setColumnWidth(1, 120)
        self.list.currentItemChanged.connect(self._show)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(QFont("Consolas", 9))
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        from .git_panel import DiffHighlighter
        self._hl = DiffHighlighter(self.view.document())
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.list)
        split.addWidget(self.view)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(split, 1)

    def reload(self):
        self.list.clear()
        self.view.clear()
        g = self.ctl.gx()
        if g is None:
            return
        for ref, when, msg in g.stashes():
            QTreeWidgetItem(self.list, [ref, when, msg])

    def ref(self) -> str:
        it = self.list.currentItem()
        return it.text(0) if it else ""

    def _show(self, it, _prev=None):
        if it is not None and self.ctl.gx():
            self.view.setPlainText(self.ctl.gx().stash_show(it.text(0)))

    def _act(self, what: str):
        ref = self.ref()
        if not ref:
            QMessageBox.information(self, "Stash", "Select a stash first.")
            return
        g = self.ctl.gx()
        if what == "drop":
            if _ask_yes(self, "Drop stash", f"Delete {ref} for good?"):
                self.ctl.do(g.stash_drop(ref), "Drop stash")
        else:
            self.ctl.do(g.stash_apply(ref, pop=(what == "pop")), f"Stash {what}")
        self.reload()


class TagsView(QWidget):
    def __init__(self, ctl: "GitFull"):
        super().__init__()
        self.ctl = ctl
        bar = QHBoxLayout()
        bar.setContentsMargins(2, 2, 2, 2)
        for text, tip, slot in (("New Tag...", "Tag the current commit", lambda: ctl.new_tag("")),
                                ("Checkout", "Checkout the tagged commit (detached HEAD)", self.checkout),
                                ("Push", "Push the selected tag to the remote", self.push),
                                ("Push All", "git push --tags", lambda: ctl.run_net(["push", "--tags"],
                                                                                   "Push tags")),
                                ("Delete", "Delete the selected tag (locally)", self.delete),
                                ("Refresh", "Reload", self.reload)):
            bar.addWidget(_btn(text, tip, slot))
        bar.addStretch(1)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Tag", "Commit", "Date", "Message"])
        self.list.setRootIsDecorated(False)
        self.list.setColumnWidth(0, 140)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.list, 1)

    def reload(self):
        self.list.clear()
        g = self.ctl.gx()
        if g is None:
            return
        for name, commit, date, msg in g.tags():
            QTreeWidgetItem(self.list, [name, commit, date, msg])

    def tag(self) -> str:
        it = self.list.currentItem()
        if it is None:
            QMessageBox.information(self, "Tags", "Select a tag first.")
            return ""
        return it.text(0)

    def checkout(self):
        t = self.tag()
        if t:
            self.ctl.checkout_ref(t)

    def push(self):
        t = self.tag()
        g = self.ctl.gx()
        if t and g and g.remotes():
            self.ctl.run_net(["push", g.remotes()[0], t], f"Push tag {t}")

    def delete(self):
        t = self.tag()
        if t and _ask_yes(self, "Delete tag", f"Delete the tag '{t}' locally?"):
            self.ctl.do(self.ctl.gx().delete_tag(t), "Delete tag")
            g = self.ctl.gx()
            if g.remotes() and _ask_yes(self, "Delete tag", f"Also delete '{t}' on {g.remotes()[0]}?"):
                self.ctl.run_net(["push", g.remotes()[0], "--delete", f"refs/tags/{t}"], "Delete remote tag")
            self.reload()

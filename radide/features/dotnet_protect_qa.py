""".NET Protection QA (radide/dotnet_protect_qa.py, docs/DOTNET_PROTECT_QA.md): Tools > .NET Protection QA...

A QA dialog for the user's own .NET protection / obfuscation tool: run it on a target assembly and check that
specific protections are really present in the output, or just load an already-protected file (and, optionally,
its original and its *.symbols.json) and check those. It never attempts to defeat, bypass or weaken any
protection, of this tool or any other - see the module docstring of dotnet_protect_qa.py.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QObject, QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                             QLineEdit, QMessageBox, QPushButton, QRadioButton, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout, QWidget)

SETTINGS_KEY = "dotnet_protect_qa"
_STATUS_COLOUR = {"pass": QColor("#1B7F1B"), "fail": QColor("#B00020"), "warn": QColor("#B07A00"),
                  "info": QColor("#606060")}


def _tr(text: str) -> str:
    try:
        from .. import i18n
        return i18n.tr(text)
    except Exception:  # noqa: BLE001
        return text


class _Relay(QObject):
    done = pyqtSignal(object)


class _PathRow(QWidget):
    def __init__(self, dialog_title: str, file_filter: str, parent=None):
        super().__init__(parent)
        self.dialog_title, self.file_filter = dialog_title, file_filter
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit()
        b = QPushButton(_tr("Browse..."))
        b.clicked.connect(self.browse)
        lay.addWidget(self.edit, 1)
        lay.addWidget(b)

    def browse(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, _tr(self.dialog_title), self.edit.text(), self.file_filter)
        if f:
            self.edit.setText(f)

    def text(self) -> str:
        return self.edit.text().strip()

    def setText(self, text: str) -> None:
        self.edit.setText(text)


class ProtectQaDialog(QDialog):
    """Run the user's own protector on a target assembly, or analyse an already-protected file, and show
    which protections were found - self-reported by the tool's own console output, and a handful of facts
    independently read from the shipped file (see dotnet_protect_qa.py)."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(_tr(".NET Protection QA"))
        self.resize(820, 620)
        self.settings = QSettings()
        lay = QVBoxLayout(self)
        intro = QLabel(_tr("Checks protections you added with your own .NET protection tool: run it here, or "
                           "just point at files you already protected. Nothing but your own tool (if you ask "
                           "it to run) is started; nothing is downloaded, and no protection is bypassed."))
        intro.setWordWrap(True)
        lay.addWidget(intro)

        self.mode_run = QRadioButton(_tr("Run the protector now"))
        self.mode_files = QRadioButton(_tr("Analyse files I already have"))
        self.mode_run.setChecked(True)
        row = QHBoxLayout()
        row.addWidget(self.mode_run)
        row.addWidget(self.mode_files)
        row.addStretch(1)
        lay.addLayout(row)

        form = QFormLayout()
        self.cli = _PathRow(_tr("Protector CLI"), _tr("Programs (*.exe *.dll);;All files (*)"))
        form.addRow(_tr("Protector CLI (.exe or .dll):"), self.cli)
        self.profile = QComboBox()
        self.profile.addItems(["easy", "medium", "hard"])
        self.profile.setCurrentText("hard")
        form.addRow(_tr("Profile:"), self.profile)
        self.target = _PathRow(_tr("Target assembly"), _tr("Programs (*.exe *.dll);;All files (*)"))
        form.addRow(_tr("Target assembly (original):"), self.target)
        self.obfuscated = _PathRow(_tr("Protected file"), _tr("Programs (*.exe *.dll);;All files (*)"))
        form.addRow(_tr("Protected file:"), self.obfuscated)
        self.symbols = _PathRow(_tr("Symbol map"), "symbols.json (*.symbols.json);;All files (*)")
        form.addRow(_tr("Symbol map (optional):"), self.symbols)
        lay.addLayout(form)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels([_tr("Check"), _tr("Result"), _tr("Evidence")])
        self.tree.setColumnWidth(0, 230)
        self.tree.setColumnWidth(1, 90)
        self.tree.setAccessibleName(_tr("Check"))
        lay.addWidget(self.tree, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.status)

        self.buttons = QDialogButtonBox()
        self.go = self.buttons.addButton(_tr("Run"), QDialogButtonBox.ButtonRole.ActionRole)
        self.save = self.buttons.addButton(_tr("Save Report..."), QDialogButtonBox.ButtonRole.ActionRole)
        self.save.setEnabled(False)
        self.buttons.addButton(QDialogButtonBox.StandardButton.Close)
        self.go.clicked.connect(self.run)
        self.save.clicked.connect(self.save_report)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self.relay = _Relay()
        self.relay.done.connect(self._finished)
        self._report = None
        self.mode_run.toggled.connect(self._update_mode)
        self._update_mode()
        self._load_settings()

    def _update_mode(self) -> None:
        run = self.mode_run.isChecked()
        self.cli.setEnabled(run)
        self.profile.setEnabled(run)
        self.target.setEnabled(run)
        self.obfuscated.setEnabled(not run)
        self.go.setText(_tr("Run") if run else _tr("Analyse"))

    # ------------------------------------------------------------ settings
    def _load_settings(self) -> None:
        self.settings.beginGroup(SETTINGS_KEY)
        self.cli.setText(self.settings.value("cli", "", str))
        self.profile.setCurrentText(self.settings.value("profile", "hard", str))
        self.settings.endGroup()

    def _save_settings(self) -> None:
        self.settings.beginGroup(SETTINGS_KEY)
        self.settings.setValue("cli", self.cli.text())
        self.settings.setValue("profile", self.profile.currentText())
        self.settings.endGroup()

    # ------------------------------------------------------------ run / analyse
    def run(self) -> None:
        from .. import progress
        run_mode = self.mode_run.isChecked()
        if run_mode and not (self.cli.text() and self.target.text()):
            QMessageBox.warning(self, self.windowTitle(), _tr("Choose the protector and the target assembly."))
            return
        if not run_mode and not self.obfuscated.text():
            QMessageBox.warning(self, self.windowTitle(), _tr("Choose the protected file."))
            return
        self._save_settings()
        self.go.setEnabled(False)
        self.tree.clear()
        self.status.setText(_tr("Working..."))

        def work(r):
            from .. import dotnet_protect_qa as qa
            if run_mode:
                work_dir = Path(self.target.text()).with_name(Path(self.target.text()).stem + "_protected")
                return qa.analyze_by_running(self.cli.text(), self.target.text(), work_dir,
                                             self.profile.currentText())
            return qa.analyze(self.obfuscated.text(), self.target.text() or None, None,
                              self.symbols.text() or None)

        def task(reporter):
            try:
                result = work(reporter)
            except Exception as e:  # noqa: BLE001 - shown to the user
                result = e
            self.relay.done.emit(result)
        progress.run_task(task, self.windowTitle(), self.win, mode="status")

    def _finished(self, result) -> None:
        self.go.setEnabled(True)
        if isinstance(result, Exception):
            self.status.setText(f"{_tr('Could not run the check')}: {result}")
            return
        self._report = result
        for check in result.checks:
            item = QTreeWidgetItem([check.name, check.status.upper(), check.detail])
            colour = _STATUS_COLOUR.get(check.status)
            if colour is not None:
                item.setForeground(1, colour)
            item.setToolTip(2, check.detail)
            if check.source == "tool":
                item.setText(0, f"{check.name}  ({_tr('self-reported')})")
            self.tree.addTopLevelItem(item)
        self.tree.resizeColumnToContents(1)
        counts = {s: sum(1 for c in result.checks if c.status == s) for s in ("pass", "warn", "fail", "info")}
        self.status.setText(f"{counts['pass']} {_tr('passed')}, {counts['warn']} {_tr('warnings')}, "
                            f"{counts['fail']} {_tr('failed')}, {counts['info']} {_tr('informational')}")
        self.save.setEnabled(True)

    def save_report(self) -> None:
        if self._report is None:
            return
        f, _ = QFileDialog.getSaveFileName(self, _tr("Save Report..."), "protect_qa_report.txt",
                                          "Text (*.txt);;All files (*)")
        if f:
            Path(f).write_text(self._report.summary(), encoding="utf-8")
            self.win.log(f"[protect-qa] {_tr('Report saved to')} {f}")


def show_dialog(win) -> ProtectQaDialog:
    dlg = ProtectQaDialog(win)
    dlg.show()
    return dlg


def install(win) -> None:
    tools = next((a.menu() for a in win.menuBar().actions() if a.menu() is not None and
                 a.text().replace("&", "") == "Tools"), None)
    if tools is None:
        return
    tools.addSeparator()
    a = tools.addAction(_tr("&.NET Protection QA..."), lambda: show_dialog(win))
    a.setStatusTip(_tr("Check that protections from your own .NET protection tool are really present in a "
                       "build - never bypasses or defeats a protection"))
    win.a_dotnet_protect_qa = a

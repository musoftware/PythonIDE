"""Advanced Protections, Entropy Map, .NET Leak Audit, Capabilities, and Diff UI for PE Workbench."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ._ui_common import mono
from .image import PEImage
from .protection_audit import ProtectionDiff, compare_protections

if TYPE_CHECKING:
    from .ui import PeWorkbench


# ============================================================================ visual entropy map
class EntropyMapWidget(QWidget):
    """Compact sliding-window file entropy chart (0.0 - 8.0) with section boundaries and hover tooltip."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(74)
        self.setMaximumHeight(86)
        self.setMouseTracking(True)
        self._curve: tuple[float, ...] = ()
        self._file_size: int = 0
        self._sections: list[tuple[str, int, int]] = []   # (name, raw_ptr, raw_size)

    def set_data(self, curve: tuple[float, ...], file_size: int, sections: list[tuple[str, int, int]]) -> None:
        self._curve = curve
        self._file_size = max(1, file_size)
        self._sections = sections
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        rect = self.rect().adjusted(4, 4, -4, -4)
        p.fillRect(rect, QColor("#181b20"))
        p.setPen(QPen(QColor("#30363d"), 1))
        p.drawRect(rect)

        if not self._curve:
            p.setPen(QColor("#8b949e"))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "No entropy data")
            return

        left, top, width, height = rect.left() + 2, rect.top() + 14, rect.width() - 4, rect.height() - 18
        if width <= 4 or height <= 4:
            return

        # Bars per entropy bucket
        n = len(self._curve)
        bar_w = max(1.0, width / n)
        for i, ent in enumerate(self._curve):
            bh = int((min(8.0, max(0.0, ent)) / 8.0) * height)
            x = int(left + i * (width / n))
            y = top + height - bh
            color = QColor("#d9534f") if ent >= 7.2 else (QColor("#d4a72c") if ent >= 6.5 else QColor("#3b82f6"))
            p.fillRect(x, y, max(1, int(bar_w) + 1), bh, color)

        # 7.2 threshold line (compressed/encrypted boundary)
        y_thresh = top + height - int((7.2 / 8.0) * height)
        p.setPen(QPen(QColor("#f0883e"), 1, Qt.PenStyle.DashLine))
        p.drawLine(left, y_thresh, left + width, y_thresh)

        # Section boundary ticks and labels
        p.setPen(QColor("#c9d1d9"))
        font = p.font()
        font.setPointSize(7)
        p.setFont(font)
        last_label_x = -40
        for name, raw_ptr, raw_size in self._sections:
            if raw_size <= 0:
                continue
            sx = left + int((raw_ptr / self._file_size) * width)
            p.setPen(QPen(QColor("#6e7681"), 1, Qt.PenStyle.DotLine))
            p.drawLine(sx, top, sx, top + height)
            if sx - last_label_x >= 38:
                p.setPen(QColor("#c9d1d9"))
                p.drawText(sx + 2, rect.top() + 11, name[:8])
                last_label_x = sx

    def mouseMoveEvent(self, event) -> None:
        if not self._curve or self.width() <= 12:
            return
        x = max(0.0, min(1.0, (event.position().x() - 6) / max(1, self.width() - 12)))
        idx = min(len(self._curve) - 1, int(x * len(self._curve)))
        off = int(x * self._file_size)
        ent = self._curve[idx]
        sec_name = next(
            (n for n, ptr, sz in self._sections if ptr <= off < ptr + sz),
            "Overlay / Header",
        )
        QToolTip.showText(
            event.globalPosition().toPoint(),
            f"Offset: 0x{off:X} ({sec_name})  |  Entropy: {ent:.2f} / 8.00",
            self,
        )


# ============================================================================ main protections panel
class ProtectionsPanel(QWidget):
    """Deep protection, packer, obfuscator, MusoftShield audit, entropy map, capabilities, and diff panel."""

    def __init__(self, wb: "PeWorkbench"):
        super().__init__()
        self.wb = wb
        self._report = None
        self._audit = None
        self._diff: ProtectionDiff | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # Header row: verdict + score + action buttons
        top = QHBoxLayout()
        self.summary = QLabel("Click Re-analyze to inspect protections.")
        self.summary.setWordWrap(True)
        top.addWidget(self.summary, 1)
        for text, fn in (
            ("Re-analyze", lambda: self.load(refresh=True)),
            ("Compare With...", self.pick_compare),
            ("Copy Report", self.copy_report),
            ("Export Report...", self.export_report),
        ):
            btn = QPushButton(text)
            btn.clicked.connect(fn)
            top.addWidget(btn)
        lay.addLayout(top)

        # Visual Entropy Map
        self.entropy_map = EntropyMapWidget(self)
        lay.addWidget(self.entropy_map)

        # Sub-tabs
        self.subtabs = QTabWidget()
        self._build_overview_tab()
        self._build_dotnet_tab()
        self._build_sections_tab()
        self._build_capabilities_tab()
        self._build_diff_tab()
        lay.addWidget(self.subtabs, 1)

    @staticmethod
    def _make_table(headers: list[str]) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tbl.setAlternatingRowColors(True)
        tbl.verticalHeader().setVisible(False)
        tbl.horizontalHeader().setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Stretch)
        tbl.setProperty("i18n_skip_items", True)
        return tbl

    # ---------------------------------------------------------------- sub-tab builders
    def _build_overview_tab(self) -> None:
        split = QSplitter(Qt.Orientation.Vertical)
        self.findings_tree = QTreeWidget()
        self.findings_tree.setHeaderLabels(["Category", "Detection", "Confidence", "Details"])
        self.findings_tree.setColumnWidth(0, 120)
        self.findings_tree.setColumnWidth(1, 240)
        self.findings_tree.setColumnWidth(2, 90)
        self.findings_tree.setAlternatingRowColors(True)
        self.findings_tree.setProperty("i18n_skip_items", True)
        split.addWidget(self.findings_tree)

        bottom = QSplitter(Qt.Orientation.Horizontal)
        self.recs_table = self._make_table(["Severity", "Audit Finding / Recommendation"])
        self.meta_view = QPlainTextEdit()
        self.meta_view.setReadOnly(True)
        self.meta_view.setFont(mono())
        bottom.addWidget(self.recs_table)
        bottom.addWidget(self.meta_view)
        bottom.setSizes([520, 440])
        split.addWidget(bottom)
        split.setSizes([280, 210])
        self.subtabs.addTab(split, "Overview & Audit")

    def _build_dotnet_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        self.dn_summary = QLabel("Open a .NET assembly to inspect renaming coverage and plaintext string leaks.")
        self.dn_summary.setWordWrap(True)
        lay.addWidget(self.dn_summary)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.us_table = self._make_table(["#", "Exposed Plaintext String (#US Heap)"])
        self.types_table = self._make_table(["#", "Exposed Readable Type Name"])
        split.addWidget(self.us_table)
        split.addWidget(self.types_table)
        split.setSizes([580, 380])
        lay.addWidget(split, 1)
        self.subtabs.addTab(w, ".NET Audit & Leaks")

    def _build_sections_tab(self) -> None:
        vsplit = QSplitter(Qt.Orientation.Vertical)
        hsplit = QSplitter(Qt.Orientation.Horizontal)
        self.sec_table = self._make_table(["Section", "Raw Size", "Virtual Size", "Flags", "Entropy", "Assessment"])
        self.hard_table = self._make_table(["Hardening Control", "Status", "Description"])
        hsplit.addWidget(self.sec_table)
        hsplit.addWidget(self.hard_table)
        hsplit.setSizes([560, 400])
        vsplit.addWidget(hsplit)

        self.anom_table = self._make_table(["Severity", "PE Anomaly", "Details"])
        vsplit.addWidget(self.anom_table)
        vsplit.setSizes([290, 170])
        self.subtabs.addTab(vsplit, "Sections, Hardening & Anomalies")

    def _build_capabilities_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        self.cap_tree = QTreeWidget()
        self.cap_tree.setHeaderLabels(["Capability Category", "Risk", "Matched APIs / Types"])
        self.cap_tree.setColumnWidth(0, 240)
        self.cap_tree.setColumnWidth(1, 80)
        self.cap_tree.setAlternatingRowColors(True)
        self.cap_tree.setProperty("i18n_skip_items", True)
        lay.addWidget(self.cap_tree, 1)
        self.subtabs.addTab(w, "Capabilities (APIs)")

    def _build_diff_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        bar = QHBoxLayout()
        self.diff_label = QLabel("Pick the unprotected baseline binary to compare Before vs. After protection.")
        self.diff_label.setWordWrap(True)
        bar.addWidget(self.diff_label, 1)
        b_pick = QPushButton("Pick Baseline Binary...")
        b_pick.clicked.connect(self.pick_compare)
        b_copy = QPushButton("Copy Diff")
        b_copy.clicked.connect(self.copy_diff)
        bar.addWidget(b_pick)
        bar.addWidget(b_copy)
        lay.addLayout(bar)

        split = QSplitter(Qt.Orientation.Vertical)
        self.diff_table = self._make_table(["Metric", "Before (Baseline)", "After (Current)", "Delta"])
        self.diff_changes = QPlainTextEdit()
        self.diff_changes.setReadOnly(True)
        self.diff_changes.setFont(mono())
        split.addWidget(self.diff_table)
        split.addWidget(self.diff_changes)
        split.setSizes([260, 160])
        lay.addWidget(split, 1)
        self.subtabs.addTab(w, "Before / After Diff")

    # ---------------------------------------------------------------- loading data
    def load(self, refresh: bool = False) -> None:
        rep, aud = self.wb.doc.deep_audit(refresh=refresh)
        self._report = rep
        self._audit = aud

        at_text = f"  |  Anti-Tamper: {aud.anti_tamper.status}" if aud.anti_tamper.status != "N/A" else ""
        self.summary.setText(
            f"{rep.summary_line()}  |  Score: {aud.score}/100{at_text}  |  "
            f"Entropy: {rep.overall_entropy:.2f}/8.00  |  {aud.compiler.toolchain}"
        )

        sec_spans = [(s.name, s.raw_ptr, s.raw_size) for s in self.wb.doc.img.sections]
        self.entropy_map.set_data(aud.entropy_curve, rep.file_size, sec_spans)

        self._fill_findings(rep)
        self._fill_recommendations(aud)
        self._fill_meta(rep, aud)
        self._fill_dotnet(aud)
        self._fill_sections(rep)
        self._fill_hardening(rep)
        self._fill_anomalies(aud)
        self._fill_capabilities(aud)

    def _fill_findings(self, rep) -> None:
        self.findings_tree.clear()
        if not rep.findings:
            self.findings_tree.addTopLevelItem(
                QTreeWidgetItem(["Info", "None detected", "-", "No known packer, obfuscator, or protection markers found."])
            )
            return
        high_brush = QBrush(QColor("#b8432e"))
        med_brush = QBrush(QColor("#9a6700"))
        for f in rep.findings:
            item = QTreeWidgetItem([f.category, f.name, f.confidence, f.detail])
            if f.confidence == "High" and f.category in ("Protector", "Packer", "Obfuscator", "Anti-Analysis"):
                item.setForeground(1, high_brush)
            elif f.confidence == "Medium":
                item.setForeground(1, med_brush)
            for ev in f.evidence:
                item.addChild(QTreeWidgetItem(["", "Evidence", "", ev]))
            self.findings_tree.addTopLevelItem(item)
            item.setExpanded(len(f.evidence) <= 4)

    def _fill_recommendations(self, aud) -> None:
        self.recs_table.setRowCount(0)
        colors = {"High": QColor("#b8432e"), "Medium": QColor("#9a6700"), "Low": QColor("#57606a"), "OK": QColor("#1a7f37")}
        for sev, text in aud.recommendations:
            r = self.recs_table.rowCount()
            self.recs_table.insertRow(r)
            s_it = QTableWidgetItem(sev)
            s_it.setForeground(QBrush(colors.get(sev, QColor("#57606a"))))
            self.recs_table.setItem(r, 0, s_it)
            self.recs_table.setItem(r, 1, QTableWidgetItem(text))
        self.recs_table.resizeColumnToContents(0)

    def _fill_meta(self, rep, aud) -> None:
        h = aud.hashes
        c = aud.compiler
        lines = [
            f"Toolchain:   {c.toolchain}",
            f"Linker:      {c.linker_version}   (Rich entries: {c.rich_entries})",
            f"PDB Leak:    {c.pdb_path or 'None (clean)'}",
            f"Anti-Tamper: {aud.anti_tamper.status}"
            + (f" (at 0x{aud.anti_tamper.offset:X}, {aud.anti_tamper.stored_prefix}...)" if aud.anti_tamper.offset >= 0 else ""),
            f"Overlay:     {rep.overlay_size:,} B (entropy {rep.overlay_entropy:.2f})",
            "",
            f"SHA-256:     {h.sha256}",
            f"SHA-1:       {h.sha1}",
            f"MD5:         {h.md5}",
            f"Imphash:     {h.imphash or 'N/A'}",
            f"Rich Hash:   {h.rich_hash or 'N/A'}",
        ]
        if aud.urls:
            lines += ["", f"Embedded URLs ({len(aud.urls)}):"] + [f"  {u}" for u in aud.urls[:8]]
        self.meta_view.setPlainText("\n".join(lines))

    def _fill_dotnet(self, aud) -> None:
        self.us_table.setRowCount(0)
        self.types_table.setRowCount(0)
        dn = aud.dotnet_audit
        if dn is None:
            self.dn_summary.setText("Not a managed .NET assembly (or CLI header is wrapped inside a native loader).")
            return

        attrs = ", ".join(dn.leaked_attributes) if dn.leaked_attributes else "None (scrubbed)"
        self.dn_summary.setText(
            f"Types Renamed: {dn.obfuscated_types}/{dn.total_types} ({dn.type_rename_pct:.0f}%)  |  "
            f"Methods Renamed: {dn.obfuscated_methods}/{dn.total_methods} ({dn.method_rename_pct:.0f}%)  |  "
            f"Params Stripped: {dn.param_strip_pct:.0f}%  |  "
            f"Plaintext #US Strings: {dn.total_user_strings}  |  Leaked Attrs: {attrs}"
        )
        for i, text in enumerate(dn.exposed_user_strings, 1):
            r = self.us_table.rowCount()
            self.us_table.insertRow(r)
            self.us_table.setItem(r, 0, QTableWidgetItem(str(i)))
            self.us_table.setItem(r, 1, QTableWidgetItem(text))
        self.us_table.resizeColumnToContents(0)

        for i, tname in enumerate(dn.exposed_type_names, 1):
            r = self.types_table.rowCount()
            self.types_table.insertRow(r)
            self.types_table.setItem(r, 0, QTableWidgetItem(str(i)))
            self.types_table.setItem(r, 1, QTableWidgetItem(tname))
        self.types_table.resizeColumnToContents(0)

    def _fill_sections(self, rep) -> None:
        self.sec_table.setRowCount(0)
        warn_brush = QBrush(QColor("#b8432e"))
        for s in rep.sections:
            row = self.sec_table.rowCount()
            self.sec_table.insertRow(row)
            vals = [s.name, f"0x{s.raw_size:X}", f"0x{s.vsize:X}", s.flags, f"{s.entropy:.2f}", s.assessment]
            for c, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c in (4, 5) and (s.entropy >= 7.2 or ("W" in s.flags and "X" in s.flags)):
                    it.setForeground(warn_brush)
                self.sec_table.setItem(row, c, it)
        self.sec_table.resizeColumnsToContents()
        self.sec_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)

    def _fill_hardening(self, rep) -> None:
        self.hard_table.setRowCount(0)
        on_brush = QBrush(QColor("#1a7f37"))
        off_brush = QBrush(QColor("#6e7781"))
        for label, enabled, desc in rep.hardening:
            row = self.hard_table.rowCount()
            self.hard_table.insertRow(row)
            self.hard_table.setItem(row, 0, QTableWidgetItem(label))
            st = QTableWidgetItem("Enabled" if enabled else "Disabled")
            st.setForeground(on_brush if enabled else off_brush)
            self.hard_table.setItem(row, 1, st)
            self.hard_table.setItem(row, 2, QTableWidgetItem(desc))
        self.hard_table.resizeColumnsToContents()
        self.hard_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

    def _fill_anomalies(self, aud) -> None:
        self.anom_table.setRowCount(0)
        if not aud.anomalies:
            self.anom_table.insertRow(0)
            self.anom_table.setItem(0, 0, QTableWidgetItem("OK"))
            self.anom_table.setItem(0, 1, QTableWidgetItem("None"))
            self.anom_table.setItem(0, 2, QTableWidgetItem("No structural PE anomalies detected."))
            return
        colors = {"High": QColor("#b8432e"), "Medium": QColor("#9a6700"), "Low": QColor("#57606a")}
        for a in aud.anomalies:
            r = self.anom_table.rowCount()
            self.anom_table.insertRow(r)
            s_it = QTableWidgetItem(a.severity)
            s_it.setForeground(QBrush(colors.get(a.severity, QColor("#57606a"))))
            self.anom_table.setItem(r, 0, s_it)
            self.anom_table.setItem(r, 1, QTableWidgetItem(a.title))
            self.anom_table.setItem(r, 2, QTableWidgetItem(a.detail))
        self.anom_table.resizeColumnsToContents()
        self.anom_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

    def _fill_capabilities(self, aud) -> None:
        self.cap_tree.clear()
        if not aud.capabilities:
            self.cap_tree.addTopLevelItem(QTreeWidgetItem(["None", "-", "No sensitive API capability clusters matched."]))
            return
        for cap in aud.capabilities:
            it = QTreeWidgetItem([cap.category, cap.risk, ", ".join(cap.apis)])
            for api in cap.apis:
                it.addChild(QTreeWidgetItem(["", "", api]))
            self.cap_tree.addTopLevelItem(it)

    # ---------------------------------------------------------------- actions
    def pick_compare(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Baseline (Unprotected) PE Binary",
            str(self.wb.path.parent),
            "Programs (*.exe *.dll *.ocx *.cpl);;All files (*.*)",
        )
        if not path:
            return
        try:
            base_img = PEImage(Path(path).read_bytes())
            diff = compare_protections(base_img, self.wb.doc.img, Path(path).name, self.wb.path.name)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Compare", f"Could not compare binary:\n{exc}")
            return
        self.show_diff(diff)
        self.subtabs.setCurrentIndex(4)

    def show_diff(self, diff: ProtectionDiff) -> None:
        self._diff = diff
        self.diff_label.setText(f"Baseline: {diff.before_name}   ->   Current: {diff.after_name}")
        self.diff_table.setRowCount(0)
        for label, bef, aft, delta in diff.metrics:
            r = self.diff_table.rowCount()
            self.diff_table.insertRow(r)
            for c, val in enumerate((label, bef, aft, delta)):
                self.diff_table.setItem(r, c, QTableWidgetItem(val))
        self.diff_table.resizeColumnsToContents()
        self.diff_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        lines: list[str] = []
        if diff.added_protections:
            lines.append("Added Protections:")
            lines.extend(f"  + {p}" for p in diff.added_protections)
        if diff.removed_protections:
            if lines:
                lines.append("")
            lines.append("Removed Protections:")
            lines.extend(f"  - {p}" for p in diff.removed_protections)
        self.diff_changes.setPlainText("\n".join(lines) if lines else "No protection layer changes detected.")

    def copy_diff(self) -> None:
        if self._diff is None:
            return
        QApplication.clipboard().setText(self._diff.to_text())
        self.wb.message.emit("Protection diff copied to clipboard.")

    def copy_report(self) -> None:
        if self._report is None:
            self.load()
        QApplication.clipboard().setText(self._report.to_text(self.wb.path.name, self._audit))
        self.wb.message.emit("Full protection audit report copied to clipboard.")

    def export_report(self) -> None:
        if self._report is None:
            self.load()
        default = str(self.wb.path.with_suffix(".protections.txt"))
        path, _ = QFileDialog.getSaveFileName(self, "Export Protection Report", default, "Text files (*.txt);;All files (*.*)")
        if not path:
            return
        Path(path).write_text(self._report.to_text(self.wb.path.name, self._audit), encoding="utf-8")
        self.wb.message.emit(f"Exported protection report to {Path(path).name}.")

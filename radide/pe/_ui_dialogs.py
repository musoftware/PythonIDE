"""Dialog resource editor of the PE workbench (ui.py)."""
from __future__ import annotations

import re
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGraphicsItem, QGraphicsRectItem, QGraphicsScene,
    QGraphicsView, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter, QVBoxLayout, QWidget)
from PyQt6.QtCore import QPointF, QRectF, QTimer, Qt, pyqtSignal

from . import mfc as M, resources as R
from ._ui_common import KINDS, ROLE, _int
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ui import PeWorkbench


class ControlItem(QGraphicsRectItem):
    HANDLE = 6

    def __init__(self, canvas: "DialogCanvas", index: int):
        super().__init__()
        self.canvas = canvas
        self.index = index
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable | QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setAcceptHoverEvents(True)
        self._resizing = False
        self.sync()

    @property
    def ctrl(self) -> R.DlgControl:
        return self.canvas.dialog.controls[self.index]

    def sync(self) -> None:
        c = self.ctrl
        sx, sy = self.canvas.sx, self.canvas.sy
        self.setPos(c.x * sx, c.y * sy)
        self.setRect(0, 0, max(2, c.cx * sx), max(2, c.cy * sy))
        self.setZValue(-1 if c.kind == "GroupBox" else 1)

    def paint(self, p: QPainter, _opt, _w=None) -> None:
        c = self.ctrl
        r = self.rect()
        kind = c.kind
        p.setFont(self.canvas.font())
        p.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        text = c.caption.replace("&&", "\0").replace("&", "").replace("\0", "&")
        pal_btn, pal_win, pal_txt = QColor("#e1e1e1"), QColor("#ffffff"), QColor("#000000")
        if not c.style & R.WS_VISIBLE:
            p.setOpacity(0.45)
        if kind in ("PushButton", "DefPushButton"):
            p.setPen(QPen(QColor("#0078d7") if kind == "DefPushButton" else QColor("#adadad"),
                          2 if kind == "DefPushButton" else 1))
            p.setBrush(pal_btn)
            p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
            p.setPen(pal_txt)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        elif kind in ("CheckBox", "RadioButton"):
            box = QRectF(r.left() + 1, r.center().y() - 6, 12, 12)
            p.setPen(QColor("#333"))
            p.setBrush(pal_win)
            if kind == "RadioButton":
                p.drawEllipse(box)
            else:
                p.drawRect(box)
            p.drawText(r.adjusted(17, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        elif kind == "GroupBox":
            p.setPen(QColor("#a0a0a0"))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(r.adjusted(0.5, 7, -0.5, -0.5))
            fm = p.fontMetrics()
            w = fm.horizontalAdvance(text) + 6
            p.fillRect(QRectF(r.left() + 7, r.top(), w, 14), self.canvas.bg)
            p.setPen(QColor("#0033aa"))
            p.drawText(QRectF(r.left() + 10, r.top(), w, 14), Qt.AlignmentFlag.AlignVCenter, text)
        elif kind in ("Edit", "ListBox"):
            p.setPen(QColor("#7a7a7a"))
            p.setBrush(pal_win)
            p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
            p.setPen(QColor("#888"))
            p.drawText(r.adjusted(3, 2, -2, -2), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft,
                       text or ("Edit" if kind == "Edit" else "ListBox"))
        elif kind == "ComboBox":
            box = QRectF(r.left(), r.top(), r.width(), min(r.height(), 22))
            p.setPen(QColor("#7a7a7a"))
            p.setBrush(pal_win)
            p.drawRect(box.adjusted(0.5, 0.5, -0.5, -0.5))
            p.fillRect(QRectF(box.right() - 16, box.top() + 1, 15, box.height() - 2), pal_btn)
            p.setPen(QColor("#333"))
            p.drawText(QRectF(box.right() - 16, box.top(), 16, box.height()), Qt.AlignmentFlag.AlignCenter, "v")
        elif kind in ("Icon", "Picture"):
            p.setPen(QPen(QColor("#999"), 1, Qt.PenStyle.DashLine))
            p.setBrush(QColor("#f4f4f4"))
            p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
            p.setPen(QColor("#666"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text or kind)
        elif kind == "Label":
            p.setPen(pal_txt)
            align = {1: Qt.AlignmentFlag.AlignHCenter, 2: Qt.AlignmentFlag.AlignRight}.get(c.style & 3,
                                                                                         Qt.AlignmentFlag.AlignLeft)
            if c.style & 0x1000:
                p.setPen(QColor("#a0a0a0"))
                p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
                p.setPen(pal_txt)
            p.drawText(r, align | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, text)
        else:
            p.setPen(QPen(QColor("#6a5acd"), 1, Qt.PenStyle.DashLine))
            p.setBrush(QColor(230, 230, 250, 160))
            p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
            p.setPen(QColor("#333"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, f"{c.class_name}\n{text}" if text else c.class_name)
        p.setOpacity(1.0)
        if self.canvas.handlers_for(c.id):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#2e9e44"))
            p.drawEllipse(QRectF(r.right() - 7, r.top() + 1, 6, 6))       # "has an event handler"
        if self.isSelected():
            p.setPen(QPen(QColor("#0060c0"), 1, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(r)
            p.setBrush(QColor("#0060c0"))
            p.drawRect(QRectF(r.right() - self.HANDLE, r.bottom() - self.HANDLE, self.HANDLE, self.HANDLE))

    def _in_handle(self, pos: QPointF) -> bool:
        r = self.rect()
        return pos.x() >= r.right() - self.HANDLE - 2 and pos.y() >= r.bottom() - self.HANDLE - 2

    def hoverMoveEvent(self, e) -> None:  # noqa: N802
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if self.isSelected() and self._in_handle(e.pos())
                       else Qt.CursorShape.SizeAllCursor)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self._resizing = self.isSelected() and self._in_handle(e.pos())
        self._start = (self.ctrl.x, self.ctrl.y, self.ctrl.cx, self.ctrl.cy)
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self._resizing:
            sx, sy = self.canvas.sx, self.canvas.sy
            w = max(4, round(e.pos().x() / sx))
            h = max(4, round(e.pos().y() / sy))
            self.setRect(0, 0, w * sx, h * sy)
            return
        super().mouseMoveEvent(e)
        sx, sy = self.canvas.sx, self.canvas.sy
        self.setPos(round(self.pos().x() / sx) * sx, round(self.pos().y() / sy) * sy)   # snap to dialog units

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        super().mouseReleaseEvent(e)
        sx, sy = self.canvas.sx, self.canvas.sy
        if self._resizing:
            new = (self._start[0], self._start[1], round(self.rect().width() / sx), round(self.rect().height() / sy))
        else:
            new = (round(self.pos().x() / sx), round(self.pos().y() / sy), self._start[2], self._start[3])
        self._resizing = False
        if new != self._start:
            self.canvas.geometry_changed(self.index, *new)

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802
        self.canvas.controlActivated.emit(self.index)


class DialogCanvas(QGraphicsView):
    """Shows a DIALOG / DIALOGEX template at its real size (dialog units -> pixels)."""
    selectionChangedTo = pyqtSignal(int)          # control index, -1 = the dialog
    controlActivated = pyqtSignal(int)            # double-click
    geometryEdited = pyqtSignal(int, int, int, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("i18n_skip", True)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        self.setBackgroundBrush(QColor("#808080"))
        self.dialog: R.Dialog | None = None
        self.items_: list[ControlItem] = []
        self.sx = self.sy = 1.5
        self.bg = QColor("#f0f0f0")
        self.handler_ids: set[int] = set()
        self.frame = None
        self.scene_.selectionChanged.connect(self._sel)

    def handlers_for(self, cid: int) -> bool:
        return cid in self.handler_ids

    def changeEvent(self, e) -> None:  # noqa: N802 - the user's dialog stays left-to-right in an Arabic IDE
        super().changeEvent(e)
        from PyQt6.QtCore import QEvent
        if e.type() == QEvent.Type.LayoutDirectionChange and self.layoutDirection() != Qt.LayoutDirection.LeftToRight:
            QTimer.singleShot(0, self._force_ltr)

    def _force_ltr(self) -> None:
        try:
            self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self.viewport().setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self.viewport().update()
        except RuntimeError:
            pass

    def set_dialog(self, d: R.Dialog, keep_selection: bool = True) -> None:
        sel = self.selected_index() if keep_selection else -1
        self.dialog = d
        bx, by = d.base_units()
        self.sx, self.sy = bx / 4.0, by / 8.0
        f = QFont(d.font_name if d.font_name and "shell dlg" not in d.font_name.lower() else "Segoe UI")
        f.setPixelSize(max(9, int(round(d.font_size * 96 / 72))) if d.font_size else 12)
        self.setFont(f)
        self.scene_.blockSignals(True)
        self.scene_.clear()
        self.items_ = []
        w, h = d.cx * self.sx, d.cy * self.sy
        title_h = 24 if d.style & R.WS_CAPTION == R.WS_CAPTION else 0
        frame = self.scene_.addRect(QRectF(-4, -4 - title_h, w + 8, h + 8 + title_h), QPen(QColor("#555")),
                                    QBrush(QColor("#3a6ea5") if title_h else self.bg))
        frame.setZValue(-10)
        client = self.scene_.addRect(QRectF(0, 0, w, h), QPen(Qt.PenStyle.NoPen), QBrush(self.bg))
        client.setZValue(-5)
        if title_h:
            t = self.scene_.addSimpleText(d.title or "")
            t.setBrush(QColor("white"))
            t.setFont(self.font())
            t.setPos(4, -title_h + 4)
            t.setZValue(-4)
        self.frame = client
        for i in range(len(d.controls)):
            it = ControlItem(self, i)
            self.scene_.addItem(it)
            self.items_.append(it)
        self.scene_.setSceneRect(QRectF(-30, -30 - title_h, w + 60, h + 60 + title_h))
        self.scene_.blockSignals(False)
        if 0 <= sel < len(self.items_):
            self.items_[sel].setSelected(True)

    def selected_index(self) -> int:
        for it in self.items_:
            try:
                if it.isSelected():
                    return it.index
            except RuntimeError:
                return -1
        return -1

    def select(self, index: int) -> None:
        self.scene_.clearSelection()
        if 0 <= index < len(self.items_):
            self.items_[index].setSelected(True)
            self.centerOn(self.items_[index])

    def _sel(self) -> None:
        self.selectionChangedTo.emit(self.selected_index())

    def geometry_changed(self, index, x, y, cx, cy) -> None:
        self.geometryEdited.emit(index, x, y, cx, cy)


class DialogEditor(QWidget):
    """Designer + toolbox + properties + MFC events of one dialog resource."""

    def __init__(self, wb: "PeWorkbench"):
        super().__init__()
        self.wb = wb
        self.entry: R.ResEntry | None = None
        self.d: R.Dialog | None = None
        self._loading = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        split = QSplitter()
        lay.addWidget(split)
        # toolbox
        tb = QWidget()
        tl = QVBoxLayout(tb)
        tl.setContentsMargins(2, 2, 2, 2)
        tl.addWidget(QLabel("Toolbox"))
        self.toolbox = QListWidget()
        for k in KINDS:
            it = QListWidgetItem(k[0])
            it.setData(ROLE, k[0])
            self.toolbox.addItem(it)
        self.toolbox.itemDoubleClicked.connect(lambda it: self.add_control(it.data(ROLE)))
        tl.addWidget(self.toolbox)
        b = QPushButton("Add Control")
        b.clicked.connect(lambda: self.add_control(self.toolbox.currentItem().data(ROLE) if self.toolbox.currentItem()
                                                   else "PushButton"))
        tl.addWidget(b)
        self.del_btn = QPushButton("Delete Control")
        self.del_btn.clicked.connect(self.delete_control)
        tl.addWidget(self.del_btn)
        self.test_btn = QPushButton("Preview (Windows)")
        self.test_btn.setToolTip("Show this dialog template with Windows itself (custom classes may not show).")
        self.test_btn.clicked.connect(self.preview)
        tl.addWidget(self.test_btn)
        split.addWidget(tb)
        self.canvas = DialogCanvas()
        self.canvas.selectionChangedTo.connect(self._selected)
        self.canvas.controlActivated.connect(self._activated)
        self.canvas.geometryEdited.connect(self._geometry)
        split.addWidget(self.canvas)
        # properties + events
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(2, 2, 2, 2)
        self.prop_title = QLabel("Dialog")
        self.prop_title.setStyleSheet("font-weight: bold")
        rl.addWidget(self.prop_title)
        form = QFormLayout()
        self.f_text = QLineEdit()
        self.f_id = QLineEdit()
        self.f_class = QLineEdit()
        self.f_x, self.f_y, self.f_cx, self.f_cy = (QSpinBox() for _ in range(4))
        for s in (self.f_x, self.f_y, self.f_cx, self.f_cy):
            s.setRange(-32768, 32767)
        self.f_style = QLineEdit()
        self.f_exstyle = QLineEdit()
        self.f_font = QLineEdit()
        self.f_visible = QCheckBox("Visible")
        self.f_disabled = QCheckBox("Disabled")
        self.f_tabstop = QCheckBox("Tab stop")
        self.f_group = QCheckBox("Group")
        form.addRow("Caption:", self.f_text)
        form.addRow("ID:", self.f_id)
        form.addRow("Class:", self.f_class)
        form.addRow("X:", self.f_x)
        form.addRow("Y:", self.f_y)
        form.addRow("Width:", self.f_cx)
        form.addRow("Height:", self.f_cy)
        form.addRow("Style:", self.f_style)
        form.addRow("Ex style:", self.f_exstyle)
        form.addRow("Font:", self.f_font)
        flags = QHBoxLayout()
        for c in (self.f_visible, self.f_disabled, self.f_tabstop, self.f_group):
            flags.addWidget(c)
        form.addRow(flags)
        rl.addLayout(form)
        self.apply_btn = QPushButton("Apply Properties")
        self.apply_btn.clicked.connect(self.apply_props)
        rl.addWidget(self.apply_btn)
        for w in (self.f_text, self.f_id, self.f_class, self.f_style, self.f_exstyle, self.f_font):
            w.returnPressed.connect(self.apply_props)
        for s in (self.f_x, self.f_y, self.f_cx, self.f_cy):
            s.editingFinished.connect(self.apply_props)
        for c in (self.f_visible, self.f_disabled, self.f_tabstop, self.f_group):
            c.toggled.connect(lambda _v: not self._loading and self.apply_props())
        rl.addWidget(QLabel("MFC event handlers (double-click: show code)"))
        self.owner = QComboBox()
        self.owner.setToolTip("The MFC class whose message map handles this dialog")
        self.owner.currentIndexChanged.connect(lambda _i: not self._loading and self._refresh_events())
        rl.addWidget(self.owner)
        self.events = QListWidget()
        self.events.itemDoubleClicked.connect(self._event_activated)
        rl.addWidget(self.events, 1)
        eb = QHBoxLayout()
        self.ev_show = QPushButton("Show Code")
        self.ev_show.clicked.connect(lambda: self._event_activated(self.events.currentItem()))
        self.ev_retarget = QPushButton("Retarget...")
        self.ev_retarget.clicked.connect(self._event_retarget)
        eb.addWidget(self.ev_show)
        eb.addWidget(self.ev_retarget)
        rl.addLayout(eb)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(right)
        split.addWidget(scroll)
        split.setSizes([120, 600, 300])

    # ---------------------------------------------------------------- load
    def load(self, entry: R.ResEntry) -> None:
        self.entry = entry
        self.d = R.parse_dialog(entry.data)
        self._loading = True
        maps = self.wb.maps()
        self.owner.clear()
        self.owner.addItem("(no MFC class)", 0)
        for m in maps:
            if m.entries:
                self.owner.addItem(m.label, m.va)
        guess = M.guess_dialog_owner(maps, {c.id for c in self.d.controls})
        if guess is not None:
            self.owner.setCurrentIndex(max(0, self.owner.findData(guess.va)))
        self._loading = False
        self._refresh_handler_ids()
        self.canvas.set_dialog(self.d, keep_selection=False)
        self._selected(-1)

    def owner_map(self) -> M.MsgMap | None:
        va = self.owner.currentData()
        return next((m for m in self.wb.maps() if m.va == va), None) if va else None

    def _refresh_handler_ids(self) -> None:
        own = self.owner_map()
        ids = set()
        if own is not None:
            for m in M.chain(self.wb.maps(), own):
                ids |= m.control_ids()
        self.canvas.handler_ids = ids

    def commit(self, desc: str = "") -> None:
        if self.entry is None:
            return
        self.wb.doc.set_dialog(self.entry.name, self.entry.lang, self.d)
        self.entry = self.wb.doc.get(R.RT_DIALOG, self.entry.name, self.entry.lang)
        self.canvas.set_dialog(self.d)
        self.wb.after_edit(desc or "Dialog edited")

    # ---------------------------------------------------------------- selection / properties
    def selected(self) -> R.DlgControl | None:
        i = self.canvas.selected_index()
        return self.d.controls[i] if self.d is not None and 0 <= i < len(self.d.controls) else None

    def _selected(self, index: int) -> None:
        if self.d is None:
            return
        self._loading = True
        c = self.d.controls[index] if 0 <= index < len(self.d.controls) else None
        is_ctrl = c is not None
        for w in (self.f_id, self.f_class, self.f_tabstop, self.f_group):
            w.setEnabled(is_ctrl)
        self.f_font.setEnabled(not is_ctrl)
        self.del_btn.setEnabled(is_ctrl)
        if c is not None:
            self.prop_title.setText(f"{c.kind}  ({c.class_name})")
            self.f_text.setText(c.caption if not isinstance(c.text, int) else f"#{c.text}")
            self.f_id.setText(str(c.id))
            self.f_class.setText(c.class_name)
            vals = (c.x, c.y, c.cx, c.cy)
            style, ex = c.style, c.exstyle
            self.f_tabstop.setChecked(bool(style & R.WS_TABSTOP))
            self.f_group.setChecked(bool(style & R.WS_GROUP))
        else:
            d = self.d
            self.prop_title.setText("Dialog" + (" (DIALOGEX)" if d.extended else " (DIALOG)"))
            self.f_text.setText(d.title)
            self.f_id.setText(R.name_label(self.entry.name) if self.entry else "")
            self.f_class.setText("")
            vals = (d.x, d.y, d.cx, d.cy)
            style, ex = d.style, d.exstyle
            self.f_font.setText(f"{d.font_size}, {d.font_name}" if d.has_font else "")
        for s, v in zip((self.f_x, self.f_y, self.f_cx, self.f_cy), vals):
            s.setValue(v)
        self.f_style.setText(f"0x{style:08X}")
        self.f_exstyle.setText(f"0x{ex:08X}")
        self.f_visible.setChecked(bool(style & R.WS_VISIBLE))
        self.f_disabled.setChecked(bool(style & R.WS_DISABLED))
        self._loading = False
        self._refresh_events()

    def apply_props(self) -> None:
        if self._loading or self.d is None:
            return
        c = self.selected()
        try:
            style = _int(self.f_style.text())
            ex = _int(self.f_exstyle.text())
        except ValueError:
            QMessageBox.warning(self, "Dialog", "Style values must be numbers (for example 0x50010000).")
            return
        for bit, box in ((R.WS_VISIBLE, self.f_visible), (R.WS_DISABLED, self.f_disabled)):
            style = (style | bit) if box.isChecked() else (style & ~bit)
        geo = (self.f_x.value(), self.f_y.value(), self.f_cx.value(), self.f_cy.value())
        if c is not None:
            for bit, box in ((R.WS_TABSTOP, self.f_tabstop), (R.WS_GROUP, self.f_group)):
                style = (style | bit) if box.isChecked() else (style & ~bit)
            try:
                cid = _int(self.f_id.text())
            except ValueError:
                QMessageBox.warning(self, "Dialog", "The control ID must be a number.")
                return
            text = self.f_text.text()
            new_text = int(text[1:]) if re.fullmatch(r"#\d+", text) else text
            cls = self.f_class.text().strip() or c.cls
            if isinstance(cls, str) and cls.upper() in R.ATOM_OF:
                cls = R.ATOM_OF[cls.upper()]
            new = (new_text, cid, cls, style, ex, *geo)
            old = (c.text, c.id, c.cls, c.style, c.exstyle, c.x, c.y, c.cx, c.cy)
            if new == old:
                return
            c.text, c.id, c.cls, c.style, c.exstyle, c.x, c.y, c.cx, c.cy = new
            self.commit(f"Control {cid} changed")
        else:
            d = self.d
            font = self.f_font.text().strip()
            old = (d.title, d.style, d.exstyle, d.x, d.y, d.cx, d.cy, d.font_size, d.font_name)
            d.title = self.f_text.text()
            d.style, d.exstyle = style, ex
            d.x, d.y, d.cx, d.cy = geo
            if font:
                size, _, name = font.partition(",")
                try:
                    d.font_size = int(size)
                    d.font_name = name.strip() or d.font_name or "MS Shell Dlg"
                    d.style |= R.DS_SETFONT
                except ValueError:
                    pass
            if old != (d.title, d.style, d.exstyle, d.x, d.y, d.cx, d.cy, d.font_size, d.font_name):
                self.commit("Dialog properties changed")

    def _geometry(self, index, x, y, cx, cy) -> None:
        c = self.d.controls[index]
        c.x, c.y, c.cx, c.cy = x, y, cx, cy
        self.commit(f"Control {c.id} moved / resized")
        self.canvas.select(index)

    def add_control(self, kind: str) -> None:
        if self.d is None:
            return
        k = next((k for k in KINDS if k[0] == kind), KINDS[0])
        used = {c.id for c in self.d.controls}
        cid = max([c.id for c in self.d.controls if 1000 <= c.id < 0xFFFF] + [999]) + 1
        while cid in used:
            cid += 1
        if k[0] in ("Label", "GroupBox", "Picture"):
            cid = -1 if k[0] != "Label" else cid
        self.d.controls.append(R.DlgControl(k[1], k[5], cid, k[2], 0, 7, 7, k[3], k[4]))
        self.commit(f"{kind} added")
        self.canvas.select(len(self.d.controls) - 1)

    def delete_control(self) -> None:
        i = self.canvas.selected_index()
        if self.d is None or i < 0:
            return
        c = self.d.controls.pop(i)
        self.commit(f"Control {c.id} deleted")

    # ---------------------------------------------------------------- events
    def _refresh_events(self) -> None:
        self._refresh_handler_ids()
        self.events.clear()
        own = self.owner_map()
        c = self.selected()
        an = self.wb.analysis_if_ready()
        if own is None:
            self.events.addItem("No MFC message map is linked to this dialog.")
            return
        if c is not None:
            hs = M.handlers_for_control(self.wb.maps(), c.id, own)
        else:
            hs = [(m, e) for m in M.chain(self.wb.maps(), own) for e in m.entries if e.msg != M.WM_COMMAND
                  and e.msg != M.WM_NOTIFY]
        for m, e in hs:
            name = an.name_of(e.pfn) if an is not None else f"sub_{e.pfn:X}"
            it = QListWidgetItem(f"{e.event_text(c.kind if c else '')}  ->  {name}  [{m.label}]")
            it.setData(ROLE, (m.va, e.index))
            self.events.addItem(it)
        if not hs:
            self.events.addItem("(no handler)" if c is not None else "(no window-message handlers)")

    def _event_of(self, item):
        if item is None or item.data(ROLE) is None:
            return None, None
        mva, idx = item.data(ROLE)
        m = next((m for m in self.wb.maps() if m.va == mva), None)
        return (m, m.entries[idx]) if m is not None and idx < len(m.entries) else (None, None)

    def _activated(self, index: int) -> None:
        """Double-click on a control: its handler's code (like VB's code view)."""
        self.canvas.select(index)
        self._refresh_events()
        if self.events.count() and self.events.item(0).data(ROLE) is not None:
            self._event_activated(self.events.item(0))
        else:
            self.wb.message.emit("This control has no MFC event handler.")

    def _event_activated(self, item) -> None:
        m, e = self._event_of(item)
        if e is not None:
            self.wb.show_code(e.pfn)

    def _event_retarget(self) -> None:
        m, e = self._event_of(self.events.currentItem())
        if e is not None:
            self.wb.retarget_dialog(e)

    def preview(self) -> None:
        """Show the template with Windows itself (CreateDialogIndirectParam) - read-only preview."""
        import sys
        if sys.platform != "win32" or self.d is None:
            QMessageBox.information(self, "Preview", "The Windows preview needs Windows.")
            return
        import ctypes
        from ctypes import wintypes
        d = R.parse_dialog(R.build_dialog(self.d))
        d.menu = None                                    # the menu resource lives in the edited program
        d.wclass = None
        for c in d.controls:
            if isinstance(c.text, int):
                c.text = ""
        tmpl = R.build_dialog(d)
        buf = ctypes.create_string_buffer(tmpl, len(tmpl) + 16)
        user32 = ctypes.windll.user32
        proto = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        def proc(h, msg, wp, lp):
            if msg == 0x0111 and (wp & 0xFFFF) in (1, 2) or msg == 0x0010:
                user32.DestroyWindow(h)
                return 1
            return 1 if msg == 0x0110 else 0
        self._preview_proc = proto(proc)
        user32.CreateDialogIndirectParamW.restype = wintypes.HWND
        user32.CreateDialogIndirectParamW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p, wintypes.HWND, proto,
                                                      wintypes.LPARAM]
        h = user32.CreateDialogIndirectParamW(None, buf, None, self._preview_proc, 0)
        if not h:
            QMessageBox.information(self, "Preview", "Windows could not create this dialog (it may use window "
                                    "classes that only the program registers).")
            return
        user32.ShowWindow(h, 5)

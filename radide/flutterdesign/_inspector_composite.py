"""List, gradient, border and composite property editors (inspector.py)."""
from __future__ import annotations

import math
from PyQt6.QtGui import QColor, QLinearGradient, QPainter
from PyQt6.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox, QToolButton,
    QVBoxLayout, QWidget)
from PyQt6.QtCore import QRectF, Qt

from . import datawidgets as DW, model as M
from ._inspector_editors import AlignmentEd, AxisAlignEd, BoolEd, COMPOSITES, COMPOSITE_TITLES, ChoiceEd, ColorEd, Ed, EdgeInsetsEd, IconEd, ImageSrcEd, NumberEd, PairEd, RadiusEd, StringEd, TextEd, _clean, _hbox, _num_text, google_fonts, qcolor_of
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._inspector_editors import EdCtx


class FontEd(Ed):
    """Google font family (editable list)."""

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.combo = QComboBox()
        self.combo.setEditable(True)
        self.combo.addItem("")
        self.combo.addItems(google_fonts())
        self.combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo.lineEdit().setPlaceholderText("Google font (e.g. Poppins)")
        self.combo.setMaxVisibleItems(20)
        self.combo.setProperty("i18n_skip_items", True)
        _hbox(self).addWidget(self.combo)
        self.combo.activated.connect(lambda _i: self.commit(self.combo.currentText().strip() or None))
        self.combo.lineEdit().editingFinished.connect(lambda: self.commit(self.combo.currentText().strip() or None))

    def set_value(self, v):
        super().set_value(v)
        self.combo.setCurrentText("" if v is None else str(v))


# --------------------------------------------------------------------------- lists
class _ListEd(Ed):
    """Rows of sub editors (+ add / remove)."""

    def __init__(self, ctx, parent=None, add_text="Add"):
        super().__init__(ctx, parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(2)
        self.rows_w = QWidget()
        self.rows = QVBoxLayout(self.rows_w)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(2)
        self.lay.addWidget(self.rows_w)
        bar = QHBoxLayout()
        self.add_btn = QPushButton(add_text)
        self.add_btn.clicked.connect(self._add)
        bar.addWidget(self.add_btn)
        bar.addStretch(1)
        self.lay.addLayout(bar)
        self.items: list = []

    def new_item(self):
        return {}

    def make_row(self, i: int, item) -> QWidget:
        raise NotImplementedError

    def _rebuild(self):
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for i, it in enumerate(self.items):
            self.rows.addWidget(self.make_row(i, it))

    def _add(self):
        self.items.append(self.new_item())
        self._rebuild()
        self._emit()

    def _remove(self, i):
        del self.items[i]
        self._rebuild()
        self._emit()

    def _update(self, i, key, v):
        if 0 <= i < len(self.items) and isinstance(self.items[i], dict):
            if v is None:
                self.items[i].pop(key, None)
            else:
                self.items[i][key] = v
            self._emit()

    def _emit(self):
        out = [dict(x) if isinstance(x, dict) else x for x in self.items]
        self.commit(out or None)

    def _del_btn(self, i) -> QToolButton:
        b = QToolButton()
        b.setText("x")
        b.setAutoRaise(True)
        b.setToolTip("Remove")
        b.clicked.connect(lambda: self._remove(i))
        return b

    def set_value(self, v):
        super().set_value(v)
        self.items = [dict(x) if isinstance(x, dict) else x for x in v] if isinstance(v, list) else []
        self._rebuild()


class ShadowsEd(_ListEd):
    def __init__(self, ctx, parent=None, spread=True):
        self.spread = spread
        super().__init__(ctx, parent, "Add shadow")

    def new_item(self):
        return {"color": "#33000000", "blur": 12, "offset": [0, 6]} | ({"spread": 0} if self.spread else {})

    def make_row(self, i, item):
        w = QFrame()
        w.setFrameShape(QFrame.Shape.StyledPanel)
        g = QGridLayout(w)
        g.setContentsMargins(3, 3, 3, 3)
        g.setSpacing(2)
        if M.is_code(item):
            g.addWidget(QLabel(item["$code"]), 0, 0)
            g.addWidget(self._del_btn(i), 0, 1)
            return w
        ce = ColorEd(self.ctx)
        ce.set_value(item.get("color"))
        ce.committed.connect(lambda v, i=i: self._update(i, "color", v))
        g.addWidget(ce, 0, 0, 1, 3)
        g.addWidget(self._del_btn(i), 0, 3)
        col = 0
        for key, tip in (("blur", "blur"), ("spread", "spread")):
            if key == "spread" and not self.spread:
                continue
            ne = NumberEd(self.ctx, placeholder=tip)
            ne.set_value(item.get(key))
            ne.setToolTip(tip)
            ne.committed.connect(lambda v, i=i, k=key: self._update(i, k, v))
            g.addWidget(ne, 1, col)
            col += 1
        oe = PairEd(self.ctx, labels=("x", "y"))
        oe.set_value(item.get("offset") if isinstance(item.get("offset"), list) else None)
        oe.committed.connect(lambda v, i=i: self._update(i, "offset", v))
        g.addWidget(oe, 2, 0, 1, 4)
        return w


class GradientBar(QWidget):
    def __init__(self, ed):
        super().__init__()
        self.ed = ed
        self.setFixedHeight(18)

    def paintEvent(self, _e):
        p = QPainter(self)
        r = QRectF(self.rect()).adjusted(0, 0, -1, -1)
        g = self.ed.value()
        grad = QLinearGradient(r.topLeft(), r.topRight())
        cols = (g or {}).get("colors") or []
        stops = (g or {}).get("stops") or [i / max(1, len(cols) - 1) for i in range(len(cols))]
        for s, c in zip(stops, cols):
            q = qcolor_of(c, self.ed.ctx.scheme())
            if q is not None and isinstance(s, (int, float)):
                grad.setColorAt(max(0.0, min(1.0, float(s))), q)
        p.fillRect(r, grad if cols else QColor("#EEEEEE"))
        p.setPen(QColor("#999999"))
        p.drawRect(r)


class GradientEd(Ed):
    """Type, angle (linear) / centre + radius (radial), colour stops with positions."""

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        top = QHBoxLayout()
        self.type = QComboBox()
        for t in ("(none)", "linear", "radial", "sweep"):
            self.type.addItem(t, None if t == "(none)" else t)
        self.angle = QSpinBox()
        self.angle.setRange(0, 359)
        self.angle.setSuffix(" deg")
        self.angle.setWrapping(True)
        self.angle.setToolTip("Direction: 0 = left to right, 90 = top to bottom")
        self.angle.setKeyboardTracking(False)
        self.radius = QDoubleSpinBox()
        self.radius.setRange(0.05, 5)
        self.radius.setSingleStep(0.05)
        self.radius.setPrefix("r ")
        self.radius.setKeyboardTracking(False)
        top.addWidget(self.type)
        top.addWidget(self.angle)
        top.addWidget(self.radius)
        top.addStretch(1)
        lay.addLayout(top)
        self.bar = GradientBar(self)
        lay.addWidget(self.bar)
        self.stops_w = QWidget()
        self.stops = QVBoxLayout(self.stops_w)
        self.stops.setContentsMargins(0, 0, 0, 0)
        self.stops.setSpacing(1)
        lay.addWidget(self.stops_w)
        self.add = QPushButton("Add colour")
        self.add.clicked.connect(self._add_stop)
        lay.addWidget(self.add, 0, Qt.AlignmentFlag.AlignLeft)
        self.type.activated.connect(lambda _i: self._changed(rebuild=True))
        self.angle.valueChanged.connect(lambda _v: self._changed())
        self.radius.valueChanged.connect(lambda _v: self._changed())
        self._g: dict | None = None

    @staticmethod
    def angle_of(g: dict) -> int:
        from .qtpreview import align
        bx, by = align(g.get("begin", "Alignment.centerLeft"), (-1.0, 0.0))
        ex, ey = align(g.get("end", "Alignment.centerRight"), (1.0, 0.0))
        return int(round(math.degrees(math.atan2(ey - by, ex - bx)))) % 360

    @staticmethod
    def ends_of(angle: int) -> tuple:
        a = math.radians(angle)
        x, y = math.cos(a), math.sin(a)
        k = 1 / max(abs(x), abs(y))           # onto the box edge
        x, y = round(x * k, 2), round(y * k, 2)
        names = {(-1, -1): "topLeft", (0, -1): "topCenter", (1, -1): "topRight", (-1, 0): "centerLeft",
                 (0, 0): "center", (1, 0): "centerRight", (-1, 1): "bottomLeft", (0, 1): "bottomCenter",
                 (1, 1): "bottomRight"}

        def al(px, py):
            n = names.get((px, py))
            return f"Alignment.{n}" if n else {"x": _clean(px), "y": _clean(py)}
        return al(-x, -y), al(x, y)

    def _add_stop(self):
        g = dict(self._g or {"type": "linear", "colors": [], "begin": "Alignment.centerLeft",
                             "end": "Alignment.centerRight"})
        cols = list(g.get("colors") or [])
        cols.append(cols[-1] if cols else "#FF8F94FB")
        if len(cols) == 1:
            cols.append("#FF4E54C8")
        g["colors"] = cols
        if g.get("stops"):
            g["stops"] = [round(i / (len(cols) - 1), 2) for i in range(len(cols))]
        self._g = g
        self._rebuild_stops()
        self._emit()

    def _rebuild_stops(self):
        while self.stops.count():
            w = self.stops.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        g = self._g or {}
        cols = g.get("colors") or []
        stops = g.get("stops") or []
        for i, c in enumerate(cols):
            row = QWidget()
            h = _hbox(row)
            ce = ColorEd(self.ctx)
            ce.set_value(c)
            ce.committed.connect(lambda v, i=i: self._set_color(i, v))
            sp = QDoubleSpinBox()
            sp.setRange(0, 1)
            sp.setSingleStep(0.05)
            sp.setDecimals(2)
            sp.setToolTip("stop (0..1) - leave all at automatic by removing stops")
            sp.setKeyboardTracking(False)
            sp.setValue(float(stops[i]) if i < len(stops) and isinstance(stops[i], (int, float))
                        else i / max(1, len(cols) - 1))
            sp.valueChanged.connect(lambda v, i=i: self._set_stop(i, v))
            rm = QToolButton()
            rm.setText("x")
            rm.setAutoRaise(True)
            rm.clicked.connect(lambda _c=False, i=i: self._remove(i))
            h.addWidget(ce, 1)
            h.addWidget(sp)
            h.addWidget(rm)
            self.stops.addWidget(row)
        self.bar.update()

    def _set_color(self, i, v):
        g = dict(self._g or {})
        cols = list(g.get("colors") or [])
        if i < len(cols) and v is not None:
            cols[i] = v
            g["colors"] = cols
            self._g = g
            self._emit()

    def _set_stop(self, i, v):
        g = dict(self._g or {})
        cols = g.get("colors") or []
        stops = list(g.get("stops") or [round(k / max(1, len(cols) - 1), 2) for k in range(len(cols))])
        if i < len(stops):
            stops[i] = round(v, 2)
            g["stops"] = stops
            self._g = g
            self._emit()

    def _remove(self, i):
        g = dict(self._g or {})
        cols = list(g.get("colors") or [])
        if i < len(cols):
            del cols[i]
            g["colors"] = cols
            if g.get("stops") and i < len(g["stops"]):
                st = list(g["stops"])
                del st[i]
                g["stops"] = st
            self._g = g if cols else None
            self._rebuild_stops()
            self._emit()

    def _changed(self, rebuild=False):
        if getattr(self, "_loading", False):
            return
        t = self.type.currentData()
        if t is None:
            self._g = None
        else:
            g = dict(self._g or {"colors": ["#FF8F94FB", "#FF4E54C8"]})
            g["type"] = t
            if t == "linear":
                g.pop("center", None)
                g.pop("radius", None)
                g["begin"], g["end"] = self.ends_of(self.angle.value())
            else:
                g.pop("begin", None)
                g.pop("end", None)
                g.setdefault("center", "Alignment.center")
                if t == "radial":
                    g["radius"] = _clean(self.radius.value())
            self._g = g
        self._show()
        if rebuild:
            self._rebuild_stops()
        self._emit()

    def _show(self):
        t = self.type.currentData()
        self.angle.setVisible(t == "linear")
        self.radius.setVisible(t == "radial")
        self.stops_w.setVisible(t is not None)
        self.add.setVisible(t is not None)
        self.bar.setVisible(t is not None)

    def _emit(self):
        self.bar.update()
        self.commit(dict(self._g) if self._g else None)

    def value(self):
        return self._g

    def set_value(self, v):
        super().set_value(v)
        self._loading = True
        self._g = dict(v) if isinstance(v, dict) and not M.is_code(v) else None
        g = self._g or {}
        i = self.type.findData(g.get("type", "linear")) if self._g else 0
        self.type.setCurrentIndex(max(0, i))
        self.angle.setValue(self.angle_of(g) if g else 0)
        self.radius.setValue(float(g.get("radius", 0.5)) if isinstance(g.get("radius"), (int, float)) else 0.5)
        self._show()
        self._rebuild_stops()
        self._loading = False


class BorderEd(Ed):
    """Border.all(color, width) or per side (top / right / bottom / left)."""

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.mode = QComboBox()
        for k, t in (("none", "(none)"), ("all", "all sides"), ("sides", "per side")):
            self.mode.addItem(t, k)
        lay.addWidget(self.mode)
        self.parts: dict[str, CompositeEd] = {}
        for k in ("all", "top", "right", "bottom", "left"):
            ed = CompositeEd(ctx, "side", title=k if k != "all" else "", flat=True)
            ed.committed.connect(lambda v, k=k: self._part(k, v))
            self.parts[k] = ed
            lay.addWidget(ed)
        self.mode.activated.connect(lambda _i: self._mode())
        self._b: dict | None = None
        self._show()

    def _show(self):
        m = self.mode.currentData()
        for k, ed in self.parts.items():
            ed.setVisible((m == "all" and k == "all") or (m == "sides" and k != "all"))

    def _mode(self):
        m = self.mode.currentData()
        if m == "none":
            self._b = None
        elif m == "all":
            self._b = {"color": "#FFE0E0E0", "width": 1}
        else:
            self._b = {"bottom": {"color": "#FFE0E0E0", "width": 1}}
        self.set_value(self._b)
        self._v = object()
        self.commit(self._b)

    def _part(self, k, v):
        if k == "all":
            self._b = v
        else:
            b = {kk: vv for kk, vv in (self._b or {}).items() if kk in ("top", "right", "bottom", "left")}
            if v:
                b[k] = v
            else:
                b.pop(k, None)
            self._b = b or None
        self.commit(dict(self._b) if self._b else None)

    def set_value(self, v):
        super().set_value(v)
        self._b = dict(v) if isinstance(v, dict) and not M.is_code(v) else None
        b = self._b or {}
        sides = any(k in b for k in ("top", "right", "bottom", "left"))
        self.mode.setCurrentIndex(0 if not self._b else (2 if sides else 1))
        self.parts["all"].set_value(b if self._b and not sides else None)
        for k in ("top", "right", "bottom", "left"):
            self.parts[k].set_value(b.get(k) if sides else None)
        self._show()


class NavItemsEd(_ListEd):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent, "Add item")

    def new_item(self):
        return {"icon": "Icons.circle", "label": f"Item {len(self.items) + 1}"}

    def make_row(self, i, item):
        w = QWidget()
        h = _hbox(w)
        if M.is_code(item):
            h.addWidget(QLabel(item["$code"]), 1)
            h.addWidget(self._del_btn(i))
            return w
        ie = IconEd(self.ctx)
        ie.set_value(item.get("icon"))
        ie.committed.connect(lambda v, i=i: self._update(i, "icon", v))
        le = StringEd(self.ctx, placeholder="label")
        le.set_value(item.get("label"))
        le.committed.connect(lambda v, i=i: self._update(i, "label", v))
        h.addWidget(ie, 1)
        h.addWidget(le, 1)
        h.addWidget(self._del_btn(i))
        return w


class TextSpansEd(_ListEd):
    """Text.rich / RichText spans: text + its own TextStyle per row (a $code span is shown read-only)."""

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent, "Add span")

    def new_item(self):
        return {"text": f"span {len(self.items) + 1} "}

    def make_row(self, i, item):
        w = QFrame()
        w.setFrameShape(QFrame.Shape.StyledPanel)
        g = QGridLayout(w)
        g.setContentsMargins(3, 3, 3, 3)
        g.setSpacing(2)
        if M.is_code(item):
            lab = QLabel(item["$code"])
            lab.setProperty("i18n_skip", True)
            g.addWidget(lab, 0, 0)
            g.addWidget(self._del_btn(i), 0, 1)
            return w
        te = StringEd(self.ctx, placeholder="text", empty_is_none=False)
        te.set_value(item.get("text"))
        te.committed.connect(lambda v, i=i: self._update(i, "text", v))
        g.addWidget(te, 0, 0)
        g.addWidget(self._del_btn(i), 0, 1)
        se = CompositeEd(self.ctx, "text_style", title="style")
        se.set_value(item.get("style"))
        se.committed.connect(lambda v, i=i: self._update(i, "style", v))
        g.addWidget(se, 1, 0, 1, 2)
        return w


class ValidatorsEd(_ListEd):
    """TextFormField validator rules (lib/radform.dart): rule, value (length / pattern), message."""

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent, "Add rule")

    def new_item(self):
        return {"rule": "required"}

    def make_row(self, i, item):
        w = QFrame()
        w.setFrameShape(QFrame.Shape.StyledPanel)
        g = QGridLayout(w)
        g.setContentsMargins(3, 3, 3, 3)
        g.setSpacing(2)
        if M.is_code(item):
            g.addWidget(QLabel(item["$code"]), 0, 0)
            g.addWidget(self._del_btn(i), 0, 1)
            return w
        rule = QComboBox()
        for r in M.VALIDATOR_RULES:
            rule.addItem(r, r)
        rule.setCurrentIndex(max(0, rule.findData(item.get("rule"))))
        rule.activated.connect(lambda k, i=i, cb=rule: self._set_rule(i, cb.itemData(k)))
        g.addWidget(rule, 0, 0)
        g.addWidget(self._del_btn(i), 0, 2)
        r = item.get("rule")
        if r in ("minLength", "maxLength"):
            ve = NumberEd(self.ctx, as_int=True, placeholder="length")
            ve.set_value(item.get("value"))
            ve.committed.connect(lambda v, i=i: self._update(i, "value", v))
            g.addWidget(ve, 0, 1)
        elif r == "regex":
            ve = StringEd(self.ctx, placeholder="pattern (whole text)")
            ve.set_value(item.get("value"))
            ve.committed.connect(lambda v, i=i: self._update(i, "value", v))
            g.addWidget(ve, 0, 1)
        me = StringEd(self.ctx, placeholder="message (default: " +
                      DW.RULE_DEFAULTS.get(r or "required", "").replace("{n}", "n") + ")")
        me.set_value(item.get("message"))
        me.committed.connect(lambda v, i=i: self._update(i, "message", v))
        g.addWidget(me, 1, 0, 1, 3)
        return w

    def _set_rule(self, i, rule):
        if 0 <= i < len(self.items) and isinstance(self.items[i], dict) and self.items[i].get("rule") != rule:
            it = {"rule": rule}
            if self.items[i].get("message"):
                it["message"] = self.items[i]["message"]
            if rule in ("minLength", "maxLength"):
                it["value"] = 8
            elif rule == "regex":
                it["value"] = "^[0-9]+$"
            self.items[i] = it
            self._rebuild()
            self._emit()


class StringListEd(Ed):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("One; Two; Three")
        _hbox(self).addWidget(self.edit)
        self.edit.editingFinished.connect(
            lambda: self.commit([s.strip() for s in self.edit.text().split(";") if s.strip()] or None))

    def set_value(self, v):
        super().set_value(v)
        self.edit.setText("; ".join(str(x) for x in v) if isinstance(v, list) else "")


class CodeEd(Ed):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.edit = QPlainTextEdit()
        self.edit.setFixedHeight(60)
        f = self.edit.font()
        f.setFamily("Consolas")
        self.edit.setFont(f)
        self.edit.setTabChangesFocus(True)
        _hbox(self).addWidget(self.edit)
        self.edit.installEventFilter(self)

    def eventFilter(self, obj, ev):
        from PyQt6.QtCore import QEvent
        if ev.type() == QEvent.Type.FocusOut:
            self.commit(self.edit.toPlainText() or None)
        return False

    def set_value(self, v):
        super().set_value(v)
        if self.edit.toPlainText() != (v or ""):
            self.edit.setPlainText("" if v is None else str(v))


class CompositeEd(Ed):
    """A JSON object of sub-properties (BoxDecoration, TextStyle, InputDecoration ...), collapsible."""

    def __init__(self, ctx, kind: str, parent=None, title: str | None = None, flat=False):
        super().__init__(ctx, parent)
        self.kind = kind
        self.fields = COMPOSITES[kind]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self.head = QToolButton()
        self.head.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.head.setCheckable(True)
        self.head.setAutoRaise(True)
        self.head.setArrowType(Qt.ArrowType.RightArrow)
        self.head.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.head.toggled.connect(self._toggle)
        self.title = title if title is not None else COMPOSITE_TITLES.get(kind, kind)
        lay.addWidget(self.head)
        self.body = QFrame()
        self.body.setFrameShape(QFrame.Shape.StyledPanel if not flat else QFrame.Shape.NoFrame)
        self.form = QFormLayout(self.body)
        self.form.setContentsMargins(6 if not flat else 0, 3, 3, 3)
        self.form.setSpacing(2)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        lay.addWidget(self.body)
        self.eds: dict[str, Ed] = {}
        self._d: dict = {}
        self._built = False
        if flat:
            self.head.hide()
            self._build()
            self.body.show()
        else:
            self.body.hide()
        self._update_head()

    def _build(self):
        if self._built:
            return
        self._built = True
        for key, kind in self.fields:
            ed = make_editor(kind, self.ctx)
            ed.set_value(self._d.get(key))
            ed.committed.connect(lambda v, k=key: self._sub(k, v))
            lab = QLabel(key)
            lab.setProperty("i18n_skip", True)          # Flutter parameter names stay English
            lab.setToolTip(f"{key} ({kind})")
            self.form.addRow(lab, ed)
            self.eds[key] = ed

    def _toggle(self, on):
        if on:
            self._build()
        self.body.setVisible(on)
        self.head.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)

    def _update_head(self):
        keys = [k for k, _ in self.fields if self._d.get(k) not in (None, "", [], {})]
        extra = ", ".join(keys[:4]) + (" ..." if len(keys) > 4 else "")
        self.head.setText(f"{self.title}" + (f"  ({extra})" if keys else "  (empty)"))

    def _sub(self, key, v):
        d = dict(self._d)
        if v in (None, "", [], {}):
            d.pop(key, None)
        else:
            d[key] = v
        self._d = d
        self._update_head()
        self.commit(dict(d) if d else None)

    def set_value(self, v):
        super().set_value(v)
        self._d = dict(v) if isinstance(v, dict) and not M.is_code(v) else {}
        if self._built:
            for k, ed in self.eds.items():
                ed.set_value(self._d.get(k))
        self._update_head()

    def expand(self, on=True):
        self.head.setChecked(on)


def make_editor(kind: str, ctx: EdCtx, spec: M.PropSpec | None = None, vertical: bool = False,
                key: str = "") -> Ed:
    """The editor for a property kind (catalog PropSpec.kind or a composite field kind)."""
    default = spec.default if spec is not None else None
    if kind.startswith("enum:"):
        enum = kind[5:]
        return ChoiceEd(ctx, [f"{enum}.{v}" for v in M.ENUMS.get(enum, [])], default=default)
    if kind.startswith("choice:"):
        return ChoiceEd(ctx, kind[7:].split("|"))
    if kind == "enum" and spec is not None:
        if spec.enum in ("MainAxisAlignment", "CrossAxisAlignment"):
            return AxisAlignEd(ctx, spec.enum, vertical)
        return ChoiceEd(ctx, spec.values, default=default)
    if kind == "string":
        return TextEd(ctx) if key == "data" else StringEd(ctx, empty_is_none=not (spec and spec.required))
    if kind in ("int", "double"):
        return NumberEd(ctx, as_int=kind == "int",
                        placeholder=_num_text(default) if isinstance(default, (int, float)) else "")
    if kind == "bool":
        return BoolEd(ctx, default=default)
    if kind == "color":
        return ColorEd(ctx)
    if kind == "edge_insets":
        return EdgeInsetsEd(ctx)
    if kind == "border_radius":
        return RadiusEd(ctx)
    if kind == "alignment":
        return AlignmentEd(ctx)
    if kind == "icon":
        return IconEd(ctx)
    if kind == "offset":
        return PairEd(ctx, labels=("x", "y"))
    if kind == "size":
        return PairEd(ctx, labels=("w", "h"))
    if kind == "duration":
        return NumberEd(ctx, as_int=True, placeholder="ms")
    if kind == "string_list":
        return StringListEd(ctx)
    if kind == "gradient":
        return GradientEd(ctx)
    if kind == "box_shadows":
        return ShadowsEd(ctx)
    if kind == "text_shadows":
        return ShadowsEd(ctx, spread=False)
    if kind == "border":
        return BorderEd(ctx)
    if kind == "nav_items":
        return NavItemsEd(ctx)
    if kind == "text_spans":
        return TextSpansEd(ctx)
    if kind == "validators":
        return ValidatorsEd(ctx)
    if kind == "image_src":
        return ImageSrcEd(ctx)
    if kind == "google_font":
        return FontEd(ctx)
    if kind == "physics":
        return ChoiceEd(ctx, M.ENUMS["Physics"])
    if kind in COMPOSITES:
        return CompositeEd(ctx, kind)
    return CodeEd(ctx)

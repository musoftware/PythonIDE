"""Basic property editors of the Flutter inspector (inspector.py)."""
from __future__ import annotations

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QRectF, QSize, QSortFilterProxyModel, Qt, pyqtSignal
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QListView, QMenu, QPlainTextEdit, QPushButton, QToolButton, QVBoxLayout, QWidget)
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

from . import model as M, iconfont


SCHEME_KEYS = ["primary", "onPrimary", "primaryContainer", "onPrimaryContainer", "secondary", "onSecondary",
               "secondaryContainer", "onSecondaryContainer", "tertiary", "surface", "onSurface", "onSurfaceVariant",
               "surfaceContainerLow", "surfaceContainer", "surfaceContainerHighest", "outline", "outlineVariant",
               "error", "onError", "inverseSurface"]


FLUTTER_SWATCHES = ["red", "pink", "purple", "deepPurple", "indigo", "blue", "lightBlue", "cyan", "teal", "green",
                    "lightGreen", "lime", "yellow", "amber", "orange", "deepOrange", "brown", "grey", "blueGrey"]


GOOGLE_FONTS_FALLBACK = ["Poppins", "Roboto", "Inter", "Montserrat", "Lato", "Open Sans", "Nunito", "Raleway",
                         "Rubik", "Work Sans", "DM Sans", "Manrope", "Outfit", "Playfair Display", "Merriweather",
                         "Lora", "Oswald", "Bebas Neue", "Pacifico", "Dancing Script", "Cairo", "Tajawal", "Almarai",
                         "Noto Sans", "Source Code Pro", "Fira Code", "JetBrains Mono", "Quicksand", "Ubuntu",
                         "Josefin Sans", "Comfortaa", "Lobster", "Kanit", "Mulish", "Barlow", "Plus Jakarta Sans"]


COMPOSITES: dict[str, list[tuple[str, str]]] = {
    "box_decoration": [("color", "color"), ("gradient", "gradient"), ("image", "decoration_image"),
                       ("borderRadius", "border_radius"), ("border", "border"), ("boxShadow", "box_shadows"),
                       ("shape", "enum:BoxShape")],
    "text_style": [("googleFont", "google_font"), ("fontFamily", "string"), ("fontSize", "double"),
                   ("fontWeight", "enum:FontWeight"), ("fontStyle", "enum:FontStyle"), ("color", "color"),
                   ("letterSpacing", "double"), ("wordSpacing", "double"), ("height", "double"),
                   ("decoration", "enum:TextDecoration"), ("decorationColor", "color"),
                   ("backgroundColor", "color"), ("shadows", "text_shadows")],
    "button_style": [("backgroundColor", "color"), ("foregroundColor", "color"), ("padding", "edge_insets"),
                     ("shape", "shape"), ("side", "side"), ("elevation", "double"), ("minimumSize", "size"),
                     ("textStyle", "text_style")],
    "input_decoration": [("hintText", "string"), ("labelText", "string"), ("helperText", "string"),
                         ("prefixIcon", "icon"), ("suffixIcon", "icon"), ("border", "choice:none|outline|underline"),
                         ("borderRadius", "border_radius"), ("borderColor", "color"),
                         ("focusedBorderColor", "color"), ("filled", "bool"), ("fillColor", "color"),
                         ("contentPadding", "edge_insets"), ("hintStyle", "text_style"),
                         ("labelStyle", "text_style"), ("isDense", "bool")],
    "shape": [("type", "choice:rounded|circle|stadium|beveled"), ("radius", "border_radius"), ("side", "side")],
    "side": [("color", "color"), ("width", "double")],
    "constraints": [("minWidth", "double"), ("maxWidth", "double"), ("minHeight", "double"),
                    ("maxHeight", "double")],
    "decoration_image": [("source", "choice:asset|network"), ("src", "image_src"), ("fit", "enum:BoxFit"),
                         ("alignment", "alignment"), ("opacity", "double")],
    "image": [("source", "choice:asset|network"), ("src", "image_src")],
}


COMPOSITE_TITLES = {"box_decoration": "BoxDecoration", "text_style": "TextStyle", "button_style": "ButtonStyle",
                    "input_decoration": "InputDecoration", "shape": "Shape", "side": "BorderSide",
                    "constraints": "BoxConstraints", "decoration_image": "DecorationImage", "image": "ImageProvider"}


GROUP_ORDER = ["Text", "Layout", "Style", "Behaviour", ""]


def google_fonts() -> list[str]:
    try:
        from . import fonts as FN
        names = [f.family for f in FN.builtin_catalog()]
        try:
            names = list(dict.fromkeys(list(FN.cached_families()) + names))
        except Exception:  # noqa: BLE001
            pass
        if names:
            return names
    except Exception:  # noqa: BLE001
        pass
    return list(GOOGLE_FONTS_FALLBACK)


def qcolor_of(v, scheme: dict | None = None) -> QColor | None:
    try:
        from .qtpreview import color
        from .qtpreview import color_scheme
        sch = scheme or color_scheme(None, False)

        class _C:
            pass
        c = _C()
        c.scheme = sch
        return color(v, c)
    except Exception:  # noqa: BLE001
        return None


def hex_of(c: QColor) -> str:
    return "#%02X%02X%02X%02X" % (c.alpha(), c.red(), c.green(), c.blue())


def swatch(c: QColor | None, size: int = 16) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    for y in range(0, size, 4):            # checkerboard behind transparent colours
        for x in range(0, size, 4):
            p.fillRect(x, y, 4, 4, QColor("#FFFFFF") if (x + y) // 4 % 2 == 0 else QColor("#CCCCCC"))
    if c is not None:
        p.fillRect(0, 0, size, size, c)
    else:
        p.setPen(QPen(QColor("#D32F2F"), 1.5))
        p.drawLine(1, size - 1, size - 1, 1)
    p.setPen(QColor("#80000000"))
    p.drawRect(0, 0, size - 1, size - 1)
    p.end()
    return QIcon(pm)


def _num_text(v) -> str:
    if v is None:
        return ""
    if v == "infinity":
        return "infinity"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _parse_num(text: str, as_int: bool = False):
    t = text.strip()
    if not t:
        return None
    if t.lower() in ("inf", "infinity", "double.infinity"):
        return "infinity"
    try:
        f = float(t)
    except ValueError:
        return None
    if as_int or f.is_integer():
        return int(round(f))
    return f


# =============================================================================== editors
class EdCtx:
    """What editors need from the designer."""

    def __init__(self, designer=None):
        self.designer = designer

    def folder(self):
        d = self.designer
        return d.project_folder() if d is not None and hasattr(d, "project_folder") else None

    def scheme(self):
        d = self.designer
        return d.scheme() if d is not None and hasattr(d, "scheme") else None


class Ed(QWidget):
    """Base value editor: ``set_value(v)`` (no signal) and ``committed(value)`` (None = unset)."""
    committed = pyqtSignal(object)

    def __init__(self, ctx: EdCtx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self._v = None

    def set_value(self, v) -> None:
        self._v = v

    def value(self):
        return self._v

    def commit(self, v) -> None:
        if v == self._v:
            return
        self._v = v
        self.committed.emit(v)


def _hbox(w: QWidget, margins=0, spacing=3) -> QHBoxLayout:
    lay = QHBoxLayout(w)
    lay.setContentsMargins(margins, margins, margins, margins)
    lay.setSpacing(spacing)
    return lay


class StringEd(Ed):
    def __init__(self, ctx, parent=None, placeholder="", empty_is_none=True):
        super().__init__(ctx, parent)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        self.empty_is_none = empty_is_none
        _hbox(self).addWidget(self.edit)
        self.edit.editingFinished.connect(self._done)

    def set_value(self, v):
        super().set_value(v)
        self.edit.setText("" if v is None else str(v))

    def _done(self):
        t = self.edit.text()
        self.commit(None if (t == "" and self.empty_is_none) else t)


class TextEd(Ed):
    """Multi-line text (Text.data): Ctrl+Enter or leaving the field commits."""

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.edit = QPlainTextEdit()
        self.edit.setFixedHeight(46)
        self.edit.setTabChangesFocus(True)
        _hbox(self).addWidget(self.edit)
        self.edit.installEventFilter(self)

    def eventFilter(self, obj, ev):
        from PyQt6.QtCore import QEvent
        if ev.type() == QEvent.Type.FocusOut:
            self.commit(self.edit.toPlainText())
        elif ev.type() == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and \
                ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.commit(self.edit.toPlainText())
            return True
        return False

    def set_value(self, v):
        super().set_value(v)
        if self.edit.toPlainText() != ("" if v is None else str(v)):
            self.edit.setPlainText("" if v is None else str(v))


class NumberEd(Ed):
    def __init__(self, ctx, parent=None, as_int=False, placeholder=""):
        super().__init__(ctx, parent)
        self.as_int = as_int
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        self.edit.setToolTip("A number; empty = default; 'infinity' = double.infinity")
        _hbox(self).addWidget(self.edit)
        self.edit.editingFinished.connect(lambda: self.commit(_parse_num(self.edit.text(), self.as_int)))
        self.edit.installEventFilter(self)

    def eventFilter(self, obj, ev):          # arrow keys step the value like a spin box
        from PyQt6.QtCore import QEvent
        if ev.type() == QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            v = _parse_num(self.edit.text(), self.as_int)
            v = 0 if not isinstance(v, (int, float)) else v
            step = 10 if ev.modifiers() & Qt.KeyboardModifier.ShiftModifier else (
                0.1 if ev.modifiers() & Qt.KeyboardModifier.AltModifier and not self.as_int else 1)
            v = v + (step if ev.key() == Qt.Key.Key_Up else -step)
            v = round(v, 3)
            if isinstance(v, float) and v.is_integer():
                v = int(v)
            self.edit.setText(_num_text(v))
            self.commit(v)
            return True
        return False

    def set_value(self, v):
        super().set_value(v)
        self.edit.setText(_num_text(v) if not M.is_code(v) else "")


class BoolEd(Ed):
    def __init__(self, ctx, parent=None, default=None):
        super().__init__(ctx, parent)
        self.combo = QComboBox()
        self.combo.addItem(f"(default{': ' + str(default).lower() if default is not None else ''})", None)
        self.combo.addItem("true", True)
        self.combo.addItem("false", False)
        _hbox(self).addWidget(self.combo)
        self.combo.activated.connect(lambda i: self.commit(self.combo.itemData(i)))

    def set_value(self, v):
        super().set_value(v)
        i = self.combo.findData(v) if isinstance(v, bool) else 0
        self.combo.setCurrentIndex(max(0, i))


class ChoiceEd(Ed):
    def __init__(self, ctx, values: list[str], parent=None, labels=None, default=None):
        super().__init__(ctx, parent)
        self.combo = QComboBox()
        self.combo.addItem("(default" + (f": {default.rsplit('.', 1)[-1]}" if isinstance(default, str) else "") + ")",
                           None)
        for i, v in enumerate(values):
            self.combo.addItem(labels[i] if labels else v.rsplit(".", 1)[-1], v)
            self.combo.setItemData(i + 1, v, Qt.ItemDataRole.ToolTipRole)
        _hbox(self).addWidget(self.combo)
        self.combo.activated.connect(lambda i: self.commit(self.combo.itemData(i)))

    def set_value(self, v):
        super().set_value(v)
        i = self.combo.findData(v) if v is not None else 0
        if i < 0 and isinstance(v, str):
            self.combo.addItem(v.rsplit(".", 1)[-1], v)
            i = self.combo.count() - 1
        self.combo.setCurrentIndex(max(0, i))


def _axis_glyph(enum: str, value: str, vertical: bool, size: int = 22) -> QIcon:
    """Small picture of a Main / Cross axis alignment value (bars in a box)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#9E9E9E"), 1))
    p.drawRect(1, 1, size - 3, size - 3)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#3F51B5"))
    n, bw, bl = 3, 4.0, 9.0
    inner = size - 6.0
    if enum == "MainAxisAlignment":
        total = n * bw
        gap = 1.5
        free = inner - total - gap * (n - 1)
        pos = {"start": [0], "end": [free], "center": [free / 2]}.get(value)
        if pos is not None:
            starts = [pos[0] + i * (bw + gap) for i in range(n)]
        elif value == "spaceBetween":
            starts = [i * (inner - bw) / (n - 1) for i in range(n)]
        elif value == "spaceAround":
            s = (inner - total) / n
            starts = [s / 2 + i * (bw + s) for i in range(n)]
        else:
            s = (inner - total) / (n + 1)
            starts = [s + i * (bw + s) for i in range(n)]
        for st in starts:
            r = QRectF(3 + st, 3 + (inner - bl) / 2, bw, bl) if not vertical else \
                QRectF(3 + (inner - bl) / 2, 3 + st, bl, bw)
            p.drawRect(r)
    else:
        lens = [9.0, 13.0, 6.0]
        for i, ln in enumerate(lens):
            ln = inner if value == "stretch" else ln
            off = {"start": 0, "baseline": 0, "end": inner - ln, "center": (inner - ln) / 2}.get(value, 0)
            main = 3 + 1.5 + i * (bw + 2.5)
            r = QRectF(main, 3 + off, bw, ln) if not vertical else QRectF(3 + off, main, ln, bw)
            p.drawRect(r)
    p.end()
    return QIcon(pm)


class AxisAlignEd(Ed):
    """MainAxisAlignment / CrossAxisAlignment as pictured toggle buttons (oriented like the Row / Column)."""

    def __init__(self, ctx, enum: str, vertical: bool, parent=None):
        super().__init__(ctx, parent)
        lay = _hbox(self, spacing=1)
        self.group = QButtonGroup(self)
        self.group.setExclusive(False)
        self.buttons = {}
        for v in M.ENUMS[enum]:
            b = QToolButton()
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setIcon(_axis_glyph(enum, v, vertical))
            b.setIconSize(QSize(22, 22))
            full = f"{enum}.{v}"
            b.setToolTip(full)
            b.clicked.connect(lambda checked, f=full: self.commit(f if checked else None))
            lay.addWidget(b)
            self.buttons[full] = b
        lay.addStretch(1)

    def set_value(self, v):
        super().set_value(v)
        for full, b in self.buttons.items():
            b.setChecked(full == v)

    def commit(self, v):
        for full, b in self.buttons.items():
            b.setChecked(full == v)
        super().commit(v)


class ColorEd(Ed):
    """Swatch + text (#AARRGGBB, Colors.*, scheme.*); the menu has a picker with alpha, theme and Flutter colours."""

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = _hbox(self)
        self.btn = QToolButton()
        self.btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.btn.setIconSize(QSize(16, 16))
        self.btn.clicked.connect(self._pick)
        self.btn.setToolTip("Pick a colour (with transparency); the arrow lists theme and Flutter colours")
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("#AARRGGBB / Colors.white / scheme.primary")
        self.edit.editingFinished.connect(self._typed)
        lay.addWidget(self.btn)
        lay.addWidget(self.edit, 1)
        m = QMenu(self.btn)
        m.aboutToShow.connect(lambda: self._fill_menu(m))
        self.btn.setMenu(m)

    def _fill_menu(self, m: QMenu):
        m.clear()
        m.addAction("Pick colour...", self._pick)
        m.addAction("Transparent", lambda: self._set("Colors.transparent"))
        m.addAction("Clear (default)", lambda: self._set(None))
        th = m.addMenu("Theme colour")
        sch = self.ctx.scheme() or {}
        for k in SCHEME_KEYS:
            th.addAction(swatch(sch.get(k)), k, lambda k=k: self._set(f"scheme.{k}"))
        fl = m.addMenu("Flutter colours")
        for base in ("white", "black", "black87", "black54", "black26", "white70", "white54"):
            fl.addAction(swatch(qcolor_of(f"Colors.{base}")), base, lambda b=base: self._set(f"Colors.{b}"))
        fl.addSeparator()
        for sw in FLUTTER_SWATCHES:
            sub = fl.addMenu(swatch(qcolor_of(f"Colors.{sw}")), sw)
            sub.addAction(swatch(qcolor_of(f"Colors.{sw}")), sw, lambda s=sw: self._set(f"Colors.{s}"))
            for shade in (50, 100, 200, 300, 400, 500, 600, 700, 800, 900):
                name = f"Colors.{sw}.shade{shade}"
                sub.addAction(swatch(qcolor_of(name)), f"shade{shade}", lambda n=name: self._set(n))

    def _set(self, v):
        self.set_value(v)
        self._v = object()           # force the commit
        self.commit(v)

    def _pick(self):
        cur = qcolor_of(self._v, self.ctx.scheme()) or QColor("#FF2196F3")
        c = QColorDialog.getColor(cur, self, "Colour", QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if c.isValid():
            self._set(hex_of(c))

    def _typed(self):
        t = self.edit.text().strip()
        if not t:
            self.commit(None)
            return
        v = M.normalize_color(t)
        if qcolor_of(v, self.ctx.scheme()) is None and not t.startswith(("Colors.", "scheme.", "CupertinoColors.")):
            v = {"$code": t}
        self.set_value(v)
        self._v = object()
        self.commit(v)

    def set_value(self, v):
        self._v = v
        self.btn.setIcon(swatch(qcolor_of(v, self.ctx.scheme()) if v is not None else None))
        self.edit.setText("" if v is None else (v["$code"] if M.is_code(v) else str(v)))


class _Fields(Ed):
    """A few numeric fields in a row (helpers for EdgeInsets / radius / offset)."""

    def _spin(self, tip: str, mn=-9999.0) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(mn, 99999)
        s.setDecimals(1)
        s.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        s.setToolTip(tip)
        s.setFixedWidth(46)
        s.setKeyboardTracking(False)
        return s


def _clean(v: float):
    return int(v) if float(v).is_integer() else round(float(v), 2)


class EdgeInsetsEd(_Fields):
    MODES = ["none", "all", "symmetric", "only"]

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = _hbox(self)
        self.mode = QComboBox()
        for m in self.MODES:
            self.mode.addItem({"none": "(none)", "all": "all", "symmetric": "symmetric", "only": "LTRB"}[m], m)
        self.mode.setFixedWidth(84)
        lay.addWidget(self.mode)
        self.sp = {k: self._spin(t, 0) for k, t in (("all", "all sides"), ("h", "horizontal"), ("v", "vertical"),
                                                     ("l", "left"), ("t", "top"), ("r", "right"), ("b", "bottom"))}
        for s in self.sp.values():
            lay.addWidget(s)
            s.valueChanged.connect(self._changed)
        lay.addStretch(1)
        self.mode.activated.connect(self._mode)
        self._show("none")

    def _show(self, m):
        vis = {"none": (), "all": ("all",), "symmetric": ("h", "v"), "only": ("l", "t", "r", "b")}[m]
        for k, s in self.sp.items():
            s.setVisible(k in vis)

    def _mode(self, _i):
        m = self.mode.currentData()
        self._show(m)
        self._changed()

    def _read(self):
        m = self.mode.currentData()
        if m == "none":
            return None
        if m == "all":
            return {"all": _clean(self.sp["all"].value())}
        if m == "symmetric":
            return {k: _clean(self.sp[k].value()) for k in ("h", "v") if self.sp[k].value()}
        return {k: _clean(self.sp[k].value()) for k in ("l", "t", "r", "b") if self.sp[k].value()}

    def _changed(self, *_a):
        if not getattr(self, "_loading", False):
            self.commit(self._read())

    def set_value(self, v):
        super().set_value(v)
        self._loading = True
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = {"all": v}
        if not isinstance(v, dict) or M.is_code(v):
            m = "none"
        elif "all" in v:
            m = "all"
        elif set(v) <= {"h", "v"} and v:
            m = "symmetric"
        else:
            m = "only"
        self.mode.setCurrentIndex(self.MODES.index(m))
        for k, s in self.sp.items():
            s.setValue(float(v.get(k, 0) or 0) if isinstance(v, dict) and not M.is_code(v) else 0.0)
        self._show(m)
        self._loading = False


class RadiusEd(_Fields):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = _hbox(self)
        self.mode = QComboBox()
        for k, t in (("none", "(none)"), ("all", "all"), ("corners", "corners")):
            self.mode.addItem(t, k)
        self.mode.setFixedWidth(84)
        lay.addWidget(self.mode)
        self.sp = {k: self._spin(t, 0) for k, t in (("all", "radius"), ("tl", "top left"), ("tr", "top right"),
                                                     ("bl", "bottom left"), ("br", "bottom right"))}
        for s in self.sp.values():
            lay.addWidget(s)
            s.valueChanged.connect(self._changed)
        lay.addStretch(1)
        self.mode.activated.connect(lambda _i: (self._show(), self._changed()))
        self._show()

    def _show(self):
        m = self.mode.currentData()
        for k, s in self.sp.items():
            s.setVisible((m == "all" and k == "all") or (m == "corners" and k != "all"))

    def _changed(self, *_a):
        if getattr(self, "_loading", False):
            return
        m = self.mode.currentData()
        if m == "none":
            self.commit(None)
        elif m == "all":
            self.commit(_clean(self.sp["all"].value()))
        else:
            self.commit({k: _clean(self.sp[k].value()) for k in ("tl", "tr", "bl", "br") if self.sp[k].value()})

    def set_value(self, v):
        super().set_value(v)
        self._loading = True
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            self.mode.setCurrentIndex(1)
            self.sp["all"].setValue(float(v))
        elif isinstance(v, dict) and not M.is_code(v):
            self.mode.setCurrentIndex(2)
            for k in ("tl", "tr", "bl", "br"):
                self.sp[k].setValue(float(v.get(k, 0) or 0))
        else:
            self.mode.setCurrentIndex(0)
        self._show()
        self._loading = False


class PairEd(_Fields):
    """[x, y] (Offset) / [w, h] (Size)."""

    def __init__(self, ctx, parent=None, labels=("x", "y")):
        super().__init__(ctx, parent)
        lay = _hbox(self)
        self.on = QCheckBox()
        self.on.setToolTip("set")
        lay.addWidget(self.on)
        self.a, self.b = self._spin(labels[0]), self._spin(labels[1])
        for lab, s in zip(labels, (self.a, self.b)):
            lay.addWidget(QLabel(lab))
            lay.addWidget(s)
            s.valueChanged.connect(self._changed)
        lay.addStretch(1)
        self.on.toggled.connect(self._changed)

    def _changed(self, *_a):
        if not getattr(self, "_loading", False):
            self.commit([_clean(self.a.value()), _clean(self.b.value())] if self.on.isChecked() else None)

    def set_value(self, v):
        super().set_value(v)
        self._loading = True
        ok = isinstance(v, list) and len(v) == 2
        self.on.setChecked(ok)
        self.a.setValue(float(v[0]) if ok and isinstance(v[0], (int, float)) else 0.0)
        self.b.setValue(float(v[1]) if ok and isinstance(v[1], (int, float)) else 0.0)
        self._loading = False


class AlignmentEd(Ed):
    """3 x 3 grid of the named alignments + a custom Alignment(x, y)."""
    NAMES = [["topLeft", "topCenter", "topRight"], ["centerLeft", "center", "centerRight"],
             ["bottomLeft", "bottomCenter", "bottomRight"]]

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = _hbox(self, spacing=6)
        grid_w = QFrame()
        grid_w.setFrameShape(QFrame.Shape.StyledPanel)
        grid = QGridLayout(grid_w)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setSpacing(1)
        self.buttons = {}
        for r, row in enumerate(self.NAMES):
            for c, n in enumerate(row):
                b = QToolButton()
                b.setCheckable(True)
                b.setFixedSize(14, 14)
                b.setToolTip(f"Alignment.{n}")
                b.clicked.connect(lambda checked, n=n: self._click(n, checked))
                grid.addWidget(b, r, c)
                self.buttons[f"Alignment.{n}"] = b
        lay.addWidget(grid_w)
        self.custom = QLineEdit()
        self.custom.setPlaceholderText("x, y  (-1..1)")
        self.custom.setFixedWidth(80)
        self.custom.editingFinished.connect(self._typed)
        lay.addWidget(self.custom)
        lay.addStretch(1)

    def _click(self, n, checked):
        v = f"Alignment.{n}" if checked else None
        self.set_value(v)
        self._v = object()
        self.commit(v)

    def _typed(self):
        t = self.custom.text().strip()
        if not t:
            return
        try:
            x, y = (float(s) for s in t.replace(";", ",").split(","))
        except ValueError:
            return
        v = {"x": _clean(x), "y": _clean(y)}
        named = {(-1, -1): "topLeft", (0, -1): "topCenter", (1, -1): "topRight", (-1, 0): "centerLeft",
                 (0, 0): "center", (1, 0): "centerRight", (-1, 1): "bottomLeft", (0, 1): "bottomCenter",
                 (1, 1): "bottomRight"}.get((x, y))
        if named:
            v = f"Alignment.{named}"
        self.set_value(v)
        self._v = object()
        self.commit(v)

    def set_value(self, v):
        super().set_value(v)
        key = v if isinstance(v, str) else None
        if isinstance(key, str) and key.startswith("AlignmentDirectional."):
            key = "Alignment." + {"topStart": "topLeft", "topEnd": "topRight", "centerStart": "centerLeft",
                                  "centerEnd": "centerRight", "bottomStart": "bottomLeft",
                                  "bottomEnd": "bottomRight"}.get(key.split(".", 1)[1], key.split(".", 1)[1])
        for k, b in self.buttons.items():
            b.setChecked(k == key)
        self.custom.setText(f"{v.get('x', 0)}, {v.get('y', 0)}" if isinstance(v, dict) and not M.is_code(v) else "")


# ---------------------------------------------------------------------------- icon picker
class _IconModel(QAbstractListModel):
    def __init__(self, names: list[str]):
        super().__init__()
        self.names = names
        self._cache: dict[str, QIcon] = {}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.names)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        n = self.names[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return n
        if role == Qt.ItemDataRole.DecorationRole:
            ic = self._cache.get(n)
            if ic is None:
                ic = self._cache[n] = iconfont.icon("Icons." + n, 28, "#FF1D1B20")
            return ic
        if role == Qt.ItemDataRole.ToolTipRole:
            return "Icons." + n
        return None


class IconPickerDialog(QDialog):
    """Every Material icon of the Flutter SDK, searchable; double-click picks."""

    def __init__(self, parent=None, current: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Choose an icon")
        self.resize(720, 560)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search icons (e.g. email, lock, arrow)")
        self.search.setClearButtonEnabled(True)
        self.styles = QCheckBox("Outlined / rounded / sharp variants")
        top.addWidget(self.search, 1)
        top.addWidget(self.styles)
        lay.addLayout(top)
        self.model = _IconModel(iconfont.icon_names(styles=True))
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.view = QListView()
        self.view.setViewMode(QListView.ViewMode.IconMode)
        self.view.setIconSize(QSize(28, 28))
        self.view.setGridSize(QSize(104, 64))
        self.view.setUniformItemSizes(True)
        self.view.setResizeMode(QListView.ResizeMode.Adjust)
        self.view.setWordWrap(True)
        self.view.setLayoutMode(QListView.LayoutMode.Batched)
        self.view.setModel(self.proxy)
        self.view.setProperty("i18n_skip_items", True)
        self.view.doubleClicked.connect(lambda _i: self.accept())
        lay.addWidget(self.view, 1)
        self.count = QLabel()
        lay.addWidget(self.count)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.search.textChanged.connect(self._filter)
        self.styles.toggled.connect(lambda _c: self._filter(self.search.text()))
        self._filter("")
        cur = iconfont.bare(current)
        if cur:
            self.search.setText(cur)

    def _filter(self, text: str):
        t = text.strip().replace(" ", "_")
        pat = t if t else ""
        if not self.styles.isChecked():
            rx = (f".*{pat}.*" if pat else ".*")
            self.proxy.setFilterRegularExpression(f"^(?!.*_(outlined|rounded|sharp)$){rx}$" if not
                                                  pat.endswith(("_outlined", "_rounded", "_sharp")) else rx)
        else:
            self.proxy.setFilterFixedString(pat)
        self.count.setText(f"{self.proxy.rowCount()} icons")

    def selected(self) -> str | None:
        idx = self.view.currentIndex()
        if not idx.isValid():
            if self.proxy.rowCount() == 1:
                idx = self.proxy.index(0, 0)
            else:
                return None
        return "Icons." + self.proxy.data(idx)


class IconEd(Ed):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = _hbox(self)
        self.btn = QPushButton()
        self.btn.setIconSize(QSize(18, 18))
        self.btn.setStyleSheet("text-align:left; padding:2px 6px")
        self.btn.clicked.connect(self._pick)
        self.clear = QToolButton()
        self.clear.setText("x")
        self.clear.setToolTip("Clear")
        self.clear.setAutoRaise(True)
        self.clear.clicked.connect(lambda: self.commit(None) or self.set_value(None))
        lay.addWidget(self.btn, 1)
        lay.addWidget(self.clear)

    def _pick(self):
        dlg = IconPickerDialog(self, self._v if isinstance(self._v, str) else "")
        if dlg.exec():
            v = dlg.selected()
            if v:
                self.set_value(v)
                self._v = object()
                self.commit(v)

    def set_value(self, v):
        super().set_value(v)
        if isinstance(v, str):
            self.btn.setIcon(iconfont.icon(v, 18))
            self.btn.setText(v)
        else:
            self.btn.setIcon(QIcon())
            self.btn.setText("(none) - choose..." if v is None else str(v))


# ------------------------------------------------------------------------- images / fonts
class ImageSrcEd(Ed):
    """Asset path or URL + a menu: project assets, import a file, a sample photo URL."""

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = _hbox(self)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("assets/images/x.png or https://...")
        self.edit.editingFinished.connect(lambda: self.commit(self.edit.text().strip() or None))
        self.btn = QToolButton()
        self.btn.setText("...")
        self.btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        m = QMenu(self.btn)
        m.aboutToShow.connect(lambda: self._fill(m))
        self.btn.setMenu(m)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.btn)

    def _fill(self, m: QMenu):
        m.clear()
        folder = self.ctx.folder()
        m.addAction("Import image file...", self._import).setEnabled(folder is not None)
        m.addAction("Sample photo (picsum.photos)", lambda: self._set("https://picsum.photos/seed/rad/800/600"))
        if folder is not None:
            try:
                from . import assets as AS
                lst = [a for a in AS.list_assets(folder) if a.kind in ("image",)]
            except Exception:  # noqa: BLE001
                lst = []
            if lst:
                m.addSeparator()
                for a in lst[:60]:
                    m.addAction(a.rel, lambda r=a.rel: self._set(r))

    def _set(self, v):
        self.set_value(v)
        self._v = object()
        self.commit(v)

    def _import(self):
        folder = self.ctx.folder()
        if folder is None:
            return
        path, _f = QFileDialog.getOpenFileName(self, "Import image", "",
                                               "Images (*.png *.jpg *.jpeg *.gif *.webp *.bmp);;All files (*)")
        if not path:
            return
        try:
            from . import assets as AS
            info = AS.import_asset(folder, path, kind="image")
            self._set(info.rel)
        except Exception as e:  # noqa: BLE001
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Import image", str(e))

    def set_value(self, v):
        super().set_value(v)
        self.edit.setText("" if v is None else str(v))

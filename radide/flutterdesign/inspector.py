"""Properties inspector of the Flutter designer, driven by the catalog's property schemas (model.PropSpec kinds).

Editors: colour (alpha, Flutter palette, theme colours), EdgeInsets (all / symmetric / LTRB), border radius (all /
per corner), alignment (3x3 grid), Main / Cross axis alignment (pictured buttons), BoxDecoration (colour, gradient
with stops + angle, image with fit, border, radius, shadows, shape), TextStyle (Google font, size, weight, colour,
spacing, height, decoration), InputDecoration, ButtonStyle, ShapeBorder, icons (searchable picker of every
Material icon), images (project assets / import / URL), nav items, raw Dart (``{"$code"}``) for any property;
events (double-click = create the handler in the user Dart file, like VB) and entrance animations.
"""
from __future__ import annotations


from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QComboBox, QFormLayout, QFrame, QGridLayout, QLabel, QLineEdit, QMenu, QPushButton,
    QScrollArea, QSizePolicy, QSpinBox, QToolButton, QVBoxLayout, QWidget)

from . import model as M
from . import motion as MO
from . import variants_fd as VF
from .palette import type_icon
from ._inspector_editors import ChoiceEd, ColorEd, EdCtx, GROUP_ORDER, NumberEd, StringEd, _hbox
from ._inspector_composite import FontEd, TextSpansEd, ValidatorsEd, make_editor

# defined in the part modules, used by other files through this module
__all__ = ["TextSpansEd", "ValidatorsEd"]


# ============================================================================ property row
class PropRow(QWidget):
    """Editor + a raw-Dart toggle ({}) + reset."""
    committed = pyqtSignal(str, object)

    def __init__(self, key: str, spec: M.PropSpec, ctx: EdCtx, vertical: bool = False, parent=None):
        super().__init__(parent)
        self.key, self.spec, self.ctx = key, spec, ctx
        lay = _hbox(self, spacing=1)
        self.ed = make_editor(spec.kind, ctx, spec, vertical, key)
        self.ed.committed.connect(lambda v: self.committed.emit(self.key, v))
        self.code = QLineEdit()
        self.code.setPlaceholderText("Dart expression")
        f = self.code.font()
        f.setFamily("Consolas")
        self.code.setFont(f)
        self.code.editingFinished.connect(self._code_done)
        self.code.hide()
        self.dart = QToolButton()
        self.dart.setText("{}")
        self.dart.setCheckable(True)
        self.dart.setAutoRaise(True)
        self.dart.setToolTip("Raw Dart: write this property as a Dart expression")
        self.dart.toggled.connect(self._toggle_code)
        self.reset = QToolButton()
        self.reset.setText("x")
        self.reset.setAutoRaise(True)
        self.reset.setToolTip("Reset to the default")
        self.reset.clicked.connect(lambda: self.committed.emit(self.key, None))
        lay.addWidget(self.ed, 1)
        lay.addWidget(self.code, 1)
        lay.addWidget(self.dart, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.reset, 0, Qt.AlignmentFlag.AlignTop)

    def _toggle_code(self, on):
        if getattr(self, "_loading", False):
            return
        self.ed.setVisible(not on)
        self.code.setVisible(on)
        if on:
            self.code.setFocus()
        elif M.is_code(self.ed.value()):
            self.committed.emit(self.key, None)

    def _code_done(self):
        if self.code.isReadOnly():
            return
        t = self.code.text().strip()
        self.committed.emit(self.key, {"$code": t} if t else None)

    def set_value(self, v):
        self._loading = True
        animated = MO.is_when(v) or MO.is_timeline(v)
        self.code.setReadOnly(animated)
        self.dart.setEnabled(not animated)
        if animated:                       # $when / $timeline: shown as text, edited with the row menu
            from .motion_ui import describe_value
            self.dart.setChecked(False)
            self.ed.setVisible(False)
            self.code.setVisible(True)
            self.code.setText(describe_value(v))
            self.code.setToolTip("Animated value - right-click the property name to change or remove it")
            self.reset.setEnabled(True)
            self._loading = False
            return
        self.code.setToolTip("")
        is_code = M.is_code(v)
        self.dart.setChecked(is_code)
        self.ed.setVisible(not is_code)
        self.code.setVisible(is_code)
        self.code.setText(v["$code"] if is_code else "")
        self.ed.blockSignals(True)
        self.ed.set_value(None if is_code else v)
        self.ed.blockSignals(False)
        self.reset.setEnabled(v is not None)
        self._loading = False


class Section(QWidget):
    """Collapsible group of rows."""

    def __init__(self, title: str, parent=None, expanded=True):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(0)
        self.head = QToolButton()
        self.head.setText(title)
        self.head.setCheckable(True)
        self.head.setChecked(expanded)
        self.head.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.head.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.head.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.head.setStyleSheet("QToolButton{font-weight:bold; border:none; padding:3px; text-align:left;"
                                "background: palette(midlight);}")
        self.body = QWidget()
        self.form = QFormLayout(self.body)
        self.form.setContentsMargins(4, 3, 2, 3)
        self.form.setSpacing(3)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.head)
        lay.addWidget(self.body)
        self.body.setVisible(expanded)
        self.head.toggled.connect(self._t)

    def _t(self, on):
        self.body.setVisible(on)
        self.head.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)


# ================================================================================ inspector
class Inspector(QScrollArea):
    """``inspect(node_id)`` (None = the screen); the designer calls ``refresh()`` after every change."""

    def __init__(self, designer, parent=None):
        super().__init__(parent)
        self.designer = designer
        self.ctx = EdCtx(designer)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(300)
        self.node_id: str | None = None
        self._sig = None
        self.rows: dict[str, PropRow] = {}
        self.events: dict[str, QLineEdit] = {}
        self._build_empty()

    # ------------------------------------------------------------------ building
    def _build_empty(self):
        w = QWidget()
        QVBoxLayout(w).addWidget(QLabel("Select a widget"))
        self.setWidget(w)

    def inspect(self, node_id: str | None, force=False):
        scr = self.designer.screen
        node = scr.find(node_id) if node_id else None
        sig = (node_id, node.get("type") if node else None, node.get("ctor") if node else None,
               self._parent_type(node_id))
        if sig == self._sig and not force:
            self.refresh()
            return
        self._sig = sig
        self.node_id = node_id if node else None
        pos = self.verticalScrollBar().value()
        root = QWidget()
        root.setProperty("i18n_skip_items", True)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self.rows, self.events = {}, {}
        self.labels: dict = {}
        self.anim_eds: dict = {}
        self.anim_extra = None
        self.name_edit = None
        self.screen_eds: dict = {}
        if node is None or node is scr.tree:
            self._screen_section(lay)
        if node is not None:
            self._node_sections(lay, node)
        lay.addStretch(1)
        self.setWidget(root)
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(pos))
        self.refresh()

    def _parent_type(self, node_id):
        if not node_id:
            return None
        try:
            p, _w = self.designer.screen.parent_of(node_id)
        except KeyError:
            return None
        return p.get("type") if p else None

    def _header(self, lay, node):
        spec = M.widget_spec(node["type"], node.get("ctor"))
        base = M.CATALOG.get(node["type"])
        box = QFrame()
        box.setFrameShape(QFrame.Shape.StyledPanel)
        g = QGridLayout(box)
        g.setContentsMargins(4, 4, 4, 4)
        ic = QLabel()
        ic.setPixmap(type_icon(node["type"], 24).pixmap(24, 24))
        title = QLabel(f"<b>{node['type']}</b>  <span style='color:gray'>{node.get('id', '')}</span>")
        g.addWidget(ic, 0, 0)
        g.addWidget(title, 0, 1)
        if base is not None and base.ctors:
            ctor = QComboBox()
            if base.unnamed_ctor:
                ctor.addItem(f"{node['type']}()", "")
            for c in base.ctors:
                ctor.addItem(f"{node['type']}.{c}()", c)
            ctor.setCurrentIndex(max(0, ctor.findData(node.get("ctor") or "")))
            ctor.activated.connect(lambda i, cb=ctor: self.designer.set_ctor(self.node_id, cb.itemData(i) or None))
            ctor.setToolTip("Constructor")
            g.addWidget(ctor, 0, 2)
        g.addWidget(QLabel("Name"), 1, 0)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("field name (txtEmail, btnLogin)" if not (base and base.needs_name)
                                          else "required: the State field")
        self.name_edit.setToolTip("VB-style name: a field of the screen's State class (controllers, values)")
        self.name_edit.editingFinished.connect(lambda: self.designer.rename(self.node_id,
                                                                            self.name_edit.text().strip() or None))
        g.addWidget(self.name_edit, 1, 1, 1, 2)
        if spec is not None and spec.help:
            h = QLabel(spec.help)
            h.setWordWrap(True)
            h.setStyleSheet("color: gray")
            g.addWidget(h, 2, 0, 1, 3)
        lay.addWidget(box)

    def _node_sections(self, lay, node):
        self._header(lay, node)
        spec = M.widget_spec(node["type"], node.get("ctor"))
        if spec is None:
            return
        vertical = node["type"] == "Column" or (node["type"] == "Flex" and
                                                (node.get("props") or {}).get("direction") == "Axis.vertical")
        groups: dict[str, list] = {}
        for k, ps in spec.props.items():
            groups.setdefault(ps.group or "", []).append((k, ps))
        order = sorted(groups, key=lambda g: GROUP_ORDER.index(g) if g in GROUP_ORDER else 9)
        for gname in order:
            sec = Section(gname or "Properties")
            for k, ps in groups[gname]:
                row = PropRow(k, ps, self.ctx, vertical)
                row.committed.connect(self._prop)
                lab = QLabel(k + (" *" if ps.required else ""))
                lab.setProperty("i18n_skip", True)
                lab.setToolTip(f"{k}: {ps.kind}{(' ' + ps.enum) if ps.enum else ''}"
                               + (f"\n{ps.help}" if ps.help else "") + "\nRight-click: sizes / animate")
                lab.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                lab.customContextMenuRequested.connect(lambda _pt, k=k, ps=ps, lab=lab: self._row_menu(k, ps, lab))
                lab.setProperty("rad_text", k + (" *" if ps.required else ""))
                sec.form.addRow(lab, row)
                self.rows[k] = row
                self.labels[k] = lab
            lay.addWidget(sec)
        extra = [k for k in (node.get("props") or {}) if k not in spec.props]
        if extra:
            sec = Section("Other (raw Dart)")
            for k in extra:
                row = PropRow(k, M.PropSpec("code"), self.ctx)
                row.committed.connect(self._prop)
                lab = QLabel(k)
                lab.setProperty("i18n_skip", True)
                sec.form.addRow(lab, row)
                self.rows[k] = row
            lay.addWidget(sec)
        if spec.events:
            sec = Section("Events")
            for ev, sig in spec.events.items():
                row = QWidget()
                h = _hbox(row)
                le = QLineEdit()
                le.setPlaceholderText("double-click: create handler")
                le.setToolTip(f"{ev}({sig}) - a handler name, nav:/route, replace:/route, push:Screen or back.\n"
                              "Double-click creates the handler in the screen's _events.dart file (like VB).")
                le.editingFinished.connect(lambda ev=ev, le=le: self.designer.set_event(self.node_id, ev,
                                                                                        le.text().strip() or None))
                le.mouseDoubleClickEvent = lambda _e, ev=ev: self.designer.create_handler(self.node_id, ev)
                btn = QToolButton()
                btn.setText("...")
                btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
                m = QMenu(btn)
                m.aboutToShow.connect(lambda m=m, ev=ev: self._event_menu(m, ev))
                btn.setMenu(m)
                h.addWidget(le, 1)
                h.addWidget(btn)
                lab = QLabel(ev)
                lab.setProperty("i18n_skip", True)
                sec.form.addRow(lab, row)
                self.events[ev] = le
            lay.addWidget(sec)
        if node.get("type") != "Scaffold":
            lay.addWidget(self._anim_section())

    def _event_menu(self, m: QMenu, ev: str):
        m.clear()
        m.addAction("Create / go to handler", lambda: self.designer.create_handler(self.node_id, ev))
        nav = m.addMenu("Navigate to screen")
        for name, route in self.designer.screens_list():
            nav.addAction(f"{name}  ({route})", lambda r=route: self.designer.set_event(self.node_id, ev, f"nav:{r}"))
        if not nav.actions():
            nav.setEnabled(False)
        rep = m.addMenu("Replace with screen")
        for name, route in self.designer.screens_list():
            rep.addAction(f"{name}  ({route})",
                          lambda r=route: self.designer.set_event(self.node_id, ev, f"replace:{r}"))
        m.addAction("Go back (Navigator.pop)", lambda: self.designer.set_event(self.node_id, ev, "back"))
        scr = self.designer.screen
        tr = m.addMenu("Push with transition")
        for name, _route in self.designer.screens_list():
            sub = tr.addMenu(name)
            for t in MO.TRANSITIONS:
                sub.addAction(t, lambda n=name, t=t: self.designer.set_event(self.node_id, ev,
                                                                              f"push:{n}?transition={t}"))
        tr.setEnabled(bool(tr.actions()))
        tg = m.addMenu("Toggle state variable")
        for s in MO.state_fields(scr):
            if s.get("type", "bool") == "bool":
                tg.addAction(s["name"], lambda n=s["name"]: self.designer.set_event(self.node_id, ev, f"toggle:{n}"))
        tg.setEnabled(bool(tg.actions()))
        pl = m.addMenu("Play / reverse animation")
        ctrls = [t["name"] for t in MO.timelines(scr)] + sorted(
            {MO.controller_name(n) for n, *_ in scr.walk()
             if MO.trigger_of(n.get("anim"))[0] == "manual" or (n.get("anim") or {}).get("controller")})
        for c in ctrls:
            pl.addAction(f"play:{c}", lambda c=c: self.designer.set_event(self.node_id, ev, f"play:{c}"))
            pl.addAction(f"reverse:{c}", lambda c=c: self.designer.set_event(self.node_id, ev, f"reverse:{c}"))
        pl.setEnabled(bool(ctrls))
        va = m.addMenu("Validate form")
        for n, *_ in scr.walk():
            if n.get("type") == "Form" and n.get("name"):
                f = n["name"]
                then = "on" + f[:1].upper() + f[1:] + "Valid"
                va.addAction(f"validate:{f}", lambda f=f: self.designer.set_event(self.node_id, ev, f"validate:{f}"))
                va.addAction(f"validate:{f}:{then}  (then call {then})",
                             lambda f=f, t=then: self.designer.set_event(self.node_id, ev, f"validate:{f}:{t}"))
        va.setEnabled(bool(va.actions()))
        m.addSeparator()
        m.addAction("Clear", lambda: self.designer.set_event(self.node_id, ev, None))

    def _anim_section(self) -> Section:
        sec = Section("Animation", expanded=False)
        self.anim_sec = sec
        typ = QComboBox()
        typ.addItem("(none)", None)
        for t in M.ANIM_TYPES:
            typ.addItem(t, t)
        preset = QComboBox()
        preset.addItem("Apply a preset...", None)
        try:
            from . import animations as AN
            group = None
            for p in AN.PRESETS:
                if p.group != group and group is not None:
                    preset.insertSeparator(preset.count())
                group = p.group
                preset.addItem(p.label, p.id)
                preset.setItemData(preset.count() - 1, f"{p.group}: {p.help}", Qt.ItemDataRole.ToolTipRole)
        except Exception:  # noqa: BLE001
            pass
        delay, dur = NumberEd(self.ctx, as_int=True, placeholder="0"), NumberEd(self.ctx, as_int=True,
                                                                                placeholder="500")
        ox, oy = NumberEd(self.ctx, placeholder="0"), NumberEd(self.ctx, placeholder="30")
        curve = ChoiceEd(self.ctx, [f"Curves.{c}" for c in M.ENUMS["Curves"]], default="Curves.easeOut")
        scale = NumberEd(self.ctx, placeholder="0.8")
        play = QPushButton("Play")
        play.setToolTip("Play the entrance animations of the screen in the preview")
        play.clicked.connect(lambda: self.designer.play_animations())
        self.anim_eds = {"type": typ, "preset": preset, "delayMs": delay, "durationMs": dur, "offsetX": ox,
                         "offsetY": oy, "curve": curve, "scale": scale}
        typ.activated.connect(lambda i: self._anim("type", typ.itemData(i)))
        preset.activated.connect(lambda i: self._preset(preset.itemData(i)))
        for k in ("delayMs", "durationMs", "offsetX", "offsetY", "curve", "scale"):
            self.anim_eds[k].committed.connect(lambda v, k=k: self._anim(k, v))
        sec.form.addRow("Animation type", typ)
        sec.form.addRow("Preset", preset)
        sec.form.addRow("Delay (ms)", delay)
        sec.form.addRow("Duration (ms)", dur)
        sec.form.addRow("Offset X", ox)
        sec.form.addRow("Offset Y", oy)
        sec.form.addRow("Curve", curve)
        sec.form.addRow("Scale", scale)
        from .motion_ui import AnimExtra
        self.anim_extra = AnimExtra(self.designer)
        self.anim_extra.changed.connect(self._anim)
        sec.form.addRow(self.anim_extra)
        sec.form.addRow("", play)
        return sec

    def _screen_section(self, lay):
        scr = self.designer.screen
        sec = Section("Screen")
        name = StringEd(self.ctx)
        name.committed.connect(lambda v: v and self.designer.set_screen("name", M.class_name(v)))
        route = StringEd(self.ctx)
        route.committed.connect(lambda v: self.designer.set_screen("route", v or None))
        sec.form.addRow("Screen name", name)
        sec.form.addRow("Route", route)
        seed, bright, font, bg = ColorEd(self.ctx), ChoiceEd(self.ctx, ["light", "dark"]), FontEd(self.ctx), \
            ColorEd(self.ctx)
        for k, ed in (("seedColor", seed), ("brightness", bright), ("fontFamily", font), ("background", bg)):
            ed.committed.connect(lambda v, k=k: self._theme(k, v))
        sec.form.addRow("Theme seed colour", seed)
        sec.form.addRow("Brightness", bright)
        sec.form.addRow("Theme font", font)
        sec.form.addRow("Background", bg)
        self.screen_eds = {"name": name, "route": route, "seedColor": seed, "brightness": bright,
                           "fontFamily": font, "background": bg}
        info = QLabel(f"{len(list(scr.walk()))} widgets  -  file: {self.designer.path.name if self.designer.path else ''}")
        info.setStyleSheet("color: gray")
        sec.form.addRow(info)
        lay.addWidget(sec)
        lay.addWidget(self._motion_section())

    def _motion_section(self) -> Section:
        """State variables, timelines, page transition and sizes of the screen."""
        from . import motion_ui as MU
        scr = self.designer.screen
        sec = Section("Motion and sizes", expanded=bool(scr.data.get("state") or scr.data.get("timelines") or
                                                        scr.data.get("transition") or scr.data.get("variants")))

        def table(key, title, cols, help_text):
            def run():
                dlg = MU.RowsDialog(title, cols, MU.copy_screen_list(self.designer.screen, key), self, help_text)
                if dlg.exec():
                    self.designer.set_screen(key, dlg.rows() or None)
            return run
        b_state = QPushButton(f"State variables... ({len(MO.state_fields(scr))})")
        b_state.clicked.connect(table("state", "State variables", MU.STATE_COLUMNS,
                                      "Fields of the screen's State: animate properties with them ($when), toggle "
                                      "them from events (toggle:name) or start animations (trigger state:name)."))
        b_tl = QPushButton(f"Timelines... ({len(MO.timelines(scr))})")
        b_tl.clicked.connect(table("timelines", "Timelines", MU.TIMELINE_COLUMNS,
                                   "AnimationControllers of the screen: drive FadeTransition / SlideTransition ... "
                                   "($timeline) and start them from events (play:name, reverse:name)."))
        trans = QComboBox()
        trans.addItem("(default)", None)
        for t in MO.TRANSITIONS:
            trans.addItem(t, t)
        cur = MO.transition_of(scr) or {}
        trans.setCurrentIndex(max(0, trans.findData(cur.get("type"))))
        ms = QSpinBox()
        ms.setRange(50, 5000)
        ms.setSingleStep(50)
        ms.setValue(int(cur.get("durationMs") or 300))
        ms.setSuffix(" ms")

        def set_trans(*_a):
            t = trans.currentData()
            self.designer.set_screen("transition", None if not t else
                                     ({"type": t} if ms.value() == 300 else {"type": t, "durationMs": ms.value()}))
        trans.activated.connect(set_trans)
        ms.editingFinished.connect(set_trans)
        b_sizes = QPushButton(f"Sizes... ({len(VF.sizes(scr))})")
        b_sizes.clicked.connect(self.designer.edit_sizes_dialog)
        sec.form.addRow("State", b_state)
        sec.form.addRow("Timelines", b_tl)
        sec.form.addRow("Page transition", trans)
        sec.form.addRow("", ms)
        sec.form.addRow("Sizes", b_sizes)
        return sec

    def _row_menu(self, key: str, ps: M.PropSpec, lab: QLabel):
        """Right-click on a property name: per-size actions and animated values."""
        from PyQt6.QtGui import QCursor
        from . import motion_ui as MU
        d = self.designer
        node = d.screen.find(self.node_id) if self.node_id else None
        if node is None:
            return
        m = QMenu(self)
        vid = d.this_size()
        sizes = VF.sizes(d.screen)
        if vid:
            o = VF.overrides(node, vid)
            m.addAction("Apply to all sizes", lambda: d.apply(VF.apply_to_all, node["id"], vid, key,
                                                              text=f"{key}: all sizes")).setEnabled(key in o)
            m.addAction("Reset to base", lambda: d.apply(VF.remove_override, node["id"], vid, key,
                                                         text=f"{key}: base")).setEnabled(key in o)
            cp = m.addMenu("Copy to")
            for s2 in sizes:
                if s2["id"] != vid:
                    cp.addAction(VF.label(s2), lambda t=s2["id"]: d.apply(VF.copy_to, node["id"], vid, key, t,
                                                                          text=f"{key}: copy"))
            cp.setEnabled(len(sizes) > 1)
            hidden = VF.is_hidden(node, vid)
            m.addAction("Show on this size" if hidden else "Hide on this size",
                        lambda: d.set_hidden(node["id"], vid, False if hidden else True))
            m.addSeparator()
        elif sizes:
            elsewhere = [VF.label(s2) for s2 in sizes if key in VF.overrides(node, s2["id"])]
            a = m.addAction("Overridden on: " + (", ".join(elsewhere) if elsewhere else "no size"))
            a.setEnabled(False)
            m.addSeparator()
        cur = (node.get("props") or {}).get(key)

        def animate():
            dlg = MU.WhenDialog(d.screen, key, ps.kind, cur, self)
            if dlg.exec():
                d.set_prop(node["id"], key, dlg.value())
        m.addAction("Animate value (state / timeline)...", animate)
        a = m.addAction("Remove animated value", lambda: d.set_prop(node["id"], key, None))
        a.setEnabled(MO.is_when(cur) or MO.is_timeline(cur))
        m.exec(QCursor.pos())

    # ------------------------------------------------------------------ values
    def refresh(self):
        scr = self.designer.screen
        node = scr.find(self.node_id) if self.node_id else None
        if self.node_id and node is None:
            self.inspect(None, force=True)
            return
        if self.screen_eds:
            th = scr.data.get("theme") or {}
            vals = {"name": scr.data.get("name"), "route": scr.data.get("route"), **{k: th.get(k) for k in
                                                                                   ("seedColor", "brightness",
                                                                                    "fontFamily", "background")}}
            for k, ed in self.screen_eds.items():
                ed.blockSignals(True)
                ed.set_value(vals.get(k))
                ed.blockSignals(False)
        if node is None:
            return
        pr = dict(node.get("props") or {})
        vid = self.designer.this_size() if hasattr(self.designer, "this_size") else None
        if vid:                            # This size only: the values seen on that size
            pr.update({k: v for k, v in VF.overrides(node, vid).items() if k != VF.HIDDEN})
        for k, row in self.rows.items():
            row.set_value(pr.get(k))
        for k, lab in getattr(self, "labels", {}).items():
            mark = VF.marker(node, k, vid)
            lab.setText((mark + " " if mark else "") + str(lab.property("rad_text") or k))
            lab.setStyleSheet("color: #F7630C; font-weight: bold" if mark == VF.MARK_HERE else "")
        evs = node.get("events") or {}
        for k, le in self.events.items():
            le.setText(evs.get(k) or "")
        if self.name_edit is not None:
            self.name_edit.setText(node.get("name") or "")
        a = node.get("anim") or {}
        if self.anim_eds:
            t = self.anim_eds["type"]
            t.setCurrentIndex(max(0, t.findData(a.get("type"))) if a else 0)
            for k in ("delayMs", "durationMs", "offsetX", "offsetY", "curve", "scale"):
                ed = self.anim_eds[k]
                ed.blockSignals(True)
                ed.set_value(a.get(k))
                ed.blockSignals(False)
            if a:
                self.anim_sec.head.setChecked(True)
            if self.anim_extra is not None:
                self.anim_extra.set_anim(a)

    def _prop(self, key, value):
        if self.node_id:
            self.designer.set_prop(self.node_id, key, value)

    def _anim(self, key, value):
        if not self.node_id:
            return
        node = self.designer.screen.find(self.node_id)
        a = dict(node.get("anim") or {})
        if key == "type":
            if value is None:
                self.designer.set_anim(self.node_id, None)
                return
            a["type"] = value
        else:
            if not a:
                a["type"] = "fadeInUp"
            if value is None:
                a.pop(key, None)
            else:
                a[key] = value
        self.designer.set_anim(self.node_id, a)

    def _preset(self, pid):
        if not pid or not self.node_id:
            return
        try:
            from . import animations as AN
            a = AN.make_anim(pid)
        except Exception:  # noqa: BLE001
            return
        node = self.designer.screen.find(self.node_id)
        old = node.get("anim") or {}
        if "delayMs" in old:
            a["delayMs"] = old["delayMs"]
        self.designer.set_anim(self.node_id, a)
        self.anim_eds["preset"].setCurrentIndex(0)

    def _theme(self, key, value):
        th = dict(self.designer.screen.data.get("theme") or {})
        if value is None:
            th.pop(key, None)
        else:
            th[key] = value
        self.designer.set_screen("theme", th)


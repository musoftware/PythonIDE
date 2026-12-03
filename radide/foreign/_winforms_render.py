"""Neutral form model -> minimal Designer file patches (winforms_cs.py)."""
from __future__ import annotations

import re
from pathlib import Path

from ..controls import CONTROL_TYPES, menu_names, split_items
from ..model import Control, Form
from .resx import ICON, ResxFile, image_type_for
from . import winforms_rm as _rm
from ._winforms_doc import DesignerDoc
from ._winforms_loader import Loader, _default_font, _font_of, _int, doc_tab_pages, menu_offset
from ._winforms_tables import COMPONENT_TYPES, DRAWING_NS, EVENT_SIG, FORMS_NS, HIDDEN, NEUTRAL_TO_WF, NONVISUAL_WF, UVSBC, _HEX_TO_NAME, _PROPER, _enum_last, mask_cs, short


# ============================================================================ neutral form -> designer text
class Renderer:
    """Patches the baseline Designer text so that it describes *form*."""

    def __init__(self, doc: DesignerDoc, form: Form, resx: ResxFile | None, code_text: str = ""):
        self.base_doc = doc
        self.form = form
        self.resx = resx
        self.code = code_text
        self.report: list[str] = []
        self.needs_resx = False

    # ---------------------------------------------------------------- top level
    def render(self) -> str:
        doc = self.base_doc
        d = doc.d
        # 1. renames (identifiers in InitializeComponent + fields), then re-parse as the new baseline
        renames = self._renames(doc)
        self.renamed = dict(renames)
        if renames:
            text = _apply_renames(doc, renames)
            if self.resx is not None:
                for old, new in renames.items():
                    for nm in list(self.resx.names()):
                        if nm.startswith(old + "."):
                            e = self.resx.entry(nm)
                            if e is not None and e.is_bytes:
                                self.resx.set_bytes(new + nm[len(old):], self.resx.get_bytes(nm) or b"", e.type)
                                self.resx.remove(nm)
                            elif e is not None and e.is_string and e.value is not None:
                                self.resx.set_string(new + nm[len(old):], e.value)
                                self.resx.remove(nm)
            doc = DesignerDoc(doc.path, text, d)
            ev = self.form.extra.get("winforms", {}).get("new_events") or {}
            for k in list(ev):
                o, _, e = k.rpartition(".")
                if o in renames:
                    ev[f"{renames[o]}.{e}"] = ev.pop(k)
        self.doc = doc
        d.style = doc.style
        self.nl = "\r\n" if "\r\n" in doc.text else "\n"
        d.nl = self.nl
        self.ind = self._indent()
        self.edits: list[tuple[int, int, str]] = []        # (start, end, replacement) on doc.text
        self.inserts: dict[int, list[str]] = {}            # position -> texts (in order)
        self.removed: set[int] = set()                     # stmt indexes removed / replaced
        base = Loader(doc, self.resx, extract=False).build()
        self.base_form = base
        self.offset = menu_offset(doc)
        cur = self.form
        bmap = {c.name: c for c in base.controls}
        cmap = {c.name: c for c in cur.controls}
        # pseudo panels of SplitContainers are not in the file (their geometry follows SplitterDistance)
        for c in list(cur.controls):
            if c.props.get("_wfp"):
                b = bmap.get(c.name)
                if b is not None and any(b.props.get(k) != c.props.get(k) for k in ("Left", "Top", "Width",
                                                                                      "Height")):
                    self.report.append(f"{c.name}: panel geometry follows SplitterDistance - not written")
        bmap = {n: c for n, c in bmap.items() if not c.props.get("_wfp")}
        cmap = {n: c for n, c in cmap.items() if not c.props.get("_wfp")}
        # 2. deleted controls
        self.deleted = [n for n in bmap if n not in cmap]
        for name in self.deleted:
            self._delete_control(name)
        # 3. form props
        self._form_props(base.props, cur.props)
        # 4. changed controls / reparenting
        new_names = []
        for c in cur.controls:
            if c.props.get("_wfp"):
                continue
            if c.name in bmap:
                self._update_control(bmap[c.name], c)
            elif c.type in NEUTRAL_TO_WF or _rm.is_rm(c.type) or (c.props.get("_wft") and c.type == "Panel"):
                new_names.append(c)
            else:
                self.report.append(f"{c.name}: {c.type} has no WinForms equivalent - not written")
        # 5. new controls
        if new_names:
            self._add_controls(new_names)
        # 6. new event wiring (C#: += in InitializeComponent; VB: Handles clauses in the code file)
        self._events()
        return self._apply()

    # ---------------------------------------------------------------- helpers
    def _indent(self) -> str:
        for st in self.doc.stmts:
            if st.indent:
                return st.indent
        for ln in self.doc.text[self.doc.ic0:].split("\n"):
            if ln.strip():
                return re.match(r"[ \t]*", ln).group(0) + "    "
        return "        "

    def me(self) -> str:
        return self.doc.style.me

    def T(self, typ: str, ns: str = FORMS_NS) -> str:
        if typ == "Timer":
            return f"{FORMS_NS}.Timer"
        return f"{ns}.{typ}" if self.doc.style.qualified else typ

    def ref(self, name: str) -> str:
        return f"{self.me()}{name}" if name else (self.me().rstrip(".") or ("Me" if self.doc.d.lang == "vb" else "this"))

    def target(self, owner: str, prop: str) -> str:
        if owner == "":
            return f"{self.me()}{prop}"
        return f"{self.ref(owner)}.{prop}"

    def line(self, code: str, ind: str | None = None) -> str:
        return f"{self.ind if ind is None else ind}{code}{self.nl}"

    def _remove(self, idx: int) -> None:
        if idx in self.removed or idx < 0:
            return
        st = self.doc.stmts[idx]
        self.removed.add(idx)
        self.edits.append((st.start, st.end, ""))

    def _replace(self, idx: int, code: str) -> None:
        st = self.doc.stmts[idx]
        if idx in self.removed:
            return
        self.removed.add(idx)
        if st.start < st.s0 and st.end > st.s1:          # whole line(s): keep the indentation
            self.edits.append((st.start, st.end, f"{st.indent}{code}{self.nl}"))
        else:
            self.edits.append((st.s0, st.s1, code))

    def _replace_value(self, idx: int, value: str) -> None:
        st = self.doc.stmts[idx]
        lhs = _lhs(st.text, self.doc.d.lang)
        if lhs is None:
            return
        new = self.doc.d.assign(lhs, value)
        if _norm(new) != _norm(st.text):
            self._replace(idx, new)

    def insert(self, pos: int, text: str) -> None:
        self.inserts.setdefault(pos, []).append(text)

    def _apply(self) -> str:
        text = self.doc.text
        ops = [(a, b, r, 1) for a, b, r in self.edits]
        for pos, texts in self.inserts.items():
            ops.append((pos, pos, "".join(str(t) for t in texts), 0))
        # apply from the end; at the same position the replacement (which extends to the right) goes
        # first, so the insertion lands in front of the replaced text
        ops.sort(key=lambda o: (o[0], o[3]), reverse=True)
        seen_spans = set()
        for a, b, r, _k in ops:
            if (a, b) in seen_spans and a != b:
                continue
            seen_spans.add((a, b))
            text = text[:a] + r + text[b:]
        return text

    # ---------------------------------------------------------------- positions
    def after_stmt(self, idx: int) -> int:
        return self.doc.stmts[idx].end

    def owner_block_end(self, owner: str) -> int | None:
        """Position after the last property / event statement of *owner*."""
        last = None
        for i, st in enumerate(self.doc.stmts):
            if st.owner == owner and st.kind in ("prop", "event", "items", "listitems", "applyres") \
                    and i not in self.removed:
                last = i
        if last is None:
            return None
        return self.doc.stmts[last].end

    def form_block_start(self) -> int:
        """Where a new control's property block goes: before the form's own block."""
        stmts = self.doc.stmts
        first = None
        for i, st in enumerate(stmts):
            if st.owner == "" and st.kind in ("prop", "add", "event"):
                first = i
                break
        if first is None:
            return self.end_pos()
        # include the "// \n // Form1 \n // " header above it
        j = first
        while j > 0 and stmts[j - 1].kind == "comment" and stmts[j - 1].end == stmts[j].start:
            j -= 1
        return stmts[j].start

    def end_pos(self) -> int:
        """Before ResumeLayout / PerformLayout at the end, else at the end of the method body."""
        stmts = self.doc.stmts
        for i, st in enumerate(stmts):
            if st.kind == "call" and st.method in ("ResumeLayout", "PerformLayout") and st.owner is None and \
                    all(s.kind in ("call", "comment", "directive") for s in stmts[i:]):
                return st.start
        return self.method_end()

    def method_end(self) -> int:
        d = self.doc
        if d.stmts:
            return d.stmts[-1].end
        if d.d.lang == "vb":
            return d.ic0
        # empty method: right after the opening line
        k = d.text.find("\n", d.ic0)
        return k + 1 if 0 <= k < d.ic1 else d.ic0

    def news_end(self) -> int:
        last = None
        for i, st in enumerate(self.doc.stmts):
            if st.kind == "new" or st.kind == "decl" or (st.kind == "call" and st.method in ("BeginInit",
                                                                                              "SuspendLayout")):
                if i not in self.removed:
                    last = i
            elif st.kind in ("prop", "add", "event"):
                break
        if last is None:
            first = next((i for i, st in enumerate(self.doc.stmts) if st.kind not in ("comment", "directive")),
                         None)
            return self.doc.stmts[first].start if first is not None else self.method_end()
        return self.doc.stmts[last].end

    def new_stmts_end(self) -> int:
        """After the last `x = new T()` of a control (VS puts all instantiations first)."""
        last = None
        for i, st in enumerate(self.doc.stmts):
            if st.kind in ("new", "decl") and i not in self.removed:
                last = i
        if last is None:
            return self.news_end()
        return self.doc.stmts[last].end

    # ---------------------------------------------------------------- renames
    def _renames(self, doc: DesignerDoc) -> dict[str, str]:
        base = Loader(doc, self.resx, extract=False).build()
        bnames = {c.name: c for c in base.controls if not c.props.get("_wfp")}
        cur = [c for c in self.form.controls if not c.props.get("_wfp")]
        cnames = {c.name for c in cur}
        removed = [n for n in bnames if n not in cnames]
        added = [c for c in cur if c.name not in bnames]
        out = {}
        for c in added:
            wf = c.props.get("_wf")
            if wf in removed and wf not in out:
                out[wf] = c.name
                removed.remove(wf)
        for c in added:
            if c.name in out.values():
                continue
            for r in removed:
                b = bnames[r]
                if b.type == c.type and all(b.props.get(k) == c.props.get(k)
                                            for k in ("Left", "Top", "Width", "Height", "Parent", "_wft")):
                    out[r] = c.name
                    removed.remove(r)
                    break
        return {o: n for o, n in out.items() if o != n and re.match(r"^[A-Za-z_]\w*$", n)}

    # ---------------------------------------------------------------- delete
    def _delete_control(self, name: str) -> None:
        doc = self.doc
        names = {name}
        c = doc.controls.get(name)
        if c is not None:
            # its items (menus) and tab pages go with it
            stack = [name]
            while stack:
                k = stack.pop()
                for it in doc.item_children.get(k, []):
                    if it not in names:
                        names.add(it)
                        stack.append(it)
            for tp in doc_tab_pages(doc, name):
                names.add(tp)
        self._delete_names(names)
        # its children are deleted by the designer too (they are absent from the form)

    def _delete_names(self, names: set[str]) -> None:
        doc = self.doc
        for i, st in enumerate(doc.stmts):
            if st.kind in ("comment", "directive") or not (st.refs & names):
                continue
            if st.kind in ("add", "items") and len(st.args) > 1 and not set(st.args) <= names:
                self._rewrite_list(i, [a for a in st.args if a not in names])
                continue
            self._remove(i)
            # the "// \n // name \n // " header of its block
            if st.kind == "prop" and st.owner in names:
                j = i
                hdr = []
                while j > 0 and doc.stmts[j - 1].kind == "comment" and len(hdr) < 3:
                    hdr.append(j - 1)
                    j -= 1
                if len(hdr) == 3 and doc.stmts[hdr[1]].text.strip(" /'") == st.owner:
                    for h in hdr:
                        self._remove(h)
        for n in names:
            f = doc.fields.get(n)
            if f is not None:
                self.edits.append((f[1], f[2], ""))
        if self.resx is not None:
            for n in names:
                for key in list(self.resx.names()):
                    if key.startswith(n + "."):
                        self.resx.remove(key)

    def _rewrite_list(self, idx: int, kids: list[str]) -> None:
        st = self.doc.stmts[idx]
        if st.kind == "add":
            parent = st.wtype
            recv = (f"{self.me()}{parent}." if parent else self.me()) + "Controls"
            if len(kids) == 1:
                self._replace(idx, self.doc.d.call(f"{recv}.Add", self.ref(kids[0])))
            else:
                arr = self.doc.d.new_array(self.T("Control"), [self.ref(k) for k in kids], st.indent)
                self._replace(idx, self.doc.d.call(f"{recv}.AddRange", arr))
        else:
            self._set_item_list(st.owner, kids, idx)

    # ---------------------------------------------------------------- property values
    def v_point(self, x, y) -> str:
        return self.doc.d.new(self.T("Point", DRAWING_NS), f"{int(x)}, {int(y)}")

    def v_size(self, w, h) -> str:
        return self.doc.d.new(self.T("Size", DRAWING_NS), f"{int(w)}, {int(h)}")

    def v_color(self, hexv: str) -> str:
        h = hexv.upper()
        name = _HEX_TO_NAME.get(h)
        if name and name in _PROPER:
            return f"{self.T('Color', DRAWING_NS)}.{_PROPER[name]}"
        r, g, b = int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)
        return f"{self.T('Color', DRAWING_NS)}.FromArgb({r}, {g}, {b})"

    def v_decimal(self, v: int) -> str:
        lo = int(v) & 0xFFFFFFFF
        lo = lo - (1 << 32) if lo >= 1 << 31 else lo
        neg = "-2147483648" if v < 0 else "0"
        if self.doc.d.lang == "vb":
            return f"New Decimal(New Integer() {{{abs(lo) if v >= 0 else -v}, 0, 0, {neg}}})"
        return f"new decimal(new int[] {{ {abs(lo) if v >= 0 else -v}, 0, 0, {neg} }})"

    def v_enum(self, typ: str, member: str, ns: str = FORMS_NS) -> str:
        return f"{self.T(typ, ns)}.{member}"

    def v_anchor(self, value: str) -> str:
        edges = [e.strip() for e in str(value).split(",") if e.strip() and e.strip() != "None"]
        if not edges:
            return self.v_enum("AnchorStyles", "None")
        order = [e for e in ("Top", "Bottom", "Left", "Right") if e in edges]
        return self.doc.d.enum_or([self.v_enum("AnchorStyles", e) for e in order], self.T("AnchorStyles"))

    def v_font(self, name: str, size: float, bold: bool, italic: bool) -> str:
        d = self.doc.d
        args = f"{d.lit_str(name)}, {d.lit_float(size)}"
        styles = [s for s, on in (("Bold", bold), ("Italic", italic)) if on]
        if styles:
            parts = [self.v_enum("FontStyle", s, DRAWING_NS) for s in styles]
            args += ", " + d.enum_or(parts, self.T("FontStyle", DRAWING_NS))
        return d.new(self.T("Font", DRAWING_NS), args)

    def set_prop(self, owner: str, prop: str, value: str | None, anchor_pos: int | None = None) -> None:
        """Set (value code) or remove (None) the statement `owner.prop = ...`."""
        doc = self.doc
        idx = doc._props_of(owner).get(prop)
        if idx is not None and idx in self.removed:
            idx = None
        if value is None:
            if idx is not None:
                self._remove(idx)
            return
        if idx is not None:
            self._replace_value(idx, value)
            return
        code = doc.d.assign(self.target(owner, prop), value)
        pos = anchor_pos if anchor_pos is not None else self.owner_block_end(owner)
        if pos is None:
            pos = self.form_block_start() if owner else self.end_pos()
        ind = self.ind
        self.insert(pos, self.line(code, ind))

    def set_resource(self, owner: str, prop: str, path: str, typ: str) -> None:
        """Image / Icon from a file into the .resx (+ the GetObject statement)."""
        key = f"{owner}.{prop}" if owner else f"$this.{prop}"
        if not path:
            self.set_prop(owner, prop, None)
            if self.resx is not None:
                self.resx.remove(key)
            return
        try:
            data = Path(path).read_bytes()
        except OSError:
            self.report.append(f"{owner or 'form'}.{prop}: cannot read {path}")
            return
        self.needs_resx = True
        if self.resx is None:
            self.resx = ResxFile.new(self.doc.path.with_name(self.doc.path.name.split(".")[0] + ".resx"))
        self.resx.set_bytes(key, data, ICON if prop == "Icon" else image_type_for(data))
        self._ensure_resources()
        cur = self.doc.value(owner, prop)
        if isinstance(cur, tuple) and cur[0] == "res" and cur[1] == key:
            return
        self.set_prop(owner, prop, self.doc.d.get_object(key, self.T("Icon" if prop == "Icon" else "Image",
                                                                         DRAWING_NS)))

    def _ensure_resources(self) -> None:
        if self.doc.resources_idx >= 0 or getattr(self, "_res_added", False):
            return
        self._res_added = True
        d = self.doc
        first = next((i for i, st in enumerate(d.stmts) if st.kind not in ("comment", "directive")), None)
        pos = d.stmts[first].start if first is not None else self.method_end()
        self.insert(pos, self.line(d.d.resources_decl(d.cls_name)))

    # ---------------------------------------------------------------- form
    def _form_props(self, b: dict, c: dict) -> None:
        d = self.doc.d
        off_changed = self.offset != self.form.extra.get("winforms", {}).get("offset", self.offset)
        if b.get("Text") != c.get("Text"):
            self.set_prop("", "Text", d.lit_str(str(c.get("Text", ""))))
        if (b.get("Width"), b.get("Height")) != (c.get("Width"), c.get("Height")) or off_changed:
            w, h = int(c["Width"]), int(c["Height"]) + self._new_offset()
            if "ClientSize" in self.doc.form_props or "Size" not in self.doc.form_props:
                self.set_prop("", "ClientSize", self.v_size(w, h))
            else:
                self.set_prop("", "Size", self.v_size(w + 16, h + 39))
        if b.get("BackColor") != c.get("BackColor"):
            self.set_prop("", "BackColor", self.v_color(c["BackColor"]) if c.get("BackColor") else None)
        if b.get("StartPosition") != c.get("StartPosition"):
            self.set_prop("", "StartPosition",
                          self.v_enum("FormStartPosition", c["StartPosition"]) if c["StartPosition"] != "Manual"
                          else self.v_enum("FormStartPosition", "Manual"))
        if b.get("FormBorderStyle") != c.get("FormBorderStyle"):
            self.set_prop("", "FormBorderStyle", None if c["FormBorderStyle"] == "Sizable"
                          else self.v_enum("FormBorderStyle", "FixedSingle"))
        if b.get("TopMost") != c.get("TopMost"):
            self.set_prop("", "TopMost", d.lit_bool(True) if c.get("TopMost") else None)
        if b.get("WindowState") != c.get("WindowState"):
            self.set_prop("", "WindowState", None if c.get("WindowState") != "Maximized"
                          else self.v_enum("FormWindowState", "Maximized"))
        if b.get("Icon") != c.get("Icon"):
            self.set_resource("", "Icon", c.get("Icon") or "", ICON)
        for k in ("Name",):
            if b.get(k) != c.get(k):
                self.report.append("Renaming the form class is not supported by the WinForms writer - "
                                   "rename it in the code (the Name was kept)")

    def _new_offset(self) -> int:
        """Menu/tool strip height of the CURRENT form (a menu added in the designer counts)."""
        off = 0
        cur = self.form
        for c in cur.controls:
            if c.type in ("MenuStrip", "ToolStrip") and not c.props.get("Parent"):
                if c.name in self.doc.controls:
                    size = self.doc.value(c.name, "Size")
                    if _enum_last(self.doc.value(c.name, "Dock")) not in ("", "Top"):
                        continue
                    off += _int(size[2]) if isinstance(size, tuple) and len(size) >= 3 else \
                        (24 if c.type == "MenuStrip" else 25)
                else:
                    off += 24 if c.type == "MenuStrip" else 25
        return off

    # ---------------------------------------------------------------- control update
    def _update_control(self, b: Control, c: Control) -> None:
        name = c.name
        doc = self.doc
        wt = short(doc.controls[name]["wtype"])
        bp, cp = b.props, c.props
        d = doc.d
        nt = c.type
        ct = CONTROL_TYPES[nt]
        changed = {k for k in set(bp) | set(cp) if k not in HIDDEN and bp.get(k) != cp.get(k)}
        if _rm.is_rm(nt):                    # RadIDE.Controls: mapped properties through the control map
            changed -= _rm.update_props(self, c, changed)
        new_off = self._new_offset()
        if new_off != self.offset and not cp.get("Parent") and not ct.nonvisual:
            changed |= {"Top"}
        if not changed:
            return
        dock = cp.get("Dock", "None")
        par = cp.get("Parent") or ""
        if par and doc.is_split(par) and ({"Left", "Top"} & changed) and                 self._net_parent(c) != doc.parent_expr.get(name):
            changed |= {"Parent"}          # moved to the other panel of a SplitContainer
        if {"Parent", "TabPage"} & changed:
            self._reparent(name, b, c)
            changed |= {"Left", "Top"}
        if not ct.nonvisual and ({"Left", "Top"} & changed) and dock == "None":
            self.set_prop(name, "Location", self.v_point(*self._native_xy(c)))
        if not ct.nonvisual and ({"Width", "Height"} & changed) and dock != "Fill":
            w, h = int(cp["Width"]), int(cp["Height"])
            old = doc.value(name, "Size")
            if dock in ("Top", "Bottom") and isinstance(old, tuple):
                w = _int(old[1])
            if dock in ("Left", "Right") and isinstance(old, tuple):
                h = _int(old[2])
            self.set_prop(name, "Size", self.v_size(w, h))
        if "Text" in changed and ct.has_text and nt != "StatusBar":
            self._set_text(name, str(cp.get("Text", "")))
        if {"FontName", "FontSize", "FontBold", "FontItalic"} & changed:
            old = _font_of(doc.value(name, "Font"))
            size = float(cp["FontSize"])
            if old and int(round(old[1])) == int(cp["FontSize"]):
                size = old[1]                 # keep 9.75F when only the style changed
            self.set_prop(name, "Font", self.v_font(cp["FontName"], size, cp["FontBold"], cp["FontItalic"]))
        for key in ("BackColor", "ForeColor"):
            if key in changed:
                self.set_prop(name, key, self.v_color(cp[key]) if cp.get(key) else None)
        if "Anchor" in changed:
            a = cp.get("Anchor") or "Top, Left"
            self.set_prop(name, "Anchor", None if a.replace(" ", "") in ("Top,Left", "Left,Top")
                          else self.v_anchor(a))
        if "Dock" in changed:
            self.set_prop(name, "Dock", None if dock == "None" else self.v_enum("DockStyle", dock))
        for key in ("Enabled", "Visible"):
            if key in changed:
                dflt = nt != "Timer" if key == "Enabled" else True
                self.set_prop(name, key, None if cp[key] == dflt else d.lit_bool(cp[key]))
        for key in ("ReadOnly", "Multiline"):
            if key in changed:
                dflt = wt == "RichTextBox" and key == "Multiline"
                self.set_prop(name, key, None if bool(cp[key]) == dflt else d.lit_bool(bool(cp[key])))
        if "Checked" in changed:
            if "CheckState" in doc.controls[name]["props"]:
                self.set_prop(name, "CheckState", self.v_enum("CheckState", "Checked" if cp["Checked"] else
                                                              "Unchecked"))
            self.set_prop(name, "Checked", d.lit_bool(True) if cp["Checked"] else None)
        if "TabIndex" in changed:
            self.set_prop(name, "TabIndex", str(int(cp["TabIndex"])))
        if "PasswordChar" in changed:
            self.set_prop(name, "UseSystemPasswordChar", None)
            self.set_prop(name, "PasswordChar", d.lit_char(cp["PasswordChar"]) if cp["PasswordChar"] else None)
        if "MaxLength" in changed:
            self.set_prop(name, "MaxLength", str(int(cp["MaxLength"])) if int(cp["MaxLength"] or 0) > 0 else None)
        if "TextAlign" in changed:
            self.set_prop(name, "TextAlign", self._align(nt, wt, cp["TextAlign"]))
        for key, dflt in (("Minimum", 0), ("Maximum", 100), ("Value", 0)):
            if key in changed and nt in ("ProgressBar", "NumericUpDown", "TrackBar"):
                v = int(cp[key])
                if nt == "NumericUpDown" and v != dflt:
                    self.set_prop(name, key, self.v_decimal(v))
                else:
                    self.set_prop(name, key, None if v == dflt else str(v))
        if "Interval" in changed:
            self.set_prop(name, "Interval", None if int(cp["Interval"]) == 100 else str(int(cp["Interval"])))
        if "Items" in changed and nt in ("ListBox", "ComboBox"):
            self._set_list_items(name, split_items(cp.get("Items", "")))
        if "Items" in changed and nt in ("MenuStrip", "ToolStrip"):
            self._menu_diff(name, bp.get("Items") or [], cp.get("Items") or [], nt)
        if "Text" in changed and nt == "StatusBar":
            self._status_text(name, str(cp.get("Text", "")))
        if "DropDownStyle" in changed:
            self.set_prop(name, "DropDownStyle", None if cp["DropDownStyle"] == "DropDown"
                          else self.v_enum("ComboBoxStyle", cp["DropDownStyle"]))
        if "Image" in changed and nt == "PictureBox":
            self.set_resource(name, "Image", cp.get("Image") or "", "")
        if "ToolTip" in changed:
            self._tooltip(name, cp.get("ToolTip") or "")
        if "TabPages" in changed and nt == "TabControl":
            self._tab_pages(name, split_items(cp.get("TabPages", "")))
        if "SelectedIndex" in changed and nt == "TabControl":
            self.set_prop(name, "SelectedIndex", None if not cp["SelectedIndex"] else str(int(cp["SelectedIndex"])))
        if "Format" in changed and nt == "DateTimePicker":
            self.set_prop(name, "Format", None if cp["Format"] == "Long"
                          else self.v_enum("DateTimePickerFormat", cp["Format"]))
        if "View" in changed and nt == "ListView":
            self.set_prop(name, "View", self.v_enum("View", cp["View"]))
        if "LinkColor" in changed and nt == "LinkLabel":
            self.set_prop(name, "LinkColor", self.v_color(cp["LinkColor"]) if cp.get("LinkColor") else None)
        for key in ("Filter", "Title", "FileName", "InitialDirectory"):
            if key in changed and nt in ("OpenFileDialog", "SaveFileDialog"):
                self.set_prop(name, key, d.lit_str(cp[key]) if cp[key] else None)
        handled = {"Left", "Top", "Width", "Height", "Text", "FontName", "FontSize", "FontBold", "FontItalic",
                   "BackColor", "ForeColor", "Anchor", "Dock", "Enabled", "Visible", "ReadOnly", "Multiline",
                   "Checked", "TabIndex", "PasswordChar", "MaxLength", "TextAlign", "Minimum", "Maximum", "Value",
                   "Interval", "Items", "DropDownStyle", "Image", "ToolTip", "TabPages", "SelectedIndex", "Format",
                   "View", "LinkColor", "Filter", "Title", "FileName", "InitialDirectory", "Parent", "TabPage",
                   "Name"}
        for k in sorted(changed - handled):
            self.report.append(f"{name}.{k}: no WinForms mapping - change not written")

    def _set_text(self, owner: str, text: str) -> None:
        cur = self.doc.value(owner, "Text")
        if isinstance(cur, tuple) and cur[0] == "resstr" and self.resx is not None:
            self.resx.set_string(cur[1], text)
            return
        if owner in self.doc.apply_res and "Text" not in self.doc._props_of(owner) and self.resx is not None:
            self.resx.set_string(f"{self.doc.apply_res[owner]}.Text", text)
            return
        self.set_prop(owner, "Text", self.doc.d.lit_str(text))

    def _align(self, nt: str, wt: str, al: str) -> str | None:
        if nt == "TextBox" or wt in ("TextBox", "MaskedTextBox", "NumericUpDown"):
            return None if al == "Left" else self.v_enum("HorizontalAlignment", al)
        member = {"Left": "MiddleLeft", "Center": "MiddleCenter", "Right": "MiddleRight"}[al]
        if nt == "Label" and al == "Left":
            return None
        if nt == "Button" and al == "Center":
            return None
        if nt == "Label":
            member = {"Center": "TopCenter", "Right": "TopRight"}.get(al, member)
        return self.v_enum("ContentAlignment", member, DRAWING_NS)

    def _set_list_items(self, owner: str, items: list[str]) -> None:
        d = self.doc.d
        idx = self.doc.list_items.get(owner)
        recv = f"{self.ref(owner)}.Items.AddRange"
        if not items:
            if idx is not None:
                self._remove(idx)
            return
        ind = self.doc.stmts[idx].indent if idx is not None else self.ind
        arr = d.new_array("object" if d.lang == "cs" else "Object", [d.lit_str(x) for x in items], ind)
        code = d.call(recv, arr)
        if idx is not None:
            self._replace(idx, code)
        else:
            pos = self.owner_block_end(owner) or self.form_block_start()
            # VS: Items.AddRange right after FormattingEnabled / before Location
            loc = self.doc._props_of(owner).get("Location")
            if loc is not None:
                pos = self.doc.stmts[loc].start
            self.insert(pos, self.line(code))

    def _tooltip(self, owner: str, text: str) -> None:
        d = self.doc.d
        cur = self.doc.tooltips.get(owner)
        if cur is not None:
            if text:
                self._replace(cur[1], d.call(f"{self.ref(cur[2])}.SetToolTip", f"{self.ref(owner)}, "
                                                                                   f"{d.lit_str(text)}"))
            else:
                self._remove(cur[1])
            return
        if not text:
            return
        tips = [n for n, c in self.doc.controls.items() if short(c["wtype"]) == "ToolTip"]
        if not tips:
            # create toolTip1 (a component of this.components)
            tips = ["toolTip1" if d.lang == "cs" else "ToolTip1"]
            self._new_component(tips[0], "ToolTip")
            self.doc.controls.setdefault(tips[0], {"wtype": "ToolTip", "new": -1, "props": {}})
        pos = self.owner_block_end(owner) or self.form_block_start()
        self.insert(pos, self.line(d.call(f"{self.ref(tips[0])}.SetToolTip", f"{self.ref(owner)}, "
                                                                              f"{d.lit_str(text)}")))

    def _new_component(self, name: str, typ: str) -> None:
        d = self.doc.d
        self._ensure_components()
        self.insert(self.new_stmts_end(), self.line(d.assign(self.ref(name),
                                                             d.new(self.T(typ), self.ref("components")))))
        self._add_field(name, self.T(typ))

    def _ensure_components(self) -> None:
        if self.doc.components_idx >= 0 or getattr(self, "_comp_added", False):
            return
        self._comp_added = True
        first = next((i for i, st in enumerate(self.doc.stmts) if st.kind not in ("comment", "directive")), None)
        pos = self.doc.stmts[first].start if first is not None else self.method_end()
        if self.doc.resources_idx >= 0:
            pos = self.doc.stmts[self.doc.resources_idx].end
        self.insert(pos, self.line(self.doc.d.components_new()))

    # ---------------------------------------------------------------- reparent
    def _reparent(self, name: str, b: Control, c: Control) -> None:
        doc = self.doc
        # remove from the old parent's Controls.Add
        for i, st in enumerate(doc.stmts):
            if st.kind == "add" and name in st.args and st.wtype != "TabPages":
                if len(st.args) > 1:
                    self._rewrite_list(i, [a for a in st.args if a != name])
                else:
                    self._remove(i)
        self._add_to_parent(name, self._net_parent(c))

    def _native_xy(self, c: Control) -> tuple[int, int]:
        """Location of a control in .NET coordinates (relative to its real parent)."""
        p = c.props
        x, y = int(p.get("Left", 0)), int(p.get("Top", 0))
        if not p.get("Parent"):
            return x, y + self._new_offset()
        np = self._net_parent(c)
        if self.doc.is_split(p["Parent"]) and np.endswith(".Panel2"):
            ox, oy = self.doc.split_offset(np.split(".")[0])
            return x - ox, y - oy
        return x, y

    def _net_parent(self, c: Control) -> str:
        par = c.props.get("Parent") or ""
        if not par:
            return ""
        pc = self.form.find(par)
        if pc is not None and pc.props.get("_wfp"):          # pseudo panel: split1.Panel2
            return f"{pc.props.get('Parent') or pc.props['_wfp']}.{par.rsplit('.', 1)[-1]}"
        if self.doc.is_split(par):
            # SplitContainer: children live on Panel1 / Panel2 (Controls.Add on the container throws)
            ox, oy = self.doc.split_offset(par)
            x, y = int(c.props.get("Left", 0)), int(c.props.get("Top", 0))
            return f"{par}.Panel2" if (ox and x >= ox) or (oy and y >= oy) else f"{par}.Panel1"
        pc = self.form.find(par)
        if pc is not None and pc.type == "TabControl":
            pages = doc_tab_pages(self.doc, par) + getattr(self, "_new_pages", {}).get(par, [])
            i = int(c.props.get("TabPage", 0) or 0)
            if pages:
                return pages[min(i, len(pages) - 1)]
        return par

    def _add_to_parent(self, name: str, parent: str, front: bool = True) -> None:
        d = self.doc.d
        recv = (f"{self.ref(parent)}." if parent else self.me()) + "Controls.Add"
        code = self.line(d.call(recv, self.ref(name)))
        base = parent.split(".")[0]
        adds = [i for i in self.doc.adds.get(base, []) if self.doc.stmts[i].wtype != "TabPages"
                and ("." not in parent or self.doc.stmts[i].wtype == parent)]
        parent = base if "." in parent and not adds else parent
        if adds:
            pos = self.doc.stmts[adds[-1]].end
        elif parent == "":
            cs = self.doc.form_props.get("ClientSize")
            pos = self.doc.stmts[cs].end if cs is not None else (self.owner_block_end("") or self.end_pos())
            nm = self.doc.form_props.get("Name")
            if cs is None and nm is not None:
                pos = self.doc.stmts[nm].start
        elif parent in getattr(self, "_new_blocks", {}):
            self._new_blocks[parent].append(code)
            return
        else:
            # first statement of the parent's block (after its comment header)
            idxs = [i for i, st in enumerate(self.doc.stmts) if st.owner == parent and st.kind == "prop"]
            pos = self.doc.stmts[idxs[0]].start if idxs else self.form_block_start()
        self.insert(pos, code)

    # ---------------------------------------------------------------- new controls
    def _add_field(self, name: str, typ: str) -> None:
        d = self.doc
        line = self.doc.d.field_decl(name, typ)
        fields = {n: f for n, f in d.fields.items() if n != "components"}
        if fields:
            last = max(fields.values(), key=lambda f: f[2])
            ind = re.match(r"[ \t]*", d.text[last[1]:]).group(0)
            pos = last[2]
            if d.text[pos - 1:pos] != "\n":
                line = self.nl + ind + line
                self.insert(pos, line)
                return
            self.insert(pos, f"{ind}{line}{self.nl}")
            return
        pos, prefix, ind = self.doc.d.field_insert_point(d, self.nl)
        if getattr(self, "_field_prefix_done", False):
            prefix = ""
        self._field_prefix_done = True
        self.insert(pos, f"{prefix}{ind}{line}{self.nl}")

    def _add_controls(self, ctrls: list[Control]) -> None:
        d = self.doc.d
        self._new_blocks: dict[str, list[str]] = {c.name: [] for c in ctrls}
        news, blocks = [], []
        if any(not CONTROL_TYPES[c.type].nonvisual for c in ctrls) and self.doc.suspend_idx < 0 and \
                not getattr(self, "_suspend_added", False):
            self._suspend_added = True
            self._layout_calls = True
        tab_next = max([int(c.props.get("TabIndex", 0) or 0) for c in self.form.controls
                        if c.name not in self._new_blocks] or [-1]) + 1
        new_names = {c.name for c in ctrls}
        for c in ctrls:
            wt = c.props.get("_wft") if c.props.get("_wft") and c.type == "Panel" else \
                (NEUTRAL_TO_WF.get(c.type) or _rm.wf_type(c.type))
            sw = short(wt)
            typ = self.T(sw) if "." not in wt else wt
            args = self.ref("components") if sw in COMPONENT_TYPES else ""
            if args:
                self._ensure_components()
            news.append(self.line(d.assign(self.ref(c.name), d.new(typ, args))))
            self._add_field(c.name, typ)
            extra_news, block = self._control_block(c, sw, tab_next)
            news += extra_news
            if not CONTROL_TYPES[c.type].nonvisual and c.props.get("TabIndex", 0) in (0, None):
                tab_next += 1
            blocks.append((c, block))
        # instantiations
        self.insert(self.new_stmts_end(), "".join(news))
        if getattr(self, "_layout_calls", False):
            self.insert(self.new_stmts_end(), self.line(d.call(f"{self.me()}SuspendLayout")))
            self._layout_calls = False
            self._resume_needed = True
        # property blocks, before the form's block; Controls.Add of children land in their parent's block
        out = []
        for c, block in blocks:
            par = self._net_parent(c)
            if not CONTROL_TYPES[c.type].nonvisual and c.type not in ("MenuStrip",) or c.type == "MenuStrip":
                if CONTROL_TYPES[c.type].nonvisual and c.type not in ("MenuStrip", "ToolStrip"):
                    pass
                elif par in new_names or par in getattr(self, "_new_page_names", set()):
                    self._new_blocks.setdefault(par, []).append(self.line(d.call(f"{self.ref(par)}.Controls.Add",
                                                                                  self.ref(c.name))))
                else:
                    self._add_to_parent(c.name, par)
            hdr = [self.line(d.comment_line("")), self.line(d.comment_line(c.name)), self.line(d.comment_line(""))]
            out.append((c, hdr, block))
        text = ""
        for c, hdr, block in out:
            adds = self._new_blocks.get(c.name, [])
            text += "".join(hdr) + "".join(adds) + "".join(block)
        text += "".join(str(x) for x in getattr(self, "_page_blocks", []))
        self.insert(self.form_block_start(), text)
        if any(c.type == "MenuStrip" for c in ctrls) and "MainMenuStrip" not in self.doc.form_props:
            m = next(c for c in ctrls if c.type == "MenuStrip")
            self.set_prop("", "MainMenuStrip", self.ref(m.name))
        if getattr(self, "_resume_needed", False) and self.doc.resume_idx < 0:
            self._resume_text = self.line(d.call(f"{self.me()}ResumeLayout", d.lit_bool(False))) +                 self.line(d.call(f"{self.me()}PerformLayout"))
            self._resume_pos = self.method_end()
            self.insert(self._resume_pos, self._resume_text)

    def _control_block(self, c: Control, sw: str, tab_next: int) -> tuple[list[str], list[str]]:
        """(extra instantiation lines, property lines) of a new control, VS order (alphabetical)."""
        d = self.doc.d
        p = c.props
        nt = c.type
        ct = CONTROL_TYPES[nt]
        props: dict[str, str] = {}
        extra_news: list[str] = []
        pre: list[str] = []
        if not ct.nonvisual or nt in ("MenuStrip", "ToolStrip"):
            nx, top = self._native_xy(c)
            if nt in ("MenuStrip", "ToolStrip"):
                props["Location"] = self.v_point(0, 24 if nt == "ToolStrip" and self.form.menu() else 0)
                props["Size"] = self.v_size(self.form.props.get("Width", 300), 24 if nt == "MenuStrip" else 25)
            else:
                if p.get("Dock", "None") == "None":
                    props["Location"] = self.v_point(nx, top)
                props["Size"] = self.v_size(p.get("Width", 75), p.get("Height", 23))
            ti = p.get("TabIndex", 0)
            props["TabIndex"] = str(int(ti) if ti else tab_next)
        if sw not in NONVISUAL_WF and not _rm.is_component(nt):   # components (Timer, ToolTip, dialogs...) have no Name
            props["Name"] = d.lit_str(c.name)
        if _rm.is_rm(nt):                    # RadIDE.Controls: the mapped properties (Kind, Tabs, Value ...)
            props.update(_rm.new_props(self, c))
        if ct.has_text and not ct.nonvisual and nt != "StatusBar":
            props["Text"] = d.lit_str(str(p.get("Text", "")))
        if nt in ("MenuStrip", "ToolStrip"):
            props["Text"] = d.lit_str(c.name)
        if sw in UVSBC:
            props["UseVisualStyleBackColor"] = d.lit_bool(True)
        # Label/LinkLabel: no AutoSize = true (VS default) - the RAD designer draws the fixed Size it stores
        if sw in ("ListBox", "ComboBox"):
            props["FormattingEnabled"] = d.lit_bool(True)
        if "FontName" in p:
            base_font = self._ambient_font(c)
            mine = (p["FontName"], int(p["FontSize"]), bool(p["FontBold"]), bool(p["FontItalic"]))
            dflt = ct.default_props(c.name)
            untouched = mine == (dflt.get("FontName"), int(dflt.get("FontSize", 0) or 0), False, False)
            if base_font != mine and not untouched:      # the toolbox default = inherit the form's font
                name, size = p["FontName"], float(p["FontSize"])
                if (name, int(size)) == (dflt.get("FontName"), int(dflt.get("FontSize", 0) or 0)):
                    name, size = base_font[0], float(base_font[1])     # only Bold / Italic was set
                    amb = _font_of(self.doc.value("", "Font"))
                    if amb is not None and int(round(amb[1])) == int(size):
                        size = amb[1]                                  # keep 8.25F
                    elif name == "Microsoft Sans Serif" and int(size) == 8:
                        size = 8.25
                props["Font"] = self.v_font(name, size, p["FontBold"], p["FontItalic"])
        for key in ("BackColor", "ForeColor"):
            if p.get(key):
                props[key] = self.v_color(p[key])
        if p.get("Anchor") and p["Anchor"].replace(" ", "") not in ("Top,Left", "Left,Top"):
            props["Anchor"] = self.v_anchor(p["Anchor"])
        if p.get("Dock", "None") not in ("None", None, "") and nt not in ("MenuStrip", "ToolStrip"):
            props["Dock"] = self.v_enum("DockStyle", p["Dock"])
        if nt == "StatusBar":
            props.pop("Location", None)
        if p.get("Enabled") is False and nt != "Timer":
            props["Enabled"] = d.lit_bool(False)
        if nt == "Timer" and p.get("Enabled"):
            props["Enabled"] = d.lit_bool(True)
        if p.get("Visible") is False:
            props["Visible"] = d.lit_bool(False)
        if p.get("ReadOnly"):
            props["ReadOnly"] = d.lit_bool(True)
        if p.get("Multiline"):
            props["Multiline"] = d.lit_bool(True)
        if p.get("Checked") and nt in ("CheckBox", "RadioButton"):
            props["Checked"] = d.lit_bool(True)
        if p.get("PasswordChar"):
            props["PasswordChar"] = d.lit_char(p["PasswordChar"])
        if int(p.get("MaxLength", 0) or 0) > 0:
            props["MaxLength"] = str(int(p["MaxLength"]))
        if "TextAlign" in p:
            al = self._align(nt, sw, p["TextAlign"])
            if al:
                props["TextAlign"] = al
        for key, dflt in (("Minimum", 0), ("Maximum", 100), ("Value", 0)):
            if key in p and nt in ("ProgressBar", "NumericUpDown", "TrackBar") and int(p[key]) != dflt:
                props[key] = str(int(p[key]))
        if nt == "Timer" and int(p.get("Interval", 100)) != 100:
            props["Interval"] = str(int(p["Interval"]))
        if nt == "ComboBox" and p.get("DropDownStyle") == "DropDownList":
            props["DropDownStyle"] = self.v_enum("ComboBoxStyle", "DropDownList")
        if nt == "DateTimePicker" and p.get("Format") in ("Short", "Time"):
            props["Format"] = self.v_enum("DateTimePickerFormat", p["Format"])
        if nt == "ListView":
            props["View"] = self.v_enum("View", p.get("View", "Details"))
        if nt in ("OpenFileDialog", "SaveFileDialog"):
            for key in ("Filter", "Title", "FileName", "InitialDirectory"):
                if p.get(key):
                    props[key] = d.lit_str(p[key])
            props.pop("Name", None)
        if nt == "PictureBox" and p.get("Image"):
            try:
                data = Path(p["Image"]).read_bytes()
                if self.resx is None:
                    self.resx = ResxFile.new(self.doc.path.with_name(self.doc.path.name.split(".")[0] + ".resx"))
                self.resx.set_bytes(f"{c.name}.Image", data, image_type_for(data))
                self._ensure_resources()
                props["Image"] = d.get_object(f"{c.name}.Image", self.T("Image", DRAWING_NS))
                self.needs_resx = True
            except OSError:
                self.report.append(f"{c.name}.Image: cannot read {p['Image']}")
        if nt in ("ListBox", "ComboBox") and split_items(p.get("Items", "")):
            arr = d.new_array("object" if d.lang == "cs" else "Object",
                              [d.lit_str(x) for x in split_items(p["Items"])], self.ind)
            pre.append(self.line(d.call(f"{self.ref(c.name)}.Items.AddRange", arr)))
        if nt in ("MenuStrip", "ToolStrip"):
            extra_news, item_blocks, top = self._new_menu_items(c.name, p.get("Items") or [], nt)
            if top:
                arr = d.new_array(self.T("ToolStripItem"), [self.ref(x) for x in top], self.ind)
                pre.append(self.line(d.call(f"{self.ref(c.name)}.Items.AddRange", arr)))
            self._page_blocks = getattr(self, "_page_blocks", []) + item_blocks
        if nt == "StatusBar":
            lbl = self._unique("toolStripStatusLabel")
            extra_news.append(self.line(d.assign(self.ref(lbl), d.new(self.T("ToolStripStatusLabel")))))
            self._add_field(lbl, self.T("ToolStripStatusLabel"))
            pre.append(self.line(d.call(f"{self.ref(c.name)}.Items.AddRange",
                                        d.new_array(self.T("ToolStripItem"), [self.ref(lbl)], self.ind))))
            self._page_blocks = getattr(self, "_page_blocks", []) + [
                self.line(d.comment_line("")), self.line(d.comment_line(lbl)), self.line(d.comment_line("")),
                self.line(d.assign(self.target(lbl, "Name"), d.lit_str(lbl))),
                self.line(d.assign(self.target(lbl, "Text"), d.lit_str(str(p.get("Text", "")))))]
        if nt == "TabControl":
            pages = split_items(p.get("TabPages", "")) or ["TabPage1"]
            names = []
            for i, txt in enumerate(pages):
                pn = self._unique("tabPage" if d.lang == "cs" else "TabPage")
                names.append(pn)
                extra_news.append(self.line(d.assign(self.ref(pn), d.new(self.T("TabPage")))))
                self._add_field(pn, self.T("TabPage"))
                pre.append(self.line(d.call(f"{self.ref(c.name)}.Controls.Add", self.ref(pn))))
            self._new_pages = getattr(self, "_new_pages", {})
            self._new_pages[c.name] = names
            self._new_page_names = getattr(self, "_new_page_names", set()) | set(names)
            for i, (pn, txt) in enumerate(zip(names, pages)):
                self._new_blocks.setdefault(pn, [])
                self._page_blocks = getattr(self, "_page_blocks", []) + [_Deferred(self, pn, txt, i)]
        if p.get("ToolTip"):
            self._tooltip(c.name, p["ToolTip"])
        lines = list(pre)
        for k in sorted(props):
            lines.append(self.line(d.assign(self.target(c.name, k), props[k])))
        lines += self._new_wires(c.name)
        return extra_news, lines

    def _ambient_font(self, c: Control):
        par = c.props.get("Parent") or ""
        pc = self.form.find(par) if par else None
        if pc is not None and "FontName" in pc.props:
            return (pc.props["FontName"], int(pc.props["FontSize"]), bool(pc.props["FontBold"]),
                    bool(pc.props["FontItalic"]))
        f = _font_of(self.doc.value("", "Font"))
        if f is None:
            n, s = _default_font(self.doc)
            f = (n, s, False, False)
        return (f[0], int(round(f[1])), f[2], f[3])

    def _unique(self, base: str) -> str:
        taken = {c.name.lower() for c in self.form.controls} | {n.lower() for n in self.doc.fields} | \
            {n.lower() for n in self.doc.items} | {n.lower() for n in self.doc.tabpages} | \
            {n.lower() for n in getattr(self, "_taken", set())} | \
            {n.lower() for c in self.form.controls if isinstance(c.props.get("Items"), list)
             for n in menu_names(c.props["Items"])}
        i = 1
        while f"{base}{i}".lower() in taken:
            i += 1
        name = f"{base}{i}"
        self._taken = getattr(self, "_taken", set()) | {name}
        return name

    # ---------------------------------------------------------------- menus
    def _item_name(self, it: dict) -> str:
        n = it.get("Name") or ""
        if n and re.match(r"^[A-Za-z_]\w*$", n):
            return n
        return self._unique("toolStripMenuItem")

    def _new_menu_items(self, owner: str, items: list, nt: str, depth: int = 0):
        """Declarations + blocks for items that do not exist in the file yet; returns (news, blocks, names)."""
        d = self.doc.d
        news, blocks, names = [], [], []
        for it in items or []:
            n = self._item_name(it)
            names.append(n)
            if n in self.doc.items:
                # existing item: only its new sub items need declarations and blocks
                kid_news, kid_blocks, _kids = self._new_menu_items(n, it.get("Items") or [], nt, depth + 1)
                news += kid_news
                blocks += kid_blocks
                continue
            sep = it.get("Text") == "-"
            typ = "ToolStripSeparator" if sep else ("ToolStripButton" if nt == "ToolStrip" and depth == 0
                                                    else "ToolStripMenuItem")
            news.append(self.line(d.assign(self.ref(n), d.new(self.T(typ)))))
            self._add_field(n, self.T(typ))
            kid_news, kid_blocks, kids = self._new_menu_items(n, it.get("Items") or [], nt, depth + 1)
            news += kid_news
            blk = [self.line(d.comment_line("")), self.line(d.comment_line(n)), self.line(d.comment_line(""))]
            if kids:
                blk.append(self.line(d.call(f"{self.ref(n)}.DropDownItems.AddRange",
                                            d.new_array(self.T("ToolStripItem"), [self.ref(k) for k in kids],
                                                        self.ind))))
            blk.append(self.line(d.assign(self.target(n, "Name"), d.lit_str(n))))
            if not sep:
                blk.append(self.line(d.assign(self.target(n, "Text"), d.lit_str(str(it.get("Text", ""))))))
                if typ == "ToolStripButton":
                    blk.append(self.line(d.assign(self.target(n, "DisplayStyle"),
                                                  self.v_enum("ToolStripItemDisplayStyle", "Text"))))
            blk += self._new_wires(n)
            blocks += blk + kid_blocks
        return news, blocks, names

    def _menu_diff(self, owner: str, old: list, new: list, nt: str) -> None:
        d = self.doc.d
        old_names = set(menu_names(old))
        new_names = set(menu_names(new))
        gone = {n for n in old_names - new_names if n in self.doc.items}
        if gone:
            self._delete_names(gone)
        # texts of kept items
        def walk(items):
            for it in items or []:
                yield it
                yield from walk(it.get("Items"))
        old_by = {it.get("Name"): it for it in walk(old)}
        for it in walk(new):
            n = it.get("Name")
            if n in old_by and n in self.doc.items and it.get("Text") != old_by[n].get("Text") and \
                    it.get("Text") != "-":
                self.set_prop(n, "Text", d.lit_str(str(it.get("Text", ""))))
        # new items + item lists
        news, blocks, top = self._new_menu_items(owner, new, nt)
        if news:
            self.insert(self.new_stmts_end(), "".join(news))
        if blocks:
            self.insert(self.form_block_start(), "".join(blocks))
        self._sync_lists(owner, new, top)

    def _sync_lists(self, owner: str, items: list, names: list[str]) -> None:
        cur = [n for n in self.doc.item_children.get(owner, [])]
        if names != cur:
            self._set_item_list(owner, names, self.doc.item_lists.get(owner))
        for it, n in zip(items or [], names):
            if n in self.doc.items and (it.get("Items") or self.doc.item_children.get(n)):
                kids = [self._item_name(k) if k.get("Name") else None for k in it.get("Items") or []]
                kids = [k for k in kids if k]
                self._sync_lists(n, it.get("Items") or [], kids)

    def _set_item_list(self, owner: str, names: list[str], idx: int | None) -> None:
        d = self.doc.d
        is_item = owner in self.doc.items
        recv = f"{self.ref(owner)}.{'DropDownItems' if is_item else 'Items'}.AddRange"
        if not names:
            if idx is not None:
                self._remove(idx)
            return
        ind = self.doc.stmts[idx].indent if idx is not None else self.ind
        code = d.call(recv, d.new_array(self.T("ToolStripItem"), [self.ref(n) for n in names], ind))
        if idx is not None:
            self._replace(idx, code)
        else:
            pos = None
            idxs = [i for i, st in enumerate(self.doc.stmts) if st.owner == owner and st.kind == "prop"]
            if idxs:
                pos = self.doc.stmts[idxs[0]].start
            self.insert(pos if pos is not None else self.form_block_start(), self.line(code))

    def _status_text(self, owner: str, text: str) -> None:
        labels = [k for k in self.doc.item_children.get(owner, []) if k in self.doc.items]
        if labels:
            self.set_prop(labels[0], "Text", self.doc.d.lit_str(text))
        else:
            self.report.append(f"{owner}: status text needs a ToolStripStatusLabel - add one in the code")

    # ---------------------------------------------------------------- tab pages
    def _tab_pages(self, owner: str, texts: list[str]) -> None:
        d = self.doc.d
        pages = doc_tab_pages(self.doc, owner)
        for pn, txt in zip(pages, texts):
            cur = self.doc.value(pn, "Text")
            if cur != txt:
                self.set_prop(pn, "Text", d.lit_str(txt))
        if len(texts) > len(pages):
            add_stmts = [i for i, st in enumerate(self.doc.stmts) if st.kind == "add" and st.owner == owner]
            pos_add = self.doc.stmts[add_stmts[-1]].end if add_stmts else None
            news, blocks, adds = [], [], []
            for i, txt in enumerate(texts[len(pages):], start=len(pages)):
                pn = self._unique("tabPage" if d.lang == "cs" else "TabPage")
                news.append(self.line(d.assign(self.ref(pn), d.new(self.T("TabPage")))))
                self._add_field(pn, self.T("TabPage"))
                adds.append(self.line(d.call(f"{self.ref(owner)}.Controls.Add", self.ref(pn))))
                blocks.append(_Deferred(self, pn, txt, i).text())
            self.insert(self.new_stmts_end(), "".join(news))
            if pos_add is not None:
                self.insert(pos_add, "".join(adds))
            else:
                self.insert(self.form_block_start(), "".join(adds))
            self.insert(self.form_block_start(), "".join(blocks))
        elif len(texts) < len(pages):
            gone = set(pages[len(texts):])
            kids = {k for pn in gone for k in self.doc.tabpages[pn].get("kids", [])}
            if kids & {c.name for c in self.form.controls}:
                self.report.append(f"{owner}: removed tab pages still had controls - pages kept")
            else:
                self._delete_names(gone)

    # ---------------------------------------------------------------- events
    def _wire_code(self, owner: str, event: str, meth: str) -> str:
        delegate = (EVENT_SIG.get(event) or _rm.event_signature(event) or ("EventHandler", ""))[0]
        dtype = "System.EventHandler" if delegate == "EventHandler" else delegate if "." in delegate else self.T(delegate)
        return self.doc.d.wire(self.ref(owner), event, meth, dtype)

    def _new_wires(self, owner: str) -> list[str]:
        """Wiring lines of new handlers of a control created in this save (C# only)."""
        if self.doc.d.lang != "cs":
            return []
        ev = (self.form.extra.get("winforms") or {}).get("new_events") or {}
        out = []
        self._wired = getattr(self, "_wired", set())
        for key, meth in ev.items():
            o, _, event = key.rpartition(".")
            if o == owner and key not in self._wired:
                self._wired.add(key)
                out.append(self.line(self._wire_code(owner, event, meth)))
        return out

    def _events(self) -> None:
        wf = self.form.extra.get("winforms") or {}
        ev = wf.get("new_events") or {}
        if not ev or self.doc.d.lang != "cs":
            return
        have = {(o, e) for o, e, _m, _i in self.doc.events}
        names = {c.name for c in self.form.controls}
        items = set(self.doc.items) | {n for c in self.form.controls
                                       if isinstance(c.props.get("Items"), list)
                                       for n in menu_names(c.props["Items"])}
        done = getattr(self, "_wired", set())
        for key, meth in ev.items():
            owner, _, event = key.rpartition(".")
            if owner == self.form.name:
                owner = ""
            if (owner, event) in have or key in done:
                continue
            if owner and owner not in names and owner not in items:
                continue
            code = self._wire_code(owner, event, meth)
            pos = self.owner_block_end(owner)
            if pos is None:
                pos = self.form_block_start() if owner else self.end_pos()
            if pos == getattr(self, "_resume_pos", None) and self._resume_text in self.inserts.get(pos, []):
                # a ResumeLayout added by this save closes the method: the wiring goes in front of it
                lst = self.inserts[pos]
                lst.insert(lst.index(self._resume_text), self.line(code))
                continue
            self.insert(pos, self.line(code))


class _Deferred:
    """Property block of a new TabPage (text produced when the page list is known)."""

    def __init__(self, r: Renderer, name: str, text: str, index: int):
        self.r, self.name, self.title, self.index = r, name, text, index

    def text(self) -> str:
        r, d = self.r, self.r.doc.d
        lines = [r.line(d.comment_line("")), r.line(d.comment_line(self.name)), r.line(d.comment_line(""))]
        lines += r._new_blocks.get(self.name, []) if hasattr(r, "_new_blocks") else []
        lines += [r.line(d.assign(r.target(self.name, "Location"), r.v_point(4, 24))),
                  r.line(d.assign(r.target(self.name, "Name"), d.lit_str(self.name))),
                  r.line(d.assign(r.target(self.name, "Padding"),
                                  d.new(r.T("Padding"), "3"))),
                  r.line(d.assign(r.target(self.name, "TabIndex"), str(self.index))),
                  r.line(d.assign(r.target(self.name, "Text"), d.lit_str(self.title))),
                  r.line(d.assign(r.target(self.name, "UseVisualStyleBackColor"), d.lit_bool(True)))]
        return "".join(lines)

    def __str__(self):
        return self.text()

    def __add__(self, other):
        return self.text() + other

    def __radd__(self, other):
        return other + self.text()


def _lhs(stmt_text: str, lang: str) -> str | None:
    """Left-hand side of an assignment statement (text kept verbatim)."""
    masked = mask_cs(stmt_text) if lang == "cs" else _mask_vb(stmt_text)
    depth = 0
    for i, ch in enumerate(masked):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "=" and depth == 0 and masked[i + 1:i + 2] != "=" and masked[i - 1:i] not in "!<>+-=":
            return stmt_text[:i].rstrip()
    return None


def _mask_vb(s: str) -> str:
    out = list(s)
    i = 0
    while i < len(s):
        if s[i] == '"':
            j = i + 1
            while j < len(s):
                if s[j] == '"':
                    if s[j + 1:j + 2] == '"':
                        j += 2
                        continue
                    break
                j += 1
            for k in range(i, min(j + 1, len(s))):
                out[k] = " "
            i = j + 1
            continue
        if s[i] == "'":                      # comment: to the end of the line
            k = i
            while k < len(s) and s[k] != "\n":
                out[k] = " "
                k += 1
            i = k
            continue
        i += 1
    return "".join(out)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s.rstrip(";"))


def _apply_renames(doc: DesignerDoc, renames: dict[str, str]) -> str:
    """Rename identifiers in InitializeComponent + field declarations (strings: only "old" / "old.x")."""
    text = doc.text
    rx = re.compile(r"(?<![\w$])(" + "|".join(re.escape(o) for o in renames) + r")\b")
    is_vb = doc.d.lang == "vb"
    spans = [(doc.ic0, doc.ic1)] + [(f[1], f[2]) for n, f in doc.fields.items() if n in renames]
    out = text
    for a, b in sorted(spans, reverse=True):
        seg = out[a:b]
        masked = _mask_vb(seg) if is_vb else mask_cs(seg)

        def code_sub(m, seg=seg, masked=masked):
            return renames[m.group(1)] if masked[m.start():m.end()] == m.group(0) else m.group(0)
        seg2 = rx.sub(lambda m: code_sub(m) if (is_vb and True) else code_sub(m), seg) if not is_vb else \
            re.sub(r"(?i)(?<![\w$])(" + "|".join(re.escape(o) for o in renames) + r")\b",
                   lambda m: next((renames[o] for o in renames if o.lower() == m.group(1).lower()), m.group(1))
                   if masked[m.start():m.end()] == m.group(0) else m.group(0), seg)
        # strings: "old" and "old.Prop" (Name / resource keys)
        for o, n in renames.items():
            seg2 = re.sub(r'"' + re.escape(o) + r'(\.[\w.]+)?"', lambda m, n=n: f'"{n}{m.group(1) or ""}"', seg2)
            # the "// button1" / "'Button1" header of its property block
            seg2 = re.sub(r"(?m)^([ \t]*(?://|')[ \t]*)" + re.escape(o) + r"([ \t]*\r?)$",
                          lambda m, n=n: f"{m.group(1)}{n}{m.group(2)}", seg2)
        out = out[:a] + seg2 + out[b:]
    return out

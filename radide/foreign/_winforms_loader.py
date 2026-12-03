"""Designer document -> neutral form model (winforms_cs.py)."""
from __future__ import annotations

import hashlib
import math
import os
import re
from pathlib import Path

from ..controls import CONTROL_TYPES, format_anchor
from ..model import Control, Form
from .resx import ResxFile, image_ext
from ..importers.exe.dotnet import _lit
from . import winforms_rm as _rm
from ._winforms_tables import COMPONENT_TYPES, LAYOUT_PANELS, NONVISUAL_WF, WF_TO_NEUTRAL, _color_hex, _enum_last, short
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._winforms_doc import DesignerDoc


_VALUE_TYPES = {"Point", "PointF", "Size", "SizeF", "Font", "Padding", "Rectangle", "Icon", "Bitmap", "Cursor",
                "Color", "decimal", "Decimal"}


_FORM_PROPS_GUESS = {"Font", "Icon","BackgroundImage", "Cursor", "Padding", "Margin", "MinimumSize",
                     "MaximumSize", "ClientSize", "Size", "Location", "AutoScaleDimensions"}


def _chain(node) -> list[str] | None:
    """this.a.b.C -> ['a', 'b', 'C'];  a.b -> ['a', 'b'];  None for anything else."""
    parts = []
    while node is not None:
        if node[0] == "member":
            parts.append(node[2])
            node = node[1]
        elif node[0] == "name":
            if node[1] not in ("this", "Me", "base", "MyBase"):
                parts.append(node[1])
            break
        elif node[0] == "paren":
            node = node[1]
        elif node[0] == "cast":
            node = node[-1]
        else:
            return None
    return list(reversed(parts)) if parts else None


def _handler_of(val) -> str | None:
    if val[0] == "new" and val[2]:
        ch = _chain(val[2][0])
        return ch[-1] if ch else None
    if val[0] in ("name", "member"):
        ch = _chain(val)
        return ch[-1] if ch else None
    return None


def wf_value(node):
    """Literal value of a designer expression (dotnet._lit + resources)."""
    if node is None:
        return None
    n = node
    while n[0] in ("paren", "cast"):
        n = n[-1]
    if n[0] == "call":
        ch = _chain(n[1])
        if ch and ch[-1] in ("GetObject", "GetString") and n[2] and n[2][0][0] == "str":
            return ("res" if ch[-1] == "GetObject" else "resstr", n[2][0][1])
    try:
        return _lit(node)
    except Exception:  # noqa: BLE001
        return None


# ============================================================================ designer -> neutral form
def _cache_dir(path: Path) -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    h = hashlib.sha1(str(Path(path).resolve().parent).lower().encode("utf-8")).hexdigest()[:12]
    return Path(base) / "RADIDE" / "foreign" / h / "winforms"


def _default_font(doc: DesignerDoc) -> tuple[str, float]:
    v = doc.value("", "AutoScaleDimensions")
    if isinstance(v, tuple) and len(v) >= 3 and v[1] == 6 and v[2] == 13:
        return "Microsoft Sans Serif", 8.25
    return "Segoe UI", 9.0


def _font_of(v):
    """('Font', name, size, style...) -> (name, size, bold, italic) or None."""
    if not (isinstance(v, tuple) and v and v[0] == "Font"):
        return None
    name = v[1] if len(v) > 1 and isinstance(v[1], str) else None
    size = v[2] if len(v) > 2 and isinstance(v[2], (int, float)) else None
    style = " ".join(x[1] for x in v[3:] if isinstance(x, tuple) and x[0] == "enum")
    if name is None or size is None:
        return None
    return name, float(size), "Bold" in style, "Italic" in style


def _int(x) -> int:
    return int(round(x)) if isinstance(x, (int, float)) and math.isfinite(x) else 0


def menu_offset(doc: DesignerDoc) -> int:
    """Height of the top-level MenuStrip + ToolStrip docked at the top (RAD draws them outside the client)."""
    off = 0
    for name, c in doc.controls.items():
        sw = short(c["wtype"])
        if sw not in ("MenuStrip", "ToolStrip") or doc.parent_of.get(name, None) != "":
            continue
        dock = _enum_last(doc.value(name, "Dock"))
        if dock not in ("", "Top"):
            continue
        if doc.value(name, "Visible") is False:
            continue
        size = doc.value(name, "Size")
        h = _int(size[2]) if isinstance(size, tuple) and len(size) >= 3 else (24 if sw == "MenuStrip" else 25)
        off += h
    return off


class Loader:
    """Builds the neutral Form of a DesignerDoc (deterministic: also used for the baseline of a save)."""

    def __init__(self, doc: DesignerDoc, resx: ResxFile | None, extract: bool = True):
        self.doc, self.resx, self.extract = doc, resx, extract
        self.notes: list[str] = []

    def res_string(self, key):
        return self.resx.get_string(key) if self.resx is not None else None

    def res_file(self, key: str) -> str:
        if self.resx is None:
            return ""
        data = self.resx.get_bytes(key)
        if not data:
            return ""
        d = _cache_dir(self.doc.path) / self.doc.path.name.split(".")[0]
        f = d / (re.sub(r"[^\w.$-]", "_", key) + "_" + hashlib.sha1(data).hexdigest()[:8] + image_ext(data))
        if self.extract and not f.exists():
            try:
                d.mkdir(parents=True, exist_ok=True)
                f.write_bytes(data)
            except OSError:
                return ""
        return str(f)

    def val(self, owner: str, prop: str):
        v = self.doc.value(owner, prop)
        if v is None and owner in self.doc.apply_res and self.resx is not None:
            key = f"{self.doc.apply_res[owner]}.{prop}" if owner else f"$this.{prop}"
            e = self.resx.entry(key)
            if e is not None and e.value is not None:
                v = _resx_value(e)
        if isinstance(v, tuple) and v[0] == "resstr":
            return self.res_string(v[1])
        return v

    def build(self) -> Form:
        doc = self.doc
        offset = menu_offset(doc)
        fname, fsize = _default_font(doc)
        form_font = _font_of(self.val("", "Font")) or (fname, fsize, False, False)
        form = Form()
        fp = form.props
        fp["Name"] = doc.cls_name
        t = self.val("", "Text")
        fp["Text"] = t if isinstance(t, str) else ""
        cs = self.val("", "ClientSize")
        if isinstance(cs, tuple) and len(cs) >= 3:
            fp["Width"], fp["Height"] = _int(cs[1]), _int(cs[2]) - offset
        else:
            sz = self.val("", "Size")
            if isinstance(sz, tuple) and len(sz) >= 3:
                fp["Width"], fp["Height"] = _int(sz[1]) - 16, _int(sz[2]) - 39 - offset
            else:
                fp["Width"], fp["Height"] = 284, 261 - offset
        fp["BackColor"] = _color_hex(self.val("", "BackColor"))
        sp = _enum_last(self.val("", "StartPosition"))
        fp["StartPosition"] = "CenterScreen" if sp in ("CenterScreen", "CenterParent") else "Manual"
        fb = _enum_last(self.val("", "FormBorderStyle"))
        fp["FormBorderStyle"] = "FixedSingle" if fb.startswith("Fixed") or fb == "None" else "Sizable"
        fp["TopMost"] = self.val("", "TopMost") is True
        fp["WindowState"] = "Maximized" if _enum_last(self.val("", "WindowState")) == "Maximized" else "Normal"
        icon = self.val("", "Icon")
        fp["Icon"] = self.res_file(icon[1]) if isinstance(icon, tuple) and icon[0] == "res" else ""
        fonts: dict[str, tuple] = {}

        def font_for(name: str, depth=0):
            if name in fonts:
                return fonts[name]
            f = _font_of(self.val(name, "Font")) if name else None
            if f is None:
                par = doc.parent_of.get(name, "")
                if par in doc.tabpages:
                    par = doc.tabpages[par].get("parent") or ""
                f = font_for(par, depth + 1) if par and depth < 30 else form_font
            fonts[name] = f
            return f

        for name in doc.order:
            c = doc.controls[name]
            ctrl = self.control(name, c, offset, font_for(name))
            if ctrl is not None:
                form.controls.append(ctrl)
        self._split_panels(form)
        for ctrl in form.controls:
            par = doc.parent_of.get(ctrl.name, "")
            if par in doc.controls and short(doc.controls[par]["wtype"]) in LAYOUT_PANELS:
                # cells / flow: .NET computes the place; RAD shows the stored Location and
                # does not re-dock or re-anchor them
                if "Dock" in ctrl.props:
                    ctrl.props["Dock"] = "None"
                if "Anchor" in ctrl.props:
                    ctrl.props["Anchor"] = "Top, Left"
        # containers before children, original order otherwise
        by = {c.name: c for c in form.controls}
        ordered, seen = [], set()

        def place(c, depth=0):
            if c.name in seen or depth > 30:
                return
            par = c.props.get("Parent") or ""
            if par in by:
                place(by[par], depth + 1)
            seen.add(c.name)
            ordered.append(c)
        for c in form.controls:
            place(c)
        form.controls = ordered
        # the designer snaps docked / anchored controls (radide/layout.py): do it here so the form
        # the designer shows and the baseline the writer compares with are the same
        try:
            from ..layout import relayout
            relayout(form)
        except Exception:  # noqa: BLE001
            pass
        form.extra["winforms"] = {"designer": str(doc.path), "lang": doc.d.lang, "offset": offset,
                                  "class": doc.cls_name}
        if doc.d.lang == "cs":
            # Visual Studio names new C# controls button1 / textBox1 (VB: Button1) - follow the file
            names = [n for n in doc.controls if n != "components"]
            lower = sum(1 for n in names if n[:1].islower())
            form.extra["camel_names"] = lower * 2 >= len(names)
        return form

    def _split_panels(self, form: Form) -> None:
        """SplitContainer: its Panel1 / Panel2 become pseudo Panel controls ("split1.Panel1", hidden prop
        _wfp) so children keep their .NET coordinates and dock inside their panel; never written."""
        doc = self.doc
        for c in list(form.controls):
            if not doc.is_split(c.name):
                continue
            w, h = int(c.props.get("Width", 0)), int(c.props.get("Height", 0))
            ox, oy = doc.split_offset(c.name)
            dist = doc.value(c.name, "SplitterDistance")
            dist = _int(dist) if isinstance(dist, (int, float)) else 50
            if oy:
                rects = [(0, 0, w, dist), (0, oy, w, max(0, h - oy))]
                anchors = ["Top, Left, Right", "Top, Bottom, Left, Right"]
            else:
                rects = [(0, 0, dist, h), (ox, 0, max(0, w - ox), h)]
                anchors = ["Top, Bottom, Left", "Top, Bottom, Left, Right"]
            idx = form.controls.index(c) + 1
            for i, ((x, y, pw, ph), anc) in enumerate(zip(rects, anchors), 1):
                pn = f"{c.name}.Panel{i}"
                props = CONTROL_TYPES["Panel"].default_props(pn)
                props.update({"Parent": c.name, "Left": x, "Top": y, "Width": pw, "Height": ph, "_wfp": c.name})
                if "Anchor" in props:
                    props["Anchor"] = anc
                for k in ("FontName", "FontSize", "FontBold", "FontItalic"):
                    if k in props and k in c.props:
                        props[k] = c.props[k]
                form.controls.insert(idx, Control("Panel", props))
                idx += 1

    def control(self, name: str, c: dict, offset: int, font) -> Control | None:
        doc = self.doc
        wt = c["wtype"]
        sw = short(wt)
        nt = WF_TO_NEUTRAL.get(sw) or _rm.neutral(wt)        # RadIDE.Controls.Rm* (RAD Modern) when installed
        if nt is None:
            if sw in NONVISUAL_WF or c.get("component") or sw in COMPONENT_TYPES:
                return None          # tray component RAD does not know: kept verbatim, not shown
            nt = "Panel"             # unknown visual control: a placeholder that round-trips unchanged
            self.notes.append(f"{name}: {sw} is shown as a placeholder (kept unchanged)")
        ct = CONTROL_TYPES[nt]
        p = ct.default_props(name)
        p["_wf"], p["_wft"] = name, wt
        v = self.val
        par = doc.parent_of.get(name, "")
        page = None
        if par in doc.tabpages:
            tp = doc.tabpages[par]
            tc = tp.get("parent") or ""
            pages = doc_tab_pages(doc, tc)
            page = pages.index(par) if par in pages else 0
            par = tc
        if par and par not in doc.controls:
            par = ""
        p["Parent"] = par
        if page is not None:
            p["TabPage"] = page
        if not ct.nonvisual:
            loc, size = v(name, "Location"), v(name, "Size")
            if isinstance(loc, tuple) and len(loc) >= 3:
                p["Left"], p["Top"] = _int(loc[1]), _int(loc[2]) - (offset if par == "" else 0)
            else:
                p["Left"], p["Top"] = 0, -offset if par == "" else 0
            if par and doc.is_split(par) and doc.parent_expr.get(name, "").endswith((".Panel1", ".Panel2")):
                p["Parent"] = f"{par}.{doc.parent_expr[name].rsplit('.', 1)[1]}"    # pseudo panel (build)
            if isinstance(size, tuple) and len(size) >= 3:
                p["Width"], p["Height"] = _int(size[1]), _int(size[2])
        if ct.has_text and not ct.nonvisual:
            t = v(name, "Text")
            p["Text"] = t if isinstance(t, str) else ""
        if "FontName" in p and font:
            p["FontName"], p["FontSize"] = font[0], _int(font[1])
            p["FontBold"], p["FontItalic"] = bool(font[2]), bool(font[3])
        for key in ("BackColor", "ForeColor"):
            if key in p:
                p[key] = _color_hex(v(name, key))
        if "Anchor" in p:
            a = v(name, "Anchor")
            if isinstance(a, tuple) and a[0] == "enum":
                edges = {x.split(".")[-1] for x in a[1].split("|")}
                p["Anchor"] = format_anchor(edges) if edges - {"None"} else "None"
            else:
                p["Anchor"] = "Top, Left"
        if "Dock" in p:
            dk = _enum_last(v(name, "Dock"))
            p["Dock"] = dk if dk in ("Top", "Bottom", "Left", "Right", "Fill") else "None"
            if nt == "StatusBar" and dk == "":
                p["Dock"] = "Bottom"
        for key in ("Enabled", "Visible", "ReadOnly", "Multiline", "Checked"):
            if key in p:
                x = v(name, key)
                p[key] = x if isinstance(x, bool) else (False if key in ("ReadOnly", "Multiline", "Checked")
                                                        or nt == "Timer" and key == "Enabled" else True)
        if nt == "TextBox" and sw == "RichTextBox":
            p["Multiline"] = True if v(name, "Multiline") is not False else False
        if "Checked" in p and v(name, "CheckState") is not None:
            p["Checked"] = _enum_last(v(name, "CheckState")) in ("Checked", "Indeterminate")
        if "TabIndex" in p:
            x = v(name, "TabIndex")
            p["TabIndex"] = x if isinstance(x, int) else 0
        if nt == "TextBox":
            pc = v(name, "PasswordChar")
            p["PasswordChar"] = pc[:1] if isinstance(pc, str) and pc.strip("\0") else ""
            if v(name, "UseSystemPasswordChar") is True and not p["PasswordChar"]:
                p["PasswordChar"] = "*"
            ml = v(name, "MaxLength")
            p["MaxLength"] = ml if isinstance(ml, int) and ml != 32767 else 0
        if "TextAlign" in p:
            al = _enum_last(v(name, "TextAlign"))
            if not al:
                p["TextAlign"] = "Center" if nt == "Button" else "Left"
            else:
                p["TextAlign"] = "Center" if "Center" in al else "Right" if "Right" in al else "Left"
        for key, dflt in (("Minimum", 0), ("Maximum", 100), ("Value", 0)):
            if key in p and nt != "DateTimePicker":
                x = v(name, key)
                p[key] = _int(x) if isinstance(x, (int, float)) else dflt
        if nt == "Timer":
            x = v(name, "Interval")
            p["Interval"] = x if isinstance(x, int) else 100
        if nt in ("ListBox", "ComboBox"):
            idx = doc.list_items.get(name)
            vals = [x for x in doc.stmts[idx].args] if idx is not None else []
            p["Items"] = ";".join(str(x).replace(";", ",") for x in vals if isinstance(x, (str, int, float)))
        if nt == "ComboBox":
            p["DropDownStyle"] = {"DropDownList": "DropDownList"}.get(_enum_last(v(name, "DropDownStyle")),
                                                                      "DropDown")
        if nt == "PictureBox":
            img = v(name, "Image")
            p["Image"] = self.res_file(img[1]) if isinstance(img, tuple) and img[0] == "res" else ""
        if nt in ("ListView", "DataGridView"):
            p["Columns"] = ""
        if nt == "ListView":
            p["View"] = "Details" if _enum_last(v(name, "View")) == "Details" else "List"
        if nt == "TabControl":
            pages = doc_tab_pages(doc, name)
            p["TabPages"] = ";".join(self._page_text(tp) for tp in pages)
            x = v(name, "SelectedIndex")
            p["SelectedIndex"] = x if isinstance(x, int) else 0
        if nt == "DateTimePicker":
            fmt = _enum_last(v(name, "Format"))
            p["Format"] = fmt if fmt in ("Short", "Time") else "Long"
        if nt == "LinkLabel" and _color_hex(v(name, "LinkColor")):
            p["LinkColor"] = _color_hex(v(name, "LinkColor"))
        if nt in ("OpenFileDialog", "SaveFileDialog"):
            for key, dflt in (("Filter", ""), ("Title", ""), ("FileName", ""), ("InitialDirectory", "")):
                x = v(name, key)
                p[key] = x if isinstance(x, str) else dflt
        if nt in ("MenuStrip", "ToolStrip"):
            p["Items"] = self.menu_tree(name)
        if nt == "StatusBar":
            labels = [k for k in doc.item_children.get(name, []) if k in doc.items]
            txt = next((v(k, "Text") for k in labels if isinstance(v(k, "Text"), str)), None)
            p["Text"] = txt if isinstance(txt, str) else ""
        if "ToolTip" in p:
            p["ToolTip"] = doc.tooltips.get(name, ("", -1, ""))[0]
        if _rm.is_rm(nt):
            _rm.read_props(nt, name, v, p)
        return Control(nt, p)

    def _page_text(self, tp: str) -> str:
        t = self.val(tp, "Text")
        return (t if isinstance(t, str) else tp).replace(";", ",")

    def menu_tree(self, owner: str, depth: int = 0) -> list:
        out = []
        for k in self.doc.item_children.get(owner, []):
            it = self.doc.items.get(k)
            if it is None or depth > 10:
                continue
            if short(it["wtype"]) == "ToolStripSeparator":
                out.append({"Text": "-", "Name": k})
                continue
            t = self.val(k, "Text")
            item = {"Text": t if isinstance(t, str) else "", "Name": k}
            kids = self.menu_tree(k, depth + 1)
            if kids:
                item["Items"] = kids
            out.append(item)
        return out


def doc_tab_pages(doc: DesignerDoc, tabcontrol: str) -> list[str]:
    return [n for n, tp in doc.tabpages.items() if tp.get("parent") == tabcontrol]


def _resx_value(e):
    """Value of a typed resx entry as a designer literal (Point / Size / string / int / bool)."""
    t, s = e.type, e.value or ""
    if not t:
        return s
    nums = [x.strip() for x in s.split(",")]
    try:
        if t.startswith("System.Drawing.Point"):
            return ("Point", int(nums[0]), int(nums[1]))
        if t.startswith("System.Drawing.Size"):
            return ("Size", int(nums[0]), int(nums[1]))
        if t.startswith("System.Int32"):
            return int(s)
        if t.startswith("System.Boolean"):
            return s.strip().lower() == "true"
    except (ValueError, IndexError):
        return None
    return None

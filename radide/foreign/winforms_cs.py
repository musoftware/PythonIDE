"""WinForms forms of Visual Studio projects, opened IN PLACE (C#; VB.NET in winforms_vb.py).

``Form1.Designer.cs`` is the source of truth.  ``InitializeComponent`` is read statement by statement
(with the exact character span of every statement) into the neutral form model (radide/model.py) the
RAD designer edits, and written back by **patching only what changed**:

* a property that changed      -> that one statement is rewritten (left-hand side kept verbatim)
* a property reset to default  -> its statement is removed
* a new control                -> field declaration + ``new`` + a Visual-Studio style property block +
                                  ``Controls.Add`` (style follows the file: ``this.``/bare, full/short names)
* a deleted control            -> every statement that references it + its field declaration
* a renamed control            -> identifiers renamed in InitializeComponent and the fields (handlers
                                  keep their names, like Visual Studio)
* menus / tool bars / tab pages / list items / tool tips / images in the .resx

Everything the model does not understand (unknown statements and properties, comments, regions,
components such as ImageList / BindingSource, custom code outside InitializeComponent) stays
byte-identical; a form opened and saved without changes produces the identical file.

Public API (also used by radide.features.foreign_projects):
    STORE                       -> FORM_STORES entry (Form.load / Form.save of a Designer file)
    load_form(designer_path)    -> Form     (neutral model; extra["winforms"] carries the link)
    render_form(form)           -> str      (new Designer text, nothing written)
    save_form(form, path=None)  -> list[str] report lines
    add_event_handler(code, form, owner, event) -> (code, line)   handler in Form1.cs / Form1.vb
    PLUGIN (winforms-cs), see also winforms_vb.PLUGIN (winforms-vb): language plugins for
    project.form_languages - double-click creates handlers, Save writes the Designer file.

Designer hooks (optional plugin attributes, used by radide/properties.py and radide/toolbox.py):
    plugin.designer_profile          {"labels": {type: WinForms name}, "allowed": set} -> toolbox
    plugin.property_label(name, c)   .NET name of a neutral property (Location.X, Size.Width, Font.Bold)
    plugin.type_label(c)             System.Windows.Forms.Button ... in the Properties description
    form.extra["camel_names"]        model.Form.add names new controls button1 (C# files that do)

Layout: SplitContainer panels are pseudo Panel controls named "split1.Panel1" (hidden prop _wfp, never
written); children of TableLayoutPanel / FlowLayoutPanel keep their stored Location (no RAD dock/anchor);
the loaded form is run through radide/layout.relayout so the designer and the writer's baseline agree.
VB: deleting / renaming a control also fixes the Handles clauses of Form1.vb (disk + open editor).
"""
from __future__ import annotations

import re
from pathlib import Path

from ..controls import FORM_EVENTS, menu_names
from ..importers.exe.dotnet import COLOR_NAMES, _match_brace
from ..languages.base import LanguagePlugin, RunSpec
from ..model import FORM_STORES, Control, Form
from . import winforms_rm as _rm
from .resx import ResxFile
from ._winforms_tables import (EVENT_SIG, EVENT_TO_NET, FORMS_NS, NET_PROPERTY_LABELS, NEUTRAL_TO_WF, Stmt, _HEX_TO_NAME,
    _color_hex, _enum_last, mask_cs)
from ._winforms_doc import CSharpDialect, DesignerDoc
from ._winforms_loader import Loader, menu_offset
from ._winforms_render import Renderer

# defined in the part modules, used by other files through this module
__all__ = ["Stmt", "_color_hex", "_enum_last"]
for _n, _h in COLOR_NAMES.items():
    _HEX_TO_NAME.setdefault(_h, _n)


# ============================================================================ store / session
class _Session:
    def __init__(self, path: Path, dialect):
        self.path = Path(path)
        self.dialect = dialect
        self.reload()

    def reload(self) -> None:
        raw = self.path.read_bytes()
        self.bom = raw.startswith(b"\xef\xbb\xbf")
        self.text = raw.decode("utf-8-sig")
        self.doc = DesignerDoc(self.path, self.text, self.dialect)
        rp = self.resx_path()
        self.resx = ResxFile.load(rp) if rp.is_file() else None
        self.mtime = self.path.stat().st_mtime_ns

    def resx_path(self) -> Path:
        return self.path.with_name(self.path.name.split(".")[0] + ".resx")

    def fresh(self) -> None:
        try:
            if self.path.stat().st_mtime_ns != self.mtime:
                self.reload()
        except OSError:
            pass


_SESSIONS: dict[str, _Session] = {}


def dialect_for(path: Path):
    if str(path).lower().endswith(".vb"):
        from .winforms_vb import VBDialect
        return VBDialect()
    return CSharpDialect()


def session(path) -> _Session:
    path = Path(path).resolve()
    key = str(path).lower()
    s = _SESSIONS.get(key)
    if s is None:
        s = _SESSIONS[key] = _Session(path, dialect_for(path))
    else:
        s.fresh()
    return s


def designer_path_of(path) -> Path | None:
    """Form1.form / Form1.cs / Form1.Designer.cs -> the Designer file (or None)."""
    p = Path(path)
    low = p.name.lower()
    if low.endswith((".designer.cs", ".designer.vb")):
        return p
    stem = p.name.split(".")[0]
    for ext in (".Designer.cs", ".Designer.vb"):
        q = p.with_name(stem + ext)
        if q.is_file():
            return q
    return None


def register_plugins() -> None:
    """Make winforms-cs / winforms-vb known to radide.languages.get_plugin (after the normal discovery,
    so they are listed only once a WinForms form of a Visual Studio project was opened)."""
    from .. import languages
    languages.all_plugins()
    from .winforms_vb import PLUGIN as VBP
    for p in (PLUGIN, VBP):
        languages._PLUGINS.setdefault(p.id, p)


def load_form(path) -> Form:
    register_plugins()
    s = session(designer_path_of(path) or path)
    if not s.doc.ok:
        raise ValueError(f"{s.path.name}: {s.doc.problem}")
    ld = Loader(s.doc, s.resx)
    form = ld.build()
    form.extra["winforms"]["notes"] = ld.notes
    _load_vb_handles(form, s)
    from . import winforms_fx          # animations / layout sizes kept in Form1.radide.json (never in .Designer)
    winforms_fx.load_sidecar(form, s.path)
    return form


def _patch_handles(code: str, deleted: set, renames: dict) -> str:
    low_del = {n.lower() for n in deleted}
    low_ren = {o.lower(): n for o, n in renames.items()}

    def fix(m):
        kept = []
        for part in m.group(2).split(","):
            ref = part.strip()
            owner, _, ev = ref.rpartition(".")
            if owner.lower() in low_del:
                continue
            if owner.lower() in low_ren:
                ref = f"{low_ren[owner.lower()]}.{ev}"
            kept.append(ref)
        return f"{m.group(1)}Handles {', '.join(kept)}" if kept else m.group(1).rstrip(" \t")
    return re.sub(r"(?im)^([^'\n]*\)[ \t]*)Handles[ \t]+([\w.]+(?:[ \t]*,[ \t]*[\w.]+)*)", fix, code)


def _fix_vb_handles(code_path: Path, deleted: set, renames: dict) -> None:
    """Update the Handles clauses of Form1.vb on disk and in an open IDE editor of it."""
    try:
        from PyQt6.QtWidgets import QApplication
        wins = [w for w in QApplication.topLevelWidgets() if hasattr(w, "codeviews")] \
            if QApplication.instance() else []
    except Exception:  # noqa: BLE001
        wins = []
    for w in wins:
        for cv in list(getattr(w, "codeviews", {}).values()):
            if Path(str(getattr(cv, "path", ""))).resolve() != code_path.resolve():
                continue
            ed = cv.editor
            new = _patch_handles(ed.text(), deleted, renames)
            if new != ed.text():
                was = ed.isModified()
                w._replace_code(cv, new)
                ed.setModified(was)
    try:
        raw = code_path.read_bytes()
    except OSError:
        return
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8", errors="surrogateescape")
    new = _patch_handles(text, deleted, renames)
    if new != text:
        code_path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8", errors="surrogateescape"))


def _code_file_of(designer: Path) -> Path:
    stem = designer.name.split(".")[0]
    ext = ".vb" if designer.name.lower().endswith(".vb") else ".cs"
    return designer.with_name(stem + ext)


def _load_vb_handles(form: Form, s: _Session) -> None:
    """Event handlers of the form (C#: += in InitializeComponent; VB: also Handles clauses in Form1.vb)."""
    wf = form.extra["winforms"]
    events = {f"{o or form.name}.{e}": m for o, e, m, _i in s.doc.events}
    if s.dialect.lang == "vb":
        code = _code_file_of(s.path)
        if code.is_file():
            from .winforms_vb import handles_map
            events.update(handles_map(code.read_text(encoding="utf-8-sig", errors="replace"), form.name))
    wf["events"] = events


def render_form(form: Form, code_text: str = "") -> tuple[str, list[str], Renderer]:
    wf = form.extra.get("winforms") or {}
    path = wf.get("designer")
    if not path:
        raise ValueError("this form was not loaded from a WinForms Designer file")
    s = session(path)
    r = Renderer(s.doc, form, s.resx, code_text)
    text = r.render()
    return text, r.report, r


def save_form(form: Form, path=None) -> list[str]:
    """Write Form1.Designer.cs (+ .resx) when they changed; returns report lines."""
    wf = form.extra.get("winforms") or {}
    dp = Path(path) if path and str(path).lower().endswith((".designer.cs", ".designer.vb")) else \
        Path(wf.get("designer") or designer_path_of(path))
    form.extra.setdefault("winforms", {})["designer"] = str(dp)
    s = session(dp)
    r = Renderer(s.doc, form, s.resx)
    text = r.render()
    if text != s.text:
        data = text.encode("utf-8")
        dp.write_bytes((b"\xef\xbb\xbf" if s.bom else b"") + data)
    if any(_rm.is_rm(c.type) for c in form.controls):        # RAD Modern controls: lib\RadIDE.Controls.dll + Reference
        try:
            line = _rm.ensure_reference(dp, log=lambda *_: None)
        except OSError as e:
            line = f"RadIDE.Controls: reference not added ({e})"
        if line:
            r.report.append(line)
    if r.resx is not None and r.resx.modified:
        r.resx.save()
    if s.dialect.lang == "vb" and (getattr(r, "deleted", None) or getattr(r, "renamed", None)):
        # like Visual Studio: Handles clauses of deleted controls go, renamed ones follow the rename
        _fix_vb_handles(_code_file_of(dp), set(r.deleted), r.renamed)
    if text != s.text or (r.resx is not None):
        s.reload()
    # after a save the file is the new baseline: original names / offset follow it
    for c in form.controls:
        if "_wf" in c.props or c.name in s.doc.controls:
            c.props["_wf"] = c.name
            if c.name in s.doc.controls:
                c.props["_wft"] = s.doc.controls[c.name]["wtype"]
    wf = form.extra["winforms"]
    wf["offset"] = menu_offset(s.doc)
    if wf.get("new_events"):
        if s.dialect.lang == "cs":
            have = {f"{o or form.name}.{e}" for o, e, _m, _i in s.doc.events}
            wf["new_events"] = {k: v for k, v in wf["new_events"].items() if k not in have}
        wf.setdefault("events", {}).update(wf.get("new_events") or {})
        if s.dialect.lang == "cs":
            wf["events"] = {f"{o or form.name}.{e}": m for o, e, m, _i in s.doc.events} | \
                (wf.get("new_events") or {})
    from . import winforms_fx          # Form1.radide.json + generated partial Form1.RadFx.cs / .vb
    try:
        r.report.extend(winforms_fx.save(form, dp, s.dialect.lang))
    except OSError as e:
        r.report.append(f"animations / layout sizes not written: {e}")
    return r.report


class WinFormsStore:
    """FORM_STORES entry: Form.load / Form.save of WinForms Designer files."""

    def handles(self, path: Path) -> bool:
        low = path.name.lower()
        if low.endswith((".designer.cs", ".designer.vb")):
            return path.is_file()
        if low.endswith(".form") and not path.exists():
            return designer_path_of(path) is not None
        return False

    def load(self, path: Path) -> Form:
        return load_form(path)

    def save(self, path: Path, form: Form) -> None:
        save_form(form, path)


STORE = WinFormsStore()
if not any(isinstance(s, WinFormsStore) for s in FORM_STORES):
    FORM_STORES.append(STORE)


# ============================================================================ event handlers in Form1.cs
def handler_signature(event: str) -> str:
    net = EVENT_TO_NET.get(event, event)
    return (EVENT_SIG.get(net) or _rm.event_signature(net) or ("EventHandler", "EventArgs"))[1]


def add_event_handler_cs(code: str, form_name: str, method: str, event: str) -> tuple[str, int]:
    """Insert `private void method(object sender, XEventArgs e) { }` before the end of the form class."""
    nl = "\r\n" if "\r\n" in code else "\n"
    masked = mask_cs(code)
    m = None
    for mm in re.finditer(r"\bclass\s+(\w+)[^{;]*\{", masked):
        if mm.group(1) == form_name or m is None:
            m = mm
            if mm.group(1) == form_name:
                break
    args = handler_signature(event)
    if m is None:
        body = f"private void {method}(object sender, {args} e){nl}{{{nl}{nl}}}{nl}"
        return code + nl + body, code.count("\n") + 3
    end = _match_brace(code, m.end() - 1)
    cls_line_start = code.rfind("\n", 0, m.start()) + 1
    cls_ind = re.match(r"[ \t]*", code[cls_line_start:]).group(0)
    ind = cls_ind + "    "
    mi = re.search(r"\n([ \t]+)\S", code[m.end():end])
    if mi:
        ind = mi.group(1)
    line_start = code.rfind("\n", 0, end) + 1
    before = code[:line_start]
    sep = "" if before.rstrip().endswith("{") else nl
    stub = (f"{sep}{ind}private void {method}(object sender, {args} e){nl}{ind}{{{nl}{ind}    {nl}"
            f"{ind}}}{nl}")
    new = before + stub + code[line_start:]
    line = before.count("\n") + (1 if sep else 0) + 3
    return new, line


def find_handler_cs(code: str, name: str) -> int:
    rx = re.compile(r"^\s*(?:(?:public|private|internal|protected|static|async|override|virtual)\s+)*"
                    rf"(?:void|Task)\s+{re.escape(name)}\s*\(")
    for i, ln in enumerate(code.splitlines()):
        if rx.search(ln):
            return i
    return -1


# ============================================================================ language plugin
class WinFormsCSPlugin(LanguagePlugin):
    """Form language for WinForms forms of opened Visual Studio C# projects (project.form_languages)."""
    id = "winforms-cs"
    display_name = "C# WinForms (Visual Studio project)"
    code_ext = ".cs"
    interpreter_names = ["dotnet"]
    keywords = ("abstract as base bool break byte case catch char checked class const continue decimal default "
                "delegate do double else enum event explicit extern false finally fixed float for foreach goto if "
                "implicit in int interface internal is lock long namespace new null object operator out override "
                "params private protected public readonly ref return sbyte sealed short sizeof stackalloc static "
                "string struct switch this throw true try typeof uint ulong unchecked unsafe ushort using virtual "
                "void volatile while var async await partial get set value").split()
    line_comments = ["//"]
    block_comment = ("/*", "*/")
    string_quotes = ['"', "'"]
    dialect_lang = "cs"
    # Toolbox (radide/toolbox.py TOOL_STATE.set_profile): the WinForms names of the controls the
    # writer can create; the others (no WinForms equivalent) are hidden while a WinForms form is shown
    designer_profile = {"name": "Windows Forms", "labels": dict(NEUTRAL_TO_WF), "allowed": set(NEUTRAL_TO_WF)}
    try:                                 # the RAD Modern controls (RadIDE.Controls) can be used on WinForms forms too
        _rm_types = {t: f"{_rm.NS}.{t}" for t in _rm.control_map()}
        designer_profile = {**designer_profile, "labels": {**designer_profile["labels"], **_rm_types},
                            "allowed": designer_profile["allowed"] | set(_rm_types)}
    except Exception:  # noqa: BLE001
        pass

    def __init__(self):
        self._pending: dict[str, tuple] = {}

    # Properties window: .NET property names for the neutral model's properties
    def property_label(self, name: str, ctrl: Control | None) -> str | None:
        if ctrl is not None and ctrl.type == "StatusBar" and name == "Text":
            return "Items[0].Text"
        if ctrl is not None and ctrl.type == "Timer" and name == "Enabled":
            return "Enabled"
        return NET_PROPERTY_LABELS.get(name)

    def type_label(self, ctrl: Control) -> str:
        wt = ctrl.props.get("_wft") or NEUTRAL_TO_WF.get(ctrl.type) or _rm.wf_type(ctrl.type) or ctrl.type
        return wt if "." in wt else f"{FORMS_NS}.{wt}"

    def code_file(self, form_name: str) -> str:
        return f"{form_name}{self.code_ext}"

    def designer_file(self, form_name: str) -> str:
        return f"{form_name}.Designer{self.code_ext}"

    def generate_designer(self, form: Form, user_code: str) -> str:
        if (form.extra.get("winforms") or {}).get("designer"):
            text, _rep, _r = render_form(form, user_code)
            return text
        return new_designer_text(form, self.dialect_lang)

    def new_code(self, form: Form, is_startup: bool) -> str:
        return new_code_text(form, self.dialect_lang)

    # events: the real wired method names of the file; new ones are recorded for the Designer
    def handler_for(self, form: Form, ctrl: Control | None, event: str) -> str:
        if ctrl is not None and ctrl.type in ("MenuStrip", "ToolStrip"):
            owner, ev = event, "Click"
        else:
            owner, ev = (ctrl.name if ctrl else form.name), event
        net = EVENT_TO_NET.get(ev, ev)
        wf = form.extra.get("winforms") or {}
        key = f"{owner}.{net}"
        meth = (wf.get("events") or {}).get(key) or (wf.get("new_events") or {}).get(key)
        if meth is None:
            meth = f"{owner}_{net}"
        self._pending[meth] = (form, owner, net)
        return meth

    def events_for(self, ctrl):
        if ctrl is None:
            return list(FORM_EVENTS)
        return super().events_for(ctrl)

    def rename_symbol(self, code: str, old: str, new: str) -> str:
        # like Visual Studio: the field is renamed, handlers keep their names
        return re.sub(rf"\b{re.escape(old)}\b", new, code)

    def find_handler(self, code: str, name: str) -> int:
        return find_handler_cs(code, name)

    def add_handler(self, code: str, name: str, form: Form, args: str | None = None) -> tuple[str, int]:
        pend = self._pending.get(name)
        owner, event = (pend[1], pend[2]) if pend else (name.rsplit("_", 1) + [""])[:2]
        out = add_event_handler_cs(code, form.name, name, event)
        wf = form.extra.setdefault("winforms", {})
        wf.setdefault("new_events", {})[f"{owner}.{event}"] = name
        return out

    def run_spec(self, folder: Path, startup_form: str, interpreter: str) -> RunSpec:
        return RunSpec(interpreter or "dotnet", ["run"], folder)


def add_event_handler(code: str, form: Form, owner: str, event: str) -> tuple[str, int, str]:
    """Create (or find) the handler of owner.event in the code-behind text; returns (code, line, method)."""
    lang = (form.extra.get("winforms") or {}).get("lang", "cs")
    plugin = PLUGIN if lang == "cs" else __import__("radide.foreign.winforms_vb", fromlist=["PLUGIN"]).PLUGIN
    ctrl = form.find(owner) if owner and owner != form.name else None
    if ctrl is None and owner and owner != form.name:
        # a menu / tool strip item: the designer convention is handler_for(form, strip, item_name)
        strip = next((c for c in form.controls if isinstance(c.props.get("Items"), list)
                      and owner in menu_names(c.props["Items"])), None)
        if strip is not None:
            ctrl, event = strip, owner
    meth = plugin.handler_for(form, ctrl, event)
    line = plugin.find_handler(code, meth)
    if line >= 0:
        return code, line + 1, meth
    code, line = plugin.add_handler(code, meth, form)
    return code, line, meth


# ============================================================================ brand-new forms
def new_designer_text(form: Form, lang: str = "cs", namespace: str = "") -> str:
    """A Designer file for a form that has none (template + the form's controls)."""
    name = form.name
    if lang == "vb":
        from .winforms_vb import VB_TEMPLATE
        base = VB_TEMPLATE.format(name=name)
    else:
        ns_open = f"namespace {namespace};\r\n\r\n" if namespace else ""
        base = CS_TEMPLATE.replace("{ns}", ns_open).replace("{name}", name)
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="radwf")) / f"{name}.Designer.{lang}"
    tmp.write_text(base, encoding="utf-8")
    doc = DesignerDoc(tmp, base, dialect_for(tmp))
    f2 = Form.from_dict(form.to_dict())
    f2.extra["winforms"] = {"designer": str(tmp), "lang": lang, "offset": 0}
    r = Renderer(doc, f2, None)
    text = r.render()
    try:
        tmp.unlink()
        tmp.parent.rmdir()
    except OSError:
        pass
    return text


def new_code_text(form: Form, lang: str = "cs", namespace: str = "") -> str:
    if lang == "vb":
        return f"Public Class {form.name}\r\n\r\nEnd Class\r\n"
    ns = f"namespace {namespace};\r\n\r\n" if namespace else ""
    return (f"{ns}public partial class {form.name} : Form\r\n{{\r\n    public {form.name}()\r\n    {{\r\n"
            f"        InitializeComponent();\r\n    }}\r\n}}\r\n")


CS_TEMPLATE = """{ns}partial class {name}\r
{\r
    /// <summary>\r
    ///  Required designer variable.\r
    /// </summary>\r
    private System.ComponentModel.IContainer components = null;\r
\r
    /// <summary>\r
    ///  Clean up any resources being used.\r
    /// </summary>\r
    /// <param name="disposing">true if managed resources should be disposed; otherwise, false.</param>\r
    protected override void Dispose(bool disposing)\r
    {\r
        if (disposing && (components != null))\r
        {\r
            components.Dispose();\r
        }\r
        base.Dispose(disposing);\r
    }\r
\r
    #region Windows Form Designer generated code\r
\r
    /// <summary>\r
    ///  Required method for Designer support - do not modify\r
    ///  the contents of this method with the code editor.\r
    /// </summary>\r
    private void InitializeComponent()\r
    {\r
        this.components = new System.ComponentModel.Container();\r
        this.AutoScaleMode = System.Windows.Forms.AutoScaleMode.Font;\r
        this.ClientSize = new System.Drawing.Size(800, 450);\r
        this.Text = "{name}";\r
    }\r
\r
    #endregion\r
}\r
"""


def _cs_field_insert_point(doc: DesignerDoc, nl: str):
    """(position, prefix, indent) for the first field declaration: after #endregion, else before '}'."""
    text = doc.text
    m = None
    for mm in re.finditer(r"(?m)^([ \t]*)#endregion[^\n]*\n", text[doc.b0:doc.b1]):
        m = mm
    ind = re.match(r"[ \t]*", text[doc.ic0:]).group(0)
    cls_line = text.rfind("\n", 0, doc.cls_start) + 1
    ind = re.match(r"[ \t]*", text[cls_line:]).group(0) + "    "
    if m:
        return doc.b0 + m.end(), nl, ind
    line_start = text.rfind("\n", 0, doc.b1) + 1
    return line_start, nl, ind


CSharpDialect.field_insert_point = staticmethod(_cs_field_insert_point)
PLUGIN = WinFormsCSPlugin()

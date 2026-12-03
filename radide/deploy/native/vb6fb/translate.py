"""VB6 code of a RAD IDE "VB6 (BASIC)" project -> one readable FreeBASIC program.

The VB source is parsed with the IDE's own parser (radide/runtimes/vbparse.py) and translated with static
types: Integer/Long/Double/String/Boolean/Date variables become FreeBASIC variables of the same kind
(Integer -> Long like the IDE's interpreter, which does not overflow at 32767; Boolean -> VBBool = Long
-1/0; Date -> Double serial), Variant and undeclared variables become RVar (rt/vbrt_core.bi).

Errors: the runtime raises VB errors by setting vbErrPending; the generated code checks it after every
statement that can fail and jumps to the procedure's handler (On Error GoTo / Resume Next) or returns to
the caller, so an error travels up exactly like in VB; an event procedure that ends with an error shows
the "Run-time error" box (like the IDE's runtime) and the program keeps running.

Anything that cannot be translated is reported as "file(line): reason" - the native build then falls
back to the IDE's VB runtime and lists those reasons.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ....model import Form, Project
from ....runtimes.vbparse import Module, Param, Proc, VBSyntaxError, parse_module, tokenize
from . import forms as F
from .forms import fb_str
from .symbols import reserved
from ._translate_types import CLASSES, E, TAG_FB, Unsupported, VB_CONSTANTS, VarInfo
from ._translate_statements import StatementsMixin
from ._translate_expressions import ExpressionsMixin
from ._translate_members import MembersMixin

VB_TYPES = {
    "integer": ("Long", "i"), "long": ("Long", "i"), "byte": ("UByte", "i"), "longlong": ("LongInt", "i"),
    "longptr": ("Long", "i"), "single": ("Single", "f"), "double": ("Double", "f"), "currency": ("Double", "f"),
    "decimal": ("Double", "f"), "string": ("String", "s"), "boolean": ("VBBool", "b"), "date": ("Double", "d"),
    "variant": ("RVar", "v"), "any": ("RVar", "v"), "collection": ("VBCollection", "coll"),
    "new:collection": ("VBCollection", "coll"),
}
try:
    from ....runtimes.vbinterp import CONSTANTS as _IC
    for _k, _v in _IC.items():
        if _k not in VB_CONSTANTS and isinstance(_v, (int, float)) and not isinstance(_v, bool):
            VB_CONSTANTS[_k] = (str(int(_v)) if float(_v).is_integer() else repr(_v), "i" if float(_v).is_integer() else "f")
except Exception:  # noqa: BLE001
    pass
VB_CONSTANTS.update({"true": ("VBTrue", "b"), "false": ("VBFalse", "b")})


@dataclass
class ProcInfo:
    name: str
    fb: str
    kind: str                    # sub | function
    params: list
    ret: VarInfo | None
    mod: "ModInfo"
    proc: Proc
    public: bool = True


@dataclass
class ModInfo:
    name: str
    filename: str
    mod: Module
    form: object = None          # FormInfo of a form module
    vars: dict = field(default_factory=dict)
    procs: dict = field(default_factory=dict)
    spell: dict = field(default_factory=dict)
    explicit: bool = False
    cls: object = None           # ClassInfo of a class module


@dataclass
class Translation:
    source: str = ""                              # the FreeBASIC program
    reasons: list = field(default_factory=list)   # "file(line): why" - not translatable
    line_map: dict = field(default_factory=dict)  # generated line (1-based) -> (vb file, vb line)
    images: list = field(default_factory=list)    # picture files to embed (project-relative)
    title: str = ""
    uses_forms: bool = False
    icon: str = ""                                # the startup form's Icon (exe icon when Publish has none)
    notes: list = field(default_factory=list)     # how motion the native runtime cannot draw exactly is shown


def _tag_of(vbtype: str, types: dict, enums: set) -> tuple[str, str] | None:
    t = (vbtype or "variant").lower()
    if t.startswith("new:") and t[4:] in CLASSES:
        t = t[4:]
    if t in VB_TYPES:
        return VB_TYPES[t]
    if t in enums:
        return ("Long", "i")
    if t in types:
        return (types[t], "udt:" + t)
    if t in CLASSES:
        return (CLASSES[t] + " Ptr", "obj:" + t)
    return None


@dataclass
class ClassInfo:
    name: str                    # VB class name (spelling of the source)
    fb: str                      # FreeBASIC type
    mi: "ModInfo"
    props: dict = field(default_factory=dict)     # lower name -> {"get": ProcInfo, "let": ..., "set": ...}


class Translator(StatementsMixin, ExpressionsMixin, MembersMixin):
    def __init__(self, folder: Path, project: Project | None = None, fb_root: str | None = None, cfg=None):
        self.folder = Path(folder)
        self.project = project or Project.load(self.folder)
        self.cfg = cfg
        self.macros, self.globals_ = reserved(fb_root)
        self.reasons: list[str] = []
        self.out: list[str] = []
        self.line_map: dict = {}
        self.mods: list[ModInfo] = []
        self.forms: list[F.FormInfo] = []
        self.form_by_name: dict = {}
        self.types: dict = {}          # udt lower -> fb name
        self.udt_fields: dict = {}     # udt lower -> {field lower: VarInfo}
        self.enums: set = set()
        self.enum_members: dict = {}   # enum lower -> {member lower: const code}
        self.gvars: dict = {}          # public module-level vars / consts / enum members
        self.gprocs: dict = {}
        self.images: list = []
        self.used_fb: set = set()
        self.handlers: dict = {}       # form lower -> {ctl lower|'': {event: wrapper}}
        self.autonew: list[str] = []   # module-level "As New" objects created at the start
        self.classes: dict = {}
        self.wrappers: list[str] = []
        self.uses_fx = False           # BeginAnimation / GoToState ... in the code (rt/vbrt_motion.bi)

    # ------------------------------------------------------------------ helpers
    def reason(self, mod, line, msg):
        fn = mod.filename if isinstance(mod, ModInfo) else str(mod)
        r = f"{fn}({line}): {msg}" if line else f"{fn}: {msg}"
        if r not in self.reasons:
            self.reasons.append(r)

    def safe(self, raw: str, *, local=False) -> str:
        n = re.sub(r"[$%&!#@]$", "", raw)
        if not n.isascii():     # FreeBASIC names are ASCII: sayı -> sayi, محمد -> u645_u62d_u645_u62f
            from ....runtimes.vbparse import id_key
            n = "".join(ch if ch.isascii() else f"u{ord(ch):x}_" for ch in id_key(n)).rstrip("_") or "u_"
            if n[0].isdigit():
                n = "u" + n
        low = n.lower()
        if low in self.macros or (not local and low in self.globals_) or low.startswith("vb_") or \
                low.startswith(("vbx", "rv_")):
            n += "_"
        return n

    def uniq(self, name: str) -> str:
        base, k = name, 2
        while name.lower() in self.used_fb:
            name = f"{base}{k}"
            k += 1
        self.used_fb.add(name.lower())
        return name

    def spell(self, mi: ModInfo, low: str) -> str:
        return mi.spell.get(low, low)

    # ------------------------------------------------------------------ loading
    def load(self):
        p = self.project
        lang = getattr(p, "form_language", lambda _n: p.language)
        forms = []
        for name in p.forms:
            if lang(name) != "vb-basic":
                self.reasons.append(f"{name}: a form in another language ({lang(name)}) - multi-language projects "
                                    "run on the IDE's runtime")
                continue
            path = p.form_path(name) if hasattr(p, "form_path") else self.folder / f"{name}.form"
            try:
                forms.append((name, Form.load(path)))
            except Exception as ex:  # noqa: BLE001
                self.reasons.append(f"{name}.form: cannot be read ({ex})")
        self.forms = F.collect(forms, self.reasons)
        self.form_by_name = {f.name.lower(): f for f in self.forms}
        for fi in self.forms:
            for img in fi.images:
                if img not in self.images:
                    self.images.append(img)
        srcs = []
        for m in p.modules:
            low = m.lower()
            if not low.endswith((".bas", ".cls")):
                continue
            path = self.folder / m
            srcs.append((Path(m).stem, m, path, None))
        for fi in self.forms:
            srcs.append((fi.name, f"{fi.name}.bas", self.folder / f"{fi.name}.bas", fi))
        from ....languages._refs import proxy_files
        if any(True for _ in proxy_files(self.folder, "*.ref.bas")):
            self.reasons.append("solution references (*.ref.bas / RadCall) need the IDE's runtime")
        for name, fn, path, fi in srcs:
            try:
                src = path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
            except OSError:
                src = ""
            try:
                mod = parse_module(src, name, fn)
            except VBSyntaxError as e:
                self.reasons.append(f"{fn}({e.line}): syntax error: {e.msg}")
                continue
            mi = ModInfo(name, fn, mod, fi, explicit=mod.option_explicit)
            try:
                for t in tokenize(src):
                    if t.kind == "id" and t.raw and t.value not in mi.spell:
                        mi.spell[t.value] = re.sub(r"[$%&!#@]$", "", t.raw)
            except VBSyntaxError:
                pass
            if mod.is_class:
                if mod.implements:
                    self.reason(mi, 0, "Implements (interfaces) is not supported natively")
                if mod.default_member or mod.enum_member:
                    self.reason(mi, 0, "a default / enumerator member (Attribute VB_UserMemId) is not supported natively")
                cname = mod.vb_name or name
                mi.cls = ClassInfo(cname, "", mi)
            if mod.declares:
                for d in mod.declares:
                    self.reason(mi, d.line, f"Declare {d.kind.title()} {d.name} Lib \"{d.lib}\" (Win32 API calls) "
                                            "is not translated natively yet")
            if mod.events:
                self.reason(mi, 0, "Event declarations are not translated natively")
            self.mods.append(mi)

    # ------------------------------------------------------------------ symbols
    def collect(self):
        CLASSES.clear()
        self.classes = {}
        for mi in self.mods:
            if mi.cls is not None:
                mi.cls.fb = self.uniq(self.safe(mi.cls.name))
                CLASSES[mi.cls.name.lower()] = mi.cls.fb
                self.classes[mi.cls.name.lower()] = mi.cls
        # types / enums first (any module)
        for mi in self.mods:
            for d in mi.mod.decls:
                if d[0] == "type":
                    self.types[d[2]] = self.uniq(self.safe(self.spell(mi, d[2])))
                elif d[0] == "enum":
                    self.enums.add(d[2])
        for mi in self.mods:
            for d in mi.mod.decls:
                if d[0] == "type":
                    fields = {}
                    for m in d[3]:
                        mname, mtyp = m[0], m[1]
                        bounds = m[2] if len(m) > 2 else None
                        tt = _tag_of(mtyp, self.types, self.enums)
                        if mtyp.startswith("string*"):
                            tt = ("String", "s")
                        if tt is None or tt[1] == "coll":
                            self.reason(mi, d[1], f"Type {d[2]}: field {mname} As {mtyp} is not supported natively")
                            tt = ("RVar", "v")
                        fv = VarInfo(mname, self.safe(self.spell(mi, mname), local=True), mtyp, tt[1], tt[0],
                                     dims=bounds and list(bounds), scope="field")
                        fv.fixlen = self.fixlen(mi, d[1], mtyp)
                        fields[mname] = fv
                    self.udt_fields[d[2]] = fields
        for mi in self.mods:
            prefix = mi.name + "_"
            for d in mi.mod.decls:
                kind = d[0]
                if kind == "enum":
                    members = {}
                    for mname, val in d[3]:
                        fb = self.uniq(self.safe(self.spell(mi, mname)))
                        members[mname] = fb
                        vi = VarInfo(mname, fb, "long", "i", "Long", scope="const")
                        vi.const_code = None
                        vi.enum_value = val
                        self.gvars.setdefault(mname, vi)
                    self.enum_members[d[2]] = members
                elif kind == "const":
                    for name, expr in d[2]:
                        public = d[3] and mi.form is None and mi.cls is None
                        fb = self.uniq(self.safe(self.spell(mi, name)) if public else prefix + self.safe(self.spell(mi, name), local=True))
                        vi = VarInfo(name, fb, "", "", "", scope="const")
                        vi.expr, vi.mi = expr, mi
                        (self.gvars if public else mi.vars)[name] = vi
                elif kind == "dim":
                    for name, bounds, typ in d[2]:
                        if name in d[4]:
                            self.reason(mi, d[1], f"WithEvents {name} is not supported natively")
                        if mi.cls is not None:              # a field of the class
                            vi = self.make_var(mi, d[1], name, bounds, typ, "field")
                            mi.vars[name] = vi
                            continue
                        public = d[3] and mi.form is None
                        vi = self.make_var(mi, d[1], name, bounds, typ, "module", public)
                        (self.gvars if public else mi.vars)[name] = vi
            for pname, proc in mi.mod.procs.items():
                if proc.kind not in ("sub", "function") and mi.cls is None:
                    self.reason(mi, proc.line, f"Property {proc.kind.title()} in a standard module is not supported natively")
                    continue
                public = proc.public and mi.form is None and mi.cls is None
                raw = proc.display or pname
                if mi.cls is not None:
                    fb = self.safe(raw, local=True)
                    if pname in ("class_initialize", "class_terminate"):
                        fb = pname
                else:
                    fb = self.uniq(self.safe(raw) if public else prefix + self.safe(raw, local=True))
                params = []
                for prm in proc.params:
                    params.append(self.make_param(mi, proc.line, prm))
                ret = None
                if proc.kind in ("function", "get"):
                    rtyp = self.proc_ret_type(mi, proc)
                    tt = _tag_of(rtyp, self.types, self.enums)
                    if tt is None or tt[1] == "coll":
                        self.reason(mi, proc.line, f"Function {raw} As {rtyp} is not supported natively")
                        tt = ("RVar", "v")
                    ret = VarInfo(pname, "vb_res", rtyp, tt[1], tt[0])
                pi = ProcInfo(pname, fb, proc.kind, params, ret, mi, proc, public)
                mi.procs[pname] = pi
                if mi.cls is not None and proc.kind in ("get", "let", "set"):
                    mi.cls.props.setdefault(pname.split(":", 1)[1], {})[proc.kind] = pi
                    if proc.kind == "get" and params:
                        self.reason(mi, proc.line, f"Property Get {raw} with parameters is not supported natively")
                if mi.cls is not None and pname == "class_terminate" and proc.body:
                    self.reason(mi, proc.line, "Class_Terminate is not run natively (objects are not reference counted)")
                if public:
                    self.gprocs.setdefault(pname, pi)

    def proc_ret_type(self, mi, proc) -> str:
        # the parser drops "As T" of a Function: read it back from the source line
        src = getattr(mi, "_src_lines", None)
        if src is None:
            path = self.folder / mi.filename
            try:
                src = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").split("\n")
            except OSError:
                src = []
            mi._src_lines = src
        text = ""
        i = proc.line - 1
        while 0 <= i < len(src):
            text += src[i]
            if not src[i].rstrip().endswith(" _"):
                break
            text = text.rstrip()[:-1]
            i += 1
        text = re.sub(r"'.*$", "", text)
        disp = (proc.display or proc.name.split(":")[-1])
        k = text.lower().find(disp.lower())
        k = k + len(disp) - 8 if k >= 0 else text.lower().find("function")
        depth = 0
        j = text.find("(", k + 8)
        if j >= 0:
            for idx in range(j, len(text)):
                if text[idx] == "(":
                    depth += 1
                elif text[idx] == ")":
                    depth -= 1
                    if depth == 0:
                        rest = text[idx + 1:]
                        break
            else:
                rest = ""
        else:
            rest = text[k + 8:]
        m = re.match(r"\s*As\s+([\w.]+)", rest, re.I)
        if m:
            return m.group(1).split(".")[-1].lower()
        nm = proc.display or proc.name
        if nm.endswith("$"):
            return "string"
        if nm.endswith("%") or nm.endswith("&"):
            return "long"
        return "variant"

    def make_var(self, mi, line, name, bounds, typ, scope, public=False) -> VarInfo:
        typ = typ or "variant"
        if name[-1:] in "$%&!#@" and typ == "variant":
            typ = {"$": "string", "%": "integer", "&": "long", "!": "single", "#": "double", "@": "currency"}[name[-1]]
        tt = _tag_of(typ, self.types, self.enums)
        fixlen = 0
        if typ.startswith("string*"):
            fixlen = self.fixlen(mi, line, typ)
            tt = ("String", "s")
        if tt is None:
            self.reason(mi, line, f"Dim {name} As {typ}: object variables (classes, controls, forms, COM) are not "
                                  "supported natively")
            tt = ("RVar", "v")
        raw = self.spell(mi, name)
        autonew = typ.lower().startswith("new:") and tt[1].startswith("obj:")
        if autonew and scope == "field":
            self.reason(mi, line, f"{name} As New (in a class) is not supported natively; create it in Class_Initialize")
        if scope == "module":
            fb = self.uniq(self.safe(raw) if public else mi.name + "_" + self.safe(raw, local=True))
        else:
            fb = self.safe(raw, local=True)
        dims = None
        if bounds is not None:
            dims = list(bounds)
        vi = VarInfo(name, fb, typ, tt[1], tt[0], dims, scope)
        vi.autonew = autonew
        vi.fixlen = fixlen
        return vi

    def fixlen(self, mi, line, typ) -> int:
        """String * n -> n (a constant length; String * CONST_NAME is looked up)."""
        if not typ.startswith("string*"):
            return 0
        n = typ[7:]
        if n.isdigit():
            return int(n)
        self.reason(mi, line, f"String * {n.lstrip('@')}: the length must be a number natively")
        return 1

    def fwd(self, fbtype: str) -> str:
        """Inside a Type body: classes by their forward name."""
        if fbtype.endswith(" Ptr") and fbtype[:-4].lower() in {c.fb.lower() for c in self.classes.values()}:
            return fbtype[:-4] + "_ Ptr"
        return fbtype

    def make_param(self, mi, line, prm: Param) -> VarInfo:
        if prm.paramarray:
            self.reason(mi, line, f"ParamArray {prm.name} is not supported natively")
        vi = self.make_var(mi, line, prm.name, [] if prm.is_array else None, prm.typ, "param")
        vi.byref = prm.byref
        vi.optional = prm.optional
        vi.default = prm.default
        return vi

    # ------------------------------------------------------------------ output
    def emit(self, line: str, src=None):
        self.out.append(line)
        if src is not None:
            self.line_map[len(self.out)] = src

    # ------------------------------------------------------------------ the program
    def run(self) -> Translation:
        self.load()
        self.collect()
        title = self.project.name
        tr = Translation(title=title, images=list(self.images), uses_forms=bool(self.forms))
        saved = self.out
        # procedures first (they register event wrappers, used names, implicit vars ...)
        proc_out: list[str] = []
        self.out = proc_out
        for mi in self.mods:
            self.cur_mod = mi
            if mi.procs:
                self.emit("")
                self.emit(f"' {'=' * 20} {mi.filename}")
            for pi in mi.procs.values():
                try:
                    self.proc(pi)
                except Unsupported as u:
                    self.reason(mi, u.line or pi.proc.line, u.msg)
        self.bind_events()
        proc_map = self.line_map
        self.line_map = {}
        self.out = []
        H = self.out
        self.emit(f"' {title} - generated by RAD IDE from the VB6 project (VB6 -> FreeBASIC native build).")
        self.emit("' Do not edit: it is written again by Build > Publish.")
        self.emit('#include once "vbrt_forms.bi"')
        if self.uses_fx or any(fi.fx_lines for fi in self.forms):
            self.emit('#include once "vbrt_motion.bi"')
        if self.images:
            self.emit('#include once "vbrt_image.bi"')
        self.emit("")
        # classes are used before they are declared (forward types)
        for c in self.classes.values():
            self.emit(f"Type {c.fb}_ As {c.fb}")
        # types
        for mi in self.mods:
            for d in mi.mod.decls:
                if d[0] == "type":
                    self.emit(f"Type {self.types[d[2]]}", (mi.filename, d[1]))
                    for fname, vi in self.udt_fields[d[2]].items():
                        dims = ""
                        if vi.dims:
                            try:
                                dims = "(" + ", ".join(self.bound_code(mi, lo, hi, const=True) for lo, hi in vi.dims) + ")"
                            except Unsupported as u:
                                self.reason(mi, d[1], u.msg)
                        init = f' = "{" " * vi.fixlen}"' if getattr(vi, "fixlen", 0) and not vi.dims else ""
                        self.emit(f"    {vi.fb}{dims} As {self.fwd(vi.fbtype)}{init}")
                    self.emit("End Type")
        # class modules -> Types with member procedures
        for c in self.classes.values():
            mi = c.mi
            self.cur_mod = mi
            self.emit("")
            self.emit(f"' Class {c.name} ({mi.filename})")
            self.emit(f"Type {c.fb}", (mi.filename, 1))
            for vi in mi.vars.values():
                if vi.scope != "field":
                    continue
                try:
                    dims = ""
                    if vi.dims:
                        dims = "(" + ", ".join(self.bound_code(mi, lo, hi, const=True) for lo, hi in vi.dims) + ")"
                    elif vi.dims == []:
                        dims = "(Any)"
                    self.emit(f"    {vi.fb}{dims} As {self.fwd(vi.fbtype)}")
                except Unsupported as u:
                    self.reason(mi, 0, u.msg)
            for pi in mi.procs.values():
                if pi.name == "class_terminate":
                    continue
                self.emit("    Declare " + self.signature(pi, member_decl=True))
            if not any(vi.scope == "field" for vi in mi.vars.values()) and not mi.procs:
                self.emit("    vb_dummy As Long")
            self.emit("End Type")
            self.emit(f"Dim Shared {c.fb}__null(0 To SizeOf({c.fb})) As UByte")
            self.emit(f"Private Function {c.fb}__chk(ByVal p As {c.fb} Ptr) As {c.fb} Ptr   ' Nothing -> error 91")
            self.emit(f"    If p = 0 Then VBRaise(91): Return Cast({c.fb} Ptr, @{c.fb}__null(0))")
            self.emit("    Return p")
            self.emit("End Function")
        # constants / enums
        self.cur_mod = None
        for mi in self.mods:
            self.cur_mod = mi
            for d in mi.mod.decls:
                if d[0] == "enum":
                    self.emit(f"' Enum {self.spell(mi, d[2])}", (mi.filename, d[1]))
                    for mname, val in d[3]:
                        vi = self.gvars.get(mname)
                        try:
                            code = self.expr(val, None).code
                        except Unsupported as u:
                            self.reason(mi, d[1], u.msg)
                            code = "0"
                        self.emit(f"Const {self.enum_members[d[2]][mname]} = {code}")
                elif d[0] == "const":
                    for name, expr in d[2]:
                        vi = mi.vars.get(name) or self.gvars.get(name)
                        self.const_decl(mi, vi, expr, d[1], module=True)
        # ids
        if self.forms:
            self.emit("")
            self.emit("' forms, controls and menu items")
            for fi in self.forms:
                self.emit(f"Const {fi.const} = {fi.id}")
                for ci in fi.ctls.values():
                    self.emit(f"Const {ci.const} = {ci.id}")
                for an, items in fi.arrays.items():
                    lo, hi = min(items), max(items)
                    ids = ", ".join(items[k].const if k in items else "0" for k in range(lo, hi + 1))
                    self.emit(f"Dim Shared {fi.array_const(an)}({lo} To {hi}) As Long = {{{ids}}}")
        # module-level variables
        self.emit("")
        for mi in self.mods:
            self.cur_mod = mi
            for d in mi.mod.decls:
                if d[0] != "dim":
                    continue
                for name, bounds, typ in d[2]:
                    vi = mi.vars.get(name) or self.gvars.get(name)
                    if vi is None or vi.scope != "module":
                        continue
                    if getattr(vi, "autonew", False):
                        self.autonew.append(f"{vi.fb} = New {CLASSES[vi.tag[4:]]}()")
                    try:
                        self.emit(f"Dim Shared {self.decl_text(mi, vi, const_bounds=True)}", (mi.filename, d[1]))
                    except Unsupported as u:
                        self.reason(mi, d[1], u.msg)
        # declarations
        self.emit("")
        for mi in self.mods:
            if mi.cls is not None:
                continue
            for pi in mi.procs.values():
                self.emit("Declare " + self.signature(pi))
        header_len = len(self.out)
        # procedures
        for ln, src in proc_map.items():
            self.line_map[ln + header_len] = src
        self.out.extend(proc_out)
        # event wrappers
        if self.wrappers:
            self.emit("")
            self.emit("' event procedures -> runtime events")
            self.out.extend(self.wrappers)
        # forms
        self.emit("")
        self.emit("Private Sub VBSetupForms()")
        for fi in self.forms:
            for line in F.setup_code(fi, self.handlers.get(fi.name.lower(), {})):
                self.emit(line)
        self.emit("End Sub")
        self.emit("")
        # start
        self.emit("' ---- start")
        self.emit(f"VBInitCore({fb_str(title)})")
        if self.images:
            self.emit("VBUseImages()")
        self.emit("VBSetupForms()")
        for line in self.autonew:
            self.emit(line)
        start = (self.project.startup or "").lower()
        main = None
        for mi in self.mods:
            if "main" in mi.procs and mi.form is None and mi.cls is None:
                main = mi.procs["main"]
                break
        if start in ("sub main", "main") or start not in self.form_by_name:
            if main is None:
                self.reasons.append("no startup form and no Sub Main")
            else:
                self.emit(f"{main.fb}()")
                self.emit("If vbErrPending Then VBUnhandled()")
        else:
            self.emit(f"VBFormShow({self.form_by_name[start].const})")
        self.emit("VBRun()")
        self.out = saved
        tr.source = "\n".join(H) + "\n"
        tr.reasons = self.reasons
        tr.line_map = self.line_map
        tr.images = list(self.images)
        sf = self.form_by_name.get(start) or (self.forms[0] if self.forms else None)
        tr.icon = str(sf.model.props.get("Icon") or "") if sf is not None else ""
        for fi in self.forms:
            if fi.fx_lines:
                try:
                    from ....motion import native_plan
                    tr.notes += native_plan.notes(fi.model, "py")
                except Exception:  # noqa: BLE001 - notes never break a build
                    pass
        return tr

    # ------------------------------------------------------------------ events
    def bind_events(self):
        for mi in self.mods:
            fi = mi.form
            if fi is None:
                continue
            fh = self.handlers.setdefault(fi.name.lower(), {})
            for pname, pi in mi.procs.items():
                if "_" not in pname:
                    continue
                owner, ev = pname.rsplit("_", 1)
                if ev == "completed" and owner in fi.fx_names and owner not in fi.ctls:
                    # <storyboard>_Completed (rt/vbrt_motion.bi posts it when the animation ends)
                    if any(not getattr(p, "optional", False) for p in pi.params):
                        self.reason(mi, pi.proc.line, f"event {pi.proc.display} takes no arguments")
                        continue
                    wrapper = self.uniq(f"vbev_{F._ident(fi.name)}_{F._ident(pi.proc.display or pname)}")
                    self.wrappers += [f"Private Sub {wrapper}(ByRef e As VBEventArgs)",
                                      f"    {self.call_proc(pi, [], None, pi.proc.line).code}", "End Sub"]
                    fh.setdefault(F.FX_DONE_KEY, {})[owner] = wrapper
                    continue
                evname = next((k for k in F.KNOWN_EVENTS if k.lower() == ev), None)
                if evname is None:
                    continue
                if owner == "form":
                    ctype, key, is_arr = "Form", "", False
                    ok = evname in F.FORM_EVENTS
                else:
                    ci = fi.ctls.get(owner)
                    is_arr = owner in fi.arrays and (ci is None or ci.array)
                    if is_arr:
                        ci = next(iter(fi.arrays[owner].values()))
                    if ci is None:
                        continue
                    key = owner
                    ctype = "Menu" if ci.menu else ci.type
                    ok = evname == "Click" if ci.menu else evname in F.EVENTS.get(ci.type, set())
                if not ok:
                    self.reason(mi, pi.proc.line, f"event {pi.proc.display} ({ctype}.{evname}) is not supported natively")
                    continue
                fields = list(F.EVENT_ARGS[evname][1])
                if ctype == "TabControl" and evname == "Click":
                    fields = ["prevTab"]
                if is_arr:
                    fields = ["index"] + fields
                args, pre, post = [], [], []
                for k, p in enumerate(pi.params):
                    if k >= len(fields):
                        if getattr(p, "optional", False):
                            break
                        args.append({"s": '""', "v": "RV_Empty()"}.get(p.tag, "0"))
                        continue
                    f = fields[k]
                    ftag = F.FIELD_TAG[f]
                    fbt = "Single" if f in ("x", "y") else "Long"
                    if p.fbtype == fbt or (p.tag == ftag and not p.byref):
                        args.append(f"e.{f}")
                    elif p.byref and p.fbtype:
                        # ByRef argument of another type (Validate Cancel As Boolean): a temporary copied back,
                        # so the handler's assignment reaches the runtime
                        tmp = f"vbarg{k}"
                        pre.append(f"    Dim {tmp} As {p.fbtype} = {self.conv(E(f'e.{f}', ftag), p.tag)}")
                        post.append(f"    e.{f} = {self.conv(E(tmp, p.tag), ftag)}")
                        args.append(tmp)
                    else:
                        args.append(self.conv(E(f"e.{f}", ftag), p.tag))
                wrapper = self.uniq(f"vbev_{F._ident(fi.name)}_{F._ident(pi.proc.display or pname)}")
                self.wrappers += [f"Private Sub {wrapper}(ByRef e As VBEventArgs)", *pre,
                                  f"    {pi.fb}({', '.join(args)})", *post,
                                  "End Sub"]
                fh.setdefault(key, {})[evname] = wrapper

    # ------------------------------------------------------------------ declarations
    def bound_code(self, mi, lo, hi, const=False, ctx=None) -> str:
        def one(e):
            x = self.expr(e, ctx)
            return self.conv(x, "i")
        return f"{one(lo) if lo is not None else '0'} To {one(hi)}"

    def decl_text(self, mi, vi: VarInfo, const_bounds=False, ctx=None) -> str:
        if vi.dims is None:
            if getattr(vi, "fixlen", 0):
                return f'{vi.fb} As String = "{" " * vi.fixlen}"'
            return f"{vi.fb} As {vi.fbtype}"
        if not vi.dims:
            return f"{vi.fb}() As {vi.fbtype}"
        b = ", ".join(self.bound_code(mi, lo, hi, const_bounds, ctx) for lo, hi in vi.dims)
        return f"{vi.fb}({b}) As {vi.fbtype}"

    def const_decl(self, mi, vi, expr, line, module):
        try:
            x = self.expr(expr, None if module else self.ctx)
        except Unsupported as u:
            self.reason(mi, u.line or line, u.msg)
            x = E("0", "i")
        vi.tag = x.t if x.t in ("i", "f", "s", "b", "d") else "v"
        vi.fbtype = TAG_FB.get(vi.tag, "RVar")
        pure = re.fullmatch(r"[\w\s.+\-*/()&\"]*", x.code) and not re.search(r"\w\(", x.code)
        if module:
            if pure and vi.tag != "v":
                self.emit(f"Const {vi.fb} = {x.code}", (mi.filename, line))
            else:
                self.emit(f"#define {vi.fb} ({x.code})", (mi.filename, line))
        else:
            self.emit(f"    Dim {vi.fb} As {vi.fbtype} = {x.code}", (mi.filename, line))

    def signature(self, pi: ProcInfo, member_decl=False) -> str:
        ps = []
        t = self.fwd if member_decl else (lambda x: x)
        for p in pi.params:
            if p.dims is not None:
                ps.append(f"{p.fb}() As {t(p.fbtype)}")
            else:
                ps.append(f"{'ByRef' if p.byref else 'ByVal'} {p.fb} As {t(p.fbtype)}")
        cls = pi.mod.cls
        if cls is not None:
            owner = "" if member_decl else cls.fb + "."
            if pi.name == "class_initialize":
                return "Constructor()" if member_decl else f"Constructor {cls.fb}()"
            if pi.kind in ("get", "let", "set"):
                if pi.kind == "get":
                    return f"Property {owner}{pi.fb}() As {t(pi.ret.fbtype)}"
                return f"Property {owner}{pi.fb}({', '.join(ps)})"
            if pi.kind == "function":
                return f"Function {owner}{pi.fb}({', '.join(ps)}) As {t(pi.ret.fbtype)}"
            return f"Sub {owner}{pi.fb}({', '.join(ps)})"
        if pi.kind == "function":
            return f"Function {pi.fb}({', '.join(ps)}) As {pi.ret.fbtype}"
        return f"Sub {pi.fb}({', '.join(ps)})"

    # ------------------------------------------------------------------ procedures
    def proc(self, pi: ProcInfo):
        mi, proc = pi.mod, pi.proc
        if mi.cls is not None and pi.name == "class_terminate":
            return
        ctx = Ctx(self, pi)
        self.ctx = ctx
        # pass 1: statements into a buffer (collects locals, implicit vars, labels)
        body = []
        saved, saved_map = self.out, self.line_map
        self.out, self.line_map = body, {}
        self.block(proc.body, ctx, 1)
        body_map = self.line_map
        self.out, self.line_map = saved, saved_map
        gos = ", ".join(f"vb_gr{k}" for k in ctx.gosub_points) or "vb_err"
        res = ", ".join(f"vb_r{k}" for k in range(1, ctx.resume_points + 1)) or "vb_exit"
        body = [b.replace("{GOSUBS}", gos).replace("{RESUMES}", res) for b in body]
        self.emit("")
        self.emit(("Private " if not pi.public and mi.cls is None else "") + self.signature(pi), (mi.filename, proc.line))
        for decl in ctx.decls:
            self.emit(decl[0], decl[1])
        for name, vi in ctx.implicit.items():
            self.emit(f"    Dim {vi.fb} As RVar")
        if pi.ret is not None:
            self.emit(f"    Dim vb_res As {pi.ret.fbtype}")
        for tmp, typ in ctx.temps.items():
            self.emit(f"    Dim {tmp} As {typ}")
        if ctx.uses_handler:
            self.emit("    Dim vb_onerr As Long")
            self.emit("    Dim vb_inerr As Long")
            if ctx.resume_points:
                self.emit("    Dim vb_rs As Long")
        if ctx.gosub:
            self.emit("    Dim vb_gs(1 To 64) As Long")
            self.emit("    Dim vb_gsp As Long")
        base = len(self.out)
        for k, v in body_map.items():
            self.line_map[k + base] = v
        self.out.extend(body)
        self.emit("vb_exit:")
        if ctx.uses_handler:
            self.emit("    If vb_inerr Then VBErrClear()")
        if mi.cls is not None and pi.name == "class_initialize":
            end_kw = "Constructor"
        elif pi.kind in ("get", "let", "set"):
            end_kw = "Property"
        else:
            end_kw = "Function" if pi.kind == "function" else "Sub"
        if pi.ret is not None:
            self.emit("    Return vb_res")
        else:
            self.emit(f"    Exit {end_kw}")
        self.emit("vb_err:")
        if ctx.uses_handler:
            self.emit("    If vb_inerr OrElse vb_onerr = 0 Then Goto vb_exit_err")
            self.emit("    vbErrPending = 0")
            if ctx.resume_next and ctx.resume_points:
                labels = ", ".join(f"vb_r{k}" for k in range(1, ctx.resume_points + 1))
                self.emit(f"    If vb_onerr = -1 Then On vb_rs Goto {labels}")
            hl = [f"vb_onerr = {k} Then vb_inerr = -1: Goto {lab}" for lab, k in ctx.handler_labels.items()]
            for h in hl:
                self.emit(f"    If {h}")
            self.emit("vb_exit_err:")
            self.emit("    vb_inerr = 0")
        if pi.ret is not None:
            self.emit("    Return vb_res")
        self.emit("End " + end_kw)
        self.ctx = None

    def block(self, stmts, ctx, ind):
        for st in stmts:
            try:
                self.stmt(st, ctx, ind)
            except Unsupported as u:
                self.reason(ctx.mi, u.line or st[1], u.msg)

    def check(self, ctx, ind, line):
        """Error check after a statement."""
        pad = "    " * ind
        loc = f"VBErrAt({line}, @{fb_str(ctx.mi.filename)})"
        if ctx.resume_next or ctx.resume_points_wanted:
            ctx.resume_points += 1
            k = ctx.resume_points
            self.emit(f"{pad}If vbErrPending Then {loc}: vb_rs = {k}: Goto vb_err")
            self.emit(f"vb_r{k}:")
        else:
            self.emit(f"{pad}If vbErrPending Then {loc}: Goto vb_err")

    def line(self, ctx, ind, code, line, check=True):
        self.emit("    " * ind + code, (ctx.mi.filename, line))
        if check and (re.search(r"[A-Za-z_]\w*\(", code) or ctx.uses_handler) and                 not code.startswith(("Goto ", "Exit ", "Return")):
            self.check(ctx, ind, line)


class Ctx:
    """State of the procedure being translated."""

    def __init__(self, tr: Translator, pi: ProcInfo):
        self.tr, self.pi, self.mi = tr, pi, pi.mod
        self.locals: dict = {p.name: p for p in pi.params}
        self.implicit: dict = {}
        self.decls: list = []
        self.temps: dict = {}
        self.withs: list = []
        self.loops: list = []
        self.uses_handler = False
        self.resume_next = False
        self.resume_points_wanted = False
        self.resume_points = 0
        self.resume_lines: list = []
        self.handler_labels: dict = {}
        self.gosub = False
        self.gosub_points: list = []
        self.return_lines: list = []
        self.cond_calls = False
        self._n = 0
        # does the procedure use On Error Resume Next / Resume Next anywhere? (decides resume points)
        flat = repr(pi.proc.body)
        self.resume_points_wanted = "'onerror', " in flat and ("'next')" in flat)

    def new_id(self):
        self._n += 1
        return self._n

    def temp(self, name, typ):
        self.temps.setdefault(name, typ)
        return name

    def lookup_var(self, name):
        if name in self.locals:
            return self.locals[name]
        if name in self.implicit:
            return self.implicit[name]
        if name in self.mi.vars:
            return self.mi.vars[name]
        return self.tr.gvars.get(name)


def translate_project(folder, project=None, fb_root=None, cfg=None) -> Translation:
    t = Translator(Path(folder), project, fb_root, cfg)
    try:
        res = t.run()
    except Unsupported as u:
        t.reasons.append(u.msg)
        res = Translation(reasons=t.reasons)
    return res


__all__ = ["Translation", "Translator", "translate_project"]

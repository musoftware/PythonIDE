"""Conversions, expressions, names and calls (Translator, translate.py)."""
from __future__ import annotations

import datetime as _dt
import re

from . import forms as F
from .forms import fb_str
from ._translate_types import CLASSES, E, NUMERIC, TAG_FB, Unsupported, VB_CONSTANTS, VarInfo
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .translate import ProcInfo


class ExpressionsMixin:
    """Methods of Translator, mixed into it."""

    # ------------------------------------------------------------------ conversions
    def conv(self, x: E, tag: str) -> str:
        if x.t == "ctl":
            x = self.ctl_default(x, self.ctx, 0)
        if x.t == "none":
            raise Unsupported("a Sub has no value")
        if x.t == tag:
            return x.code
        c = x.code
        if tag.startswith("obj:"):
            if x.t == "nothing":
                return "0"
            if x.t == "v":
                return f"Cast({CLASSES[tag[4:]]} Ptr, RV_ToObj({c}))"
            raise Unsupported(f"type mismatch ({self.tagname(x.t)} where an object of class {tag[4:]} is expected)")
        if x.t.startswith("obj:"):
            if tag == "v":
                return f"RV_Obj({c})"
            raise Unsupported(f"an object (class {x.t[4:]}) is used as a value")
        if x.t == "split":
            raise Unsupported("Split() can only be assigned to a String array natively")
        if tag == "v":
            f = {"i": "RV_L", "f": "RV_D", "s": "RV_S", "b": "RV_B", "d": "RV_Dt"}.get(x.t)
            if f:
                return f"{f}({c})"
        elif x.t == "v":
            f = {"i": "RV_ToL", "f": "RV_ToD", "s": "RV_ToS", "b": "RV_ToB", "d": "RV_ToDate"}.get(tag)
            if f:
                return f"{f}({c})"
        elif tag == "i":
            if x.t in ("f", "d"):
                return f"CLng({c})"
            if x.t == "b":
                return c
            if x.t == "s":
                return f"CLng(VBNumS({c}))"
        elif tag == "f":
            if x.t in ("i", "b", "d"):
                return c
            if x.t == "s":
                return f"VBNumS({c})"
        elif tag == "s":
            f = {"i": "VBStrL", "f": "VBStrD", "b": "VBStrB", "d": "VBDateStr"}.get(x.t)
            if f:
                return f"{f}({c})"
        elif tag == "b":
            if x.t in ("i", "f", "d"):
                return f"(({c}) <> 0)"
            if x.t == "s":
                return f"VBBoolS({c})"
        elif tag == "d":
            if x.t in ("i", "f", "b"):
                return c
            if x.t == "s":
                return f"VBDateS({c})"
        raise Unsupported(f"type mismatch ({self.tagname(x.t)} where {self.tagname(tag)} is expected)")

    @staticmethod
    def tagname(t):
        return {"i": "number", "f": "number", "s": "String", "b": "Boolean", "d": "Date", "v": "Variant",
                "coll": "Collection", "form": "Form", "arr": "array", "carr": "control array"}.get(t, t)

    # ------------------------------------------------------------------ expressions
    def expr(self, e, ctx, want="value") -> E:
        if e is None:
            raise Unsupported("missing expression")
        h = getattr(self, "e_" + e[0], None)
        if h is None:
            raise Unsupported(f"expression '{e[0]}' is not supported natively", e[1])
        return h(e, ctx, want)

    def e_num(self, e, ctx, want):
        v = e[2]
        if isinstance(v, float):
            r = repr(v).replace("e+", "e")
            if "e" not in r and "." not in r:
                r += ".0"
            return E(r, "f")
        if abs(v) > 2147483647:
            return E(f"{v}LL", "i")
        return E(str(v), "i")

    def e_str(self, e, ctx, want):
        return E(fb_str(e[2]), "s")

    def e_bool(self, e, ctx, want):
        return E("VBTrue" if e[2] else "VBFalse", "b")

    def e_date(self, e, ctx, want):
        s = e[2]
        for f in ("%m/%d/%Y", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M", "%Y-%m-%d",
                  "%Y-%m-%d %H:%M:%S", "%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p", "%d/%m/%Y"):
            try:
                d = _dt.datetime.strptime(s, f)
                break
            except ValueError:
                continue
        else:
            raise Unsupported(f"date literal #{s}#", e[1])
        if d.year == 1900 and "%Y" not in f:
            d = d.replace(year=1899, month=12, day=30)
        delta = d - _dt.datetime(1899, 12, 30)
        return E(f"({delta.days + delta.seconds / 86400!r})", "d")

    def e_empty(self, e, ctx, want):
        return E("RV_Empty()", "v")

    def e_nothing(self, e, ctx, want):
        return E("0", "nothing")

    def e_paren(self, e, ctx, want):
        x = self.expr(e[2], ctx)
        if x.t == "ctl":
            x = self.ctl_default(x, ctx, e[1])
        return E(f"({x.code})", x.t, x.ctl, x.idcode, x.form, x.var)

    def e_new(self, e, ctx, want):
        c = self.classes.get(e[2].lower())
        if c is not None:
            return E(f"New {c.fb}()", "obj:" + e[2].lower())
        raise Unsupported(f"New {e[2]}: objects are not supported natively (only Collection)", e[1])

    def e_typeof(self, e, ctx, want):
        raise Unsupported("TypeOf ... Is is not supported natively", e[1])

    def e_named(self, e, ctx, want):
        raise Unsupported("named argument outside a call", e[1])

    def e_missing(self, e, ctx, want):
        return E("", "missing")

    def e_me(self, e, ctx, want):
        if ctx is not None and ctx.mi.cls is not None:
            return E("(@This)", "obj:" + ctx.mi.cls.name.lower())
        fi = ctx.mi.form if ctx else None
        if fi is None:
            raise Unsupported("Me outside a form", e[1])
        return E(fi.const, "form", form=fi)

    def e_withobj(self, e, ctx, want):
        if not ctx or not ctx.withs:
            raise Unsupported("'.' outside a With block", e[1])
        return ctx.withs[-1]

    def e_unop(self, e, ctx, want):
        op = e[2]
        x = self.expr(e[3], ctx)
        if x.t == "ctl":
            x = self.ctl_default(x, ctx, e[1])
        if op == "-":
            if x.t in ("i", "f"):
                return E(f"(-{x.code})", x.t)
            if x.t in ("b",):
                return E(f"(-{x.code})", "i")
            if x.t == "d":
                return E(f"(-{x.code})", "d")
            return E(f"RV_Neg({self.conv(x, 'v')})", "v")
        if op == "not":
            if x.t in ("b", "i"):
                return E(f"(Not {x.code})", x.t)
            if x.t in ("f", "d"):
                return E(f"(Not CLng({x.code}))", "i")
            if x.t == "s":
                return E(f"(Not CLng(VBNumS({x.code})))", "i")
            return E(f"RV_Not({self.conv(x, 'v')})", "v")
        raise Unsupported(f"operator {op}", e[1])

    def e_binop(self, e, ctx, want):
        op = e[2]
        a, b = self.expr(e[3], ctx), self.expr(e[4], ctx)
        if op == "is":
            def ptr(x):
                if x.t == "nothing":
                    return "0"
                if x.t.startswith("obj:"):
                    return x.code
                if x.t == "v":
                    return f"RV_ToObj({x.code})"
                raise Unsupported("Is compares objects", e[1])
            return E(f"({ptr(a)} = {ptr(b)})", "b")
        if a.t == "ctl":
            a = self.ctl_default(a, ctx, e[1])
        if b.t == "ctl":
            b = self.ctl_default(b, ctx, e[1])
        for x in (a, b):
            if x.t not in ("i", "f", "s", "b", "d", "v"):
                raise Unsupported(f"operator {op} on {self.tagname(x.t)}", e[1])
        anyv = "v" in (a.t, b.t)
        num = lambda t: t in NUMERIC
        if op == "&":
            return E(f"({self.conv(a, 's')} & {self.conv(b, 's')})", "s")
        if op in ("+", "-", "*"):
            if anyv or (a.t == "s" and b.t == "s" and op != "+") or (op == "+" and "s" in (a.t, b.t) and a.t != b.t):
                if op == "+" and a.t == "s" and b.t == "s":
                    return E(f"({a.code} & {b.code})", "s")
                f = {"+": "RV_Add", "-": "RV_Sub", "*": "RV_Mul"}[op]
                return E(f"{f}({self.conv(a, 'v')}, {self.conv(b, 'v')})", "v")
            if op == "+" and a.t == "s" and b.t == "s":
                return E(f"({a.code} & {b.code})", "s")
            if "d" in (a.t, b.t):
                if op == "-" and a.t == "d" and b.t == "d":
                    return E(f"({a.code} - {b.code})", "f")
                if op in ("+", "-"):
                    return E(f"({self.conv(a, 'f')} {op} {self.conv(b, 'f')})", "d")
            t = "i" if a.t in ("i", "b") and b.t in ("i", "b") else "f"
            if t == "i" and op == "*":          # the IDE's interpreter has no 32-bit overflow
                return E(f"(CLngInt({a.code}) * {b.code})", t)
            return E(f"({self.conv(a, t)} {op} {self.conv(b, t)})", t)
        if op in ("/", "\\", "mod", "^"):
            if anyv or "s" in (a.t, b.t):
                f = {"/": "RV_Div", "\\": "RV_IDiv", "mod": "RV_Mod", "^": "RV_Pow"}[op]
                return E(f"{f}({self.conv(a, 'v')}, {self.conv(b, 'v')})", "v")
            if op == "/":
                return E(f"VBDiv({self.conv(a, 'f')}, {self.conv(b, 'f')})", "f")
            if op == "\\":
                return E(f"VBIDiv({self.conv(a, 'f')}, {self.conv(b, 'f')})", "i")
            if op == "mod":
                return E(f"VBMod({self.conv(a, 'f')}, {self.conv(b, 'f')})", "i")
            return E(f"({self.conv(a, 'f')} ^ {self.conv(b, 'f')})", "f")
        if op in ("=", "<>", "<", ">", "<=", ">="):
            if a.t == "s" and b.t == "s":
                return E(f"({a.code} {op} {b.code})", "b")
            if num(a.t) and num(b.t):
                return E(f"({a.code} {op} {b.code})", "b")
            return E(f"(RV_Cmp({self.conv(a, 'v')}, {self.conv(b, 'v')}) {op} 0)", "b")
        if op == "like":
            return E(f"VBLike({self.conv(a, 's')}, {self.conv(b, 's')})", "b")
        if op in ("and", "or", "xor", "eqv", "imp"):
            if anyv:
                if op in ("eqv", "imp"):
                    raise Unsupported(f"{op.title()} on Variants", e[1])
                f = {"and": "RV_And", "or": "RV_Or", "xor": "RV_Xor"}[op]
                return E(f"{f}({self.conv(a, 'v')}, {self.conv(b, 'v')})", "v")
            t = "b" if a.t == "b" and b.t == "b" else "i"
            x, y = self.conv(a, t), self.conv(b, t)
            if op == "eqv":
                return E(f"(Not ({x} Xor {y}))", t)
            if op == "imp":
                return E(f"((Not {x}) Or {y})", t)
            return E(f"({x} {op.title()} {y})", t)
        raise Unsupported(f"operator {op}", e[1])

    # names -------------------------------------------------------------
    def var_ref(self, vi: VarInfo, ctx) -> str:
        return vi.fb

    def e_name(self, e, ctx, want):
        name = e[2]
        raw = e[3] if len(e) > 3 else name
        base = re.sub(r"[$%&!#@]$", "", name)
        line = e[1]
        # variables
        if ctx is not None:
            if ctx.pi.ret is not None and base == ctx.pi.name.split(":")[-1] and want != "call":
                return E("vb_res", ctx.pi.ret.tag, lval=True)
            vi = ctx.lookup_var(base)
            if vi is not None:
                return self.var_expr(vi, ctx, line)
        else:
            vi = self.cur_mod.vars.get(base) if self.cur_mod else None
            vi = vi or self.gvars.get(base)
            if vi is not None:
                return self.var_expr(vi, ctx, line)
        mi = ctx.mi if ctx else self.cur_mod
        fi = mi.form if mi else None
        if mi is not None and mi.cls is not None and base in mi.cls.props:
            pr = mi.cls.props[base]
            if want == "lvalue":
                setter = pr.get("let") or pr.get("set")
                if setter is None:
                    raise Unsupported(f"property {raw} has no Let", line)
                return E(f"This.{setter.fb} = {{V}}", "setfn", idcode=setter.params[-1].tag if setter.params else "v")
            if "get" in pr:
                return E(f"This.{pr['get'].fb}", pr["get"].ret.tag)
        # controls of this form
        if fi is not None:
            ci = fi.ctls.get(base)
            if ci is not None and not ci.array:
                return E(ci.const, "ctl", ctl=ci, idcode=ci.const)
            if base in fi.arrays:
                return E(fi.array_const(base), "carr", ctl=fi.arrays[base], form=fi)
        # procedures
        pi = self.find_proc(base, mi)
        if pi is not None:
            if want == "call":
                return E(pi.fb, "proc", var=pi)
            return self.call_proc(pi, [], ctx, line)
        # forms
        if base in self.form_by_name:
            f = self.form_by_name[base]
            return E(f.const, "form", form=f)
        if base in self.enum_members:
            return E(base, "enum")
        for m in self.mods:
            if m.name.lower() == base and m.form is None:
                return E(base, "module", var=m)
        if base in ("app", "screen", "clipboard", "err", "debug", "printer"):
            if base == "err" and want not in ("object", "call"):
                return E("VBErr.Number", "i", lval=True)
            return E(base, "sys:" + base)
        if base in VB_CONSTANTS:
            c, t = VB_CONSTANTS[base]
            return E(c, t)
        b = self.builtin(base, [], ctx, line, bare=True)
        if b is not None:
            return b
        if fi is not None and (base in F.FORM_PROPS or base in F.FORM_MOTION):
            return self.form_member(E(fi.const, "form", form=fi), base, [], ctx, line, want)
        if fi is not None and base in fi.fx_names:          # fx8.Begin / Storyboard1.Stop
            return E(fb_str(raw), "fxsb", form=fi)
        # implicit variable (no Option Explicit)
        if ctx is not None and not mi.explicit:
            vi = ctx.implicit.get(base)
            if vi is None:
                vi = VarInfo(base, self.safe(self.spell(mi, base), local=True), "variant", "v", "RVar")
                ctx.implicit[base] = vi
            return E(vi.fb, "v", var=vi, lval=True)
        raise Unsupported(f"'{raw}' is not declared (or not supported natively)", line)

    def var_expr(self, vi: VarInfo, ctx, line) -> E:
        if vi.scope == "const":
            if vi.tag == "" and getattr(vi, "expr", None) is not None:
                x = self.expr(vi.expr, None)
                vi.tag = x.t if x.t in ("i", "f", "s", "b", "d") else "v"
                vi.fbtype = TAG_FB.get(vi.tag, "RVar")
            if getattr(vi, "enum_value", None) is not None and vi.tag == "":
                vi.tag = "i"
            return E(vi.fb, vi.tag or "i")
        if vi.dims is not None:
            return E(vi.fb, "arr", var=vi, lval=True)
        return E(vi.fb, vi.tag, var=vi, lval=True)

    def find_proc(self, name, mi):
        if mi is not None and name in mi.procs:
            return mi.procs[name]
        return self.gprocs.get(name)

    # calls -------------------------------------------------------------
    def e_call(self, e, ctx, want):
        _, line, target, args = e
        if target[0] == "name":
            name = re.sub(r"[$%&!#@]$", "", target[2])
            vi = ctx.lookup_var(name) if ctx else (self.cur_mod.vars.get(name) if self.cur_mod else None) or self.gvars.get(name)
            if ctx is not None and ctx.pi.ret is not None and name == ctx.pi.name.split(":")[-1] and args:
                vi = None
            if vi is not None:
                if vi.dims is not None:
                    return self.index_array(E(vi.fb, "arr", var=vi), args, ctx, line)
                if vi.tag == "coll":
                    return self.coll_item(E(vi.fb, "coll", var=vi), args, ctx, line)
                if vi.tag == "v" and args:
                    raise Unsupported(f"{name}(...): arrays inside a Variant are not supported natively", line)
            mi = ctx.mi if ctx else self.cur_mod
            fi = mi.form if mi else None
            if fi is not None and name in fi.arrays and (vi is None):
                return self.ctl_array_item(fi, name, args, ctx, line)
            pi = self.find_proc(name, mi)
            if pi is not None:
                return self.call_proc(pi, args, ctx, line)
            if fi is not None and name in F.FORM_MOTION:      # GoToState "Alert" inside the form's module
                return self.form_member(E(fi.const, "form", form=fi), name, args, ctx, line, want)
            b = self.builtin(name, args, ctx, line)
            if b is not None:
                return b
            raise Unsupported(f"'{target[3] if len(target) > 3 else name}' is not a known Sub/Function/array", line)
        if target[0] == "member":
            obj = self.expr(target[2], ctx, want="object")
            return self.member(obj, target[3], args, ctx, line, want, called=True)
        base = self.expr(target, ctx)
        if base.t == "carr":
            raise Unsupported("control array", line)
        if base.t == "coll":
            return self.coll_item(base, args, ctx, line)
        if base.t == "ctl" and base.ctl.type in ("ListBox", "ComboBox"):
            raise Unsupported("default member call on a control", line)
        raise Unsupported("call on an expression", line)

    def index_array(self, a: E, args, ctx, line) -> E:
        vi = a.var
        if vi.dims and len(args) != len(vi.dims):
            raise Unsupported(f"{vi.name}: wrong number of subscripts", line)
        idx = []
        for k, arg in enumerate(args):
            x = self.expr(arg, ctx)
            idx.append(f"VBIX({a.code}, {k + 1}, {self.conv(x, 'f') if x.t != 'i' else x.code})")
        tag = vi.tag
        ev = VarInfo(vi.name, vi.fb, vi.vbtype, vi.tag, vi.fbtype)
        ev.fixlen = getattr(vi, "fixlen", 0)
        return E(f"{a.code}({', '.join(idx)})", tag, var=ev, lval=True)

    def coll_item(self, c: E, args, ctx, line) -> E:
        if len(args) != 1:
            raise Unsupported("Collection item needs one key / index", line)
        return E(f"VBColItem({c.code}, {self.conv(self.expr(args[0], ctx), 'v')})", "v")

    def ctl_array_item(self, fi, name, args, ctx, line) -> E:
        if len(args) != 1:
            raise Unsupported(f"{name}(...): control arrays have one index", line)
        items = fi.arrays[name]
        first = items[min(items)]
        arr = fi.array_const(name)
        x = self.expr(args[0], ctx)
        code = f"{arr}(VBIX({arr}, 1, {self.conv(x, 'f') if x.t != 'i' else x.code}))"
        return E(code, "ctl", ctl=first, idcode=code)

    def arg_list(self, pi: ProcInfo, args, ctx, line) -> list[str]:
        params = pi.params
        vals: list = [None] * len(params)
        pos = 0
        for a in args:
            if a[0] == "named":
                for i, p in enumerate(params):
                    if p.name == a[2]:
                        vals[i] = a[3]
                        break
                else:
                    raise Unsupported(f"{pi.proc.display}: no parameter {a[2]}", line)
            else:
                if pos >= len(params):
                    raise Unsupported(f"{pi.proc.display}: too many arguments", line)
                vals[pos] = a if a[0] != "missing" else None
                pos += 1
        out = []
        for p, a in zip(params, vals):
            if a is None:
                if not getattr(p, "optional", False):
                    raise Unsupported(f"{pi.proc.display}: argument {p.name} is not optional", line)
                d = getattr(p, "default", None)
                if p.dims is not None:
                    raise Unsupported("optional array parameter", line)
                if d is not None:
                    out.append(self.conv(self.expr(d, None), p.tag))
                else:
                    out.append({"i": "0", "f": "0", "s": '""', "b": "0", "d": "0", "v": "RV_Missing()"}.get(p.tag, "0"))
                continue
            x = self.expr(a, ctx)
            if p.dims is not None:
                if x.t != "arr":
                    raise Unsupported(f"{pi.proc.display}: {p.name} needs an array", line)
                if x.var.fbtype != p.fbtype:
                    raise Unsupported(f"{pi.proc.display}: array type mismatch for {p.name}", line)
                out.append(f"{x.code}()")
                continue
            if p.tag.startswith("obj:"):
                out.append(self.conv(x, p.tag))
                continue
            if p.tag.startswith("udt:") or p.tag == "coll":
                if x.t != p.tag:
                    raise Unsupported(f"{pi.proc.display}: type mismatch for {p.name}", line)
                out.append(x.code)
                continue
            out.append(self.conv(x, p.tag))
        return out

    def call_proc(self, pi: ProcInfo, args, ctx, line, obj: str = "") -> E:
        a = self.arg_list(pi, args, ctx, line)
        if pi.mod.cls is not None:
            obj = obj or "This."
        code = f"{obj}{pi.fb}({', '.join(a)})"
        if pi.kind == "sub":
            return E(code, "none")
        return E(code, pi.ret.tag)

    def call_statement(self, target, args, ctx, line):
        """A call used as a statement: Foo a, b / obj.Method a / MsgBox "x"."""
        if target[0] == "name":
            name = re.sub(r"[$%&!#@]$", "", target[2])
            mi = ctx.mi
            pi = self.find_proc(name, mi)
            if pi is not None and ctx.lookup_var(name) is None:
                return self.call_proc(pi, args, ctx, line).code
            st = self.statement_builtin(name, args, ctx, line)
            if st is not None:
                return st
            x = self.expr(("call", line, target, args) if args else target, ctx, want="call")
            if x.t in ("none", "i", "f", "s", "b", "d", "v"):
                return x.code
            raise Unsupported(f"'{name}' cannot be called as a statement", line)
        if target[0] == "member":
            obj = self.expr(target[2], ctx, want="object")
            x = self.member(obj, target[3], args, ctx, line, "stmt", called=True)
            if x.t == "noop":
                return None
            return x.code
        x = self.expr(("call", line, target, args), ctx)
        return x.code

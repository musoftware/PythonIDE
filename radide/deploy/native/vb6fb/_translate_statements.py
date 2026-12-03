"""Statement and assignment translation (Translator, translate.py)."""
from __future__ import annotations

import re

from . import forms as F
from ._translate_types import CLASSES, E, TAG_FB, Unsupported, VarInfo


class StatementsMixin:
    """Methods of Translator, mixed into it."""

    # ------------------------------------------------------------------ statements
    def stmt(self, st, ctx, ind):
        kind, line = st[0], st[1]
        h = getattr(self, "s_" + kind, None)
        if h is None:
            raise Unsupported(f"statement '{kind}' is not supported natively", line)
        h(st, ctx, ind)

    def s_nop(self, st, ctx, ind):
        pass

    def s_label(self, st, ctx, ind):
        self.emit(f"L_{F._ident(st[2])}:", (ctx.mi.filename, st[1]))

    def s_dim(self, st, ctx, ind):
        mi = ctx.mi
        for name, bounds, typ in st[2]:
            if name in st[4]:
                raise Unsupported(f"WithEvents {name} is not supported natively", st[1])
            vi = self.make_var(mi, st[1], name, bounds, typ, "local")
            if name in ctx.locals and ctx.locals[name].scope == "local":
                pass
            ctx.locals[name] = vi
            if vi.dims and not all(self.is_const(lo, ctx) and self.is_const(hi, ctx) for lo, hi in vi.dims):
                # bounds from variables: a dynamic array sized here
                ctx.decls.append((f"    Dim {vi.fb}() As {vi.fbtype}", (mi.filename, st[1])))
                b = ", ".join(self.bound_code(mi, lo, hi, ctx=ctx) for lo, hi in vi.dims)
                self.line(ctx, ind, f"ReDim {vi.fb}({b})", st[1])
                continue
            init = f" = New {CLASSES[vi.tag[4:]]}()" if getattr(vi, "autonew", False) and vi.dims is None else ""
            ctx.decls.append(("    " + ("Static " if st[0] == "static" else "Dim ") + self.decl_text(mi, vi, ctx=ctx) + init,
                              (mi.filename, st[1])))

    def is_const(self, e, ctx) -> bool:
        if e is None:
            return True
        k = e[0]
        if k in ("num", "str", "bool"):
            return True
        if k == "paren":
            return self.is_const(e[2], ctx)
        if k == "unop":
            return self.is_const(e[3], ctx)
        if k == "binop":
            return self.is_const(e[3], ctx) and self.is_const(e[4], ctx)
        if k == "name":
            vi = ctx.lookup_var(e[2]) if ctx else None
            return vi is not None and vi.scope == "const" and vi.tag != "v"
        return False

    def s_const(self, st, ctx, ind):
        for name, expr in st[2]:
            vi = VarInfo(name, self.safe(self.spell(ctx.mi, name), local=True), "", "", "", scope="const")
            x = self.expr(expr, ctx)
            vi.tag = x.t if x.t in ("i", "f", "s", "b", "d") else "v"
            vi.fbtype = TAG_FB.get(vi.tag, "RVar")
            ctx.locals[name] = vi
            ctx.decls.append((f"    Dim {vi.fb} As {vi.fbtype} = {self.conv(x, vi.tag)}", (ctx.mi.filename, st[1])))

    def s_redim(self, st, ctx, ind):
        for name, bounds, typ in st[2]:
            vi = ctx.lookup_var(name)
            if vi is None:
                vi = self.make_var(ctx.mi, st[1], name, [], typ, "local")
                ctx.locals[name] = vi
                ctx.decls.append((f"    Dim {vi.fb}() As {vi.fbtype}", (ctx.mi.filename, st[1])))
            if vi.dims is None:
                raise Unsupported(f"ReDim {name}: arrays inside a Variant are not supported natively", st[1])
            b = ", ".join(self.bound_code(ctx.mi, lo, hi, ctx=ctx) for lo, hi in bounds)
            self.line(ctx, ind, f"ReDim {'Preserve ' if st[3] else ''}{self.var_ref(vi, ctx)}({b})", st[1])

    def s_erase(self, st, ctx, ind):
        for name in st[2]:
            vi = ctx.lookup_var(name)
            if vi is None or vi.dims is None:
                raise Unsupported(f"Erase {name}: not an array", st[1])
            self.line(ctx, ind, f"Erase {self.var_ref(vi, ctx)}", st[1], check=False)

    def s_assign(self, st, ctx, ind):
        self.assign(st[2], st[3], ctx, ind, st[1])

    def s_set(self, st, ctx, ind):
        target, value = st[2], st[3]
        t = self.expr(target, ctx, want="lvalue")
        if t.t == "coll":
            if value[0] == "new" and value[2].lower() == "collection" or value[0] == "nothing":
                self.line(ctx, ind, f"VBColClear({t.code})", st[1], check=False)
                return
            v = self.expr(value, ctx)
            if v.t == "coll":
                self.line(ctx, ind, f"{t.code} = {v.code}", st[1], check=False)
                return
        v = self.expr(value, ctx)
        if t.t.startswith("obj:") or (t.t == "v" and v.t.startswith("obj:")) or t.t == "setfn":
            self.store(t, v, ctx, ind, st[1])
            return
        raise Unsupported("Set: only Collection and class objects are supported natively", st[1])

    def s_callstmt(self, st, ctx, ind):
        call = st[2]
        target, args = call[2], call[3]
        code = self.call_statement(target, args, ctx, st[1])
        if code is None:
            return
        for c in (code if isinstance(code, list) else [code]):
            self.line(ctx, ind, c, st[1])

    def s_if(self, st, ctx, ind):
        pad = "    " * ind
        first = True
        for cond, body in st[2]:
            c = self.cond(cond, ctx)
            self.emit(f"{pad}{'If' if first else 'ElseIf'} {c} Then", (ctx.mi.filename, st[1]))
            first = False
            self.block(body, ctx, ind + 1)
        if st[3]:
            self.emit(f"{pad}Else")
            self.block(st[3], ctx, ind + 1)
        self.emit(f"{pad}End If")
        if ctx.cond_calls:
            self.check(ctx, ind, st[1])
            ctx.cond_calls = False

    def cond(self, e, ctx) -> str:
        x = self.expr(e, ctx)
        if re.search(r"[A-Za-z_]\w*\(", x.code):
            ctx.cond_calls = True
        if x.t == "b":
            return x.code
        return self.conv(x, "b")

    def s_select(self, st, ctx, ind):
        pad = "    " * ind
        subj = self.expr(st[2], ctx)
        if subj.t in ("ctl",):
            subj = self.ctl_default(subj, ctx, st[1])
        if subj.t not in ("i", "f", "s", "b", "d", "v"):
            raise Unsupported("Select Case on an object", st[1])
        ctx.cond_calls = "(" in subj.code
        if subj.t == "v":
            tmp = ctx.temp("vb_sel", "RVar")
            self.emit(f"{pad}{tmp} = {subj.code}", (ctx.mi.filename, st[1]))
            first = True
            for tests, body in st[3]:
                conds = []
                for t in tests:
                    if t[0] == "eq":
                        conds.append(f"(RV_Cmp({tmp}, {self.conv(self.expr(t[1], ctx), 'v')}) = 0)")
                    elif t[0] == "range":
                        conds.append(f"(RV_Cmp({tmp}, {self.conv(self.expr(t[1], ctx), 'v')}) >= 0 AndAlso "
                                     f"RV_Cmp({tmp}, {self.conv(self.expr(t[2], ctx), 'v')}) <= 0)")
                    else:
                        op = {"=": "=", "<>": "<>", "<": "<", ">": ">", "<=": "<=", ">=": ">="}[t[1]]
                        conds.append(f"(RV_Cmp({tmp}, {self.conv(self.expr(t[2], ctx), 'v')}) {op} 0)")
                self.emit(f"{pad}{'If' if first else 'ElseIf'} {' OrElse '.join(conds)} Then")
                first = False
                self.block(body, ctx, ind + 1)
            if st[4]:
                if first:
                    self.emit(f"{pad}If -1 Then")
                    first = False
                else:
                    self.emit(f"{pad}Else")
                self.block(st[4], ctx, ind + 1)
            if not first:
                self.emit(f"{pad}End If")
            return
        tag = subj.t if subj.t != "b" else "i"
        self.emit(f"{pad}Select Case {self.conv(subj, tag)}", (ctx.mi.filename, st[1]))
        for tests, body in st[3]:
            parts = []
            for t in tests:
                if t[0] == "eq":
                    parts.append(self.conv(self.expr(t[1], ctx), tag))
                elif t[0] == "range":
                    parts.append(f"{self.conv(self.expr(t[1], ctx), tag)} To {self.conv(self.expr(t[2], ctx), tag)}")
                else:
                    parts.append(f"Is {t[1]} {self.conv(self.expr(t[2], ctx), tag)}")
            self.emit(f"{pad}Case {', '.join(parts)}")
            self.block(body, ctx, ind + 1)
        if st[4]:
            self.emit(f"{pad}Case Else")
            self.block(st[4], ctx, ind + 1)
        self.emit(f"{pad}End Select")
        if ctx.cond_calls:
            self.check(ctx, ind, st[1])
            ctx.cond_calls = False

    def s_for(self, st, ctx, ind):
        pad = "    " * ind
        _, line, var, start, stop, step, body = st
        v = self.expr(("name", line, var), ctx, want="lvalue")
        a, b = self.expr(start, ctx), self.expr(stop, ctx)
        s = self.expr(step, ctx) if step is not None else None
        if v.t in ("i", "f"):
            stepc = f" Step {self.conv(s, v.t)}" if s is not None else ""
            self.emit(f"{pad}For {v.code} = {self.conv(a, v.t)} To {self.conv(b, v.t)}{stepc}", (ctx.mi.filename, line))
            ctx.loops.append(("for", None))
            self.block(body, ctx, ind + 1)
            ctx.loops.pop()
            self.emit(f"{pad}Next")
            return
        if v.t != "v":
            raise Unsupported(f"For: the counter {var} must be a number", line)
        n = ctx.new_id()
        endv, stepv = ctx.temp(f"vb_fend{n}", "Double"), ctx.temp(f"vb_fstep{n}", "Double")
        self.emit(f"{pad}{v.code} = {self.conv(a, 'v')}: {endv} = {self.conv(b, 'f')}: "
                  f"{stepv} = {self.conv(s, 'f') if s is not None else '1'}", (ctx.mi.filename, line))
        self.emit(f"{pad}Do While IIf({stepv} >= 0, RV_ToD({v.code}) <= {endv}, RV_ToD({v.code}) >= {endv})")
        ctx.loops.append(("vfor", f"vb_fx{n}"))
        self.block(body, ctx, ind + 1)
        ctx.loops.pop()
        self.emit(f"{pad}    {v.code} = RV_Add({v.code}, RV_D({stepv}))")
        self.emit(f"{pad}Loop")
        self.emit(f"vb_fx{n}:")

    def s_foreach(self, st, ctx, ind):
        pad = "    " * ind
        _, line, var, coll, body = st
        v = self.expr(("name", line, var), ctx, want="lvalue")
        c = self.expr(coll, ctx)
        n = ctx.new_id()
        i = ctx.temp(f"vb_fe{n}", "Long")
        if c.t == "coll":
            self.emit(f"{pad}For {i} = 1 To {c.code}.count", (ctx.mi.filename, line))
            self.emit(f"{pad}    {v.code} = {self.conv(E(f'{c.code}.items({i} - 1)', 'v'), v.t)}")
        elif c.t == "arr":
            self.emit(f"{pad}For {i} = LBound({c.code}) To UBound({c.code})", (ctx.mi.filename, line))
            self.emit(f"{pad}    {v.code} = {self.conv(E(f'{c.code}({i})', c.var.tag), v.t)}")
        else:
            raise Unsupported("For Each works natively over arrays and Collections only", line)
        ctx.loops.append(("for", None))
        self.block(body, ctx, ind + 1)
        ctx.loops.pop()
        self.emit(f"{pad}Next")

    def s_do(self, st, ctx, ind):
        pad = "    " * ind
        _, line, pre, post, body = st
        head = "Do"
        if pre:
            head += f" {pre[0].title()} {self.cond(pre[1], ctx)}"
        self.emit(pad + head, (ctx.mi.filename, line))
        ctx.loops.append(("do", None))
        self.block(body, ctx, ind + 1)
        ctx.loops.pop()
        tail = "Loop"
        if post:
            tail += f" {post[0].title()} {self.cond(post[1], ctx)}"
        self.emit(pad + tail)
        if ctx.cond_calls:
            self.check(ctx, ind, line)
            ctx.cond_calls = False

    def s_with(self, st, ctx, ind):
        obj = self.expr(st[2], ctx, want="object")
        ctx.withs.append(obj)
        self.block(st[3], ctx, ind)
        ctx.withs.pop()

    def s_exit(self, st, ctx, ind):
        what = st[2]
        pad = "    " * ind
        if what in ("sub", "function", "property"):
            self.emit(f"{pad}Goto vb_exit", (ctx.mi.filename, st[1]))
        elif what == "for":
            for kind, lab in reversed(ctx.loops):
                if kind in ("for", "vfor"):
                    self.emit(f"{pad}{'Exit For' if kind == 'for' else 'Goto ' + lab}", (ctx.mi.filename, st[1]))
                    return
            raise Unsupported("Exit For outside a For loop", st[1])
        elif what == "do":
            self.emit(f"{pad}Exit Do", (ctx.mi.filename, st[1]))
        else:
            raise Unsupported(f"Exit {what}", st[1])

    def s_end(self, st, ctx, ind):
        self.emit("    " * ind + "VBEnd()", (ctx.mi.filename, st[1]))

    def s_stop(self, st, ctx, ind):
        pass

    def s_goto(self, st, ctx, ind):
        self.emit("    " * ind + f"Goto L_{F._ident(st[2])}", (ctx.mi.filename, st[1]))

    def s_gosub(self, st, ctx, ind):
        ctx.gosub = True
        n = len(ctx.gosub_points) + 1
        ctx.gosub_points.append(n)
        pad = "    " * ind
        self.emit(f"{pad}vb_gsp += 1: vb_gs(vb_gsp) = {n}: Goto L_{F._ident(st[2])}", (ctx.mi.filename, st[1]))
        self.emit(f"vb_gr{n}:")

    def s_return(self, st, ctx, ind):
        ctx.gosub = True
        pad = "    " * ind
        self.emit(f"{pad}If vb_gsp = 0 Then VBRaise(3): Goto vb_err", (ctx.mi.filename, st[1]))
        ctx.return_lines.append(len(self.out))
        self.emit(f"{pad}vb_gsp -= 1: On vb_gs(vb_gsp + 1) Goto {{GOSUBS}}")

    def s_ongoto(self, st, ctx, ind):
        if st[3] != "goto":
            raise Unsupported("On ... GoSub is not supported natively", st[1])
        x = self.expr(st[2], ctx)
        labels = ", ".join(f"L_{F._ident(l)}" for l in st[4])
        self.line(ctx, ind, f"On {self.conv(x, 'i')} Goto {labels}", st[1], check=False)

    def s_onerror(self, st, ctx, ind):
        target = st[2]
        ctx.uses_handler = True
        pad = "    " * ind
        if target == "next":
            ctx.resume_next = True
            self.emit(f"{pad}vb_onerr = -1", (ctx.mi.filename, st[1]))
        elif target == "0":
            self.emit(f"{pad}vb_onerr = 0", (ctx.mi.filename, st[1]))
        else:
            lab = f"L_{F._ident(target)}"
            k = ctx.handler_labels.setdefault(lab, len(ctx.handler_labels) + 1)
            self.emit(f"{pad}vb_onerr = {k}", (ctx.mi.filename, st[1]))

    def s_resume(self, st, ctx, ind):
        pad = "    " * ind
        target = st[2]
        ctx.uses_handler = True
        if target == "next":
            ctx.resume_next = True
            ctx.resume_points_wanted = True
            self.emit(f"{pad}vb_inerr = 0: VBErrClear(): On vb_rs Goto {{RESUMES}}", (ctx.mi.filename, st[1]))
            ctx.resume_lines.append(len(self.out))
        elif target == "":
            raise Unsupported("Resume (retry the failing statement) is not supported natively; use Resume Next or "
                              "Resume <label>", st[1])
        else:
            self.emit(f"{pad}vb_inerr = 0: VBErrClear(): Goto L_{F._ident(target)}", (ctx.mi.filename, st[1]))

    def s_errorstmt(self, st, ctx, ind):
        self.line(ctx, ind, f"VBRaise({self.conv(self.expr(st[2], ctx), 'i')})", st[1])

    def s_debugprint(self, st, ctx, ind):
        _, line, what, args, seps = st
        if what != "print":
            return
        tmp = ctx.temp("vb_dbg", "String")
        parts = [f'{tmp} = ""']
        for i, a in enumerate(args):
            if a[0] == "call" and a[2][0] == "name" and a[2][2] in ("spc", "tab"):
                n = self.conv(self.expr(a[3][0], ctx), "i") if a[3] else "0"
                parts.append(f"{tmp} &= Space({n})" if a[2][2] == "spc" else f"{tmp} &= VBTabTo({tmp}, {n})")
            else:
                parts.append(f"{tmp} &= {self.conv(self.expr(a, ctx), 's')}")
            if i < len(seps) and seps[i] == "," and (i < len(args) - 1 or len(seps) == len(args)):
                parts.append(f"{tmp} &= Chr(9)")
        nl = "0" if args and len(seps) >= len(args) else "-1"
        for p in parts:
            self.emit("    " * ind + p, (ctx.mi.filename, line))
        self.line(ctx, ind, f"VBDebugOut({tmp}, {nl})", line)

    # files
    def s_open(self, st, ctx, ind):
        _, line, path, mode, access, num, reclen = st
        m = {"input": 1, "output": 2, "append": 3}.get(mode)
        if m is None:
            raise Unsupported(f"Open ... For {mode.title()} (binary / random files) is not supported natively", line)
        self.line(ctx, ind, f"VBOpen({self.conv(self.expr(path, ctx), 's')}, {m}, {self.conv(self.expr(num, ctx), 'i')})", line)

    def s_close(self, st, ctx, ind):
        if not st[2]:
            self.line(ctx, ind, "VBCloseAll()", st[1], check=False)
        for n in st[2]:
            self.line(ctx, ind, f"VBClose({self.conv(self.expr(n, ctx), 'i')})", st[1], check=False)

    def s_fprint(self, st, ctx, ind):
        num = self.conv(self.expr(st[2], ctx), "i")
        items = st[3]
        calls = []
        if not items:
            calls.append(f"VBFWrite({num}, Chr(10))")
        last = ""
        for e, sep in items:
            if e is not None:
                if e[0] == "call" and e[2][0] == "name" and e[2][2] in ("spc", "tab"):
                    n = self.conv(self.expr(e[3][0], ctx), "i") if e[3] else "0"
                    calls.append(f"VBFWrite({num}, Space({n}))" if e[2][2] == "spc" else
                                 (f"VBFTab({num}, {n})" if e[3] else f"VBFZone({num})"))
                else:
                    x = self.expr(e, ctx)
                    if x.t == "ctl":
                        x = self.ctl_default(x, ctx, st[1])
                    if x.t in ("i", "f"):
                        s = f"VBPrintNum({x.code})"
                    elif x.t == "v":
                        s = f"VBPrintV({x.code})"
                    else:
                        s = self.conv(x, "s")
                    calls.append(f"VBFWrite({num}, {s})")
            if sep == ",":
                calls.append(f"VBFZone({num})")
            last = sep
        if items and last == "":
            calls.append(f"VBFWrite({num}, Chr(10))")
        for c in calls:
            self.line(ctx, ind, c, st[1], check=False)
        self.check(ctx, ind, st[1])

    def s_fwrite(self, st, ctx, ind):
        num = self.conv(self.expr(st[2], ctx), "i")
        parts = []
        for e, sep in st[3]:
            if e is None:
                continue
            x = self.expr(e, ctx)
            if x.t == "ctl":
                x = self.ctl_default(x, ctx, st[1])
            if x.t == "s":
                parts.append(f"VBWriteS({x.code})")
            elif x.t in ("i", "f"):
                parts.append(f"VBStrD({x.code})")
            elif x.t == "b":
                parts.append(f'IIf({x.code}, "#TRUE#", "#FALSE#")')
            elif x.t == "d":
                parts.append(f"VBWriteDate({x.code})")
            else:
                parts.append(f"VBWriteV({self.conv(x, 'v')})")
        trailing = bool(st[3]) and st[3][-1][1] != ""
        text = ' & "," & '.join(parts) if parts else '""'
        end = '","' if trailing else "Chr(10)"
        self.line(ctx, ind, f"VBFWrite({num}, {text} & {end})", st[1])

    def s_finput(self, st, ctx, ind):
        num = self.conv(self.expr(st[2], ctx), "i")
        q = ctx.temp("vb_q", "Long")
        s = ctx.temp("vb_qs", "String")
        for target in st[3]:
            t = self.expr(target, ctx, want="lvalue")
            self.line(ctx, ind, f"{s} = VBInputField({num}, {q})", st[1])
            if t.t == "s":
                val = s
            elif t.t in ("i", "f", "b", "d"):
                val = f"VBFieldNum({s})"
            else:
                val = f"VBFieldV({s}, {q})"
            self.store(t, E(val, t.t if t.t in ("s",) else ("f" if t.t != "v" else "v")), ctx, ind, st[1])

    def s_flineinput(self, st, ctx, ind):
        num = self.conv(self.expr(st[2], ctx), "i")
        t = self.expr(st[3], ctx, want="lvalue")
        self.store(t, E(f"VBLineInput({num})", "s"), ctx, ind, st[1])

    def s_rename(self, st, ctx, ind):
        self.line(ctx, ind, f"VBName({self.conv(self.expr(st[2], ctx), 's')}, {self.conv(self.expr(st[3], ctx), 's')})", st[1])

    def s_unload(self, st, ctx, ind):
        x = self.expr(st[2], ctx, want="object")
        if x.t != "form":
            raise Unsupported("Unload of a control (control arrays created at run time) is not supported natively", st[1])
        self.line(ctx, ind, f"VBFormUnload({x.code}, 1)", st[1])

    def s_loadform(self, st, ctx, ind):
        x = self.expr(st[2], ctx, want="object")
        if x.t != "form":
            raise Unsupported("Load of a control array element is not supported natively", st[1])
        self.line(ctx, ind, f"VBFormLoad({x.code})", st[1])

    def s_raiseevent(self, st, ctx, ind):
        raise Unsupported("RaiseEvent (class events) is not supported natively", st[1])

    def s_fget(self, st, ctx, ind):
        raise Unsupported("Get # (binary / random files) is not supported natively", st[1])

    def s_fseek(self, st, ctx, ind):
        raise Unsupported("Seek # is not supported natively", st[1])

    # ------------------------------------------------------------------ assignment
    def assign(self, target, value, ctx, ind, line):
        # Mid(s, start, n) = text
        if target[0] == "call" and target[2][0] == "name" and target[2][2] in ("mid", "mid$") and \
                ctx.lookup_var("mid") is None:
            a = target[3]
            s = self.expr(a[0], ctx, want="lvalue")
            if s.t != "s":
                raise Unsupported("Mid() = needs a String variable", line)
            n = self.conv(self.expr(a[2], ctx), "i") if len(a) > 2 else "-1"
            self.line(ctx, ind, f"VBMidSet({s.code}, {self.conv(self.expr(a[1], ctx), 'i')}, {n}, "
                                f"{self.conv(self.expr(value, ctx), 's')})", line)
            return
        t = self.expr(target, ctx, want="lvalue")
        v = self.expr(value, ctx)
        if t.t == "arr" and v.t == "split":
            self.line(ctx, ind, v.code.replace("{ARR}", t.code + "()"), line)
            if t.var.tag != "s":
                raise Unsupported("Split() needs a dynamic String array (Dim a() As String)", line)
            return
        if t.t == "arr":
            raise Unsupported("assigning a whole array is not supported natively", line)
        self.store(t, v, ctx, ind, line)

    def store(self, t: E, v: E, ctx, ind, line):
        if t.t == "prop":                    # control / form property: code holds a template
            setter = t.code
            tag = t.idcode
            self.line(ctx, ind, setter.replace("{V}", self.conv(v, tag)), line)
            return
        if t.t == "setfn":
            self.line(ctx, ind, t.code.replace("{V}", self.conv(v, t.idcode)), line)
            return
        if t.t == "ctl":
            p = F.DEFAULT_PROP.get(t.ctl.type)
            pt = self.ctl_prop(t, p, ctx, line, setter=True)
            self.store(pt, v, ctx, ind, line)
            return
        if t.t.startswith("obj:"):
            self.line(ctx, ind, f"{t.code} = {self.conv(v, t.t)}", line)
            return
        if t.t in ("i", "f", "s", "b", "d", "v") or t.t.startswith("udt:") or t.t == "coll":
            if t.t.startswith("udt:") or t.t == "coll":
                if v.t != t.t:
                    raise Unsupported("type mismatch in an assignment", line)
                self.line(ctx, ind, f"{t.code} = {v.code}", line)
                return
            val = self.conv(v, t.t)
            if t.t == "s" and t.var is not None and getattr(t.var, "fixlen", 0):
                val = f"VBFixStr({val}, {t.var.fixlen})"
            self.line(ctx, ind, f"{t.code} = {val}", line)
            return
        raise Unsupported(f"cannot assign to this target natively ({t.t})", line)

    s_static = s_dim

    s_fput = s_fget

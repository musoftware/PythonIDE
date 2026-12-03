"""Object, form and control members and VB6 builtins (Translator, translate.py)."""
from __future__ import annotations

import re

from . import forms as F
from .forms import fb_str
from ._translate_types import E, Unsupported


class MembersMixin:
    """Methods of Translator, mixed into it."""

    # members -------------------------------------------------------------
    def e_member(self, e, ctx, want):
        _, line, obj, name, raw = e
        o = self.expr(obj, ctx, want="object")
        return self.member(o, name, [], ctx, line, want)

    def member(self, o: E, name, args, ctx, line, want, called=False) -> E:
        name = re.sub(r"[$%&!#@]$", "", name.lower())
        if o.t == "form":
            fi = o.form
            ci = fi.ctls.get(name)
            if ci is not None and not ci.array:
                x = E(ci.const, "ctl", ctl=ci, idcode=ci.const)
                if args:
                    return self.ctl_call_default(x, args, ctx, line)
                return x
            if name in fi.arrays:
                if args:
                    return self.ctl_array_item(fi, name, args, ctx, line)
                return E(fi.array_const(name), "carr", ctl=fi.arrays[name], form=fi)
            return self.form_member(o, name, args, ctx, line, want)
        if o.t == "ctl":
            return self.ctl_member(o, name, args, ctx, line, want)
        if o.t == "fxsb":                                   # a storyboard / animation as an object
            if name in ("begin", "stop") and not args and want != "lvalue":
                self.uses_fx = True
                return E(f"{'VBFxBegin' if name == 'begin' else 'VBFxStopAnim'}({o.form.const}, {o.code})", "b")
            raise Unsupported(f"Storyboard.{name} is not supported natively (Begin / Stop are)", line)
        if o.t == "carr":
            items = o.ctl
            if name == "count":
                return E(str(len(items)), "i")
            if name == "ubound":
                return E(str(max(items)), "i")
            if name == "lbound":
                return E(str(min(items)), "i")
            raise Unsupported(f"control array .{name}", line)
        if o.t.startswith("udt:"):
            fields = self.udt_fields.get(o.t[4:], {})
            fv = fields.get(name)
            if fv is None:
                raise Unsupported(f"Type {o.t[4:]} has no field {name}", line)
            code = f"{o.code}.{fv.fb}"
            if fv.dims is not None:
                a = E(code, "arr", var=fv)
                if args:
                    return self.index_array(a, args, ctx, line)
                return a
            return E(code, fv.tag, var=fv, lval=True)
        if o.t == "coll":
            if name == "count":
                return E(f"{o.code}.count", "i")
            if name == "item":
                return self.coll_item(o, args, ctx, line)
            if name == "add":
                vals = ["RV_Empty()"] * 4
                vals[1] = '""'
                pos = 0
                for a in args:
                    if a[0] == "named":
                        k = ["item", "key", "before", "after"].index(a[2]) if a[2] in ("item", "key", "before", "after") else None
                        if k is None:
                            raise Unsupported(f"Collection.Add {a[2]}:=", line)
                        val = a[3]
                    else:
                        k, val = pos, a
                        pos += 1
                    if val[0] == "missing":
                        continue
                    x = self.expr(val, ctx)
                    vals[k] = self.conv(x, "s" if k == 1 else "v")
                return E(f"VBColAdd({o.code}, {', '.join(vals)})", "none")
            if name == "remove":
                return E(f"VBColRemove({o.code}, {self.conv(self.expr(args[0], ctx), 'v')})", "none")
            raise Unsupported(f"Collection.{name}", line)
        if o.t == "enum":
            m = self.enum_members.get(o.code, {}).get(name)
            if m is None:
                raise Unsupported(f"enum member {name}", line)
            return E(m, "i")
        if o.t == "module":
            mi = o.var
            if name in mi.procs:
                pi = mi.procs[name]
                return self.call_proc(pi, args, ctx, line)
            if name in mi.vars or name in self.gvars:
                vi = mi.vars.get(name) or self.gvars[name]
                x = self.var_expr(vi, ctx, line)
                if args and x.t == "arr":
                    return self.index_array(x, args, ctx, line)
                return x
            raise Unsupported(f"{mi.name}.{name}", line)
        if o.t.startswith("sys:"):
            return self.object_member(o.t[4:], name, args, ctx, line, want)
        if o.t.startswith("obj:") and o.t[4:] in self.classes:
            return self.class_member(o, name, args, ctx, line, want)
        if o.t == "arr" and name in ("count",):
            raise Unsupported("array .Count", line)
        raise Unsupported(f".{name} on {self.tagname(o.t)} is not supported natively", line)

    def class_member(self, o: E, name, args, ctx, line, want) -> E:
        c = self.classes[o.t[4:]]
        mi = c.mi
        ref = o.code if o.code == "(@This)" else f"{c.fb}__chk({o.code})"
        fv = mi.vars.get(name)
        if fv is not None and fv.scope == "field":
            if c.mi is not (ctx.mi if ctx else None) and False:
                pass
            code = f"{ref}->{fv.fb}"
            if fv.dims is not None:
                a = E(code, "arr", var=fv)
                return self.index_array(a, args, ctx, line) if args else a
            return E(code, fv.tag, var=fv, lval=True)
        if name in c.props:
            pr = c.props[name]
            if want == "lvalue":
                setter = pr.get("let") or pr.get("set")
                if setter is None:
                    raise Unsupported(f"{c.name}.{name} is read-only", line)
                return E(f"{ref}->{setter.fb} = {{V}}", "setfn", idcode=setter.params[-1].tag if setter.params else "v")
            if "get" not in pr:
                raise Unsupported(f"{c.name}.{name} has no Property Get", line)
            return E(f"{ref}->{pr['get'].fb}", pr["get"].ret.tag)
        pi = mi.procs.get(name)
        if pi is not None and pi.kind in ("sub", "function"):
            return self.call_proc(pi, args, ctx, line, obj=f"{ref}->")
        raise Unsupported(f"class {c.name} has no member {name}", line)

    def object_member(self, obj, name, args, ctx, line, want) -> E:
        A = lambda i, t: self.conv(self.expr(args[i], ctx), t)
        if obj == "err":
            if name == "number":
                return E("VBErr.Number", "i", lval=True) if want != "lvalue" else E("VBErrSetNumber({V})", "setfn", idcode="i")
            if name == "description":
                return E("VBErr.Description", "s", lval=True)
            if name == "source":
                return E("VBErr.Source", "s", lval=True)
            if name == "lastdllerror":
                return E("VBErr.LastDllError", "i")
            if name == "clear":
                return E("VBErrClear()", "none")
            if name == "raise":
                n = A(0, "i") if args else "0"
                desc = '""'
                for k, a in enumerate(args):
                    if a[0] == "named" and a[2] == "description":
                        desc = self.conv(self.expr(a[3], ctx), "s")
                    elif a[0] != "named" and k == 2 and a[0] != "missing":
                        desc = A(2, "s")
                if args and args[0][0] == "named":
                    n = self.conv(self.expr(args[0][3], ctx), "i")
                return E(f"VBRaise({n}, {desc})", "none")
        if obj == "app":
            ver = (getattr(self.cfg, "version", "") or "1.0.0").split(".") if self.cfg else ["1", "0", "0"]
            ver = (ver + ["0", "0", "0"])[:3]
            vals = {"path": ("vbAppPath", "s"), "title": ("vbAppTitle", "s"),
                    "exename": (fb_str(self.exe_name()), "s"), "previnstance": ("0", "b"),
                    "major": (str(int(ver[0]) if ver[0].isdigit() else 1), "i"),
                    "minor": (str(int(ver[1]) if ver[1].isdigit() else 0), "i"),
                    "revision": (str(int(ver[2]) if ver[2].isdigit() else 0), "i"),
                    "productname": ("vbAppTitle", "s"), "companyname": ('""', "s"), "comments": ('""', "s")}
            if name in vals:
                return E(*vals[name], lval=name == "title")
        if obj == "screen":
            if name == "width":
                return E("VBScreenW()", "i")
            if name == "height":
                return E("VBScreenH()", "i")
            if name in ("twipsperpixelx", "twipsperpixely"):
                return E("15", "i")
            if name == "mousepointer":
                return E("", "noop") if want in ("lvalue", "stmt") else E("0", "i")
        if obj == "clipboard":
            if name == "settext":
                return E(f"VBClipSet({A(0, 's')})", "none")
            if name == "gettext":
                return E("VBClipGet()", "s")
            if name == "clear":
                return E("VBClipClear()", "none")
        if obj == "debug":
            if name == "assert":
                return E("", "noop")
        raise Unsupported(f"{obj.title()}.{name} is not supported natively", line)

    def exe_name(self):
        try:
            return self.cfg.exe_base()
        except Exception:  # noqa: BLE001
            return self.project.name

    def form_member(self, o: E, name, args, ctx, line, want) -> E:
        fid = o.code
        if name == "show":
            modal = self.conv(self.expr(args[0], ctx), "i") if args and args[0][0] != "missing" else "0"
            return E(f"VBFormShow({fid}, {modal})", "none")
        if name == "hide":
            return E(f"VBFormHide({fid})", "none")
        if name == "unload":
            return E(f"VBFormUnload({fid}, 1)", "none")
        if name == "load":
            return E(f"VBFormLoad({fid})", "none")
        if name == "setfocus":
            return E(f"VBSetFocus({fid})", "none")
        if name == "move":
            return self.move_call(fid, args, ctx)
        if name in F.FORM_NOOP_METHODS:
            return E("", "noop")
        if name in F.FORM_MOTION:
            return self.motion_call(fid, name, args, ctx, line, want)
        if name == "animate":
            raise Unsupported("Form.Animate (a preset chosen in code) needs the preset builders at run time - design "
                              "the animation with trigger \"Manual (from code)\" and call BeginAnimation", line)
        if name == "controls":
            raise Unsupported("Form.Controls is not supported natively", line)
        if name == "caption" or name in F.FORM_PROPS:
            prop, tag = F.FORM_PROPS[name]
            if want == "lvalue":
                fn = "VBSetS" if tag == "s" else "VBSetN"
                return E(f"{fn}({fid}, {prop}, {{V}})", "prop", idcode="s" if tag == "s" else "f")
            if tag == "s":
                return E(f"VBGetS({fid}, {prop})", "s")
            return E(f"VBGetN({fid}, {prop})" if tag == "f" else f"CLng(VBGetN({fid}, {prop}))", tag)
        if name in F.FORM_IGNORED_SET and want == "lvalue":
            return E("", "noop")
        raise Unsupported(f"Form.{name} is not supported natively", line)

    def motion_call(self, fid, name, args, ctx, line, want) -> E:
        """BeginAnimation / StopAnimation / GoToState / ApplySizeVariants / CurrentSizes / CurrentState of a form."""
        self.uses_fx = True
        if want == "lvalue":
            raise Unsupported(f"Form.{name} is read-only", line)
        if any(a[0] == "named" for a in args):
            raise Unsupported(f"named arguments in {name}", line)

        def arg(i):
            if len(args) <= i or args[i][0] == "missing":
                return None
            return self.expr(args[i], ctx)
        if name in ("beginanimation", "stopanimation"):
            a = arg(0)
            if a is None:
                raise Unsupported(f"{name} needs the animation / storyboard name", line)
            fn = "VBFxBegin" if name == "beginanimation" else "VBFxStopAnim"
            return E(f"{fn}({fid}, {self.conv(a, 's')})", "b")
        if name == "gotostate":
            a = arg(0)
            if a is None:
                raise Unsupported("GoToState needs the state name", line)
            c = arg(1)
            if c is None:
                return E(f"VBFxGoToState({fid}, {fid}, {self.conv(a, 's')})", "b")
            if c.t == "ctl":
                return E(f"VBFxGoToState({fid}, {c.idcode}, {self.conv(a, 's')})", "b")
            return E(f"VBFxGoToStateN({fid}, {self.conv(c, 's')}, {self.conv(a, 's')})", "b")
        if args:
            raise Unsupported(f"Form.{name} takes no arguments", line)
        if name == "applysizevariants":
            return E(f"VBFxApplySizes({fid})", "b")
        if name == "currentsizes":
            return E(f"VBFxCurrentSizes({fid})", "s")
        return E(f"VBFxCurrentState({fid})", "s")

    def move_call(self, fid, args, ctx):
        vals = []
        for a in args[:4]:
            vals.append("-1e300" if a[0] == "missing" else self.conv(self.expr(a, ctx), "f"))
        return E(f"VBMove({fid}, {', '.join(vals)})", "none")

    def ctl_default(self, x: E, ctx, line) -> E:
        p = F.DEFAULT_PROP.get(x.ctl.type)
        if not p:
            raise Unsupported(f"{x.ctl.name} has no default property", line)
        return self.ctl_prop(x, p, ctx, line)

    def ctl_call_default(self, x, args, ctx, line):
        raise Unsupported(f"{x.ctl.name}(...)", line)

    def ctl_prop(self, x: E, name, ctx, line, setter=False) -> E:
        ci = x.ctl
        idc = x.idcode
        t = ci.type if not ci.menu else "Menu"
        if ci.menu:
            m = {"caption": ("vbpText", "s"), "enabled": ("vbpEnabled", "b"), "checked": ("vbpChecked", "b"),
                 "visible": ("vbpVisible", "b"), "tag": ("vbpTag", "s"), "name": ("vbpName", "s")}.get(name)
            if m is None:
                raise Unsupported(f"menu item .{name} is not supported natively", line)
            prop, tag = m
        else:
            spec = F.PROPS.get(name)
            if spec is None:
                if setter and name in F.IGNORED_SET:
                    return E("", "noop")
                raise Unsupported(f"{ci.name}.{name} ({t}) is not supported natively", line)
            prop, tag, kinds = spec
            if t in F.DIALOGS and name in F.FONT_DIALOG_PROPS:
                kinds = None if t == "FontDialog" else kinds
                if t != "FontDialog":
                    raise Unsupported(f"{ci.name}.{name} ({t})", line)
            elif kinds == "all":
                pass
            elif kinds is None:
                if t not in F.VISUAL and not (t == "Timer" and name == "enabled"):
                    raise Unsupported(f"{ci.name}.{name} ({t}) is not supported natively", line)
            elif t not in kinds:
                if setter and name in F.IGNORED_SET:
                    return E("", "noop")
                raise Unsupported(f"{ci.name}.{name} ({t}) is not supported natively", line)
            if name == "value":
                tag = F.VALUE_TAG.get(t, "i")
            if t == "Timer" and name == "enabled":
                tag = "b"
        if setter:
            fn = "VBSetS" if tag == "s" else "VBSetN"
            return E(f"{fn}({idc}, {prop}, {{V}})", "prop", idcode="s" if tag == "s" else (tag if tag in ("f", "d") else
                                                                                           ("i" if tag != "b" else "b")))
        if tag == "s":
            return E(f"VBGetS({idc}, {prop})", "s")
        if tag in ("f", "d"):
            return E(f"VBGetN({idc}, {prop})", tag)
        return E(f"CLng(VBGetN({idc}, {prop}))", tag)

    def ctl_member(self, x: E, name, args, ctx, line, want) -> E:
        ci = x.ctl
        idc = x.idcode
        t = ci.type if not ci.menu else "Menu"
        A = lambda i, tg: self.conv(self.expr(args[i], ctx), tg)
        if name == "font":
            return E(idc, "font", ctl=ci, idcode=idc)
        if t in ("ListBox", "ComboBox"):
            if name == "additem":
                idx = A(1, "i") if len(args) > 1 and args[1][0] != "missing" else "-1"
                return E(f"VBAddItem({idc}, {A(0, 's')}, {idx})", "none")
            if name == "removeitem":
                return E(f"VBRemoveItem({idc}, {A(0, 'i')})", "none")
            if name == "clear":
                return E(f"VBClear({idc})", "none")
            if name == "list":
                if not args:
                    raise Unsupported("List without an index", line)
                if want == "lvalue":
                    return E(f"VBListSet({idc}, {A(0, 'i')}, {{V}})", "setfn", idcode="s")
                return E(f"VBListGet({idc}, {A(0, 'i')})", "s")
        if t == "TextBox" and name == "clear":
            return E(f"VBClear({idc})", "none")
        if t == "TabControl" and name == "tabcaption":
            if want == "lvalue":
                return E(f"VBTabCaptionSet({idc}, {A(0, 'i')}, {{V}})", "setfn", idcode="s")
            return E(f"VBTabCaption({idc}, {A(0, 'i')})", "s")
        if t in F.DIALOGS:
            meth = {"showopen": f"VBShowFile({idc}, 0)", "showsave": f"VBShowFile({idc}, -1)",
                    "showcolor": f"VBShowColor({idc})", "showfont": f"VBShowFont({idc})",
                    "showfolder": f"VBShowFolder({idc})"}
            if name in meth:
                return E(meth[name], "b")
            if name == "showdialog":
                return E(f"VBShowDialog({idc})", "s")
        if t == "Timer" and name in ("start", "stop"):
            return E(f"VBSetN({idc}, vbpEnabled, {'-1' if name == 'start' else '0'})", "none")
        if name == "setfocus":
            return E(f"VBSetFocus({idc})", "none")
        if name == "refresh":
            return E(f"VBRefresh({idc})", "none")
        if name == "move":
            return self.move_call(idc, args, ctx)
        if name == "zorder":
            return E(f"VBZOrder({idc}, {A(0, 'i') if args else '0'})", "none")
        if name == "gotostate" and not ci.menu:     # a control's own visual state (rt/vbrt_motion.bi)
            if not args or args[0][0] in ("missing", "named"):
                raise Unsupported("GoToState needs the state name", line)
            self.uses_fx = True
            return E(f"VBFxGoToState({ci.form.const}, {idc}, {A(0, 's')})", "b")
        if name == "animate":
            raise Unsupported(f"{ci.name}.Animate (a preset chosen in code) needs the preset builders at run time - "
                              "design the animation with trigger \"Manual (from code)\" and call BeginAnimation", line)
        if args:
            raise Unsupported(f"{ci.name}.{name}(...) is not supported natively", line)
        return self.ctl_prop(x, name, ctx, line, setter=(want == "lvalue"))

    # builtins -------------------------------------------------------------
    def statement_builtin(self, name, args, ctx, line):
        A = lambda i, t: self.conv(self.expr(args[i], ctx), t)
        if name == "msgbox":
            return self.builtin("msgbox", args, ctx, line).code
        if name in ("randomize",):
            return "VBRandomize()"
        if name == "beep":
            return "VBBeep()"
        if name == "doevents":
            return "VBDoEvents()"
        if name == "kill":
            return f"VBKill({A(0, 's')})"
        if name == "mkdir":
            return f"VBMkDir({A(0, 's')})"
        if name == "rmdir":
            return f"VBRmDir({A(0, 's')})"
        if name == "chdir":
            return f"VBChDir({A(0, 's')})"
        if name == "chdrive":
            return None
        if name == "filecopy":
            return f"VBFileCopy({A(0, 's')}, {A(1, 's')})"
        if name == "sleep":
            return f"Sleep_({A(0, 'i')})" if False else f"Sleep {A(0, 'i')}, 1"
        if name == "savesetting" or name == "deletesetting":
            raise Unsupported(f"{name}: the registry is not supported natively", line)
        if name == "sendkeys":
            raise Unsupported("SendKeys is not supported natively", line)
        if name == "appactivate":
            raise Unsupported("AppActivate is not supported natively", line)
        if name == "date" or name == "time":
            raise Unsupported(f"setting the system {name}", line)
        return None

    def builtin(self, name, args, ctx, line, bare=False) -> E | None:
        name = name.rstrip("$")
        n = len(args)
        if any(a[0] == "named" for a in args) and name not in ("msgbox", "inputbox"):
            raise Unsupported(f"named arguments in {name}()", line)

        def A(i, t):
            return self.conv(self.expr(args[i], ctx), t)

        def X(i):
            x = self.expr(args[i], ctx)
            if x.t == "ctl":
                x = self.ctl_default(x, ctx, line)
            return x

        def has(i):
            return n > i and args[i][0] != "missing"

        simple = {
            "len": None, "left": ("VBLeft({0}, {1})", "si", "s"), "right": ("VBRight({0}, {1})", "si", "s"),
            "ucase": ("VBUCase({0})", "s", "s"), "lcase": ("VBLCase({0})", "s", "s"),
            "trim": ("Trim({0})", "s", "s"), "ltrim": ("LTrim({0})", "s", "s"), "rtrim": ("RTrim({0})", "s", "s"),
            "space": ("VBSpace({0})", "i", "s"), "strreverse": ("VBStrReverse({0})", "s", "s"),
            "chr": ("VBChr({0})", "i", "s"), "chrw": ("VBChr({0})", "i", "s"), "chrb": ("VBChr({0})", "i", "s"),
            "asc": ("VBAsc({0})", "s", "i"), "ascw": ("VBAsc({0})", "s", "i"), "ascb": ("VBAsc({0})", "s", "i"),
            "val": ("VBVal({0})", "s", "f"), "str": ("VBStrFn({0})", "f", "s"),
            "sqr": ("VBSqr({0})", "f", "f"), "exp": ("Exp({0})", "f", "f"), "log": ("VBLog({0})", "f", "f"),
            "sin": ("Sin({0})", "f", "f"), "cos": ("Cos({0})", "f", "f"), "tan": ("Tan({0})", "f", "f"),
            "atn": ("Atn({0})", "f", "f"), "sgn": ("VBSgn({0})", "f", "i"),
            "hex": ("VBHex(CLngInt({0}))", "f", "s"), "oct": ("VBOct(CLngInt({0}))", "f", "s"),
            "year": ("VBYear({0})", "d", "i"), "month": ("VBMonth({0})", "d", "i"), "day": ("VBDay({0})", "d", "i"),
            "hour": ("VBHour({0})", "d", "i"), "minute": ("VBMinute({0})", "d", "i"),
            "second": ("VBSecond({0})", "d", "i"), "weekday": ("VBWeekday({0})", "d", "i"),
            "dateserial": ("VBDateSerial({0}, {1}, {2})", "iii", "d"),
            "timeserial": ("VBTimeSerial({0}, {1}, {2})", "iii", "d"),
            "dateadd": ("VBDateAdd({0}, {1}, {2})", "sfd", "d"), "datediff": ("VBDateDiff({0}, {1}, {2})", "sdd", "i"),
            "datepart": ("VBDatePart({0}, {1})", "sd", "i"),
            "datevalue": ("Int({0})", "d", "d"), "timevalue": ("({0} - Int({0}))", "d", "d"),
            "cdate": ("{0}", "d", "d"), "cdbl": ("{0}", "f", "f"), "csng": ("CSng({0})", "f", "f"),
            "cdec": ("{0}", "f", "f"), "ccur": ("VBRound({0}, 4)", "f", "f"),
            "cint": ("CLng({0})", "f", "i"), "clng": ("CLng({0})", "f", "i"), "cbyte": ("CLng({0})", "f", "i"),
            "clnglng": ("CLngInt({0})", "f", "i"),
            "cstr": ("{0}", "s", "s"), "cbool": ("{0}", "b", "b"), "cvar": ("{0}", "v", "v"),
            "rgb": ("(({0}) + ({1}) * 256 + ({2}) * 65536)", "iii", "i"),
            "environ": ("VBEnviron({0})", "s", "s"), "eof": ("VBEOF({0})", "i", "b"), "lof": ("VBLOF({0})", "i", "i"),
            "filelen": ("VBFileLen({0})", "s", "i"), "error": ("VBErrMsg({0})", "i", "s"),
            "monthname": None, "weekdayname": None,
        }
        noarg = {"now": ("VBNow()", "d"), "date": ("VBToday()", "d"), "time": ("VBTimeNow()", "d"),
                 "timer": ("VBTimer()", "f"), "rnd": ("VBRnd()", "f"), "freefile": ("VBFreeFile()", "i"),
                 "curdir": ("VBCurDir()", "s"), "command": ("VBCommand()", "s"), "doevents": ("(VBDoEvents(): 0)", "i"),
                 "err": ("VBErr.Number", "i"), "error": ("VBErr.Description", "s")}
        if bare or n == 0:
            if name in noarg and not (name == "doevents"):
                return E(*noarg[name])
            if name == "doevents" and bare:
                return None
            if bare:
                return None
        if name == "len":
            x = X(0)
            if x.t == "arr" or x.t.startswith("udt:"):
                raise Unsupported("Len() of an array / Type is not supported natively", line)
            return E(f"VBLen({self.conv(x, 's')})", "i")
        if name == "mid":
            ln = f", {A(2, 'i')}" if has(2) else ""
            return E(f"VBMid({A(0, 's')}, {A(1, 'i')}{ln})", "s")
        if name == "instr":
            x0 = X(0)
            if n >= 3 and x0.t in ("i", "f"):
                cmp = A(3, "i") if has(3) else "0"
                return E(f"VBInStr({self.conv(x0, 'i')}, {A(1, 's')}, {A(2, 's')}, {cmp})", "i")
            cmp = A(2, "i") if has(2) else "0"
            return E(f"VBInStr(1, {self.conv(x0, 's')}, {A(1, 's')}, {cmp})", "i")
        if name == "instrrev":
            st = A(2, "i") if has(2) else "-1"
            cmp = A(3, "i") if has(3) else "0"
            return E(f"VBInStrRev({A(0, 's')}, {A(1, 's')}, {st}, {cmp})", "i")
        if name == "replace":
            return E(f"VBReplace({A(0, 's')}, {A(1, 's')}, {A(2, 's')})", "s")
        if name == "string":
            c = X(1)
            ch = self.conv(c, "s") if c.t == "s" else f"VBChr({self.conv(c, 'i')})"
            return E(f"VBStringN({A(0, 'i')}, {ch})", "s")
        if name == "strcomp":
            return E(f"VBStrComp({A(0, 's')}, {A(1, 's')}, {A(2, 'i') if has(2) else '0'})", "i")
        if name == "strconv":
            return E(f"VBStrConv({A(0, 's')}, {A(1, 'i')})", "s")
        if name in ("int", "fix", "abs"):
            x = X(0)
            if x.t == "v":
                f = {"int": "Int", "fix": "Fix", "abs": "Abs"}[name]
                return E(f"{f}(RV_ToD({x.code}))", "f")
            if x.t == "s":
                x = E(f"VBNumS({x.code})", "f")
            if x.t in ("i", "b"):
                return E(f"Abs({x.code})" if name == "abs" else x.code, "i")
            return E(f"{ {'int': 'Int', 'fix': 'Fix', 'abs': 'Abs'}[name] }({self.conv(x, 'f')})", "f")
        if name == "round":
            return E(f"VBRound({A(0, 'f')}, {A(1, 'i') if has(1) else '0'})", "f")
        if name in ("format", "format$"):
            f = A(1, "s") if has(1) else '""'
            x = X(0)
            return E(f"VBFormat({self.conv(x, 'v')}, {f})", "s")
        if name == "formatnumber" or name == "formatcurrency":
            return E(f"VBFormatNumber({A(0, 'f')}, {A(1, 'i') if has(1) else '2'})", "s")
        if name == "formatpercent":
            d = A(1, "i") if has(1) else "2"
            return E(f"(VBFmtNumber({A(0, 'f')} * 100, \"0\" & IIf({d} > 0, \".\" & String({d}, \"0\"), \"\")) & \"%\")", "s")
        if name == "iif":
            c = self.cond(args[0], ctx)
            a, b = X(1), X(2)
            if a.t == b.t and a.t in ("i", "f", "s", "b", "d"):
                return E(f"IIf({c}, {a.code}, {b.code})", a.t)
            if a.t in ("i", "f", "b") and b.t in ("i", "f", "b"):
                return E(f"IIf({c}, {self.conv(a, 'f')}, {self.conv(b, 'f')})", "f")
            return E(f"RV_IIf({c}, {self.conv(a, 'v')}, {self.conv(b, 'v')})", "v")
        if name in ("isnumeric",):
            x = X(0)
            if x.t == "s":
                return E(f"VBIsNumericS({x.code})", "b")
            if x.t == "v":
                return E(f"RV_IsNum({x.code})", "b")
            return E("VBTrue" if x.t in ("i", "f", "b") else "VBFalse", "b")
        if name == "isempty":
            x = X(0)
            return E(f"({x.code}.vt = 0)" if x.t == "v" else "VBFalse", "b")
        if name == "isnull":
            x = X(0)
            return E(f"({x.code}.vt = 1)" if x.t == "v" else "VBFalse", "b")
        if name == "ismissing":
            x = X(0)
            return E(f"({x.code}.vt = 10)" if x.t == "v" else "VBFalse", "b")
        if name == "isarray":
            x = X(0)
            return E("VBTrue" if x.t == "arr" else "VBFalse", "b")
        if name == "isobject":
            x = X(0)
            return E("VBTrue" if x.t.startswith("obj:") else (f"({x.code}.vt = 9)" if x.t == "v" else "VBFalse"), "b")
        if name == "isdate":
            x = X(0)
            if x.t == "d":
                return E("VBTrue", "b")
            if x.t == "s":
                tmp = ctx.temp("vb_dt", "Double")
                return E(f"VBTryDate({x.code}, {tmp})", "b")
            if x.t == "v":
                tmp = ctx.temp("vb_dt", "Double")
                return E(f"IIf({x.code}.vt = 7, -1, IIf({x.code}.vt = 8, VBTryDate({x.code}.s, {tmp}), 0))", "b")
            return E("VBFalse", "b")
        if name in ("typename", "vartype"):
            x = X(0)
            if x.t.startswith("obj:"):
                return E(fb_str(self.classes[x.t[4:]].name), "s") if name == "typename" else E("9", "i")
            if x.t == "v":
                return E(f"RV_TypeName({x.code})" if name == "typename" else f"RV_VarType({x.code})",
                         "s" if name == "typename" else "i")
            vt = x.var.vbtype.lower() if x.var is not None else {"i": "long", "f": "double", "s": "string",
                                                                   "b": "boolean", "d": "date"}.get(x.t, "")
            names = {"integer": ("Integer", 2), "long": ("Long", 3), "single": ("Single", 4), "double": ("Double", 5),
                     "currency": ("Currency", 6), "date": ("Date", 7), "string": ("String", 8),
                     "boolean": ("Boolean", 11), "byte": ("Byte", 17), "longlong": ("LongLong", 20)}
            if x.t == "arr":
                nm, code = names.get(x.var.vbtype.lower(), ("Variant", 12))
                return E(fb_str(nm + "()"), "s") if name == "typename" else E(str(8192 + code), "i")
            if vt in names:
                nm, code = names[vt]
                return E(fb_str(nm), "s") if name == "typename" else E(str(code), "i")
            raise Unsupported(f"{name}() of this value", line)
        if name in ("ubound", "lbound"):
            x = self.expr(args[0], ctx)
            if x.t != "arr":
                raise Unsupported(f"{name.title()}() needs an array variable natively", line)
            d = f", {A(1, 'i')}" if has(1) else ""
            return E(f"{name.title()}({x.code}{d})", "i")
        if name == "split":
            lim = A(2, "i") if has(2) else "-1"
            d = A(1, "s") if has(1) else '" "'
            return E(f"VBSplit({A(0, 's')}, {d}, {{ARR}}, {lim})", "split")
        if name == "join":
            x = self.expr(args[0], ctx)
            if x.t != "arr":
                raise Unsupported("Join() needs an array variable natively", line)
            d = A(1, "s") if has(1) else '" "'
            if x.var.tag == "s":
                return E(f"VBJoin({x.code}(), {d})", "s")
            if x.var.tag == "v":
                return E(f"VBJoinV({x.code}(), {d})", "s")
            raise Unsupported("Join() of a non-String array", line)
        if name == "msgbox":
            vals = [None, None, None]
            pos = 0
            for a in args:
                if a[0] == "named":
                    k = {"prompt": 0, "buttons": 1, "title": 2}.get(a[2])
                    if k is None:
                        continue
                    vals[k] = a[3]
                else:
                    if pos < 3 and a[0] != "missing":
                        vals[pos] = a
                    pos += 1
            p = self.conv(self.expr(vals[0], ctx), "s") if vals[0] else '""'
            b = self.conv(self.expr(vals[1], ctx), "i") if vals[1] else "0"
            t = self.conv(self.expr(vals[2], ctx), "s") if vals[2] else '""'
            return E(f"VBMsgBox({p}, {b}, {t})", "i")
        if name == "inputbox":
            vals = [None, None, None]
            pos = 0
            for a in args:
                if a[0] == "named":
                    k = {"prompt": 0, "title": 1, "default": 2}.get(a[2])
                    if k is not None:
                        vals[k] = a[3]
                else:
                    if pos < 3 and a[0] != "missing":
                        vals[pos] = a
                    pos += 1
            p, t, d = (self.conv(self.expr(v, ctx), "s") if v else '""' for v in vals)
            return E(f"VBInputBox({p}, {t}, {d})", "s")
        if name == "monthname":
            return E(f"VBMonthName({A(0, 'i')}, {A(1, 'b') if has(1) else '0'})", "s")
        if name == "weekdayname":
            return E(f"VBWeekdayName({A(0, 'i')}, {A(1, 'b') if has(1) else '0'})", "s")
        if name == "dir":
            if n == 0:
                return E("VBDirNext()", "s")
            return E(f"VBDir({A(0, 's')}, {A(1, 'i') if has(1) else '0'})", "s")
        if name == "input":
            return E(f"VBInputChars({A(0, 'i')}, {A(1, 'i')})", "s")
        if name == "shell":
            return E(f"VBShell({A(0, 's')}, {A(1, 'i') if has(1) else '1'})", "i")
        if name == "loadpicture":
            x = X(0) if n else E('""', "s")
            if args and args[0][0] == "str" and args[0][2] not in self.images:
                self.images.append(args[0][2])
            return E(self.conv(x, "s"), "s")
        if name in ("createobject", "getobject", "callbyname", "radcall", "array", "choose", "switch", "filter",
                    "getsetting", "getallsettings", "qbcolor", "nz", "objptr", "strptr", "varptr", "partition",
                    "filedatetime", "getattr", "lenb"):
            raise Unsupported(f"{name}() is not supported natively", line)
        spec = simple.get(name)
        if spec:
            tmpl, tags, ret = spec
            if n < len(tags):
                raise Unsupported(f"{name}() needs {len(tags)} arguments", line)
            vals = [A(i, t) for i, t in enumerate(tags)]
            return E(tmpl.format(*vals), ret)
        if name in noarg:
            return E(*noarg[name])
        return None

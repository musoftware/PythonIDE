"""C# dialect and the Designer file document (winforms_cs.py)."""
from __future__ import annotations

import re
from pathlib import Path
from dataclasses import dataclass

from ..importers.exe.dotnet import Parser, _lit, _match_brace, brace_matches
from ._winforms_loader import _FORM_PROPS_GUESS, _VALUE_TYPES, _chain, _handler_of, _int, wf_value
from ._winforms_tables import MENU_ITEM_TYPES, Stmt, _enum_last, mask_cs, short


# ============================================================================ dialect: C#
class CSharpDialect:
    lang = "cs"
    ext = ".cs"
    comment = "//"
    nl = "\r\n"

    # ---------------------------------------------------------------- structure
    def find_class(self, text: str, name_hint: str = ""):
        """(class name, body start (after '{'), body end (index of '}'), class header start)."""
        masked = mask_cs(text)
        known: dict[int, int] = {}          # brace -> its match, from earlier scans (linear, not quadratic)
        for m in re.finditer(r"\bclass\s+(\w+)[^{;]*\{", masked):
            if name_hint and m.group(1) != name_hint and "partial" not in masked[max(0, m.start() - 40):m.start()]:
                continue
            b = m.end() - 1
            if b not in known:
                known.update(brace_matches(text, b))
            end = known.get(b, -1)
            if end > 0:
                return m.group(1), m.end(), end, m.start()
        return None

    def find_ic(self, text: str, b0: int, b1: int):
        """Span (body start, body end) of InitializeComponent inside the class body."""
        masked = mask_cs(text)
        m = re.compile(r"\bvoid\s+InitializeComponent\s*\(\s*\)\s*\{").search(masked, b0, b1)
        if not m:
            return None
        end = _match_brace(text, m.end() - 1)
        return (m.end(), end) if end > 0 else None

    def split(self, text: str, b0: int, b1: int) -> list[Stmt]:
        masked = mask_cs(text)
        out: list[Stmt] = []
        i = b0
        while i < b1:
            c = text[i]
            if c in " \t\r\n":
                i += 1
                continue
            s0 = i
            if text.startswith("//", i) or text.startswith("/*", i):
                if text.startswith("//", i):
                    j = text.find("\n", i)
                    s1 = b1 if j < 0 or j > b1 else j
                    if text[s1 - 1:s1] == "\r":
                        s1 -= 1
                else:
                    j = text.find("*/", i + 2)
                    s1 = b1 if j < 0 else j + 2
                out.append(self._stmt(text, s0, s1, b0, b1, "comment"))
                i = s1
                continue
            if c == "#":
                j = text.find("\n", i)
                s1 = b1 if j < 0 or j > b1 else j
                if text[s1 - 1:s1] == "\r":
                    s1 -= 1
                out.append(self._stmt(text, s0, s1, b0, b1, "directive"))
                i = s1
                continue
            depth = 0
            block = re.match(r"(if|for|foreach|while|using|try|lock|switch|do)\b|\{", text[i:i + 9]) is not None
            j = i
            while j < b1:
                ch = masked[j]
                if ch in "([{":
                    depth += 1
                elif ch in ")]}":
                    depth -= 1
                    if depth == 0 and ch == "}" and block:
                        rest = masked[j + 1:b1].lstrip()
                        if not rest.startswith(("else", "catch", "finally", "while")):
                            j += 1
                            break
                elif ch == ";" and depth <= 0:
                    j += 1
                    break
                j += 1
            out.append(self._stmt(text, s0, j, b0, b1, "code"))
            i = j
        return out

    @staticmethod
    def _stmt(text, s0, s1, b0, b1, kind) -> Stmt:
        ls = text.rfind("\n", b0, s0) + 1
        if ls < b0 or text[ls:s0].strip():
            ls = s0
        le = s1
        k = s1
        while k < b1 and text[k] in " \t":
            k += 1
        if text.startswith("\r\n", k):
            le = k + 2
        elif text.startswith("\n", k):
            le = k + 1
        st = Stmt(ls, le, s0, s1, text[s0:s1], kind if kind != "code" else "other")
        st.indent = text[ls:s0] if ls < s0 else ""
        return st

    def to_cs(self, stmt_text: str) -> str:
        return stmt_text

    def field_decls(self, text: str, b0: int, b1: int, ic_span) -> dict:
        """name -> (type, line start, line end) of field declarations in the class body."""
        out = {}
        masked = mask_cs(text)
        rx = re.compile(r"(?m)^[ \t]*((?:(?:private|public|protected|internal|readonly|static|new)\s+)+)"
                        r"([\w.<>\[\]?,]+)\s+(\w+)\s*(?:=[^;]*)?;[ \t]*\r?\n?")
        pos, depth = b0, 0                  # brace depth of masked[b0:m.start()], kept up to date (not re-counted
        for m in rx.finditer(masked, b0, b1):   # from b0 for every field: quadratic on huge files)
            depth += masked.count("{", pos, m.start()) - masked.count("}", pos, m.start())
            pos = m.start()
            if ic_span and ic_span[0] <= m.start() <= ic_span[1]:
                continue
            # only at class depth (not inside methods)
            if depth != 0:
                continue
            out[m.group(3)] = (m.group(2), m.start(), m.end())
        return out

    # ---------------------------------------------------------------- emission
    def end(self) -> str:
        return ";"

    def lit_str(self, s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "\\r").replace("\n", "\\n") \
            .replace("\t", "\\t") + '"'

    def lit_char(self, s: str) -> str:
        c = (s or "\0")[:1]
        return "'\\''" if c == "'" else "'\\\\'" if c == "\\" else f"'{c}'"

    def lit_bool(self, b: bool) -> str:
        return "true" if b else "false"

    def lit_float(self, v: float) -> str:
        s = repr(float(v))
        s = s[:-2] if s.endswith(".0") else s
        return s + "F"

    def new(self, typ: str, args: str = "") -> str:
        return f"new {typ}({args})"

    def enum_or(self, parts: list[str], typ: str) -> str:
        if len(parts) == 1:
            return parts[0]
        return f"(({typ})(({' | '.join(parts)})))" if self.style.qualified else " | ".join(parts)

    def new_array(self, typ: str, items: list[str], ind: str) -> str:
        if not items:
            return f"new {typ}[] {{}}"
        if getattr(self, "style", None) is not None and self.style.inline_arrays:
            return f"new {typ}[] {{ " + ", ".join(items) + " }"
        inner = (","+self.nl+ind).join(items)
        return f"new {typ}[] {{{self.nl}{ind}{inner}}}"

    def assign(self, target: str, value: str) -> str:
        return f"{target} = {value};"

    def call(self, target: str, args: str = "") -> str:
        return f"{target}({args});"

    def wire(self, owner_expr: str, event: str, handler: str, delegate: str) -> str:
        if self.style.me:
            return f"{owner_expr}.{event} += new {delegate}({self.style.me}{handler});"
        return f"{owner_expr}.{event} += {handler};"

    def field_decl(self, name: str, typ: str) -> str:
        return f"private {typ} {name};"

    def comment_line(self, text: str) -> str:
        sp = " " if getattr(getattr(self, "style", None), "comment_space", True) else ""
        return f"//{sp}{text}"

    def resources_decl(self, cls: str) -> str:
        t = "System.ComponentModel.ComponentResourceManager"
        return f"{t} resources = new {t}(typeof({cls}));"

    def get_object(self, key: str, typ: str) -> str:
        return f"(({typ})(resources.GetObject({self.lit_str(key)})))"

    def components_new(self) -> str:
        return f"{self.style.me}components = new System.ComponentModel.Container();"


@dataclass
class Style:
    me: str = "this."          # "this." / "Me." / ""
    qualified: bool = True     # System.Windows.Forms.Button vs Button
    inline_arrays: bool = False  # new T[] { a, b } on one line (VS 2022) vs one element per line (older VS)
    comment_space: bool = True   # block headers "// " + "// button1" (C#) vs "'" + "'Button1" (VB)


# ============================================================================ parsed designer file
class DesignerDoc:
    """One Form1.Designer.cs / .vb: text + statements of InitializeComponent + what they mean."""

    def __init__(self, path: Path, text: str, dialect):
        self.path = Path(path)
        self.text = text
        self.d = dialect
        self.ok = False
        self.problem = ""
        self.parse()

    # ---------------------------------------------------------------- parse
    def parse(self) -> None:
        d, text = self.d, self.text
        cls = d.find_class(text, self.path.name.split(".")[0])
        if cls is None:
            self.problem = "no class found"
            return
        self.cls_name, self.b0, self.b1, self.cls_start = cls
        ic = d.find_ic(text, self.b0, self.b1)
        if ic is None:
            self.problem = "no InitializeComponent method"
            return
        self.ic0, self.ic1 = ic
        self.stmts = d.split(text, self.ic0, self.ic1)
        self.fields = d.field_decls(text, self.b0, self.b1, ic)
        self.controls: dict[str, dict] = {}    # name -> {"wtype", "new", "props": {prop: idx}, "parent", ...}
        self.items: dict[str, dict] = {}       # menu/tool strip items
        self.tabpages: dict[str, dict] = {}
        self.order: list[str] = []
        self.form_props: dict[str, int] = {}
        self.events: list[tuple[str, str, str, int]] = []    # (owner, event, method, stmt idx)
        self.adds: dict[str, list[int]] = {}   # parent ("" = form) -> stmt idx of Controls.Add/AddRange
        self.children: dict[str, list[str]] = {}
        self.parent_of: dict[str, str] = {}
        self.parent_expr: dict[str, str] = {}  # child -> raw parent expression (SplitContainer panels)
        self.item_lists: dict[str, int] = {}   # owner -> stmt idx of Items/DropDownItems AddRange
        self.item_children: dict[str, list[str]] = {}
        self.list_items: dict[str, int] = {}   # ListBox/ComboBox owner -> Items.AddRange stmt idx
        self.tooltips: dict[str, tuple[str, int, str]] = {}  # control -> (text, idx, tooltip component)
        self.resources_idx = -1
        self.components_idx = -1
        self.suspend_idx = -1
        self.resume_idx = -1
        self.apply_res: dict[str, str] = {}    # owner -> resx key prefix (ApplyResources, localizable forms)
        known = set(self.fields)
        for i, st in enumerate(self.stmts):
            if st.kind != "other":
                continue
            self._classify(i, st, known)
        self.style = self._detect_style()
        d.style = self.style
        self.ok = True

    def _classify(self, i: int, st: Stmt, known: set) -> None:
        cs = self.d.to_cs(st.text)
        if cs is None:
            return
        st.refs = set(re.findall(r"\b[A-Za-z_]\w*\b", mask_cs(cs)))
        try:
            node = Parser(cs).statement()
        except Exception:  # noqa: BLE001 - unknown statements are simply kept
            return
        if node[0] == "decl":
            st.kind = "decl"
            if "ComponentResourceManager" in node[1]:
                self.resources_idx = i
            # locals (TreeNode treeNode1 = ..., ListViewItem ...): their assignments are not form props
            known.update(n for n, _init in node[2])
            return
        if node[0] != "expr":
            return
        e = node[1]
        if e[0] == "assign" and e[1] == "=":
            tgt, val = e[2], e[3]
            chain = _chain(tgt)
            if chain is None:
                return
            if len(chain) == 1 and val[0] == "new" and chain[0] in ("components",):
                st.kind, st.owner, st.wtype = "new", None, val[1]
                self.components_idx = i
                return
            if len(chain) == 1 and val[0] == "new" and (chain[0] in self.fields or
                                                        (short(val[1]) not in _VALUE_TYPES and
                                                         chain[0] not in _FORM_PROPS_GUESS)):
                name, wtype = chain[0], val[1]
                sw = short(wtype)
                st.kind, st.owner, st.wtype = "new", name, wtype
                st.args = list(val[2] or [])
                if sw in MENU_ITEM_TYPES:
                    self.items[name] = {"wtype": wtype, "new": i, "props": {}}
                elif sw == "TabPage":
                    self.tabpages[name] = {"wtype": wtype, "new": i, "props": {}, "parent": None}
                else:
                    self.controls[name] = {"wtype": wtype, "new": i, "props": {}}
                    self.order.append(name)
                known.add(name)
                return
            owner, prop = None, ""
            if chain[0] in self.controls or chain[0] in self.items or chain[0] in self.tabpages:
                owner, prop = chain[0], ".".join(chain[1:])
            elif chain[0] not in known or len(chain) == 1:
                owner, prop = "", ".".join(chain)
            if owner is None or not prop:
                return
            st.kind, st.owner, st.prop, st.node = "prop", owner, prop, val
            self._props_of(owner)[prop] = i
            if owner == "" and prop not in self.form_props:
                self.form_props[prop] = i
            return
        if e[0] == "assign" and e[1] in ("+=",):
            chain = _chain(e[2])
            if not chain:
                return
            owner = chain[0] if len(chain) > 1 else ""
            ev = chain[-1]
            meth = _handler_of(e[3])
            if meth is None:
                return
            st.kind, st.owner, st.method, st.prop = "event", owner, meth, ev
            self.events.append((owner, ev, meth, i))
            return
        if e[0] == "call":
            func = e[1]
            chain = _chain(func)
            if chain is None:
                st.kind = "call"
                return
            meth = chain[-1]
            recv = chain[:-1]
            st.kind, st.method = "call", meth
            if meth in ("Add", "AddRange") and recv and recv[-1] == "Controls":
                owner_chain = recv[:-1]
                parent = owner_chain[0] if owner_chain else ""
                st.kind, st.owner = "add", parent
                st.wtype = ".".join(owner_chain)               # raw parent expr e.g. split1.Panel2
                kids = []
                for a in e[2]:
                    if a[0] == "newarr":
                        kids += [_chain(x)[0] for x in a[3] or [] if _chain(x)]
                    else:
                        ch = _chain(a)
                        if ch:
                            kids.append(ch[0])
                        break                   # TableLayoutPanel: Add(ctrl, col, row)
                st.args = kids
                self.adds.setdefault(parent, []).append(i)
                for k in kids:
                    if parent in self.tabpages:
                        self.tabpages[parent].setdefault("kids", []).append(k)
                    if k in self.tabpages and parent in self.controls:
                        self.tabpages[k]["parent"] = parent      # tabControl1.Controls.Add(tabPage1)
                    self.children.setdefault(parent, []).append(k)
                    self.parent_of[k] = parent
                    self.parent_expr[k] = st.wtype
                return
            if meth in ("Add", "AddRange") and recv and recv[-1] == "TabPages" and len(recv) >= 2:
                st.kind, st.owner = "add", recv[0]
                kids = []
                for a in e[2]:
                    if a[0] == "newarr":
                        kids += [_chain(x)[0] for x in a[3] or [] if _chain(x)]
                    elif _chain(a):
                        kids.append(_chain(a)[0])
                st.args = kids
                st.wtype = "TabPages"
                for k in kids:
                    if k in self.tabpages:
                        self.tabpages[k]["parent"] = recv[0]
                return
            if meth in ("AddRange", "Add") and len(recv) >= 2 and recv[-1] in ("Items", "DropDownItems"):
                owner = recv[0]
                args = e[2]
                vals = args[0][3] if len(args) == 1 and args[0][0] == "newarr" else args
                refs = [_chain(x)[0] if _chain(x) and _chain(x)[0] in self.items else None for x in vals]
                if refs and all(refs):
                    st.kind, st.owner, st.args = "items", owner, refs
                    self.item_lists[owner] = i
                    self.item_children.setdefault(owner, []).extend(refs)
                else:
                    st.kind, st.owner, st.args = "listitems", owner, [_lit(x) for x in vals]
                    self.list_items[owner] = i
                return
            if meth == "SetToolTip" and len(recv) == 1 and len(e[2]) == 2:
                ch = _chain(e[2][0])
                v = _lit(e[2][1])
                if ch and isinstance(v, str):
                    st.kind, st.owner = "tooltip", ch[0]
                    self.tooltips[ch[0]] = (v, i, recv[0])
                return
            if meth == "ApplyResources" and len(e[2]) >= 2:
                ch = _chain(e[2][0])
                v = _lit(e[2][1])
                if ch and isinstance(v, str):
                    owner = "" if ch[0] in ("this", "Me", "$this") else ch[0]
                    st.kind, st.owner = "applyres", owner
                    self.apply_res[owner] = v
                return
            if not recv and meth == "SuspendLayout" and self.suspend_idx < 0:
                self.suspend_idx = i
            if not recv and meth == "ResumeLayout":
                self.resume_idx = i
            if recv and recv[0] in self.controls:
                st.owner = recv[0]

    def _props_of(self, owner: str) -> dict:
        if owner == "":
            return self.form_props
        for tbl in (self.controls, self.items, self.tabpages):
            if owner in tbl:
                return tbl[owner]["props"]
        return {}

    def _detect_style(self) -> Style:
        me_count = bare = 0
        qual = short_ = 0
        me = "Me." if self.d.lang == "vb" else "this."
        for st in self.stmts:
            if st.kind in ("comment", "directive"):
                continue
            t = st.text.lstrip()
            if t.startswith(me):
                me_count += 1
            elif st.kind in ("prop", "new", "event", "add"):
                bare += 1
            if st.kind == "new" and st.wtype:
                if "." in st.wtype:
                    qual += 1
                else:
                    short_ += 1
            if st.kind == "prop" and re.search(r"\bSystem\.Drawing\.(Point|Size)\b", st.text):
                qual += 1
            elif st.kind == "prop" and re.search(r"\bnew\s+(Point|Size)\s*\(|\bNew\s+(Point|Size)\s*\(", st.text):
                short_ += 1
        inline = multi = 0
        for st in self.stmts:
            if st.kind in ("items", "listitems", "add") and re.search(r"\[\]\s*\{", st.text):
                if re.search(r"\[\]\s*\{[ \t]*\r?\n", st.text):
                    multi += 1
                else:
                    inline += 1
        if not inline and not multi:
            inline = 0 if me_count >= bare and qual >= short_ else 1    # no example: follow the file's era
        spaced = tight = 0
        for st in self.stmts:
            if st.kind == "comment":
                t = st.text.rstrip("\r\n").lstrip()
                if t in ("'", "//"):
                    tight += 1
                elif t in ("' ", "// "):
                    spaced += 1
        space = spaced > tight if spaced != tight else self.d.lang != "vb"
        return Style(me if me_count >= bare else "", qual >= short_, inline > multi, space)

    def value(self, owner: str, prop: str):
        idx = self._props_of(owner).get(prop)
        if idx is None:
            return None
        return wf_value(self.stmts[idx].node)

    def node(self, owner: str, prop: str):
        idx = self._props_of(owner).get(prop)
        return None if idx is None else self.stmts[idx].node

    def is_split(self, name: str) -> bool:
        return short(self.controls.get(name, {}).get("wtype", "")) == "SplitContainer"

    def split_offset(self, split: str) -> tuple[int, int]:
        """Where Panel2 of a SplitContainer starts (RAD shows both panels' children in the container)."""
        dist = self.value(split, "SplitterDistance")
        width = self.value(split, "SplitterWidth")
        dist = _int(dist) if isinstance(dist, (int, float)) else 50
        width = _int(width) if isinstance(width, (int, float)) else 4
        if _enum_last(self.value(split, "Orientation")) == "Horizontal":
            return 0, dist + width
        return dist + width, 0

"""Traced 68000 code -> simple ANSI C for reading (no Qt in here).

One C function per routine (entry points and call targets), registers are globals ``d0``..``a7``, memory goes
through ``M8 / M16 / M32`` (read) and ``W8 / W16 / W32`` (write). ``cmp`` / ``tst`` followed by a branch becomes
an ``if``. What has no simple C form stays as ``ASM("...")``. The result is a **reading aid**: it is valid C89,
but it does not model the console or every flag, so it cannot be compiled into a working game. Editing the game
is done in ``main.asm``.
"""
from __future__ import annotations

import re

SIZE = {"b": 8, "w": 16, "l": 32}
PRELUDE = """/* Made by RAD IDE from the traced 68000 code. A reading aid: edit main.asm to change the game. */
typedef unsigned long u32;
extern u32 d0, d1, d2, d3, d4, d5, d6, d7, a0, a1, a2, a3, a4, a5, a6, a7;
extern u32 M8(u32 address), M16(u32 address), M32(u32 address);
extern void W8(u32 address, u32 value), W16(u32 address, u32 value), W32(u32 address, u32 value);
extern int FLAG(const char *condition);      /* a condition that comes from earlier flags */
extern void ASM(const char *instruction);    /* an instruction without a simple C form */
extern void CALL(u32 address);               /* call / jump through a register or into unknown code */
#define LOW8(r, v)  ((r) = ((r) & 0xFFFFFF00UL) | ((u32)(v) & 0xFFUL))
#define LOW16(r, v) ((r) = ((r) & 0xFFFF0000UL) | ((u32)(v) & 0xFFFFUL))
"""
_OPS = {"add": "+", "addi": "+", "addq": "+", "adda": "+", "sub": "-", "subi": "-", "subq": "-", "suba": "-",
        "and": "&", "andi": "&", "or": "|", "ori": "|", "eor": "^", "eori": "^", "lsl": "<<", "asl": "<<",
        "lsr": ">>"}
_COND = {"eq": "==", "ne": "!=", "hi": ">", "ls": "<=", "cc": ">=", "cs": "<", "gt": ">", "le": "<=", "ge": ">=",
         "lt": "<"}
_SIGNED = ("gt", "le", "ge", "lt")


def _split(operand: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in operand:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and not depth:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return out + [cur] if cur else out


def _num(text: str) -> str:
    neg = text.startswith("-")
    t = text.lstrip("-")
    t = f"0x{t[1:]}UL" if t.startswith("$") else t
    return f"-{t}" if neg else t


def _reg(name: str) -> str:
    return "a7" if name == "sp" else name


def _target(text: str) -> str:
    """The label / number inside "(X).w", "(X).l" or "X(pc)"."""
    m = re.fullmatch(r"\((.+)\)\.[wl]", text) or re.fullmatch(r"(.+)\(pc\)", text)
    return m[1] if m else text


class _Operand:
    """C text of one operand; ``pre`` / ``post`` are the pre-decrement / post-increment statements."""

    def __init__(self, text: str, bits: int, address_of):
        self.pre = self.post = self.address = self.reg = ""
        self.value = None                            # stays None for ccr / sr / usp / register lists
        step = bits // 8
        if re.fullmatch(r"d[0-7]|a[0-7]|sp", text):
            self.reg = _reg(text)
        elif text.startswith("#"):
            self.value = _num(text[1:])
        elif m := re.fullmatch(r"\((a\d|sp)\)(\+?)", text):
            r = _reg(m[1])
            self.address = r
            if m[2]:
                self.post = f"{r} += {2 if r == 'a7' and step == 1 else step};"
        elif m := re.fullmatch(r"-\((a\d|sp)\)", text):
            r = _reg(m[1])
            self.pre = f"{r} -= {2 if r == 'a7' and step == 1 else step};"
            self.address = r
        elif m := re.fullmatch(r"\(([^,()]+)\)\.[wl]", text):
            self.address = address_of(m[1])
        elif m := re.fullmatch(r"(.*)\((a\d|sp|pc)(?:,(\w+)\.[wl])?\)", text):
            base = address_of(m[1]) if m[2] == "pc" else f"{_reg(m[2])} + {_num(m[1])}"
            self.address = base + (f" + {_reg(m[3])}" if m[3] else "")

    def read(self, bits: int) -> str | None:
        if self.reg:
            return self.reg if bits == 32 else f"({self.reg} & 0x{(1 << bits) - 1:X})"
        if self.address:
            return f"M{bits}({self.address})"
        return self.value

    def write(self, bits: int, value: str) -> str | None:
        if self.reg:
            if bits == 32 or self.reg.startswith("a"):
                return f"{self.reg} = {value};"
            return f"LOW{bits}({self.reg}, {value});"
        if self.address:
            return f"W{bits}({self.address}, {value});"
        return None


def statements(ins, text: str, address_of, flags: list) -> list[str]:
    """C statements of one instruction. *flags* is [] or [lhs, rhs] of the last compare in this block.
    Jumps come out as ``goto X;`` and calls as ``X();`` - :func:`translate` fits them to the functions."""
    mnemonic, _, operand = text.partition(" ")
    base, _, size = mnemonic.partition(".")
    bits = SIZE.get(size, 16)
    ops = _split(operand)
    asm = [f'ASM("{text}");']
    through = [f"CALL(0); /* {text} */"]
    if ins.kind in ("branch", "jump"):
        if ins.target is None or "(pc," in operand:
            flags.clear()
            return through + ["return;"]
        label = _target(ops[-1])
        if base in ("bra", "jmp"):
            return [f"goto {label};"]
        if base.startswith("db"):
            if base != "dbf":
                flags.clear()
                return asm + [f"if (FLAG(\"{base[2:]}\")) goto {label};"]
            r = _reg(ops[0])
            flags.clear()
            return [f"LOW16({r}, {r} - 1);", f"if (({r} & 0xFFFF) != 0xFFFF) goto {label};"]
        cc = base[1:]
        if flags and cc in _COND:
            cast = "(long)" if cc in _SIGNED else ""
            return [f"if ({cast}{flags[0]} {_COND[cc]} {cast}{flags[1]}) goto {label};"]
        return [f'if (FLAG("{cc}")) goto {label};']
    if ins.kind == "return":
        return ["return;"]
    if ins.kind == "call":
        flags.clear()
        if ins.target is None or "(pc," in operand:
            return through
        return [f"{_target(ops[0])}();"]
    if ins.kind == "jumpind":
        return through + ["return;"]
    a = [_Operand(o, bits, address_of) for o in ops]
    pre = [x.pre for x in a if x.pre]
    post = [x.post for x in a if x.post]
    plain = not pre and not post
    body = None
    new_flags: list = []
    if base in ("move", "movea", "moveq") and len(a) == 2:
        wide = 32 if base in ("moveq", "movea") else bits
        value = a[0].read(32 if base == "moveq" else bits)
        if value is not None:
            if base == "movea" and size == "w":
                value = f"(u32)(long)(short){value}"
            body = a[1].write(wide, value)
        if body and base != "movea" and plain:
            new_flags = [a[1].read(wide), "0"]
    elif base == "lea" and len(a) == 2 and a[0].address:
        body = a[1].write(32, a[0].address)
    elif base == "pea" and a and a[0].address:
        pre, body = ["a7 -= 4;"], f"W32(a7, {a[0].address});"
    elif base == "clr":
        body = a[0].write(bits, "0")
        new_flags = ["0", "0"]
    elif base in _OPS and len(a) == 2:
        to_address = a[1].reg.startswith("a")
        wide = 32 if to_address else bits
        src, dst = a[0].read(wide), a[1].read(wide)
        if src is not None and dst is not None:
            body = a[1].write(wide, f"{dst} {_OPS[base]} {src}")
            if body and plain and not to_address:
                new_flags = [a[1].read(bits), "0"]
    elif base in ("cmp", "cmpi", "cmpa") and len(a) == 2:
        src, dst = a[0].read(bits), a[1].read(32 if base == "cmpa" else bits)
        if src is not None and dst is not None:
            flags[:] = [dst, src] if plain else []
            return pre + [f"/* compare {dst} with {src} */"] + post
    elif base == "tst":
        value = a[0].read(bits)
        if value is not None:
            flags[:] = [value, "0"] if plain else []
            return pre + [f"/* test {value} */"] + post
    elif base == "swap":
        body = f"{a[0].reg} = ({a[0].reg} >> 16) | ({a[0].reg} << 16);"
    elif base == "nop":
        return ["/* nop */"]
    flags[:] = new_flags
    return pre + [body] + post if body else asm


def translate(dis, progress=None) -> str:
    """The C file of a finished 68000 ``disasm.Disassembly``.
    ``progress(done, total, text)`` is called from time to time and may raise to cancel."""
    called: set[tuple[int, int]] = set()
    for seg in dis.segments:
        entries = [a for a, _n in seg.entries] + [dis.vector_value(seg, seg.exact(a)) for a, _n in seg.vectors
                                                  if seg.exact(a) is not None]
        for addr in entries:
            off = seg.exact(addr) if addr is not None else None
            if off is not None:
                called.add((id(seg), off))
        for ins in dis.code[id(seg)].values():
            if ins.kind == "call" and ins.target is not None:
                for s2 in dis._segments_for(seg, ins.target):
                    called.add((id(s2), s2.exact(ins.target)))
    called |= {(id(dis.segments[0]), t) for t in dis.ram_jumps.values()}   # reached through the RAM table
    routines: list[tuple[str, object, list[int]]] = []
    for seg in dis.segments:
        code = dis.code[id(seg)]
        groups: list[list[int]] = []
        for off in sorted(code):
            prev = groups[-1][-1] if groups else None
            if prev is None or (id(seg), off) in called or prev + code[prev].size != off:
                groups.append([])
            groups[-1].append(off)
        for group in groups:
            name = dis.labels.get((id(seg), group[0])) or f"L{seg.base + group[0]:06X}"
            routines.append((name, seg, group))
    names = {name for name, _s, _g in routines}
    slots = {}                                          # RAMJMP_xxxxxx -> the routine behind the RAM slot
    for slot, target in dis.ram_jumps.items():
        rom = dis.segments[0]
        routine = dis.labels.get((id(rom), rom.exact(target)))
        if routine in names:
            slots[f"RAMJMP_{slot:06X}"] = routine
    addresses = {name: seg.base + off for seg in dis.segments for (sid, off), name in dis.labels.items()
                 if sid == id(seg)}
    functions: list[tuple[str, list[str]]] = []
    for done, (name, seg, group) in enumerate(routines):
        code = dis.code[id(seg)]
        local = {dis.labels[(id(seg), o)] for o in group if (id(seg), o) in dis.labels}
        used: set[str] = set()
        rows: list[tuple[str, str]] = []                # (label or "", statement)
        flags: list = []

        def address_of(text: str) -> str:
            return f"ADDR_{text}" if text in addresses else _num(text)

        def fit(line: str, text: str) -> str:
            """Fit "goto X;" / "X();" to the functions that exist."""
            line = re.sub(r"\b(RAMJMP_[0-9A-F]{6})(?=\(\);|;)", lambda m: slots.get(m[1], m[1]), line)
            goto = re.search(r"goto ([^;]+);", line)
            if goto:
                target = goto[1]
                if target in local:
                    used.add(target)
                    return line
                if target in names:
                    return line.replace(goto[0], f"{{ {target}(); return; }}")
                return line.replace(goto[0], f"{{ CALL({address_of(target)}); return; }}")
            call = re.fullmatch(r"([^ ;]+)\(\);", line)
            if call and call[1] not in names:
                return f"CALL({address_of(call[1])});"
            return line

        for off in group:
            ins = code[off]
            label = dis.labels.get((id(seg), off), "")
            if label:
                flags.clear()
            m, operand = dis.mnemonic(seg, off, ins, "asm68k")
            text = f"{m} {operand}".strip()
            for i, line in enumerate(statements(ins, text, address_of, flags)):
                line = fit(line, text)
                if i == 0:
                    rows.append((label, f"{line:<44} /* {seg.base + off:06X}  {text} */"))
                else:
                    rows.append(("", line))
        last = code[group[-1]]
        if not last.is_flow_end:                        # the routine runs into the next one
            following = dis.labels.get((id(seg), group[-1] + last.size))
            if following in names:
                rows.append(("", f"{following}();"))
        body: list[str] = []
        for label, line in rows:
            if label in used:
                body.append(f"{label}:")
            body.append(f"    {line}")
        functions.append((name, body))
        if progress and not done % 50:
            progress(done, len(routines), "Writing C code")
    text = "\n".join("\n".join(b) for _n, b in functions)
    wanted = sorted(set(re.findall(r"\bADDR_(\w+)", text)))
    equates = [f"#define {n} 0x{v & 0xFFFFFFFF:X}UL" for n, v in sorted(dis.equates.items(), key=lambda kv: kv[1])]
    defines = [f"#define ADDR_{n} 0x{addresses[n]:X}UL" for n in wanted]
    out = [PRELUDE, *equates, "", *defines, "", *[f"void {n}(void);" for n, _b in functions]]
    for n, body in functions:
        out += ["", f"void {n}(void)", "{", *body, "}"]
    return "\n".join(out) + "\n"

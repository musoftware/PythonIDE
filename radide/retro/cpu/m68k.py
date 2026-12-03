"""Motorola 68000 instruction set (Sega Genesis / Mega Drive, Amiga, Atari ST), Motorola syntax.

``decode(data, offset, addr, undocumented)`` -> ``Instr`` (None for an odd address, an illegal encoding, a
68010+ instruction or a truncated one). In ``operand`` the first address the instruction refers to (absolute,
PC-relative or branch target) is ``{t}`` / ``target``; a second one (``move.w (a).l,(b).l``) is ``{u}`` /
``target2``. ``.w`` absolute addresses are sign extended to 32 bits.
"""
from __future__ import annotations

from . import Instr

CC = ["t", "f", "hi", "ls", "cc", "cs", "ne", "eq", "vc", "vs", "pl", "mi", "ge", "lt", "gt", "le"]
SIZES = ["b", "w", "l"]
CONDITIONS = CC
REGISTERS = [f"d{i}" for i in range(8)] + [f"a{i}" for i in range(8)] + ["sp", "pc", "sr", "ccr", "usp"]

MNEMONICS = sorted({
    "abcd", "add", "adda", "addi", "addq", "addx", "and", "andi", "asl", "asr", "bchg", "bclr", "bset", "btst",
    "bra", "bsr", "chk", "clr", "cmp", "cmpa", "cmpi", "cmpm", "divs", "divu", "eor", "eori", "exg", "ext",
    "illegal", "jmp", "jsr", "lea", "link", "lsl", "lsr", "move", "movea", "movem", "movep", "moveq", "muls",
    "mulu", "nbcd", "neg", "negx", "nop", "not", "or", "ori", "pea", "reset", "rol", "ror", "roxl", "roxr",
    "rte", "rtr", "rts", "sbcd", "stop", "sub", "suba", "subi", "subq", "subx", "swap", "tas", "trap", "trapv",
    "tst", "unlk"} | {f"b{c}" for c in CC[2:]} | {f"db{c}" for c in CC} | {f"s{c}" for c in CC})

DOCS: dict[str, tuple[str, str]] = {
    "move": ("Move data: move.size source,destination.", "نقل البيانات من المصدر إلى الوجهة."),
    "movea": ("Move to an address register (flags unchanged).", "نقل إلى مسجل عناوين."),
    "moveq": ("Load a signed 8-bit value into a data register (32 bits).", "تحميل قيمة صغيرة في مسجل بيانات."),
    "movem": ("Move several registers to / from memory.", "حفظ أو استرجاع عدة مسجلات."),
    "lea": ("Load an effective address into An.", "تحميل عنوان في مسجل عناوين."),
    "pea": ("Push an effective address.", "دفع عنوان إلى المكدس."),
    "add": ("Add.", "جمع."), "sub": ("Subtract.", "طرح."), "cmp": ("Compare (sets the flags only).", "مقارنة."),
    "and": ("Bitwise AND.", "عملية AND."), "or": ("Bitwise OR.", "عملية OR."), "eor": ("Bitwise XOR.", "عملية XOR."),
    "clr": ("Set to zero.", "تصفير."), "tst": ("Compare with zero.", "اختبار القيمة مع الصفر."),
    "mulu": ("Unsigned 16 x 16 -> 32 multiply.", "ضرب بدون إشارة."), "muls": ("Signed multiply.", "ضرب بإشارة."),
    "divu": ("Unsigned 32 / 16 divide.", "قسمة بدون إشارة."), "divs": ("Signed divide.", "قسمة بإشارة."),
    "bra": ("Branch always (relative).", "قفز نسبي دائم."), "bsr": ("Branch to subroutine.", "استدعاء نسبي."),
    "jmp": ("Jump.", "قفز."), "jsr": ("Jump to subroutine.", "استدعاء روتين فرعي."),
    "rts": ("Return from subroutine.", "رجوع من روتين فرعي."), "rte": ("Return from exception.", "رجوع من المقاطعة."),
    "dbf": ("Decrement Dn.w and branch until it is -1 (loop).", "إنقاص العداد والقفز (حلقة)."),
    "btst": ("Test a bit.", "اختبار بت."), "bset": ("Test and set a bit.", "ضبط بت."),
    "bclr": ("Test and clear a bit.", "مسح بت."), "swap": ("Swap the two words of Dn.", "تبديل نصفي المسجل."),
    "trap": ("Software exception #0-15.", "استدعاء استثناء برمجي."), "nop": ("No operation.", "لا عملية."),
}
FLAGS: dict[str, str] = {"add": "X N Z V C", "sub": "X N Z V C", "cmp": "N Z V C", "move": "N Z V=0 C=0",
                         "and": "N Z V=0 C=0", "or": "N Z V=0 C=0", "eor": "N Z V=0 C=0", "tst": "N Z V=0 C=0",
                         "btst": "Z", "bset": "Z", "bclr": "Z", "bchg": "Z"}

# addressing mode categories (index: 0 Dn, 1 An, 2 (An), 3 (An)+, 4 -(An), 5 d16(An), 6 d8(An,Xn),
# 7 abs.w, 8 abs.l, 9 d16(PC), 10 d8(PC,Xn), 11 #imm)
ALL = frozenset(range(12))
DATA = ALL - {1}
ALTER = frozenset(range(9))
DATA_ALT = ALTER - {1}
MEM_ALT = ALTER - {0, 1}
CONTROL = frozenset({2, 5, 6, 7, 8, 9, 10})


class _Bad(Exception):
    pass


def _signed(v: int, bits: int) -> int:
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


def _disp(v: int) -> str:
    return f"-${-v:X}" if v < 0 else f"${v:X}"


def _areg(n: int) -> str:
    return "sp" if n == 7 else f"a{n}"


class _Reader:
    def __init__(self, data: bytes, offset: int, addr: int):
        self.data, self.start, self.pos, self.addr = data, offset, offset, addr
        self.targets: list[int] = []

    def word(self) -> int:
        if self.pos + 2 > len(self.data):
            raise _Bad
        v = (self.data[self.pos] << 8) | self.data[self.pos + 1]
        self.pos += 2
        return v

    def here(self) -> int:
        return self.addr + (self.pos - self.start)

    def ref(self, value: int) -> str:
        if len(self.targets) >= 2:
            raise _Bad
        self.targets.append(value & 0xFFFFFFFF)
        return "{t}" if len(self.targets) == 1 else "{u}"

    def index(self, ext: int) -> tuple[str, int]:
        if ext & 0x0700:                              # scale / full format: 68020+
            raise _Bad
        r = (ext >> 12) & 7
        reg = _areg(r) if ext & 0x8000 else f"d{r}"
        return f"{reg}.{'l' if ext & 0x0800 else 'w'}", _signed(ext & 0xFF, 8)

    def imm(self, size: int) -> str:
        if size == 2:
            hi = self.word()
            return f"#${(hi << 16) | self.word():X}"
        v = self.word()
        if size == 0:
            if v >> 8 not in (0x00, 0xFF):
                raise _Bad
            v &= 0xFF
        return f"#${v:X}"

    def ea(self, mode: int, reg: int, size: int, allowed) -> str:
        kind = mode if mode < 7 else 7 + reg
        if kind not in allowed or (kind == 1 and size == 0):
            raise _Bad
        if kind == 0:
            return f"d{reg}"
        if kind == 1:
            return _areg(reg)
        if kind in (2, 3, 4):
            return {2: "({r})", 3: "({r})+", 4: "-({r})"}[kind].format(r=_areg(reg))
        if kind == 5:
            return f"{_disp(_signed(self.word(), 16))}({_areg(reg)})"
        if kind == 6:
            x, d = self.index(self.word())
            return f"{_disp(d)}({_areg(reg)},{x})"
        if kind == 7:
            return f"({self.ref(_signed(self.word(), 16))}).w"
        if kind == 8:
            hi = self.word()
            return f"({self.ref((hi << 16) | self.word())}).l"
        if kind == 9:
            base = self.here()
            return f"{self.ref(base + _signed(self.word(), 16))}(pc)"
        if kind == 10:
            base = self.here()
            x, d = self.index(self.word())
            return f"{self.ref(base + d)}(pc,{x})"
        return self.imm(size)


def _reglist(mask: int, predec: bool) -> str:
    if predec:                                        # the mask is bit-reversed for -(An)
        mask = int(f"{mask:016b}"[::-1], 2)
    parts = []
    for base, letter in ((0, "d"), (8, "a")):
        i = 0
        while i < 8:
            if mask >> (base + i) & 1:
                j = i
                while j < 7 and mask >> (base + j + 1) & 1:
                    j += 1
                parts.append(f"{letter}{i}" if i == j else f"{letter}{i}-{letter}{j}")
                i = j
            i += 1
    if not parts:
        raise _Bad
    return "/".join(parts)


def decode(data: bytes, offset: int, addr: int, undocumented: bool = False) -> Instr | None:
    if offset < 0 or addr & 1:
        return None
    r = _Reader(data, offset, addr)
    try:
        op = r.word()
        res = _GROUPS[op >> 12](op, r)
    except _Bad:
        return None
    m, operand = res[0], res[1]
    kind = res[2] if len(res) > 2 else ""
    size = r.pos - offset
    t = r.targets
    return Instr(addr, size, m, operand, t[0] if t else None, kind, False, bytes(data[offset:r.pos]),
                 target2=t[1] if len(t) > 1 else None)


# ------------------------------------------------------------------ line 0: immediates, bit ops, movep
def _g0(op, r):
    mode, reg, high = (op >> 3) & 7, op & 7, (op >> 9) & 7
    size = (op >> 6) & 3
    bit = ("btst", "bchg", "bclr", "bset")[size]
    if op & 0x0100:
        if mode == 1:
            sz = "l" if op & 0x0040 else "w"
            mem = f"{_disp(_signed(r.word(), 16))}({_areg(reg)})"
            return f"movep.{sz}", f"d{high},{mem}" if op & 0x0080 else f"{mem},d{high}"
        ea = r.ea(mode, reg, 0, DATA if size == 0 else DATA_ALT)
        return f"{bit}.{'l' if mode == 0 else 'b'}", f"d{high},{ea}"
    if high == 4:
        n = r.word()
        if n >> 8:
            raise _Bad
        ea = r.ea(mode, reg, 0, DATA - {11} if size == 0 else DATA_ALT)
        return f"{bit}.{'l' if mode == 0 else 'b'}", f"#{n},{ea}"
    name = {0: "ori", 1: "andi", 2: "subi", 3: "addi", 5: "eori", 6: "cmpi"}.get(high)
    if name is None or size == 3:
        raise _Bad
    if mode == 7 and reg == 4:
        if name not in ("ori", "andi", "eori") or size == 2:
            raise _Bad
        return f"{name}.{SIZES[size]}", f"{r.imm(size)},{'ccr' if size == 0 else 'sr'}"
    value = r.imm(size)
    return f"{name}.{SIZES[size]}", f"{value},{r.ea(mode, reg, size, DATA_ALT)}"


# ------------------------------------------------------------------ lines 1-3: move
def _move(op, r):
    size = {1: 0, 3: 1, 2: 2}[op >> 12]
    src = r.ea((op >> 3) & 7, op & 7, size, ALL)
    dmode, dreg = (op >> 6) & 7, (op >> 9) & 7
    dst = r.ea(dmode, dreg, size, ALTER)
    return f"{'movea' if dmode == 1 else 'move'}.{SIZES[size]}", f"{src},{dst}"


# ------------------------------------------------------------------ line 4: miscellaneous
_SIMPLE = {0x4E70: ("reset", ""), 0x4E71: ("nop", ""), 0x4E73: ("rte", "", "return"),
           0x4E75: ("rts", "", "return"), 0x4E76: ("trapv", ""), 0x4E77: ("rtr", "", "return"),
           0x4AFC: ("illegal", "", "stop")}


def _g4(op, r):
    if op in _SIMPLE:
        return _SIMPLE[op]
    mode, reg, high = (op >> 3) & 7, op & 7, (op >> 9) & 7
    size = (op >> 6) & 3
    if op == 0x4E72:
        return "stop", f"#${r.word():X}"
    if op & 0xFFF0 == 0x4E40:
        return "trap", f"#{op & 15}"
    if op & 0xFFF8 == 0x4E50:
        return "link", f"{_areg(reg)},#{_disp(_signed(r.word(), 16))}"
    if op & 0xFFF8 == 0x4E58:
        return "unlk", _areg(reg)
    if op & 0xFFF8 == 0x4E60:
        return "move.l", f"{_areg(reg)},usp"
    if op & 0xFFF8 == 0x4E68:
        return "move.l", f"usp,{_areg(reg)}"
    if op & 0xFFC0 in (0x4E80, 0x4EC0):
        call = op & 0xFFC0 == 0x4E80
        ea = r.ea(mode, reg, 2, CONTROL)
        direct = (mode == 7 and reg < 3)              # abs.w, abs.l, d16(pc): the target is known
        if mode == 7 and reg == 3:
            direct = False                            # d8(pc,Xn): {t} is the table base
        kind = "call" if call else ("jump" if direct else "jumpind")
        return ("jsr" if call else "jmp"), ea, kind
    if op & 0xF1C0 == 0x41C0:
        return "lea", f"{r.ea(mode, reg, 2, CONTROL)},{_areg(high)}"
    if op & 0xF1C0 == 0x4180:
        return "chk.w", f"{r.ea(mode, reg, 1, DATA)},d{high}"
    if op & 0xFFC0 == 0x40C0:
        return "move.w", f"sr,{r.ea(mode, reg, 1, DATA_ALT)}"
    if op & 0xFFC0 in (0x44C0, 0x46C0):
        return "move.w", f"{r.ea(mode, reg, 1, DATA)},{'ccr' if op & 0xFFC0 == 0x44C0 else 'sr'}"
    top = op & 0xFF00
    if top in (0x4000, 0x4200, 0x4400, 0x4600) and size != 3:
        name = {0x4000: "negx", 0x4200: "clr", 0x4400: "neg", 0x4600: "not"}[top]
        return f"{name}.{SIZES[size]}", r.ea(mode, reg, size, DATA_ALT)
    if op & 0xFFC0 == 0x4800:
        return "nbcd", r.ea(mode, reg, 0, DATA_ALT)
    if op & 0xFFC0 == 0x4840:
        if mode == 0:
            return "swap", f"d{reg}"
        return "pea", r.ea(mode, reg, 2, CONTROL)
    if op & 0xFB80 == 0x4880:                         # movem / ext
        sz = 2 if op & 0x0040 else 1
        load = bool(op & 0x0400)
        if not load and mode == 0:
            return f"ext.{SIZES[sz]}", f"d{reg}"
        mask = r.word()
        if load:
            ea = r.ea(mode, reg, sz, CONTROL | {3})
            return f"movem.{SIZES[sz]}", f"{ea},{_reglist(mask, False)}"
        ea = r.ea(mode, reg, sz, (CONTROL - {9, 10}) | {4})
        return f"movem.{SIZES[sz]}", f"{_reglist(mask, mode == 4)},{ea}"
    if op & 0xFFC0 == 0x4AC0:
        return "tas", r.ea(mode, reg, 0, DATA_ALT)
    if top == 0x4A00:
        return f"tst.{SIZES[size]}", r.ea(mode, reg, size, DATA_ALT)
    raise _Bad


# ------------------------------------------------------------------ line 5: addq / subq / scc / dbcc
def _g5(op, r):
    mode, reg, size = (op >> 3) & 7, op & 7, (op >> 6) & 3
    cc = (op >> 8) & 15
    if size == 3:
        if mode == 1:
            base = r.here()
            return f"db{CC[cc]}", f"d{reg},{r.ref(base + _signed(r.word(), 16))}", "branch"
        return f"s{CC[cc]}", r.ea(mode, reg, 0, DATA_ALT)
    n = (op >> 9) & 7 or 8
    return f"{'subq' if op & 0x0100 else 'addq'}.{SIZES[size]}", f"#{n},{r.ea(mode, reg, size, ALTER)}"


# ------------------------------------------------------------------ line 6: branches
def _g6(op, r):
    cc, d = (op >> 8) & 15, op & 0xFF
    name = "bra" if cc == 0 else "bsr" if cc == 1 else f"b{CC[cc]}"
    base = r.here()
    if d == 0:
        target, sz = base + _signed(r.word(), 16), "w"
    else:
        target, sz = base + _signed(d, 8), "s"
    if target < 0 or target & 1:
        raise _Bad
    return f"{name}.{sz}", r.ref(target), {0: "jump", 1: "call"}.get(cc, "branch")


def _g7(op, r):
    if op & 0x0100:
        raise _Bad
    return "moveq", f"#{_disp(_signed(op & 0xFF, 8))},d{(op >> 9) & 7}"


# ------------------------------------------------------------------ lines 8, 9, B, C, D: two-operand
def _extended(name, op, size):
    x, y = (op >> 9) & 7, op & 7
    ops = f"-({_areg(y)}),-({_areg(x)})" if op & 8 else f"d{y},d{x}"
    return (name if size is None else f"{name}.{SIZES[size]}"), ops


def _logic(name, op, r, opmode):
    mode, reg, n = (op >> 3) & 7, op & 7, (op >> 9) & 7
    size = opmode & 3
    if opmode < 4:
        return f"{name}.{SIZES[size]}", f"{r.ea(mode, reg, size, DATA)},d{n}"
    return f"{name}.{SIZES[size]}", f"d{n},{r.ea(mode, reg, size, MEM_ALT)}"


def _muldiv(name, op, r):
    return f"{name}.w", f"{r.ea((op >> 3) & 7, op & 7, 1, DATA)},d{(op >> 9) & 7}"


def _g8(op, r):
    opmode, mode = (op >> 6) & 7, (op >> 3) & 7
    if opmode in (3, 7):
        return _muldiv("divu" if opmode == 3 else "divs", op, r)
    if opmode == 4 and mode < 2:
        return _extended("sbcd", op, None)
    if opmode > 4 and mode < 2:
        raise _Bad
    return _logic("or", op, r, opmode)


def _arith(name, op, r):
    opmode, mode, reg, n = (op >> 6) & 7, (op >> 3) & 7, op & 7, (op >> 9) & 7
    if opmode in (3, 7):
        size = 1 if opmode == 3 else 2
        return f"{name}a.{SIZES[size]}", f"{r.ea(mode, reg, size, ALL)},{_areg(n)}"
    size = opmode & 3
    if opmode < 4:
        return f"{name}.{SIZES[size]}", f"{r.ea(mode, reg, size, ALL)},d{n}"
    if mode < 2:
        return _extended(f"{name}x", op, size)
    return f"{name}.{SIZES[size]}", f"d{n},{r.ea(mode, reg, size, MEM_ALT)}"


def _g9(op, r):
    return _arith("sub", op, r)


def _gd(op, r):
    return _arith("add", op, r)


def _gb(op, r):
    opmode, mode, reg, n = (op >> 6) & 7, (op >> 3) & 7, op & 7, (op >> 9) & 7
    if opmode in (3, 7):
        size = 1 if opmode == 3 else 2
        return f"cmpa.{SIZES[size]}", f"{r.ea(mode, reg, size, ALL)},{_areg(n)}"
    size = opmode & 3
    if opmode < 4:
        return f"cmp.{SIZES[size]}", f"{r.ea(mode, reg, size, ALL)},d{n}"
    if mode == 1:
        return f"cmpm.{SIZES[size]}", f"({_areg(reg)})+,({_areg(n)})+"
    return f"eor.{SIZES[size]}", f"d{n},{r.ea(mode, reg, size, DATA_ALT)}"


def _gc(op, r):
    opmode, mode, reg, n = (op >> 6) & 7, (op >> 3) & 7, op & 7, (op >> 9) & 7
    if opmode in (3, 7):
        return _muldiv("mulu" if opmode == 3 else "muls", op, r)
    if opmode == 4 and mode < 2:
        return _extended("abcd", op, None)
    if opmode == 5 and mode < 2:
        return "exg", f"d{n},d{reg}" if mode == 0 else f"{_areg(n)},{_areg(reg)}"
    if opmode == 6 and mode == 1:
        return "exg", f"d{n},{_areg(reg)}"
    if opmode > 4 and mode < 2:
        raise _Bad
    return _logic("and", op, r, opmode)


# ------------------------------------------------------------------ line E: shifts and rotates
_SHIFTS = ("as", "ls", "rox", "ro")


def _ge(op, r):
    size, direction = (op >> 6) & 3, "l" if op & 0x0100 else "r"
    mode, reg, n = (op >> 3) & 7, op & 7, (op >> 9) & 7
    if size == 3:
        if n > 3:
            raise _Bad
        return f"{_SHIFTS[n]}{direction}.w", r.ea(mode, reg, 1, MEM_ALT)
    count = f"d{n}" if op & 0x20 else f"#{n or 8}"
    return f"{_SHIFTS[(op >> 3) & 3]}{direction}.{SIZES[size]}", f"{count},d{reg}"


def _line_af(op, r):
    raise _Bad


_GROUPS = (_g0, _move, _move, _move, _g4, _g5, _g6, _g7, _g8, _g9, _line_af, _gb, _gc, _gd, _ge, _line_af)


def access(ins: Instr) -> str:
    """"w" when the first referenced address is the destination, else "r"."""
    parts = ins.operand.rsplit(",", 1)
    if "{t}" in parts[-1] and not ins.mnemonic.startswith(("cmp", "tst", "btst", "lea", "pea")):
        return "w"
    return "r"


def mnemonic_doc(m: str) -> dict:
    m = m.lower().split(".")[0]
    en, ar = DOCS.get(m, ("", ""))
    return {"name": m, "en": en, "ar": ar, "modes": [], "flags": FLAGS.get(m, "-")}

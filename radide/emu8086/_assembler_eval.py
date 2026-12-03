"""Expression evaluator of the 8086 assembler (assembler.py)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from ._assembler_base import AsmError, REG16, REG8, SOFT_OPERATORS, SREG, parse_number, string_value, to_cp437
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._assembler_base import Symbol, Tok


def _is_text_equ(rhs: str) -> bool:
    low = rhs.lower()
    if "[" in rhs or re.search(r"\bptr\b", low):
        return True
    words = set(re.findall(r"[a-z_@?$][\w@?$]*", low))
    if words & (set(REG8) | set(REG16) | set(SREG)):
        return True
    if rhs.startswith(("'", '"')) and len(rhs) > 4:     # msg equ 'Hello world' (a string, not a char value)
        return True
    return False


# ============================================================================ values / expressions
@dataclass
class Val:
    v: int = 0
    reloc: bool = False          # depends on the address of a label
    mem: bool = False            # a memory reference (variable / label not under OFFSET)
    size: int = 0                # type of the referenced label
    sym: Symbol | None = None
    known: bool = True
    seg_of: Symbol | None = None   # SEG x / @data / segment name: value is a paragraph number
    string: str | None = None


class Evaluator:
    """Expression evaluation over tokens. ``asm`` gives symbols / $ (None = constants only)."""

    def __init__(self, asm):
        self.asm = asm
        self.toks: list[Tok] = []
        self.i = 0

    def const(self, toks: list[Tok]) -> int:
        v = self.eval(toks)
        if v.reloc or v.mem or not v.known:
            raise AsmError("E-EXPR", what=" ".join(t.text for t in toks))
        return v.v

    def eval(self, toks: list[Tok]) -> Val:
        self.toks, self.i = toks, 0
        if not toks:
            raise AsmError("E-EXPR", what="empty")
        v = self.p_or()
        if self.i < len(self.toks):
            raise AsmError("E-EXPR", what=" ".join(t.text for t in toks))
        return v

    # -- helpers
    def peek(self) -> Tok | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self) -> Tok:
        t = self.peek()
        if t is None:
            raise AsmError("E-EXPR", what="unexpected end")
        self.i += 1
        return t

    def is_(self, *words) -> bool:
        t = self.peek()
        return t is not None and t.low in words and (t.kind in ("id", "op"))

    @staticmethod
    def _combine(a: Val, b: Val, v: int, sub=False) -> Val:
        reloc = a.reloc or b.reloc
        if sub and a.reloc and b.reloc:
            reloc = False                       # label - label = a distance
        mem = (a.mem or b.mem) and not (sub and a.reloc and b.reloc)
        return Val(v, reloc, mem, a.size or b.size, a.sym or b.sym, a.known and b.known)

    def p_or(self) -> Val:
        a = self.p_and()
        while self.is_("or", "xor", "|", "^"):
            op = self.take().low
            b = self.p_and()
            a = self._combine(a, b, (a.v | b.v) if op in ("or", "|") else (a.v ^ b.v))
        return a

    def p_and(self) -> Val:
        a = self.p_not()
        while self.is_("and", "&"):
            self.take()
            b = self.p_not()
            a = self._combine(a, b, a.v & b.v)
        return a

    def p_not(self) -> Val:
        if self.is_("not", "~"):
            self.take()
            a = self.p_not()
            return Val(~a.v, a.reloc, False, a.size, a.sym, a.known)
        return self.p_rel()

    def p_rel(self) -> Val:
        a = self.p_add()
        ops = {"eq": "==", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">=", "==": "==", "!=": "!=",
               "<": "<", ">": ">", "<=": "<=", ">=": ">=", "<>": "!="}
        while self.peek() is not None and self.peek().low in ops and self.peek().kind in ("id", "op"):
            op = ops[self.take().low]
            b = self.p_add()
            r = {"==": a.v == b.v, "!=": a.v != b.v, "<": a.v < b.v, "<=": a.v <= b.v, ">": a.v > b.v,
                 ">=": a.v >= b.v}[op]
            a = Val(-1 if r else 0, False, False, 0, None, a.known and b.known)
        return a

    def p_add(self) -> Val:
        a = self.p_mul()
        while self.is_("+", "-"):
            op = self.take().text
            b = self.p_mul()
            a = self._combine(a, b, a.v + b.v if op == "+" else a.v - b.v, sub=(op == "-"))
        return a

    def p_mul(self) -> Val:
        a = self.p_unary()
        while self.is_("*", "/", "mod", "%", "shl", "shr", "<<", ">>"):
            op = self.take().low
            b = self.p_unary()
            if op in ("/", "mod", "%") and b.v == 0:
                if a.known and b.known:
                    raise AsmError("E-DIV0")
                v = 0
            elif op == "*":
                v = a.v * b.v
            elif op == "/":
                v = int(a.v / b.v)
            elif op in ("mod", "%"):
                v = a.v % b.v
            elif op in ("shl", "<<"):
                v = a.v << max(0, b.v)
            else:
                v = a.v >> max(0, b.v)
            a = self._combine(a, b, v)
        return a

    def p_unary(self) -> Val:
        t = self.peek()
        if t is None:
            raise AsmError("E-EXPR", what="unexpected end")
        lw = t.low
        if lw in SOFT_OPERATORS and self.asm is not None and lw in self.asm.symbols:
            return self.p_primary()
        if lw in ("+", "-") and t.kind == "op":
            self.take()
            a = self.p_unary()
            return a if lw == "+" else Val(-a.v, a.reloc, a.mem, a.size, a.sym, a.known)
        if t.kind == "id" and lw == "offset":
            self.take()
            a = self.p_unary()
            return Val(a.v, a.reloc, False, 0, a.sym, a.known)
        if t.kind == "id" and lw == "seg":
            self.take()
            a = self.p_unary()
            sym = a.sym
            if sym is None or self.asm is None:
                raise AsmError("E-EXPR", what="seg needs a label")
            return self.asm.seg_value(sym)
        if t.kind == "id" and lw in ("type", "length", "size", "lengthof", "sizeof"):
            self.take()
            a = self.p_unary()
            sym = a.sym
            if lw == "type":
                v = a.size if sym is None or sym.kind != "proc" else (0xFFFE if sym.far else 0xFFFF)
                if sym is not None and sym.kind == "label":
                    v = 0xFFFF
            elif lw in ("length", "lengthof"):
                v = (sym.first_count if lw == "length" else sym.count) if sym is not None else 1
            else:
                v = ((sym.first_count if lw == "size" else sym.count) * max(1, sym.size)) if sym is not None else 0
            return Val(v, False, False, 0, None, a.known)
        if t.kind == "id" and lw in ("low", "high", "lowword", "highword"):
            self.take()
            a = self.p_unary()
            v = {"low": a.v & 0xFF, "high": (a.v >> 8) & 0xFF, "lowword": a.v & 0xFFFF,
                 "highword": (a.v >> 16) & 0xFFFF}[lw]
            return Val(v, a.reloc, False, 0, a.sym, a.known)
        if t.kind == "id" and lw in ("byte", "word", "dword", "qword", "near", "far") and \
                self.i + 1 < len(self.toks) and self.toks[self.i + 1].low == "ptr":
            self.take()
            self.take()
            a = self.p_unary()
            sz = {"byte": 1, "word": 2, "dword": 4, "qword": 8, "near": 2, "far": 4}[lw]
            return Val(a.v, a.reloc, True, sz, a.sym, a.known)
        return self.p_primary()

    def p_primary(self) -> Val:
        t = self.take()
        if t.kind == "op" and t.text in "([":
            close = ")" if t.text == "(" else "]"
            a = self.p_or()
            if self.take().text != close:
                raise AsmError("E-EXPR", what=f"missing '{close}'")
            if close == "]":
                a = Val(a.v, a.reloc, True, a.size, a.sym, a.known)
            # var[2] / var(2) style indexing
            while self.is_("[", "("):
                b = self.p_primary()
                a = self._combine(a, b, a.v + b.v)
            return a
        if t.kind == "num":
            v = Val(parse_number(t.text))
        elif t.kind == "str":
            s = string_value(t)
            if len(s) > 2:
                v = Val(0, string=s)
                v.v = int.from_bytes(to_cp437(s[:4])[::-1].rjust(4, b"\0"), "big") if s else 0
            else:
                b = to_cp437(s)
                v = Val(int.from_bytes(b, "big") if b else 0, string=s)
        elif t.kind == "id":
            if t.text == "$":
                if self.asm is None:
                    raise AsmError("E-EXPR", what="$")
                return self.asm.here()
            if t.text == "?":
                return Val(0)
            if self.asm is None:
                raise AsmError("E-UNDEF", name=t.text)
            v = self.asm.symbol_value(t.text)
        else:
            raise AsmError("E-EXPR", what=f"unexpected '{t.text}'")
        while self.is_("["):                       # label[si] is handled by the operand parser; here: arr[2]
            b = self.p_primary()
            v = self._combine(v, b, v.v + b.v)
            v.mem = True
        return v

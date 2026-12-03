"""Tables, data classes and tokenizer of the 8086 assembler (assembler.py)."""
from __future__ import annotations

import re
from pathlib import Path
from dataclasses import dataclass, field

from .messages import text as _msg
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .assembler import Section


REG8 = {"al": 0, "cl": 1, "dl": 2, "bl": 3, "ah": 4, "ch": 5, "dh": 6, "bh": 7}


REG16 = {"ax": 0, "cx": 1, "dx": 2, "bx": 3, "sp": 4, "bp": 5, "si": 6, "di": 7}


SREG = {"es": 0, "cs": 1, "ss": 2, "ds": 3}


SEG_PREFIX = {0: 0x26, 1: 0x2E, 2: 0x36, 3: 0x3E}


RM_TABLE = {frozenset(("bx", "si")): 0, frozenset(("bx", "di")): 1, frozenset(("bp", "si")): 2,
            frozenset(("bp", "di")): 3, frozenset(("si",)): 4, frozenset(("di",)): 5, frozenset(("bp",)): 6,
            frozenset(("bx",)): 7}


ALU = {"add": 0, "or": 1, "adc": 2, "sbb": 3, "and": 4, "sub": 5, "xor": 6, "cmp": 7}


SHIFT = {"rol": 0, "ror": 1, "rcl": 2, "rcr": 3, "shl": 4, "sal": 4, "shr": 5, "sar": 7}


UNARY = {"not": 2, "neg": 3, "mul": 4, "imul": 5, "div": 6, "idiv": 7}


SIMPLE = {"cbw": [0x98], "cwd": [0x99], "clc": [0xF8], "stc": [0xF9], "cli": [0xFA], "sti": [0xFB],
          "cld": [0xFC], "std": [0xFD], "cmc": [0xF5], "hlt": [0xF4], "nop": [0x90], "sahf": [0x9E],
          "lahf": [0x9F], "pushf": [0x9C], "popf": [0x9D], "aaa": [0x37], "aas": [0x3F], "daa": [0x27],
          "das": [0x2F], "xlat": [0xD7], "xlatb": [0xD7], "wait": [0x9B], "fwait": [0x9B], "into": [0xCE],
          "iret": [0xCF], "pusha": [0x60], "popa": [0x61], "leave": [0xC9],
          "movsb": [0xA4], "movsw": [0xA5], "cmpsb": [0xA6], "cmpsw": [0xA7], "stosb": [0xAA],
          "stosw": [0xAB], "lodsb": [0xAC], "lodsw": [0xAD], "scasb": [0xAE], "scasw": [0xAF],
          "insb": [0x6C], "insw": [0x6D], "outsb": [0x6E], "outsw": [0x6F]}


I186 = {"pusha", "popa", "leave", "enter", "insb", "insw", "outsb", "outsw"}


JCC = {"jo": 0x70, "jno": 0x71, "jb": 0x72, "jc": 0x72, "jnae": 0x72, "jnb": 0x73, "jae": 0x73, "jnc": 0x73,
       "je": 0x74, "jz": 0x74, "jne": 0x75, "jnz": 0x75, "jbe": 0x76, "jna": 0x76, "ja": 0x77, "jnbe": 0x77,
       "js": 0x78, "jns": 0x79, "jp": 0x7A, "jpe": 0x7A, "jnp": 0x7B, "jpo": 0x7B, "jl": 0x7C, "jnge": 0x7C,
       "jge": 0x7D, "jnl": 0x7D, "jle": 0x7E, "jng": 0x7E, "jg": 0x7F, "jnle": 0x7F}


LOOPS = {"loopne": 0xE0, "loopnz": 0xE0, "loope": 0xE1, "loopz": 0xE1, "loop": 0xE2, "jcxz": 0xE3}


PREFIXES = {"rep": 0xF3, "repe": 0xF3, "repz": 0xF3, "repne": 0xF2, "repnz": 0xF2, "lock": 0xF0}


DATA_DIRS = {"db": 1, "dw": 2, "dd": 4, "dq": 8, "byte": 1, "sbyte": 1, "word": 2, "sword": 2,
             "dword": 4, "sdword": 4, "qword": 8}


OTHER_INSTR = {"mov", "test", "xchg", "inc", "dec", "push", "pop", "lea", "lds", "les", "int", "in", "out",
               "jmp", "call", "ret", "retn", "retf", "aam", "aad", "enter", "movs", "cmps", "stos", "lods",
               "scas"}


MNEMONICS = (set(ALU) | set(SHIFT) | set(UNARY) | set(SIMPLE) | set(JCC) | set(LOOPS) | set(PREFIXES)
             | OTHER_INSTR)


IGNORED_DIRS = {"public", "extrn", "extern", "name", "title", "subttl", "page", "global", ".list", ".nolist",
                ".xlist", ".lall", ".sall", ".xall", ".listall", ".8086", ".8087", ".186", ".model", "jumps",
                "locals", "ideal", "masm", "option", ".radix", "comment"}


CPU_386 = {".286", ".286p", ".386", ".386p", ".486", ".486p", ".586", ".686", ".287", ".387", ".mmx", ".xmm",
           "p286", "p386", "p486"}


KEYWORDS_NOT_SYMBOLS = (set(REG8) | set(REG16) | set(SREG) | {"ptr", "offset", "seg", "short", "near", "far",
                        "byte", "word", "dword", "qword", "mod", "shl", "shr", "and", "or", "xor", "not", "dup",
                        "eq", "ne", "lt", "le", "gt", "ge"})


# operators that a program may also use as a variable name (size, length, count...)
SOFT_OPERATORS = {"type", "length", "size", "lengthof", "sizeof", "low", "high", "lowword", "highword"}


# ============================================================================ results
@dataclass
class Diagnostic:
    severity: str            # "Error" | "Warning"
    file: str
    line: int                # 1-based
    code: str
    args: dict = field(default_factory=dict)

    def text(self, lang: str = "en") -> str:
        return _msg(self.code, lang, **self.args)

    def __str__(self) -> str:
        return f"{Path(self.file).name}({self.line}): {self.severity.lower()}: {self.text()}"


@dataclass
class Symbol:
    name: str
    kind: str                # label | var | proc | const | segment | text
    section: "Section | None" = None
    offset: int = 0
    size: int = 0            # var: element size (1, 2, 4, 8); label/proc: 0 (near) / 0xFFFE (far)
    count: int = 1           # number of elements in the defining statement
    first_count: int = 1     # LENGTH (elements before the first comma)
    far: bool = False
    value: int = 0           # const
    reloc: bool = False      # const derived from labels
    known: bool = False
    defined_pass: int = -1
    file: str = ""
    line: int = 0
    text: str = ""           # const: the expression text (lazy evaluation of forward references)


@dataclass
class VarInfo:
    """A data label for the debugger's Variables view."""
    name: str
    segment: int
    offset: int
    size: int                # element size
    count: int               # elements
    file: str
    line: int

    @property
    def linear(self) -> int:
        return ((self.segment << 4) + self.offset) & 0xFFFFF


@dataclass
class Program:
    com: bool = True
    load_seg: int = 0x0700
    chunks: list = field(default_factory=list)          # [(linear, bytes)]
    entry_cs: int = 0
    entry_ip: int = 0x100
    ss: int = 0
    sp: int = 0xFFFE
    ds: int = 0
    es: int = 0
    addr_line: dict = field(default_factory=dict)       # linear -> (file, line)
    line_addrs: dict = field(default_factory=dict)      # (file lower, line) -> [linear]
    variables: list = field(default_factory=list)       # [VarInfo]
    labels: dict = field(default_factory=dict)          # name -> (segment, offset) of code labels / procs
    listing: list = field(default_factory=list)         # [(file, line, segment, offset, bytes, source)]
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    end_linear: int = 0                                  # first free paragraph after the program (linear)
    files: list = field(default_factory=list)           # source files used (main first)

    @property
    def ok(self) -> bool:
        return not self.errors

    def line_of(self, linear: int):
        return self.addr_line.get(linear)

    def addresses_of(self, file: str, line: int) -> list:
        return self.line_addrs.get((Path(file).name.lower(), line), [])


class AsmError(Exception):
    def __init__(self, code: str, **args):
        super().__init__(code)
        self.code = code
        self.args_ = args


# ============================================================================ source lines / tokens
@dataclass
class SrcLine:
    text: str
    file: str
    line: int


_TOK = re.compile(r"""\s*(?:
    (?P<str>'(?:[^']|'')*'|"(?:[^"]|"")*")
  | (?P<num>[0-9][0-9A-Za-z_]*)
  | (?P<id>[A-Za-z_@?$.][\w@?$]*)
  | (?P<op><=|>=|<>|==|!=|<<|>>|[-+*/()\[\],:<>=!&|^~%])
)""", re.X)


@dataclass
class Tok:
    kind: str     # str | num | id | op
    text: str

    @property
    def low(self) -> str:
        return self.text.lower()


def tokenize(s: str) -> list[Tok]:
    out: list[Tok] = []
    pos = 0
    s = s.rstrip()
    while pos < len(s):
        m = _TOK.match(s, pos)
        if not m or m.end() == pos:
            if s[pos:].strip() == "":
                break
            raise AsmError("E-SYNTAX", what=f"unexpected character '{s[pos:].strip()[0]}'")
        pos = m.end()
        kind = m.lastgroup
        out.append(Tok(kind, m.group(kind)))
    return out


def strip_comment(s: str) -> str:
    q = ""
    for i, ch in enumerate(s):
        if q:
            if ch == q:
                q = ""
        elif ch in "'\"":
            q = ch
        elif ch == ";":
            return s[:i]
    return s


def parse_number(t: str) -> int:
    s = t.lower().replace("_", "")
    try:
        if s.startswith("0x"):
            return int(s[2:], 16)
        if s.endswith("h"):
            return int(s[:-1], 16)
        if re.fullmatch(r"[01]+[by]", s):
            return int(s[:-1], 2)
        if re.fullmatch(r"[0-7]+[oq]", s):
            return int(s[:-1], 8)
        if re.fullmatch(r"[0-9]+d", s):
            return int(s[:-1], 10)
        if s.isdigit():
            return int(s, 10)
    except ValueError:
        pass
    raise AsmError("E-NUMBER", text=t)


def string_value(tok: Tok) -> str:
    q = tok.text[0]
    return tok.text[1:-1].replace(q + q, q)


def split_commas(toks: list[Tok]) -> list[list[Tok]]:
    out, cur, depth = [], [], 0
    for t in toks:
        if t.kind == "op" and t.text in "([":
            depth += 1
        elif t.kind == "op" and t.text in ")]":
            depth -= 1
        if t.kind == "op" and t.text == "," and depth == 0:
            out.append(cur)
            cur = []
            continue
        cur.append(t)
    if cur or out:
        out.append(cur)
    return out


def split_text_commas(s: str) -> list[str]:
    out, cur, depth, q = [], "", 0, ""
    for ch in s:
        if q:
            cur += ch
            if ch == q:
                q = ""
            continue
        if ch in "'\"":
            q = ch
        elif ch in "(<[":
            depth += 1
        elif ch in ")>]":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
            continue
        cur += ch
    if cur.strip() or out:
        out.append(cur.strip())
    return out


def to_cp437(s: str, warn=None) -> bytes:
    out = bytearray()
    for ch in s:
        try:
            out += ch.encode("cp437")
        except UnicodeEncodeError:
            out.append(0x3F)
            if warn is not None:
                warn(ch)
    return bytes(out)

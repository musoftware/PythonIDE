"""What each 68000 routine does with memory, hardware and registers, and so how routines talk to each other
(no Qt in here). Built on callgraph.parse; everything is read from the source text, nothing is guessed from the
game: names of variables and object fields come from the project's hints.json::

    "variables": {"FFFFC0": ["GameState", "state of the game"], ...},      24-bit RAM address (hex)
    "fields": {"20": "X", "24": "Y"}                                       offsets from an address register

The register inputs are an estimate: registers read before they are written, up to the first call.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import callgraph
from ..cpu.m68k_c import _split

_EQU = re.compile(r"^([A-Za-z_]\w*)\s+equ\s+\$([0-9A-F]+)")
_INS = re.compile(r"^\s+([a-z]+)(?:\.([bwls]))?(?:\s+([^;]*))?")
_ABS = re.compile(r"^\((\$[0-9A-F]+|[A-Za-z_]\w*)\)(?:\.[wl])?$")
_FIELD = re.compile(r"^\$([0-9A-F]+)\((a[0-6])\)$")
_REG = re.compile(r"\b([da][0-7])\b")
_READ_ONLY = ("cmp", "cmpi", "cmpa", "tst", "btst", "chk")
_WRITE_ONLY = ("move", "movea", "moveq", "clr", "lea", "st", "sf", "movep")
_SKIP = ("dc", "ds", "dcb", "org", "obj", "objend", "equ")


@dataclass
class Info:
    name: str
    reads: dict = field(default_factory=dict)        # RAM address -> times
    writes: dict = field(default_factory=dict)
    refs: set = field(default_factory=set)           # RAM addresses taken with lea / pea
    ports: set = field(default_factory=set)          # hardware port names
    fields: dict = field(default_factory=dict)       # object offset -> "r" | "w" | "rw"
    inputs: list = field(default_factory=list)       # registers probably passed in
    loops: bool = False
    table: bool = False                              # chooses what to run through a jump table
    instructions: int = 0
    end: int = 0                                     # last source line (1-based)


@dataclass
class Analysis:
    routines: dict                                   # callgraph.Routine
    info: dict                                       # name -> Info
    names: dict                                      # RAM address -> (name, note)
    field_names: dict                                # offset -> text
    lines: list

    def variable(self, address: int) -> str:
        return self.names.get(address, (f"${address:06X}", ""))[0]

    def users(self, address: int) -> tuple[list[str], list[str]]:
        """(routines that write the variable, routines that read it)."""
        return ([n for n, i in self.info.items() if address in i.writes],
                [n for n, i in self.info.items() if address in i.reads])

    def code(self, name: str, limit: int = 160) -> str:
        r = self.routines[name]
        return "\n".join(self.lines[r.line - 1:min(self.info[name].end, r.line - 1 + limit)])


def load_names(hints) -> tuple[dict, dict]:
    try:
        data = json.loads(Path(hints).read_text(encoding="utf-8"))
        names = {int(k, 16) & 0xFFFFFF: (v[0], v[1] if len(v) > 1 else "") if isinstance(v, list) else (v, "")
                 for k, v in (data.get("variables") or {}).items()}
        fields = {int(k, 16): str(v) for k, v in (data.get("fields") or {}).items()}
        return names, fields
    except (OSError, ValueError, TypeError, AttributeError, IndexError):
        return {}, {}


def _access(base: str, index: int, count: int) -> str:
    if base in _READ_ONLY:
        return "r"
    if base in ("lea", "pea") and index == 0:
        return "a"                                    # the address itself
    if index != count - 1:
        return "r"
    if base in _WRITE_ONLY:
        return "w"
    return "r" if base in ("pea", "jsr", "jmp") else "rw"


def analyze(text: str, names: dict | None = None, field_names: dict | None = None) -> Analysis:
    lines = text.splitlines()
    routines = callgraph.parse(text)
    equates = {}
    for line in lines:
        m = _EQU.match(line)
        if m:
            equates[m[1]] = int(m[2], 16)
    order = sorted(routines.values(), key=lambda r: r.line)
    info: dict[str, Info] = {}
    for k, r in enumerate(order):
        end = order[k + 1].line - 1 if k + 1 < len(order) else len(lines)
        while end > r.line and (lines[end - 1].startswith(";") or not lines[end - 1].strip()):
            end -= 1
        i = info[r.name] = Info(r.name, end=end)
        written: set[str] = set()
        called = False
        for line in lines[r.line:end]:
            m = _INS.match(line.split(";", 1)[0])
            if not m or m[1] in _SKIP:
                continue
            base, operand = m[1], (m[3] or "").strip()
            i.instructions += 1
            i.loops = i.loops or base.startswith("db")
            i.table = i.table or (base in ("jsr", "jmp") and "(pc,d" in operand)
            if base in ("jsr", "bsr"):
                called = True
            if base in ("jsr", "jmp", "bsr", "bra"):
                continue
            ops = _split(operand)
            for n, op in enumerate(ops):
                how = _access(base, n, len(ops))
                absolute, indexed = _ABS.match(op), _FIELD.match(op)
                if absolute:
                    symbol = absolute[1]
                    value = int(symbol[1:], 16) if symbol.startswith("$") else equates.get(symbol)
                    if value is not None:
                        address = value & 0xFFFFFF
                        if address >= 0xFF0000 and not symbol.startswith("RAMJMP"):
                            if how == "a":
                                i.refs.add(address)
                            if "r" in how:
                                i.reads[address] = i.reads.get(address, 0) + 1
                            if "w" in how:
                                i.writes[address] = i.writes.get(address, 0) + 1
                        elif 0xA00000 <= address < 0xC00020:
                            i.ports.add(symbol)
                elif indexed and how != "a":
                    offset = int(indexed[1], 16)
                    old = i.fields.get(offset, "")
                    i.fields[offset] = "".join(c for c in "rw" if c in old + how)
                if not called and base != "movem":
                    bare = _REG.fullmatch(op)
                    used = [] if bare and how == "w" else _REG.findall(op)
                    for reg in used:
                        if reg != "a7" and reg not in written and reg not in i.inputs:
                            i.inputs.append(reg)
                    if bare and "w" in how:
                        written.add(op)
    return Analysis(routines, info, names or {}, field_names or {}, lines)


def kind(a: Analysis, name: str) -> str:
    """The main job of a routine, for colouring: video / input / sound / objects / dispatch / memory / logic."""
    i = a.info[name]
    ports = " ".join(i.ports)
    if "VDP" in ports:
        return "video"
    if "IO_" in ports or any("Button" in a.variable(v) for v in i.reads):
        return "input"
    if any(p in ports for p in ("YM2612", "PSG", "Z80")):
        return "sound"
    if i.table:
        return "dispatch"
    if i.fields:
        return "objects"
    if i.writes or i.reads:
        return "memory"
    return "logic"


KIND_TEXT = {"video": "يرسم (شريحة الفيديو)", "input": "يقرأ يد التحكم", "sound": "صوت",
             "dispatch": "يختار روتين من جدول", "objects": "يتعامل مع كائنات", "memory": "يعالج متغيرات",
             "logic": "حسابات / استدعاءات"}


def describe(a: Analysis, name: str) -> list[str]:
    """Arabic sentences about *name*, every one taken from its code."""
    r, i = a.routines[name], a.info[name]

    def several(values):
        shown = [a.variable(v) for v in sorted(values)]
        return "، ".join(shown[:8]) + (f" و{len(shown) - 8} غيرها" if len(shown) > 8 else "")
    out = [f"النوع: {KIND_TEXT[kind(a, name)]} - {i.instructions} تعليمة."]
    if i.inputs:
        out.append(f"بياخد غالباً من اللي ناداه: {', '.join(i.inputs)}.")
    if i.reads:
        out.append(f"بيقرأ: {several(i.reads)}.")
    if i.writes:
        out.append(f"بيغيّر: {several(i.writes)}.")
    if i.refs:
        out.append(f"بيشاور على أماكن في الذاكرة (جداول / مخازن): {several(i.refs)}.")
    if i.fields:
        parts = [f"{a.field_names.get(o, f'+${o:02X}')} ({'قراءة وتعديل' if v == 'rw' else 'تعديل' if v == 'w' else 'قراءة'})"
                 for o, v in sorted(i.fields.items())]
        out.append(f"خانات الكائن: {'، '.join(parts[:10])}.")
    if i.ports:
        out.append(f"بيكلّم الأجهزة: {', '.join(sorted(i.ports))}.")
    if i.loops:
        out.append("فيه حلقة تكرار (dbf).")
    if i.table:
        out.append("بيختار اللي هيتنفذ من جدول قفزات حسب رقم.")
    if r.calls:
        out.append(f"بينادي {len(r.calls)} روتين.")
    talks: dict[str, list[str]] = {}
    for v in i.writes:
        for other in a.users(v)[1]:
            if other != name:
                talks.setdefault(other, []).append(a.variable(v))
    if talks:
        top = sorted(talks.items(), key=lambda kv: -len(kv[1]))[:6]
        out.append("بيوصّل معلومات لـ: " + "، ".join(f"{o} (عن طريق {', '.join(v[:3])})" for o, v in top) + ".")
    return out


def question(a: Analysis, name: str) -> str:
    """A question about *name* for the AI chat: the code plus what the analysis found."""
    facts = "\n".join(f"- {s}" for s in describe(a, name))
    return (f"اشرح الروتين {name} من لعبة Mega Drive (معالج 68000) بالعربي ببساطة: بيعمل إيه، وإيه المدخلات "
            f"والمخرجات، وبيتواصل مع باقي الكود إزاي، واقترح اسم مناسب للمتغيرات اللي مالهاش اسم. وضّح اللي "
            f"مش متأكد منه.\n\nنتيجة التحليل الآلي:\n{facts}\n\n```asm\n{a.code(name)}\n```")

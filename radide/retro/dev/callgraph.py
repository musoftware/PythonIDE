"""Who calls whom in a 68000 source (asm68k syntax, as RAD IDE writes it) - no Qt in here.

Routines are the labels that are called (``jsr`` / ``bsr``), the entries of a ``bra`` table behind
``jsr Table(pc,dN.w)`` and every label the user (or hints.json) gave a real name. Calls through a RAM jump table
(``RAMJMP_x equ ... ; RAM jump table slot -> Routine``) go to the routine behind the slot.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_LABEL = re.compile(r"^([A-Za-z_]\w*):")
_SLOT = re.compile(r"^(RAMJMP_\w+)\s+equ\s.*slot -> (\w+)")
_AUTO = re.compile(r"^(?:B\d+_)?L[0-9A-F]{4,6}(?:_\d+)?$")
_FLOW = re.compile(r"^\s+(jsr|bsr|bra|jmp|db\w\w?|b(?:hi|ls|cc|cs|ne|eq|vc|vs|pl|mi|ge|lt|gt|le))(?:\.[swl])?\s+([^;]+)")
_ADDRESS = re.compile(r";\s*([0-9A-F]{6})\b")
_END = re.compile(r"^\s+(rts|rte|rtr|bra|jmp)\b")


@dataclass
class Routine:
    name: str
    line: int                                   # 1-based line of the label
    comment: str = ""
    address: str = ""
    calls: dict = field(default_factory=dict)   # routine name -> "call" | "jump" | "next"


def _target(operand: str) -> tuple[str, bool]:
    """(label, through a pc-relative table) of a jump operand; "" when it is a register or a number."""
    text = operand.split(",d", 1)[0] if "(pc" not in operand else operand
    last = text.split(",")[-1].strip() if "(pc" not in text else text.strip()
    m = re.match(r"^\(([A-Za-z_]\w*)\)(?:\.[wl])?$", last) or re.match(r"^([A-Za-z_]\w*)(\(pc[^)]*\))?$", last)
    if not m:
        return "", False
    return m[1], "(pc," in last


def parse(text: str) -> dict[str, Routine]:
    lines = text.splitlines()
    labels: dict[str, int] = {}
    slots: dict[str, str] = {}
    for i, line in enumerate(lines):
        m = _LABEL.match(line)
        if m:
            labels.setdefault(m[1], i)
        m = _SLOT.match(line)
        if m:
            slots[m[1]] = m[2]
    wanted = {n for n in labels if not _AUTO.match(n)}
    tables: set[str] = set()
    for line in lines:
        m = _FLOW.match(line)
        if m:
            target, indexed = _target(m[2].strip())
            target = slots.get(target, target)
            if m[1] in ("jsr", "bsr") and target in labels:
                wanted.add(target)
            if indexed and target in labels:
                tables.add(target)
                wanted.add(target)
    for table in tables:
        for line in lines[labels[table] + 1:]:
            m = _FLOW.match(line)
            if not m or m[1] != "bra":
                break
            target = _target(m[2].strip())[0]
            if target in labels:
                wanted.add(target)
    order = sorted((labels[n], n) for n in wanted)
    routines: dict[str, Routine] = {}
    for index, (start, name) in enumerate(order):
        end = order[index + 1][0] if index + 1 < len(order) else len(lines)
        comment, k = [], start - 1
        while k >= 0 and (lines[k].startswith(";") or _LABEL.match(lines[k])):
            if lines[k].startswith(";") and not lines[k].startswith("; ===="):
                comment.insert(0, lines[k].lstrip("; "))
            k -= 1
        r = routines[name] = Routine(name, start + 1, " ".join(comment))
        last_code = ""
        for line in lines[start + 1:end]:
            if not line[:1].isspace():
                continue
            if not r.address:
                m = _ADDRESS.search(line)
                r.address = m[1] if m else ""
            code = line.split(";", 1)[0]
            if code.strip() and not code.lstrip().startswith(("dc.", "obj", "objend", "org")):
                last_code = code
            m = _FLOW.match(code)
            if not m:
                continue
            target = _target(m[2].strip())[0]
            target = slots.get(target, target)
            if target in wanted and target != name:
                kind = "call" if m[1] in ("jsr", "bsr") else "jump"
                if r.calls.get(target) != "call":
                    r.calls[target] = kind
        if last_code and not _END.match(last_code) and index + 1 < len(order):
            r.calls.setdefault(order[index + 1][1], "next")
    return routines


def callers(routines: dict[str, Routine]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {n: [] for n in routines}
    for r in routines.values():
        for target in r.calls:
            out[target].append(r.name)
    return out


def neighbourhood(routines: dict[str, Routine], root: str, depth: int = 2, limit: int = 40):
    """Columns around *root* -> ({column: [names]}, {column: names left out}); column -1 = callers,
    0 = root, 1.. = what it calls, level by level."""
    columns = {0: [root]}
    hidden: dict[int, int] = {}
    up = callers(routines)[root]
    seen = {root}
    if up:
        columns[-1] = up[:limit]
        hidden[-1] = max(0, len(up) - limit)
        seen |= set(columns[-1])
    front = [root]
    for level in range(1, depth + 1):
        found = []
        for name in front:
            for target in routines[name].calls:
                if target not in seen:
                    seen.add(target)
                    found.append(target)
        if not found:
            break
        columns[level] = found[:limit]
        hidden[level] = max(0, len(found) - limit)
        front = columns[level]
    return columns, hidden

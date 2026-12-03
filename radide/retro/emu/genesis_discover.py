"""Find out how a Mega Drive game works, automatically (no Qt in here).

Two kinds of evidence, nothing about any particular game:

* **patterns in the source**: the main loop that picks a routine by a state variable
  (``move.w (S).w,d0 / andi / jsr table(pc,d0.w)``), a counter that is raised, compared with a limit and followed
  by a new state (the level number and the "load the next level" state);
* **experiments** on the running program (radide/retro/emu/genesis.py is deterministic, so a run can be repeated
  with other buttons): which bytes mirror the pad, which word counts pictures, which word moves with right / left
  (the player), which state means "playing", and whether writing the level counter really loads another level.

``discover(rom, source)`` -> ``Found``; ``save(found, folder)`` adds the names to ``hints.json`` and writes
``capture.json`` (existing names and an existing capture.json are kept). What a pattern or an experiment does not
show is not reported. Level data formats and the purpose of other routines are not found this way.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..dev import callgraph, codeinfo
from .genesis import Machine

RAM = 0xFF0000
FIRST_PRESS, EVERY, MAX_PRESSES, SETTLE = 450, 180, 8, 150
BITS = {"up": 0x01, "down": 0x02, "left": 0x04, "right": 0x08, "b": 0x10, "c": 0x20, "a": 0x40}
_VAR = r"\((\$[0-9A-F]+|[A-Za-z_]\w*)\)(?:\.[wl])?"


@dataclass
class Found:
    variables: dict = field(default_factory=dict)    # 24-bit address -> (name, note)
    labels: dict = field(default_factory=dict)       # code address -> name
    capture: dict = field(default_factory=dict)      # capture.json, when the levels can be loaded
    notes: list = field(default_factory=list)        # what was / was not found, in order

    def summary(self) -> str:
        return "\n".join(self.notes)


# ------------------------------------------------------------------ the source
def _address(symbol: str, equates: dict) -> int | None:
    value = int(symbol[1:], 16) if symbol.startswith("$") else equates.get(symbol)
    if value is None or value & 0xFFFFFF < RAM:
        return None
    return value & 0xFFFFFF


def patterns(a: codeinfo.Analysis) -> dict:
    """``{"loops": [(state, routine, table)], "levels": [(counter, limit, load state, routine)]}``."""
    lines = [line.split(";", 1)[0].strip() for line in a.lines]
    equates = {m[1]: int(m[2], 16) for m in (codeinfo._EQU.match(x) for x in a.lines) if m}
    starts = sorted((r.line - 1, r.name) for r in a.routines.values())

    def routine(i: int) -> str:
        return next((n for at, n in reversed(starts) if at <= i), "")

    def above(i: int) -> tuple[str, int | None]:
        """(label, its address) right above line *i*."""
        for j in range(i, -1, -1):
            m = callgraph._LABEL.match(a.lines[j])
            if m:
                at = next((x for x in (callgraph._ADDRESS.search(t) for t in a.lines[j + 1:j + 4]) if x), None)
                return m[1], int(at[1], 16) if at else None
        return "", None
    loops, levels = [], []
    for i, line in enumerate(lines):
        m = re.fullmatch(r"move\.w " + _VAR + r",d0", line)
        if m:
            window = lines[i + 1:i + 5]
            jump = next((re.fullmatch(r"jsr (\w+)\(pc,d0\.w\)", x) for x in window if x.startswith("jsr ")), None)
            state = _address(m[1], equates)
            if jump and state is not None and any(x.startswith("and") for x in window):
                name, address = above(i)
                body = lines[i:i + 12]
                loops.append((state, (name, address), jump[1], f"bra.s {name}" in body or f"bra.w {name}" in body))
        m = re.fullmatch(r"addq\.w #1," + _VAR, line)
        if m:
            counter = _address(m[1], equates)
            if counter is None:
                continue
            window = lines[i + 1:i + 9]
            limit = next((c for c in (re.fullmatch(r"cmpi?\.w #\$([0-9A-F]+)," + _VAR, x) for x in window)
                          if c and _address(c[2], equates) == counter), None)
            load = next((c for c in (re.fullmatch(r"move\.w #\$([0-9A-F]+)," + _VAR, x) for x in window)
                         if c and _address(c[2], equates) != counter), None)
            if limit and load and 2 <= int(limit[1], 16) <= 200:
                levels.append((counter, int(limit[1], 16), (_address(load[2], equates), int(load[1], 16)),
                               routine(i)))
    loops.sort(key=lambda x: not x[3])                      # a loop that jumps back to itself first
    return {"loops": [x[:3] for x in loops], "levels": levels}


def _table_entry(a: codeinfo.Analysis, table: str, value: int) -> str:
    """The routine a ``bra.w`` table calls for state *value* (4 bytes per entry)."""
    r = a.routines.get(table)
    if r is None or value % 4:
        return ""
    entries = [m[1] for m in (re.match(r"\s+bra\.w (\w+)", x) for x in a.lines[r.line:a.info[table].end]) if m]
    return entries[value // 4] if value // 4 < len(entries) else ""


# ------------------------------------------------------------------ experiments
def _boot(rom: bytes, presses: int) -> Machine:
    """A machine after *presses* presses of Start (the same every time)."""
    m = Machine(rom)
    times = [FIRST_PRESS + EVERY * k for k in range(presses)]
    for f in range((times[-1] if times else FIRST_PRESS) + SETTLE):
        m.pressed = {"start"} if any(t <= f < t + 8 for t in times) else set()
        m.frame()
    m.pressed = set()
    return m


def _run(m: Machine, frames: int, pressed=()) -> bytes:
    m.pressed = set(pressed)
    for _ in range(frames):
        m.frame()
    return bytes(m.mem.r_block(RAM, 0x10000))


def _word(ram: bytes, at: int) -> int:
    return (ram[at] << 8) | ram[at + 1]


def find_player(rom: bytes, report) -> tuple[int, int] | None:
    """(presses of Start that reach the game, address of the word that follows right / left)."""
    for presses in range(1, MAX_PRESSES + 1):
        report(presses, MAX_PRESSES, "Looking for the game itself")
        m = _boot(rom, presses)
        start = _run(m, 2)
        right = _run(m, 30, ["right"])
        rested = _run(m, 20)
        left = _run(m, 30, ["left"])
        idle = _run(_boot(rom, presses), 52)
        found = [i for i in range(0, 0xFFFE, 2)
                 if 16 <= _word(start, i) < 2048 and 8 <= _word(right, i) - _word(start, i) <= 200
                 and _word(left, i) <= _word(rested, i) - 8 and _word(idle, i) == _word(start, i)]
        if found:
            return presses, RAM + found[0]
    return None


def find_pad(rom: bytes, presses: int) -> tuple[int | None, int | None]:
    """(byte that holds the pressed buttons, byte that holds the newly pressed ones)."""
    m = _boot(rom, presses)
    quiet = _run(m, 4)
    held, first = [], []
    runs = {}
    for name in ("right", "left", "a"):
        m = _boot(rom, presses)
        _run(m, 4)
        early = [_run(m, 1, [name]) for _ in range(3)]
        runs[name] = (early, _run(m, 12, [name]))
    for i in range(0x10000):
        if quiet[i]:
            continue
        if all(runs[n][1][i] == BITS[n] for n in runs):
            held.append(RAM + i)
        elif all(any(r[i] == BITS[n] for r in runs[n][0]) and not runs[n][1][i] for n in runs):
            first.append(RAM + i)
    return (held[0] if held else None), (first[0] if first else None)


def find_counter(rom: bytes, presses: int, prefer: set) -> int | None:
    m = _boot(rom, presses)
    a, b, c = _run(m, 1), _run(m, 10), _run(m, 17)
    found = [i for i in range(0, 0xFFFE, 2)
             if (_word(b, i) - _word(a, i)) & 0xFFFF == 10 and (_word(c, i) - _word(b, i)) & 0xFFFF == 17]
    found.sort(key=lambda i: (RAM + i not in prefer, i))
    return RAM + found[0] if found else None


def try_level(rom: bytes, presses: int, counter: int, state: int, load: int, playing: int, number: int):
    """The picture after loading level *number*, or None when the game does not get back to playing."""
    m = _boot(rom, presses)
    m.mem.w16(counter, number)
    m.mem.w16(state, load)
    _run(m, 100)
    for _ in range(8):
        if m.mem.r16(state) == playing:
            break
        for k in range(120):
            m.pressed = {"start"} if k < 6 else set()
            m.frame()
            if m.mem.r16(state) == playing:
                break
    if m.mem.r16(state) != playing:
        return None
    _run(m, 90)
    return m.screen()


PLAY_SCRIPTS = (("start", "c"), ("start", "a", "right", "b"), ("start", "down", "c", "left", "up"))
EXECUTED = "executed.json"


def executed(rom, frames: int = 3600, progress=None) -> list[int]:
    """Addresses of the instructions the program really ran while it was played with a few button scripts:
    code that no static tracing reaches (calls through tables and registers)."""
    data = Path(rom).read_bytes()
    report = progress or (lambda *_a: None)
    seen: set[int] = set()
    add = seen.add
    for n, script in enumerate(PLAY_SCRIPTS):
        m = Machine(data)
        m.cpu.set_instr_hook_callback(add)
        for f in range(frames):
            if not f % 120:
                report(n * frames + f, len(PLAY_SCRIPTS) * frames, "Recording the code that runs")
            held = set()
            if f > 200:
                slot = f // 90
                name = script[slot % len(script)]
                if f % 90 < (8 if name == "start" else 60):
                    held = {name}
            m.pressed = held
            m.frame()
    return sorted(a & 0xFFFFFF for a in seen if not a & 1)


def record(rom, folder, progress=None) -> int:
    """Write the executed addresses to <folder>/executed.json (the disassembler reads it) -> how many."""
    found = executed(rom, progress=progress)
    Path(folder, EXECUTED).write_text(json.dumps([f"{a:X}" for a in found]), encoding="utf-8")
    return len(found)


def discover(rom, source, progress=None) -> Found:
    """``progress(done, total, text)`` may raise to cancel."""
    data = Path(rom).read_bytes()
    report = progress or (lambda *_a: None)
    a = codeinfo.analyze(Path(source).read_text(encoding="utf-8", errors="replace"))
    out = Found()
    seen = patterns(a)

    def variable(address, name, note, why):
        out.variables[address] = (name, note)
        out.notes.append(f"{name} = ${address:06X}  ({why})")

    def label_at(old, address, new):
        if address is not None and re.match(r"^(?:B\d+_)?L[0-9A-F]{4,6}", old):      # never over a user's name
            out.labels[address] = new
            out.notes.append(f"{new} = ${address:06X}")

    def label(routine_name, new):
        r = a.routines.get(routine_name)
        if r is not None and r.address:
            label_at(routine_name, int(r.address, 16), new)

    state = table = None
    if seen["loops"]:
        asked = {target for _c, _l, (target, _v), _r in seen["levels"]}   # the loop a level counter talks to
        state, loop, table = next((x for x in seen["loops"] if x[0] in asked), seen["loops"][0])
        variable(state, "GameState", "حالة اللعبة", "the main loop picks its routine with it")
        label_at(*loop, "MainLoop")
        label(table, "StateTable")
    else:
        out.notes.append("no state-driven main loop was recognised")
    player = find_player(data, report)
    if player is None:
        out.notes.append("no word followed right / left: the player and the playing state stay unknown")
        return out
    presses, x = player
    variable(x, "PlayerX", "مكان اللاعب الأفقي (من التجربة)", "it follows right and left")
    report(0, 0, "Experiments with the buttons")
    held, new = find_pad(data, presses)
    if held:
        variable(held, "ButtonsHeld", "الأزرار الممسوكة", "it mirrors the pad")
    if new:
        variable(new, "ButtonsNew", "الأزرار اللي لسه متضغطة", "it holds a button for one picture")
    used = Counter()
    for info in a.info.values():
        used.update(info.writes)
    counter = find_counter(data, presses, set(used))
    if counter:
        variable(counter, "FrameCounter", "عداد اللفات", "it grows by one every picture")
    if state is None:
        return out
    playing = _boot(data, presses).mem.r16(state)
    label(_table_entry(a, table, playing), "StatePlaying")
    out.notes.append(f"playing state = ${playing:X}")
    for level, limit, (target, load), routine_name in seen["levels"]:
        if target != state:
            continue
        report(0, 0, "Trying to load another level")
        current = _boot(data, presses).mem.r16(level)
        if not 0 <= current <= limit:
            continue
        one = try_level(data, presses, level, state, load, playing, max(current, 1))
        two = try_level(data, presses, level, state, load, playing, max(current, 1) + 1)
        if one is None or two is None or one.tobytes() == two.tobytes():
            continue
        variable(level, "LevelNumber", f"رقم المرحلة 1 - {limit}", "writing it loads another level")
        label(routine_name, "AdvanceLevel")
        label(_table_entry(a, table, load), "StateNextLevel")
        times = [FIRST_PRESS + EVERY * k for k in range(presses)]
        out.capture = {"warmup": [[t, "start"] for t in times], "frames": times[-1] + SETTLE,
                       "level": {"address": f"{level:06X}", "first": 1, "last": limit, "state": f"{state:06X}",
                                 "load": f"{load:X}", "playing": f"{playing:X}", "button": "start"}}
        out.notes.append(f"levels 1 - {limit} can be loaded (state ${load:X} = next level)")
        break
    else:
        out.notes.append("no level counter was confirmed")
    return out


def save(found: Found, folder) -> bool:
    """Add what was found to the project's hints.json / capture.json; True when new routine names were added."""
    folder = Path(folder)
    hints = folder / "hints.json"
    try:
        d = json.loads(hints.read_text(encoding="utf-8")) if hints.is_file() else {}
    except ValueError as e:
        raise ValueError(f"hints.json: {e}") from e
    variables = d.setdefault("variables", {})
    known = {int(k, 16) & 0xFFFFFF for k in variables}
    for address, (name, note) in found.variables.items():
        if address not in known:
            variables[f"{address:06X}"] = [name, note]
    labels = d.setdefault("labels", {})
    named = {int(k, 16) for k in labels if ":" not in k}
    new = False
    for address, name in found.labels.items():
        if address not in named and name not in labels.values():
            labels[f"{address:X}"] = name
            new = True
    hints.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    capture = folder / "capture.json"
    if found.capture and not capture.is_file():
        capture.write_text(json.dumps(found.capture, indent=1), encoding="utf-8")
    return new


__all__ = ["Found", "discover", "patterns", "save", "callgraph"]

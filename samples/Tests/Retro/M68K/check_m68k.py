"""68000 disassembler - pure tests (no Qt): hand-assembled bytes, every opcode against capstone (skipped when
capstone is missing), tracing and the listing of a synthetic Mega Drive ROM written here (no commercial ROM).

    python samples/Tests/Retro/M68K/check_m68k.py          (exit code = failures)
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from radide.retro.cpu import m68k, romfmt  # noqa: E402
from radide.retro.dev.fromrom import write_listing  # noqa: E402

FAILS: list[str] = []


def check(name, cond, detail=""):
    if not cond:
        FAILS.append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  [{str(detail)[:400]}]"))


def text(hexbytes: str, addr: int = 0x1000):
    ins = m68k.decode(bytes.fromhex(hexbytes), 0, addr)
    if ins is None:
        return None
    t = ins.operand
    for mark, v in (("{t}", ins.target), ("{u}", ins.target2)):
        if v is not None:
            t = t.replace(mark, f"${v:X}")
    return f"{ins.mnemonic} {t}".strip(), ins.size


CASES = [
    ("4E71", "nop"), ("4E75", "rts"), ("70FF", "moveq #-$1,d0"), ("303C1234", "move.w #$1234,d0"),
    ("2F00", "move.l d0,-(sp)"), ("207C00FF0000", "movea.l #$FF0000,a0"),
    ("33FC800400C00004", "move.w #$8004,($C00004).l"), ("31C08000", "move.w d0,($FFFF8000).w"),
    ("23F90000020000FF0000", "move.l ($200).l,($FF0000).l"), ("41FA0010", "lea $1012(pc),a0"),
    ("303B0006", "move.w $1008(pc,d0.w),d0"), ("48E7FFFE", "movem.l d0-d7/a0-a6,-(sp)"),
    ("4CDF7FFF", "movem.l (sp)+,d0-d7/a0-a6"), ("60FE", "bra.s $1000"), ("61000100", "bsr.w $1102"),
    ("51C8FFFE", "dbf d0,$1000"), ("4EB900000200", "jsr ($200).l"), ("4ED0", "jmp (a0)"),
    ("5240", "addq.w #1,d0"), ("0C4000FF", "cmpi.w #$FF,d0"), ("08390000 00A10001", "btst.b #0,($A10001).l"),
    ("E348", "lsl.w #1,d0"), ("E0D0", "asr.w (a0)"), ("C141", "exg d0,d1"), ("D381", "addx.l d1,d1"),
    ("B308", "cmpm.b (a0)+,(a1)+"), ("46FC2700", "move.w #$2700,sr"), ("007C0700", "ori.w #$700,sr"),
    ("4E56FFF8", "link a6,#-$8"), ("4A39 00A1000D", "tst.b ($A1000D).l"), ("0188 0004", "movep.w d0,$4(a0)"), ("01C80004", "movep.l d0,$4(a0)"),
]


def test_cases():
    for hexbytes, want in CASES:
        b = bytes.fromhex(hexbytes.replace(" ", ""))
        got = text(b.hex())
        check(f"{hexbytes} = {want}", got == (want, len(b)), got)
    check("odd address / illegal / truncated are rejected",
          text("4E71", 0x1001) is None and text("A000") is None and text("303C") is None and text("6001") is None)


def test_capstone():
    try:
        import capstone as cs
    except ImportError:
        print("SKIP every opcode against capstone (not installed)")
        return
    md = cs.Cs(cs.CS_ARCH_M68K, cs.CS_MODE_M68K_000)
    tail = bytes.fromhex("0004") * 6
    extra, sizes = [], []
    for op in range(65536):
        code = op.to_bytes(2, "big") + tail
        a = m68k.decode(code, 0, 0x1000)
        if a is None:
            continue
        c = next(md.disasm(code, 0x1000, 1), None)
        if c is None or c.mnemonic.startswith("dc."):
            extra.append(hex(op))
        elif c.size != a.size and not (a.mnemonic == "sbcd" or (a.mnemonic == "btst.b" and "#$4" in a.operand)):
            sizes.append((hex(op), a.mnemonic, a.size, c.size))     # (the two exceptions are capstone's bugs)
    check("no opcode decodes that capstone rejects", not extra, extra[:10])
    check("instruction sizes match capstone", not sizes, sizes[:10])


def test_ram_jump_table():
    rom = bytearray(synthetic_rom()[:0x200]) + bytearray(0x200)
    code = bytes.fromhex("41F900000280" "43F8FA70" "3018" "32FC4EF9" "4281" "3218" "22C1" "51C8FFF4"
                         "4EB8FA76" "60FE")
    rom[0x200:0x200 + len(code)] = code
    rom[0x220:0x222] = bytes.fromhex("4E73")
    rom[0x280:0x286] = bytes.fromhex("0001" "02A0" "02B0")            # two entries
    rom[0x2A0:0x2A2] = rom[0x2B0:0x2B2] = bytes.fromhex("4E75")
    work = Path(tempfile.mkdtemp(prefix="radide-m68k-jmp-"))
    src = work / "jmp.bin"
    src.write_bytes(bytes(rom))
    dis = write_listing(src, work / "jmp.lst")
    out = (work / "jmp.lst").read_text(encoding="utf-8")
    check("a jmp table built in RAM is traced", dis.ram_jumps == {0xFFFA70: 0x2A0, 0xFFFA76: 0x2B0}, dis.ram_jumps)
    check("calls through it are named", "jsr (RAMJMP_FFFA76).w" in out and "slot -> L0002B0" in out, out)


def test_video():
    """The video chip model alone (no 68000 core needed)."""
    from radide.retro.emu.genesis import Vdp
    v = Vdp(lambda a: 0x1111)
    for reg, value in ((1, 0x54), (2, 0x30), (4, 0x07), (5, 0x78), (12, 0x81), (15, 2), (16, 0x01), (13, 0x3F)):
        v.control(0x8000 | reg << 8 | value)

    def at(command, address):
        v.control((command & 3) << 14 | (address & 0x3FFF))
        v.control((command >> 2) << 4 | address >> 14)
    at(3, 2)
    v.write(0x000E)                                                   # colour 1 = red
    check("CRAM write", v.cram[1] == 0x000E and v.palette()[1] == (255, 0, 0), v.cram[:4])
    for reg, value in ((19, 16), (20, 0), (21, 0), (22, 0), (23, 0)):
        v.control(0x8000 | reg << 8 | value)
    at(0x21, 32)                                                      # DMA memory -> VRAM: tile 1
    check("DMA from memory", v.vram[32:64] == bytes([0x11]) * 32, v.vram[32:40])
    at(1, 0xC000)
    v.write(0x0001)                                                   # plane A, top left: tile 1
    img = v.screen()
    check("a tile of plane A is drawn", img.size == (320, 224) and img.getpixel((3, 3)) == (255, 0, 0)
          and img.getpixel((20, 3)) == (0, 0, 0), (img.size, img.getpixel((3, 3))))
    v.control(0x8F01)
    for reg, value in ((19, 64), (20, 0), (23, 0x80)):
        v.control(0x8000 | reg << 8 | value)
    at(0x21, 0x2000)
    v.write(0x2222)                                                   # DMA fill
    check("DMA fill", v.vram[0x2000:0x2040].count(0x22) >= 63, v.vram[0x2000:0x2010])


def test_extract():
    """The Mega Drive template, built and run: its green screen comes out (needs the optional parts)."""
    from radide.retro.dev import toolchain
    from radide.retro.emu import genesis
    if not genesis.available() or not toolchain.find("clownassembler_asm68k"):
        print("SKIP pictures of a running ROM (machine68k or clownassembler is not installed)")
        return
    from PIL import Image
    from radide.languages.retro_genesis import PLUGIN
    from radide.retro.dev.build import Builder
    from radide.retro.emu.genesis_extract import extract
    work = Path(tempfile.mkdtemp(prefix="radide-m68k-pic-"))
    PLUGIN.create_new_project(work / "p", "Green")
    b = Builder(work / "p", log=lambda _t: None)
    check("template builds", b.build(), b.diags)
    found = extract(b.out_path, work / "g", frames=120)
    shot = work / "g" / "screens" / "screen_01.png"
    check("a running ROM gives its screen", found["screens"] == 1 and
          Image.open(shot).getpixel((10, 10)) == (0, 255, 0), found)
    (work / "bad.json").write_text('{"level": {"address": "FF0000"}}', encoding="utf-8")
    try:
        extract(b.out_path, work / "g2", work / "bad.json", frames=20)
        message = ""
    except ValueError as e:
        message = str(e)
    check("a broken capture.json says what is missing", "capture.json" in message, message)


def test_callgraph():
    from radide.retro.dev import callgraph
    src = "\n".join(["RAMJMP_FFFA70 equ $FFFFFA70    ; RAM jump table slot -> Helper", "Reset:",
                     "        bsr.w Init                    ; 000200", "; the main loop", "MainLoop:",
                     "        jsr Table(pc,d0.w)            ; 000204", "        bra.s MainLoop",
                     "Table:", "        bra.w L000300", "        bra.w L000310", "Init:",
                     "        jsr (RAMJMP_FFFA70).w         ; 000220", "        rts", "Helper:", "        rts",
                     "L000300:", "        rts", "L000310:", "        moveq #$0,d0", "L000320:", "        rts",
                     "        bsr.s L000320"])
    r = callgraph.parse(src)
    check("graph: a call, a table and a RAM slot", r["Reset"].calls.get("Init") == "call"
          and r["Init"].calls == {"Helper": "call"} and set(r["Table"].calls) >= {"L000300", "L000310"},
          {n: x.calls for n, x in r.items()})
    check("graph: comment and falling into the next routine", r["MainLoop"].comment == "the main loop"
          and r["L000310"].calls == {"L000320": "next"} and r["Reset"].calls.get("MainLoop") == "next",
          (r["MainLoop"].comment, r["L000310"].calls))
    columns, _hidden = callgraph.neighbourhood(r, "Table", 2)
    check("graph: callers left, calls right", columns[-1] == ["MainLoop"] and "L000300" in columns[1], columns)


def test_codeinfo():
    from radide.retro.dev import codeinfo
    src = "\n".join(["VDP_DATA equ $C00000", "Reset:", "        move.w #$1,($FFFFE402).w", "        bsr.w Draw",
                     "        rts", "Draw:", "        move.w ($FFFFE402).w,d1", "        add.w d2,$20(a0)",
                     "        cmpi.w #$5,$24(a0)", "        move.w d1,(VDP_DATA).l", "        rts"])
    a = codeinfo.analyze(src, {0xFFE402: ("Level", "")}, {0x20: "X"})
    d = a.info["Draw"]
    check("analysis: reads, writes, hardware", 0xFFE402 in a.info["Reset"].writes and 0xFFE402 in d.reads
          and d.ports == {"VDP_DATA"} and codeinfo.kind(a, "Draw") == "video", (d.reads, d.ports))
    check("analysis: object fields and register inputs", d.fields == {0x20: "rw", 0x24: "r"}
          and d.inputs == ["d2", "a0"], (d.fields, d.inputs))
    check("analysis: who talks to whom", a.users(0xFFE402) == (["Reset"], ["Draw"])
          and any("Draw (عن طريق Level)" in s for s in codeinfo.describe(a, "Reset")), codeinfo.describe(a, "Reset"))
    check("analysis: the AI question carries the code", "```asm" in codeinfo.question(a, "Draw")
          and "$20(a0)" in codeinfo.question(a, "Draw"))


def test_discover_patterns():
    from radide.retro.dev import codeinfo
    from radide.retro.emu.genesis_discover import Found, patterns, save
    src = "\n".join(["Reset:", "        bsr.w Sub                     ; 000200", "L000204:",
                     "        move.w ($FFFFC000).w,d0       ; 000204", "        andi.w #$7C,d0",
                     "        jsr L000220(pc,d0.w)", "        bra.s L000204", "Sub:", "        rts",
                     "L000220:", "        bra.w L000230                 ; 000220", "L000230:",
                     "        addq.w #1,($FFFFC002).w       ; 000230", "        cmpi.w #$A,($FFFFC002).w",
                     "        beq.s L000230", "        move.w #$30,($FFFFC000).w", "        rts"])
    found = patterns(codeinfo.analyze(src))
    check("discover: the state loop", found["loops"] == [(0xFFC000, ("L000204", 0x204), "L000220")], found["loops"])
    check("discover: the level counter and the next-level state",
          [x[:3] for x in found["levels"]] == [(0xFFC002, 10, (0xFFC000, 0x30))], found["levels"])
    work = Path(tempfile.mkdtemp(prefix="radide-m68k-dis-"))
    (work / "hints.json").write_text('{"variables": {"FFC000": ["Mine", ""]}, "labels": {"204": "Loop"}}',
                                     encoding="utf-8")
    new = save(Found({0xFFC000: ("GameState", ""), 0xFFC002: ("LevelNumber", "")}, {0x204: "MainLoop"}), work)
    text = (work / "hints.json").read_text(encoding="utf-8")
    check("discover: the user's names are kept", not new and "Mine" in text and "Loop" in text
          and "LevelNumber" in text and "MainLoop" not in text, text)


def test_executed():
    from radide.retro.cpu.disasm import Hints
    work = Path(tempfile.mkdtemp(prefix="radide-m68k-run-"))
    (work / "executed.json").write_text('["240", "252"]', encoding="utf-8")
    h = Hints.load(work / "hints.json")
    check("executed.json adds code to the hints", h.code == [0x240, 0x252], h.code)
    from radide.retro.cpu import disasm
    seg = disasm.Segment("code", 0x1000, bytes.fromhex("4E75"), entries=[(0x1000, "")])
    d = disasm.analyze([seg], "68000", hints=Hints.from_dict({"labels": {"1000": "Mine"}}))
    check("a name from the hints wins over an unnamed entry", list(d.labels.values()) == ["Mine"], d.labels)


def test_project():
    """ROM -> project -> byte-identical rebuild and C that GCC accepts (needs clownassembler / GCC)."""
    import os
    import subprocess
    from radide.deploy.native.win32_c import find_tool
    from radide.retro.dev import toolchain
    from radide.retro.dev.fromrom import create_project
    if not toolchain.find("clownassembler_asm68k"):
        print("SKIP project round trip (clownassembler is not installed)")
        return
    work = Path(tempfile.mkdtemp(prefix="radide-m68k-prj-"))
    rom = bytearray(synthetic_rom()) + bytearray(0x400)
    # every encoding an assembler would write differently, then a copy-to-RAM loop
    code = bytes.fromhex("D07C0001" "B07C0002" "103CFF05" "0600FF01" "41F900000600" "43F900FF0000" "303C0003"
                         "22D8" "51C8FFFC" "4EF900FF0000")
    rom[4:8] = (0x240).to_bytes(4, "big")                           # reset
    rom[0x240:0x240 + len(code)] = code
    rom[0x220:0x222] = bytes.fromhex("4E73")
    rom[0x600:0x606] = bytes.fromhex("5240" "60FC" "4E75")
    (work / "t.bin").write_bytes(bytes(rom))
    res = create_project(work / "t.bin", work / "p", "T", log=lambda _t: None)
    asm = (work / "p" / "main.asm").read_text(encoding="utf-8")
    check("the project rebuilds the ROM byte for byte", res.build_ok and (res.identical or {}).get("same"),
          "\n".join(res.log))
    check("code copied to RAM is written with obj / objend", "obj $FF0000" in asm and "objend" in asm)
    gcc = find_tool("gcc")
    if gcc:
        env = dict(os.environ, PATH=str(Path(gcc).parent) + os.pathsep + os.environ.get("PATH", ""))
        r = subprocess.run([gcc, "-std=c89", "-fsyntax-only", "game.c"], cwd=work / "p", capture_output=True,
                           text=True, env=env)
        check("game.c is accepted by GCC as C89", r.returncode == 0, r.stderr)


def synthetic_rom() -> bytes:
    rom = bytearray(0x400)
    for i in range(1, 64):
        rom[i * 4:i * 4 + 4] = (0x200).to_bytes(4, "big")
    rom[0x78:0x7C] = (0x220).to_bytes(4, "big")                       # vertical blank
    rom[0x100:0x110] = b"SEGA MEGA DRIVE "
    code = bytes.fromhex("33FC800400C00004" "4EB900000230" "60FE")    # VDP write, jsr, loop
    rom[0x200:0x200 + len(code)] = code
    rom[0x220:0x222] = bytes.fromhex("4E73")
    rom[0x230:0x232] = bytes.fromhex("4E75")
    return bytes(rom)


def test_ram_code():
    rom = bytearray(synthetic_rom()[:0x200]) + bytearray(0x200)
    loader = bytes.fromhex("41F900000300" "43F900FF0000" "303C0007" "22D8" "51C8FFFC" "4EF900FF0000")
    rom[0x200:0x200 + len(loader)] = loader
    rom[0x220:0x222] = bytes.fromhex("4E73")
    # at $FF0000: jsr table(pc,d0.w) / rts, then two bra.w entries and their two routines
    moved = bytes.fromhex("4EBB0004" "4E75" "60000008" "60000006" "4E75" "4E75")
    rom[0x300:0x300 + len(moved)] = moved
    work = Path(tempfile.mkdtemp(prefix="radide-m68k-ram-"))
    src = work / "ram.bin"
    src.write_bytes(bytes(rom))
    dis = write_listing(src, work / "ram.lst")
    out = (work / "ram.lst").read_text(encoding="utf-8")
    check("a copy-to-RAM loop is followed", "RAM_FF0000 (file offset $000300)" in out and "see RAM_FF0000" in out,
          out)
    check("bra.w tables behind jsr d8(pc,Xn) are followed", out.count("bra.w") == 2, out)
    check("RAM code keeps the file offset", "000300  FF0000" in out and not dis.conflicts, out)


def test_rom():
    work = Path(tempfile.mkdtemp(prefix="radide-m68k-"))
    src = work / "synthetic.bin"
    src.write_bytes(synthetic_rom())
    img = romfmt.load(src)
    check("a SEGA header is detected as Mega Drive", img.system == "genesis" and img.cpu == "68000", img.system)
    dis = write_listing(src, work / "synthetic.lst")
    out = (work / "synthetic.lst").read_text(encoding="utf-8")
    check("code is traced from the vectors and calls", dis.stats()["instructions"] == 5, dis.stats())
    check("labels and VDP names", "Reset:" in out and "VBlankInterrupt:" in out and "(VDP_CTRL).l" in out
          and "jsr (L000230).l" in out, out[:1500])
    (work / "synthetic.hints.json").write_text('{"code": ["240"], "labels": {"240": "Extra"}}', encoding="utf-8")
    data = bytearray(synthetic_rom())
    data[0x240:0x242] = bytes.fromhex("4E75")
    src.write_bytes(bytes(data))
    write_listing(src, work / "synthetic.lst")
    check("hints add code", "Extra:\n000240  000240  4E 75" in (work / "synthetic.lst").read_text(encoding="utf-8"))

    def cancel(*_a):
        raise KeyboardInterrupt
    try:
        write_listing(src, work / "cancelled.lst", progress=cancel)
    except KeyboardInterrupt:
        pass
    check("cancel writes nothing", not (work / "cancelled.lst").exists())


if __name__ == "__main__":
    test_cases()
    test_capstone()
    test_rom()
    test_ram_code()
    test_ram_jump_table()
    test_project()
    test_video()
    test_callgraph()
    test_codeinfo()
    test_discover_patterns()
    test_executed()
    test_extract()
    print(f"{len(FAILS)} failure(s)")
    raise SystemExit(len(FAILS))

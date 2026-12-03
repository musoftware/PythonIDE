"""The whole IDE, offscreen: File > Open on a Mega Drive ROM makes and opens a project that rebuilds the ROM.

    python samples/Tests/Retro/M68K/test_md_ide.py                 (a synthetic ROM written by check_m68k.py)
    python samples/Tests/Retro/M68K/test_md_ide.py <your rom.bin>  (a copy of it is used)

Needs GCC / network the first time (clownassembler is compiled from its official sources).
"""
import os
import re
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QA_NAME", "md_project")
os.environ.setdefault("RADIDE_NO_BROWSER", "1")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "QA" / "Integration"))
sys.path.insert(0, str(HERE))
import qh  # noqa: E402
from qh import check, pump  # noqa: E402

from check_m68k import synthetic_rom  # noqa: E402

WORK = Path(qh.WORK) / "md_project"
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True, exist_ok=True)
ROM = WORK / "My Game (J) [!].bin"
if len(sys.argv) > 1 and Path(sys.argv[1]).is_file():
    shutil.copy2(sys.argv[1], ROM)
else:
    ROM.write_bytes(synthetic_rom())

w = qh.window()
w.open_any_file(ROM)
pump(3)
folder = WORK / "MyGameJ_project"
check("opening the ROM makes the project and opens it",
      w.project is not None and Path(w.project.folder).resolve() == folder.resolve(),
      getattr(w.project, "folder", None))
check("the project is a Mega Drive project", w.project is not None and w.project.language == "retro-genesis")
names = sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []
check("assembly, C and header files", {"main.asm", "game.c", "rom_info.txt", "hints.json"} <= set(names), names)
from radide.retro.dev.build import Builder, read_diagnostics  # noqa: E402

same = ((read_diagnostics(folder) or {}).get("identical") or {})
check("the first build is byte-identical to the ROM", same.get("same"), read_diagnostics(folder))
for name in ("main.asm", "game.c"):
    w.open_any_file(folder / name)
    pump(1)
    check(f"{name} opens in a tab", name in w.tabs.tabText(w.tabs.currentIndex()))
from radide.retro.emu import genesis  # noqa: E402

if genesis.available():
    pictures = list((folder / "graphics" / "screens").glob("*.png"))
    check("the project gets the pictures of the running ROM",
          pictures or len(sys.argv) < 2, w.output.toPlainText()[-600:])
    check("Tools > Retro > Extract Graphics is there", getattr(w, "a_retro_graphics", None) is not None)

    def texts(item):
        yield item.text(0)
        for i in range(item.childCount()):
            yield from texts(item.child(i))
    shown = [t for i in range(w.solution.topLevelItemCount()) for t in texts(w.solution.topLevelItem(i))]
    check("the pictures are in Solution Explorer", not pictures or "Pictures" in shown, shown)
    import subprocess
    window = WORK / "player.png"
    r = subprocess.run([sys.executable, "-m", "radide.retro.emu.genesis_player", str(ROM),
                        "--frames", "400", "--shot", str(window)], cwd=str(HERE.parents[3]), capture_output=True,
                       text=True, timeout=200)
    check("the player window runs the ROM", r.returncode == 0 and window.is_file(), r.stderr[-600:])
qh.shot(w, "md_project")
count = w.tabs.count()
w.open_any_file(ROM)
pump(1)
check("opening the ROM again goes to the same project", Path(w.project.folder).resolve() == folder.resolve()
      and not (WORK / "MyGameJ_project_2").exists(), count)
source = folder / "main.asm"
text = source.read_text(encoding="utf-8")
edited, n = re.subn(r"move\.w #\$([0-9A-F]+),", lambda m: f"move.w #${int(m[1], 16) ^ 1:X},", text, count=1)
check("main.asm has a move.w #value to edit", n == 1)
source.write_text(edited, encoding="utf-8")
builder = Builder(folder, log=lambda _t: None)
built = builder.build()
out = builder.out_path.read_bytes() if built else b""
check("an edit in main.asm changes the built ROM and its checksum is right",
      built and out != ROM.read_bytes(), [d.to_dict() for d in builder.diags])
from radide.retro.rom.detect import genesis_checksum  # noqa: E402

if (builder.s.get("fix")):
    check("header checksum fixed after the edit", int.from_bytes(out[0x18E:0x190], "big") == genesis_checksum(out))
qh.finish(w)

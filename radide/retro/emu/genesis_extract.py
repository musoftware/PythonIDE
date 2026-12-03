"""Pictures out of a Mega Drive ROM, by running it (radide/retro/emu/genesis.py, no Qt in here).

``extract(rom, out)`` plays the program for a while, pressing Start / C now and then, and writes

* ``screens/screen_NN.png``   every clearly different picture,
* ``tiles/tiles_NN.png``      the tiles in video memory when they changed, with their colours,
* ``palettes.png``            the colours of each of those moments (one row per palette line),
* ``levels/level_NN.png``     every level, when ``capture.json`` says how the game picks one.

``capture.json`` (in the project folder; addresses and values in hex)::

    {"warmup": [[450, "start"], [650, "start"]],        frames at which a button is pressed
     "frames": 700,                                      frames to run before the first level
     "level": {"address": "FFE402", "first": 1, "last": 40,
               "state": "FFFFC0", "load": "30", "playing": "14",     writing "load" into "state" (words)
               "button": "start"}}                       pressed until "state" reads "playing"

``python -m radide.retro.emu.genesis_extract <rom> <folder> [capture.json]`` does the same from a console.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .genesis import BUTTONS, Machine

PLAY_FRAMES = 2400
MAX_SCREENS = 60
MAX_SHEETS = 12
PRESS = 8                        # frames a button is held


def load_recipe(path) -> dict:
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"{p.name}: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{p.name}: an object is expected")
    return data


def _different(a, b, share: float) -> bool:
    if a.size != b.size:
        return True
    from PIL import ImageChops
    changed = sum(1 for v in ImageChops.difference(a, b).convert("L").getdata() if v)
    return changed > a.size[0] * a.size[1] * share


def _palette_picture(rows):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (16 * 16, max(1, len(rows)) * 68), (40, 40, 40))
    draw = ImageDraw.Draw(img)
    for n, pal in enumerate(rows):
        for i, rgb in enumerate(pal):
            x, y = (i % 16) * 16, n * 68 + (i // 16) * 16
            draw.rectangle([x, y, x + 15, y + 15], fill=rgb)
    return img


def _play(m: Machine, out: Path, frames: int, report) -> tuple[int, int]:
    (out / "screens").mkdir(parents=True, exist_ok=True)
    (out / "tiles").mkdir(exist_ok=True)
    screens: list = []
    palettes: list = []
    last_tiles = b""
    for f in range(frames):
        slot = f // 150
        m.pressed = {"start" if slot % 3 else "c"} if f > 200 and f % 150 < PRESS else set()
        m.frame()
        if f % 20 != 19:
            continue
        report(f, frames, "Playing the game")
        img = m.screen()
        if img.getbbox() is None or len(screens) >= MAX_SCREENS:
            continue
        if all(_different(img, old, 0.10) for old in screens):
            screens.append(img)
            img.save(out / "screens" / f"screen_{len(screens):02d}.png")
            tiles = bytes(m.vdp.vram[:0xA000])
            changed = sum(a != b for a, b in zip(tiles, last_tiles)) if last_tiles else len(tiles)
            if changed > 0x800 and len(palettes) < MAX_SHEETS:
                last_tiles = tiles
                palettes.append(m.vdp.palette())
                m.tile_sheet().save(out / "tiles" / f"tiles_{len(palettes):02d}.png")
    if palettes:
        _palette_picture(palettes).save(out / "palettes.png")
    return len(screens), len(palettes)


def _levels(rom: bytes, out: Path, recipe: dict, report) -> int:
    level = recipe.get("level")
    if not level:
        return 0
    try:
        address, state = int(level["address"], 16) & 0xFFFFFF, int(level["state"], 16) & 0xFFFFFF
        load, playing = int(level["load"], 16), int(level["playing"], 16)
        first, last = int(level["first"]), int(level["last"])
        warm = {int(f): str(b) for f, b in recipe.get("warmup", [])}
        frames = int(recipe.get("frames", 600))
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"capture.json: bad or missing value {e}") from e
    button = level.get("button", "start")
    if button not in BUTTONS or any(b not in BUTTONS for b in warm.values()):
        raise ValueError(f"capture.json: buttons are {', '.join(BUTTONS)}")
    m = Machine(rom)
    for f in range(frames):
        m.pressed = {b for at, b in warm.items() if at <= f < at + PRESS}
        m.frame()
    (out / "levels").mkdir(parents=True, exist_ok=True)

    def run(n: int, pressed=frozenset()) -> bool:
        for k in range(n):
            m.pressed = set(pressed) if k < PRESS - 2 else set()
            m.frame()
            if m.mem.r16(state) == playing:
                return True
        return False

    done = 0
    for number in range(first, last + 1):
        report(number - first, last - first + 1, "Loading the levels")
        m.mem.w16(address, number)
        m.mem.w16(state, load)
        m.pressed = set()
        for _ in range(100):                      # leave the old level and build the next screen
            m.frame()
        ready = m.mem.r16(state) == playing
        for _ in range(8):
            if ready:
                break
            ready = run(120, {button})
        if not ready:
            continue
        m.pressed = set()
        for _ in range(90):
            m.frame()
        m.screen().save(out / "levels" / f"level_{number:02d}.png")
        done += 1
    return done


def extract(rom, out, recipe=None, frames: int = PLAY_FRAMES, progress=None) -> dict:
    """Write the pictures of *rom* into *out*; ``progress(done, total, text)`` may raise to cancel."""
    data = Path(rom).read_bytes()
    out = Path(out)
    report = progress or (lambda *_a: None)
    recipe = load_recipe(recipe) if recipe else {}
    screens, sheets = _play(Machine(data), out, frames, report)
    levels = _levels(data, out, recipe, report)
    return {"screens": screens, "tile_sheets": sheets, "levels": levels}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2:
        print("usage: python -m radide.retro.emu.genesis_extract <rom> <folder> [capture.json]")
        return 2
    print(extract(argv[0], argv[1], argv[2] if len(argv) > 2 else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

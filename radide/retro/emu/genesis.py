"""Run a Mega Drive ROM far enough to read its pictures (no Qt in here).

The 68000 is machine68k (Musashi, optional: ``pip install machine68k``); this module adds what the pictures need:
the video chip (VRAM / CRAM / VSRAM, registers, the three kinds of DMA), the vertical and horizontal interrupts
and a three button pad. There is no sound and no Z80, and timing is only per scan line, so this is a **graphics
extractor**, not a player: ``Machine.frame()`` runs one picture, ``screen()`` draws it, ``tile_sheet()`` draws
every tile in video memory.
"""
from __future__ import annotations

import importlib

CYCLES_PER_LINE = 488
LINES = 262
VISIBLE = 224
BUTTONS = ("up", "down", "left", "right", "b", "c", "a", "start")


def available() -> bool:
    try:
        importlib.import_module("machine68k")
    except ImportError:
        return False
    return True


def colour(word: int) -> tuple[int, int, int]:
    """CRAM word %0000BBB0GGG0RRR0 -> RGB."""
    return tuple(((word >> shift) & 7) * 255 // 7 for shift in (1, 5, 9))    # type: ignore[return-value]


class Vdp:
    def __init__(self, read16):
        self.read16 = read16                      # 68000 memory, for DMA
        self.vram = bytearray(0x10000)
        self.cram = [0] * 64
        self.vsram = [0] * 40
        self.reg = [0] * 24
        self.code = self.address = 0
        self.pending = False
        self.fill = False
        self.vblank = False
        self.line = 0
        self.dma_bytes = 0
        self._rows: dict[int, tuple] = {}

    # ------------------------------------------------------------ ports
    def status(self) -> int:
        self.pending = False
        return 0x3400 | (0x0008 if self.vblank else 0) | (0x0080 if self.vblank else 0) | 0x0200

    def control(self, value: int) -> None:
        if not self.pending:
            if value & 0xC000 == 0x8000:          # register write
                index = (value >> 8) & 0x1F
                if index < 24:
                    self.reg[index] = value & 0xFF
                self.code = 0
                return
            self.code = (self.code & 0x3C) | (value >> 14)
            self.address = (self.address & 0xC000) | (value & 0x3FFF)
            self.pending = True
            return
        self.pending = False
        self.code = (self.code & 0x03) | ((value >> 2) & 0x3C)
        self.address = (self.address & 0x3FFF) | ((value & 3) << 14)
        if self.code & 0x20 and self.reg[1] & 0x10:
            kind = self.reg[23] >> 6
            if kind == 2:
                self.fill = True                  # starts with the next data write
            elif kind == 3:
                self._dma_copy()
            else:
                self._dma_memory()

    def write(self, value: int) -> None:
        self.pending = False
        self._store(value)
        if self.fill:
            self.fill = False
            high = value >> 8
            for _ in range(self._length()):
                self.vram[(self.address ^ 1) & 0xFFFF] = high
                self.address = (self.address + self.reg[15]) & 0xFFFF
            self._clear_length()

    def read(self) -> int:
        self.pending = False
        target, a = self.code & 0x0F, self.address
        if target == 0:
            value = (self.vram[a & 0xFFFE] << 8) | self.vram[(a & 0xFFFE) + 1]
        elif target == 8:
            value = self.cram[(a >> 1) & 63]
        else:
            value = self.vsram[((a >> 1) & 63) % 40]
        self.address = (a + self.reg[15]) & 0xFFFF
        return value

    def _store(self, value: int) -> None:
        target, a = self.code & 0x0F, self.address
        if target == 1:
            if a & 1:
                value = ((value & 0xFF) << 8) | (value >> 8)
            self.vram[a & 0xFFFE] = value >> 8
            self.vram[(a & 0xFFFE) + 1] = value & 0xFF
        elif target == 3:
            self.cram[(a >> 1) & 63] = value & 0x0EEE
        elif target == 5:
            self.vsram[((a >> 1) & 63) % 40] = value & 0x07FF
        self.address = (a + self.reg[15]) & 0xFFFF

    # ------------------------------------------------------------ DMA
    def _length(self) -> int:
        return (self.reg[19] | (self.reg[20] << 8)) or 0x10000

    def _clear_length(self) -> None:
        self.reg[19] = self.reg[20] = 0

    def _dma_memory(self) -> None:
        source = (self.reg[21] | (self.reg[22] << 8) | ((self.reg[23] & 0x7F) << 16)) << 1
        n = self._length()
        for i in range(n):
            self._store(self.read16((source & 0xFE0000) | ((source + 2 * i) & 0x01FFFF)))
        self.dma_bytes += 2 * n
        self._clear_length()

    def _dma_copy(self) -> None:
        source = self.reg[21] | (self.reg[22] << 8)
        for i in range(self._length()):
            self.vram[(self.address ^ 1) & 0xFFFF] = self.vram[((source + i) ^ 1) & 0xFFFF]
            self.address = (self.address + self.reg[15]) & 0xFFFF
        self._clear_length()

    # ------------------------------------------------------------ pictures
    @property
    def width(self) -> int:
        return 320 if self.reg[12] & 1 else 256

    def palette(self) -> list[tuple[int, int, int]]:
        return [colour(w) for w in self.cram]

    def _word(self, a: int) -> int:
        return (self.vram[a & 0xFFFF] << 8) | self.vram[(a + 1) & 0xFFFF]

    def _pixel(self, entry: int, x: int, y: int) -> int:
        """Colour number (0 = clear) + palette line * 16 of pixel (x, y) of the tile named by *entry*."""
        if entry & 0x0800:
            x = 7 - x
        if entry & 0x1000:
            y = 7 - y
        b = self.vram[((entry & 0x7FF) * 32 + y * 4 + x // 2) & 0xFFFF]
        v = b & 15 if x & 1 else b >> 4
        return v + ((entry >> 13) & 3) * 16 if v else 0

    def _row(self, entry: int, line: int) -> tuple:
        """The 8 colour numbers of one line of the tile named by *entry* (cached while a picture is drawn)."""
        key = ((entry & 0x7FFF) << 3) | line
        row = self._rows.get(key)
        if row is None:
            at = ((entry & 0x7FF) * 32 + (7 - line if entry & 0x1000 else line) * 4) & 0xFFFF
            high = ((entry >> 13) & 3) * 16
            px = []
            for b in self.vram[at:at + 4]:
                px.append((b >> 4) + high if b >> 4 else 0)
                px.append((b & 15) + high if b & 15 else 0)
            if entry & 0x0800:
                px.reverse()
            row = self._rows[key] = tuple(px)
        return row

    def _plane(self, base: int, which: int, y: int, out: list, priority: list) -> None:
        sizes = {0: 32, 1: 64, 2: 64, 3: 128}
        wide, high = sizes[self.reg[16] & 3], sizes[(self.reg[16] >> 4) & 3]
        table = (self.reg[13] & 0x3F) << 10
        mode = self.reg[11] & 3
        row = 0 if mode == 0 else (y & ~7) if mode == 2 else y
        hscroll = self._word(table + row * 4 + which * 2) & 0x3FF
        per_column = self.reg[11] & 4
        width = self.width
        x = 0
        while x < width:
            vscroll = self.vsram[((x // 16) * 2 + which) % 40] if per_column else self.vsram[which]
            px = (x - hscroll) % (wide * 8)
            py = (y + vscroll) % (high * 8)
            entry = self._word(base + ((py >> 3) * wide + (px >> 3)) * 2)
            skip = px & 7
            n = min(8 - skip, width - x, 16 - (x & 15) if per_column else 8)
            level = entry >> 15
            for i, v in enumerate(self._row(entry, py & 7)[skip:skip + n], x):
                if v and level >= priority[i]:
                    out[i] = v
                    priority[i] = level
            x += n

    def _sprites(self, y: int, out: list, priority: list) -> None:
        h40 = self.width == 320
        base = (self.reg[5] & (0x7E if h40 else 0x7F)) << 9
        drawn: set[int] = set()
        index = 0
        for _ in range(80 if h40 else 64):
            a = base + index * 8
            top = (self._word(a) & 0x3FF) - 128
            size, link = self.vram[(a + 2) & 0xFFFF], self.vram[(a + 3) & 0xFFFF] & 0x7F
            entry, left = self._word(a + 4), (self._word(a + 6) & 0x1FF) - 128
            wide, high = ((size >> 2) & 3) + 1, (size & 3) + 1
            if top <= y < top + high * 8:
                line = y - top
                if entry & 0x1000:
                    line = high * 8 - 1 - line
                for col in range(wide * 8):
                    x = left + col
                    if not 0 <= x < self.width or x in drawn:
                        continue
                    c = wide * 8 - 1 - col if entry & 0x0800 else col
                    tile = (entry & 0x7FF) + (c // 8) * high + line // 8
                    v = self._pixel((entry & 0x6000) | (tile & 0x7FF), c & 7, line & 7)
                    if v:
                        drawn.add(x)
                        if (entry >> 15) >= priority[x]:
                            out[x] = v
                            priority[x] = entry >> 15
            index = link
            if not index:
                break

    def screen(self):
        """The picture as a PIL image (window plane not drawn)."""
        from PIL import Image
        pal = self.palette()
        back = self.reg[7] & 63
        self._rows = {}
        img = Image.new("RGB", (self.width, VISIBLE), pal[back])
        if not self.reg[1] & 0x40:
            return img
        rows = []
        for y in range(VISIBLE):
            out, priority = [back] * self.width, [0] * self.width
            self._plane((self.reg[4] & 7) << 13, 1, y, out, priority)
            self._plane((self.reg[2] & 0x38) << 10, 0, y, out, priority)
            self._sprites(y, out, priority)
            rows += [pal[v] for v in out]
        img.putdata(rows)
        return img

    def used_tiles(self) -> list[int]:
        """Numbers of the tiles that are not one flat colour."""
        return [t for t in range(2048) if len(set(self.vram[t * 32:t * 32 + 32])) > 1]

    def tile_palettes(self) -> dict[int, int]:
        """tile number -> palette line it is shown with (from both planes and the sprites)."""
        sizes = {0: 32, 1: 64, 2: 64, 3: 128}
        cells = sizes[self.reg[16] & 3] * sizes[(self.reg[16] >> 4) & 3]
        out: dict[int, int] = {}
        for base in ((self.reg[2] & 0x38) << 10, (self.reg[4] & 7) << 13):
            for i in range(min(cells, 4096)):
                e = self._word(base + i * 2)
                out.setdefault(e & 0x7FF, (e >> 13) & 3)
        base = (self.reg[5] & 0x7F) << 9
        index = 0
        for _ in range(80):
            a = base + index * 8
            size, e = self.vram[(a + 2) & 0xFFFF], self._word(a + 4)
            for k in range((((size >> 2) & 3) + 1) * ((size & 3) + 1)):
                out[((e & 0x7FF) + k) & 0x7FF] = (e >> 13) & 3
            index = self.vram[(a + 3) & 0xFFFF] & 0x7F
            if not index:
                break
        return out

    def tile_sheet(self, columns: int = 32):
        """Every used tile in video memory, each with the palette the screen shows it with."""
        from PIL import Image
        tiles = self.used_tiles()
        lines = self.tile_palettes()
        pal = self.palette()
        img = Image.new("RGBA", (columns * 8, max(1, (len(tiles) + columns - 1) // columns) * 8), (0, 0, 0, 0))
        px = img.load()
        for n, t in enumerate(tiles):
            line = lines.get(t, 0)
            for y in range(8):
                for x in range(8):
                    v = self._pixel(t | (line << 13), x, y)
                    if v:
                        px[(n % columns) * 8 + x, (n // columns) * 8 + y] = pal[v] + (255,)
        return img


class Machine:
    def __init__(self, rom: bytes):
        import machine68k
        if len(rom) > 0x400000:
            raise ValueError("ROMs over 4 MB use bank switching, which is not emulated")
        self.m = machine68k.Machine(machine68k.CPUType.M68000, 16384)
        self.mem, self.cpu = self.m.mem, self.m.cpu
        self.mem.w_block(0, bytes(rom))
        self.vdp = Vdp(lambda a: self.mem.r16(a & 0xFFFFFE))
        self.pressed: set[str] = set()
        self.th = [0x40, 0x40]
        self.frames = 0
        self.version = 0x00 if b"J" in rom[0x1F0:0x1F3] else 0x80
        self.mem.set_special_range_read_funcs(0xC00000, 1, self._vr8, self._vr16, self._vr32)
        self.mem.set_special_range_write_funcs(0xC00000, 1, self._vw8, self._vw16, self._vw32)
        self.mem.set_special_range_read_funcs(0xA10000, 1, self._ir8, self._ir16, self._ir32)
        self.mem.set_special_range_write_funcs(0xA10000, 1, self._iw8, self._iw16, self._iw32)
        self.cpu.pulse_reset()

    # ------------------------------------------------------------ video ports
    def _vr16(self, a):
        port = a & 0x1E
        if port < 4:
            return self.vdp.read()
        if port < 8:
            return self.vdp.status()
        if port < 16:
            return ((self.vdp.line & 0xFF) << 8) | ((self.frames * 37 + self.vdp.line) & 0xFF)
        return 0

    def _vr8(self, a):
        w = self._vr16(a & ~1)
        return w & 0xFF if a & 1 else w >> 8

    def _vr32(self, a):
        return (self._vr16(a) << 16) | self._vr16(a + 2)

    def _vw16(self, a, v):
        port = a & 0x1E
        if port < 4:
            self.vdp.write(v & 0xFFFF)
        elif port < 8:
            self.vdp.control(v & 0xFFFF)

    def _vw8(self, a, v):
        if a & 0x1F < 8:                          # the sound chip at $C00011 is ignored
            self._vw16(a & ~1, (v & 0xFF) * 0x101)

    def _vw32(self, a, v):
        self._vw16(a, v >> 16)
        self._vw16(a + 2, v)

    # ------------------------------------------------------------ pads, version, Z80 bus
    def _pad(self, port: int) -> int:
        down = self.pressed if port == 0 else set()
        bit = lambda name, n: 0 if name in down else 1 << n                      # noqa: E731 - active low
        if self.th[port] & 0x40:
            return 0x40 | bit("up", 0) | bit("down", 1) | bit("left", 2) | bit("right", 3) | bit("b", 4) | \
                bit("c", 5)
        return bit("up", 0) | bit("down", 1) | bit("a", 4) | bit("start", 5)

    def _ir8(self, a):
        low = a & 0xFFFF
        if low in (0, 1):
            return self.version
        if low in (2, 3, 4, 5):
            return self._pad((low - 2) // 2)
        return 0                                  # other ports; Z80 bus request: 0 = granted

    def _ir16(self, a):
        return (self._ir8(a) << 8) | self._ir8(a + 1)

    def _ir32(self, a):
        return (self._ir16(a) << 16) | self._ir16(a + 2)

    def _iw8(self, a, v):
        if a & 0xFFFF in (2, 3, 4, 5):
            self.th[((a & 0xFFFF) - 2) // 2] = v & 0xFF

    def _iw16(self, a, v):
        self._iw8(a + 1, v & 0xFF)

    def _iw32(self, a, v):
        self._iw16(a, v >> 16)
        self._iw16(a + 2, v & 0xFFFF)

    # ------------------------------------------------------------ running
    def _interrupt(self, level: int) -> None:
        cpu = self.cpu
        sr = cpu.r_sr()
        if (sr >> 8) & 7 >= level or not sr & 0x2000:
            return
        sp = (cpu.r_sp() - 4) & 0xFFFFFFFF
        self.mem.w32(sp & 0xFFFFFF, cpu.r_pc())
        sp = (sp - 2) & 0xFFFFFFFF
        self.mem.w16(sp & 0xFFFFFF, sr)
        cpu.w_sp(sp)
        cpu.w_sr((sr & 0x78FF) | (level << 8) | 0x2000)
        cpu.w_pc(self.mem.r32(0x60 + level * 4))

    def frame(self) -> None:
        """Run one picture (262 lines), raising the interrupts the program asked for."""
        vdp = self.vdp
        counter = vdp.reg[10]
        vdp.vblank = False
        line = 0
        while line < VISIBLE:
            step = 8 if not vdp.reg[0] & 0x10 else 1
            step = min(step, VISIBLE - line)
            vdp.line = line
            self.m.execute(CYCLES_PER_LINE * step)
            line += step
            if vdp.reg[0] & 0x10:
                counter -= 1
                if counter < 0:
                    counter = vdp.reg[10]
                    self._interrupt(4)
        vdp.vblank = True
        vdp.line = VISIBLE
        self.m.execute(CYCLES_PER_LINE)
        if vdp.reg[1] & 0x20:
            self._interrupt(6)
        self.m.execute(CYCLES_PER_LINE * (LINES - VISIBLE - 1))
        self.frames += 1

    def screen(self):
        return self.vdp.screen()

    def tile_sheet(self):
        return self.vdp.tile_sheet()

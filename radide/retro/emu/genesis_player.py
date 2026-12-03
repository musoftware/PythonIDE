"""A window that plays a Mega Drive ROM on the built-in model (radide/retro/emu/genesis.py): F5 of a Mega Drive
project. Pictures and the pad only - no sound, and effects that change the picture mid-frame are not shown.

    python -m radide.retro.emu.genesis_player <rom> [--frames N --shot picture.png]

Keys: arrows = D-pad, Z / X / C = A / B / C, Enter = Start, P = pause, R = reset, F12 = save a screenshot.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtCore import QElapsedTimer, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from .genesis import VISIBLE, Machine

FRAME_MS = 1000 / 60
HELP = "Arrows   Z X C = A B C   Enter = Start   P = pause   R = reset   F12 = screenshot"
_KEYS = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right",
         Qt.Key.Key_Return: "start", Qt.Key.Key_Enter: "start", Qt.Key.Key_Z: "a", Qt.Key.Key_X: "b",
         Qt.Key.Key_C: "c"}
_VIRTUAL = {0x5A: "a", 0x58: "b", 0x43: "c"}           # Z X C by key position, so an Arabic layout works too


class Player(QWidget):
    def __init__(self, rom: Path):
        super().__init__()
        self.rom = rom
        self.data = rom.read_bytes()
        self.machine = Machine(self.data)
        self.held: set[str] = set()
        self.paused = False
        self.image = QImage(320, VISIBLE, QImage.Format.Format_RGB888)
        self.image.fill(QColor("black"))
        self.clock = QElapsedTimer()
        self.clock.start()
        self.due = 0.0
        self.setWindowTitle(f"{rom.name} - RAD IDE Mega Drive")
        self.resize(960, VISIBLE * 3 + 24)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.timer.start(5)

    def tick(self) -> None:
        now = self.clock.elapsed()
        if self.paused or now < self.due:
            return
        steps = min(4, int((now - self.due) / FRAME_MS) + 1)        # skip pictures, not game time, when slow
        self.due = max(self.due + steps * FRAME_MS, now - FRAME_MS)
        self.machine.pressed = set(self.held)
        for _ in range(steps):
            self.machine.frame()
        self.draw()

    def draw(self) -> None:
        img = self.machine.screen()
        data = img.tobytes("raw", "RGB")
        self.image = QImage(data, img.width, img.height, img.width * 3, QImage.Format.Format_RGB888).copy()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("black"))
        room = self.height() - 24
        scale = max(0.5, min(self.width() / 320, room / VISIBLE))
        w, h = int(320 * scale), int(VISIBLE * scale)
        p.drawImage(QRect((self.width() - w) // 2, (room - h) // 2, w, h), self.image)
        p.setPen(QColor("#B0B0B0"))
        p.drawText(8, self.height() - 7, ("PAUSED   " if self.paused else "") + HELP)

    @staticmethod
    def button(event) -> str:
        named = next((name for key, name in _KEYS.items() if event.key() == key), "")
        return named or _VIRTUAL.get(event.nativeVirtualKey(), "")

    def keyPressEvent(self, event) -> None:  # noqa: N802
        name = self.button(event)
        if name:
            self.held.add(name)
        elif event.key() == Qt.Key.Key_P or event.nativeVirtualKey() == 0x50:
            self.paused = not self.paused
            self.due = self.clock.elapsed()
            self.update()
        elif event.key() == Qt.Key.Key_R or event.nativeVirtualKey() == 0x52:
            self.machine = Machine(self.data)
        elif event.key() == Qt.Key.Key_F12:
            self.image.save(str(self.rom.with_name(f"{self.rom.stem}_screenshot.png")))

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        if not event.isAutoRepeat():
            self.held.discard(self.button(event))

    def focusOutEvent(self, _event) -> None:  # noqa: N802
        self.held.clear()


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="genesis_player")
    ap.add_argument("rom")
    ap.add_argument("--frames", type=int, default=0, help="run this many frames, save --shot and leave")
    ap.add_argument("--shot", default="")
    ns = ap.parse_args(sys.argv[1:] if argv is None else argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    player = Player(Path(ns.rom))
    if ns.frames:
        player.timer.stop()
        for _ in range(ns.frames):
            player.machine.frame()
        player.draw()
        if ns.shot:
            player.grab().save(ns.shot)
        return 0
    player.show()
    player.raise_()
    player.activateWindow()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

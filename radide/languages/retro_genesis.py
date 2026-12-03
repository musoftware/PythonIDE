"""Sega Mega Drive / Genesis programs in 68000 assembly - New Project > Retro Games > Mega Drive.

clownassembler (an asm68k clone, compiled with GCC from its official sources on the first build) assembles the
code. A project made from a ROM also holds ``game.c``, a simple C rendering of the traced code for reading.
Details: docs/RETRO.md ("Mega Drive").
"""
from __future__ import annotations

from ..retro.dev.plugin import RetroPluginBase


class GenesisPlugin(RetroPluginBase):
    id = "retro-genesis"
    display_name = "Sega Mega Drive (68000)"
    code_ext = ".asm"
    system = "genesis"
    cpu = "68000"
    dialect = "asm68k"
    project_name_base = "MegaDriveGame"
    install_hint = "clownassembler is built with GCC from https://github.com/Clownacy/clownassembler."


PLUGIN = GenesisPlugin()

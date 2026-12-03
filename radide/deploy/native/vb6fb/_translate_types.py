"""Constants and data classes of the VB6 -> FreeBASIC translator (translate.py)."""
from __future__ import annotations

from dataclasses import dataclass


NUMERIC = {"i", "f", "b", "d"}


TAG_FB = {"i": "Long", "f": "Double", "s": "String", "b": "VBBool", "d": "Double", "v": "RVar"}


VB_CONSTANTS = {
    "vbcrlf": ("(Chr(13, 10))", "s"), "vbnewline": ("(Chr(13, 10))", "s"), "vbcr": ("Chr(13)", "s"),
    "vblf": ("Chr(10)", "s"), "vbtab": ("Chr(9)", "s"), "vbnullstring": ('""', "s"), "vbnullchar": ("Chr(0)", "s"),
    "vbback": ("Chr(8)", "s"), "vbformfeed": ("Chr(12)", "s"), "vbverticaltab": ("Chr(11)", "s"),
}


class Unsupported(Exception):
    def __init__(self, msg, line=0):
        super().__init__(msg)
        self.msg, self.line = msg, line


@dataclass
class E:
    """A translated expression: FreeBASIC code + its type tag."""
    code: str
    t: str                       # i f s b d v | coll | udt:Name | ctl | carr | form | arr | obj:<name> | none
    ctl: object = None           # CtlInfo, ctl id code for "ctl"
    idcode: str = ""
    form: object = None          # FormInfo for "form"
    var: object = None           # VarInfo for arrays / lvalues
    lval: bool = False


@dataclass
class VarInfo:
    name: str
    fb: str
    vbtype: str
    tag: str
    fbtype: str
    dims: list | None = None     # None scalar, [] dynamic array, [(lo, hi), ...] fixed
    scope: str = "local"         # local | param | module | global | const
    byref: bool = True
    const_code: str = ""


CLASSES: dict = {}          # class lower name -> FreeBASIC type name (set by the Translator being run)

"""radide/dotnet_protect_qa.py - pure tests (no Qt, no dotnet needed): the console-summary parser, the
byte-level checks (anti-debug P/Invoke imports, watermark, string / identifier survival) on small synthetic
fixtures, and the minimal PE32 / COR20 header reader against a hand-built minimal PE file.

These checks were first validated against a real build of the user's own protection tool (CsharpObfuscator,
profiles easy / medium / hard) in the session that wrote this module; that external project is not part of
this repository, so this script uses only self-contained fixtures.

    python samples/Tests/DotNetProtectQA/check_dotnet_protect_qa.py          (exit code = failures)
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from radide import dotnet_protect_qa as qa  # noqa: E402

FAILS: list[str] = []


def check(name, cond, detail=""):
    if not cond:
        FAILS.append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  [{str(detail)[:400]}]"))


# ------------------------------------------------------------------------------------------- summary parser
SUMMARY_TEXT = """[INFO] Starting Musoft Shield Protection Engine (Target: ExampleApp.dll | Profile: Hard)...
[TRACE] ---> Executing Pass: Renamer
[INFO] --------------------------------------------------
[INFO]  Obfuscation Summary & Metrics:
[INFO] --------------------------------------------------
[INFO]  - Types Renamed:            4
[INFO]  - Methods Renamed:          4
[INFO]  - Encrypted Strings:        61
[INFO]  - Anti-Debug Protections:   4
[INFO]  - Anti-Tamper Verification: 1
[INFO]  - Virtualized Methods:      13
[INFO]  - Native x64 EXE Packed:    Yes (1)
[INFO]  - Time Elapsed:             577 ms
[INFO] --------------------------------------------------
[SUCCESS] Obfuscation completed successfully!
"""


def test_parse_summary():
    stats = qa.parse_summary(SUMMARY_TEXT)
    check("parses renamed types / methods", stats.get("renamed_types") == 4 and stats.get("renamed_methods") == 4,
          stats)
    check("parses encrypted strings and anti-debug counts",
          stats.get("encrypted_strings") == 61 and stats.get("anti_debug_checks") == 4, stats)
    check("'Yes (1)' becomes a bool, not the number", stats.get("native_exe_packed") is True, stats)
    check("'Time Elapsed' (not a tracked metric) is ignored", "Time Elapsed" not in stats, stats)

    empty = qa.parse_summary("no summary block here\njust some other output\n")
    check("no summary block -> empty dict", empty == {}, empty)


def test_tool_checks():
    checks = qa.tool_checks(qa.parse_summary(SUMMARY_TEXT))
    by_name = {c.name: c for c in checks}
    check("active metrics are 'pass', source 'tool'",
          by_name["Anti-debug (self-reported)"].status == "pass" and
          by_name["Anti-debug (self-reported)"].source == "tool", by_name.get("Anti-debug (self-reported)"))
    zero = qa.tool_checks({"anti_debug_checks": 0, "pruned_types": 0})
    check("a zero count is 'info', not 'pass'", all(c.status == "info" for c in zero), zero)


# ------------------------------------------------------------------------------------------- byte-level checks
def test_anti_debug():
    full = b"junk" + b"IsDebuggerPresent" + b"pad" + b"CheckRemoteDebuggerPresent" + b"pad" + \
        b"NtQueryInformationProcess" + b"pad" + b"kernel32.dll" + b"ntdll.dll"
    check("all three P/Invoke imports -> pass", qa.anti_debug(full).status == "pass", qa.anti_debug(full))

    partial = b"a .NET apphost that happens to mention IsDebuggerPresent and ntdll.dll for an unrelated reason"
    c = qa.anti_debug(partial)
    check("one API alone is inconclusive, not a false pass", c.status == "info", c)

    none = b"nothing interesting here"
    check("no match -> info", qa.anti_debug(none).status == "info", qa.anti_debug(none))


def test_watermark():
    check("SuppressIldasmAttribute found -> pass",
          qa.watermark(b"...SuppressIldasmAttribute...").status == "pass")
    check("nothing found -> info", qa.watermark(b"plain file").status == "info")


def test_string_and_identifier_survival():
    original = b"\x00VerySecretLicenseCheckRoutine\x00ActivationServerUrl\x00CustomerEmailAddress\x00" \
        b"TrialExpiredMessage\x00LicenseFileNotFoundError\x00"
    protected_well = b"\x01\x02\x03" * 50
    protected_badly = original + b"\x00" * 20
    check("a well-protected file: low survival -> pass",
          qa.string_survival(original, protected_well).status == "pass")
    check("the untouched original inside the 'protected' file -> fail",
          qa.string_survival(original, protected_badly).status == "fail")
    ident_before = (b"VerySecretLicenseCheckRoutine " * 1 + b"CalculateDiscountForCustomer " +
                    b"ValidateHardwareFingerprint " + b"IssueActivationToken " + b"RenewSubscriptionPlan ")
    check("identifiers carried over verbatim -> fail",
          qa.identifier_survival(ident_before, ident_before).status == "fail")
    check("identifiers replaced by noise -> pass",
          qa.identifier_survival(ident_before, b"\x01\x02\x03" * 50).status == "pass")


def test_size_and_hash():
    check("identical files -> fail (nothing changed)",
          qa.size_and_hash(b"same content here", b"same content here").status == "fail")
    check("different files -> pass",
          qa.size_and_hash(b"original", b"original plus more bytes added").status == "pass")


# ------------------------------------------------------------------------------------------- PE32 / COR20
def make_minimal_pe(cor_flags: int, with_cor: bool = True) -> bytes:
    """The smallest PE32 file qa.cli_header can read: a DOS stub, a PE header, one section, and (optionally)
    a COR20 header inside that section with the data directory pointing at it."""
    pe_off = 0x80
    dos = bytearray(pe_off)
    dos[:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, pe_off)
    n_dirs = 16
    opt_size = 96 + n_dirs * 8                        # IMAGE_OPTIONAL_HEADER32 up to and including directories
    file_header = struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, opt_size, 0x0102)
    section_rva, section_size = 0x2000, 0x200
    cor_rva = section_rva + 0x10
    optional = bytearray(opt_size)
    struct.pack_into("<H", optional, 0, 0x10B)        # Magic: PE32
    struct.pack_into("<I", optional, 92, n_dirs)       # NumberOfRvaAndSizes
    if with_cor:
        struct.pack_into("<II", optional, 96 + 14 * 8, cor_rva, 72)    # directory 14 = COM descriptor
    header = dos + b"PE\0\0" + file_header + optional + bytes(40)     # section header patched in below
    raw_offset = len(header)
    section = struct.pack("<8sIIIIIIHHI", b".text\0\0\0", section_size, section_rva, section_size, raw_offset,
                          0, 0, 0, 0, 0x60000020)
    header = header[:-40] + section
    body = bytearray(section_size)
    if with_cor:
        cor = struct.pack("<IHHIIII", 72, 2, 5, 0, 0, cor_flags, 0) + b"\0" * (72 - 24)
        body[0x10:0x10 + len(cor)] = cor
    return bytes(header) + bytes(body)


def test_pe_header():
    pe = make_minimal_pe(qa.COMIMAGE_FLAGS_ILONLY | qa.COMIMAGE_FLAGS_STRONGNAMESIGNED)
    h = qa.cli_header(pe)
    check("a minimal .NET PE32 is recognised", h is not None and h["il_only"] and h["strong_name_signed"]
          and h["runtime"] == "2.5", h)
    check("dotnet_header() reports it as managed, 'pass'",
          qa.dotnet_header(pe).status == "pass", qa.dotnet_header(pe))

    native = make_minimal_pe(0, with_cor=False)
    check("no COM descriptor directory -> cli_header is None", qa.cli_header(native) is None)
    check("dotnet_header() calls it a native file, 'info'",
          qa.dotnet_header(native).status == "info", qa.dotnet_header(native))

    not_pe = b"this is not a PE file at all, just text" * 10
    check("garbage input never raises", qa.cli_header(not_pe) is None)


if __name__ == "__main__":
    test_parse_summary()
    test_tool_checks()
    test_anti_debug()
    test_watermark()
    test_string_and_identifier_survival()
    test_size_and_hash()
    test_pe_header()
    print(f"{len(FAILS)} failure(s)")
    raise SystemExit(len(FAILS))

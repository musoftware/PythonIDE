"""QA for the user's own .NET protection tool (no Qt in here): runs *their* protector CLI on *their* assembly
and checks that specific protections are really present in the shipped file - it never attempts to defeat,
bypass, weaken or work around any protection, of this tool or any other, and it does not parse .NET metadata
tables (so it cannot recover original code, decrypt strings, or reverse renaming).

Two kinds of evidence, both already true facts about the file or clearly labelled as coming from the tool
itself, never a guess:

* **self-reported** - the protector's own "Obfuscation Summary & Metrics" block (``parse_summary``), captured
  from its console output when RAD IDE runs it. Authoritative for what the tool believes it did (pass counts),
  but not independently checked here (``run_protector`` only runs the user's own CLI on the user's own file -
  nothing is downloaded, and nothing but that one process is started).
* **independently verified from the shipped file** - a handful of facts a renaming pass cannot touch because
  the protected program itself depends on the exact bytes: P/Invoke import names (anti-debug), a BCL attribute
  name (anti-ILDASM / watermark), and, when the user also supplies the original file, whether its own text and
  identifiers still appear verbatim in the protected one.

``analyze(obfuscated, original=None, summary_text=None, symbols=None)`` -> ``Report``.
"""
from __future__ import annotations

import hashlib
import re
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

ANTI_DEBUG_API = (b"IsDebuggerPresent", b"CheckRemoteDebuggerPresent", b"NtQueryInformationProcess")
ANTI_DEBUG_DLL = (b"kernel32.dll", b"ntdll.dll")
WATERMARK_MARKERS = (b"SuppressIldasmAttribute", b"System.Runtime.Protection", b"ProtectedAttribute")
IMAGE_DIRECTORY_ENTRY_COM_DESCRIPTOR = 14
COMIMAGE_FLAGS_ILONLY = 0x0001
COMIMAGE_FLAGS_STRONGNAMESIGNED = 0x0008
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# "Obfuscation Summary & Metrics" (ObfuscationStats.PrintSummary): label text -> (key, is_count)
_SUMMARY_FIELDS = {
    "Types Renamed": "renamed_types", "Methods Renamed": "renamed_methods", "Fields Renamed": "renamed_fields",
    "Properties Renamed": "renamed_properties", "Parameters Renamed": "renamed_parameters",
    "Encrypted Strings": "encrypted_strings", "Encoded Numeric Literals": "encoded_constants",
    "Control Flow Mangling": "control_flow_mangled_methods", "Encrypted Method Bodies": "encrypted_method_bodies",
    "Anti-Debug Protections": "anti_debug_checks", "Reference Proxy Invokers": "proxy_references",
    "Encrypted Resources": "encrypted_resources", "Anti-Tamper Verification": "anti_tamper_checks",
    "Crash Reporters": "crash_reporters", "Classes Sealed": "classes_sealed", "Pruned Types": "pruned_types",
    "Opaque Predicates": "opaque_predicates", "Merged Assemblies": "merged_assemblies",
    "Virtualized Methods": "virtualized_methods", "Methods Reparented": "methods_reparented",
    "Satellites Hardened": "satellites_processed", "Calli Indirections": "calli_conversions",
    "Anti-Decompiler Traps": "anti_decompiler_traps", "Native x64 EXE Packed": "native_exe_packed",
}
_LEADING_INT = re.compile(r"-?\d+")
_STOPLIST = frozenset("""
System Void Object String Int32 Int64 Boolean Byte Char Double Single UInt32 UInt64 Array List Dictionary
IEnumerable IDisposable Exception ArgumentException InvalidOperationException NotSupportedException Task
Action Func Nullable KeyValuePair Attribute AttributeUsageAttribute CompilerGeneratedAttribute
DebuggerBrowsableAttribute DebuggerHiddenAttribute IteratorStateMachineAttribute AsyncStateMachineAttribute
mscorlib netstandard Private CoreLib System.Runtime System.Collections System.Linq System.Threading
Main ToString Equals GetHashCode CompareTo Dispose MoveNext Invoke BeginInvoke EndInvoke get_Item set_Item
Console WriteLine ReadLine Program Object CompilerServices Reflection Runtime Generic
""".split())
_IDENTIFIER = re.compile(rb"[A-Za-z_][A-Za-z0-9_]{5,}")


@dataclass
class Check:
    name: str
    status: str                  # "pass" | "warn" | "fail" | "info"
    detail: str
    source: str = "file"         # "file" (independently checked here) | "tool" (the protector's own report)


@dataclass
class Report:
    checks: list = field(default_factory=list)

    def add(self, *a, **k) -> None:
        self.checks.append(Check(*a, **k))

    def summary(self) -> str:
        counts = {s: sum(1 for c in self.checks if c.status == s) for s in ("pass", "warn", "fail", "info")}
        lines = [f"{counts['pass']} passed, {counts['warn']} warnings, {counts['fail']} failed, "
                f"{counts['info']} informational"]
        for c in self.checks:
            tag = "tool-reported" if c.source == "tool" else "file"
            lines.append(f"[{c.status.upper():4} {tag:13}] {c.name}: {c.detail}")
        return "\n".join(lines)


# ------------------------------------------------------------------ running the user's own protector
def run_protector(cli_path, input_path, output_dir, profile: str = "hard", extra_args=(), timeout: int = 900):
    """Runs the user's own protector CLI (``cli_path``: its .dll via ``dotnet``, or its published .exe) on
    ``input_path`` -> ``output_dir``. Nothing else is started, nothing is downloaded.
    Returns (return code, combined stdout+stderr, output file path or None)."""
    cli_path = Path(cli_path)
    argv = (["dotnet", str(cli_path)] if cli_path.suffix.lower() == ".dll" else [str(cli_path)]) + \
        ["-i", str(input_path), "-o", str(output_dir), "-p", profile, "-v", *extra_args]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout,
                           creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, f"could not run {cli_path.name}: {e}", None
    out = (r.stdout or "") + (r.stderr or "")
    produced = Path(output_dir) / Path(input_path).with_suffix(".dll").name
    return r.returncode, out, (produced if produced.is_file() else None)


def parse_summary(text: str) -> dict:
    """The "Obfuscation Summary & Metrics" block of the tool's own console output -> {key: int | bool}."""
    out: dict = {}
    for line in text.splitlines():
        line = line.split("]", 1)[-1] if line.lstrip().startswith("[") else line     # strip a "[INFO] " prefix
        m = re.match(r"\s*-\s*([^:]+?):\s*(.+?)\s*$", line)
        if not m or m[1] not in _SUMMARY_FIELDS:
            continue
        key, value = _SUMMARY_FIELDS[m[1]], m[2]
        if key == "native_exe_packed":
            out[key] = value.lower().startswith("yes")
        else:
            n = _LEADING_INT.match(value)
            if n:
                out[key] = int(n.group())
    return out


def tool_checks(stats: dict) -> list[Check]:
    """One Check per metric the tool reported as non-zero / true, all marked source="tool"."""
    names = {"renamed_types": "Renaming (types)", "renamed_methods": "Renaming (methods)",
             "encrypted_strings": "String encryption", "encoded_constants": "Constant encoding",
             "control_flow_mangled_methods": "Control-flow flattening", "encrypted_method_bodies": "Method vault",
             "anti_debug_checks": "Anti-debug (self-reported)", "proxy_references": "Reference proxy",
             "encrypted_resources": "Resource encryption", "anti_tamper_checks": "Anti-tamper (self-reported)",
             "crash_reporters": "Crash reporter", "classes_sealed": "Class sealing", "pruned_types": "Pruning",
             "opaque_predicates": "Opaque predicates", "virtualized_methods": "Code virtualization",
             "calli_conversions": "Calli indirection", "anti_decompiler_traps": "Anti-decompiler traps",
             "native_exe_packed": "Native EXE pack"}
    out = []
    for key, title in names.items():
        if key not in stats:
            continue
        value = stats[key]
        active = value if isinstance(value, bool) else value > 0
        detail = ("yes" if value is True else "no") if isinstance(value, bool) else f"{value}"
        out.append(Check(title, "pass" if active else "info", detail, source="tool"))
    return out


# ------------------------------------------------------------------ PE / CLI header (read-only)
def _pe_directory(data: bytes, index: int) -> tuple[int, int] | None:
    if data[:2] != b"MZ" or len(data) < 0x40:
        return None
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0" or len(data) < pe + 24:
        return None
    magic = struct.unpack_from("<H", data, pe + 24)[0]
    dirs_at = pe + 24 + (112 if magic == 0x20B else 96)      # PE32+ vs PE32: start of IMAGE_DATA_DIRECTORY[]
    if dirs_at + 8 * (index + 1) > len(data):
        return None
    rva, size = struct.unpack_from("<II", data, dirs_at + 8 * index)
    return (rva, size) if rva else None


def _rva_to_offset(data: bytes, rva: int) -> int | None:
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    n_sections = struct.unpack_from("<H", data, pe + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe + 20)[0]
    base = pe + 24 + opt_size
    for i in range(n_sections):
        at = base + i * 40
        v_size, v_addr = struct.unpack_from("<II", data, at + 8)
        raw_size, raw_addr = struct.unpack_from("<II", data, at + 16)
        if v_addr <= rva < v_addr + max(v_size, raw_size):
            return raw_addr + (rva - v_addr)
    return None


def cli_header(data: bytes) -> dict | None:
    """IMAGE_COR20_HEADER basics (is this a .NET assembly, IL-only, strong-name signed) - no metadata tables
    are read."""
    d = _pe_directory(data, IMAGE_DIRECTORY_ENTRY_COM_DESCRIPTOR)
    if d is None:
        return None
    off = _rva_to_offset(data, d[0])
    if off is None or off + 20 > len(data):
        return None
    _size, major, minor = struct.unpack_from("<IHH", data, off)
    _meta_rva, _meta_size, flags = struct.unpack_from("<III", data, off + 8)
    return {"runtime": f"{major}.{minor}", "il_only": bool(flags & COMIMAGE_FLAGS_ILONLY),
            "strong_name_signed": bool(flags & COMIMAGE_FLAGS_STRONGNAMESIGNED)}


def dotnet_header(data: bytes) -> Check:
    h = cli_header(data)
    if h is None:
        return Check(".NET / native file", "info", "no CLI header (COR20): a native-only file (Native EXE "
                    "Pack), or not a .NET assembly")
    bits = ["strong-name signed"] if h["strong_name_signed"] else []
    if not h["il_only"]:
        bits.append("mixed-mode / native code present")
    return Check(".NET / native file", "pass", f"managed .NET assembly, CLR metadata {h['runtime']}"
                + (f" ({', '.join(bits)})" if bits else ""))


# ------------------------------------------------------------------ facts a renaming pass cannot touch
def anti_debug(data: bytes) -> Check:
    """A P/Invoke import name must match the native DLL export exactly, so it survives any managed renaming -
    independent of how the rest of the file was obfuscated. Requires ALL THREE API names together (the guard
    imports them as one group): a single one, such as IsDebuggerPresent, also turns up in plenty of ordinary
    .NET apphost executables that have nothing to do with this - that is not evidence of anything here."""
    apis = sorted(n.decode() for n in ANTI_DEBUG_API if n in data)
    dlls = sorted(n.decode() for n in ANTI_DEBUG_DLL if n in data)
    if len(apis) == len(ANTI_DEBUG_API) and dlls:
        return Check("Anti-debug (P/Invoke imports)", "pass",
                    f"found {', '.join(apis)} imported from {', '.join(dlls)}")
    if apis or dlls:
        return Check("Anti-debug (P/Invoke imports)", "info", f"only a partial, inconclusive match: APIs "
                    f"{apis or '-'}, DLLs {dlls or '-'} (common .NET apphost files can contain one of these "
                    f"on their own)")
    return Check("Anti-debug (P/Invoke imports)", "info", "no IsDebuggerPresent / CheckRemoteDebuggerPresent "
                "/ NtQueryInformationProcess import found in this file")


def watermark(data: bytes) -> Check:
    found = [n.decode() for n in WATERMARK_MARKERS if n in data]
    if found:
        return Check("Protection metadata / anti-ILDASM", "pass", f"found: {', '.join(found)}")
    return Check("Protection metadata / anti-ILDASM", "info", "none of the expected BCL attribute names found")


# ------------------------------------------------------------------ original vs. protected (both supplied)
def _text_runs(data: bytes, min_len: int = 6) -> set[bytes]:
    out = {m.group() for m in re.finditer(rb"[ -~]{%d,}" % min_len, data) if not m.group().isdigit()}
    out |= {m.group()[::2] for m in re.finditer(rb"(?:[ -~]\x00){%d,}" % min_len, data)}
    return out


def string_survival(original: bytes, obfuscated: bytes) -> Check:
    before = _text_runs(original)
    if len(before) < 3:
        return Check("String literal survival", "info", "too few text runs in the original to compare")
    kept = before & _text_runs(obfuscated)
    rate = len(kept) / len(before)
    status = "fail" if rate > 0.5 else "warn" if rate > 0.1 else "pass"
    sample = ", ".join(repr(s.decode("latin-1"))[:40] for s in sorted(kept)[:6])
    return Check("String literal survival", status, f"{len(kept)} of {len(before)} original text run(s) "
                f"({rate:.0%}) still appear verbatim in the protected file" + (f": {sample}" if kept else ""))


def identifier_survival(original: bytes, obfuscated: bytes) -> Check:
    """Approximate: a plain text search (the metadata #Strings heap is not parsed), so a few coincidental
    substring matches with unrelated text are possible - the rate, not any single match, is the signal."""
    before = {m.group() for m in _IDENTIFIER.finditer(original)
             if m.group().decode("ascii", "replace") not in _STOPLIST}
    if len(before) < 5:
        return Check("Identifier survival (renaming)", "info", "too few application identifiers in the "
                    "original to compare")
    kept = before & {m.group() for m in _IDENTIFIER.finditer(obfuscated)}
    rate = len(kept) / len(before)
    status = "fail" if rate > 0.6 else "warn" if rate > 0.25 else "pass"
    return Check("Identifier survival (renaming)", status, f"{len(kept)} of {len(before)} application "
                f"identifier(s) ({rate:.0%}) still appear as literal text in the protected file")


def size_and_hash(original: bytes, obfuscated: bytes) -> Check:
    if hashlib.sha256(original).digest() == hashlib.sha256(obfuscated).digest():
        return Check("Files differ", "fail", "the protected file is byte-identical to the original")
    grown = len(obfuscated) - len(original)
    return Check("Files differ", "pass", f"size {len(original)} -> {len(obfuscated)} bytes "
                f"({'+' if grown >= 0 else ''}{grown})")


def symbol_map(path) -> Check:
    import json
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return Check("Symbol map", "warn", f"could not read {Path(path).name}: {e}")
    if not isinstance(d, dict) or not d:
        return Check("Symbol map", "info", f"{Path(path).name} is empty")
    return Check("Symbol map", "pass", f"{len(d)} renamed symbol(s) recorded - keep this file private; it "
                f"de-obfuscates your own stack traces and would de-obfuscate anyone else's copy too")


# ------------------------------------------------------------------ entry point
def analyze(obfuscated, original=None, summary_text: str | None = None, symbols=None) -> Report:
    report = Report()
    if summary_text:
        report.checks += tool_checks(parse_summary(summary_text))
    data = Path(obfuscated).read_bytes()
    for check in (dotnet_header, anti_debug, watermark):
        report.checks.append(check(data))
    if original is not None:
        orig = Path(original).read_bytes()
        for check in (size_and_hash, string_survival, identifier_survival):
            report.checks.append(check(orig, data))
    if symbols is None:
        guess = Path(str(obfuscated) + ".symbols.json")
        symbols = guess if guess.is_file() else None
    if symbols is not None:
        report.checks.append(symbol_map(symbols))
    return report


def analyze_by_running(cli_path, input_path, workdir, profile: str = "hard", extra_args=()) -> Report:
    """Runs the user's protector on ``input_path`` (into ``workdir``) and analyses what it produced."""
    rc, out, produced = run_protector(cli_path, input_path, workdir, profile, extra_args)
    report = Report()
    report.checks.append(Check("Run the protector", "pass" if rc == 0 and produced else "fail",
                               out.strip().splitlines()[-1] if out.strip() else f"exit code {rc}", source="tool"))
    if produced is None:
        return report
    deep = analyze(produced, input_path, out)
    report.checks += deep.checks
    return report


__all__ = ["Check", "Report", "analyze", "analyze_by_running", "anti_debug", "cli_header", "dotnet_header",
           "identifier_survival", "parse_summary", "run_protector", "string_survival", "symbol_map",
           "tool_checks", "watermark"]

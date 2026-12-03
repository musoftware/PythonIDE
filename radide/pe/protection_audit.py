"""Deep PE & .NET protection audit, hashes, compiler fingerprinting, entropy map,
API capability classification, PE anomaly scanner, and Before/After protection diff.

Pure Python, zero third-party dependencies.
"""
from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import dataclass

from .image import DIR_CLR, DIR_DEBUG, PEImage
from .protections import (
    _MS_AT_MARKER,
    _ZERO_WIDTH_CHARS,
    ProtectionReport,
    _find_verified_antitamper,
    _index_16byte_windows,
    _random_box_candidates,
    _read_heap_string,
    _slice_stream,
    _table_row_size,
    _verify_antitamper_hash,
    shannon_entropy,
)

# --------------------------------------------------------------------------- lookup tables

_CAPABILITY_RULES: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("Anti-Debug & Anti-Analysis", "High", frozenset({
        "IsDebuggerPresent", "CheckRemoteDebuggerPresent", "NtQueryInformationProcess",
        "NtSetInformationThread", "OutputDebugStringA", "OutputDebugStringW",
        "AddVectoredExceptionHandler", "SetUnhandledExceptionFilter", "GetTickCount64",
        "QueryPerformanceCounter",
    })),
    ("Dynamic Code & Reflection.Emit", "High", frozenset({
        "DynamicMethod", "DynamicILInfo", "ILGenerator", "AssemblyBuilder",
        "MethodBuilder", "GetILGenerator", "CreateDelegate", "MethodInfo",
    })),
    ("Memory & Injection", "High", frozenset({
        "VirtualProtect", "VirtualProtectEx", "VirtualAlloc", "VirtualAllocEx",
        "WriteProcessMemory", "ReadProcessMemory", "CreateRemoteThread",
        "NtUnmapViewOfSection", "LoadLibraryA", "LoadLibraryW", "LoadLibraryExW",
        "GetProcAddress",
    })),
    ("Cryptography & Hashing", "Medium", frozenset({
        "BCryptEncrypt", "BCryptDecrypt", "BCryptGenRandom", "BCryptCreateHash",
        "CryptEncrypt", "CryptDecrypt", "CryptAcquireContextW", "CryptHashData",
        "Aes", "RijndaelManaged", "SHA256", "ECDsa", "RSACryptoServiceProvider",
        "CryptoStream", "ProtectedData",
    })),
    ("Process & Execution", "Medium", frozenset({
        "CreateProcessA", "CreateProcessW", "ShellExecuteA", "ShellExecuteW",
        "WinExec", "TerminateProcess", "OpenProcess", "FailFast",
    })),
    ("Networking & HTTP", "Medium", frozenset({
        "WSAStartup", "connect", "send", "recv", "InternetOpenW", "InternetOpenUrlW",
        "WinHttpOpen", "HttpClient", "WebClient", "TcpClient", "Socket",
    })),
    ("Registry & Persistence", "Medium", frozenset({
        "RegOpenKeyExW", "RegSetValueExW", "RegCreateKeyExW", "RegQueryValueExW",
        "RegDeleteValueW", "RegistryKey",
    })),
)

_MSVC_BUILD_MAP: tuple[tuple[int, str], ...] = (
    (30000, "Visual Studio 2022 (MSVC 19.3x/19.4x)"),
    (28000, "Visual Studio 2019 (MSVC 19.2x)"),
    (25000, "Visual Studio 2017 (MSVC 19.1x)"),
    (23000, "Visual Studio 2015 (MSVC 19.0)"),
    (21000, "Visual Studio 2013 (MSVC 18.0)"),
    (17000, "Visual Studio 2012 (MSVC 17.0)"),
    (16000, "Visual Studio 2010 (MSVC 16.0)"),
)

_RE_URL = re.compile(rb"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]{6,120}")
_RE_OBF_SHORT = re.compile(r"^(?:_[0-9a-f]{2,5}|[a-zA-Z]{1,2}\d?|<.*>|!.*)$")
_IGNORED_METHOD_NAMES = frozenset({
    ".ctor", ".cctor", "Main", "Dispose", "ToString", "Equals", "GetHashCode", "Finalize",
})


# --------------------------------------------------------------------------- data models

@dataclass(frozen=True)
class FileHashes:
    md5: str
    sha1: str
    sha256: str
    imphash: str
    rich_hash: str


@dataclass(frozen=True)
class CompilerInfo:
    linker_version: str
    toolchain: str
    pdb_path: str
    rich_entries: int


@dataclass(frozen=True)
class PeAnomaly:
    severity: str       # "High" | "Medium" | "Low"
    title: str
    detail: str


@dataclass(frozen=True)
class ApiCapability:
    category: str
    risk: str
    apis: tuple[str, ...]


@dataclass(frozen=True)
class AntiTamperVerify:
    status: str         # "VALID" | "TAMPERED" | "UNSTAMPED" | "N/A"
    offset: int
    stored_prefix: str
    computed_prefix: str


@dataclass(frozen=True)
class DotNetAudit:
    total_types: int
    obfuscated_types: int
    total_methods: int
    obfuscated_methods: int
    total_fields: int
    total_params: int
    stripped_params: int
    total_user_strings: int
    exposed_user_strings: tuple[str, ...]
    exposed_type_names: tuple[str, ...]
    leaked_attributes: tuple[str, ...]

    @property
    def type_rename_pct(self) -> float:
        return (self.obfuscated_types * 100.0 / self.total_types) if self.total_types else 0.0

    @property
    def method_rename_pct(self) -> float:
        return (self.obfuscated_methods * 100.0 / self.total_methods) if self.total_methods else 0.0

    @property
    def param_strip_pct(self) -> float:
        return (self.stripped_params * 100.0 / self.total_params) if self.total_params else 0.0


@dataclass(frozen=True)
class DeepAuditReport:
    hashes: FileHashes
    compiler: CompilerInfo
    entropy_curve: tuple[float, ...]
    anomalies: tuple[PeAnomaly, ...]
    capabilities: tuple[ApiCapability, ...]
    anti_tamper: AntiTamperVerify
    dotnet_audit: DotNetAudit | None
    urls: tuple[str, ...]
    score: int
    recommendations: tuple[tuple[str, str], ...]   # (severity, text)


@dataclass(frozen=True)
class ProtectionDiff:
    before_name: str
    after_name: str
    size_before: int
    size_after: int
    entropy_before: float
    entropy_after: float
    score_before: int
    score_after: int
    added_protections: tuple[str, ...]
    removed_protections: tuple[str, ...]
    metrics: tuple[tuple[str, str, str, str], ...]   # (Metric, Before, After, Delta)

    def to_text(self) -> str:
        lines = [
            f"Protection Comparison: {self.before_name}  ->  {self.after_name}",
            "=" * 68,
            f"{'Metric':<28}{'Before':<16}{'After':<16}Delta",
            "-" * 68,
        ]
        for label, bef, aft, delta in self.metrics:
            lines.append(f"{label:<28}{bef:<16}{aft:<16}{delta}")
        if self.added_protections:
            lines += ["", "Added Protections:"] + [f"  + {p}" for p in self.added_protections]
        if self.removed_protections:
            lines += ["", "Removed Protections:"] + [f"  - {p}" for p in self.removed_protections]
        return "\n".join(lines)


# --------------------------------------------------------------------------- hashes & compiler

def _compute_imphash(img: PEImage) -> str:
    imports = img.imports()
    if not imports:
        return ""
    parts: list[str] = []
    for im in imports:
        dll = im.dll.lower()
        for ext in (".dll", ".ocx", ".sys"):
            if dll.endswith(ext):
                dll = dll[:-len(ext)]
                break
        parts.append(f"{dll}.{im.name.lower()}")
    return hashlib.md5(",".join(parts).encode("ascii", errors="ignore")).hexdigest()


def _parse_rich_header(img: PEImage) -> tuple[str, list[tuple[int, int, int]]]:
    """Decode PE Rich Header between DOS stub (0x80) and PE signature."""
    header = bytes(img.data[:min(len(img.data), img.pe_off)])
    rich_pos = header.find(b"Rich")
    if rich_pos == -1 or rich_pos + 8 > len(header):
        return "", []
    xor_key = struct.unpack_from("<I", header, rich_pos + 4)[0]
    dan_sig = struct.pack("<I", 0x536E6144 ^ xor_key)   # "DanS" ^ key
    dan_pos = header.find(dan_sig, 0, rich_pos)
    if dan_pos == -1 or (rich_pos - dan_pos) % 4 != 0:
        return "", []

    clear = bytearray()
    for off in range(dan_pos, rich_pos, 4):
        word = struct.unpack_from("<I", header, off)[0] ^ xor_key
        clear.extend(struct.pack("<I", word))
    rich_hash = hashlib.md5(bytes(clear)).hexdigest()

    entries: list[tuple[int, int, int]] = []
    for off in range(16, len(clear) - 7, 8):
        comp_id, count = struct.unpack_from("<II", clear, off)
        prod_id = (comp_id >> 16) & 0xFFFF
        build = comp_id & 0xFFFF
        if prod_id or build:
            entries.append((prod_id, build, count))
    return rich_hash, entries


def _extract_pdb_path(img: PEImage) -> str:
    rva, size = img.directory(DIR_DEBUG)
    if not rva or size < 28:
        return ""
    try:
        raw = img.read(rva, min(size, 28 * 8))
    except Exception:  # noqa: BLE001
        return ""
    for off in range(0, len(raw) - 27, 28):
        dbg_type, sz_data, _addr, ptr_raw = struct.unpack_from("<IIII", raw, off + 12)
        if dbg_type != 2 or sz_data < 25 or ptr_raw == 0:
            continue
        if ptr_raw + sz_data > len(img.data):
            continue
        cv = bytes(img.data[ptr_raw:ptr_raw + min(sz_data, 512)])
        if cv[:4] == b"RSDS" and len(cv) > 24:
            return cv[24:].split(b"\0", 1)[0].decode("utf-8", errors="replace")
    return ""


def _detect_compiler(img: PEImage, rich_entries: list[tuple[int, int, int]]) -> CompilerInfo:
    major, minor = struct.unpack_from("<BB", img.data, img.opt_off + 2)
    linker = f"{major}.{minor}"
    pdb = _extract_pdb_path(img)
    data = img.data

    toolchain = "Unknown / Custom"
    if img.directory(DIR_CLR)[0]:
        toolchain = ".NET Compiler (Roslyn / C# / VB.NET)"
    elif b"Go build ID:" in data or b"runtime.main" in data:
        toolchain = "Go (gc)"
    elif b"rustc/" in data or b"rust_panic" in data:
        toolchain = "Rust (rustc / LLVM)"
    elif b"GCC: (" in data or b"mingw" in data[:65536].lower():
        toolchain = "GCC / MinGW"
    elif b"Borland" in data[:65536] or b"Embarcadero" in data[:65536]:
        toolchain = "Delphi / C++Builder"
    elif rich_entries:
        max_build = max(b for _p, b, _c in rich_entries)
        toolchain = next((label for min_b, label in _MSVC_BUILD_MAP if max_build >= min_b), f"MSVC (build {max_build})")
    elif major >= 14:
        toolchain = f"MSVC Linker {linker}"

    return CompilerInfo(linker_version=linker, toolchain=toolchain, pdb_path=pdb, rich_entries=len(rich_entries))


# --------------------------------------------------------------------------- entropy curve & anomalies

def compute_entropy_curve(data: bytes | bytearray, buckets: int = 128) -> tuple[float, ...]:
    """Compute a fixed-length sliding-bucket entropy curve across the entire file."""
    n = len(data)
    if n == 0:
        return ()
    count = min(buckets, max(1, n // 256))
    step = n / count
    view = memoryview(data)
    return tuple(
        round(shannon_entropy(view[int(i * step):max(int(i * step) + 1, int((i + 1) * step))]), 2)
        for i in range(count)
    )


def _scan_anomalies(img: PEImage, report: ProtectionReport, pdb_path: str) -> list[PeAnomaly]:
    out: list[PeAnomaly] = []

    if img.checksum != 0 and img.checksum != img.compute_checksum():
        out.append(PeAnomaly(
            "Low", "PE Checksum Mismatch",
            f"Header 0x{img.checksum:08X} != computed 0x{img.compute_checksum():08X} (common after patching/obfuscation)",
        ))

    ep_sec = img.section_of(img.entry_rva) if img.entry_rva else None
    if img.entry_rva and ep_sec is None:
        out.append(PeAnomaly("High", "EntryPoint Outside Sections", f"Entry RVA 0x{img.entry_rva:X} is not in any section"))
    elif ep_sec is not None and not ep_sec.executable:
        out.append(PeAnomaly("High", "Non-Executable EntryPoint Section", f"EntryPoint is in '{ep_sec.name}' ({ep_sec.flags_text()})"))
    elif ep_sec is not None and ep_sec.index > 0 and not report.is_dotnet:
        out.append(PeAnomaly("Medium", "EntryPoint Not in First Section", f"EntryPoint is in section #{ep_sec.index} '{ep_sec.name}'"))

    for s in img.sections:
        if s.raw_size > 0 and s.vsize > s.raw_size * 4 and s.vsize >= 65536:
            out.append(PeAnomaly(
                "Medium", "Large Virtual/Raw Size Ratio",
                f"Section '{s.name}' virtual 0x{s.vsize:X} vs raw 0x{s.raw_size:X} (unpacking buffer indicator)",
            ))

    if pdb_path:
        out.append(PeAnomaly("Medium", "Leaked Debug PDB Path", f"Debug directory exposes: {pdb_path}"))

    if not img.imports() and not report.is_dotnet:
        out.append(PeAnomaly("High", "Empty Import Table", "Native PE has zero static imports (likely packed or dynamically resolved)"))

    return out


# --------------------------------------------------------------------------- live anti-tamper & capabilities

def verify_musoft_antitamper(data: bytes | bytearray) -> AntiTamperVerify:
    """Verify MusoftShield AntiTamperStamp SHA-256 hash using the exact runtime algorithm.

    CsharpObfuscator >= v2.7 randomises the 16-byte marker on every build (ObfuscationContext.
    CreateRandomMarker), so the fixed AntiTamperStamp.Marker fallback bytes are only ever found in older,
    already-shipped binaries. When they are absent this falls back to the same structural search
    protections.py uses: the marker's position is found from its fixed cryptographic relationship to the
    VM key-binding box, with no fixed byte value needed (see protections._detect_musoft_stamps)."""
    off = data.find(_MS_AT_MARKER)
    if off == -1 or off + 48 > len(data):
        verified = _find_verified_antitamper(data)
        if verified:
            off = verified[0]
        else:
            index = _index_16byte_windows(data)
            off = -1
            for i in _random_box_candidates(index):
                box_off = i - 32
                if box_off < 0:
                    continue
                candidate_at = bytes(b ^ 0x5A for b in data[i:i + 16])
                found_at = index.get(candidate_at, -1)
                if found_at != -1 and _verify_antitamper_hash(data, found_at) is True:
                    off = found_at
                    break
        if off == -1:
            return AntiTamperVerify("N/A", -1, "", "")
    stored = bytes(data[off + 16:off + 48])
    if not any(stored):
        return AntiTamperVerify("UNSTAMPED", off, "00000000", "")

    buf = bytearray(data)
    buf[off + 16:off + 48] = b"\x00" * 32
    computed = hashlib.sha256(buf).digest()
    status = "VALID" if computed == stored else "TAMPERED"
    return AntiTamperVerify(
        status=status,
        offset=off,
        stored_prefix=stored[:8].hex(),
        computed_prefix=computed[:8].hex(),
    )


def _classify_capabilities(img: PEImage, dotnet_strings: set[str]) -> list[ApiCapability]:
    symbols = {im.name for im in img.imports()} | dotnet_strings
    caps: list[ApiCapability] = []
    for category, risk, api_set in _CAPABILITY_RULES:
        hits = sorted(symbols & api_set)
        if hits:
            caps.append(ApiCapability(category=category, risk=risk, apis=tuple(hits[:12])))
    return caps


def _extract_urls(data: bytes | bytearray) -> tuple[str, ...]:
    found = list(dict.fromkeys(m.group(0).decode("ascii", errors="ignore") for m in _RE_URL.finditer(data)))
    return tuple(found[:20])


# --------------------------------------------------------------------------- deep .NET metadata audit

def _is_obfuscated_name(name: str) -> bool:
    if not name:
        return True
    if any(ch in _ZERO_WIDTH_CHARS for ch in name):
        return True
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in name):
        return True
    return bool(_RE_OBF_SHORT.match(name))


def _read_us_heap_strings(us_heap: bytes) -> list[str]:
    """Parse ECMA-335 #US (User Strings) heap into plaintext UTF-16LE strings."""
    out: list[str] = []
    pos = 1
    limit = len(us_heap)
    while pos < limit:
        first = us_heap[pos]
        if (first & 0x80) == 0:
            blob_len, hdr = first, 1
        elif (first & 0xC0) == 0x80 and pos + 1 < limit:
            blob_len = ((first & 0x3F) << 8) | us_heap[pos + 1]
            hdr = 2
        elif (first & 0xE0) == 0xC0 and pos + 3 < limit:
            blob_len = ((first & 0x1F) << 24) | (us_heap[pos + 1] << 16) | (us_heap[pos + 2] << 8) | us_heap[pos + 3]
            hdr = 4
        else:
            break
        pos += hdr
        if blob_len <= 1 or pos + blob_len > limit:
            pos += max(0, blob_len)
            continue
        raw = us_heap[pos:pos + blob_len - 1]
        pos += blob_len
        if len(raw) >= 2 and len(raw) % 2 == 0:
            text = raw.decode("utf-16-le", errors="ignore").strip()
            if len(text) >= 4 and sum(1 for c in text if c.isprintable()) >= len(text) * 0.8:
                out.append(text)
    return out


def _audit_dotnet_metadata(img: PEImage) -> tuple[DotNetAudit | None, set[str]]:
    clr_rva, clr_size = img.directory(DIR_CLR)
    if not clr_rva or clr_size < 16:
        return None, set()
    try:
        cli_hdr = img.read(clr_rva, min(clr_size, 72))
        md_rva, md_size = struct.unpack_from("<II", cli_hdr, 8)
        md = img.read(md_rva, md_size)
    except Exception:  # noqa: BLE001
        return None, set()
    if len(md) < 24 or md[:4] != b"BSJB":
        return None, set()

    ver_len = struct.unpack_from("<I", md, 12)[0]
    pos = 16 + ((ver_len + 3) & ~3)
    if pos + 4 > len(md):
        return None, set()
    num_streams = struct.unpack_from("<H", md, pos + 2)[0]
    pos += 4
    streams: dict[str, tuple[int, int]] = {}
    for _ in range(num_streams):
        if pos + 8 > len(md):
            break
        s_off, s_size = struct.unpack_from("<II", md, pos)
        pos += 8
        nul = md.find(b"\0", pos)
        if nul == -1:
            break
        streams[md[pos:nul].decode("latin-1", errors="replace")] = (s_off, s_size)
        pos = (nul + 4) & ~3

    strings_heap = _slice_stream(md, streams.get("#Strings"))
    us_heap = _slice_stream(md, streams.get("#US"))
    tilde = _slice_stream(md, streams.get("#~") or streams.get("#-"))
    all_strings = {s.decode("utf-8", errors="replace") for s in strings_heap.split(b"\0") if s}
    if len(tilde) < 24:
        return None, all_strings

    return _walk_dotnet_tables(tilde, strings_heap, us_heap, all_strings), all_strings


def _walk_dotnet_tables(
    tilde: bytes,
    strings_heap: bytes,
    us_heap: bytes,
    all_strings: set[str],
) -> DotNetAudit | None:
    heap_sizes = tilde[6]
    str_sz = 4 if (heap_sizes & 0x01) else 2
    guid_sz = 4 if (heap_sizes & 0x02) else 2
    blob_sz = 4 if (heap_sizes & 0x04) else 2
    str_fmt = "<I" if str_sz == 4 else "<H"
    valid_mask = struct.unpack_from("<Q", tilde, 8)[0]

    pos = 24
    rc: dict[int, int] = {}
    for tid in range(64):
        if valid_mask & (1 << tid):
            if pos + 4 > len(tilde):
                return None
            rc[tid] = struct.unpack_from("<I", tilde, pos)[0]
            pos += 4

    offsets: dict[int, int] = {}
    for tid in range(0x09):
        if tid not in rc:
            continue
        offsets[tid] = pos
        width = _table_row_size(tid, rc, str_sz, guid_sz, blob_sz)
        if width is None:
            return None
        pos += width * rc[tid]

    # TypeDef (0x02): [Flags:4][Name:str][Namespace:str]...
    total_types, obf_types = 0, 0
    exposed_types: list[str] = []
    if 0x02 in offsets:
        w = _table_row_size(0x02, rc, str_sz, guid_sz, blob_sz) or 0
        base = offsets[0x02]
        for i in range(rc[0x02]):
            row = base + i * w
            if row + 4 + str_sz * 2 > len(tilde):
                break
            name = _read_heap_string(strings_heap, struct.unpack_from(str_fmt, tilde, row + 4)[0])
            ns = _read_heap_string(strings_heap, struct.unpack_from(str_fmt, tilde, row + 4 + str_sz)[0])
            if name == "<Module>":
                continue
            total_types += 1
            if _is_obfuscated_name(name):
                obf_types += 1
            elif len(exposed_types) < 30:
                exposed_types.append(f"{ns}.{name}" if ns else name)

    # MethodDef (0x06): [RVA:4][ImplFlags:2][Flags:2][Name:str]...
    total_methods, obf_methods = 0, 0
    if 0x06 in offsets:
        w = _table_row_size(0x06, rc, str_sz, guid_sz, blob_sz) or 0
        base = offsets[0x06]
        for i in range(rc[0x06]):
            row = base + i * w
            if row + 8 + str_sz > len(tilde):
                break
            name = _read_heap_string(strings_heap, struct.unpack_from(str_fmt, tilde, row + 8)[0])
            if name in _IGNORED_METHOD_NAMES or name.startswith(("get_", "set_", "add_", "remove_")):
                continue
            total_methods += 1
            if _is_obfuscated_name(name):
                obf_methods += 1

    # Param (0x08): [Flags:2][Sequence:2][Name:str]
    total_params, stripped_params = 0, 0
    if 0x08 in offsets:
        w = _table_row_size(0x08, rc, str_sz, guid_sz, blob_sz) or 0
        base = offsets[0x08]
        for i in range(rc[0x08]):
            row = base + i * w
            if row + 4 + str_sz > len(tilde):
                break
            seq = struct.unpack_from("<H", tilde, row + 2)[0]
            if seq == 0:
                continue
            total_params += 1
            name = _read_heap_string(strings_heap, struct.unpack_from(str_fmt, tilde, row + 4)[0])
            if not name or _is_obfuscated_name(name):
                stripped_params += 1

    user_strings = _read_us_heap_strings(us_heap)
    dedup_us = list(dict.fromkeys(user_strings))
    dedup_us.sort(key=len, reverse=True)

    leak_attrs = tuple(sorted(
        a for a in ("DebuggableAttribute", "AsyncStateMachineAttribute", "IteratorStateMachineAttribute",
                    "TupleElementNamesAttribute") if a in all_strings
    ))

    return DotNetAudit(
        total_types=total_types,
        obfuscated_types=obf_types,
        total_methods=total_methods,
        obfuscated_methods=obf_methods,
        total_fields=rc.get(0x04, 0),
        total_params=total_params,
        stripped_params=stripped_params,
        total_user_strings=len(user_strings),
        exposed_user_strings=tuple(dedup_us[:35]),
        exposed_type_names=tuple(exposed_types),
        leaked_attributes=leak_attrs,
    )


# --------------------------------------------------------------------------- scoring & recommendations

def _score_and_recommend(
    report: ProtectionReport,
    compiler: CompilerInfo,
    anti_tamper: AntiTamperVerify,
    dn: DotNetAudit | None,
) -> tuple[int, tuple[tuple[str, str], ...]]:
    score = 0
    recs: list[tuple[str, str]] = []
    names = {f.name for f in report.findings}

    # Native / Packer / Protector layer (up to 35 pts)
    if "MusoftShield Native Loader (.NET Framework)" in names or "MusoftShield Native Bundle (.NET 6/8/9)" in names:
        score += 35
    elif "MusoftShield Code Virtualization" in names:
        score += 30
    elif any(f.category in ("Protector", "Packer") for f in report.findings):
        score += 22
    elif any(f.category == "Obfuscator" for f in report.findings):
        score += 12
    else:
        recs.append(("High", "No packer, protector, or obfuscator detected - binary is exposed to static analysis."))

    # Integrity / Anti-Tamper & Anti-Debug (up to 25 pts)
    if anti_tamper.status == "VALID":
        score += 15
        recs.append(("OK", f"MusoftShield Anti-Tamper SHA-256 verified VALID (offset 0x{anti_tamper.offset:X})."))
    elif anti_tamper.status == "TAMPERED":
        recs.append(("High", f"MusoftShield Anti-Tamper SHA-256 MISMATCH (stored {anti_tamper.stored_prefix} != computed {anti_tamper.computed_prefix}) - file was modified!"))
    elif report.is_dotnet and not report.musoft_profile.startswith("Hard + Native"):
        recs.append(("Medium", "No binary Anti-Tamper integrity stamp detected."))

    if any(f.category == "Anti-Analysis" and "Anti-Debug" in f.name for f in report.findings):
        score += 10

    # .NET metadata & string protection (up to 25 pts)
    if dn is not None:
        if dn.type_rename_pct >= 80:
            score += 10
        elif dn.total_types > 0:
            recs.append(("Medium", f"Only {dn.type_rename_pct:.0f}% of .NET types are renamed ({dn.total_types - dn.obfuscated_types} readable type names exposed)."))

        if dn.total_user_strings == 0:
            score += 10
        elif dn.total_user_strings <= 5:
            score += 6
            recs.append(("Low", f"{dn.total_user_strings} plaintext string(s) remain in #US heap."))
        else:
            recs.append(("High", f"{dn.total_user_strings} plaintext user strings exposed in .NET #US heap - verify String Encryption coverage."))

        if not dn.leaked_attributes:
            score += 5
        else:
            recs.append(("Low", f"Compiler/debug attributes still present: {', '.join(dn.leaked_attributes)}."))
    else:
        if report.overall_entropy >= 7.2 or report.overlay_entropy >= 7.2:
            score += 20

    # PE Hardening & Debug hygiene (up to 15 pts)
    hard_map = {k: v for k, v, _ in report.hardening}
    if hard_map.get("ASLR (Dynamic Base)"):
        score += 5
    else:
        recs.append(("Low", "ASLR (Dynamic Base) is disabled."))
    if hard_map.get("DEP / NX Compat"):
        score += 5
    if not compiler.pdb_path:
        score += 5
    else:
        recs.append(("Medium", f"Debug directory leaks local PDB path: {compiler.pdb_path}"))

    return min(100, score), tuple(recs)


# --------------------------------------------------------------------------- public entry points

def analyze_deep_audit(img: PEImage, report: ProtectionReport) -> DeepAuditReport:
    """Run deep PE/NET audit, hashes, compiler detection, entropy curve, anomalies, and scoring."""
    data = img.data
    rich_hash, rich_entries = _parse_rich_header(img)
    hashes = FileHashes(
        md5=hashlib.md5(data).hexdigest(),
        sha1=hashlib.sha1(data).hexdigest(),
        sha256=hashlib.sha256(data).hexdigest(),
        imphash=_compute_imphash(img),
        rich_hash=rich_hash,
    )
    compiler = _detect_compiler(img, rich_entries)
    curve = compute_entropy_curve(data, buckets=128)
    anomalies = tuple(_scan_anomalies(img, report, compiler.pdb_path))
    anti_tamper = verify_musoft_antitamper(data)
    dn_audit, dn_strings = _audit_dotnet_metadata(img)
    capabilities = tuple(_classify_capabilities(img, dn_strings))
    urls = _extract_urls(data)
    score, recs = _score_and_recommend(report, compiler, anti_tamper, dn_audit)

    return DeepAuditReport(
        hashes=hashes,
        compiler=compiler,
        entropy_curve=curve,
        anomalies=anomalies,
        capabilities=capabilities,
        anti_tamper=anti_tamper,
        dotnet_audit=dn_audit,
        urls=urls,
        score=score,
        recommendations=recs,
    )


def compare_protections(
    before_img: PEImage,
    after_img: PEImage,
    before_name: str = "Before",
    after_name: str = "After",
) -> ProtectionDiff:
    """Compare an unprotected baseline binary against a protected output binary."""
    from .protections import analyze_protections

    rep_b = analyze_protections(before_img)
    rep_a = analyze_protections(after_img)
    aud_b = analyze_deep_audit(before_img, rep_b)
    aud_a = analyze_deep_audit(after_img, rep_a)

    names_b = {f.name for f in rep_b.findings}
    names_a = {f.name for f in rep_a.findings}
    added = tuple(sorted(names_a - names_b))
    removed = tuple(sorted(names_b - names_a))

    size_delta = rep_a.file_size - rep_b.file_size
    size_pct = (size_delta * 100.0 / rep_b.file_size) if rep_b.file_size else 0.0
    ent_delta = rep_a.overall_entropy - rep_b.overall_entropy
    score_delta = aud_a.score - aud_b.score

    metrics: list[tuple[str, str, str, str]] = [
        ("Protection Score", f"{aud_b.score}/100", f"{aud_a.score}/100", f"{score_delta:+d}"),
        ("File Size", f"{rep_b.file_size:,} B", f"{rep_a.file_size:,} B", f"{size_delta:+,} B ({size_pct:+.1f}%)"),
        ("Overall Entropy", f"{rep_b.overall_entropy:.2f}", f"{rep_a.overall_entropy:.2f}", f"{ent_delta:+.2f}"),
        ("Overlay Size", f"{rep_b.overlay_size:,} B", f"{rep_a.overlay_size:,} B", f"{rep_a.overlay_size - rep_b.overlay_size:+,} B"),
        ("PDB Path Leaked", "Yes" if aud_b.compiler.pdb_path else "No", "Yes" if aud_a.compiler.pdb_path else "No",
         "Fixed" if aud_b.compiler.pdb_path and not aud_a.compiler.pdb_path else "-"),
        ("Anti-Tamper Verify", aud_b.anti_tamper.status, aud_a.anti_tamper.status, "-"),
    ]

    if aud_b.dotnet_audit or aud_a.dotnet_audit:
        db, da = aud_b.dotnet_audit, aud_a.dotnet_audit
        us_b = db.total_user_strings if db else 0
        us_a = da.total_user_strings if da else 0
        us_red = f"-{((us_b - us_a) * 100.0 / us_b):.0f}%" if us_b > 0 and us_a <= us_b else f"{us_a - us_b:+d}"
        metrics.append(("Plaintext #US Strings", str(us_b), str(us_a), us_red))

        tr_b = f"{db.type_rename_pct:.0f}%" if db else "N/A (Native)"
        tr_a = f"{da.type_rename_pct:.0f}%" if da else "N/A (Native)"
        metrics.append(("Type Renaming %", tr_b, tr_a, "-"))

        mr_b = f"{db.method_rename_pct:.0f}%" if db else "N/A (Native)"
        mr_a = f"{da.method_rename_pct:.0f}%" if da else "N/A (Native)"
        metrics.append(("Method Renaming %", mr_b, mr_a, "-"))

    return ProtectionDiff(
        before_name=before_name,
        after_name=after_name,
        size_before=rep_b.file_size,
        size_after=rep_a.file_size,
        entropy_before=rep_b.overall_entropy,
        entropy_after=rep_a.overall_entropy,
        score_before=aud_b.score,
        score_after=aud_a.score,
        added_protections=added,
        removed_protections=removed,
        metrics=tuple(metrics),
    )

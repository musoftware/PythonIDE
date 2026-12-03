"""Static protection, packer, obfuscator, and hardening analyzer for Windows PE / .NET binaries.

Detects:
- General native packers / protectors (UPX, VMProtect, Themida, Enigma, ASPack, MPRESS, PECompact,
  PyInstaller, Nuitka, .NET Single-File Bundle, installers, etc.)
- General .NET obfuscators (ConfuserEx, .NET Reactor, SmartAssembly, Dotfuscator, Babel,
  Crypto Obfuscator, Eazfuscator.NET, Costura.Fody, etc.)
- MusoftShield (CsharpObfuscator) protections in detail: NetFx native C++ loader trailer,
  .NET 6/8/9 native single-file bundle, SHA-256 anti-tamper stamp, VM binary-hash key-binding,
  multi-node code virtualization, masked native XTEA cipher, method body vault, resource
  encryption, embedded DLL bundler, multi-vector anti-debug, zero-width renaming, licensing SDK
- PE security hardening (ASLR, High-Entropy VA, DEP/NX, CFG, Force Integrity, No SEH, Authenticode,
  TLS callbacks) and per-section Shannon entropy heuristics.

Pure Python, zero third-party dependencies.
"""
from __future__ import annotations

import math
import re
import struct
from collections import Counter
from dataclasses import dataclass

from .image import (
    DIR_CLR,
    DIR_SECURITY,
    DIR_TLS,
    DLLCHAR_DYNAMIC_BASE,
    DLLCHAR_GUARD_CF,
    DLLCHAR_NX_COMPAT,
    PEImage,
    Section,
)

# --------------------------------------------------------------------------- constants / signatures

DLLCHAR_HIGH_ENTROPY_VA = 0x0020
DLLCHAR_FORCE_INTEGRITY = 0x0080
DLLCHAR_NO_SEH = 0x0400

# MusoftShield (CsharpObfuscator) exact binary markers
_MS_NETFX_MAGIC_BASE = 0x534D4E4658303236
_MS_AT_MARKER = bytes([
    0xA7, 0x1C, 0x3F, 0x9E, 0x5B, 0xD2, 0x84, 0x60,
    0xF1, 0x0C, 0x33, 0xBE, 0x77, 0x19, 0xCA, 0x45,
])
_MS_AT_MARKER_XOR5A = bytes(b ^ 0x5A for b in _MS_AT_MARKER)
_MS_VM_KEY_MARKER = bytes([
    0xD4, 0x62, 0x91, 0x0B, 0xE8, 0x4F, 0x73, 0x2A,
    0x59, 0xC1, 0x8E, 0x16, 0xB3, 0x3D, 0xA2, 0x7C,
])
_DOTNET_BUNDLE_SIG = bytes([
    0x8B, 0x12, 0x02, 0xB9, 0x6A, 0x61, 0x20, 0x38,
    0x72, 0x7B, 0x93, 0x02, 0x14, 0xD7, 0xA0, 0x32,
    0x13, 0xF5, 0xB9, 0xE6, 0xEF, 0xAE, 0x33, 0x18,
    0xEE, 0x3B, 0x2D, 0xCE, 0x24, 0xB3, 0x6A, 0xAE,
])
_PYINSTALLER_COOKIE = b"MEI\x0c\x0b\x0a\x0b\x0e"

_ZERO_WIDTH_CHARS = frozenset("\u200b\u200c\u200d\ufeff")
_MS_ANTIDEBUG_ZW_TYPE = "\u200d\u200b\ufeff\u200c"

_RE_MS_VM_PACK = re.compile(r"^\x02[0-9a-f]{16}$")
_RE_MS_VM_NATIVE = re.compile(r"^\x03[0-9a-f]{12}$")
_RE_MS_METHOD_VAULT = re.compile(r"^\x04[0-9a-f]{6,8}\.[0-9a-f]{8}$")
_RE_MS_EMBEDDED_DLL = re.compile(r"^\x04[0-9a-f]{6}\..+")
_RE_MS_SCRUBBED_HEX = re.compile(r"^_7[6-9a-f][0-9a-f]$")
_RE_MS_CARRIER = re.compile(rb"_ms[0-9a-f]{8}\.(?:dll|runtimeconfig\.json|deps\.json)")

# Section-name packer / protector lookup table: (section_prefix_lower, name, category, detail)
_SECTION_SIGNATURES: tuple[tuple[str, str, str, str], ...] = (
    ("upx0", "UPX", "Packer", "UPX executable packer section"),
    ("upx1", "UPX", "Packer", "UPX executable packer section"),
    ("upx2", "UPX", "Packer", "UPX executable packer section"),
    (".vmp0", "VMProtect", "Protector", "VMProtect virtualized/packed section"),
    (".vmp1", "VMProtect", "Protector", "VMProtect virtualized/packed section"),
    (".vmp2", "VMProtect", "Protector", "VMProtect virtualized/packed section"),
    (".themida", "Themida / WinLicense", "Protector", "Oreans Themida / WinLicense section"),
    (".winlice", "Themida / WinLicense", "Protector", "Oreans WinLicense section"),
    (".enigma1", "Enigma Protector", "Protector", "Enigma Protector section"),
    (".enigma2", "Enigma Protector", "Protector", "Enigma Protector section"),
    (".aspack", "ASPack", "Packer", "ASPack executable packer section"),
    (".adata", "ASPack", "Packer", "ASPack data section"),
    (".aspr", "ASProtect", "Protector", "ASProtect section"),
    (".mpress1", "MPRESS", "Packer", "MPRESS executable packer section"),
    (".mpress2", "MPRESS", "Packer", "MPRESS executable packer section"),
    ("pec2", "PECompact", "Packer", "PECompact packer section"),
    (".petite", "Petite", "Packer", "Petite packer section"),
    (".nsp0", "NSPack", "Packer", "NSPack packer section"),
    (".nsp1", "NSPack", "Packer", "NSPack packer section"),
    (".rlpack", "RLPack", "Packer", "RLPack packer section"),
    (".obsidiu", "Obsidium", "Protector", "Obsidium protector section"),
)

# .NET obfuscator metadata string markers: (substring, name, category, confidence)
_DOTNET_OBFUSCATOR_MARKERS: tuple[tuple[str, str, str, str], ...] = (
    ("ConfusedByAttribute", "ConfuserEx", "Obfuscator", "High"),
    ("KoiVM", "ConfuserEx (KoiVM)", "Protector", "High"),
    ("SmartAssembly.Attributes.PoweredByAttribute", "SmartAssembly", "Obfuscator", "High"),
    ("DotfuscatorAttribute", "Dotfuscator", "Obfuscator", "High"),
    ("BabelAttribute", "Babel Obfuscator", "Obfuscator", "High"),
    ("BabelObfuscatorAttribute", "Babel Obfuscator", "Obfuscator", "High"),
    ("CryptoObfuscator", "Crypto Obfuscator", "Obfuscator", "High"),
    ("Eazfuscator", "Eazfuscator.NET", "Obfuscator", "High"),
    ("ObfuscatedByGoliath", "Goliath.NET", "Obfuscator", "High"),
    ("ObfuscatedByAgile", "Agile.NET", "Obfuscator", "High"),
    ("Xenocode.Client.Attributes", "Xenocode Postbuild", "Obfuscator", "High"),
    ("DeepSeaObfuscator", "DeepSea Obfuscator", "Obfuscator", "High"),
    ("NETReactor", ".NET Reactor", "Protector", "High"),
    ("Eziriz", ".NET Reactor", "Protector", "Medium"),
    ("Costura.AssemblyLoader", "Costura.Fody", "Bundler", "High"),
)

_ANTIDEBUG_APIS = frozenset({
    "IsDebuggerPresent",
    "CheckRemoteDebuggerPresent",
    "NtQueryInformationProcess",
    "NtSetInformationThread",
    "OutputDebugStringA",
    "OutputDebugStringW",
    "GetTickCount64",
    "QueryPerformanceCounter",
    "AddVectoredExceptionHandler",
})

_DYNAMIC_MEM_APIS = frozenset({
    "VirtualProtect",
    "VirtualProtectEx",
    "VirtualAlloc",
    "VirtualAllocEx",
    "WriteProcessMemory",
    "NtUnmapViewOfSection",
})


# --------------------------------------------------------------------------- data models

@dataclass(frozen=True)
class ProtectionFinding:
    category: str
    name: str
    confidence: str
    detail: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class SectionEntropy:
    name: str
    raw_size: int
    vsize: int
    flags: str
    entropy: float
    assessment: str


@dataclass(frozen=True)
class DotNetMetadataInfo:
    runtime_version: str
    streams: tuple[str, ...]
    strings: tuple[str, ...]
    manifest_resources: tuple[str, ...]


@dataclass(frozen=True)
class ProtectionReport:
    file_size: int
    overall_entropy: float
    overlay_size: int
    overlay_entropy: float
    is_dotnet: bool
    is_signed: bool
    has_tls_callbacks: bool
    dotnet_version: str
    hardening: tuple[tuple[str, bool, str], ...]
    sections: tuple[SectionEntropy, ...]
    findings: tuple[ProtectionFinding, ...]
    musoft_profile: str = ""

    def summary_line(self) -> str:
        """Compact one-line summary for the PE Workbench banner."""
        primary = [
            f for f in self.findings
            if f.category in ("Protector", "Packer", "Obfuscator", "Bundler")
        ]
        if self.musoft_profile:
            return f"Protected: MusoftShield ({self.musoft_profile})"
        if primary:
            names = list(dict.fromkeys(f.name for f in primary))[:3]
            return f"Protection: {', '.join(names)}"
        if self.overall_entropy >= 7.2:
            return f"High entropy ({self.overall_entropy:.2f}) - possibly packed/encrypted"
        return "No known packer/obfuscator detected"

    def to_text(self, filename: str = "", audit=None) -> str:
        """Render a clean, human-readable text report (optionally with deep audit details)."""
        lines: list[str] = []
        if filename:
            lines.append(f"Protection Analysis Report: {filename}")
        else:
            lines.append("Protection Analysis Report")
        lines.append("=" * 64)
        lines.append(f"Summary:         {self.summary_line()}")
        if audit is not None:
            lines.append(f"Protection Score:{audit.score:>4d} / 100")
            lines.append(f"Anti-Tamper:     {audit.anti_tamper.status}")
            lines.append(f"Toolchain:       {audit.compiler.toolchain} (Linker {audit.compiler.linker_version})")
            if audit.compiler.pdb_path:
                lines.append(f"PDB Path Leak:   {audit.compiler.pdb_path}")
            lines.append(f"SHA-256:         {audit.hashes.sha256}")
            lines.append(f"MD5:             {audit.hashes.md5}")
            if audit.hashes.imphash:
                lines.append(f"Imphash:         {audit.hashes.imphash}")
            if audit.hashes.rich_hash:
                lines.append(f"Rich Hash:       {audit.hashes.rich_hash}")
        lines.append(f"File size:       {self.file_size:,} bytes")
        lines.append(f"Overall entropy: {self.overall_entropy:.2f} / 8.00")
        if self.overlay_size:
            lines.append(f"Overlay:         {self.overlay_size:,} bytes (entropy {self.overlay_entropy:.2f})")
        lines.append(f".NET assembly:   {'Yes (' + self.dotnet_version + ')' if self.is_dotnet else 'No (Native PE)'}")
        lines.append(f"Authenticode:    {'Signed' if self.is_signed else 'Unsigned'}")
        lines.append(f"TLS callbacks:   {'Present' if self.has_tls_callbacks else 'None'}")

        lines.append("")
        lines.append(f"Detected Protections & Indicators ({len(self.findings)}):")
        if not self.findings:
            lines.append("  None detected.")
        for f in self.findings:
            lines.append(f"  [{f.category}] {f.name} ({f.confidence}) - {f.detail}")
            for ev in f.evidence:
                lines.append(f"      - {ev}")

        if audit is not None and audit.recommendations:
            lines.append("")
            lines.append("Audit Recommendations:")
            for sev, text in audit.recommendations:
                lines.append(f"  [{sev:<6}] {text}")

        if audit is not None and audit.dotnet_audit is not None:
            dn = audit.dotnet_audit
            lines.append("")
            lines.append(".NET Protection Coverage & Leaks:")
            lines.append(f"  Types renamed:       {dn.obfuscated_types}/{dn.total_types} ({dn.type_rename_pct:.0f}%)")
            lines.append(f"  Methods renamed:     {dn.obfuscated_methods}/{dn.total_methods} ({dn.method_rename_pct:.0f}%)")
            lines.append(f"  Params stripped:     {dn.stripped_params}/{dn.total_params} ({dn.param_strip_pct:.0f}%)")
            lines.append(f"  Plaintext #US count: {dn.total_user_strings}")
            if dn.exposed_user_strings:
                lines.append("  Sample leaked #US strings:")
                for s in dn.exposed_user_strings[:10]:
                    lines.append(f"    - {s[:100]}")

        if audit is not None and audit.anomalies:
            lines.append("")
            lines.append(f"PE Anomalies ({len(audit.anomalies)}):")
            for a in audit.anomalies:
                lines.append(f"  [{a.severity}] {a.title}: {a.detail}")

        if audit is not None and audit.capabilities:
            lines.append("")
            lines.append("API Capabilities:")
            for cap in audit.capabilities:
                lines.append(f"  [{cap.risk}] {cap.category}: {', '.join(cap.apis)}")

        lines.append("")
        lines.append("PE Hardening:")
        for label, enabled, note in self.hardening:
            state = "ON " if enabled else "OFF"
            lines.append(f"  [{state}] {label:<22} {note}")

        lines.append("")
        lines.append("Section Entropy:")
        lines.append(f"  {'Name':<10}{'RawSize':>10}{'VSize':>10}  {'Flags':<5}  {'Entropy':>7}  Assessment")
        for s in self.sections:
            lines.append(
                f"  {s.name:<10}{s.raw_size:>10X}{s.vsize:>10X}  {s.flags:<5}  {s.entropy:>7.2f}  {s.assessment}"
            )
        return "\n".join(lines)


# --------------------------------------------------------------------------- entropy & helpers

def shannon_entropy(data: bytes | bytearray | memoryview) -> float:
    """Compute Shannon entropy in bits per byte (0.0 to 8.0)."""
    length = len(data)
    if length == 0:
        return 0.0
    counts = Counter(data)
    inv_len = 1.0 / length
    return -sum((c * inv_len) * math.log2(c * inv_len) for c in counts.values())


def _assess_entropy(entropy: float, raw_size: int) -> str:
    if raw_size == 0:
        return "Empty (virtual only)"
    if entropy >= 7.2:
        return "Compressed / Encrypted"
    if entropy >= 6.5:
        return "High (dense code/data)"
    if entropy < 1.5:
        return "Very low (sparse/padding)"
    return "Normal"


def _fnv1a_32(data: bytes | bytearray) -> int:
    h = 2166136261
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def _section_bytes(img: PEImage, sec: Section) -> bytes:
    if sec.raw_size == 0 or sec.raw_ptr >= len(img.data):
        return b""
    end = min(len(img.data), sec.raw_ptr + sec.raw_size)
    return bytes(img.data[sec.raw_ptr:end])


def _has_tls_callbacks(img: PEImage) -> bool:
    rva, size = img.directory(DIR_TLS)
    if not rva or size < (40 if img.is64 else 24):
        return False
    try:
        raw = img.read(rva, 40 if img.is64 else 24)
        cb_va = struct.unpack_from("<Q" if img.is64 else "<I", raw, 24 if img.is64 else 12)[0]
        if not cb_va or not img.valid_va(cb_va):
            return False
        first_cb = struct.unpack_from("<Q" if img.is64 else "<I", img.read_va(cb_va, img.ptr_size), 0)[0]
        return first_cb != 0
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- minimal .NET metadata reader

def _parse_dotnet_metadata(img: PEImage) -> DotNetMetadataInfo | None:
    """Read CLR metadata root, stream names, #Strings heap, and ManifestResource names."""
    clr_rva, clr_size = img.directory(DIR_CLR)
    if not clr_rva or clr_size < 16:
        return None
    try:
        cli_hdr = img.read(clr_rva, min(clr_size, 72))
        if len(cli_hdr) < 16:
            return None
        md_rva, md_size = struct.unpack_from("<II", cli_hdr, 8)
        if not md_rva or md_size < 20:
            return None
        md = img.read(md_rva, md_size)
    except Exception:  # noqa: BLE001
        return None

    if len(md) < 20 or md[:4] != b"BSJB":
        return None

    ver_len = struct.unpack_from("<I", md, 12)[0]
    if 16 + ver_len + 4 > len(md):
        return None
    runtime_ver = md[16:16 + ver_len].split(b"\0", 1)[0].decode("utf-8", errors="replace")

    pos = 16 + ((ver_len + 3) & ~3)
    if pos + 4 > len(md):
        return None
    num_streams = struct.unpack_from("<H", md, pos + 2)[0]
    pos += 4

    streams: dict[str, tuple[int, int]] = {}
    stream_order: list[str] = []
    for _ in range(num_streams):
        if pos + 8 > len(md):
            break
        s_off, s_size = struct.unpack_from("<II", md, pos)
        pos += 8
        nul = md.find(b"\0", pos)
        if nul == -1:
            break
        name = md[pos:nul].decode("latin-1", errors="replace")
        pos = (nul + 4) & ~3
        streams[name] = (s_off, s_size)
        stream_order.append(name)

    strings_heap = _slice_stream(md, streams.get("#Strings"))
    strings_list = _extract_strings_heap(strings_heap)
    tilde_heap = _slice_stream(md, streams.get("#~") or streams.get("#-"))
    resources = _extract_manifest_resources(tilde_heap, strings_heap)
    return DotNetMetadataInfo(
        runtime_version=runtime_ver,
        streams=tuple(stream_order),
        strings=tuple(strings_list),
        manifest_resources=tuple(resources),
    )


def _slice_stream(md: bytes, bounds: tuple[int, int] | None) -> bytes:
    if not bounds:
        return b""
    off, size = bounds
    if off < 0 or off >= len(md):
        return b""
    return md[off:min(len(md), off + size)]


def _extract_strings_heap(heap: bytes) -> list[str]:
    if not heap:
        return []
    out: list[str] = []
    for raw in heap.split(b"\0"):
        if raw:
            out.append(raw.decode("utf-8", errors="replace"))
    return out


def _read_heap_string(heap: bytes, offset: int) -> str:
    if offset <= 0 or offset >= len(heap):
        return ""
    end = heap.find(b"\0", offset)
    raw = heap[offset:] if end == -1 else heap[offset:end]
    return raw.decode("utf-8", errors="replace")


def _coded_index_size(row_counts: dict[int, int], tables: tuple[int, ...], tag_bits: int) -> int:
    max_rows = max((row_counts.get(t, 0) for t in tables), default=0)
    return 4 if max_rows >= (1 << (16 - tag_bits)) else 2


def _table_index_size(row_counts: dict[int, int], table_id: int) -> int:
    return 4 if row_counts.get(table_id, 0) >= 0x10000 else 2


def _table_row_size(table_id: int, rc: dict[int, int], str_sz: int, guid_sz: int, blob_sz: int) -> int | None:
    """Return byte width of one ECMA-335 metadata table row up to ManifestResource (0x28)."""
    t = lambda tid: _table_index_size(rc, tid)
    c = lambda tids, bits: _coded_index_size(rc, tids, bits)
    res_scope = c((0x00, 0x1A, 0x23, 0x01), 2)
    tdor = c((0x02, 0x01, 0x1B), 2)
    has_const = c((0x04, 0x08, 0x17), 2)
    has_ca = c((0x06, 0x04, 0x01, 0x02, 0x08, 0x09, 0x0A, 0x00, 0x0E, 0x17, 0x14, 0x11, 0x1A, 0x1B, 0x20, 0x23, 0x26, 0x27, 0x28), 5)
    ca_type = c((0x06, 0x0A), 3)
    has_fm = c((0x04, 0x08), 1)
    has_decl = c((0x02, 0x06, 0x20), 2)
    mr_parent = c((0x02, 0x01, 0x1A, 0x06, 0x1B), 3)
    has_sem = c((0x14, 0x17), 1)
    mdor = c((0x06, 0x0A), 1)
    mf = c((0x04, 0x06), 1)
    impl = c((0x26, 0x23, 0x27), 2)

    widths = {
        0x00: 2 + str_sz + guid_sz * 3,                 # Module
        0x01: res_scope + str_sz * 2,                   # TypeRef
        0x02: 4 + str_sz * 2 + tdor + t(0x04) + t(0x06),  # TypeDef
        0x03: t(0x04),                                  # FieldPtr
        0x04: 2 + str_sz + blob_sz,                     # Field
        0x05: t(0x06),                                  # MethodPtr
        0x06: 4 + 2 + 2 + str_sz + blob_sz + t(0x08),   # MethodDef
        0x07: t(0x08),                                  # ParamPtr
        0x08: 2 + 2 + str_sz,                           # Param
        0x09: t(0x02) + tdor,                           # InterfaceImpl
        0x0A: mr_parent + str_sz + blob_sz,             # MemberRef
        0x0B: 2 + has_const + blob_sz,                  # Constant
        0x0C: has_ca + ca_type + blob_sz,               # CustomAttribute
        0x0D: has_fm + blob_sz,                         # FieldMarshal
        0x0E: 2 + has_decl + blob_sz,                   # DeclSecurity
        0x0F: 2 + 4 + t(0x02),                          # ClassLayout
        0x10: 4 + t(0x04),                              # FieldLayout
        0x11: blob_sz,                                  # StandAloneSig
        0x12: t(0x02) + t(0x14),                        # EventMap
        0x13: t(0x14),                                  # EventPtr
        0x14: 2 + str_sz + tdor,                        # Event
        0x15: t(0x02) + t(0x17),                        # PropertyMap
        0x16: t(0x17),                                  # PropertyPtr
        0x17: 2 + str_sz + blob_sz,                     # Property
        0x18: 2 + t(0x06) + has_sem,                    # MethodSemantics
        0x19: t(0x02) + mdor * 2,                       # MethodImpl
        0x1A: str_sz,                                   # ModuleRef
        0x1B: blob_sz,                                  # TypeSpec
        0x1C: 2 + mf + str_sz + t(0x1A),                # ImplMap
        0x1D: 4 + t(0x04),                              # FieldRVA
        0x1E: 4 + 4,                                    # ENCLog
        0x1F: 4,                                        # ENCMap
        0x20: 4 + 8 + 4 + blob_sz + str_sz * 2,         # Assembly
        0x21: 4,                                        # AssemblyProcessor
        0x22: 12,                                       # AssemblyOS
        0x23: 8 + 4 + blob_sz + str_sz * 2 + blob_sz,   # AssemblyRef
        0x24: 4 + t(0x23),                              # AssemblyRefProcessor
        0x25: 12 + t(0x23),                             # AssemblyRefOS
        0x26: 4 + str_sz + blob_sz,                     # File
        0x27: 4 + 4 + str_sz * 2 + impl,                # ExportedType
        0x28: 4 + 4 + str_sz + impl,                    # ManifestResource
    }
    return widths.get(table_id)


def _extract_manifest_resources(tilde: bytes, strings_heap: bytes) -> list[str]:
    """Parse ECMA-335 #~ / #- table stream to read exact ManifestResource (0x28) names."""
    if len(tilde) < 24:
        return []
    heap_sizes = tilde[6]
    str_sz = 4 if (heap_sizes & 0x01) else 2
    guid_sz = 4 if (heap_sizes & 0x02) else 2
    blob_sz = 4 if (heap_sizes & 0x04) else 2
    valid_mask = struct.unpack_from("<Q", tilde, 8)[0]
    if not (valid_mask & (1 << 0x28)):
        return []

    pos = 24
    row_counts: dict[int, int] = {}
    for tid in range(64):
        if valid_mask & (1 << tid):
            if pos + 4 > len(tilde):
                return []
            row_counts[tid] = struct.unpack_from("<I", tilde, pos)[0]
            pos += 4

    for tid in range(0x28):
        if tid not in row_counts:
            continue
        width = _table_row_size(tid, row_counts, str_sz, guid_sz, blob_sz)
        if width is None:
            return []
        pos += width * row_counts[tid]

    res_count = row_counts.get(0x28, 0)
    res_width = _table_row_size(0x28, row_counts, str_sz, guid_sz, blob_sz)
    if res_width is None or pos + res_count * res_width > len(tilde):
        return []

    names: list[str] = []
    str_fmt = "<I" if str_sz == 4 else "<H"
    for i in range(res_count):
        row_off = pos + i * res_width
        name_idx = struct.unpack_from(str_fmt, tilde, row_off + 8)[0]
        name = _read_heap_string(strings_heap, name_idx)
        if name:
            names.append(name)
    return names


# --------------------------------------------------------------------------- MusoftShield detector

def _detect_musoft_netfx_trailer(data: bytes | bytearray) -> ProtectionFinding | None:
    """Verify exact 96-byte MusoftShield NetFx unmanaged C++ loader trailer at EOF."""
    if len(data) < 96:
        return None
    trailer = bytes(data[-96:])
    salt0 = struct.unpack_from("<Q", trailer, 0)[0]
    stored_magic = struct.unpack_from("<Q", trailer, 88)[0]
    if (stored_magic ^ salt0) != _MS_NETFX_MAGIC_BASE:
        return None

    stored_crc = struct.unpack_from("<I", trailer, 84)[0]
    if _fnv1a_32(trailer[:84]) != stored_crc:
        return None

    payload_off, payload_len, flags = struct.unpack_from("<QQI", trailer, 64)
    if payload_off + payload_len + 96 != len(data):
        return None

    subsys = "GUI" if (flags & 2) else "Console"
    thread_model = "STA" if (flags & 1) else "MTA"
    return ProtectionFinding(
        category="Protector",
        name="MusoftShield Native Loader (.NET Framework)",
        confidence="High",
        detail=f"Pure unmanaged C++ AES-256-CBC loader ({subsys}, {thread_model}, {payload_len:,} B encrypted payload)",
        evidence=(
            f"Verified 96-byte EOF trailer (FNV-1a CRC 0x{stored_crc:08X})",
            f"Encrypted payload offset 0x{payload_off:X}, size {payload_len:,} bytes",
            "Zero CLI header - payload decrypted in memory at runtime",
        ),
    )


def _detect_musoft_singlefile_bundle(data: bytes | bytearray) -> ProtectionFinding | None:
    """Detect MusoftShield .NET 6/8/9 native single-file bundle (_ms<8hex> carrier)."""
    if _DOTNET_BUNDLE_SIG not in data:
        return None
    matches = sorted({m.group(0).decode("ascii", errors="replace") for m in _RE_MS_CARRIER.finditer(data)})
    if not matches:
        return None
    return ProtectionFinding(
        category="Protector",
        name="MusoftShield Native Bundle (.NET 6/8/9)",
        confidence="High",
        detail="Encrypted .NET single-file native bundle with hardened carrier module",
        evidence=tuple(f"Carrier artifact: {m}" for m in matches[:6]),
    )


def _verify_antitamper_hash(data: bytes | bytearray, at_off: int) -> bool | None:
    """Zeroes the 32-byte hash slot right after the marker and recomputes SHA-256 over the whole file -
    True/False when that is checkable, None when the file is truncated at the slot."""
    slot = at_off + 16
    if slot + 32 > len(data):
        return None
    stored = bytes(data[slot:slot + 32])
    probe = bytearray(data)
    probe[slot:slot + 32] = bytes(32)
    import hashlib
    return hashlib.sha256(bytes(probe)).digest() == stored


def _looks_random_16(window: bytes | bytearray) -> bool:
    """High-uniqueness 16-byte filter: 16 random bytes have >= 12 distinct values >99.98% of the time
    (birthday paradox makes strict 16/16 fail ~38% of genuinely random CSPRNG markers)."""
    return len(set(window)) >= 12


def _index_16byte_windows(data: bytes | bytearray, step: int = 4) -> dict[bytes, int]:
    """Every *step*-aligned 16-byte window -> its first offset, one pass over the file. Looking a candidate
    up in this dict is O(1); without it, checking thousands of candidates against the file with
    ``bytes.find`` (O(n) each) turns an O(n) search into O(n * candidates) - slow on a large, densely
    encrypted file where "looks random" candidates are common."""
    index: dict[bytes, int] = {}
    for i in range(0, len(data) - 16 + 1, step):
        key = bytes(data[i:i + 16])
        if key not in index:
            index[key] = i
    return index


def _random_box_candidates(index: dict[bytes, int]) -> list[int]:
    """Offsets (from the index above) of all-distinct-byte 16-byte windows - candidates for one field of
    the VM key-binding box. Compressed / encrypted regions (this protector's own string and method
    encryption, code virtualization) also pass this cheap filter often; that is fine, the real gate is the
    exact byte match and SHA-256 check that follows, not this list by itself."""
    return [off for key, off in index.items() if _looks_random_16(key)]


def _find_verified_antitamper(data: bytes | bytearray) -> list[int]:
    """Offsets whose 32 bytes right after them are a SHA-256 of the whole file with that 32-byte slot
    zeroed - i.e. a verified AntiTamperStamp, not merely a byte match. Tries the fixed fallback marker
    first (older, already-shipped builds), and every occurrence of it, since a coincidental 16-byte match
    in a large encrypted/virtualized payload is possible and would otherwise fail verification silently."""
    return [off for off in _find_all_offsets(data, _MS_AT_MARKER) if _verify_antitamper_hash(data, off) is True]


def _detect_musoft_stamps(data: bytes | bytearray) -> list[ProtectionFinding]:
    """Detect MusoftShield Anti-Tamper SHA-256 stamp and VM binary-hash key-binding boxes.

    Since v2.7 (CreateRandomMarker in ObfuscationContext) both 16-byte markers are a fresh random value on
    every build, not the fixed AntiTamperStamp.Marker / VmKeyMarker fallback constants (those are only used
    when the engine is driven with no context at all, which the real pipeline never does), so the exact fixed
    bytes are tried first (older, already-shipped builds) and then a cryptographic structural search: the
    documented VM key-binding box layout ``[16 VmKeyMarker][16 MaskedDelta][16 AtMarker XOR 0x5A]`` is a fixed
    relationship between the *two* random markers regardless of their value, so an all-distinct-byte 16-byte
    window whose bytes, XORed with 0x5A, exactly match another 16-byte window elsewhere that also makes the
    SHA-256 self-check pass is not a coincidence (that match, and then the hash passing too, is astronomically
    unlikely by chance) - from that the random AntiTamperMarker is known directly, without ever guessing its
    position by brute force. Either way, the SHA-256 check - not a byte match by itself - is what decides
    whether a candidate is accepted, so a coincidental 16-byte collision in a large encrypted payload (which
    does happen; it very nearly fails only the final check) is not reported as a finding.
    """
    findings: list[ProtectionFinding] = []
    at_offsets = _find_verified_antitamper(data)
    vm_box_off = None
    index = _index_16byte_windows(data)                 # one pass; every lookup below is then O(1)

    if at_offsets:
        at_off = at_offsets[0]
        xored = bytes(b ^ 0x5A for b in data[at_off:at_off + 16])
        found = index.get(xored, data.find(xored))       # the index only keeps step-aligned offsets
        if found != -1 and found - 32 >= 0:
            vm_box_off = found - 32
    else:
        # structural fallback: find the random markers from the fixed cryptographic relationship between
        # them, with no fixed byte value needed at all.
        for i in _random_box_candidates(index):
            box_off = i - 32
            if box_off < 0:
                continue
            candidate_at = bytes(b ^ 0x5A for b in data[i:i + 16])
            found_at = index.get(candidate_at, -1)
            if found_at != -1 and _verify_antitamper_hash(data, found_at) is True:
                at_offsets, vm_box_off = [found_at], box_off
                break

    if at_offsets:
        findings.append(ProtectionFinding(
            category="Anti-Analysis",
            name="MusoftShield Anti-Tamper Stamp",
            confidence="High",
            detail="Self-integrity SHA-256 verification confirmed against the file",
            evidence=(f"AntiTamperStamp marker at file offset 0x{at_offsets[0]:X}, SHA-256 matches",),
        ))
    if vm_box_off is not None:
        findings.append(ProtectionFinding(
            category="Protector",
            name="MusoftShield VM Hash Key-Binding",
            confidence="High",
            detail="VM node key cryptographically bound to the file's SHA-256 (key-binding box layout "
                   "confirmed, not just a byte match)",
            evidence=(f"Key-binding box at file offset 0x{vm_box_off:X}",),
        ))
    return findings


def _find_all_offsets(data: bytes | bytearray, needle: bytes) -> list[int]:
    offsets: list[int] = []
    start = 0
    while True:
        idx = data.find(needle, start)
        if idx == -1:
            break
        offsets.append(idx)
        start = idx + len(needle)
    return offsets


def _detect_musoft_dotnet_passes(
    md: DotNetMetadataInfo,
    data: bytes | bytearray,
) -> tuple[list[ProtectionFinding], set[str]]:
    """Inspect .NET metadata & resources for individual MusoftShield protection passes."""
    findings: list[ProtectionFinding] = []
    tags: set[str] = set()
    res = md.manifest_resources
    strings_set = set(md.strings)

    # 1. Code Virtualization (multi-node archives + masked native cipher DLL)
    vm_packs = [r for r in res if _RE_MS_VM_PACK.match(r)]
    vm_native = [r for r in res if _RE_MS_VM_NATIVE.match(r)]
    if vm_packs:
        tags.add("vm")
        ev = [f"VM archive resource: {repr(r)}" for r in vm_packs[:5]]
        if vm_native:
            ev.append(f"Masked native XTEA cipher DLL: {repr(vm_native[0])}")
        findings.append(ProtectionFinding(
            category="Protector",
            name="MusoftShield Code Virtualization",
            confidence="High",
            detail=f"Multi-node custom VM ({len(vm_packs)} node(s)"
                   + (", native XTEA cipher" if vm_native else "") + ")",
            evidence=tuple(ev),
        ))

    # 2. Method Body Encryption vault
    vault_methods = [r for r in res if _RE_MS_METHOD_VAULT.match(r)]
    if vault_methods:
        tags.add("method_vault")
        findings.append(ProtectionFinding(
            category="Protector",
            name="MusoftShield Method Body Encryption",
            confidence="High",
            detail=f"{len(vault_methods)} encrypted method body resource(s) (DynamicIL vault)",
            evidence=(f"Sample resource: {repr(vault_methods[0])}",),
        ))

    # 3. Costura Assembly Embedder
    embedded_dlls = [r for r in res if _RE_MS_EMBEDDED_DLL.match(r) and not _RE_MS_METHOD_VAULT.match(r)]
    if embedded_dlls:
        tags.add("embedder")
        findings.append(ProtectionFinding(
            category="Bundler",
            name="MusoftShield Embedded Assemblies",
            confidence="High",
            detail=f"{len(embedded_dlls)} encrypted/compressed dependency assembly resource(s)",
            evidence=tuple(f"Embedded resource: {repr(r)}" for r in embedded_dlls[:5]),
        ))

    # 4. Resource Encryption
    if "\x01encmap" in res:
        tags.add("res_enc")
        findings.append(ProtectionFinding(
            category="Protector",
            name="MusoftShield Resource Encryption",
            confidence="High",
            detail="Encrypted embedded resources with transparent runtime resolver",
            evidence=("Manifest resource: '\\x01encmap'",),
        ))

    # 5. Anti-Debug Guard
    has_zw_ad = _MS_ANTIDEBUG_ZW_TYPE in strings_set
    has_med_ad = "_adg0" in strings_set
    has_ad_triad = {"IsDebuggerPresent", "CheckRemoteDebuggerPresent", "NtQueryInformationProcess"} <= strings_set
    if has_zw_ad or has_med_ad or has_ad_triad:
        tags.add("antidebug")
        mode = "Hard (zero-width scrubbed)" if has_zw_ad else ("Medium (_adg0)" if has_med_ad else "Multi-vector P/Invoke triad")
        findings.append(ProtectionFinding(
            category="Anti-Analysis",
            name="MusoftShield Anti-Debug Guard",
            confidence="High",
            detail=f"Multi-vector startup + background anti-debug guard ({mode})",
            evidence=("Detects IsDebuggerPresent / CheckRemoteDebuggerPresent / NtQueryInformationProcess",),
        ))

    # 6. Symbol Renaming & Metadata Scrubbing (Hard zero-width or Easy/Medium hex scrubber)
    zw_count = sum(1 for s in md.strings if any(ch in _ZERO_WIDTH_CHARS for ch in s))
    if zw_count >= 5:
        tags.add("zw_rename")
        findings.append(ProtectionFinding(
            category="Obfuscator",
            name="Zero-Width Symbol Renaming",
            confidence="High",
            detail=f"{zw_count} zero-width Unicode identifiers in .NET #Strings heap",
            evidence=("Uses U+200B / U+200C / U+200D / U+FEFF glyphs (MusoftShield Hard profile)",),
        ))
    else:
        hex_scrubbed = [s for s in md.strings if _RE_MS_SCRUBBED_HEX.match(s)]
        if len(hex_scrubbed) >= 5 and {"_76d", "_76e", "_76f"} <= strings_set:
            tags.add("hex_scrub")
            findings.append(ProtectionFinding(
                category="Obfuscator",
                name="MusoftShield Metadata Scrubbing",
                confidence="High",
                detail=f"{len(hex_scrubbed)} scrubbed runtime identifiers (_76d.. sequence) in #Strings heap",
                evidence=(f"Sample scrubbed names: {', '.join(sorted(hex_scrubbed)[:6])}",),
            ))

    # 7. Metadata Watermark / SuppressIldasm
    if "SuppressIldasmAttribute" in strings_set:
        tags.add("suppress_ildasm")
        findings.append(ProtectionFinding(
            category="Anti-Analysis",
            name="SuppressIldasmAttribute",
            confidence="High",
            detail="Instructs ILDASM to refuse disassembly of this assembly",
            evidence=("Found SuppressIldasmAttribute in metadata #Strings",),
        ))
    if "ProtectedAttribute" in strings_set and "System.Runtime.Protection" in strings_set:
        tags.add("watermark")
        findings.append(ProtectionFinding(
            category="Obfuscator",
            name="MusoftShield Metadata Watermark",
            confidence="High",
            detail="System.Runtime.Protection.ProtectedAttribute marker present",
            evidence=("Unscrubbed MusoftShield protection marker attribute",),
        ))

    # 8. Sealed Runtime Template Vault (MusoftShield Core itself)
    if "__ms_rtv" in res:
        tags.add("rtv")
        findings.append(ProtectionFinding(
            category="Protector",
            name="MusoftShield Runtime Template Vault",
            confidence="High",
            detail="Contains AES-256 + Deflate sealed runtime templates (__ms_rtv)",
            evidence=("Manifest resource: '__ms_rtv'",),
        ))

    # 9. MusoftShield Licensing SDK
    if "CsharpObfuscator.Licensing" in strings_set or b"CSLIC1." in data or "C\x00S\x00L\x00I\x00C\x001\x00.".encode("latin-1") in data:
        tags.add("licensing")
        findings.append(ProtectionFinding(
            category="Licensing",
            name="MusoftShield ECDSA Licensing SDK",
            confidence="High",
            detail="Offline NIST P-256 ECDSA + SHA-256 license verification",
            evidence=("Detected CsharpObfuscator.Licensing / CSLIC1. token prefix",),
        ))

    return findings, tags


def _infer_musoft_profile(findings: list[ProtectionFinding], tags: set[str]) -> str:
    names = {f.name for f in findings}
    if "MusoftShield Native Loader (.NET Framework)" in names:
        return "Hard + Native NetFx EXE"
    if "MusoftShield Native Bundle (.NET 6/8/9)" in names:
        return "Hard + Native Single-File EXE"
    if "vm" in tags or "method_vault" in tags or "zw_rename" in tags or "MusoftShield VM Hash Key-Binding" in names:
        return "Hard"
    if "antidebug" in tags or "hex_scrub" in tags or "MusoftShield Anti-Tamper Stamp" in names:
        return "Medium"
    if "watermark" in tags or "embedder" in tags or "rtv" in tags:
        return "Easy / Protected"
    return ""


# --------------------------------------------------------------------------- general detectors

def _detect_native_packers(img: PEImage) -> list[ProtectionFinding]:
    findings: list[ProtectionFinding] = []
    seen: set[str] = set()
    data = img.data

    for sec in img.sections:
        low = sec.name.lower().strip()
        for prefix, name, cat, detail in _SECTION_SIGNATURES:
            if low.startswith(prefix) and name not in seen:
                seen.add(name)
                findings.append(ProtectionFinding(
                    category=cat,
                    name=name,
                    confidence="High",
                    detail=detail,
                    evidence=(f"Section '{sec.name}' (flags {sec.flags_text()}, raw 0x{sec.raw_size:X})",),
                ))

    if _PYINSTALLER_COOKIE in data[-65536:] or b"PYZ-00.pyz" in data:
        findings.append(ProtectionFinding(
            category="Bundler",
            name="PyInstaller",
            confidence="High",
            detail="Python application bundled with PyInstaller",
            evidence=("Found PyInstaller MEI archive cookie",),
        ))

    if _DOTNET_BUNDLE_SIG in data and not _RE_MS_CARRIER.search(data):
        findings.append(ProtectionFinding(
            category="Bundler",
            name=".NET Single-File Bundle",
            confidence="High",
            detail="Microsoft .NET single-file self-contained / framework-dependent AppHost bundle",
            evidence=("Found .NET Single-File Bundle 32-byte signature",),
        ))

    if b"Inno Setup" in data[:131072] or b"Inno Setup Setup Data" in data:
        findings.append(ProtectionFinding(
            category="Bundler",
            name="Inno Setup Installer",
            confidence="High",
            detail="Inno Setup self-extracting installer",
            evidence=("Found Inno Setup signature",),
        ))
    elif b"NullsoftInst" in data:
        findings.append(ProtectionFinding(
            category="Bundler",
            name="NSIS Installer",
            confidence="High",
            detail="Nullsoft Scriptable Install System package",
            evidence=("Found 'NullsoftInst' signature",),
        ))

    return findings


def _detect_general_dotnet_obfuscators(md: DotNetMetadataInfo) -> list[ProtectionFinding]:
    findings: list[ProtectionFinding] = []
    seen: set[str] = set()
    joined = "\n".join(md.strings)

    for marker, name, cat, conf in _DOTNET_OBFUSCATOR_MARKERS:
        if marker in joined and name not in seen:
            seen.add(name)
            findings.append(ProtectionFinding(
                category=cat,
                name=name,
                confidence=conf,
                detail=f"Detected {name} metadata signature",
                evidence=(f"Metadata #Strings contains '{marker}'",),
            ))

    std_streams = {"#~", "#-", "#Strings", "#US", "#GUID", "#Blob", "#Pdb", "#JTD"}
    extra_streams = [s for s in md.streams if s not in std_streams]
    if extra_streams:
        findings.append(ProtectionFinding(
            category="Obfuscator",
            name="Non-Standard .NET Metadata Streams",
            confidence="Medium",
            detail="Extra or custom CLR metadata streams (common in protectors/obfuscators)",
            evidence=tuple(f"Stream: {s!r}" for s in extra_streams[:6]),
        ))

    if "#-" in md.streams:
        findings.append(ProtectionFinding(
            category="Obfuscator",
            name="Uncompressed Metadata Stream (#-)",
            confidence="Low",
            detail="Uses uncompressed #- table stream (often used by obfuscators/anti-tamper tools)",
            evidence=("CLR metadata stream '#-' present",),
        ))

    return findings


def _detect_heuristics_and_apis(
    img: PEImage,
    sections: list[SectionEntropy],
    overlay_size: int,
    overlay_entropy: float,
    has_tls: bool,
) -> list[ProtectionFinding]:
    findings: list[ProtectionFinding] = []

    rwx_secs = [s for s in sections if "W" in s.flags and "X" in s.flags]
    if rwx_secs:
        findings.append(ProtectionFinding(
            category="Anti-Analysis",
            name="Writable + Executable (RWX) Section",
            confidence="Medium",
            detail="Self-modifying code or runtime unpacking indicator",
            evidence=tuple(f"Section '{s.name}' has flags {s.flags} (entropy {s.entropy:.2f})" for s in rwx_secs),
        ))

    packed_secs = [s for s in sections if s.entropy >= 7.2 and s.raw_size >= 4096]
    if packed_secs:
        findings.append(ProtectionFinding(
            category="Packer",
            name="High-Entropy Section(s)",
            confidence="Medium",
            detail=f"{len(packed_secs)} section(s) with entropy >= 7.20 (compressed or encrypted data)",
            evidence=tuple(f"Section '{s.name}': entropy {s.entropy:.2f}, {s.raw_size:,} bytes" for s in packed_secs),
        ))

    if overlay_size >= 4096 and overlay_entropy >= 7.2:
        findings.append(ProtectionFinding(
            category="Packer",
            name="High-Entropy Overlay Payload",
            confidence="Medium",
            detail=f"Appended {overlay_size:,}-byte encrypted/compressed overlay (entropy {overlay_entropy:.2f})",
            evidence=(f"Overlay size: {overlay_size:,} bytes, entropy: {overlay_entropy:.2f} / 8.00",),
        ))

    if has_tls:
        findings.append(ProtectionFinding(
            category="Anti-Analysis",
            name="TLS Callbacks",
            confidence="Low",
            detail="Code executes before main EntryPoint (used by CRT init or early anti-debug/unpackers)",
            evidence=("PE Data Directory[9] (TLS) contains non-null callback pointer",),
        ))

    imports = img.imports()
    imp_names = {im.name for im in imports}
    ad_hits = sorted(imp_names & _ANTIDEBUG_APIS)
    if len(ad_hits) >= 2 or "IsDebuggerPresent" in ad_hits or "NtQueryInformationProcess" in ad_hits:
        findings.append(ProtectionFinding(
            category="Anti-Analysis",
            name="Anti-Debug API Imports",
            confidence="Medium" if len(ad_hits) >= 2 else "Low",
            detail=f"Imports {len(ad_hits)} debugger-detection / exception API(s)",
            evidence=tuple(ad_hits[:8]),
        ))

    mem_hits = sorted(imp_names & _DYNAMIC_MEM_APIS)
    if len(mem_hits) >= 2:
        findings.append(ProtectionFinding(
            category="Anti-Analysis",
            name="Dynamic Memory Protection APIs",
            confidence="Low",
            detail="Imports memory allocation/protection APIs used by JITs, loaders, or unpackers",
            evidence=tuple(mem_hits[:8]),
        ))

    return findings


def _build_hardening_table(img: PEImage, is_signed: bool) -> tuple[tuple[str, bool, str], ...]:
    dc = img.dll_characteristics
    return (
        ("ASLR (Dynamic Base)", bool(dc & DLLCHAR_DYNAMIC_BASE), "Randomizes base load address"),
        ("High-Entropy VA", bool(dc & DLLCHAR_HIGH_ENTROPY_VA), "64-bit ASLR entropy"),
        ("DEP / NX Compat", bool(dc & DLLCHAR_NX_COMPAT), "Data Execution Prevention"),
        ("Control Flow Guard", bool(dc & DLLCHAR_GUARD_CF), "Indirect call target validation"),
        ("Force Integrity", bool(dc & DLLCHAR_FORCE_INTEGRITY), "Requires valid signature at load"),
        ("No SEH", bool(dc & DLLCHAR_NO_SEH), "No structured exception handlers"),
        ("Authenticode Signed", is_signed, "PE Security directory certificate present"),
    )


# --------------------------------------------------------------------------- public entry point

def analyze_protections(img: PEImage) -> ProtectionReport:
    """Analyze a PEImage for packers, obfuscators, MusoftShield protections, entropy, and hardening."""
    data = img.data
    overall_ent = shannon_entropy(data)
    overlay = img.overlay()
    overlay_ent = shannon_entropy(overlay) if overlay else 0.0
    is_signed = img.directory(DIR_SECURITY)[0] != 0
    has_tls = _has_tls_callbacks(img)

    sec_reports: list[SectionEntropy] = []
    for sec in img.sections:
        raw = _section_bytes(img, sec)
        ent = shannon_entropy(raw)
        sec_reports.append(SectionEntropy(
            name=sec.name,
            raw_size=sec.raw_size,
            vsize=sec.vsize,
            flags=sec.flags_text(),
            entropy=ent,
            assessment=_assess_entropy(ent, sec.raw_size),
        ))

    findings: list[ProtectionFinding] = []
    musoft_tags: set[str] = set()

    # 1. MusoftShield native wrappers & binary stamps (work on both native and managed PEs)
    netfx = _detect_musoft_netfx_trailer(data)
    if netfx is not None:
        findings.append(netfx)
    sf_bundle = _detect_musoft_singlefile_bundle(data)
    if sf_bundle is not None:
        findings.append(sf_bundle)
    findings.extend(_detect_musoft_stamps(data))

    # 2. .NET metadata & obfuscator inspection
    md = _parse_dotnet_metadata(img)
    is_dotnet = md is not None
    if md is not None:
        ms_findings, musoft_tags = _detect_musoft_dotnet_passes(md, data)
        findings.extend(ms_findings)
        findings.extend(_detect_general_dotnet_obfuscators(md))

    # 3. General native packers & bundlers
    findings.extend(_detect_native_packers(img))

    # 4. Structural entropy & API heuristics
    findings.extend(_detect_heuristics_and_apis(img, sec_reports, len(overlay), overlay_ent, has_tls))

    musoft_profile = _infer_musoft_profile(findings, musoft_tags)
    hardening = _build_hardening_table(img, is_signed)

    return ProtectionReport(
        file_size=len(data),
        overall_entropy=overall_ent,
        overlay_size=len(overlay),
        overlay_entropy=overlay_ent,
        is_dotnet=is_dotnet,
        is_signed=is_signed,
        has_tls_callbacks=has_tls,
        dotnet_version=md.runtime_version if md else "",
        hardening=hardening,
        sections=tuple(sec_reports),
        findings=tuple(findings),
        musoft_profile=musoft_profile,
    )

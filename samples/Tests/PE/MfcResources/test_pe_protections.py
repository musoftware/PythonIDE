"""Tests for PE & .NET protection, packer, obfuscator, and MusoftShield analyzer."""
from __future__ import annotations

import os
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from radide.pe.image import PEImage, SCN_MEM_EXECUTE, SCN_MEM_READ, SCN_MEM_WRITE
from radide.pe.protection_audit import (
    analyze_deep_audit,
    compare_protections,
    verify_musoft_antitamper,
)
from radide.pe.protections import (
    _DOTNET_BUNDLE_SIG,
    _MS_AT_MARKER,
    _MS_AT_MARKER_XOR5A,
    _MS_NETFX_MAGIC_BASE,
    _MS_VM_KEY_MARKER,
    _fnv1a_32,
    analyze_protections,
    shannon_entropy,
)

PREBUILT_64 = Path(__file__).resolve().parent / "prebuilt" / "MiniMfc64.pe"
OBF_TEST_ROOT = Path(r"D:\Projects\1AOrganized\CSharp Projects\SYSTEMs\CsharpObfuscator")


def _build_netfx_trailer(payload_off: int, payload_len: int, flags: int = 3) -> bytes:
    salt = b"\x11\x22\x33\x44\x55\x66\x77\x88\x99\xAA\xBB\xCC\xDD\xEE\xFF\x00"
    trailer = bytearray(96)
    trailer[0:16] = salt
    trailer[16:64] = bytes(range(48))
    struct.pack_into("<QQI", trailer, 64, payload_off, payload_len, flags)
    struct.pack_into("<I", trailer, 84, _fnv1a_32(trailer[:84]))
    salt0 = struct.unpack_from("<Q", salt, 0)[0]
    struct.pack_into("<Q", trailer, 88, _MS_NETFX_MAGIC_BASE ^ salt0)
    return bytes(trailer)


class TestProtectionAnalyzer(unittest.TestCase):
    def setUp(self) -> None:
        self.base_bytes = PREBUILT_64.read_bytes()

    def test_clean_pe_no_false_positives(self) -> None:
        img = PEImage(self.base_bytes)
        rep = analyze_protections(img)
        self.assertFalse(rep.is_dotnet)
        self.assertEqual(rep.musoft_profile, "")
        self.assertGreater(len(rep.sections), 0)
        self.assertGreater(len(rep.hardening), 0)
        self.assertNotIn("MusoftShield", rep.summary_line())
        text = rep.to_text("MiniMfc64.pe")
        self.assertIn("Protection Analysis Report: MiniMfc64.pe", text)
        self.assertIn("PE Hardening:", text)
        self.assertIn("Section Entropy:", text)

    def test_shannon_entropy_bounds(self) -> None:
        self.assertEqual(shannon_entropy(b""), 0.0)
        self.assertEqual(shannon_entropy(b"\x00" * 1024), 0.0)
        self.assertAlmostEqual(shannon_entropy(bytes(range(256)) * 16), 8.0, places=5)

    def test_upx_and_rwx_section_detection(self) -> None:
        img = PEImage(bytearray(self.base_bytes))
        payload = bytes((i * 73 + 19) & 0xFF for i in range(4096))
        img.add_section("UPX1", payload, len(payload), SCN_MEM_READ | SCN_MEM_WRITE | SCN_MEM_EXECUTE)
        rep = analyze_protections(img)
        names = {f.name for f in rep.findings}
        self.assertIn("UPX", names)
        self.assertIn("Writable + Executable (RWX) Section", names)

    def test_musoft_netfx_native_loader_trailer(self) -> None:
        base = bytearray(self.base_bytes)
        pad = (16 - (len(base) % 16)) % 16
        base.extend(b"\x00" * pad)
        payload_off = len(base)
        enc_payload = os.urandom(8192)
        base.extend(enc_payload)
        base.extend(_build_netfx_trailer(payload_off, len(enc_payload), flags=3))

        rep = analyze_protections(PEImage(base))
        self.assertEqual(rep.musoft_profile, "Hard + Native NetFx EXE")
        names = {f.name for f in rep.findings}
        self.assertIn("MusoftShield Native Loader (.NET Framework)", names)
        self.assertIn("High-Entropy Overlay Payload", names)

        # Corrupting one byte of the trailer CRC must reject the detection
        base[-12] ^= 0x01
        rep_bad = analyze_protections(PEImage(base))
        self.assertNotIn("MusoftShield Native Loader (.NET Framework)", {f.name for f in rep_bad.findings})

    def test_musoft_singlefile_bundle_detection(self) -> None:
        blob = bytearray(self.base_bytes)
        blob.extend(_DOTNET_BUNDLE_SIG)
        blob.extend(b"_ms1a2b3c4d.dll\x00_ms1a2b3c4d.runtimeconfig.json\x00")
        rep = analyze_protections(PEImage(blob))
        self.assertEqual(rep.musoft_profile, "Hard + Native Single-File EXE")
        self.assertIn("MusoftShield Native Bundle (.NET 6/8/9)", {f.name for f in rep.findings})

    def test_musoft_antitamper_and_vm_key_stamps(self) -> None:
        """A genuinely verifiable stamp (the real PatchAntiTamperHash algorithm: zero the 32-byte slot,
        SHA-256 the whole file, write that hash into the slot) - not just the marker bytes with arbitrary
        filler, since the analyzer now requires the hash to actually check out (see protections.py: a
        16-byte match alone is not accepted, because CsharpObfuscator >= v2.7 randomises this marker on
        every build, so a real build never contains the fixed fallback bytes used here by coincidence)."""
        import hashlib
        blob = bytearray(self.base_bytes)
        blob.extend(_MS_AT_MARKER + bytes(32))
        blob.extend(_MS_VM_KEY_MARKER + b"\x11" * 16 + _MS_AT_MARKER_XOR5A)
        at_off = len(self.base_bytes) + len(_MS_AT_MARKER)
        blob[at_off:at_off + 32] = hashlib.sha256(bytes(blob)).digest()
        rep = analyze_protections(PEImage(bytes(blob)))
        names = {f.name for f in rep.findings}
        self.assertIn("MusoftShield Anti-Tamper Stamp", names)
        self.assertIn("MusoftShield VM Hash Key-Binding", names)
        self.assertEqual(rep.musoft_profile, "Hard")

    def test_musoft_stamp_not_reported_without_valid_hash(self) -> None:
        """The marker bytes alone (no matching SHA-256) must NOT be reported - that is exactly the
        coincidental-16-byte-match case a large, densely encrypted/virtualized file can hit by chance."""
        blob = bytearray(self.base_bytes)
        blob.extend(_MS_AT_MARKER + b"\xAB" * 32)              # marker present, hash deliberately wrong
        rep = analyze_protections(PEImage(bytes(blob)))
        self.assertNotIn("MusoftShield Anti-Tamper Stamp", {f.name for f in rep.findings})

    def test_musoft_stamp_found_with_random_marker_no_fixed_bytes(self) -> None:
        """The structural fallback: a stamp built with a random (not the fixed fallback) marker must still
        be found and verified, exactly like a real CsharpObfuscator >= v2.7 build."""
        import hashlib
        import os as _os
        at_marker, vm_marker = _os.urandom(16), _os.urandom(16)
        blob = bytearray(self.base_bytes)
        blob.extend(at_marker + bytes(32))
        blob.extend(vm_marker + _os.urandom(16) + bytes(b ^ 0x5A for b in at_marker))
        at_off = len(self.base_bytes) + 16
        blob[at_off:at_off + 32] = hashlib.sha256(bytes(blob)).digest()
        self.assertNotIn(_MS_AT_MARKER, bytes(blob))           # make sure this really exercises the fallback
        rep = analyze_protections(PEImage(bytes(blob)))
        names = {f.name for f in rep.findings}
        self.assertIn("MusoftShield Anti-Tamper Stamp", names)
        self.assertIn("MusoftShield VM Hash Key-Binding", names)

    @unittest.skipUnless(
        (OBF_TEST_ROOT / "dist" / "DotPeek-Test" / "3_ExampleApp_Hard_ManagedDll" / "ExampleApp_Hard.dll").is_file(),
        "MusoftShield dist test binaries not present on this machine",
    )
    def test_real_musoftshield_protected_binaries(self) -> None:
        """These dist/DotPeek-Test binaries were built before CsharpObfuscator randomised the anti-tamper /
        VM-key marker per build (ObfuscationContext.CreateRandomMarker), so they still carry the fixed
        fallback bytes and are matched by the exact-marker path; a freshly built Hard binary is covered by
        test_musoft_stamp_found_with_random_marker_no_fixed_bytes above (and, end to end against the real
        tool, by samples/Tests/DotNetProtectQA)."""
        hard_dll = OBF_TEST_ROOT / "dist" / "DotPeek-Test" / "3_ExampleApp_Hard_ManagedDll" / "ExampleApp_Hard.dll"
        med_dll = OBF_TEST_ROOT / "dist" / "DotPeek-Test" / "3_ExampleApp_Hard_ManagedDll" / "ExampleApp_Medium.dll"
        hard_exe = OBF_TEST_ROOT / "dist" / "DotPeek-Test" / "2_CustomerApp_Hard_NativeExe" / "ExampleApp.exe"

        rep_hard = analyze_protections(PEImage(hard_dll.read_bytes()))
        self.assertEqual(rep_hard.musoft_profile, "Hard")
        hard_names = {f.name for f in rep_hard.findings}
        self.assertIn("MusoftShield Code Virtualization", hard_names)
        self.assertIn("MusoftShield Anti-Tamper Stamp", hard_names)
        self.assertIn("MusoftShield VM Hash Key-Binding", hard_names)
        self.assertIn("Zero-Width Symbol Renaming", hard_names)

        rep_med = analyze_protections(PEImage(med_dll.read_bytes()))
        self.assertEqual(rep_med.musoft_profile, "Medium")
        self.assertIn("MusoftShield Metadata Scrubbing", {f.name for f in rep_med.findings})

        rep_exe = analyze_protections(PEImage(hard_exe.read_bytes()))
        self.assertEqual(rep_exe.musoft_profile, "Hard + Native Single-File EXE")

    def test_workbench_protections_tab_ui(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from radide.pe.ui import PeWorkbench

        app = QApplication.instance() or QApplication([])
        wb = PeWorkbench(PREBUILT_64)
        idx = wb.tabs.indexOf(wb.protections_panel)
        self.assertGreaterEqual(idx, 0)
        self.assertEqual(wb.tabs.tabText(idx), "Protections")
        wb.tabs.setCurrentIndex(idx)
        app.processEvents()
        self.assertGreater(wb.protections_panel.sec_table.rowCount(), 0)
        self.assertGreater(wb.protections_panel.hard_table.rowCount(), 0)
        self.assertEqual(wb.protections_panel.subtabs.count(), 5)
        self.assertIn("Score:", wb.protections_panel.summary.text())
        wb.protections_panel.entropy_map.repaint()
        diff = compare_protections(PEImage(self.base_bytes), wb.doc.img, "before.exe", "after.exe")
        wb.protections_panel.show_diff(diff)
        self.assertGreater(wb.protections_panel.diff_table.rowCount(), 0)
        wb.close()

    def test_deep_audit_hashes_entropy_and_antitamper_live_verify(self) -> None:
        import hashlib

        img = PEImage(self.base_bytes)
        rep = analyze_protections(img)
        aud = analyze_deep_audit(img, rep)
        self.assertEqual(len(aud.hashes.sha256), 64)
        self.assertEqual(len(aud.hashes.md5), 32)
        self.assertGreater(len(aud.entropy_curve), 10)
        self.assertIn("SHA-256:", rep.to_text("MiniMfc64.pe", aud))

        # Build a validly stamped Anti-Tamper binary and verify VALID -> TAMPERED on 1-byte flip
        blob = bytearray(self.base_bytes)
        stamp_off = len(blob)
        blob.extend(_MS_AT_MARKER + b"\x00" * 32)
        expected = hashlib.sha256(blob).digest()
        blob[stamp_off + 16:stamp_off + 48] = expected
        self.assertEqual(verify_musoft_antitamper(blob).status, "VALID")

        blob[0x40] ^= 0xFF
        self.assertEqual(verify_musoft_antitamper(blob).status, "TAMPERED")

    def test_antitamper_verify_random_marker_fallback(self) -> None:
        """verify_musoft_antitamper must also find a stamp built with a random (not the fixed fallback)
        marker, the way a real CsharpObfuscator >= v2.7 build does - see its docstring."""
        import hashlib
        import os as _os
        at_marker, vm_marker = _os.urandom(16), _os.urandom(16)
        blob = bytearray(self.base_bytes)
        blob.extend(at_marker + bytes(32))
        blob.extend(vm_marker + _os.urandom(16) + bytes(b ^ 0x5A for b in at_marker))
        at_off = len(self.base_bytes) + 16
        blob[at_off:at_off + 32] = hashlib.sha256(bytes(blob)).digest()
        self.assertNotIn(_MS_AT_MARKER, bytes(blob))
        self.assertEqual(verify_musoft_antitamper(blob).status, "VALID")

    @unittest.skipUnless(
        (OBF_TEST_ROOT / "dist" / "DotPeek-Test" / "3_ExampleApp_Hard_ManagedDll" / "ExampleApp_Hard.dll").is_file()
        and (OBF_TEST_ROOT / "samples" / "ExampleApp" / "bin" / "Release" / "net9.0" / "ExampleApp.dll").is_file(),
        "MusoftShield baseline + protected binaries not present on this machine",
    )
    def test_real_before_after_diff_and_antitamper_valid(self) -> None:
        orig_p = OBF_TEST_ROOT / "samples" / "ExampleApp" / "bin" / "Release" / "net9.0" / "ExampleApp.dll"
        hard_p = OBF_TEST_ROOT / "dist" / "DotPeek-Test" / "3_ExampleApp_Hard_ManagedDll" / "ExampleApp_Hard.dll"
        img_o = PEImage(orig_p.read_bytes())
        img_h = PEImage(hard_p.read_bytes())

        rep_h = analyze_protections(img_h)
        aud_h = analyze_deep_audit(img_h, rep_h)
        self.assertEqual(aud_h.anti_tamper.status, "VALID")
        self.assertIsNotNone(aud_h.dotnet_audit)
        self.assertGreaterEqual(aud_h.dotnet_audit.type_rename_pct, 80.0)
        self.assertGreaterEqual(aud_h.score, 75)

        diff = compare_protections(img_o, img_h, orig_p.name, hard_p.name)
        self.assertGreater(diff.score_after, diff.score_before)
        self.assertIn("MusoftShield Code Virtualization", diff.added_protections)
        self.assertIn("Protection Comparison:", diff.to_text())


if __name__ == "__main__":
    unittest.main()

"""The APK/IPA scanner used to fake binary analysis — _extract_manifest /
_extract_source_code returned "" and _is_code_obfuscated returned False, so a scan
produced no real findings and read as "secure". Now it (a) actually scans the
APK's embedded strings for secrets (stdlib zip, no apktool), and (b) emits an
explicit coverage finding whenever it could not inspect the manifest/bytecode, so
an empty result is never mistaken for a clean bill of health. These pin both.
"""

import plistlib
import struct
import zipfile

from framework.security.scanner import AndroidSecurityScanner, IOSSecurityScanner


def _make_apk(path, *, obfuscated=False):
    # A real zip (an APK is a zip). classes.dex carries a hardcoded AWS key plus
    # some class descriptors so obfuscation detection has something to sample.
    names = [f"L{'a' if obfuscated else 'com/example/RealClassName'}{i};" for i in range(30)]
    dex = b"\n".join([b"AKIAIOSFODNN7EXAMPLE"] + [n.encode() for n in names])
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("classes.dex", dex)
        z.writestr("resources.arsc", b"\x00\x01binary")
    return path


def _titles(findings):
    return [f.title for f in findings]


def test_real_hardcoded_secret_is_found_in_the_apk(tmp_path):
    apk = _make_apk(tmp_path / "app.apk")
    findings = AndroidSecurityScanner().scan(apk)
    aws = [f for f in findings if "AWS Key" in f.title]
    assert aws, _titles(findings)  # the embedded AKIA... key is actually detected
    assert aws[0].severity.value == "critical"


def test_scan_is_honest_about_what_it_could_not_analyze(tmp_path):
    apk = _make_apk(tmp_path / "app.apk")
    findings = AndroidSecurityScanner().scan(apk)
    partial = [f for f in findings if "Partial analysis" in f.title]
    assert partial, _titles(findings)  # never a silent, falsely-clean result
    assert partial[0].severity.value == "info"
    assert "not mean the app is secure" in partial[0].description.lower()


def test_obfuscation_detected_from_real_class_names(tmp_path):
    clear = AndroidSecurityScanner().scan(_make_apk(tmp_path / "clear.apk", obfuscated=False))
    assert "Code Not Obfuscated" in _titles(clear)  # real: long names => not obfuscated
    obf = AndroidSecurityScanner().scan(_make_apk(tmp_path / "obf.apk", obfuscated=True))
    assert "Code Not Obfuscated" not in _titles(obf)  # real: a/b/c names => obfuscated


def test_non_apk_file_is_not_reported_as_secure(tmp_path):
    junk = tmp_path / "notreally.apk"
    junk.write_text("this is not a zip", encoding="utf-8")
    findings = AndroidSecurityScanner().scan(junk)
    # No fake findings, but the coverage note must still be present.
    assert any("Partial analysis" in f.title for f in findings)


def _make_ipa(path, info):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Payload/Fake.app/Info.plist", plistlib.dumps(info))
        z.writestr("Payload/Fake.app/Fake", b"\xcf\xfa\xed\xfe" + b"\x00" * 64)  # Mach-O magic only
    return path


def test_ios_scan_is_honest(tmp_path):
    ipa = tmp_path / "app.ipa"
    ipa.write_bytes(b"not analyzed")
    findings = IOSSecurityScanner().scan(ipa)
    assert any("Partial analysis" in f.title for f in findings)
    # Nothing could be read, so nothing may be claimed: the only finding is the coverage note.
    assert [f.severity.value for f in findings] == ["info"], _titles(findings)
    assert "Info.plist" in findings[0].description


def test_ios_scan_makes_no_pie_claim_without_macho_evidence(tmp_path):
    ipa = _make_ipa(tmp_path / "app.ipa", {"CFBundleIdentifier": "com.example.fake"})
    findings = IOSSecurityScanner().scan(ipa)
    assert not [f for f in findings if "PIE" in f.title], _titles(findings)
    assert [f.severity.value for f in findings] == ["info"], _titles(findings)


def test_ios_scan_reads_info_plist_and_reports_ats_disabled(tmp_path):
    ipa = _make_ipa(
        tmp_path / "app.ipa",
        {"CFBundleIdentifier": "com.example.fake", "NSAppTransportSecurity": {"NSAllowsArbitraryLoads": True}},
    )
    ats = [f for f in IOSSecurityScanner().scan(ipa) if f.title == "ATS Disabled"]
    assert ats and ats[0].severity.value == "high"


def test_ios_scan_does_not_report_ats_when_arbitrary_loads_is_false(tmp_path):
    ipa = _make_ipa(tmp_path / "app.ipa", {"NSAppTransportSecurity": {"NSAllowsArbitraryLoads": False}})
    assert "ATS Disabled" not in _titles(IOSSecurityScanner().scan(ipa))


def test_ios_scan_survives_a_malformed_info_plist(tmp_path):
    ipa = tmp_path / "app.ipa"
    with zipfile.ZipFile(ipa, "w") as z:
        z.writestr("Payload/Fake.app/Info.plist", b"<plist><dict><key>truncated")
    findings = IOSSecurityScanner().scan(ipa)
    assert [f.severity.value for f in findings] == ["info"], _titles(findings)


def _corrupt_deflated_entry(archive, name, data):
    """Write ``name`` deflated, then make its stream invalid (block type 0b11 is reserved),
    so reading it raises ``zlib.error`` — what a damaged download / bad copy produces."""
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, data)
    with zipfile.ZipFile(archive) as z:
        info = z.getinfo(name)
    raw = bytearray(archive.read_bytes())
    # Local file header: 30 fixed bytes, then the name and extra field, then the data.
    name_len, extra_len = struct.unpack_from("<HH", raw, info.header_offset + 26)
    raw[info.header_offset + 30 + name_len + extra_len] = 0xFF
    archive.write_bytes(bytes(raw))
    return archive


def test_ios_scan_survives_a_corrupt_deflate_stream(tmp_path):
    ipa = _corrupt_deflated_entry(
        tmp_path / "app.ipa", "Payload/Fake.app/Info.plist", plistlib.dumps({"CFBundleIdentifier": "x" * 200})
    )
    findings = IOSSecurityScanner().scan(ipa)
    assert [f.severity.value for f in findings] == ["info"], _titles(findings)
    assert "Info.plist" in findings[0].description


def test_android_scan_survives_a_corrupt_deflate_stream(tmp_path):
    apk = _corrupt_deflated_entry(tmp_path / "app.apk", "classes.dex", b"dex\n035\x00" + b"Lcom/example/A;" * 50)
    assert any("Partial analysis" in f.title for f in AndroidSecurityScanner().scan(apk))

"""`security runtime app.apk` used to grep the APK's PARENT folder as if it were source:
the APK itself was never opened, so a protected app scored 0 and an unrelated sibling file
changed the score. A file input is now analyzed through the strings in the archive itself.
"""

import zipfile

from framework.security.runtime.analyzer import RuntimeProtectionAnalyzer

_PROTECTED_DEX = (
    b"dex\n035\x00 Lcom/scottyab/rootbeer/RootBeer; isRooted /system/xbin/su "
    b"isDebuggerConnected frida-server libfrida CertificatePinner Debug.isDebuggerConnected"
)


def _apk(path, dex=_PROTECTED_DEX):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("classes.dex", dex)
    return path


def test_protections_inside_the_apk_are_detected(tmp_path):
    result = RuntimeProtectionAnalyzer().analyze(_apk(tmp_path / "protected.apk"), "android")
    assert result.root_detection.detected
    assert result.debug_detection.detected
    assert result.hook_detection.detected
    assert result.ssl_pinning.detected
    assert result.score > 0


def test_sibling_files_do_not_change_the_apk_score(tmp_path):
    apk = _apk(tmp_path / "plain.apk", dex=b"dex\n035\x00 Lcom/example/MainActivity; onCreate")
    alone = RuntimeProtectionAnalyzer().analyze(apk, "android").score
    (tmp_path / "Unrelated.kt").write_text(
        'val x = "frida"; val y = RootBeer(ctx).isRooted; Debug.isDebuggerConnected()\n', encoding="utf-8"
    )
    assert RuntimeProtectionAnalyzer().analyze(apk, "android").score == alone == 0


def test_ipa_binary_strings_are_scanned(tmp_path):
    ipa = tmp_path / "app.ipa"
    with zipfile.ZipFile(ipa, "w") as z:
        z.writestr("Payload/App.app/App", b"\xcf\xfa\xed\xfe\x00 /Applications/Cydia.app cydia:// TrustKit\x00")
    result = RuntimeProtectionAnalyzer().analyze(ipa, "ios")
    assert result.root_detection.detected

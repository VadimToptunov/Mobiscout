"""`security runtime app.apk` used to grep the APK's PARENT folder as if it were source:
the APK itself was never opened, so a protected app scored 0 and an unrelated sibling file
changed the score. Grepping the APK's own strings instead was no better — the source
patterns (``which su``, ``frida``, ``xposed``, ``CRC32``…) match license texts, UI
resources and library code, so a plain notes app scored 57/100. A file input is now
reported as not analysed: nothing detected, nothing claimed, and a pointer to decompile.
"""

import zipfile

import pytest

from framework.security.runtime.analyzer import RuntimeProtectionAnalyzer

_PROTECTIONS = (
    "root_detection",
    "emulator_detection",
    "debug_detection",
    "tamper_detection",
    "hook_detection",
    "ssl_pinning",
    "obfuscation",
)

# Strings a real, unprotected app ships (seen in org.fossify.notes): the Apache license,
# Material resources, a calendar resource, a dex type descriptor and R8 metadata.
_PLAIN_APP_STRINGS = (
    b"the Work to which such Contribution(s) was submitted\n"
    b"FRIDAY\n"
    b"if an Exposed Dropdown Menu is being used.\n"
    b"generic_error_message\n"
    b"Ljava/util/zip/CRC32;\n"
    b"has-checksums\n"
)


def _apk(path, entries):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def _assert_not_analysed(result, app_name):
    assert result.score == 0
    for name in _PROTECTIONS:
        status = getattr(result, name)
        assert not status.detected, name
        assert status.details.startswith(f"Not analysed: {app_name}"), name
    assert result.bypass_methods == []  # no claims about code that was never read
    assert len(result.recommendations) == 1 and "Decompile" in result.recommendations[0]


def test_plain_app_strings_are_not_counted_as_protections(tmp_path):
    apk = _apk(
        tmp_path / "notes.apk",
        {
            "META-INF/LICENSE": _PLAIN_APP_STRINGS,
            "resources.arsc": _PLAIN_APP_STRINGS,
            "classes.dex": b"dex\n035\x00" + _PLAIN_APP_STRINGS,
        },
    )
    _assert_not_analysed(RuntimeProtectionAnalyzer().analyze(apk, "android"), "notes.apk")


@pytest.mark.parametrize("platform, name", [("android", "app.apk"), ("ios", "app.ipa")])
def test_app_binary_is_reported_as_not_analysed(tmp_path, platform, name):
    archive = _apk(
        tmp_path / name,
        {"classes.dex": b"dex\n035\x00 Lcom/scottyab/rootbeer/RootBeer; isRooted /system/xbin/su CertificatePinner"},
    )
    _assert_not_analysed(RuntimeProtectionAnalyzer().analyze(archive, platform), name)
    assert not RuntimeProtectionAnalyzer().quick_check(archive, platform).has_root_detection


def test_sibling_files_do_not_change_the_apk_score(tmp_path):
    apk = _apk(tmp_path / "plain.apk", {"classes.dex": b"dex\n035\x00 Lcom/example/MainActivity; onCreate"})
    alone = RuntimeProtectionAnalyzer().analyze(apk, "android").score
    (tmp_path / "Unrelated.kt").write_text(
        'val x = "frida"; val y = RootBeer(ctx).isRooted; Debug.isDebuggerConnected()\n', encoding="utf-8"
    )
    assert RuntimeProtectionAnalyzer().analyze(apk, "android").score == alone == 0


def test_a_source_directory_is_still_analysed(tmp_path):
    (tmp_path / "Guard.kt").write_text(
        "fun f() = RootBeer(ctx).isRooted && Debug.isDebuggerConnected()\n", encoding="utf-8"
    )
    result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
    assert result.root_detection.detected and result.debug_detection.detected
    assert result.score > 0

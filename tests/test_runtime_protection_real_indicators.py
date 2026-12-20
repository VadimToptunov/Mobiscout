"""Runtime-protection categories are detected from API/identifier-level evidence only.

On AntennaPod `security runtime` said "57% - MODERATE": Tamper Detection "STRONG 100%" came
from the word "checksum" in a backup agent, Hook Detection (Frida/Xposed) from Calendar.FRIDAY
and release_schedule_friday strings, SSL Pinning from plain X509TrustManager code. Patterns were
case-insensitive substrings over code, comments, strings.xml and tests. Now patterns are
case-sensitive with word boundaries, code patterns never match comments or XML, tests are not
the app, and a category with only hints (a method name, a bare word, a generic API) is
"Not detected (weak hints: …)" and does not score. A detected category carries its evidence.

The fixtures below are written for these tests; they reproduce the patterns seen in the
corpus apps without copying their code.
"""

import json
from pathlib import Path
from typing import Dict

import pytest
from click.testing import CliRunner

from framework.cli.security import security
from framework.security.runtime.analyzer import RuntimeProtectionAnalyzer
from framework.security.runtime.android import AndroidProtectionAnalyzer
from framework.security.runtime.base import ProtectionCategory
from framework.security.runtime.ios import IOSProtectionAnalyzer


def _tree(root: Path, files: Dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _by_category(analyses):
    return {a.category: a for a in analyses}


MAIN = "app/src/main/java/com/example/app"

# A podcast app: Friday schedules, a backup agent comparing checksums, a TrustManager that adds
# user CAs, a Build.FINGERPRINT robolectric guard, prose comments. No runtime protection at all.
PLAIN_ANDROID = {
    f"{MAIN}/Schedule.kt": (
        "import java.util.Calendar\n"
        "// Releases ship on Friday, which supports the weekly cadence.\n"
        "val day = Calendar.FRIDAY\n"
        "val MEDIA_TYPE_GENERIC = 0\n"
        'fun genericMessage() = "exposed via defaults"\n'
    ),
    f"{MAIN}/BackupAgent.java": (
        "/** Checksum of the restored file. */\n"
        "class BackupAgent {\n"
        "    private byte[] checksum;\n"
        "    // Compare checksum of new and old file\n"
        "    void write(byte[] checksum) { out.write(checksum); }\n"
        "}\n"
    ),
    f"{MAIN}/net/CompositeTrustManager.java": (
        "import javax.net.ssl.X509TrustManager;\n"
        "class CompositeTrustManager implements X509TrustManager {\n"
        "    public void checkServerTrusted(X509Certificate[] c, String t) { }\n"
        "}\n"
    ),
    f"{MAIN}/ThreadUtils.java": 'if ("robolectric".equals(Build.FINGERPRINT)) { return; }\n',
    "app/src/main/res/values/strings.xml": (
        '<resources><string name="release_schedule_friday">Friday</string>'
        '<string name="frida_like">frida</string></resources>\n'
    ),
    # A test that names protections is not the app protecting itself.
    "app/src/test/java/com/example/app/GuardTest.kt": "val r = RootBeer(ctx).isRooted\n",
}


class TestPlainAndroidAppIsNotScored:
    @pytest.fixture()
    def analyses(self, tmp_path):
        return _by_category(AndroidProtectionAnalyzer().analyze_source(_tree(tmp_path, PLAIN_ANDROID)))

    def test_friday_is_not_hook_detection_nor_a_hint(self, analyses):
        frida = analyses[ProtectionCategory.FRIDA_DETECTION]
        assert not frida.implemented and frida.score == 0
        assert frida.indicators == [] and frida.weak_hints == []

    def test_checksum_is_a_weak_hint_not_tamper_detection(self, analyses):
        tamper = analyses[ProtectionCategory.TAMPER_DETECTION]
        assert not tamper.implemented and tamper.score == 0
        assert tamper.indicators == []
        # Code lines only: the two comment lines are not hints either.
        assert sorted(h.line_number for h in tamper.weak_hints) == [3, 5]

    def test_trust_manager_is_not_pinning(self, analyses):
        ssl = analyses[ProtectionCategory.SSL_PINNING]
        assert not ssl.implemented and ssl.weak_hints

    def test_generic_words_and_guards_are_not_emulator_detection(self, analyses):
        emulator = analyses[ProtectionCategory.EMULATOR_DETECTION]
        assert not emulator.implemented
        assert [h.description for h in emulator.weak_hints] == ["Device property read"]

    def test_prose_and_tests_are_not_root_detection(self, analyses):
        root = analyses[ProtectionCategory.ROOT_DETECTION]
        assert not root.implemented and root.weak_hints == []

    def test_overall_score_is_zero_with_hints_listed(self, tmp_path):
        result = RuntimeProtectionAnalyzer().analyze(_tree(tmp_path, PLAIN_ANDROID), "android")
        assert result.score == 0
        assert result.tamper_detection.details == "Not detected (weak hints: Checksum mention (of any data) ×2)"
        assert result.tamper_detection.weak_hints[0].endswith("BackupAgent.java:3")
        assert result.hook_detection.details == "Not detected (no evidence)"


# An app that really protects itself: RootBeer, a Frida check, a debugger check.
GUARDED_ANDROID = {
    f"{MAIN}/security/Guard.kt": (
        "import com.scottyab.rootbeer.RootBeer\n"
        "import android.os.Debug\n"
        "import java.io.File\n"
        "import java.net.Socket\n"
        "class Guard(private val ctx: Context) {\n"
        "    fun rooted() = RootBeer(ctx).isRooted\n"
        "    fun hooked(): Boolean {\n"
        '        val maps = File("/proc/self/maps").readText()\n'
        '        if (maps.contains("frida-agent")) return true\n'
        '        return runCatching { Socket("127.0.0.1", 27042).close() }.isSuccess\n'
        "    }\n"
        "    fun debugged() = Debug.isDebuggerConnected()\n"
        "}\n"
    ),
}


class TestGuardedAndroidAppIsDetectedWithEvidence:
    def test_rootbeer_frida_and_debugger_checks_are_detected(self, tmp_path):
        analyses = _by_category(AndroidProtectionAnalyzer().analyze_source(_tree(tmp_path, GUARDED_ANDROID)))
        root = analyses[ProtectionCategory.ROOT_DETECTION]
        frida = analyses[ProtectionCategory.FRIDA_DETECTION]
        debug = analyses[ProtectionCategory.DEBUG_DETECTION]
        assert root.implemented and {i.line_number for i in root.indicators} == {1, 6}
        assert frida.implemented
        assert {i.description for i in frida.indicators} == {"Frida artifact name check", "Frida default port check"}
        assert debug.implemented and [i.line_number for i in debug.indicators] == [12]
        # Hints are not mixed into the evidence a score comes from.
        assert all(not i.weak for a in analyses.values() for i in a.indicators)

    def test_status_shows_score_with_its_evidence(self, tmp_path):
        result = RuntimeProtectionAnalyzer().analyze(_tree(tmp_path, GUARDED_ANDROID), "android")
        assert result.root_detection.detected
        assert result.root_detection.details.startswith("Score: 100% from 2 evidence item(s)")
        assert result.root_detection.evidence == [
            f"RootBeer root detection library — {MAIN}/security/Guard.kt:1",
            f"RootBeer root detection library — {MAIN}/security/Guard.kt:6",
        ]
        assert result.score == pytest.approx(3 / 7 * 100)

    def test_the_same_check_in_a_comment_is_not_evidence(self, tmp_path):
        _tree(tmp_path, {f"{MAIN}/Notes.kt": "// TODO: call Debug.isDebuggerConnected() and RootBeer\n"})
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert not result.debug_detection.detected and not result.root_detection.detected

    def test_identifiers_are_case_sensitive(self, tmp_path):
        _tree(
            tmp_path, {f"{MAIN}/Log.kt": 'val tag = "rootbeer certificatepinner"\nval x = debug.isdebuggerconnected\n'}
        )
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert not result.root_detection.detected and not result.ssl_pinning.detected
        assert not result.debug_detection.detected

    def test_own_debuggable_flag_read_is_only_a_hint(self, tmp_path):
        _tree(
            tmp_path, {f"{MAIN}/App.kt": "fun dbg() = 0 != applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE\n"}
        )
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert not result.debug_detection.detected
        assert result.debug_detection.details.startswith("Not detected (weak hints: Own debuggable-flag read")

    def test_pinning_is_evidence_in_code_and_network_security_config(self, tmp_path):
        _tree(
            tmp_path,
            {
                "app/src/main/res/xml/network_security_config.xml": (
                    "<network-security-config><domain-config><domain>api.example.com</domain>"
                    '<pin-set><pin digest="SHA-256">abc=</pin></pin-set></domain-config></network-security-config>\n'
                ),
                f"{MAIN}/Main.kt": "fun main() = Unit\n",
            },
        )
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert result.ssl_pinning.detected
        assert result.ssl_pinning.evidence == [
            "Pin set in network security config — app/src/main/res/xml/network_security_config.xml:1"
        ]


IOS_APP = "iOS/App"


class TestIOS:
    def test_friday_in_tests_and_ats_exceptions_are_not_protections(self, tmp_path):
        _tree(
            tmp_path,
            {
                "Tests/ParserTests/DateParserTests.swift": 'let s = "Black Friday, November 27"\n',
                f"{IOS_APP}/Download.swift": (
                    "// MARK: - URLSessionTaskDelegate\n"
                    "let s = URLSession(configuration: c, delegate: self, delegateQueue: .main)\n"
                ),
                f"{IOS_APP}/Info.plist": (
                    "<dict><key>NSAppTransportSecurity</key><dict>"
                    "<key>NSAllowsArbitraryLoads</key><true/></dict></dict>\n"
                ),
            },
        )
        analyses = _by_category(IOSProtectionAnalyzer().analyze_source(tmp_path))
        assert not any(a.implemented for a in analyses.values())
        assert analyses[ProtectionCategory.FRIDA_DETECTION].weak_hints == []

    def test_sysctl_p_traced_ptrace_and_pinned_domains_are_detected(self, tmp_path):
        _tree(
            tmp_path,
            {
                f"{IOS_APP}/AntiDebug.swift": (
                    "func isTraced() -> Bool {\n"
                    "    var info = kinfo_proc()\n"
                    "    var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]\n"
                    "    var size = MemoryLayout<kinfo_proc>.stride\n"
                    "    sysctl(&mib, UInt32(mib.count), &info, &size, nil, 0)\n"
                    "    return (info.kp_proc.p_flag & P_TRACED) != 0\n"
                    "}\n"
                ),
                f"{IOS_APP}/Jailbreak.swift": 'let jb = FileManager.default.fileExists(atPath: "/Applications/Cydia.app")\n',
                f"{IOS_APP}/Info.plist": "<dict><key>NSAppTransportSecurity</key><dict><key>NSPinnedDomains</key>\n",
            },
        )
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "ios")
        assert result.debug_detection.evidence == [f"sysctl P_TRACED check — {IOS_APP}/AntiDebug.swift:6"]
        assert result.root_detection.evidence == [f"Jailbreak file path check — {IOS_APP}/Jailbreak.swift:1"]
        assert result.ssl_pinning.evidence == [f"ATS pinned domains — {IOS_APP}/Info.plist:1"]
        assert not result.hook_detection.detected


class TestCLI:
    def test_runtime_prints_evidence_and_weak_hints(self, tmp_path):
        src = _tree(tmp_path / "src", {**PLAIN_ANDROID, **GUARDED_ANDROID})
        out = tmp_path / "runtime.json"
        result = CliRunner().invoke(security, ["runtime", str(src), "-p", "android", "-o", str(out), "-f", "json"])
        text = " ".join(result.output.split())
        assert "Evidence:" in text
        assert f"RootBeer root detection library — {MAIN}/security/Guard.kt:6" in text
        assert "Not detected (weak hints:" in text  # the table cell wraps; the report has it whole
        report = json.loads(out.read_text(encoding="utf-8"))
        assert report["root_detection"]["evidence"] and report["tamper_detection"]["evidence"] == []
        assert report["tamper_detection"]["details"] == "Not detected (weak hints: Checksum mention (of any data) ×2)"
        assert len(report["tamper_detection"]["weak_hints"]) == 2


def test_code_lines_drop_comments_but_keep_strings():
    from framework.security.runtime.base import _code_lines

    text = 'val u = "http://x/frida-server" // frida\n/* RootBeer\n   RootBeer */ val a = 1\nval c = \'"\'\n'
    assert _code_lines(text, ".kt") == ['val u = "http://x/frida-server" ', "", " val a = 1", "val c = '\"'"]
    assert _code_lines('# RootBeer\nconst-string v0, "/system/xbin/su"\n', ".smali") == [
        "",
        'const-string v0, "/system/xbin/su"',
    ]


def test_html_report_lists_the_evidence(tmp_path):
    analyzer = RuntimeProtectionAnalyzer()
    result = analyzer.analyze(_tree(tmp_path / "src", GUARDED_ANDROID), "android")
    out = tmp_path / "runtime.html"
    analyzer.export_html(result, out)
    html = out.read_text(encoding="utf-8")
    assert f"RootBeer root detection library — {MAIN}/security/Guard.kt:6" in html
    assert "Score: 100% from 2 evidence item(s)" in html


class TestReviewRegressions:
    """Review of #680: the evidence-only rule must not lose real checks nor score non-protections."""

    def test_proc_maps_contains_frida_is_a_detected_hook_check(self, tmp_path):
        # The most common Android Frida check: both of its signals alone are hints, the match is evidence.
        _tree(
            tmp_path,
            {
                f"{MAIN}/HookCheck.kt": (
                    "object HookCheck {\n"
                    '    fun fridaLoaded(): Boolean = File("/proc/self/maps").readLines()'
                    '.any { it.contains("frida") || it.contains("gadget") }\n'
                    "}\n"
                )
            },
        )
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert result.hook_detection.detected
        assert result.hook_detection.evidence == [f"Frida name matched in a string check — {MAIN}/HookCheck.kt:2"]
        assert "Frida/Xposed hooking" not in [b.method for b in result.bypass_methods]

    def test_frida_16_server_directory_is_an_android_artifact(self, tmp_path):
        _tree(tmp_path, {f"{MAIN}/HookCheck.kt": 'val f = File("/data/local/tmp/re.frida.server").exists()\n'})
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert result.hook_detection.evidence == [f"Frida artifact name check — {MAIN}/HookCheck.kt:1"]

    def test_ios_dyld_image_name_contains_frida_is_detected(self, tmp_path):
        _tree(
            tmp_path,
            {
                f"{IOS_APP}/Hooks.swift": (
                    "func isFridaLoaded() -> Bool {\n"
                    "    for i in 0..<_dyld_image_count() {\n"
                    "        if let name = _dyld_get_image_name(i),"
                    ' String(cString: name).lowercased().contains("frida") { return true }\n'
                    "    }\n"
                    "    return false\n"
                    "}\n"
                )
            },
        )
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "ios")
        assert result.hook_detection.detected
        assert result.hook_detection.evidence == [f"Frida name matched in a string check — {IOS_APP}/Hooks.swift:3"]

    def test_frida_as_a_plain_word_is_still_only_a_hint(self, tmp_path):
        _tree(tmp_path, {f"{MAIN}/Names.kt": 'val names = listOf("frida", "anna")\n'})
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert not result.hook_detection.detected
        assert result.hook_detection.details == "Not detected (weak hints: Frida word mention)"

    def test_a_main_source_class_named_like_a_test_is_app_code(self, tmp_path):
        # Only test source sets/directories are skipped; a production class may be called *Test.
        _tree(
            tmp_path,
            {
                f"{MAIN}/security/DeviceIntegrityTest.kt": (
                    "class DeviceIntegrityTest(private val context: Context) {\n"
                    "    fun passes(): Boolean = !RootBeer(context).isRooted"
                    " && !android.os.Debug.isDebuggerConnected()\n"
                    "}\n"
                )
            },
        )
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert result.root_detection.detected and result.debug_detection.detected

    def test_installer_source_read_alone_is_not_tamper_detection(self, tmp_path):
        # Play-install checks before an in-app review prompt are not tamper protection.
        _tree(
            tmp_path,
            {
                f"{MAIN}/Rating.kt": (
                    "object Rating {\n"
                    "    fun shouldAskForReview(context: Context): Boolean =\n"
                    '        context.packageManager.getInstallerPackageName(context.packageName) == "com.android.vending"\n'
                    "}\n"
                )
            },
        )
        result = RuntimeProtectionAnalyzer().analyze(tmp_path, "android")
        assert not result.tamper_detection.detected
        assert result.tamper_detection.details.startswith("Not detected (weak hints: Installer source read")

"""The manifest and pinning checks on a realistic Android project report only what is wrong, at the right line.

Fixture ``tests/fixtures/android_security``: a launcher activity, a BROWSABLE deep-link activity, an
exported service without a permission, no ``android:allowBackup``, the CAMERA permission, and
certificate pinning only in ``app/src/main/res/xml/network_security_config.xml``.
"""

import shutil
from pathlib import Path

from click.testing import CliRunner

from framework.cli.security import security
from framework.security.advanced.base import RiskLevel
from framework.security.advanced.pinning import CertificatePinningAnalyzer
from framework.security.sast.analyzer import SASTAnalyzer
from framework.security.sast.android_manifest import AndroidManifestAnalyzer
from framework.security.sast.base import Severity, VulnerabilityType

FIXTURE = Path(__file__).parent / "fixtures" / "android_security"
MANIFEST = FIXTURE / "app" / "src" / "main" / "AndroidManifest.xml"

# (type, severity, line, title) — lines are the start tags in the fixture manifest.
EXPECTED = [
    (VulnerabilityType.BACKUP_ENABLED, Severity.LOW, 7, "android:allowBackup is not set (defaults to true)"),
    (VulnerabilityType.INSECURE_DEEP_LINK, Severity.MEDIUM, 31, "Exported service without permission"),
    (VulnerabilityType.DANGEROUS_PERMISSION, Severity.INFO, 5, "Dangerous permission: android.permission.CAMERA"),
]


def _summary(findings):
    """The comparable shape of a list of SAST findings."""
    return [(f.vulnerability_type, f.severity, f.line_number, f.title) for f in findings]


def test_manifest_findings_are_exact_with_real_lines():
    assert _summary(AndroidManifestAnalyzer().analyze(MANIFEST)) == EXPECTED


def test_project_sast_reports_only_the_manifest_findings():
    result = SASTAnalyzer().analyze(FIXTURE)
    assert sorted(_summary(result.findings), key=str) == sorted(EXPECTED, key=str)
    assert {f.file_path for f in result.findings} == {str(MANIFEST)}


def test_launcher_and_deep_link_activities_are_not_reported():
    titles = " ".join(f.description for f in AndroidManifestAnalyzer().analyze(MANIFEST))
    assert ".MainActivity" not in titles and ".DeepLinkActivity" not in titles
    assert ".SyncService" in titles


def test_explicit_allow_backup_true_stays_medium_at_the_attribute_line(tmp_path):
    manifest = tmp_path / "AndroidManifest.xml"
    manifest.write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
        "\n"
        "  <application\n"
        '      android:label="Bank"\n'
        '      android:allowBackup="true"\n'
        '      android:usesCleartextTraffic="true"/>\n'
        "</manifest>\n",
        encoding="utf-8",
    )
    assert _summary(AndroidManifestAnalyzer().analyze(manifest)) == [
        (VulnerabilityType.BACKUP_ENABLED, Severity.MEDIUM, 5, "Application backup enabled"),
        (VulnerabilityType.CLEARTEXT_TRANSMISSION, Severity.HIGH, 6, "Cleartext traffic allowed"),
    ]


def test_exported_activity_without_entry_point_is_still_reported(tmp_path):
    manifest = tmp_path / "AndroidManifest.xml"
    manifest.write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '  <application android:allowBackup="false">\n'
        '    <activity android:name=".Admin" android:exported="true">\n'
        '      <intent-filter><action android:name="com.example.ADMIN"/></intent-filter>\n'
        "    </activity>\n"
        "  </application>\n"
        "</manifest>\n",
        encoding="utf-8",
    )
    assert _summary(AndroidManifestAnalyzer().analyze(manifest)) == [
        (VulnerabilityType.INSECURE_DEEP_LINK, Severity.MEDIUM, 3, "Exported activity without permission")
    ]


def test_launcher_activity_with_an_extra_open_filter_is_still_reported(tmp_path):
    # The launcher filter does not excuse a second filter any app can send a custom action to.
    manifest = tmp_path / "AndroidManifest.xml"
    manifest.write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '  <application android:allowBackup="false">\n'
        '    <activity android:name=".Pay" android:exported="true">\n'
        "      <intent-filter>\n"
        '        <action android:name="android.intent.action.MAIN"/>\n'
        '        <category android:name="android.intent.category.LAUNCHER"/>\n'
        "      </intent-filter>\n"
        "      <intent-filter>\n"
        '        <action android:name="com.x.action.TRANSFER_FUNDS"/>\n'
        '        <category android:name="android.intent.category.DEFAULT"/>\n'
        "      </intent-filter>\n"
        "    </activity>\n"
        "  </application>\n"
        "</manifest>\n",
        encoding="utf-8",
    )
    assert _summary(AndroidManifestAnalyzer().analyze(manifest)) == [
        (VulnerabilityType.INSECURE_DEEP_LINK, Severity.MEDIUM, 3, "Exported activity without permission")
    ]


def test_pinning_in_module_network_security_config_is_found():
    # The config sits at app/src/main/res/xml, not <scan root>/res/xml: from the project root,
    # the module dir and src/main alike it is found, so there is no "no pinning" finding.
    for root in (FIXTURE, FIXTURE / "app", FIXTURE / "app" / "src" / "main"):
        assert CertificatePinningAnalyzer().analyze_android(root) == []


def test_pinning_in_a_config_named_by_the_manifest_is_found(tmp_path):
    main = tmp_path / "app" / "src" / "main"
    shutil.copytree(FIXTURE / "app" / "src" / "main", main)
    (main / "res" / "xml" / "network_security_config.xml").rename(main / "res" / "xml" / "net_pins.xml")
    manifest = main / "AndroidManifest.xml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("@xml/network_security_config", "@xml/net_pins"),
        encoding="utf-8",
    )
    assert CertificatePinningAnalyzer().analyze_android(tmp_path) == []


def test_no_pinning_found_is_info_not_high(tmp_path):
    (tmp_path / "App.kt").write_text("class App\n", encoding="utf-8")
    vulns = CertificatePinningAnalyzer().analyze_android(tmp_path)
    assert [(v.id, v.risk_level) for v in vulns] == [("CERT-NO-PINNING", RiskLevel.INFO)]
    (tmp_path / "App.swift").write_text("struct App {}\n", encoding="utf-8")
    vulns = CertificatePinningAnalyzer().analyze_ios(tmp_path)
    assert [(v.id, v.risk_level) for v in vulns] == [("CERT-NO-PINNING-IOS", RiskLevel.INFO)]


def test_cli_on_the_fixture():
    runner = CliRunner()
    pinning = runner.invoke(security, ["pinning", str(FIXTURE), "-p", "android"])
    assert pinning.exit_code == 0, pinning.output
    assert "properly configured" in pinning.output
    sast = runner.invoke(security, ["sast", str(FIXTURE)])
    text = " ".join(sast.output.split())
    assert "Found 3 Vulnerabilities" in text
    assert sast.exit_code == 0, sast.output  # nothing critical or high

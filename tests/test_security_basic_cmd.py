"""Behaviour tests for the basic security subcommands (`security scan/audit/list/compare`).

These drive the real ``SecurityScanner`` over a minimal in-memory APK/IPA (a real
zip so the stdlib string/zip scanning runs for real), plus the pure ``compare``
report-diff logic over real JSON report files. Only unavoidable heavy tooling
(apktool/androguard) is absent, and the scanner is honest about that — so the
exit codes and rendered summaries under test are genuine.
"""

import json
import plistlib
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from framework.cli.security import security


@pytest.fixture()
def runner():
    return CliRunner()


def _no_crash(result):
    assert result.exception is None or isinstance(
        result.exception, SystemExit
    ), f"command crashed: {result.exception!r}\n{result.output}"


def _fake_apk(path: Path, entry="classes.dex", content="hello = 1") -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(entry, content)
    return path


# ---------------------------------------------------------------------------- scan


def test_scan_missing_path_exits_one(runner, tmp_path):
    result = runner.invoke(security, ["scan", str(tmp_path / "nope.apk"), "-p", "android", "-n", "App"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "Path not found" in result.output


def test_scan_android_clean_apk_exits_zero(runner, tmp_path):
    apk = _fake_apk(tmp_path / "app.apk")
    result = runner.invoke(security, ["scan", str(apk), "-p", "android", "-n", "App"])
    _no_crash(result)
    # No apktool/bytecode → only an INFO coverage note → no critical/high → exit 0.
    assert result.exit_code == 0
    assert "Security Scan Results" in result.output
    # ...but a partial scan is never summarised as "LOW RISK": the gap is shown and the
    # risk level is left undetermined.
    text = " ".join(result.output.split())
    assert "LOW RISK" not in result.output
    assert "Partial analysis: Only the APK's embedded strings were scanned." in text
    assert "Risk Level: not determined" in text


def test_scan_partial_risk_level_says_what_it_covers(runner, tmp_path):
    ipa = _fake_ipa(tmp_path / "app.ipa")  # ATS disabled -> HIGH; Mach-O checks not analysed
    result = runner.invoke(security, ["scan", str(ipa), "-p", "ios", "-n", "App"])
    _no_crash(result)
    text = " ".join(result.output.split())
    assert "Risk Level: HIGH RISK (from the parts that were analysed)" in text


def test_scan_writes_report_file(runner, tmp_path):
    apk = _fake_apk(tmp_path / "app.apk")
    out = tmp_path / "report.json"
    result = runner.invoke(security, ["scan", str(apk), "-p", "android", "-n", "App", "-o", str(out), "-f", "json"])
    _no_crash(result)
    assert out.exists()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["app_name"] == "App" and "summary" in data


def test_scan_ios_ipa(runner, tmp_path):
    ipa = _fake_apk(tmp_path / "app.ipa", entry="Info.plist", content="<plist></plist>")
    result = runner.invoke(security, ["scan", str(ipa), "-p", "ios", "-n", "App"])
    _no_crash(result)
    assert "Platform: ios" in result.output


def _fake_ipa(path: Path) -> Path:
    # A real app-bundle Info.plist: ATS disabled (HIGH) and a cleartext URL (MEDIUM).
    info = {
        "NSAppTransportSecurity": {"NSAllowsArbitraryLoads": True},
        "APIBaseURL": "http://api.example.com",
    }
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Payload/App.app/Info.plist", plistlib.dumps(info))
    return path


# --------------------------------------------------------------------------- audit


def test_audit_missing_path_exits_one(runner, tmp_path):
    result = runner.invoke(security, ["audit", str(tmp_path / "nope.apk"), "-p", "android", "-n", "App"])
    _no_crash(result)
    assert result.exit_code == 1


def test_audit_renders_findings(runner, tmp_path):
    ipa = _fake_ipa(tmp_path / "app.ipa")
    result = runner.invoke(security, ["audit", str(ipa), "-p", "ios", "-n", "App"])
    _no_crash(result)
    # The real iOS scan reads Info.plist (ATS disabled -> HIGH) and emits the INFO
    # coverage note. An audit that rendered nothing would read as a clean bill of
    # health, which is the one thing this scanner must never say by accident.
    assert "ATS Disabled" in result.output
    assert "Partial analysis" in result.output
    assert "PIE Not Enabled" not in result.output  # no binary-protection claim without Mach-O evidence


def test_audit_severity_filter_is_applied(runner, tmp_path):
    ipa = _fake_ipa(tmp_path / "app.ipa")
    medium = runner.invoke(security, ["audit", str(ipa), "-p", "ios", "-n", "App", "--severity", "medium"])
    critical = runner.invoke(security, ["audit", str(ipa), "-p", "ios", "-n", "App", "--severity", "critical"])
    _no_crash(medium)
    _no_crash(critical)
    # --severity medium keeps the MEDIUM finding and drops the HIGH one and the INFO note...
    assert "Insecure HTTP URLs" in medium.output
    assert "ATS Disabled" not in medium.output
    assert "Partial analysis" not in medium.output
    # ...and nothing here is critical, so that filter renders nothing at all.
    assert "Insecure HTTP URLs" not in critical.output and "ATS Disabled" not in critical.output


# ---------------------------------------------------------------------------- list


def test_list_shows_owasp_categories(runner):
    result = runner.invoke(security, ["list"])
    _no_crash(result)
    assert "M1" in result.output and "Insecure Data Storage" in result.output


# ------------------------------------------------------------------------- compare


def _report(path: Path, counts) -> Path:
    critical, high, medium, low = counts
    path.write_text(
        json.dumps(
            {
                "summary": {
                    "critical": critical,
                    "high": high,
                    "medium": medium,
                    "low": low,
                    "total_findings": critical + high + medium + low,
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def test_compare_missing_file_exits_one(runner, tmp_path):
    v1 = _report(tmp_path / "v1.json", (0, 0, 0, 0))
    result = runner.invoke(security, ["compare", "App", str(v1), str(tmp_path / "missing.json")])
    _no_crash(result)
    assert result.exit_code == 1
    assert "not found" in result.output


def test_compare_reports_improvement(runner, tmp_path):
    v1 = _report(tmp_path / "v1.json", (2, 3, 1, 0))  # 6 findings
    v2 = _report(tmp_path / "v2.json", (0, 1, 1, 0))  # 2 findings
    result = runner.invoke(security, ["compare", "App", str(v1), str(v2)])
    _no_crash(result)
    assert "Security improved" in result.output


def test_compare_reports_degradation(runner, tmp_path):
    v1 = _report(tmp_path / "v1.json", (0, 0, 1, 0))
    v2 = _report(tmp_path / "v2.json", (1, 2, 1, 0))
    result = runner.invoke(security, ["compare", "App", str(v1), str(v2)])
    _no_crash(result)
    assert "Security degraded" in result.output


def test_compare_reports_no_change(runner, tmp_path):
    v1 = _report(tmp_path / "v1.json", (1, 1, 1, 1))
    v2 = _report(tmp_path / "v2.json", (1, 1, 1, 1))
    result = runner.invoke(security, ["compare", "App", str(v1), str(v2)])
    _no_crash(result)
    assert "No change" in result.output

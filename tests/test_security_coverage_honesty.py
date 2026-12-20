"""The source checks read Dart, and never give a clean verdict on code they did not read.

Found on the Flutter corpus apps (Wonderous, Flutter Gallery):

- Dart was never read: SAST and the secrets scan skipped every ``.dart`` file, so an access + secret
  key pair hardcoded in a Dart service and a Maps key in ``web/index.html`` were missed. The secrets
  walk also skipped ``.html``, ``.arb``, ``build.gradle.kts`` and dotenv files (``Path('.env').suffix
  == ''``).
- ``secrets``, ``code`` and ``privacy`` printed "No ... found!" and exited 0 after reading 0 files
  (a directory of only unsupported files, or one unsupported file).
- No command said which files it could not analyse; the SAST JSON said ``"language": "auto"`` for
  ``-l all``.

Every key below is built at runtime, so no key-shaped literal sits in the repo.
"""

import json
import random
import string
import textwrap
from pathlib import Path

import pytest
from click.testing import CliRunner

from framework.cli.security import security
from framework.security.advanced.base import RiskLevel
from framework.security.advanced.secrets import HardcodedSecretsScanner
from framework.security.sast.analyzer import SASTAnalyzer
from framework.security.sast.base import Severity, VulnerabilityType


@pytest.fixture()
def runner(monkeypatch):
    # A wide terminal, so Rich does not wrap a long tmp path or a "Not analysed" line mid-token.
    monkeypatch.setenv("COLUMNS", "300")
    return CliRunner()


def _random(n, seed):
    return "".join(random.Random(seed).choices(string.ascii_letters + string.digits, k=n))


def _google_key():
    return "AIza" + _random(35, 1)


def _stripe_key():
    return "sk_" + "live_" + _random(24, 2)


def _project(tmp_path: Path, files) -> Path:
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content), encoding="utf-8")
    return tmp_path


def _no_crash(result):
    assert result.exception is None or isinstance(
        result.exception, SystemExit
    ), f"command crashed: {result.exception!r}\n{result.output}"


# A Dart service with an access + secret key pair, the Wonderous unsplash_service.dart shape.
_DART_KEYS = "String serviceAccessKey = '%s';\nString serviceSecretKey = '%s';\n" % (_random(43, 3), _random(43, 4))

_DART_TRUST_ALL = """\
import 'dart:io';

HttpClient insecureClient() {
  final client = HttpClient();
  client.badCertificateCallback = (X509Certificate cert, String host, int port) => true;
  return client;
}
"""


# --------------------------------------------------------------------------- secrets scan


def test_secrets_scan_reads_dart_html_arb_kts_and_dotenv(tmp_path):
    _project(
        tmp_path,
        {
            "lib/logic/service.dart": _DART_KEYS,
            # The Wonderous web/index.html shape (the key is followed by more query parameters).
            "web/index.html": '<script src="https://maps.googleapis.com/maps/api/js?key=%s&libraries=marker&'
            'loading=async" async defer></script>\n' % _google_key(),
            "lib/l10n/app_en.arb": json.dumps({"mapsKey": _google_key()}),
            "android/app/build.gradle.kts": 'val stripe = "%s"\n' % _stripe_key(),
            ".env": "STRIPE=%s\n" % _stripe_key(),
            "config/.env.production": "STRIPE=%s\n" % _stripe_key(),
        },
    )
    scanner = HardcodedSecretsScanner()
    files = {
        Path(f.location.rsplit(":", 1)[0]).relative_to(tmp_path).as_posix() for f in scanner.scan_directory(tmp_path)
    }
    assert files == {
        "lib/logic/service.dart",
        "web/index.html",
        "lib/l10n/app_en.arb",
        "android/app/build.gradle.kts",
        ".env",
        "config/.env.production",
    }
    dart = scanner.scan_file(tmp_path / "lib/logic/service.dart")
    assert any(f.risk_level in (RiskLevel.HIGH, RiskLevel.CRITICAL) and f.location.endswith(":2") for f in dart)


def test_a_password_field_label_in_an_arb_file_is_not_a_password(tmp_path):
    # Localization values are UI text: "loginPassword" holds the label of the password field.
    _project(tmp_path, {"lib/l10n/intl_es.arb": json.dumps({"loginPassword": "Contraseña segura"}, ensure_ascii=False)})
    assert HardcodedSecretsScanner().scan_directory(tmp_path) == []
    # The same assignment in code is still a hardcoded password.
    kt = _project(tmp_path, {"Login.kt": 'val password = "Contraseña segura"\n'}) / "Login.kt"
    assert [f.title for f in HardcodedSecretsScanner().scan_file(kt)] == ["Hardcoded Password in Code Detected"]


def test_a_password_value_never_spans_two_string_literals(tmp_path):
    # Flutter Gallery's code viewer: 'password ' closes one literal, the next line opens another.
    dart = """\
    final spans = [
      TextSpan(text: 'password '),
      TextSpan(style: codeStyle.punctuation, text: ':'),
    ];
    """
    path = _project(tmp_path, {"code_segments.dart": dart}) / "code_segments.dart"
    assert HardcodedSecretsScanner().scan_file(path) == []


def test_secrets_cli_reports_the_secret_in_one_dart_file(runner, tmp_path):
    # Was: scan_directory(file) walked nothing and printed "No hardcoded secrets found!", exit 0.
    path = _project(tmp_path, {"service.dart": _DART_KEYS}) / "service.dart"
    result = runner.invoke(security, ["secrets", str(path)])
    _no_crash(result)
    assert "potential secret(s)" in result.output
    assert result.exit_code == 1


def test_secrets_cli_on_files_it_cannot_read_is_not_a_clean_result(runner, tmp_path):
    src = _project(tmp_path, {"cmd/main.go": "package main\n", "cmd/util.go": "package main\n"})
    for target in (src, src / "cmd" / "main.go"):
        result = runner.invoke(security, ["secrets", str(target)])
        _no_crash(result)
        assert result.exit_code == 1
        assert "No hardcoded secrets found" not in result.output
        assert "NOT a clean result" in result.output
        assert ".go file" in result.output and "(Go)" in result.output


def test_secrets_cli_clean_run_that_read_everything_is_still_clean(runner, tmp_path):
    result = runner.invoke(security, ["secrets", str(_project(tmp_path, {"app.dart": "final greeting = 'hi';\n"}))])
    _no_crash(result)
    assert result.exit_code == 0
    assert "✓ No hardcoded secrets found!" in result.output
    assert "Not analysed" not in result.output


# --------------------------------------------------------------------------- code / privacy


@pytest.mark.parametrize(
    "command, clean", [("code", "No secure coding issues"), ("privacy", "compliance issues found")]
)
def test_code_and_privacy_on_dart_only_are_not_a_clean_result(runner, tmp_path, command, clean):
    src = _project(tmp_path, {"lib/a.dart": "void main() {}\n", "lib/b.dart": "void b() {}\n"})
    for target in (src, src / "lib" / "a.dart"):
        result = runner.invoke(security, [command, str(target)])
        _no_crash(result)
        assert result.exit_code == 1, result.output
        assert clean not in result.output
        assert "NOT a clean result" in result.output
        assert ".dart file" in result.output and "(Dart)" in result.output


@pytest.mark.parametrize("command", ["code", "privacy"])
def test_a_partial_read_says_what_it_did_not_analyse(runner, tmp_path, command):
    src = _project(tmp_path, {"MainActivity.kt": "class MainActivity\n", **{f"lib/w{i}.dart": "" for i in range(3)}})
    result = runner.invoke(security, [command, str(src)])
    _no_crash(result)
    assert result.exit_code == 0
    assert "Not analysed" in result.output
    assert "3 .dart files (Dart)" in result.output
    assert "in the 1 file(s) read — not a clean result" in result.output


def test_code_reads_one_named_source_file(runner, tmp_path):
    path = _project(tmp_path, {"A.java": "double x = Math.random();\n"}) / "A.java"
    result = runner.invoke(security, ["code", str(path)])
    _no_crash(result)
    assert "Insecure Random Number Generator" in result.output


# --------------------------------------------------------------------------- SAST


def test_sast_flags_a_dart_trust_all_certificate_callback(tmp_path):
    path = _project(tmp_path, {"net.dart": _DART_TRUST_ALL}) / "net.dart"
    findings = SASTAnalyzer().analyze_file(path)
    assert [(f.line_number, f.severity, f.vulnerability_type) for f in findings] == [
        (5, Severity.HIGH, VulnerabilityType.IMPROPER_CERT_VALIDATION)
    ]


@pytest.mark.parametrize(
    "code, flagged",
    [
        ("client.badCertificateCallback = (cert, host, port) {\n  return true;\n};", True),
        ("..badCertificateCallback = (_, __, ___) => true", True),
        ("SecureSocket.connect(host, 443, onBadCertificate: (_) => true);", True),
        ("client.badCertificateCallback = (cert, host, port) => host == 'localhost';", False),
        ("// client.badCertificateCallback = (cert, host, port) => true;", False),
    ],
)
def test_dart_trust_all_only_when_the_callback_returns_true(tmp_path, code, flagged):
    path = _project(tmp_path, {"net.dart": code + "\n"}) / "net.dart"
    certs = [
        f
        for f in SASTAnalyzer().analyze_file(path)
        if f.vulnerability_type == VulnerabilityType.IMPROPER_CERT_VALIDATION
    ]
    assert bool(certs) is flagged


def test_sast_reports_a_hardcoded_dart_key_but_not_a_widget_key_or_an_interpolation(tmp_path):
    path = _project(tmp_path, {"service.dart": _DART_KEYS}) / "service.dart"
    keys = [f for f in SASTAnalyzer().analyze_file(path) if f.vulnerability_type == VulnerabilityType.HARDCODED_KEY]
    assert {f.line_number for f in keys} == {1, 2}
    # A widget/controller key argument, and a value built at run time by string interpolation.
    widget = (
        "_controller = YoutubePlayerController(\n  key: 'youtube-player',\n);\n"
        "final pluralKey = '$resourceId$suffix';\nfinal secretKey = '${prefix}_suffix_value';\n"
    )
    path = _project(tmp_path, {"viewer.dart": widget}) / "viewer.dart"
    assert [
        f for f in SASTAnalyzer().analyze_file(path) if f.vulnerability_type == VulnerabilityType.HARDCODED_KEY
    ] == []


def test_sast_directory_scan_reads_dart_and_counts_what_it_cannot(tmp_path):
    _project(tmp_path, {"lib/net.dart": _DART_TRUST_ALL, "go/main.go": "package main\n", "build/gen.go": ""})
    result = SASTAnalyzer().analyze(tmp_path, language="dart")
    assert result.files_scanned == 1
    assert [f.vulnerability_type for f in result.findings] == [VulnerabilityType.IMPROPER_CERT_VALIDATION]
    assert result.not_analysed == {".go": 1}  # build/ is excluded, as for the files SAST reads


def test_sast_cli_json_records_the_language_requested_and_what_was_not_analysed(runner, tmp_path):
    src = _project(tmp_path, {"lib/net.dart": _DART_TRUST_ALL, "native/a.cpp": "", "native/b.cpp": ""})
    out = tmp_path / "sast.json"
    result = runner.invoke(security, ["sast", str(src), "-l", "all", "-f", "json", "-o", str(out)])
    _no_crash(result)
    assert result.exit_code == 1  # one HIGH
    assert "2 .cpp files (C++): no SAST rules for this language" in result.output
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["language"] == "all"
    assert report["not_analysed"] == {".cpp": 2}


def test_sast_cli_on_unsupported_files_lists_them(runner, tmp_path):
    result = runner.invoke(security, ["sast", str(_project(tmp_path, {"main.go": "package main\n"}))])
    _no_crash(result)
    assert result.exit_code == 1
    assert "NOT a clean result" in result.output
    assert "1 .go file (Go)" in result.output

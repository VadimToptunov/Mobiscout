"""`mobiscout security comprehensive` on an APK/IPA, checked through the CLI output.

The runtime-protection analyzer reports an app binary as "Not analysed" (#645), but the
command still printed that row as "Complete, Score: 0%" and derived "MODERATE RISK -
Missing runtime protections" from it — a verdict about code that was never read. The real
runtime analyzer runs here; decompilation and SAST are stubbed so the outcome does not
depend on jadx/apktool being installed.
"""

import json
import zipfile
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from framework.cli.security import comprehensive_service as svc
from framework.cli.security import security


def _archive(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("classes.dex", b"dex\n035\x00 Lcom/example/MainActivity; onCreate")
    return path


@pytest.fixture()
def stub_decompile_and_sast(monkeypatch, tmp_path):
    """A decompile with no issues and a SAST run over ``files_scanned`` files with no findings."""
    out_dir = tmp_path / "decompiled"
    out_dir.mkdir()
    decompiled = SimpleNamespace(
        output_dir=str(out_dir), security_findings=[], not_analysed=[], nothing_read=False, to_dict=lambda: {}
    )
    sast = SimpleNamespace(findings=[], files_scanned=3, not_analysed={}, to_dict=lambda: {})
    monkeypatch.setattr(svc, "Decompiler", lambda: SimpleNamespace(decompile=lambda *a, **k: decompiled))
    monkeypatch.setattr(svc, "SASTAnalyzer", lambda: SimpleNamespace(analyze=lambda p: sast))
    return sast


def _run(app, platform, *extra):
    return CliRunner().invoke(security, ["comprehensive", str(app), "-p", platform, "-n", "App", *extra])


def _row(output, name):
    """The summary-table row for ``name`` (not the header or progress lines that also name it)."""
    table = output.split("COMPREHENSIVE ANALYSIS SUMMARY", 1)[1]
    return next(line for line in table.splitlines() if line.startswith(f"│ {name} "))


def _text(result):
    """The output with rich's line wrapping undone, for matching whole sentences."""
    return " ".join(result.output.split())


@pytest.mark.parametrize("platform, name", [("android", "app.apk"), ("ios", "app.ipa")])
def test_binary_runtime_row_is_not_analysed_and_does_not_drive_the_verdict(
    stub_decompile_and_sast, tmp_path, platform, name
):
    out = tmp_path / "reports"
    result = _run(_archive(tmp_path / name), platform, "-o", str(out))

    assert "Not analysed" in _row(result.output, "Runtime Protection")
    assert "Score: 0%" not in result.output
    assert "Complete" not in _row(result.output, "Runtime Protection")
    assert "MODERATE RISK" not in result.output
    assert "reasonable security posture" not in result.output
    assert "Based on: SAST." in _text(result)
    assert "Not analysed: Runtime Protection, Supply Chain, DAST." in _text(result)
    assert result.exit_code == 0  # SAST ran and found nothing

    summary = json.loads((out / "App_summary.json").read_text(encoding="utf-8"))
    assert summary["runtime_score"] is None
    assert "Runtime Protection" in summary["analyses_not_analysed"]
    runtime = json.loads((out / "App_runtime.json").read_text(encoding="utf-8"))
    assert runtime["score"] is None and runtime["not_analysed"].startswith(f"Not analysed: {name}")


def test_an_all_not_analysed_run_says_so_plainly(stub_decompile_and_sast, tmp_path):
    stub_decompile_and_sast.files_scanned = 0
    result = _run(_archive(tmp_path / "app.apk"), "android")

    for name in ("SAST", "Runtime Protection", "Supply Chain", "DAST"):
        assert "Not analysed" in _row(result.output, name), name
    assert "No risk verdict: none of SAST, Runtime Protection, Supply Chain, DAST ran" in _text(result)
    assert "RISK -" not in result.output and "security posture" not in result.output
    assert result.exit_code == 1


def test_source_path_is_used_for_runtime_protections(stub_decompile_and_sast, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "Guard.kt").write_text("fun f() = RootBeer(ctx).isRooted && Debug.isDebuggerConnected()\n", encoding="utf-8")
    result = _run(_archive(tmp_path / "app.apk"), "android", "-s", str(src))

    row = _row(result.output, "Runtime Protection")
    assert "Complete" in row and "Score: 29%" in row  # root + debug: 2 of 7
    assert "MODERATE RISK - Missing runtime protections." in _text(result)


# A directory the runtime analyzer reads no file from used to be scored like source with no
# protections: "Runtime Protection │ Complete │ Score: 0%" and "MODERATE RISK - Missing runtime
# protections", while the SAST row of the same run said the directory had no analyzable source.
@pytest.mark.parametrize(
    "platform, files",
    [("android", {}), ("android", {"README.md": "docs only\n"}), ("ios", {"Guard.kt": "fun f() = RootBeer(c)\n"})],
)
def test_source_dir_without_platform_source_is_not_analysed(stub_decompile_and_sast, tmp_path, platform, files):
    src = tmp_path / "src"
    src.mkdir()
    for name, content in files.items():
        (src / name).write_text(content, encoding="utf-8")
    result = _run(_archive(tmp_path / "app.apk"), platform, "-s", str(src))

    row = _row(result.output, "Runtime Protection")
    assert "Not analysed" in row and "Complete" not in row
    assert f"no {platform} source files" in _text(result)
    assert "Score: 0%" not in result.output and "MODERATE RISK" not in result.output
    assert "Runtime Protection" in _text(result).split("Not analysed: ")[-1]


@pytest.fixture()
def unreachable(monkeypatch):
    """No TLS connection can be made to any host (what an unreachable --target-host gives)."""
    import socket

    def _refused(*args, **kwargs):
        raise ConnectionRefusedError(61, "Connection refused")

    monkeypatch.setattr(socket, "create_connection", _refused)


# An unreachable --target-host was recorded as "DAST │ Complete │ 0 issues", listed in "Based
# on:", and with the other analyses clean gave "Application has reasonable security posture".
def test_unreachable_dast_target_is_not_analysed(stub_decompile_and_sast, unreachable, tmp_path):
    out = tmp_path / "reports"
    result = _run(_archive(tmp_path / "app.apk"), "android", "-t", "127.0.0.1", "-o", str(out))

    row = _row(result.output, "DAST")
    assert "Not analysed" in row and "0 issues" not in row
    text = _text(result)
    assert "no TLS connection to 127.0.0.1:443" in text
    assert "Based on: SAST." in text and "Not analysed: Runtime Protection, Supply Chain, DAST." in text
    assert "security posture" not in text
    assert not (out / "App_dast.json").exists()
    assert "DAST" in json.loads((out / "App_summary.json").read_text(encoding="utf-8"))["analyses_not_analysed"]


# The decompilation row was "Complete, N issues" even for an IPA with no Payload/*.app, and
# its issues included "Missing Protection: … not detected in binary" about code never read.
def test_decompile_row_is_not_analysed_when_nothing_in_the_binary_was_read(monkeypatch, tmp_path):
    sast = SimpleNamespace(findings=[], files_scanned=3, not_analysed={}, to_dict=lambda: {})
    monkeypatch.setattr(svc, "SASTAnalyzer", lambda: SimpleNamespace(analyze=lambda p: sast))
    out = tmp_path / "reports"
    result = _run(_archive(tmp_path / "app.ipa"), "ios", "-o", str(out))

    row = _row(result.output, "Binary Decompilation")
    assert "Not analysed" in row and "Complete" not in row
    assert "no Payload/*.app bundle in app.ipa" in _text(result)
    decompiled = json.loads((out / "App_decompile.json").read_text(encoding="utf-8"))
    titles = [f["title"] for f in decompiled["security_findings"]]
    assert not any(t.startswith("Missing Protection") for t in titles), titles
    assert decompiled["not_analysed"] == ["no Payload/*.app bundle in app.ipa"]


# A source directory as APP_PATH crashed with "ValueError: Unsupported binary type: " (the
# decompiler only reads .apk/.ipa). Now the source analyses run on it, the decompilation row
# says no binary was given, and the real analyzers (nothing stubbed) find a hardcoded key.
def _flutter_source(root):
    (root / "lib" / "logic").mkdir(parents=True)
    (root / "lib" / "logic" / "photo_service.dart").write_text(
        "class PhotoService {}\n"
        "String photoAccessKey = 'kX9mQ2vR7tLp4WzN-8bYc3HdF6gJs1AeU';\n"
        "String photoSecretKey = 'Tq5nB8wE2rYh7KdM-3sVz9LcX4fGa6PjR';\n",
        encoding="utf-8",
    )
    kotlin = root / "android" / "app" / "src" / "main" / "kotlin"
    kotlin.mkdir(parents=True)
    (kotlin / "MainActivity.kt").write_text("class MainActivity : FlutterActivity()\n", encoding="utf-8")
    return root


def test_source_directory_app_path_is_scanned(tmp_path):
    src = _flutter_source(tmp_path / "wonders")
    out = tmp_path / "reports"
    result = _run(src, "android", "-o", str(out))

    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    text = _text(result)
    assert "Binary: none (source directory)" in text
    row = _row(result.output, "Binary Decompilation")
    assert "Not analysed" in row and "Complete" not in row
    assert "Not analysed" not in _row(result.output, "SAST")
    assert "CRITICAL RISK" in text and "Not analysed: Binary Decompilation, Supply Chain, DAST." in text
    assert result.exit_code == 2

    assert not (out / "App_decompile.json").exists()
    summary = json.loads((out / "App_summary.json").read_text(encoding="utf-8"))
    assert summary["analyses_not_analysed"]["Binary Decompilation"] == "no binary given (wonders is a source directory)"
    sast = json.loads((out / "App_sast.json").read_text(encoding="utf-8"))
    keys = sorted(
        (f["line_number"], f["severity"]) for f in sast["findings"] if f["file_path"].endswith("photo_service.dart")
    )
    assert keys == [(2, "critical"), (3, "critical")]


def test_unsupported_app_path_is_a_clear_error(tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("x", encoding="utf-8")
    result = _run(notes, "android")

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)  # not an uncaught ValueError traceback
    assert "notes.txt is not a supported input: give an .apk, an .ipa, or the app's source directory" in _text(result)
    assert "COMPREHENSIVE" not in result.output

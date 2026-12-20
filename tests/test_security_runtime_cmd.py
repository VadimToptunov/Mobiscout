"""Behavior tests for the `security runtime` / `security protections` commands.

Both drive the RuntimeProtectionAnalyzer end-to-end through CliRunner. An app binary
(a tiny zip-based APK) is not analysed — protections are read from source — so it gets
no score and no "WEAK"/"lacks protections" verdict, yet still exits 1 (nothing checked
is not a pass). A source directory with no protections is scored "WEAK" and exits 1.
Report export (json/html) is exercised so the serialisation call sites stay wired.
"""

import json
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


def _apk(tmp_path: Path, name: str = "app.apk") -> str:
    apk = tmp_path / name
    with zipfile.ZipFile(apk, "w") as z:
        z.writestr("classes.dex", b"just some bytes, no protections here")
        z.writestr("AndroidManifest.xml", b"<manifest package='com.example.app'/>")
    return str(apk)


def _text(result):
    """The output with rich's line wrapping undone."""
    return " ".join(result.output.split())


def test_runtime_binary_is_not_analysed_not_weak(runner, tmp_path):
    # An APK is not read, so no score and no verdict — "0% - WEAK" was a claim about code
    # never analysed. It still exits 1: nothing checked is not a pass.
    result = runner.invoke(security, ["runtime", _apk(tmp_path), "--platform", "android"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "Protection Score: Not analysed: app.apk is an app binary" in _text(result)
    assert "WEAK" not in result.output and "0%" not in result.output
    assert "Missing" not in result.output and "Bypass" not in result.output


def test_runtime_weak_source_exits_one(runner, tmp_path):
    # A source tree with no protections is really analysed -> WEAK verdict -> exit code 1.
    (tmp_path / "Main.kt").write_text("fun main() = println(1)\n", encoding="utf-8")
    result = runner.invoke(security, ["runtime", str(tmp_path), "--platform", "android"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "Protection Score: 0% - WEAK" in result.output


def test_runtime_writes_json_report(runner, tmp_path):
    out = tmp_path / "runtime.json"
    result = runner.invoke(
        security,
        ["runtime", _apk(tmp_path), "-p", "android", "-o", str(out), "-f", "json"],
    )
    _no_crash(result)
    # Exit is 1 (not analysed) but the report must still be written before exiting, and
    # carry no score a consumer could read as "unprotected".
    assert out.exists()
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["score"] is None and report["not_analysed"].startswith("Not analysed: app.apk")


def test_runtime_writes_html_report(runner, tmp_path):
    out = tmp_path / "runtime.html"
    result = runner.invoke(
        security,
        ["runtime", _apk(tmp_path), "-p", "android", "-o", str(out), "-f", "html"],
    )
    _no_crash(result)
    assert out.exists()
    html = out.read_text(encoding="utf-8")
    assert "Not analysed" in html and "0%" not in html and "Missing" not in html


def test_runtime_missing_file_exits_one(runner, tmp_path):
    result = runner.invoke(security, ["runtime", str(tmp_path / "nope.apk"), "-p", "android"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "not found" in result.output.lower()


def test_runtime_requires_platform(runner, tmp_path):
    # --platform is required; omitting it is a usage error (exit 2), never a crash.
    result = runner.invoke(security, ["runtime", _apk(tmp_path)])
    _no_crash(result)
    assert result.exit_code == 2


def test_protections_binary_is_not_analysed(runner, tmp_path):
    result = runner.invoke(security, ["protections", _apk(tmp_path), "-p", "android"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "Not analysed: app.apk is an app binary" in _text(result)
    assert "Protection Coverage" not in result.output and "lacks basic protections" not in result.output


def test_protections_weak_source_exits_one(runner, tmp_path):
    (tmp_path / "Main.kt").write_text("fun main() = println(1)\n", encoding="utf-8")
    result = runner.invoke(security, ["protections", str(tmp_path), "-p", "android"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "Protection Coverage: 0/6" in result.output and "lacks basic protections" in result.output


def test_protections_missing_file_exits_one(runner, tmp_path):
    result = runner.invoke(security, ["protections", str(tmp_path / "ghost.apk"), "-p", "ios"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "not found" in result.output.lower()


# A directory with no file the platform analyzer reads was scored like unprotected source:
# every protection "Missing", "Protection Score: 0% - WEAK", bypass claims, and
# "Protection Coverage: 0/6 / Application lacks basic protections!" for code never read.
@pytest.mark.parametrize("files", [{}, {"README.md": "docs only\n"}])
def test_runtime_dir_without_source_is_not_analysed(runner, tmp_path, files):
    for name, content in files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    result = runner.invoke(security, ["runtime", str(tmp_path), "-p", "android"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "Protection Score: Not analysed: no android source files" in _text(result)
    assert "Missing" not in result.output and "WEAK" not in result.output
    assert "Bypass" not in result.output


def test_runtime_dir_with_the_other_platforms_source_is_not_analysed(runner, tmp_path):
    (tmp_path / "Guard.kt").write_text("fun f() = RootBeer(ctx).isRooted\n", encoding="utf-8")
    result = runner.invoke(security, ["runtime", str(tmp_path), "-p", "ios"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "Not analysed: no ios source files" in _text(result)
    assert "WEAK" not in result.output


def test_protections_dir_without_source_is_not_analysed(runner, tmp_path):
    result = runner.invoke(security, ["protections", str(tmp_path), "-p", "android"])
    _no_crash(result)
    assert result.exit_code == 1
    assert "Not analysed: no android source files" in _text(result)
    assert "Protection Coverage" not in result.output and "lacks basic protections" not in result.output

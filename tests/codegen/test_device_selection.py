"""A generated kit says WHICH device it drives.

Without it a session asks Appium for "an iOS device" and XCUITest guesses — live, it picked an
SDK that was not installed (``'27.3' does not exist in the list of simctl SDKs``) and every test
errored before it ran; on Android UiAutomator2 silently takes the one connected device. So every
session setup, in every target and in both styles:

- honours ``MOBISCOUT_UDID`` / ``MOBISCOUT_DEVICE_NAME`` / ``MOBISCOUT_PLATFORM_VERSION``
  (``appium:udid`` / ``appium:deviceName`` / ``appium:platformVersion``), each only when set;
- on iOS with no ``MOBISCOUT_UDID``, drives the booted simulator (``xcrun simctl list devices
  booted -j``) — and when that cannot be found, asks for nothing, as before.

The rendered setups are checked for it, and the kits are EXECUTED to prove the session request
carries the device (Python and JS here; the JVM/.NET kits in test_jvm_dotnet_execution.py).
"""

import json
import os
import re
import sys
from pathlib import Path

import pytest

from framework.codegen import get_emitter
from framework.codegen.scaffold import scaffold_files
from framework.crawler.page_kit import FRAMEWORK_ONLY_TARGETS, _TARGET_FRAMEWORKS, build_target_framework
from framework.crawler.to_codegen import build_test_model
from tests.codegen.test_kit_execution import (
    _emit_pom_kit,
    _fake_app,
    _ios_login_catalog,
    _run_pytest,
    _shared_chrome,
)

_ENV_VARS = ("MOBISCOUT_UDID", "MOBISCOUT_DEVICE_NAME", "MOBISCOUT_PLATFORM_VERSION")
# The file of each kit that opens the Appium session.
_SETUP_FILES = re.compile(r"(conftest\.py|environment\.py|BaseTest\.java|Session\.(java|kt|cs)|wdio\.conf\.js)$")
_POM_TARGETS = sorted({**_TARGET_FRAMEWORKS, **FRAMEWORK_ONLY_TARGETS})
_FLAT_TARGETS = ["python_pytest", "python_pytest_bdd", "java_testng", "java_cucumber", "kotlin_appium"]
_BOOTED = "SIM-BOOTED-0001"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")
    for name in _ENV_VARS:  # the outer shell's device must not leak into a kit under test
        monkeypatch.delenv(name, raising=False)


def _crawl(platform):
    ios = platform == "ios"
    result = _ios_login_catalog() if ios else _shared_chrome()
    return result, build_test_model(result, app_package="com.x", app_activity=None if ios else ".Main")


def _assert_picks_device(setup: str, ios: bool, where: str) -> None:
    for name in _ENV_VARS:
        assert name in setup, f"{where}: does not read {name}:\n{setup}"
    assert re.search(r"[\"'](appium:)?udid[\"']", setup), f"{where}: never sets the udid capability:\n{setup}"
    if ios:
        assert "simctl" in setup and "booted" in setup, f"{where}: does not look for the booted simulator:\n{setup}"
    else:
        assert "simctl" not in setup, f"{where}: an Android-only kit has no simulator to look for"


def _setups(files):
    """The files of a kit that open its Appium session."""
    return {p: c for p, c in files.items() if _SETUP_FILES.search(p) and re.search("[nN]oReset", c)}


@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("target", _POM_TARGETS)
def test_every_page_object_kit_picks_its_device(target, platform):
    result, model = _crawl(platform)
    files = build_target_framework(target, result, model, "com.x") or {}
    setups = _setups(files)
    assert setups, f"{target}: no session setup among {sorted(files)}"
    for path, setup in setups.items():
        _assert_picks_device(setup, platform == "ios", f"{target}/{path}")


@pytest.mark.parametrize("target", _POM_TARGETS)
def test_every_cross_platform_kit_picks_its_device(target):
    from tests.codegen.test_cross_platform import _merged

    files = {**_TARGET_FRAMEWORKS, **FRAMEWORK_ONLY_TARGETS}[target](_merged())
    setups = _setups(files)
    assert setups, f"{target}: no session setup among {sorted(files)}"
    for path, setup in setups.items():
        _assert_picks_device(setup, True, f"{target}/{path} (cross-platform)")


@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("target", _FLAT_TARGETS)
def test_every_flat_kit_picks_its_device(target, platform):
    _, model = _crawl(platform)
    files = get_emitter(target).emit(model)
    setups = {p: c for p, c in files.items() if "MOBISCOUT_APPIUM_SERVER" in c}
    assert setups, f"{target}: no session setup among {sorted(files)}"
    for path, setup in setups.items():
        _assert_picks_device(setup, platform == "ios", f"{target} (flat) {path}")


@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("target", ["js_webdriverio", "js_cucumber"])
def test_the_flat_js_project_shell_picks_its_device(target, platform):
    # The flat JS tests run under the scaffold's wdio.conf.js — which used to hard-code
    # 'iPhone 15' as the device, whatever the machine had.
    _, model = _crawl(platform)
    conf = scaffold_files(model, target)["wdio.conf.js"]
    _assert_picks_device(conf, platform == "ios", f"{target} scaffold wdio.conf.js")
    assert "iPhone 15" not in conf and "Android Device" not in conf, conf


# --- executed: the session request carries the device ------------------------------------------


def _fake_xcrun(tmp: Path, monkeypatch, listing: str, exit_code: int = 0) -> None:
    """Put an ``xcrun`` first on PATH that prints ``listing`` (what `simctl list -j` prints)."""
    if sys.platform == "win32":
        pytest.skip("a fake xcrun on PATH is a shell script")
    bin_dir = tmp / "fake-bin"
    bin_dir.mkdir()
    xcrun = bin_dir / "xcrun"
    xcrun.write_text(f"#!/bin/sh\ncat <<'EOF'\n{listing}\nEOF\nexit {exit_code}\n", encoding="utf-8")
    xcrun.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def _simctl_listing(udid: str = _BOOTED) -> str:
    return json.dumps(
        {
            "devices": {
                "com.apple.CoreSimulator.SimRuntime.watchOS-11-0": [{"udid": "WATCH-1", "state": "Booted"}],
                "com.apple.CoreSimulator.SimRuntime.iOS-26-3": [{"udid": udid, "state": "Booted", "name": "iPhone 17"}],
            }
        }
    )


def _pytest_caps(platform, tmp_path, monkeypatch):
    """Run the Python POM kit device-free; the capabilities of each session it requested."""
    result, _ = _crawl(platform)
    kit = _emit_pom_kit(result, tmp_path)
    caps_file = tmp_path / "caps.jsonl"
    monkeypatch.setenv("MOBISCOUT_FAKE_CAPS", str(caps_file))
    proc = _run_pytest(kit, _fake_app(result, "" if platform == "ios" else "com.x"))
    assert proc.returncode == 0, f"the kit failed:\n{proc.stdout}\n{proc.stderr}"
    return [json.loads(line) for line in caps_file.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_python_kit_asks_for_the_device_in_the_environment(platform, tmp_path, monkeypatch):
    _fake_xcrun(tmp_path, monkeypatch, _simctl_listing())  # set, the env var wins over the booted sim
    monkeypatch.setenv("MOBISCOUT_UDID", "DEVICE-FROM-ENV")
    monkeypatch.setenv("MOBISCOUT_DEVICE_NAME", "Pixel 9")
    monkeypatch.setenv("MOBISCOUT_PLATFORM_VERSION", "16")
    requests = _pytest_caps(platform, tmp_path, monkeypatch)
    assert requests
    for caps in requests:
        assert caps["appium:udid"] == "DEVICE-FROM-ENV", caps
        assert caps["appium:deviceName"] == "Pixel 9", caps
        assert caps["appium:platformVersion"] == "16", caps


def test_python_ios_kit_drives_the_booted_simulator(tmp_path, monkeypatch):
    _fake_xcrun(tmp_path, monkeypatch, _simctl_listing())
    for caps in _pytest_caps("ios", tmp_path, monkeypatch):
        assert caps["appium:udid"] == _BOOTED, caps  # the iOS one, not the booted watch
        assert "appium:deviceName" not in caps and "appium:platformVersion" not in caps, caps


@pytest.mark.parametrize("listing, exit_code", [("", 1), ("not json", 0), ('{"devices": {}}', 0)])
def test_python_ios_kit_without_a_booted_simulator_asks_for_no_device(listing, exit_code, tmp_path, monkeypatch):
    # No Xcode, no simulator booted, garbage: the session still opens, as before the fix.
    _fake_xcrun(tmp_path, monkeypatch, listing, exit_code)
    for caps in _pytest_caps("ios", tmp_path, monkeypatch):
        assert "appium:udid" not in caps, caps


def _js_caps(flavour, platform, tmp_path, monkeypatch):
    """Run the JS kit device-free; the capabilities its wdio.conf.js would request."""
    from framework.codegen.framework_bdd_js import render_js_cucumber
    from framework.codegen.framework_js import render_js
    from framework.codegen.framework_model import build_framework_model
    from tests.codegen import test_framework_bdd_js, test_framework_js

    if test_framework_js._NODE is None:
        pytest.skip("node not available")
    render, run = (
        (render_js, test_framework_js._run) if flavour == "mocha" else (render_js_cucumber, test_framework_bdd_js._run)
    )
    result, model = _crawl(platform)
    kit = tmp_path / flavour
    test_framework_js._write(kit, render(build_framework_model(result, model, "com.x")))
    caps_file = tmp_path / "caps.json"
    monkeypatch.setenv("MOBISCOUT_FAKE_CAPS", str(caps_file))
    proc = run(kit, test_framework_js._fake_app(result, "" if platform == "ios" else "com.x"))
    assert proc.returncode == 0, f"the kit failed:\n{proc.stdout}\n{proc.stderr}"
    return json.loads(caps_file.read_text(encoding="utf-8"))


@pytest.mark.parametrize("flavour", ["mocha", "cucumber"])
@pytest.mark.parametrize("platform", ["android", "ios"])
def test_js_kit_asks_for_the_device_in_the_environment(flavour, platform, tmp_path, monkeypatch):
    _fake_xcrun(tmp_path, monkeypatch, _simctl_listing())
    monkeypatch.setenv("MOBISCOUT_UDID", "DEVICE-FROM-ENV")
    monkeypatch.setenv("MOBISCOUT_PLATFORM_VERSION", "26.3")
    (caps,) = _js_caps(flavour, platform, tmp_path, monkeypatch)
    assert caps["appium:udid"] == "DEVICE-FROM-ENV", caps
    assert caps["appium:platformVersion"] == "26.3", caps
    assert "appium:deviceName" not in caps, caps  # unset: not sent


def test_js_ios_kit_drives_the_booted_simulator(tmp_path, monkeypatch):
    _fake_xcrun(tmp_path, monkeypatch, _simctl_listing())
    (caps,) = _js_caps("mocha", "ios", tmp_path, monkeypatch)
    assert caps["appium:udid"] == _BOOTED, caps


def test_js_ios_kit_without_xcrun_asks_for_no_device(tmp_path, monkeypatch):
    _fake_xcrun(tmp_path, monkeypatch, "", exit_code=1)
    (caps,) = _js_caps("mocha", "ios", tmp_path, monkeypatch)
    assert "appium:udid" not in caps, caps

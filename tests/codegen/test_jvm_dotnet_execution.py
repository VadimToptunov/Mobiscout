"""The JVM and .NET kits EXECUTED, not just compiled: each runs its real test runner (Maven,
Gradle, dotnet) against a device-free Appium server (tests/support/fake_appium_server.py) that
serves the same fake app the Python and JS kits run against — green on a healthy app, red when
a tap goes nowhere, on both platforms. Their clients talk to Appium over HTTP, so an in-process
fake (as for Python/JS) is not an option; a protocol-level fake is.

Needs Maven / Gradle / the .NET 10 SDK and network access, so it runs where
``MOBISCOUT_REAL_COMPILE=1`` (the CI codegen job); ``DOTNET`` may point at an SDK off PATH."""

import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from framework.crawler.page_kit import build_target_framework
from framework.crawler.to_codegen import build_test_model
from tests.codegen.test_kit_execution import (
    LAUNCH,
    LAUNCH_ARGS,
    _fake_app,
    _ios_login_catalog,
    _re_rendering,
    _shared_chrome,
    needs_launch_args,
)

sys.path.insert(0, str(Path(__file__).parent.parent / "support"))
from fake_appium_server import FakeAppiumServer  # noqa: E402

# target -> (tool, arguments). Gradle's cleanTest: a changed server URL does not invalidate
# its up-to-date check, so without it the second run would report the first run's result.
_RUNNERS = {
    "java_testng": ("mvn", ["-q", "-B", "test"]),
    "java_cucumber": ("mvn", ["-q", "-B", "test"]),
    "kotlin_appium": ("gradle", ["--no-daemon", "--console=plain", "cleanTest", "test"]),
    "kotlin_cucumber": ("gradle", ["--no-daemon", "--console=plain", "cleanTest", "test"]),
    "csharp_nunit": ("dotnet", ["test", "-nologo"]),
    "csharp_reqnroll": ("dotnet", ["test", "-nologo"]),
}

pytestmark = pytest.mark.skipif(
    not os.environ.get("MOBISCOUT_REAL_COMPILE"), reason="needs Maven/Gradle/.NET + network"
)


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _tool(name):
    return (os.environ.get("DOTNET") if name == "dotnet" else None) or shutil.which(name)


def _run(kit: Path, tool: str, args, server: FakeAppiumServer, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [tool, *args],
        cwd=kit,
        capture_output=True,
        text=True,
        timeout=900,
        env={**os.environ, "MOBISCOUT_APPIUM_SERVER": server.url, **env},
    )


def _requested(caps: dict) -> dict:
    """The capabilities a W3C new-session request asked for (alwaysMatch merged with firstMatch)."""
    return {**caps.get("alwaysMatch", {}), **(caps.get("firstMatch") or [{}])[0]}


def _emit(target: str, result, tmp_path: Path, ios: bool, launch_args=None) -> None:
    model = build_test_model(
        result, app_package="com.x", app_activity=None if ios else ".Main", launch_args=launch_args
    )
    for rel, content in (build_target_framework(target, result, model, "com.x") or {}).items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("target", sorted(_RUNNERS))
def test_kit_runs_green_on_a_healthy_app_and_red_when_a_tap_goes_nowhere(target, platform, tmp_path):
    name, args = _RUNNERS[target]
    tool = _tool(name)
    if tool is None:
        pytest.skip(f"{name} not installed")
    ios = platform == "ios"
    result = _ios_login_catalog() if ios else _shared_chrome()
    package = "" if ios else "com.x"
    # A crawl that started the app with launch arguments: the app opens on a gate without them
    # (the C# kit's plain ActivateApp relaunch failed 20/20 on a live simulator that way).
    _emit(target, result, tmp_path, ios, launch_args=LAUNCH_ARGS[platform])

    healthy_app = needs_launch_args(_fake_app(result, package), platform)
    # On Android, a fresh install (`pm clear`) that asks for a permission each time it starts: the
    # kit must grant before the app first starts, or every test runs under the dialog.
    healthy_app["asks_permission"] = not ios
    with FakeAppiumServer(healthy_app) as server:
        # The device the user names is the device the session asks for.
        healthy = _run(tmp_path, tool, args, server, MOBISCOUT_UDID="DEVICE-FROM-ENV")
        assert not server.unknown, f"the kit called endpoints the fake does not serve: {server.unknown}"
    assert (
        healthy.returncode == 0
    ), f"{target} failed on a healthy app:\n{healthy.stdout[-5000:]}\n{healthy.stderr[-2000:]}"
    assert server.session_requests, "the kit opened no session"
    ((cap, value),) = LAUNCH[platform]["caps"].items()
    for caps in server.session_requests:
        assert _requested(caps).get("appium:udid") == "DEVICE-FROM-ENV", caps
        assert _requested(caps).get(cap) == value, caps
    # Every relaunch between tests carried them too.
    assert server.launches and all(r["ok"] for r in server.launches), server.launches
    # A fresh install's permission prompt must not cover the app: an Android session grants the
    # app's permissions, an iOS one has WebDriverAgent tap an alert's Allow... button.
    if ios:
        assert any("autoClickAlertSelector" in s for s in server.settings), server.settings
        assert not server.permission_grants
    else:
        assert server.permission_grants
        assert all(g == {"permissions": "all", "action": "grant"} for g in server.permission_grants)

    broken = needs_launch_args(_fake_app(result, package), platform)
    broken["transitions"] = []
    with FakeAppiumServer(broken) as server:
        proc = _run(tmp_path, tool, args, server)
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, f"{target} passed with navigation broken:\n{out[-5000:]}"
    assert "atalog" in out, f"the failure should be arriving on the Catalog screen:\n{out[-5000:]}"


@pytest.mark.parametrize("target", sorted(_RUNNERS))
def test_kit_builds_and_runs_when_the_launch_args_carry_no_intent_extras(target, tmp_path):
    # Only a data URI and an activity flag: the relaunch has no extras to re-send, and an empty
    # untyped `new[] { }` (C#) / `listOf()` (Kotlin) did not compile.
    name, args = _RUNNERS[target]
    tool = _tool(name)
    if tool is None:
        pytest.skip(f"{name} not installed")
    result = _shared_chrome()
    _emit(target, result, tmp_path, ios=False, launch_args=["-d", "bank://home", "--activity-clear-task"])
    with FakeAppiumServer(_fake_app(result, "com.x")) as server:
        proc = _run(tmp_path, tool, args, server)
        assert not server.unknown, f"the kit called endpoints the fake does not serve: {server.unknown}"
    assert proc.returncode == 0, f"{target} failed without intent extras:\n{proc.stdout[-5000:]}\n{proc.stderr[-2000:]}"


@pytest.mark.parametrize("target", ["java_testng", "kotlin_appium", "csharp_nunit"])
def test_kit_survives_a_screen_that_re_renders_under_it(target, tmp_path):
    # One target per BasePage language (the Cucumber/Reqnroll kits share it): every element's
    # first action in a session answers "stale element reference" — the page must re-find it.
    name, args = _RUNNERS[target]
    tool = _tool(name)
    if tool is None:
        pytest.skip(f"{name} not installed")
    result = _shared_chrome()
    _emit(target, result, tmp_path, ios=False)
    with FakeAppiumServer(_re_rendering(_fake_app(result, "com.x"))) as server:
        proc = _run(tmp_path, tool, args, server)
        assert not server.unknown, f"the kit called endpoints the fake does not serve: {server.unknown}"
    assert proc.returncode == 0, f"{target} failed on a re-rendering app:\n{proc.stdout[-5000:]}\n{proc.stderr[-2000:]}"


def _compose_tags():
    """The shared-chrome app as Jetpack Compose: every id a bare testTag (testTagsAsResourceId)."""
    result = _shared_chrome()
    tag = {"com.x:id/signin": "home.signIn", "com.x:id/prod": "catalog.product"}
    for screen in result.screens.values():
        screen.elements = [replace(e, resource_id=tag.get(e.resource_id, e.resource_id)) for e in screen.elements]
    result.transitions = [(a, replace(e, resource_id=tag[e.resource_id]), b) for a, e, b in result.transitions]
    return result


@pytest.mark.parametrize("target", sorted(_RUNNERS))
def test_kit_taps_a_compose_testtag_by_resource_id_xpath(target, tmp_path):
    # UiAutomator2 rewrites a bare ID lookup to "<pkg>:id/<tag>", so an ID locator never finds a
    # Compose testTag (ChaosBank Android: 0/60 green). The kit must compile with the
    # //*[@resource-id="<tag>"] XPath and navigate through it: here only that XPath carries the tap.
    name, args = _RUNNERS[target]
    tool = _tool(name)
    if tool is None:
        pytest.skip(f"{name} not installed")
    result = _compose_tags()
    _emit(target, result, tmp_path, ios=False)
    app = _fake_app(result, "com.x")
    app["transitions"] = [t for t in app["transitions"] if t[1] == "xpath" and "@resource-id" in t[2]]
    assert [t[2] for t in app["transitions"]] == ['//*[@resource-id="home.signIn"]']
    with FakeAppiumServer(app) as server:
        proc = _run(tmp_path, tool, args, server)
        assert not server.unknown, f"the kit called endpoints the fake does not serve: {server.unknown}"
    assert proc.returncode == 0, f"{target} failed on a Compose app:\n{proc.stdout[-5000:]}\n{proc.stderr[-2000:]}"

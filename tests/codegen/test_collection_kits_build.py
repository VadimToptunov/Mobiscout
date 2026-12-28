"""Every Page-Object target renders, and builds, a kit with a list.

A list is one collection locator with item accessors (``tap_home_activity(1)``, ``home_activity_count()``),
and its base-page helpers (``_tap_item`` / ``tapItem`` / ``TapItem``) are rendered only for a kit that
has one — so the login fixtures the other compile gates build never reach those branches. This kit
does: record-keyed transaction rows, the second of which the crawl tapped.

Python always compiles; JavaScript is checked with ``node --check`` where node is installed; the
JVM and .NET kits are built (the Cucumber ones dry-run every step) where
``MOBISCOUT_REAL_COMPILE=1`` (the CI codegen job) is set."""

import os
import shutil
import subprocess

import pytest

from framework.codegen.framework_bdd_js import render_js_cucumber
from framework.codegen.framework_bdd_jvm import render_java_cucumber, render_kotlin_cucumber
from framework.codegen.framework_bdd_python import render_behave, render_pytest_bdd
from framework.codegen.framework_csharp import render_csharp, render_reqnroll
from framework.codegen.framework_java import render_java
from framework.codegen.framework_js import render_js
from framework.codegen.framework_kotlin import render_kotlin
from framework.codegen.framework_model import build_framework_model
from framework.codegen.framework_python import render_python
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.models import Transition
from framework.crawler.to_codegen import build_test_model

_APP = "com.example.bank"
_NODE = shutil.which("node")

_RENDERERS = {
    "python_pytest": render_python,
    "pytest_bdd": render_pytest_bdd,
    "behave": render_behave,
    "java_testng": render_java,
    "java_cucumber": render_java_cucumber,
    "kotlin_appium": render_kotlin,
    "kotlin_cucumber": render_kotlin_cucumber,
    "js_wdio": render_js,
    "js_cucumber": render_js_cucumber,
    "csharp_nunit": render_csharp,
    "csharp_reqnroll": render_reqnroll,
}

# Build command per target: (tool, args, extra file to write first).
_DRY_RUN = ("src/test/resources/junit-platform.properties", "cucumber.execution.dry-run=true\n")
_BUILD = {
    "java_testng": ("mvn", ["-q", "-B", "test-compile"], None),
    "java_cucumber": ("mvn", ["-q", "-B", "test"], _DRY_RUN),
    "kotlin_appium": ("gradle", ["-q", "--no-daemon", "compileTestKotlin"], None),
    "kotlin_cucumber": ("gradle", ["-q", "--no-daemon", "test"], _DRY_RUN),
    "csharp_nunit": ("dotnet", ["build", "-nologo", "-warnaserror"], None),
    "csharp_reqnroll": ("dotnet", ["build", "-nologo", "-warnaserror"], None),
}


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


@pytest.fixture(params=["android", "ios"])
def platform(request):
    """Both drivers: the list's locator is an XPath on each."""
    return request.param


def _el(cls, rid="", text="", desc="", clickable=False, bounds=(0, 0, 0, 0), parent=-1, platform="android"):
    ios = platform == "ios"
    e = CrawlElement(rid, text, desc or (text if ios else ""), cls, clickable, bounds, package="" if ios else _APP)
    e.parent = parent
    return e


def _kit_model(platform):
    """Home with three record-keyed transactions (an amount in each); the crawl tapped the second,
    which opened its Payment screen."""
    ios = platform == "ios"
    view, text = ("Button", "StaticText") if ios else ("android.view.View", "android.widget.TextView")
    home = [
        _el(view, "home.root", bounds=(0, 0, 1080, 2220), platform=platform),
        _el(text, "home.title", "Home", bounds=(40, 100, 400, 180), parent=0, platform=platform),
    ]
    for n, (tx, amount) in enumerate([("t01", "-€12.50"), ("t02", "+€2,000.00"), ("t03", "-€4.20")]):
        top = 600 + n * 160
        row = len(home)
        home.append(_el(view, f"home.activity.{tx}", "", "", True, (40, top, 1040, top + 150), 0, platform))
        home.append(_el(text, "", amount, "", False, (700, top + 20, 1000, top + 70), row, platform))
    payment = [
        _el(view, "payment.root", bounds=(0, 0, 1080, 2220), platform=platform),
        _el(text, "payment.title", "Payment", bounds=(40, 100, 400, 180), parent=0, platform=platform),
    ]
    result = CrawlResult()
    result.screens["home"] = CrawlScreen("home", home, platform=platform)
    result.screens["payment"] = CrawlScreen("payment", payment, platform=platform)
    result.transitions.append(Transition("home", home[4], "payment"))  # the second transaction
    return build_framework_model(result, build_test_model(result, _APP, app_activity=None if ios else ".Main"), _APP)


def _write(tmp_path, files):
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def test_the_fixture_has_a_list_and_a_tap_on_its_second_item(platform):
    fm = _kit_model(platform)
    (activity,) = [e for p in fm.pages for e in p.elements if e.collection]
    assert activity.key == "home_activity" and activity.targets == {1: "Payment"}
    assert any(
        c.op == "tap" and c.element == "home_activity" and c.value == "1" for sc in fm.scenarios for c in sc.calls
    )


@pytest.mark.parametrize("target", sorted(_RENDERERS))
def test_every_target_renders_the_list_helpers(platform, target):
    text = "\n".join(_RENDERERS[target](_kit_model(platform)).values())
    assert any(helper in text for helper in ("_tap_item", "tapItem", "TapItem")), target


@pytest.mark.parametrize("target", ["python_pytest", "pytest_bdd", "behave"])
def test_python_kits_with_a_list_compile(platform, target):
    for rel, content in _RENDERERS[target](_kit_model(platform)).items():
        if rel.endswith(".py"):
            compile(content, rel, "exec")


@pytest.mark.skipif(_NODE is None, reason="node not available")
@pytest.mark.parametrize("target", ["js_wdio", "js_cucumber"])
def test_js_kits_with_a_list_are_valid_javascript(platform, target, tmp_path):
    _write(tmp_path, _RENDERERS[target](_kit_model(platform)))
    assert _NODE is not None
    for path in tmp_path.rglob("*.js"):
        proc = subprocess.run([_NODE, "--check", str(path)], capture_output=True, text=True)
        assert proc.returncode == 0, f"{path}:\n{proc.stderr}"


@pytest.mark.skipif(not os.environ.get("MOBISCOUT_REAL_COMPILE"), reason="needs Maven/Gradle/.NET + network")
@pytest.mark.parametrize("target", sorted(_BUILD))
def test_jvm_and_dotnet_kits_with_a_list_build(platform, target, tmp_path):
    tool, args, extra = _BUILD[target]
    exe = os.environ.get("DOTNET") if tool == "dotnet" and os.environ.get("DOTNET") else shutil.which(tool)
    if exe is None:
        pytest.skip(f"{tool} not installed")
    _write(tmp_path, _RENDERERS[target](_kit_model(platform)))
    if extra is not None:  # Cucumber: resolve every step without executing one (no device, no session)
        (tmp_path / extra[0]).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / extra[0]).write_text(extra[1], encoding="utf-8")
    proc = subprocess.run([exe, *args], cwd=tmp_path, capture_output=True, text=True, timeout=900)
    assert proc.returncode == 0, f"{target} kit with a list does not build:\n{proc.stdout[-4000:]}\n{proc.stderr}"

"""The crawl's launch arguments reach every Appium kit: the Android ones as Appium takes them, and
the flat kits (whose sessions are not executed against a fake here) pass them at session start and,
where one session serves several tests, on every relaunch.

Anchors: Android's ``am start`` intent-extra options (``-e``/``--es``, ``--esn``, ``--ez``, ``--ei``,
``--eia``, ...) and the UiAutomator2 driver's ``mobile: startActivity`` ``extras`` — "an array of
arrays, where each subarray contains 3 items: value category, key, and the value itself", the
categories being those option suffixes, ``sn`` (null) taking the key only."""

import shutil
import subprocess

import pytest

from framework.codegen import get_emitter
from framework.codegen.launch_args import intent_extras, non_extra_args
from framework.codegen.scaffold import scaffold_files
from framework.crawler.page_kit import build_target_framework
from framework.crawler.to_codegen import build_test_model
from tests.codegen.test_kit_execution import LAUNCH_ARGS, _ios_login_catalog, _shared_chrome


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def test_am_start_extras_become_start_activity_extras():
    args = ["--es", "MODE", "demo", "-e", "USER", "qa", "--ez", "SKIP", "true", "--ei", "N", "3"]
    args += ["--esn", "TOKEN", "--eia", "IDS", "1,2"]
    assert intent_extras(args) == [
        ["s", "MODE", "demo"],
        ["s", "USER", "qa"],
        ["z", "SKIP", "true"],
        ["i", "N", "3"],
        ["sn", "TOKEN"],
        ["ia", "IDS", "1,2"],
    ]
    assert non_extra_args(args) == []


def test_options_that_are_not_extras_are_kept_apart():
    args = ["-d", "bank://home", "--es", "MODE", "demo", "--activity-clear-top"]
    assert intent_extras(args) == [["s", "MODE", "demo"]]
    assert non_extra_args(args) == ["-d", "bank://home", "--activity-clear-top"]


def _flat(target, platform, activity=".Main"):
    result = _ios_login_catalog() if platform == "ios" else _shared_chrome()
    model = build_test_model(result, app_package="com.x", app_activity=activity, launch_args=LAUNCH_ARGS[platform])
    files = get_emitter(target).emit(model)
    return "\n".join(files.values()), model, files


# Flat kits that open a new session for each test: the session's capabilities carry the args.
@pytest.mark.parametrize("target", ["python_pytest_bdd", "java_testng", "java_cucumber", "kotlin_appium"])
def test_a_flat_android_session_starts_the_app_with_the_intent_extras(target):
    source, _, _ = _flat(target, "android")
    assert '"optionalIntentArguments", "--es START_UNLOCKED true --ez DEMO true"' in source, source


# Flat kits that share one session: each relaunch carries them again.
@pytest.mark.parametrize("target", ["js_webdriverio", "js_cucumber"])
@pytest.mark.parametrize("activity", [".Main", None])
def test_a_flat_js_relaunch_carries_the_intent_extras(target, activity, tmp_path):
    source, _, files = _flat(target, "android", activity)
    assert "await driver.execute('mobile: startActivity', {" in source
    assert "extras: [['s', 'START_UNLOCKED', 'true'], ['z', 'DEMO', 'true']]," in source
    assert ("component: 'com.x/.Main'," if activity else "action: 'android.intent.action.MAIN',") in source
    assert "relaunch.\n    }\n    await driver.activateApp(APP_PACKAGE);" not in source  # resetApp no longer drops them
    _node_check(files, tmp_path)


@pytest.mark.parametrize("target", ["js_webdriverio", "js_cucumber"])
def test_a_flat_js_relaunch_on_ios_carries_the_process_arguments(target, tmp_path):
    source, _, files = _flat(target, "ios")
    assert (
        "await driver.execute('mobile: launchApp', { bundleId: APP_PACKAGE, arguments: ['-StartUnlocked', 'YES'] });"
        in source
    )
    _node_check(files, tmp_path)


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_a_flat_python_relaunch_carries_the_launch_args(platform):
    source, _, _ = _flat("python_pytest", platform)
    if platform == "ios":
        assert '"arguments": ["-StartUnlocked", "YES"]' in source and '"mobile: launchApp"' in source
    else:
        assert '"extras": [["s", "START_UNLOCKED", "true"], ["z", "DEMO", "true"]]' in source
    compile(source, "test_flat.py", "exec")


def test_the_flat_js_project_asks_for_the_intent_extras_in_its_session():
    _, model, _ = _flat("js_webdriverio", "android")
    conf = scaffold_files(model, "js_webdriverio")["wdio.conf.js"]
    assert "'appium:optionalIntentArguments': \"--es START_UNLOCKED true --ez DEMO true\"," in conf, conf


# Launch args with no intent extras: the relaunch sends no `extras` at all, rather than an empty
# collection C# and Kotlin cannot type (`new[] {  }`, `listOf()`).
@pytest.mark.parametrize("target", ["csharp_nunit", "csharp_reqnroll", "kotlin_appium", "kotlin_cucumber"])
@pytest.mark.parametrize("args", [["-d", "bank://home"], ["--activity-clear-task"]])
def test_a_pom_relaunch_without_intent_extras_sends_no_empty_extras(target, args):
    result = _shared_chrome()
    model = build_test_model(result, app_package="com.x", app_activity=".Main", launch_args=args)
    source = "\n".join(build_target_framework(target, result, model, "com.x").values())
    assert '"mobile: startActivity"' in source
    assert "new[] {  }" not in source and "listOf()" not in source, source
    assert "extras" not in source.split('"mobile: startActivity"', 1)[1].split(")", 1)[0]


def _node_check(files: dict, tmp_path) -> None:
    """Each emitted JS file parses (when node is here)."""
    node = shutil.which("node")
    if node is None:
        return
    for name, source in files.items():
        if name.endswith(".js"):
            path = tmp_path / name.replace("/", "_")
            path.write_text(source, encoding="utf-8")
            proc = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
            assert proc.returncode == 0, proc.stderr

"""A fresh install shows a system permission prompt over the app's first screen (Android 13+
POST_NOTIFICATIONS, iOS "Would Like to Send You Notifications"), and a kit that does nothing
about it fails every test under it (live gate: Now in Android, `pm clear` then pytest ->
NoSuchElementException while GrantPermissionsActivity was on top).

Every Appium framework kit therefore gets past the prompt on its own when the session opens:
  * Android: ``mobile: changePermissions`` {permissions: all, action: grant} (UiAutomator2
    driver). ``appium:autoGrantPermissions`` is NOT enough: the driver grants only when it
    installs or fast-resets the app, and the kits keep it as it is (``noReset``, no ``app``).
    The session does not start the app (``appium:autoLaunch`` off), so the grant comes before
    the app first asks; each test starts it.
  * iOS: the WebDriverAgent setting ``autoClickAlertSelector`` with a class chain matching an
    "Allow..." button. Unlike ``appium:autoAcceptAlerts`` (which taps an alert's LAST button,
    the app's own "Delete" included), it taps nothing when no button matches.
"""

from typing import Dict

import pytest

from framework.codegen.cross_platform import merge_platform_models
from framework.codegen import get_emitter
from framework.codegen.framework_model import build_framework_model
from framework.crawler.page_kit import _TARGET_FRAMEWORKS, FRAMEWORK_ONLY_TARGETS, build_target_framework
from framework.crawler.to_codegen import build_test_model
from tests.codegen.test_kit_execution import (
    _emit_kit,
    _emit_pom_kit,
    _fake_app,
    _ios_login_catalog,
    _run_pytest,
    _shared_chrome,
)

_APPIUM_TARGETS = sorted({**_TARGET_FRAMEWORKS, **FRAMEWORK_ONLY_TARGETS})
_GRANT = "mobile: changePermissions"
_ALLOW = "**/XCUIElementTypeButton[`label BEGINSWITH 'Allow'`]"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _kit(target: str, platform: str) -> Dict[str, str]:
    result = _ios_login_catalog() if platform == "ios" else _shared_chrome()
    activity = None if platform == "ios" else ".Main"
    model = build_test_model(result, app_package="com.x", app_activity=activity)
    files = build_target_framework(target, result, model, "com.x")
    assert files, target
    return files


def _source(files: Dict[str, str]) -> str:
    return "\n".join(files.values())


def test_every_appium_framework_target_is_covered():
    assert set(_APPIUM_TARGETS) >= {"python_pytest", "java_cucumber", "csharp_nunit", "kotlin_appium"}


@pytest.mark.parametrize("target", _APPIUM_TARGETS)
def test_an_android_kit_grants_the_apps_permissions_when_the_session_opens(target):
    source = _source(_kit(target, "android"))
    assert _GRANT in source, target
    assert "'all'" in source or '"all"' in source
    assert "autoClickAlertSelector" not in source
    # The session does not start the app, so the grant comes before the app first asks.
    assert "autoLaunch" in source and "autoLaunch': true" not in source, target


@pytest.mark.parametrize("target", _APPIUM_TARGETS)
def test_an_ios_kit_taps_an_alerts_allow_button_and_nothing_else(target):
    source = _source(_kit(target, "ios"))
    assert "autoClickAlertSelector" in source and _ALLOW in source, target
    assert "autoAcceptAlerts" not in source  # it would tap an app alert's last button ("Delete")
    assert _GRANT not in source


@pytest.mark.parametrize("target", _APPIUM_TARGETS)
def test_a_cross_platform_kit_does_each_on_its_own_platform(target):
    models = {}
    for platform, (result, app_id, activity) in {
        "android": (_shared_chrome(), "com.x", ".Main"),
        "ios": (_ios_login_catalog(), "com.x.ios", None),
    }.items():
        model = build_test_model(result, app_package=app_id, app_activity=activity)
        models[platform] = build_framework_model(result, model, app_id)
    render = {**_TARGET_FRAMEWORKS, **FRAMEWORK_ONLY_TARGETS}[target]
    source = _source(render(merge_platform_models(models)))
    assert _GRANT in source and _ALLOW in source and "autoLaunch" in source, target


def test_the_python_kit_grants_on_android_and_sets_the_alert_selector_on_ios():
    # Executed, not just rendered: the session-opening helper the conftest defines.
    calls = []

    class Recorder:
        def execute_script(self, script, *args):
            calls.append(("execute", script, args))

        def update_settings(self, settings):
            calls.append(("settings", settings))

    for platform in ("android", "ios"):
        namespace: dict = {}
        conftest = _kit("python_pytest", platform)["conftest.py"]
        start = conftest.index("def _past_permission_prompts")
        exec(conftest[start : conftest.index("\nclass Session", start)], namespace)  # noqa: S102
        namespace["_past_permission_prompts"](Recorder())
    assert calls == [
        ("execute", _GRANT, ({"permissions": "all", "action": "grant"},)),
        ("settings", {"autoClickAlertSelector": _ALLOW}),
    ]


def test_a_driver_without_the_command_does_not_stop_the_session():
    class Old:
        def execute_script(self, *args):
            raise RuntimeError("Unknown mobile command")

    namespace: dict = {}
    conftest = _kit("python_pytest", "android")["conftest.py"]
    start = conftest.index("def _past_permission_prompts")
    exec(conftest[start : conftest.index("\nclass Session", start)], namespace)  # noqa: S102
    namespace["_past_permission_prompts"](Old())  # no raise


# --- executed: a fresh install whose permission dialog comes up over the app's first screen -----


def _fresh_install(result) -> dict:
    """The fake app, asking for a runtime permission each time it starts: unless that was granted
    before the start, the system's dialog covers it (see kit_fake_conftest "asks_permission")."""
    return {**_fake_app(result, "com.x"), "asks_permission": True}


def test_an_android_kit_runs_green_on_a_fresh_install_that_asks_for_a_permission(tmp_path):
    # The live gate's repro: `pm clear`, then run. The session must grant before the app first
    # starts, or the dialog is already up when the grant comes.
    result = _shared_chrome()
    kit = _emit_pom_kit(result, tmp_path)

    proc = _run_pytest(kit, _fresh_install(result))

    assert proc.returncode == 0, f"kit failed under the permission dialog:\n{proc.stdout}\n{proc.stderr}"


def test_a_kit_whose_session_starts_the_app_before_the_grant_fails_under_the_dialog(tmp_path):
    # The fake has teeth: the same kit with the session starting the app (autoLaunch left on) gets
    # the grant only after the dialog is up, and every test fails under it.
    result = _shared_chrome()
    kit = _emit_pom_kit(result, tmp_path)
    conftest = kit / "conftest.py"
    source = conftest.read_text(encoding="utf-8")
    assert 'options.set_capability("appium:autoLaunch", False)' in source
    conftest.write_text(source.replace('options.set_capability("appium:autoLaunch", False)', "pass"), encoding="utf-8")

    under_dialog = _run_pytest(kit, _fresh_install(result))
    no_dialog = _run_pytest(kit, _fake_app(result, "com.x"))

    assert under_dialog.returncode != 0, under_dialog.stdout
    assert no_dialog.returncode == 0, no_dialog.stdout  # the dialog, nothing else, fails it


# --- flat (style: flat) kits: they clear the app's data, which revokes its permissions -----------

_FLAT_ANDROID_TARGETS = ["python_pytest", "python_pytest_bdd", "java_testng", "java_cucumber", "kotlin_appium"]


@pytest.mark.parametrize("target", _FLAT_ANDROID_TARGETS)
def test_a_flat_android_kit_has_the_session_grant_after_its_reset(target):
    # noReset off: the session clears the app's data, and the driver grants again only with
    # autoGrantPermissions (appium-android-driver resetAUT: clear, then grantAllPermissions).
    model = build_test_model(_shared_chrome(), app_package="com.x", app_activity=".Main")
    source = "\n".join(get_emitter(target).emit(model).values())
    assert "autoGrantPermissions" in source, target


@pytest.mark.parametrize(
    "target,grant,start",
    [
        ("python_pytest", "_grant_permissions(drv)", "mobile: startActivity"),
        ("js_webdriverio", _GRANT, "activateApp"),
        ("js_cucumber", _GRANT, "activateApp"),
    ],
)
def test_a_flat_kit_that_clears_the_app_before_each_test_grants_before_it_starts_it(target, grant, start):
    model = build_test_model(_shared_chrome(), app_package="com.x", app_activity=".Main")
    source = "\n".join(get_emitter(target).emit(model).values())
    cleared = source.index("mobile: clearApp")
    granted = source.index(grant, cleared)
    assert granted < source.index(start, granted), target  # cleared, then granted, then started


def test_a_flat_kit_runs_green_on_an_app_that_asks_for_a_permission_after_every_clear(tmp_path):
    # `mobile: clearApp` before every test revokes the permission (as `pm clear` did on the gate),
    # so the dialog would come back before every test.
    result = _shared_chrome()
    kit = _emit_kit(result, tmp_path)

    green = _run_pytest(kit, _fresh_install(result))
    for test_file in kit.glob("test_*.py"):
        source = test_file.read_text(encoding="utf-8")
        test_file.write_text(source.replace("        _grant_permissions(drv)\n", ""), encoding="utf-8")
    without_the_grant = _run_pytest(kit, _fresh_install(result))

    assert green.returncode == 0, f"flat kit failed under the permission dialog:\n{green.stdout}\n{green.stderr}"
    assert without_the_grant.returncode != 0, without_the_grant.stdout  # the fake has teeth

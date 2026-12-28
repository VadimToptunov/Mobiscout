"""A fresh install shows a system permission prompt over the app's first screen (Android 13+
POST_NOTIFICATIONS, iOS "Would Like to Send You Notifications"), and a kit that does nothing
about it fails every test under it (live gate: Now in Android, `pm clear` then pytest ->
NoSuchElementException while GrantPermissionsActivity was on top).

Every Appium framework kit therefore gets past the prompt on its own when the session opens:
  * Android: ``mobile: changePermissions`` {permissions: all, action: grant} (UiAutomator2
    driver). ``appium:autoGrantPermissions`` is NOT enough: the driver grants only when it
    installs or fast-resets the app, and the kits keep it as it is (``noReset``, no ``app``).
  * iOS: the WebDriverAgent setting ``autoClickAlertSelector`` with a class chain matching an
    "Allow..." button. Unlike ``appium:autoAcceptAlerts`` (which taps an alert's LAST button,
    the app's own "Delete" included), it taps nothing when no button matches.
"""

from typing import Dict

import pytest

from framework.codegen.cross_platform import merge_platform_models
from framework.codegen.framework_model import build_framework_model
from framework.crawler.page_kit import _TARGET_FRAMEWORKS, FRAMEWORK_ONLY_TARGETS, build_target_framework
from framework.crawler.to_codegen import build_test_model
from tests.codegen.test_kit_execution import _ios_login_catalog, _shared_chrome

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
    assert _GRANT in source and _ALLOW in source, target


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

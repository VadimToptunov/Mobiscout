"""The kit README's "Before you run" says what the Appium tests expect of the app and do about it:
the permission prompt a fresh install shows (live gate: Now in Android after `pm clear`, every
test failed under Android 13+'s notifications dialog) and the app's data, which the tests keep
(`noReset`) — so a kit crawled from a first-run screen passes once and fails after its onboarding
is done (live gate: Wonderous)."""

from framework.crawler.kit_readme import _run_section


def _before_you_run(platforms, targets, framework_targets, packages):
    lines = _run_section(platforms, targets, framework_targets, {}, {}, None, packages=packages)
    return "\n".join(lines[: lines.index("", 2)])  # the bullets under its heading


def test_an_android_kit_says_it_grants_the_permissions_and_how_to_reset_the_app():
    text = _before_you_run(["android"], ["python_pytest"], ["python_pytest"], {"android": "com.example.news"})
    assert "`mobile: changePermissions`" in text
    assert "notifications" in text
    assert "`appium:noReset`" in text
    assert "`adb shell pm clear com.example.news`" in text


def test_an_ios_kit_says_it_taps_allow_and_how_to_reset_the_app():
    text = _before_you_run(["ios"], ["java_cucumber"], ["java_cucumber"], {"ios": "com.example.reader"})
    assert "`autoClickAlertSelector`" in text and "Allow" in text
    assert "`xcrun simctl uninstall booted com.example.reader`" in text
    assert "first-run screen" in text


def test_a_cross_platform_kit_says_both():
    text = _before_you_run(
        ["android", "ios"], ["csharp_nunit"], ["csharp_nunit"], {"android": "com.x", "ios": "com.x.ios"}
    )
    assert "`mobile: changePermissions`" in text and "`autoClickAlertSelector`" in text
    assert "`adb shell pm clear com.x`" in text and "`xcrun simctl uninstall booted com.x.ios`" in text


def test_targets_whose_session_the_kit_does_not_own_say_nothing_of_it():
    # Maestro / Espresso, and a flat Appium file dropped into your own project: their sessions are
    # not the framework's, so the README must not claim they grant or reset anything.
    text = _before_you_run(["android"], ["maestro", "kotlin_espresso", "java_testng"], [], {"android": "com.x"})
    assert "changePermissions" not in text and "noReset" not in text

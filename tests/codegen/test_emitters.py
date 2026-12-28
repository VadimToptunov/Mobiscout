"""
Golden-file + compile tests for codegen emitters.

For every registered target we assert two things, neither of which needs a
device:
  1. Output matches the committed golden files (catches accidental drift).
  2. Generated *source* is syntactically valid (catches a broken template
     before it ever reaches a user). Python files are compiled; non-code
     artifacts like .feature are only golden-checked.

Regenerate goldens after an intentional template change with:
    UPDATE_GOLDENS=1 pytest tests/codegen/test_emitters.py
"""

import os
import py_compile
import shutil
import subprocess
import re
from pathlib import Path

import pytest

from framework.codegen import available_targets, get_emitter
from framework.codegen.ir import Platform, TestModel

GOLDEN_DIR = Path(__file__).parent / "golden"

TARGET_IDS = [t.id for t in available_targets()]

# javac without the Appium/TestNG/Selenium jars on the classpath can only fail
# on dependency resolution, never on syntax. So we accept those error classes
# and treat anything else (';' expected, illegal start, ...) as a real syntax
# defect in the generated source.
#
# "cannot infer type arguments for X<>" is a *cascade* of a missing symbol: when
# a diamond's target type references an unresolved type (e.g. Map<String, By[]>
# where By isn't on the classpath), JDK 25's javac reports both "cannot find
# symbol" and this inference error, where JDK <=21 reported only the former. The
# generated code is valid — `Map<..> x = new HashMap<>()` compiles once deps are
# present (where this gate short-circuits on returncode 0) — so the inference
# error here is a dependency artifact, not a template defect.
_JAVAC_DEP_ERROR = re.compile(
    r"error:\s+(cannot find symbol|package \S+ does not exist" r"|incompatible types: cannot infer type arguments for )"
)


def _java_syntax_ok(java_file: Path) -> None:
    """Assert generated Java is syntactically valid, tolerating missing deps."""
    javac = shutil.which("javac")
    if not javac:
        pytest.skip("javac not available — skipping Java syntax gate")
    proc = subprocess.run(
        [javac, "-d", str(java_file.parent / "_out"), str(java_file)],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        return  # fully compiled (deps present)
    bad = [line for line in proc.stderr.splitlines() if "error:" in line and not _JAVAC_DEP_ERROR.search(line)]
    assert not bad, "Generated Java has syntax errors:\n" + "\n".join(bad)


# kotlinc, like javac, cannot resolve the Appium/JUnit jars here, so it will
# report dependency errors. We can't enumerate every dependency-error phrasing
# reliably, so this gate is safe-by-default: it fails ONLY on recognised Kotlin
# syntax-error markers (a broken template), and tolerates everything else.
_KOTLINC_SYNTAX_MARKERS = (
    "expecting",
    "unexpected",
    "mismatched",
    "illegal",
    "missing",
)


def _kotlin_syntax_ok(kt_file: Path) -> None:
    """Assert generated Kotlin has no syntax errors, tolerating missing deps."""
    kotlinc = shutil.which("kotlinc")
    if not kotlinc:
        pytest.skip("kotlinc not available — skipping Kotlin syntax gate")
    proc = subprocess.run(
        [kotlinc, str(kt_file), "-d", str(kt_file.parent / "_out")],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        return
    syntax_errs = [
        line
        for line in proc.stderr.splitlines()
        if "error:" in line and any(m in line.lower() for m in _KOTLINC_SYNTAX_MARKERS)
    ]
    assert not syntax_errs, "Generated Kotlin has syntax errors:\n" + "\n".join(syntax_errs)


def _js_syntax_ok(js_file: Path) -> None:
    """Assert generated JavaScript parses. node --check is syntax-only, so it
    needs none of the WebdriverIO/Mocha globals at runtime."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available — skipping JS syntax gate")
    proc = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
    assert proc.returncode == 0, "Generated JS has syntax errors:\n" + proc.stderr


def _check_golden(rel_path: str, content: str) -> None:
    golden = GOLDEN_DIR / rel_path
    # Always UTF-8 / LF: golden files contain non-ASCII (em dash) and the
    # emitter produces LF. On Windows the default text encoding is cp1252 and
    # write would translate newlines, both of which break the comparison.
    if os.environ.get("UPDATE_GOLDENS"):
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(content, encoding="utf-8", newline="\n")
        return
    assert golden.exists(), f"Missing golden file: {golden} (run with UPDATE_GOLDENS=1)"
    assert content == golden.read_text(encoding="utf-8"), (
        f"Output drifted from golden {rel_path}. " f"If intentional, regenerate with UPDATE_GOLDENS=1."
    )


@pytest.mark.parametrize("target_id", TARGET_IDS)
def test_emitter_golden(target_id: str, login_model: TestModel):
    out = get_emitter(target_id).emit(login_model)
    assert out, f"{target_id} emitted no files"
    for path, content in out.items():
        _check_golden(f"{target_id}/{path}", content)


@pytest.mark.parametrize("target_id", ["python_pytest", "java_testng", "kotlin_appium", "js_webdriverio"])
def test_imperative_targets_settle_after_actions_not_asserts(target_id: str, login_model: TestModel):
    """The 3-beat wait: each imperative Appium target emits a settle() helper and
    calls it after transition actions (tap/type/back), but never after an assert —
    so a test waits out a transition instead of reading a mid-transition screen."""
    out = get_emitter(target_id).emit(login_model)
    src = next(c for p, c in out.items() if p.endswith((".py", ".java", ".kt", ".js")))
    assert "settle" in src
    lines = src.splitlines()
    settle_calls = [
        i for i, ln in enumerate(lines) if ln.strip() in ("settle()", "settle();", "await settle();", "_settle(driver)")
    ]
    assert settle_calls, f"{target_id}: no settle() call emitted"
    # A settle() must never sit directly after an assertion line.
    for i in settle_calls:
        prev = lines[i - 1].strip().lower()
        assert not prev.startswith(("assert", "expect", "assertions.", "assert.")), f"{target_id}: settle after assert"


# (target, keyboard-shown probe token, dismiss token) per language for the Appium targets.
_KEYBOARD_SETTLE_TARGETS = [
    ("python_pytest", "is_keyboard_shown()", "hide_keyboard()"),
    ("kotlin_appium", "isKeyboardShown", "hideKeyboard()"),
    ("java_testng", "isKeyboardShown()", "hideKeyboard()"),
    ("js_webdriverio", "isKeyboardShown()", "hideKeyboard()"),
]


@pytest.mark.parametrize("target_id, shown, dismiss", _KEYBOARD_SETTLE_TARGETS)
def test_settle_dismisses_soft_keyboard_on_android(target_id, shown, dismiss, login_model: TestModel):
    """A raised soft keyboard makes the next assert flaky: adjustResize can drop a
    bottom-anchored control (a FAB) out of the accessibility tree, and an IME-occluded
    control reports isDisplayed()==false. Reproduced on the Omni-Notes search screen,
    where the FAB was present in only ~40% of settled reads. Every Appium target's settle()
    must dismiss the keyboard (guarded by a keyboard-shown probe) so the screen is stable."""
    src = "\n".join(get_emitter(target_id).emit(login_model).values())
    assert shown in src and dismiss in src


@pytest.mark.parametrize("target_id, shown, dismiss", _KEYBOARD_SETTLE_TARGETS)
def test_settle_keyboard_dismissal_is_android_only(target_id, shown, dismiss, login_model: TestModel):
    """The keyboard-dismissal is an Android adjustResize/IME concern; the iOS path uses a
    different keyboard model, so the Android-only block must not leak into an iOS kit."""
    login_model.platform = Platform.IOS
    src = "\n".join(get_emitter(target_id).emit(login_model).values())
    assert dismiss not in src


@pytest.mark.parametrize("target_id", TARGET_IDS)
def test_generated_source_is_valid(target_id: str, login_model: TestModel, tmp_path):
    """Every generated code file must be syntactically valid for its language.
    Python is compiled with py_compile; Java is checked with javac (tolerating
    absent third-party jars); non-code artifacts like .feature are skipped."""
    out = get_emitter(target_id).emit(login_model)
    checked = 0
    for path, content in out.items():
        f = tmp_path / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8", newline="\n")
        if path.endswith(".py"):
            py_compile.compile(str(f), doraise=True)
            checked += 1
        elif path.endswith(".java"):
            _java_syntax_ok(f)
            checked += 1
        elif path.endswith(".js"):
            _js_syntax_ok(f)
            checked += 1
        elif path.endswith(".kt"):
            _kotlin_syntax_ok(f)
            checked += 1
        elif path.endswith((".yaml", ".yml")):
            # Declarative flows (Maestro): every document must parse as valid YAML.
            import yaml

            list(yaml.safe_load_all(content))
            checked += 1
    assert checked, f"{target_id} produced no source to validate"


def test_python_pytest_uses_condition_based_waits(login_model: TestModel):
    """P3: the flagship Python target must synchronise with condition-based waits
    (WebDriverWait), never a global implicit wait or a fixed sleep — the classic
    flakiness anti-patterns a recorder is prone to emitting."""
    out = get_emitter("python_pytest").emit(login_model)
    src = "\n".join(out.values())
    assert "WebDriverWait" in src
    assert "implicitly_wait" not in src
    assert "time.sleep" not in src


@pytest.mark.parametrize("target_id", ["js_webdriverio", "js_cucumber"])
def test_js_targets_use_condition_based_waits(target_id: str, login_model: TestModel):
    """P3: the JavaScript/WebdriverIO targets must synchronise with a condition
    (waitUntil), never a fixed driver.pause() — the flakiness anti-pattern."""
    src = "\n".join(get_emitter(target_id).emit(login_model).values())
    assert "waitUntil" in src
    assert "driver.pause" not in src


@pytest.mark.parametrize("target_id", TARGET_IDS)
def test_no_fixed_wait_anti_patterns(target_id: str, login_model: TestModel):
    """P3: no target may emit a fixed sleep or a global implicit wait — the two
    canonical flakiness anti-patterns. Synchronisation must be condition-based."""
    src = "\n".join(get_emitter(target_id).emit(login_model).values())
    for anti in ("implicitlyWait", "implicitly_wait", "Thread.sleep", "time.sleep", "driver.pause"):
        assert anti not in src, f"{target_id} emits the {anti!r} anti-pattern"


def test_python_pytest_driver_is_env_configurable(login_model: TestModel):
    """The generated pytest must run against any Appium/cloud-grid hub and merge
    extra capabilities from the environment — no regeneration — so a paid layer
    (Mobiscout-PRO cloud_grid) can point a run at BrowserStack/Sauce/LambdaTest."""
    src = "\n".join(get_emitter("python_pytest").emit(login_model).values())
    assert 'os.environ.get("MOBISCOUT_APPIUM_SERVER", "http://localhost:4723")' in src
    assert "MOBISCOUT_EXTRA_CAPS" in src and "set_capability(_cap, _value)" in src


def test_python_pytest_isolates_test_data_and_state(login_model: TestModel):
    """P8: input data lives in a TEST_DATA table (not inline send_keys literals) so
    it changes in one place, and each test runs on a reset app (isolated,
    parallel-safe)."""
    src = "\n".join(get_emitter("python_pytest").emit(login_model).values())
    assert "TEST_DATA = {" in src
    assert "send_keys(TEST_DATA[" in src  # references the table
    assert 'noReset", False' in src  # fresh app state per test


def test_python_pytest_test_data_keeps_positive_and_negative_values(login_model: TestModel):
    """Regression: a positive and a negative case typing into the SAME field must both
    survive in TEST_DATA — the negative value must not overwrite the positive one, and
    each case's send_keys must reference the key holding its own value. The old emitter
    keyed TEST_DATA by field alone, so the last (negative) binding silently won and the
    positive journeys typed invalid input."""
    import ast

    from framework.codegen.ir import ActionType, AssertionType, Selector, SelectorStrategy, Step, TestCase

    email = Selector(SelectorStrategy.ACCESSIBILITY_ID, "Email", description="Email")
    model = TestModel(
        name="LoginData",
        app_package="com.example.shop",
        cases=[
            TestCase(
                name="Sign in - valid",
                steps=[
                    Step(ActionType.TYPE, selector=email, text="test@example.com"),
                    Step(ActionType.ASSERT, assertion=AssertionType.VISIBLE, selector=email),
                ],
            ),
            TestCase(
                name="Sign in - invalid email",
                steps=[
                    Step(ActionType.TYPE, selector=email, text="not-an-email"),
                    Step(ActionType.ASSERT, assertion=AssertionType.VISIBLE, selector=email),
                ],
            ),
        ],
    )
    src = "\n".join(get_emitter("python_pytest").emit(model).values())

    block = re.search(r"TEST_DATA = \{.*?\n\}", src, re.S).group(0)
    data = ast.literal_eval(block.split("=", 1)[1])
    # Both distinct values are present — no collision lost the positive one.
    assert set(data.values()) == {"test@example.com", "not-an-email"}
    assert len(data) == 2  # as many entries as distinct (field, value) pairs
    # Each case references a key that resolves to its own value.
    pos_keys = {k for k, v in data.items() if v == "test@example.com"}
    neg_keys = {k for k, v in data.items() if v == "not-an-email"}
    assert any(f'send_keys(TEST_DATA["{k}"])' in src for k in pos_keys)
    assert any(f'send_keys(TEST_DATA["{k}"])' in src for k in neg_keys)


@pytest.mark.parametrize(
    "toolkit,needle",
    [("native", None), ("compose", "Jetpack Compose"), ("flutter", "Flutter"), ("hybrid", "WebView")],
)
def test_python_pytest_surfaces_toolkit_locator_guidance(toolkit, needle, login_model: TestModel):
    """P11: Compose/Flutter/WebView apps locate differently — the generated file
    tells the tester how; a native app carries no such note."""
    login_model.toolkit = toolkit
    src = "\n".join(get_emitter("python_pytest").emit(login_model).values())
    if needle is None:
        assert "UI toolkit:" not in src
    else:
        assert needle in src and "UI toolkit:" in src


def test_ios_launch_args_carried_into_generated_setup(login_model: TestModel):
    """P9: the launch arguments the crawl used (e.g. to skip a login gate) are
    emitted into the driver setup, so generated tests start in the same state."""
    login_model.platform = Platform.IOS
    login_model.launch_args = ["-StartUnlocked", "1"]
    src = "\n".join(get_emitter("python_pytest").emit(login_model).values())
    assert "processArguments" in src and '"-StartUnlocked", "1"' in src


def test_kotlin_appium_ios_emits_ios_driver(login_model: TestModel):
    """Fix 1: the kotlin_appium template was hardwired to Android. An iOS model
    must import/use IOSDriver + XCUITestOptions, never the Android types."""
    login_model.platform = Platform.IOS
    src = "\n".join(get_emitter("kotlin_appium").emit(login_model).values())
    assert "IOSDriver" in src and "XCUITestOptions" in src
    assert "AndroidDriver" not in src
    assert "UiAutomator2Options" not in src


_IMPERATIVE_TARGETS = ["python_pytest", "java_testng", "kotlin_appium", "js_webdriverio"]
_BDD_TARGETS = ["python_pytest_bdd", "java_cucumber", "js_cucumber"]


@pytest.mark.parametrize("target_id", _IMPERATIVE_TARGETS)
def test_swipe_rendered_in_every_imperative_target(target_id: str, login_model: TestModel):
    """Fix 2: SWIPE used to silently vanish (no template branch). The fixture now
    contains a swipe; every imperative target must actually render it."""
    src = "\n".join(get_emitter(target_id).emit(login_model).values())
    assert "swipeGesture" in src  # Android W3C-style swipe emitted, step not dropped


@pytest.mark.parametrize("target_id", _BDD_TARGETS)
def test_swipe_does_not_crash_bdd_emitters(target_id: str, login_model: TestModel):
    """Fix 2: phrase() had no SWIPE case, so every BDD emitter raised ValueError on
    a model containing a swipe. It must now render the step instead of crashing."""
    out = get_emitter(target_id).emit(login_model)  # must not raise
    src = "\n".join(out.values())
    assert "I swipe" in src  # present in both the .feature and the step definition


def _ios_gesture_model() -> TestModel:
    from framework.codegen.ir import ActionType, Selector, SelectorStrategy, Step, TestCase

    return TestModel(
        name="Gestures",
        app_package="com.example.app",
        platform=Platform.IOS,
        cases=[
            TestCase(
                name="gestures",
                steps=[
                    # Non-TEXT selectors: this test targets the gesture-emission fix,
                    # not the separate TEXT->uiautomator locator mapping (out of scope).
                    Step(ActionType.SCROLL_TO, selector=Selector(SelectorStrategy.ACCESSIBILITY_ID, "settings_row")),
                    Step(ActionType.LONG_PRESS, selector=Selector(SelectorStrategy.ACCESSIBILITY_ID, "row")),
                    Step(ActionType.PRESS_KEY, text="ENTER"),
                    Step(ActionType.SWIPE, direction="left"),
                ],
            )
        ],
    )


@pytest.mark.parametrize("target_id", _IMPERATIVE_TARGETS)
def test_ios_gestures_avoid_android_only_calls(target_id: str):
    """Fix 3: iOS models used to emit Android-only gestures (androidUIAutomator
    scrollIntoView, mobile: longClickGesture, pressKeyCode / AndroidDriver casts),
    which throw on a real iOS run. None of those may appear for an iOS model."""
    src = "\n".join(get_emitter(target_id).emit(_ios_gesture_model()).values())
    for android_only in (
        "ANDROID_UIAUTOMATOR",
        "androidUIAutomator",
        "longClickGesture",
        "pressKeyCode",
        "press_keycode",
        "AndroidKey",
        "AndroidDriver",
    ):
        assert android_only not in src, f"{target_id} still emits Android-only {android_only!r} for iOS"
    # And the iOS equivalents are present.
    assert "mobile: scroll" in src
    assert "mobile: swipe" in src


@pytest.mark.parametrize("target_id", _BDD_TARGETS)
def test_ios_bdd_step_defs_avoid_android_only_calls(target_id: str):
    """Fix 3, BDD flavour: the generic step-definition libraries must also gate
    their Android-only gestures behind the platform for an iOS model."""
    src = "\n".join(get_emitter(target_id).emit(_ios_gesture_model()).values())
    for android_only in ("ANDROID_UIAUTOMATOR", "androidUIAutomator", "longClickGesture", "pressKeyCode", "AndroidKey"):
        assert android_only not in src, f"{target_id} still emits Android-only {android_only!r} for iOS"


def _text_only_model(platform: Platform) -> TestModel:
    """A model whose sole locator is a TEXT selector — the case where TEXT is the
    *chosen* primary locator, not merely a fallback."""
    from framework.codegen.ir import ActionType, Selector, SelectorStrategy, Step, TestCase

    return TestModel(
        name="TextFlow",
        app_package="com.example.app",
        platform=platform,
        cases=[
            TestCase(
                name="text",
                steps=[Step(ActionType.TAP, selector=Selector(SelectorStrategy.TEXT, "Welcome"))],
            )
        ],
    )


_ALL_APPIUM_TARGETS = _IMPERATIVE_TARGETS + _BDD_TARGETS


@pytest.mark.parametrize("target_id", _ALL_APPIUM_TARGETS)
def test_ios_text_selector_emits_xcuitest_locator(target_id: str):
    """Fix: a TEXT selector on an iOS model was rendered as the Android-only
    UiAutomator strategy (androidUIAutomator / new UiSelector().text), which
    fails on a real device. iOS must locate visible text by @label/@name XPath."""
    src = "\n".join(get_emitter(target_id).emit(_text_only_model(Platform.IOS)).values())
    # No Android-only text strategy leaks into iOS output.
    for android_only in ("ANDROID_UIAUTOMATOR", "androidUIAutomator", "UiSelector().text"):
        assert (
            android_only not in src
        ), f"{target_id} still emits Android-only {android_only!r} for an iOS TEXT selector"
    # The platform-correct XCUITest locator: an XPath matching @label / @name.
    assert "//*[@label=" in src and "@name=" in src, f"{target_id} did not emit the iOS label/name XPath"


@pytest.mark.parametrize("target_id", _ALL_APPIUM_TARGETS)
def test_android_text_selector_still_uses_uiautomator(target_id: str):
    """Guard the other half of the fix: an Android model must keep emitting the
    UiAutomator text() selector — the iOS branch must not regress Android. The Python
    kits locate it by @text XPath instead: Appium-Python-Client 6.8 deprecates
    ANDROID_UIAUTOMATOR (live gates 2026-12-27, NIA-8)."""
    src = "\n".join(get_emitter(target_id).emit(_text_only_model(Platform.ANDROID)).values())
    # "Welcome" is embedded in a host-language literal, so its quotes may be
    # backslash-escaped; assert on the locator expression, not exact quoting.
    if target_id.startswith("python"):
        assert "@text=" in src and "ANDROID_UIAUTOMATOR" not in src, f"{target_id} uses a deprecated locator"
    else:
        assert "UiSelector().text(" in src, f"{target_id} dropped the Android UiAutomator text selector"
    assert "Welcome" in src
    assert "@label=" not in src, f"{target_id} wrongly emitted an iOS label XPath for an Android model"


def test_ir_roundtrip(login_model: TestModel):
    """IR must survive a JSON round-trip so fixtures stay portable."""
    restored = TestModel.from_dict(login_model.to_dict())
    assert restored.to_dict() == login_model.to_dict()


def test_espresso_annotates_unsupported_xpath():
    """Espresso has no XPath locator. A step whose primary selector is XPath
    must be honestly annotated as skipped, not silently emit broken code."""
    from framework.codegen.ir import (
        ActionType,
        Selector,
        SelectorStrategy,
        Step,
        TestCase,
        TestModel as TM,
    )

    model = TM(
        name="XpathOnly",
        app_package="com.example.app",
        cases=[
            TestCase(
                name="tap_xpath",
                steps=[
                    Step(
                        ActionType.TAP,
                        selector=Selector(SelectorStrategy.XPATH, "//button[1]"),
                    )
                ],
            )
        ],
    )
    out = get_emitter("kotlin_espresso").emit(model)
    code = next(iter(out.values()))
    assert "SKIPPED — Espresso has no XPath" in code
    assert "onView(" not in code  # no broken locator emitted


# --- Flutter (Route B) codegen -------------------------------------------------
#
# A Flutter app paints into one canvas, so the only locators that resolve at
# runtime are the appium-flutter-integration-driver's own finders. The Appium
# Python and Java/Kotlin kits bind them; the rest cannot and must refuse rather
# than emit a native locator that would silently never match on the canvas.

# Targets whose client library exposes a published Flutter-integration finder API.
_FLUTTER_TARGETS = ["python_pytest", "python_pytest_bdd", "java_testng", "java_cucumber", "kotlin_appium"]
# Registered targets that cannot drive a Flutter canvas (native kit, or no finder binding).
_FLUTTER_NONCAPABLE = ["js_webdriverio", "js_cucumber", "kotlin_espresso", "maestro"]

# The exact finder tokens each language must emit. These are the published client
# bindings for the integration driver's "-flutter key | semantics label | text |
# type" W3C strategies — the external anchor for this feature:
#   * Appium Python client: AppiumBy.FLUTTER_INTEGRATION_* constants.
#   * Appium java-client (Java + Kotlin): AppiumBy.flutter* factory methods.
_FLUTTER_TOKENS = {
    "python_pytest": [
        "AppiumBy.FLUTTER_INTEGRATION_KEY",
        "AppiumBy.FLUTTER_INTEGRATION_SEMANTICS_LABEL",
        "AppiumBy.FLUTTER_INTEGRATION_TEXT",
        "AppiumBy.FLUTTER_INTEGRATION_TYPE",
    ],
    "python_pytest_bdd": [
        "AppiumBy.FLUTTER_INTEGRATION_KEY",
        "AppiumBy.FLUTTER_INTEGRATION_SEMANTICS_LABEL",
        "AppiumBy.FLUTTER_INTEGRATION_TEXT",
        "AppiumBy.FLUTTER_INTEGRATION_TYPE",
    ],
    "java_testng": [
        "AppiumBy.flutterKey(",
        "AppiumBy.flutterSemanticsLabel(",
        "AppiumBy.flutterText(",
        "AppiumBy.flutterType(",
    ],
    "java_cucumber": [
        "AppiumBy.flutterKey(",
        "AppiumBy.flutterSemanticsLabel(",
        "AppiumBy.flutterText(",
        "AppiumBy.flutterType(",
    ],
    "kotlin_appium": [
        "AppiumBy.flutterKey(",
        "AppiumBy.flutterSemanticsLabel(",
        "AppiumBy.flutterText(",
        "AppiumBy.flutterType(",
    ],
}


@pytest.mark.parametrize("target_id", _FLUTTER_TARGETS)
def test_flutter_emitter_golden(target_id: str, flutter_model: TestModel):
    """Flutter-capable targets pin their output under golden/<target>/flutter/."""
    out = get_emitter(target_id).emit(flutter_model)
    assert out, f"{target_id} emitted no files for a Flutter model"
    for path, content in out.items():
        _check_golden(f"{target_id}/flutter/{path}", content)


@pytest.mark.parametrize("target_id", _FLUTTER_TARGETS)
def test_flutter_generated_source_is_valid(target_id: str, flutter_model: TestModel, tmp_path):
    """Generated Flutter source must be syntactically valid for its language, the
    same gate the native model uses."""
    out = get_emitter(target_id).emit(flutter_model)
    checked = 0
    for path, content in out.items():
        f = tmp_path / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8", newline="\n")
        if path.endswith(".py"):
            py_compile.compile(str(f), doraise=True)
            checked += 1
        elif path.endswith(".java"):
            _java_syntax_ok(f)
            checked += 1
        elif path.endswith(".kt"):
            _kotlin_syntax_ok(f)
            checked += 1
    assert checked, f"{target_id} produced no source to validate"


@pytest.mark.parametrize("target_id", _FLUTTER_TARGETS)
def test_flutter_finders_use_published_client_api(target_id: str, flutter_model: TestModel):
    """Every tier (key/semantics/text/type) is emitted through the published Appium
    client binding for the integration driver — the external anchor for the feature."""
    src = "\n".join(get_emitter(target_id).emit(flutter_model).values())
    for token in _FLUTTER_TOKENS[target_id]:
        assert token in src, f"{target_id}: missing published Flutter finder {token!r}"
    # The Flutter selectors themselves never fall back to a native strategy (which
    # would not resolve on the canvas) — proved rigorously at the IR level in
    # tests/test_flutter_selector.py::test_flutter_selectors_are_a_closed_family.
    # (The generated POM still carries a generic UiAutomator scrollIntoView helper,
    # which is scaffolding, not a widget locator, so it is not asserted against here.)


@pytest.mark.parametrize("target_id", _FLUTTER_NONCAPABLE)
def test_flutter_noncapable_targets_refuse(target_id: str, flutter_model: TestModel):
    """A kit that cannot drive Flutter fails loudly with an actionable message,
    rather than silently emitting locators that never resolve on the canvas."""
    with pytest.raises(ValueError) as exc:
        get_emitter(target_id).emit(flutter_model)
    msg = str(exc.value)
    assert "Flutter" in msg and "Python, Java, or Kotlin" in msg, f"{target_id}: unclear refusal: {msg!r}"


def test_flutter_route_b_guidance_names_the_integration_driver(flutter_model: TestModel):
    """A Route B kit (integration-driver finders) must say so — not the deprecated
    legacy appium-flutter-driver, and not the Route A best-effort caveat."""
    src = get_emitter("python_pytest").emit(flutter_model)["test_flutter_login_flow.py"]
    assert "appium-flutter-integration-driver (Route B)" in src
    assert "Route A" not in src
    assert "appium-flutter-driver," not in src  # the old, inaccurate legacy-driver caveat


def test_flutter_route_a_guidance_is_honest_best_effort():
    """A foreign Flutter app with no integration driver is Route A: toolkit 'flutter'
    but native semantics locators. The kit must flag it as best-effort and point to
    Route B (the integration driver + a cooperating build), via `mobiscout doctor`."""
    from framework.codegen.ir import (
        ActionType,
        AssertionType,
        Selector,
        SelectorStrategy,
        Step,
        TestCase,
        TestModel as TM,
    )

    model = TM(
        name="FlutterForeignApp",
        app_package="com.example.foreign",
        toolkit="flutter",
        cases=[
            TestCase(
                name="home",
                steps=[
                    Step(ActionType.LAUNCH, description="Open app"),
                    Step(
                        ActionType.ASSERT,
                        selector=Selector(SelectorStrategy.ACCESSIBILITY_ID, "Settings", score=0.95),
                        assertion=AssertionType.VISIBLE,
                        description="Settings is shown",
                    ),
                ],
            )
        ],
    )
    src = get_emitter("python_pytest").emit(model)["test_flutter_foreign_app.py"]
    assert "Route A" in src
    assert "appium_flutter_server" in src
    assert "mobiscout doctor" in src
    assert "(Route B)" not in src  # the Route B finder caveat must not fire here

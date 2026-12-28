"""The Espresso kit compiles, locates toolbar titles, and runs the cases the Appium kits run.

Live gate of 2026-12-28 (AntennaPod). The crawl below is a minimal synthetic model of what that gate
recorded — tabs identified by their toolbar title, a dialog with the framework's buttons — not its
dumps:

- AP-14: the dialog's buttons are framework ids (``android:id/button1..3``), and the Espresso kit
  rendered them ``withId(R.id.button1)`` against the app's R, which has no such id: the only
  runnable Espresso test did not compile. They are ``android.R.id.button1``. Only the ids android.R
  makes public, though: a private one (the framework AlertDialog's ``android:id/alertTitle``) is
  no reference at all, since one unresolved reference fails the whole androidTest compile.
- AP-15: a screen identified by its toolbar title is located by
  ``//*[@resource-id="..:id/toolbar"]//*[@text="Queue"]`` (the title, not the tab), and the Espresso
  kit @Ignore'd every test that used one as "XPath only" — 16 of 17. Espresso says the same with
  ``allOf(withText("Queue"), isDescendantOfA(withId(R.id.toolbar)))``.
- AP-10 follow-up: so the Espresso kit runs the cases the Appium kits run, with the same steps and
  assertions, and skips only what they skip.

With ``MOBISCOUT_REAL_COMPILE=1``, Gradle and an Android SDK, the kit is also compiled against real
Espresso in a minimal Android project.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict

import pytest

from framework.codegen.emitters._espresso_common import matcher_expr
from framework.codegen.ir import Selector, SelectorStrategy
from framework.crawler.models import CrawlResult, Transition
from framework.crawler.page_kit import target_files
from framework.crawler.parse import parse_screen
from framework.crawler.to_codegen import build_test_model

_PKG = "com.x.debug"  # the installed package: applicationId + ".debug"
_NAMESPACE = "com.x"  # where R is generated
_ACTIVITY = "com.x.Main"
_TABS = ("Home", "Queue", "Inbox")


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _node(cls, rid="", text="", desc="", bounds=(0, 0, 1080, 2220), clickable=False, children=""):
    x1, y1, x2, y2 = bounds
    rid = f"{_PKG}:id/{rid}" if rid and ":" not in rid else rid
    return (
        f'<node class="{cls}" resource-id="{rid}" text="{text}" content-desc="{desc}" package="{_PKG}" '
        f'clickable="{str(clickable).lower()}" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]">{children}</node>'
    )


def _tab(title):
    """A tab: its title in the toolbar — the same words as its tab's label below, so only the
    toolbar tells the title apart — and the bottom navigation."""
    toolbar = _node(
        "android.view.ViewGroup",
        "toolbar",
        bounds=(0, 66, 1080, 242),
        children=_node("android.widget.TextView", text=title, bounds=(44, 113, 400, 195))
        + _node("android.widget.ImageView", desc="More options", clickable=True, bounds=(969, 88, 1080, 220)),
    )
    nav = "".join(
        _node(
            "android.widget.FrameLayout",
            f"bottom_navigation_{tab.lower()}",
            desc=tab,
            clickable=tab != title,
            bounds=(360 * i, 1978, 360 * (i + 1), 2154),
            children=_node("android.widget.TextView", text=tab, bounds=(360 * i + 60, 2077, 360 * i + 200, 2121)),
        )
        for i, tab in enumerate(_TABS)
    )
    return (
        "<hierarchy>"
        + _node("android.widget.FrameLayout", children=toolbar)
        + _node("android.widget.FrameLayout", "bottomNavigationView", bounds=(0, 1978, 1080, 2154), children=nav)
        + "</hierarchy>"
    )


def _dialog(ids=_PKG):
    """An AlertDialog: its title in the app's appcompat id (``ids="android"``: the framework's own
    AlertDialog, whose title is ``android:id/alertTitle``), its buttons the framework's."""
    buttons = "".join(
        _node("android.widget.Button", f"android:id/button{n}", label, clickable=True, bounds=(x, 1300, x + 200, 1400))
        for n, label, x in ((3, "Reset", 60), (2, "Cancel", 560), (1, "OK", 800))
    )
    return (
        "<hierarchy>"
        + _node(
            "android.widget.FrameLayout",
            f"{ids}:id/parentPanel",
            bounds=(40, 700, 1040, 1420),
            children=_node(
                "android.widget.TextView", f"{ids}:id/alertTitle", "Configure home screen", bounds=(80, 740, 900, 820)
            )
            + buttons,
        )
        + "</hierarchy>"
    )


def _antennapod(dialog_ids=_PKG) -> CrawlResult:
    sources = {
        "home": _tab("Home"),
        "queue": _tab("Queue"),
        "inbox": _tab("Inbox"),
        "dialog": _dialog(dialog_ids),
    }
    result, fps = CrawlResult(stop_reason="explored"), {}
    for name, xml in sources.items():
        screen = parse_screen(xml)
        result.screens[screen.fingerprint] = screen
        fps[name] = screen.fingerprint
    for src, label, dst in (
        ("home", "Queue", "queue"),
        ("home", "Inbox", "inbox"),
        ("home", "More options", "dialog"),
        ("queue", "Home", "home"),
    ):
        control = next(e for e in result.screens[fps[src]].elements if label in (e.content_desc, e.text))
        result.transitions.append(Transition(fps[src], control, fps[dst]))
    return result


def _kits(pom=True, dialog_ids=_PKG):
    """The Espresso and Kotlin Appium kits of the crawl (Page-Object or flat), and its test model."""
    result = _antennapod(dialog_ids)
    model = build_test_model(result, app_package=_PKG, app_activity=_ACTIVITY)
    model.namespace = _NAMESPACE
    espresso, _ = target_files("kotlin_espresso", result, model, _PKG, pom)
    appium, _ = target_files("kotlin_appium", result, model, _PKG, pom)
    return espresso, appium, model


def _named(files: Dict[str, str], folder: str) -> Dict[str, str]:
    return {Path(p).name: text for p, text in files.items() if f"/{folder}/" in p}


# --- AP-14: framework ids --------------------------------------------------------------------------


def test_a_framework_id_is_located_in_android_r_not_the_apps_r():
    espresso, appium, _ = _kits()
    dialog = _named(espresso, "pages")["ConfigureHomeScreenPage.kt"]
    for n in (1, 2, 3):
        assert f"withId(android.R.id.button{n})" in dialog, dialog
    assert not re.search(r"(?<![\w.])R\.id\.button\d", dialog), dialog
    # The app's own ids on the same page still come from the app's R, imported from its namespace.
    assert "withId(R.id.alertTitle)" in dialog and f"import {_NAMESPACE}.R\n" in dialog
    assert 'AppiumBy.id("android:id/button1")' in _named(appium, "pages")["ConfigureHomeScreenPage.kt"]


def test_a_page_with_framework_ids_only_imports_no_r():
    sel = Selector(SelectorStrategy.ID, "android:id/button1")
    assert matcher_expr(sel) == "withId(android.R.id.button1)"
    from framework.codegen.emitters._espresso_common import uses_app_r

    assert not uses_app_r("withId(android.R.id.button1)")
    assert uses_app_r("withId(R.id.toolbar)") and uses_app_r("allOf(withText(x), isDescendantOfA(withId(R.id.a)))")


# Public in android.R (``javap -cp <android-29..37 android.jar> 'android.R$id'``): button1..3, message,
# custom, content, title, summary, icon, text1. Not public there, so a reference fails the compile
# (``Unresolved reference 'alertTitle'``): the framework AlertDialog's alertTitle, parentPanel,
# topPanel, customPanel and title_template, a SearchView's search_src_text, a DatePicker's
# date_picker_header_year and prev/next, the splash screen's splashscreen_icon_view.
_PUBLIC = ("button1", "button2", "button3", "message", "custom", "content", "title", "summary", "icon", "text1")
_PRIVATE = (
    "alertTitle",
    "parentPanel",
    "topPanel",
    "customPanel",
    "title_template",
    "search_src_text",
    "date_picker_header_year",
    "prev",
    "next",
    "splashscreen_icon_view",
)


@pytest.mark.parametrize("name", _PUBLIC)
def test_a_public_framework_id_is_named_from_android_r(name):
    assert matcher_expr(Selector(SelectorStrategy.ID, f"android:id/{name}")) == f"withId(android.R.id.{name})"


@pytest.mark.parametrize("name", _PRIVATE)
def test_a_framework_id_android_r_keeps_private_has_no_matcher(name):
    # Neither android.R.id.<name>, which does not compile, nor the app's R.id.<name>, which names
    # another view (AppCompat declares some of these names) or none.
    assert matcher_expr(Selector(SelectorStrategy.ID, f"android:id/{name}")) is None
    assert matcher_expr(Selector(SelectorStrategy.XPATH, f'//*[@resource-id="android:id/{name}"]')) is None
    scoped = f'//*[@resource-id="android:id/{name}"]//*[@text="OK"]'
    assert matcher_expr(Selector(SelectorStrategy.XPATH, scoped)) is None


def test_an_element_with_a_private_framework_id_falls_back_to_its_words():
    from framework.codegen.framework_espresso import _page_locators
    from framework.codegen.framework_model import ElementDef, PageDef

    title = Selector(SelectorStrategy.ID, "android:id/alertTitle", fallbacks=[Selector(SelectorStrategy.TEXT, "Hi")])
    page = PageDef("Dialog", "Dialog", [ElementDef("title", title, "assert")])
    assert _page_locators(page, "native").matchers["title"] == 'withText("Hi")'


def test_an_element_only_a_private_framework_id_locates_is_skipped_saying_which():
    from framework.codegen.framework_espresso import _page_locators
    from framework.codegen.framework_model import ElementDef, PageDef

    page = PageDef(
        "Dialog", "Dialog", [ElementDef("title", Selector(SelectorStrategy.ID, "android:id/alertTitle"), "assert")]
    )
    loc = _page_locators(page, "native")
    assert "title" not in loc.matchers
    why = loc.missing["title"]
    assert "android:id/alertTitle" in why and "android.R does not make public" in why, why


def test_a_dialog_titled_by_the_frameworks_private_id_compiles_without_it():
    """A framework AlertDialog (not AppCompat's): its title is android:id/alertTitle. The page keeps
    its public buttons; nothing names the private title, from either R."""
    result = _antennapod(dialog_ids="android")
    model = build_test_model(result, app_package=_PKG, app_activity=_ACTIVITY)
    model.namespace = _NAMESPACE
    for pom in (True, False):
        espresso, _ = target_files("kotlin_espresso", result, model, _PKG, pom)
        code = "\n".join(espresso.values())
        assert "withId(android.R.id.button1)" in code, code
        assert not re.search(r"\bR\.id\.(alertTitle|parentPanel)\b", code), code


def test_a_flat_step_on_a_private_framework_id_is_skipped_saying_which():
    code = next(iter(_flat(Selector(SelectorStrategy.ID, "android:id/alertTitle")).values()))
    assert "alertTitle)" not in code, code
    assert "// SKIPPED — android:id/alertTitle is not public in android.R" in code, code
    assert code.count("SKIPPED") == 2  # the tap and the assertion


# --- AP-15: container-scoped XPath -----------------------------------------------------------------


@pytest.mark.parametrize(
    "xpath, matcher",
    [
        (  # the toolbar title, not the tab of the same name
            f'//*[@resource-id="{_PKG}:id/toolbar"]//*[@text="Queue"]',
            'allOf(withText("Queue"), isDescendantOfA(withId(R.id.toolbar)))',
        ),
        (  # an id pinned to its words (a menu row)
            f'//*[@resource-id="{_PKG}:id/titleLabel" and @text="Episodes"]',
            'allOf(withId(R.id.titleLabel), withText("Episodes"))',
        ),
        (  # a container scoped in its turn, and an either-or condition
            f'//*[@resource-id="{_PKG}:id/a"]//*[@resource-id="{_PKG}:id/b" and @text="c"]'
            '//*[@content-desc="d" or @text="e"]',
            'allOf(anyOf(withContentDescription("d"), withText("e")), '
            'isDescendantOfA(allOf(withId(R.id.b), withText("c"), isDescendantOfA(withId(R.id.a)))))',
        ),
        ('//*[@resource-id="android:id/button1"]', "withId(android.R.id.button1)"),
        ('//*[@text=concat("say ", \'"\', "hi")]', 'withText("say \\"hi")'),
    ],
)
def test_an_xpath_naming_a_view_by_id_text_or_description_is_a_view_matcher(xpath, matcher):
    assert matcher_expr(Selector(SelectorStrategy.XPATH, xpath)) == matcher


@pytest.mark.parametrize(
    "xpath",
    [
        '(//*[@text="Play"])[2]',  # positional
        f'//*[@resource-id="{_PKG}:id/list"]//android.widget.TextView',  # an accessibility class
        '//*[@class="android.widget.TextView" and @text="x"]',
        '//*[starts-with(@resource-id, "markets.asset.")]',
        '//*[@resource-id="release-notes"]',  # a WebView's HTML id / a React Native testID
        '//*[@text="a" and @text="b" or @text="c"]',  # mixed connectives
    ],
)
def test_an_xpath_no_view_matcher_expresses_stays_none(xpath):
    assert matcher_expr(Selector(SelectorStrategy.XPATH, xpath)) is None


def test_a_scoped_compose_test_tag_still_refuses_the_kit():
    from framework.codegen.ir import TargetRefused

    with pytest.raises(TargetRefused, match="Jetpack Compose testTag"):
        matcher_expr(Selector(SelectorStrategy.XPATH, '//*[@resource-id="tabBar.home"]//*[@text="Home"]'), "compose")


def test_a_screen_identified_by_its_toolbar_title_is_identified_in_espresso_too():
    espresso, _, _ = _kits()
    pages = _named(espresso, "pages")
    for title in _TABS:
        page = pages[f"{title}Page.kt"]
        key = title.lower()
        assert f'override val identity: String? = "{key}"' in page, page
        scoped = f'"{key}" to allOf(withText("{title}"), isDescendantOfA(withId(R.id.toolbar))),'
        assert scoped in page, page
        assert "import androidx.test.espresso.matcher.ViewMatchers.isDescendantOfA\n" in page
        assert "import org.hamcrest.Matchers.allOf\n" in page


def test_no_espresso_test_is_ignored_for_a_toolbar_scoped_identity():
    espresso, _, _ = _kits()
    tests = "\n".join(_named(espresso, "tests").values())
    assert "@Test" in tests
    assert "@Ignore(" not in tests, tests


def test_an_xpath_no_view_matcher_expresses_is_ignored_saying_which():
    from framework.codegen.framework_espresso import _page_locators
    from framework.codegen.framework_model import ElementDef, PageDef

    page = PageDef("Queue", "Queue", [ElementDef("info", Selector(SelectorStrategy.XPATH, "(//*)[7]"), "assert")])
    why = _page_locators(page, "native").missing["info"]
    assert "XPath only ((//*)[7])" in why and "no View matcher expresses" in why, why


# --- AP-10 follow-up: the same cases as the Appium kits -------------------------------------------


def _bodies(source: str, *, appium: bool) -> Dict[str, list]:
    """Each test of a Kotlin test class, by its KDoc/backtick title: its statements, or ``["SKIP"]``."""
    out: Dict[str, list] = {}
    if appium:
        tests = re.finditer(r"(@Disabled\([^\n]*\)\n\s*)?fun `([^`]+)`\(\) \{\n(.*?)\n    \}", source, re.S)
        for m in tests:
            out[m.group(2)] = ["SKIP"] if m.group(1) else [ln.strip() for ln in m.group(3).splitlines()]
    else:
        tests = re.finditer(
            r"/\*\* (.+?)\. \*/\n\s*@Test\n(\s*@Ignore\([^\n]*\)\n)?\s*fun \w+\(\) \{\n?(.*?)\}\n", source, re.S
        )
        for m in tests:
            lines = [ln.strip() for ln in m.group(3).splitlines() if ln.strip()]
            out[m.group(1)] = ["SKIP"] if m.group(2) else lines
    return out


def test_the_espresso_kit_runs_the_appium_kits_cases_with_the_same_steps_and_assertions():
    espresso, appium, _ = _kits()
    e_tests, a_tests = _named(espresso, "tests"), _named(appium, "tests")
    assert set(e_tests) == set(a_tests) - {"BaseTest.kt"} - {"Session.kt"}, (sorted(e_tests), sorted(a_tests))
    for name, source in e_tests.items():
        expected = {
            title: [ln.replace("(driver)", "()") for ln in body]
            for title, body in _bodies(a_tests[name], appium=True).items()
        }
        assert expected, a_tests[name]
        assert _bodies(source, appium=False) == expected, (name, source, a_tests[name])
    assert sum(len(_bodies(s, appium=False)) for s in e_tests.values()) >= 4


# --- it compiles ----------------------------------------------------------------------------------


@pytest.mark.skipif(
    not (os.environ.get("MOBISCOUT_REAL_COMPILE") and shutil.which("gradle")),
    reason="real compile needs Gradle, an Android SDK and the AGP/Espresso artifacts (set MOBISCOUT_REAL_COMPILE=1)",
)
@pytest.mark.parametrize("style", ["pom", "flat", "pom-framework-dialog"])
def test_the_kit_compiles_against_real_espresso(tmp_path, style):
    from tests.codegen.test_espresso_compose import _android_project, _android_sdk

    sdk = _android_sdk()
    if sdk is None:
        pytest.skip("no Android SDK")
    # pom-framework-dialog: the dialog is the framework's, its title android.R's private alertTitle.
    espresso, _, model = _kits(pom=style != "flat", dialog_ids="android" if style == "pom-framework-dialog" else _PKG)
    if style == "flat":  # and a recorded flow through a toolbar title, a dialog's framework button, a private id
        flow = _flat(_OK, _TITLE, Selector(SelectorStrategy.ID, "android:id/alertTitle"))
        espresso.update({p.replace("FlowTest", "RecordedFlowTest"): t for p, t in flow.items()})
    # Only the app's own ids are generated in its R: the framework's must not be declared there.
    _android_project(tmp_path, model, sdk, espresso)
    ids = (tmp_path / "src/main/res/values/ids.xml").read_text(encoding="utf-8")
    (tmp_path / "src/main/res/values/ids.xml").write_text(
        re.sub(r'    <item name="button\d" type="id"/>\n', "", ids), encoding="utf-8"
    )
    gradle = shutil.which("gradle")
    assert gradle is not None
    args = [gradle, "-q", "--no-daemon", "compileDebugAndroidTestKotlin"]
    args += ["--offline"] if os.environ.get("MOBISCOUT_REAL_COMPILE") == "offline" else []
    proc = subprocess.run(args, cwd=tmp_path, capture_output=True, text=True, timeout=900)
    assert proc.returncode == 0, f"the Espresso kit does not compile:\n{proc.stdout}\n{proc.stderr}"


_TITLE = Selector(SelectorStrategy.XPATH, f'//*[@resource-id="{_PKG}:id/toolbar"]//*[@text="Queue"]')
_OK = Selector(SelectorStrategy.ID, "android:id/button1")


def _flat(*selectors):
    """The flat Espresso test of a recorded flow tapping each of ``selectors``, then checking the last."""
    from framework.codegen import get_emitter
    from framework.codegen.ir import ActionType, AssertionType, Step, TestCase, TestModel

    steps = [Step(ActionType.TAP, selector=s) for s in selectors]
    steps.append(Step(ActionType.ASSERT, selector=selectors[-1], assertion=AssertionType.VISIBLE))
    model = TestModel(name="Flow", app_package=_PKG, app_activity=_ACTIVITY, cases=[TestCase("flow", steps=steps)])
    model.namespace = _NAMESPACE
    return get_emitter("kotlin_espresso").emit(model)


def test_the_flat_espresso_test_uses_and_imports_the_same_matchers():
    code = next(iter(_flat(_OK, _TITLE).values()))
    assert 'onView(allOf(withText("Queue"), isDescendantOfA(withId(R.id.toolbar)))).perform(click())' in code
    assert "onView(withId(android.R.id.button1)).perform(click())" in code
    assert "import androidx.test.espresso.matcher.ViewMatchers.isDescendantOfA\n" in code
    assert "import org.hamcrest.Matchers.allOf\n" in code and "Matchers.anyOf" not in code
    assert "SKIPPED" not in code and f"import {_NAMESPACE}.R\n" in code

    # The dialog's framework buttons alone: nothing from the app's R, so no import of it.
    code = next(iter(_flat(_OK).values()))
    assert "withId(android.R.id.button1)" in code and ".R\n" not in code
    assert "isDescendantOfA" not in code and "Matchers.allOf" not in code

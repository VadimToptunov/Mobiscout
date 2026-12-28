"""Generated kits wait for the app, find iOS tabs in every state, route their steps right and swipe.

Live gates of 2026-12-28 (ChaosBank iOS/Android, Now in Android, AntennaPod, Wonderous,
NetNewsWire). The screens below are minimal synthetic models of what those crawls recorded, not
their dumps:

- NIA-14: the kits waited only for ``//android.widget.ProgressBar``; Now in Android's Compose
  loader (a View tagged ``loadingWheel``, "Loading for you…") was never waited out, and a lookup
  that met UiAutomator2's "root AccessibilityNodeInfo" error failed the test at once.
- AP-19 / WND-15: after a cold restart nothing waited for the app's first frame: the first
  lookup's 10 s started while the app was still starting.
- IOS-TAB-TRANSIENT-LOCATOR: a SwiftUI tab button is named by its label ("Card") for the first
  moments after launch, then by its identifier (``tabBar.card``); its label stays "Card".
- GHERKIN-WRONG-SCREEN / SPURIOUS-NOT-GENERATED: a tab tap recorded by the settled name was
  generated against the tab's own page, and a tab-navigation case was a skipped stub.
- NIA-13: "Back from Settings returns to Now in Android" reached Settings through Saved.
- AP-20 / POM-UNFOLLOWED-BACK-RETURNS-SELF: a tap the crawl never followed returned ``self``.
- NNW-15: a filter turned on and off again stayed in every path. NNW-14: a fuzz case tapped a
  search result its own 300-character query filtered out; a step read out a whole feed row.
- WND-12: a pager the app opens on was swiped by the crawl, never by a test.
- AP-18 / AP-9: structural ids in steps ("I tap touch outside"), "Configure home screen screen",
  Kotlin test names echoing their id, frame layout locators, ``home_2`` for the selected tab.
"""

import re
from pathlib import Path

import pytest

from framework.codegen.bdd_model import build_bdd_model, render_feature
from framework.codegen.framework_csharp import render_csharp
from framework.codegen.framework_espresso import espresso_skips
from framework.codegen.framework_java import render_java
from framework.codegen.framework_js import render_js
from framework.codegen.framework_kotlin import render_kotlin
import framework.codegen.framework_model as fm_model  # what this fix adds, read per test (it fails alone on master)
from framework.codegen.framework_model import Call, Scenario, _flow_scenarios, build_framework_model, readable_label
from framework.codegen.framework_python import render_python
from framework.codegen.ir import ActionType, AssertionType, Selector, SelectorStrategy, Step, TestCase
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.locator_check import resolve
from framework.crawler.models import Transition
from framework.crawler.to_codegen import build_test_model
from tests.codegen.test_kit_execution import _emit_pom_kit, _fake_app, _run_pytest

_APP = "com.example.app"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(cls, rid="", text="", desc="", clickable=False, bounds=(0, 0, 0, 0), parent=-1, platform="android", app=_APP):
    e = CrawlElement(rid, text, desc, cls, clickable, bounds, package=app if platform == "android" else "")
    e.parent = parent
    return e


def _result(screens, taps=(), platform="android", app=_APP):
    """(result, test model, framework model) of ``screens`` (name -> elements, in crawl order) and
    ``taps`` ((from, element index, to(, kind)))."""
    result = CrawlResult()
    for name, elements in screens.items():
        result.screens[name] = CrawlScreen(name, elements, platform=platform)
    for src, index, dst, *kind in taps:
        result.transitions.append(Transition(src, screens[src][index], dst, kind=kind[0] if kind else "tap"))
    model = build_test_model(result, app)
    return result, model, build_framework_model(result, model, app)


def _sel(value, strategy=SelectorStrategy.ID):
    return Selector(strategy, value, score=0.9)


# --- NIA-14: the loading state the crawl recorded is what the kit waits out ----------------------


def _nia():
    """For you, which shows Compose's loader while it loads, and Saved."""
    a = _APP
    for_you = [
        _el("android.widget.FrameLayout", bounds=(0, 0, 1080, 2400)),
        _el("android.widget.TextView", text="Now in Android", bounds=(40, 80, 600, 160), parent=0),
        _el("android.view.View", rid="loadingWheel", desc="Loading for you…", bounds=(400, 900, 680, 1180), parent=0),
        _el("android.widget.Button", rid=f"{a}:id/saved", text="Saved", clickable=True, bounds=(0, 2200, 540, 2400)),
    ]
    saved = [
        _el("android.widget.FrameLayout", bounds=(0, 0, 1080, 2400)),
        _el("android.widget.TextView", text="Saved", bounds=(40, 80, 600, 160), parent=0),
        _el("android.widget.TextView", rid=f"{a}:id/empty", text="No saved updates", bounds=(40, 400, 900, 480)),
    ]
    return _result({"for_you": for_you, "saved": saved}, [("for_you", 3, "saved")])


_LOADER = '//*[@resource-id="loadingWheel"]'


def test_nia14_the_busy_xpath_holds_the_loader_the_crawl_recorded_in_every_language():
    _, _, fm = _nia()
    assert fm.busy_for("android").split(" | ") == ["//android.widget.ProgressBar", _LOADER]
    pages = {
        "python": render_python(fm)["pages/base_page.py"],
        "java": render_java(fm)["src/test/java/mobiscout/pages/BasePage.java"],
        "kotlin": render_kotlin(fm)["src/test/kotlin/mobiscout/pages/BasePage.kt"],
        "js": render_js(fm)["test/pageobjects/base.page.js"],
        "csharp": render_csharp(fm)["Pages/BasePage.cs"],
    }
    for language, source in pages.items():
        assert "loadingWheel" in source, language


def _fake_with_startup(result, seconds, transient=0.0):
    """The fake app of ``result``, slow to start: its loader alone for ``seconds`` after each start."""
    model = _fake_app(result, "com.x")
    model["startup"] = {
        "seconds": seconds,
        "transient": transient,
        "busy": ["xpath", _LOADER],
    }
    return model


def _loading_app() -> CrawlResult:
    """A launch screen that shows the Compose loader the crawl recorded, then a list screen."""

    def el(cls, text="", rid="", desc="", clk=True):
        return CrawlElement(f"com.x:id/{rid}" if rid else "", text, desc, cls, clk, (0, 0, 300, 60), package="com.x")

    home = CrawlScreen(
        "home",
        [
            el("android.widget.TextView", "Now in Android", clk=False),
            CrawlElement(
                "loadingWheel", "", "Loading for you…", "android.view.View", False, (0, 0, 9, 9), package="com.x"
            ),
            el("android.widget.Button", "Saved", rid="saved"),
        ],
        platform="android",
    )
    saved = CrawlScreen(
        "saved",
        [el("android.widget.TextView", "Saved updates", clk=False), el("android.widget.Button", "Sort", rid="sort")],
        platform="android",
    )
    result = CrawlResult(screens={"home": home, "saved": saved})
    result.transitions = [("home", el("android.widget.Button", "Saved", rid="saved"), "saved")]
    return result


def test_ap19_wnd15_nia14_a_kit_waits_out_a_slow_cold_start_and_the_trees_transient_errors(tmp_path):
    # 30 s of loader after every cold restart, the first 2 s of them answering every lookup with
    # UiAutomator2's root-node error: far past a lookup's 10 s, well inside the launch wait.
    result = _loading_app()
    kit = _emit_pom_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_with_startup(result, seconds=30, transient=2), verbose=True)
    assert proc.returncode == 0, f"the kit did not wait for the app:\n{proc.stdout}\n{proc.stderr}"
    assert proc.stdout.count(" PASSED") == 2, proc.stdout


def test_a_kit_still_fails_an_app_that_never_finishes_loading(tmp_path):
    # Teeth: the launch wait gives up after its 60 s, and the test then fails on what it did not find.
    result = _loading_app()
    kit = _emit_pom_kit(result, tmp_path)
    proc = _run_pytest(kit, _fake_with_startup(result, seconds=1000))
    assert proc.returncode != 0, proc.stdout


def test_every_appium_target_waits_for_the_app_after_each_relaunch():
    _, _, fm = _nia()
    from framework.codegen.framework_bdd_jvm import render_java_cucumber, render_kotlin_cucumber
    from framework.codegen.framework_csharp import render_reqnroll
    from framework.codegen.framework_js import render_wdio_conf

    sessions = {
        "java": render_java(fm)["src/test/java/mobiscout/support/BaseTest.java"],
        "java_cucumber": render_java_cucumber(fm)["src/test/java/mobiscout/support/Hooks.java"],
        "kotlin": render_kotlin(fm)["src/test/kotlin/mobiscout/support/BaseTest.kt"],
        "kotlin_cucumber": render_kotlin_cucumber(fm)["src/test/kotlin/mobiscout/support/Hooks.kt"],
        "js": render_wdio_conf(fm, cucumber=False),
        "csharp": render_csharp(fm)["Support/Session.cs"],
        "reqnroll": render_reqnroll(fm)["Support/Session.cs"],
    }
    for target, source in sessions.items():
        assert re.search(r"[wW]aitUntilReady\(", source), target


# --- IOS-TAB-TRANSIENT-LOCATOR / GHERKIN-WRONG-SCREEN / SPURIOUS-NOT-GENERATED -------------------


def _ios(cls, name="", label="", clickable=False, bounds=(0, 0, 0, 0), parent=-1, value=""):
    # As the crawler reads XCUI: name -> resource_id, label -> content_desc, value -> text.
    return _el(cls, rid=name, text=value, desc=label, clickable=clickable, bounds=bounds, parent=parent, platform="ios")


def _bank_screen(title, settled, extra=()):
    """One ChaosBank tab's screen: its navigation bar, its own controls, and the tab bar — read the
    moment after launch (each tab named by its label) or settled (named ``tabBar.<tab>``)."""
    e = [
        _ios("Window", bounds=(0, 0, 402, 874)),
        _ios("NavigationBar", title, "", bounds=(0, 60, 402, 140), parent=0),
        _ios("StaticText", title, title, bounds=(20, 90, 200, 130), parent=1),
        *extra,
    ]
    bar = len(e)
    e.append(_ios("TabBar", "Tab Bar", "", bounds=(0, 790, 402, 874), parent=0))
    for n, tab in enumerate(["Home", "Markets", "Card"]):
        name = f"tabBar.{tab.lower()}" if settled else tab
        e.append(_ios("Button", name, tab, True, (n * 134, 790, n * 134 + 134, 840), bar))
    return e


def _bank():
    home = _bank_screen(
        "Home",
        settled=False,  # the crawl read Home before its tab bar settled
        extra=[_ios("Button", "home.quickAction.card", "Card", True, (20, 300, 200, 360), 0)],
    )
    markets = _bank_screen("Markets", settled=True, extra=[_ios("StaticText", "markets.title", "Watchlist", False)])
    card = _bank_screen("Card", settled=True, extra=[_ios("Button", "card.freeze", "Freeze card", True)])
    screens = {"home": home, "markets": markets, "card": card}
    taps = [("markets", 7, "card"), ("card", 6, "markets"), ("home", 6, "markets"), ("home", 7, "card")]
    return _result(screens, taps, platform="ios", app="com.chaos.bank")


def test_ios_tab_locator_finds_the_tab_in_the_launch_read_and_in_the_settled_one():
    result, _, fm = _bank()
    home = fm.pages[0]
    settled = _bank_screen(
        "Home", settled=True, extra=[_ios("Button", "home.quickAction.card", "Card", True, (20, 300, 200, 360), 0)]
    )
    for tab in ("Home", "Markets", "Card"):
        el = next(e for e in home.elements if e.tab and tab in {s.content_desc for s in e.sources})
        for read in (result.screens["home"].elements, settled):
            found = resolve(el.selector, read, "ios")
            assert found is not None and len(found) == 1, (tab, el.selector.value)
            assert found[0].content_desc == tab and found[0].class_name == "Button", (tab, el.selector.value)


def _landmark(title):
    """The IR's arrival check: a landmark the crawl read on the tab's screen that no page can check."""
    return Step(
        ActionType.ASSERT,
        selector=_sel(f"{title.lower()}.landmark", SelectorStrategy.ACCESSIBILITY_ID),
        assertion=AssertionType.VISIBLE,
    )


def test_a_tab_step_recorded_by_its_settled_name_is_a_step_on_the_page_it_is_tapped_on():
    # GHERKIN-WRONG-SCREEN: the crawl tapped Markets as ``tabBar.markets``; Home read it as "Markets".
    _, _, fm = _bank()
    home, markets = fm.pages[0], fm.pages[1]
    tap = Step(ActionType.TAP, selector=_sel("tabBar.markets", SelectorStrategy.ACCESSIBILITY_ID))
    [sc] = _flow_scenarios([TestCase("tapping_markets_opens_markets", [tap, _landmark("Markets")])], fm.pages, [])
    assert [(c.page, c.op) for c in sc.calls] == [(home.name, "tap"), (markets.name, "is_displayed")]


def test_a_tab_navigation_case_is_built_not_a_skipped_stub():
    # SPURIOUS-NOT-GENERATED: a case whose one step is the tap was "nothing stable enough to check".
    _, _, fm = _bank()
    tap = Step(ActionType.TAP, selector=_sel("tabBar.card", SelectorStrategy.ACCESSIBILITY_ID))
    skipped = []
    [sc] = _flow_scenarios([TestCase("tapping_card_opens_card", [tap, _landmark("Card")])], fm.pages, skipped)
    assert not skipped, [s.skip for s in skipped]
    assert sc.calls[-1].op == "is_displayed" and sc.calls[-1].page == fm.pages[2].name


# --- NIA-13: Back is checked where it returns on the way the test went ----------------------------


def _three_screens():
    a = _APP
    home = [
        _el("android.widget.TextView", rid=f"{a}:id/home_title", text="Now in Android", bounds=(0, 0, 900, 90)),
        _el("android.widget.Button", rid=f"{a}:id/saved", text="Saved", clickable=True, bounds=(0, 2000, 500, 2100)),
    ]
    saved = [
        _el("android.widget.TextView", rid=f"{a}:id/saved_title", text="Saved", bounds=(0, 0, 900, 90)),
        _el(
            "android.widget.Button", rid=f"{a}:id/settings", text="Settings", clickable=True, bounds=(0, 200, 500, 300)
        ),
    ]
    settings = [_el("android.widget.TextView", rid=f"{a}:id/settings_title", text="Settings", bounds=(0, 0, 900, 90))]
    return _result(
        {"home": home, "saved": saved, "settings": settings}, [("home", 1, "saved"), ("saved", 1, "settings")]
    )


def test_nia13_a_back_check_on_another_screen_than_back_returns_to_is_not_built():
    _, _, fm = _three_screens()
    a = _APP
    steps = [
        Step(ActionType.TAP, selector=_sel(f"{a}:id/saved")),
        Step(ActionType.TAP, selector=_sel(f"{a}:id/settings")),
        Step(ActionType.BACK),
        Step(ActionType.ASSERT, selector=_sel(f"{a}:id/home_title"), assertion=AssertionType.VISIBLE),
    ]
    skipped = []
    assert _flow_scenarios([TestCase("back_from_settings_returns_to_now_in_android", steps)], fm.pages, skipped) == []
    assert "Back returns to Saved" in skipped[0].skip
    # Where Back does return, the case stands.
    steps[-1] = Step(ActionType.ASSERT, selector=_sel(f"{a}:id/saved_title"), assertion=AssertionType.VISIBLE)
    [sc] = _flow_scenarios([TestCase("back_from_settings_returns_to_saved", steps)], fm.pages, [])
    assert sc.calls[-2:][0].op == "back" and sc.calls[-1].page == "Saved"


# --- AP-20 / POM-UNFOLLOWED-BACK-RETURNS-SELF: a tap never followed claims no page -----------------


def test_ap20_a_tap_the_crawl_never_followed_returns_no_page_in_any_language():
    _, _, fm = _three_screens()
    saved = fm.page("Saved")
    # "Settings" was followed: it returns the Settings page. Home's "Saved" too.
    assert "return SettingsPage(self.driver)" in render_python(fm)["pages/saved_page.py"]
    fm.page("Saved").element("settings").navigates_to = None  # as if the crawl never tapped it
    python = render_python(fm)["pages/saved_page.py"]
    method = python[python.index("def tap_settings") :].split("\n    def ")[0]
    assert "return self" not in method and "return " not in method, method
    assert "returns no page" in method
    java = render_java(fm)["src/test/java/mobiscout/pages/SavedPage.java"]
    assert "public void tapSettings()" in java and "public SavedPage tapSettings()" not in java
    kotlin = render_kotlin(fm)["src/test/kotlin/mobiscout/pages/SavedPage.kt"]
    assert "fun tapSettings(): SavedPage" not in kotlin and "fun tapSettings()" in kotlin
    js = render_js(fm)["test/pageobjects/saved.page.js"]
    method = js[js.index("async tapSettings") :].split("\n    }")[0]
    assert "return" not in method, method
    csharp = render_csharp(fm)["Pages/SavedPage.cs"]
    assert "public void TapSettings()" in csharp
    assert saved.element("settings").stays is False


def test_a_tap_the_crawl_saw_keep_its_page_still_returns_it():
    a = _APP
    form = [
        _el("android.widget.TextView", rid=f"{a}:id/title", text="Filters", bounds=(0, 0, 900, 90)),
        _el(
            "android.widget.Switch", rid=f"{a}:id/unread", text="Unread only", clickable=True, bounds=(0, 200, 900, 300)
        ),
    ]
    _, _, fm = _result({"form": form}, [("form", 1, "form")])
    assert fm.pages[0].element("unread_only").stays
    python = render_python(fm)["pages/filters_page.py"]
    assert "return self" in python[python.index("def tap_unread_only") :].split("\n    def ")[0]


# --- NNW-15: a no-op detour is dropped from the path -------------------------------------------------


def _today(selected):
    a = _APP
    toggle = "Selected - Filter Read Feeds" if selected else "Filter Read Feeds"
    return [
        _el("android.widget.TextView", rid=f"{a}:id/title", text="Feeds", bounds=(0, 0, 900, 90)),
        _el("android.widget.Button", rid=f"{a}:id/filter", desc=toggle, clickable=True, bounds=(900, 0, 1080, 90)),
        _el("android.widget.Button", rid=f"{a}:id/today", text="Today", clickable=True, bounds=(0, 200, 900, 300)),
    ]


def _detour():
    a = _APP
    today = [_el("android.widget.TextView", rid=f"{a}:id/today_title", text="Today 13 unread", bounds=(0, 0, 900, 90))]
    screens = {"feeds": _today(False), "filtered": _today(True), "feeds_again": _today(False), "today": today}
    taps = [("feeds", 1, "filtered"), ("filtered", 1, "feeds_again"), ("feeds_again", 2, "today")]
    return _result(screens, taps)


def test_nnw15_a_filter_turned_on_and_off_again_is_no_step_of_the_path():
    result, _, fm = _detour()
    a = _APP
    steps = [
        Step(ActionType.TAP, selector=_sel("Filter Read Feeds", SelectorStrategy.ACCESSIBILITY_ID)),
        Step(ActionType.TAP, selector=_sel("Selected - Filter Read Feeds", SelectorStrategy.ACCESSIBILITY_ID)),
        Step(ActionType.TAP, selector=_sel(f"{a}:id/today")),
        Step(ActionType.ASSERT, selector=_sel(f"{a}:id/today_title"), assertion=AssertionType.VISIBLE),
    ]
    by_fp = {fp: p for p in fm.pages for fp in p.states}
    walk = fm_model._walk(result, _APP, by_fp)
    [sc] = _flow_scenarios([TestCase("today_screen_shows_expected_controls", steps)], fm.pages, [], walk=walk)
    taps = [(c.page, c.element) for c in sc.calls if c.op == "tap"]
    assert taps == [(fm.pages[0].name, "today")], sc.calls
    # A journey keeps its every tap: they are what it is about.
    [journey] = _flow_scenarios([TestCase("journey_from_feeds_to_today", steps)], fm.pages, [], walk=walk)
    assert len([c for c in journey.calls if c.op == "tap"]) == 3


# --- NNW-14: fuzz input does not invalidate its own next step; a row is named, not read out ------------


_ROW = (
    "Unread, Manton Reece, , For a minor update, iOS 27.3 ended up breaking a couple things with how I was "
    "using WebKit. Need to submit an update to Apple after a little more testing., 27 Dec 2026"
)


def _search():
    a = _APP
    search = [
        _el("android.widget.EditText", rid=f"{a}:id/query", text="test", clickable=True, bounds=(0, 100, 1080, 200)),
        _el("android.widget.Button", desc=_ROW, clickable=True, bounds=(0, 300, 1080, 500)),
    ]
    post = [_el("android.widget.TextView", rid=f"{a}:id/post_title", text="Post", bounds=(0, 0, 900, 90))]
    return _result({"search": search, "post": post}, [("search", 1, "post")])


def test_nnw14_a_fuzz_case_does_not_tap_a_record_its_own_input_filtered_out():
    _, _, fm = _search()
    page = fm.pages[0]
    row = next(e for e in page.elements if e.label == _ROW)
    sc = Scenario(
        "survives_too_long_on_search",
        "",
        [
            Call(page.name, "enter", "query", "x" * 300),
            Call(page.name, "tap", row.key),
            Call(page.name, "app_running"),
        ],
        page.name,
    )
    assert [c.op for c in fm_model._no_record_after_input(sc, fm.pages).calls] == ["enter", "app_running"]


def test_nnw14_a_step_names_a_row_by_its_lead_not_its_whole_text():
    _, _, fm = _search()
    row = next(e for e in fm.pages[0].elements if e.label == _ROW)
    assert readable_label(row) == "Unread, Manton Reece"


# --- WND-12: the pager the app opens on is swiped, in every Appium target ----------------------------------


def _pager():
    a = "com.x"  # the package the device-free kit harness drives

    def page(n, *extra):
        return [
            _el("android.widget.FrameLayout", bounds=(0, 0, 1080, 2400), app=a),
            _el("android.view.View", desc=f"page {n} of 3.", bounds=(0, 0, 1080, 2000), parent=0, app=a),
            _el("android.widget.TextView", text="Wonderous", bounds=(40, 80, 600, 160), parent=0, app=a),
            *extra,
        ]

    enter = _el("android.widget.Button", desc="Enter the app", clickable=True, bounds=(300, 2100, 780, 2200), app=a)
    home = [
        _el("android.widget.FrameLayout", bounds=(0, 0, 1080, 2400), app=a),
        _el("android.widget.Button", desc="Open main menu", clickable=True, bounds=(0, 80, 120, 200), parent=0, app=a),
    ]
    screens = {"p1": page(1), "p2": page(2), "p3": page(3, enter), "home": home}
    taps = [("p1", 1, "p2", "swipe"), ("p2", 1, "p3", "swipe"), ("p3", 3, "home")]
    return _result(screens, taps, app=a)


def test_wnd12_a_page_behind_a_pager_is_reached_by_swiping_in_every_appium_target():
    _, _, fm = _pager()
    [sc] = [s for s in fm.scenarios if any(c.op == "swipe" for c in s.calls)]
    assert [(c.op, c.value) for c in sc.calls if c.op == "swipe"] == [("swipe", "left"), ("swipe", "left")]
    assert sc.calls[-1].op == "is_displayed" and sc.calls[-1].page != fm.pages[0].name
    swipes = {
        "python": (render_python(fm), 'swipe("left")'),
        "java": (render_java(fm), 'swipe("left");'),
        "kotlin": (render_kotlin(fm), 'swipe("left")'),
        "js": (render_js(fm), "swipe('left');"),
        "csharp": (render_csharp(fm), 'Swipe("left");'),
    }
    for language, (files, call) in swipes.items():
        tests = "\n".join(v for k, v in files.items() if "test" in k.lower() and "base" not in k.lower())
        assert tests.count(call) == 2, language
        base = next(v for k, v in files.items() if Path(k).stem.lower() in ("base_page", "basepage", "base.page"))
        assert re.search(r"(def|void|fun|async) [sS]wipe\(", base), language
    feature = "\n".join(render_feature(f, "wonders") for f in build_bdd_model(fm).features)
    assert "When I swipe left\n    And I swipe left\n" in feature
    # Espresso does not swipe: it skips the case and says so.
    assert any("does not swipe" in why for _, why in espresso_skips(fm, "compose"))


def test_wnd12_the_swiping_kit_runs_green_and_fails_when_the_pager_does_not_turn(tmp_path):
    result, _, _ = _pager()
    kit = _emit_pom_kit(result, tmp_path)
    model = _fake_app(result, "com.x")
    fps = list(result.screens)
    model["transitions"] = [t for t in model["transitions"] if t[0] == fps.index("p3")]
    model["swipes"] = [[0, "left", 1], [1, "left", 2]]
    healthy = _run_pytest(kit, model)
    assert healthy.returncode == 0, f"the swiping kit failed a healthy app:\n{healthy.stdout}\n{healthy.stderr}"
    model["swipes"] = []
    stuck = _run_pytest(kit, model)
    assert stuck.returncode != 0, stuck.stdout


# --- AP-18 / AP-9: steps and names in the user's words, no frame locators ------------------------------


def _queue():
    a = "de.danoeh.antennapod"
    tabs = ["Home", "Queue", "Inbox"]
    queue = [
        _el("android.widget.FrameLayout", bounds=(0, 0, 1080, 2400), app=a),
        _el("android.widget.TextView", rid=f"{a}:id/toolbar_title", text="Queue", bounds=(40, 80, 600, 160), app=a),
        _el("android.widget.FrameLayout", rid=f"{a}:id/container", bounds=(0, 200, 1080, 1900), app=a),
        _el("android.widget.LinearLayout", rid="android:id/parentPanel", bounds=(0, 200, 1080, 1900), app=a),
    ]
    bar = len(queue)
    queue.append(
        _el("android.widget.FrameLayout", rid=f"{a}:id/bottom_navigation", bounds=(0, 2200, 1080, 2400), app=a)
    )
    for n, tab in enumerate(tabs):
        # The selected tab (this page's) is not clickable.
        queue.append(
            _el(
                "android.widget.FrameLayout",
                rid=f"{a}:id/bottom_navigation_{tab.lower()}",
                desc=tab,
                clickable=tab != "Queue",
                bounds=(n * 360, 2200, n * 360 + 360, 2400),
                parent=bar,
                app=a,
            )
        )
    sheet = [
        _el("android.view.View", rid=f"{a}:id/touch_outside", clickable=True, bounds=(0, 0, 1080, 1200), app=a),
        _el("android.widget.TextView", rid=f"{a}:id/sheet_title", text="Sort", bounds=(0, 1300, 1080, 1400), app=a),
    ]
    screens = {"queue": queue, "sheet": sheet}
    return _result(screens, [("sheet", 0, "queue")], app=a)


def test_ap9_frame_layout_ids_are_no_locators_and_the_selected_tab_is_named_a_tab():
    _, _, fm = _queue()
    page = fm.page("Queue")
    ids = {s.resource_id.split("/")[-1] for e in page.elements for s in e.sources}
    assert not {"container", "parentPanel"} & ids
    keys = [e.key for e in page.elements]
    assert "queue_tab" in keys and "queue_2" not in keys, keys


def test_ap18_a_scrim_is_tapped_as_outside_the_sheet():
    _, _, fm = _queue()
    scrim = next(e for p in fm.pages for e in p.elements if "touch_outside" in e.sources[0].resource_id)
    assert readable_label(scrim) == "outside the sheet"


def test_ap18_a_title_ending_in_screen_is_not_said_twice():
    from framework.codegen import bdd_model

    assert bdd_model.screen("Configure home screen") == "Configure home screen"
    assert bdd_model.screen("Queue") == "Queue screen"


def test_ap18_kotlin_names_two_alike_tests_by_number_not_by_their_id():
    _, _, fm = _nia()
    page = fm.pages[0]
    twin = [
        Scenario(f"for_you_screen_shows_expected_controls{n}", "The screen shows it.", [], page.name)
        for n in ("", "_2")
    ]
    for sc in twin:
        sc.calls = [Call(page.name, "is_displayed")]
    fm.scenarios = twin
    tests = "\n".join(v for k, v in render_kotlin(fm).items() if k.endswith("Test.kt"))
    assert "fun `The screen shows it (2)`()" in tests or "fun `The screen shows it. (2)`()" in tests, tests
    assert "controls 2)" not in tests


# --- Review fixes ---------------------------------------------------------------------------------------


def _python_base_page(tmp_path, monkeypatch):
    """The Python kit's BasePage, importable, with short waits."""
    _, _, fm = _nia()
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "__init__.py").write_text("")
    (pages / "base_page.py").write_text(render_python(fm)["pages/base_page.py"], encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(__import__("sys").modules, "pages", raising=False)
    monkeypatch.delitem(__import__("sys").modules, "pages.base_page", raising=False)
    from pages.base_page import BasePage  # type: ignore[import-not-found]

    class Page(BasePage):
        SCREEN = "For you"
        TIMEOUT = 1
        POLL = 0.01
        SCROLL_AFTER = 0
        LOCATORS = {"error": [("id", "com.x:id/error")]}

    return Page


class _BusyTree:
    """UiAutomator2 with its tree busy for the first ``busy`` lookups; then ``present`` says whether
    the element is on screen."""

    def __init__(self, present, busy=1):
        self.present, self.busy, self.scrolled = present, busy, 0

    def find_element(self, by, value):
        from selenium.common.exceptions import NoSuchElementException, WebDriverException

        if self.busy:
            self.busy -= 1
            raise WebDriverException("Timed out after 10000ms waiting for the root AccessibilityNodeInfo")
        if not self.present:
            raise NoSuchElementException(value)
        return object()

    def get_window_size(self):
        return {"width": 1080, "height": 2400}

    def execute_script(self, *args):
        self.scrolled += 1


def test_nia14_a_busy_tree_is_no_proof_an_element_is_gone(tmp_path, monkeypatch):
    # F1: the root-node error read as "absent" made "Then I do not see X" pass with X on screen.
    page = _python_base_page(tmp_path, monkeypatch)
    assert page(_BusyTree(present=True))._is_gone("error") is False
    assert page(_BusyTree(present=False))._is_gone("error") is True  # it polls on, and sees it gone
    # Nor does finding it scroll away while the tree is busy: it waits, then finds it.
    driver = _BusyTree(present=True, busy=3)
    assert page(driver)._find("error") is not None and driver.scrolled == 0


def test_nia14_every_language_waits_out_a_busy_tree_in_lacks_checks_not_reads_it_as_absent():
    _, _, fm = _nia()
    pages = {
        "python": (render_python(fm)["pages/base_page.py"], "def _locate(", "def _is_gone("),
        "java": (
            render_java(fm)["src/test/java/mobiscout/pages/BasePage.java"],
            "private WebElement locate(",
            "protected boolean isGone(",
        ),
        "kotlin": (
            render_kotlin(fm)["src/test/kotlin/mobiscout/pages/BasePage.kt"],
            "private fun locate(",
            "protected fun isGone(",
        ),
        "js": (render_js(fm)["test/pageobjects/base.page.js"], "async _locate(", "async _isGone("),
        "csharp": (render_csharp(fm)["Pages/BasePage.cs"], "private IWebElement? Locate(", "protected bool IsGone("),
    }
    for language, (source, locate, gone) in pages.items():
        locate_body = source[source.index(locate) :].split("\n\n")[0]
        assert "ransient" not in locate_body, (language, locate_body)  # a busy tree is never "not found"
        gone_body = source[source.index(gone) :][:900]
        assert re.search(r"ransient\(", gone_body) and re.search(r"return false|False|\bfalse\b", gone_body), language


def _pager_and_a_screen_nothing_proves():
    """Wonderous' pager, which a scroll also leads off to a screen with nothing distinctive on it."""
    result, _, _ = _pager()
    twin = [
        _el("android.widget.Button", desc="Open main menu", clickable=True, bounds=(0, 80, 120, 200), app="com.x"),
        _el("android.widget.TextView", text="Wonderous", bounds=(40, 80, 600, 160), app="com.x"),
    ]
    screens = {fp: s.elements for fp, s in result.screens.items()}
    screens["gallery"] = twin
    taps = [("p1", 1, "p2", "swipe"), ("p2", 1, "p3", "swipe"), ("p3", 3, "home"), ("p2", 1, "gallery", "scroll")]
    return _result(screens, taps, app="com.x")


def test_wnd12_a_check_after_a_swipe_is_on_the_state_the_swipe_reached():
    # F2a: a swipe drives the app into the pager's next state as a tap into the state it enters,
    # so a check made after it tests that state, not the pager's first.
    from framework.crawler.coverage_report import _exercised

    _, _, fm = _pager()
    [sc] = [s for s in fm.scenarios if any(c.op == "swipe" for c in s.calls)]
    assert [c.reaches for c in sc.calls if c.op == "swipe"] == ["p2", "p3"]
    pager = fm.pages[0]
    checked = next(e.key for e in pager.elements if e.assertable)
    swipe = Call(pager.name, "swipe", value="left", reaches="p2")
    fm.scenarios = [Scenario("pager_turns", "", [swipe, Call(pager.name, "has", checked)], pager.name)]
    assert _exercised(fm)[2] == {"p2"}
    # Teeth: the same check with no swipe before it is on the pager's first state.
    fm.scenarios[0].calls = fm.scenarios[0].calls[1:]
    assert _exercised(fm)[2] == {"p1"}


def test_wnd12_a_swipe_only_screen_left_untested_is_not_said_to_be_for_want_of_swiping():
    # F2b: the tests do swipe now; a screen still listed is one its swiping test could not prove.
    from framework.crawler.coverage_report import build_coverage
    from framework.crawler.graph import build_graph

    result, model, fm = _pager_and_a_screen_nothing_proves()
    assert any(s.name.startswith("swiping_reaches_") and s.skip for s in fm.skipped)
    md = build_coverage(result, build_graph(result, "com.x"), model, fm=fm).to_markdown()
    section = md[md.index("## Reached only by a swipe") :].split("\n## ")[0]
    assert "`gallery`" in section and "only tap" not in section
    assert "distinctive enough to prove it arrived" in section


def test_ap20_espresso_too_returns_no_page_from_a_tap_the_crawl_never_followed():
    # F3: AntennaPod's and ChaosBank's Android gates generate the Espresso kit too.
    from framework.codegen.framework_espresso import render_espresso

    _, model, fm = _three_screens()
    page = next(v for k, v in render_espresso(fm, model).items() if k.endswith("/SavedPage.kt"))
    assert "fun tapSettings(): SettingsPage" in page
    fm.page("Saved").element("settings").navigates_to = None  # as if the crawl never tapped it
    page = next(v for k, v in render_espresso(fm, model).items() if k.endswith("/SavedPage.kt"))
    assert 'fun tapSettings() = tap("settings")' in page and "fun tapSettings(): SavedPage" not in page
    assert "returns no page" in page


def test_ap18_a_title_ending_in_screen_says_screen_once_in_every_name_and_doc():
    # F4: "Configure home screen screen" survived in scenario titles, test names and docstrings.
    a = _APP
    configure = [
        _el(
            "android.widget.TextView", rid=f"{a}:id/toolbar_title", text="Configure home screen", bounds=(0, 0, 900, 90)
        ),
        _el("android.widget.CheckBox", rid=f"{a}:id/queue", text="Queue", clickable=True, bounds=(0, 200, 900, 300)),
    ]
    _, _, fm = _result({"configure": configure})
    files = {}
    for render in (render_python, render_java, render_kotlin, render_js, render_csharp):
        files.update(render(fm))
    files["feature"] = "\n".join(render_feature(f, "app") for f in build_bdd_model(fm).features)
    assert any("Configure home screen" in v for v in files.values())
    doubled = {k for k, v in files.items() if re.search(r"screen[ _]screen", v, re.I) and "base" not in k.lower()}
    assert not doubled, doubled


def test_ap18_a_checkbox_named_only_checkbox_is_named_after_its_row():
    # F4: AntennaPod's queue menu: "Lock queue" with a checkbox whose only id is ``checkbox``.
    a = "de.danoeh.antennapod"
    menu = [_el("android.widget.ListView", bounds=(530, 111, 1069, 639), app=a)]
    for n, title in enumerate(["Clear queue", "Lock queue"]):
        top = 111 + n * 132
        row = len(menu)
        menu.append(_el("android.widget.LinearLayout", bounds=(530, top, 1069, top + 132), parent=0, app=a))
        menu.append(
            _el(
                "android.widget.TextView",
                rid=f"{a}:id/title",
                text=title,
                clickable=True,
                bounds=(574, top + 36, 893, top + 95),
                parent=row,
                app=a,
            )
        )
    menu.append(_el("android.widget.CheckBox", rid=f"{a}:id/checkbox", bounds=(893, 243, 1025, 375), parent=3, app=a))
    _, _, fm = _result({"menu": menu}, app=a)
    checkbox = next(e for e in fm.pages[0].elements if e.sources[0].resource_id.endswith("/checkbox"))
    assert readable_label(checkbox) == "Lock queue checkbox" and checkbox.key == "lock_queue_checkbox"
    feature = "\n".join(render_feature(f, "app") for f in build_bdd_model(fm).features)
    assert "I see checkbox" not in feature


def _settings_and_a_browser():
    """Settings, whose Feedback the crawl saw open a browser: another app's screen, no page of the kit."""
    a = _APP
    settings = [
        _el("android.widget.TextView", rid=f"{a}:id/settings_title", text="Settings", bounds=(0, 0, 900, 90)),
        _el(
            "android.widget.Button", rid=f"{a}:id/feedback", text="Feedback", clickable=True, bounds=(0, 200, 500, 300)
        ),
    ]
    browser = [
        _el(
            "android.widget.TextView",
            rid="com.android.chrome:id/url_bar",
            text="goo.gle",
            bounds=(0, 0, 900, 90),
            app="com.android.chrome",
        )
    ]
    return _result({"settings": settings, "browser": browser}, [("settings", 1, "browser")])


def test_a_case_ending_on_a_tap_that_left_for_no_page_is_not_proved_by_the_page_it_left():
    # F5: "after Feedback, Settings is still shown" is the same-screen claim AP-20 removes.
    _, _, fm = _settings_and_a_browser()
    a = _APP
    steps = [
        Step(ActionType.TAP, selector=_sel(f"{a}:id/feedback")),
        Step(ActionType.ASSERT, selector=_sel("com.android.chrome:id/url_bar"), assertion=AssertionType.VISIBLE),
    ]
    skipped = []
    assert _flow_scenarios([TestCase("feedback_opens_browser", steps)], fm.pages, skipped) == []
    assert skipped and skipped[0].skip
    # Teeth: where the crawl saw the tap keep its page, the end is that page, and proved.
    fm.page("Settings").element("feedback").stays = True
    [sc] = _flow_scenarios([TestCase("feedback_stays", steps)], fm.pages, [])
    assert [(c.page, c.op) for c in sc.calls] == [("Settings", "tap"), ("Settings", "is_displayed")]

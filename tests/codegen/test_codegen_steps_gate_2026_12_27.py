"""Readable Gherkin, page objects that return the page a tap opens, identities that hold in every
state of the app, Python kits without deprecated locators, a scroll tried within the wait, and
one graph node and coverage row per page.

Live gates of 2026-12-27 (ChaosBank iOS/Android, Now in Android, AntennaPod). The screens below
are minimal synthetic models of what those crawls recorded, not their dumps:

- GHERKIN-RAW-IDS / NIA-7: steps named controls by their raw ids ("When I tap tabBar.markets",
  "Then I see home.notificationsBell").
- CUCUMBER-STEP-TEXT-GARBLED: a second state of Markets got the title "... (markets screen shows
  expected controls 2)", and a journey read "from Home through Markets, Markets to Markets" and
  was named after the controls it tapped (``journey_from_tabbar_markets_to_...``).
- POM-UNEXPLORED-TAB-RETURNS-SELF: a tab the crawl never tapped on Markets (Home) returned
  MarketsPage, though the same tab opens Home from every page it was tapped on.
- AP-1: the More menu's identity was the bare text "Episodes" — also Home's button once a podcast
  is subscribed, so "tapping More opens it" passed with the tap doing nothing.
- AP-2 / NIA-6: identities that hold only in one app state — Home's and Saved's empty-state
  panels (``welcomeContainer``, ``bookmarks:empty``), Interests' topic list.
- PY-KIT-DEPRECATED-UIAUTOMATOR / NIA-8: Python kits located text by ANDROID_UIAUTOMATOR, which
  Appium-Python-Client 6.8 deprecates (DeprecationWarnings on every run).
- C# (and every page-object kit): ``Find`` waited the whole timeout before its first scroll.
- Wave-3 residual: the graph and the coverage report drew each state of a page as a screen of
  its own ("Markets (state 2)", never tested though its state case ran).
"""

import importlib.util
import re
import sys
import time

import pytest
from selenium.common.exceptions import NoSuchElementException

from framework.codegen import get_emitter
from framework.codegen.bdd_model import build_bdd_model, render_feature
from framework.codegen.emitters._python_common import by_value
from framework.codegen.framework_csharp import render_csharp
from framework.codegen.framework_java import render_java
from framework.codegen.framework_js import render_js
from framework.codegen.framework_kotlin import render_kotlin
from framework.codegen.framework_model import build_framework_model
from framework.codegen.framework_python import render_python
from framework.codegen.ir import ActionType, Platform, Selector, SelectorStrategy, Step, TestCase, TestModel
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.coverage_report import build_coverage
from framework.crawler.graph import build_graph, multi_step_cases, to_mermaid
from framework.crawler.locator_check import resolve
from framework.crawler.models import Transition
from framework.crawler.to_codegen import build_test_model

_BANK, _POD, _NEWS = "com.example.bank", "de.example.pod", "com.example.news"
_V, _T, _LL = "android.view.View", "android.widget.TextView", "android.widget.LinearLayout"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(app, cls, rid="", text="", desc="", clickable=False, bounds=(0, 0, 0, 0), parent=-1):
    e = CrawlElement(rid, text, desc, cls, clickable, bounds, package=app)
    e.parent = parent
    return e


def _by_id(elements, rid):
    return next(e for e in elements if e.resource_id == rid)


def _model(result, app):
    model = build_test_model(result, app)
    return model, build_framework_model(result, model, app)


# --- ChaosBank Android: Compose testTags, a tab bar, Markets in two states ----------------------


def _bank_screen(root, title, body):
    """A Compose tab screen: its root, its title, ``body`` [(testTag, shown text, clickable)], and
    the tab bar (``tabBar.home`` ...), each control a tagged View around its Text."""
    e = [
        _el(_BANK, _V, f"{root}.root", bounds=(0, 0, 1080, 2400)),
        _el(_BANK, _T, text=title, bounds=(40, 100, 600, 180)),
    ]
    e[1].parent = 0
    for n, (tag, label, clickable) in enumerate(body):
        top = 300 + n * 140
        e.append(_el(_BANK, _V, tag, clickable=clickable, bounds=(40, top, 1040, top + 120), parent=0))
        if label:
            e.append(_el(_BANK, _T, text=label, bounds=(60, top + 20, 600, top + 100), parent=len(e) - 1))
    e.append(_el(_BANK, _V, "tabBar", bounds=(0, 2200, 1080, 2400), parent=0))
    bar = len(e) - 1
    for n, tab in enumerate(("Home", "Markets", "Portfolio")):
        left = 360 * n
        e.append(
            _el(_BANK, _V, f"tabBar.{tab.lower()}", clickable=True, bounds=(left, 2200, left + 360, 2400), parent=bar)
        )
        e.append(_el(_BANK, _T, text=tab, bounds=(left + 100, 2300, left + 260, 2360), parent=len(e) - 1))
    return e


def _bank() -> CrawlResult:
    """Home -> Markets (Stocks <-> Watchlist flipped in place both ways: one page, two states) ->
    Portfolio -> Home. Markets' Home tab was never tapped."""
    segments = [("markets.segment.stocks", "Stocks", True), ("markets.segment.watchlist", "Watchlist", True)]
    home = _bank_screen(
        "home", "Home", [("home.notificationsBell", "", True), ("home.currencySegment.EUR", "EUR", True)]
    )
    markets = _bank_screen(
        "markets", "Markets", [*segments, ("markets.watchlistHint", "Star a ticker to watch it", False)]
    )
    stocks = _bank_screen("markets", "Markets", [*segments, ("markets.sortButton", "", True)])
    portfolio = _bank_screen("portfolio", "Portfolio", [("portfolio.holdingsHeader", "Holdings", False)])
    result = CrawlResult()
    for fp, elements in (("home", home), ("markets", markets), ("stocks", stocks), ("portfolio", portfolio)):
        result.screens[fp] = CrawlScreen(fp, elements, platform="android")
    result.transitions += [
        Transition("home", _by_id(home, "tabBar.markets"), "markets"),
        Transition("markets", _by_id(markets, "markets.segment.stocks"), "stocks"),
        Transition("stocks", _by_id(stocks, "markets.segment.watchlist"), "markets"),
        Transition("markets", _by_id(markets, "tabBar.portfolio"), "portfolio"),
        Transition("portfolio", _by_id(portfolio, "tabBar.home"), "home"),
    ]
    return result


def _features(fm) -> str:
    return "\n".join(render_feature(f, "Bank") for f in build_bdd_model(fm).features)


def test_gherkin_names_controls_by_the_words_in_their_ids_and_keeps_the_ids_in_the_page_objects():
    # GHERKIN-RAW-IDS / NIA-7
    result = _bank()
    _, fm = _model(result, _BANK)
    features = _features(fm)
    assert not re.search(r"\b(tabBar|home|markets|portfolio)\.\w", features), features
    for step in (
        "When I tap markets tab",
        "When I tap stocks segment",
        "I see notifications bell",
        "I see EUR currency segment",
    ):
        assert step in features, features
    pages = "\n".join(v for k, v in render_python(fm).items() if k.startswith("pages/"))
    assert "home.notificationsBell" in pages and "tabBar.markets" in pages  # the locators keep the ids


def test_a_second_state_of_a_page_is_titled_by_the_tap_that_shows_it():
    # CUCUMBER-STEP-TEXT-GARBLED: "... (markets screen shows expected controls 2)"
    _, fm = _model(_bank(), _BANK)
    features = _features(fm)
    titles = re.findall(r"^  Scenario: (.+)$", features, re.M)
    assert len(titles) == len(set(titles)), titles
    assert "The markets screen shows its expected controls after tapping stocks segment" in titles, titles
    assert not any("screen shows expected controls" in t for t in titles), titles
    assert len(re.findall(r"^Feature: ", features, re.M)) == len(set(re.findall(r"^Feature: .+$", features, re.M)))


def test_a_journey_is_told_and_named_by_the_screens_it_crosses():
    # CUCUMBER-STEP-TEXT-GARBLED: "The journey from Home through Markets, Markets to Markets",
    # named journey_from_tabbar_markets_to_markets_segment_watchlist.
    result = _bank()
    journeys = multi_step_cases(result, _BANK, graph=build_graph(result, _BANK))
    assert journeys
    for case in journeys:
        assert not re.search(r"(\b\w+), \1\b|\b(\w+) to \2\b", case.description), case.description
        assert case.name.startswith("journey_from_home"), case.name
        assert "tabbar" not in case.name and "segment" not in case.name, case.name


def test_a_tab_never_tapped_on_a_page_returns_the_page_it_opens_everywhere_else():
    # POM-UNEXPLORED-TAB-RETURNS-SELF: Markets' Home tab returned MarketsPage.
    _, fm = _model(_bank(), _BANK)
    assert fm.page("Markets").element("tab_bar_home").navigates_to == "Home"
    markets = render_python(fm)["pages/markets_page.py"]
    method = markets[markets.index("def tap_tab_bar_home") :].split("\n    def ", 1)[0]
    assert "return HomePage(self.driver)" in method and "return self" not in method, method


def test_the_graph_draws_each_page_once_whatever_states_the_crawl_saw():
    # wave-3 residual: "Markets" and "Markets (state 2)" were two nodes.
    result = _bank()
    mermaid = to_mermaid(build_graph(result, _BANK))
    nodes = re.findall(r'^\s+N\d+\(?\[?"([^<"]+)<br/>', mermaid, re.M)
    assert sorted(nodes) == ["Home", "Markets", "Portfolio"], mermaid


def test_coverage_counts_a_page_once_and_books_its_states_tests_to_it():
    # wave-3 residual: "Markets (state 2)" was a row of its own, untested though its case ran.
    result = _bank()
    model, fm = _model(result, _BANK)
    report = build_coverage(result, build_graph(result, _BANK), model, fm)
    rows = {s.name: s for s in report.screens}
    assert sorted(rows) == ["Home", "Markets", "Portfolio"], [s.name for s in report.screens]
    assert rows["Markets"].has_test


# --- AntennaPod: View toolbars, a bottom nav whose labels repeat the titles, a More menu ---------


def _pod_screen(title, body):
    """A View page: a toolbar holding its title, ``body`` (parents relative to it), a bottom nav."""
    e = [
        _el(_POD, "android.widget.FrameLayout", f"{_POD}:id/main_view", bounds=(0, 0, 1080, 2400)),
        _el(_POD, "androidx.appcompat.widget.Toolbar", f"{_POD}:id/toolbar", bounds=(0, 60, 1080, 200), parent=0),
        _el(_POD, _T, text=title, bounds=(40, 90, 500, 170), parent=1),
    ]
    base = len(e)
    for b in body:
        b.parent = 0 if b.parent < 0 else b.parent + base
        e.append(b)
    nav_view = "com.google.android.material.bottomnavigation.BottomNavigationView"
    e.append(_el(_POD, nav_view, f"{_POD}:id/bottomNavigationView", bounds=(0, 2200, 1080, 2400), parent=0))
    nav = len(e) - 1
    for n, item in enumerate(("Home", "Queue", "More")):
        left = 360 * n
        rid = f"{_POD}:id/bottom_navigation_{item.lower()}"
        e.append(
            _el(
                _POD,
                "android.widget.FrameLayout",
                rid,
                desc=item,
                clickable=True,
                bounds=(left, 2200, left + 360, 2400),
                parent=nav,
            )
        )
        label = f"{_POD}:id/navigation_bar_item_large_label_view"
        e.append(_el(_POD, _T, label, item, bounds=(left + 100, 2320, left + 260, 2380), parent=len(e) - 1))
    return e


def _pod_home(subscribed=False):
    if subscribed:  # an app state the crawl never saw: a subscription, and Home's Episodes button
        body = [
            _el(
                _POD,
                "androidx.recyclerview.widget.RecyclerView",
                f"{_POD}:id/subscriptions_grid",
                bounds=(0, 200, 1080, 1800),
            ),
            _el(
                _POD,
                "android.widget.Button",
                f"{_POD}:id/moreButton",
                "Episodes",
                clickable=True,
                bounds=(40, 1850, 1040, 1950),
            ),
        ]
    else:  # what the crawl saw: an empty install
        body = [
            _el(_POD, _LL, f"{_POD}:id/welcomeContainer", bounds=(0, 600, 1080, 1200)),
            _el(_POD, _T, text="Welcome to the app!", bounds=(40, 650, 1040, 750), parent=0),
            _el(_POD, _T, text="Subscribe to a podcast to get started", bounds=(40, 800, 1040, 900), parent=0),
        ]
    return _pod_screen("Home", body)


def _pod() -> CrawlResult:
    home = _pod_home()
    queue = _pod_screen(
        "Queue", [_el(_POD, _T, f"{_POD}:id/queue_empty", "Your queue is empty", bounds=(40, 600, 1040, 700))]
    )
    menu = [_el(_POD, "android.widget.ListView", bounds=(600, 1400, 1080, 2200))]  # the More pop-up
    for n, item in enumerate(("Episodes", "Downloads", "Playback history")):
        top = 1400 + n * 160
        menu.append(_el(_POD, _LL, clickable=True, bounds=(600, top, 1080, top + 150), parent=0))
        menu.append(
            _el(_POD, _T, f"{_POD}:id/titleLabel", item, bounds=(700, top + 40, 1060, top + 110), parent=len(menu) - 1)
        )
    result = CrawlResult()
    for fp, elements in (("home", home), ("queue", queue), ("more", menu)):
        result.screens[fp] = CrawlScreen(fp, elements, platform="android")
    result.transitions += [
        Transition("home", _by_id(home, f"{_POD}:id/bottom_navigation_queue"), "queue"),
        Transition("home", _by_id(home, f"{_POD}:id/bottom_navigation_more"), "more"),
    ]
    return result


def _identity(fm, page):
    page = fm.page(page)
    assert page.identity, f"{page.name} has no identity"
    return page.element(page.identity).selector


def test_home_is_proven_by_its_title_not_by_its_empty_state():
    # AP-2: Home's identity was welcomeContainer; with one subscription it is gone and every
    # "Given I am on the Home screen" failed.
    _, fm = _model(_pod(), _POD)
    identity = _identity(fm, "Home")
    assert "welcomeContainer" not in identity.value
    assert resolve(identity, _pod_home(subscribed=True), "android")


def test_a_page_proven_by_a_text_is_proven_by_that_text_on_its_own_control():
    # AP-1: the More menu's identity was the bare text "Episodes" — Home's button with a subscription.
    _, fm = _model(_pod(), _POD)
    identity = _identity(fm, "Episodes")
    assert identity.strategy is not SelectorStrategy.TEXT and "titleLabel" in identity.value
    assert not any(f.strategy is SelectorStrategy.TEXT for f in identity.fallbacks)
    for tier in (identity, *identity.fallbacks):
        assert not resolve(tier, _pod_home(subscribed=True), "android"), tier.value


# --- Now in Android: Compose, a top app bar, an empty Saved, a topic list ------------------------


def _news_screen(title, body, nav=True):
    """A Compose screen: a top app bar holding its title and Search, ``body``, the bottom nav."""
    e = [
        _el(_NEWS, _V, bounds=(0, 0, 1080, 2400)),
        _el(_NEWS, _V, "niaTopAppBar", bounds=(0, 60, 1080, 200), parent=0),
        _el(_NEWS, _T, text=title, bounds=(300, 90, 780, 170), parent=1),
        _el(_NEWS, _V, desc="Search", clickable=True, bounds=(20, 90, 120, 170), parent=1),
    ]
    base = len(e)
    for b in body:
        b.parent = 0 if b.parent < 0 else b.parent + base
        e.append(b)
    for n, item in enumerate(("For you", "Saved", "Interests") if nav else ()):
        e.append(_el(_NEWS, _V, clickable=True, bounds=(360 * n, 2200, 360 * n + 360, 2400), parent=0))
        e.append(_el(_NEWS, _T, text=item, bounds=(360 * n + 80, 2320, 360 * n + 280, 2380), parent=len(e) - 1))
    return e


def _news() -> CrawlResult:
    for_you = _news_screen("Now in Android", [_el(_NEWS, _V, "forYou:feed", bounds=(0, 200, 1080, 2200))])
    saved = _news_screen(
        "Saved",
        [
            _el(_NEWS, _V, "bookmarks:empty", bounds=(0, 600, 1080, 1200)),
            _el(_NEWS, _T, text="No saved updates", bounds=(40, 650, 1040, 750), parent=0),
        ],
    )
    interests = _news_screen("Interests", [_el(_NEWS, _V, "interests:topics", bounds=(0, 200, 1080, 2200))])
    field = _el(_NEWS, "android.widget.EditText", "searchTextField", clickable=True, bounds=(0, 200, 1080, 320))
    search = _news_screen("Search", [field], nav=False)
    result = CrawlResult()
    for fp, elements in (("foryou", for_you), ("saved", saved), ("interests", interests), ("search", search)):
        result.screens[fp] = CrawlScreen(fp, elements, platform="android")

    def tab(elements, label):
        return next(elements[i - 1] for i, e in enumerate(elements) if e.text == label and e.bounds[1] >= 2200)

    result.transitions += [
        Transition("foryou", tab(for_you, "Saved"), "saved"),
        Transition("foryou", tab(for_you, "Interests"), "interests"),
        Transition("saved", saved[3], "search"),
    ]
    return result


def test_saved_and_interests_are_proven_by_their_titles_not_by_what_they_hold():
    # NIA-6: Saved was proven by its empty state, Interests by its topic list.
    _, fm = _model(_news(), _NEWS)
    for page in ("Saved", "Interests"):
        identity = _identity(fm, page)
        assert "niaTopAppBar" in identity.value and page in identity.value, identity.value


# --- Python kits: no deprecated locator strategy --------------------------------------------------


def test_python_kits_locate_text_by_xpath_not_the_deprecated_uiautomator():
    # PY-KIT-DEPRECATED-UIAUTOMATOR / NIA-8
    assert by_value(Selector(SelectorStrategy.TEXT, 'Say "hi"'), "android") == (
        """(AppiumBy.XPATH, "//*[@text='Say \\"hi\\"']")"""
    )
    _, fm = _model(_pod(), _POD)
    pages = "\n".join(render_python(fm).values())
    assert "ANDROID_UIAUTOMATOR" not in pages and "UiSelector" not in pages


@pytest.mark.parametrize("target", ["python_pytest", "python_pytest_bdd"])
def test_a_flat_python_scroll_to_text_uses_no_deprecated_uiautomator(target):
    # The flat kits scrolled to a text through UiScrollable, another ANDROID_UIAUTOMATOR call.
    model = TestModel(
        name="ScrollFlow",
        app_package=_BANK,
        platform=Platform.ANDROID,
        cases=[
            TestCase(
                name="scroll", steps=[Step(ActionType.SCROLL_TO, selector=Selector(SelectorStrategy.TEXT, 'Say "hi"'))]
            )
        ],
    )
    files = get_emitter(target).emit(model)
    source = "\n".join(files.values())
    assert "ANDROID_UIAUTOMATOR" not in source and "UiScrollable" not in source
    assert "contains(@text, " in source and "_scroll_down(driver)" in source
    for name, text in files.items():
        if name.endswith(".py"):
            compile(text, name, "exec")


# --- the scroll is tried within the wait --------------------------------------------------------


_FIND = {  # target: (renderer, base page file, find method, its scroll call, its timeout catch)
    "csharp": (
        render_csharp,
        "Pages/BasePage.cs",
        "IWebElement Find(string name)",
        "ScrollDown();",
        "catch (WebDriverTimeoutException)",
    ),
    "java": (
        render_java,
        "src/test/java/mobiscout/pages/BasePage.java",
        "WebElement find(String name)",
        "scrollDown();",
        "catch (TimeoutException",
    ),
    "kotlin": (
        render_kotlin,
        "src/test/kotlin/mobiscout/pages/BasePage.kt",
        "fun find(name: String)",
        "scrollDown()",
        "TimeoutException)",
    ),
    "js": (render_js, "test/pageobjects/base.page.js", "async _find(name)", "this._scrollDown()", "} catch"),
}


@pytest.mark.parametrize("target", sorted(_FIND))
def test_find_scrolls_within_its_wait_not_after_it(target):
    # The C# kit waited the full 10 s for a below-the-fold element before its first scroll; the
    # other page-object kits did the same.
    render, path, method, scroll, catch = _FIND[target]
    _, fm = _model(_bank(), _BANK)
    source = render(fm)[path]
    start = source.index(method)
    assert source.index(scroll, start) < source.index(catch, start), source[start : start + 1500]


def test_python_find_reaches_a_below_the_fold_element_well_before_its_timeout(tmp_path):
    _, fm = _model(_bank(), _BANK)
    (tmp_path / "base_page.py").write_text(render_python(fm)["pages/base_page.py"], encoding="utf-8")
    spec = importlib.util.spec_from_file_location("gate_base_page", tmp_path / "base_page.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["gate_base_page"] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop("gate_base_page", None)

    class _Driver:
        """A screen whose element shows only once it has been scrolled to."""

        scrolls = 0

        def find_element(self, by, value):
            if self.scrolls:
                return "the element"
            raise NoSuchElementException(value)

        def execute_script(self, script, args=None):
            self.scrolls += 1

        def get_window_size(self):
            return {"width": 1080, "height": 2400}

    class _Page(module.BasePage):
        SCREEN, TIMEOUT, LOCATORS = "Test", 6, {"below": [("id", "below")]}

    driver = _Driver()
    started = time.monotonic()
    assert _Page(driver)._find("below") == "the element"
    assert driver.scrolls >= 1 and time.monotonic() - started < 4, "the scroll waited out the whole timeout"

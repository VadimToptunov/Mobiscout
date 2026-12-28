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

import ast
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from xml.sax.saxutils import escape

import pytest
from appium.webdriver.common.appiumby import AppiumBy
from selenium.common.exceptions import NoSuchElementException

from framework.codegen import get_emitter
from framework.codegen.bdd_model import build_bdd_model, render_feature
from framework.codegen.emitters._python_common import by_value
from framework.codegen.framework_csharp import render_csharp
from framework.codegen.framework_java import render_java
from framework.codegen.framework_js import render_js
from framework.codegen.framework_kotlin import render_kotlin
from framework.codegen.framework_model import ElementDef, build_framework_model, doc_label, readable_label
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
_B = "android.widget.Button"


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


def _bank_with_card() -> CrawlResult:
    """``_bank`` plus Card in two states — the freeze toggle flips it to frozen and back — reached
    from Portfolio."""
    result = _bank()
    card = _bank_screen("card", "Card", [("card.freezeToggle", "Freeze card", True), ("card.status", "Active", False)])
    frozen = _bank_screen(
        "card", "Card", [("card.freezeToggle", "Freeze card", True), ("card.status", "Frozen", False)]
    )
    portfolio = result.screens["portfolio"].elements
    portfolio.append(_el(_BANK, _V, "portfolio.cardLink", clickable=True, bounds=(40, 1500, 1040, 1600), parent=0))
    result.screens["card"] = CrawlScreen("card", card, platform="android")
    result.screens["frozen"] = CrawlScreen("frozen", frozen, platform="android")
    result.transitions += [
        Transition("portfolio", portfolio[-1], "card"),
        Transition("card", _by_id(card, "card.freezeToggle"), "frozen"),
        Transition("frozen", _by_id(frozen, "card.freezeToggle"), "card"),
    ]
    return result


def test_coverage_counts_a_page_tested_only_once_a_test_reaches_every_state_of_it():
    # Review of #700: a call anywhere on Card booked both its states, so the frozen card, which no
    # test froze, vanished from the report and it claimed 4/4 screens tested (100%).
    result = _bank_with_card()
    model, fm = _model(result, _BANK)
    graph = build_graph(result, _BANK)
    rows = {s.name: s for s in build_coverage(result, graph, model, fm).screens}
    assert rows["Card"].tested and rows["Card"].states == 2  # a journey taps the toggle: both states reached

    def freezes(scenario):
        return any(c.page == "Card" and c.op == "tap" and c.element == "card_freeze_toggle" for c in scenario.calls)

    fm.scenarios = [sc for sc in fm.scenarios if not freezes(sc)]
    report = build_coverage(result, graph, model, fm)
    rows = {s.name: s for s in report.screens}
    assert not rows["Card"].tested and rows["Card"].untested_states == 1, rows["Card"]
    assert rows["Markets"].tested  # its second state is still tapped into ("after tapping stocks segment")
    markdown = report.to_markdown()
    assert "Screens: **3/4** screens tested" in markdown, markdown
    assert "- Card (depth 3, 4 interactive; 1 of 2 states untested)" in markdown, markdown
    assert rows["Card"].to_dict()["states"] == 2 and rows["Card"].to_dict()["untested_states"] == 1


def _ios(cls, name="", label="", value="", clickable=False, bounds=(0, 0, 0, 0), parent=-1):
    return _el("", f"XCUIElementType{cls}", name, value, label, clickable, bounds, parent)


def _ios_tab_screen(title, body):
    """A SwiftUI tab screen: its navigation bar and title, ``body``, a TabBar of Home/Markets/Card
    (the selected tab's value "1")."""
    e = [
        _ios("Window", bounds=(0, 0, 390, 844)),
        _ios("NavigationBar", title, bounds=(0, 50, 390, 100), parent=0),
        _ios("StaticText", title, title, title, bounds=(150, 60, 240, 90), parent=1),
    ]
    base = len(e)
    for b in body:
        b.parent = 0 if b.parent < 0 else b.parent + base
        e.append(b)
    e.append(_ios("TabBar", "Tab Bar", bounds=(0, 760, 390, 844), parent=0))
    bar = len(e) - 1
    for n, tab in enumerate(("Home", "Markets", "Card")):
        e.append(_ios("Button", tab, tab, "1" if tab == title else "", True, (130 * n, 760, 130 * n + 130, 844), bar))
    return e


def test_a_tab_is_one_tab_on_every_page_whatever_locator_tells_it_apart():
    # Review of #700 (chaosbank-ios): Home's Card tab is located by name and type, beside a "Card"
    # quick action, and by its accessibility id elsewhere — so Markets' tap_card() returned self.
    quick = _ios("Button", "home.quickAction.card", "Card", "", True, (20, 300, 120, 360))
    home = _ios_tab_screen("Home", [quick, _ios("StaticText", "Card", "Card", "Card", False, (30, 310, 110, 350), 0)])
    markets = _ios_tab_screen("Markets", [_ios("Other", "markets.root", bounds=(0, 100, 390, 760))])
    card = _ios_tab_screen("Card", [_ios("Other", "card.root", bounds=(0, 100, 390, 760))])
    result = CrawlResult()
    for fp, elements in (("home", home), ("markets", markets), ("card", card)):
        result.screens[fp] = CrawlScreen(fp, elements, platform="ios")

    def tab(elements, name):
        return next(e for e in elements if e.class_name.endswith("Button") and e.resource_id == name)

    result.transitions += [
        Transition("home", tab(home, "Card"), "card"),
        Transition("home", tab(home, "Markets"), "markets"),
    ]
    _, fm = _model(result, "")
    home_tab = next(e for e in fm.page("Home").elements if e.tab and e.label == "Card")
    markets_tab = next(e for e in fm.page("Markets").elements if e.tab and e.label == "Card")
    assert home_tab.selector.value != markets_tab.selector.value  # the locators differ...
    assert markets_tab.navigates_to == "Card"  # ...the tab is the same
    assert not fm.page("Home").element("card").navigates_to  # the quick action is no tab


def test_a_bottom_bar_with_no_ids_is_a_tab_bar():
    # Review of #700 (nowinandroid): Compose NavigationBar items carry no tabBar/bottom_nav id, so
    # Saved's never-tapped Interests tab returned SavedPage.
    _, fm = _model(_news(), _NEWS)
    saved = fm.page("Saved")
    interests = next(e for e in saved.elements if e.tab and e.selector.value == "Interests")
    assert interests.navigates_to == "Interests"
    assert not any(e.tab for e in fm.page("Search").elements)  # no bar there: a lone field is no tab


def test_a_tab_the_crawl_never_tapped_opens_the_page_titled_as_it():
    # Review of #700 (antennapod): Home was never tapped, so every other tab page's tap_home()
    # returned itself.
    _, fm = _model(_pod(), _POD)
    home_tab = next(e for e in fm.page("Queue").elements if e.tab and e.label == "Home")
    assert home_tab.navigates_to == "Home"
    queue = render_python(fm)["pages/queue_page.py"]
    method = queue[queue.index(f"def tap_{home_tab.key}(") :].split("\n    def ", 1)[0]
    assert "return HomePage(self.driver)" in method, method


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


def _welcome() -> CrawlResult:
    """A login-gated app's Welcome screen (``welcome.*``) and the sign-in screen it opens."""
    welcome = [
        _el(_BANK, _V, "welcome.root", bounds=(0, 0, 1080, 2400)),
        _el(_BANK, _T, "welcome.title", "Your money, simplified", bounds=(40, 300, 1040, 400), parent=0),
        _el(_BANK, _B, "welcome.signIn", "Sign in", clickable=True, bounds=(40, 1800, 1040, 1900), parent=0),
        _el(
            _BANK,
            _B,
            "welcome.createAccount",
            "Create account",
            clickable=True,
            bounds=(40, 1950, 1040, 2050),
            parent=0,
        ),
    ]
    sign_in = [
        _el(_BANK, _V, "signIn.root", bounds=(0, 0, 1080, 2400)),
        _el(_BANK, _T, "signIn.title", "Sign in to continue", bounds=(40, 300, 1040, 400), parent=0),
    ]
    result = CrawlResult()
    result.screens["welcome"] = CrawlScreen("welcome", welcome, platform="android")
    result.screens["signin"] = CrawlScreen("signin", sign_in, platform="android")
    result.transitions.append(Transition("welcome", welcome[2], "signin"))
    return result


def test_a_welcome_screen_is_no_empty_state_and_its_controls_are_checked():
    # Review of #700: any id starting "welcome"/"empty"/"placeholder" made its element an empty
    # state's, so a gated app's Welcome screen asserted none of the controls its test names.
    _, fm = _model(_welcome(), _BANK)
    assert not any(e.transient for e in fm.page("Welcome").elements)
    tests = render_python(fm)["tests/test_welcome.py"]
    assert "has_sign_in()" in tests and "has_create_account()" in tests, tests


def test_an_empty_state_is_named_by_its_own_id_and_is_never_a_control():
    def page_of(body):
        result = CrawlResult()
        result.screens["s"] = CrawlScreen("s", _pod_screen("Cart", body), platform="android")
        return _model(result, _POD)[1].pages[0]

    host = _el(_POD, "android.widget.FrameLayout", f"{_POD}:id/fragment_placeholder", bounds=(0, 200, 1080, 2200))
    total = _el(_POD, _T, f"{_POD}:id/total", "Total", bounds=(40, 600, 1040, 700), parent=0)
    assert not any(e.transient for e in page_of([host, total]).elements)  # a fragment's host holds the screen
    empty_cart = _el(_POD, _B, f"{_POD}:id/emptyCart", "Empty cart", clickable=True, bounds=(40, 600, 1040, 700))
    assert not any(e.transient for e in page_of([empty_cart]).elements)  # an action, not a state
    panel = _el(_POD, _LL, f"{_POD}:id/emptyView", bounds=(0, 600, 1080, 1200))
    hint = _el(_POD, _T, text="Your cart is empty", bounds=(40, 650, 1040, 750), parent=0)
    page = page_of([panel, hint])
    assert {e.label for e in page.elements if e.transient} >= {"Your cart is empty"}


def test_a_text_showing_data_is_named_by_its_id_in_steps_and_docs():
    # Review of #700 (antennapod): "And I see 0 episodes • 0 minutes left" and "Whether 0 episodes •
    # 0 minutes left is shown." — false once the queue holds an episode, while the check (by id) passes.
    info = _el(_POD, _T, f"{_POD}:id/info_bar", "0 episodes • 0 minutes left")
    el = ElementDef("info_bar", Selector(SelectorStrategy.ID, info.resource_id), "text", info.text, sources=[info])
    assert readable_label(el) == "info bar" and doc_label(el) == "info bar"
    title = _el(_POD, _T, text="Queue")
    named = ElementDef("queue", Selector(SelectorStrategy.TEXT, "Queue"), "text", "Queue", sources=[title])
    assert readable_label(named) == "Queue" and doc_label(named) == "Queue"  # a name stays as shown
    no_id = _el(_POD, _T, text="3 new")  # a value with no id to name it by: what it shows is all there is
    bare = ElementDef("three_new", Selector(SelectorStrategy.TEXT, "3 new"), "text", "3 new", sources=[no_id])
    assert doc_label(bare) == "3 new"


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
    assert "contains(@text, " in source and "_scroll_into_view(driver, " in source
    for name, text in files.items():
        if name.endswith(".py"):
            compile(text, name, "exec")


def _flat_scroll_helpers(target):
    """The flat kit's scroll-to helpers (and the BDD steps' XPath quoting), lifted out of the
    generated module and run on their own — the module imports pytest-bdd and Appium fixtures."""
    model = TestModel(
        name="ScrollFlow",
        app_package=_BANK,
        platform=Platform.ANDROID,
        cases=[
            TestCase(name="scroll", steps=[Step(ActionType.SCROLL_TO, selector=Selector(SelectorStrategy.TEXT, "x"))])
        ],
    )
    source = next(
        v for k, v in get_emitter(target).emit(model).items() if k.endswith(".py") and "_scroll_into_view" in v
    )
    wanted = {"_SCROLL_SEARCH_SWIPES", "_scroll_gesture", "_scroll_into_view", "_xpath_literal"}
    nodes = [
        n
        for n in ast.parse(source).body
        if getattr(n, "name", None) in wanted
        or (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) in wanted)
    ]
    namespace = {"AppiumBy": AppiumBy, "NoSuchElementException": NoSuchElementException}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), target, "exec"), namespace)
    return namespace


class _LongList:
    """A driver on a scrollable list ``rows`` swipes long, scrolled ``at`` swipes down, whose row
    ``target`` shows only while the list is scrolled to it."""

    def __init__(self, rows, target, at):
        self.rows, self.target, self.at, self.gestures = rows, target, at, []

    def find_elements(self, by, value):
        if value == '//*[@scrollable="true"]':
            return [SimpleNamespace(id="list-1")]
        return ["the row"] if self.at == self.target else []

    def find_element(self, by, value):
        if not self.find_elements(by, value):
            raise NoSuchElementException(value)
        return "the row"

    def execute_script(self, script, args):
        assert script == "mobile: scrollGesture"
        self.gestures.append(args)
        self.at = max(0, self.at - 1) if args["direction"] == "up" else min(self.rows, self.at + 1)
        return 0 < self.at < self.rows  # the driver's answer: can it scroll further?


@pytest.mark.parametrize("target", ["python_pytest", "python_pytest_bdd"])
def test_a_flat_python_scroll_to_searches_the_whole_list_as_uiscrollable_did(target):
    # UiScrollable.scrollIntoView went back to the list's top and swiped down up to 30 times; its
    # first replacement swiped 4 times from wherever it was, across the window's middle, not the list.
    helpers = _flat_scroll_helpers(target)
    driver = _LongList(rows=25, target=20, at=3)
    helpers["_scroll_into_view"](driver, "//*[contains(@text, 'Row 20')]")
    assert driver.at == 20
    assert all(g["elementId"] == "list-1" for g in driver.gestures), driver.gestures[0]
    assert [g["direction"] for g in driver.gestures[:4]] == ["up"] * 3 + ["down"]  # back to the top first
    with pytest.raises(NoSuchElementException):  # a row that is not there: down to the end, then it fails
        helpers["_scroll_into_view"](_LongList(rows=25, target=99, at=0), "//*[@text='gone']")


def test_the_bdd_scroll_to_quotes_any_text_into_a_valid_xpath():
    etree = pytest.importorskip("lxml.etree")  # the codegen CI job installs the package without its lxml extra
    xpath_literal = _flat_scroll_helpers("python_pytest_bdd")["_xpath_literal"]
    shown = {"a": 'Say "hi"', "b": "It's", "c": 'It\'s "hi"'}
    root = etree.fromstring(
        "<r>" + "".join(f'<n id="{k}">{escape(v, {chr(34): "&quot;"})}</n>' for k, v in shown.items()) + "</r>"
    )
    for key, text in shown.items():
        assert root.xpath(f"//n[. = {xpath_literal(text)}]/@id") == [key], text


# --- the scroll is tried within the wait --------------------------------------------------------


_FIND = {  # target: (renderer, base page file, find method, its scroll down / back up calls, its timeout catch)
    "csharp": (
        render_csharp,
        "Pages/BasePage.cs",
        "IWebElement Find(string name)",
        ('Scroll("down");', 'Scroll("up");'),
        "catch (WebDriverTimeoutException)",
    ),
    "java": (
        render_java,
        "src/test/java/mobiscout/pages/BasePage.java",
        "WebElement find(String name)",
        ('scroll("down");', 'scroll("up");'),
        "catch (TimeoutException",
    ),
    "kotlin": (
        render_kotlin,
        "src/test/kotlin/mobiscout/pages/BasePage.kt",
        "fun find(name: String)",
        ('scroll("down")', 'scroll("up")'),
        "TimeoutException)",
    ),
    "js": (
        render_js,
        "test/pageobjects/base.page.js",
        "async _find(name)",
        ("this._scroll('down')", "this._scroll('up')"),
        "} catch {",  # the wait's own catch, not the busy-tree one inside it
    ),
}


@pytest.mark.parametrize("target", sorted(_FIND))
def test_find_scrolls_within_its_wait_not_after_it(target):
    # The C# kit waited the full 10 s for a below-the-fold element before its first scroll; the
    # other page-object kits did the same. Each scrolls inside the wait, then back up (see the
    # Python and JS tests, which run it).
    render, path, method, (down, up), catch = _FIND[target]
    _, fm = _model(_bank(), _BANK)
    source = render(fm)[path]
    start = source.index(method)
    find = source[start : source.index(catch, start)]
    assert down in find and up in find and find.index(down) < find.index(up), find


def _python_base_page(tmp_path):
    """The Python kit's BasePage class, rendered and imported."""
    _, fm = _model(_bank(), _BANK)
    (tmp_path / "base_page.py").write_text(render_python(fm)["pages/base_page.py"], encoding="utf-8")
    spec = importlib.util.spec_from_file_location("gate_base_page", tmp_path / "base_page.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["gate_base_page"] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop("gate_base_page", None)
    return module.BasePage


def test_python_find_reaches_a_below_the_fold_element_well_before_its_timeout(tmp_path):
    base_page = _python_base_page(tmp_path)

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

    class _Page(base_page):
        SCREEN, TIMEOUT, LOCATORS = "Test", 6, {"below": [("id", "below")]}

    driver = _Driver()
    started = time.monotonic()
    assert _Page(driver)._find("below") == "the element"
    assert driver.scrolls >= 1 and time.monotonic() - started < 4, "the scroll waited out the whole timeout"


class _LateTop:
    """A screen whose top element renders ``late`` seconds after the wait began (a cold start, a
    feed still loading) and is on screen only while the screen is scrolled to its top."""

    def __init__(self, late):
        self.ready_at, self.offset, self.gestures = time.monotonic() + late, 0, []

    def find_element(self, by, value):
        if time.monotonic() >= self.ready_at and self.offset == 0:
            return "the title"
        raise NoSuchElementException(value)

    def execute_script(self, script, args=None):
        self.gestures.append(args["direction"])
        self.offset = max(0, self.offset + (1 if args["direction"] == "down" else -1))

    def get_window_size(self):
        return {"width": 1080, "height": 2400}


def test_python_find_scrolls_back_up_for_a_top_element_that_renders_late(tmp_path):
    # The scrolls start SCROLL_AFTER into the wait, loaded or not: a title that renders after them
    # was scrolled away and never found. Not below the fold either, the wait scrolls back up.
    class _Page(_python_base_page(tmp_path)):
        SCREEN, TIMEOUT, POLL, SCROLL_AFTER, LOCATORS = "Test", 3, 0.05, 0.2, {"title": [("id", "title")]}

    driver = _LateTop(late=0.8)
    assert _Page(driver)._find("title") == "the title"
    assert driver.gestures == ["down"] * 4 + ["up"] * 4, driver.gestures


_JS_HARNESS = """
import BasePage from './base.page.mjs';

const readyAt = Date.now() + 500; // the title renders half a second in, on the screen's top only
let offset = 0;
const gestures = [];
globalThis.$ = async () => ({ isExisting: async () => Date.now() >= readyAt && offset === 0 });
globalThis.driver = {
    async execute(script, args) {
        gestures.push(args.direction);
        offset = Math.max(0, offset + (args.direction === 'down' ? 1 : -1));
    },
    async getWindowSize() {
        return { width: 1080, height: 2400 };
    },
    async waitUntil(condition, { timeout, interval }) {
        const end = Date.now() + timeout;
        while (Date.now() < end) {
            if (await condition()) return true;
            await new Promise((resolve) => setTimeout(resolve, interval));
        }
        throw new Error('timeout');
    },
};

class Page extends BasePage {
    constructor() {
        super({ screen: 'Test', identity: 'title', locators: { title: ['~title'] } });
    }
}

const found = await new Page()._find('title');
console.log(JSON.stringify({ found: found !== null, gestures }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js to run the JS kit's BasePage")
def test_js_find_scrolls_down_within_its_wait_and_back_up_for_a_late_top_element(tmp_path):
    _, fm = _model(_bank(), _BANK)
    source = render_js(fm)["test/pageobjects/base.page.js"]
    for const, value in (("TIMEOUT", 3000), ("POLL", 20), ("SCROLL_AFTER", 100)):  # a fast clock, same logic
        source, n = re.subn(rf"^const {const} = \d+;", f"const {const} = {value};", source, flags=re.M)
        assert n == 1, const
    (tmp_path / "base.page.mjs").write_text(source, encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(_JS_HARNESS, encoding="utf-8")
    run = subprocess.run(["node", "harness.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    outcome = json.loads(run.stdout)
    assert outcome == {"found": True, "gestures": ["down"] * 4 + ["up"] * 4}, outcome

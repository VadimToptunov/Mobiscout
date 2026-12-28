"""Interaction breadth: what the crawl does besides tapping what reports itself clickable.

Regression tests for the 2026-12-27 live gates, each on a minimal synthetic app modelled on the
gate's dumps (no corpus file, no app code):

* WND-1  a pager / onboarding only a swipe advances is swiped (Flutter, Android Views, iOS).
* WND-4  a scroll that opens another screen is that screen's way in, not more of this one.
* NIA-1  a disabled control is never tapped; checkable rows go first, and what they enable next.
* AP-5   the rows of a ListPopupWindow / overflow menu (clickable="false") are tapped.
* AP-7   "loading" inside "downloading" is no loading screen.
* NNW-6  the iOS software keyboard's keys are not controls of the screen.
* NNW-3  a paywall word inside article text is no paywall.
"""

from typing import Dict, List, Tuple

import pytest

from framework.crawler.app_crawler import AppCrawler, parse_screen
from framework.crawler.coverage_report import with_untried_interactions
from framework.crawler.graph import _classify_screen, build_graph, navigation_steps
from framework.crawler.models import CrawlElement, CrawlScreen
from framework.crawler.obstacles import terminal_obstacle

APP = "com.example.app"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _node(cls, bounds, text="", desc="", rid="", children="", **flags):
    """One uiautomator node of the app; ``flags`` are boolean attributes (clickable=True, …)."""
    x1, y1, x2, y2 = bounds
    attrs = "".join(f' {k}="{"true" if v else "false"}"' for k, v in flags.items())
    return (
        f'<node class="{cls}" package="{APP}" text="{text}" content-desc="{desc}" resource-id="{rid}"'
        f'{attrs} bounds="[{x1},{y1}][{x2},{y2}]">{children}</node>'
    )


def _android(*nodes):
    return (
        '<hierarchy rotation="0">'
        + _node("android.widget.FrameLayout", (0, 0, 1080, 2220), children="".join(nodes))
        + "</hierarchy>"
    )


def _ios(*windows):
    return (
        '<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" name="App" label="App" '
        'x="0" y="0" width="402" height="874" visible="true">'
        + "".join(windows)
        + "</XCUIElementTypeApplication></AppiumAUT>"
    )


def _x(kind, x, y, w, h, name="", label="", value="", children="", enabled=True):
    """One XCUITest node."""
    return (
        f'<XCUIElementType{kind} type="XCUIElementType{kind}" name="{name}" label="{label}" value="{value}" '
        f'x="{x}" y="{y}" width="{w}" height="{h}" enabled="{"true" if enabled else "false"}" visible="true">'
        f"{children}</XCUIElementType{kind}>"
    )


def _inside(bounds, x, y):
    x1, y1, x2, y2 = bounds
    return x1 <= x <= x2 and y1 <= y <= y2


class _App:
    """A fake device: the current state's page source, and per-state taps (by region), swipes
    (by direction) and Back. Everything the crawl does is logged."""

    START = ""
    SCREENS: Dict[str, str] = {}
    TAPS: Dict[str, List[Tuple[Tuple[int, int, int, int], str]]] = {}
    SWIPES: Dict[Tuple[str, str], str] = {}
    BACK: Dict[str, str] = {}

    def __init__(self):
        self.cur = self.START
        self.log: List[tuple] = []

    def page_source(self):
        return self.SCREENS[self.cur]

    def current_package(self):
        return APP

    def type_text(self, text):
        pass

    def tap(self, x, y):
        self.log.append(("tap", self.cur, x, y))
        for region, dst in self.TAPS.get(self.cur, []):
            if _inside(region, x, y):
                self.cur = dst
                return

    def scroll(self, direction="down"):
        self.log.append(("scroll", self.cur, direction))
        self.cur = self.SWIPES.get((self.cur, direction), self.cur)

    def back(self):
        self.log.append(("back", self.cur))
        self.cur = self.BACK.get(self.cur, self.cur)


def _fp(xml):
    return parse_screen(xml).fingerprint


def _edges(result, kind=None):
    """(from, control label, to) for each recorded transition (of ``kind``, when given)."""
    return [(t.src, t.element.label, t.dst) for t in result.transitions if kind is None or t.kind == kind]


# ---- WND-1: a pager only a swipe advances ------------------------------------------------------


def _flutter_page(n, title):
    """Wonderous' onboarding: a full-screen SeekBar, "page n of 3." and a hint that does nothing."""
    last = n == 3
    return _android(
        _node("android.widget.SeekBar", (0, 66, 1080, 2154), desc=title, scrollable=True),
        _node("android.view.View", (0, 266, 1080, 613), desc="Wonderous"),
        _node("android.view.View", (0, 1637, 1080, 1719), desc=f"page {n} of 3."),
        (
            _node("android.widget.Button", (860, 1934, 992, 2066), desc="Enter the app", clickable=True)
            if last
            else _node("android.view.View", (339, 2003, 741, 2066), desc="Swipe left to continue", clickable=True)
        ),
    )


class _FlutterOnboarding(_App):
    START = "p1"
    SCREENS = {
        "p1": _flutter_page(1, "Journey to the past"),
        "p2": _flutter_page(2, "Explore places"),
        "p3": _flutter_page(3, "Discover artifacts"),
        "home": _android(
            _node("android.widget.Button", (44, 88, 176, 220), desc="Open main menu", clickable=True),
            _node("android.view.View", (0, 400, 1080, 600), desc="The Great Wall"),
        ),
        "menu": _android(
            _node("android.view.View", (0, 100, 1080, 200), desc="Timeline"),
            _node("android.widget.Button", (44, 88, 176, 220), desc="Close menu", clickable=True),
        ),
    }
    TAPS = {"p3": [((860, 1934, 992, 2066), "home")], "home": [((44, 88, 176, 220), "menu")]}
    SWIPES = {("p1", "right"): "p2", ("p2", "right"): "p3", ("p2", "left"): "p1", ("p3", "left"): "p2"}
    BACK = {"menu": "home"}


def test_wnd1_a_swipe_only_onboarding_is_swiped_through_to_the_app():
    app = _FlutterOnboarding()
    result = AppCrawler(app, APP, max_steps=80, max_depth=10).crawl()
    screens = _FlutterOnboarding.SCREENS
    assert _fp(screens["home"]) in result.screens and _fp(screens["menu"]) in result.screens
    swipes = _edges(result, "swipe")
    assert (_fp(screens["p1"]), "page 1 of 3.", _fp(screens["p2"])) in swipes
    assert (_fp(screens["p2"]), "page 2 of 3.", _fp(screens["p3"])) in swipes
    assert ("scroll", "p1", "right") in app.log


def test_wnd1_a_swiped_pager_is_no_gap_and_no_test_claims_a_tap_through_it():
    result = AppCrawler(_FlutterOnboarding(), APP, max_steps=80, max_depth=10).crawl()
    ledger = with_untried_interactions(result, APP)
    swiped = {_fp(_FlutterOnboarding.SCREENS[p]) for p in ("p1", "p2")}
    assert not [g for g in ledger.not_explored if g.reason == "swipe_only" and swiped & set(g.where)]
    # A swipe is no tap: no graph edge, and no generated path reaches page 2 by "tapping" the pager.
    p2 = _fp(_FlutterOnboarding.SCREENS["p2"])
    graph = build_graph(result, APP)
    ids = {fp: i + 1 for i, fp in enumerate(result.screens)}
    assert not [e for e in graph.edges if e.dst == ids[p2] and e.src != e.dst]
    assert p2 not in navigation_steps(result, APP, graph=graph)


def _viewpager_page(title, cta):
    return _android(
        _node(
            "androidx.viewpager.widget.ViewPager",
            (0, 200, 1080, 1800),
            rid=f"{APP}:id/pager",
            scrollable=True,
            children=_node("android.widget.TextView", (40, 300, 1040, 400), text=title, rid=f"{APP}:id/title")
            + _node("android.widget.Button", (340, 1500, 740, 1600), text=cta, rid=f"{APP}:id/cta", clickable=True),
        )
    )


class _ViewPagerApp(_App):
    """Android Views: a ViewPager whose pages share one layout (same fingerprint), each with its
    own call to action; page 2's leads to a guide."""

    START = "p1"
    SCREENS = {
        "p1": _viewpager_page("Welcome", "Learn more"),
        "p2": _viewpager_page("Your guide", "Open guide"),
        "learn": _android(_node("android.widget.TextView", (40, 300, 1040, 400), text="About", rid=f"{APP}:id/about")),
        "guide": _android(_node("android.widget.TextView", (40, 300, 1040, 400), text="Guide", rid=f"{APP}:id/guide")),
    }
    TAPS = {"p1": [((340, 1500, 740, 1600), "learn")], "p2": [((340, 1500, 740, 1600), "guide")]}
    SWIPES = {("p1", "right"): "p2", ("p2", "left"): "p1"}
    BACK = {"learn": "p1", "guide": "p2"}


def test_wnd1_pages_that_share_a_layout_are_turned_and_their_controls_tapped():
    screens = _ViewPagerApp.SCREENS
    assert _fp(screens["p1"]) == _fp(screens["p2"])  # one screen, two pages
    result = AppCrawler(_ViewPagerApp(), APP, max_steps=60).crawl()
    assert _fp(screens["guide"]) in result.screens
    pager = result.screens[_fp(screens["p1"])]
    assert ["swipe"] == [s.kind for s in pager.extra_states]
    assert "Open guide" in [e.text for e in pager.extra_states[0].elements]


class _IosPager(_App):
    START = "p1"
    SCREENS = {
        "p1": _ios(
            _x(
                "Window",
                0,
                0,
                402,
                874,
                children=_x("StaticText", 20, 100, 360, 40, name="intro.title", label="Welcome")
                + _x("PageIndicator", 150, 780, 100, 30, value="page 1 of 2"),
            )
        ),
        "p2": _ios(
            _x(
                "Window",
                0,
                0,
                402,
                874,
                children=_x("StaticText", 20, 100, 360, 40, name="intro.sync", label="Sync")
                + _x("Button", 120, 700, 160, 44, name="intro.start", label="Start")
                + _x("PageIndicator", 150, 780, 100, 30, value="page 2 of 2"),
            )
        ),
        "home": _ios(_x("Window", 0, 0, 402, 874, children=_x("StaticText", 20, 100, 360, 40, name="home.title"))),
    }
    TAPS = {"p2": [((120, 700, 280, 744), "home")]}
    SWIPES = {("p1", "right"): "p2", ("p2", "left"): "p1"}


def test_wnd1_an_ios_page_indicator_is_swiped():
    result = AppCrawler(_IosPager(), APP, max_steps=40).crawl()
    assert _fp(_IosPager.SCREENS["home"]) in result.screens
    assert _edges(result, "swipe")


# ---- WND-4: a scroll that navigates ------------------------------------------------------------


class _VerticalPager(_App):
    """Wonderous' home: scrolling down opens the wonder's detail. The detail's controls ('back' top
    left, 'back to wonder selection' bottom left) do not exist on home."""

    START = "home"
    SCREENS = {
        "home": _android(
            _node("android.widget.Button", (44, 88, 176, 220), desc="Open main menu", clickable=True),
            _node(
                "android.widget.SeekBar", (73, 1533, 1007, 1736), desc="the Great Wall", clickable=True, scrollable=True
            ),
            _node("android.widget.Button", (471, 1868, 609, 2088), desc="Explore details", clickable=True),
        ),
        "detail": _android(
            _node("android.view.View", (0, 300, 1080, 1900), scrollable=True),
            _node("android.view.View", (44, 44, 176, 176), desc="back", clickable=True),
            _node("android.view.View", (0, 400, 1080, 500), desc="Facts and History"),
            _node("android.widget.Button", (70, 1980, 200, 2080), desc="back to wonder selection", clickable=True),
        ),
        "menu": _android(_node("android.view.View", (0, 100, 1080, 200), desc="Timeline")),
    }
    TAPS = {
        "home": [((44, 88, 176, 220), "menu"), ((471, 1868, 609, 2088), "detail")],
        "detail": [((44, 44, 176, 176), "home"), ((70, 1980, 200, 2080), "home")],
    }
    SWIPES = {("home", "down"): "detail", ("detail", "up"): "home"}
    BACK = {"menu": "home", "detail": "home"}


def test_wnd4_a_scroll_that_opens_another_screen_is_not_more_of_this_one():
    result = AppCrawler(_VerticalPager(), APP, max_steps=60).crawl()
    home, detail = _fp(_VerticalPager.SCREENS["home"]), _fp(_VerticalPager.SCREENS["detail"])
    # No phantom self-loop: the detail's controls are never recorded as tapped on home.
    assert not [e for e in _edges(result) if e[0] == home and e[1] in ("back", "back to wonder selection")]
    assert not [s for s in result.screens[home].extra_states if any(e.content_desc == "back" for e in s.elements)]
    # The scroll is recorded as the gesture that opens the detail (a scroll, not a page turn),
    # whose controls are its own.
    assert (home, "the Great Wall", detail) in _edges(result, "scroll")
    assert not _edges(result, "swipe")
    assert (detail, "back", home) in _edges(result, "tap")


# ---- NIA-1: disabled controls, and the checkable rows that enable them -------------------------


class _CheckboxOnboarding(_App):
    """Android Views: pick a topic (CheckBox rows) and "Done" is enabled; until then it is disabled."""

    START = "pick"
    ROWS = [
        (f"{APP}:id/topic", name, (66, 598 + 187 * i, 924, 752 + 187 * i)) for i, name in enumerate(("Headlines", "UI"))
    ]
    DONE = (66, 1214, 1014, 1346)

    def __init__(self):
        super().__init__()
        self.picked: set = set()

    def page_source(self):
        if self.cur != "pick":
            return super().page_source()
        rows = "".join(
            _node("android.widget.CheckBox", b, text=n, rid=r, clickable=True, checkable=True, checked=n in self.picked)
            for r, n, b in self.ROWS
        )
        done = _node(
            "android.widget.Button",
            self.DONE,
            text="Done",
            rid=f"{APP}:id/done",
            clickable=True,
            enabled=bool(self.picked),
        )
        return _android(
            _node("android.widget.TextView", (0, 352, 1080, 410), text="What are you interested in?"), rows, done
        )

    SCREENS = {
        "feed": _android(_node("android.widget.TextView", (0, 100, 1080, 200), text="For you", rid=f"{APP}:id/feed"))
    }

    def tap(self, x, y):
        self.log.append(("tap", self.cur, x, y, bool(self.picked)))
        if self.cur != "pick":
            return
        for _rid, name, bounds in self.ROWS:
            if _inside(bounds, x, y):
                self.picked ^= {name}
        if _inside(self.DONE, x, y) and self.picked:
            self.cur = "feed"


def _done_taps(app, done=(66, 1214, 1014, 1346)):
    return [
        entry[4] for entry in app.log if entry[0] == "tap" and entry[1] == "pick" and _inside(done, entry[2], entry[3])
    ]


def test_nia1_a_disabled_done_is_never_tapped_and_a_toggle_unlocks_it():
    app = _CheckboxOnboarding()
    result = AppCrawler(app, APP, max_steps=40).crawl()
    assert _done_taps(app) == [True], "Done must be tapped once, only after a topic enabled it"
    assert _fp(_CheckboxOnboarding.SCREENS["feed"]) in result.screens
    assert not [g for g in result.not_explored if g.reason == "disabled"]


class _ComposeOnboarding(_CheckboxOnboarding):
    """Now in Android (Compose): each topic row is an anonymous clickable+checkable View whose
    caption is a child TextView; "Done" is an anonymous disabled View around its caption."""

    def page_source(self):
        if self.cur != "pick":
            return super().page_source()
        rows = "".join(
            _node(
                "android.view.View",
                b,
                clickable=True,
                checkable=True,
                checked=n in self.picked,
                children=_node("android.widget.TextView", (b[0] + 210, b[1] + 55, b[2] - 187, b[3] - 54), text=n),
            )
            for _r, n, b in self.ROWS
        )
        done = _node(
            "android.view.View",
            self.DONE,
            clickable=True,
            enabled=bool(self.picked),
            children=_node("android.widget.TextView", (495, 1255, 586, 1305), text="Done"),
        )
        # Done above the rows in tree order: with it read as enabled, it is tapped first.
        return _android(
            done,
            _node(
                "android.view.View", (0, 532, 1080, 1192), rid="forYou:topicSelection", scrollable=True, children=rows
            ),
        )


def test_nia1_a_compose_caption_carries_its_disabled_control_state():
    screen = parse_screen(_ComposeOnboarding().page_source())
    done = next(e for e in screen.elements if e.text == "Done")
    assert done.clickable and not done.enabled


def test_nia1_compose_onboarding_toggles_a_topic_before_done():
    app = _ComposeOnboarding()
    result = AppCrawler(app, APP, max_steps=40).crawl()
    assert _done_taps(app) == [True]
    assert _fp(_ComposeOnboarding.SCREENS["feed"]) in result.screens


def test_nia1_a_control_that_stays_disabled_is_a_gap():
    class _NeverEnabled(_CheckboxOnboarding):
        ROWS: list = []

    result = AppCrawler(_NeverEnabled(), APP, max_steps=20).crawl()
    assert [(g.reason, g.what) for g in result.not_explored] == [("disabled", "Done")]
    assert result.stop_reason == "explored_with_gaps"


# ---- AP-5: ListPopupWindow / overflow menu rows -------------------------------------------------


def _popup_row(i, title):
    top = 902 + 132 * i
    return _node(
        "android.widget.LinearLayout",
        (393, top, 1080, top + 132),
        children=_node("android.widget.ImageView", (437, top + 11, 547, top + 121), rid=f"{APP}:id/coverImage")
        + _node(
            "android.widget.TextView",
            (591, top + 36, 591 + 25 * len(title), top + 95),
            text=title,
            rid=f"{APP}:id/titleLabel",
        ),
    )


_MENU = ("Episodes", "Downloads", "Settings")


class _OverflowMenu(_App):
    """AntennaPod's More: a popup window holding only a ListView whose rows report clickable=false."""

    START = "home"
    SCREENS = {
        "home": _android(
            _node("android.widget.TextView", (0, 66, 1080, 242), text="Home", rid=f"{APP}:id/toolbar_title"),
            _node("android.widget.ImageButton", (926, 77, 1080, 231), desc="More", clickable=True),
        ),
        "popup": '<hierarchy rotation="0">'
        + _node(
            "android.widget.FrameLayout",
            (393, 880, 1080, 1980),
            children=_node(
                "android.widget.ListView",
                (393, 902, 1080, 1958),
                children="".join(_popup_row(i, t) for i, t in enumerate(_MENU)),
            ),
        )
        + "</hierarchy>",
        **{
            t.lower(): _android(
                _node("android.widget.TextView", (0, 66, 1080, 242), text=t, rid=f"{APP}:id/{t.lower()}_title")
            )
            for t in _MENU
        },
    }
    TAPS = {
        "home": [((926, 77, 1080, 231), "popup")],
        "popup": [((393, 902 + 132 * i, 1080, 1034 + 132 * i), t.lower()) for i, t in enumerate(_MENU)],
    }
    BACK = {"popup": "home", **{t.lower(): "home" for t in _MENU}}


def test_ap5_the_rows_of_a_popup_list_are_controls():
    screen = parse_screen(_OverflowMenu.SCREENS["popup"])
    assert sorted(e.text for e in screen.interactive()) == sorted(_MENU)


def test_ap5_the_overflow_menu_rows_are_tapped_and_their_sections_reached():
    result = AppCrawler(_OverflowMenu(), APP, max_steps=60).crawl()
    popup = _fp(_OverflowMenu.SCREENS["popup"])
    for title in _MENU:
        assert (popup, title, _fp(_OverflowMenu.SCREENS[title.lower()])) in _edges(result, "tap")


# ---- AP-7: "loading" inside "downloading" ---------------------------------------------------------


def _texts_screen(*texts):
    return CrawlScreen("s", [CrawlElement("", t, "", "android.widget.TextView", False, (0, 0, 10, 10)) for t in texts])


def test_ap7_downloading_is_no_loading_screen():
    assert _classify_screen(_texts_screen("Queue", "Add an episode by downloading it")) is None
    assert _classify_screen(_texts_screen("Loading…")) == "loading_screen"


# ---- NNW-6: the iOS software keyboard -----------------------------------------------------------


def _search_with_keyboard():
    """NetNewsWire's search: the app window, then the keyboard's own window — an input accessory
    "Done" bar the app adds above the keys, the keyboard, and the globe / dictation buttons below."""
    app_window = _x(
        "Window",
        0,
        0,
        402,
        874,
        children=_x("SearchField", 16, 511, 300, 38, name="search", value="test")
        + _x("Button", 290, 519, 21, 21, name="Clear text", label="Clear text")
        + _x("Cell", 0, 200, 402, 80, name="article.row", label="An article"),
    )
    keys = (
        _x("Key", 4, 590, 40, 54, name="q", label="q")
        + _x("Button", 4, 698, 52, 54, name="shift", label="shift")
        + _x("Button", 53, 752, 51, 54, name="emoji", label="Emoji")
        + _x("Button", 300, 752, 100, 54, name="Search", label="search")
    )
    keyboard_window = _x(
        "Window",
        0,
        0,
        402,
        874,
        children=_x(
            "Other",
            0,
            540,
            402,
            334,
            children=_x("Button", 330, 545, 60, 30, name="accessory.done", label="Done")
            + _x("Other", 0, 583, 402, 233, children=_x("Keyboard", 0, 583, 402, 233, children=keys))
            + _x("Button", 8, 805, 69, 70, name="Next keyboard", label="Next keyboard", value="Русская")
            + _x("Button", 325, 805, 69, 70, name="dictation", label="Dictate"),
        ),
    )
    return _ios(app_window, keyboard_window)


def test_nnw6_keyboard_keys_are_not_controls_of_the_screen():
    screen = parse_screen(_search_with_keyboard())
    own = {e.resource_id for e in screen.interactive() if e.package == ""}
    assert {"shift", "emoji", "Search", "Next keyboard", "dictation", "q"}.isdisjoint(own)
    assert {"Clear text", "article.row", "accessory.done", "search"} <= own


def test_nnw6_the_crawl_never_taps_a_key():
    class _Search(_App):
        START = "search"
        SCREENS = {"search": _search_with_keyboard()}

    app = _Search()
    AppCrawler(app, APP, max_steps=30).crawl()
    taps = [(entry[2], entry[3]) for entry in app.log if entry[0] == "tap"]
    assert taps and not [t for t in taps if t[1] >= 583], taps


# ---- NNW-3: paywall words in content ------------------------------------------------------------


_ARTICLES = (
    "Working on yet another blog post about AI and what the data centres draw, 50-300 kWh per month",
    "When feedland exports a subscription list, the feeds you subscribed to come along",
)


def _feed_screen(*rows):
    return _ios(
        _x(
            "Window",
            0,
            0,
            402,
            874,
            children=_x("StaticText", 16, 70, 200, 40, name="Today", label="Today")
            + "".join(_x("Cell", 0, 140 + 120 * i, 402, 110, name=f"row{i}", label=r) for i, r in enumerate(rows)),
        )
    )


def test_nnw3_paywall_words_in_article_text_are_no_paywall():
    assert terminal_obstacle(parse_screen(_feed_screen(*_ARTICLES))) is None
    # A real paywall still is one.
    assert terminal_obstacle(parse_screen(_feed_screen("Start free trial", "$4.99 per month"))) == "paywall"


def test_nnw3_a_feed_mentioning_subscriptions_is_explored_not_walled():
    class _Reader(_App):
        START = "feeds"
        SCREENS = {
            "feeds": _ios(
                _x(
                    "Window",
                    0,
                    0,
                    402,
                    874,
                    children=_x("Cell", 0, 140, 402, 60, name="feed.today", label="Today 14 unread"),
                )
            ),
            "today": _feed_screen(*_ARTICLES),
            "article": _ios(
                _x("Window", 0, 0, 402, 874, children=_x("StaticText", 16, 70, 300, 40, name="article.title"))
            ),
        }
        TAPS = {"feeds": [((0, 140, 402, 200), "today")], "today": [((0, 140, 402, 250), "article")]}
        BACK = {"today": "feeds", "article": "today"}

    result = AppCrawler(_Reader(), APP, max_steps=40).crawl()
    assert not [g for g in result.not_explored if g.reason == "paywall"]
    assert _fp(_Reader.SCREENS["article"]) in result.screens


def test_wnd1_a_page_a_swipe_opened_is_replayed_by_swiping_again():
    from collections import deque

    from framework.crawler.app_crawler import _Frame, _gesture
    from framework.crawler.classify import pager
    from framework.crawler.models import CrawlResult

    app = _FlutterOnboarding()
    crawler = AppCrawler(app, APP, max_steps=40)
    p1, p2 = (parse_screen(_FlutterOnboarding.SCREENS[p]) for p in ("p1", "p2"))
    anchor = pager(p1, APP)
    assert anchor is not None and not anchor.clickable  # "page 1 of 3." is a label, not a control
    stack = [
        _Frame(p1.fingerprint, deque(), set()),
        _Frame(p2.fingerprint, deque(), set(), via=_gesture(anchor, "right")),
    ]
    assert crawler._replay_to(CrawlResult(screens={p1.fingerprint: p1, p2.fingerprint: p2}), stack, None)
    assert app.cur == "p2"


# ---- Review of #697 ------------------------------------------------------------------------------
# A swipe is made across the middle of the screen, not on the pager: it must never fire a list row's
# own swipe (F1). A pager counts as paged through only when it turned (F2). The pages of one pager are
# one page object (F4). A scroll that navigates is told by what the screen shows, not only by its
# container's name (F5). The report says how swipe-reached screens were reached (F7).


class _SwipeToDeletePayees(_App):
    """A ViewPager2 page holding a list whose rows a right-to-left swipe deletes (ItemTouchHelper):
    the swipe across the middle of the screen (y=1110) lands on a row, which takes it first."""

    START = "list"

    def __init__(self):
        super().__init__()
        self.rows = ["Alice", "Bob", "Carol", "Dan", "Eve", "Frank", "Grace"]

    def page_source(self):
        rows = "".join(
            _node("android.widget.TextView", (0, 400 + 150 * i, 1080, 540 + 150 * i), text=n, rid=f"{APP}:id/payee")
            for i, n in enumerate(self.rows)
        )
        payees = _node(
            "androidx.recyclerview.widget.RecyclerView", (0, 300, 1080, 2000), rid=f"{APP}:id/payees", scrollable=True
        )
        return _android(
            _node(
                "androidx.viewpager2.widget.ViewPager2",
                (0, 300, 1080, 2000),
                rid=f"{APP}:id/pager",
                scrollable=True,
                children=payees.replace("></node>", f">{rows}</node>"),
            )
        )

    def scroll(self, direction="down"):
        self.log.append(("scroll", self.cur, direction))
        if direction in ("right", "left") and self.rows:
            self.rows.pop(min(range(len(self.rows)), key=lambda i: abs(470 + 150 * i - 1110)))


def test_f1_a_pager_whose_swipe_would_cross_list_rows_is_not_swiped():
    app = _SwipeToDeletePayees()
    result = AppCrawler(app, APP, max_steps=60).crawl()
    assert len(app.rows) == 7, "a sideways swipe across the list deleted a row"
    assert not [entry for entry in app.log if entry[0] == "scroll" and entry[2] in ("right", "left")]
    # ...and the report says the pager was not paged through, rather than "explored".
    ledger = with_untried_interactions(result, APP)
    assert [g.reason for g in ledger.not_explored] == ["swipe_only"]
    assert ledger.stop_reason == "explored_with_gaps"


def test_f1_an_ios_pager_over_table_cells_is_not_swiped():
    screen = parse_screen(
        _ios(
            _x(
                "Window",
                0,
                0,
                402,
                874,
                children=_x("Cell", 0, 400, 402, 80, name="payee.row", label="Alice")
                + _x("PageIndicator", 150, 780, 100, 30, value="page 1 of 2"),
            )
        )
    )
    assert AppCrawler(_App(), APP)._swipeable_pager(screen) is None
    # The same indicator with no cell on the swipe line is swiped.
    assert AppCrawler(_App(), APP)._swipeable_pager(parse_screen(_IosPager.SCREENS["p1"])) is not None


class _DismissOnSwipe(_App):
    """A ViewPager whose swipe removes one of its cards and shows nothing new: no page turned."""

    START = "tips"

    def __init__(self):
        super().__init__()
        self.cards = ["Tip one", "Tip two", "Tip three"]

    def page_source(self):
        cards = "".join(
            _node("android.widget.TextView", (40, 300 + 100 * i, 1040, 380 + 100 * i), text=c, rid=f"{APP}:id/tip")
            for i, c in enumerate(self.cards)
        )
        pager = _node(
            "androidx.viewpager.widget.ViewPager", (0, 200, 1080, 1800), rid=f"{APP}:id/pager", scrollable=True
        )
        return _android(pager.replace("></node>", f">{cards}</node>"))

    def scroll(self, direction="down"):
        self.log.append(("scroll", self.cur, direction))
        if direction == "right" and self.cards:
            self.cards.pop()


def test_f1_a_swipe_that_only_took_something_away_turned_no_page():
    app = _DismissOnSwipe()
    AppCrawler(app, APP, max_steps=40).crawl()
    assert [entry for entry in app.log if entry[0] == "scroll" and entry[2] == "right"] == [("scroll", "tips", "right")]
    assert len(app.cards) == 2


def _banner_app(top, bottom):
    """A home with a banner ViewPager2 (y from ``top`` to ``bottom``) whose swipe changes nothing,
    and a Settings button."""

    class _Banner(_App):
        START = "home"
        SCREENS = {
            "home": _android(
                _node(
                    "androidx.viewpager2.widget.ViewPager2",
                    (0, top, 1080, bottom),
                    rid=f"{APP}:id/banner",
                    scrollable=True,
                    children=_node("android.widget.TextView", (40, top + 20, 1040, top + 80), text="Offer 1"),
                ),
                _node(
                    "android.widget.Button",
                    (40, 1900, 1040, 2000),
                    text="Settings",
                    rid=f"{APP}:id/settings",
                    clickable=True,
                ),
            ),
            "settings": _android(_node("android.widget.TextView", (40, 250, 1040, 300), text="Settings")),
        }
        TAPS = {"home": [((40, 1900, 1040, 2000), "settings")]}
        BACK = {"settings": "home"}

    return _Banner()


@pytest.mark.parametrize("top, bottom", [(200, 500), (900, 1300)], ids=["off the swipe line", "a no-op swipe"])
def test_f2_a_pager_the_crawl_never_saw_turn_stays_a_gap(top, bottom):
    app = _banner_app(top, bottom)
    result = AppCrawler(app, APP, max_steps=40).crawl()
    swiped = [entry for entry in app.log if entry[0] == "scroll" and entry[2] == "right"]
    assert bool(swiped) == (top == 900)  # off the line: never swiped; on it: swiped, and nothing turned
    ledger = with_untried_interactions(result, APP)
    assert [g.reason for g in ledger.not_explored] == ["swipe_only"]
    assert ledger.stop_reason == "explored_with_gaps"


class _WonderCarousel(_VerticalPager):
    """Wonderous' home as its dump has it: the carousel reads "wonder 1 of 8." (a pager), a scroll
    down opens the wonder's detail, and a sideways swipe here turns nothing."""

    SCREENS = dict(_VerticalPager.SCREENS)
    SCREENS["home"] = _VerticalPager.SCREENS["home"].replace(
        "</node></hierarchy>",
        _node("android.view.View", (0, 1802, 1080, 1885), desc="wonder 1 of 8.", scrollable=True)
        + "</node></hierarchy>",
    )


def test_f2_a_scroll_that_opened_another_screen_turned_no_page():
    result = AppCrawler(_WonderCarousel(), APP, max_steps=60).crawl()
    home, detail = _fp(_WonderCarousel.SCREENS["home"]), _fp(_WonderCarousel.SCREENS["detail"])
    assert (home, "the Great Wall", detail) in _edges(result, "scroll")
    ledger = with_untried_interactions(result, APP)
    assert ("swipe_only", "wonder 1 of 8.") in [(g.reason, g.what) for g in ledger.not_explored]


def test_f3_going_back_never_taps_a_disabled_dismiss_control():
    """The live repro: Back left the onboarding, the relaunch opened it again, and the way-back
    fallback tapped its disabled "Done" (a dismiss label) — not the depth-first walk."""
    app = _ComposeOnboarding()
    assert not AppCrawler(app, APP)._go_back("another screen")
    assert _done_taps(app) == []


def test_f4_the_pages_of_one_pager_are_one_logical_screen():
    from framework.crawler.screen_union import analyze

    result = AppCrawler(_FlutterOnboarding(), APP, max_steps=80, max_depth=10).crawl()
    group_of = analyze(result, APP).group_of
    pages = {group_of[_fp(_FlutterOnboarding.SCREENS[p])] for p in ("p1", "p2", "p3")}
    assert len(pages) == 1
    assert group_of[_fp(_FlutterOnboarding.SCREENS["home"])] not in pages
    # A scroll that opened another screen joins nothing: the detail is not a page of home.
    scrolled = AppCrawler(_VerticalPager(), APP, max_steps=60).crawl()
    groups = analyze(scrolled, APP).group_of
    assert groups[_fp(_VerticalPager.SCREENS["home"])] != groups[_fp(_VerticalPager.SCREENS["detail"])]


def test_f4_f7_a_swipe_through_onboarding_kit(tmp_path):
    """One page object for the onboarding's pages, no test taps what only its last page shows, and
    the reports say the rest was reached by a swipe (not "no recorded path", not "explored")."""
    import json

    from framework.crawler.pipeline import build_kit

    result = AppCrawler(_FlutterOnboarding(), APP, max_steps=80, max_depth=10).crawl()
    build_kit(result, {"package": APP, "output": str(tmp_path), "targets": ["python_pytest"]})
    pages = sorted(p.name for p in (tmp_path / "python_pytest" / "pages").glob("*_page.py") if p.name != "base_page.py")
    # One page for the onboarding's three, beside home and its menu — never named by its gesture hint.
    assert len(pages) == 3 and not [p for p in pages if p.startswith("swipe_left")], pages
    tests = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "python_pytest" / "tests").glob("test_*.py"))
    # On page 3 only: a test taps it after swiping there, as the crawl did (WND-12), never at the start.
    bodies = [b for b in tests.split("\ndef test_") if "tap_enter_the_app" in b]
    assert bodies and all(b.index('swipe("left")\n') < b.index("tap_enter_the_app") for b in bodies), tests
    assert all(b.count('swipe("left")') == 2 for b in bodies), tests
    md = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    # What the tests reach by swiping is tested, not "reached only by a swipe, which no test makes".
    assert "## No recorded path" not in md and "does not swipe" not in md
    assert "## Reached only by a swipe" not in md, md
    inventory = json.loads((tmp_path / "inventory.json").read_text(encoding="utf-8"))
    assert {"from": 1, "swipe": "page 1 of 3.", "to": 2} in inventory["flows"]
    assert not [f for f in inventory["flows"] if "swipe" in f.get("tap", "")]


class _AnonymousContainers(_VerticalPager):
    """WND-4 with Compose's anonymous scroll containers: home's is an id-less View like the detail's."""

    SCREENS = dict(_VerticalPager.SCREENS)
    SCREENS["home"] = _android(
        _node("android.widget.Button", (44, 88, 176, 220), desc="Open main menu", clickable=True),
        _node(
            "android.view.View",
            (0, 300, 1080, 1800),
            scrollable=True,
            children=_node("android.view.View", (73, 1533, 1007, 1736), desc="the Great Wall"),
        ),
        _node("android.widget.Button", (471, 1868, 609, 2088), desc="Explore details", clickable=True),
    )


def test_f5_a_scroll_that_navigates_is_told_by_what_the_screen_shows():
    result = AppCrawler(_AnonymousContainers(), APP, max_steps=60).crawl()
    home, detail = _fp(_AnonymousContainers.SCREENS["home"]), _fp(_AnonymousContainers.SCREENS["detail"])
    assert not [e for e in _edges(result) if e[0] == home and e[1] in ("back", "back to wonder selection")]
    assert not result.screens[home].extra_states
    assert [(e[0], e[2]) for e in _edges(result, "scroll")] == [(home, detail)]


def _feed(first, more=False):
    rows = "".join(
        _node("android.view.View", (0, 300 + 200 * i, 1080, 480 + 200 * i), text=f"Story {n}")
        for i, n in enumerate(range(first, first + 6))
    )
    load = _node("android.widget.Button", (40, 1700, 1040, 1800), text="Load more", clickable=True) if more else ""
    return _android(
        _node("android.widget.TextView", (0, 66, 1080, 200), text="Feed"),
        _node("android.view.View", (0, 200, 1080, 2000), scrollable=True, children=rows + load),
    )


def test_f5_a_scroll_in_place_in_an_anonymous_container_stays_more_of_the_screen():
    class _ComposeFeed(_App):
        START = "top"
        SCREENS = {"top": _feed(1), "below": _feed(4, more=True)}
        SWIPES = {("top", "down"): "below", ("below", "up"): "top"}

    assert _fp(_ComposeFeed.SCREENS["top"]) != _fp(_ComposeFeed.SCREENS["below"])
    result = AppCrawler(_ComposeFeed(), APP, max_steps=40).crawl()
    top = result.screens[_fp(_ComposeFeed.SCREENS["top"])]
    assert [s.kind for s in top.extra_states] == ["scroll"]
    assert not _edges(result, "scroll")


class _TransferForm(_App):
    """A transfer form whose Send is enabled once an amount is typed; the blocklist then stops it."""

    START = "home"
    SCREENS = {"home": _android(_node("android.widget.Button", (40, 300, 1040, 400), text="Open form", clickable=True))}
    TAPS = {"home": [((40, 300, 1040, 400), "transfer")]}
    BACK = {"transfer": "home"}

    def __init__(self):
        super().__init__()
        self.typed = False

    def page_source(self):
        if self.cur != "transfer":
            return super().page_source()
        return _android(
            _node("android.widget.TextView", (40, 100, 1040, 180), text="Amount to move"),
            _node(
                "android.widget.EditText",
                (40, 300, 1040, 400),
                text="10.00" if self.typed else "0.00",
                rid=f"{APP}:id/amount",
                clickable=True,
                focusable=True,
            ),
            _node("android.widget.Button", (40, 1600, 1040, 1700), text="Send", clickable=True, enabled=self.typed),
        )

    def type_text(self, text):
        self.typed = self.typed or self.cur == "transfer"


def test_f6_a_control_the_crawl_enabled_is_not_said_to_have_stayed_disabled():
    result = AppCrawler(_TransferForm(), APP, max_steps=60).crawl()
    assert [(g.reason, g.what) for g in result.not_explored] == [("moves_money", "Send")]


@pytest.mark.parametrize(
    "line",
    [
        "Why I no longer subscribe to newsletters",
        "Cloud costs: $20 per month is the new normal",
        "Readers who subscribed this week",
    ],
)
def test_f8_a_short_content_line_mentioning_a_paywall_word_is_no_paywall(line):
    assert terminal_obstacle(parse_screen(_feed_screen(line))) is None


@pytest.mark.parametrize(
    "line", ["Subscribe", "Go Premium", "Start your free trial", "$4.99 per month", "Restore purchases", "€59.99/year"]
)
def test_f8_a_line_leading_with_an_offer_or_a_price_is_a_paywall(line):
    assert terminal_obstacle(parse_screen(_feed_screen(line))) == "paywall"

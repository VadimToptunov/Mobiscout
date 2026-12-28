"""Page names come from screen titles; a page's identity is found on its page and nowhere else.

Regressions from the 2026-12-28 live gates, each rebuilt as a minimal synthetic dump:

* names (``framework_model._page_title``): the iOS navigation bar's title names the screen, never
  a list's first row nor an unlabelled control's identifier (netnewswire NNW-12); a pop-up menu or
  a bottom sheet is "<Parent> menu" / "<Parent> sheet", never its first row (antennapod AP-16,
  chaosbank-ios EUR picker); a Flutter heading names its screen, a gesture hint never does, and an
  untitled screen is named by the "Open ..." control that opened it (wonderous WND-5);
* identities (``framework_model._choose_identities``): proved by resolving the locator in every
  other page's recorded page source, hidden nodes too — a "Today" xpath that also finds the Feeds
  list's "Today" row (NNW-13) or a navigation bar still in the tree under a sheet over its page
  (chaosbank-ios HOME-IDENTITY-NOT-UNIQUE) proves nothing; an id shared with another page is
  pinned by its text instead (AP-23); never a busy indicator (AP-17) nor an item's index tag
  (NIA-6); a state's own element is checked only by a test that put the page in that state (NIA-6).
"""

import pytest

from framework.codegen.framework_model import (
    Call,
    ElementDef,
    PageDef,
    _assert_call,
    _echoes,
    _flow_scenarios,
    build_framework_model,
    screen_names,
)
from framework.codegen.ir import ActionType, AssertionType, Selector, SelectorStrategy, Step, TestCase
from framework.crawler.locator_check import resolve
from framework.crawler.models import CrawlResult, ExtraState, Transition
from framework.crawler.parse import parse_screen
from framework.crawler.to_codegen import build_test_model

PKG = "com.x"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


# --- building a crawl ----------------------------------------------------------------------------


def _crawl(*sources, edges=()):
    """A crawl of the page sources (name -> XML) in order, and the taps (from, label, to) between
    them: (the result, the fingerprint of each named screen)."""
    result, fps = CrawlResult(), {}
    for name, xml in sources:
        screen = parse_screen(xml)
        assert screen.fingerprint and screen.fingerprint not in result.screens, name
        result.screens[screen.fingerprint] = screen
        fps[name] = screen.fingerprint
    for src, label, dst in edges:
        screen = result.screens[fps[src]]
        control = next(e for e in screen.elements if label in (e.content_desc, e.text, e.resource_id))
        result.transitions.append(Transition(fps[src], control, fps[dst]))
    return result, fps


def _model(result, package=PKG):
    return build_framework_model(result, build_test_model(result, app_package=package), package)


def _page_of(fm, fp):
    return next(p for p in fm.pages if fp in p.states)


def _assert_identities_unique(fm, result):
    """Every identity (each of its tiers) finds one element on each state of its page and nothing
    in any other page's recorded source, hidden nodes included."""
    for page in fm.pages:
        if page.identity is None:
            continue
        sel = page.element(page.identity).selector
        for tier in [sel, *sel.fallbacks]:
            for fp, screen in result.screens.items():
                hits = resolve(tier, [*screen.elements, *screen.hidden], screen.platform)
                assert hits is not None, tier.value
                if fp in page.states:
                    assert len(hits) == 1, (page.name, tier.value)
                else:
                    assert not hits, f"{page.class_name}.IDENTITY {tier.value!r} also finds {hits[0].label!r}"


# --- iOS dumps -----------------------------------------------------------------------------------


def _x(kind, name="", label="", value="", frame=(0, 0, 402, 874), visible="true", children=""):
    x, y, w, h = frame
    return (
        f'<XCUIElementType{kind} type="XCUIElementType{kind}" name="{name}" label="{label}" value="{value}" '
        f'x="{x}" y="{y}" width="{w}" height="{h}" enabled="true" visible="{visible}">{children}'
        f"</XCUIElementType{kind}>"
    )


def _ios(app, *children):
    return _x("Application", app, app, children=_x("Window", children="".join(children)))


def _text(words, frame, name=None):
    return _x("StaticText", words if name is None else name, words, words, frame)


def _bar(name, *items, title=True, frame=(0, 62, 402, 54)):
    shown = _text(name, (160, 73, 90, 22)) if title else ""
    return _x("NavigationBar", name, frame=frame, children="".join(items) + shown)


# netnewswire: the Feeds list, the Today timeline it opens, an article and the article search.


def _feed_cell(label, top):
    title = label.split(" ")[0]
    return _x("Cell", label, label, frame=(16, top, 370, 50), children=_text(title, (64, top + 14, 200, 21))).replace(
        'enabled="true"', 'enabled="true" accessible="true"'
    )


def _feeds():
    filter_button = _x("Button", "Filter Read Feeds", "Filter Read Feeds", frame=(346, 66, 36, 36))
    cells = "".join(
        _feed_cell(label, 204 + 51 * i)
        for i, label in enumerate(["Today 13 unread", "All Unread 304 unread", "Starred", "Daring Fireball 48 unread"])
    )
    return _ios(
        "NetNewsWire",
        _bar("Feeds", filter_button, frame=(0, 62, 402, 106)),
        _x("Table", frame=(0, 168, 402, 620), children=cells),
        _x(
            "Toolbar",
            "Toolbar",
            "Toolbar",
            frame=(0, 788, 402, 86),
            children=_x("Button", "Add", "Add", frame=(331, 803, 38, 38)),
        ),
    )


def _article_cell(author, words, top):
    return _x(
        "Cell",
        f"{author}, {words}",
        f"{author}, {words}",
        frame=(0, top, 402, 88),
        children=_text(author, (72, top + 6, 90, 18)) + _text(words, (72, top + 26, 310, 40)),
    )


def _today_bar():
    """The Today timeline's navigation bar: Back, the title and the filter button, all inside it
    (as the gate's probe dump of Today shows)."""
    back = _x("Button", "BackButton", "Feeds", frame=(16, 62, 44, 44))
    title = _x("StaticText", "Today", "Today", "Today", (177, 73, 48, 22))
    filter_button = _x("Button", "Filter Read Articles", "Filter Read Articles", frame=(346, 66, 36, 36))
    return _x("NavigationBar", "Today", frame=(0, 62, 402, 54), children=back + title + filter_button)


def _today():
    cells = _article_cell("Jason Kottke", "Three eras of software", 116) + _article_cell(
        "Manton Reece", "Working on another post", 204
    )
    return _ios("NetNewsWire", _today_bar(), _x("Table", frame=(0, 116, 402, 670), children=cells))


def _article():
    """An article: its one bar is named "Feeds" but shows no title, only Back (labelled with the
    screen it returns to) and the article buttons — as in the gate's dump."""
    back = _x("Button", "BackButton", "Today", frame=(16, 62, 44, 44))
    next_article = _x("Button", "Next Article", "Next Article", frame=(344, 66, 38, 36))
    body = _x("Other", "article", "article", frame=(19, 187, 362, 152), children=_text("A post", (19, 190, 300, 20)))
    return _ios("NetNewsWire", _bar("Feeds", back, next_article, title=False), body)


def _search(query="test"):
    scope = _x(
        "SegmentedControl",
        "scopeBar",
        frame=(32, 64, 338, 32),
        children=_x("Button", "Here", "Here", "1", (32, 64, 169, 32))
        + _x("Button", "All Articles", "All Articles", frame=(201, 64, 169, 32)),
    )
    field = _x("SearchField", "Search Articles", "Search Articles", query, (16, 511, 309, 38))
    return _ios(
        "NetNewsWire",
        _bar(f"Search: {query}", scope, title=False, frame=(0, 62, 402, 44)),
        _x("Table", frame=(0, 106, 402, 390), children=_article_cell("Manton Reece", "For a minor update", 106)),
        _x("Toolbar", "Toolbar", "Toolbar", frame=(0, 496, 402, 70), children=field),
    )


def _cleared_search():
    """The search once its query is cleared: the bar is named "Feeds" and shows no title, the scope
    bar's segments and the field's placeholder are all that is left (the gate dump's screen 12)."""
    scope = _x(
        "SegmentedControl",
        "scopeBar",
        frame=(32, 64, 338, 32),
        children=_x("Button", "Here", "Here", "1", (32, 64, 169, 32))
        + _x("Button", "All Articles", "All Articles", frame=(201, 64, 169, 32)),
    )
    field = _x("SearchField", "Search Articles", "Search Articles", "Search Articles", (17, 511, 308, 38))
    close = _x("Button", "close", "close", frame=(347, 511, 38, 38))
    return _ios(
        "NetNewsWire",
        _bar("Feeds", scope, title=False, frame=(0, 62, 402, 44)),
        _x("Toolbar", "Toolbar", "Toolbar", frame=(0, 496, 402, 70), children=field + close),
    )


def _netnewswire():
    return _crawl(
        ("feeds", _feeds()),
        ("today", _today()),
        ("article", _article()),
        ("search", _search()),
        ("cleared", _cleared_search()),
        edges=[
            ("feeds", "Today 13 unread", "today"),
            ("today", "Jason Kottke, Three eras of software", "article"),
            ("today", "BackButton", "search"),
            ("search", "Search Articles", "cleared"),
        ],
    )


def test_a_screen_is_named_by_its_navigation_bar_title_never_by_a_row_or_an_identifier():
    # NNW-12: the Feeds list was named "Today" after its first row, the search "scopeBar" after its
    # unlabelled segmented control's identifier. The bar reads "Feeds"; the search's "Search: test"
    # is the title a search gives the query in its field.
    result, fp = _netnewswire()
    names = screen_names(result, "")
    assert names[fp["feeds"]] == "Feeds"
    assert names[fp["today"]] == "Today"
    assert names[fp["search"]] == "Search"


def test_a_bar_names_its_screen_only_when_it_shows_that_name():
    # An article's bar carries the name "Feeds" (the list it was pushed from) but shows no title:
    # the article is named by its own heading, while the Feeds list, whose bar shows "Feeds", is
    # "Feeds" (on master it was "Today", after its first row).
    result, fp = _netnewswire()
    names = screen_names(result, "")
    assert names[fp["feeds"]] == "Feeds"
    assert names[fp["article"]] == "A post"


def test_an_untitled_screen_is_never_named_after_a_segment_of_its_scope_bar():
    # NNW-12: the cleared search was "All Articles" — a scope the screen offers, not its name.
    result, fp = _netnewswire()
    assert screen_names(result, "")[fp["cleared"]] == "Search Articles"


def test_an_identity_is_found_on_no_other_page_even_by_a_locator_no_other_page_uses():
    # NNW-13: TodayPage.IDENTITY //*[@name="Today" and @label="Today"] is no Feeds locator, yet it
    # finds the Feeds list's "Today" row: the test passed with the app on the wrong screen.
    result, fp = _netnewswire()
    fm = _model(result, "com.ranchero.NetNewsWire")
    _assert_identities_unique(fm, result)
    today = _page_of(fm, fp["today"])
    assert today.identity is not None


def test_a_title_that_echoes_the_query_typed_in_a_field_is_no_identity():
    # The search's bar is named "Search: test" after the query the crawl typed: a test that types
    # another query, or checks the screen before typing, would not find it.
    result, fp = _netnewswire()
    fm = _model(result, "com.ranchero.NetNewsWire")
    search = _page_of(fm, fp["search"])
    if search.identity is not None:
        sel = search.element(search.identity).selector
        assert not any("test" in tier.value for tier in [sel, *sel.fallbacks]), sel.value
    _assert_identities_unique(fm, result)


def test_only_a_field_value_inside_longer_words_is_an_echo():
    assert _echoes("Search: test", "test")
    assert _echoes('No results were found for "by"', "by")
    assert not _echoes("Search", "Search")  # a title the same as a field's hint is the title
    assert not _echoes("Latest posts", "test")  # not a word of it


# chaosbank-ios: Home, the Notifications sheet over it, the Exchange sheet and its currency picker.


def _home_tree(visible="true"):
    """Home as the page source reports it (``visible``): its bar and root container, and — when on
    screen — the controls on it. Under a sheet only the bar and the root are left in the tree."""
    bar = _x(
        "NavigationBar",
        "Home",
        frame=(0, 62, 402, 106),
        visible=visible,
        children=_x("StaticText", "Home", "Home", "Home", (16, 119, 95, 42), visible),
    )
    controls = (
        _x("Button", "home.notificationsBell", "Notifications", frame=(335, 188, 48, 20))
        + _x("Button", "home.quickAction.exchange", "Exchange", frame=(150, 520, 90, 60))
        + _text("Total balance", (36, 300, 81, 17))
    )
    root = _x(
        "ScrollView",
        "home.root",
        frame=(0, 0, 402, 874),
        visible=visible,
        children=controls if visible == "true" else "",
    )
    return bar + root


def _sheet_over_home(*content):
    return _ios("ChaosBank", _home_tree(visible="false"), *content)


def _notifications():
    rows = "".join(
        _x("Button", f"notifications.row.n{i}", f"Alert {i}", frame=(26, 210 + 56 * i, 350, 56)) for i in range(1, 3)
    )
    return _sheet_over_home(
        _bar("Notifications", frame=(0, 78, 402, 106)),
        _x("ScrollView", "notifications.root", frame=(0, 62, 402, 812), children=rows),
    )


def _exchange():
    form = (
        _text("Sell", (36, 179, 22, 16))
        + _x("Button", "exchange.sellCurrency", "EUR", frame=(319, 178, 47, 18))
        + _x("TextField", "exchange.amountField", "", "0.00", (59, 210, 307, 29))
        + _x("Button", "exchange.executeButton", "Exchange", frame=(20, 540, 362, 50))
    )
    cancel = _x("Button", "Cancel", "Cancel", frame=(20, 92, 77, 36))
    return _sheet_over_home(
        _bar("Exchange", cancel, frame=(0, 88, 402, 54)), _x("ScrollView", frame=(0, 142, 402, 732), children=form)
    )


def _currency_picker():
    cells = "".join(
        _x("Cell", frame=(116, 188 + 42 * i, 250, 42), children=_x("Button", c, c, frame=(116, 188 + 42 * i, 250, 42)))
        for i, c in enumerate(["EUR", "USD", "GBP"])
    )
    return _ios("ChaosBank", _x("Table", frame=(116, 188, 250, 126), children=cells))


def _chaosbank():
    return _crawl(
        ("home", _ios("ChaosBank", _home_tree())),
        ("notifications", _notifications()),
        ("exchange", _exchange()),
        ("picker", _currency_picker()),
        edges=[
            ("home", "home.notificationsBell", "notifications"),
            ("home", "home.quickAction.exchange", "exchange"),
            ("exchange", "exchange.sellCurrency", "picker"),
        ],
    )


def test_an_identity_is_not_a_bar_still_in_the_tree_under_a_sheet_layered_over_its_page():
    # HOME-IDENTITY-NOT-UNIQUE: //*[@name="Home" and @type="XCUIElementTypeNavigationBar"] matched
    # on Notifications and Exchange, sheets over Home whose page source still holds Home's bar.
    result, fp = _chaosbank()
    fm = _model(result)
    _assert_identities_unique(fm, result)
    assert _page_of(fm, fp["home"]).identity is not None


def _exchange_showing(sell, symbol, balance, pages):
    """The Exchange sheet selling ``sell`` (its symbol and balance beside the amount) with a scroll
    bar of ``pages`` pages: the variants the 2026-12-28 crawl recorded as four screens."""
    scroll = f"Vertical scroll bar, {pages} page" + ("s" if pages > 1 else "")
    form = (
        _text("Sell", (36, 179, 22, 16))
        + _x("Button", "exchange.sellCurrency", sell, frame=(319, 178, 47, 18))
        + _text(symbol, (36, 210, 12, 29))
        + _x("TextField", "exchange.amountField", "", "0.00", (59, 210, 307, 29))
        + _text(f"Balance {balance}", (36, 245, 200, 16))
        + _x("Button", "exchange.executeButton", "Exchange", frame=(20, 540, 362, 50))
        + _x("Other", scroll, scroll, "0%", (369, 142, 30, 700))
    )
    cancel = _x("Button", "Cancel", "Cancel", frame=(20, 92, 77, 36))
    bar = _x(
        "NavigationBar", "Exchange", frame=(0, 88, 402, 54), children=cancel + _text("Exchange", (160, 100, 90, 22))
    )
    return _sheet_over_home(bar, _x("ScrollView", frame=(0, 142, 402, 732), children=form))


def test_the_exchange_sheet_in_any_currency_is_one_screen_with_an_identity():
    # EXCHANGE-NO-IDENTITY: the crawl recorded the sheet once per currency and scroll length, as
    # separate screens, and nothing was on all of them alone. The crawl's own fingerprint folds
    # those variants into one screen (#702), whose bar and amount field are on no other screen.
    variants = [
        _exchange_showing("EUR", "€", "€4,820.55", 1),
        _exchange_showing("USD", "$", "$12,750.00", 1),
        _exchange_showing("USD", "$", "$12,750.00", 2),
    ]
    assert len({parse_screen(v).fingerprint for v in variants}) == 1
    result, fp = _crawl(
        ("home", _ios("ChaosBank", _home_tree())),
        ("exchange", variants[0]),
        ("notifications", _notifications()),
        edges=[("home", "home.quickAction.exchange", "exchange"), ("home", "home.notificationsBell", "notifications")],
    )
    fm = _model(result)
    assert _page_of(fm, fp["exchange"]).identity is not None
    _assert_identities_unique(fm, result)


def test_a_picker_is_named_after_the_page_that_opened_it_not_after_the_value_it_shows_first():
    # PAGE-NAMED-BY-VALUE: the currency picker over Exchange was EURPage.
    result, fp = _chaosbank()
    assert screen_names(result, "")[fp["picker"]] == "Exchange menu"


# --- Android dumps -------------------------------------------------------------------------------


def _node(cls="android.view.View", rid="", text="", desc="", bounds=(0, 0, 1080, 2220), clickable=False, children=""):
    x1, y1, x2, y2 = bounds
    rid = f"{PKG}:id/{rid}" if rid and "/" not in rid and ":" not in rid else rid
    return (
        f'<node class="{cls}" resource-id="{rid}" text="{text}" content-desc="{desc}" package="{PKG}" '
        f'clickable="{str(clickable).lower()}" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]">{children}</node>'
    )


def _android(*children):
    return "<hierarchy>" + _node("android.widget.FrameLayout", children="".join(children)) + "</hierarchy>"


# antennapod: tabs with a toolbar title, their overflow menus, the sort sheet, the "More" menu.

_TABS = ("Home", "Queue", "Inbox", "More")


def _bottom_nav(selected):
    items = "".join(
        _node(
            "android.widget.FrameLayout",
            f"bottom_navigation_{tab.lower()}",
            desc=tab,
            clickable=tab != selected,
            bounds=(270 * i, 1978, 270 * (i + 1), 2154),
            children=_node(
                "android.widget.TextView",
                "navigation_bar_item_label",
                tab,
                bounds=(270 * i + 60, 2077, 270 * i + 200, 2121),
            ),
        )
        for i, tab in enumerate(_TABS)
    )
    return _node("android.widget.FrameLayout", "bottomNavigationView", bounds=(0, 1978, 1080, 2154), children=items)


def _tab(title, *body):
    toolbar = _node(
        "android.view.ViewGroup",
        "toolbar",
        bounds=(0, 66, 1080, 242),
        children=_node("android.widget.TextView", text=title, bounds=(44, 113, 400, 195))
        + _node("android.widget.ImageView", desc="More options", clickable=True, bounds=(969, 88, 1080, 220)),
    )
    content = _node(
        "android.widget.FrameLayout", "main_content_view", bounds=(0, 0, 1080, 1978), children=toolbar + "".join(body)
    )
    return _android(content, _bottom_nav(title))


def _popup(*options, rid="title", left=541, icon=False, checkbox=False):
    """A pop-up's rows of ``options`` (a cover image beside each, or a checkbox on the last)."""
    rows = "".join(
        _node(
            "android.widget.LinearLayout",
            bounds=(497, 111 + 132 * i, 1069, 243 + 132 * i),
            children=(
                _node("android.widget.ImageView", "coverImage", bounds=(437, 113 + 132 * i, 547, 223 + 132 * i))
                if icon
                else ""
            )
            + _node(
                "android.widget.TextView", rid, option, clickable=True, bounds=(left, 147 + 132 * i, 893, 206 + 132 * i)
            )
            + (
                _node("android.widget.CheckBox", "checkbox", bounds=(893, 111 + 132 * i, 1025, 243 + 132 * i))
                if checkbox and i == len(options) - 1
                else ""
            ),
        )
        for i, option in enumerate(options)
    )
    return (
        "<hierarchy>"
        + _node(
            "android.widget.FrameLayout",
            bounds=(497, 89, 1069, 111 + 132 * len(options)),
            children=_node("android.widget.ListView", bounds=(497, 111, 1069, 111 + 132 * len(options)), children=rows),
        )
        + "</hierarchy>"
    )


def _sort_sheet():
    buttons = "".join(
        _node(
            "android.widget.Button",
            "button",
            label,
            clickable=True,
            bounds=(55 + 496 * (i % 2), 1527 + 154 * (i // 2), 529 + 496 * (i % 2), 1659 + 154 * (i // 2)),
        )
        for i, label in enumerate(["Episode title", "Podcast title", "Duration", "Date"])
    )
    sheet = _node(
        "android.widget.FrameLayout",
        "design_bottom_sheet",
        bounds=(0, 1472, 1080, 2220),
        children=_node("android.view.ViewGroup", "gridLayout", bounds=(44, 1516, 1036, 1978), children=buttons),
    )
    outside = _node(rid="touch_outside", clickable=True, bounds=(0, 0, 1080, 2220))
    return _android(_node("android.view.ViewGroup", "coordinator", children=outside + sheet))


def _antennapod_menus():
    return _crawl(
        (
            "home",
            _tab(
                "Home",
                _node("android.widget.TextView", "welcome", "Welcome to AntennaPod!", bounds=(88, 594, 992, 668)),
            ),
        ),
        (
            "queue",
            _tab("Queue", _node("android.widget.TextView", "info_bar", "3 episodes", bounds=(44, 260, 600, 300))),
        ),
        ("home_menu", _popup("Refresh", "Configure home screen")),
        ("queue_menu", _popup("Sort", "Clear queue", "Lock queue", checkbox=True)),
        ("sort_sheet", _sort_sheet()),
        ("more_menu", _popup("Episodes", "Downloads", "Settings", rid="titleLabel", left=591, icon=True)),
        edges=[
            ("home", "Queue", "queue"),
            ("home", "More options", "home_menu"),
            ("queue", "More options", "queue_menu"),
            ("queue_menu", "Sort", "sort_sheet"),
            ("queue", "More", "more_menu"),
        ],
    )


def test_menus_and_sheets_are_named_for_what_they_are_over_their_parent_not_their_first_row():
    # AP-16: the Home overflow was RefreshPage, the Queue overflow SortPage, the sort sheet
    # EpisodeTitlePage and the bottom navigation's "More" menu EpisodesPage.
    result, fp = _antennapod_menus()
    names = screen_names(result, PKG)
    assert names[fp["home_menu"]] == "Home menu"
    assert names[fp["queue_menu"]] == "Queue menu"
    assert names[fp["sort_sheet"]] == "Queue sheet"  # the sheet the Queue menu opened is still over Queue
    assert names[fp["more_menu"]] == "More menu"  # a tab bar's item opens it over any tab: it is the item's


def _search_view(query):
    field = _node(
        "android.widget.AutoCompleteTextView", "search_src_text", query, clickable=True, bounds=(286, 104, 948, 203)
    )
    close = _node(
        "android.widget.ImageView", "search_close_btn", desc="Clear query", clickable=True, bounds=(948, 88, 1058, 220)
    )
    collapse = _node("android.widget.ImageButton", desc="Collapse", clickable=True, bounds=(0, 77, 154, 231))
    return _node("android.view.ViewGroup", "toolbar", bounds=(0, 66, 1080, 242), children=collapse + field + close)


def _search_screen(query, *body):
    content = _node(
        "android.widget.FrameLayout",
        "main_content_view",
        bounds=(0, 0, 1080, 1978),
        children=_search_view(query) + "".join(body),
    )
    return _android(content, _bottom_nav("Home"))


def _empty_view(words):
    return _node("android.widget.TextView", "emptyViewTitle", words, bounds=(250, 977, 830, 1036))


def _antennapod_search():
    online = _search_screen(
        "by",
        _node("android.widget.ProgressBar", "progressBar", bounds=(474, 923, 606, 1055)),
        _node(
            "android.widget.TextView",
            "search_powered_by",
            "Results by Apple, Podcast Index",
            bounds=(587, 1912, 1080, 1978),
        ),
    )
    no_results = _search_screen(
        "by",
        _empty_view("No results were found for &quot;by&quot;"),
        _node("android.widget.Button", "actionButton", "Search online", clickable=True, bounds=(44, 253, 419, 385)),
    )
    return _crawl(
        (
            "home",
            _tab(
                "Home",
                _node(
                    "android.widget.ImageView",
                    "action_search",
                    desc="Search",
                    clickable=True,
                    bounds=(837, 88, 969, 220),
                ),
            ),
        ),
        ("search", _search_screen("Search", _empty_view("Type a query to search"))),
        ("online", online),
        ("no_results", no_results),
        edges=[("home", "Search", "search"), ("no_results", "Search online", "online")],
    )


def test_a_loading_spinner_is_never_an_identity():
    # AP-17: the online search was identified by id/progressBar, gone once results or an error arrive.
    result, fp = _antennapod_search()
    online = _page_of(_model(result), fp["online"])
    assert online.identity is not None
    assert "progressBar" not in online.element(online.identity).selector.value


def test_an_id_another_page_shares_is_pinned_by_the_text_only_this_page_shows():
    # AP-23: every Search case was refused, though "Type a query to search" is on no other screen —
    # its id, emptyViewTitle, is (the no-results page's 'No results were found for "by"').
    result, fp = _antennapod_search()
    fm = _model(result)
    search = _page_of(fm, fp["search"])
    assert search.identity is not None
    sel = search.element(search.identity).selector
    assert (sel.strategy, sel.value) == (
        SelectorStrategy.XPATH,
        '//*[@resource-id="com.x:id/emptyViewTitle" and @text="Type a query to search"]',
    )
    assert all(tier.strategy is not SelectorStrategy.TEXT for tier in sel.fallbacks)  # never the bare words
    _assert_identities_unique(fm, result)


def test_an_identity_is_not_found_below_the_fold_of_another_page():
    # The kit's wait scrolls to find an element, so Downloads' heading, found on Settings once it
    # is scrolled (a recorded scroll snapshot), would prove Downloads with the app on Settings.
    def row(label, top):
        return _node(
            "android.widget.LinearLayout",
            bounds=(0, top, 1080, top + 150),
            clickable=True,
            children=_node("android.widget.TextView", "title", label, bounds=(44, top + 40, 800, top + 100)),
        )

    def settings(*labels):
        rows = "".join(row(label, 300 + 150 * i) for i, label in enumerate(labels))
        heading = _node("android.widget.TextView", text="Settings", bounds=(44, 113, 400, 195))
        return _android(
            _node("android.view.ViewGroup", "toolbar", bounds=(0, 66, 1080, 242), children=heading),
            _node("androidx.recyclerview.widget.RecyclerView", "list", bounds=(0, 242, 1080, 2000), children=rows),
        )

    downloads = _android(
        _node("android.widget.TextView", text="Downloads", bounds=(44, 113, 600, 195)),
        _node("android.widget.Button", "clear", "Clear all", clickable=True, bounds=(44, 400, 500, 500)),
    )
    result, fp = _crawl(
        ("settings", settings("General", "Playback", "Network")),
        ("downloads", downloads),
        edges=[("settings", "Network", "downloads")],
    )
    scrolled = parse_screen(settings("Storage", "Backup", "Downloads")).elements
    result.screens[fp["settings"]].extra_states.append(ExtraState("scroll", scrolled))
    page = _page_of(_model(result), fp["downloads"])
    assert page.identity is not None
    sel = page.element(page.identity).selector
    for tier in [sel, *sel.fallbacks]:
        assert not resolve(tier, scrolled, "android"), tier.value


def test_a_snapshot_that_is_another_screen_does_not_cost_that_screen_its_identity():
    # A pop-up the crawl "scrolled" by dismissing it recorded the page beneath as its scroll
    # snapshot (antennapod's Home menu): that is Home's own source, not the menu's.
    result, fp = _antennapod_menus()
    home_source = list(result.screens[fp["home"]].elements)
    result.screens[fp["home_menu"]].extra_states.append(ExtraState("scroll", home_source))
    fm = _model(result)
    assert _page_of(fm, fp["home"]).identity is not None
    _assert_identities_unique(fm, result)


# nowinandroid: the For you feed with an item-indexed card and the loading wheel.


def _for_you(*body):
    bar = _node(
        rid="niaTopAppBar",
        bounds=(0, 0, 1080, 242),
        children=_node("android.widget.TextView", text="Now in Android", bounds=(334, 115, 747, 192)),
    )
    return _android(bar, _node(rid="forYou:feed", bounds=(0, 242, 1080, 1934), children="".join(body)))


def test_neither_an_item_index_tag_nor_a_loading_wheel_is_an_identity():
    # NIA-6 / NIA identity: NowInAndroidPage was identified by "Loading for you…", the page of the
    # feed after a topic was followed by the testTag newsResourceCard:2 — another card once the
    # feed changes. Both pages show the "Now in Android" title, so neither has it to itself.
    loading = _for_you(_node(rid="loadingWheel", desc="Loading for you…", bounds=(480, 286, 601, 407)))
    followed = _for_you(
        _node("android.widget.TextView", text="Headlines", clickable=True, bounds=(276, 653, 737, 698)),
        _node(rid="newsResourceCard:2", clickable=True, bounds=(66, 1412, 1014, 1934)),
    )
    saved = _android(
        _node(
            rid="niaTopAppBar",
            bounds=(0, 0, 1080, 242),
            children=_node("android.widget.TextView", text="Saved", bounds=(458, 115, 623, 192)),
        )
    )
    result, fp = _crawl(("loading", loading), ("followed", followed), ("saved", saved))
    fm = _model(result)
    for name in ("loading", "followed"):
        page = _page_of(fm, fp[name])
        chosen = page.element(page.identity).selector.value if page.identity else ""
        assert not any(word in chosen for word in ("loadingWheel", "Loading", "newsResourceCard")), (name, chosen)


def _two_state_page():
    shared = ElementDef(
        "search_text_field", Selector(SelectorStrategy.ID, "searchTextField", score=0.9), "input", "Search"
    )
    heading = ElementDef(
        "recent_searches", Selector(SelectorStrategy.TEXT, "Recent searches", score=0.6), "text", "Recent searches"
    )
    shared.states, heading.states = {"empty", "searched"}, {"searched"}
    page = PageDef("Search", "Search", [shared, heading], identity="search_text_field", states=["empty", "searched"])
    return page, heading


def test_a_state_s_own_element_is_not_checked_by_a_test_that_did_not_put_the_page_in_that_state():
    # NIA-6: RecentSearchesPage asserted the "Recent searches" heading, there only once something
    # was searched — the test arrives in whatever state the app holds.
    page, heading = _two_state_page()
    step = Step(ActionType.ASSERT, selector=heading.selector, assertion=AssertionType.VISIBLE)
    assert _assert_call(page, heading, step) == Call("Search", "is_displayed")
    # A test whose own tap on the page showed that state checks it.
    assert _assert_call(page, heading, step, produced=True) == Call("Search", "has", "recent_searches")


# wonderous (Flutter): no ids, labels only in semantics.


def _flutter(*children):
    view = _node("io.flutter.embedding.android.FlutterView", bounds=(0, 0, 1080, 2154), children="".join(children))
    return _android(view)


def _wonderous():
    intro = _flutter(
        _node(desc="Wonderous", bounds=(0, 266, 1080, 613)),
        _node(desc="page 1 of 3.", bounds=(0, 1637, 1080, 1719)),
        _node(desc="Swipe left to continue", clickable=True, bounds=(339, 2003, 741, 2066)),
    )
    hint = _flutter(_node(desc="Swipe left to continue", clickable=True, bounds=(339, 2003, 741, 2066)))
    carousel = _flutter(
        _node("android.widget.Button", desc="Open main menu", clickable=True, bounds=(44, 88, 176, 220)),
        _node(desc="wonder 1 of 8.", bounds=(0, 1802, 1080, 1885)),
    )
    grid = "".join(
        _node(
            "android.widget.Button",
            desc=w,
            clickable=True,
            bounds=(172 + 260 * (i % 3), 475 + 260 * (i // 3), 388 + 260 * (i % 3), 691 + 260 * (i // 3)),
        )
        for i, w in enumerate(["The Great Wall", "Petra", "Colosseum", "Chichen Itza"])
    )
    menu = _flutter(_node("android.widget.Button", desc="back", clickable=True, bounds=(44, 88, 176, 220)), grid)
    return _crawl(
        ("intro", intro),
        ("hint", hint),
        ("carousel", carousel),
        ("menu", menu),
        edges=[("intro", "Swipe left to continue", "hint"), ("carousel", "Open main menu", "menu")],
    )


def test_a_flutter_heading_names_its_screen_and_a_gesture_hint_never_does():
    # WND-5: the intro was "Swipe left to continue" — a gesture, not a screen — though it is headed
    # "Wonderous"; a screen with nothing but the hint is no "Swipe left to continue" either.
    result, fp = _wonderous()
    names = screen_names(result, PKG)
    assert names[fp["intro"]] == "Wonderous"
    assert "Swipe" not in names[fp["hint"]]


def test_an_untitled_screen_is_named_by_the_control_that_opened_it():
    # WND-5: the main menu, opened by "Open main menu", was "Screen 5".
    result, fp = _wonderous()
    assert screen_names(result, PKG)[fp["menu"]] == "Main menu"


# --- naming and journeys that must not break -------------------------------------------------------


def _sheet(*children):
    return _node("android.widget.FrameLayout", "bottom_sheet", bounds=(0, 1200, 1080, 2154), children="".join(children))


def test_untitled_overlays_that_open_each_other_are_named_without_climbing_forever():
    # A map whose start screen is an untitled bottom sheet of places; a place's details open in the
    # same sheet, and their Close leads back. Each overlay's opener is the other: the climb to the
    # page under them came back round and never ended (RecursionError while building the kit).
    the_map = _node(rid="map", bounds=(0, 0, 1080, 2154))
    start = _android(
        the_map,
        _sheet(
            _node("android.widget.TextView", "place", "Cafe Nero", clickable=True, bounds=(44, 1300, 900, 1400)),
            _node("android.widget.TextView", "place", "Museum", clickable=True, bounds=(44, 1420, 900, 1520)),
        ),
    )
    details = _android(
        the_map,
        _sheet(
            _node("android.widget.ImageButton", "close", desc="Close", clickable=True, bounds=(950, 1220, 1060, 1320)),
            _node("android.widget.Button", "directions", "Directions", clickable=True, bounds=(44, 1600, 500, 1700)),
        ),
    )
    result, fp = _crawl(
        ("start", start), ("details", details), edges=[("start", "Cafe Nero", "details"), ("details", "Close", "start")]
    )
    names = screen_names(result, PKG)
    assert names == {fp["start"]: "Cafe Nero", fp["details"]: "Directions"}  # over no page: named as untitled screens
    assert {p.title for p in _model(result).pages} == {"Cafe Nero", "Directions"}


def test_option_lists_that_open_each_other_are_named_without_climbing_forever():
    # A language list (the start screen) and a region list, each with a row that opens the other.
    result, fp = _crawl(
        ("language", _popup("English", "Deutsch", "Change region")),
        ("region", _popup("Cyprus", "Germany", "Change language", rid="label")),
        edges=[("language", "Change region", "region"), ("region", "Change language", "language")],
    )
    assert screen_names(result, PKG) == {fp["language"]: "English", fp["region"]: "Cyprus"}


def test_a_journey_whose_last_check_proves_nothing_ends_on_its_page_s_identity():
    # The journey to the More menu ends by checking a row label every row shares (it proves
    # nothing). It used to be cut to the steps before that check — another test's prefix, deduped
    # away — so the kit never tapped More; the menu's identity proves where the journey ends.
    result, _fp = _antennapod_menus()
    fm = _model(result)
    journey = next(c for c in build_test_model(result, app_package=PKG).cases if c.name.endswith("_to_episodes"))
    [built] = _flow_scenarios([journey], fm.pages, [])
    assert built.calls[-2:] == [Call("Queue", "tap", "more"), Call("MoreMenu", "is_displayed")]


def test_a_journey_whose_destination_nothing_proves_is_reported_not_cut_short():
    # NIA: journey_..._to_now_in_android ended by checking "Loading for you…", which no page holds
    # (a busy indicator), on a page with no identity. The check was dropped, the taps before it
    # with it, and what was left was another test's prefix: the journey vanished from the kit and
    # from the generation report.
    result, _fp = _antennapod_menus()
    fm = _model(result)
    journey = next(c for c in build_test_model(result, app_package=PKG).cases if c.name.endswith("_to_episodes"))
    next(p for p in fm.pages if p.name == "MoreMenu").identity = None
    gone = Selector(SelectorStrategy.TEXT, "Loading for you…", score=0.6, description="Loading for you…")
    steps = [*journey.steps[:-1], Step(ActionType.ASSERT, selector=gone, assertion=AssertionType.VISIBLE)]
    skipped: list = []
    assert _flow_scenarios([TestCase(journey.name, steps)], fm.pages, skipped) == []
    assert [sc.name for sc in skipped] == [journey.name]
    assert "'Loading for you…'" in skipped[0].skip

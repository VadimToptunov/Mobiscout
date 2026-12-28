"""Stable screen identity: one screen the user sees is one screen in the crawl and one page in the
kit, whatever the clock says, whatever XCUITest reports as an element's name after a relaunch, and
whichever segment or toggle it shows.

Regressions from the 2026-12-27 live gates, on minimal synthetic fixtures modelled on their dumps:

* IOS-RESTART-FP-DRIFT (ChaosBank iOS): after ``restart_app`` the tab buttons' name switched from
  their label ("Home") to their identifier ("tabBar.home"), so every tab root got a new fingerprint
  and the crawl lost its way back to all of them.
* NNW-2 (NetNewsWire): "Updated Just Now" / "Updated 11 minutes ago" forked one Feeds screen into
  four and became the page's identity, which fails a few minutes after the crawl.
* STATE-VARIANTS-SPLIT-INTO-NUMBERED-SCREENS (ChaosBank Android): the Stocks segment and the frozen
  card became pages "Markets 5" and "Card 6", and Card lost its identity to them.
* AP-8 (AntennaPod): the search screen opened from three tabs became three pages named after the
  empty-state hint "Type a query to search".
"""

import pytest

from framework.codegen.framework_model import build_framework_model, screen_names
from framework.crawler.app_crawler import AppCrawler
from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, Transition
from framework.crawler.parse import parse_screen
from framework.crawler.screen_union import analyze
from framework.crawler.to_codegen import build_test_model
from tests.test_crawler_keyboard_and_settle import RestartingPadDriver, _gaps
from tests.test_crawler_tabs import _BUNDLE, _TABS

PKG = "com.example.bank"
FULL = (0, 0, 1080, 2220)


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


# --- iOS sources ---------------------------------------------------------------------------------


def _xcui(itype, name, label, x, y, w=100, h=44, value=None):
    value_attr = f' value="{value}"' if value is not None else ""
    return (
        f'<XCUIElementType{itype} type="XCUIElementType{itype}"{value_attr} name="{name}" label="{label}" '
        f'enabled="true" visible="true" x="{x}" y="{y}" width="{w}" height="{h}"/>'
    )


def _ios_source(*elements):
    body = "".join(elements)
    return (
        '<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Bank" label="Bank" '
        f'enabled="true" visible="true" x="0" y="0" width="402" height="874">{body}'
        "</XCUIElementTypeApplication></AppiumAUT>"
    )


def _home(tab_names, balance="€4,820.55", payees=("Salary — Acme Corp", "Grocery Store")):
    """ChaosBank iOS Home, trimmed: a heading, a balance with an identifier, activity rows (one
    identifier on every element of a row) and the tab bar, its buttons named ``tab_names``."""
    activity = []
    for i, payee in enumerate(payees):
        y, row = 400 + i * 60, f"home.activity.t0{i + 1}"
        activity += [
            _xcui("StaticText", row, payee, 20, y, value=payee),
            _xcui("StaticText", row, "−€4.80", 300, y, value="−€4.80"),
        ]
    tabs = [
        _xcui("Button", name, label, 25 + i * 95, 795, w=95, h=54, value="1" if i == 0 else None)
        for i, (name, label) in enumerate(zip(tab_names, ("Home", "Markets", "Portfolio", "Card")))
    ]
    return _ios_source(
        _xcui("StaticText", "Home", "Home", 20, 60, value="Home"),
        _xcui("StaticText", "home.totalBalance", balance, 20, 120, value=balance),
        _xcui("Button", "home.quickAction.transfer", "Transfer", 20, 200),
        *activity,
        _xcui("TabBar", "Tab Bar", "Tab Bar", 0, 791, w=402, h=83),
        *tabs,
    )


_LABELS = ("Home", "Markets", "Portfolio", "Card")
_IDENTIFIERS = ("tabBar.home", "tabBar.markets", "tabBar.portfolio", "tabBar.card")


# --- IOS-RESTART-FP-DRIFT ------------------------------------------------------------------------


def test_a_tab_bar_that_reports_identifiers_after_a_restart_is_the_same_screen():
    # rerun/src-before-restart.xml vs src-after-restart.xml: only the tab buttons' name changed,
    # from the label to the identifier. Every root read as a new screen after the restart.
    before, after = parse_screen(_home(_LABELS)), parse_screen(_home(_IDENTIFIERS))
    assert [e.resource_id for e in after.elements[-4:]] == list(_IDENTIFIERS)
    assert before.fingerprint == after.fingerprint


def test_another_label_is_still_another_screen():
    # Keyed by the label, a tab bar with other tabs is still another screen.
    other = ("Home", "Search", "Portfolio", "Card")
    renamed = parse_screen(_home(_LABELS).replace('label="Markets"', 'label="Search"'))
    assert renamed.fingerprint != parse_screen(_home(_LABELS)).fingerprint
    assert [e.content_desc for e in renamed.elements[-4:]] == list(other)


def test_values_and_rows_keep_their_identifiers():
    # A balance is keyed by its identifier, not its amount; activity rows by their identifier,
    # not the payee: new data on the same Home is the same screen.
    base = parse_screen(_home(_LABELS))
    assert parse_screen(_home(_LABELS, balance="€5,000.00")).fingerprint == base.fingerprint
    assert parse_screen(_home(_LABELS, payees=("Coffee Roasters", "Transfer to Alex"))).fingerprint == base.fingerprint


class IdentifiersAfterRestartDriver(RestartingPadDriver):
    """The live ChaosBank iOS shape: a number pad stuck over the tab bar on Card makes the crawl
    restart the app, and from then on each tab button's name is its identifier ("tabBar.home"),
    its label unchanged."""

    def __init__(self):
        super().__init__()
        self.restarted = False

    def restart_app(self):
        self.restarted = True
        return super().restart_app()

    def page_source(self):
        source = super().page_source()
        if self.restarted:
            for _type, name, _x in _TABS:
                source = source.replace(f'name="{name}" label="{name}"', f'name="tabBar.{name.lower()}" label="{name}"')
        return source


def test_a_restart_that_renames_the_tabs_loses_no_section():
    driver = IdentifiersAfterRestartDriver()
    result = AppCrawler(driver, _BUNDLE, max_steps=80, max_depth=8).crawl()
    assert driver.restarts >= 1
    assert not _gaps(result, "lost_navigation")
    assert {"home", "markets", "portfolio", "card", "eur_detail"} <= driver.visited


# --- NNW-2 ---------------------------------------------------------------------------------------


def _feeds(updated, filter_label="Filter Read Feeds"):
    """NetNewsWire's Feeds list, trimmed: no accessibility identifiers (XCUITest names each element
    by its label), a toolbar filter toggle, feed cells and the "Updated …" status line."""
    return _ios_source(
        _xcui("StaticText", "Feeds", "Feeds", 20, 60, value="Feeds"),
        _xcui("Button", filter_label, filter_label, 340, 60, w=44),
        _xcui("Cell", "Daring Fireball", "Daring Fireball", 0, 160, w=402),
        _xcui("Cell", "Six Colors", "Six Colors", 0, 220, w=402),
        _xcui("StaticText", updated, updated, 120, 780, w=160, value=updated),
        _xcui("Button", "Settings", "Settings", 20, 780, w=44),
    )


def test_a_relative_time_does_not_fork_the_screen():
    fps = {parse_screen(_feeds(updated)).fingerprint for updated in ("Updated Just Now", "Updated 11 minutes ago")}
    assert len(fps) == 1


def _result(*screens, edges=()):
    result = CrawlResult()
    for fp, screen in screens:
        screen.fingerprint = fp
        result.screens[fp] = screen
    for src, element, dst in edges:
        result.transitions.append(Transition(src, element, dst))
    return result


def _framework(result, package=PKG):
    return build_framework_model(result, build_test_model(result, package), package)


def test_a_relative_time_is_never_a_page_identity():
    # The status line is the only text no other screen shows: master made it FeedsPage.IDENTITY,
    # and "Given I am on the Feeds screen" failed minutes after the crawl.
    feeds = parse_screen(_feeds("Updated Just Now"))
    settings = parse_screen(
        _ios_source(
            _xcui("StaticText", "Settings", "Settings", 20, 60, value="Settings"),
            _xcui("Button", "Feeds", "Feeds", 20, 120),
            _xcui("Cell", "Daring Fireball", "Daring Fireball", 0, 160, w=402),
            _xcui("Cell", "Six Colors", "Six Colors", 0, 220, w=402),
            _xcui("Button", "Filter Read Feeds", "Filter Read Feeds", 340, 60, w=44),
        )
    )
    tap = next(e for e in feeds.elements if e.content_desc == "Settings")
    fm = _framework(_result(("feeds", feeds), ("settings", settings), edges=[("feeds", tap, "settings")]), "")
    page = next(p for p in fm.pages if p.fingerprint == "feeds")
    assert page.identity is None or "updated" not in page.identity
    assert all("Updated" not in p.title for p in fm.pages)


def test_a_toggle_flipped_both_ways_is_one_feeds_page():
    # NNW rerun screens 1 <-> 2: the filter toggle relabels itself ("Selected - Filter Read
    # Feeds"), at the same place; tapped both ways it is one Feeds screen, not "Feeds 2".
    shown, filtered = parse_screen(_feeds("Updated Just Now")), parse_screen(
        _feeds("Updated Just Now", "Selected - Filter Read Feeds")
    )
    assert shown.fingerprint != filtered.fingerprint  # the toggle's label is its name: two crawl states
    on = next(e for e in shown.elements if e.content_desc == "Filter Read Feeds")
    off = next(e for e in filtered.elements if e.content_desc.startswith("Selected"))
    result = _result(
        ("shown", shown), ("filtered", filtered), edges=[("shown", on, "filtered"), ("filtered", off, "shown")]
    )
    assert screen_names(result, "") == {"shown": "Feeds", "filtered": "Feeds"}
    assert [p.name for p in _framework(result, "").pages] == ["Feeds"]


# --- STATE-VARIANTS-SPLIT-INTO-NUMBERED-SCREENS --------------------------------------------------


def _android(rid="", text="", desc="", clk=False, bounds=(0, 200, 1080, 300), cls="android.view.View"):
    return CrawlElement(rid, text, desc, cls, clk, bounds, package=PKG)


def _tab_bar():
    return [
        _android(f"tabBar.{name}", clk=True, bounds=(i * 270, 2050, i * 270 + 270, 2200))
        for i, name in enumerate(("home", "markets", "portfolio", "card"))
    ]


def _markets(*assets):
    """ChaosBank Android Markets (Compose testTags): its root, heading, three segments, one row per
    asset (an id per row, a price under it) and the tab bar."""
    rows = []
    for i, asset in enumerate(assets):
        top = 500 + i * 190
        rows += [
            _android(f"markets.asset.{asset}", clk=True, bounds=(72, top, 1008, top + 188)),
            _android(text=asset, cls="android.widget.TextView", bounds=(94, top + 28, 220, top + 94)),
            _android(
                f"markets.asset.{asset}.price",
                text="$1.00",
                cls="android.widget.TextView",
                bounds=(800, top + 28, 986, top + 94),
            ),
        ]
    segments = [
        _android(f"markets.segment.{name}", clk=True, bounds=(40 + i * 340, 300, 360 + i * 340, 420))
        for i, name in enumerate(("watchlist", "stocks", "crypto"))
    ]
    return CrawlScreen(
        "",
        [
            _android("markets.root", bounds=FULL),
            _android(text="Markets", cls="android.widget.TextView", bounds=(40, 150, 600, 250)),
            *segments,
            *rows,
            *_tab_bar(),
        ],
        platform="android",
        toolkit="compose",
    )


def _card(frozen):
    badge = [_android("card.frozenBadge", text="FROZEN", cls="android.widget.TextView", bounds=(835, 335, 953, 401))]
    return CrawlScreen(
        "",
        [
            _android("card.root", bounds=FULL),
            _android(text="Card", cls="android.widget.TextView", bounds=(40, 150, 600, 250)),
            *(badge if frozen else []),
            _android("card.freezeToggle", clk=True, bounds=(838, 945, 981, 1077)),
            _android("card.onlinePaymentsToggle", clk=True, bounds=(838, 1100, 981, 1232)),
            _android(
                "card.showPin", text="Show PIN", clk=True, cls="android.widget.Button", bounds=(40, 1300, 1040, 1400)
            ),
            *_tab_bar(),
        ],
        platform="android",
        toolkit="compose",
    )


def _home_android():
    return CrawlScreen(
        "",
        [
            _android("home.root", bounds=FULL),
            _android(text="Home", cls="android.widget.TextView", bounds=(40, 150, 600, 250)),
            _android("home.send", text="Send", clk=True, cls="android.widget.Button", bounds=(40, 400, 520, 500)),
            *_tab_bar(),
        ],
        platform="android",
        toolkit="compose",
    )


def _chaosbank_android():
    """The gate's crawl, trimmed: Markets <-> Stocks by segment taps, Card <-> frozen Card by the
    freeze toggle, and the tab taps between them."""
    home, watchlist, stocks = _home_android(), _markets("AAPL", "NVDA", "BTC"), _markets("AAPL", "MSFT", "NVDA", "TSLA")
    card, frozen = _card(False), _card(True)

    def el(screen, rid):
        return next(e for e in screen.elements if e.resource_id == rid)

    return _result(
        ("home", home),
        ("markets", watchlist),
        ("card", card),
        ("markets_stocks", stocks),
        ("card_frozen", frozen),
        edges=[
            ("home", el(home, "tabBar.markets"), "markets"),
            ("markets", el(watchlist, "markets.segment.stocks"), "markets_stocks"),
            ("markets_stocks", el(stocks, "markets.segment.watchlist"), "markets"),
            ("markets", el(watchlist, "tabBar.card"), "card"),
            ("card", el(card, "card.freezeToggle"), "card_frozen"),
            ("card_frozen", el(frozen, "card.freezeToggle"), "card"),
            ("card", el(card, "tabBar.home"), "home"),
        ],
    )


def test_a_segment_and_a_toggle_are_states_of_their_screen_not_numbered_pages():
    result = _chaosbank_android()
    assert screen_names(result, PKG) == {
        "home": "Home",
        "markets": "Markets",
        "card": "Card",
        "markets_stocks": "Markets",
        "card_frozen": "Card",
    }
    fm = _framework(result)
    assert [p.name for p in fm.pages] == ["Home", "Markets", "Card"]


def test_one_page_holds_the_locators_of_every_state():
    # Owner rule: one page per logical screen, with a selector for every element that can appear
    # on it — the Watchlist's BTC row and the Stocks' MSFT row, the frozen card's badge.
    fm = _framework(_chaosbank_android())
    markets, card = fm.page("Markets"), fm.page("Card")
    values = {e.selector.value for e in markets.elements}
    assert {'//*[@resource-id="markets.asset.BTC"]', '//*[@resource-id="markets.asset.MSFT"]'} <= values
    assert any("card.frozenBadge" in e.selector.value for e in card.elements)


def test_a_page_in_several_states_is_proved_by_what_every_state_shows():
    # Master: Card had no identity (card.root also on "Card 6") and both Card tests were skipped;
    # Markets and "Markets 5" were proved by a data row (BTC / MSFT). The frozen badge is only on
    # one state, so it proves nothing about the other.
    fm = _framework(_chaosbank_android())
    card, markets = fm.page("Card").identity, fm.page("Markets").identity
    assert card is not None and "frozen" not in card
    assert markets is not None and "asset" not in markets
    assert not [sc for sc in fm.skipped if "Card" in sc.skip or "Markets" in sc.skip]


def test_a_segment_tap_does_not_navigate():
    fm = _framework(_chaosbank_android())
    stocks = next(e for e in fm.page("Markets").elements if "markets.segment.stocks" in e.selector.value)
    assert stocks.navigates_to is None


def test_a_one_way_tap_to_a_look_alike_is_no_proof():
    # The tap went one way only: nothing shows the user can flip it back, so the states stay apart.
    result = _chaosbank_android()
    result.transitions = [t for t in result.transitions if t[0] != "markets_stocks"]
    assert len({p.name for p in _framework(result).pages}) == 4


def test_tabs_flipped_both_ways_under_one_host_root_stay_apart():
    # Tabs under one host root, tapped both ways, each tab bar item still where it was: the tab bar
    # swaps the whole body, so the controls differ — two screens.
    def tab(*body):
        return CrawlScreen(
            "",
            [
                _android("tabs.root", bounds=FULL),
                _android(text="MyBank", cls="android.widget.TextView", bounds=(40, 60, 600, 140)),
                *body,
                _android("tabs.home", text="Home", clk=True, cls="android.widget.Button", bounds=(0, 2050, 540, 2200)),
                _android(
                    "tabs.cards", text="Cards", clk=True, cls="android.widget.Button", bounds=(540, 2050, 1080, 2200)
                ),
            ],
            platform="android",
        )

    home = tab(_android("home.send", text="Send", clk=True, cls="android.widget.Button", bounds=(40, 400, 520, 500)))
    cards = tab(
        _android("cards.add", text="Add card", clk=True, cls="android.widget.Button", bounds=(40, 400, 1040, 500))
    )
    result = _result(
        ("home", home),
        ("cards", cards),
        edges=[("home", home.elements[-1], "cards"), ("cards", cards.elements[-2], "home")],
    )
    assert len(analyze(result, PKG).groups) == 2


def test_wizard_steps_with_next_and_back_in_place_stay_apart():
    # Next and Back sit at the same place on both steps and were tapped both ways, but the steps
    # ask for other fields: two screens.
    def step(*fields):
        inputs = [
            _android(
                f"signup.{name}",
                clk=True,
                cls="android.widget.EditText",
                bounds=(0, 400 + i * 120, 1080, 500 + i * 120),
            )
            for i, name in enumerate(fields)
        ]
        return CrawlScreen(
            "",
            [
                _android("signup.root", bounds=FULL),
                _android(text="Create account", cls="android.widget.TextView", bounds=(0, 150, 1080, 250)),
                *inputs,
                _android(
                    "signup.next", text="Next", clk=True, cls="android.widget.Button", bounds=(0, 1800, 1080, 1900)
                ),
                _android(
                    "signup.back", text="Back", clk=True, cls="android.widget.Button", bounds=(0, 1950, 1080, 2050)
                ),
            ],
            platform="android",
        )

    one, two = step("name", "email"), step("password", "confirm")
    result = _result(
        ("one", one), ("two", two), edges=[("one", one.elements[-2], "two"), ("two", two.elements[-1], "one")]
    )
    assert len(analyze(result, PKG).groups) == 2


# --- AP-8 ----------------------------------------------------------------------------------------

_AP = "de.danoeh.antennapod"


def _ap(rid="", text="", desc="", clk=False, bounds=(0, 200, 1080, 300), cls="android.widget.FrameLayout"):
    return CrawlElement(f"{_AP}:id/{rid}" if rid else "", text, desc, cls, clk, bounds, package=_AP)


def _bottom_nav(selected):
    """AntennaPod's bottom navigation: the selected tab is no control, and its label is the large
    label view, the others' the small one."""
    out = [_ap("bottomNavigationView", bounds=(0, 1978, 1080, 2154))]
    for i, name in enumerate(("Home", "Queue", "Inbox", "Subscriptions")):
        x = i * 270
        out.append(
            _ap(f"bottom_navigation_{name.lower()}", desc=name, clk=name != selected, bounds=(x, 1978, x + 270, 2154))
        )
        label = "navigation_bar_item_large_label_view" if name == selected else "navigation_bar_item_small_label_view"
        out.append(_ap(label, text=name, cls="android.widget.TextView", bounds=(x + 60, 2077, x + 210, 2121)))
    return out


def _ap_tab(name, body):
    return CrawlScreen(
        "",
        [
            _ap("toolbar", bounds=(0, 66, 1080, 242), cls="android.view.ViewGroup"),
            _ap(text=name, cls="android.widget.TextView", bounds=(44, 113, 400, 195)),
            _ap("action_search", desc="Search", clk=True, cls="android.widget.Button", bounds=(837, 88, 969, 220)),
            *body,
            *_bottom_nav(name),
        ],
        platform="android",
    )


def _ap_search(selected, chip=None):
    chip_els = (
        [_ap("tag_chip", text=chip, clk=True, cls="android.widget.Button", bounds=(28, 242, 270, 374))] if chip else []
    )
    return CrawlScreen(
        "",
        [
            _ap("toolbar", bounds=(0, 66, 1080, 242), cls="android.view.ViewGroup"),
            _ap(desc="Collapse", clk=True, cls="android.widget.ImageButton", bounds=(0, 77, 154, 231)),
            _ap(
                "search_src_text",
                text="Search",
                clk=True,
                cls="android.widget.AutoCompleteTextView",
                bounds=(286, 104, 1058, 203),
            ),
            *chip_els,
            _ap(
                "emptyViewTitle",
                text="Type a query to search",
                cls="android.widget.TextView",
                bounds=(319, 977, 760, 1036),
            ),
            *_bottom_nav(selected),
        ],
        platform="android",
    )


def _antennapod():
    """Home, Queue, Inbox and Subscriptions, and Search opened from the last three (from Queue
    with a filter chip for the queue)."""
    tabs = {
        "Home": _ap_tab(
            "Home", [_ap("welcomeContainer", text="Welcome to AntennaPod!", cls="android.widget.TextView")]
        ),
        "Queue": _ap_tab("Queue", [_ap("queue_list", cls="androidx.recyclerview.widget.RecyclerView")]),
        "Inbox": _ap_tab("Inbox", [_ap("inbox_list", cls="androidx.recyclerview.widget.RecyclerView")]),
        "Subscriptions": _ap_tab("Subscriptions", [_ap("subscriptions_grid", cls="android.widget.GridView")]),
    }
    searches = {
        "search_queue": _ap_search("Queue", chip="Queue"),
        "search_inbox": _ap_search("Inbox"),
        "search_subscriptions": _ap_search("Subscriptions"),
    }

    def control(screen, rid):
        return next(e for e in screen.elements if e.resource_id.endswith(f"/{rid}"))

    edges = [
        ("Home", control(tabs["Home"], f"bottom_navigation_{n.lower()}"), n)
        for n in ("Queue", "Inbox", "Subscriptions")
    ]
    for tab_name in ("Queue", "Inbox", "Subscriptions"):
        search = f"search_{tab_name.lower()}"
        edges.append((tab_name, control(tabs[tab_name], "action_search"), search))
        edges.append((search, searches[search].elements[1], tab_name))
    return _result(*tabs.items(), *searches.items(), edges=edges)


def test_one_search_screen_opened_from_three_tabs_is_one_search_page():
    result = _antennapod()
    names = screen_names(result, _AP)
    assert {names[fp] for fp in ("search_queue", "search_inbox", "search_subscriptions")} == {"Search"}
    fm = _framework(result, _AP)
    assert [p.name for p in fm.pages] == ["Home", "Queue", "Inbox", "Subscriptions", "Search"]
    search = fm.page("Search")
    assert any(e.selector.value.endswith("/tag_chip") for e in search.elements)  # the chip shown from Queue
    assert search.identity is not None


def test_an_empty_state_hint_never_names_a_screen():
    names = screen_names(_antennapod(), _AP)
    assert not any("query" in name.lower() for name in names.values())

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
from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, Transition, is_relative_time
from framework.crawler.parse import parse_screen
from framework.crawler.screen_union import analyze
from framework.crawler.to_codegen import build_test_model
from tests.test_crawler_keyboard_and_settle import RestartingPadDriver, _gaps
from tests.test_crawler_tabs import _BUNDLE, _TABS, _tabbar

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
        _in_tab_bar("".join(tabs)),
    )


def _in_tab_bar(buttons):
    """``buttons`` inside an XCUIElementTypeTabBar, as XCUITest reports a SwiftUI TabView's."""
    return (
        '<XCUIElementTypeTabBar type="XCUIElementTypeTabBar" name="Tab Bar" label="Tab Bar" enabled="true" '
        f'visible="true" x="0" y="791" width="402" height="83">{buttons}</XCUIElementTypeTabBar>'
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


@pytest.mark.parametrize(
    "ident, before, after",
    [
        ("card.pinButton", "Show PIN", "Hide PIN"),
        ("card.kycStatus", "Identity verified", "Verification pending"),
        ("home.greeting", "Good morning, Alex", "Good evening, Alex"),
        ("player.playPause", "Play", "Pause"),
    ],
)
def test_an_identified_element_whose_label_follows_state_keeps_the_screen(ident, before, after):
    # Outside the tab bar an element is keyed by its identifier: a label that follows state, data
    # or the time of day forks no screen. Keyed by the label, a greeting that changed between the
    # first pass and a restart drifted the root's fingerprint, the very drift _reanchor rejects.
    def card(label):
        return parse_screen(
            _ios_source(_xcui("StaticText", "Card", "Card", 20, 60), _xcui("Button", ident, label, 20, 300))
        )

    assert card(before).fingerprint == card(after).fingerprint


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
        source = super().page_source().replace(_tabbar(), _in_tab_bar(_tabbar()))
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
    # A tab recorded before the restart is still found on the bar after it, by its label: the tab
    # taps that re-anchored the crawl after the restart are recorded as edges (they were not when
    # the crawler looked the tab up by its name, which the restart changed).
    assert {t.element.resource_id for t in result.transitions} & {f"tabBar.{name.lower()}" for _t, name, _x in _TABS}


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


@pytest.mark.parametrize(
    "first, later",
    [
        ("Updated 1h ago", "Updated 5m ago"),
        ("Updated Yesterday", "Updated Just Now"),
        ("Next sync in 5 minutes", "Next sync in an hour"),
        ("Updated a few minutes ago", "Updated 2 days ago"),
    ],
)
def test_short_and_future_relative_times_do_not_fork_the_screen(first, later):
    assert parse_screen(_feeds(first)).fingerprint == parse_screen(_feeds(later)).fingerprint
    assert is_relative_time(first) and is_relative_time(later)


@pytest.mark.parametrize("name", ["Today", "Sign in", "Step 1 of 3", "3 ways to pay", "Join in a moment"])
def test_a_name_is_no_relative_time(name):
    # NetNewsWire's "Today" feed is a screen's name, not the clock.
    assert not is_relative_time(name)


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
    assert screen_names(result, "") == {"shown": "Feeds", "filtered": "Feeds (state 2)"}
    assert [p.name for p in _framework(result, "").pages] == ["Feeds"]


def test_a_toggle_that_moves_a_point_when_flipped_is_still_one_page():
    # NNW rerun, Today: the filter toggle sat at y=65 and, flipped, at y=66. Exact places kept
    # Today / "Today 4" / "Today 7" apart although the toggle was flipped both ways.
    shown = parse_screen(_feeds("Updated Just Now"))
    filtered = parse_screen(
        _feeds("Updated Just Now", "Selected - Filter Read Feeds").replace('x="340" y="60"', 'x="340" y="61"')
    )
    on = next(e for e in shown.elements if e.content_desc == "Filter Read Feeds")
    off = next(e for e in filtered.elements if e.content_desc.startswith("Selected"))
    assert on.bounds != off.bounds
    result = _result(
        ("shown", shown), ("filtered", filtered), edges=[("shown", on, "filtered"), ("filtered", off, "shown")]
    )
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
    # The reports list every recorded state (the graph, the coverage table): the second state of
    # a page is named as one, so two rows never read the same, nor as a page of their own.
    assert screen_names(result, PKG) == {
        "home": "Home",
        "markets": "Markets",
        "card": "Card",
        "markets_stocks": "Markets (state 2)",
        "card_frozen": "Card (state 2)",
    }
    fm = _framework(result)
    assert [p.name for p in fm.pages] == ["Home", "Markets", "Card"]


def test_one_page_holds_the_locators_of_every_state():
    # Owner rule: one page per logical screen, with a selector for every element that can appear
    # on it — the Watchlist's BTC row and the Stocks' MSFT row, the frozen card's badge.
    fm = _framework(_chaosbank_android())
    markets, card = fm.page("Markets"), fm.page("Card")
    # The rows are data: one collection holds them all, whichever segment showed them.
    rows = next(e for e in markets.elements if e.collection)
    assert rows.selector.value.startswith('//*[starts-with(@resource-id, "markets.asset.")')
    assert {"markets.asset.BTC", "markets.asset.MSFT"} <= {s.resource_id for s in rows.sources}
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


def test_the_reports_never_list_two_screens_under_one_name():
    # The graph and the coverage table are per recorded state. Named "Markets" twice and "Card"
    # twice, they read as duplicates; named "Markets 5" they read as pages the kit does not have.
    from framework.crawler.graph import build_graph

    names = [node.name for node in build_graph(_chaosbank_android(), PKG).nodes]
    assert len(names) == len(set(names))
    assert {"Markets (state 2)", "Card (state 2)"} <= set(names)


def _stocks(prices, tab_bar=True):
    """Markets on Stocks (ChaosBank iOS fixture screens 3 and 4): its root, the segment strip, one
    row per asset with a price that moves between two reads, and the tab bar unless it was not
    reported yet."""
    rows = []
    for i, (asset, price) in enumerate(prices):
        top = 500 + i * 190
        rows += [
            _android(f"markets.asset.{asset}", clk=True, bounds=(72, top, 1008, top + 188)),
            _android(text=asset, cls="android.widget.TextView", bounds=(94, top + 28, 220, top + 94)),
            _android(
                f"markets.asset.{asset}.price",
                text=price,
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
            *(_tab_bar() if tab_bar else []),
        ],
        platform="android",
        toolkit="compose",
    )


def test_states_tapped_back_and_forth_that_differ_only_in_values_are_one_page():
    # ChaosBank iOS, Markets 3 <-> 4: a tap on the tab bar strip went there and back, and all
    # Stocks shows of its own is the same bar the prices. Kept apart, "Markets 4" and Markets
    # proved each other's root and neither had an identity.
    home, card = _home_android(), _card(False)
    before = _stocks([("AAPL", "$190.88"), ("MSFT", "$414.67")])
    after = _stocks([("AAPL", "$192.04"), ("MSFT", "$415.22")], tab_bar=False)
    strip = next(e for e in before.elements if e.resource_id == "tabBar.markets")
    result = _result(
        ("home", home),
        ("stocks", before),
        ("stocks_again", after),
        ("card", card),
        edges=[
            ("home", home.elements[-3], "stocks"),
            ("stocks", strip, "stocks_again"),
            ("stocks_again", after.elements[2], "stocks"),
            ("stocks", before.elements[-1], "card"),
        ],
    )
    assert "tapped back and forth" in " ".join(analyze(result, PKG).report)
    fm = _framework(result)
    assert [p.name for p in fm.pages] == ["Home", "Markets", "Card"]
    assert fm.page("Markets").identity is not None


def test_states_tapped_back_and_forth_that_name_other_things_stay_apart():
    # A tap there and back between two accounts, by a control that moves (so no in-place flip):
    # their names differ, not just their values, so nothing shows one screen.
    def account(name, balance, switch_top):
        return CrawlScreen(
            "",
            [
                _android("account.root", bounds=FULL),
                _android("account.name", text=name, cls="android.widget.TextView", bounds=(40, 150, 600, 250)),
                _android("account.balance", text=balance, cls="android.widget.TextView", bounds=(40, 300, 600, 400)),
                _android("account.switch", clk=True, bounds=(900, switch_top, 1040, switch_top + 100)),
            ],
            platform="android",
        )

    eur, usd = account("EUR Main", "€4,820.55", 150), account("USD Savings", "$12,750.00", 1500)
    result = _result(
        ("eur", eur), ("usd", usd), edges=[("eur", eur.elements[-1], "usd"), ("usd", usd.elements[-1], "eur")]
    )
    assert len(analyze(result, PKG).groups) == 2


def test_chaosbank_ios_markets_is_one_page_with_an_identity():
    # The repo's real ChaosBank iOS crawl, through the page model the kit is built from.
    from tests.test_screen_union import _load

    result, package = _load("ios")
    fm = _framework(result, package)
    markets = [p for p in fm.pages if p.title == "Markets"]
    assert [(p.name, p.identity) for p in markets] in (
        [("Markets", "markets_root")],
        [("Markets", "markets")],  # its title, located apart from the Markets tab by its type
    )
    identity = markets[0].element(markets[0].identity).selector.value
    assert identity in ("markets.root", '//*[@name="Markets" and @type="XCUIElementTypeNavigationBar"]')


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


def _antennapod(search_from=("Queue", "Inbox", "Subscriptions")):
    """Home, Queue, Inbox and Subscriptions, and Search opened from each tab of ``search_from``
    (from Queue with a filter chip for the queue)."""
    tabs = {
        "Home": _ap_tab(
            "Home", [_ap("welcomeContainer", text="Welcome to AntennaPod!", cls="android.widget.TextView")]
        ),
        "Queue": _ap_tab("Queue", [_ap("queue_list", cls="androidx.recyclerview.widget.RecyclerView")]),
        "Inbox": _ap_tab("Inbox", [_ap("inbox_list", cls="androidx.recyclerview.widget.RecyclerView")]),
        "Subscriptions": _ap_tab("Subscriptions", [_ap("subscriptions_grid", cls="android.widget.GridView")]),
    }
    searches = {
        f"search_{name.lower()}": _ap_search(name, chip="Queue" if name == "Queue" else None) for name in search_from
    }

    def control(screen, rid):
        return next(e for e in screen.elements if e.resource_id.endswith(f"/{rid}"))

    edges = [
        ("Home", control(tabs["Home"], f"bottom_navigation_{n.lower()}"), n)
        for n in ("Queue", "Inbox", "Subscriptions")
    ]
    for tab_name in search_from:
        search = f"search_{tab_name.lower()}"
        edges.append((tab_name, control(tabs[tab_name], "action_search"), search))
        edges.append((search, searches[search].elements[1], tab_name))
    return _result(*tabs.items(), *searches.items(), edges=edges)


def test_one_search_screen_opened_from_three_tabs_is_one_search_page():
    result = _antennapod()
    names = screen_names(result, _AP)
    # One page; the reports, per recorded state, name the others as its states.
    assert [names[fp] for fp in ("search_queue", "search_inbox", "search_subscriptions")] == [
        "Search",
        "Search (state 2)",
        "Search (state 3)",
    ]
    fm = _framework(result, _AP)
    assert [p.name for p in fm.pages] == ["Home", "Queue", "Inbox", "Subscriptions", "Search"]
    search = fm.page("Search")
    assert any(e.selector.value.endswith("/tag_chip") for e in search.elements)  # the chip shown from Queue
    assert search.identity is not None


def test_the_search_opened_from_home_is_the_search_page_too():
    # AP-8 on the AntennaPod rerun: Search opened from Home, where Home's own tab is the selected
    # one, stayed a page of its own named after that tab ("Home 6"), and neither it nor Search had an
    # identity. Home's tab is a control on fewer screens than it is selected on, so whether its label
    # counts as a chrome control depends on how the crawl's screens are counted: the selected tab's
    # label is a bar label because it repeats the label of the tab around it.
    result = _antennapod(search_from=("Home", "Queue", "Inbox", "Subscriptions"))
    names = screen_names(result, _AP)
    assert not any(name.startswith("Home") for fp, name in names.items() if fp.startswith("search_"))
    fm = _framework(result, _AP)
    assert [p.name for p in fm.pages] == ["Home", "Queue", "Inbox", "Subscriptions", "Search"]
    assert fm.page("Search").identity is not None


def test_a_list_data_item_is_never_a_page_identity():
    # The brief: an identity is never a data value. On the ChaosBank Android crawl master and the
    # first cut of this fix proved Transactions by transaction t01 (and its search result by t09),
    # which is gone once the account has newer ones.
    from tests.test_screen_union import _load

    result, package = _load("android")
    identities = [p.identity for p in _framework(result, package).pages if p.identity]
    assert identities and not [i for i in identities if "row" in i]


def test_a_menu_row_still_proves_its_page():
    # Rows that show names, not values (AntennaPod's "More" list): the next run lists the same.
    def menu_row(i, name):
        return _ap(
            "titleLabel", text=name, cls="android.widget.TextView", bounds=(591, 938 + i * 132, 1000, 997 + i * 132)
        )

    more = CrawlScreen(
        "", [menu_row(i, name) for i, name in enumerate(("Episodes", "Downloads", "Settings"))], platform="android"
    )
    home = _ap_tab("Home", [_ap("welcomeContainer", text="Welcome to AntennaPod!", cls="android.widget.TextView")])
    tap = next(e for e in home.elements if e.resource_id.endswith("/bottom_navigation_queue"))
    fm = _framework(_result(("home", home), ("more", more), edges=[("home", tap, "more")]), _AP)
    assert next(p for p in fm.pages if p.fingerprint == "more").identity is not None


def test_an_empty_state_hint_never_names_a_screen():
    names = screen_names(_antennapod(), _AP)
    assert not any("query" in name.lower() for name in names.values())

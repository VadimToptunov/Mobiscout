"""A Back test opens the screen from the parent Back returned to.

Back goes to the screen a screen was opened from. A screen the crawl opened from two parents
(an asset detail from Markets and from Home, nowinandroid's Settings from For you and from
Saved: NIA-13) has one fingerprint and one shortest path, so a Back test that reached it by that
path asserted the other parent after Back, and always failed. Each test now opens the screen from
its own parent, and a parent the crawl has no tap from is no test.
"""

import pytest

from framework.codegen.ir import ActionType
from framework.crawler.graph import back_navigation_cases
from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, Transition

PKG = "com.x"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(rid, text="", clk=False, bounds=(55, 187, 1025, 285)):
    return CrawlElement(rid, text, "", "android.widget.TextView", clk, bounds, package=PKG)


def _screen(fp, title, *controls):
    return CrawlScreen(fp, [_el(f"{fp}.title", title), *controls], "android")


def _crawl(back_returns):
    """Home opens Markets and, by its watchlist row, the BTC detail; Markets opens it too; Card
    has no way to it."""
    home_btc = _el("home.btcRow", "Watchlist", clk=True, bounds=(55, 600, 1025, 700))
    to_markets = _el("tab.markets", "Markets", clk=True, bounds=(300, 2000, 500, 2100))
    to_card = _el("tab.card", "Card", clk=True, bounds=(600, 2000, 800, 2100))
    markets_btc = _el("markets.btcRow", "Bitcoin", clk=True, bounds=(55, 800, 1025, 900))
    result = CrawlResult(
        screens={
            "home": _screen("home", "Home", home_btc, to_markets, to_card),
            "markets": _screen("markets", "Markets", markets_btc),
            "card": _screen("card", "Card"),
            "asset": _screen("asset", "BTC"),
        }
    )
    result.transitions += [
        Transition("home", to_markets, "markets"),
        Transition("home", to_card, "card"),
        Transition("home", home_btc, "asset"),
        Transition("markets", markets_btc, "asset"),
    ]
    result.back_returns = list(back_returns)
    return result


def _taps(case):
    return [s.selector.value for s in case.steps if s.action == ActionType.TAP]


def _asserted_after_back(case):
    back = next(i for i, s in enumerate(case.steps) if s.action == ActionType.BACK)
    return case.steps[back + 1].selector.value


def test_a_screen_opened_from_two_parents_is_opened_from_each_for_its_back_test():
    cases = back_navigation_cases(_crawl([("asset", "markets"), ("asset", "home")]), PKG)
    by_parent = {_asserted_after_back(c): _taps(c) for c in cases}
    # Back to Markets: open Markets, then BTC from it — not the shorter way, by Home's watchlist.
    assert by_parent['//*[@resource-id="markets.title"]'] == [
        '//*[@resource-id="tab.markets"]',
        '//*[@resource-id="markets.btcRow"]',
    ]
    # Back to Home: its own shortest path, which enters BTC from Home.
    assert by_parent['//*[@resource-id="home.title"]'] == ['//*[@resource-id="home.btcRow"]']


def test_a_parent_the_crawl_never_opened_the_screen_from_is_no_back_test():
    # Back from BTC was seen to land on Card, but no tap on Card opened BTC: no way to set it up.
    assert back_navigation_cases(_crawl([("asset", "card")]), PKG) == []

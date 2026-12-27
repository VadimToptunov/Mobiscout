"""The iOS tab bar is a container; its tab Buttons are what a crawl taps and what a kit drives.

Live gate (ChaosBank, 2026-12-20): XCUIElementTypeTabBar counted as tappable, so the crawl
tapped the bar at its centre — the seam between the Markets and Portfolio tabs — and the kit
got ``tap_tab_bar()`` as the first step of ~15 tests, "Tab Bar" self-loops on every section and
names like ``test_journey_from_tab_bar_to_tab_bar_2``. Portfolio and Card were never reached,
because the bar tap always landed on Markets.

The fixture is the gate crawl's own Home and Markets screens (tests/fixtures/ios_tab_bar).
"""

import json
from pathlib import Path
from xml.sax.saxutils import quoteattr

import pytest

from framework.crawler.app_crawler import AppCrawler
from framework.crawler.parse import parse_screen
from framework.crawler.pipeline import build_kit

_FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "ios_tab_bar" / "chaosbank_ios_tabs.json").read_text())
_APP = _FIXTURE["app_package"]
_TABS = ("Home", "Markets", "Portfolio", "Card")
_BAR_CENTRE = (201, 832)  # the TabBar [0, 791, 402, 874]: inside both Markets and Portfolio


def _xml(rows, title=None):
    """Rebuild the XCUITest page source from the fixture rows (parents precede children)."""
    children = {i: [] for i in range(-1, len(rows))}
    for i, row in enumerate(rows):
        children[row[5]].append(i)

    def node(i):
        itype, name, value, label, enabled, _parent, (x1, y1, x2, y2) = rows[i]
        attrs = (
            f"type={quoteattr('XCUIElementType' + itype)} name={quoteattr(name)} value={quoteattr(value)} "
            f'label={quoteattr(label)} enabled={quoteattr(str(enabled).lower())} visible="true" '
            f'x="{x1}" y="{y1}" width="{x2 - x1}" height="{y2 - y1}"'
        )
        inner = "".join(node(c) for c in children[i])
        if i == 0 and title:  # a section the gate crawl never saw: the Markets dump plus its own title
            inner += (
                f'<XCUIElementTypeStaticText type="XCUIElementTypeStaticText" name="{title}.title" '
                f'label="{title}" visible="true" x="16" y="119" width="200" height="40"/>'
            )
        return f"<XCUIElementType{itype} {attrs}>{inner}</XCUIElementType{itype}>"

    return node(0)


class ChaosBankTabs:
    """ChaosBank's four tabs, served from the gate crawl's real page sources. Portfolio and Card
    were never reached on the device, so they reuse the Markets dump with their own title."""

    def __init__(self):
        self.current = "home"
        self.taps = []

    def _rows(self):
        return _FIXTURE["screens"]["home" if self.current == "home" else "markets"]

    def page_source(self):
        title = self.current if self.current in ("portfolio", "card") else None
        return _xml(self._rows(), title)

    def tap(self, x, y):
        self.taps.append((x, y))
        # The tab Buttons in document order — the first one under the point gets the tap, which
        # is how the bar's centre landed on Markets on the device.
        for itype, name, _v, _l, _e, _p, (x1, y1, x2, y2) in self._rows():
            if itype == "Button" and name in _TABS and x1 <= x <= x2 and y1 <= y <= y2:
                self.current = name.lower()
                return

    def back(self):
        pass

    def current_package(self):
        return _APP


def test_the_tab_bar_is_a_container_and_its_buttons_are_the_targets():
    screen = parse_screen(_xml(_FIXTURE["screens"]["home"]))
    bar = [e for e in screen.elements if e.class_name == "TabBar"]
    assert len(bar) == 1 and not bar[0].clickable
    assert bar[0] not in screen.interactive()
    tabs = [e for e in screen.interactive() if e.class_name == "Button" and e.resource_id in _TABS]
    assert sorted(e.resource_id for e in tabs) == sorted(_TABS)


def test_tab_buttons_are_primary_navigation_without_a_learned_bar():
    """A tab Button is navigation because it sits inside the TabBar — even on a screen the
    bottom-strip learning never saw (a login-first app, a later screen)."""
    crawler = AppCrawler(ChaosBankTabs(), _APP)
    assert not crawler._nav_keys
    screen = parse_screen(_xml(_FIXTURE["screens"]["markets"]))
    nav = [e.resource_id for e in screen.interactive() if crawler._is_primary_nav(e, screen)]
    assert sorted(nav) == sorted(_TABS)


@pytest.fixture(scope="module")
def crawl():
    driver = ChaosBankTabs()
    result = AppCrawler(driver, _APP, max_steps=60, max_depth=4).crawl()
    return driver, result


def test_the_crawl_taps_each_tab_and_never_the_bar(crawl):
    driver, result = crawl
    assert _BAR_CENTRE not in driver.taps
    assert all(t.element.class_name != "TabBar" for t in result.transitions)
    tapped = {t.element.resource_id for t in result.transitions if t.element.class_name == "Button"}
    assert {"Markets", "Portfolio", "Card"} <= tapped


def test_the_kit_drives_tabs_not_the_bar(crawl, tmp_path):
    _driver, result = crawl
    build_kit(result, {"package": _APP, "targets": ["python_pytest"], "output": str(tmp_path)})

    edges = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))["edges"]
    assert not [e for e in edges if e["label"] == "Tab Bar"]
    assert not [e for e in edges if e["src"] == e["dst"] and "tab_bar" in e["locator"].lower()]
    assert {"Markets", "Portfolio", "Card"} <= {e["label"] for e in edges}

    code = "\n".join(p.read_text(encoding="utf-8") for p in (tmp_path / "python_pytest").rglob("*.py"))
    assert "tap_tab_bar" not in code
    assert "tab_bar_to_tab_bar" not in code
    for tab in ("markets", "portfolio", "card"):
        assert f"tap_{tab}(" in code, tab


def _tab_edges(result, screens):
    """(from, tab, to) for every recorded tab-Button tap, screens named by their tab."""
    named = {fp: name for name, fp in screens.items()}
    return {
        (named.get(t.src), t.element.resource_id, named.get(t.dst))
        for t in result.transitions
        if t.element.class_name == "Button" and t.element.resource_id in _TABS
    }


def _screens():
    driver = ChaosBankTabs()
    fps = {}
    for tab in ("home", "markets", "portfolio", "card"):
        driver.current = tab
        fps[tab] = parse_screen(driver.page_source()).fingerprint
    return fps


def test_a_selected_tab_is_found_again_once_another_tab_is_selected():
    """An iOS tab Button's value is its selection ("1" selected, "" not), and value is the
    element's text. The start tab is read while selected, so a lookup that included it never
    found Home again from another section: the sweep chained Home -> Markets -> Portfolio -> Card
    instead of returning to the start screen before each tab."""
    result = AppCrawler(ChaosBankTabs(), _APP, max_steps=60, max_depth=4).crawl()
    edges = _tab_edges(result, _screens())
    assert {("home", "Markets", "markets"), ("home", "Portfolio", "portfolio"), ("home", "Card", "card")} <= edges


def test_an_app_that_opens_on_a_later_tab_still_reaches_every_tab():
    """ChaosBank iOS can open on any tab (LaunchOptions.initialTab). Opening on Markets, the
    sweep taps Home, then has to find Markets' tab on Home, where it is not selected."""
    driver = ChaosBankTabs()
    driver.current = "markets"
    result = AppCrawler(driver, _APP, max_steps=60, max_depth=4).crawl()
    assert set(_screens().values()) <= set(result.screens)
    assert not [n for n in result.not_explored if n.reason == "lost_navigation"]

"""A Jetpack Compose app's bottom bar, swept tab by tab (ChaosBank Android, gate 2026-12-20).

Under Compose every control is an ``android.view.View`` with no text and no description;
only its testTag (exposed as the resource-id) tells one from another. The crawler keyed
elements by (class, description, text), so all of Home's clickables shared one key: the bell,
the currency segments, the account cards and the quick actions were all "tabs". The tab sweep
then tapped them one after another without going back to Home, credited every result to
Home, and never reached Markets, Portfolio or Card.

The fake app below has that shape: a real 4-tab bar plus non-tab controls, all unlabelled
Views with testTags, and pushed screens without the bar. It records every tap the crawl
really made (from which screen, on which control, to which screen), so a recorded edge can
be checked against what happened. A session lock (ChaosBank re-locks after 90 s idle) can
be dropped in place of any tap.
"""

import pytest

from framework.crawler.app_crawler import AppCrawler
from framework.crawler.parse import parse_screen
from framework.crawler.waypoints import Waypoint

APP = "com.example.composebank"
W, H = 1080, 2400
TABS = ["home", "markets", "portfolio", "card"]
BAR_Y = (2220, 2400)


def _compose(rid, bounds, label=""):
    """A clickable Compose View: blank class-level text/description, the testTag as resource-id,
    and its visible label on a non-clickable child (where Compose puts it)."""
    x1, y1, x2, y2 = bounds
    child = (
        f'<node class="android.widget.TextView" resource-id="" text="{label}" content-desc="" package="{APP}" '
        f'clickable="false" bounds="[{x1 + 10},{y1 + 10}][{x2 - 10},{y2 - 10}]"/>'
        if label
        else ""
    )
    return (
        f'<node class="android.view.View" resource-id="{rid}" text="" content-desc="" package="{APP}" '
        f'clickable="true" bounds="[{x1},{y1}][{x2},{y2}]">{child}</node>'
    )


def _bar():
    width = W // len(TABS)
    return [(f"tabBar.{t}", (i * width, BAR_Y[0], (i + 1) * width, BAR_Y[1]), t.title()) for i, t in enumerate(TABS)]


# Each screen's clickables: (testTag, bounds, visible label). Tab roots also carry the bar.
_CONTENT = {
    "home": [
        ("home.notificationsBell", (904, 263, 1004, 363), ""),
        ("home.currencySegment.EUR", (100, 480, 400, 560), "EUR"),
        ("home.currencySegment.USD", (400, 480, 700, 560), "USD"),
        ("home.currencySegment.GBP", (700, 480, 1000, 560), "GBP"),
        ("home.account.eur", (40, 700, 1040, 900), "€4,820.55"),
        ("home.quickAction.addMoney", (40, 1000, 300, 1200), "Add money"),
        ("home.quickAction.card", (340, 1000, 600, 1200), "Card"),
        # A data row just above the bar, inside the bottom 15% strip: content, not a tab.
        ("home.activity.t01", (0, 2050, 1080, 2150), "Coffee"),
    ],
    "markets": [("markets.search", (40, 300, 1040, 400), "Search")],
    "portfolio": [("portfolio.sort", (40, 300, 400, 400), "Sort")],
    "card": [("card.freeze", (40, 300, 400, 400), "Freeze")],
    # Pushed routes: no bar, Back pops them.
    "notifications": [("nav.back", (0, 100, 150, 200), ""), ("notifications.markAll", (40, 300, 600, 400), "Mark")],
    "addmoney": [("nav.back", (0, 100, 150, 200), ""), ("addmoney.info", (40, 300, 600, 400), "Info")],
    "account": [("nav.back", (0, 100, 150, 200), ""), ("account.statement", (40, 300, 600, 400), "Statement")],
    # The lock screen ChaosBank shows when the session times out.
    "passcode": [("auth.passcode", (40, 600, 1040, 700), ""), ("auth.unlock", (40, 900, 1040, 1000), "Unlock")],
}
# What each (screen, control) does. Segments switch a filter in place (no navigation).
_OPENS = {
    ("home", "home.notificationsBell"): "notifications",
    ("home", "home.account.eur"): "account",
    ("home", "home.quickAction.addMoney"): "addmoney",
    ("home", "home.quickAction.card"): "card",  # switches to the Card tab, like ChaosBank's onCard
}
_PUSHED = {"notifications", "addmoney", "account"}


def _page(state):
    items = _CONTENT[state] + (_bar() if state in TABS else [])
    root = f'<node class="android.widget.FrameLayout" resource-id="" text="" content-desc="" package="{APP}" clickable="false" bounds="[0,0][{W},{H}]">'
    return '<hierarchy rotation="0">' + root + "".join(_compose(*i) for i in items) + "</node></hierarchy>"


FP = {state: parse_screen(_page(state)).fingerprint for state in _CONTENT}


class ComposeBankDriver:
    """The 4-tab Compose app. ``lock_on`` holds tap numbers (counting app taps, not the
    unlock) whose tap is swallowed by a session lock: the passcode screen comes up instead,
    and Unlock returns to the screen the lock covered."""

    def __init__(self, lock_on=(), start="home"):
        self.state = self.tab = start
        self.lock_on, self.taps, self.locked_from = set(lock_on), 0, None
        self.real = []  # (from_state, testTag, to_state) for every tap the app really handled
        self.visited = {start}

    def page_source(self):
        self.visited.add(self.state)
        return _page(self.state)

    def current_package(self):
        return APP

    def _hit(self, x, y):
        best = None
        for e in parse_screen(_page(self.state)).interactive():
            x1, y1, x2, y2 = e.bounds
            if x1 <= x <= x2 and y1 <= y <= y2 and (best is None or (x2 - x1) * (y2 - y1) < best[1]):
                best = (e.resource_id, (x2 - x1) * (y2 - y1))
        return best[0] if best else None

    def tap(self, x, y):
        rid = self._hit(x, y)
        if self.state == "passcode":
            if rid == "auth.unlock":
                self.state, self.locked_from = self.locked_from, None
            return
        self.taps += 1
        if self.taps in self.lock_on:
            self.locked_from, self.state = self.state, "passcode"  # the tap never reaches the app
            return
        before = self.state
        if rid and rid.startswith("tabBar."):
            self.state = self.tab = rid.split(".", 1)[1]
        elif rid == "nav.back":
            self.state = self.tab
        else:
            target = _OPENS.get((self.state, rid))
            if target in TABS:
                self.tab = target
            self.state = target or self.state
        self.real.append((before, rid, self.state))

    def back(self):
        if self.state in _PUSHED:
            self.state = self.tab

    def refresh(self, wait=0):
        return self.page_source()


_UNLOCK = Waypoint(when={"resource_id": "auth.passcode"}, action="tap", data={"target": "auth.unlock"})


def _crawl(driver, **kw):
    crawler = AppCrawler(driver, APP, max_steps=kw.pop("max_steps", 80), max_depth=6, **kw)
    return crawler, crawler.crawl()


def _state(fp):
    return next(s for s, f in FP.items() if f == fp)


def _tap_edges(result):
    return [(_state(t.src), t.element.resource_id, _state(t.dst)) for t in result.transitions if t.kind == "tap"]


def test_only_the_four_bar_items_are_learned_as_tabs():
    crawler = AppCrawler(ComposeBankDriver(), APP)
    home = parse_screen(_page("home"))
    crawler._learn_nav_bar(home)
    assert {key[-1] for key in crawler._nav_keys} == {f"tabBar.{t}" for t in TABS}
    nav = [e.resource_id for e in home.interactive() if crawler._is_primary_nav(e, home)]
    assert sorted(nav) == sorted(f"tabBar.{t}" for t in TABS)  # not the bell, segments, cards or rows


def test_every_tab_root_is_explored():
    driver = ComposeBankDriver()
    _crawler, result = _crawl(driver)
    assert set(TABS) <= driver.visited
    assert {FP[t] for t in TABS} <= set(result.screens)
    # Inside each section too: the crawl got into Markets/Portfolio/Card, not only onto them.
    tapped = {rid for _src, rid, _dst in driver.real}
    assert {"markets.search", "portfolio.sort", "card.freeze"} <= tapped


def test_every_recorded_edge_is_a_tap_the_app_really_handled_from_that_screen():
    """The old sweep tapped the bell, then EUR's Home coordinates on Notifications, and wrote
    "Home -> Transactions via EUR". Every edge must name the screen the tap was made on."""
    driver = ComposeBankDriver()
    _crawler, result = _crawl(driver)
    edges = _tap_edges(result)
    assert edges, "the crawl recorded nothing"
    for edge in edges:
        assert edge in driver.real, f"recorded {edge}, which never happened"
    # Home's non-tab controls open what they open, or nothing — never a tab they don't lead to.
    for src, rid, dst in edges:
        if src == "home" and not rid.startswith("tabBar."):
            assert dst == _OPENS.get(("home", rid), "home"), (rid, dst)


def test_a_session_lock_is_passed_and_never_recorded_as_where_a_tap_leads():
    """ChaosBank re-locks after 90 s idle. A passcode screen that comes up in place of a tab's
    section or a control's screen is passed with the crawl's waypoint, and the control is tapped
    again; no edge says the control opens the passcode screen."""
    for lock_on in ({2}, {3}, {4}, {9}, {2, 12, 20}):
        driver = ComposeBankDriver(lock_on=lock_on)
        crawler, result = _crawl(driver, waypoints=[_UNLOCK])
        assert set(TABS) <= driver.visited, lock_on
        assert not [e for e in _tap_edges(result) if e[2] == "passcode"], lock_on
        for edge in _tap_edges(result):
            assert edge in driver.real, (lock_on, edge)
        assert result.auth_sequence == [_UNLOCK]


def test_a_session_that_locks_again_and_again_is_unlocked_every_time():
    """The waypoint cap bounds fills that leave the crawl on the gate, not fills that pass it:
    ChaosBank locks every 90 s, so a 15-minute crawl unlocks it about ten times."""
    driver = ComposeBankDriver(lock_on={3, 6, 9, 12, 15, 18})
    _crawler, result = _crawl(driver, waypoints=[_UNLOCK])
    assert driver.state != "passcode"
    assert set(TABS) <= driver.visited
    assert {"markets.search", "portfolio.sort", "card.freeze"} <= {rid for _s, rid, _d in driver.real}


class ScaffoldResetDriver(ComposeBankDriver):
    """ChaosBank's RootScreen.kt shows the TabScaffold only while unlocked, so the scaffold's
    selected tab is thrown away by a lock: unlocking from a tab root comes back on Home, not on
    the tab the lock covered. A pushed route does come back (its Navigator lives outside that
    branch)."""

    def tap(self, x, y):
        covered = self.locked_from
        super().tap(x, y)
        if covered in TABS and self.locked_from is None and self.state == covered:
            self.state = self.tab = "home"


# Tap 23 is markets.search, 25 portfolio.sort, 27 card.freeze (after Home's share of the steps).
@pytest.mark.parametrize("lock_on", [{23}, {25}, {27}])
def test_a_lock_inside_a_tab_that_unlocks_onto_home_is_not_where_the_tap_leads(lock_on):
    """The lock lands on a tap inside Markets, Portfolio or Card; passing it shows Home, not the
    section. That is still the session locking, not the control opening the passcode screen: the
    crawl goes back to the section by its tab and taps the control again."""
    driver = ScaffoldResetDriver(lock_on=lock_on)
    _crawler, result = _crawl(driver, waypoints=[_UNLOCK])
    assert not [e for e in _tap_edges(result) if e[2] == "passcode"], lock_on
    for edge in _tap_edges(result):
        assert edge in driver.real, (lock_on, edge)
    assert {"markets.search", "portfolio.sort", "card.freeze"} <= {rid for _s, rid, _d in driver.real}


def test_a_control_that_really_leads_to_the_gate_is_still_recorded():
    """The retry is what tells a lock from a real gate: a control that brings the passcode screen
    up again when tapped a second time does lead there, and its edge is kept."""
    driver = ScaffoldResetDriver(lock_on={23, 25})  # markets.search, then its retry
    _crawler, result = _crawl(driver, waypoints=[_UNLOCK])
    assert ("markets", "markets.search", "passcode") in _tap_edges(result)


def test_an_app_that_opens_on_a_later_tab_still_attributes_every_edge_to_its_real_screen():
    """ChaosBank can open on any tab (initialTab). The first bar entry then leads away from the
    start screen, and the start screen's own tab is not known until it is tapped: the next tab is
    tapped on the screen the crawl stands on, and the edge says so."""
    driver = ComposeBankDriver(start="markets")
    _crawler, result = _crawl(driver)
    assert set(TABS) <= driver.visited
    for edge in _tap_edges(result):
        assert edge in driver.real, f"recorded {edge}, which never happened"


@pytest.mark.parametrize("rid", ["home.notificationsBell", "home.currencySegment.EUR", "home.account.eur"])
def test_non_tab_controls_are_explored_as_content_from_home(rid):
    driver = ComposeBankDriver()
    _crawl(driver)
    assert ("home", rid, _OPENS.get(("home", rid), "home")) in driver.real


# --- a View-based app is swept as before ---------------------------------------------


def _view(text, rid, bounds):
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="android.widget.FrameLayout" resource-id="{rid}" text="" content-desc="{text}" '
        f'package="{APP}" clickable="true" bounds="[{x1},{y1}][{x2},{y2}]"/>'
    )


_VIEW_CONTENT = {t: _view(f"{t} item", f"{APP}:id/{t}_item", (0, 300, 1080, 400)) for t in TABS}


def _view_page(state):
    width = W // len(TABS)
    bar = "".join(
        _view(t.title(), f"{APP}:id/navigation_{t}", (i * width, BAR_Y[0], (i + 1) * width, BAR_Y[1]))
        for i, t in enumerate(TABS)
    )
    return '<hierarchy rotation="0">' + _VIEW_CONTENT[state] + bar + "</hierarchy>"


class ViewTabDriver:
    """A BottomNavigationView app: labelled items with view ids; content items go nowhere."""

    def __init__(self):
        self.state, self.visited = "home", {"home"}

    def page_source(self):
        self.visited.add(self.state)
        return _view_page(self.state)

    def current_package(self):
        return APP

    def tap(self, x, y):
        if y >= BAR_Y[0]:
            self.state = TABS[min(x // (W // len(TABS)), len(TABS) - 1)]

    def back(self):
        pass


def test_a_view_based_bottom_navigation_app_is_swept_as_before():
    driver = ViewTabDriver()
    crawler, result = _crawl(driver, max_steps=40)
    assert {key[2] for key in crawler._nav_keys} == {""}  # labelled by description
    assert sorted(key[1] for key in crawler._nav_keys) == sorted(t.title() for t in TABS)
    fps = {t: parse_screen(_view_page(t)).fingerprint for t in TABS}
    from_home = {(t.element.content_desc, t.dst) for t in result.transitions if t.src == fps["home"]}
    # Every tab's edge starts on Home, as the sweep always recorded it.
    assert {(t.title(), fps[t]) for t in TABS} <= from_home
    assert set(TABS) <= driver.visited

"""Getting into the app and back to where a walk starts (live gates 2026-12-28).

The defects, each on a minimal synthetic model of the gate app's shape:

- Now in Android NIA-10: the start screen was read while the cold-start loader still showed
  ("Loading for you…", ``loadingWheel``), so the loader became the canonical start screen.
- AntennaPod AP-21: a slow launch read as the app's bare window (one empty FrameLayout); the
  crawl mapped it and exited "successfully" with an empty kit.
- Wonderous: ~47 s of empty page sources after a cold launch before the Flutter semantics came;
  a crawl that gives up after a fixed number of reads never gets in.
- ChaosBank Android TAB-START-SCREEN-NEVER-EXPLORED: the cold launch made to stand on Home again
  read a transient dump of the app's bare window, so Home was given up as lost.
- NetNewsWire NNW-9: the app restores its last screen on relaunch; the cold launch made to get
  back to the start screen landed on the restored timeline, one Back from the start screen.
- NetNewsWire NNW-10: typing into the timeline's search field turned the screen into the search
  scope bar, and the next queued tap (the BackButton "Feeds", gone by then) was recorded as
  "Feeds opens the scope bar".
- Wonderous WND-3: Back pressed on a home screen the menu's "back" had closed onto (a root:
  Back there exits the app), then a cold relaunch for every frame left on the stack.
- ChaosBank Android RELOCK-GATE-RECORDED-AS-TRANSITION: the app's 90 s re-lock, credited to
  the last tap as "that control opens Enter passcode".
- Now in Android NIA-12: Settings > Feedback opens Chrome a beat after the tap; the app's own
  screen read right after the tap (Saved, under the closed dialog) was recorded as where it leads.
"""

from typing import List, Optional

import pytest

from framework.crawler.app_crawler import AppCrawler
from framework.crawler.parse import parse_screen
from tests.test_crawler_compose_tabs import TABS as BANK_TABS
from tests.test_crawler_compose_tabs import ComposeBankDriver
from tests.test_crawler_compose_tabs import APP as BANK_APP
from tests.test_crawler_compose_tabs import FP as BANK_FP
from tests.test_crawler_nav_return import (
    APP,
    BANK,
    LINKS,
    PODS,
    UP,
    App,
    Phone,
    _crawl_app,
    _hierarchy,
    _lost,
    _node,
)

# The app's bare window, as uiautomator dumps it while the activity has not drawn yet (AntennaPod
# attempt 1, ChaosBank's 433-byte dump after a relaunch): one FrameLayout of the app, nothing in it.
BARE_WINDOW = _hierarchy("")


class ColdStartPhone(Phone):
    """A phone whose app takes a while to draw after a launch: the reads after each relaunch
    (from the ``slow_from``-th on) first return ``boot`` — what the device served while the app
    was starting — one read each, then the app. ``forever``: the app never draws."""

    def __init__(self, app: App, boot: List[str], slow_from: int = 1, forever: bool = False):
        super().__init__(app)
        self.boot, self.slow_from, self.forever = list(boot), slow_from, forever
        self.relaunches = 0
        self.pending: List[str] = []

    def relaunch(self, package: str) -> bool:
        self.relaunches += 1
        if self.relaunches >= self.slow_from:
            self.pending = list(self.boot)
        return super().relaunch(package)

    def page_source(self) -> str:
        if self.forever:
            return BARE_WINDOW
        if self.pending:
            return self.pending.pop(0)
        return super().page_source()


# Now in Android's cold-start loader.
_LOADER = (
    f'<node class="android.view.View" resource-id="loadingWheel" text="" content-desc="Loading for you…" '
    f'package="{APP}" clickable="false" bounds="[480,286][601,407]"/>'
)


def _loader_page(app: App, screen: str) -> str:
    """``screen`` with Now in Android's cold-start loader over it."""
    return app.page(screen).replace("</node></hierarchy>", _LOADER + "</node></hierarchy>")


# -- NIA-10 / AP-21 / Wonderous: the start screen is read once the app is ready -----------------


def test_the_start_screen_is_read_after_the_cold_start_loader_is_gone():
    """NIA-10: a loader on the first reads is the app still starting, not its start screen."""
    phone = ColdStartPhone(PODS, boot=[_loader_page(PODS, "home")] * 3)
    result = _crawl_app(phone)
    entry = next(iter(result.screens))
    assert entry == PODS.fp("home")
    # The loader keys as Home (a busy indicator is no part of a fingerprint), so what was recorded
    # for Home is told apart by what it holds: the screen read once the loader was gone.
    assert not any(e.resource_id.endswith("loadingWheel") for e in result.screens[entry].elements)


def test_empty_reads_after_a_cold_launch_are_waited_out_by_time_not_by_a_count():
    """Wonderous: the semantics came after many empty page sources; four re-reads were not enough."""
    phone = ColdStartPhone(PODS, boot=[""] * 8)
    result = _crawl_app(phone)
    assert next(iter(result.screens)) == PODS.fp("home")
    assert result.ended_early is None
    assert ("queue", "queue.search") in phone.taps()


def test_an_app_that_never_draws_ends_early_with_the_blank_screen_diagnosis(monkeypatch):
    """AP-21: a crawl that never saw the app draw says it ended early on a blank screen; it does
    not call the app explored. The cause is the blank screen's (still starting, or a canvas the
    tree does not see into: the empty_screen line), not the device's: the device answered."""
    monkeypatch.setattr(AppCrawler, "_READY_SECONDS", 0.05, raising=False)
    phone = ColdStartPhone(PODS, boot=[], forever=True)
    result = _crawl_app(phone)
    assert result.ended_early and "blank" in result.ended_early
    assert [g.reason for g in result.not_explored] == ["empty_screen"]
    assert result.stop_reason == "explored_with_gaps"
    assert phone.taps() == []


def test_a_slow_cold_launch_back_to_the_start_tab_still_walks_it():
    """TAB-START-SCREEN-NEVER-EXPLORED: Home's tab is not clickable while selected, so Home is
    walked after a cold launch. That launch first reads the app's bare window; Home is waited
    for, then walked — not recorded as lost."""
    phone = ColdStartPhone(BANK, boot=[BARE_WINDOW] * 2, slow_from=2)  # the start itself was quick
    result = _crawl_app(phone)
    assert ("home", "home.bell") in phone.taps()
    assert ("home", "home.account") in phone.taps()
    assert not _lost(result)


# -- NNW-9: a cold launch that lands on a restored screen climbs to the start screen ------------

NNW_BUNDLE = "com.example.reader"


def _ios_node(kind: str, name: str, label: str, bounds, value: str = "") -> str:
    x1, y1, x2, y2 = bounds
    return (
        f'<XCUIElementType{kind} type="XCUIElementType{kind}" name="{name}" label="{label}" value="{value}" '
        f'enabled="true" visible="true" x="{x1}" y="{y1}" width="{x2 - x1}" height="{y2 - y1}"/>'
    )


def _ios_page(nodes: List[str]) -> str:
    return (
        '<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Reader" label="Reader" '
        'enabled="true" visible="true" x="0" y="0" width="402" height="874">'
        + "".join(nodes)
        + "</XCUIElementTypeApplication></AppiumAUT>"
    )


BACK_BUTTON = (16, 62, 60, 106)


def _reader_screen(screen: str, query: str = "", search: bool = True) -> str:
    """NetNewsWire-shaped screens. ``timeline`` with a ``query`` is its search mode: the
    navigation bar (and its BackButton) gives way to the search scope bar."""
    if screen == "feeds":
        return _ios_page(
            [
                _ios_node("NavigationBar", "Feeds", "", (0, 62, 402, 168)),
                _ios_node("Button", "Today", "Today", (16, 200, 386, 240)),
                _ios_node("Button", "Starred", "Starred", (16, 260, 386, 300)),
                _ios_node("Button", "Settings", "Settings", (16, 320, 386, 360)),
                _ios_node("Button", "Add", "Add", (16, 380, 200, 420)),  # not a 4th row: the sibling cap is 3
            ]
        )
    if screen == "settings":  # a sheet the edge swipe does not close, with no Close of its own
        return _ios_page([_ios_node("Button", "Theme", "Theme", (16, 200, 386, 240))])
    if screen in ("timeline", "starred"):
        if query:
            return _ios_page(
                [
                    _ios_node("NavigationBar", f"Search: {query}", "", (0, 62, 402, 106)),
                    _ios_node("SegmentedControl", "scopeBar", "", (32, 64, 370, 96)),
                    _ios_node("Button", "Here", "Here", (32, 64, 201, 96), value="1"),
                    _ios_node("Button", "All Articles", "All Articles", (201, 64, 370, 96)),
                    _ios_node("SearchField", "Search Articles", "Search Articles", (16, 511, 325, 549), query),
                    _ios_node("Button", "close", "close", (347, 511, 385, 549)),
                ]
            )
        nodes = [
            _ios_node("NavigationBar", screen.title(), "", (0, 62, 402, 116)),
            _ios_node("Button", "BackButton", "Feeds", BACK_BUTTON),
            _ios_node("Cell", "Article", "Article", (0, 116, 402, 204)),
        ]
        if screen == "timeline" and search:
            nodes.append(_ios_node("SearchField", "Search Articles", "Search Articles", (94, 811, 206, 833)))
        return _ios_page(nodes)
    return _ios_page(
        [
            _ios_node("Button", "BackButton", "Timeline", BACK_BUTTON),
            _ios_node("StaticText", "Body", "Body", (0, 120, 402, 400)),
        ]
    )


class ReaderPhone:
    """An iPhone running a NetNewsWire-shaped reader. Back is the edge swipe: it pops the
    navigation stack, does nothing on a sheet or in search mode, and never closes the app.
    A cold launch restores the last timeline opened (``restores``), over the Feeds list. ``search``:
    the timeline has its search field."""

    OPENS = {
        ("feeds", "Today"): "timeline",
        ("feeds", "Starred"): "starred",
        ("feeds", "Settings"): "settings",
        ("timeline", "Article"): "article",
        ("starred", "Article"): "article",
    }

    def __init__(self, restores: bool = True, search: bool = True):
        self.screen, self.history, self.query, self.focused = "feeds", [], "", False
        self.restores, self.search, self.last_timeline = restores, search, None
        self.log: List[tuple] = []

    def page_source(self) -> str:
        return _reader_screen(self.screen, self.query, self.search)

    def refresh(self, wait: float = 0) -> str:
        return self.page_source()

    def current_package(self) -> str:
        return NNW_BUNDLE

    def _hit(self, x: int, y: int) -> Optional[str]:
        hits = [
            e
            for e in parse_screen(self.page_source()).interactive()
            if e.bounds[0] <= x <= e.bounds[2] and e.bounds[1] <= y <= e.bounds[3]
        ]
        return hits[-1].resource_id if hits else None

    def tap(self, x: int, y: int) -> None:
        name = self._hit(x, y)
        self.log.append(("tap", self.screen + (" search" if self.query else ""), name))
        if self.query:  # search mode: the scope segments filter in place; close leaves search
            if name == "close":
                self.query, self.focused = "", False
            self.focused = name == "Search Articles"
            return
        if name == "Search Articles":
            self.focused = True
            return
        if name == "BackButton":
            self.back(logged=False)
            return
        target = self.OPENS.get((self.screen, name))
        if target:
            self.history.append(self.screen)
            self.screen = target
            if target in ("timeline", "starred"):
                self.last_timeline = target

    def type_text(self, text: str) -> None:
        if self.focused:
            self.query = text

    def hide_keyboard(self) -> None:
        self.focused = False

    def back(self, logged: bool = True) -> None:
        if logged:
            self.log.append(("back", self.screen))
        if self.query or self.screen == "settings" or not self.history:
            return
        self.screen = self.history.pop()

    def restart_app(self) -> bool:
        self.log.append(("restart",))
        self.query, self.focused = "", False
        if self.restores and self.last_timeline:
            self.screen, self.history = self.last_timeline, ["feeds"]
        else:
            self.screen, self.history = "feeds", []
        return True

    def taps(self) -> List[tuple]:
        return [(e[1], e[2]) for e in self.log if e[0] == "tap"]


READER_FP = {
    **{s: parse_screen(_reader_screen(s)).fingerprint for s in ("feeds", "settings", "timeline", "starred", "article")},
    "search": parse_screen(_reader_screen("timeline", "test")).fingerprint,
}


def _reader_crawl(phone: ReaderPhone):
    return AppCrawler(phone, NNW_BUNDLE, max_steps=120, max_depth=6, relaunch_on_start=True).crawl()


def test_a_cold_launch_onto_a_restored_screen_climbs_back_to_the_start_screen():
    """NNW-9: the cold launch made to stand on Feeds again (after a sheet Back cannot close)
    restores the last timeline. One Back gets to Feeds, so the rest of Feeds is still walked."""
    phone = ReaderPhone(search=False)  # the restore alone, without the search of NNW-10
    result = _reader_crawl(phone)
    assert ("restart",) in phone.log[1:]  # the case under test: a restart in the middle of the crawl
    assert ("feeds", "Add") in phone.taps()
    assert not _lost(result)


# -- NNW-10: typing that turns a screen into another one does not leave stale taps behind -----


def test_typing_that_changes_the_screen_does_not_credit_its_controls_with_where_the_new_one_leads():
    """NNW-10: typing into the timeline's search field turns it into the scope-bar screen. The
    timeline's BackButton is gone; a tap at its place hits the scope bar. No recorded edge may
    say "Feeds opens the scope bar" — every edge names a tap the device saw on that screen."""
    phone = ReaderPhone(restores=False)
    result = _reader_crawl(phone)
    names = {fp: name for name, fp in READER_FP.items()}
    edges = [(names.get(t.src), t.element.resource_id, names.get(t.dst)) for t in result.transitions if t.kind == "tap"]
    assert ("timeline", "BackButton", "search") not in edges
    assert not [e for e in edges if e[2] == "search" and e[0] != "search"], edges
    assert ("timeline", "Article") in phone.taps()  # the timeline's own controls are still tapped


# -- WND-3: no Back on a screen a "back" control closed onto; one relaunch, not one per frame ---


class LanguagePhone(Phone):
    """Wonderous: the menu's language toggle re-keys every screen (Chinese labels, so new
    fingerprints) and is saved, so a cold launch opens the Chinese home. The Chinese menu's
    "back" closes onto that home, a root: Back there leaves the app."""

    def __init__(self, app: App):
        super().__init__(app)
        self.zh = False

    def tap(self, x: int, y: int) -> None:
        before = self.screen
        super().tap(x, y)
        if before == "menu" and self.screen == "menu_zh":
            self.zh = True

    def relaunch(self, package: str) -> bool:
        super().relaunch(package)
        if self.zh:
            self.screen = "home_zh"
        return True

    def launch(self, package: str) -> bool:
        super().launch(package)
        if self.zh and self.screen == self.app.entry:
            self.screen = "home_zh"
        return True


WONDERS_ZH = App(
    content={
        "home": [("home.menu", "Open main menu")],
        "menu": [("menu.back", "back"), ("menu.petra", "Petra"), ("menu.lang", "简体中文")],
        "petra": [("nav.back", "back"), ("petra.gallery", "Gallery")],
        "menu_zh": [("menu_zh.back", "back"), ("menu_zh.petra", "佩特拉"), ("menu_zh.lang", "English")],
        "home_zh": [("home_zh.menu", "打开主菜单"), ("home_zh.details", "查看详细信息")],
        "details": [("nav.back", "back"), ("details.facts", "Facts")],
    },
    opens={
        ("home", "home.menu"): "menu",
        ("menu", "menu.back"): UP,
        ("menu", "menu.petra"): "petra",
        ("menu", "menu.lang"): "menu_zh",
        ("petra", "nav.back"): UP,
        ("menu_zh", "menu_zh.back"): "home_zh",
        ("menu_zh", "menu_zh.petra"): "petra",
        ("home_zh", "home_zh.menu"): "menu_zh",
        ("home_zh", "home_zh.details"): "details",
        ("details", "nav.back"): UP,
    },
    entry="home",
    in_place={"menu_zh": None},  # the toggle re-renders the menu in place
)
WONDERS_ZH.roots.add("home_zh")  # what the Chinese menu's back closes onto: Back there exits


def test_back_is_not_pressed_on_a_screen_a_back_control_closed_onto():
    """WND-3: home_zh was opened by the menu's "back" — it lies under the menu, it is not
    pushed over it — so Back from it does not return to the menu (here it closes the app). And a
    cold launch that does not bring the start screen back is not repeated for every frame."""
    phone = LanguagePhone(WONDERS_ZH)
    _crawl_app(phone)
    assert phone.exits == 0, phone.log
    assert phone.log.count(("relaunch",)) <= 2, phone.log  # the start, then at most one restart


# -- RELOCK: a lock that comes up on its own is cleared with the launch args, not recorded -----


class RelockingBank(ComposeBankDriver):
    """ChaosBank re-locks on a timer. The crawl was started with launch args that open the app
    unlocked (``relaunch``), and no waypoint for the lock. The lock has a passcode field."""

    def __init__(self, lock_on):
        super().__init__(lock_on=lock_on)
        self.relaunches = 0

    def page_source(self):
        page = super().page_source()
        if self.state != "passcode":
            return page
        field = (
            f'<node class="android.widget.EditText" resource-id="auth.passcodeField" text="" content-desc="" '
            f'package="{BANK_APP}" clickable="true" bounds="[40,400][1040,500]"/>'
            f'<node class="android.widget.TextView" resource-id="" text="Enter passcode" content-desc="" '
            f'package="{BANK_APP}" clickable="false" bounds="[300,300][780,360]"/>'
        )
        return page.replace("</node></hierarchy>", field + "</node></hierarchy>")

    def relaunch(self, package):
        self.relaunches += 1
        self.state = self.tab = "home"
        self.locked_from = None
        return True


@pytest.mark.parametrize("lock_on", [{5}, {9}, {14}])
def test_a_lock_that_comes_up_on_its_own_is_cleared_and_not_recorded_as_where_a_tap_leads(lock_on):
    """RELOCK-GATE-RECORDED-AS-TRANSITION: no waypoint passes the lock, but the crawl's launch
    args open the app unlocked. A lock in place of a tap's screen is cleared by a restart and the
    tap made again — no edge says the control opens the passcode screen."""
    driver = RelockingBank(lock_on=lock_on)
    result = AppCrawler(driver, BANK_APP, max_steps=80, max_depth=6, relaunch_on_start=True).crawl()
    locked = {
        fp
        for fp, screen in result.screens.items()
        if any(e.resource_id == "auth.passcodeField" for e in screen.elements)
    }
    assert not [t for t in result.transitions if t.dst in locked], lock_on
    for t in result.transitions:
        if t.kind == "tap" and t.src in BANK_FP.values() and t.dst in BANK_FP.values():
            src = next(s for s, f in BANK_FP.items() if f == t.src)
            dst = next(s for s, f in BANK_FP.items() if f == t.dst)
            assert (src, t.element.resource_id, dst) in driver.real, (lock_on, src, t.element.resource_id, dst)
    assert set(BANK_TABS) <= driver.visited
    assert any("lock" in note for note in result.restarts)


# -- NIA-12: a control that opens another app a beat later is a hand-off, not a transition -----


class HandOffPhone(Phone):
    """Now in Android: Settings is a dialog over the Saved tab. "Feedback" closes the dialog
    and, a beat later, Chrome comes to the front (the first foreground check after the tap
    still sees the app). Back in Chrome returns to the app."""

    def __init__(self, app: App):
        super().__init__(app)
        self.chrome_in = None  # foreground checks left before Chrome is in front

    def tap(self, x: int, y: int) -> None:
        before = self.screen
        super().tap(x, y)
        if (before, self.log[-1][2] if self.log and self.log[-1][0] == "tap" else None) == (
            "settings",
            "settings.feedback",
        ):
            self.chrome_in = 1

    def current_package(self) -> str:
        if self.chrome_in is not None:
            if self.chrome_in == 0:
                self.foreground, self.chrome_in = "com.android.chrome", None
            else:
                self.chrome_in -= 1
        return self.foreground

    def back(self, logged: bool = True) -> None:
        if self.foreground == "com.android.chrome":
            self.log.append(("back", "chrome"))
            self.foreground = APP
            return
        super().back(logged)


NIA = App(
    content={
        "saved": [("saved.settings", "Settings"), ("saved.search", "Search")],
        "settings": [("settings.theme", "Dark"), ("settings.feedback", "Feedback")],
        "search": [("nav.back", "Back"), ("search.field", "Search topics")],
    },
    opens={
        ("saved", "saved.settings"): "settings",
        ("saved", "saved.search"): "search",
        ("settings", "settings.feedback"): UP,  # the dialog closes onto Saved; Chrome follows
        ("search", "nav.back"): UP,
    },
    entry="saved",
)


def test_a_control_that_opens_another_app_is_a_hand_off_not_a_transition():
    """NIA-12: Feedback is not recorded as "opens Saved"; the ledger says it opens another app,
    and the crawl is back in the app."""
    phone = HandOffPhone(NIA)
    result = _crawl_app(phone)
    assert ("settings", "settings.feedback") in phone.taps()
    feedback = [t for t in result.transitions if t.element.resource_id.endswith("settings.feedback")]
    assert feedback == []
    assert [g.what for g in result.not_explored if g.reason == "external_app"] == ["Feedback"]
    assert phone.current_package() == APP


# -- Roots typed into, code forms, a warm browser, slow relaunches, back ids, a lasting loader --

SEARCH_FIELD = (40, 1900, 900, 2040)
SEARCH_SIDE = (920, 1900, 1040, 2040)


class SearchFieldPhone(Phone):
    """A screen (``search_on``) with a search field whose "Voice search" button turns into "Clear"
    once text is typed: the common Android search shape. Typing removes a control of the screen,
    but the screen is still a root of the app, so Back there closes it."""

    def __init__(self, app: App, search_on: str):
        super().__init__(app)
        self.search_on, self.query, self.focused = search_on, "", False

    def page_source(self) -> str:
        page = super().page_source()
        if self.foreground != APP or self.screen != self.search_on:
            return page
        x1, y1, x2, y2 = SEARCH_FIELD
        field = (
            f'<node class="android.widget.EditText" resource-id="{APP}:id/search" text="{self.query}" '
            f'content-desc="" package="{APP}" clickable="true" focusable="true" enabled="true" '
            f'bounds="[{x1},{y1}][{x2},{y2}]"/>'
        )
        side = ("clear", SEARCH_SIDE, "Clear") if self.query else ("mic", SEARCH_SIDE, "Voice search")
        return page.replace("</node></hierarchy>", field + _node(side) + "</node></hierarchy>")

    def tap(self, x: int, y: int) -> None:
        if self.foreground == APP and self.screen == self.search_on:
            for name, (x1, y1, x2, y2) in (("search", SEARCH_FIELD), ("side", SEARCH_SIDE)):
                if x1 <= x <= x2 and y1 <= y <= y2:
                    side = "clear" if self.query else "mic"
                    self.log.append(("tap", self.screen, side if name == "side" else name))
                    self.focused = name == "search"
                    if name == "side":
                        self.query = ""
                    return
        super().tap(x, y)

    def type_text(self, text: str) -> None:
        if self.focused:
            self.query = text

    def clear_field(self) -> None:
        if self.focused:
            self.query = ""

    def hide_keyboard(self) -> None:
        self.focused = False

    def relaunch(self, package: str) -> bool:
        self.query = ""
        return super().relaunch(package)


NEWS = App(
    content={
        "home": [("home.news", "News"), ("home.about", "About")],
        "news": [("news.item", "Item")],
        "about": [("about.licenses", "Licenses")],
    },
    opens={("home", "home.news"): "news", ("home", "home.about"): "about"},
    entry="home",
)


@pytest.mark.parametrize(
    "app, search_on, clears",
    [(NEWS, "home", True), (NEWS, "home", False), (PODS, "home", True), (PODS, "queue", True)],
    ids=["start-screen", "start-screen-no-clear", "start-tab", "other-tab"],
)
def test_typing_that_changes_a_root_screen_never_presses_back_there(app, search_on, clears):
    """typing turns "Voice search" into "Clear" on a root screen (the start screen, a tab's
    root). Back there would close the app, so the screen is not brought back by Back: clearing
    what was typed brings the mic back, and a driver that cannot clear a field gets back to the
    screen the walk's own way (here a cold launch). All of the screen's controls are tapped."""
    phone = SearchFieldPhone(app, search_on)
    if not clears:
        phone.clear_field = None  # type: ignore[assignment,method-assign]
    result = _crawl_app(phone)
    assert phone.exits == 0, phone.log
    own = [rid for rid, _text in app.content[search_on]]
    tapped = {rid for screen, rid in phone.taps() if screen == search_on}
    assert set(own) <= tapped, (own, phone.log)
    assert not _lost(result)


SECURITY = App(
    content={
        "home": [("home.settings", "Settings")],
        "settings": [("settings.change", "Change passcode"), ("settings.security", "Security")],
        "change": [("change.cancel", "Cancel")],
        "security": [("security.cancel", "Cancel")],
    },
    opens={
        ("home", "home.settings"): "settings",
        ("settings", "settings.change"): "change",
        ("settings", "settings.security"): "security",
        ("change", "change.cancel"): UP,
        ("security", "security.cancel"): UP,
    },
    entry="home",
)


class CodeFormPhone(Phone):
    """An app that never locks, with two code forms of its own: Settings > Change passcode
    ("Enter current passcode") and Settings > Security ("Enter PIN code"), each with a field."""

    PROMPTS = {"change": "Enter current passcode", "security": "Enter PIN code"}

    def page_source(self) -> str:
        page = super().page_source()
        prompt = self.PROMPTS.get(self.screen) if self.foreground == APP else None
        if prompt is None:
            return page
        extra = (
            f'<node class="android.widget.TextView" resource-id="" text="{prompt}" content-desc="" '
            f'package="{APP}" clickable="false" bounds="[40,1300][1040,1360]"/>'
            f'<node class="android.widget.EditText" resource-id="{APP}:id/code" text="" content-desc="" '
            f'package="{APP}" clickable="true" focusable="true" bounds="[40,1400][1040,1500]"/>'
        )
        return page.replace("</node></hierarchy>", extra + "</node></hierarchy>")

    def type_text(self, text: str) -> None:
        pass


def test_a_code_form_a_control_opens_is_not_taken_for_a_lock_that_came_up_on_its_own():
    """A control named "Change passcode" says what it opens: no restart for it, and the edge is recorded.
    "Security" does not, so the crawl first takes its PIN form for a re-lock; tapped again after
    the restart, it opens the form again — the edge is recorded, and the restart's note no longer
    says a lock came up on its own (the app never locked)."""
    phone = CodeFormPhone(SECURITY)
    result = _crawl_app(phone)
    opened = {t.element.resource_id.rsplit("/", 1)[-1]: t.dst for t in result.transitions if t.kind == "tap"}
    forms = {
        fp for fp, screen in result.screens.items() if any(e.resource_id.endswith("/code") for e in screen.elements)
    }
    assert opened.get("settings.change") in forms, opened
    assert opened.get("settings.security") in forms, opened
    assert phone.log.count(("relaunch",)) <= 2, phone.log  # the start, then at most Security's retry
    assert len(result.restarts) == phone.log.count(("relaunch",)) - 1
    for note in result.restarts:
        assert "Security" in note and "not a lock that came up on its own" in note, note
    assert not any("Change passcode" in note for note in result.restarts)


class WarmChromePhone(HandOffPhone):
    """NIA-12 with a warm Chrome: it is already in front when the screen is read after the tap
    (the foreground check right after the tap still saw the app)."""

    def current_package(self) -> str:
        return self.foreground

    def page_source(self) -> str:
        if self.chrome_in is not None:
            self.foreground, self.chrome_in = "com.android.chrome", None
        return super().page_source()


def test_a_hand_off_seen_only_in_the_post_tap_read_is_a_hand_off_not_an_unreadable_screen():
    """the read after Feedback shows Chrome. That is the hand-off, in the ledger as such —
    not "a tap there got no answer from the device" — and nothing is done in Chrome but Back."""
    phone = WarmChromePhone(NIA)
    result = _crawl_app(phone)
    assert [(g.reason, g.what) for g in result.not_explored] == [("external_app", "Feedback")]
    after = phone.log[phone.log.index(("tap", "settings", "settings.feedback")) + 1 :]
    assert after[0] == ("back", "chrome"), after[:3]
    assert phone.current_package() == APP


class OneSlowLaunchPhone(ColdStartPhone):
    """The ``slow``-th cold launch shows the app's loader for longer than the crawl waits (a busy
    emulator); every other launch is quick."""

    def __init__(self, app: App, boot: List[str], slow: int):
        super().__init__(app, boot)
        self.slow = slow

    def relaunch(self, package: str) -> bool:
        ok = super().relaunch(package)
        self.pending = list(self.boot) if self.relaunches == self.slow else []
        return ok


def test_a_cold_launch_that_was_still_loading_does_not_give_the_start_screen_up(monkeypatch):
    """Home has no tab to get back by (LINKS: its tab is not clickable while selected, and its
    links open other tabs), so each return to it is a cold launch. One that still showed the
    loader when the wait ran out is no sign the app opens elsewhere: the next return launches
    again, and Home's links are all walked. (The 3rd launch is the first return from a link.)
    The slow launch shows the app's window with only the loader in it: Home with the loader over it
    keys as Home (a busy indicator is no part of a fingerprint), so it is no miss to begin with."""
    monkeypatch.setattr(AppCrawler, "_READY_SECONDS", 0.0)
    phone = OneSlowLaunchPhone(LINKS, boot=[_hierarchy(_LOADER)] * 20, slow=3)
    result = _crawl_app(phone)
    assert phone.relaunches >= 4, phone.log  # the slow one is followed by another
    assert {("home", "home.toMarkets"), ("home", "home.toCard")} <= set(phone.taps())
    assert not _lost(result)


@pytest.mark.parametrize(
    "rid", ["menu_zh.back", "menu_zh.close"], ids=["compose-testtag-back", "compose-testtag-close"]
)
def test_a_back_control_is_known_by_its_id_when_its_label_is_not_english(rid):
    """after the language switch the menu's back reads "返回". Its id still says what it is,
    so the home it closes onto is not left by Back (which exits the app there)."""
    content = {
        **WONDERS_ZH.content,
        "menu_zh": [(rid, "返回"), ("menu_zh.petra", "佩特拉"), ("menu_zh.lang", "English")],
    }
    opens = {k: v for k, v in WONDERS_ZH.opens.items() if k != ("menu_zh", "menu_zh.back")}
    app = App(content=content, opens={**opens, ("menu_zh", rid): "home_zh"}, entry="home", in_place={"menu_zh": None})
    app.roots.add("home_zh")
    phone = LanguagePhone(app)
    _crawl_app(phone)
    assert phone.exits == 0, phone.log


def test_a_start_screen_still_loading_when_the_wait_ran_out_is_in_the_ledger(monkeypatch):
    """the loader outlasted the wait. The crawl starts from it, but says so: a still_loading
    line on the start screen, so the crawl does not read as having explored everything."""
    monkeypatch.setattr(AppCrawler, "_READY_SECONDS", 0.0)
    phone = ColdStartPhone(PODS, boot=[_loader_page(PODS, "home")] * 3)
    result = _crawl_app(phone)
    loader = parse_screen(_loader_page(PODS, "home")).fingerprint
    assert next(iter(result.screens)) == loader
    assert [g.where for g in result.not_explored if g.reason == "still_loading"] == [{loader: 1}]
    assert result.stop_reason != "explored"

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
from tests.test_crawler_nav_return import APP, BANK, PODS, UP, App, Phone, _crawl_app, _hierarchy, _lost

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


def _loader_page(app: App, screen: str) -> str:
    """``screen`` with Now in Android's cold-start loader over it."""
    loader = (
        f'<node class="android.view.View" resource-id="loadingWheel" text="" content-desc="Loading for you…" '
        f'package="{APP}" clickable="false" bounds="[480,286][601,407]"/>'
    )
    return app.page(screen).replace("</node></hierarchy>", loader + "</node></hierarchy>")


# -- NIA-10 / AP-21 / Wonderous: the start screen is read once the app is ready -----------------


def test_the_start_screen_is_read_after_the_cold_start_loader_is_gone():
    """NIA-10: a loader on the first reads is the app still starting, not its start screen."""
    phone = ColdStartPhone(PODS, boot=[_loader_page(PODS, "home")] * 3)
    result = _crawl_app(phone)
    entry = next(iter(result.screens))
    assert entry == PODS.fp("home")
    assert parse_screen(_loader_page(PODS, "home")).fingerprint not in result.screens


def test_empty_reads_after_a_cold_launch_are_waited_out_by_time_not_by_a_count():
    """Wonderous: the semantics came after many empty page sources; four re-reads were not enough."""
    phone = ColdStartPhone(PODS, boot=[""] * 8)
    result = _crawl_app(phone)
    assert next(iter(result.screens)) == PODS.fp("home")
    assert result.ended_early is None
    assert ("queue", "queue.search") in phone.taps()


def test_an_app_that_never_draws_is_reported_as_never_reached(monkeypatch):
    """AP-21: the app's bare window is not a screen of it. A crawl that never saw the app draw
    says so; it does not map the empty window and call the app explored."""
    monkeypatch.setattr(AppCrawler, "_READY_SECONDS", 0.05, raising=False)
    phone = ColdStartPhone(PODS, boot=[], forever=True)
    result = _crawl_app(phone)
    assert result.screens == {}
    assert result.ended_early and "blank" in result.ended_early
    assert result.stop_reason == "device_error"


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

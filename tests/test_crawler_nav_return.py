"""Getting back to a screen without leaving the app (live gates 2026-12-27).

Four apps showed one failure: after a tap that landed on a screen the crawl already knew (an
in-app "back" arrow, a segment that flips the list, a tab-bar entry the crawl did not learn as
a tab), the crawler pressed system Back to return. On a root screen — the start screen, a
bottom-nav tab — Back leaves the app. The crawler then pressed Back three more times on the
launcher, relaunched, could not find its way back, and gave the rest of the screen up as
``lost_navigation`` with most of its budget unused. On ChaosBank Android the start tab's own
content was never explored at all, because its selected tab is not clickable and so never
became a root of the tab walk. And a crawl started from whatever screen the app was left on.

The fake device below is an Android phone with those rules: Back pops a pushed screen; on a
root it exits to the launcher (or, where the app does that, from a secondary tab to the first
one); a launch after an exit opens the start screen; ``relaunch`` is a cold start. Its apps are
small synthetic models of the gate apps (ChaosBank, Wonderous, AntennaPod / Now in Android).
"""

from typing import Dict, List, Optional, Tuple

import pytest

import framework.crawler.adb_driver as adb
from framework.crawler.adb_driver import AdbCrawlerDriver
from framework.crawler.app_crawler import AppCrawler
from framework.crawler.parse import parse_screen
from framework.crawler.pipeline import _crawl

APP = "com.example.navreturn"
LAUNCHER = "com.google.android.apps.nexuslauncher"
W, H = 1080, 2400
BAR = (2220, 2400)
UP = "<up>"  # an in-app back arrow: pops the screen like Back does

Control = Tuple[str, Tuple[int, int, int, int], str]  # (id, bounds, text)


def _row(index: int) -> Tuple[int, int, int, int]:
    """Bounds of the index-th content control, stacked down the screen above the bar."""
    top = 300 + index * 160
    return (40, top, 1040, top + 120)


def _bar(tabs: List[str], selected: Optional[str], selected_clickable: bool) -> List[Tuple[Control, bool]]:
    width = W // len(tabs)
    return [
        ((f"tabBar.{t}", (i * width, BAR[0], (i + 1) * width, BAR[1]), t.title()), t != selected or selected_clickable)
        for i, t in enumerate(tabs)
    ]


def _node(control: Control, clickable: bool = True, package: str = APP) -> str:
    rid, (x1, y1, x2, y2), text = control
    return (
        f'<node class="android.widget.Button" resource-id="{package}:id/{rid}" text="{text}" content-desc="" '
        f'package="{package}" clickable="{"true" if clickable else "false"}" enabled="true" '
        f'bounds="[{x1},{y1}][{x2},{y2}]"/>'
    )


def _hierarchy(nodes: str, package: str = APP) -> str:
    root = (
        f'<node class="android.widget.FrameLayout" resource-id="" text="" content-desc="" package="{package}" '
        f'clickable="false" bounds="[0,0][{W},{H}]">'
    )
    return f'<hierarchy rotation="0">{root}{nodes}</node></hierarchy>'


_LAUNCHER_PAGE = _hierarchy(
    "".join(_node((f"app{i}", _row(i), name), package=LAUNCHER) for i, name in enumerate(["Phone", "Messages"])),
    package=LAUNCHER,
)


class App:
    """One synthetic app: each screen's content controls (by id, top to bottom), what each
    control opens (a screen name, ``UP``, or nothing), its root screens, and its tab bar.
    ``in_place`` maps a screen that is another state of a tab's root (a segment that flips its
    list) to that tab: it shows the tab bar, and opening it replaces the screen instead of
    pushing it, so Back does not return from it."""

    def __init__(
        self,
        content: Dict[str, List[Tuple[str, str]]],
        opens: Dict[Tuple[str, str], str],
        entry: str,
        tabs: Tuple[str, ...] = (),
        selected_tab_clickable: bool = True,
        back_from_tab_to_first: bool = False,
        in_place: Optional[Dict[str, str]] = None,
    ):
        self.content, self.opens, self.entry, self.tabs = content, opens, entry, list(tabs)
        self.in_place = dict(in_place or {})
        self.roots = set(self.tabs) | {entry}
        self.selected_tab_clickable = selected_tab_clickable
        self.back_from_tab_to_first = back_from_tab_to_first

    def controls(self, screen: str) -> List[Tuple[Control, bool]]:
        rows = [((rid, _row(i), text), True) for i, (rid, text) in enumerate(self.content[screen])]
        tab = screen if screen in self.tabs else self.in_place.get(screen)
        if tab:
            rows += _bar(self.tabs, tab, self.selected_tab_clickable)
        return rows

    def page(self, screen: str) -> str:
        return _hierarchy("".join(_node(c, clickable) for c, clickable in self.controls(screen)))

    def fp(self, screen: str) -> str:
        return parse_screen(self.page(screen)).fingerprint


class Phone:
    """The device. ``log`` holds every action in order: ("tap", screen, id), ("back", screen),
    ("launch",), ("relaunch",). ``exits`` counts the Backs that left the app."""

    def __init__(self, app: App, start: Optional[str] = None, history: Optional[List[str]] = None):
        self.app = app
        self.screen = start or app.entry
        self.history: List[str] = list(history or [])  # screens below the current one (Back pops)
        self.foreground = APP
        self.log: List[tuple] = []
        self.exits = 0
        self.visited = {self.screen}

    # -- reading ---------------------------------------------------------------------------
    def page_source(self) -> str:
        if self.foreground != APP:
            return _LAUNCHER_PAGE
        self.visited.add(self.screen)
        return self.app.page(self.screen)

    def refresh(self, wait: float = 0) -> str:
        return self.page_source()

    def current_package(self) -> str:
        return self.foreground

    # -- acting ----------------------------------------------------------------------------
    def tap(self, x: int, y: int) -> None:
        if self.foreground != APP:
            return
        hit = [
            rid
            for (rid, (x1, y1, x2, y2), _), clickable in self.app.controls(self.screen)
            if clickable and x1 <= x <= x2 and y1 <= y <= y2
        ]
        if not hit:
            return
        rid = hit[0]
        self.log.append(("tap", self.screen, rid))
        if rid.startswith("tabBar."):
            target: Optional[str] = rid.split(".", 1)[1]
        else:
            target = self.app.opens.get((self.screen, rid))
        if target == UP:
            self.back(logged=False)
        elif target in self.app.roots:
            self.screen, self.history = target, []  # a root replaces the stack
        elif target in self.app.in_place:
            self.screen = target
        elif target:
            self.history.append(self.screen)
            self.screen = target

    def back(self, logged: bool = True) -> None:
        if logged:
            self.log.append(("back", self.screen if self.foreground == APP else LAUNCHER))
        if self.foreground != APP:
            return  # Back on the launcher does nothing
        if self.history:
            self.screen = self.history.pop()
        elif self.app.back_from_tab_to_first and self.screen in self.app.tabs and self.screen != self.app.tabs[0]:
            self.screen = self.app.tabs[0]
        else:
            self.foreground, self.screen = LAUNCHER, self.app.entry  # Back on a root closes the app
            self.exits += 1

    def launch(self, package: str) -> bool:
        self.log.append(("launch",))
        self.foreground = APP
        return True

    def relaunch(self, package: str) -> bool:
        self.log.append(("relaunch",))
        self.foreground, self.screen, self.history = APP, self.app.entry, []
        return True

    def scroll(self, direction: str = "down") -> None:
        self.log.append(("scroll", direction))

    def taps(self) -> List[Tuple[str, str]]:
        return [(entry[1], entry[2]) for entry in self.log if entry[0] == "tap"]


def _crawl_app(phone: Phone, **kw) -> "object":
    kw.setdefault("relaunch_on_start", True)  # what run_kit does (a cold start)
    return AppCrawler(phone, APP, max_steps=kw.pop("max_steps", 200), max_depth=8, **kw).crawl()


def _lost(result) -> List[str]:
    return [g.reason for g in result.not_explored if g.reason == "lost_navigation"]


# --------------------------------------------------------------------------------------------
# ChaosBank Android: a 4-tab Compose bank whose SELECTED tab is not clickable.
# --------------------------------------------------------------------------------------------
BANK = App(
    content={
        "home": [("home.bell", "Bell"), ("home.account", "EUR account")],
        "notifications": [("nav.back", "Back"), ("notifications.markAll", "Mark all")],
        "account": [("nav.back", "Back"), ("account.statement", "Statement")],
        # Markets has a watchlist / all segment: "All" adds the asset rows (another layout).
        "markets": [("markets.segment.watchlist", "Watchlist"), ("markets.segment.all", "All")],
        "markets_all": [
            ("markets.segment.watchlist", "Watchlist"),
            ("markets.segment.all", "All"),
            ("asset.btc", "BTC"),
        ],
        "asset": [("nav.back", "Back"), ("asset.chart", "Chart")],
        "portfolio": [("portfolio.sort", "Sort")],
        "card": [("card.pin", "PIN")],
        "pin": [("nav.back", "Back"), ("pin.reveal", "Reveal")],
    },
    opens={
        ("home", "home.bell"): "notifications",
        ("home", "home.account"): "account",
        ("notifications", "nav.back"): UP,
        ("account", "nav.back"): UP,
        ("markets", "markets.segment.all"): "markets_all",
        ("markets_all", "markets.segment.watchlist"): "markets",
        ("markets_all", "asset.btc"): "asset",
        ("asset", "nav.back"): UP,
        ("card", "card.pin"): "pin",
        ("pin", "nav.back"): UP,
    },
    entry="home",
    tabs=("home", "markets", "portfolio", "card"),
    selected_tab_clickable=False,
    in_place={"markets_all": "markets"},
)


def test_bank_fixture_has_the_gate_shape():
    # On Home the Home tab is not interactive, so only three tabs are learned from it.
    home = parse_screen(BANK.page("home"))
    assert [e.resource_id.split("/")[-1] for e in home.interactive() if "tabBar" in e.resource_id] == [
        "tabBar.markets",
        "tabBar.portfolio",
        "tabBar.card",
    ]
    assert BANK.fp("markets") != BANK.fp("markets_all")  # the segment flip is another screen


def test_start_tab_content_is_explored_when_its_tab_is_not_clickable():
    """TAB-START-SCREEN-NEVER-EXPLORED: Home's own controls get tapped and their screens mapped."""
    phone = Phone(BANK)
    result = _crawl_app(phone)
    assert ("home", "home.bell") in phone.taps()
    assert ("home", "home.account") in phone.taps()
    assert {BANK.fp("notifications"), BANK.fp("account")} <= set(result.screens)


def test_a_tap_back_onto_a_known_root_replays_the_path_instead_of_pressing_back():
    """DFS-BACK-AFTER-SEEN-SCREEN-EXITS-APP: Watchlist on "Markets (all)" lands on Markets, a
    tab root. Back there exits the app; the crawl must re-tap "All" instead and go on to the
    asset row it had not tapped yet."""
    phone = Phone(BANK)
    result = _crawl_app(phone)
    assert phone.exits == 0, phone.log
    assert ("markets_all", "asset.btc") in phone.taps()
    assert BANK.fp("asset") in result.screens
    assert ("card", "card.pin") in phone.taps()
    assert not _lost(result)


# The same bank with three tabs. Home's tab is not clickable, so only Markets and Card are
# learned, and each of their sections shows just ONE clickable learned tab (the other one).
THREE_TAB_BANK = App(
    content={screen: rows for screen, rows in BANK.content.items() if screen != "portfolio"},
    opens=BANK.opens,
    entry="home",
    tabs=("home", "markets", "card"),
    selected_tab_clickable=False,
    in_place={"markets_all": "markets"},
)


@pytest.mark.parametrize("app", [BANK, THREE_TAB_BANK], ids=["four_tabs", "three_tabs"])
def test_back_is_never_pressed_on_a_root_screen(app):
    """On three tabs, a section showed one clickable learned tab, so it did not read as showing
    the bar: pass 1 pressed Back on the Markets root to get to Home, and leaving "Markets
    (all)" pressed Back on that state too. The app closed twice."""
    phone = Phone(app)
    result = _crawl_app(phone)
    backs_on_roots = [e for e in phone.log if e[0] == "back" and e[1] in app.roots | set(app.in_place)]
    assert backs_on_roots == []
    assert phone.exits == 0, phone.log
    assert not _lost(result)


# --------------------------------------------------------------------------------------------
# Wonderous: no tab bar. The main menu is one tap from the start screen; its own "back" arrow
# returns to the start screen.
# --------------------------------------------------------------------------------------------
WONDERS = App(
    content={
        "home": [("home.menu", "Open main menu")],
        "menu": [
            ("menu.back", "back"),
            ("menu.petra", "Petra"),
            ("menu.colosseum", "Colosseum"),
        ],
        "petra": [("nav.back", "back"), ("petra.gallery", "Gallery")],
        "colosseum": [("nav.back", "back"), ("colosseum.facts", "Facts")],
    },
    opens={
        ("home", "home.menu"): "menu",
        ("menu", "menu.back"): UP,
        ("menu", "menu.petra"): "petra",
        ("menu", "menu.colosseum"): "colosseum",
        ("petra", "nav.back"): UP,
        ("colosseum", "nav.back"): UP,
    },
    entry="home",
)


def test_wonders_main_menu_is_explored_without_leaving_the_app():
    """WND-3: the menu's back arrow returns to the start screen. The crawl re-opens the menu
    from there (one tap) instead of pressing Back on the start screen, and taps every item."""
    phone = Phone(WONDERS)
    result = _crawl_app(phone)
    assert phone.exits == 0, phone.log
    for item in ("menu.petra", "menu.colosseum"):
        assert ("menu", item) in phone.taps()
    assert {WONDERS.fp(s) for s in ("petra", "colosseum")} <= set(result.screens)
    assert not _lost(result)


def test_wonders_return_by_replay_works_without_a_cold_start():
    # Standing on the start screen, re-opening the menu needs no relaunch at all: a crawl
    # that may not restart the app (a deeplink seed) gets back the same way.
    phone = Phone(WONDERS)
    _crawl_app(phone, relaunch_on_start=False)
    assert phone.exits == 0
    assert ("relaunch",) not in phone.log
    assert ("menu", "menu.colosseum") in phone.taps()


# --------------------------------------------------------------------------------------------
# AntennaPod / Now in Android: bottom navigation where every tab is clickable; Back on a
# secondary tab goes to the first tab, Back on the first tab exits. Queue's search screen has
# an up arrow back to Queue, and a control behind it.
# --------------------------------------------------------------------------------------------
PODS = App(
    content={
        "home": [("home.refresh", "Refresh")],
        "queue": [("queue.search", "Search")],
        "search": [("search.up", "Navigate up"), ("search.filter", "Filter")],
        "filter": [("nav.back", "Back"), ("filter.played", "Played")],
        "subs": [("subs.add", "Add podcast"), ("subs.more", "More options")],
        "addpod": [("nav.back", "Back"), ("addpod.opml", "Import OPML")],
        "more": [("nav.back", "Back"), ("more.settings", "Settings")],
    },
    opens={
        ("queue", "queue.search"): "search",
        ("search", "search.up"): UP,
        ("search", "search.filter"): "filter",
        ("filter", "nav.back"): UP,
        ("subs", "subs.add"): "addpod",
        ("subs", "subs.more"): "more",
        ("addpod", "nav.back"): UP,
        ("more", "nav.back"): UP,
    },
    entry="home",
    tabs=("home", "queue", "subs"),
    back_from_tab_to_first=True,
)


def test_pods_sections_are_explored_without_leaving_the_app():
    """AP-6 / NIA-2: the up arrow on Search returns to the Queue tab root. Back there goes to
    Home, and from Home it leaves the app; the crawl must re-anchor on the Queue tab and re-open
    Search, then tap the control behind the arrow, instead of giving Search up as lost."""
    phone = Phone(PODS)
    result = _crawl_app(phone)
    assert phone.exits == 0, phone.log
    assert ("search", "search.filter") in phone.taps()
    assert ("subs", "subs.add") in phone.taps() and ("subs", "subs.more") in phone.taps()
    assert {PODS.fp(s) for s in ("filter", "addpod", "more")} <= set(result.screens)
    assert not _lost(result)
    assert result.stop_reason == "explored"


# --------------------------------------------------------------------------------------------
# A section-level form: "Verify phone" on Home flips Home to a code form that still shows the
# tab bar, and its Submit returns to Home. Leaving the form must not submit it again.
# --------------------------------------------------------------------------------------------
class _FormApp(App):
    """Adds an empty code field below the controls of ``verify``."""

    def page(self, screen: str) -> str:
        if screen != "verify":
            return super().page(screen)
        x1, y1, x2, y2 = _row(len(self.content[screen]))
        field = (
            f'<node class="android.widget.EditText" resource-id="{APP}:id/verify.code" text="" content-desc="" '
            f'package="{APP}" clickable="true" focusable="true" enabled="true" bounds="[{x1},{y1}][{x2},{y2}]"/>'
        )
        return _hierarchy("".join(_node(c, clickable) for c, clickable in self.controls(screen)) + field)


VERIFY = _FormApp(
    content={
        "home": [("home.verify", "Verify phone")],
        "verify": [("verify.send", "Submit"), ("verify.help", "Help")],
        "help": [("nav.back", "Back"), ("help.faq", "FAQ")],
        "other": [("other.x", "X")],
    },
    opens={
        ("home", "home.verify"): "verify",
        ("verify", "verify.send"): "home",
        ("verify", "verify.help"): "help",
        ("help", "nav.back"): UP,
    },
    entry="home",
    tabs=("home", "other"),
    in_place={"verify": "home"},
)


class _TypingPhone(Phone):
    def type_text(self, text: str) -> None:
        self.log.append(("type", text))

    def hide_keyboard(self) -> None:
        pass


def test_a_form_submit_is_not_tapped_again_to_leave_the_form():
    """The walk taps Submit once (it is one of the form's controls) and records Submit as a
    way from the form back to Home. Leaving the form after its last control must not take that
    way: the code typed earlier is gone, and a submit can send a code or count toward a
    lockout. The same rule already held for replaying a path."""
    phone = _TypingPhone(VERIFY)
    _crawl_app(phone)
    assert phone.taps().count(("verify", "verify.send")) == 1, phone.log
    assert ("help", "help.faq") in phone.taps()  # the rest of the form's section is still walked


# --------------------------------------------------------------------------------------------
# Cold launches made to get back to the start screen are restarts, and the kit says so.
# --------------------------------------------------------------------------------------------
LINKS = App(
    content={
        **BANK.content,
        "home": [("home.bell", "Bell"), ("home.toMarkets", "Markets"), ("home.toCard", "Card")],
    },
    opens={**BANK.opens, ("home", "home.toMarkets"): "markets", ("home", "home.toCard"): "card"},
    entry="home",
    tabs=BANK.tabs,
    selected_tab_clickable=False,
    in_place={"markets_all": "markets"},
)


def test_cold_launches_back_to_the_start_screen_are_recorded_as_restarts():
    """Home's links open other tab roots, and Home has no tab to get back by: each return is a
    cold launch. All but the first (the crawl's start) are restarts the report must show."""
    phone = Phone(LINKS)
    result = _crawl_app(phone)
    restarts = phone.log.count(("relaunch",)) - 1
    assert restarts >= 2, phone.log
    assert len(result.restarts) == restarts
    assert all("start screen" in note for note in result.restarts)


def test_a_crawl_that_never_restarts_records_no_restart():
    phone = Phone(PODS)
    result = _crawl_app(phone)
    assert phone.log.count(("relaunch",)) == 1  # the start
    assert result.restarts == []


def test_recover_does_not_press_back_on_the_launcher():
    """The launcher ignores Back: once the app is gone, it is launched straight away."""
    phone = Phone(PODS)
    phone.foreground = LAUNCHER
    crawler = AppCrawler(phone, APP)
    assert crawler._recover() is True
    assert ("launch",) in phone.log
    assert not [e for e in phone.log if e[0] == "back"]


# --------------------------------------------------------------------------------------------
# AP-11: the crawl starts from a cold launch, whatever screen the app was left on.
# --------------------------------------------------------------------------------------------
def test_run_kit_crawl_starts_from_a_cold_launch_without_launch_args():
    phone = Phone(PODS, start="search", history=["queue"])  # left on Queue > Search
    result = _crawl({"package": APP, "max_steps": 60, "max_depth": 6}, phone)
    assert phone.log[0] == ("relaunch",)  # before the first tap or Back
    assert next(iter(result.screens)) == PODS.fp("home")  # the entry is the start screen


def test_adb_relaunch_without_launch_args_is_a_cold_start(monkeypatch):
    calls = []

    def run(*args):
        calls.append(args)
        if "resolve-activity" in args:
            return "priority=0\ncom.x/com.x.MainActivity\n"
        return ""

    d = AdbCrawlerDriver()
    monkeypatch.setattr(d, "_run", run)
    monkeypatch.setattr(d, "current_package", lambda: "com.x")
    monkeypatch.setattr(adb.time, "sleep", lambda s: None)

    assert d.relaunch("com.x") is True
    stop = calls.index(("shell", "am", "force-stop", "com.x"))
    start = calls.index(("shell", "am", "start", "-n", "com.x/com.x.MainActivity"))
    assert stop < start


def _adb_app(monkeypatch, launcher_entry: bool):
    """An AdbCrawlerDriver over a fake adb: ``com.x`` runs on ``TvActivity``. With no
    ``launcher_entry`` (a TV app with only a LEANBACK_LAUNCHER entry) nothing ``launch`` tries
    starts it. Returns the driver and the adb commands it ran."""
    calls: List[tuple] = []
    running = {"on": True}

    def run(*args):
        calls.append(args)
        if args == ("shell", "am", "force-stop", "com.x"):
            running["on"] = False
        elif args[:3] == ("shell", "am", "start") and (launcher_entry or args[4] == "com.x/com.x.TvActivity"):
            running["on"] = True
        elif "resolve-activity" in args and launcher_entry:
            return "priority=0\ncom.x/com.x.TvActivity\n"
        elif "ResumedActivity" in args[-1] and running["on"]:
            return "  topResumedActivity=ActivityRecord{1a2b u0 com.x/.TvActivity t7}\n"
        return ""

    d = AdbCrawlerDriver()
    monkeypatch.setattr(d, "_run", run)
    monkeypatch.setattr(adb.time, "sleep", lambda s: None)
    return d, calls


def test_adb_relaunch_restarts_an_app_its_launcher_entry_cannot_start(monkeypatch):
    """A crawl now always begins with a cold launch. An app ``launch`` cannot start through a
    LAUNCHER entry used to be explored as it ran; stopping it must not end that crawl, so it is
    started again on the activity it was showing."""
    d, calls = _adb_app(monkeypatch, launcher_entry=False)
    assert d.relaunch("com.x") is True
    stop = calls.index(("shell", "am", "force-stop", "com.x"))
    again = calls.index(("shell", "am", "start", "-n", "com.x/com.x.TvActivity"))
    assert stop < again


def test_adb_relaunch_uses_the_launcher_entry_when_it_starts_the_app(monkeypatch):
    d, calls = _adb_app(monkeypatch, launcher_entry=True)
    assert d.relaunch("com.x") is True
    assert calls.count(("shell", "am", "start", "-n", "com.x/com.x.TvActivity")) == 1  # by launch, once


@pytest.mark.parametrize("app", [BANK, WONDERS, PODS], ids=["bank", "wonders", "pods"])
def test_every_recorded_tap_edge_happened_on_the_device(app):
    """Replaying a path adds no edges of its own: every tap edge the crawl recorded is a tap
    the device saw from that screen."""
    phone = Phone(app)
    result = _crawl_app(phone)
    names = {app.fp(s): s for s in app.content}
    seen = set(phone.taps())
    for t in result.transitions:
        if t.kind == "tap":
            assert (names[t.src], t.element.resource_id.split("/")[-1]) in seen

"""Spending the crawl's budget on navigation, never on persisted app settings (live gates 2026-12-28).

Each defect on a minimal synthetic model of the gate app's shape:

- ChaosBank iOS PLATEAU-STARVES-COVERAGE: the novelty plateau ended the crawl at step 42 of 80 while
  Home still had Transfer, Add money and See all untried; the 25-step gap went on Exchange's
  currency states.
- ChaosBank iOS LEDGER-PLATEAU-MAXSTEPS-ADVICE: the ledger told a plateau-stopped crawl to raise
  max_steps, which it never reached; the novelty window was not a run_kit setting.
- AntennaPod AP-6: Home and Queue spent the 80 steps (search, menus, a sort sheet) while
  Subscriptions' "Add podcast" and the More rows were never tapped.
- AntennaPod AP-12: the Queue journey toggled the "Lock queue" checkbox of the Queue menu on its
  way to Sort; the toggle opens a confirmation, so the journey's next tap never passed.
- Now in Android NIA-1: picking a topic enabled "Done" (and showed the feed, a new fingerprint),
  but the crawl toggled topics again instead of tapping Done.
- Now in Android NIA-9: the onboarding handler tapped the body text "...to get started." (not
  clickable) five times on every read.
- Wonderous WND-10 / WND-11: the crawl tapped the menu's language switch ("简体中文") over and
  over, left the app in Chinese, and the journeys replayed the switch.
- ChaosBank Android BUILD-BADGE-TAPPED-SELF-LOOPS: the build badge was tapped on every screen.
- ChaosBank Android MONEY-HEURISTIC-BUY-NOT-SELL: "Buy" was held back as moving money, "Sell" was
  tapped.
- ChaosBank iOS MONEY-FALSE-POSITIVE: the notification row "Transfer received, €85.00 from Mia" was
  held back as moving money; it only opens the transactions.
"""

from collections import deque
from typing import Dict, List, Optional, Tuple

from framework.codegen.ir import ActionType
from framework.crawler.app_crawler import AppCrawler, _Frame
from framework.crawler.coverage_report import _LEDGER_TEXT
from framework.crawler.graph import multi_step_cases
from framework.crawler.models import NOT_EXPLORED_REASONS, CrawlResult, Transition
from framework.crawler.obstacles import clear_obstacle
from framework.crawler.parse import parse_screen
from tests.test_crawler_nav_return import APP, UP, App, Phone, _crawl_app

W, H = 1080, 2220
TAP = ActionType.TAP


def _node(
    text: str = "",
    bounds: Tuple[int, int, int, int] = (0, 0, 100, 100),
    rid: str = "",
    cls: str = "android.widget.Button",
    clickable: bool = True,
    enabled: bool = True,
    checkable: bool = False,
    desc: str = "",
    children: str = "",
) -> str:
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="{cls}" resource-id="{rid}" text="{text}" content-desc="{desc}" package="{APP}" '
        f'clickable="{str(clickable).lower()}" enabled="{str(enabled).lower()}" '
        f'checkable="{str(checkable).lower()}" bounds="[{x1},{y1}][{x2},{y2}]">{children}</node>'
    )


def _page(nodes: str) -> str:
    root = _node(cls="android.widget.FrameLayout", bounds=(0, 0, W, H), clickable=False)
    return f'<hierarchy rotation="0">{root[: -len("</node>")]}{nodes}</node></hierarchy>'


def _crawler(**kw) -> AppCrawler:
    return AppCrawler(object(), APP, max_steps=100, **kw)


# --- PLATEAU-STARVES-COVERAGE ------------------------------------------------------------------

# ChaosBank's shape, single root: Home's bell opens Notifications, whose FX alert opens Exchange,
# whose currency button opens a picker; each currency closes the picker onto Exchange again. That
# branch finds nothing new for many steps, while Home still has Accounts and See all.
CHURN = App(
    content={
        "home": [("bell", "Notifications"), ("accounts", "Accounts"), ("see_all", "See all")],
        "notifications": [("fx_alert", "FX rate alert"), ("mark_read", "Mark all read"), ("filter", "Filter")],
        "exchange": [("from", "EUR"), ("flip", "Flip"), ("sort", "Sort")],
        "picker": [("usd", "USD"), ("gbp", "GBP"), ("chf", "CHF")],
        "accounts": [("statement", "Statement")],
        "transactions": [("row", "Coffee")],
    },
    opens={
        ("home", "bell"): "notifications",
        ("home", "accounts"): "accounts",
        ("home", "see_all"): "transactions",
        ("notifications", "fx_alert"): "exchange",
        ("exchange", "from"): "picker",
        ("picker", "usd"): UP,
        ("picker", "gbp"): UP,
        ("picker", "chf"): UP,
    },
    entry="home",
)


def test_the_plateau_does_not_end_the_crawl_while_the_start_screen_has_navigation_left():
    phone = Phone(CHURN)
    result = _crawl_app(phone, max_novelty_gap=4)
    assert ("home", "accounts") in phone.taps()
    assert ("home", "see_all") in phone.taps()
    assert {CHURN.fp("accounts"), CHURN.fp("transactions")} <= set(result.screens)
    # The stale branch is in the ledger, as left for the rest of the app — not as a crawl that stopped.
    assert any(g.reason == "moved_on" for g in result.not_explored)


def test_the_plateau_still_ends_the_crawl_once_no_root_has_navigation_left():
    screen = parse_screen(
        _page(_node("Notify me", (0, 300, 1080, 400), rid="notify", cls="android.widget.CheckBox", checkable=True))
    )
    crawler = _crawler(max_novelty_gap=5)
    result = CrawlResult(screens={screen.fingerprint: screen})
    crawler._root_frames = [_Frame(screen.fingerprint, deque(screen.interactive()), set())]
    assert crawler._within_budget(result) is True  # anchors the window at step 0
    result.steps = 5
    assert crawler._within_budget(result) is False  # only a toggle left on the root
    assert result.stop_reason == "novelty_plateau"


def test_a_root_with_a_button_left_keeps_the_crawl_going_past_the_plateau():
    screen = parse_screen(_page(_node("Accounts", (0, 300, 1080, 400), rid="accounts")))
    crawler = _crawler(max_novelty_gap=5)
    result = CrawlResult(screens={screen.fingerprint: screen})
    crawler._root_frames = [_Frame(screen.fingerprint, deque(screen.interactive()), set())]
    crawler._within_budget(result)
    result.steps = 5
    assert crawler._within_budget(result) is True
    assert result.stop_reason is None


# --- LEDGER-PLATEAU-MAXSTEPS-ADVICE ------------------------------------------------------------


def test_the_plateau_advice_names_the_novelty_window_not_the_step_budget():
    sentence, fix = _LEDGER_TEXT["novelty_plateau"]
    assert "max_steps" not in fix
    assert "max_novelty_gap" in fix
    assert "moved_on" in NOT_EXPLORED_REASONS and "moved_on" in _LEDGER_TEXT


def test_run_kit_passes_the_novelty_window_to_the_crawler(monkeypatch):
    import framework.crawler.pipeline as pipeline

    seen: Dict[str, int] = {}

    class Spy(AppCrawler):
        def __init__(self, *args, **kw):
            seen["gap"] = kw.get("max_novelty_gap")
            super().__init__(*args, **kw)

    monkeypatch.setattr(pipeline, "AppCrawler", Spy)
    pipeline._crawl({"package": APP, "max_steps": 5, "max_novelty_gap": 60}, Phone(CHURN))
    assert seen["gap"] == 60


# --- AP-6 ----------------------------------------------------------------------------------------

# AntennaPod's shape: four tabs. Home leads down a long chain of new screens (each new, so no
# plateau), which a first-come walk spends the whole budget on; Subscriptions' Add podcast and More's
# rows wait behind it.
_CHAIN = 12
PODCASTS = App(
    content={
        "home": [("search", "Search"), ("options", "More options")],
        **{f"step{i}": [(f"deeper{i}", "Deeper"), (f"info{i}", "Info")] for i in range(_CHAIN)},
        "options": [("refresh", "Refresh")],
        "queue": [("sort", "Sort")],
        "subs": [("add", "Add podcast")],
        "more": [("settings", "Settings"), ("downloads", "Downloads")],
        "addpodcast": [("url", "Add by URL")],
        "settings": [("ui", "User interface")],
        "downloads": [("dl", "Episode 1")],
        "sortsheet": [("by_date", "Date")],
    },
    opens={
        ("home", "search"): "step0",
        ("home", "options"): "options",
        **{(f"step{i}", f"deeper{i}"): f"step{i + 1}" for i in range(_CHAIN - 1)},
        ("queue", "sort"): "sortsheet",
        ("subs", "add"): "addpodcast",
        ("more", "settings"): "settings",
        ("more", "downloads"): "downloads",
    },
    entry="home",
    tabs=("home", "queue", "subs", "more"),
)


def test_every_tab_gets_its_share_of_the_steps_before_one_tab_spends_them_all():
    phone = Phone(PODCASTS)
    result = _crawl_app(phone, max_steps=30)
    taps = phone.taps()
    assert ("subs", "add") in taps
    assert ("more", "settings") in taps
    assert {PODCASTS.fp("addpodcast"), PODCASTS.fp("settings")} <= set(result.screens)


def test_a_walk_cut_by_its_share_goes_on_from_where_it_was_when_steps_are_left():
    phone = Phone(PODCASTS)
    _crawl_app(phone, max_steps=60)
    taps = phone.taps()
    # Home's share ran out inside its chain; once every tab had its turn, the second round
    # replays the chain and goes on with what its screens still had to try.
    assert ("step4", "info4") in taps
    assert taps.index(("step4", "info4")) > taps.index(("more", "settings"))


def test_toggles_are_tapped_after_the_rows_that_may_lead_somewhere():
    screen = parse_screen(
        _page(
            _node("Keep sorted", (0, 300, 1080, 400), rid="keep", cls="android.widget.CheckBox", checkable=True)
            + _node("", (0, 500, 1080, 600), rid="row", cls="android.view.View")
        )
    )
    queue = [e.resource_id for e in _crawler()._own_interactive(screen)]
    assert queue == ["row", "keep"]


# --- AP-12 ---------------------------------------------------------------------------------------


def _menu_result() -> Tuple[CrawlResult, str]:
    """Queue -> More options menu (Sort, and Lock queue whose CheckBox the row takes the tap for)
    -> Sort sheet."""
    queue = parse_screen(_page(_node("More options", (900, 80, 1080, 220), rid="more_options")))
    menu = parse_screen(
        _page(
            _node("Sort", (570, 140, 1020, 210), rid="title")
            + _node("Lock queue", (570, 540, 890, 600), rid="lock_title")
            + _node("", (890, 500, 1020, 640), rid="checkbox", cls="android.widget.CheckBox", clickable=False)
        )
    )
    sheet = parse_screen(_page(_node("Date", (550, 1680, 1020, 1810), rid="sort_date")))
    result = CrawlResult(screens={s.fingerprint: s for s in (queue, menu, sheet)})
    result.transitions = [
        Transition(queue.fingerprint, queue.interactive()[0], menu.fingerprint),
        Transition(menu.fingerprint, menu.interactive()[0], sheet.fingerprint),
    ]
    return result, menu.fingerprint


def test_a_journey_never_toggles_a_setting_checkbox_on_its_way_through_a_menu():
    result, _menu = _menu_result()
    cases = multi_step_cases(result, APP)
    assert cases, "the Queue -> menu -> Sort journey was not built"
    for case in cases:
        assert not [s for s in case.steps if (s.description or "").startswith("Toggle")], case.name


def test_a_toggle_that_a_disabled_done_waits_on_is_still_part_of_the_journey():
    onboarding = parse_screen(
        _page(
            _node("Headlines", (0, 600, 900, 700), rid="topic_headlines")
            + _node("", (900, 600, 1000, 700), rid="topic_check", cls="android.widget.CheckBox", clickable=False)
            + _node("Done", (480, 1250, 600, 1310), rid="done", enabled=False)
            + _node("Search", (0, 100, 100, 200), rid="search")
        )
    )
    search = parse_screen(_page(_node("Back", (0, 100, 100, 200), rid="back") + _node("Query", (0, 300, 900, 400))))
    inner = parse_screen(_page(_node("Clear", (0, 100, 100, 200), rid="clear")))
    result = CrawlResult(screens={s.fingerprint: s for s in (onboarding, search, inner)})
    result.transitions = [
        Transition(onboarding.fingerprint, onboarding.interactive()[-1], search.fingerprint),
        Transition(search.fingerprint, search.interactive()[1], inner.fingerprint),
    ]
    steps = [s for case in multi_step_cases(result, APP) for s in case.steps]
    assert [s for s in steps if (s.description or "").startswith("Toggle")]


# --- NIA-1 ---------------------------------------------------------------------------------------


class Onboarding:
    """Now in Android's For-you onboarding: topic rows to follow and a "Done" disabled until one is
    followed. Following one enables Done and shows a feed card under it (another fingerprint);
    Done closes the onboarding onto the feed."""

    def __init__(self):
        self.followed: set = set()
        self.done = False
        self.log: List[str] = []

    def page_source(self) -> str:
        if self.done:
            return _page(
                _node("Article", (66, 300, 1014, 900), rid="feed_card") + _node("Bookmark", (900, 950, 1000, 1050))
            )
        rows = "".join(
            _node(topic, (0, 600 + i * 200, 900, 700 + i * 200), rid=f"topic_{topic.lower()}")
            for i, topic in enumerate(("Headlines", "UI", "Compose"))
        )
        card = _node("News", (66, 1400, 1014, 1900), rid="news_card") if self.followed else ""
        done = _node("Done", (480, 1250, 600, 1310), rid="done", enabled=bool(self.followed))
        return _page(_node("Search", (0, 100, 100, 200), rid="search") + rows + done + card)

    def refresh(self, wait: float = 0) -> str:
        return self.page_source()

    def current_package(self) -> str:
        return APP

    def tap(self, x: int, y: int) -> None:
        for element in parse_screen(self.page_source()).interactive():
            x1, y1, x2, y2 = element.bounds
            if x1 <= x <= x2 and y1 <= y <= y2 and element.enabled:
                self.log.append(element.resource_id)
                if element.resource_id.startswith("topic_"):
                    self.followed ^= {element.resource_id}
                elif element.resource_id == "done":
                    self.done = True
                return

    def back(self) -> None:
        self.done = False

    def relaunch(self, package: str) -> bool:
        return True

    def scroll(self, direction: str = "down") -> None:
        return None


def test_done_is_tapped_as_soon_as_following_a_topic_enables_it():
    phone = Onboarding()
    AppCrawler(phone, APP, max_steps=40, max_depth=6).crawl()
    first = next(i for i, rid in enumerate(phone.log) if rid.startswith("topic_"))
    assert phone.log[first + 1] == "done", phone.log


# --- NIA-9 ---------------------------------------------------------------------------------------


class _Recorder:
    def __init__(self):
        self.taps: List[Tuple[int, int]] = []

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))


def test_body_text_that_says_get_started_is_never_tapped_as_an_onboarding_skip():
    feed = parse_screen(
        _page(
            _node("What are you interested in?", (0, 350, 1080, 410), cls="android.widget.TextView", clickable=False)
            + _node(
                "Updates from topics you follow will appear here. Follow some things to get started.",
                (66, 432, 1014, 532),
                cls="android.widget.TextView",
                clickable=False,
            )
        )
    )
    device = _Recorder()
    assert clear_obstacle(device, feed) is None
    assert device.taps == []


def test_a_real_onboarding_get_started_button_is_still_tapped():
    welcome = parse_screen(
        _page(
            _node("Welcome to the app", (0, 300, 1080, 400), cls="android.widget.TextView", clickable=False)
            + _node("Get started", (300, 1800, 780, 1900), rid="start")
        )
    )
    device = _Recorder()
    assert clear_obstacle(device, welcome) == "onboarding"
    assert device.taps == [(540, 1850)]


# --- WND-10 / WND-11 -----------------------------------------------------------------------------

_WONDERS = {"en": ("Open main menu", "The Great Wall", "简体中文"), "zh": ("打开主菜单", "万里长城", "English")}


class Wonderous:
    """Wonderous's shape: home opens a menu; the menu has a language switch labelled with the
    language it switches to, saved for the next launch; a wonder opens its details."""

    def __init__(self):
        self.lang, self.screen = "en", "home"
        self.log: List[str] = []

    def _controls(self) -> List[Tuple[str, Tuple[int, int, int, int], Optional[str]]]:
        menu, wonder, switch = _WONDERS[self.lang]
        if self.screen == "home":
            return [(menu, (40, 80, 200, 220), "menu")]
        if self.screen == "menu":
            return [
                ("back", (44, 88, 176, 220), "home"),
                (switch, (790, 84, 1036, 224), "lang"),
                (wonder, (172, 475, 388, 691), "wonder"),
            ]
        return [("back", (44, 88, 176, 220), "menu"), ("Explore the timeline", (151, 1300, 929, 1490), None)]

    def page_source(self) -> str:
        return _page(
            "".join(_node(desc=label, bounds=b, cls="android.widget.Button") for label, b, _ in self._controls())
        )

    def refresh(self, wait: float = 0) -> str:
        return self.page_source()

    def current_package(self) -> str:
        return APP

    def tap(self, x: int, y: int) -> None:
        for label, (x1, y1, x2, y2), target in self._controls():
            if x1 <= x <= x2 and y1 <= y <= y2:
                self.log.append(label)
                if target == "lang":
                    self.lang = "zh" if self.lang == "en" else "en"
                elif target:
                    self.screen = target
                return

    def back(self) -> None:
        self.screen = {"wonder": "menu", "menu": "home"}.get(self.screen, self.screen)

    def relaunch(self, package: str) -> bool:
        self.screen = "home"
        return True

    def scroll(self, direction: str = "down") -> None:
        return None


def test_the_language_switch_is_never_tapped_and_the_ledger_says_why():
    app = Wonderous()
    result = AppCrawler(app, APP, max_steps=40, max_depth=6, relaunch_on_start=True).crawl()
    assert "简体中文" not in app.log and app.lang == "en"
    assert [g.what for g in result.not_explored if g.reason == "app_setting"] == ["简体中文"]
    assert "app_setting" in NOT_EXPLORED_REASONS and "app_setting" in _LEDGER_TEXT


def test_no_journey_replays_a_language_switch():
    app = Wonderous()
    result = AppCrawler(app, APP, max_steps=40, max_depth=6, relaunch_on_start=True).crawl()
    taps = [s.description or "" for case in multi_step_cases(result, APP) for s in case.steps if s.action == TAP]
    assert taps, "no journey was built"
    assert not [s for s in taps if "简体中文" in s or "English" in s]


def test_app_setting_controls_are_held_back_like_destructive_ones():
    crawler = _crawler()
    labels = {
        "Dark mode": True,
        "Language": True,
        "Region": True,
        "Switch account": True,
        "English": True,
        "Dark mode is coming to Android: here is what changes": False,  # a sentence about it, no control
        "Explore the timeline": False,
    }
    for label, held in labels.items():
        element = parse_screen(_page(_node(label, (0, 300, 1080, 400)))).interactive()[0]
        assert crawler._blocked(element) is held, label
    sandbox = AppCrawler(object(), APP, allow_destructive=True)
    element = parse_screen(_page(_node("English", (0, 300, 1080, 400)))).interactive()[0]
    assert not sandbox._blocked(element)


# --- BUILD-BADGE-TAPPED-SELF-LOOPS ---------------------------------------------------------------


def test_the_build_badge_is_never_queued_to_tap():
    screen = parse_screen(
        _page(
            _node("sandbox · 1.0 · clean", (700, 100, 1060, 180)) + _node("Markets", (0, 300, 1080, 400), rid="markets")
        )
    )
    assert [e.label for e in _crawler()._own_interactive(screen)] == ["Markets"]


# --- MONEY-HEURISTIC-BUY-NOT-SELL / MONEY-FALSE-POSITIVE -----------------------------------------


def _blocked_label(label: str, crawler: Optional[AppCrawler] = None) -> bool:
    element = parse_screen(_page(_node(label, (0, 300, 1080, 400)))).interactive()[0]
    return (crawler or _crawler())._blocked(element, money_context=True)


def test_sell_is_held_back_like_buy():
    assert _blocked_label("Buy")
    assert _blocked_label("Sell")
    result = CrawlResult()
    element = parse_screen(_page(_node("Sell", (0, 300, 1080, 400), rid="asset.sellButton"))).interactive()[0]
    assert _crawler()._note_blocked(result, element, "asset", money_context=True)
    assert [g.reason for g in result.not_explored] == ["moves_money"]


def test_a_row_that_reports_money_received_is_not_held_back():
    assert not _blocked_label("Transfer received, €85.00 from Mia")
    assert not _blocked_label("Buy completed: 0.01 BTC")
    # ...while a control that moves money still is, whatever else its label says.
    assert _blocked_label("Transfer €85.00 to Mia")
    assert _blocked_label("Transfer")

"""Spending the crawl's budget on navigation, never on persisted app settings (live gates 2026-12-28).

Each defect on a minimal synthetic model of the gate app's shape:

- ChaosBank iOS PLATEAU-STARVES-COVERAGE: the novelty plateau ended the crawl at step 42 of 80 while
  Home still had Add money and See all untried (and Markets its asset rows); the 25-step gap went on
  Exchange's currency states. Home's Transfer stays held back as moving money.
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
from framework.crawler.obstacles import clear_obstacle, error_retry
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


# ChaosBank iOS itself is a tab app, so the plateau is met inside a section's walk (see
# AppCrawler._walk_sections), not the single-root walk above. Home's bell leads into the same
# Exchange churn; Home also has See all and Add money, Markets its asset rows.
TAB_CHURN = App(
    content={
        "home": [("bell", "Notifications"), ("see_all", "See all"), ("add_money", "Add money")],
        "notifications": [("fx_alert", "FX rate alert"), ("mark_read", "Mark all read"), ("filter", "Filter")],
        "exchange": [("from", "EUR"), ("flip", "Flip"), ("sort", "Sort")],
        "picker": [("usd", "USD"), ("gbp", "GBP"), ("chf", "CHF")],
        "transactions": [("row", "Coffee")],
        "addmoney": [("card_topup", "From card")],
        "markets": [("btc", "BTC"), ("stocks", "Stocks")],
        "asset": [("chart", "Chart")],
        "card": [("freeze", "Freeze")],
    },
    opens={
        ("home", "bell"): "notifications",
        ("home", "see_all"): "transactions",
        ("home", "add_money"): "addmoney",
        ("notifications", "fx_alert"): "exchange",
        ("exchange", "from"): "picker",
        **{("picker", c): UP for c in ("usd", "gbp", "chf")},
        ("markets", "btc"): "asset",
    },
    entry="home",
    tabs=("home", "markets", "card"),
)


def test_in_a_tab_the_plateau_sends_the_walk_back_to_its_section_root():
    phone = Phone(TAB_CHURN)
    result = _crawl_app(phone, max_novelty_gap=4)
    taps = phone.taps()
    # Home's walk left the stale Exchange branch for Home, and went on with See all and Add money.
    assert ("home", "see_all") in taps and ("home", "add_money") in taps
    assert taps.index(("home", "see_all")) > taps.index(("exchange", "from"))
    assert {TAB_CHURN.fp("transactions"), TAB_CHURN.fp("addmoney"), TAB_CHURN.fp("asset")} <= set(result.screens)
    moved_on = {where for g in result.not_explored if g.reason == "moved_on" for where in g.where}
    assert moved_on & {TAB_CHURN.fp("notifications"), TAB_CHURN.fp("exchange"), TAB_CHURN.fp("picker")}
    assert result.stop_reason != "novelty_plateau"


# Home's only way on is the bell: once its branch goes stale, Home owes nothing that leads anywhere,
# while Markets has not been walked yet.
STALE_HOME = App(
    content={**TAB_CHURN.content, "home": [("bell", "Notifications")]},
    opens=TAB_CHURN.opens,
    entry="home",
    tabs=("home", "markets", "card"),
)


def test_in_a_tab_the_plateau_hands_the_crawl_to_the_next_section_whose_root_owes_navigation():
    phone = Phone(STALE_HOME)
    result = _crawl_app(phone, max_novelty_gap=4)
    taps = phone.taps()
    assert ("markets", "btc") in taps and STALE_HOME.fp("asset") in result.screens
    # The stale branch was left, not walked to its end: what it still had is in the ledger.
    assert ("notifications", "filter") not in taps
    moved_on = {where for g in result.not_explored if g.reason == "moved_on" for where in g.where}
    assert STALE_HOME.fp("notifications") in moved_on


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


def test_the_mcp_crawl_tool_passes_the_novelty_window_on(monkeypatch):
    from framework.mcp.server import TOOLS, handle_message

    seen: Dict[str, int] = {}
    monkeypatch.setattr("framework.crawler.pipeline.run_kit", lambda config: seen.update(config) or {"ok": True})
    call = {"name": "crawl_app", "arguments": {"package": APP, "max_novelty_gap": 60}}
    handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call})
    assert seen["max_novelty_gap"] == 60
    crawl_app = next(t for t in TOOLS if t["name"] == "crawl_app")
    assert "max_novelty_gap" in crawl_app["inputSchema"]["properties"]


def test_the_crawl_command_has_a_novelty_window_option(monkeypatch, tmp_path):
    from click.testing import CliRunner

    from framework.cli.crawl_commands import crawl
    from framework.cli.crawl_service import ForegroundCheck, KitReport

    seen: Dict[str, int] = {}

    class Crawler:
        def __init__(self, *args, **kw):
            seen["gap"] = kw.get("max_novelty_gap")

        def crawl(self):
            return CrawlResult()

    monkeypatch.setattr("framework.crawler.classify.ensure_model", lambda: object())
    monkeypatch.setattr("framework.cli.crawl_service.build_crawl_driver", lambda **k: (object(), None))
    monkeypatch.setattr(
        "framework.cli.crawl_service.ensure_foreground",
        lambda *a, **k: ForegroundCheck(ok=True, current=APP, found=APP),
    )
    monkeypatch.setattr("framework.crawler.AppCrawler", Crawler)
    monkeypatch.setattr("framework.cli.crawl_service.write_kit", lambda **k: KitReport())
    monkeypatch.setattr("framework.crawler.flutter_detect.flutter_on_device", lambda serial, package: False)
    outcome = CliRunner().invoke(crawl, ["--package", APP, "--output", str(tmp_path), "--max-novelty-gap", "60"])
    assert outcome.exit_code == 0, outcome.output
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


def _unledgered(app: App, phone: Phone, result: CrawlResult) -> List[Tuple[str, List[str]]]:
    """The mapped screens of ``app`` with content controls the crawl never tapped and the "not
    reached" ledger does not name."""
    taps = set(phone.taps())
    noted = {where for g in result.not_explored for where in g.where}
    left = []
    for screen, controls in app.content.items():
        untapped = [rid for rid, _ in controls if (screen, rid) not in taps]
        if untapped and app.fp(screen) in result.screens and app.fp(screen) not in noted:
            left.append((screen, untapped))
    return left


def test_a_walk_cut_by_its_share_is_in_the_ledger_when_a_later_walk_spends_the_budget():
    # max_steps 14: Home's walk is cut by its share inside its chain, then Subscriptions or More
    # spends what is left. What Home's frames still had to try must be reported, not dropped.
    for max_steps in range(4, 70, 2):
        phone = Phone(PODCASTS)
        result = _crawl_app(phone, max_steps=max_steps)
        assert _unledgered(PODCASTS, phone, result) == [], (max_steps, result.stop_reason)


def test_a_walk_cut_by_its_share_is_in_the_ledger_when_the_clock_runs_out(monkeypatch):
    import framework.crawler.app_crawler as crawler_module

    clock = [1000.0]

    class Clock:
        @staticmethod
        def monotonic() -> float:
            return clock[0]

        @staticmethod
        def sleep(seconds: float) -> None:
            return None

    class SlowPhone(Phone):
        def tap(self, x: int, y: int) -> None:
            clock[0] += 10.0  # a tap and its settle on a real device
            super().tap(x, y)

    monkeypatch.setattr(crawler_module, "time", Clock)
    for max_seconds in (150, 200, 250):
        clock[0] = 1000.0
        phone = SlowPhone(PODCASTS)
        result = _crawl_app(phone, max_steps=80, max_seconds=max_seconds)
        assert result.stop_reason == "time_budget"
        assert _unledgered(PODCASTS, phone, result) == [], max_seconds


def test_the_tab_plateau_leaves_nothing_untapped_out_of_the_ledger():
    for app in (TAB_CHURN, STALE_HOME):
        for max_steps in range(10, 60, 5):
            for gap in (3, 4, 6):
                phone = Phone(app)
                result = _crawl_app(phone, max_steps=max_steps, max_novelty_gap=gap)
                assert _unledgered(app, phone, result) == [], (max_steps, gap, result.stop_reason)


def test_a_walk_the_second_round_hands_on_leaves_its_root_toggles_in_the_ledger(monkeypatch):
    # Home's walk is cut in both rounds: by its share, then by the plateau while Markets' root still
    # owes a row. What Home's root still holds (a toggle, which leads nowhere) was never tapped.
    home = parse_screen(
        _page(
            _node("Notifications", (0, 300, 1080, 400), rid="bell")
            + _node("Hide balance", (0, 500, 1080, 600), rid="hide", cls="android.widget.CheckBox", checkable=True)
        )
    )
    markets = parse_screen(_page(_node("BTC", (0, 300, 1080, 400), rid="btc")))
    crawler = _crawler()
    walked: List[str] = []

    def walk(result, stack, exclude_nav=False, root_tab=None, allowance=0):
        walked.append("home" if stack[0].fingerprint == home.fingerprint else "markets")
        if stack[0].fingerprint == markets.fingerprint:
            stack.clear()  # walked to its end
            return False
        # Cut short: by its share in the first round, then for Markets' root; the bell was tapped.
        stack[0].todo = deque(e for e in stack[0].todo if e.checkable)
        return True

    monkeypatch.setattr(crawler, "_dfs", walk)
    monkeypatch.setattr(crawler, "_back_to_root", lambda result, fingerprint, tab: True)
    result = CrawlResult(screens={home.fingerprint: home, markets.fingerprint: markets})
    crawler._walk_sections(result, [(None, home), (None, markets)])
    assert walked == ["home", "markets", "home"]
    assert [(g.reason, list(g.where)) for g in result.not_explored] == [("moved_on", [home.fingerprint])]


def test_max_steps_stays_a_cap_when_walks_are_cut_and_resumed():
    # Backing a cut walk down to its root, and replaying a long chain in the second round, take
    # steps too; neither may run past the budget (one step of slack, as on every exit).
    for app in (PODCASTS, TAB_CHURN):
        for max_steps in range(4, 70):
            result = _crawl_app(Phone(app), max_steps=max_steps, max_novelty_gap=4)
            assert result.steps <= max_steps + 1, (max_steps, result.steps)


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


def test_a_caption_inside_a_clickable_container_with_an_id_is_still_tapped():
    # React Native (testID becomes the resource-id) and Android-View buttons: the container keeps
    # the tap and its id, so the caption on its child TextView stays clickable="false".
    skip = _node(
        rid="skip_button",
        cls="android.view.ViewGroup",
        bounds=(800, 100, 1040, 200),
        children=_node("Skip", (830, 120, 1010, 180), cls="android.widget.TextView", clickable=False),
    )
    welcome = parse_screen(
        _page(_node("Welcome to Example", (0, 300, 1080, 400), cls="android.widget.TextView", clickable=False) + skip)
    )
    device = _Recorder()
    assert clear_obstacle(device, welcome) == "onboarding"
    assert device.taps == [(920, 150)]


def test_a_retry_caption_inside_a_clickable_row_is_still_tapped():
    retry = _node(
        rid="retry_row",
        cls="android.widget.LinearLayout",
        bounds=(300, 1000, 780, 1100),
        children=_node("Retry", (320, 1020, 760, 1080), cls="android.widget.TextView", clickable=False),
    )
    error = parse_screen(
        _page(
            _node(
                "Something went wrong. Check your connection",
                (0, 300, 1080, 400),
                cls="android.widget.TextView",
                clickable=False,
            )
            + retry
        )
    )
    device = _Recorder()
    assert error_retry(device, error) == "retry"
    assert device.taps == [(540, 1050)]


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

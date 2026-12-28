"""The kit never says it explored everything when it did not: the crawl keeps a "not reached,
and why" ledger (CrawlResult.not_explored) — controls the safety blocklist kept it from tapping,
sections it lost its way back to, screens it could read nothing on, budgets that ran out with
controls left — and reads "explored" only when that ledger is empty. The README and coverage.md
list the ledger in plain words, and coverage says which elements a test taps and which it only
checks on screen."""

import json
from pathlib import Path

import pytest

from framework.codegen.ir import ActionType, AssertionType, Selector, SelectorStrategy, Step, TestCase, TestModel
from framework.crawler.app_crawler import AppCrawler, note_empty_screens
from framework.crawler.coverage_report import build_coverage
from framework.crawler.graph import build_graph
from framework.crawler.models import NOT_EXPLORED_REASONS, STOP_REASONS, CrawlResult, CrawlScreen, NotExplored
from framework.crawler.pipeline import _merge_results, build_kit

APP = "com.example.bank"
FIXTURE = Path(__file__).parent / "fixtures" / "not_explored" / "e2e_android_inventory.json"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _node(label, rid, bounds, clickable=True, cls="android.widget.Button"):
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="{cls}" package="{APP}" resource-id="{APP}:id/{rid}" text="{label}" content-desc="" '
        f'clickable="{"true" if clickable else "false"}" bounds="[{x1},{y1}][{x2},{y2}]"/>'
    )


def _title(text, rid):
    return _node(text, rid, (0, 0, 900, 80), clickable=False, cls="android.widget.TextView")


def _screen(*nodes):
    return '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>"


_TABS = (
    _node("Home", "tab_home", (0, 2000, 300, 2100))
    + _node("Cards", "tab_cards", (300, 2000, 600, 2100))
    + _node("Profile", "tab_profile", (600, 2000, 900, 2100))
)
_TAB_AT = {150: "home", 450: "cards", 750: "profile"}


class _BankApp:
    """A tab app with every gap the ledger names: Home shows a Transfer button (blocklisted:
    it moves money) and Statements, which opens a screen the crawl can read nothing on (a
    canvas the tree does not see into); the Cards tab opens Cards once, then lands on another
    screen every later tap, so the crawl cannot get back into that section."""

    SCREENS = {
        "home": _screen(
            _title("Home", "home_title"),
            _node("Transfer", "transfer", (0, 100, 300, 200)),
            _node("Statements", "statements", (0, 300, 300, 400)),
            _TABS,
        ),
        "statements": _screen(
            f'<node class="android.widget.FrameLayout" package="{APP}" resource-id="" text="" content-desc="" '
            'clickable="false" bounds="[0,0][900,2200]"/>'
        ),
        "cards": _screen(
            _title("Cards", "cards_title"), _node("Card details", "card_details", (0, 100, 300, 200)), _TABS
        ),
        "cards_moved": _screen(_title("Card limits", "limits_title"), _TABS),
        "profile": _screen(_title("Profile", "profile_title"), _TABS),
    }

    def __init__(self):
        self.cur, self.nav, self.cards_opened = "home", [], False
        self.taps = []

    def page_source(self):
        return self.SCREENS[self.cur]

    def current_package(self):
        return APP

    def back(self):
        if self.nav:
            self.cur = self.nav.pop()

    def tap(self, x, y):
        self.taps.append((x, y))
        if y == 2050:
            tab = _TAB_AT[x]
            if tab == "cards":
                tab = "cards_moved" if self.cards_opened else "cards"
                self.cards_opened = True
            self.cur, self.nav = tab, []
        elif self.cur == "home" and y == 350:
            self.nav.append("home")
            self.cur = "statements"


class _CleanApp:
    """Two screens, every control safe, Back always returns: nothing is left behind."""

    SCREENS = {
        "home": _screen(_title("Home", "home_title"), _node("Details", "details", (0, 100, 300, 200))),
        "details": _screen(_title("Details", "details_title"), _node("Refresh", "refresh", (0, 100, 300, 200))),
    }

    def __init__(self):
        self.cur, self.nav = "home", []

    def page_source(self):
        return self.SCREENS[self.cur]

    def current_package(self):
        return APP

    def back(self):
        if self.nav:
            self.cur = self.nav.pop()

    def tap(self, x, y):
        if self.cur == "home" and y == 150:
            self.nav.append("home")
            self.cur = "details"


def _fp(xml):
    from framework.crawler.parse import parse_screen

    return parse_screen(xml).fingerprint


# ---- the crawl keeps the ledger -------------------------------------------------------------


def test_a_blocked_transfer_a_lost_section_and_an_unreadable_screen_are_three_ledger_lines():
    driver = _BankApp()
    result = AppCrawler(driver, APP, max_steps=60).crawl()

    assert (150, 150) not in driver.taps, "Transfer is never tapped"
    gaps = {(g.reason, g.what): g for g in result.not_explored}
    assert set(gaps) == {("moves_money", "Transfer"), ("lost_navigation", "Cards"), ("empty_screen", "")}
    assert gaps[("moves_money", "Transfer")].where == {_fp(_BankApp.SCREENS["home"]): 1}
    assert gaps[("lost_navigation", "Cards")].where == {_fp(_BankApp.SCREENS["cards"]): 1}  # Card details
    assert gaps[("empty_screen", "")].where == {_fp(_BankApp.SCREENS["statements"]): 1}
    assert all(g.reason in NOT_EXPLORED_REASONS for g in result.not_explored)
    assert result.stop_reason == "explored_with_gaps" and result.stop_reason in STOP_REASONS


def test_a_clean_small_app_is_explored_with_an_empty_ledger(tmp_path):
    result = AppCrawler(_CleanApp(), APP, max_steps=40).crawl()
    assert len(result.screens) == 2
    assert result.not_explored == []
    assert result.stop_reason == "explored"

    build_kit(result, {"package": APP, "output": str(tmp_path), "targets": ["python_pytest"]})
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "The crawl explored everything it could reach (2 screens)." in readme
    assert "Not reached, and why" not in readme
    assert "Not reached, and why" not in (tmp_path / "coverage.md").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))["not_explored"] == []


def test_a_screen_past_the_depth_limit_is_a_gap_not_explored():
    result = AppCrawler(_CleanApp(), APP, max_steps=40, max_depth=1).crawl()
    assert [(g.reason, g.what) for g in result.not_explored] == [("depth_limit", "Details")]
    assert result.stop_reason == "explored_with_gaps"


def test_a_budget_that_runs_out_lists_the_controls_it_left_untried():
    result = AppCrawler(_BankApp(), APP, max_steps=4).crawl()
    assert result.stop_reason == "step_budget"
    budget = [g for g in result.not_explored if g.reason == "step_budget"]
    assert len(budget) == 1 and budget[0].count >= 1 and budget[0].where


def test_a_device_that_stops_answering_leaves_the_rest_of_the_app_in_the_ledger():
    from framework.crawler.errors import CrawlerDriverError

    class _Dies(_CleanApp):
        def tap(self, x, y):
            raise CrawlerDriverError("adb: device offline")

    result = AppCrawler(_Dies(), APP, max_steps=40).crawl()
    assert result.stop_reason == "device_error"
    assert ("device_error", "") in {(g.reason, g.what) for g in result.not_explored}


def test_a_seed_crawls_gaps_join_the_kit_but_not_its_own_budget():
    into = CrawlResult(stop_reason="explored")
    seed = CrawlResult(stop_reason="step_budget")
    seed.note_gap("moves_money", "Pay now", "seedfp")
    seed.note_gap("step_budget", where="seedfp", count=4)
    merged = _merge_results(into, seed)
    assert [(g.reason, g.what) for g in merged.not_explored] == [("moves_money", "Pay now")]
    assert merged.stop_reason == "explored_with_gaps"
    # A line the main crawl already has gains only the seed's new screens.
    again = CrawlResult()
    again.note_gap("moves_money", "Pay now", "seedfp")
    again.note_gap("moves_money", "Pay now", "otherfp")
    _merge_results(merged, again)
    assert merged.not_explored == [NotExplored("moves_money", "Pay now", {"seedfp": 1, "otherfp": 1})]
    # Controls left on a screen keep their number through the merge.
    lost = CrawlResult()
    lost.note_gap("lost_navigation", where="a", count=3)
    lost.note_gap("lost_navigation", where="b", count=2)
    assert _merge_results(CrawlResult(stop_reason="explored"), lost).not_explored[0].count == 5


# ---- the kit lists it -------------------------------------------------------------------------


def test_the_readme_and_coverage_list_what_was_not_reached_and_how_to_cover_it(tmp_path):
    result = AppCrawler(_BankApp(), APP, max_steps=60).crawl()
    summary = build_kit(result, {"package": APP, "output": str(tmp_path), "targets": ["python_pytest"]})
    assert summary["stop_reason"] == "explored_with_gaps"

    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    coverage = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    for text in (readme, coverage):
        assert "explored everything" not in text
        assert "but not everything" in text
        assert "**Transfer** on **Home**" in text and "it may move money" in text
        # A tab it lost is the crawl's doing: it says so, instead of sending the user to check Back.
        assert (
            "**Cards** opened **Cards**, but when the crawl tapped it again as a tab that screen did not come back"
        ) in text
        assert "The cause is in the crawl, not in the app" in text
        assert "section behind" not in text and "check that Back returns" not in text
        assert "could read nothing on it to tap or check" in text
    assert readme.index("## Not reached, and why") < readme.index("## Run the tests")
    assert "## Not reached, and why (3)" in coverage

    lines = json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))["not_explored"]
    assert [line["reason"] for line in lines] == ["moves_money", "lost_navigation", "empty_screen"]
    assert all(line["fix"] for line in lines)
    assert lines[0]["where"][0].startswith("**Home**")


def test_the_e2e_android_replay_says_its_one_screen_was_unreadable(tmp_path):
    """The saved e2e Android crawl: 1 screen, 0 elements — its kit said "explored everything
    it could reach". Replayed, that screen is an empty_screen line and the kit says so."""
    inventory = json.loads(FIXTURE.read_text(encoding="utf-8"))
    package = inventory["app_package"]
    result = CrawlResult()
    for screen in inventory["screens"]:
        assert screen["element_count"] == 0 and screen["elements"] == []
        result.screens[screen["fingerprint"]] = CrawlScreen(fingerprint=screen["fingerprint"], elements=[])
    note_empty_screens(result, package)
    assert [(g.reason, list(g.where)) for g in result.not_explored] == [
        ("empty_screen", [inventory["screens"][0]["fingerprint"]])
    ]

    result.stop_reason = "explored_with_gaps"
    build_kit(result, {"package": package, "output": str(tmp_path), "targets": ["python_pytest"]})
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "explored everything" not in readme
    assert "- **Screen 1**: the crawl could read nothing on it to tap or check" in readme


def test_a_live_crawl_of_an_unreadable_entry_screen_does_not_say_explored():
    # A canvas the tree does not see into keeps its own diagnosis (not a device error), and the
    # crawl that could go no further than it says it ended early (AP-21).
    class _Canvas(_CleanApp):
        def page_source(self):
            return _BankApp.SCREENS["statements"]

    result = AppCrawler(_Canvas(), APP, max_steps=40).crawl()
    assert [g.reason for g in result.not_explored] == ["empty_screen"]
    assert result.stop_reason == "explored_with_gaps"
    assert "blank" in result.ended_early


# ---- coverage: tapped vs only referenced -------------------------------------------------------


def test_coverage_tells_tapped_elements_from_ones_only_checked_on_screen():
    result = AppCrawler(_CleanApp(), APP, max_steps=40).crawl()

    def sel(rid):
        return Selector(SelectorStrategy.ID, f"{APP}:id/{rid}")

    case = TestCase(
        "home",
        [
            Step(ActionType.ASSERT, sel("refresh"), assertion=AssertionType.VISIBLE),
            Step(ActionType.TAP, sel("details")),
        ],
    )
    model = TestModel(name="Bank", app_package=APP, cases=[case])
    report = build_coverage(result, build_graph(result, APP), model)
    assert (report.elements_total, report.elements_covered, report.elements_tapped) == (2, 2, 1)
    md = report.to_markdown(APP)
    assert (
        "- Interactive elements: **2/2** appear in a test (**100%**); **1** of them are tapped or typed into, "
        "the other **1** are only checked on screen"
    ) in md
    assert report.to_dict()["elements_tapped"] == 1


# ---- a gap the crawl filled later is not a gap; a screen it never read or never went past is ----


class _TwoPathsApp(_CleanApp):
    """Settings is reachable twice: Home > Profile > Settings (past a depth limit of 2) and
    Home > Settings. The depth-first walk meets the deep path first."""

    SCREENS = {
        "home": _screen(
            _title("Home", "home_title"),
            _node("Profile", "profile", (0, 100, 300, 200)),
            _node("Settings", "home_settings", (0, 300, 300, 400)),
        ),
        "profile": _screen(
            _title("Profile", "profile_title"), _node("Settings", "profile_settings", (0, 100, 300, 200))
        ),
        "settings": _screen(_title("Settings", "settings_title"), _node("Dark mode", "dark", (0, 100, 300, 200))),
    }
    GOES = {("home", 150): "profile", ("home", 350): "settings", ("profile", 150): "settings"}

    def tap(self, x, y):
        nxt = self.GOES.get((self.cur, y))
        if nxt:
            self.nav.append(self.cur)
            self.cur = nxt


def test_a_screen_past_the_depth_limit_on_one_path_but_explored_by_a_shorter_one_is_no_gap():
    result = AppCrawler(_TwoPathsApp(), APP, max_steps=60, max_depth=2).crawl()
    assert _fp(_TwoPathsApp.SCREENS["settings"]) in result.screens
    assert result.not_explored == []
    assert result.stop_reason == "explored"


def test_a_deeplink_seed_that_maps_the_screen_past_the_depth_limit_clears_its_gap(tmp_path):
    from framework.crawler.pipeline import _crawl

    class _Linked(_CleanApp):
        def open_url(self, uri, package=None):
            self.cur, self.nav = "details", []
            return True

    config = {"package": APP, "max_steps": 40, "max_depth": 1, "deeplinks": ["bank://details"], "platform": "none"}
    result = _crawl(config, driver=_Linked())
    assert _fp(_CleanApp.SCREENS["details"]) in result.screens
    assert result.not_explored == []
    assert result.stop_reason == "explored"


def test_merging_a_seed_drops_only_the_gaps_whose_screen_it_mapped():
    into = CrawlResult(stop_reason="explored_with_gaps")
    into.note_gap("depth_limit", "Details", "home", leads_to="details")
    into.note_gap("depth_limit", "Limits", "home", leads_to="limits")
    seed = CrawlResult(stop_reason="explored")
    seed.screens["details"] = CrawlScreen(fingerprint="details", elements=[])
    merged = _merge_results(into, seed)
    assert [(g.what, g.leads_to) for g in merged.not_explored] == [("Limits", "limits")]
    assert merged.stop_reason == "explored_with_gaps"
    seed.screens["limits"] = CrawlScreen(fingerprint="limits", elements=[])
    assert _merge_results(merged, seed).stop_reason == "explored"


class _LiveChartApp(_CleanApp):
    """Live chart opens a screen that never stops moving: every dump of it comes back empty."""

    SCREENS = {
        "home": _screen(_title("Home", "home_title"), _node("Live chart", "chart", (0, 100, 300, 200))),
        "chart": "",
    }

    def refresh(self, wait=1.0):
        return self.SCREENS[self.cur]

    def tap(self, x, y):
        if self.cur == "home" and y == 150:
            self.nav.append("home")
            self.cur = "chart"


def test_a_screen_the_device_returns_nothing_for_is_a_gap_not_dropped(tmp_path):
    result = AppCrawler(_LiveChartApp(), APP, max_steps=40).crawl()
    assert [(g.reason, g.what, list(g.where)) for g in result.not_explored] == [
        ("unreadable_screen", "Live chart", [_fp(_LiveChartApp.SCREENS["home"])])
    ]
    assert result.stop_reason == "explored_with_gaps"

    build_kit(result, {"package": APP, "output": str(tmp_path), "targets": ["python_pytest"]})
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "explored everything" not in readme
    assert "**Live chart** on **Home** opens a screen the device returned nothing for" in readme


def test_a_tab_whose_section_the_device_returns_nothing_for_is_a_gap():
    class _BlankProfile(_BankApp):
        SCREENS = {**_BankApp.SCREENS, "profile": ""}

    result = AppCrawler(_BlankProfile(), APP, max_steps=60).crawl()
    assert ("unreadable_screen", "Profile") in {(g.reason, g.what) for g in result.not_explored}


class _PaywallApp(_CleanApp):
    SCREENS = {
        "home": _screen(_title("Home", "home_title"), _node("Premium", "premium", (0, 100, 300, 200))),
        "paywall": _screen(
            _title("Subscribe to unlock premium", "pw_title"),
            _node("Start free trial", "trial", (0, 100, 300, 200)),
            _node("Restore purchases", "restore", (0, 300, 300, 400)),
        ),
    }

    def tap(self, x, y):
        if self.cur == "home" and y == 150:
            self.nav.append("home")
            self.cur = "paywall"


def test_a_paywall_the_crawl_never_goes_past_is_a_gap(tmp_path):
    result = AppCrawler(_PaywallApp(), APP, max_steps=40).crawl()
    assert len(result.screens) == 2
    assert [(g.reason, g.what, list(g.where)) for g in result.not_explored] == [
        ("paywall", "Premium", [_fp(_PaywallApp.SCREENS["home"])])
    ]
    assert result.stop_reason == "explored_with_gaps"

    build_kit(result, {"package": APP, "output": str(tmp_path), "targets": ["python_pytest"]})
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "explored everything" not in readme
    assert "**Premium** on **Home** opens a paywall" in readme

"""The kit's reports tell the truth (ChaosBank gates, iOS + Android, 2026-12-20).

* FALSE-DEADEND-INVARIANT: invariants.md and coverage.md called tab sections the crawl lost its
  way back to "trap the user" / no_return_path, though every one had the tab bar. A trap or a
  one-way screen is now claimed only when the crawl saw Back fail there and knows no other way
  out; the rest are listed as not verified, with why.
* LEDGER-OMITS-UNEXPLORED-TABS: a tab whose tap brought up a screen an earlier tab had opened was
  recorded as "opens <that screen>" and never listed as not reached; the coverage percentage read
  as the whole app.
* LEDGER-WRONG-ADVICE: a tab the crawl lost (or a keyboard it left up) sent the user to "check
  that Back returns to it", and called a currency toggle "the section behind" it.
* CASE-COUNT-MISMATCH: the README counted the model's cases, not the tests each target holds.
* REPORTS-SCREEN-N: graph, coverage, invariants and inventory said "Screen N" / "screen #2" for
  screens whose page objects have real names.
* A restart inside a seed crawl was dropped by _merge_results.
"""

import re

import pytest

from framework.crawler.app_crawler import AppCrawler
from framework.crawler.coverage_report import build_coverage
from framework.crawler.graph import build_graph
from framework.crawler.invariants import check_invariants, way_out_evidence
from framework.crawler.models import CrawlResult
from framework.crawler.parse import parse_screen
from framework.crawler.pipeline import _merge_results, build_kit
from tests import test_crawler_compose_tabs as compose
from tests.test_crawler_tabs import _BUNDLE, FakeTabDriver, _el


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _kit(result, tmp_path, package=_BUNDLE, targets=("python_pytest",)):
    summary = build_kit(result, {"package": package, "output": str(tmp_path), "targets": list(targets)})
    read = {name: (tmp_path / name).read_text(encoding="utf-8") for name in _REPORTS}
    return summary, read


_REPORTS = ("README.md", "coverage.md", "invariants.md", "inventory.md", "graph.mmd")


# ---- FALSE-DEADEND-INVARIANT ------------------------------------------------------------------


class LostSectionsDriver(FakeTabDriver):
    """The four-tab app whose tab taps stop working after the first pass — once every tab has been
    tapped (the iOS gate: a strict re-anchor never matched again), so the crawl maps every section
    root and loses each one. The pass-1 sweep's own taps back to the start tab still work."""

    def __init__(self):
        super().__init__()
        self.tapped = set()

    def tap(self, x, y):
        name = self._hit(x, y)
        if name in {"Home", "Markets", "Portfolio", "Card"}:
            if len(self.tapped) == 4:
                return
            self.tapped.add(name)
        super().tap(x, y)


def test_tab_sections_the_crawl_lost_are_not_called_traps(tmp_path):
    result = AppCrawler(LostSectionsDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    assert {g.reason for g in result.not_explored} == {"lost_navigation"}
    _, read = _kit(result, tmp_path)
    md = read["invariants.md"]
    assert "dead_ends" not in md and "no_return_path" not in md and "trap the user" not in md
    assert "navigation_not_verified" in md
    # Pages (and so every report) name the fake's sections after their first control: the Card
    # section is "Freeze". The crawl lost its way back to it, and never used Home there.
    assert "**Freeze** (it has **Home**, which opens another screen, and the crawl did not use it there)" in md
    # The sweep tapped Home on Markets ("EUR") and Portfolio ("Sort") and came back: those have a
    # way out the crawl used, lost or not.
    assert "**EUR**" not in md and "**Sort**" not in md
    assert "## Dead-ends" not in read["coverage.md"]


class StuckSheetDriver(FakeTabDriver):
    """The Filters sheet on Home cannot be left at all: Back, its own control and a swipe-down
    all leave it up."""

    def scroll(self, direction="down"):
        if not self._modal:
            super().scroll(direction)


def test_a_screen_back_does_not_leave_is_recorded_and_called_one_way():
    result = AppCrawler(StuckSheetDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    sheet = next(fp for fp, s in result.screens.items() if any(e.label == "ExchangeTitle" for e in s.elements))
    assert result.back_failed == [sheet]
    graph = build_graph(result, _BUNDLE)
    found = {v.name: v for v in check_invariants(graph, **way_out_evidence(result))}
    # Back, its own control and a swipe-down were all tried there: that is a finding.
    assert [graph._node(n).fingerprint for n in found["no_return_path"].screens] == [sheet]
    # The sections the stuck sheet made the crawl lose are not.
    unverified = found["navigation_not_verified"].screens if "navigation_not_verified" in found else []
    assert sheet not in {graph._node(n).fingerprint for n in unverified}


def test_a_tab_bar_on_the_screen_is_a_way_out_the_crawl_did_not_use():
    driver = LostSectionsDriver()
    result = AppCrawler(driver, _BUNDLE, max_steps=60, max_depth=8).crawl()
    portfolio = next(fp for fp, s in result.screens.items() if any(e.label == "Sort" for e in s.elements))
    result.not_explored = [g for g in result.not_explored if portfolio not in g.where]
    result.back_failed.append(portfolio)  # even with Back seen to fail there
    why = way_out_evidence(result)["unverified"][portfolio]
    assert "which opens another screen, and the crawl did not use it there" in why
    graph = build_graph(result, _BUNDLE)
    assert not any(v.name == "dead_ends" for v in check_invariants(graph, **way_out_evidence(result)))


# ---- LEDGER-OMITS-UNEXPLORED-TABS ----------------------------------------------------------------


class DeadCardTabDriver(FakeTabDriver):
    """The Card tab does nothing when tapped: the screen stays the one Portfolio opened."""

    def tap(self, x, y):
        if self._hit(x, y) == "Card":
            return
        super().tap(x, y)


def test_a_tab_that_brings_up_an_earlier_tabs_screen_is_not_reached(tmp_path):
    result = AppCrawler(DeadCardTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    assert ("tab_not_reached", "Card") in {(g.reason, g.what) for g in result.not_explored}
    assert not any(el.label == "Card" for _, el, _ in result.transitions)  # no false "Card opens Portfolio"
    assert result.stop_reason == "explored_with_gaps"
    _, read = _kit(result, tmp_path)
    for text in (read["README.md"], read["coverage.md"]):
        assert (
            "**Card** on **Overview**: the crawl tapped it as a tab, but the screen that came up was one an earlier "
            "tab had already opened, so where it leads was never reached."
        ) in text
    # The share is of the screens the crawl mapped (the Filters sheet no test opens is not tested).
    assert re.search(r"\(\*\*\d+%\*\*\) — of the screens the crawl mapped, not the whole app", read["coverage.md"])


def test_a_complete_crawl_still_reads_as_complete(tmp_path):
    result = AppCrawler(FakeTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    assert not any(g.reason == "tab_not_reached" for g in result.not_explored)
    report = build_coverage(result, build_graph(result, _BUNDLE), _model(result))
    report.not_explored = []
    assert "not the whole app" not in report.to_markdown(_BUNDLE)


def _model(result):
    from framework.crawler.to_codegen import build_test_model

    return build_test_model(result, app_package=_BUNDLE)


# ---- LEDGER-WRONG-ADVICE ------------------------------------------------------------------------


def _ledger(result, graph=None):
    graph = graph or build_graph(result, _BUNDLE)
    return build_coverage(result, graph, _model(result)).not_explored


def test_a_lost_tab_is_the_crawls_doing_not_the_apps():
    result = AppCrawler(LostSectionsDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    lines = [line for line in _ledger(result) if line["what"] == "Markets"]
    assert lines and lines[0]["text"].startswith("**Markets** opened **EUR**, but when the crawl tapped it again")
    assert lines[0]["fix"] == "The cause is in the crawl, not in the app: crawl again."
    assert all("section behind" not in line["text"] for line in _ledger(result))


def test_a_currency_toggle_taken_for_a_tab_is_not_called_a_section():
    result = AppCrawler(FakeTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    markets = next(fp for fp, s in result.screens.items() if any(e.label == "EUR" for e in s.elements))
    result.note_gap("lost_navigation", "home.currencySegment.USD", markets, 3)
    [line] = [line for line in _ledger(result) if line["what"] == "home.currencySegment.USD"]
    assert line["text"] == (
        "**home.currencySegment.USD** opened **EUR**, but when the crawl tapped it again as a tab that "
        "screen did not come back, so 3 control(s) there were never tapped."
    )


def test_a_keyboard_over_the_tab_bar_is_the_crawls_doing():
    result = AppCrawler(FakeTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    home = next(iter(result.screens))
    result.note_gap("keyboard_over_tabs", "Card", home)
    [line] = [line for line in _ledger(result) if line["reason"] == "keyboard_over_tabs"]
    assert "a keyboard the crawl raised by typing into a field would not go away" in line["text"]
    assert "Back" not in line["fix"] and "The cause is in the crawl" in line["fix"]


def test_a_screen_lost_by_back_keeps_its_back_advice():
    result = AppCrawler(FakeTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    # Not the entry: a restart of the app opens that one again (see the 2026-12-28 report gate).
    lost = list(result.screens)[1]
    result.note_gap("lost_navigation", where=lost, count=2)
    [line] = [line for line in _ledger(result) if line["reason"] == "lost_navigation"]
    assert line["text"].endswith(": the crawl could not get back to it, so 2 control(s) there were never tapped.")
    assert "check that Back returns to it" in line["fix"]


# ---- CASE-COUNT-MISMATCH ------------------------------------------------------------------------


def test_the_readme_counts_the_tests_each_target_holds(tmp_path):
    from tests.test_crawler import APP, FakeDriver

    result = AppCrawler(FakeDriver(), APP, max_steps=100).crawl()
    summary, read = _kit(result, tmp_path, package=APP, targets=("python_pytest", "java_cucumber"))
    tests = sum(
        len(re.findall(r"^def test_", f.read_text(encoding="utf-8"), re.M))
        for f in (tmp_path / "python_pytest").rglob("test_*.py")
    )
    assert summary["tests"] == {"python_pytest": tests, "java_cucumber": tests}
    assert tests != summary["cases"]  # the model's cases are not what a page-object kit holds
    assert f"**{tests}** test cases, in [`python_pytest/`]" in read["README.md"]
    assert f"**{summary['cases']}** test cases" not in read["README.md"]
    assert f"Tests: **{tests}** in each target" in read["coverage.md"]


def test_targets_holding_different_counts_are_listed_one_by_one():
    from framework.crawler.kit_readme import _tests_line

    assert _tests_line(7, ["python_pytest", "maestro"], {"python_pytest": 4, "maestro": 7}) == (
        "Test cases: **4** in [`python_pytest/`](python_pytest/), **7** in [`maestro/`](maestro/)."
    )


# ---- REPORTS-SCREEN-N --------------------------------------------------------------------------


def test_every_report_names_a_screen_as_its_page_object_does(tmp_path):
    result = AppCrawler(LostSectionsDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    _, read = _kit(result, tmp_path)
    pages = {
        m.group(1)
        for f in (tmp_path / "python_pytest").rglob("*_page.py")
        for m in re.finditer(r"^class (\w+)Page\(", f.read_text(encoding="utf-8"), re.M)
    }
    sections = {"Overview", "EUR", "Sort", "Freeze"}  # Home, Markets, Portfolio, Card
    assert pages and pages <= sections  # a page is written for the screens a test visits
    for name in sections:
        assert f'"{name}<br/>' in read["graph.mmd"]
        assert f"## {name} · " in read["inventory.md"]
        assert f"| {name} |" in read["coverage.md"]
    assert "**Freeze**" in read["invariants.md"]  # the one screen it lists, by name
    for text in read.values():
        assert not re.search(r"\b[Ss]creen #?\d", text), text


# ---- seed crawls ---------------------------------------------------------------------------------


def test_a_seed_crawls_restart_reaches_the_readme(tmp_path):
    main = AppCrawler(FakeTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    seed = CrawlResult(
        restarts=["restarted the app before tapping Card: a keyboard over the tab bar could not be dismissed"]
    )
    seed.back_failed = ["seedfp"]
    merged = _merge_results(main, seed)
    assert merged.restarts == seed.restarts and "seedfp" in merged.back_failed
    _, read = _kit(merged, tmp_path)
    assert "The crawl restarted the app before tapping Card: a keyboard over the tab bar" in read["README.md"]


# ---- review fixes ---------------------------------------------------------------------------------

_TWO_TABS = (("Home", 0), ("Card", 200))
_TWO_TAB_SCREENS = {
    "home": [_el("Button", "Overview", 0, 100), _el("Button", "OpenCard", 0, 300)],
    "card": [_el("Button", "Freeze", 0, 100)],
}


class TwoTabDriver:
    """A two-tab iOS app whose Home has a mid-screen OpenCard link to the Card tab. Back does
    nothing on a tab root (real iOS), so the crawl, which reaches Card by the link first, does
    not press it there: it gets back to Home by the Home tab, its only way out."""

    def __init__(self):
        self.current = "home"

    def _controls(self):
        yield from ((name, x + 50, 820) for name, x in _TWO_TABS)
        for src in _TWO_TAB_SCREENS[self.current]:
            name = src.split('name="', 1)[1].split('"', 1)[0]
            y = int(src.split('y="', 1)[1].split('"', 1)[0])
            yield name, 50, y + 20

    def page_source(self):
        body = "".join(_TWO_TAB_SCREENS[self.current]) + "".join(_el("Button", n, x, 800) for n, x in _TWO_TABS)
        return f'<XCUIElementTypeApplication type="XCUIElementTypeApplication" name="TabApp">{body}</XCUIElementTypeApplication>'

    def tap(self, x, y):
        name = next((n for n, cx, cy in self._controls() if abs(cx - x) <= 50 and abs(cy - y) <= 20), None)
        if name in ("Home", "Card"):
            self.current = name.lower()
        elif name == "OpenCard":
            self.current = "card"

    def scroll(self, direction="down"):
        pass

    def refresh(self, wait=0):
        return self.page_source()

    def back(self):
        pass

    def current_package(self):
        return _BUNDLE


def test_the_home_tab_is_a_way_out_of_every_other_tab_root(tmp_path):
    result = AppCrawler(TwoTabDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    card = next(fp for fp, s in result.screens.items() if any(e.label == "Freeze" for e in s.elements))
    # Card is a tab root: Back is never pressed there to get back (it is no way back on a root).
    assert result.back_failed == [] and not result.not_explored
    # Re-anchoring on Home, the crawl tapped Home on Card and came back: a way out it used.
    assert card not in way_out_evidence(result)["unverified"]
    # Without that tap, the Home tab was only ever tapped on Home (Home -> Home), yet it leads there
    # from Card.
    result.transitions = [t for t in result.transitions if (t.src, t.element.label) != (card, "Home")]
    assert "**Home**, which opens another screen" in way_out_evidence(result)["unverified"][card]
    _, read = _kit(result, tmp_path)
    md = read["invariants.md"]
    assert "no_return_path" not in md and "tried every way out" not in md
    assert "**Freeze** (it has **Home**, which opens another screen, and the crawl did not use it there)" in md


_LIST_APP = "com.example.lists"


def _node(cls, rid, text, clickable, bounds):
    x1, y1, x2, y2 = bounds
    return (
        f'<node class="{cls}" package="{_LIST_APP}" resource-id="{_LIST_APP}:id/{rid}" text="{text}" '
        f'content-desc="" clickable="{str(clickable).lower()}" bounds="[{x1},{y1}][{x2},{y2}]"/>'
    )


def _list_section(title, rows):
    """One ListFragment layout: the same ids on every tab that uses it, each with its own data."""
    return _node("android.widget.TextView", "toolbar_title", title, False, (0, 0, 1080, 150)) + "".join(
        _node("android.widget.TextView", "item_title", row, True, (0, 200 + i * 150, 1080, 340 + i * 150))
        for i, row in enumerate(rows)
    )


class SharedLayoutTabsDriver:
    """A View-based Android app whose Favorites and History tabs show one list layout with their
    own rows: the two sections share a structural fingerprint, but each tab reaches its own."""

    _TABS = (("nav_home", "Home"), ("nav_fav", "Favorites"), ("nav_hist", "History"))
    _SECTIONS = {
        "Home": _node("android.widget.TextView", "home_header", "Welcome", False, (0, 0, 1080, 150))
        + _node("android.widget.Button", "open_profile", "Profile", True, (0, 400, 1080, 550)),
        "Favorites": _list_section("Favorites", ["Song A", "Song B"]),
        "History": _list_section("History", ["Song C", "Song D"]),
    }

    def __init__(self):
        self.current = "Home"

    def page_source(self):
        bar = "".join(
            _node("android.widget.TextView", rid, text, True, (i * 360, 2200, i * 360 + 360, 2340))
            for i, (rid, text) in enumerate(self._TABS)
        )
        return f'<hierarchy rotation="0">{self._SECTIONS[self.current]}{bar}</hierarchy>'

    def tap(self, x, y):
        if y >= 2200:
            self.current = self._TABS[min(int(x // 360), 2)][1]

    def back(self):
        self.current = "Home"

    def scroll(self, direction="down"):
        pass

    def refresh(self, wait=0):
        return self.page_source()

    def current_package(self):
        return _LIST_APP


def test_a_tab_in_an_earlier_tabs_layout_with_its_own_data_is_reached():
    result = AppCrawler(SharedLayoutTabsDriver(), _LIST_APP, max_steps=60, max_depth=6).crawl()
    assert not any(g.reason == "tab_not_reached" for g in result.not_explored), result.not_explored
    assert result.stop_reason == "explored"
    assert any(el.label == "History" for _, el, _ in result.transitions)


def test_the_cli_kit_counts_the_tests_each_target_holds(tmp_path):
    from framework.cli.crawl_service import write_kit
    from tests.test_crawler import APP, FakeDriver

    result = AppCrawler(FakeDriver(), APP, max_steps=100).crawl()
    write_kit(
        result=result,
        output=str(tmp_path),
        package=APP,
        targets="python_pytest",
        style="pom",
        scaffold=False,
        server="http://localhost:4723",
        app_activity=None,
        launch_args=(),
    )
    tests = sum(
        len(re.findall(r"^def test_", f.read_text(encoding="utf-8"), re.M))
        for f in (tmp_path / "python_pytest").rglob("test_*.py")
    )
    assert tests and f"Tests: **{tests}** in each target" in (tmp_path / "coverage.md").read_text(encoding="utf-8")


def test_the_cli_coverage_line_says_it_covers_the_mapped_screens_only(tmp_path):
    from framework.cli.crawl_service import _write_coverage
    from framework.crawler.to_codegen import build_test_model

    result = AppCrawler(DeadCardTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    graph = build_graph(result, _BUNDLE)
    lines, _ = _write_coverage(tmp_path, _BUNDLE, result, graph, build_test_model(result, app_package=_BUNDLE))
    assert lines[0].startswith("Coverage of the screens the crawl mapped, not the whole app: "), lines[0]
    assert ": (see" not in lines[0]


def test_the_summary_counts_only_the_invariants_the_crawl_established(tmp_path):
    result = AppCrawler(LostSectionsDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    summary, read = _kit(result, tmp_path)
    assert "navigation_not_verified" in read["invariants.md"]  # an info line, not a finding
    assert summary["invariants"] == 0


def test_a_screen_is_one_way_only_when_every_screen_it_leads_to_was_checked():
    from tests.test_invariants import _btn, _graph, _screen

    # A -> B -> C, no way back from B or C. Back failed on B; C has a way out the crawl did not try.
    screens = {fp: _screen(fp, [_btn("Go", f"id/{fp}")]) for fp in "ABC"}
    graph = _graph(screens, [("A", _btn("Go", "id/A"), "B"), ("B", _btn("Go", "id/B"), "C")])
    found = {v.name: v for v in check_invariants(graph, back_failed=["B", "C"], unverified={"C": "untried"})}
    assert "no_return_path" not in found
    assert "a screen it leads to was not verified" in found["navigation_not_verified"].message


def test_a_seed_crawls_ways_back_reach_the_invariants():
    main = AppCrawler(FakeTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    seed = CrawlResult(back_returns=[("child", "parent")], returns_by_dismiss=[("sheet", "parent")])
    merged = _merge_results(main, seed)
    assert ("child", "parent") in merged.back_returns and ("sheet", "parent") in merged.returns_by_dismiss


def test_a_platforms_reports_do_not_count_the_merged_suites_tests(tmp_path):
    from framework.crawler.pipeline import build_cross_platform_kit
    from tests.test_cross_platform_kit import _results

    summary = build_cross_platform_kit(_results(), str(tmp_path), ["python_pytest"])
    assert f"**{summary['cases']}** test cases" in (tmp_path / "README.md").read_text(encoding="utf-8")
    for platform in ("android", "ios"):
        readme = (tmp_path / "platforms" / platform / "README.md").read_text(encoding="utf-8")
        assert "test cases" not in readme, readme


# ---- with the Compose tab sweep (#688) -----------------------------------------------------------


def _compose_ledger(result):
    from framework.crawler.to_codegen import build_test_model

    model = build_test_model(result, app_package=compose.APP)
    return build_coverage(result, build_graph(result, compose.APP), model).not_explored


def _compose_page(state, bar=True, extra=""):
    items = compose._CONTENT[state] + (compose._bar() if bar and state in compose.TABS else [])
    root = (
        f'<node class="android.widget.FrameLayout" resource-id="" text="" content-desc="" package="{compose.APP}" '
        f'clickable="false" bounds="[0,0][{compose.W},{compose.H}]">'
    )
    body = "".join(compose._compose(*i) for i in items) + extra
    return '<hierarchy rotation="0">' + root + body + "</node></hierarchy>"


def test_a_tab_never_tapped_is_not_said_to_have_opened_a_screen(monkeypatch):
    # Markets opens full screen, with no tab bar, and Back does not close it.
    monkeypatch.setattr(compose, "_page", lambda state: _compose_page(state, bar=state != "markets"))
    driver = compose.ComposeBankDriver()
    _crawler, result = compose._crawl(driver)
    assert not any(rid in ("tabBar.portfolio", "tabBar.card") for _src, rid, _dst in driver.real)
    gaps = {(g.reason, g.what) for g in result.not_explored}
    assert {("tab_bar_lost", "tabBar.portfolio"), ("tab_bar_lost", "tabBar.card")} <= gaps
    [line] = [line for line in _compose_ledger(result) if line["what"] == "tabBar.portfolio"]
    assert line["text"] == (
        "**tabBar.portfolio** on **EUR** was never tapped: from where its earlier taps left it, the crawl could "
        "not get back to a screen that shows the tab bar."
    )
    assert "Back" in line["fix"] and "not in the app" not in line["fix"]


def test_a_tab_a_gate_kept_covering_is_not_said_to_have_opened_a_screen():
    driver = compose.ComposeBankDriver(lock_on={2, 3})  # the lock comes up on both tries of Markets
    _crawler, result = compose._crawl(driver, waypoints=[compose._UNLOCK])
    assert ("gate_over_tab", "tabBar.markets") in {(g.reason, g.what) for g in result.not_explored}
    [line] = [line for line in _compose_ledger(result) if line["what"] == "tabBar.markets"]
    assert line["text"] == (
        "**tabBar.markets** on **EUR** was not explored: each time the crawl tapped it, a gate (a lock or "
        "sign-in screen) came up in place of its section."
    )


def test_a_tab_the_crawl_tapped_to_get_back_is_a_way_out_it_used():
    """The sweep taps the start tab on each section to get back to the start screen: a way out of
    that section the crawl used, not one it left untried."""
    driver = compose.ComposeBankDriver()
    _crawler, result = compose._crawl(driver)
    edges = compose._tap_edges(result)
    for section in ("markets", "portfolio", "card"):
        assert (section, "tabBar.home", "home") in edges
        assert "tabBar.home" not in way_out_evidence(result)["unverified"].get(compose.FP[section], ""), section
    assert all(edge in driver.real for edge in edges)
    graph = build_graph(result, compose.APP)
    assert not any(v.name == "navigation_not_verified" for v in check_invariants(graph, **way_out_evidence(result)))


class DeadPortfolioDriver(compose.ComposeBankDriver):
    def tap(self, x, y):
        if self.state != "passcode" and self._hit(x, y) == "tabBar.portfolio":
            self.taps += 1
            return
        super().tap(x, y)


def test_a_tab_that_changes_nothing_is_recorded_on_the_screen_it_was_tapped_on():
    # Started on Card, the sweep knows no tab back to the start while it taps Home, then Markets,
    # so it taps Portfolio on Markets: that is where the dead tab was tapped.
    _crawler, result = compose._crawl(DeadPortfolioDriver(start="card"))
    [gap] = [g for g in result.not_explored if g.reason == "tab_not_reached"]
    assert (gap.what, gap.where) == ("tabBar.portfolio", {compose.FP["markets"]: 1})


_QUERY = (
    f'<node class="android.widget.EditText" resource-id="markets.query" text="" content-desc="" '
    f'package="{compose.APP}" clickable="true" focusable="true" bounds="[40,600][1040,700]"/>'
)


class StuckKeyboardDriver(compose.ComposeBankDriver):
    """The Compose app with a search field on Markets: typing into it raises a keyboard that
    hide_keyboard does not get rid of, over the bottom of the screen and its tab bar."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.keyboard, self.taps_on_keyboard = False, 0

    def tap(self, x, y):
        if self.keyboard and y >= 1500:
            self.taps_on_keyboard += 1
            return
        if self.state != "passcode" and self._hit(x, y) == "markets.query":
            self.keyboard = True
            self.real.append(("markets", "markets.query", "markets"))
            return
        super().tap(x, y)

    def type_text(self, text):
        self.keyboard = True

    def send_keys(self, *args):
        self.keyboard = True

    def is_keyboard_shown(self):
        return self.keyboard

    def hide_keyboard(self):
        return False


class RestartingKeyboardDriver(StuckKeyboardDriver):
    def restart_app(self):
        self.keyboard, self.state, self.tab = False, "home", "home"
        return True


def _with_query(monkeypatch):
    monkeypatch.setattr(
        compose, "_page", lambda state: _compose_page(state, extra=_QUERY if state == "markets" else "")
    )


def test_a_keyboard_raised_mid_sweep_is_named_for_the_tabs_it_covers(monkeypatch):
    _with_query(monkeypatch)
    driver = StuckKeyboardDriver()
    _crawler, result = compose._crawl(driver)
    assert driver.keyboard and driver.taps_on_keyboard == 0
    gaps = {(g.reason, g.what) for g in result.not_explored}
    # Pass 1 never got to tap Portfolio or Card: the keyboard Markets' form raised covered them.
    assert {("keyboard_over_tabs", "tabBar.portfolio"), ("keyboard_over_tabs", "tabBar.card")} <= gaps
    assert not any(reason == "lost_navigation" and what for reason, what in gaps)


def test_after_a_restart_mid_sweep_the_sweep_goes_on_from_the_screen_the_app_shows(monkeypatch):
    _with_query(monkeypatch)
    driver = RestartingKeyboardDriver()
    _crawler, result = compose._crawl(driver)
    assert result.restarts and driver.taps_on_keyboard == 0
    assert set(compose.TABS) <= driver.visited
    assert not any(g.reason == "keyboard_over_tabs" for g in result.not_explored)
    # Every edge names the screen its tap was really made on: after the restart that is Home,
    # not Markets, where the keyboard went up.
    fp = {parse_screen(compose._page(state)).fingerprint: state for state in compose._CONTENT}
    edges = [(fp[t.src], t.element.resource_id, fp[t.dst]) for t in result.transitions if t.kind == "tap"]
    assert all(edge in driver.real for edge in edges)


def test_a_reanchor_says_afresh_whether_a_keyboard_covered_the_bar():
    crawler = AppCrawler(compose.ComposeBankDriver(), compose.APP)
    home = parse_screen(compose._page("home"))
    crawler._learn_nav_bar(home)
    tab = next(e for e in home.interactive() if e.resource_id == "tabBar.markets")
    crawler._bar_covered = True  # left over from an earlier section a keyboard did cover
    assert not crawler._reanchor(tab, "a screen the tab never opens", CrawlResult())
    assert crawler._bar_covered is False  # this one was lost with the bar clear

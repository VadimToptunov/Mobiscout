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
from framework.crawler.pipeline import _merge_results, build_kit
from tests.test_crawler_tabs import _BUNDLE, FakeTabDriver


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
    """The four-tab app whose tab taps stop working after the first pass (the iOS gate: a strict
    re-anchor never matched again), so the crawl maps every section root and loses each one."""

    def __init__(self):
        super().__init__()
        self.switches = 0

    def tap(self, x, y):
        if self._hit(x, y) in {"Home", "Markets", "Portfolio", "Card"}:
            self.switches += 1
            if self.switches > 4:
                return
        super().tap(x, y)


def test_tab_sections_the_crawl_lost_are_not_called_traps(tmp_path):
    result = AppCrawler(LostSectionsDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    assert {g.reason for g in result.not_explored} == {"lost_navigation"}
    _, read = _kit(result, tmp_path)
    md = read["invariants.md"]
    assert "dead_ends" not in md and "no_return_path" not in md and "trap the user" not in md
    assert "navigation_not_verified" in md
    # Pages (and so every report) name the fake's sections after their first control: the Markets
    # section is "EUR".
    assert "**EUR** (the crawl lost its way back to it)" in md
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
    assert sheet not in {graph._node(n).fingerprint for n in found["navigation_not_verified"].screens}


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
    assert "(**100%**) — of the screens the crawl mapped, not the whole app" in read["coverage.md"]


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
    home = next(iter(result.screens))
    result.note_gap("lost_navigation", where=home, count=2)
    [line] = [line for line in _ledger(result) if line["reason"] == "lost_navigation"]
    assert line["text"].startswith("**Overview**: the crawl could not get back to it")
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
        assert name == "Overview" or f"**{name}**" in read["invariants.md"]  # the entry is not listed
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

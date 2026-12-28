"""The kit's reports say what its tests do and what the crawl established — no more (live gates,
2026-12-27: ChaosBank iOS + Android, Now in Android, Wonderous, NetNewsWire).

* COVERAGE-OVERCLAIM (ChaosBank iOS): coverage counted an element as covered — and tapped — on
  every screen where a locator of the same value was used anywhere: the tab bar read as tapped on
  all four tabs. It is now read off the kit's runnable tests, screen by screen.
* COVERAGE-FALSE-100 (ChaosBank Android): a screen whose only tests are skipped, or which no test
  uses, was marked Tested and counted in a 100%.
* WND-1 / NNW-5 (Wonderous, NetNewsWire): a crawl held on its first screen (a swipe-only
  onboarding, a system alert) said it "explored everything it could reach".
* NNW-5: unreachable_screens called screens the crawl stood on unreachable.
* LEDGER-CRAWL-AGAIN-ADVICE (ChaosBank iOS): a way back lost after the crawl restarted the app said
  "crawl again", which restarts the app the same way.
* NIA-4 (Now in Android): a tap recorded twice was counted as two transitions, and the summary's
  invariant count (claims) disagreed with invariants.md (which listed an unverified line).
* CUCUMBER-SKIPPED-CASES-ARE-COMMENTS / NNW-7: a scenario the kit could not build was a comment in
  the .feature file, so a Cucumber run reported nothing skipped while pytest/NUnit did.
* NNW-8: deeplinks.md in an iOS kit gave an adb command.

Review of #692: the screen share left screens with no recorded path out of its denominator (100%
over the one screen it could route to); "skipped in each" counted skipped tests in flat targets
that hold none, and coverage was read off the Page-Object model whatever targets were written and
before the only-new / quota filters; restart advice reached ways back lost before any restart; a
"no way on" line contradicted the ledger's own diagnosis of the entry; coverage.json said 100% with
nothing machine-readable to say it was of the mapped screens only.

Every fixture is synthetic, modelled on the shape of the gate's dumps.
"""

import json
import re
from pathlib import Path

import pytest

from framework.codegen.emitters._naming import snake
from framework.crawler.app_crawler import AppCrawler
from framework.crawler.coverage_report import with_untried_interactions
from framework.crawler.graph import build_graph
from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, Transition
from framework.crawler.pipeline import _merge_results, build_kit
from tests.test_crawler_keyboard_and_settle import RestartingPadDriver
from tests.test_crawler_tabs import _BUNDLE, _TABS, FakeTabDriver
from tests.test_kit_reports_honest import LostSectionsDriver

_APP = "com.example.bank"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _kit(result, tmp_path, package=_APP, targets=("python_pytest",)):
    summary = build_kit(result, {"package": package, "output": str(tmp_path), "targets": list(targets)})
    return summary, json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))


def _el(cls, rid="", text="", desc="", clickable=True, y=0):
    return CrawlElement(
        resource_id=rid,
        text=text,
        content_desc=desc,
        class_name=cls,
        clickable=clickable,
        bounds=(0, y, 300, y + 60),
        package=_APP,
    )


def _python_calls(kit: Path):
    """(page variable, method) of every page call the kit's pytest tests make."""
    source = "".join(p.read_text(encoding="utf-8") for p in (kit / "python_pytest" / "tests").glob("test_*.py"))
    return set(re.findall(r"\b(\w+)_page\.(\w+)\(", source))


# ---- COVERAGE-OVERCLAIM / COVERAGE-FALSE-100 -----------------------------------------------------


def test_tapped_and_tested_are_what_the_tests_do_screen_by_screen(tmp_path):
    """The four-tab app: every screen shows the same tab bar, so on master a tab tapped on one
    screen read as tapped on all of them, and a sheet no test opens read as tested."""
    result = AppCrawler(FakeTabDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    _, cov = _kit(result, tmp_path, package=_BUNDLE)
    calls = _python_calls(tmp_path)

    taps = {(page, method) for page, method in calls if method.startswith(("tap_", "enter_"))}
    assert cov["elements_tapped"] == len(taps), (cov["elements_tapped"], sorted(taps))
    used_pages = {page for page, _ in calls}
    for screen in cov["screens"]:
        page = snake(screen["name"])
        assert screen["tested"] == (page in used_pages), screen
        if page not in used_pages:
            assert screen["covered_elements"] == 0 and screen["tapped_elements"] == 0, screen
        tapped_here = {m for p, m in taps if p == page}
        assert screen["tapped_elements"] == len(tapped_here), (screen, tapped_here)


def _card_state(fp: str, frozen: bool) -> CrawlScreen:
    """The Card tab: a freeze toggle, an unlabelled inner switch and the tab bar. Frozen or not,
    it holds the same controls (only the toggle's value differs), so nothing on it tells the two
    states apart — the kit cannot prove which one a tap arrived at."""
    value = "1" if frozen else "0"
    return CrawlScreen(
        fp,
        [
            _el("android.widget.TextView", text="Card", clickable=False, y=100),
            _el("android.widget.Switch", rid="card.freezeToggle", desc="Freeze card", text=value, y=200),
            _el("android.widget.Switch", text=value, y=260),  # unlabelled, inside the toggle
            _el("android.widget.Button", rid="card.pinButton", desc="Show PIN", y=320),
            _el("android.widget.Button", rid="tabBar.home", desc="Home", y=800),
            _el("android.widget.Button", rid="tabBar.card", desc="Card", y=800),
        ],
        platform="android",
    )


def _card_app() -> CrawlResult:
    home = CrawlScreen(
        "home",
        [
            _el("android.widget.TextView", rid="home.title", text="Home", clickable=False, y=100),
            _el("android.widget.Button", rid="home.notificationsBell", desc="Notifications", y=150),
            _el("android.widget.Button", rid="tabBar.home", desc="Home", y=800),
            _el("android.widget.Button", rid="tabBar.card", desc="Card", y=800),
        ],
        platform="android",
    )
    card, frozen = _card_state("card", frozen=False), _card_state("card_frozen", frozen=True)
    result = CrawlResult(screens={"home": home, "card": card, "card_frozen": frozen}, stop_reason="explored")
    result.transitions = [
        Transition("home", home.elements[3], "card"),
        Transition("card", card.elements[1], "card_frozen"),
        Transition("card_frozen", frozen.elements[4], "home"),
    ]
    return result


def test_a_screen_whose_only_tests_are_skipped_is_not_tested(tmp_path):
    """ChaosBank Android: Card and its frozen state hold the same controls, so every test that
    would arrive there is skipped — on master both still read Tested, and the screens 100%."""
    summary, cov = _kit(_card_app(), tmp_path)
    assert summary["not_generated"] >= 1
    by_fp = {s["fingerprint"]: s for s in cov["screens"]}
    for fp in ("card", "card_frozen"):
        assert not by_fp[fp]["tested"] and by_fp[fp]["covered_elements"] == 0, by_fp[fp]
    assert cov["screen_coverage_pct"] < 100
    md = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    assert "(**100%**)" not in md
    assert re.search(r"\| Card \|[^\n]*\| — \|", md), md
    # What the runners report adds up: the skipped tests are counted next to the runnable ones.
    assert f"plus **{summary['not_generated']}** skipped in each" in md


# ---- LEDGER-CRAWL-AGAIN-ADVICE ------------------------------------------------------------------


class RenamedAfterRestartDriver(RestartingPadDriver):
    """The stuck number pad on Card makes the crawl restart the app, and the app comes back with
    every tab button renamed and relabelled ("Home" becomes "tabBar.home"), so no tab root the crawl
    recorded before the restart is recognised again. (A name alone switching to the identifier, as
    ChaosBank iOS does, no longer loses a root: see tests/test_screen_identity.py.)"""

    def __init__(self):
        super().__init__()
        self.restarted = False

    def restart_app(self):
        self.restarted = True
        return super().restart_app()

    def page_source(self):
        source = super().page_source()
        if self.restarted:
            for _type, name, _x in _TABS:
                source = source.replace(
                    f'name="{name}" label="{name}"', f'name="tabBar.{name.lower()}" label="tabBar.{name.lower()}"'
                )
        return source


def test_a_way_back_lost_after_a_restart_names_the_restart_not_crawl_again(tmp_path):
    result = AppCrawler(RenamedAfterRestartDriver(), _BUNDLE, max_steps=80, max_depth=8).crawl()
    assert result.restarts
    lost = [g for g in result.not_explored if g.reason == "lost_navigation"]
    assert lost, "the renamed tabs must lose the crawl its way back"
    _, cov = _kit(result, tmp_path, package=_BUNDLE)
    lines = [line for line in cov["not_explored"] if line["reason"] == "lost_navigation"]
    assert lines
    for line in lines:
        assert "crawl again." not in line["fix"].lower(), line["fix"]
        assert "restarted the app before tapping" in line["fix"], line["fix"]
        assert "a keyboard over the tab bar could not be dismissed" in line["fix"], line["fix"]
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "The cause is in the crawl, not in the app: crawl again." not in readme


def test_a_way_back_lost_without_a_restart_keeps_its_advice(tmp_path):
    result = AppCrawler(LostSectionsDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    assert not result.restarts
    _, cov = _kit(result, tmp_path, package=_BUNDLE)
    assert all("restart" not in line["fix"] for line in cov["not_explored"])


# ---- WND-1 / NNW-5: a crawl held on its first screen -------------------------------------------


def _onboarding() -> CrawlResult:
    """Wonderous: a Flutter onboarding you can only swipe through. Its one control, the hint,
    does nothing when tapped."""
    hint = _el("android.view.View", desc="Swipe left to continue", y=2000)
    screen = CrawlScreen(
        "intro",
        [
            _el("android.widget.SeekBar", desc="Journey to the past", clickable=False, y=66),
            _el("android.view.View", desc="Wonderous", clickable=False, y=266),
            _el("android.view.View", desc="page 1 of 3.", clickable=False, y=1637),
            hint,
        ],
        platform="android",
    )
    result = CrawlResult(screens={"intro": screen}, stop_reason="explored")
    result.transitions = [Transition("intro", hint, "intro")]
    return result


def _alert_over_the_app() -> CrawlResult:
    """NetNewsWire: a system alert the crawl cannot see covers the app, so no tap on the feeds
    list goes anywhere; a relative timestamp splits the list into a second, pathless screen."""

    def feeds(fp, updated):
        return CrawlScreen(
            fp,
            [
                _el("XCUIElementTypeStaticText", rid="Feeds", text="Feeds", clickable=False, y=50),
                _el("XCUIElementTypeButton", rid="Settings", desc="Settings", y=100),
                _el("XCUIElementTypeButton", rid="Starred", desc="Starred", y=200),
                _el("XCUIElementTypeStaticText", text=updated, clickable=False, y=900),
            ],
            platform="ios",
        )

    first, second = feeds("feeds", "Updated Just Now"), feeds("feeds_later", "Updated 1 minute ago")
    result = CrawlResult(screens={"feeds": first, "feeds_later": second}, stop_reason="explored")
    result.transitions = [
        Transition("feeds", first.elements[1], "feeds"),
        Transition("feeds", first.elements[2], "feeds"),
        Transition("feeds_later", second.elements[1], "feeds_later"),
    ]
    return result


@pytest.mark.parametrize("fixture", [_onboarding, _alert_over_the_app])
def test_a_crawl_held_on_its_first_screen_never_says_it_explored_everything(tmp_path, fixture):
    summary, cov = _kit(fixture(), tmp_path)
    assert summary["stop_reason"] == "explored_with_gaps"
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    md = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    for text in (readme, md):
        assert "explored everything" not in text
        assert "Not reached, and why" in text
    assert "not the whole app" in md
    assert cov["not_explored"]


def test_a_swipe_only_onboarding_is_named_as_the_gap(tmp_path):
    _, cov = _kit(_onboarding(), tmp_path)
    [line] = cov["not_explored"]
    assert line["reason"] == "swipe_only"
    assert "has a pager the crawl did not page through (**page 1 of 3.**)" in line["text"]


def test_an_alert_held_first_screen_says_no_tap_got_off_it(tmp_path):
    _, cov = _kit(_alert_over_the_app(), tmp_path)
    [line] = cov["not_explored"]
    assert line["reason"] == "no_way_on"
    assert "nothing the crawl tapped here opened another screen" in line["text"]
    assert "a system alert over the app" in line["fix"]


def test_a_crawl_that_got_on_from_its_first_screen_still_reads_as_explored(tmp_path):
    result = _card_app()
    result.transitions.append(Transition("card", result.screens["card"].elements[3], "card"))
    summary, cov = _kit(result, tmp_path)
    assert summary["stop_reason"] == "explored" and cov["not_explored"] == []


# ---- NNW-5: screens the crawl stood on are never "unreachable" ----------------------------------


def test_a_reached_screen_with_no_recorded_path_is_not_called_unreachable(tmp_path):
    summary, _ = _kit(_alert_over_the_app(), tmp_path)
    invariants = (tmp_path / "invariants.md").read_text(encoding="utf-8")
    assert "unreachable_screens" not in invariants and "can't be reached" not in invariants
    assert "path_not_recorded" in invariants
    assert summary["invariants"] == 0
    md = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    assert "## Unreachable" not in md and "discovered but unreachable" not in md
    assert "## No recorded path from the entry (1)" in md


# ---- NIA-4: counts agree across the kit --------------------------------------------------------


def _twice_recorded() -> CrawlResult:
    """Now in Android: the crawl recorded the tap on Interests twice."""
    tab = _el("android.widget.Button", rid="nav.interests", desc="Interests", y=800)
    home = CrawlScreen(
        "home",
        [_el("android.widget.TextView", rid="home.title", text="Now in Android", clickable=False), tab],
        platform="android",
    )
    interests = CrawlScreen(
        "interests",
        [
            _el("android.widget.TextView", rid="interests.title", text="Interests", clickable=False),
            _el("android.widget.Button", rid="nav.home", desc="For you", y=800),
        ],
        platform="android",
    )
    result = CrawlResult(screens={"home": home, "interests": interests}, stop_reason="explored")
    result.transitions = [
        Transition("home", tab, "interests"),
        Transition("home", tab, "interests"),
        Transition("interests", interests.elements[1], "home"),
    ]
    return result


def test_a_tap_recorded_twice_is_one_transition_everywhere(tmp_path):
    summary, _ = _kit(_twice_recorded(), tmp_path)
    graph = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    assert summary["transitions"] == graph["metrics"]["transitions"] == 2
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "**2** transition(s) mapped" in readme
    inventory = json.loads((tmp_path / "inventory.json").read_text(encoding="utf-8"))
    assert len(inventory["flows"]) == 2


def test_invariants_md_counts_what_the_summary_counts(tmp_path):
    result = AppCrawler(LostSectionsDriver(), _BUNDLE, max_steps=60, max_depth=8).crawl()
    summary, _ = _kit(result, tmp_path, package=_BUNDLE)
    md = (tmp_path / "invariants.md").read_text(encoding="utf-8")
    assert summary["invariants"] == 0
    assert md.startswith("# Structural invariants\n\nNo structural findings among")
    findings, _, unverified = md.partition("## Not verified")
    assert "navigation_not_verified" not in findings and "navigation_not_verified" in unverified


# ---- NNW-8: a deeplink command for the kit's own platform ---------------------------------------


def test_an_ios_kit_gives_no_adb_command(tmp_path):
    build_kit(
        _alert_over_the_app(),
        {"package": _APP, "output": str(tmp_path), "platform": "ios", "deeplinks": ["nnw://feed"], "tests": False},
    )
    md = (tmp_path / "deeplinks.md").read_text(encoding="utf-8")
    assert "xcrun simctl openurl booted" in md and "adb" not in md


# ---- Review of #692 ----------------------------------------------------------------------------


def test_a_screen_with_no_recorded_path_counts_in_the_screen_share(tmp_path):
    """NetNewsWire: the crawl stood on Feeds 2, but recorded no path to it, so no test reaches it.
    It counts against the share (1 of 2), and coverage.json never calls it unreachable."""
    _, cov = _kit(_alert_over_the_app(), tmp_path)
    assert (cov["screens_total"], cov["screens_tested"], cov["screen_coverage_pct"]) == (2, 1, 50)
    assert (cov["screens_with_path"], cov["screens_without_path"]) == (1, 1)
    assert "unreachable" not in cov and "screens_reachable" not in cov
    by_fp = {s["fingerprint"]: s for s in cov["screens"]}
    assert by_fp["feeds_later"]["has_path"] is False and "reachable" not in by_fp["feeds_later"]
    md = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    assert "**1/2** screens tested (**50%**); 1 of them with no recorded path from the entry" in md


def test_skipped_tests_are_counted_only_in_the_targets_that_hold_them(tmp_path):
    """A Page-Object target carries the scenarios it could not build as skipped tests; a flat
    Maestro flow of the same kit holds none."""
    summary, cov = _kit(_card_app(), tmp_path, targets=("python_pytest", "maestro"))
    assert summary["not_generated"] == 2
    assert not any(p.name.startswith("skip") for p in (tmp_path / "maestro").iterdir())
    assert cov["skipped_in"] == ["python_pytest"]
    md = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    assert "plus **2** skipped in `python_pytest`" in md and "skipped in each" not in md


def test_coverage_is_read_off_the_targets_the_kit_holds(tmp_path):
    """Maestro alone: its flow checks Card, so Card is tested. With pytest too, whose Card tests
    are skipped, a screen counts only when every target tests it. With Espresso, whose every test
    is skipped (it has no matcher for these XPath-only locators), or with no test written (the one
    target failed), nothing is tested."""
    _, maestro = _kit(_card_app(), tmp_path / "maestro", targets=("maestro",))
    card = {s["fingerprint"]: s for s in maestro["screens"]}["card"]
    assert card["tested"] and card["covered_elements"] > 0 and maestro["skipped"] == 0

    _, both = _kit(_card_app(), tmp_path / "both", targets=("python_pytest", "maestro"))
    card = {s["fingerprint"]: s for s in both["screens"]}["card"]
    assert not card["tested"] and card["covered_elements"] == 0

    summary, espresso = _kit(_card_app(), tmp_path / "espresso", targets=("kotlin_espresso",))
    assert summary["targets"] == ["kotlin_espresso"] and espresso["tests"] == {"kotlin_espresso": 0}
    assert espresso["screens_tested"] == 0 and espresso["elements_covered"] == 0

    compose = _card_app()  # ChaosBank's own toolkit: these bare ids are Compose testTags, which refuse Espresso
    for screen in compose.screens.values():
        screen.toolkit = "compose"
    summary, none = _kit(compose, tmp_path / "none", targets=("kotlin_espresso",))
    assert summary["targets"] == []
    assert none["screens_tested"] == 0 and none["elements_covered"] == 0


def test_coverage_counts_only_the_tests_the_quota_left(tmp_path, monkeypatch):
    """A free-tier quota of one case drops the test that taps For you on Interests: coverage
    must not count it, as the Tests line of the same file does not."""
    import framework.licensing

    _, full = _kit(_twice_recorded(), tmp_path / "full")
    monkeypatch.setattr(framework.licensing, "cap_tests", lambda n: min(n, 1))
    _, capped = _kit(_twice_recorded(), tmp_path / "capped")
    calls = _python_calls(tmp_path / "capped")
    assert ("interests", "tap_for_you") not in calls
    interests = {s["fingerprint"]: s for s in capped["screens"]}["interests"]
    assert interests["covered_elements"] == 0
    assert capped["elements_covered"] < full["elements_covered"]
    assert capped["elements_tapped"] == sum(1 for _, m in calls if m.startswith("tap_"))


def _lost(fp: str) -> CrawlScreen:
    return CrawlScreen(fp, [_el("android.widget.Button", rid=f"{fp}.go", desc=f"Go {fp}")], platform="android")


def _ledger(result: CrawlResult):
    from framework.crawler.coverage_report import build_coverage
    from framework.codegen.ir import TestModel

    graph = build_graph(result, _APP)
    lines = build_coverage(result, graph, TestModel(name="S", app_package=_APP)).not_explored
    return {tuple(line["fingerprints"]): line["fix"] for line in lines}


def test_restart_advice_only_on_a_way_back_lost_after_the_restart():
    """A section whose way back was lost before the crawl restarted the app keeps the plain
    advice; only the one lost after the restart is put down to it."""
    result = CrawlResult(screens={"home": _lost("home"), "a": _lost("a"), "b": _lost("b")}, stop_reason="explored")
    result.note_gap("lost_navigation", where="a", count=2)
    result.restarts.append("restarted the app before tapping Card: a keyboard over the tab bar could not be dismissed")
    result.note_gap("lost_navigation", where="b", count=1, after_restart=result.restarts[-1])
    fixes = _ledger(result)
    assert fixes[("a",)].startswith("Crawl again; if it repeats, check that Back returns")
    assert "restarted the app before tapping Card" in fixes[("b",)]


def test_a_seed_crawls_restart_does_not_explain_the_main_crawls_lost_way_back():
    main = CrawlResult(screens={"home": _lost("home"), "a": _lost("a")}, stop_reason="explored_with_gaps")
    main.note_gap("lost_navigation", where="a", count=2)
    seed = CrawlResult(screens={"deep": _lost("deep")}, stop_reason="explored")
    seed.restarts.append("restarted the app before tapping Home: a keyboard over the tab bar could not be dismissed")
    merged = _merge_results(main, seed)
    assert merged.restarts
    assert "restart" not in _ledger(merged)[("a",)]


@pytest.mark.parametrize(
    "reason", ["update_wall", "captcha", "integrity_block", "paywall", "empty_screen", "unreadable_screen"]
)
def test_no_generic_no_way_on_line_beside_the_entrys_own_diagnosis(reason):
    wall = CrawlScreen(
        "wall",
        [
            _el("android.widget.TextView", text="Update required", clickable=False),
            _el("android.widget.Button", text="Go"),
        ],
        platform="android",
    )
    result = CrawlResult(screens={"wall": wall}, stop_reason="explored_with_gaps")
    result.note_gap(reason, "Go", "wall")
    out = with_untried_interactions(result, _APP)
    assert [g.reason for g in out.not_explored] == [reason]


@pytest.mark.parametrize(
    "fixture, explored",
    [(_onboarding, False), (_alert_over_the_app, False), (_twice_recorded, True)],
)
def test_coverage_json_says_whether_its_shares_are_of_the_whole_app(tmp_path, fixture, explored):
    """Wonderous: one screen behind a pager reads 100% — of the one screen mapped. coverage.json
    says so in a field a CI gate can read, not only in the Markdown."""
    _, cov = _kit(fixture(), tmp_path)
    assert cov["explored_everything"] is explored

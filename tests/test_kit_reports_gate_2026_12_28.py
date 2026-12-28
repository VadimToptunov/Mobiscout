"""The kit's reports agree with each other and with the tests (live gates, 2026-12-28).

Regressions from the 2026-12-28 gates, each rebuilt as a minimal synthetic fixture:

* AP-13 / NNW-5 / WND-13 (AntennaPod, NetNewsWire, Wonderous): a screen counted as tested when a
  test only tapped its way through it (Refresh on the way to "Configure home screen"), or only
  tapped a control the crawl saw land on it (Manton Reece 7) — with no check there at all.
* AP-13: "tested" was taken from the weakest target — a screen the passing Appium tests assert
  read untested because the Espresso kit skips that test (see also
  tests/codegen/test_espresso_flutter_gate_2026_12_27.py).
* AP-22 / SCREEN-COUNT-INCONSISTENT / COVERAGE-FALSE-100 #2 / NNW-5 / WND-13: the README and the
  summary counted recorded screen states, coverage.md and the graph logical screens (pages).
* GRAPH-DEADEND-RESIDUE / GRAPH-DEADEND-CONTRADICTS-INVARIANTS (ChaosBank): graph.json, graph.mmd
  and the inventory drew a screen with a tab bar as a dead end that invariants.md does not report.
* IOS-TAB-NAMED-BY-VALUE (ChaosBank iOS): the graph and the inventory named the selected tab by its
  XCUI value "1" and the bell by its badge "3".
* COVERAGE-OVERCLAIM residual (ChaosBank iOS): the inventory's ✓ column read as "covered".
* NIA-15 (Now in Android): "Done stayed disabled: nothing the crawl tapped enabled it", though a tap
  the crawl made there led to it enabled.
* COVERAGE-FALSE-100 #1 / NNW-5 (ChaosBank Android, NetNewsWire): the ledger said the crawl "could
  not get back" to the screen the app opens on, and predicted a new crawl would end the same.
* COVERAGE-FALSE-100 #3: the README's test count left out the skipped tests every runner reports,
  and coverage.md added the crawl's own case count beside the runners'.
* WND-13: the onboarding pager the crawl swiped to its last page read as "not paged through";
  invariants.md listed the screens past it as having no recorded path, though the record holds
  the swipe there.
* NNW-5: the README repeated one restart reason once per restart.
"""

import json
import re
from dataclasses import replace

import pytest

from framework.codegen.framework_model import Call, ElementDef, FrameworkModel, PageDef, Scenario
from framework.codegen.ir import Platform, Selector, SelectorStrategy
from framework.crawler.coverage_report import build_coverage
from framework.crawler.graph import build_graph, to_json, to_mermaid
from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, Transition
from framework.crawler.pipeline import build_kit
from framework.crawler.report import inventory_markdown
from framework.crawler.to_codegen import build_test_model
from tests.codegen.test_codegen_steps_gate_2026_12_27 import _BANK, _bank, _ios, _ios_tab_screen
from tests.test_reports_match_the_kit import _card_app

PKG = "com.example.pod"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(rid, text="", desc="", clickable=True, y=0, enabled=True, cls="android.widget.Button"):
    return CrawlElement(
        resource_id=f"{PKG}:id/{rid}" if rid else "",
        text=text,
        content_desc=desc,
        class_name=cls,
        clickable=clickable,
        bounds=(0, y, 1080, y + 120),
        package=PKG,
        enabled=enabled,
    )


def _kit(result, tmp_path, targets=("python_pytest",), package=PKG):
    summary = build_kit(result, {"package": package, "output": str(tmp_path), "targets": list(targets)})
    return summary, json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))


def _read(tmp_path, name):
    return (tmp_path / name).read_text(encoding="utf-8")


# ---- AP-13 / NNW-5 / WND-13: passing through a screen does not test it ---------------------------


def _podcast() -> CrawlResult:
    """AntennaPod's shape: Home opens Queue (whose Sort opens Sort options) and, through More
    options, a menu (Refresh) whose item opens "Configure home screen"."""
    title = "android.widget.TextView"
    screens = {
        "home": [_el("home_title", "Home", clickable=False, cls=title), _el("more", desc="More options", y=200)]
        + [_el("nav_queue", "Queue", y=400)],
        "menu": [_el("refresh", "Refresh"), _el("configure", "Configure home screen", y=200)],
        "configure": [_el("configure_title", "Configure home screen", clickable=False, cls=title)],
        "queue": [_el("queue_title", "Queue", clickable=False, cls=title), _el("sort", "Sort", y=200)],
        "sort": [_el("sort_title", "Sort options", clickable=False, cls=title)],
    }
    result = CrawlResult(stop_reason="explored")
    for fp, elements in screens.items():
        result.screens[fp] = CrawlScreen(fp, elements, platform="android")
    s = {fp: screen.elements for fp, screen in result.screens.items()}
    result.transitions = [
        Transition("home", s["home"][1], "menu"),
        Transition("menu", s["menu"][1], "configure"),
        Transition("home", s["home"][2], "queue"),
        Transition("queue", s["queue"][1], "sort"),
    ]
    return result


def _page(name, fp, elements, identity=None):
    return PageDef(name=name, title=name, elements=elements, identity=identity, fingerprint=fp, states=[fp])


def _element(key, source, role="tap", enters=()):
    return ElementDef(
        key=key,
        selector=Selector(SelectorStrategy.ID, source.resource_id),
        role=role,
        label=source.label,
        sources=[source],
        enters=set(enters),
    )


def _podcast_model(result: CrawlResult) -> FrameworkModel:
    """The kit's tests: Home's test opens Queue and checks it; Configure's taps through the menu
    (which nothing checks: AntennaPod's Refresh could not be told apart); Queue's taps Sort and
    stops there (NetNewsWire: a test that taps a row and fails before it checks what opened)."""
    s = {fp: screen.elements for fp, screen in result.screens.items()}
    pages = [
        _page(
            "Home",
            "home",
            [
                _element("title", s["home"][0], "text"),
                _element("more", s["home"][1], enters={"menu"}),
                _element("queue", s["home"][2], enters={"queue"}),
            ],
            "title",
        ),
        _page(
            "Menu",
            "menu",
            [_element("refresh", s["menu"][0]), _element("configure", s["menu"][1], enters={"configure"})],
        ),
        _page("Configure", "configure", [_element("title", s["configure"][0], "text")], "title"),
        _page(
            "Queue",
            "queue",
            [_element("title", s["queue"][0], "text"), _element("sort", s["queue"][1], enters={"sort"})],
            "title",
        ),
        _page("Sort", "sort", [_element("title", s["sort"][0], "text")], "title"),
    ]
    scenarios = [
        Scenario(
            "home_opens_queue",
            "Tapping Queue opens Queue.",
            [Call("Home", "is_displayed"), Call("Home", "tap", "queue"), Call("Queue", "is_displayed")],
            "Queue",
        ),
        Scenario(
            "configure_home_screen",
            "The configure home screen screen shows its expected controls.",
            [
                Call("Home", "is_displayed"),
                Call("Home", "tap", "more"),
                Call("Menu", "tap", "configure"),
                Call("Configure", "is_displayed"),
            ],
            "Configure",
        ),
        Scenario("queue_sort", "Tapping Sort.", [Call("Home", "tap", "queue"), Call("Queue", "tap", "sort")], "Queue"),
    ]
    return FrameworkModel(PKG, None, Platform.ANDROID, [], pages, scenarios)


def test_a_screen_a_test_only_passes_through_is_not_tested():
    result = _podcast()
    fm = _podcast_model(result)
    report = build_coverage(result, build_graph(result, PKG), build_test_model(result, PKG), fm, flat=False)
    rows = {s.fingerprint: s for s in report.screens}
    # The menu is only tapped through on the way to Configure: covered (its item is tapped), untested.
    assert not rows["menu"].tested and rows["menu"].covered_elements == 1, rows["menu"]
    # Sort options: a test tapped Sort, which the crawl saw open it, but checked nothing there.
    assert not rows["sort"].tested, rows["sort"]
    assert rows["home"].tested and rows["queue"].tested and rows["configure"].tested
    assert report.screens_tested == 3
    assert "Screens: **3/5** screens tested" in report.to_markdown()


def test_a_screen_the_weakest_target_skips_is_tested_and_names_that_target():
    result = _podcast()
    fm = _podcast_model(result)
    espresso = replace(fm, scenarios=[sc for sc in fm.scenarios if sc.name != "home_opens_queue"])
    report = build_coverage(
        result, build_graph(result, PKG), build_test_model(result, PKG), fm, False, {"kotlin_espresso": espresso}
    )
    rows = {s.fingerprint: s for s in report.screens}
    assert rows["queue"].tested and rows["queue"].untested_in == ["kotlin_espresso"]
    assert rows["home"].untested_in == [] and rows["configure"].untested_in == []
    assert report.screens_tested_in() == {"kotlin_espresso": 2}
    md = report.to_markdown()
    assert "Screens: **3/5** screens tested" in md and "`kotlin_espresso` tests **2/5** of them" in md, md
    assert re.search(r"\| Queue \|[^\n]*\| ✅ \| untested in `kotlin_espresso` \|", md), md
    assert json.loads(report.to_json())["screens_tested_in"] == {"kotlin_espresso": 2}


# ---- AP-22 / SCREEN-COUNT-INCONSISTENT: one screen count everywhere ------------------------------


def test_every_report_counts_the_same_screens(tmp_path):
    result = _bank()  # Markets recorded in two states: 3 screens, 4 recorded states
    result.stop_reason = "step_budget"
    summary, cov = _kit(result, tmp_path, package=_BANK)
    assert cov["screens_total"] == 3 and summary["screens"] == 3 and summary["screen_states"] == 4
    readme = _read(tmp_path, "README.md")
    assert "after 3 screens" in readme and "after 4 screens" not in readme, readme
    assert "**3** screen(s) (4 recorded states) and" in readme, readme
    assert "after 3 screens" in _read(tmp_path, "coverage.md")
    assert "3 screen(s) (4 recorded states) discovered" in _read(tmp_path, "inventory.md")
    assert "among the 3 screen(s) (4 recorded states) the crawl mapped" in _read(tmp_path, "invariants.md")
    # The graph draws one node per screen, and the README says its states share it.
    mermaid = re.search(r"```mermaid\n(.*?)```", readme, re.S).group(1)
    assert len(re.findall(r"^\s+N\d+[\[(]", mermaid, re.M)) == 3
    assert "the states the crawl recorded of a screen share its node" in readme


# ---- GRAPH-DEADEND: the graph's dead ends are invariants.md's -------------------------------------


def _bank_stuck_on_portfolio() -> CrawlResult:
    """``_bank`` with no tap out of Portfolio recorded: the crawl never used its tab bar there."""
    result = _bank()
    result.transitions = [t for t in result.transitions if t[0] != "portfolio"]
    result.stop_reason = "explored"
    return result


def test_the_graph_draws_no_dead_end_invariants_does_not_report(tmp_path):
    result = _bank_stuck_on_portfolio()
    _kit(result, tmp_path, package=_BANK)
    assert "navigation_not_verified" in _read(tmp_path, "invariants.md")  # not reported as a trap...
    assert json.loads(_read(tmp_path, "graph.json"))["dead_ends"] == []  # ...so drawn as none either
    assert "class N" not in _read(tmp_path, "graph.mmd") and "class N" not in _read(tmp_path, "README.md")
    inventory = _read(tmp_path, "inventory.md")
    assert "**Dead-ends**" not in inventory and "· 0 dead-end(s) ·" in inventory, inventory
    graph = build_graph(result, _BANK)
    portfolio = next(n.id for n in graph.nodes if n.fingerprint == "portfolio")
    assert portfolio in graph.dead_ends()  # no way on the crawl recorded is no dead end it verified


def test_a_dead_end_the_crawl_verified_is_drawn_everywhere(tmp_path):
    result = _bank_stuck_on_portfolio()
    portfolio = result.screens["portfolio"]
    portfolio.elements = [e for e in portfolio.elements if not e.resource_id.startswith("tabBar")]
    result.back_failed.append("portfolio")
    graph = build_graph(result, _BANK)
    portfolio_id = next(n.id for n in graph.nodes if n.fingerprint == "portfolio")
    assert f"class N{portfolio_id} deadend;" in to_mermaid(graph)
    assert json.loads(to_json(graph))["dead_ends"] == [portfolio_id]


# ---- IOS-TAB-NAMED-BY-VALUE / COVERAGE-OVERCLAIM: names, never XCUI values -------------------------


def _ios_bank() -> CrawlResult:
    """ChaosBank iOS: the selected tab's value is "1", the bell's label its badge "3", the Card
    toggle has an unlabelled inner switch whose only text is its value "0"."""
    bell = _ios("Button", "home.notificationsBell", "3", "", True, (300, 60, 380, 100))
    home = _ios_tab_screen("Home", [bell])
    notifications = _ios_tab_screen("Notifications", [_ios("Other", "notifications.root", bounds=(0, 100, 390, 760))])
    switch = _ios("Switch", "", "", "0", True, (300, 300, 360, 340))
    card = _ios_tab_screen(
        "Card", [_ios("Switch", "card.freezeToggle", "Freeze card", "0", True, (20, 300, 380, 340)), switch]
    )
    result = CrawlResult(stop_reason="explored")
    for fp, elements in (("home", home), ("notifications", notifications), ("card", card)):
        result.screens[fp] = CrawlScreen(fp, elements, platform="ios")

    def tab(elements, name):
        return next(e for e in elements if e.class_name.endswith("Button") and e.resource_id == name)

    result.transitions = [
        Transition("home", tab(home, "Home"), "home"),
        Transition("home", bell, "notifications"),
        Transition("home", tab(home, "Card"), "card"),
    ]
    return result


def test_ios_reports_name_a_control_by_its_label_never_its_value(tmp_path):
    result = _ios_bank()
    graph = build_graph(result, "")
    labels = {e.label for e in graph.edges}
    assert {"Home", "home.notificationsBell", "Card"} <= labels and not labels & {"1", "3"}, labels
    mermaid = to_mermaid(graph)
    assert "tap 1 (" not in mermaid and "tap 3 (" not in mermaid and "tap Home (" in mermaid, mermaid
    inventory = inventory_markdown(result, "", graph=graph)
    flows = inventory[inventory.index("## Discovered flows") :].split("\n\n", 1)[0]
    assert "| Home | Home | Home |" in flows and "| 1 |" not in flows and "| 3 |" not in flows, flows
    # The unlabelled inner switch is named by its type, not by its value "0".
    card = inventory[inventory.index("## Card") :].split("\n## ", 1)[0]
    assert "| XCUIElementTypeSwitch | switch |" in card and "| 0 |" not in card, card


def test_the_inventory_column_says_tappable_not_covered():
    result = _ios_bank()
    inventory = inventory_markdown(result, "", graph=build_graph(result, ""))
    assert "| Element | Type | Locator | Tappable |" in inventory
    assert "| Interactive |" not in inventory
    assert "not that a test uses it (see `coverage.md`)" in inventory


# ---- NIA-15: a disabled control a tap enabled did not stay disabled ----------------------------------


def test_a_control_a_tap_enabled_is_not_said_to_have_stayed_disabled():
    title = "android.widget.TextView"

    def for_you(fp, followed):
        return CrawlScreen(
            fp,
            [
                _el("title", "For you", clickable=False, cls=title),
                _el("topic", "Headlines", y=200),
                _el("done", "Done", y=400, enabled=followed),
            ],
            platform="android",
        )

    result = CrawlResult(screens={"foryou": for_you("foryou", False)}, stop_reason="explored_with_gaps")
    result.screens["followed"] = for_you("followed", True)
    result.transitions = [Transition("foryou", result.screens["foryou"].elements[1], "followed")]
    result.note_gap("disabled", "Done", "foryou")
    report = build_coverage(result, build_graph(result, PKG), build_test_model(result, PKG))
    [line] = report.not_explored
    assert "stayed disabled" not in line["text"] and "nothing the crawl tapped" not in line["text"], line
    assert "was disabled until the crawl tapped **Headlines** there, which enabled it" in line["text"], line
    assert line["reason"] == "enabled_untried" and "tap **Headlines** and then **Done**" in line["fix"], line


def test_a_control_nothing_enabled_still_stayed_disabled():
    result = _podcast()
    result.note_gap("disabled", "Refresh", "menu")
    [line] = build_coverage(result, build_graph(result, PKG), build_test_model(result, PKG)).not_explored
    assert line["reason"] == "disabled" and "stayed disabled" in line["text"]


# ---- COVERAGE-FALSE-100 #1 / NNW-5: the screen the app opens on is never "lost" ------------------------

_RESTART = "restarted the app at step 4 to get back to its start screen, which no tab leads to"


def test_controls_left_on_the_entry_are_not_a_screen_the_crawl_could_not_get_back_to():
    result = _podcast()
    result.restarts.append(_RESTART)
    result.note_gap("lost_navigation", where="home", count=10, after_restart=_RESTART)
    result.note_gap("lost_navigation", where="sort", count=2, after_restart=_RESTART)
    lines = build_coverage(result, build_graph(result, PKG), build_test_model(result, PKG)).not_explored
    by_screen = {tuple(line["fingerprints"]): line for line in lines}
    entry, lost = by_screen[("home",)], by_screen[("sort",)]
    assert entry["text"].startswith("10 control(s) on **Home**, the screen the app opens on, were never tapped")
    assert "could not get back" not in entry["text"], entry
    assert "could not get back to it" in lost["text"]
    for line in lines:
        assert "likely to end the same" not in line["fix"], line["fix"]
    assert "Crawl again; if it ends the same, cover it by hand." in lost["fix"]


# ---- COVERAGE-FALSE-100 #3: the test counts add up to what the runners report --------------------------


def test_the_readme_counts_the_skipped_tests_the_runners_report(tmp_path):
    summary, _ = _kit(_card_app(), tmp_path, package="com.example.bank")
    assert summary["not_generated"] >= 1
    readme = _read(tmp_path, "README.md")
    assert f"plus **{summary['not_generated']}** skipped test(s) in each" in readme, readme
    assert "generated case(s)" not in _read(tmp_path, "coverage.md")


# ---- WND-13: the last page of a pager the crawl swiped to; screens reached by a swipe -------------------


def _onboarding_then_home() -> CrawlResult:
    """Wonderous: a two-page onboarding the crawl swipes through, then taps "Enter the app"."""

    def page(fp, n, last=False):
        elements = [
            _el("", desc=f"page {n} of 2.", clickable=False, cls="android.view.View", y=1600),
            _el("", desc="Swipe left to continue", cls="android.view.View", y=2000),
        ]
        if last:
            elements.append(_el("", desc="Enter the app", cls="android.view.View", y=1800))
        return CrawlScreen(fp, elements, platform="android")

    home = CrawlScreen("home", [_el("wonder", desc="Great Wall", y=300)], platform="android")
    result = CrawlResult(stop_reason="explored")
    result.screens = {"p1": page("p1", 1), "p2": page("p2", 2, last=True), "home": home}
    result.transitions = [
        Transition("p1", result.screens["p1"].elements[0], "p2", kind="swipe"),
        Transition("p2", result.screens["p2"].elements[2], "home"),
    ]
    return result


def test_a_pager_swiped_to_its_last_page_was_paged_through(tmp_path):
    summary, cov = _kit(_onboarding_then_home(), tmp_path)
    assert not [line for line in cov["not_explored"] if line["reason"] == "swipe_only"], cov["not_explored"]
    assert summary["stop_reason"] == "explored"


def test_screens_reached_by_a_swipe_are_not_said_to_have_no_recorded_path(tmp_path):
    _kit(_onboarding_then_home(), tmp_path)
    invariants = _read(tmp_path, "invariants.md")
    assert "path_not_recorded" not in invariants and "path_by_swipe_only" in invariants, invariants
    inventory = _read(tmp_path, "inventory.md")
    assert "0 with no recorded path · 2 reached only by a swipe" in inventory, inventory
    assert "**No recorded path from the entry**" not in inventory


# ---- NNW-5: one line per restart reason ---------------------------------------------------------------


def test_the_readme_says_each_restart_reason_once(tmp_path):
    result = _podcast()
    result.restarts += [
        _RESTART,
        _RESTART.replace("step 4", "step 9"),
        _RESTART.replace("step 4", "step 30"),
        "restarted the app before tapping Card: a keyboard over the tab bar could not be dismissed",
        "restarted the app before tapping Card: a keyboard over the tab bar could not be dismissed",
    ]
    _kit(result, tmp_path)
    readme = _read(tmp_path, "README.md")
    assert readme.count("to get back to its start screen") == 1, readme
    assert (
        "The crawl restarted the app 3 times, at steps 4, 9 and 30 to get back to its start screen, "
        "which no tab leads to." in readme
    ), readme
    assert readme.count("before tapping Card") == 1 and "could not be dismissed (2 times)." in readme, readme


# ---- Review of the fixes above ---------------------------------------------------------------------------


def test_a_tap_that_opened_another_page_did_not_enable_its_control():
    """NIA-15's fix held to its own record: a tap that opened another page — the sign-up step, with
    an enabled "Continue" of its own — is no tap that enabled the sign-in's "Continue"."""
    title, field = "android.widget.TextView", "android.widget.EditText"
    sign_in = [_el("t", "Sign in", clickable=False, cls=title), _el("email", y=100, cls=field)]
    sign_in += [_el("cont", "Continue", y=200, enabled=False), _el("create", "Create account", y=300)]
    sign_up = [_el("t2", "Create your account", clickable=False, cls=title), _el("cont2", "Continue", y=200)]
    result = CrawlResult(stop_reason="explored_with_gaps")
    result.screens = {
        "signin": CrawlScreen("signin", sign_in, platform="android"),
        "signup": CrawlScreen("signup", sign_up, platform="android"),
    }
    result.transitions = [Transition("signin", sign_in[3], "signup")]
    result.note_gap("disabled", "Continue", "signin")
    graph = build_graph(result, PKG)
    assert len({n.page for n in graph.nodes}) == 2, "two pages, not two states of one"
    [line] = build_coverage(result, graph, build_test_model(result, PKG)).not_explored
    assert line["reason"] == "disabled" and "stayed disabled" in line["text"], line
    assert "Create account" not in line["text"] + line["fix"], line


def test_a_kit_whose_only_target_was_refused_counts_no_test(tmp_path):
    """NIA-16's fix: the Espresso kit alone, refused for a Compose app, holds no test — the README
    says so, not the crawl's case count beside "Not generated, by design"."""
    from tests.codegen.test_espresso_compose import _compose_result

    summary = build_kit(
        _compose_result(), {"package": "com.x", "output": str(tmp_path), "targets": ["kotlin_espresso"]}
    )
    assert summary["cases"] and summary["tests"] == {} and list(summary["refused"]) == ["kotlin_espresso"]
    readme = _read(tmp_path, "README.md")
    assert "- **No** tests: `kotlin_espresso` not generated, by design" in readme, readme
    assert f"**{summary['cases']}** test cases" not in readme, readme


def test_a_cross_platform_kit_says_a_refused_target_was_refused_not_failed(tmp_path, monkeypatch):
    """NIA-16's fix in the cross-platform kit: the .NET kit refuses a Flutter app (TargetRefused),
    which is by design — no GENERATION_ERROR.md, no "please report it", not counted in errors."""
    from framework.codegen.ir import unsupported_flutter
    from framework.crawler import page_kit
    from framework.crawler.pipeline import build_cross_platform_kit
    from tests.test_cross_platform_kit import _results

    real = page_kit.cross_platform_renderer

    def renderer(target):
        if target != "csharp_nunit":
            return real(target)

        def refuse(fm):
            raise unsupported_flutter("The .NET (C#) kit")

        return refuse

    monkeypatch.setattr(page_kit, "cross_platform_renderer", renderer)
    summary = build_cross_platform_kit(_results(), str(tmp_path), ["python_pytest", "csharp_nunit"])
    assert summary["errors"] == {} and "Flutter" in summary["refused"]["csharp_nunit"], summary
    assert summary["targets"] == ["python_pytest"]
    assert [p.name for p in (tmp_path / "csharp_nunit").iterdir()] == ["NOT_GENERATED.md"]
    report = _read(tmp_path, "generation-report.md")
    assert "not generated, by design" in report and "Targets that failed" not in report, report
    readme = _read(tmp_path, "README.md")
    assert "Not generated, by design" in readme and "GENERATION_ERROR" not in readme, readme


def test_the_readme_counts_the_skipped_tests_each_runner_reports(tmp_path):
    """The Espresso kit holds the scenarios the kit could not build as @Ignore'd tests, and also
    those only it cannot run: its runner reports both as skipped, pytest's only the first."""
    from tests.codegen.test_espresso_flutter_gate_2026_12_27 import _kit as _espresso_kit
    from tests.codegen.test_espresso_flutter_gate_2026_12_27 import _sources, _with_bare_ids

    summary, out = _espresso_kit(tmp_path, _with_bare_ids(used=True), targets=["kotlin_espresso", "python_pytest"])
    espresso = "\n".join(text for path, text in _sources(out / "kotlin_espresso").items() if "/tests/" in path)
    pytest_tests = "\n".join(p.read_text(encoding="utf-8") for p in (out / "python_pytest").rglob("test_*.py"))
    ignored, marked = espresso.count("@Ignore("), pytest_tests.count("pytest.mark.skip")
    assert ignored > marked == summary["not_generated"] > 0, (ignored, marked)
    cov = json.loads((out / "coverage.json").read_text(encoding="utf-8"))
    assert cov["skipped_tests"] == {"kotlin_espresso": ignored, "python_pytest": marked}, cov["skipped_tests"]
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert f"plus **{ignored}** skipped test(s) in `kotlin_espresso/`, **{marked}** in `python_pytest/`" in readme
    coverage_md = (out / "coverage.md").read_text(encoding="utf-8")
    assert f"plus **{ignored}** skipped in `kotlin_espresso`, **{marked}** in `python_pytest`" in coverage_md


def test_ios_inventory_rows_and_crawl_notes_name_a_control_by_its_label_never_its_value():
    """IOS-TAB-NAMED-BY-VALUE, the rest of it: the inventory row of the bell, and the crawler's own
    notes and ledger ("restarted the app before tapping 1"), name it as the page object does."""
    from framework.crawler.app_crawler import _control_name

    result = _ios_bank()
    inventory = inventory_markdown(result, "", graph=build_graph(result, ""))
    home = inventory[inventory.index("## Home") :].split("\n## ", 1)[0]
    assert "| home.notificationsBell | button | `accessibility_id=home.notificationsBell` |" in home, home
    assert "| 3 |" not in home and "| 1 |" not in home, home
    tapped = [t[1] for t in result.transitions]
    assert [_control_name(e) for e in tapped] == ["Home", "home.notificationsBell", "Card"]


def test_an_early_end_counts_the_screens_as_the_readme_does(tmp_path):
    """AP-22's one count, also on a partial run: the crawler counts the states it recorded ("after
    4 screen(s)"), the kit logical screens — so the early end says both, as the count below it."""
    result = _bank()  # Markets recorded in two states: 3 screens, 4 recorded states
    result.stop_reason = "device_error"
    result.ended_early = "device error after 4 screen(s): adb offline"
    summary, _ = _kit(result, tmp_path, package=_BANK)
    assert (summary["screens"], summary["screen_states"]) == (3, 4), summary
    early = "device error after 3 screen(s) (4 recorded states): adb offline"
    assert summary["ended_early"] == early, summary["ended_early"]
    readme = _read(tmp_path, "README.md")
    assert f"Ended early: {early}." in readme and "**3** screen(s) (4 recorded states)" in readme, readme
    assert "after 4 screen(s)" not in readme, readme


def test_the_cli_kit_measures_coverage_as_the_ide_kit_does(tmp_path):
    """The CLI kit (write_kit) reads coverage off the tests it holds, as build_kit does — screen by
    screen in a Page-Object kit, each target's own skips named, its skipped tests counted —, not
    off the flat cases' locators."""
    from framework.cli.crawl_service import write_kit
    from tests.codegen.test_espresso_flutter_gate_2026_12_27 import _ACTIVITY, _NAMESPACE
    from tests.codegen.test_espresso_flutter_gate_2026_12_27 import _PKG as _POD
    from tests.codegen.test_espresso_flutter_gate_2026_12_27 import _kit as _espresso_kit
    from tests.codegen.test_espresso_flutter_gate_2026_12_27 import _with_bare_ids

    _, ide = _espresso_kit(
        tmp_path / "ide", _with_bare_ids(used=True), targets=["kotlin_espresso", "python_pytest"], namespace=_NAMESPACE
    )
    write_kit(
        result=_with_bare_ids(used=True),
        output=str(tmp_path / "cli"),
        package=_POD,
        targets="kotlin_espresso,python_pytest",
        style="pom",
        scaffold=False,
        server="http://localhost:4723",
        app_activity=_ACTIVITY,
        launch_args=(),
        namespace=_NAMESPACE,
    )
    keys = ("tests", "skipped_tests", "screens_tested", "screens_tested_in", "elements_covered", "screens")
    cli, built = (json.loads((d / "coverage.json").read_text(encoding="utf-8")) for d in (tmp_path / "cli", ide))
    assert {k: cli[k] for k in keys} == {k: built[k] for k in keys}
    assert cli["skipped_tests"]["kotlin_espresso"] > 0 and cli["screens_tested_in"], cli

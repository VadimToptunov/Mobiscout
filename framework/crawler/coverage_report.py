"""Crawl-coverage artifact — an honest map of what the crawl reached and what the
generated kit actually tests.

Answers the question a QA lead asks of any auto-generated suite: *what did it cover,
and what did it miss?* From the crawl result, the interaction graph, and the built test
model it computes, without any live device:

  - **Reach**: screens discovered, those with a recorded path from the entry and those
    without one, dead-ends (exploration stopped), and gated (reached only behind auth).
  - **Test coverage**: of the screens the crawl mapped and their interactive elements, how
    many are exercised by at least one generated case. Every mapped screen counts: the crawl
    stood on each, and one with no recorded path is a screen no test reaches yet, not one
    left out of the share.
  - **Targetability**: of those interactive elements, how many carry a resource-id or an
    accessibility label — i.e. an identity that survives a copy change or a translation,
    rather than a caption the kit had to locate by.
  - **Gaps**: what the crawl saw but did not explore and why (CrawlResult.not_explored),
    reachable screens with no test, dead-ends, unreachable screens, and any
    error/loading/permission screens the crawl walked into.

It is deliberately conservative, so the numbers never over-claim. In a Page-Object kit an
element counts as covered only when a test that runs (not a skipped one) calls it on its own
screen — checks it or taps it there — and a screen counts as tested only when such a test calls
something on it. A locator value seen elsewhere (a tab every screen shows) covers nothing on
another screen. A flat kit, which records no screen per step, falls back to matching an
element's identity strings (resource-id / accessibility label / visible text) against the
locators the generated cases use. A kit with targets of both kinds counts what every target's
tests exercise. Only the tests the kit holds count: after any only-new / only-changed filter and
the test quota.

    report = build_coverage(result, graph, model)
    (out / "coverage.md").write_text(report.to_markdown(package))
    (out / "coverage.json").write_text(report.to_json())
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from framework.codegen.ir import ActionType, TestModel
from framework.crawler.graph import GraphNode, InteractionGraph
from framework.crawler.models import GESTURE_KINDS, CrawlElement, CrawlResult, CrawlScreen, NotExplored

# The steps that act on an element (tap it, type into it) rather than only check it is there.
_ACTING = (ActionType.TAP, ActionType.TYPE, ActionType.LONG_PRESS)


def _used_locator_values(model: TestModel, acting_only: bool = False) -> set:
    """Every locator value (and fallback / description) the generated cases reference — or,
    with ``acting_only``, only those of the steps that tap or type into an element."""
    used: set = set()
    for case in model.cases:
        for step in case.steps:
            sel = step.selector
            if sel is None or (acting_only and step.action not in _ACTING):
                continue
            used.add(sel.value.strip())
            if sel.description:
                used.add(sel.description.strip())
            for fb in sel.fallbacks:
                used.add(fb.value.strip())
    used.discard("")
    return used


def _element_identity(el: CrawlElement) -> List[str]:
    """The strings by which a generated locator could name this element."""
    return [v for v in (el.resource_id, el.content_desc, el.text) if v and v.strip()]


def _element_covered(el: CrawlElement, used: set) -> bool:
    """True if any identity string of ``el`` appears among the used locator values."""
    return any(v.strip() in used for v in _element_identity(el))


# The page calls that check an element is there, and those that act on it (Call.op).
_CHECK_OPS = ("is_displayed", "has", "text_is", "is_enabled")
_ACT_OPS = ("tap", "enter")


def _exercised(fm: Any) -> Tuple[Dict[str, Set[int]], Dict[str, Set[int]], Set[str]]:
    """What the kit's runnable tests do, per screen fingerprint: the crawled elements (by
    ``id``) a test checks or acts on there, those it taps or types into, and the screen states a
    test reaches. Skipped scenarios (``fm.skipped``) run nothing, so they count for nothing.

    A page's elements stand for each of its states' (``PageDef.states``), but a test reaches only
    the states it drives the app into: the page's first state when it calls anything on the page,
    and any other state only through a tap the crawl recorded landing there (``ElementDef.enters``:
    the Stocks segment, the freeze toggle). A state no test taps its way into stays untested, so
    the report never counts a page as tested in a state no test shows.

    Each element is counted on the page the call is made on, through the crawled elements its
    page element stands for (``ElementDef.sources``): a tab tapped on Home covers Home's tab,
    not the same tab on every other screen. A list (a collection) covers only the item a call is
    on — the one tapped (``tap_x(2)``: the third), the first for a check that the list shows
    items — never every row it stands for."""
    pages = {p.name: p for p in fm.pages}
    used: Dict[str, Set[int]] = {}
    acted: Dict[str, Set[int]] = {}
    tested: Set[str] = set()
    for scenario in fm.scenarios:
        for call in scenario.calls:
            page = pages.get(call.page)
            if page is None:
                continue
            tested.add(page.fingerprint)
            key = page.identity if call.op == "is_displayed" else call.element
            if key is None or call.op not in _CHECK_OPS + _ACT_OPS:
                continue
            el = page.element(key)
            if call.op == "tap":
                tested.update(getattr(el, "enters", ()))
            ids = _exercised_sources(el, call)
            for fp in page.states or [page.fingerprint]:
                used.setdefault(fp, set()).update(ids)
                if call.op in _ACT_OPS:
                    acted.setdefault(fp, set()).update(ids)
    return used, acted, tested


def _exercised_sources(el: Any, call: Any) -> Set[int]:
    """The ``id()`` of the crawled elements a call on page element ``el`` exercises: all it stands
    for, but of a list only the item the call is on (:func:`_exercised`)."""
    if not getattr(el, "collection", False):
        return {id(e) for e in el.sources}
    index = int(call.value) if call.op == "tap" and call.value is not None else 0
    return {id(e) for e in el.sources if el.indexes.get(id(e)) == index}


def _element_targetable(el: CrawlElement) -> bool:
    """True if the element carries an identity a locator can key on that is not content.

    Visible text is deliberately excluded here, unlike in :func:`_element_identity`: a
    caption is content, so it moves with a copy change or a translation. Only a resource-id
    or an accessibility label survives that, and the gap between the two counts is exactly
    what the crawl could not target stably.
    """
    return bool((el.resource_id or "").strip() or (el.content_desc or "").strip())


@dataclass
class ScreenCoverage:
    """Reach and test-coverage facts for one crawled screen."""

    screen_id: int  # graph node id, or -1 if the screen isn't in the graph
    fingerprint: str
    depth: int  # BFS distance from entry; -1 = no recorded path from it
    elements: int
    interactive: int
    covered_elements: int
    targetable: int = 0  # interactive elements carrying a resource-id or accessibility label
    tapped_elements: int = 0  # covered elements a case taps or types into (not only checks)
    is_entry: bool = False
    dead_end: bool = False  # a trap the crawl verified (see invariants.check_invariants)
    gated: bool = False
    edge_case: Optional[str] = None  # error/loading/permission screen kind, if flagged
    name: str = ""  # as its page object and the other reports call it ("Home")
    # Whether a runnable test of the kit calls anything on this screen (a Page-Object kit);
    # None when only the flat cases are known, and covered elements decide.
    has_test: Optional[bool] = None
    # With no tap path from the entry, the crawl's record still reaches it through a swipe (a
    # pager's page, a scroll that opened a screen), which no generated test makes yet.
    by_swipe: bool = False
    # The screen states the crawl recorded of this page (a segment picked, a card frozen), and how
    # many of them no runnable test drives the app into: a page counts as tested only when none is.
    states: int = 1
    untested_states: int = 0

    @property
    def label(self) -> str:
        """The screen as this report names it."""
        return self.name or (f"Screen {self.screen_id}" if self.screen_id > 0 else f"`{self.fingerprint[:8]}`")

    @property
    def has_path(self) -> bool:
        """True if the crawl recorded a path to the screen from the entry (or it is the entry).
        A screen without one was still reached — the crawl stood on it — but no test can be
        routed there."""
        return self.depth >= 0 or self.is_entry

    @property
    def tested(self) -> bool:
        """True if a runnable test calls something on this screen (or, for a flat kit, at least
        one interactive element here is exercised by a generated case)."""
        return self.covered_elements > 0 if self.has_test is None else self.has_test

    def to_dict(self) -> Dict[str, object]:
        """Serialize this screen's coverage facts to a JSON-safe dict."""
        return {
            "screen_id": self.screen_id,
            "name": self.name,
            "fingerprint": self.fingerprint,
            "depth": self.depth,
            "elements": self.elements,
            "interactive": self.interactive,
            "covered_elements": self.covered_elements,
            "tapped_elements": self.tapped_elements,
            "targetable": self.targetable,
            "has_path": self.has_path,
            "reached_by_swipe": not self.has_path and self.by_swipe,
            "tested": self.tested,
            "states": self.states,
            "untested_states": self.untested_states,
            "is_entry": self.is_entry,
            "dead_end": self.dead_end,
            "gated": self.gated,
            "edge_case": self.edge_case,
        }


# Where the Compose team documents the switch that turns testTag into a resource-id.
COMPOSE_TESTTAG_DOCS = "https://developer.android.com/develop/ui/compose/testing#uiautomator-interop"

# Guidance shown for a Compose app. Compose emits every tappable control as an anonymous
# `android.view.View` whose label sits on a child, so the crawler has to infer a locator
# from the visible caption. That works (it is what makes these apps testable at all) but a
# caption is content: it moves with copy changes and translations. One app-side switch
# turns every testTag into a real resource-id, which is stable — so say so, once, where the
# user actually reads the numbers.
_COMPOSE_ADVICE = f"""
## Locators on this app

This app is built with **Jetpack Compose**, which exposes tappable controls as anonymous
views — their visible caption is the only thing left to locate them by. The generated
tests therefore locate by text / content-description, which works but breaks on a copy
change or a translation.

For stable locators, give the controls a `Modifier.testTag("...")` and switch on
`testTagsAsResourceId = true` — **in the debug/test build variant only**, not in release:
it publishes your internal tags as resource-ids, which the app has no reason to ship to
users. Crawl that build and each tag arrives as a real resource-id the next crawl prefers
automatically. See {COMPOSE_TESTTAG_DOCS}.

"""


# Apple's modifier/property that gives a control a stable, non-visible identifier.
IOS_A11Y_DOCS = "https://developer.apple.com/documentation/swiftui/view/accessibilityidentifier(_:)"

# The iOS counterpart of the Compose note. XCUITest reports a control's accessibility
# IDENTIFIER as `name` — but when the app sets no identifier it echoes the visible label
# there instead, so "has a name" is not the same as "has a stable id". When most controls
# only echo their label, every generated locator is really content, and the suite breaks on
# the next copy change or localisation.
_IOS_ADVICE = f"""
## Locators on this app

Most controls here expose no **accessibility identifier** — XCUITest echoes their visible
label instead, so the generated tests locate by that label. It works, but it breaks on a
copy change or a translation.

For stable locators, give the controls an identifier: `.accessibilityIdentifier("...")` in
SwiftUI, or `view.accessibilityIdentifier = "..."` in UIKit. It is invisible to users and
to VoiceOver (it is not the spoken label), and the next crawl will prefer it automatically.
See {IOS_A11Y_DOCS}.

"""

# Below this share of interactive controls carrying a real identifier, the iOS advice is
# worth showing: a handful of identified controls in an otherwise label-located app still
# leaves the suite content-dependent.
_IOS_ID_THRESHOLD = 0.5


def _ios_identifier_ratio(result: "CrawlResult") -> float:
    """Share of interactive controls that carry a real accessibility identifier.

    A control whose `name` merely repeats its `label` has no identifier of its own —
    XCUITest just echoed the label — so it does not count.
    """
    interactive = [e for screen in result.screens.values() for e in screen.interactive()]
    if not interactive:
        return 1.0  # nothing to advise about
    identified = sum(
        1 for e in interactive if e.resource_id and e.resource_id.strip() != (e.content_desc or "").strip()
    )
    return identified / len(interactive)


# Same idea as the iOS threshold: below this share of interactive controls carrying a
# resource-id or accessibility label, the kit is locating by caption and the advice earns
# its place. An app that already tags its controls should not be lectured about it.
_TARGETABLE_THRESHOLD = 0.5


def targetable_ratio(result: "CrawlResult") -> float:
    """Share of interactive controls the crawl could target by something other than text."""
    interactive = [e for screen in result.screens.values() for e in screen.interactive()]
    if not interactive:
        return 0.0  # nothing measured yet — a fresh Compose app still deserves the guidance
    return sum(1 for e in interactive if _element_targetable(e)) / len(interactive)


def has_stable_ids(result: "CrawlResult") -> bool:
    """Whether every interactive control the crawl saw carries a resource-id — the hook
    ``testTagsAsResourceId`` gives a Compose app, so advice to set it would be moot. A
    content-desc is a label, not an id; False with no control seen (nothing to go by)."""
    interactive = [e for screen in result.screens.values() for e in screen.interactive()]
    return bool(interactive) and all((e.resource_id or "").strip() for e in interactive)


def compose_locator_advice(toolkit: str, result: "CrawlResult") -> str:
    """The Compose locator guidance, or "" for another toolkit or an already-tagged app."""
    if (toolkit or "").lower() != "compose":
        return ""
    return _COMPOSE_ADVICE if targetable_ratio(result) < _TARGETABLE_THRESHOLD else ""


def locator_advice(toolkit: str, platform: str, result: "CrawlResult") -> str:
    """Toolkit-specific guidance on making the generated locators stable, or "".

    Both cases say the same thing for their platform: the crawl had nothing but visible
    text to locate by, which is content — here is the one app-side change that fixes it.
    """
    if (platform or "").lower() == "ios":
        return _IOS_ADVICE if _ios_identifier_ratio(result) < _IOS_ID_THRESHOLD else ""
    return compose_locator_advice(toolkit, result)


@dataclass
class CoverageReport:
    """Reach + test coverage for a whole crawl, with per-screen detail and gap views."""

    screens: List[ScreenCoverage] = field(default_factory=list)
    cases: int = 0
    # How many tests each written target holds (kit_readme.tests_per_target), once the kit's
    # targets are rendered: a Page-Object target assembles ``cases`` into its own number of tests.
    tests: Dict[str, int] = field(default_factory=dict)
    # Scenarios the kit could not build: a skipped test with its reason in each Page-Object
    # target (``skipped_in``); a flat target holds no skipped test.
    skipped: int = 0
    skipped_in: List[str] = field(default_factory=list)
    # Why the crawl stopped (CrawlResult.stop_reason); None when no crawl produced the result.
    stop_reason: Optional[str] = None
    # The crawl's "not reached, and why" ledger, each line with its screens named and its fix
    # (see :func:`_ledger_line`).
    not_explored: List[Dict[str, object]] = field(default_factory=list)

    # ---- headline aggregates ------------------------------------------------
    @property
    def screens_total(self) -> int:
        """Every screen discovered by the crawl (reachable or not)."""
        return len(self.screens)

    @property
    def screens_with_path(self) -> int:
        """Screens with a recorded path from the entry."""
        return sum(1 for s in self.screens if s.has_path)

    @property
    def screens_tested(self) -> int:
        """Screens exercised by at least one generated case."""
        return sum(1 for s in self.screens if s.tested)

    @property
    def screens_untested(self) -> List[ScreenCoverage]:
        """Screens with a recorded path that no generated case touches — the coverage gaps."""
        return [s for s in self.screens if s.has_path and not s.tested]

    @property
    def no_path(self) -> List[ScreenCoverage]:
        """Screens the crawl mapped with no recorded path from the entry: no test reaches them."""
        return [s for s in self.screens if not s.has_path and not s.by_swipe]

    @property
    def swipe_only_path(self) -> List[ScreenCoverage]:
        """Screens the crawl's record reaches from the entry only through a swipe, and no test of the
        kit reaches by swiping there."""
        return [s for s in self.screens if not s.has_path and s.by_swipe and not s.tested]

    @property
    def dead_ends(self) -> List[ScreenCoverage]:
        """Screens the crawl verified trap the user: no way forward, and Back did not lead back."""
        return [s for s in self.screens if s.dead_end]

    @property
    def gated(self) -> List[ScreenCoverage]:
        """Screens reached only after passing an auth gate."""
        return [s for s in self.screens if s.gated]

    @property
    def edge_cases(self) -> List[ScreenCoverage]:
        """Error/loading/permission screens the crawl walked into."""
        return [s for s in self.screens if s.edge_case]

    @property
    def elements_total(self) -> int:
        """Total interactive elements discovered across all screens."""
        return sum(s.interactive for s in self.screens)

    @property
    def elements_covered(self) -> int:
        """Interactive elements exercised by a generated case."""
        return sum(s.covered_elements for s in self.screens)

    def screen_coverage_pct(self) -> int:
        """Percent of the screens the crawl mapped that at least one case tests (0 if none). A
        screen with no recorded path counts too: the crawl reached it, and no test does."""
        base = self.screens_total
        return round(100 * self.screens_tested / base) if base else 0

    @property
    def elements_tapped(self) -> int:
        """Covered elements a generated case taps or types into, not only checks on screen."""
        return sum(s.tapped_elements for s in self.screens)

    def not_explored_markdown(self) -> List[str]:
        """The ledger as Markdown bullets: what was not reached, why, and what to do about it."""
        return [f"- {line['text']} {line['fix']}".rstrip() for line in self.not_explored]

    def element_coverage_pct(self) -> int:
        """Percent of interactive elements a generated case covers (0 if none)."""
        base = self.elements_total
        return round(100 * self.elements_covered / base) if base else 0

    @property
    def elements_targetable(self) -> int:
        """Interactive elements carrying a resource-id or accessibility label."""
        return sum(s.targetable for s in self.screens)

    def targetability_pct(self) -> int:
        """Percent of interactive elements locatable by something other than visible text."""
        base = self.elements_total
        return round(100 * self.elements_targetable / base) if base else 0

    def to_dict(self) -> Dict[str, object]:
        """Serialize the whole report (headline aggregates + per-screen list) to a dict."""
        return {
            "stop_reason": self.stop_reason,
            # Whether the percentages below are of the whole app the crawl could reach: False when
            # it stopped short or left something out (see ``not_explored``) — then they are of the
            # screens it mapped only; None when no crawl produced the result.
            "explored_everything": self.stop_reason == "explored" if self.stop_reason else None,
            "cases": self.cases,
            "tests": self.tests,
            "skipped": self.skipped,
            "skipped_in": self.skipped_in,
            "screens_total": self.screens_total,
            "screens_with_path": self.screens_with_path,
            "screens_tested": self.screens_tested,
            "screen_coverage_pct": self.screen_coverage_pct(),
            "elements_interactive": self.elements_total,
            "elements_covered": self.elements_covered,
            "elements_tapped": self.elements_tapped,
            "element_coverage_pct": self.element_coverage_pct(),
            "elements_targetable": self.elements_targetable,
            "targetability_pct": self.targetability_pct(),
            "screens_without_path": len(self.no_path),
            "screens_reached_by_swipe": len(self.swipe_only_path),
            "dead_ends": len(self.dead_ends),
            "gated": len(self.gated),
            "not_explored": self.not_explored,
            "screens": [s.to_dict() for s in self.screens],
        }

    def to_json(self) -> str:
        """The report as pretty-printed JSON (CI-friendly, e.g. gate on coverage %)."""
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    def to_markdown(self, app_package: str = "", advice: str = "") -> str:
        """The report as human-readable Markdown: headline, gaps, and a per-screen table."""
        head = f"# Crawl coverage{f' — {app_package}' if app_package else ''}\n\n"
        if self.stop_reason:
            head += f"**{describe_stop_reason(self.stop_reason, self.screens_total)}**\n\n"
        # A share of nothing is not 0%: with no screen or no interactive element there is
        # nothing to measure, and the line says so instead of printing 0/0 = 0%.
        screens = (
            f"**{self.screens_tested}/{self.screens_total}** screens tested "
            f"(**{self.screen_coverage_pct()}%**){_no_path_clause(len(self.no_path), len(self.swipe_only_path))}"
            if self.screens_total
            else "nothing to measure: the crawl reached no screen"
        )
        if self.screens_total and self.not_explored:
            # Of the screens the crawl mapped: the ledger names what it saw and never reached.
            screens += f" — of the screens the crawl mapped, not the whole app: see *{NOT_REACHED_HEADING}*"
        if self.elements_total:
            # Say what "covered" counts: an element a test only checks is on screen is not one
            # a test taps — both are in a test, only the second is exercised.
            elements = (
                f"**{self.elements_covered}/{self.elements_total}** appear in a test (**{self.element_coverage_pct()}%**); "
                f"**{self.elements_tapped}** of them are tapped or typed into, the other "
                f"**{self.elements_covered - self.elements_tapped}** are only checked on screen"
            )
            targetable = (
                f"**{self.elements_targetable}/{self.elements_total}** carry a resource-id or accessibility label "
                f"(**{self.targetability_pct()}%**); the rest can only be located by their visible text"
            )
        else:
            elements = targetable = _NOTHING_INTERACTIVE
        summary = (
            f"- Screens: {screens}\n"
            f"- Interactive elements: {elements}\n"
            f"- Targetable elements: {targetable}\n"
            f"- {_tests_text(self.cases, self.tests, self.skipped, self.skipped_in)}\n"
        )
        gaps = self._gaps_markdown()
        table = self._table_markdown()
        return head + summary + advice + gaps + table

    # ---- markdown sections --------------------------------------------------
    def _gaps_markdown(self) -> str:
        """Render the gap sections (not reached / untested / unreachable / gated / dead-end / edge-case)."""
        out = ""
        if self.not_explored:
            out += (
                f"\n## {NOT_REACHED_HEADING} ({len(self.not_explored)})\n\n"
                "What the crawl saw but did not explore, and how to cover it:\n\n"
                + "".join(f"{line}\n" for line in self.not_explored_markdown())
            )
        if self.screens_untested:
            out += (
                f"\n## Reachable but untested ({len(self.screens_untested)})\n\n"
                "Screens the crawl reached but no runnable test exercises, or not in every state the crawl "
                "recorded of it (often no locatable interactive element, or the tests that would were not "
                "generated: see `generation-report.md`):\n\n"
                + "".join(
                    f"- {s.label} (depth {s.depth}, {s.interactive} interactive{_untested_states_note(s, '; ')})\n"
                    for s in self.screens_untested
                )
            )
        if self.no_path:
            out += (
                f"\n## {NO_PATH_HEADING} ({len(self.no_path)})\n\n"
                "Mapped, but the crawl recorded no path to them from the entry, so no test can be routed "
                "there yet — point the crawl at them or add a waypoint:\n\n"
                + "".join(f"- {s.label} `{s.fingerprint[:16]}` ({s.interactive} interactive)\n" for s in self.no_path)
            )
        if self.swipe_only_path:
            out += (
                f"\n## {BY_SWIPE_HEADING} ({len(self.swipe_only_path)})\n\n"
                "The crawl reached them by swiping (a pager's next page, or a scroll that opened another "
                "screen), and its map records that way. The generated tests only tap, so none goes there yet: "
                "cover them by hand, or by adding the swipe to a test:\n\n"
                + "".join(
                    f"- {s.label} `{s.fingerprint[:16]}` ({s.interactive} interactive)\n" for s in self.swipe_only_path
                )
            )
        if self.gated:
            out += (
                f"\n## Behind auth ({len(self.gated)})\n\n"
                "Reached only after passing a gate (login/OTP); generated tests prepend the auth prefix:\n\n"
                + "".join(f"- {s.label} (depth {s.depth})\n" for s in self.gated)
            )
        if self.dead_ends:
            out += (
                f"\n## Dead-ends ({len(self.dead_ends)})\n\n"
                "No way forward, and Back did not lead back (the crawl tried it): a user is stuck here:\n\n"
                + "".join(f"- {s.label} (depth {s.depth})\n" for s in self.dead_ends)
            )
        if self.edge_cases:
            out += f"\n## Edge-case screens reached ({len(self.edge_cases)})\n\n" + "".join(
                f"- {s.label}: {s.edge_case}\n" for s in self.edge_cases
            )
        return out

    def _table_markdown(self) -> str:
        """Render the per-screen table (depth, interactive/covered counts, tested, notes)."""
        rows = [
            "\n## All screens\n",
            "| Screen | Depth | Interactive | Targetable | Covered | Tested | Notes |",
            "|---|---:|---:|---:|---:|:---:|---|",
        ]
        for s in sorted(self.screens, key=lambda x: (x.screen_id if x.screen_id > 0 else 1 << 30)):
            notes = ", ".join(
                n
                for n in (
                    "entry" if s.is_entry else "",
                    "gated" if s.gated else "",
                    "dead-end" if s.dead_end else "",
                    ("reached by a swipe" if s.by_swipe else "no recorded path") if not s.has_path else "",
                    s.edge_case or "",
                    _untested_states_note(s),
                )
                if n
            )
            rows.append(
                f"| {s.label} | {s.depth} | {s.interactive} | {s.targetable} | {s.covered_elements} | "
                f"{'✅' if s.tested else '—'} | {notes} |"
            )
        return "\n".join(rows) + "\n"


def _untested_states_note(s: ScreenCoverage, lead: str = "") -> str:
    """ "1 of 2 states untested" for a page a test reaches in some of its recorded states but not
    all (the card the freeze toggle froze, which no test freezes); "" otherwise."""
    if not 0 < s.untested_states < s.states:
        return ""
    return f"{lead}{s.untested_states} of {s.states} states untested"


# What each CrawlResult.stop_reason means for the kit, as the coverage report and the kit's
# README say it. ``{screens}`` is how many screens the crawl mapped.
_STOP_REASON_TEXT = {
    "explored": "The crawl explored everything it could reach ({screens} screens).",
    "explored_with_gaps": (
        "The crawl explored what it could reach ({screens} screens), but not everything: "
        "the list *Not reached, and why* says what it left out and how to cover it."
    ),
    "step_budget": (
        "The crawl stopped at its step budget after {screens} screens: more of the app is likely "
        "unexplored. Crawl again with a larger step budget (max_steps)."
    ),
    "time_budget": (
        "The crawl stopped at its time budget after {screens} screens: more of the app is likely "
        "unexplored. Crawl again with a longer time budget (max_seconds)."
    ),
    "novelty_plateau": (
        "The crawl stopped after {screens} screens because many steps in a row found no new screen: "
        "what it could reach from here looks mapped, but a screen behind an input it can't fill may remain."
    ),
    "device_error": (
        "The crawl stopped on a device error after {screens} screens: this kit is partial, "
        "built from as far as it got."
    ),
    "cancelled": "The crawl was cancelled after {screens} screens: this kit is partial, built from as far as it got.",
}


# The coverage line for a crawl that found no interactive element the app owns.
_NOTHING_INTERACTIVE = "nothing to measure: the crawl found no interactive element of the app"


# The heading the ledger goes under, in coverage.md and the kit's README.
NOT_REACHED_HEADING = "Not reached, and why"

# The heading for screens the crawl mapped without recording a way there from the entry. Every
# screen in a crawl was reached — the crawl stood on it — so they are never called unreachable.
NO_PATH_HEADING = "No recorded path from the entry"

# The heading for screens the crawl's record reaches only through a swipe, which no test makes.
BY_SWIPE_HEADING = "Reached only by a swipe"

# Each ledger reason as a sentence and its fix. ``{what}``: the control; ``{on}``: " on
# <screens>" for a control, ``{screens}`` the screens a line is about; ``{count}``: the controls
# a line stands for. A line whose cause is the crawl's own (a tab it lost, a keyboard it left up)
# says so, rather than send the user to check the app.
_LEDGER_TEXT = {
    "moves_money": (
        "**{what}**{on} was not tapped: it may move money.",
        "To cover it, crawl again with money actions allowed (`allow_destructive`), and only against "
        "a server that holds test money.",
    ),
    "destructive": (
        "**{what}**{on} was not tapped: it may delete data or close the account.",
        "To cover it, crawl again with destructive actions allowed (`allow_destructive`), on a "
        "throwaway test account only.",
    ),
    "app_setting": (
        "**{what}**{on} was not tapped: it changes a setting the app keeps for every screen (its language, "
        "theme, region or account), which would change the app for the rest of the crawl and for every test "
        "run after it.",
        "Check it by hand, or crawl with destructive actions allowed (`allow_destructive`) on a throwaway "
        "install and reset the app afterwards.",
    ),
    "blocklisted": (
        "**{what}**{on} was not tapped: it matches the crawl's blocklist.",
        "Take it off the blocklist to cover it.",
    ),
    "lost_navigation": (
        "{screens}: the crawl could not get back to it, so {count} control(s) there were never tapped.",
        "Crawl again; if it repeats, check that Back returns to it from the screens it opens.",
    ),
    # lost_navigation with a control: the crawl tapped it as a tab and could not get back.
    "lost_tab": (
        "**{what}** opened {screens}, but when the crawl tapped it again as a tab that screen did not come "
        "back, so {count} control(s) there were never tapped.",
        "The cause is in the crawl, not in the app: crawl again.",
    ),
    "keyboard_over_tabs": (
        "**{what}**{on} was not explored: a keyboard the crawl raised by typing into a field would not go "
        "away and covered the tab bar.",
        "The cause is in the crawl, not in the app: crawl again.",
    ),
    "tab_not_reached": (
        "**{what}**{on}: the crawl tapped it as a tab, but the screen that came up was one an earlier tab "
        "had already opened, so where it leads was never reached.",
        "The cause is in the crawl, not in the app: crawl again; if it repeats, cover it by hand.",
    ),
    "gate_over_tab": (
        "**{what}**{on} was not explored: each time the crawl tapped it, a gate (a lock or sign-in screen) "
        "came up in place of its section.",
        "If the app locks this often on its own, crawl with a longer session timeout; otherwise crawl again.",
    ),
    "tab_bar_lost": (
        "**{what}**{on} was never tapped: from where its earlier taps left it, the crawl could not get back "
        "to a screen that shows the tab bar.",
        "Check that Back closes every screen the tabs open; if it does, crawl again.",
    ),
    "empty_screen": (
        "{screens}: the crawl could read nothing on it to tap or check, so the kit stops there.",
        "A web page inside the app (WebView) needs the Appium driver; Flutter and game screens are not "
        "readable yet. Otherwise it was still loading: crawl again.",
    ),
    "still_loading": (
        "{screens}: the app still showed its loading indicator when the crawl's wait for it to start ran "
        "out, so the crawl started from there: what the app shows once it has loaded may be missing.",
        "Crawl again when the device is less busy (a cold start on a loaded emulator can take a minute).",
    ),
    "unreadable_screen": (
        "**{what}**{on} opens a screen the device returned nothing for, so nothing on it or behind it " "was explored.",
        "Crawl again: the device may have stalled (an emulator on a busy host stops answering for a "
        "while). If it repeats, the screen likely never stops moving (a live chart, a video, an "
        "animation), and the device cannot read it while it does.",
    ),
    "disabled": (
        "**{what}**{on} stayed disabled: nothing the crawl tapped or typed there enabled it, so where it "
        "leads was not explored.",
        "Fill in or select what it waits for by hand, or give the crawl that data, then crawl again.",
    ),
    "external_app": (
        "**{what}**{on} opens another app (a browser, a mail app, a share sheet): the crawl went back to the "
        "app instead of following it, so the kit has no test of what it hands over.",
        "Check what it opens by hand.",
    ),
    "depth_limit": (
        "**{what}**{on} opens a screen deeper than the crawl's depth limit, which was not explored.",
        "Crawl again with a larger depth limit (max_depth).",
    ),
    "paywall": (
        "**{what}**{on} opens a paywall: the crawl never buys or starts a trial, so nothing on it or "
        "behind it was explored.",
        "To cover what is behind it, crawl with a test account that already has the subscription.",
    ),
    "captcha": (
        "**{what}**{on} opens a CAPTCHA or anti-bot check, which the crawl never solves, so nothing "
        "behind it was explored.",
        "To cover what is behind it, crawl a test build or test account with the check turned off.",
    ),
    "update_wall": (
        "**{what}**{on} opens a screen that demands an app update, so nothing behind it was explored.",
        "Crawl the current version of the app, or a test build without the update check.",
    ),
    "integrity_block": (
        "**{what}**{on} opens a root or emulator block, so nothing behind it was explored.",
        "Crawl on a device the app accepts, or a test build without the integrity check.",
    ),
    "step_budget": (
        "{count} control(s){on} were never tapped: the step budget ran out.",
        "Crawl again with a larger step budget (max_steps).",
    ),
    "time_budget": (
        "{count} control(s){on} were never tapped: the time budget ran out.",
        "Crawl again with a longer time budget (max_seconds).",
    ),
    "novelty_plateau": (
        "{count} control(s){on} were never tapped: the crawl stopped after many steps in a row found no new "
        "screen, with nothing left untried on its start screen or tabs that looked like it leads somewhere.",
        "Crawl again with a longer novelty window (max_novelty_gap, 25 steps by default) if you expect more "
        "screens behind them.",
    ),
    "moved_on": (
        "{count} control(s){on} were never tapped: the crawl left that part of the app to spend its budget on "
        "the rest (many steps there found no new screen, or its tab had used its share of the step budget).",
        "Crawl again with a larger step budget (max_steps) or novelty window (max_novelty_gap), or cover them "
        "by hand.",
    ),
    "device_error": (
        "The rest of the app: the crawl lost the device or the app, so it ended early.",
        "Check the device is connected and the app opens, then crawl again.",
    ),
    "system_alert": (
        "The rest of the app: the system alert **{what}** came up over it with no button the crawl may "
        "tap (it grants a permission, declines tracking or taps **Not Now** to go on, and never leaves the "
        "app), so the crawl stopped there rather than tap under the alert.",
        "Answer the alert on the device (or set the permission in Settings), then crawl again.",
    ),
    "swipe_only": (
        "{screens} has a pager the crawl did not page through (**{what}**): a swipe there would cross a list "
        "row, whose own swipe may delete or archive it, or the crawl never saw the pager turn. What its other "
        "pages hold or lead to was not explored.",
        "Swipe through it by hand to cover it, or crawl the app from a state past it.",
    ),
    "no_way_on": (
        "{screens}: nothing the crawl tapped here opened another screen, so it got no further than this.",
        "If the app has more screens, something here holds the crawl: a system alert over the app, an "
        "onboarding it cannot pass, or a sign-in it was not given. Clear it (answer the alert, finish the "
        "onboarding, or give the crawl the sign-in) and crawl again.",
    ),
}

# The fix for a screen the crawl lost its way back to after it restarted the app: the restart is
# what the crawl saw, and a new crawl restarts the app the same way, so "crawl again" is no fix.
_AFTER_RESTART = (
    "The crawl {restart}, and after that restart it did not find its way back here. A new crawl "
    "restarts the app the same way, so crawling again is likely to end the same: cover it by hand."
)


def _screens_phrase(names: List[str]) -> str:
    """Screen names as a phrase: A / A and B / A, B and C / A, B, C and 2 more screens."""
    if len(names) <= 2:
        return " and ".join(names)
    if len(names) == 3:
        return f"{names[0]}, {names[1]} and {names[2]}"
    return f"{', '.join(names[:3])} and {len(names) - 3} more screens"


def _ledger_line(gap: NotExplored, name_of: Dict[str, str]) -> Dict[str, object]:
    """One ledger line for coverage.json and the Markdown: the crawl's record, its screens by
    name, and the sentence and fix a QA reads. A way back the crawl lost after it restarted the
    app (``gap.after_restart``) is put down to that restart, not to chance."""
    names = list(dict.fromkeys(name_of.get(fp, "a screen the kit does not hold") for fp in gap.where))
    screens = _screens_phrase(names)
    key = "lost_tab" if gap.reason == "lost_navigation" and gap.what else gap.reason
    text, fix = _LEDGER_TEXT.get(key, ("{what}{on}: not reached ({reason}).", ""))
    if gap.reason == "lost_navigation" and gap.after_restart:
        fix = _AFTER_RESTART.format(restart=gap.after_restart)
    sentence = text.format(
        what=gap.what,
        on=f" on {screens}" if screens else "",
        screens=screens,
        count=gap.count,
        reason=gap.reason,
    )
    return {
        "reason": gap.reason,
        "what": gap.what,
        "where": names,
        "fingerprints": list(gap.where),
        "count": gap.count,
        "text": sentence[:1].upper() + sentence[1:],
        "fix": fix,
    }


def describe_stop_reason(reason: str, screens: int) -> str:
    """One sentence on why the crawl stopped and what that means for the kit."""
    text = _STOP_REASON_TEXT.get(reason, f"The crawl stopped ({reason}) after {{screens}} screens.")
    return text.format(screens=screens)


def _tests_text(cases: int, tests: Dict[str, int], skipped: int = 0, skipped_in: Sequence[str] = ()) -> str:
    """The test count as the kit holds it: per target once they are written (the same number
    once when every target holds it), else the generated cases — with the scenarios the
    Page-Object targets (``skipped_in``) carry as skipped tests, so the runners' own counts add up
    to what this says."""
    if not tests:
        return f"Generated cases: **{cases}**"
    if len(set(tests.values())) == 1:
        counts = f"Tests: **{next(iter(tests.values()))}** in each target"
    else:
        counts = "Tests: " + ", ".join(f"**{n}** in `{t}`" for t, n in tests.items())
    holding = [t for t in tests if t in skipped_in]
    if skipped and holding:
        where = "each" if len(holding) == len(tests) else ", ".join(f"`{t}`" for t in holding)
        counts += f", plus **{skipped}** skipped in {where} (not generated: see `generation-report.md`)"
    return counts + f", from **{cases}** generated case(s)"


def _no_path_clause(no_path: int, by_swipe: int = 0) -> str:
    """A trailing clause on the screens mapped with no recorded path from the entry, and on those
    reached only by a swipe, or '' when there are none."""
    clauses = [
        f"{no_path} of them with no recorded path from the entry" if no_path else "",
        f"{by_swipe} of them reached only by a swipe" if by_swipe else "",
    ]
    said = " and ".join(c for c in clauses if c)
    return f"; {said}, which no test reaches yet" if said else ""


def _screen_names(by_fp: Dict[str, GraphNode]) -> Dict[str, str]:
    """Each screen as the ledger names it: as its page object and every other report do
    ("**Home**"; "**Screen 2**" only for one nothing on it names) — a state by its page's name."""
    return {fp: f"**{node.page or node.name or f'Screen {node.id}'}**" for fp, node in by_fp.items()}


def _pages(result: CrawlResult, by_fp: Dict[str, GraphNode]) -> List[List[str]]:
    """The crawl's screen states grouped by the page they are of (``GraphNode.page``), in crawl
    order — a state with no page of its own alone."""
    groups: Dict[str, List[str]] = {}
    for fp in result.screens:
        node = by_fp.get(fp)
        groups.setdefault(node.page if node is not None and node.page else f"#{fp}", []).append(fp)
    return list(groups.values())


def _element_key(el: CrawlElement) -> tuple:
    """An interactive element as the same control in every state of its page (the Markets tab on
    Watchlist and on Stocks): what it is and shows, wherever it is drawn."""
    return (el.class_name, el.resource_id, el.text, el.content_desc)


# The ledger lines that already say why the crawl got no further from a screen: a pager it did
# not page through, a control that stayed disabled, a screen it could not read, a wall it never goes past. On the entry, any of them is
# the diagnosis, and a generic "no way on" line beside it would contradict it.
_HOLDS_THE_CRAWL = (
    "swipe_only",
    "disabled",
    "empty_screen",
    "unreadable_screen",
    "paywall",
    "captcha",
    "update_wall",
    "integrity_block",
)

# The stops after which the crawl says it mapped what it could reach — where a first screen it
# never got off must be said, or "explored" reads as the whole app.
_DONE_STOPS = ("explored", "explored_with_gaps", "novelty_plateau")


def _pager(screen: CrawlScreen, app_package: str) -> str:
    """The label of the app's pager on ``screen`` (its class when it has none), or "" (see
    classify.pager)."""
    from framework.crawler.classify import pager  # lazy: classify loads the crawler

    found = pager(screen, app_package)
    if found is None:
        return ""
    return (found.content_desc or found.text or "").strip() or found.class_name.rsplit(".", 1)[-1]


def _paged(result: CrawlResult, app_package: str) -> Set[str]:
    """The screens whose pager the crawl paged through: it swiped the pager there (a sideways
    ``swipe``; a ``scroll`` that opened another screen turns no page), and that pager turned — a
    swipe from or to the screen led to another page of a pager, or a swipe turned it in place (a
    ``swipe`` state of the screen). A swipe that changed nothing on a pager the crawl never saw
    turn (one the swipe across the middle of the screen missed) is no page turn; on a page the
    crawl turned to, it is that pager's last page."""
    from framework.crawler.classify import pager  # lazy: classify loads the crawler

    swipes = [t for t in result.transitions if getattr(t, "kind", "tap") == "swipe"]
    turned = {fp for fp, screen in result.screens.items() if any(s.kind == "swipe" for s in screen.extra_states)}
    for src, _, dst in swipes:
        if src != dst and dst in result.screens and pager(result.screens[dst], app_package) is not None:
            turned |= {src, dst}
    return {t[0] for t in swipes} & turned


def with_untried_interactions(result: CrawlResult, app_package: str) -> CrawlResult:
    """``result`` with the gaps its own record shows, which the walk does not note, added to its
    "not reached" ledger: each screen with a pager the crawl did not page through (``swipe_only``,
    see :func:`_paged`), and
    a first screen no tap of the crawl got off (``no_way_on`` — an alert, an onboarding or a
    sign-in holding it), unless a line on it already says why (``_HOLDS_THE_CRAWL``). A crawl that
    stopped "explored" then says "explored_with_gaps": the kit must not claim it explored
    everything it could reach when the rest was behind a gesture it never made. A copy (the caller's result is unchanged);
    ``result`` itself for one no crawl produced (no stop reason)."""
    if result.stop_reason is None or not result.screens:
        return result
    result = replace(result, not_explored=[replace(g, where=dict(g.where)) for g in result.not_explored])
    paged = _paged(result, app_package)
    for fp, screen in result.screens.items():
        label = _pager(screen, app_package)
        if label and fp not in paged:
            result.note_gap("swipe_only", label, fp)
    entry = next(iter(result.screens))
    moved = any(t[0] == entry and t[2] != entry and getattr(t, "kind", "tap") != "probe" for t in result.transitions)
    said = any(g.reason in _HOLDS_THE_CRAWL and entry in g.where for g in result.not_explored)
    if not moved and not said and result.stop_reason in _DONE_STOPS:
        result.note_gap("no_way_on", where=entry)
    if result.stop_reason == "explored" and result.not_explored:
        result.stop_reason = "explored_with_gaps"
    return result


def _by_swipe(result: CrawlResult) -> Set[str]:
    """The screens the crawl's record leads to from the entry only through a swipe."""
    return _reached(result, swipes=True) - _reached(result, swipes=False)


def _reached(result: CrawlResult, swipes: bool) -> Set[str]:
    """The screens the crawl's record leads to from the entry, through its swipes too when
    ``swipes`` (never a negative-data probe: a submit with invalid data is no way a user goes)."""
    if not result.screens:
        return set()
    skip = ("probe",) if swipes else ("probe", *GESTURE_KINDS)
    out: Dict[str, Set[str]] = {}
    for t in result.transitions:
        if getattr(t, "kind", "tap") not in skip:
            out.setdefault(t[0], set()).add(t[2])
    entry = next(iter(result.screens))
    seen, todo = {entry}, [entry]
    while todo:
        for nxt in out.get(todo.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def _has_test(pom_tested: bool, covered: int, pom: bool, flat: bool) -> Optional[bool]:
    """Whether a screen counts as tested, for :attr:`ScreenCoverage.has_test`: a Page-Object
    target tests it when a runnable test calls anything on it (``pom_tested``); a flat target,
    which records no screen per step, when an element there is covered (None: ``covered`` decides
    alone). With both kinds, both must; with neither, no test does."""
    if not pom:
        return None if flat else False
    return pom_tested and (not flat or covered > 0)


def build_coverage(
    result: CrawlResult, graph: InteractionGraph, model: TestModel, fm: Any = None, flat: Optional[bool] = None
) -> CoverageReport:
    """Compute a :class:`CoverageReport` from a crawl, its graph, and the built test model.
    ``fm``: the Page-Object framework model the kit's Page-Object targets are rendered from — when
    given, what is covered and tested is read off its runnable scenarios, screen by screen (see
    :func:`_exercised`). ``flat``: whether the kit also holds flat targets, whose tests are
    ``model``'s cases, read off their locators (default: when there is no ``fm``). With both, an
    element or a screen counts only when every target's tests exercise it; with neither (the kit
    holds no test), nothing does."""
    from framework.crawler.invariants import check_invariants, way_out_evidence

    flat = fm is None if flat is None else flat
    used = _used_locator_values(model) if flat else set()
    acted = _used_locator_values(model, acting_only=True) if flat else set()
    on_screen, acted_on_screen, tested = _exercised(fm) if fm is not None else ({}, {}, set())

    def exercised(el: CrawlElement, fp: str, pom_ids: Dict[str, Set[int]], flat_values: set) -> bool:
        """Whether every kind of target the kit holds exercises ``el`` on screen ``fp``."""
        kinds = []
        if fm is not None:
            kinds.append(id(el) in pom_ids.get(fp, ()))
        if flat:
            kinds.append(_element_covered(el, flat_values))
        return bool(kinds) and all(kinds)

    by_fp = {n.fingerprint: n for n in graph.nodes}
    # A dead end only where the crawl verified it, as invariants.md says (no lost way, no tab
    # it did not use, Back seen to fail) — not every screen it found no way out of.
    dead_end_ids = {
        n for v in check_invariants(graph, **way_out_evidence(result)) if v.name == "dead_ends" for n in v.screens
    }
    gated_fps = getattr(result, "gated", None) or set()
    # Count only the elements the app owns, the same filter codegen applies (_owned). A
    # dump routinely carries clickable nodes from system UI, a permission dialog or the
    # IME keyboard (dozens of key nodes on any screen captured with the keyboard up); no
    # generated case can ever target those, so counting them inflates the denominator and
    # under-reports element coverage — a number teams gate CI on.
    owned_packages = ("", model.app_package)

    name_of = _screen_names(by_fp)
    by_swipe = _by_swipe(result)
    screens: List[ScreenCoverage] = []
    # One row per page: its states (a segment picked, a toggle flipped) are one screen to a tester,
    # and a control in several of them is one control, exercised when a test exercises it in any.
    # The page is tested only once a test reaches every one of its states (see :func:`_exercised`).
    for states in _pages(result, by_fp):
        nodes = [by_fp[fp] for fp in states if fp in by_fp]
        head = nodes[0] if nodes else None
        controls: Dict[tuple, List[bool]] = {}  # per control: (exercised, acted on, targetable)
        for fp in states:
            screen = result.screens[fp]
            seen: Counter = Counter()  # two alike controls of one state (each row's "Follow") stay two
            for el in screen.interactive() if isinstance(screen, CrawlScreen) else []:
                if el.package not in owned_packages:
                    continue
                key = (_element_key(el), seen[_element_key(el)])
                seen[_element_key(el)] += 1
                facts = [
                    exercised(el, fp, on_screen, used),
                    exercised(el, fp, acted_on_screen, acted),
                    _element_targetable(el),
                ]
                controls[key] = [a or b for a, b in zip(controls.get(key, facts), facts)]
        covered = sum(1 for facts in controls.values() if facts[0])
        depths = [n.depth for n in nodes if n.depth >= 0]
        screens.append(
            ScreenCoverage(
                screen_id=head.id if head else -1,
                fingerprint=states[0],
                depth=min(depths) if depths else -1,
                elements=max(len(result.screens[fp].elements) for fp in states),
                interactive=len(controls),
                covered_elements=covered,
                tapped_elements=sum(1 for facts in controls.values() if facts[1]),
                targetable=sum(1 for facts in controls.values() if facts[2]),
                is_entry=any(n.is_entry for n in nodes),
                dead_end=bool(nodes) and all(n.id in dead_end_ids for n in nodes),
                gated=all(fp in gated_fps for fp in states),
                edge_case=head.edge_case if head else None,
                name=(head.page or head.name) if head else "",
                has_test=_has_test(all(fp in tested for fp in states), covered, fm is not None, flat),
                by_swipe=all(fp in by_swipe for fp in states),
                states=len(states),
                untested_states=sum(1 for fp in states if fp not in tested) if fm is not None else 0,
            )
        )
    return CoverageReport(
        screens=screens,
        cases=len(model.cases),
        stop_reason=getattr(result, "stop_reason", None),
        not_explored=[_ledger_line(gap, name_of) for gap in getattr(result, "not_explored", None) or []],
    )

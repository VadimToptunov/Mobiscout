"""Crawler value types and the driver protocol.

Extracted from app_crawler.py: the duck-typed CrawlerDriver surface and the
CrawlElement / CrawlScreen / CrawlResult dataclasses that flow through the whole
crawl → codegen pipeline. Kept dependency-free so any layer can import them
without pulling in the crawler engine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Protocol, Tuple


class CrawlerDriver(Protocol):
    """Minimal driver surface the crawler needs (duck-typed)."""

    def page_source(self) -> str: ...

    def tap(self, x: int, y: int) -> None: ...

    def type_text(self, text: str) -> None: ...  # type into the focused field

    # Optional: clear the focused field before typing. Drivers that implement it keep a
    # re-fill (negative probe then positive fill) from appending onto leftover text;
    # those that don't still work (the field simply keeps its prior contents).
    def clear_field(self) -> None: ...

    def back(self) -> None: ...

    def current_package(self) -> str: ...

    # Optional: reveal off-screen content. Drivers that implement it let the crawl
    # reach below-the-fold links and long-list rows; those that don't still work.
    # ``direction`` is what to reveal: "down"/"up", or "right"/"left" (a pager's next/previous page).
    def scroll(self, direction: str = "down") -> None: ...


@dataclass
class CrawlElement:
    """An interactive element located on a screen."""

    resource_id: str
    text: str
    content_desc: str
    class_name: str
    clickable: bool
    bounds: Tuple[int, int, int, int]  # x1, y1, x2, y2
    package: str = ""  # owning app package (Android); "" for iOS
    # Behavioural attributes — the signals that tell a *generic* container's real
    # role apart (a clickable View is a button, a scrollable one a list, a
    # checkable one a toggle). Captured so the classifier isn't blind to them.
    scrollable: bool = False
    focusable: bool = False
    checkable: bool = False
    password: bool = False
    enabled: bool = True
    # Index of the nearest kept ancestor in the same snapshot's element list, or -1 for a
    # top-level node (and for Route B / WebView screens, which are flat). Not part of the
    # fingerprint: it records structure for later grouping, it does not change identity.
    parent: int = -1

    @property
    def center(self) -> Tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def label(self) -> str:
        return (self.text or self.content_desc or self.resource_id or self.class_name).strip()


@dataclass
class ExtraState:
    """Another snapshot of the same screen (same fingerprint): what a scroll revealed
    (``scroll``), a pager's next page that shares the layout (``swipe``), or the form after a
    rejected invalid submit (``probe``)."""

    kind: str  # "scroll" | "swipe" | "probe"
    elements: List[CrawlElement]


# At most this many extra snapshots are kept per screen.
MAX_EXTRA_STATES = 4


@dataclass
class CrawlScreen:
    """A discovered screen: its structural fingerprint and elements."""

    fingerprint: str
    elements: List[CrawlElement]
    platform: str = "android"  # android | ios
    toolkit: str = "native"  # native | flutter | hybrid (webview)
    # Further snapshots of this screen beyond ``elements`` (see ExtraState), in capture order.
    extra_states: List[ExtraState] = field(default_factory=list)
    # Nodes the page source carries that are not on screen (iOS visible="false", a covered
    # screen under a sheet; zero-size nodes). Never elements of the screen — but the driver
    # searches them too, so a locator that also matches one is not unique.
    hidden: List[CrawlElement] = field(default_factory=list)

    @property
    def hybrid(self) -> bool:
        return self.toolkit == "hybrid"

    def interactive(self) -> List[CrawlElement]:
        return [e for e in self.elements if e.clickable]


# The Transition kinds that are a gesture the crawl made, not a tap (see Transition).
GESTURE_KINDS = ("swipe", "scroll")


@dataclass
class Transition:
    """One recorded navigation edge.

    ``kind`` distinguishes a real tap from synthetic edges so codegen can treat them
    differently: a ``probe`` edge (a form submitted with invalid data to reach its error
    state) must never become a positive journey, and a ``gate`` edge is the synthetic
    auth crossing. A ``swipe`` and a ``scroll`` edge are gestures, not taps (``GESTURE_KINDS``): a
    sideways swipe that turned a pager's page, and a scroll that opened another screen; ``element``
    is the pager or the scrolled container, and codegen never replays either as a tap. Iterable and indexable as the legacy ``(src, element, dst)`` triple, so
    existing ``for a, b, c in transitions`` / ``t[0]`` consumers keep working unchanged.
    """

    src: str
    element: "CrawlElement"
    dst: str
    kind: str = "tap"  # "tap" | "gate" | "probe" | "swipe" | "scroll"

    def __iter__(self) -> Iterator[Any]:
        return iter((self.src, self.element, self.dst))

    def __getitem__(self, index: int) -> Any:
        return (self.src, self.element, self.dst)[index]


# Generic failure wording an app shows instead of doing its job. Deliberately narrow:
# "failed"/"invalid" are what a form SHOULD say to bad input, so they are not defects.
GENERIC_ERROR_TEXTS = ("something went wrong", "unexpected error", "an error occurred", "error occurred")


def is_generic_error(text: str) -> bool:
    """Whether ``text`` is a generic app failure message (see GENERIC_ERROR_TEXTS)."""
    lowered = (text or "").lower()
    return any(k in lowered for k in GENERIC_ERROR_TEXTS)


# A time stated relative to now: "Updated Just Now", "Updated 11 minutes ago", "1h ago", "Updated
# Yesterday", "Next sync in 5 minutes". The same screen reads differently a minute later, so such a
# text is the clock, not the screen. A bare "Today" is not one: it names NetNewsWire's Today feed.
_TIME_AMOUNT = r"(?:an?|one|(?:a\s+)?few|\d+)"
_TIME_UNIT = r"(?:s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?|w|wks?|weeks?|mos?|months?|y|yrs?|years?)"
RELATIVE_TIME = re.compile(
    rf"\b(?:just now|moments? ago|yesterday|{_TIME_AMOUNT}\s*{_TIME_UNIT}\s+ago|in\s+{_TIME_AMOUNT}\s*{_TIME_UNIT})\b",
    re.IGNORECASE,
)


def is_relative_time(text: str) -> bool:
    """Whether ``text`` states a time relative to now (see RELATIVE_TIME)."""
    return bool(RELATIVE_TIME.search(text or ""))


# Every value CrawlResult.stop_reason takes: the crawl ran out of things to try with nothing
# left behind, ran out of things to try but left something behind (CrawlResult.not_explored),
# hit its step budget, its wall-clock budget, went too long without a new screen, lost the
# device, or was cancelled.
STOP_REASONS = (
    "explored",
    "explored_with_gaps",
    "step_budget",
    "time_budget",
    "novelty_plateau",
    "device_error",
    "cancelled",
)

# Which reason tells the story when several apply: a cancel, then a device error (each also
# sets ended_early), then a budget, then "explored_with_gaps", then "explored".
_STOP_RANK = {
    "explored": 0,
    "explored_with_gaps": 1,
    "step_budget": 2,
    "time_budget": 2,
    "novelty_plateau": 2,
    "device_error": 3,
    "cancelled": 4,
}

# Stop reasons that are a budget running out: what a budget left untried is recorded under
# the budget's own name (see NotExplored).
BUDGET_STOPS = ("step_budget", "time_budget", "novelty_plateau")

# Why something is in CrawlResult.not_explored: a control the safety blocklist kept the crawl
# from tapping (it may move money, it may delete data, it changes an app-wide setting the app
# keeps, it is on the caller's own blocklist), a branch the crawl left with controls untried to
# spend its budget on the rest of the app, a screen the crawl lost its way back to, a tab it could not explore because a keyboard it raised
# covered the tab bar, a tab whose tap brought up a screen another tab had already opened, a
# tab a gate kept coming up in place of, a tab never tapped because the crawl could not get back
# to a screen showing the tab bar, a screen it could read nothing on, a start screen still showing
# the app's loading indicator when the crawl's wait for it ran out, a control opening
# a screen the device returned nothing for, a control that stayed disabled however the crawl
# filled or toggled its screen, a control that opens another app, a control leading past the
# depth limit, a control opening a terminal obstacle the crawl never goes past (see
# obstacles.terminal_obstacle), controls a budget left untried, the rest of the app after the device stopped answering, or the
# rest of the app behind a system alert the crawl may not answer (errors.SystemAlertError).
# The kit's reports add two the walk does not note (coverage_report.with_untried_interactions):
# a pager the crawl does not swipe, and a first screen no tap of the crawl got off.
NOT_EXPLORED_REASONS = (
    "moves_money",
    "destructive",
    "app_setting",
    "blocklisted",
    "moved_on",
    "lost_navigation",
    "keyboard_over_tabs",
    "tab_not_reached",
    "gate_over_tab",
    "tab_bar_lost",
    "empty_screen",
    "still_loading",
    "unreadable_screen",
    "disabled",
    "external_app",
    "depth_limit",
    "paywall",
    "captcha",
    "update_wall",
    "integrity_block",
    *BUDGET_STOPS,
    "device_error",
    "system_alert",
    "swipe_only",
    "no_way_on",
)


@dataclass
class NotExplored:
    """One line of the crawl's "not reached, and why" ledger.

    ``what``: the control's label (a blocked control, a tab, a control past the depth limit),
    or "" when the line is about whole screens. ``where``: the fingerprint of each screen it was
    on, in the order met, with how many controls it left there (those a budget left untried,
    those on a screen the crawl lost its way back to; 1 for a single control). ``leads_to``:
    the screen the control opens, when the crawl saw it but did not map it (past the depth
    limit) — the line is dropped once that screen is mapped another way. ``after_restart``: the
    crawl's last restart of the app (CrawlResult.restarts) before it noted the line, or "" when it
    had not restarted the app by then.
    """

    reason: str  # one of NOT_EXPLORED_REASONS
    what: str = ""
    where: Dict[str, int] = field(default_factory=dict)
    leads_to: str = ""
    after_restart: str = ""

    @property
    def count(self) -> int:
        """How many controls the line stands for, over all its screens."""
        return sum(self.where.values())


def outranks(reason: Optional[str], current: Optional[str]) -> bool:
    """Whether stop reason ``reason`` replaces ``current`` (None: no reason yet)."""
    return _STOP_RANK.get(reason or "", -1) > _STOP_RANK.get(current or "", -1)


@dataclass
class Finding:
    """A defect the crawl ran into — codegen turns each into a test that reproduces it and
    fails until it is fixed.

    ``crash``: tapping ``element`` on screen ``src`` took the app down (the system's crash
    dialog, or straight to the home screen). ``error_screen``: the tap led to screen ``dst``,
    a generic error ("Something went wrong") the app shows instead of doing its job.
    """

    kind: str  # "crash" | "error_screen"
    src: str
    element: "CrawlElement"
    dst: Optional[str] = None
    evidence: str = ""  # what was seen, for the test's description and the report


@dataclass
class CrawlResult:
    """Outcome of a crawl: unique screens, transitions, and steps taken."""

    screens: Dict[str, CrawlScreen] = field(default_factory=dict)
    # Recorded navigation edges (see Transition). Kept as objects so codegen can tell a
    # real tap from a gate/probe; still unpacks as (from_fp, element, to_fp).
    transitions: List["Transition"] = field(default_factory=list)
    steps: int = 0
    # Fingerprints of screens reached only after passing a gate (login/OTP/...), so
    # codegen can prepend the auth steps that a generated test needs to get there.
    gated: set = field(default_factory=set)
    # The gate-passing waypoints in the order they actually fired (login -> OTP ->
    # passcode), deduped — codegen emits the auth prefix in this execution order,
    # not the (specificity-ordered) config order.
    auth_sequence: list = field(default_factory=list)
    # Why the crawl stopped before it had explored the app, or None when it ran to
    # completion. A device failure keeps the partial map (capricious devices are the
    # norm), but the caller must be able to tell "here is the app" from "here is as far
    # as we got" — otherwise a kit built from 6 of 40 screens is reported as a finished
    # one, and its coverage numbers read as the app's real shape.
    ended_early: Optional[str] = None
    # Why the crawl stopped — one of STOP_REASONS — or None for a result no crawl produced
    # (a fixture, a source graph). "explored" is the only one that means the crawl ran out
    # of things to try and left nothing behind; every other one means part of the app is
    # likely unexplored.
    stop_reason: Optional[str] = None
    # What the crawl did not reach, and why (see NotExplored), in the order it met them. A
    # crawl whose ledger is not empty never says "explored": it says "explored_with_gaps".
    not_explored: List["NotExplored"] = field(default_factory=list)
    # Defects the crawl ran into (see Finding), in the order it met them.
    findings: List["Finding"] = field(default_factory=list)
    # (child_fp, parent_fp) pairs where a plain Back returned from the child to the parent —
    # observed behaviour a generated test can pin. Kept apart from ``transitions`` so the
    # graph (dead ends, depth) still describes forward navigation only.
    back_returns: List[Tuple[str, str]] = field(default_factory=list)
    # (child_fp, parent_fp) pairs the crawl left only by dismissing the child — its
    # Close/Cancel/Done control or a swipe-down, where Back alone did not return (a modal
    # sheet). Not a Back test codegen can pin, but a way back the user has, which the
    # structural invariants must count before calling a screen one-way.
    returns_by_dismiss: List[Tuple[str, str]] = field(default_factory=list)
    # Each time the crawl restarted the app to go on, and why — a keyboard nothing dismissed
    # covering the tab bar, or getting back to a start screen no tab leads to. What it reached
    # afterwards is mapped as usual, but the walk was not one unbroken session, so the kit says so.
    restarts: List[str] = field(default_factory=list)
    # Screens where the crawl pressed Back (then tried a Close/Cancel control and a swipe-down)
    # and it did not lead back: the screen stayed, or the app was left. The evidence the
    # structural invariants need before they call a screen a trap or one-way.
    back_failed: List[str] = field(default_factory=list)
    # Each system alert the crawl answered to go on (a permission prompt the page source does not
    # show, see IOSCrawlerDriver), as "<its title> (tapped <button>)". The kit names each one.
    system_alerts: List[str] = field(default_factory=list)

    def note_gap(
        self, reason: str, what: str = "", where: str = "", count: int = 1, leads_to: str = "", after_restart: str = ""
    ) -> None:
        """Add to the "not reached" ledger: ``count`` controls left on screen ``where`` ("" for
        none in particular). One line per (reason, what, leads_to, after_restart): the same blocked
        control met on another screen adds that screen to its line, and controls a budget left
        untried on several screens add up on one line. A screen the line already names keeps its
        first count, so a control met twice on one screen counts once."""
        key = (reason, what, leads_to, after_restart)
        gap = next((g for g in self.not_explored if (g.reason, g.what, g.leads_to, g.after_restart) == key), None)
        if gap is None:
            gap = NotExplored(reason, what, leads_to=leads_to, after_restart=after_restart)
            self.not_explored.append(gap)
        if where:
            gap.where.setdefault(where, count)

    def forget_reached(self) -> None:
        """Drop the ledger lines about a screen the crawl went on to map another way (a screen
        past the depth limit on one path, reached by a shorter one or a deep-link seed), and
        read "explored" again if that leaves nothing behind."""
        self.not_explored = [g for g in self.not_explored if not (g.leads_to and g.leads_to in self.screens)]
        if self.stop_reason == "explored_with_gaps" and not self.not_explored:
            self.stop_reason = "explored"

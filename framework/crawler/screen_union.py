"""Group crawl states into logical screens.

A fingerprint ignores text but changes with a screen's ids, so one screen a user sees can be
several fingerprints. This module decides which recorded states are one logical screen, and it
joins states only on direct evidence from the crawler that the screen did not change — never on
layout similarity. Two states that look alike can be one screen in two states or two steps of a
flow sharing the same chrome, and nothing in their layout tells which. A false split is what every
screen got before grouping existed; a false merge loses a page object and its tests.

What the crawl records as the same screen:

* a fingerprint's ``extra_states``: what a scroll revealed on it, and the form showing its error
  after a rejected submit that kept the fingerprint;
* a fingerprint whose own content, text and place alike, is one of another's extra states: the
  crawl recorded that very screen as a state of the other (a search's "No results" state, met
  again after leaving the online search it offers);
* two fingerprints the crawl flipped between **in place, both ways** — a segment picked and the
  first one picked again, a toggle switched on and off — on one screen (one root tag, or one
  title when neither has a root of its own): each tap was on a control of the screen's own that
  is still there, at the same place, on the state it led to, and the controls of one, bar their
  list rows, are all on the other (a topic picked shows a news card). A tab bar item is chrome,
  not the screen's own; a wizard's Next leads to a step with other fields;
* two fingerprints under **one root tag** a tap on a control of the screen's own changed **in
  place, one way**, when the ids of one are all on the other, which has at most twice as many
  (``to_codegen._variants``), still names all the one names (wherever it moved) and covers no more
  of the screen with a container of its own: a segment that shows a field (Limit shows the limit
  price), a submit that shows an error under the passcode. The tapped control is matched by its id,
  since what the tap showed can push it down. A wizard's Next swaps the step's fields, another
  record names other things, and a list row opens a page over the list;
* two fingerprints the crawl tapped from one to the other and back (on anything, the tab bar
  included) whose own content is the same, text and place alike, bar its values — Stocks read
  before and after a tap on its own tab, its prices moved;
* two fingerprints opened by a tap on the same control whose own content, text and place alike,
  is one within the other — the search screen opened from three tabs, each highlighting its own
  tab, one with a filter chip for the tab it came from, or showing its recent searches. With no
  root tag their titles agree, or, when a title is only what one of them shows (a heading the
  other lacks, the tab it was opened from), their ids do;
* two fingerprints a sideways ``swipe`` led from one to the other, both showing the same pager
  (``classify.pager``) at the same place — the pages of one onboarding ("page 1 of 3." and "page 2
  of 3."), the wonders of one carousel: one pager, another page.

Places are compared give or take a layout's jitter (``_JITTER``): a relayout moves a toggle a point.

Every other edge between two fingerprints can change the screen: a ``tap`` may navigate, a
``gate`` does, a ``scroll`` that opened another screen did, and a ``probe`` is a submit that either shows the error or wrongly advances (that is
the validation bug it exists to find). Two fingerprints under one root tag joined by such an edge
are reported as kept apart; two joined are reported as joined, with the evidence.

Pure: it reads a :class:`CrawlResult` and returns a :class:`ScreenAnalysis`. Page objects
(``framework_model``) hold one page per group; the IR and the graph are still per fingerprint.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Callable, Dict, List, Optional, Set, Tuple

from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.to_codegen import (
    Chrome,
    _assertable,
    _chrome,
    _looks_like_data,
    _owned,
    _root_title,
    _screen_area,
    _screen_root,
    _screen_title,
    _shape,
    _spans_screen,
    _variants,
)

# One recorded state of a screen: (fingerprint, snapshot index). Index 0 is
# ``CrawlScreen.elements``; 1.. are its ``extra_states`` in capture order.
StateRef = Tuple[str, int]
Bounds = Tuple[int, int, int, int]


@dataclass
class Group:
    """One logical screen: the fingerprints that are its states."""

    members: List[str]  # fingerprints, in crawl order
    base: str  # the member first entered by a tap from another group, else members[0]
    anchor: Optional[str] = None  # the root id every anchored member shares, if any
    states: List[StateRef] = field(default_factory=list)  # base first, then the others, then extra states


@dataclass
class ScreenAnalysis:
    """Which logical screen each fingerprint belongs to, and why."""

    group_of: Dict[str, int]  # fingerprint -> index into groups
    groups: List[Group]  # ordered by first-seen member, so groups[0] holds the entry
    report: List[str]  # states joined, and states that look like one screen but were kept apart, in plain words


def _anchor(screen: CrawlScreen, app_package: str, chrome: Chrome) -> Optional[str]:
    """The screen's own tag root id (``transactions.root``), if it has one."""
    owned = _owned(screen, app_package)
    root = _screen_root(owned, chrome)
    return root.resource_id if root is not None and _root_title(owned, chrome) else None


def _own_elements(screen: CrawlScreen, app_package: str, chrome: Chrome) -> List[CrawlElement]:
    """The screen's own elements: no chrome, no tab bar, nothing of the screen beneath. An id
    that is chrome is chrome on every element carrying it — the tab labels of a bottom bar, the
    one selected tab's label included, which reads as text rather than as a control."""
    owned = _owned(screen, app_package)
    assertable = _assertable(owned, chrome)
    return [e for e in owned if assertable(e) and ("id", e.resource_id) not in chrome]


def _is_row(e: CrawlElement, controls: List[CrawlElement]) -> bool:
    """Whether a control is a list row: another control of its class spans the same columns at the
    same height (a watchlist's assets, a feed's cells). A segmented control's segments sit side by
    side, and a form's fields are told apart by their ids."""
    x1, y1, x2, y2 = e.bounds
    return any(
        o is not e
        and o.class_name == e.class_name
        and (o.bounds[0], o.bounds[2]) == (x1, x2)
        and o.bounds[3] - o.bounds[1] == y2 - y1
        for o in controls
    )


def _controls(own: List[CrawlElement]) -> Tuple[frozenset, List[Tuple[str, Bounds]]]:
    """The screen's own controls, bar its list rows: the ids of those with one, and the class and
    place of each with no id of its own (XCUITest's name is then its label, which a toggle changes),
    sorted. Compare two with :func:`_controls_within`."""
    controls = [e for e in own if e.clickable]
    ids = _shape(controls)
    kept = [e for e in controls if not _is_row(e, controls)]
    return (
        frozenset(e.resource_id for e in kept if e.resource_id in ids),
        sorted((e.class_name, e.bounds) for e in kept if e.resource_id not in ids),
    )


def _controls_within(
    a: Tuple[frozenset, List[Tuple[str, Bounds]]], b: Tuple[frozenset, List[Tuple[str, Bounds]]]
) -> bool:
    """Whether the controls of one :func:`_controls` are all on the other: its ids, and its unnamed
    ones of the same classes at the same places, give or take a layout's jitter (:func:`_near`)."""

    def within(
        small: Tuple[frozenset, List[Tuple[str, Bounds]]], large: Tuple[frozenset, List[Tuple[str, Bounds]]]
    ) -> bool:
        unmatched = list(large[1])
        for cls, bounds in small[1]:
            match = next((p for p in unmatched if p[0] == cls and _near(p[1], bounds)), None)
            if match is None:
                return False
            unmatched.remove(match)
        return bool(small[0] <= large[0])

    return within(a, b) or within(b, a)


# How far two bounds may differ and still be one place: a relayout moves a toolbar button by a
# point (NetNewsWire's Today filter toggle sat at y=65 and, flipped, at y=66).
_JITTER = 4


def _near(a: Bounds, b: Bounds) -> bool:
    """Whether two bounds are one place, give or take :data:`_JITTER` on every edge."""
    return all(abs(x - y) <= _JITTER for x, y in zip(a, b))


def _shows(e: CrawlElement) -> bool:
    """Whether an element shows something: a control, or what has an id, a text or a label. A bare
    container is layout: it grows with what it holds, and a tab bar's moves to the selected tab."""
    return e.clickable or bool(e.resource_id or e.text.strip() or e.content_desc.strip())


def _content(own: List[CrawlElement]) -> tuple:
    """Everything the screen shows of its own, text and place: what a user tells it apart by."""
    return tuple(sorted((e.class_name, e.resource_id, e.text, e.content_desc, e.bounds) for e in own if _shows(e)))


def _named_content(own: List[CrawlElement]) -> tuple:
    """:func:`_content` with every value blanked (a price, a change, a count, a time:
    ``to_codegen._looks_like_data``): what the screen names, and where, whatever its data reads."""

    def named(text: str) -> str:
        return "<value>" if text.strip() and _looks_like_data(text) else text

    return tuple(
        sorted((e.class_name, e.resource_id, named(e.text), named(e.content_desc), e.bounds) for e in own if _shows(e))
    )


def _within(small: tuple, large: tuple) -> bool:
    """Whether every element of ``small`` (a :func:`_content`) is in ``large`` as well."""
    return not Counter(small) - Counter(large)


def _in_place(element: CrawlElement, src: List[CrawlElement], dst: CrawlScreen) -> bool:
    """Whether a tap on ``element`` changed the screen in place: it is a control of the screen's
    own (``src``), and the state it led to has a control of its class at its place (:func:`_near`)."""
    tapped = (element.class_name, element.resource_id, element.content_desc)
    return any(
        (e.class_name, e.resource_id, e.content_desc) == tapped and _near(e.bounds, element.bounds) for e in src
    ) and any(e.class_name == element.class_name and _near(e.bounds, element.bounds) for e in dst.elements)


def _kept(element: CrawlElement, src: List[CrawlElement], dst: CrawlScreen) -> bool:
    """Whether a tap on ``element``, a control of the screen's own (``src``), left it on the state it
    led to: by its id when it has one (an error shown above a submit moves it down), else at its
    place (:func:`_in_place`)."""
    rid = element.resource_id
    if rid and rid not in (element.text, element.content_desc):
        return any(e.resource_id == rid for e in src) and any(e.resource_id == rid for e in dst.elements)
    return _in_place(element, src, dst)


def _page_turns(result: CrawlResult, app_package: str) -> Set[Tuple[str, str]]:
    """The pairs of fingerprints (sorted) a sideways ``swipe`` led from one to the other, both
    showing the same pager: of one class, at one place (:func:`_near`)."""
    from framework.crawler.classify import pager  # lazy: classify loads the crawler

    def same_pager(a: CrawlScreen, b: CrawlScreen) -> bool:
        pa, pb = pager(a, app_package), pager(b, app_package)
        return pa is not None and pb is not None and pa.class_name == pb.class_name and _near(pa.bounds, pb.bounds)

    screens = result.screens
    return {
        (min(src, dst), max(src, dst))
        for src, _, dst in (t for t in result.transitions if getattr(t, "kind", "tap") == "swipe")
        if src != dst and src in screens and dst in screens and same_pager(screens[src], screens[dst])
    }


def _keeps_in_place(base: List[CrawlElement], state: List[CrawlElement]) -> bool:
    """Whether ``state`` keeps every element of ``base`` that has an id, each one of its own, of the
    same class and id at the same height (:data:`_JITTER`): a field narrowed by the clear button
    it shows, a message centred to another width, stay. Ids alone do not tell a screen from the
    one beneath it: a popup menu's rows are ``title`` and ``content``, as a list's rows can be."""
    ided = [e for e in base if _shape([e])]
    if not ided:
        return False
    unmatched = list(state)
    for e in ided:
        match = next(
            (
                o
                for o in unmatched
                if (o.class_name, o.resource_id) == (e.class_name, e.resource_id)
                and abs(o.bounds[1] - e.bounds[1]) <= _JITTER
                and abs(o.bounds[3] - e.bounds[3]) <= _JITTER
            ),
            None,
        )
        if match is None:
            return False
        unmatched.remove(match)
    return True


def _recorded_states(screen: CrawlScreen, app_package: str, chrome: Chrome) -> List[tuple]:
    """The :func:`_named_content` of each extra state the crawl recorded on ``screen`` that keeps
    the screen's own elements with an id where they were (:func:`_keeps_in_place`): a state of it
    (a search showing its results), not what a gesture left behind after it closed (a popup menu
    scrolled away, the screen beneath recorded, even one whose rows share the menu's ids)."""
    base = _own_elements(screen, app_package, chrome)
    states = []
    for state in screen.extra_states:
        snapshot = CrawlScreen(screen.fingerprint, state.elements, screen.platform, screen.toolkit)
        own = _own_elements(snapshot, app_package, chrome)
        if _keeps_in_place(base, own):
            states.append(_named_content(own))
    return states


def _opens_over(small: CrawlScreen, large: CrawlScreen, app_package: str) -> bool:
    """Whether ``large`` holds a container spanning the screen that ``small`` has not at its place:
    a page pushed over the screen (a list row's detail, the list kept beneath), not a state of it."""
    small_owned, large_owned = _owned(small, app_package), _owned(large, app_package)
    area = _screen_area(large_owned)
    return any(
        _spans_screen(e, area)
        and not any(
            (o.class_name, o.resource_id) == (e.class_name, e.resource_id) and _near(o.bounds, e.bounds)
            for o in small_owned
        )
        for e in large_owned
    )


Edges = Set[Tuple[str, str]]


def _tap_edges(
    result: CrawlResult, own: Dict[str, List[CrawlElement]]
) -> Tuple[Edges, Edges, Edges, Dict[str, Set[tuple]]]:
    """The crawl's taps from one fingerprint to another: every one; those on a control of the
    screen's own that stayed in place (:func:`_in_place`); those on one the state it led to still
    has (:func:`_kept`); and per fingerprint, the controls whose tap opened it from elsewhere."""
    screens = result.screens
    taps: Edges = set()
    flips: Edges = set()
    kept: Edges = set()
    opened_by: Dict[str, Set[tuple]] = {}
    for t in result.transitions:
        src, element, dst = t
        if getattr(t, "kind", "tap") == "tap" and src != dst and src in screens and dst in screens:
            taps.add((src, dst))
            if _in_place(element, own[src], screens[dst]):
                flips.add((src, dst))
            if _kept(element, own[src], screens[dst]):
                kept.add((src, dst))
            opened_by.setdefault(dst, set()).add(
                (element.class_name, element.resource_id, element.content_desc, element.text)
            )
    return taps, flips, kept, opened_by


# Reads a screen's title (fingerprint, chrome): see :func:`analyze`.
TitleOf = Callable[[str, Chrome], str]


def _joins(result: CrawlResult, app_package: str, chrome: Chrome, title_of: TitleOf) -> List[Tuple[str, str, str]]:
    """The pairs of fingerprints the crawl shows to be one screen, each with its evidence in plain
    words (see the module docstring)."""
    screens = result.screens
    own = {fp: _own_elements(screen, app_package, chrome) for fp, screen in screens.items()}
    anchors = {fp: _anchor(screen, app_package, chrome) for fp, screen in screens.items()}
    titles = {fp: title_of(fp, chrome) for fp in screens}
    defects = {f.dst for f in result.findings if f.kind == "error_screen"}

    def comparable(a: str, b: str) -> bool:
        """Neither is the screen a defect shows, and both are of one platform and toolkit."""
        if a in defects or b in defects:
            return False
        return (screens[a].platform, screens[a].toolkit) == (screens[b].platform, screens[b].toolkit)

    def one_screen(a: str, b: str) -> bool:
        if not comparable(a, b):
            return False
        if anchors[a] or anchors[b]:
            return anchors[a] == anchors[b]
        return bool(titles[a]) and titles[a] == titles[b]

    pairs: List[Tuple[str, str, str]] = []
    taps, flips, kept, opened_by = _tap_edges(result, own)
    turned = {(a, b) for a, b in _page_turns(result, app_package) if comparable(a, b)}
    pairs += [(a, b, "turned by a swipe from one to the other, the same pager on both") for a, b in sorted(turned)]
    controls = {fp: _controls(elements) for fp, elements in own.items()}
    content = {fp: _content(elements) for fp, elements in own.items()}
    named = {fp: _named_content(elements) for fp, elements in own.items()}
    ids = {fp: _shape(elements) for fp, elements in own.items()}
    recorded = {fp: _recorded_states(screen, app_package, chrome) for fp, screen in screens.items()}

    def changed_in_place(src: str, dst: str) -> bool:
        """A tap on a control of the screen's own changed it in place, one way, under one root tag,
        showing more of it or less and replacing nothing (see the module docstring)."""
        if (src, dst) not in kept or not anchors[src] or anchors[src] != anchors[dst]:
            return False
        if not ids[src] or not ids[dst] or not _variants(ids[src], ids[dst]):
            return False
        small, large = sorted((src, dst), key=lambda fp: len(ids[fp]))
        # Whatever it names stays, wherever it moved (an error shown above a field pushes it down).
        unplaced = tuple(e[:-1] for e in named[small]), tuple(e[:-1] for e in named[large])
        return _within(*unplaced) and not _opens_over(screens[small], screens[large], app_package)

    def evidence(a: str, b: str) -> Optional[str]:
        """What shows two fingerprints to be one screen, in plain words, or None."""
        same = one_screen(a, b)
        if same and (a, b) in flips and (b, a) in flips and _controls_within(controls[a], controls[b]):
            return "flipped in place both ways, the controls of one all on the other"
        if same and (a, b) in taps and (b, a) in taps and named[a] and named[a] == named[b]:
            return "tapped back and forth, its own content the same bar its values"
        if same and (changed_in_place(a, b) or changed_in_place(b, a)):
            return "changed in place one way by a control of its own under one root, nothing of it replaced"
        if content[a] and content[b] and opened_by.get(a, set()) & opened_by.get(b, set()):
            small, large = sorted((content[a], content[b]), key=len)
            unanchored = not anchors[a] and not anchors[b]
            if _within(small, large) and (same or unanchored and ids[a] and ids[a] == ids[b]):
                return "opened by the same control, one's own content within the other's"
        if (named[b] and named[b] in recorded[a]) or (named[a] and named[a] in recorded[b]):
            return "its own content is a state the crawl recorded on the other"
        return None

    order = sorted(screens)
    for i, a in enumerate(order):
        for b in order[i + 1 :]:
            why = None if (a, b) in turned or not comparable(a, b) else evidence(a, b)
            if why:
                pairs.append((a, b, why))
    return pairs


def analyze(
    result: CrawlResult, app_package: str, chrome: Optional[Chrome] = None, title_of: Optional[TitleOf] = None
) -> ScreenAnalysis:
    """Group the crawl's fingerprints into logical screens, in crawl order: the fingerprints the
    crawl shows to be one screen together (see the module docstring), every other one on its own.
    Each group holds its members' first snapshots, base first, and then their extra states.

    ``chrome`` defaults to the crawl's own (``to_codegen._chrome``), read with the screens after
    the entry in fingerprint order: it counts each run of variant states once, keyed by the first
    it meets, so in crawl order a permuted crawl could read other roots as chrome.

    ``title_of`` reads the title two unanchored states must share (given a fingerprint and the
    chrome); it defaults to the screen's heading (``to_codegen._screen_title``). The page model
    passes the title it names a page by, read past the screen's list data: a search's results do
    not title it."""
    order = list(result.screens)
    if chrome is None:
        canonical = replace(result, screens={fp: result.screens[fp] for fp in order[:1] + sorted(order[1:])})
        chrome = _chrome(canonical, app_package)
    anchors = {fp: _anchor(screen, app_package, chrome) for fp, screen in result.screens.items()}

    def heading(fp: str, chrome: Chrome) -> str:
        return _screen_title(_owned(result.screens[fp], app_package), chrome)

    joins = _joins(result, app_package, chrome, title_of or heading)
    parent = {fp: fp for fp in order}

    def find(fp: str) -> str:
        while parent[fp] != fp:
            fp = parent[fp]
        return fp

    for a, b, _why in joins:
        parent[find(b)] = find(a)

    members_of: Dict[str, List[str]] = {}
    for fp in order:
        members_of.setdefault(find(fp), []).append(fp)
    groups: List[Group] = []
    group_of: Dict[str, int] = {}
    for fp in order:
        members = members_of[find(fp)]
        if members[0] != fp:
            continue
        index = len(groups)
        group_of.update({m: index for m in members})
        entered = {t[2] for t in result.transitions if t[2] in members and t[0] not in members}
        base = next((m for m in members if m in entered), members[0])
        ordered = [base] + [m for m in members if m != base]
        states = [(m, 0) for m in ordered] + [
            (m, i) for m in ordered for i in range(1, len(result.screens[m].extra_states) + 1)
        ]
        groups.append(Group(members, base, anchors[fp], states))

    edges: Dict[Tuple[str, str], Set[str]] = {}
    for src, dst, kind in [(t[0], t[2], getattr(t, "kind", "tap")) for t in result.transitions] + [
        (child, parent_fp, "back") for child, parent_fp in result.back_returns
    ]:
        if src in anchors and dst in anchors and src != dst and anchors[src] and anchors[src] == anchors[dst]:
            if group_of[src] != group_of[dst]:
                edges.setdefault((min(src, dst), max(src, dst)), set()).add(kind)
    report = [f"joined [{a[:8]}] and [{b[:8]}]: {why}" for a, b, why in joins] + [
        f"kept apart [{a[:8]}] and [{b[:8]}]: one root {anchors[a]} and a {'/'.join(sorted(kinds))} edge, "
        f"but no edge proves the screen did not change"
        for (a, b), kinds in sorted(edges.items())
    ]
    return ScreenAnalysis(group_of=group_of, groups=groups, report=report)

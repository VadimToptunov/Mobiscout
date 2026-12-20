"""Group crawl states into logical screens.

A fingerprint ignores text but changes with a screen's ids, so one screen a user sees can be
several fingerprints. This module decides which recorded states are one logical screen, and it
joins states only on direct evidence from the crawler that the screen did not change — never on
layout similarity. Two states that look alike can be one screen in two states or two steps of a
flow sharing the same chrome, and nothing in their layout tells which. A false split is what every
screen got before grouping existed; a false merge loses a page object and its tests.

What the crawl records as the same screen today is a fingerprint's ``extra_states``: what a
scroll revealed on it, and the form showing its error after a rejected submit that kept the
fingerprint. Every edge between two fingerprints can change the screen: a ``tap`` may navigate, a
``gate`` does, and a ``probe`` is a submit that either shows the error or wrongly advances (that is
the validation bug it exists to find). So every fingerprint is its own logical screen, holding its
extra states. Two fingerprints under one root tag joined by an edge are reported as kept apart.

Pure: it reads a :class:`CrawlResult` and returns a :class:`ScreenAnalysis`. Nothing consumes it
yet; page objects and the IR become group-aware in later slices.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Set, Tuple

from framework.crawler.models import CrawlResult, CrawlScreen
from framework.crawler.to_codegen import Chrome, _chrome, _owned, _root_title, _screen_root

# One recorded state of a screen: (fingerprint, snapshot index). Index 0 is
# ``CrawlScreen.elements``; 1.. are its ``extra_states`` in capture order.
StateRef = Tuple[str, int]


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
    report: List[str]  # states that look like one screen but were kept apart, in plain words


def _anchor(screen: CrawlScreen, app_package: str, chrome: Chrome) -> Optional[str]:
    """The screen's own tag root id (``transactions.root``), if it has one."""
    owned = _owned(screen, app_package)
    root = _screen_root(owned, chrome)
    return root.resource_id if root is not None and _root_title(owned, chrome) else None


def analyze(result: CrawlResult, app_package: str, chrome: Optional[Chrome] = None) -> ScreenAnalysis:
    """Group the crawl's fingerprints into logical screens: one per fingerprint, in crawl order,
    each holding its first snapshot and then its extra states (see the module docstring).

    ``chrome`` defaults to the crawl's own (``to_codegen._chrome``), read with the screens after
    the entry in fingerprint order: it counts each run of variant states once, keyed by the first
    it meets, so in crawl order a permuted crawl could read other roots as chrome."""
    order = list(result.screens)
    if chrome is None:
        canonical = replace(result, screens={fp: result.screens[fp] for fp in order[:1] + sorted(order[1:])})
        chrome = _chrome(canonical, app_package)
    anchors = {fp: _anchor(screen, app_package, chrome) for fp, screen in result.screens.items()}

    groups: List[Group] = []
    group_of: Dict[str, int] = {}
    for fp in order:
        group_of[fp] = len(groups)
        states = [(fp, i) for i in range(len(result.screens[fp].extra_states) + 1)]
        groups.append(Group([fp], fp, anchors[fp], states))

    edges: Dict[Tuple[str, str], Set[str]] = {}
    for src, dst, kind in [(t.src, t.dst, getattr(t, "kind", "tap")) for t in result.transitions] + [
        (child, parent, "back") for child, parent in result.back_returns
    ]:
        if src in anchors and dst in anchors and src != dst and anchors[src] and anchors[src] == anchors[dst]:
            edges.setdefault((min(src, dst), max(src, dst)), set()).add(kind)
    report = [
        f"kept apart [{a[:8]}] and [{b[:8]}]: one root {anchors[a]} and a {'/'.join(sorted(kinds))} edge, "
        f"but no edge proves the screen did not change"
        for (a, b), kinds in sorted(edges.items())
    ]
    return ScreenAnalysis(group_of=group_of, groups=groups, report=report)

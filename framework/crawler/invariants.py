"""
Structural invariants — what's wrong with the app's navigation, from its graph.

The interaction graph already knows the shape of the app; this reads structural
problems off it that a tester should see: screens the user can never reach,
screens that trap the user (no way forward and no way back), and screens from which
there's no way back to the start. These are real usability/testability findings,
derived with no extra crawling.

The graph holds forward taps only. The ways back the crawl saw — a plain Back
(``CrawlResult.back_returns``) or a modal dismissed by its Cancel/Close control
(``CrawlResult.returns_by_dismiss``) — are passed in as ``returns``, so a leaf the user
leaves by Back is neither a trap nor one-way. A screen with a tap the device did not answer
(an ``unreadable_screen`` line in ``CrawlResult.not_explored``: it stalled, a null root, a
timeout) has a way forward the crawl could not read, so it is not called a trap either: pass
those screens' fingerprints as ``unanswered``.

    for v in check_invariants(graph, result.back_returns + result.returns_by_dismiss):
        print(v.severity, v.message)
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Dict, Iterable, List, Set, Tuple

from framework.crawler.graph import InteractionGraph


@dataclass
class Invariant:
    """A violated structural expectation about the app's navigation."""

    name: str
    severity: str  # "error" | "warning"
    screens: List[int]
    message: str


def _return_edges(graph: InteractionGraph, returns: Iterable[Tuple[str, str]]) -> List[Tuple[int, int]]:
    """The observed ways back (child_fp, parent_fp) as (src, dst) node ids; a pair whose
    screen is not in the graph is dropped."""
    ids = {n.fingerprint: n.id for n in graph.nodes}
    return [(ids[c], ids[p]) for c, p in returns if c in ids and p in ids and c != p]


def _can_reach_entry(graph: InteractionGraph, back: List[Tuple[int, int]]) -> Set[int]:
    """The set of node ids that have a path back to the entry, over the forward edges and
    the observed ways ``back``. Computed with a single reverse-BFS: reverse every edge once
    and BFS outward from the entry, so a node can reach the entry iff it is
    reverse-reachable from it. This replaces a per-node forward BFS (O(V·(V+E))) with one
    O(V+E) traversal."""
    if graph.entry is None:
        return set()
    reverse: Dict[int, List[int]] = defaultdict(list)
    for e in graph.edges:
        reverse[e.dst].append(e.src)
    for src, dst in back:
        reverse[dst].append(src)
    reachable = {graph.entry}
    q = deque([graph.entry])
    while q:
        cur = q.popleft()
        for src in reverse.get(cur, []):
            if src not in reachable:
                reachable.add(src)
                q.append(src)
    return reachable


def check_invariants(
    graph: InteractionGraph, returns: Iterable[Tuple[str, str]] = (), unanswered: Iterable[str] = ()
) -> List[Invariant]:
    """Structural problems in the crawled navigation graph. ``returns`` are the ways back
    the crawl observed, as (child_fp, parent_fp) pairs; ``unanswered`` the fingerprints of
    screens with a tap the device did not answer (see the module docstring)."""
    out: List[Invariant] = []
    if not graph.nodes or graph.entry is None:
        return out
    back = _return_edges(graph, returns)

    unreachable = graph.unreachable()
    if unreachable:
        out.append(
            Invariant(
                "unreachable_screens",
                "error",
                unreachable,
                f"{len(unreachable)} screen(s) can't be reached from the entry: {_fmt(unreachable)}.",
            )
        )

    # A leaf the crawl left by Back (or by dismissing it) has a way out: not a trap.
    left_by_back = {src for src, _ in back}
    # Nor is one with a tap the device did not answer: the crawl could not read where it went.
    unread = set(unanswered)
    unanswered_ids = {n.id for n in graph.nodes if n.fingerprint in unread}
    dead_ends = [n for n in graph.dead_ends() if n not in left_by_back and n not in unanswered_ids]
    if dead_ends:
        out.append(
            Invariant(
                "dead_ends",
                "warning",
                dead_ends,
                f"{len(dead_ends)} screen(s) trap the user (no way forward, and the crawl saw no way back): "
                f"{_fmt(dead_ends)}.",
            )
        )

    # Screens from which the entry (login/home) can't be reached again — computed
    # from a single reverse-BFS rather than a forward BFS per node.
    can_return = _can_reach_entry(graph, back)
    no_return = [n.id for n in graph.nodes if n.depth >= 0 and not n.is_entry and n.id not in can_return]
    if no_return:
        out.append(
            Invariant(
                "no_return_path",
                "warning",
                no_return,
                f"{len(no_return)} screen(s) have no path back to the entry the crawl saw: {_fmt(no_return)}.",
            )
        )

    return out


def _fmt(ids: List[int]) -> str:
    return ", ".join(f"screen {i}" for i in ids)


def invariants_markdown(
    graph: InteractionGraph, returns: Iterable[Tuple[str, str]] = (), unanswered: Iterable[str] = ()
) -> str:
    """A tester-facing report of structural findings. With none it says what was checked,
    over which screens — not that the app is fine: screens the crawl never saw are not in it."""
    violations = check_invariants(graph, returns, unanswered)
    out = ["# Structural invariants", ""]
    if not violations:
        if not graph.nodes or graph.entry is None:
            out.append("Not checked: there is no crawled entry screen to check from.")
            return "\n".join(out) + "\n"
        out.append(
            f"No structural issues among the {len(graph.nodes)} screen(s) the crawl mapped. Checked: each is "
            "reachable from the entry, each has a way forward or a way back the crawl used, and each has a path "
            "back to the entry over the taps and returns the crawl saw. Screens it did not reach are not covered."
        )
        return "\n".join(out) + "\n"
    icon = {"error": "🔴", "warning": "🟡"}
    for v in violations:
        out.append(f"- {icon.get(v.severity, '•')} **{v.name}** — {v.message}")
    return "\n".join(out) + "\n"

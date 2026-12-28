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
leaves by Back is neither a trap nor one-way.

A screen with no way out the crawl USED is not yet a trap: the crawl may have lost its way,
left controls on it untried, or never pressed Back there. So a trap or a one-way screen is
claimed only on evidence: Back was pressed there and did not lead back (``back_failed``, see
``CrawlResult.back_failed``), and no other way out is known (``unverified``: the screen, with
why the crawl cannot vouch for it — a "not reached" line on it, a control on it that opens
another screen elsewhere, such as a tab, that the crawl did not use there). A screen with a tap
the device did not answer (an ``unreadable_screen`` line: it stalled, a null root, a timeout)
counts as unverified too: pass those as ``unanswered``. The rest are listed as not verified,
with why, rather than reported as traps.

Likewise a screen with no recorded path from the entry is unreachable only when nothing reached
it. Every screen of a crawl was reached — the crawl stood on it (``reached``) — so for those the
missing path is a gap in the record, listed as not verified, never a finding.

    for v in check_invariants(graph, **way_out_evidence(result)):
        print(v.severity, v.message)
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from framework.crawler.graph import InteractionGraph, screens_text


@dataclass
class Invariant:
    """A violated structural expectation about the app's navigation ("info": one the crawl
    could not verify either way)."""

    name: str
    severity: str  # "error" | "warning" | "info"
    screens: List[int]
    message: str


# Why the crawl cannot vouch that a screen has no way out, for the "not reached" reasons that
# say more than "controls on it were left untried".
_LEDGER_WHY = {
    "lost_navigation": "the crawl lost its way back to it",
    "keyboard_over_tabs": "a keyboard the crawl raised covered its tab bar",
    "tab_not_reached": "the crawl could not tell where one of its tabs leads",
    "unreadable_screen": "a tap there got no answer from the device",
}
_UNTRIED = "the crawl left controls on it untried"
_BACK_NOT_SEEN = "the crawl never saw Back fail there"
_LEADS_ON = "a screen it leads to was not verified"


def _identity(element: Any) -> str:
    """What names a control across screens: its id or its label — never its class, which every
    Compose control shares."""
    return (element.resource_id or element.content_desc or element.text or "").strip()


def way_out_evidence(result: Any) -> Dict[str, Any]:
    """The evidence :func:`check_invariants` reads from a crawl, as its keyword arguments: the
    ways back it saw, the screens where Back failed, and the screens with a way out it did not
    verify, each with why."""
    unverified: Dict[str, str] = {}
    for gap in getattr(result, "not_explored", None) or []:
        for fp in gap.where:
            unverified.setdefault(fp, _LEDGER_WHY.get(gap.reason, _UNTRIED))
    # A control that opened a screen from somewhere (a tab, a "Home" link) is a way out of every
    # other screen that carries it; one the crawl did not tap there is a way out it did not try. A
    # tap that stayed put counts too: the tab of the screen it was tapped on (Home on Home) leads
    # there from every other screen with the tab bar.
    opens: Dict[str, Tuple[str, Set[str]]] = {}
    tapped: Set[Tuple[str, str]] = set()
    for t in getattr(result, "transitions", None) or []:
        src, element, dst = t
        key = _identity(element)
        if not key:
            continue
        tapped.add((src, key))
        if getattr(t, "kind", "tap") == "tap":
            opens.setdefault(key, (element.label, set()))[1].add(dst)
    for fp, screen in result.screens.items():
        if fp in unverified or not hasattr(screen, "interactive"):
            continue
        exit_ = next(
            (
                k
                for e in screen.interactive()
                if (k := _identity(e)) in opens and opens[k][1] - {fp} and (fp, k) not in tapped
            ),
            "",
        )
        if exit_:
            unverified[fp] = (
                f"it has **{opens[exit_][0]}**, which opens another screen, and the crawl did not use it there"
            )
    return {
        "returns": [*getattr(result, "back_returns", []), *getattr(result, "returns_by_dismiss", [])],
        "back_failed": list(getattr(result, "back_failed", None) or []),
        "unverified": unverified,
        # A crawl (it has a stop reason) stood on every screen it holds; a fixture or a source
        # graph vouches for none.
        "reached": list(result.screens) if getattr(result, "stop_reason", None) else [],
    }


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


def _closure(start: int, forward: Dict[int, List[int]]) -> Set[int]:
    """Every node reachable from ``start`` (itself included) over ``forward``."""
    seen, q = {start}, deque([start])
    while q:
        for nxt in forward.get(q.popleft(), []):
            if nxt not in seen:
                seen.add(nxt)
                q.append(nxt)
    return seen


def check_invariants(
    graph: InteractionGraph,
    returns: Iterable[Tuple[str, str]] = (),
    unanswered: Iterable[str] = (),
    back_failed: Iterable[str] = (),
    unverified: Optional[Dict[str, str]] = None,
    reached: Iterable[str] = (),
) -> List[Invariant]:
    """Structural problems in the crawled navigation graph. ``returns`` are the ways back
    the crawl observed, as (child_fp, parent_fp) pairs; ``unanswered`` the fingerprints of
    screens with a tap the device did not answer; ``back_failed`` the screens where Back did
    not lead back; ``unverified`` the screens with a way out the crawl did not try, each with
    why; ``reached`` the screens the crawl stood on (see the module docstring and
    :func:`way_out_evidence`)."""
    out: List[Invariant] = []
    if not graph.nodes or graph.entry is None:
        return out
    back = _return_edges(graph, returns)
    fp_of = {n.id: n.fingerprint for n in graph.nodes}
    why: Dict[str, str] = dict(unverified or {})
    for fp in unanswered:
        why.setdefault(fp, _LEDGER_WHY["unreadable_screen"])
    failed = set(back_failed)
    left_by_back = {src for src, _ in back}

    def checked(nid: int) -> bool:
        """Every way out of this screen the crawl could see, it tried: no unverified way out,
        and Back either led somewhere (a recorded return) or was seen to fail."""
        return fp_of[nid] not in why and (fp_of[nid] in failed or nid in left_by_back)

    stood_on = set(reached)
    unreachable = [n for n in graph.unreachable() if fp_of[n] not in stood_on]
    if unreachable:
        out.append(
            Invariant(
                "unreachable_screens",
                "error",
                unreachable,
                f"{len(unreachable)} screen(s) can't be reached from the entry: {_fmt(graph, unreachable)}.",
            )
        )
    no_path = [n for n in graph.unreachable() if fp_of[n] in stood_on and n not in graph.swipe_reached]
    by_swipe = [n for n in graph.unreachable() if n in graph.swipe_reached]
    if by_swipe:
        out.append(
            Invariant(
                "path_by_swipe_only",
                "info",
                by_swipe,
                f"{len(by_swipe)} screen(s) the crawl reached through a swipe (a pager's page turn, or a scroll "
                f"that opened a screen), as its record shows, but by no tap, so how a user gets there by tapping "
                f"is not verified: {_fmt(graph, by_swipe)}.",
            )
        )
    if no_path:
        out.append(
            Invariant(
                "path_not_recorded",
                "info",
                no_path,
                f"{len(no_path)} screen(s) the crawl reached, but with no path from the entry in its record, so "
                f"how a user gets there is not verified: {_fmt(graph, no_path)}.",
            )
        )

    # No way forward and no way back the crawl used: a trap only when it checked.
    stuck = [n for n in graph.dead_ends() if n not in left_by_back]
    dead_ends = [n for n in stuck if checked(n)]
    if dead_ends:
        out.append(
            Invariant(
                "dead_ends",
                "warning",
                dead_ends,
                f"{len(dead_ends)} screen(s) trap the user: no way forward, and Back did not lead back "
                f"(the crawl tried it): {_fmt(graph, dead_ends)}.",
            )
        )

    # Screens from which the entry (login/home) can't be reached again — computed
    # from a single reverse-BFS rather than a forward BFS per node — and one-way only when
    # every screen they lead to was checked as well.
    can_return = _can_reach_entry(graph, back)
    one_way = [n.id for n in graph.nodes if n.depth >= 0 and not n.is_entry and n.id not in can_return]
    forward: Dict[int, List[int]] = defaultdict(list)
    for e in graph.edges:
        forward[e.src].append(e.dst)
    for src, dst in back:
        forward[src].append(dst)
    no_return = [n for n in one_way if all(checked(x) for x in _closure(n, forward))]
    if no_return:
        out.append(
            Invariant(
                "no_return_path",
                "warning",
                no_return,
                f"{len(no_return)} screen(s) have no way back to the entry: the crawl tried every way out of "
                f"them and of the screens they lead to: {_fmt(graph, no_return)}.",
            )
        )

    claimed = set(dead_ends) | set(no_return)
    open_ = [n.id for n in graph.nodes if n.id in (set(stuck) | set(one_way)) - claimed]
    if open_:

        def reason(nid: int) -> str:
            fp = fp_of[nid]
            return why.get(fp) or (_LEADS_ON if fp in failed or nid in left_by_back else _BACK_NOT_SEEN)

        named = ", ".join(f"{_name(graph, n)} ({reason(n)})" for n in open_)
        out.append(
            Invariant(
                "navigation_not_verified",
                "info",
                open_,
                f"{len(open_)} screen(s) with no way out or back the crawl used, which it did not verify, so they "
                f"are not reported as traps or one-way: {named}. Crawl again to check them.",
            )
        )
    return out


def _name(graph: InteractionGraph, node_id: int) -> str:
    """A screen as every report names it (its page object's name), in bold."""
    node = graph._node(node_id)
    return f"**{node.name}**" if node is not None and node.name else f"screen {node_id}"


def _fmt(graph: InteractionGraph, ids: List[int]) -> str:
    """The screens ``ids``, named, as a comma-separated list."""
    return ", ".join(_name(graph, i) for i in ids)


def claims(violations: List[Invariant]) -> List[Invariant]:
    """The violations the crawl established — not the "info" lines on what it could not check."""
    return [v for v in violations if v.severity != "info"]


def invariants_markdown(
    graph: InteractionGraph,
    returns: Iterable[Tuple[str, str]] = (),
    unanswered: Iterable[str] = (),
    back_failed: Iterable[str] = (),
    unverified: Optional[Dict[str, str]] = None,
    reached: Iterable[str] = (),
) -> str:
    """A tester-facing report of structural findings. With none it says what was checked,
    over which screens — not that the app is fine: screens the crawl never saw are not in it.
    What the crawl could not verify is listed apart from the findings, so the count of findings
    here is the one the kit's summary gives (:func:`claims`)."""
    violations = check_invariants(graph, returns, unanswered, back_failed, unverified, reached)
    mapped = screens_text(graph)
    out = ["# Structural invariants", ""]
    if not violations:
        if not graph.nodes or graph.entry is None:
            out.append("Not checked: there is no crawled entry screen to check from.")
            return "\n".join(out) + "\n"
        out.append(
            f"No structural issues among the {mapped} the crawl mapped. Checked: each is "
            "reachable from the entry, each has a way forward or a way back the crawl used, and each has a path "
            "back to the entry over the taps and returns the crawl saw. Screens it did not reach are not covered."
        )
        return "\n".join(out) + "\n"
    icon = {"error": "🔴", "warning": "🟡", "info": "⚪"}
    found = claims(violations)
    if found:
        out.append(f"**{len(found)}** structural finding(s) among the {mapped} the crawl mapped:")
        out.append("")
        out += [f"- {icon.get(v.severity, '•')} **{v.name}** — {v.message}" for v in found]
    else:
        out.append(f"No structural findings among the {mapped} the crawl mapped.")
    unchecked = [v for v in violations if v not in found]
    if unchecked:
        out += ["", "## Not verified", "", "What the crawl could not check either way — not findings:", ""]
        out += [f"- {icon['info']} **{v.name}** — {v.message}" for v in unchecked]
    return "\n".join(out) + "\n"

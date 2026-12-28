"""
Interaction graph — the app's navigation model, as deep as the crawl allows.

A crawl yields screens and the transitions between them; this turns that into a
first-class directed graph and mines it:

* Nodes are screens, each carrying platform/toolkit, element count and a
  semantic-type histogram (buttons/inputs/… from the ML+heuristic classifier).
* Edges are transitions, each labelled with the action, the tapped element, its
  semantic type and the recommended locator — so an edge is a runnable step.

On top of the structure it computes reachability and BFS depth from the entry
screen, dead-ends, unreachable screens, cycles, hub screens, shortest paths from
the entry to every screen, and a set of paths that together cover every reachable
edge (the seed for multi-step, model-based test generation).

Exports to Mermaid (renders on GitHub / in a README), Graphviz DOT, and JSON.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Set, Tuple

from framework.codegen.ir import ActionType, AssertionType, Selector, Step, TestCase
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.models import GESTURE_KINDS, Finding, is_generic_error
from framework.crawler.classify import classify
from framework.crawler.form_values import (
    _ALWAYS_FINANCIAL_LABELS,
    _CONTEXT_FINANCIAL_LABELS,
    _SUBMIT_LABELS,
    _invalid_value,
    _is_money_screen,
    _label_has_token,
    _sample_value,
)
from framework.crawler.to_codegen import _ASSERTABLE_SCORE, _is_universal_chrome, _owned, selector_for


@dataclass
class GraphNode:
    """A screen in the interaction graph, with its structural metadata."""

    id: int  # 1-based, in crawl-discovery order
    fingerprint: str
    platform: str
    toolkit: str
    element_count: int
    type_histogram: Dict[str, int]
    is_entry: bool = False
    depth: int = -1  # BFS distance from entry; -1 = unreachable
    edge_case: Optional[str] = None  # error/loading/permission/network screen, if flagged
    # A human-readable screen name. A crawl's graph names each screen as its page object
    # (screen_names: "Home" for HomePage), a source-built graph by the composable / view name;
    # exporters fall back to "Screen <id>" only for a node built without one.
    name: str = ""
    # The logical screen (page) this state is of — "Markets" for both "Markets" and "Markets
    # (state 2)" (framework_model.screen_pages). The graph's pictures draw one node per page; ""
    # for a node built without one, which is its own page.
    page: str = ""

    def to_dict(self) -> Dict:
        """Serialize this node to a JSON-safe dict."""
        return {
            "id": self.id,
            "fingerprint": self.fingerprint,
            "name": self.name,
            "page": self.page or self.name,
            "platform": self.platform,
            "toolkit": self.toolkit,
            "element_count": self.element_count,
            "type_histogram": self.type_histogram,
            "is_entry": self.is_entry,
            "depth": self.depth,
            "edge_case": self.edge_case,
        }


@dataclass
class GraphEdge:
    """A transition between two screens — a runnable navigation step."""

    src: int
    dst: int
    action: str  # tap | type | ...
    label: str  # tapped element label
    element_type: str  # semantic type of the tapped element
    locator: str  # recommended locator "strategy=value"

    def to_dict(self) -> Dict:
        """Serialize this edge to a JSON-safe dict."""
        return {
            "src": self.src,
            "dst": self.dst,
            "action": self.action,
            "label": self.label,
            "element_type": self.element_type,
            "locator": self.locator,
        }


@dataclass
class InteractionGraph:
    """The app's navigation graph: screens (nodes), transitions (edges), and the analyses mined from them."""

    nodes: List[GraphNode] = field(default_factory=list)
    edges: List[GraphEdge] = field(default_factory=list)
    entry: Optional[int] = None
    # The dead ends the crawl verified (see invariants.check_invariants: no way forward, and Back
    # seen to fail, with no other way out it did not try), set by build_graph from the crawl's
    # evidence — what every picture and report of the graph calls a dead end. None for a graph
    # built without a crawl's evidence, whose dead ends are the screens it has no way on from.
    verified_dead_ends: Optional[List[int]] = None
    # The screens the crawl's record leads to from the entry only through a swipe (a pager's page
    # turn, a scroll that opened a screen), which the graph's taps do not: the crawl recorded the
    # way there, though no tap path reaches them.
    swipe_reached: Set[int] = field(default_factory=set)
    # Adjacency is derived from ``edges`` (immutable once the graph is built) and
    # read by nearly every analysis (dead_ends, cycles, shortest paths, edge
    # coverage, depth, metrics, invariants), so it is built once and cached rather
    # than rebuilt on each call. Excluded from init/repr/eq — it's pure derived state.
    _adj_cache: Optional[Dict[int, List[GraphEdge]]] = field(default=None, init=False, repr=False, compare=False)

    # ---- adjacency helpers -------------------------------------------------
    def _adj(self) -> Dict[int, List[GraphEdge]]:
        """Source-indexed adjacency, computed once and reused. Callers only read
        via ``.get(...)`` (never index-assign), so the shared dict is safe."""
        if self._adj_cache is None:
            adj: Dict[int, List[GraphEdge]] = defaultdict(list)
            for e in self.edges:
                adj[e.src].append(e)
            self._adj_cache = adj
        return self._adj_cache

    def _node(self, node_id: int) -> Optional[GraphNode]:
        """The node with this id, or None."""
        return next((n for n in self.nodes if n.id == node_id), None)

    # ---- analysis ----------------------------------------------------------
    def unreachable(self) -> List[int]:
        """Ids of screens with no path from the entry (discovered but not reachable)."""
        return [n.id for n in self.nodes if n.depth < 0 and not n.is_entry]

    def dead_ends(self) -> List[int]:
        """Reachable screens with no outgoing transition (a tester may be stuck)."""
        outs = {e.src for e in self.edges}
        return [n.id for n in self.nodes if n.id not in outs and n.depth >= 0]

    def reported_dead_ends(self) -> List[int]:
        """The dead ends every report names: those the crawl verified (``verified_dead_ends``), else
        the screens with no way on (:meth:`dead_ends`)."""
        return self.dead_ends() if self.verified_dead_ends is None else list(self.verified_dead_ends)

    def page_count(self) -> int:
        """How many logical screens (pages) the graph's nodes are states of — a node with no page is
        its own."""
        return len({n.page or f"#{n.id}" for n in self.nodes})

    def no_recorded_path(self) -> List[int]:
        """The screens with no path from the entry in the crawl's record: no tap path
        (:meth:`unreachable`), and no swipe either (``swipe_reached``)."""
        return [n for n in self.unreachable() if n not in self.swipe_reached]

    def hubs(self, k: int = 3) -> List[Tuple[int, int]]:
        """Screens with the highest total degree (in+out) — navigation hubs."""
        deg: Counter = Counter()
        for e in self.edges:
            deg[e.src] += 1
            deg[e.dst] += 1
        return deg.most_common(k)

    def cycles(self) -> List[List[int]]:
        """Cyclic strongly-connected components, each returned as its member node
        ids. Computed with an iterative Tarjan SCC pass, which (unlike the old
        recursive DFS back-edge walk with a single global ``visited`` set) finds
        *every* cycle — including ones reachable only through an already-visited
        node — and never overflows the recursion stack on a deep graph. A component
        is cyclic iff it has more than one node, or a single node with a self-loop.
        """
        adj = self._adj()
        index_of: Dict[int, int] = {}
        lowlink: Dict[int, int] = {}
        on_stack: set = set()
        scc_stack: List[int] = []
        sccs: List[List[int]] = []
        counter = 0

        # Iterative Tarjan: each work-stack frame is (node, next-edge-index). The
        # index lets us resume a node's edge scan after descending into a child,
        # exactly as the recursive call would — but on the heap, so depth is free.
        for root in (n.id for n in self.nodes):
            if root in index_of:
                continue
            work: List[Tuple[int, int]] = [(root, 0)]
            while work:
                node, i = work[-1]
                if i == 0:  # first visit to this node
                    index_of[node] = lowlink[node] = counter
                    counter += 1
                    scc_stack.append(node)
                    on_stack.add(node)
                edges = adj.get(node, [])
                recursed = False
                while i < len(edges):
                    dst = edges[i].dst
                    i += 1
                    if dst not in index_of:
                        work[-1] = (node, i)  # resume here after the child returns
                        work.append((dst, 0))
                        recursed = True
                        break
                    if dst in on_stack:
                        lowlink[node] = min(lowlink[node], index_of[dst])
                if recursed:
                    continue
                if lowlink[node] == index_of[node]:  # root of an SCC
                    comp: List[int] = []
                    while True:
                        w = scc_stack.pop()
                        on_stack.discard(w)
                        comp.append(w)
                        if w == node:
                            break
                    sccs.append(comp)
                work.pop()
                if work:  # propagate lowlink up to the parent (post-recursion update)
                    parent = work[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[node])

        self_looped = {e.src for e in self.edges if e.src == e.dst}
        return [c for c in sccs if len(c) > 1 or (c and c[0] in self_looped)]

    def shortest_paths_from_entry(self) -> Dict[int, List[int]]:
        """BFS shortest path (as node ids) from the entry to every reachable node."""
        if self.entry is None:
            return {}
        adj = self._adj()
        parent: Dict[int, Optional[int]] = {self.entry: None}
        q = deque([self.entry])
        while q:
            cur = q.popleft()
            for e in adj.get(cur, []):
                if e.dst not in parent:
                    parent[e.dst] = cur
                    q.append(e.dst)
        paths: Dict[int, List[int]] = {}
        for node in parent:
            path: List[int] = []
            cur2: Optional[int] = node
            while cur2 is not None:
                path.append(cur2)
                cur2 = parent[cur2]
            paths[node] = list(reversed(path))
        return paths

    def edge_coverage_paths(self) -> List[List[GraphEdge]]:
        """A set of entry-rooted walks that together cover every reachable edge —
        the seed for multi-step test generation (edge coverage)."""
        if self.entry is None:
            return []
        sp = self.shortest_paths_from_entry()
        adj = self._adj()
        covered: set = set()
        walks: List[List[GraphEdge]] = []
        for e in self.edges:
            if e.src not in sp or id(e) in covered:
                continue
            # walk = shortest path to e.src, then take e.
            prefix_nodes = sp[e.src]
            walk: List[GraphEdge] = []
            for a, b in zip(prefix_nodes, prefix_nodes[1:]):
                step = next((x for x in adj.get(a, []) if x.dst == b), None)
                if step:
                    walk.append(step)
            walk.append(e)
            for x in walk:
                covered.add(id(x))
            walks.append(walk)
        return walks

    def metrics(self) -> Dict:
        """Headline graph metrics: screen/transition counts, max depth, unreachable, dead-ends, cycles."""
        depths = [n.depth for n in self.nodes if n.depth >= 0]
        return {
            "screens": len(self.nodes),
            "transitions": len(self.edges),
            "max_depth": max(depths) if depths else 0,
            "unreachable": len(self.no_recorded_path()),
            "reached_by_swipe": len(self.swipe_reached),
            "dead_ends": len(self.reported_dead_ends()),
            "cycles": len(self.cycles()),
            "pages": self.page_count(),
        }

    def to_dict(self) -> Dict:
        """Serialize the whole graph (entry, metrics, nodes, edges, and the mined analyses) to a dict."""
        return {
            "entry": self.entry,
            "metrics": self.metrics(),
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
            "dead_ends": self.reported_dead_ends(),
            "unreachable": self.no_recorded_path(),
            "reached_by_swipe": sorted(self.swipe_reached),
            "hubs": self.hubs(),
        }


def screens_text(graph: InteractionGraph) -> str:
    """How many screens the graph holds, as every report counts them: one per page (logical screen),
    with the states the crawl recorded of them when there are more ("10 screen(s) (11 recorded
    states)")."""
    pages, states = graph.page_count(), len(graph.nodes)
    return f"{pages} screen(s)" + (f" ({states} recorded states)" if states != pages else "")


# Keyword → edge-case screen kind, harvested from the former flow.flow_discovery.
# Only high-signal, text-based kinds are kept; its count-based "empty_state" is
# dropped as too noisy for real screens (many legit screens have 1–2 controls).
_EDGE_CASE_KEYWORDS = (
    ("error_screen", ("error", "failed", "went wrong", "crash")),
    ("loading_screen", ("loading", "please wait", "in progress")),
    ("permission_dialog", ("permission", "allow ", "grant", "deny")),
    ("network_error", ("no connection", "offline", "network error", "no internet")),
)


def _classify_screen(screen: CrawlScreen) -> Optional[str]:
    """Flag a special screen (error / loading / permission / network) from its
    element texts, so the interaction graph and its report call out screens a
    tester should treat specially. None for an ordinary screen."""
    texts = " ".join(f"{e.text} {e.content_desc}" for e in screen.elements).lower()
    for kind, keywords in _EDGE_CASE_KEYWORDS:
        # A keyword must start a word: "loading" is not in "Add an episode by downloading it".
        if any(re.search(r"\b" + re.escape(keyword), texts) for keyword in keywords):
            return kind
    return None


def navigation_steps(
    result: CrawlResult,
    app_package: str = "",
    graph: Optional[InteractionGraph] = None,
    auth_steps: Optional[List[Step]] = None,
) -> Dict[str, List[Step]]:
    """The steps that reach each screen from launch (empty list for the entry
    itself). A per-screen state check uses this to *navigate to* the screen before
    asserting its controls — otherwise it would assert a deeper screen's elements
    right after launch (which only shows the entry screen) and fail on a real
    device. Screens with no path from the entry are omitted (unreachable ⇒ not
    state-testable), so the dict's keys are exactly the screens worth checking.

    ``graph`` may be a pre-built interaction graph for this same crawl; when given
    it is reused instead of rebuilt (the graph is deterministic for a given
    result/package, so the output is identical).

    ``auth_steps`` are the gate-passing steps (login/OTP) for this crawl. They are
    spliced into the path of a gated screen at the gate crossing — never prepended
    by the caller, which would run them before the app is on the gate screen.
    """
    graph = graph if graph is not None else build_graph(result, app_package)
    fps = list(result.screens)
    if not fps:
        return {}
    fp_of = {i + 1: fp for i, fp in enumerate(fps)}  # node id (1-based) -> fingerprint
    entry_fp = fp_of.get(graph.entry if graph.entry is not None else 1, fps[0])

    by_pair = _tapped_between(result)

    gated = getattr(result, "gated", None) or set()
    auth = list(auth_steps or [])
    # A launch-time gate leaves the entry itself behind auth: authenticate, don't navigate.
    reachable: Dict[str, List[Step]] = {entry_fp: list(auth) if entry_fp in gated else []}
    if graph.entry is None:
        return reachable  # no navigation model — only the entry screen is testable

    def _hops(nodes: List[int]) -> Optional[List[Step]]:
        """TAP steps for each consecutive pair of ``nodes``; None when a hop has no locator."""
        steps: List[Step] = []
        for a, b in zip(nodes, nodes[1:]):
            src_fp = fp_of.get(a)
            dst_fp = fp_of.get(b)
            step = None if src_fp is None or dst_fp is None else _hop(result, app_package, by_pair, src_fp, dst_fp)
            if step is None:
                return None  # can't build a locator for a hop — drop this screen
            steps.append(step)
        return steps

    for node_id, path in graph.shortest_paths_from_entry().items():
        target_fp = fp_of.get(node_id)
        if target_fp is None or target_fp == entry_fp:
            continue
        # A screen behind a gate is reached in three parts: the real hops that reach the
        # gate screen, then the auth steps, then the remaining in-app hops. The synthetic
        # gate-crossing hop is dropped — the auth steps reproduce it. The split is at the
        # first gated node (the first screen past the gate); keeping the hops before it is
        # what makes a mid-crawl gate work — trimming them typed the credentials into the
        # entry screen, which has no such fields, whenever the gate wasn't the launch screen.
        gate_at = next((i for i, n in enumerate(path) if fp_of.get(n) in gated), None) if target_fp in gated else None
        if gate_at is None:
            steps = _hops(path)
        else:
            before, after = _hops(path[:gate_at]), _hops(path[gate_at:])
            steps = None if before is None or after is None else before + auth + after
        if steps is not None:
            reachable[target_fp] = steps
    return reachable


def _tapped_between(result: CrawlResult) -> Dict[Tuple[str, str], List[CrawlElement]]:
    """The elements the crawl tapped to go from one screen to another, per (from, to) pair."""
    by_pair: Dict[Tuple[str, str], List[CrawlElement]] = defaultdict(list)
    for t in result.transitions:
        if getattr(t, "kind", "tap") in ("probe", *GESTURE_KINDS):
            continue  # a negative-data probe is not a real navigation; a swipe is no tap a test can make
        from_fp, elem, to_fp = t
        by_pair[(from_fp, to_fp)].append(elem)
    return by_pair


def _hop(
    result: CrawlResult,
    app_package: str,
    by_pair: Dict[Tuple[str, str], List[CrawlElement]],
    src_fp: str,
    dst_fp: str,
) -> Optional[Step]:
    """The tap that leads from ``src_fp`` to ``dst_fp`` (:func:`_tapped_between`): on the first
    element tapped there that has a locator. None when none has one, or the crawl tapped none."""
    elems = by_pair.get((src_fp, dst_fp), [])
    screen = result.screens.get(src_fp)
    owned = _owned(screen, app_package) if screen else None
    for elem in elems:
        selector = selector_for(elem, owned, screen.platform if screen else "android")
        if selector:
            label = elems[0].label or elems[0].class_name
            return Step(ActionType.TAP, selector=selector, description=f"Navigate: tap {label}", element=elem)
    return None


def build_graph(result: CrawlResult, app_package: str = "") -> InteractionGraph:
    """Build the interaction graph from a crawl, with typed, locatable edges."""
    fps = list(result.screens)
    id_of = {fp: i + 1 for i, fp in enumerate(fps)}

    # Classify every element up front in one batched model round-trip, warming the shared
    # memo. build_graph (and the inventory + codegen that follow) then classify from cache
    # instead of paying the per-element ML overhead thousands of times over.
    from framework.crawler.classify import classify_many

    classify_many([e for screen in result.screens.values() for e in screen.elements])

    from framework.codegen.framework_model import screen_pages  # lazy: framework_model <- to_codegen

    names = screen_pages(result, app_package)
    nodes: List[GraphNode] = []
    for fp, screen in result.screens.items():
        owned = _owned(screen, app_package)
        hist: Counter = Counter(classify(e)[0] for e in owned)
        nodes.append(
            GraphNode(
                id=id_of[fp],
                fingerprint=fp,
                platform=screen.platform,
                toolkit=screen.toolkit,
                element_count=len(owned),
                type_histogram=dict(hist),
                is_entry=(fp == fps[0]) if fps else False,
                edge_case=_classify_screen(screen),
                name=names.get(fp, ("", ""))[0],
                page=names.get(fp, ("", ""))[1],
            )
        )

    edges: List[GraphEdge] = []
    seen = set()
    for t in result.transitions:
        if getattr(t, "kind", "tap") in ("probe", *GESTURE_KINDS):
            continue  # negative-data probes never become graph edges / positive journeys; nor do swipes (no tap)
        from_fp, element, to_fp = t
        if from_fp not in id_of or to_fp not in id_of:
            continue
        src, dst = id_of[from_fp], id_of[to_fp]
        from_screen: CrawlScreen = result.screens[from_fp]
        sel = selector_for(element, _owned(from_screen, app_package), from_screen.platform)
        locator = f"{sel.strategy.value}={sel.value}" if sel else ""
        etype = classify(element)[0]
        label = _edge_label(element, from_screen, app_package)
        key = (src, dst, label, etype)
        if key in seen:
            continue
        seen.add(key)
        edges.append(GraphEdge(src=src, dst=dst, action="tap", label=label, element_type=etype, locator=locator))

    graph = InteractionGraph(nodes=nodes, edges=edges, entry=id_of[fps[0]] if fps else None)
    _annotate_depth(graph)
    from framework.crawler.coverage_report import _by_swipe  # lazy: coverage_report <- graph

    graph.swipe_reached = {id_of[fp] for fp in _by_swipe(result) if fp in id_of}
    # The crawl's evidence says which dead ends are real, as invariants.md reports them.
    from framework.crawler.invariants import check_invariants, way_out_evidence  # lazy: invariants <- graph

    found = check_invariants(graph, **way_out_evidence(result))
    graph.verified_dead_ends = [n for v in found if v.name == "dead_ends" for n in v.screens]
    return graph


def _edge_label(element: CrawlElement, screen: CrawlScreen, app_package: str) -> str:
    """How the graph names a tapped control: as its page object does on iOS — its accessibility label
    or identifier, never its XCUI value (the selected tab's "1", the bell's badge "3") —, else its
    crawl label."""
    if screen.platform == "ios":
        from framework.codegen.framework_model import _label  # lazy: framework_model <- to_codegen

        name = _label(element, "ios", _owned(screen, app_package))
        if name:
            return name
    return element.label or element.class_name


# The types of a control that changes something in place when tapped.
_TOGGLE_TYPES = ("checkbox", "switch", "radio")


def _is_form(screen: CrawlScreen, owned: List[CrawlElement]) -> bool:
    """Whether the screen is a form a toggle is part of: it has a field to type into, or a control
    it shows disabled that waits on what is picked there (Now in Android's "Done" until a topic is
    followed). iOS reports a disabled control as not clickable, so there its type says it is one."""
    from framework.crawler.parse import _IOS_INTERACTIVE

    for e in owned:
        etype = classify(e)[0]
        if etype == "input":
            return True
        tappable = e.clickable or (screen.platform == "ios" and e.class_name in _IOS_INTERACTIVE)
        if tappable and not e.enabled and etype not in _TOGGLE_TYPES:
            return True
    return False


def _form_steps(screen: CrawlScreen, app_package: str) -> List[Step]:
    """Type-aware interactions on one screen: fill inputs with sample data and
    toggle checkboxes/switches — so a path exercises forms, not just navigation.

    A checkbox or switch is toggled only on a form (see :func:`_is_form`). Anywhere else it is a
    setting the app keeps — AntennaPod's "Lock queue" in the Queue menu: toggled on the way
    through, it opened a confirmation the journey's next tap could never get past, and it stays
    changed for every test after."""
    steps: List[Step] = []
    owned = _owned(screen, app_package)
    seen = set()
    form = _is_form(screen, owned)
    for e in owned:
        etype = classify(e)[0]
        if etype not in ("input", "checkbox", "switch"):
            continue
        if etype != "input" and not (form and e.enabled):
            continue
        sel = selector_for(e, owned, screen.platform)
        if sel is None or sel.value in seen:
            continue
        seen.add(sel.value)
        if etype == "input":
            steps.append(
                Step(
                    ActionType.TYPE, selector=sel, text=_sample_value(e), description=f"Type into {e.label or 'input'}"
                )
            )
        else:  # checkbox / switch -> toggle
            steps.append(Step(ActionType.TAP, selector=sel, description=f"Toggle {e.label or etype}"))
    return steps


def multi_step_cases(
    result: CrawlResult, app_package: str = "", max_cases: int = 12, graph: Optional[InteractionGraph] = None
) -> List[TestCase]:
    """Model-based test cases: walk real paths through the interaction graph.

    Beyond navigating (login -> catalog -> cart -> pay), each screen along the way
    has its form filled — inputs get sample data, checkboxes/switches get toggled —
    so the paths exercise forms too. Paths are prioritised deepest/most-critical
    first, then capped, so the most valuable ones survive max_cases.

    ``graph`` may be a pre-built interaction graph for this same crawl; reused when
    given (deterministic, so output is identical) instead of rebuilt.
    """
    graph = graph if graph is not None else build_graph(result, app_package)
    fps = list(result.screens)
    fp_of = {i + 1: fp for i, fp in enumerate(fps)}
    gated = getattr(result, "gated", None) or set()
    degree = {n.id: 0 for n in graph.nodes}
    for e in graph.edges:
        degree[e.src] = degree.get(e.src, 0) + 1
        degree[e.dst] = degree.get(e.dst, 0) + 1

    by_pair: Dict[Tuple[str, str], List] = defaultdict(list)
    for t in result.transitions:
        if getattr(t, "kind", "tap") in ("probe", *GESTURE_KINDS):
            continue  # a negative-data probe is not a real navigation edge, nor a swipe (as in build_graph)
        from_fp, elem, to_fp = t  # Transition or the legacy (src, element, dst) tuple
        by_pair[(from_fp, to_fp)].append(elem)

    locator_values = _locator_values(result, app_package)

    # Keep only maximal walks (drop those that are a strict prefix of a longer one).
    # A tap that stays on its screen (src == dst) is no hop of a journey: its "arrival" check
    # passed before the tap too, so it is left out of the walk.
    # edge_coverage_paths() is computed once and reused (it was previously called
    # twice). Maximality is found in O(sum of path lengths) instead of O(n^2): a
    # path is non-maximal iff it is a proper prefix of another path, so we mark
    # every proper prefix that is itself a path and subtract that set.
    all_walks = [[e for e in w if e.src != e.dst] for w in graph.edge_coverage_paths()]
    raw_paths = [tuple([w[0].src] + [e.dst for e in w]) for w in all_walks if len(w) >= 2]
    path_set = set(raw_paths)
    non_maximal = set()
    for p in path_set:
        for k in range(1, len(p)):
            prefix = p[:k]
            if prefix in path_set:
                non_maximal.add(prefix)
    maximal = path_set - non_maximal

    # Name/describe journeys by the screens they reach, not opaque node ids.
    from framework.crawler.to_codegen import _chrome, _screen_title, _slug

    chrome = _chrome(result, app_package)

    scored: List[Tuple[tuple, TestCase]] = []
    seen_paths = set()
    for walk in all_walks:
        if len(walk) < 2:
            continue
        node_path = tuple([walk[0].src] + [e.dst for e in walk])
        if node_path in seen_paths or node_path not in maximal:
            continue
        # Skip journeys that cross into a gated screen: reaching it needs the auth
        # prefix (login/OTP), which the per-screen auth-prefixed cases already cover.
        # A bare journey here would fill the gate form with sample data and assert the
        # post-auth screen — red on any app whose gate actually gates.
        if any(fp_of.get(n) in gated for n in node_path):
            continue

        steps: List[Step] = [Step(ActionType.LAUNCH, description="Open app")]
        form_steps = 0
        taps: List[str] = []
        ok = True
        for edge in walk:
            from_fp, to_fp = fp_of[edge.src], fp_of[edge.dst]
            candidates = by_pair.get((from_fp, to_fp), [])
            element: Optional[CrawlElement] = next(
                (e for e in candidates if _edge_label(e, result.screens[from_fp], app_package) == edge.label),
                candidates[0] if candidates else None,
            )
            if element is None:
                ok = False
                break
            from_screen = result.screens[from_fp]
            tap = selector_for(element, _owned(from_screen, app_package), from_screen.platform)
            # Arrival is proven by what only the destination shows (no fallback that heals
            # onto another screen); a destination without one ends the journey unbuilt.
            landmark = _unique_anchor(to_fp, result.screens[to_fp], app_package, locator_values)
            if tap is None or landmark is None:
                ok = False
                break
            # Fill this screen's form before advancing.
            fs = _form_steps(from_screen, app_package)
            form_steps += len(fs)
            steps.extend(fs)
            steps.append(Step(ActionType.TAP, selector=tap, description=f"Tap {edge.label}", element=element))
            taps.append(edge.label)
            dest_title = _screen_title(_owned(result.screens[to_fp], app_package), chrome)
            reached = f"On the {dest_title} screen" if dest_title else f"Reached screen {edge.dst}"
            steps.append(
                Step(
                    ActionType.ASSERT,
                    selector=landmark,
                    assertion=AssertionType.VISIBLE,
                    description=reached,
                )
            )
        if not ok:
            continue
        # The terminal screen's form is not filled: nothing after it would check the input.

        seen_paths.add(node_path)
        # Describe the journey by the screens it crosses, the way a person would — a screen once
        # however many of its states the walk passes ("Markets" on Watchlist, then on Stocks).
        titles: List[str] = []
        for n in node_path:
            screen = result.screens.get(fp_of[n])
            title = (_screen_title(_owned(screen, app_package), chrome) if screen else "") or f"screen {n}"
            if not titles or titles[-1] != title:
                titles.append(title)
        via = f" through {', '.join(titles[1:-1])}" if len(titles) > 2 else ""
        story = f"The journey from {titles[0]}{via} to {titles[-1]}" if len(titles) > 1 else f"The {titles[0]} journey"
        # Name the journey after the screens it crosses too (journey_from_home_via_markets_to_card),
        # never after a control it happens to tap last ("back"); a screen nothing names falls back to
        # the controls it taps, then to the path. A label-less Compose wrapper is only a bare
        # framework class ("android.view.View" -> android_view_view), which names nothing.
        stops = [s for s in (_slug(t) for t in titles if not t.startswith("screen ")) if s]
        tap_slugs = [s for s in (_slug(t) for t in taps) if s and not s.startswith("android_")]
        if len(stops) >= 2:
            journey = f"journey_from_{stops[0]}{f'_via_{stops[1]}' if len(stops) > 2 else ''}_to_{stops[-1]}"
        elif len(tap_slugs) >= 2:
            journey = f"journey_from_{tap_slugs[0]}_to_{tap_slugs[-1]}"
        elif tap_slugs:
            journey = f"journey_via_{tap_slugs[0]}"
        elif stops:
            journey = f"journey_to_{stops[-1]}"
        else:
            journey = f"journey_{'_'.join(str(n) for n in node_path)}"
        case = TestCase(
            name=journey,
            steps=steps,
            description=story,
        )
        # Priority: deepest first, then most form interaction, then most hub traffic.
        hub_score = sum(degree.get(n, 0) for n in node_path)
        scored.append(((len(node_path), form_steps, hub_score), case))

    scored.sort(key=lambda sc: sc[0], reverse=True)
    return [case for _, case in scored[:max_cases]]


def _submit_element(screen: CrawlScreen, app_package: str) -> Optional[CrawlElement]:
    """The button on this screen that commits a form (login/continue/…), or None. Skips
    money-moving/destructive controls so a generated negative/fuzz case never targets a
    "Transfer"/"Send"/"Confirm" button — the codegen mirror of the live crawler's
    _submit_control (CS2). Uses the same word-boundary match and money-context gate as the
    crawler (CR1): always-financial verbs are skipped everywhere, the ambiguous ones only on
    a screen that shows a money field (so an OTP "Send code" still yields a case)."""
    owned = _owned(screen, app_package)
    money = _is_money_screen(owned)
    for e in owned:
        if not e.clickable or classify(e)[0] != "button":
            continue
        label = (e.text or e.content_desc or e.resource_id or "").strip().lower()
        if any(_label_has_token(k, label) for k in _ALWAYS_FINANCIAL_LABELS):
            continue
        if money and any(_label_has_token(k, label) for k in _CONTEXT_FINANCIAL_LABELS):
            continue
        if any(k in label for k in _SUBMIT_LABELS):
            return e
    return None


def _locator_values(result: CrawlResult, app_package: str) -> Dict[str, set]:
    """Every locator value each screen can resolve — primary and fallback tiers alike.
    Computed once per builder, so the per-form uniqueness check below doesn't rebuild
    every selector in the crawl for every form."""
    values: Dict[str, set] = {}
    for fp, screen in result.screens.items():
        owned = _owned(screen, app_package)
        resolvable: set = set()
        for e in owned:
            sel = selector_for(e, owned, screen.platform)
            if sel is not None:
                resolvable.update(s.value for s in [sel, *sel.fallbacks])
        values[fp] = resolvable
    return values


def _non_advance_anchor(
    screen_fp: str,
    screen: CrawlScreen,
    app_package: str,
    submit: CrawlElement,
    locator_values: Dict[str, set],
) -> Optional[Selector]:
    """A locator proving the app is STILL on ``screen`` after a rejected submit — one that
    resolves on this screen and on no other screen the crawl saw, with the self-healing
    fallbacks stripped. None when the screen has no such locator.

    "The form did not advance" used to be asserted on the submit control carrying its full
    fallback chain. On a wizard the next step shows an equivalent control (the same label,
    or the same reused resource-id), so the generated ``_find`` healed onto the
    *destination's* button and the negative/fuzz case went green while the app had in fact
    accepted the invalid data and moved on. A locator unique to this screen cannot be
    satisfied from anywhere else, and with no fallbacks nothing can heal onto a look-alike.
    The submit control is preferred so the assertion still reads as "the form is still
    here"; any other element of the screen will do when the submit's own locator repeats
    elsewhere."""
    owned = _owned(screen, app_package)
    elsewhere: set = set().union(*(v for fp, v in locator_values.items() if fp != screen_fp))
    for element in [submit] + [e for e in owned if e is not submit]:
        if _is_universal_chrome(element):
            continue
        sel = selector_for(element, owned, screen.platform)
        if sel is None or sel.score < _ASSERTABLE_SCORE or sel.value in elsewhere:
            continue
        return replace(sel, fallbacks=[])
    return None


def _invalid_form_steps(screen: CrawlScreen, app_package: str) -> List[Step]:
    """TYPE steps that fill a screen's inputs with *invalid* data. Empty if no
    field has a meaningful invalid value (so the caller can skip the case)."""
    steps: List[Step] = []
    owned = _owned(screen, app_package)
    seen = set()
    for e in owned:
        if classify(e)[0] != "input":
            continue
        value = _invalid_value(e)
        if not value:
            continue
        sel = selector_for(e, owned, screen.platform)
        if sel is None or sel.value in seen:
            continue
        seen.add(sel.value)
        steps.append(
            Step(ActionType.TYPE, selector=sel, text=value, description=f"Type invalid data into {e.label or 'input'}")
        )
    return steps


# Curated, deterministic fuzz payloads — one per adversarial category, drawn from the
# framework.fuzzing corpus (special chars, overflow, unicode/emoji, injection, format
# strings). A robust app rejects or safely ignores each and stays on the form; one that
# crashes or advances fails the generated test.
_FUZZ_PAYLOADS: List[Tuple[str, str]] = [
    ("", "empty"),
    ("A" * 5000, "overflow"),
    ("éèê€£¥™😀🔥", "unicode"),
    ("' OR '1'='1", "sql_injection"),
    ("<script>alert(1)</script>", "xss"),
    ("%s%n%x%s%n", "format_string"),
]


def _fuzz_form_steps(screen: CrawlScreen, app_package: str, payload: str) -> List[Step]:
    """TYPE steps that fill every input on a screen with the same fuzz ``payload``."""
    steps: List[Step] = []
    owned = _owned(screen, app_package)
    seen = set()
    for e in owned:
        if classify(e)[0] != "input":
            continue
        sel = selector_for(e, owned, screen.platform)
        if sel is None or sel.value in seen:
            continue
        seen.add(sel.value)
        steps.append(Step(ActionType.TYPE, selector=sel, text=payload, description=f"Fuzz {e.label or 'input'}"))
    return steps


def _form_nav_context(result: CrawlResult, app_package: str, graph: InteractionGraph) -> Dict[str, List[Step]]:
    """Compute, once per builder, each form's reach prefix: the per-screen gate/probe-aware
    nav steps (:func:`navigation_steps`), with the auth prefix for gated screens spliced in
    at the gate crossing (from the crawl's ``auth_sequence``)."""
    from framework.crawler.to_codegen import waypoints_to_steps  # lazy: graph <- to_codegen cycle

    platform_str = next(iter(result.screens.values())).platform if result.screens else "android"
    auth_steps = waypoints_to_steps(getattr(result, "auth_sequence", None), platform_str)
    return navigation_steps(result, app_package, graph=graph, auth_steps=auth_steps)


def _launch_nav_prefix(nav_by_fp: Dict[str, List[Step]], target_fp: str) -> Optional[List[Step]]:
    """A fresh ``LAUNCH`` + gate/probe/auth-aware nav step list reaching ``target_fp``.
    None when the screen is unreachable from the entry.

    Form-case builders use this instead of re-deriving a nav prefix from raw transitions —
    which would replay a probe/gate edge as a real tap and walk *through* a login screen
    without credentials (a guaranteed red test). It reproduces the exact prefix the positive
    per-screen cases use, so every path shares one gate/probe/auth implementation."""
    nav = nav_by_fp.get(target_fp)
    if nav is None:
        return None
    return [Step(ActionType.LAUNCH, description="Open app")] + nav


def fuzz_form_cases(
    result: CrawlResult, app_package: str = "", max_cases: int = 18, graph: Optional[InteractionGraph] = None
) -> List[TestCase]:
    """OPT-IN fuzz tests: for each reachable form, submit a spectrum of adversarial inputs
    (empty / overflow / unicode+emoji / injection / format-string) and assert the app
    handles each without advancing or crashing — a locator unique to the form screen
    (:func:`_non_advance_anchor`) is still visible.

    Off by default; generated only when the caller opts in (config ``fuzz``), because a
    team may not want fuzz cases in every kit. Complements :func:`negative_form_cases`
    (which uses type-specific invalid data) with input-robustness coverage."""
    graph = graph if graph is not None else build_graph(result, app_package)
    nav_by_fp = _form_nav_context(result, app_package, graph)
    locator_values = _locator_values(result, app_package)

    from framework.crawler.to_codegen import _chrome, _screen_title, _slug

    chrome = _chrome(result, app_package)

    cases: List[TestCase] = []
    for target_fp, screen in result.screens.items():
        submit = _submit_element(screen, app_package)
        if submit is None:
            continue
        # Skip a form with no locatable input to fuzz.
        if not _fuzz_form_steps(screen, app_package, "x"):
            continue
        submit_sel = selector_for(submit, _owned(screen, app_package), screen.platform)
        if submit_sel is None:
            continue
        # Without a locator unique to this screen there is no way to prove the fuzz input
        # didn't advance the form, so no case is emitted rather than one that cannot fail.
        anchor = _non_advance_anchor(target_fp, screen, app_package, submit, locator_values)
        if anchor is None:
            continue
        # Reach the form via the shared gate/probe/auth-aware prefix (None => unreachable).
        nav = _launch_nav_prefix(nav_by_fp, target_fp)
        if nav is None:
            continue

        title = _slug(_screen_title(_owned(screen, app_package), chrome)) or _slug(submit.label or "") or "form"
        for payload, kind in _FUZZ_PAYLOADS:
            steps = list(nav)
            steps.extend(_fuzz_form_steps(screen, app_package, payload))
            steps.append(Step(ActionType.TAP, selector=submit_sel, description=f"Submit {submit.label or 'form'}"))
            steps.append(
                Step(
                    ActionType.ASSERT,
                    selector=anchor,
                    assertion=AssertionType.VISIBLE,
                    description=f"App handles {kind} input without advancing or crashing",
                )
            )
            cases.append(
                TestCase(
                    name=f"fuzz_{kind}_on_{title}",
                    steps=steps,
                    description=f"Fuzz the {title.replace('_', ' ')} form with {kind} input",
                )
            )
            if len(cases) >= max_cases:
                return cases
    return cases


@dataclass
class _Form:
    """A form the crawl reached: where it is, how to get there and how to submit it."""

    fp: str
    screen: CrawlScreen
    submit: Selector
    submit_label: str
    anchor: Optional[Selector]  # a locator unique to this screen (None: none exists)
    nav: List[Step]  # LAUNCH + the gate/probe/auth-aware route to the form
    title: str  # slug naming the form


def _reachable_forms(result: CrawlResult, app_package: str, graph: InteractionGraph) -> List[_Form]:
    """Every screen with a submittable form the tests can reach, in crawl order."""
    from framework.crawler.to_codegen import _chrome, _screen_title, _slug

    chrome = _chrome(result, app_package)

    nav_by_fp = _form_nav_context(result, app_package, graph)
    locator_values = _locator_values(result, app_package)
    forms: List[_Form] = []
    for fp, screen in result.screens.items():
        submit = _submit_element(screen, app_package)
        if submit is None:
            continue
        submit_sel = selector_for(submit, _owned(screen, app_package), screen.platform)
        nav = _launch_nav_prefix(nav_by_fp, fp)
        if submit_sel is None or nav is None:
            continue
        anchor = _non_advance_anchor(fp, screen, app_package, submit, locator_values)
        title = _slug(_screen_title(_owned(screen, app_package), chrome)) or _slug(submit.label or "") or "form"
        forms.append(_Form(fp, screen, submit_sel, submit.label or "form", anchor, nav, title))
    return forms


def negative_form_cases(
    result: CrawlResult, app_package: str = "", max_cases: int = 12, graph: Optional[InteractionGraph] = None
) -> List[TestCase]:
    """Negative-path tests: for each screen with a submittable form (input + submit
    control), navigate to it, submit it *invalid* — type-specific bad data, and empty —
    and assert the app *rejects* it: a locator unique to the form screen
    (:func:`_non_advance_anchor`) is still visible, i.e. the form did not advance. A
    correct app stays put; a buggy one advances and fails the test, which is exactly the
    validation defect we want caught.

    Only forms with a strongly-typed field (email, phone, number, password, ...) get them:
    those are the forms whose fields are required and validated. A search box legitimately
    accepts an empty query, and a test demanding otherwise would fail a correct app.

    This is the negative counterpart to the positive form-filling already done by
    :func:`multi_step_cases`; together they cover both branches of every form.

    ``graph`` may be a pre-built interaction graph for this same crawl; reused when
    given (deterministic, so output is identical) instead of rebuilt.
    """
    graph = graph if graph is not None else build_graph(result, app_package)
    cases: List[TestCase] = []
    for form in _reachable_forms(result, app_package, graph):
        invalid_steps = _invalid_form_steps(form.screen, app_package)
        # No typed field to make invalid, or no way to prove the form did not advance:
        # emit nothing rather than a case that cannot fail.
        if not invalid_steps or form.anchor is None:
            continue
        name = form.title.replace("_", " ")
        variants = [
            ("invalid", invalid_steps, f"Submitting the {name} form with invalid data is rejected"),
            (
                "empty",
                _fuzz_form_steps(form.screen, app_package, ""),
                f"Submitting the {name} form with empty fields is rejected",
            ),
        ]
        for kind, fill, description in variants:
            steps = [*form.nav, *fill]
            steps.append(Step(ActionType.TAP, selector=form.submit, description=f"Submit {form.submit_label}"))
            steps.append(
                Step(
                    ActionType.ASSERT,
                    selector=form.anchor,
                    assertion=AssertionType.VISIBLE,
                    description=f"{kind.capitalize()} input is rejected — the form did not advance",
                )
            )
            cases.append(TestCase(name=f"rejects_{kind}_input_on_{form.title}", steps=steps, description=description))
            if len(cases) >= max_cases:
                return cases
    return cases


# Input a robust app must survive whatever it decides to do with it: accept it, trim it or
# reject it is the app's business — crashing is not.
_ROBUSTNESS_PAYLOADS: List[Tuple[str, str, str]] = [
    ("too_long", "x" * 300, "too-long input"),
    # Every character here is literal in Python, Java, Kotlin and JS strings and in a
    # Gherkin step, so each target types exactly the same data.
    ("special_characters", "!@#$%^&*()_+-=[]{};:,.?/~`'", "special characters"),
]


def robustness_form_cases(
    result: CrawlResult, app_package: str = "", max_cases: int = 8, graph: Optional[InteractionGraph] = None
) -> List[TestCase]:
    """For each reachable form: fill every input with too-long text, then with special
    characters, submit, and assert the app is still running. It does not assert the form
    was rejected — a free-text field may legitimately accept both — only that the app
    survived. Page-Object kits only (the "still running" check is theirs)."""
    graph = graph if graph is not None else build_graph(result, app_package)
    cases: List[TestCase] = []
    for form in _reachable_forms(result, app_package, graph):
        for kind, payload, what in _ROBUSTNESS_PAYLOADS:
            fill = _fuzz_form_steps(form.screen, app_package, payload)
            if not fill:
                break
            steps = [*form.nav, *fill]
            steps.append(Step(ActionType.TAP, selector=form.submit, description=f"Submit {form.submit_label}"))
            steps.append(Step(ActionType.ASSERT, assertion=AssertionType.APP_RUNNING, description="The app survived"))
            cases.append(
                TestCase(
                    name=f"survives_{kind}_on_{form.title}",
                    steps=steps,
                    description=f"The {form.title.replace('_', ' ')} form survives {what}",
                )
            )
            if len(cases) >= max_cases:
                return cases
    return cases


def back_navigation_cases(
    result: CrawlResult, app_package: str = "", max_cases: int = 8, graph: Optional[InteractionGraph] = None
) -> List[TestCase]:
    """Back returns where the crawl saw it return: open the child screen from that parent,
    press Back, and assert the parent is on screen again. Only pairs the crawl OBSERVED (a plain
    Back, not a modal's Close button), so the test pins real behaviour rather than a guess;
    Android only — iOS has no system Back. Back goes to the screen the child was opened from,
    so a child opened from two parents (Settings from For you and from Saved) gets each test by
    way of its own parent (:func:`_opened_from`)."""
    if not result.back_returns or not result.screens:
        return []
    if next(iter(result.screens.values())).platform != "android":
        return []
    graph = graph if graph is not None else build_graph(result, app_package)
    nav_by_fp = _form_nav_context(result, app_package, graph)
    locator_values = _locator_values(result, app_package)
    paths = graph.shortest_paths_from_entry()
    node_of = {n.fingerprint: n.id for n in graph.nodes}
    by_pair = _tapped_between(result)
    gated = getattr(result, "gated", None) or set()

    def _opened_from(child_fp: str, parent_fp: str) -> Optional[List[Step]]:
        """The steps that open ``child_fp`` from ``parent_fp``: the child's own (:func:`navigation_steps`)
        when its path enters it from the parent, else the parent's and the tap the crawl made there
        to open the child. None when neither is known, or when that tap crosses a gate (the
        credentials go in only on the child's own path)."""
        path = paths.get(node_of.get(child_fp, -1), [])
        if len(path) >= 2 and path[-2] == node_of.get(parent_fp):
            return _launch_nav_prefix(nav_by_fp, child_fp)
        prefix = _launch_nav_prefix(nav_by_fp, parent_fp)
        if prefix is None or (child_fp in gated and parent_fp not in gated):
            return None
        hop = _hop(result, app_package, by_pair, parent_fp, child_fp)
        return None if hop is None else prefix + [hop]

    from framework.crawler.to_codegen import _chrome, _screen_title, _slug

    chrome = _chrome(result, app_package)

    cases: List[TestCase] = []
    for child_fp, parent_fp in result.back_returns:
        child, parent = result.screens.get(child_fp), result.screens.get(parent_fp)
        nav = _opened_from(child_fp, parent_fp) if child is not None and parent is not None else None
        if child is None or parent is None or nav is None:
            continue
        here = _unique_anchor(child_fp, child, app_package, locator_values)
        back = _unique_anchor(parent_fp, parent, app_package, locator_values)
        if here is None or back is None:
            continue  # nothing can prove which screen is on display
        child_title = _screen_title(_owned(child, app_package), chrome) or "the screen"
        parent_title = _screen_title(_owned(parent, app_package), chrome) or "the previous screen"
        steps = [
            *nav,
            Step(ActionType.ASSERT, selector=here, assertion=AssertionType.VISIBLE, description=f"On {child_title}"),
            Step(ActionType.BACK, description="Press Back"),
            Step(
                ActionType.ASSERT, selector=back, assertion=AssertionType.VISIBLE, description=f"Back on {parent_title}"
            ),
        ]
        cases.append(
            TestCase(
                name=f"back_from_{_slug(child_title) or 'screen'}_returns_to_{_slug(parent_title) or 'previous'}",
                steps=steps,
                description=f"Back from {child_title} returns to {parent_title}",
            )
        )
        if len(cases) >= max_cases:
            break
    return cases


def _unique_anchor(
    fp: str, screen: CrawlScreen, app_package: str, locator_values: Dict[str, set]
) -> Optional[Selector]:
    """A locator that resolves on this screen and on no other the crawl saw (fallbacks
    stripped), preferring a title — proof of which screen is on display. None if none. Never
    what every screen shows (:func:`_is_universal_chrome`): a Back control or a build badge
    the crawl met on one screen only is still on the next screen the app opens."""
    from framework.crawler.to_codegen import _title_element

    owned = _owned(screen, app_package)
    title = _title_element(owned)
    elsewhere: set = set().union(*(v for other, v in locator_values.items() if other != fp))
    for element in ([title] if title is not None else []) + [e for e in owned if e is not title]:
        if is_generic_error(f"{element.text} {element.content_desc}") or _is_universal_chrome(element):
            continue
        sel = selector_for(element, owned, screen.platform)
        if sel is None or sel.score < _ASSERTABLE_SCORE or sel.value in elsewhere:
            continue
        return replace(sel, fallbacks=[])
    return None


def _annotate_depth(graph: InteractionGraph) -> None:
    """BFS from the entry and stamp each node's depth (-1 for unreachable)."""
    if graph.entry is None:
        return
    adj = graph._adj()
    depth = {graph.entry: 0}
    q = deque([graph.entry])
    while q:
        cur = q.popleft()
        for e in adj.get(cur, []):
            if e.dst not in depth:
                depth[e.dst] = depth[cur] + 1
                q.append(e.dst)
    for n in graph.nodes:
        n.depth = depth.get(n.id, -1)


# ---- exports ---------------------------------------------------------------
def _mm_escape(text: str) -> str:
    """Escape and truncate a label for a Mermaid node caption."""
    return text.replace('"', "&quot;").replace("\n", " ")[:40]


@dataclass
class _Picture:
    """The graph as its pictures draw it: one node per page (``GraphNode.page``) — the first state
    the crawl recorded stands for them all —, each tap between two pages once, and a tap that
    switches a page's state a loop on it. The data (``to_json``) keeps every state apart."""

    nodes: List[GraphNode]
    edges: List[GraphEdge]
    entry: Set[int]  # the pages' nodes holding the entry
    dead_ends: Set[int]  # the pages' nodes every state of which is a dead end


def _picture(graph: InteractionGraph) -> _Picture:
    """:class:`_Picture` of ``graph``. A node with no page of its own (a source-built graph) is its own."""
    heads: Dict[str, GraphNode] = {}
    head_of: Dict[int, int] = {}
    for n in graph.nodes:
        head_of[n.id] = heads.setdefault(n.page or f"#{n.id}", n).id
    edges: List[GraphEdge] = []
    seen = set()
    for e in graph.edges:
        drawn = replace(e, src=head_of.get(e.src, e.src), dst=head_of.get(e.dst, e.dst))
        key = (drawn.src, drawn.dst, drawn.action, drawn.label, drawn.element_type)
        if key not in seen:
            seen.add(key)
            edges.append(drawn)
    dead = set(graph.reported_dead_ends())
    return _Picture(
        nodes=list(heads.values()),
        edges=edges,
        entry={head_of[n.id] for n in graph.nodes if n.is_entry},
        dead_ends={h for h in set(head_of.values()) if all(n in dead for n, of in head_of.items() if of == h)},
    )


def to_mermaid(graph: InteractionGraph) -> str:
    """Mermaid flowchart source, as a ``.mmd`` file holds it (no Markdown fence — a
    renderer or ``mmdc`` reads it as is); :func:`mermaid_block` embeds it in Markdown. One node
    per page (see :class:`_Picture`)."""
    picture = _picture(graph)
    out = ["flowchart TD"]
    for n in picture.nodes:
        top = _mm_escape(n.page or n.name or f"Screen {n.id}")  # a screen title can hold a quote
        sub = f"{n.toolkit}·{n.platform} · {n.element_count} el"
        shape_l, shape_r = ("([", "])") if n.id in picture.entry else ("[", "]")
        out.append(f'    N{n.id}{shape_l}"{top}<br/>{sub}"{shape_r}')
    for e in picture.edges:
        lbl = _mm_escape(f"{e.action} {e.label} ({e.element_type})")
        out.append(f'    N{e.src} -->|"{lbl}"| N{e.dst}')
    # highlight unreachable / dead-end screens
    for nid in sorted(picture.dead_ends):
        out.append(f"    class N{nid} deadend;")
    out.append("    classDef deadend stroke-dasharray: 5 5;")
    return "\n".join(out)


def mermaid_block(graph: InteractionGraph) -> str:
    """The Mermaid flowchart as a fenced Markdown block — renders inline on GitHub and in
    the IDE's Markdown preview."""
    return f"```mermaid\n{to_mermaid(graph)}\n```"


def to_dot(graph: InteractionGraph) -> str:
    """Graphviz DOT, one node per page (see :class:`_Picture`)."""
    picture = _picture(graph)
    out = ["digraph InteractionGraph {", "  rankdir=TB;", '  node [shape=box, fontname="Helvetica"];']
    for n in picture.nodes:
        shape = "doublecircle" if n.id in picture.entry else "box"
        title = (n.page or n.name or f"Screen {n.id}").replace('"', "'")
        out.append(f'  N{n.id} [label="{title}\\n{n.toolkit}·{n.platform} ({n.element_count} el)", shape={shape}];')
    for e in picture.edges:
        lbl = f"{e.action} {e.label} ({e.element_type})".replace('"', "'")[:40]
        out.append(f'  N{e.src} -> N{e.dst} [label="{lbl}"];')
    out.append("}")
    return "\n".join(out)


def to_json(graph: InteractionGraph) -> str:
    """Render the graph as pretty-printed JSON."""
    return json.dumps(graph.to_dict(), indent=2)


def defect_cases(
    result: CrawlResult, app_package: str = "", graph: Optional[InteractionGraph] = None
) -> List[Tuple[TestCase, str]]:
    """A test per defect the crawl ran into (``result.findings``), with its evidence: reach
    the screen, tap the control that broke the app, and assert the app survived — still
    running (a crash) or not showing the generic error (an error screen).

    Each one FAILS today — it reproduces the bug — and passes once the bug is fixed. A
    finding whose screen or control cannot be reached or located is skipped (reported by
    the caller, never silently turned into a test that cannot fail)."""
    built = _defect_cases_by_finding(result, app_package, graph)
    return [(case, f.evidence) for f, case, first in built if first and case is not None]


def defect_reports(
    result: CrawlResult, app_package: str = "", graph: Optional[InteractionGraph] = None
) -> List[Dict[str, Optional[str]]]:
    """One record per defect the crawl ran into, in the order it met them — the rows of the
    kit's ``defects.json``: ``kind``, ``screen`` (its title), ``control`` (the tapped
    label), ``evidence``, and ``case`` — the description of the test :func:`defect_cases`
    built for it, or None when it could not build one; plus ``fingerprint``, the screen's, which
    tells apart two same-titled screens' tests. A repeat of an earlier finding names that
    finding's test."""
    from framework.crawler.to_codegen import _chrome, _screen_title

    chrome = _chrome(result, app_package)  # the same title the defect's test is named after
    out: List[Dict[str, Optional[str]]] = []
    for f, case, _ in _defect_cases_by_finding(result, app_package, graph):
        screen = result.screens.get(f.src)
        out.append(
            {
                "kind": f.kind,
                "screen": (_screen_title(_owned(screen, app_package), chrome) if screen else "") or None,
                "control": f.element.label or None,
                "evidence": f.evidence,
                "case": case.description if case is not None else None,
                "fingerprint": f.src,
            }
        )
    return out


def _defect_cases_by_finding(
    result: CrawlResult, app_package: str, graph: Optional[InteractionGraph]
) -> List[Tuple[Finding, Optional[TestCase], bool]]:
    """``(finding, its test or None, whether that test is first built here)`` for every
    finding. Two findings of the same kind on the same control of the same screen share one
    test: the repeat carries it with ``first`` False, so :func:`defect_cases` builds it once."""
    if not result.findings:
        return []
    graph = graph if graph is not None else build_graph(result, app_package)
    nav_by_fp = _form_nav_context(result, app_package, graph)

    from framework.crawler.to_codegen import _chrome, _screen_title, _slug

    chrome = _chrome(result, app_package)

    out: List[Tuple[Finding, Optional[TestCase], bool]] = []
    seen: Dict[Tuple[str, str, str], Optional[TestCase]] = {}
    for f in result.findings:
        screen = result.screens.get(f.src)
        steps = _launch_nav_prefix(nav_by_fp, f.src) if screen is not None else None
        if screen is None or steps is None:
            out.append((f, None, False))
            continue
        owned = _owned(screen, app_package)
        tap = selector_for(f.element, owned, screen.platform)
        if tap is None:
            out.append((f, None, False))
            continue
        key = (f.kind, f.src, tap.value)
        if key in seen:
            out.append((f, seen[key], False))
            continue
        seen[key] = None
        where = _screen_title(owned, chrome) or "the screen"
        label = f.element.label or "the control"
        steps.append(Step(ActionType.TAP, selector=tap, description=f"Tap {label}", element=f.element))
        if f.kind == "crash":
            outcome = "crashes the app"
            steps.append(Step(ActionType.ASSERT, assertion=AssertionType.APP_RUNNING, description="The app survived"))
        else:
            error_screen = result.screens.get(f.dst or "")
            error_el = _error_element(error_screen, app_package, f.evidence) if error_screen else None
            if error_screen is None or error_el is None:
                out.append((f, None, False))
                continue
            outcome = "shows an error"
            steps.append(
                Step(
                    ActionType.ASSERT,
                    selector=error_el,
                    assertion=AssertionType.NOT_VISIBLE,
                    description=f"No '{f.evidence}'",
                )
            )
        name = f"defect_{_slug(label) or 'tap'}_on_{_slug(where) or 'screen'}_{'crashes' if f.kind == 'crash' else 'errors'}"
        description = (
            f"Tapping {label} on {where} {outcome}. Seen during the crawl: {f.evidence}. "
            "A defect: this test fails until it is fixed."
        )
        case = TestCase(name=name, steps=steps, description=description)
        seen[key] = case
        out.append((f, case, True))
    return out


def _error_element(screen: CrawlScreen, app_package: str, evidence: str) -> Optional[Selector]:
    """The locator of the element showing ``evidence`` (the generic error text) on ``screen``."""
    owned = _owned(screen, app_package)
    for e in owned:
        if evidence and evidence in f"{e.text} {e.content_desc}".strip():
            return selector_for(e, owned, screen.platform)
    return None


def findings_markdown(result: CrawlResult, app_package: str = "") -> str:
    """A tester-facing list of the defects the crawl ran into (``defects.md``); each one
    also became a ``defect``-marked test in the kit that fails until it is fixed."""
    out = ["# Defects found by the crawl", ""]
    if not result.findings:
        out.append("None: no tap crashed the app or led to a generic error screen.")
        return "\n".join(out) + "\n"
    from framework.crawler.to_codegen import _chrome, _screen_title

    chrome = _chrome(result, app_package)

    for f in result.findings:
        screen = result.screens.get(f.src)
        where = (_screen_title(_owned(screen, app_package), chrome) if screen else "") or "a screen"
        what = "crashes the app" if f.kind == "crash" else "shows an error"
        out.append(f"- 🔴 Tapping **{f.element.label or 'a control'}** on **{where}** {what} — {f.evidence}.")
    out += ["", "Each has a test marked `defect` in the kit: it fails until the bug is fixed."]
    return "\n".join(out) + "\n"

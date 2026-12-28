"""
Crawl artifacts — the tester-facing outputs of a crawl.

Beyond generated tests, a crawl yields a reusable "test kit": a per-screen
element inventory (with the recommended locator for each element), a flow map of
the discovered navigation, and an accessibility report. These are exported as
Markdown (for docs/READMEs) and JSON (for tooling), so a tester can write auto
tests in any language just by reading them.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from framework.crawler.app_crawler import CrawlElement, CrawlResult
from framework.crawler.classify import classify, classify_many
from framework.crawler.graph import _edge_label, build_graph, mermaid_block, screens_text
from framework.crawler.models import GESTURE_KINDS
from framework.crawler.to_codegen import Owned, audit_accessibility, selector_for

if TYPE_CHECKING:
    from framework.crawler.graph import InteractionGraph


def _locator(element: CrawlElement, siblings: List[CrawlElement], platform: str = "android") -> Dict[str, str]:
    sel = selector_for(element, siblings, platform)
    if sel is None:
        return {"strategy": "", "value": ""}
    return {"strategy": sel.strategy.value, "value": sel.value}


def _elements_json(
    elements: List[CrawlElement], app_package: str, platform: str, hidden: Optional[List[CrawlElement]] = None
) -> List[Dict[str, Any]]:
    """One snapshot's app-owned elements as inventory rows. ``parent`` is re-indexed into
    the returned list: the nearest owned ancestor, or -1. ``hidden`` are the snapshot's
    hidden nodes (``CrawlScreen.hidden``): each locator is unique against them too, as in the kit."""

    def ours(e: CrawlElement) -> bool:
        return not app_package or e.package in ("", app_package)

    owned = Owned(e for e in elements if ours(e))
    owned.hidden = [e for e in hidden or [] if ours(e)]
    row_of = {id(e): i for i, e in enumerate(owned)}
    rows = []
    for e in owned:
        parent = e.parent
        while parent >= 0 and id(elements[parent]) not in row_of:
            parent = elements[parent].parent
        etype, econf, esource = classify(e)
        rows.append(
            {
                "name": _row_name(e, owned, platform),
                "class": e.class_name,
                "resource_id": e.resource_id,
                "text": e.text,
                "content_desc": e.content_desc,
                "clickable": e.clickable,
                "scrollable": e.scrollable,
                "enabled": e.enabled,
                "parent": row_of[id(elements[parent])] if parent >= 0 else -1,
                "bounds": list(e.bounds),
                "type": etype,
                "type_confidence": round(econf, 2),
                "type_source": esource,
                "locator": _locator(e, owned, platform),
            }
        )
    return rows


def inventory_json(result: CrawlResult, app_package: str = "") -> Dict[str, Any]:
    """Machine-readable screen/element inventory + flow map.

    Each element row carries ``parent`` / ``scrollable`` / ``enabled`` and each screen its
    ``extra_states``; inventories written before these existed lack them, so a reader
    should default them (-1 / False / True / []). ``name`` is how the inventory names the
    element (:func:`_row_name`)."""
    fps = list(result.screens)
    # One batched model round-trip for every snapshot, extra states included: build_graph
    # only warms the screens' own elements, and a scroll state's rows (unique text) would
    # otherwise each cost a slow one-row prediction.
    classify_many(
        [e for screen in result.screens.values() for e in screen.elements]
        + [e for screen in result.screens.values() for s in screen.extra_states for e in s.elements]
    )
    screens = []
    for index, (fp, screen) in enumerate(result.screens.items(), 1):
        elements = _elements_json(screen.elements, app_package, screen.platform, screen.hidden)
        screens.append(
            {
                "index": index,
                "platform": screen.platform,
                "toolkit": screen.toolkit,
                "fingerprint": fp,
                "element_count": len(elements),
                "elements": elements,
                "extra_states": [
                    {"kind": s.kind, "elements": _elements_json(s.elements, app_package, screen.platform)}
                    for s in screen.extra_states
                ],
            }
        )
    flows: List[Dict[str, Any]] = []
    for transition in result.transitions:
        f, el, t = transition
        if f not in fps or t not in fps:
            continue
        # A gesture (a pager's page turn, a scroll that opened a screen) is no tap on the control it
        # was made on: its flow names it under "swipe".
        how = "swipe" if getattr(transition, "kind", "tap") in GESTURE_KINDS else "tap"
        # Named as the graph names it: on iOS never by its XCUI value (a selected tab's "1").
        flow = {"from": fps.index(f) + 1, how: _edge_label(el, result.screens[f], app_package), "to": fps.index(t) + 1}
        if flow not in flows:  # a tap the crawl recorded twice is one flow
            flows.append(flow)
    return {"app_package": app_package, "screen_count": len(screens), "screens": screens, "flows": flows}


def _row_name(e: CrawlElement, owned: List[CrawlElement], platform: str) -> str:
    """How the inventory names an element: what it shows on Android; on iOS as its page object,
    the graph and the flows name it (``framework_model._label``) — its accessibility label, else
    its identifier, never its XCUI value (a switch's "0", the bell's badge "3") —, else its type."""
    if platform == "ios":
        from framework.codegen.framework_model import _label  # lazy: framework_model <- to_codegen

        return _label(e, "ios", owned) or e.class_name
    return e.text or e.content_desc or e.resource_id or e.class_name


def inventory_markdown(result: CrawlResult, app_package: str = "", graph: Optional["InteractionGraph"] = None) -> str:
    """Human-readable element inventory (per screen) + flow map + a11y summary.

    ``graph`` may be a pre-built interaction graph for this same crawl; reused when
    given instead of rebuilt (deterministic, so the report is identical)."""
    data = inventory_json(result, app_package)
    graph = graph if graph is not None else build_graph(result, app_package)
    # Screens by the names their page objects and the other reports use (node id == index).
    name = {n.id: n.name or f"Screen {n.id}" for n in graph.nodes}
    out: List[str] = [f"# Screen inventory — `{app_package or 'app'}`", ""]
    out.append(f"{screens_text(graph)} discovered by autonomous crawl, each recorded state below on its own.\n")
    # The column says what the app reports, not what a test does: coverage.md says that.
    out.append("_Tappable ✓: the app reports the element as tappable — not that a test uses it (see `coverage.md`)._\n")

    for screen in data["screens"]:
        title = name.get(screen["index"]) or f"Screen {screen['index']}"
        out.append(f"## {title} · {screen['toolkit']} · {screen['platform']}")
        out.append(f"_{screen['element_count']} element(s) · fingerprint `{screen['fingerprint'][:12]}`_\n")
        out.append("| Element | Type | Locator | Tappable |")
        out.append("|---|---|---|---|")
        for e in screen["elements"]:
            label = e["name"]
            loc = f"`{e['locator']['strategy']}={e['locator']['value']}`" if e["locator"]["value"] else "—"
            out.append(f"| {label[:40]} | {e['type']} | {loc} | {'✓' if e['clickable'] else ''} |")
        out.append("")

    if data["flows"]:
        out.append("## Discovered flows")
        out.append("| From | Tap / swipe | To |")
        out.append("|---|---|---|")
        for f in data["flows"]:
            action = f["tap"][:30] if "tap" in f else f"swipe on {f['swipe'][:30]}"
            out.append(f"| {name.get(f['from'], f['from'])} | {action} | {name.get(f['to'], f['to'])} |")
        out.append("")

    if graph.nodes:
        m = graph.metrics()
        out.append("## Interaction graph")
        by_swipe = f" · {m['reached_by_swipe']} reached only by a swipe" if m["reached_by_swipe"] else ""
        out.append(
            f"_{screens_text(graph)} · {m['transitions']} transitions · max depth {m['max_depth']} by taps · "
            f"{m['cycles']} cycle(s) · {m['dead_ends']} dead-end(s) · {m['unreachable']} with no recorded path"
            f"{by_swipe}_\n"
        )
        if graph.reported_dead_ends():
            # The dead ends invariants.md reports: the crawl tried Back there and knows no other way out.
            out.append(
                f"- **Dead-ends** (no way forward, and Back did not lead back: the crawl tried it): "
                f"{', '.join(name[i] for i in graph.reported_dead_ends())}"
            )
        if graph.no_recorded_path():
            # Mapped, so reached: what is missing is the path from the entry in the crawl's record.
            out.append(f"- **No recorded path from the entry**: {', '.join(name[i] for i in graph.no_recorded_path())}")
        if graph.swipe_reached:
            out.append(
                "- **Reached only by a swipe** (see *Discovered flows*; the graph holds taps only): "
                f"{', '.join(name[i] for i in sorted(graph.swipe_reached))}"
            )
        out.append("")
        out.append(mermaid_block(graph))
        out.append("")

    findings = audit_accessibility(result, app_package)
    out.append("## Accessibility")
    if findings:
        out.append(f"{len(findings)} clickable element(s) without an accessible label:\n")
        for f in findings:
            out.append(f"- {name.get(f.screen_index) or f'Screen {f.screen_index}'}: `{f.class_name}` at {f.bounds}")
    else:
        out.append("No accessibility issues found (all interactive elements are labelled).")
    out.append("")
    return "\n".join(out)


def inventory_json_str(result: CrawlResult, app_package: str = "") -> str:
    return json.dumps(inventory_json(result, app_package), indent=2)

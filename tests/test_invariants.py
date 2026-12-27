"""Structural invariants read off the interaction graph: unreachable screens,
dead-ends, and screens with no path back to the entry."""

from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.graph import build_graph
from framework.crawler.invariants import check_invariants, invariants_markdown


def _screen(fp, els):
    return CrawlScreen(fp, els, platform="android")


def _btn(label, rid):
    return CrawlElement(
        resource_id=rid,
        text=label,
        content_desc="",
        class_name="android.widget.Button",
        clickable=True,
        bounds=(0, 0, 100, 50),
        package="com.x",
    )


def _graph(screens, transitions):
    res = CrawlResult(screens=screens)
    res.transitions = transitions
    return build_graph(res, "com.x")


def test_clean_app_has_no_violations():
    # A -> B -> A : reachable, no dead-ends, can return.
    a, b = _screen("A", [_btn("Go", "id/go")]), _screen("B", [_btn("Back", "id/back")])
    g = _graph({"A": a, "B": b}, [("A", _btn("Go", "id/go"), "B"), ("B", _btn("Back", "id/back"), "A")])
    assert check_invariants(g) == []
    assert "No structural issues" in invariants_markdown(g)


def test_dead_end_and_no_return_flagged():
    # A -> B (B is a one-way dead-end: no way forward, and Back did not leave it).
    a, b = _screen("A", [_btn("Go", "id/go")]), _screen("B", [_btn("Nothing", "id/x")])
    g = _graph({"A": a, "B": b}, [("A", _btn("Go", "id/go"), "B")])
    names = {v.name for v in check_invariants(g, back_failed=["B"])}
    assert "dead_ends" in names
    assert "no_return_path" in names


def test_no_way_out_the_crawl_used_is_not_a_trap_until_it_checked():
    # The same B, with no evidence that Back fails there: listed as not verified, with why.
    a, b = _screen("A", [_btn("Go", "id/go")]), _screen("B", [_btn("Nothing", "id/x")])
    g = _graph({"A": a, "B": b}, [("A", _btn("Go", "id/go"), "B")])
    [v] = check_invariants(g)
    assert (v.name, v.severity, v.screens) == ("navigation_not_verified", "info", [2])
    assert "the crawl never saw Back fail there" in v.message
    # Back failed, but the crawl lost its way back to B (controls left there): still not a trap.
    [v] = check_invariants(g, back_failed=["B"], unverified={"B": "the crawl lost its way back to it"})
    assert v.name == "navigation_not_verified" and "the crawl lost its way back to it" in v.message
    md = invariants_markdown(g)
    assert "trap the user" not in md and "no way back to the entry" not in md and "navigation_not_verified" in md


def test_unreachable_screen_flagged():
    # C is recorded but no transition reaches it.
    a, b, c = (
        _screen("A", [_btn("Go", "id/go")]),
        _screen("B", [_btn("Back", "id/back")]),
        _screen("C", [_btn("x", "id/c")]),
    )
    g = _graph(
        {"A": a, "B": b, "C": c},
        [("A", _btn("Go", "id/go"), "B"), ("B", _btn("Back", "id/back"), "A")],
    )
    unreachable = next(v for v in check_invariants(g) if v.name == "unreachable_screens")
    assert 3 in unreachable.screens  # screen C (index 3)
    assert unreachable.severity == "error"


def test_no_return_matches_brute_force_forward_reachability():
    """The single reverse-BFS must flag exactly the screens a naive per-node
    forward reachability check would. Graph: A<->B (can return), A->C->D (C, D
    cannot get back to A)."""
    screens = {fp: _screen(fp, [_btn(fp, f"id/{fp}")]) for fp in ("A", "B", "C", "D")}
    transitions = [
        ("A", _btn("A", "id/A"), "B"),
        ("B", _btn("B", "id/B"), "A"),  # A<->B
        ("A", _btn("A", "id/A"), "C"),
        ("C", _btn("C", "id/C"), "D"),  # C->D, no way back
    ]
    g = _graph(screens, transitions)

    # Brute-force oracle: from each node, forward-BFS and see if it reaches entry.
    adj = {}
    for e in g.edges:
        adj.setdefault(e.src, []).append(e.dst)

    def reaches(src, dst):
        seen, stack = {src}, [src]
        while stack:
            cur = stack.pop()
            if cur == dst:
                return True
            for nxt in adj.get(cur, []):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return dst in seen

    expected = {n.id for n in g.nodes if n.depth >= 0 and not n.is_entry and not reaches(n.id, g.entry)}
    # Back failed everywhere, so every screen the reverse-BFS finds is claimed, not just listed.
    no_return = next((v for v in check_invariants(g, back_failed=list(screens)) if v.name == "no_return_path"), None)
    got = set(no_return.screens) if no_return else set()
    assert got == expected
    # Sanity: C and D are the no-return screens (ids 3 and 4), A and B are not.
    id_of = {n.fingerprint: n.id for n in g.nodes}
    assert got == {id_of["C"], id_of["D"]}


def test_pipeline_writes_invariants(tmp_path, monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")
    from framework.crawler.pipeline import build_kit

    a, b = _screen("A", [_btn("Go", "id/go")]), _screen("B", [_btn("Nothing", "id/x")])
    res = CrawlResult(screens={"A": a, "B": b})
    res.transitions = [("A", _btn("Go", "id/go"), "B")]
    res.back_failed = ["B"]  # the crawl pressed Back on B and stayed there
    summary = build_kit(res, {"package": "com.x", "targets": ["python_pytest"], "output": str(tmp_path)})
    assert (tmp_path / "invariants.md").exists()
    assert summary["invariants"] >= 1  # dead-end B is flagged

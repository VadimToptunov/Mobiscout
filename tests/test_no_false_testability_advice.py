"""The kit gives no advice its own evidence contradicts (testability advisor TA-1).

Each test pins one false statement a real kit printed:

(a) "give the screen an accessibility id" for a screen that already has its own ``*.root`` id —
    the gap is Mobiscout's screen grouping, not a missing hook in the app;
(b) "no path back" / "trap the user" for a leaf the crawl left by Back, and for a sheet it
    could only close with its Cancel control (``returns_by_dismiss``);
(c) "0/0 (0%)" coverage lines for a crawl with nothing to measure;
(d) "No browsable deeplinks were declared" when the app's manifest was never read;
(e) the flat pytest header telling a Compose app whose controls all carry ids to add them.
"""

import plistlib

import pytest

from framework.codegen import get_emitter
from framework.codegen.framework_model import build_framework_model
from framework.codegen.ir import TestModel
from framework.crawler import deeplinks as dl
from framework.crawler.app_crawler import AppCrawler, CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.coverage_report import CoverageReport, ScreenCoverage, build_coverage
from framework.crawler.graph import build_graph
from framework.crawler.invariants import check_invariants, invariants_markdown
from framework.crawler.models import Transition
from framework.crawler.parse import parse_screen
from framework.crawler.pipeline import build_kit
from framework.crawler.to_codegen import build_test_model

PKG = "com.x"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(text="", rid="", clk=False, bounds=(0, 200, 1080, 300), cls="android.widget.TextView"):
    return CrawlElement(
        resource_id=rid, text=text, content_desc="", class_name=cls, clickable=clk, bounds=bounds, package=PKG
    )


def _tap(rid, text="", bounds=(0, 1000, 1080, 1100)):
    return _el(text=text, rid=rid, clk=True, bounds=bounds, cls="android.widget.Button")


def _result(*screens, taps=(), toolkit="native"):
    result = CrawlResult()
    for fp, elements in screens:
        result.screens[fp] = CrawlScreen(fp, elements, toolkit=toolkit)
    for src, element, dst in taps:
        result.transitions.append(Transition(src, element, dst))
    return result


# ---- (a) the skip reason does not ask for an id the screen already has ----------------------


def _twin_transactions(root: bool) -> CrawlResult:
    """Two taps open the same-looking Transactions screen under two fingerprints (ChaosBank's
    fp 3/4/6): nothing on it is unique among the pages, so no tap can prove its arrival."""
    root_el = [_el(rid="transactions.root", bounds=(0, 0, 1080, 2220), cls="android.widget.ScrollView")]
    body = (root_el if root else []) + [_el("Transactions", bounds=(55, 160, 600, 240)), _tap("tx.search")]
    see_all, card = _tap("home.seeAll", "See all"), _tap("home.card", "Card", (0, 1200, 1080, 1300))
    bell = _tap("home.bell", "Bell", (0, 1400, 1080, 1500))
    home = [_el("Home", bounds=(55, 121, 561, 219)), see_all, card, bell]
    notifications = [_el("Notifications", bounds=(55, 160, 600, 240)), _tap("notif.row")]
    return _result(
        ("home", home),
        ("tx1", list(body)),
        ("tx2", [*body, _el("4 transactions", bounds=(55, 300, 600, 340))]),
        ("notifications", notifications),
        taps=[("home", see_all, "tx1"), ("home", card, "tx2"), ("home", bell, "notifications")],
    )


def _arrival_skips(result):
    fm = build_framework_model(result, build_test_model(result, PKG), PKG)
    return [s.skip for s in fm.skipped if "_opens_" in s.name]


def test_a_screen_with_its_own_root_id_is_a_mobiscout_limitation_not_missing_app_advice():
    skips = _arrival_skips(_twin_transactions(root=True))
    assert skips, "the twin screens must leave an arrival unprovable"
    for reason in skips:
        assert "accessibility id" not in reason, reason
        assert "`transactions.root`" in reason and "Mobiscout limitation" in reason, reason


def test_a_screen_without_any_id_still_gets_the_add_an_id_advice():
    skips = _arrival_skips(_twin_transactions(root=False))
    assert skips and all("give the screen an accessibility id" in r for r in skips), skips


# ---- (b) ways back the crawl saw count -------------------------------------------------------


def _home_and_leaf():
    go = _tap("home.go", "Go")
    return _result(("home", [_el("Home"), go]), ("leaf", [_el("Notifications")]), taps=[("home", go, "leaf")])


def test_a_leaf_left_by_back_is_neither_a_trap_nor_one_way():
    result = _home_and_leaf()
    graph = build_graph(result, PKG)
    assert {v.name for v in check_invariants(graph)} == {"dead_ends", "no_return_path"}  # nothing seen: flagged
    result.back_returns.append(("leaf", "home"))
    assert check_invariants(graph, result.back_returns) == []
    md = invariants_markdown(graph, result.back_returns)
    assert "Checked:" in md and "no path back" not in md and "trap" not in md


def test_a_sheet_closed_by_its_cancel_control_has_a_way_back():
    result = _home_and_leaf()
    result.returns_by_dismiss.append(("leaf", "home"))
    graph = build_graph(result, PKG)
    assert check_invariants(graph, result.returns_by_dismiss) == []


def test_a_sheet_child_returns_through_its_cancel_edge_once_the_parent_has_a_way_back():
    # ChaosBank iOS: Home -> Notifications (Back) -> Exchange sheet, closed by its Cancel tap.
    bell, row, cancel = _tap("home.bell", "Bell"), _tap("notif.row", "Row"), _tap("Cancel", "Cancel")
    result = _result(
        ("home", [_el("Home"), bell]),
        ("notifications", [_el("Notifications"), row]),
        ("exchange", [_el("Exchange"), cancel]),
        taps=[
            ("home", bell, "notifications"),
            ("notifications", row, "exchange"),
            ("exchange", cancel, "notifications"),
        ],
    )
    graph = build_graph(result, PKG)
    flagged = next(v for v in check_invariants(graph) if v.name == "no_return_path")
    assert len(flagged.screens) == 2  # today's false finding: both screens
    assert check_invariants(graph, [("notifications", "home")]) == []


def test_build_kit_counts_back_and_dismiss_returns_in_invariants_md(tmp_path):
    result = _home_and_leaf()
    result.returns_by_dismiss.append(("leaf", "home"))
    summary = build_kit(result, {"package": PKG, "output": str(tmp_path), "targets": ["python_pytest"]})
    assert summary["invariants"] == 0
    assert "No structural issues" in (tmp_path / "invariants.md").read_text(encoding="utf-8")


def test_no_screens_is_not_checked_rather_than_clean():
    md = invariants_markdown(build_graph(CrawlResult(), PKG))
    assert "Not checked" in md and "No structural issues" not in md


_PARENT = '<hierarchy><node class="android.widget.Button" text="Open" package="com.x" clickable="true" bounds="[0,0][100,50]"/></hierarchy>'
_SHEET = (
    '<hierarchy><node class="android.widget.TextView" text="Sheet" package="com.x" clickable="false" '
    'bounds="[0,0][300,40]"/><node class="android.widget.Button" text="Cancel" package="com.x" '
    'clickable="true" bounds="[0,300][300,340]"/></hierarchy>'
)


class _SheetApp:
    """A parent whose "Open" shows a sheet. ``back_works``: Back closes it; otherwise only its
    Cancel control does (an iOS sheet an edge-swipe leaves open)."""

    def __init__(self, back_works):
        self.cur, self.back_works = "parent", back_works

    def page_source(self):
        return _PARENT if self.cur == "parent" else _SHEET

    def current_package(self):
        return PKG

    def tap(self, x, y):
        if self.cur == "parent" and y <= 50:
            self.cur = "sheet"
        elif self.cur == "sheet" and 300 <= y <= 340:
            self.cur = "parent"

    def back(self):
        if self.back_works:
            self.cur = "parent"

    def type_text(self, _text):
        pass

    def launch(self, *_a, **_k):
        pass

    def screen_size(self):
        return (400, 800)

    def swipe(self, *_a, **_k):
        pass


@pytest.mark.parametrize("back_works", [True, False])
def test_the_crawler_records_how_it_got_back(back_works):
    # The crawler's own return sequence: _go_back to the parent, then _note_back.
    app = _SheetApp(back_works)
    app.cur = "sheet"
    crawler, result = AppCrawler(app, PKG), CrawlResult()
    sheet, parent = parse_screen(_SHEET).fingerprint, parse_screen(_PARENT).fingerprint
    returned = crawler._go_back(parent)
    crawler._note_back(result, sheet, parent, returned)
    assert returned and app.cur == "parent"
    expected = ([(sheet, parent)], []) if back_works else ([], [(sheet, parent)])
    assert (result.back_returns, result.returns_by_dismiss) == expected


def test_a_failed_return_is_not_recorded():
    app = _SheetApp(back_works=False)
    app.cur = "sheet"
    crawler, result = AppCrawler(app, PKG), CrawlResult()
    crawler._note_back(result, parse_screen(_SHEET).fingerprint, parse_screen(_PARENT).fingerprint, False)
    assert result.back_returns == [] and result.returns_by_dismiss == []


# ---- (c) nothing to measure is not 0% --------------------------------------------------------


def _no_controls():
    return CoverageReport(
        screens=[ScreenCoverage(screen_id=1, fingerprint="a", depth=0, elements=0, interactive=0, covered_elements=0)]
    )


def test_coverage_with_no_interactive_element_says_nothing_to_measure():
    md = _no_controls().to_markdown("com.x")
    lines = [ln for ln in md.splitlines() if ln.startswith(("- Interactive elements:", "- Targetable elements:"))]
    assert lines == [
        "- Interactive elements: nothing to measure: the crawl found no interactive element of the app",
        "- Targetable elements: nothing to measure: the crawl found no interactive element of the app",
    ]


def test_coverage_with_no_screen_says_nothing_to_measure():
    md = CoverageReport().to_markdown("com.x")
    assert "0/0" not in md and "nothing to measure: the crawl reached no screen" in md


def test_coverage_with_elements_keeps_its_numbers():
    result = _home_and_leaf()
    model = build_test_model(result, PKG)
    md = build_coverage(result, build_graph(result, PKG), model).to_markdown("com.x")
    assert "nothing to measure" not in md and "Interactive elements: **" in md


def test_cli_coverage_lines_say_nothing_to_measure(tmp_path):
    from framework.cli.crawl_service import _write_coverage

    result = _result(("a", [_el("Empty")]))
    lines, _ = _write_coverage(tmp_path, PKG, result, build_graph(result, PKG), build_test_model(result, PKG))
    assert not any("0/0" in ln or "0%" in ln for ln in lines), lines
    assert "nothing to measure" in lines[0]


# ---- (d) an unread manifest is "not checked" -------------------------------------------------


def test_android_without_a_manifest_is_not_checked():
    uris, read = dl.extract_deeplinks_checked({"platform": "android", "package": PKG})
    assert (uris, read) == ([], False)
    md = dl.deeplinks_markdown(uris, PKG, read, "android")
    assert "Not checked" in md and "AndroidManifest.xml" in md and "No browsable" not in md


def test_android_manifest_read_with_no_deeplinks_says_none_declared(tmp_path):
    manifest = tmp_path / "AndroidManifest.xml"
    manifest.write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application><activity>'
        '<intent-filter><action android:name="android.intent.action.MAIN"/></intent-filter>'
        "</activity></application></manifest>",
        encoding="utf-8",
    )
    uris, read = dl.extract_deeplinks_checked({"platform": "android", "android_manifest": str(manifest)})
    assert (uris, read) == ([], True)
    assert "No browsable deeplinks were declared" in dl.deeplinks_markdown(uris, PKG, read, "android")


def test_ios_plist_read_with_no_scheme_says_none_declared(tmp_path):
    plist = tmp_path / "Info.plist"
    plist.write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.x"}))
    uris, read = dl.extract_deeplinks_checked({"platform": "ios", "ios_plist": str(plist)})
    assert (uris, read) == ([], True)
    assert "No browsable deeplinks were declared" in dl.deeplinks_markdown(uris, PKG, read, "ios")


def test_ios_plist_unread_is_not_checked():
    uris, read = dl.extract_deeplinks_checked({"platform": "ios", "package": PKG})
    assert not read
    assert "Info.plist was not read" in dl.deeplinks_markdown(uris, PKG, read, "ios")


def test_given_deeplinks_with_an_unread_manifest_are_listed_and_flagged():
    uris, read = dl.extract_deeplinks_checked({"platform": "android", "deeplinks": ["myapp://home"]})
    md = dl.deeplinks_markdown(uris, PKG, read, "android")
    assert "`myapp://home`" in md and "Not checked" in md


def test_build_kit_writes_not_checked_without_a_source(tmp_path):
    build_kit(_home_and_leaf(), {"package": PKG, "output": str(tmp_path), "targets": ["python_pytest"]})
    md = (tmp_path / "deeplinks.md").read_text(encoding="utf-8")
    assert "Not checked" in md and "No browsable" not in md


# ---- (e) the flat header leaves a tagged Compose app alone -----------------------------------


def _compose(tagged: bool):
    rid = (lambda i: f"home.button{i}") if tagged else (lambda i: "")
    buttons = [
        _el(text=f"Button {i}", rid=rid(i), clk=True, bounds=(0, i * 100, 1080, i * 100 + 90), cls="android.view.View")
        for i in range(4)
    ]
    return _result(("home", [_el("Home", bounds=(0, 900, 500, 990)), *buttons]), toolkit="compose")


def _flat_header(result):
    model = build_test_model(result, PKG)
    src = "\n".join(get_emitter("python_pytest").emit(model).values())
    compile(src, "test_crawl_flow.py", "exec")  # the header is still a valid module docstring
    return model, src.split('"""')[1]


def test_a_fully_tagged_compose_app_is_not_told_to_add_tags():
    model, header = _flat_header(_compose(tagged=True))
    assert model.toolkit == "compose" and model.stable_ids
    assert "UI toolkit: Jetpack Compose." in header
    assert "testTagsAsResourceId" not in header and "Locate by text" not in header


def test_an_untagged_compose_app_still_gets_the_tag_advice():
    model, header = _flat_header(_compose(tagged=False))
    assert not model.stable_ids
    assert "testTagsAsResourceId" in header


def test_stable_ids_survives_the_ir_round_trip():
    model = build_test_model(_compose(tagged=True), PKG)
    assert TestModel.from_dict(model.to_dict()).stable_ids is True

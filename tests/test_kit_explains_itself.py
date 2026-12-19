"""The kit explains itself: why the crawl stopped (stop_reason), every defect with the test that
reproduces it (defects.json), and a README with what was found and how to run each target — in
the kit and in the summary the IDE reads (readme / primary_test / defects / defects_file)."""

import json
import threading

import pytest

from framework.crawler.app_crawler import AppCrawler
from framework.crawler.errors import CrawlerDriverError
from framework.crawler.models import STOP_REASONS, CrawlResult
from tests.test_crawl_findings import APP, CrashyDriver


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


class _DeadDevice(CrashyDriver):
    """The device stops answering at the first tap."""

    def tap(self, x, y):
        raise CrawlerDriverError("adb: device offline")


# ---- stop_reason: set where the crawl actually stopped -------------------------------------


@pytest.mark.parametrize(
    "driver, kwargs, reason",
    [
        (CrashyDriver, {"max_steps": 40}, "explored"),
        (CrashyDriver, {"max_steps": 1}, "step_budget"),
        (CrashyDriver, {"max_steps": 40, "max_seconds": 1e-9}, "time_budget"),
        (CrashyDriver, {"max_steps": 40, "max_novelty_gap": 1}, "novelty_plateau"),
        (CrashyDriver, {"max_steps": 40, "should_stop": lambda: True}, "cancelled"),
        (_DeadDevice, {"max_steps": 40}, "device_error"),
    ],
)
def test_the_crawl_records_why_it_stopped(driver, kwargs, reason):
    result = AppCrawler(driver(), APP, **kwargs).crawl()
    assert result.stop_reason == reason
    assert reason in STOP_REASONS


def test_a_seed_crawl_cut_short_makes_the_whole_crawl_part_explored():
    from framework.crawler.pipeline import _merge_results

    main, seed = CrawlResult(stop_reason="explored"), CrawlResult(stop_reason="step_budget")
    assert _merge_results(main, seed).stop_reason == "step_budget"
    # ...but a seed that finished does not hide the main crawl's own budget stop.
    assert _merge_results(CrawlResult(stop_reason="time_budget"), CrawlResult(stop_reason="explored")).stop_reason == (
        "time_budget"
    )


def test_a_cancel_between_deeplink_seeds_reads_as_cancelled():
    from framework.crawler.pipeline import _seed_deeplinks

    class _Opener(CrashyDriver):
        def open_url(self, uri, package=None):
            raise AssertionError("a cancelled crawl must not open another seed")

    cancel = threading.Event()
    cancel.set()
    result = CrawlResult(stop_reason="explored")
    config = {"package": APP, "platform": "none", "deeplinks": ["shop://orders"]}
    result = _seed_deeplinks(config, _Opener(), result, [], cancel)
    assert result.stop_reason == "cancelled"
    assert result.ended_early  # partial, so the IDE reports it as such


# ---- the summary and the kit --------------------------------------------------------------


def _run(tmp_path, **config):
    from framework.crawler.pipeline import run_kit

    return run_kit({"package": APP, "output": str(tmp_path), "max_steps": 40, **config}, driver=CrashyDriver())


def test_the_summary_points_at_the_readme_the_first_test_and_each_defects_test(tmp_path):
    summary = _run(tmp_path)

    assert summary["stop_reason"] == "explored"
    readme = tmp_path / "README.md"
    assert summary["readme"] == str(readme.absolute()) and readme.exists()
    assert summary["primary_test"] == str((tmp_path / "python_pytest" / "tests" / "test_shop.py").absolute())

    assert summary["defects_file"] == str((tmp_path / "defects.json").absolute())
    by_control = {d["control"]: d for d in summary["defects"]}
    assert set(by_control) == {"Refresh", "Orders"}
    crash = by_control["Refresh"]
    assert (crash["kind"], crash["screen"]) == ("crash", "Shop")
    # The test file is absolute in the summary and really holds that defect's test.
    source = open(crash["test_file"], encoding="utf-8").read()
    assert f"def test_{crash['test_name']}(" in source
    assert "@pytest.mark.defect\ndef test_" + crash["test_name"] in source
    assert by_control["Orders"]["evidence"] == "Something went wrong"

    # On disk the same records, kit-relative — a kit moves with its links intact.
    on_disk = json.loads((tmp_path / "defects.json").read_text(encoding="utf-8"))
    assert [d["test_file"] for d in on_disk] == [
        "python_pytest/tests/test_shop.py",
        "python_pytest/tests/test_orders.py",
    ]


def test_the_readme_says_what_was_found_and_how_to_run_with_and_without_defects(tmp_path):
    _run(tmp_path, targets=["python_pytest", "java_testng"])
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")

    assert "The crawl explored everything it could reach (2 screens)." in readme
    assert "**2** defect(s)" in readme
    assert "Tapping **Refresh** on **Shop** crashes the app" in readme
    assert "[`python_pytest/tests/test_shop.py`](python_pytest/tests/test_shop.py)" in readme
    # Exact commands, defects separable — the first run is not red by design any more.
    assert 'cd python_pytest\npip install -r requirements.txt\npytest -m "not defect"' in readme
    assert "pytest -m defect " in readme
    # A runner that can't filter by tag from the command line says where to do it instead.
    assert '<exclude name="defect"/>' in readme
    assert "MOBISCOUT_APPIUM_SERVER" in readme and "ANDROID_HOME" in readme and "ANDROID_SDK_ROOT" in readme
    assert "```mermaid\nflowchart TD" in readme
    assert "[`coverage.md`](coverage.md)" in readme


def test_the_kit_docs_are_deterministic(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    _run(first)
    _run(second)
    for name in ("README.md", "defects.json"):
        assert (first / name).read_bytes() == (second / name).read_bytes(), name


def test_a_budget_stop_is_said_where_the_numbers_are_read(tmp_path):
    summary = _run(tmp_path, max_steps=1)
    assert summary["stop_reason"] == "step_budget"
    for name in ("README.md", "coverage.md"):
        text = (tmp_path / name).read_text(encoding="utf-8")
        assert "stopped at its step budget" in text and "likely unexplored" in text, name
    coverage = (tmp_path / "coverage.md").read_text(encoding="utf-8")
    assert coverage.index("step budget") < coverage.index("- Screens:"), "at the top, before the numbers"
    assert json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))["stop_reason"] == "step_budget"


def test_a_result_no_crawl_produced_has_no_stop_reason(tmp_path):
    from framework.crawler.pipeline import build_kit

    summary = build_kit(CrawlResult(), {"package": APP, "output": str(tmp_path)})
    assert "stop_reason" not in summary  # the IDE falls back to today's wording
    assert summary["defects"] == []
    assert json.loads((tmp_path / "defects.json").read_text(encoding="utf-8")) == []
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "The crawl " not in readme and "**No defects**" in readme


def test_a_single_crash_log_is_attached_to_the_crash_defect(tmp_path, monkeypatch):
    from framework.crawler import pipeline

    monkeypatch.setattr(pipeline, "_collect_crashes", lambda config, since: [("app-crash.txt", b"FATAL EXCEPTION")])
    summary = _run(tmp_path)
    by_kind = {d["kind"]: d for d in summary["defects"]}
    assert by_kind["crash"]["crash_file"] == str((tmp_path / "crashes" / "app-crash.txt").absolute())
    assert "crash_file" not in by_kind["error_screen"]
    on_disk = {d["kind"]: d for d in json.loads((tmp_path / "defects.json").read_text(encoding="utf-8"))}
    assert on_disk["crash"]["crash_file"] == "crashes/app-crash.txt"
    assert on_disk["crash"]["test_file"] == "python_pytest/tests/test_shop.py"


def test_several_crash_logs_are_not_guessed_at(tmp_path, monkeypatch):
    from framework.crawler import pipeline

    crashes = [("a.ips", b"1"), ("b.ips", b"2")]
    monkeypatch.setattr(pipeline, "_collect_crashes", lambda config, since: crashes)
    summary = _run(tmp_path)
    assert not any("crash_file" in d for d in summary["defects"])


def test_the_cli_kit_explains_itself_too(tmp_path):
    from framework.cli.crawl_service import write_kit

    result = AppCrawler(CrashyDriver(), APP, max_steps=40).crawl()
    write_kit(
        result=result,
        output=str(tmp_path),
        package=APP,
        targets="python_pytest",
        style="pom",
        scaffold=False,
        server="http://localhost:4723",
        app_activity=None,
        launch_args=(),
    )
    assert 'pytest -m "not defect"' in (tmp_path / "README.md").read_text(encoding="utf-8")
    records = json.loads((tmp_path / "defects.json").read_text(encoding="utf-8"))
    assert {d["test_file"] for d in records} == {
        "python_pytest/tests/test_shop.py",
        "python_pytest/tests/test_orders.py",
    }


def test_a_scaffolded_projects_readme_is_kept_inside_the_kit_readme(tmp_path):
    _run(tmp_path, style="flat", scaffold=True)
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert readme.startswith("# Test kit")
    assert "### Project shell" in readme and "pip install -r requirements.txt" in readme


def test_graph_mmd_is_mermaid_source_not_markdown(tmp_path):
    _run(tmp_path)
    assert (tmp_path / "graph.mmd").read_text(encoding="utf-8").startswith("flowchart TD")


def test_a_cross_platform_kit_carries_the_same_keys_per_platform_and_overall(tmp_path):
    from framework.crawler.pipeline import build_cross_platform_kit
    from tests.test_cross_platform_kit import _results

    results = _results()
    results["android"][0].stop_reason = "step_budget"
    summary = build_cross_platform_kit(results, str(tmp_path), ["python_pytest"])
    for platform, report in summary["platforms"].items():
        assert report["readme"] == str((tmp_path / "platforms" / platform / "README.md").absolute())
        assert report["defects_file"] == str((tmp_path / "platforms" / platform / "defects.json").absolute())
    assert summary["platforms"]["android"]["stop_reason"] == "step_budget"
    assert summary["readme"] == str((tmp_path / "README.md").absolute())
    assert summary["primary_test"] and summary["primary_test"].startswith(str((tmp_path / "python_pytest").absolute()))
    assert summary["defects"] == [] and (tmp_path / "defects.json").exists()
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "MOBISCOUT_PLATFORM" in readme and "stopped at its step budget" in readme
    assert "platforms/ios/README.md" in readme


def test_a_test_is_found_by_its_name_or_its_title_whatever_the_language_did_to_it():
    from types import SimpleNamespace

    from framework.crawler.kit_readme import locate_test

    kotlin = SimpleNamespace(
        name="defect_sandbox_on_home_crashes", title="Tapping sandbox · 1.0 on Home crashes the app"
    )
    files = {"Page.kt": "fun tapSandbox()", "HomeTest.kt": "fun `Tapping sandbox · 1 0 on Home crashes the app`()"}
    assert locate_test(files, kotlin) == "HomeTest.kt"
    # A renamed duplicate (x_2) or a longer title (... Home2) is another test.
    assert locate_test({"a.py": "def test_x_2(", "b.py": "def test_x("}, SimpleNamespace(name="x", title="")) == "b.py"
    nav = SimpleNamespace(name="nav", title="On Home, tapping Bell opens Home")
    assert locate_test(
        {"a.js": "it('On Home, tapping Bell opens Home2'", "b.js": "it('On Home, tapping Bell opens Home'"}, nav
    ) == ("b.js")

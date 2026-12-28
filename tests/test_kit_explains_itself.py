"""The kit explains itself: why the crawl stopped (stop_reason), every defect with the test that
reproduces it (defects.json), and a README with what was found and how to run each target — in
the kit and in the summary the IDE reads (readme / primary_test / defects / defects_file)."""

import json
import threading

import pytest

from framework.crawler.app_crawler import AppCrawler
from framework.crawler.errors import CrawlerDriverError
from framework.crawler.models import STOP_REASONS, CrawlResult
from tests.test_crawl_findings import APP, LAUNCHER, LAUNCHER_SCREEN, CrashyDriver, _node, _screen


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
        # Terms hands off to the browser: the ledger says so (NIA-12), so not plain "explored".
        (CrashyDriver, {"max_steps": 40}, "explored_with_gaps"),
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


def test_a_seed_crawls_own_budget_does_not_become_the_crawls_stop_reason():
    from framework.crawler.pipeline import _merge_results

    # The seed budget is seed_max_steps / seed_max_seconds: "raise max_steps" would be wrong advice.
    for budget in ("step_budget", "time_budget", "novelty_plateau"):
        merged = _merge_results(CrawlResult(stop_reason="explored"), CrawlResult(stop_reason=budget))
        assert merged.stop_reason == "explored", budget
    # ...and a seed that finished does not hide the main crawl's own budget stop.
    assert _merge_results(CrawlResult(stop_reason="time_budget"), CrawlResult(stop_reason="explored")).stop_reason == (
        "time_budget"
    )


@pytest.mark.parametrize(
    "main, seed, reason, ended_early",
    [
        ("step_budget", "cancelled", "cancelled", "cancelled by the user after 3 screen(s)"),
        ("novelty_plateau", "device_error", "device_error", "device error after 2 screen(s): adb offline"),
        ("explored", "device_error", "device_error", "device error after 2 screen(s): adb offline"),
        ("device_error", "cancelled", "cancelled", "cancelled by the user after 3 screen(s)"),
        ("cancelled", "device_error", "cancelled", "main"),
    ],
)
def test_a_seed_stopped_by_a_cancel_or_device_error_tells_one_story(main, seed, reason, ended_early):
    """cancelled > device_error > a budget > explored; stop_reason and ended_early always agree."""
    from framework.crawler.pipeline import _merge_results

    seed_note = {
        "cancelled": "cancelled by the user after 3 screen(s)",
        "device_error": "device error after 2 screen(s): adb offline",
    }[seed]
    into = CrawlResult(stop_reason=main, ended_early="main" if main in ("cancelled", "device_error") else None)
    merged = _merge_results(into, CrawlResult(stop_reason=seed, ended_early=seed_note))
    assert (merged.stop_reason, merged.ended_early) == (reason, ended_early)


def test_a_crawl_that_never_reached_the_app_does_not_say_it_explored_it():
    class _Elsewhere(CrashyDriver):
        def current_package(self):
            return LAUNCHER

        def page_source(self):
            return LAUNCHER_SCREEN

    result = AppCrawler(_Elsewhere(), APP, max_steps=40).crawl()
    assert not result.screens
    assert result.stop_reason == "device_error"
    assert "never came to the foreground" in result.ended_early


def test_a_crawl_that_read_no_screen_of_the_app_does_not_say_it_explored_it():
    class _Blank(CrashyDriver):
        def page_source(self):
            return '<hierarchy rotation="0"></hierarchy>'

    result = AppCrawler(_Blank(), APP, max_steps=40).crawl()
    assert not result.screens
    assert result.stop_reason == "device_error"
    assert "no screen the crawl could read" in result.ended_early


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
    # A cancel outranks a device error the main crawl ended on — and says so in both fields.
    died = CrawlResult(stop_reason="device_error", ended_early="device error after 2 screen(s): adb offline")
    died = _seed_deeplinks(config, _Opener(), died, [], cancel)
    assert (died.stop_reason, died.ended_early) == ("cancelled", "cancelled by the user after 0 screen(s)")


# ---- the summary and the kit --------------------------------------------------------------


def _run(tmp_path, **config):
    from framework.crawler.pipeline import run_kit

    return run_kit({"package": APP, "output": str(tmp_path), "max_steps": 40, **config}, driver=CrashyDriver())


def test_the_summary_points_at_the_readme_the_first_test_and_each_defects_test(tmp_path):
    summary = _run(tmp_path)

    assert summary["stop_reason"] == "explored_with_gaps"  # Terms hands off to the browser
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

    # Terms hands off to the browser, which the kit does not test: not "explored everything".
    assert "The crawl explored what it could reach (2 screens), but not everything" in readme
    assert "**Terms** on **Shop** opens another app" in readme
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
    # The exact name, in any file, beats a title another file shares.
    renamed = SimpleNamespace(name="x_2", title="Tapping X on Home crashes the app", group="Home2")
    assert locate_test({"a.py": "# Tapping X on Home crashes the app", "b.py": "def test_x_2("}, renamed) == "b.py"
    # Two same-titled tests: the one in the scenario's own page's file (Home2, not Home).
    same = {
        "home.e2e.js": "it('Tapping X on Home crashes the app'",
        "home2.e2e.js": "it('Tapping X on Home crashes the app'",
    }
    assert locate_test(same, SimpleNamespace(name="y", title=renamed.title, group="Home2")) == "home2.e2e.js"
    assert locate_test(same, SimpleNamespace(name="y", title=renamed.title, group="Home")) == "home.e2e.js"


class _TwoHomes:
    """Two screens titled "Home" (Details opens the second), each with a Refresh that crashes
    the app — so both defect tests have the same title, in test_home.py and test_home2.py."""

    SCREENS = {
        "a": _screen(
            _node("Home", "title", False, (0, 0, 300, 40), cls="android.widget.TextView"),
            _node("Refresh", "refresh", True, (0, 50, 300, 100)),
            _node("Details", "details", True, (0, 110, 300, 160)),
        ),
        "b": _screen(
            _node("Home", "title", False, (0, 0, 300, 40), cls="android.widget.TextView"),
            _node("Refresh", "refresh2", True, (0, 50, 300, 100)),
            _node("Balance", "balance", False, (0, 170, 300, 220), cls="android.widget.TextView"),
        ),
    }

    def __init__(self):
        self.cur, self.pkg, self.nav = "a", APP, []

    def page_source(self):
        return self.SCREENS[self.cur] if self.pkg == APP else LAUNCHER_SCREEN

    def current_package(self):
        return self.pkg

    def back(self):
        self.pkg = APP
        if self.nav:
            self.cur = self.nav.pop()

    def launch(self, _package):
        self.pkg, self.cur, self.nav = APP, "a", []

    def tap(self, x, y):
        if y == 75:  # Refresh
            self.pkg = LAUNCHER
        elif y == 135 and self.cur == "a":  # Details
            self.nav.append("a")
            self.cur = "b"


@pytest.mark.parametrize(
    "target, files",
    [
        ("python_pytest", ("tests/test_home.py", "tests/test_home2.py")),  # found by name
        ("js_webdriverio", ("test/specs/home.e2e.js", "test/specs/home2.e2e.js")),  # by title
        (
            "kotlin_appium",
            ("src/test/kotlin/mobiscout/tests/HomeTest.kt", "src/test/kotlin/mobiscout/tests/Home2Test.kt"),
        ),
    ],
)
def test_two_same_titled_screens_defects_each_point_at_their_own_test(tmp_path, target, files):
    from framework.crawler.pipeline import run_kit

    summary = run_kit(
        {"package": APP, "output": str(tmp_path), "max_steps": 40, "targets": [target]}, driver=_TwoHomes()
    )
    records = json.loads((tmp_path / "defects.json").read_text(encoding="utf-8"))
    assert [(d["screen"], d["control"]) for d in records] == [("Home", "Refresh"), ("Home", "Refresh")]
    assert [d["test_file"] for d in records] == [f"{target}/{f}" for f in files]
    assert [d["test_name"] for d in records] == ["defect_refresh_on_home_crashes", "defect_refresh_on_home_crashes_2"]
    if target == "python_pytest":
        for d in summary["defects"]:
            assert f"def test_{d['test_name']}(" in open(d["test_file"], encoding="utf-8").read()
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert all(f"[`{target}/{f}`]" in readme for f in files)


def test_the_js_projects_start_their_own_appium(tmp_path):
    _run(tmp_path, targets=["js_webdriverio", "js_cucumber"])
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "`npm install` brings Appium and its driver" in readme and "`appium` service" in readme
    # Nothing tells the user to start a second Appium on the port the wdio service takes, or
    # points them at a variable no JS template reads.
    assert "started with `appium`" not in readme and "MOBISCOUT_APPIUM_SERVER" not in readme
    assert "ANDROID_HOME" in readme  # the appium service needs it in the shell that runs npm test


def test_mixed_targets_say_which_needs_which_appium(tmp_path):
    _run(tmp_path, targets=["python_pytest", "js_webdriverio"])
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "- For `python_pytest/`: an Appium 2 server" in readme and "MOBISCOUT_APPIUM_SERVER" in readme
    assert "- For `js_webdriverio/`: nothing to start." in readme


def test_a_cross_platform_kit_with_defects_links_each_platforms_defects_md(tmp_path):
    from framework.crawler.pipeline import build_cross_platform_kit
    from tests.test_cross_platform_kit import _results

    results = _results()
    results["android"] = (AppCrawler(CrashyDriver(), APP, max_steps=40).crawl(), results["android"][1])
    results["android"][1]["package"] = APP
    summary = build_cross_platform_kit(results, str(tmp_path), ["python_pytest"])
    assert {d["platform"] for d in summary["defects"]} == {"android"}
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "[`platforms/android/defects.md`](platforms/android/defects.md)" in readme
    assert (tmp_path / "platforms" / "android" / "defects.md").exists()
    assert "](defects.md)" not in readme, "no defects.md at the cross-platform root"


def test_the_readme_says_how_to_pick_the_device(tmp_path):
    # Without a device in the session request XCUITest guesses (and may pick an SDK that is not
    # installed); the README says how to name one.
    _run(tmp_path, udid="emulator-5554")
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    for name in ("MOBISCOUT_UDID", "MOBISCOUT_DEVICE_NAME", "MOBISCOUT_PLATFORM_VERSION"):
        assert f"`{name}`" in readme, readme
    assert "export MOBISCOUT_UDID=emulator-5554" in readme  # the device the crawl ran on


def test_an_ios_readme_names_the_simulator_the_crawl_ran_on():
    from framework.crawler.kit_readme import _run_section

    lines = "\n".join(_run_section(["ios"], ["python_pytest"], ["python_pytest"], {}, {}, None, udid="SIM-1"))
    assert "export MOBISCOUT_UDID=SIM-1" in lines and "booted simulator" in lines, lines
    generic = "\n".join(_run_section(["ios"], ["python_pytest"], ["python_pytest"], {}, {}, None))
    assert "`MOBISCOUT_UDID`" in generic and "export MOBISCOUT_UDID" not in generic, generic


def test_a_kit_with_no_appium_target_says_nothing_of_the_appium_device():
    from framework.crawler.kit_readme import _run_section

    lines = "\n".join(_run_section(["android"], ["maestro"], [], {}, {}, None, udid="emulator-5554"))
    assert "MOBISCOUT_UDID" not in lines, lines


def test_the_readme_states_the_launch_args_the_tests_start_the_app_with(tmp_path):
    # Live Android gate 2026-12-20: the kit never passed the crawl's intent extras, so every
    # test opened on the sign-in the crawl had skipped. The README says which ones the tests use.
    _run(tmp_path, process_args=["--es", "START_UNLOCKED", "true"], targets=["python_pytest", "maestro"])
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "the `am start` options `--es START_UNLOCKED true`" in readme, readme
    assert "again each time they restart the app" in readme
    assert "- The tests in `maestro/` start the app without them." in readme


def test_the_readme_says_what_a_restart_cannot_resend():
    from framework.crawler.kit_readme import _run_section

    args = {"android": ["--es", "START_UNLOCKED", "true", "-d", "bank://home"]}
    lines = "\n".join(_run_section(["android"], ["python_pytest"], ["python_pytest"], {}, {}, None, launch_args=args))
    assert "re-sends the intent extras only: `-d bank://home` applies when the session opens" in lines, lines
    plain = "\n".join(_run_section(["android"], ["python_pytest"], ["python_pytest"], {}, {}, None))
    assert "crawl started the app with" not in plain, plain

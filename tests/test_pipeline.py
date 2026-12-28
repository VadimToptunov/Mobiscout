"""Parameterized pipeline: config in, artifact kit out. Driven with the fake
crawler driver so the whole crawl→kit path runs without a device."""

import json
from pathlib import Path

import pytest

import framework.crawler.pipeline as pipeline
from framework.crawler.models import CrawlResult
from framework.crawler.pipeline import build_kit, run_kit
from tests.test_crawler import APP, FakeDriver

# The local `_heuristic_only` fixture that used to live here did nothing — the
# classifier caches its model in a module global, so setting the env var after
# another test had already classified something never dislodged it. The pin now
# lives in tests/conftest.py, where it is paired with the cache reset that makes
# it take effect.


def test_run_kit_writes_full_kit(tmp_path):
    config = {"package": APP, "targets": ["python_pytest"], "output": str(tmp_path)}
    summary = run_kit(config, driver=FakeDriver())

    assert summary["package"] == APP
    assert summary["screens"] >= 1
    assert summary["cases"] >= 1
    assert summary["targets"] == ["python_pytest"]
    assert (tmp_path / "inventory.md").exists()
    assert (tmp_path / "graph.mmd").exists()
    assert (tmp_path / "graph.json").exists()
    assert list((tmp_path / "python_pytest").rglob("test_*.py"))
    # graph json is well-formed
    json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))


def test_multiple_targets(tmp_path):
    summary = run_kit(
        {"package": APP, "targets": ["python_pytest", "java_testng"], "output": str(tmp_path)},
        driver=FakeDriver(),
    )
    assert set(summary["targets"]) == {"python_pytest", "java_testng"}
    assert (tmp_path / "java_testng").exists()


def test_unknown_target_is_skipped(tmp_path):
    summary = run_kit(
        {"package": APP, "targets": ["python_pytest", "nope"], "output": str(tmp_path)},
        driver=FakeDriver(),
    )
    assert summary["targets"] == ["python_pytest"]


def test_scaffold_writes_runnable_project(tmp_path):
    pytest.importorskip("framework.codegen.scaffold")
    summary = run_kit(
        # The scaffold is the flat kit's project shell (a framework kit carries its own).
        {"package": APP, "targets": ["js_webdriverio"], "output": str(tmp_path), "scaffold": True, "style": "flat"},
        driver=FakeDriver(),
    )
    assert summary["scaffolded"] == "js_webdriverio"
    assert (tmp_path / "package.json").exists()
    assert (tmp_path / "wdio.conf.js").exists()


def test_daemon_kit_generate_requires_package():
    from framework.cli.daemon_commands import JSONRPCServer

    with pytest.raises(ValueError):
        JSONRPCServer().handle_kit_generate({})


# --- open-core entitlement enforcement (the seam a paid tier limits) -----------
# FakeDriver yields 4 screens / 8 cases unlimited; a limited provider must cap the
# kit. These prove cap_screens/cap_tests are actually wired into build_kit, not
# just defined — the free-tier quota the PRO layer sells against.


@pytest.fixture()
def _limited(monkeypatch):
    """Install a limited entitlements provider for the duration of one test."""
    from framework.licensing import Entitlements, Tier, reset_provider, set_provider

    def _install(*, max_screens=None, max_tests=None, max_targets=None, features=frozenset()):
        set_provider(
            lambda: Entitlements(
                tier=Tier.FREE,
                max_screens=max_screens,
                max_tests=max_tests,
                max_targets=max_targets,
                features=frozenset(features),
            )
        )

    yield _install
    reset_provider()


def test_screen_cap_trims_kit_and_keeps_transitions_consistent(_limited, tmp_path):
    _limited(max_screens=2)
    summary = run_kit({"package": APP, "targets": ["python_pytest"], "output": str(tmp_path)}, driver=FakeDriver())
    assert summary["screens"] == 2  # capped from the unlimited 4
    # Every transition still references a kept screen — no dangling endpoints.
    graph = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    node_ids = {n["id"] for n in graph.get("nodes", [])}
    for edge in graph.get("edges", []):
        assert edge["src"] in node_ids and edge["dst"] in node_ids


def test_test_cap_trims_generated_cases(_limited, tmp_path):
    _limited(max_tests=2)
    summary = run_kit({"package": APP, "targets": ["python_pytest"], "output": str(tmp_path)}, driver=FakeDriver())
    assert summary["cases"] == 2  # capped from the unlimited 7
    assert summary["screens"] == 4  # screens untouched by the test cap


def test_cli_write_kit_applies_the_same_caps(_limited, tmp_path):
    """The CLI kit path enforces the quota too — a limited install must not be unlimited
    just because the crawl ran from the terminal instead of the IDE."""
    from framework.cli.crawl_service import write_kit
    from framework.crawler.app_crawler import AppCrawler

    _limited(max_screens=2, max_tests=1)
    write_kit(
        result=AppCrawler(FakeDriver(), APP, max_steps=100).crawl(),
        output=str(tmp_path),
        package=APP,
        targets="python_pytest",
        style="flat",
        scaffold=False,
        server="http://localhost:4723",
        app_activity=None,
        launch_args=(),
    )
    graph = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    assert len(graph["nodes"]) == 2  # capped from the unlimited 4
    emitted = (tmp_path / "python_pytest" / "test_crawl_flow.py").read_text(encoding="utf-8")
    assert emitted.count("def test_") == 1  # capped from the unlimited 7


def test_target_cap_trims_the_generated_languages(_limited, tmp_path):
    # The third quota, wired the same way as screens/tests: without a test here the
    # `allow_targets(...)` call can be unwrapped at either call site and CI stays green.
    _limited(max_targets=2)
    summary = run_kit(
        {"package": APP, "targets": ["python_pytest", "js_webdriverio", "java_testng"], "output": str(tmp_path)},
        driver=FakeDriver(),
    )
    assert summary["targets"] == ["python_pytest", "js_webdriverio"]  # order-preserving trim
    assert (tmp_path / "python_pytest").is_dir() and (tmp_path / "js_webdriverio").is_dir()
    assert not (tmp_path / "java_testng").exists()  # the dropped language emits nothing


def test_cli_write_kit_applies_the_target_cap(_limited, tmp_path):
    """The CLI kit path enforces the language quota too, from its comma-separated --targets."""
    from framework.cli.crawl_service import write_kit
    from framework.crawler.app_crawler import AppCrawler

    _limited(max_targets=1)
    write_kit(
        result=AppCrawler(FakeDriver(), APP, max_steps=100).crawl(),
        output=str(tmp_path),
        package=APP,
        targets="python_pytest,js_webdriverio",
        style="flat",
        scaffold=False,
        server="http://localhost:4723",
        app_activity=None,
        launch_args=(),
    )
    assert (tmp_path / "python_pytest").is_dir()
    assert not (tmp_path / "js_webdriverio").exists()


def test_unlimited_default_caps_nothing(tmp_path):
    from framework.licensing import reset_provider

    reset_provider()  # the open-core default is UNLIMITED
    summary = run_kit({"package": APP, "targets": ["python_pytest"], "output": str(tmp_path)}, driver=FakeDriver())
    # 9 cases: the crawl gets back to Home by replaying Login and sees Back return Home -> Login.
    assert summary["screens"] == 4 and summary["cases"] == 9


# --- crawl + captured traffic (HAR) -> UI tests AND API tests in one kit --------

_HAR = {
    "log": {
        "entries": [
            {"request": {"method": "GET", "url": "https://api.bank.com/accounts"}, "response": {"status": 200}},
            {"request": {"method": "POST", "url": "https://api.bank.com/transfers"}, "response": {"status": 201}},
        ]
    }
}


def _write_har(tmp_path):
    import json

    p = tmp_path / "capture.har"
    p.write_text(json.dumps(_HAR), encoding="utf-8")
    return str(p)


def test_run_kit_with_har_also_emits_api_tests(tmp_path):
    """build_kit path: a crawl given a proxy HAR emits test_api.py alongside the UI tests."""
    summary = run_kit(
        {"package": APP, "targets": ["python_pytest"], "output": str(tmp_path), "har": _write_har(tmp_path)},
        driver=FakeDriver(),
    )
    assert summary["api_tests"] == 2  # both captured endpoints
    assert (tmp_path / "test_api.py").exists()
    assert summary["cases"] >= 1  # UI tests still produced


def test_api_contract_tests_gated_off_without_feature(_limited, tmp_path):
    # A tier without the 'api_contract_tests' feature gets no API tests, even with a HAR —
    # proves has_feature is actually wired into build_kit (the premium the PRO layer sells).
    _limited()  # FREE, no features unlocked
    summary = run_kit(
        {"package": APP, "targets": ["python_pytest"], "output": str(tmp_path), "har": _write_har(tmp_path)},
        driver=FakeDriver(),
    )
    assert summary["api_tests"] == 0
    assert not (tmp_path / "test_api.py").exists()
    assert summary["cases"] >= 1  # the free UI tests still generate


def test_api_contract_tests_unlocked_by_feature(_limited, tmp_path):
    _limited(features={"api_contract_tests"})
    summary = run_kit(
        {"package": APP, "targets": ["python_pytest"], "output": str(tmp_path), "har": _write_har(tmp_path)},
        driver=FakeDriver(),
    )
    assert summary["api_tests"] == 2
    assert (tmp_path / "test_api.py").exists()


def test_write_kit_with_har_emits_api_tests(tmp_path):
    """crawl-CLI path (write_kit): the same HAR wiring produces API tests."""
    from framework.cli.crawl_service import write_kit
    from framework.crawler.app_crawler import CrawlResult

    report = write_kit(
        result=CrawlResult(),
        output=str(tmp_path),
        package=APP,
        targets="python_pytest",
        style="flat",
        scaffold=False,
        server="http://localhost:4723",
        app_activity=None,
        launch_args=(),
        har=_write_har(tmp_path),
    )
    assert (tmp_path / "test_api.py").exists()
    assert any("API tests from captured traffic" in line for line in report.info)


def test_run_kit_collects_ios_crash_into_kit(tmp_path, monkeypatch):
    """A crash during the crawl is captured as a first-class kit artifact: the
    matching .ips lands in crashes/ and the summary counts it."""
    home = tmp_path / "home"
    reports = home / "Library" / "Logs" / "DiagnosticReports"
    reports.mkdir(parents=True)
    (reports / "ChaosBank-2026-08-08-000000.ips").write_text('{"crash": 1}')
    monkeypatch.setattr(pipeline.Path, "home", staticmethod(lambda: home))

    out = tmp_path / "kit"
    summary = run_kit(
        {"package": "com.acme.ChaosBank", "platform": "ios", "targets": ["python_pytest"], "output": str(out)},
        driver=FakeDriver(),
    )
    assert summary["crashes"] == 1
    assert (out / "crashes" / "ChaosBank-2026-08-08-000000.ips").is_file()


def test_run_kit_reports_zero_crashes_when_none(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.Path, "home", staticmethod(lambda: tmp_path / "empty"))
    out = tmp_path / "kit"
    summary = run_kit(
        {"package": "com.acme.NoCrash", "platform": "ios", "targets": ["python_pytest"], "output": str(out)},
        driver=FakeDriver(),
    )
    assert summary["crashes"] == 0
    assert not (out / "crashes").exists()


def test_android_crash_needs_a_serial():
    # No device serial -> nothing to query, no crash (and never raises).
    assert pipeline._collect_crashes({"platform": "android", "package": "com.x.App"}, 0.0) == []


# The crash buffer of a real gate run (2026-12-20): three FATAL EXCEPTIONs, all of them
# the uiautomator dump tool's own ("Timeout while connecting UiAutomation"), none the app's.
_FOREIGN_FATALS = (Path(__file__).parent / "fixtures" / "logcat" / "foreign_fatals_uiautomator.txt").read_text(
    encoding="utf-8"
)
_GATE_APP = "com.vadimtoptunov.chaosbank_android"


def _app_fatal(pid, process=_GATE_APP, at="12-20 14:16:02.001"):
    """A logcat ``-v time`` Java crash entry the way AndroidRuntime writes it for an app process."""
    return "".join(
        f"{at} E/AndroidRuntime({pid:>5}): {line}\n"
        for line in (
            "FATAL EXCEPTION: main",
            f"Process: {process}, PID: {pid}",
            "java.lang.IllegalStateException: transfer amount is null",
            "\tat com.vadimtoptunov.chaosbank.TransferViewModel.submit(TransferViewModel.kt:42)",
        )
    )


def _fake_logcat(monkeypatch, logcat):
    import subprocess
    from types import SimpleNamespace

    def fake_run(cmd, **kw):
        assert cmd[:3] == ["adb", "-s", "emulator-5554"]
        assert "-b" in cmd and "crash" in cmd
        return SimpleNamespace(stdout=logcat, returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)


def _android_crashes_of(logcat, monkeypatch, package=_GATE_APP):
    _fake_logcat(monkeypatch, logcat)
    return pipeline._collect_crashes({"platform": "android", "package": package, "udid": "emulator-5554"}, 0.0)


def test_android_crash_of_another_process_is_not_the_apps(monkeypatch):
    """G3: logcat's crash buffer holds every process's crashes, and it always starts with
    "beginning of crash" — the old filter therefore kept anything, and uiautomator's own
    crashes landed in crashes/ as "the app crashed"."""
    assert "beginning of crash" in _FOREIGN_FATALS and _FOREIGN_FATALS.count("FATAL EXCEPTION") == 3
    assert _android_crashes_of(_FOREIGN_FATALS, monkeypatch) == []


def test_android_crash_keeps_only_the_apps_entry(monkeypatch):
    got = _android_crashes_of(_FOREIGN_FATALS + _app_fatal(9001), monkeypatch)
    assert [name for name, _ in got] == [f"{_GATE_APP}-logcat-crash-9001.txt"]
    text = got[0][1].decode("utf-8")
    assert f"Process: {_GATE_APP}, PID: 9001" in text and "TransferViewModel.kt:42" in text
    assert "UiAutomation" not in text and "( 8264)" not in text  # the foreign crashes stay out


def test_android_crash_counts_each_crashed_app_process(monkeypatch):
    logcat = _app_fatal(9001) + _FOREIGN_FATALS + _app_fatal(9002, process=f"{_GATE_APP}:sync")
    names = [name for name, _ in _android_crashes_of(logcat, monkeypatch)]
    assert names == [f"{_GATE_APP}-logcat-crash-9001.txt", f"{_GATE_APP}-logcat-crash-9002.txt"]


def test_android_crash_of_a_package_sharing_the_prefix_is_not_the_apps(monkeypatch):
    # com.x.app.debug is another installed app, not a process of com.x.app.
    assert _android_crashes_of(_app_fatal(9003, process=f"{_GATE_APP}.debug"), monkeypatch) == []


def test_android_crash_needs_the_package(monkeypatch):
    # Without the package there is no telling whose crash it is: report none, not all.
    _fake_logcat(monkeypatch, _app_fatal(9001))
    assert pipeline._collect_crashes({"platform": "android", "udid": "emulator-5554"}, 0.0) == []


def test_run_kit_counts_only_app_crashes(tmp_path, monkeypatch):
    """The summary QA reads ("crashes: N") and the crashes/ folder agree with the app."""
    config = {"package": _GATE_APP, "platform": "android", "udid": "emulator-5554", "targets": ["python_pytest"]}
    monkeypatch.setattr(pipeline, "_crawl", lambda config, driver, cancel: CrawlResult())
    # Not a Flutter app: the device probe after the crawl is not the logcat read pinned here.
    monkeypatch.setattr("framework.crawler.flutter_detect.flutter_on_device", lambda serial, package: False)

    _fake_logcat(monkeypatch, _FOREIGN_FATALS)
    clean = run_kit({**config, "output": str(tmp_path / "clean")})
    assert clean["crashes"] == 0
    assert not (tmp_path / "clean" / "crashes").exists()

    _fake_logcat(monkeypatch, _FOREIGN_FATALS + _app_fatal(9001))
    crashed = run_kit({**config, "output": str(tmp_path / "crashed")})
    assert crashed["crashes"] == 1
    assert [f.name for f in (tmp_path / "crashed" / "crashes").iterdir()] == [f"{_GATE_APP}-logcat-crash-9001.txt"]


def test_ios_crash_report_of_another_app_with_the_same_name_is_skipped(tmp_path, monkeypatch):
    """The iOS path matches reports by executable name; the header's bundle id decides."""
    home = tmp_path / "home"
    reports = home / "Library" / "Logs" / "DiagnosticReports"
    reports.mkdir(parents=True)
    (reports / "ChaosBank-2026-12-20-000001.ips").write_text('{"bundleID":"com.other.ChaosBank"}\n{}')
    (reports / "ChaosBank-2026-12-20-000002.ips").write_text('{"bundleID":"com.acme.ChaosBank"}\n{}')
    monkeypatch.setattr(pipeline.Path, "home", staticmethod(lambda: home))
    got = pipeline._collect_crashes({"platform": "ios", "package": "com.acme.ChaosBank"}, 0.0)
    assert [name for name, _ in got] == ["ChaosBank-2026-12-20-000002.ips"]


def _app_native_crash(process=_GATE_APP):
    """A native (SIGSEGV) crash as logcat ``-v time`` shows it: libc's line under the app's
    PID, then the tombstone, which crash_dump logs under its own PID."""
    return (
        "12-20 14:20:01.123 F/libc    ( 9100): Fatal signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0"
        " in tid 9100 (n.chaosbank_android), pid 9100 (n.chaosbank_android)\n"
        f"12-20 14:20:01.300 F/DEBUG   ( 9150): Cmdline: {process}\n"
        f"12-20 14:20:01.300 F/DEBUG   ( 9150): pid: 9100, tid: 9100, name: n.chaosbank_android  >>> {process} <<<\n"
        "12-20 14:20:01.300 F/DEBUG   ( 9150): signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0\n"
        "12-20 14:20:01.301 F/DEBUG   ( 9150):       #00 pc 0000000000012345  /data/app/lib/arm64/libchaos.so\n"
    )


@pytest.mark.parametrize("foreign", ["", _FOREIGN_FATALS], ids=["alone", "next-to-foreign-fatals"])
def test_android_native_crash_of_the_app_is_kept(foreign, monkeypatch):
    """A native crash has no ``Process: <pkg>, PID:`` line; its tombstone names the app."""
    got = _android_crashes_of(foreign + _app_native_crash(), monkeypatch)
    assert [name for name, _ in got] == [f"{_GATE_APP}-logcat-crash-9150.txt"]
    text = got[0][1].decode("utf-8")
    assert "libchaos.so" in text and "UiAutomation" not in text


def test_android_native_crash_of_a_package_sharing_the_prefix_is_not_the_apps(monkeypatch):
    assert _android_crashes_of(_app_native_crash(process=f"{_GATE_APP}.debug"), monkeypatch) == []


def test_android_no_crash_when_buffer_clean(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: SimpleNamespace(stdout="", returncode=0))
    assert pipeline._collect_crashes({"platform": "android", "package": "com.x.App", "udid": "s1"}, 0.0) == []


def test_a_kit_is_page_objects_by_default(tmp_path):
    # The plugin sends no style: its users must get the framework, not flat scripts.
    summary = run_kit({"package": APP, "targets": ["python_pytest"], "output": str(tmp_path)}, driver=FakeDriver())
    assert summary["style"] == "pom"
    suite = tmp_path / "python_pytest"
    assert (suite / "pages" / "base_page.py").exists() and (suite / "conftest.py").exists()
    assert (suite / "requirements.txt").exists()


def test_a_java_kit_writes_no_python(tmp_path):
    # Page objects used to be written at the kit root for EVERY request, Java-only included.
    summary = run_kit({"package": APP, "targets": ["java_testng"], "output": str(tmp_path)}, driver=FakeDriver())
    assert summary["targets"] == ["java_testng"]
    assert not list(tmp_path.rglob("*.py")), sorted(str(p) for p in tmp_path.rglob("*.py"))
    assert (tmp_path / "java_testng" / "pom.xml").exists()


def test_behave_is_always_a_framework(tmp_path):
    summary = run_kit(
        {"package": APP, "targets": ["python_behave"], "output": str(tmp_path), "style": "flat"},
        driver=FakeDriver(),
    )
    assert summary["targets"] == ["python_behave"]
    suite = tmp_path / "python_behave"
    assert (suite / "features" / "environment.py").exists() and list((suite / "features").glob("*.feature"))

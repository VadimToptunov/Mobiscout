"""
Parameterized crawl → kit — one config in, artifacts out.

This is the single entry point behind both the CLI (`mobiscout crawl`) and the IDE
plugin: you pass a config describing *what you want* and it produces the result —
an element inventory, an interaction graph, tests in the chosen language(s), and
optionally a runnable project shell. No magic button; every knob is a parameter.

Config keys (all but ``package`` optional):

    package        app package (Android) or bundle id (iOS)          [required]
    platform       "android" | "ios"                                 [android]
    targets        list of codegen targets                           [["python_pytest"]]
    output         output directory                                  ["crawl-kit"]
    app_activity   Android entry activity
    scaffold       also write a runnable project shell (new framework) [False]
    max_steps      crawl step budget                                 [40]
    max_depth      crawl depth budget                                [8]
    style          "pom" (page objects) | "flat" (standalone files)  [pom]
    allow_destructive  explore controls a safe crawl skips (sandbox app) [False]
    serial/udid/device_name/server/extra_caps   driver connection details

    build_kit(result, config)  — device-free: turn a CrawlResult into artifacts.
    run_kit(config, driver=None)  — crawl (or use an injected driver) then build.
"""

from __future__ import annotations

import re
import threading
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from framework.codegen import available_targets
from framework.crawler.app_crawler import AppCrawler, CrawlResult
from framework.crawler.graph import build_graph, findings_markdown, to_dot, to_json, to_mermaid
from framework.crawler.models import BUDGET_STOPS, outranks
from framework.crawler.report import inventory_json_str, inventory_markdown
from framework.crawler.to_codegen import build_test_model

_DEFAULT_TARGETS = ["python_pytest"]


def _cap_screens(result: CrawlResult, limit: int) -> CrawlResult:
    """Trim a crawl result to at most ``limit`` screens (keeping insertion order),
    dropping transitions that touch a removed screen so every downstream artifact
    (graph, inventory, model) is built from one consistent set. Returns ``result``
    unchanged when already within the limit — so the open-core / PRO unlimited tier
    pays nothing. New instance (``replace``): never mutates the caller's result."""
    if limit >= len(result.screens):
        return result
    kept = list(result.screens)[:limit]
    kept_set = set(kept)
    return replace(
        result,
        screens={fp: result.screens[fp] for fp in kept},
        transitions=[t for t in result.transitions if t[0] in kept_set and t[2] in kept_set],
    )


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _write_kit_env(out: Path, rendered: Dict[str, Dict[str, str]], waypoints: List[Any]) -> None:
    """Write the kit's ``.env``: the sign-in values the crawl used (``waypoints``), for the
    variables its tests read — the one place in the kit that holds them, so the kit runs as
    generated. Nothing when its tests read none. Shared by both kit writers."""
    from framework.crawler.credentials import ENV_FILE, kit_env
    from framework.crawler.kit_readme import kit_credentials

    names = list(dict.fromkeys(n for found in kit_credentials(rendered).values() for n in found))
    content = kit_env(names, waypoints)
    if content is not None:
        _write(out / ENV_FILE, content)


def _framework_model(result: CrawlResult, model: Any, package: str, pom: bool = True) -> Any:
    """The Page-Object framework model, for the coverage and generation reports — None for a
    flat kit (``pom`` False), a model with no case, or if it cannot be built (the targets already
    reported that failure)."""
    from framework.codegen.framework_model import build_framework_model

    if not (pom and model.cases):
        return None
    try:
        return build_framework_model(result, model, package)
    except Exception:
        return None


def _kit_coverage(
    result: CrawlResult,
    graph: Any,
    model: Any,
    fm: Any,
    written: List[str],
    framework_targets: set,
    tests_elsewhere: bool,
    partial: Optional[Dict[str, Any]] = None,
) -> Any:
    """The coverage artifact — what the crawl reached vs what the kit's own tests exercise: a
    Page-Object target's tests are the framework model's scenarios (read screen by screen), a
    flat one's the cases; with both kinds, what every target exercises. With the tests written
    elsewhere (a cross-platform kit renders them from the framework model), read off the model
    they come from. ``partial``: per Page-Object target that skips some scenarios, those it runs."""
    from framework.crawler.coverage_report import build_coverage

    if tests_elsewhere:
        return build_coverage(result, graph, model, fm)
    flat_targets = [t for t in written if t not in framework_targets]
    return build_coverage(
        result,
        graph,
        model,
        fm if framework_targets else None,
        bool(flat_targets),
        partial if framework_targets else None,
    )


def measured_coverage(
    result: CrawlResult,
    graph: Any,
    model: Any,
    fm: Any,
    rendered: Dict[str, Dict[str, str]],
    framework_targets: set,
    skips: Dict[str, Any],
    tests_elsewhere: bool = False,
) -> Any:
    """The kit's coverage report, as both kit writers (:func:`build_kit`, the CLI's ``write_kit``)
    write it: what the tests the kit holds exercise (``fm``'s scenarios some written Page-Object
    target runs, ``model``'s cases for a flat one — after any only-new / only-changed filter and the
    quota), each screen a target's own skips (``skips``, the Espresso kit's) leave untested named
    there, and how many tests, and skipped tests, each target (``rendered``) holds."""
    from framework.crawler.kit_readme import tests_per_target
    from framework.crawler.page_kit import run_by_some_target, run_by_target

    coverage = _kit_coverage(
        result,
        graph,
        model,
        run_by_some_target(fm, skips, framework_targets),
        list(rendered),
        framework_targets,
        tests_elsewhere,
        run_by_target(fm, skips),
    )
    coverage.tests = tests_per_target(rendered, sorted(framework_targets), fm, len(model.cases), skips)
    coverage.skipped = len(fm.skipped) if fm is not None and framework_targets else 0
    coverage.skipped_in = sorted(framework_targets)
    # What each runner reports as skipped: the model's own skipped scenarios in each Page-Object
    # target, and those a target alone skips (the Espresso kit's @Ignore'd tests).
    coverage.skipped_tests = {t: coverage.skipped + len(skips.get(t, ())) for t in sorted(framework_targets)}
    return coverage


def _target_files(
    out: Path,
    target: str,
    result: CrawlResult,
    model: Any,
    package: str,
    pom: bool,
    errors: Dict[str, str],
    refused: Dict[str, str],
) -> Optional[Tuple[Dict[str, str], bool]]:
    """(the files kit target ``target`` consists of, whether they form a framework project) — or None
    when it has none: a target that does not render this app by design is noted in ``refused`` (its
    ``NOT_GENERATED.md`` says why), one whose generation failed in ``errors`` (its
    ``GENERATION_ERROR.md``). One target's failure must not cost the kit the others."""
    from framework.codegen.ir import TargetRefused
    from framework.crawler.page_kit import generation_error_note, refused_note, target_files

    try:
        return target_files(target, result, model, package, pom)
    except TargetRefused as exc:
        refused[target] = str(exc)
        _write(out / target / "NOT_GENERATED.md", refused_note(target, refused[target]))
    except Exception as exc:
        errors[target] = f"{type(exc).__name__}: {exc}"
        _write(out / target / "GENERATION_ERROR.md", generation_error_note(target, errors[target]))
    return None


def build_kit(result: CrawlResult, config: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a crawl into the full artifact kit per the config. Device-free."""
    package = config["package"]
    out = Path(config.get("output", "crawl-kit"))
    out.mkdir(parents=True, exist_ok=True)

    # Entitlement quota (open-core seam): the free tier maps at most N screens per
    # crawl. Trim the result up front so the graph, inventory and model are all
    # built from the capped set. No-op on the unlimited (open-core / PRO) tier.
    from framework.licensing import cap_screens, cap_tests

    result = _cap_screens(result, cap_screens(len(result.screens)))
    # Kits are committed: a credential the app showed back ("Signed in as <user>") must not
    # reach a report or a test, so every screen text holding one is blanked first.
    from framework.crawler.credentials import credential_free_har, without_credentials

    result = without_credentials(result, config.get("waypoints"))
    # What the crawl's record shows it could not try (a pager it does not swipe, a first screen
    # it never got off) goes into its ledger before any report reads it.
    from framework.crawler.coverage_report import locator_advice, with_untried_interactions

    result = with_untried_interactions(result, package)
    # A Flutter app whose dump names no Flutter class (Android 14) is still one: its source or
    # build says so, and every report and kit must treat it as one (Espresso refuses it).
    from framework.crawler.flutter_detect import with_project_toolkit

    result = with_project_toolkit(result, config)

    # Build the interaction graph once and thread it through every consumer
    # (inventory, graph writers, and the test model, which would otherwise rebuild
    # it several more times). The graph is deterministic for a given result, so the
    # artifacts are byte-identical — this is purely fewer rebuilds.
    graph = build_graph(result, package)

    _write(out / "inventory.md", inventory_markdown(result, package, graph=graph))
    _write(out / "inventory.json", inventory_json_str(result, package))

    _write(out / "graph.mmd", to_mermaid(graph))
    _write(out / "graph.dot", to_dot(graph))
    _write(out / "graph.json", to_json(graph))

    # Structural findings read off the graph (unreachable / dead-end / no-return), each claimed
    # only on the crawl's evidence (the ways back it saw, the Back that failed, the ways out it
    # did not try).
    from framework.crawler.invariants import check_invariants, claims, invariants_markdown, way_out_evidence

    evidence = way_out_evidence(result)
    _write(out / "invariants.md", invariants_markdown(graph, **evidence))
    _write(out / "defects.md", findings_markdown(result, package))
    invariant_count = len(claims(check_invariants(graph, **evidence)))

    model = build_test_model(
        result,
        app_package=package,
        app_activity=config.get("app_activity"),
        launch_args=config.get("process_args"),
        graph=graph,
        waypoints=config.get("waypoints"),
        fuzz=bool(config.get("fuzz")),  # opt-in: adversarial-input tests per form
    )
    # Where R lives (the Espresso kit imports it): the app module's Gradle namespace, read from the
    # source or the build, or off the installed app (run_kit).
    from framework.devices.app_metadata import android_namespace

    model.namespace = android_namespace(config)

    # Page-object layout (``style: "pom"``, the default; the CLI's --style): each target is
    # its own framework project (page objects, base test/fixtures, tests, build file). A
    # target with no page-object renderer yet gets its flat tests; a page-object-only target
    # (Behave, ...) is always a framework.
    pom = config.get("style", "pom") == "pom"

    advice = locator_advice(model.toolkit, model.platform.value, result)  # for coverage.md, below

    # Diff-aware regeneration: compare this crawl's cases against a baseline manifest
    # (a prior kit's manifest.json) and write a CHANGES.md of what was added/changed/
    # removed. With ``only_changed``, keep just the added+changed cases so re-crawling an
    # evolving app yields tests for the delta, not the whole app regenerated. The baseline
    # is always recorded (manifest.json) so the *next* run can diff. Same premium family as
    # only-new — a no-op filter on the unlimited open-core tier.
    #
    # Both the diff and the recorded baseline run on the FULL model, before any filtering:
    # persisting a filtered model would record only the delta, so every case only-new
    # dropped this run — one the team's own tests already cover — would come back as
    # "removed" next run, on an app that never changed.
    from framework.licensing import has_feature

    diff = None
    if config.get("diff") and has_feature("incremental"):
        from framework.crawler.diff import diff_models, load_manifest, write_manifest

        baseline = load_manifest(config.get("baseline") or out)
        diff = diff_models(baseline, model)
        _write(out / "CHANGES.md", diff.to_markdown(model.app_package))
        write_manifest(out, model)  # baseline for the next crawl — the FULL case set

    # Only-new mode: drop cases already covered by the team's existing tests, so a
    # crawl of a new feature yields tests for just that feature. A premium (team/CI)
    # feature — gated by ``has_feature`` so a limited tier falls back to the full kit;
    # a no-op on the open-core (unlimited) tier, which has every feature.
    gap = None
    if config.get("only_new") and has_feature("incremental"):
        from framework.crawler.coverage import existing_test_text, filter_to_new

        covered = existing_test_text(Path(config.get("existing_tests", "")))
        model, report = filter_to_new(model, covered)
        gap = report.summary()
        _write(out / "coverage_gap.txt", gap + "\n" + "\n".join(f"- {n}" for n in report.new_case_names) + "\n")

    if diff is not None and config.get("only_changed"):
        from framework.crawler.diff import filter_to_changed

        model = filter_to_changed(model, diff)

    # Entitlement quota: cap generated test cases for the free tier (after only-new
    # filtering, so the final kit carries at most N cases). No-op when unlimited.
    model.cases = model.cases[: cap_tests(len(model.cases))]

    from framework.crawler.page_kit import FRAMEWORK_ONLY_TARGETS, generation_report, target_skips

    target_ids = {t.id for t in available_targets()} | set(FRAMEWORK_ONLY_TARGETS)
    from framework.licensing import allow_targets

    # No-op on the open-core (unlimited) tier; a paid layer can cap the languages.
    targets: List[str] = allow_targets([t for t in (config.get("targets") or _DEFAULT_TARGETS) if t])
    if config.get("tests") is False:  # reports only (a cross-platform kit writes its tests merged)
        targets = []
    written: List[str] = []
    rendered: Dict[str, Dict[str, str]] = {}  # what each written target consists of, for the README

    framework_targets: set = set()
    errors: Dict[str, str] = {}
    refused: Dict[str, str] = {}  # targets that do not render this app by design: not errors
    for target in targets:
        if target not in target_ids:
            continue
        made = _target_files(out, target, result, model, package, pom, errors, refused)
        if made is None:
            continue
        files, is_framework = made
        if not files:
            continue  # a page-object-only target with no testable screen to build from
        for rel, content in files.items():
            _write(out / target / rel, content)
        if is_framework:
            framework_targets.add(target)
        written.append(target)
        rendered[target] = files
    # The kit's own model: its cases after the only-new / only-changed filters and the quota.
    fm = _framework_model(result, model, package, pom)
    skips = target_skips(fm, model.toolkit, framework_targets)  # what the Espresso kit alone skips
    _write(out / "generation-report.md", generation_report(fm, errors, skips, refused))
    # Tested is what some target runs; a screen only the tests the Espresso kit skips reach is untested there.
    coverage = measured_coverage(
        result, graph, model, fm, rendered, framework_targets, skips, config.get("tests") is False
    )
    _write(out / "coverage.md", coverage.to_markdown(package, advice))
    _write(out / "coverage.json", coverage.to_json())

    scaffolded: Optional[str] = None
    scaffold_readme: Optional[str] = None
    if config.get("scaffold") and model.cases:
        try:
            from framework.codegen.scaffold import scaffold_files

            server = config.get("server", "http://localhost:4723")
            for target in targets:
                if target in framework_targets:
                    continue  # a framework kit is already a runnable project (its own build file)
                if target not in rendered:
                    continue  # no tests to run (it failed, or was refused by design): a shell would wrap nothing
                files = scaffold_files(model, target, server=server)
                if files:
                    for rel, content in files.items():
                        _write(out / rel, content)
                    scaffolded = target
                    scaffold_readme = files.get("README.md")  # folded into the kit's README below
                    break
        except ImportError:
            pass
    _write_kit_env(out, rendered, [*(config.get("waypoints") or []), *(getattr(result, "auth_sequence", None) or [])])

    # API tests from network traffic captured during the same session (a proxy
    # HAR — mitmproxy/Charles). The crawl produces the UI tests; the capture adds
    # contract tests for the endpoints the app actually called, in one kit. A premium
    # feature — gated by ``has_feature`` (no-op on the unlimited open-core tier).
    # The sign-in request carries the password: the HAR is read (and the kit's own capture kept)
    # with every credential replaced by the variable's name.
    with credential_free_har(config.get("har"), out, config.get("waypoints")) as har:
        api_tests = emit_api_tests_from_har(har, out) if has_feature("api_contract_tests") else 0
        # Opt-in negative-security API tests (missing-token / BOLA-IDOR / missing-field) from
        # the same capture — the user chooses via `fuzz`.
        if config.get("fuzz"):
            emit_api_negative_from_har(har, out)
        # Mock layer: replay the same captured traffic deterministically, so the
        # generated tests (and a re-crawl) don't depend on a live/flaky backend.
        mocks = emit_mock_from_har(har, out)
    # Deeplinks the app declares — listed in the kit so a tester knows the
    # shortcuts into deep screens (the crawl also seeds from them, see _seed_deeplinks).
    from framework.crawler.deeplinks import deeplinks_markdown, extract_deeplinks_checked

    deeplinks, deeplinks_read = extract_deeplinks_checked(config)
    _write(
        out / "deeplinks.md",
        deeplinks_markdown(deeplinks, package, deeplinks_read, config.get("platform", "android")),
    )

    # The kit explains itself: defects.json (each defect with the test reproducing it) and a
    # README with what was found, how to run each target, and the graph. Written last, so it
    # can list every report and fold in a scaffold's own README.
    from framework.crawler.kit_readme import absolute_records, ended_early_text, write_kit_docs

    defects, first_test = write_kit_docs(
        out,
        package=package,
        platform=model.platform.value,
        result=result,
        graph=graph,
        coverage=coverage,
        fm=fm,
        rendered=rendered,
        framework_targets=sorted(framework_targets),
        errors=errors,
        refused=refused,
        scaffold_readme=scaffold_readme,
        tests_elsewhere=config.get("tests") is False,
        udid=config.get("udid"),
        launch_args=model.launch_args,
        cases=len(model.cases),
        skips=skips,
    )

    return {
        "package": package,
        "platform": model.platform.value,
        # As every report counts them: one per logical screen (page); the states the crawl recorded
        # of them are ``screen_states``.
        "screens": coverage.screens_total,
        "screen_states": len(result.screens),
        # As the graph and every report count them: a tap recorded twice is one transition.
        "transitions": len(graph.edges),
        # The crawl's test cases (what the test quota counts); each target's own number of tests,
        # which a Page-Object kit assembles per page, is ``tests``.
        "cases": len(model.cases),
        "tests": coverage.tests,
        "api_tests": api_tests,
        "mocks": mocks,
        "deeplinks": len(deeplinks),
        "targets": written,
        # What the kit actually is, not what was asked for: "pom" only when page objects
        # were written (an app with no locatable pages still yields a flat kit).
        "style": "pom" if framework_targets else "flat",
        "scaffolded": scaffolded,
        "gap": gap,
        "invariants": invariant_count,
        # Each defect with the test that reproduces it (absolute ``test_file``); defects.json
        # holds the same list, kit-relative.
        "defects": absolute_records(defects, out),
        "defects_file": str((out / "defects.json").absolute()),
        "readme": str((out / "README.md").absolute()),
        # The test to open first (the entry screen's), or None when no test was written.
        "primary_test": str((out / first_test).absolute()) if first_test else None,
        # Scenarios that could not be built (each a skipped test with its reason) and
        # targets whose generation failed — see generation-report.md.
        "not_generated": len(fm.skipped) if fm is not None else 0,
        "errors": errors,
        # Targets the kit does not render for this app by design (see generation-report.md): no error.
        "refused": refused,
        "output": str(out.absolute()),
        # Present only when the crawl stopped on a device failure. Callers must report a
        # kit built from a truncated map as partial — its screen/case counts are how far
        # we got, not the app's real shape. It counts the screens as ``screens`` does.
        **(
            {"ended_early": ended_early_text(result.ended_early, coverage.screens_total, len(result.screens))}
            if result.ended_early
            else {}
        ),
        # Why the crawl stopped (explored | explored_with_gaps | step_budget | time_budget |
        # novelty_plateau | device_error | cancelled); absent for a result no crawl produced.
        **({"stop_reason": result.stop_reason} if getattr(result, "stop_reason", None) else {}),
    }


def emit_api_tests_from_har(har: Optional[str], out: Path) -> int:
    """Write ``test_api.py`` into the kit at ``out`` from a captured proxy HAR,
    returning the number of endpoints covered (0 when no HAR is given or it holds
    no modelled calls). Shared by both kit writers (``build_kit`` and the crawl
    CLI's ``write_kit``) so a crawl + capture yields UI *and* API tests."""
    if not har:
        return 0
    from types import SimpleNamespace

    from framework.api_analyzer.har import load_har_calls
    from framework.codegen.api_test import emit_api_tests
    from framework.codegen.source_api_adapter import base_url_from_har, har_calls_to_api_calls

    har_calls = load_har_calls(Path(har))
    api_calls = har_calls_to_api_calls(har_calls)
    if not api_calls:
        return 0
    app_model: Any = SimpleNamespace(api_calls={c.name: c for c in api_calls})
    for name, content in emit_api_tests(app_model, base_url=base_url_from_har(har_calls)).items():
        _write(out / name, content)
    return len(api_calls)


def emit_api_negative_from_har(har: Optional[str], out: Path) -> int:
    """Write ``test_api_security.py`` (negative-security API cases: missing-token,
    BOLA/IDOR, missing-field) from a captured HAR, returning the number of cases. Opt-in
    (the caller gates on ``config['fuzz']``); 0 when no HAR or no applicable case."""
    if not har:
        return 0
    from framework.api_analyzer.har import load_har_calls
    from framework.codegen.api_negative import emit_api_negative_tests
    from framework.codegen.source_api_adapter import base_url_from_har

    har_calls = load_har_calls(Path(har))
    files = emit_api_negative_tests(har_calls, base_url=base_url_from_har(har_calls))
    for name, content in files.items():
        _write(out / name, content)
    return len(files)


def emit_mock_from_har(har: Optional[str], out: Path) -> int:
    """Write the mock layer (``mock/mock_server.py`` + ``recordings.json`` + a
    README) into the kit from a captured proxy HAR, returning the number of routes
    recorded (0 when no HAR is given or it holds no responses). A deterministic
    replay of the traffic the crawl actually saw."""
    if not har:
        return 0
    from framework.api_analyzer.har import load_har_calls
    from framework.codegen.mock_server import build_recordings, emit_mock_server
    from framework.codegen.source_api_adapter import base_url_from_har

    har_calls = load_har_calls(Path(har))
    files = emit_mock_server(har_calls, base_url=base_url_from_har(har_calls))
    if not files:
        return 0
    for name, content in files.items():
        _write(out / "mock" / name, content)
    return len(build_recordings(har_calls))


def _attach_managed(driver: Any, managed: Any) -> None:
    """Tie a managed (auto-started) Appium server's lifetime to the driver, so the
    crawl's teardown stops it — see the finally in _crawl_and_seed."""
    if managed is not None:
        driver._managed_appium = managed


def _make_driver(config: Dict[str, Any]) -> Any:
    """Build a crawler driver from the config; returns (driver, owns_session).

    An Appium-driven crawl (iOS, or Android with driver=appium) gets a reachable server
    from ensure_appium, which auto-starts one on a free port when none is running (see
    framework.crawler.appium_server). Any server it starts is attached to the driver so
    _crawl_and_seed stops it afterwards; if the driver then fails to build, we stop it
    here rather than leak the process."""
    from framework.crawler.appium_server import ensure_appium

    package = config["package"]
    platform = config.get("platform", "android")
    server = config.get("server", "http://localhost:4723")
    if platform == "ios":
        server, managed = ensure_appium(server)
        try:
            from framework.crawler.appium_driver import IOSCrawlerDriver

            drv: Any = IOSCrawlerDriver(
                bundle_id=package,
                udid=config.get("udid"),
                device_name=config.get("device_name") or "iPhone 17",
                server=server,
                process_args=config.get("process_args"),
                answer_system_alerts=True,  # a crawl: get past a permission prompt (see the driver)
            )
        except BaseException:  # a Ctrl-C during the (long) WDA session start included
            if managed is not None:
                managed.stop()
            raise
        _attach_managed(drv, managed)
        return drv, True
    if config.get("driver") == "appium":
        server, managed = ensure_appium(server)
        try:
            from framework.crawler.appium_android import AndroidAppiumDriver
        except ImportError:  # not yet available on this checkout
            if managed is not None:
                managed.stop()
        else:
            try:
                drv = AndroidAppiumDriver(
                    app_package=package,
                    app_activity=config.get("app_activity"),
                    udid=config.get("udid"),
                    device_name=config.get("device_name") or "Android Device",
                    server=server,
                    extra_caps=config.get("extra_caps") or {},
                )
            except BaseException:  # a Ctrl-C during the session start included
                if managed is not None:
                    managed.stop()
                raise
            _attach_managed(drv, managed)
            return drv, True
    from framework.crawler.adb_driver import AdbCrawlerDriver

    # The device the user picked arrives as ``udid`` — the IDE plugin has no ``serial``
    # key at all — so reading only ``serial`` dropped the selection and every adb command
    # ran with no ``-s``: on a machine with two devices attached (an emulator plus a
    # phone) the whole crawl died with "more than one device/emulator". Resolve it the
    # way the rest of run_kit does (prepare_device, _android_crashes), and thread the
    # launch args through as the CLI's builder does, so the crawl — and the crawler's own
    # recovery relaunches — start the app the way the caller asked for.
    return (
        AdbCrawlerDriver(
            serial=config.get("serial") or config.get("udid"),
            launch_args=list(config.get("process_args") or []) or None,
        ),
        False,
    )


def _merge_results(into: CrawlResult, extra: CrawlResult) -> CrawlResult:
    """Fold a seed crawl's screens/transitions into the main result — union screens
    by fingerprint, append not-yet-seen transitions (keyed by src/label/dst since a
    CrawlElement isn't hashable), sum steps, and carry over the gates it passed, its restarts,
    the system alerts it answered and the ways back it saw."""
    # A seed cancelled or cut off by a device error truncates the whole map, and outranks a
    # main crawl's budget stop (see ``outranks``). A seed's own budget stop does not count: it
    # is the seed budget (seed_max_steps / seed_max_seconds), not the max_steps / max_seconds
    # the stop_reason tells the user to raise.
    if extra.stop_reason in ("cancelled", "device_error"):
        _escalate(into, extra.stop_reason, extra.ended_early)
    elif getattr(extra, "ended_early", None) and not getattr(into, "ended_early", None):
        into.ended_early = extra.ended_early
    for fingerprint, screen in extra.screens.items():
        into.screens.setdefault(fingerprint, screen)
    seen = {(src, el.label, dst) for src, el, dst in into.transitions}
    for t in extra.transitions:
        src, el, dst = t
        key = (src, el.label, dst)
        if key not in seen:
            into.transitions.append(t)  # preserve the transition's kind (tap/gate/probe)
            seen.add(key)
    into.steps += extra.steps
    # A seed crawl runs with the same waypoints and can pass a gate of its own. Dropping
    # what it learned left behind-auth screens untagged — omitted from the coverage
    # artifact's "Behind auth" list, and (when also reachable from the main entry)
    # generated without the auth prefix, i.e. red. Fire order is preserved; a Waypoint
    # isn't hashable, so dedup is by equality.
    into.gated |= extra.gated
    for waypoint in extra.auth_sequence:
        if waypoint not in into.auth_sequence:
            into.auth_sequence.append(waypoint)
    # A restart inside a seed crawl is one the kit must mention too; and the ways back (or the
    # Back that failed) it saw are evidence the structural invariants read.
    into.restarts.extend(extra.restarts)
    into.system_alerts.extend(a for a in extra.system_alerts if a not in into.system_alerts)
    into.back_returns.extend(p for p in dict.fromkeys(extra.back_returns) if p not in into.back_returns)
    into.returns_by_dismiss.extend(
        p for p in dict.fromkeys(extra.returns_by_dismiss) if p not in into.returns_by_dismiss
    )
    into.back_failed.extend(fp for fp in dict.fromkeys(extra.back_failed) if fp not in into.back_failed)
    # What the seed did not reach is not reached by the kit either — except what its own budget
    # left untried, for the same reason its budget stop is not the crawl's (see above).
    for gap in extra.not_explored:
        if gap.reason in BUDGET_STOPS:
            continue
        into.note_gap(gap.reason, gap.what, leads_to=gap.leads_to, after_restart=gap.after_restart)
        for where, count in gap.where.items():
            into.note_gap(gap.reason, gap.what, where, count, gap.leads_to, gap.after_restart)
    # A seed exists to reach what the tap walk could not: what it mapped is no longer a gap.
    into.forget_reached()
    if into.stop_reason == "explored" and into.not_explored:
        into.stop_reason = "explored_with_gaps"
    return into


def _escalate(result: CrawlResult, reason: str, ended_early: Optional[str]) -> None:
    """Make ``reason`` the crawl's stop_reason when it outranks the current one, its
    ended_early along with it — so the two never tell different stories."""
    if outranks(reason, result.stop_reason):
        result.stop_reason = reason
        result.ended_early = ended_early or result.ended_early


def _seed_deeplinks(
    config: Dict[str, Any],
    driver: Any,
    result: CrawlResult,
    waypoints: List[Any],
    cancel: Optional[threading.Event] = None,
) -> CrawlResult:
    """Open each configured/extracted deeplink as an extra crawl root and merge the
    screens it reaches into ``result`` — coverage a tap-only walk can't reach. No-op
    when there are no deeplinks or the driver can't open one. A set ``cancel`` stops
    seeding (and any seed crawl in flight) at its next step."""
    from framework.crawler.deeplinks import extract_deeplinks

    seeds = extract_deeplinks(config)
    if not seeds or not hasattr(driver, "open_url"):
        return result
    package = config["package"]
    steps = int(config.get("seed_max_steps", config.get("max_steps", 40)))
    depth = int(config.get("max_depth", 8))
    seconds = float(config.get("seed_max_seconds", 60) or 0)
    for uri in seeds:
        if cancel is not None and cancel.is_set():
            # Cancelled between seeds: the seeds left untried are unexplored, so the kit is
            # partial — flagged the way a cancel inside a crawl flags it (AppCrawler._cancelled).
            _escalate(result, "cancelled", f"cancelled by the user after {len(result.screens)} screen(s)")
            break
        try:
            if not driver.open_url(uri, package=package):
                continue  # opened a browser / another app, or failed — skip it
        except Exception:
            continue
        seeded = AppCrawler(
            driver,
            package,
            max_steps=steps,
            max_depth=depth,
            waypoints=waypoints,
            max_seconds=seconds,
            allow_destructive=bool(config.get("allow_destructive")),  # same safety mode as the main crawl
            should_stop=cancel.is_set if cancel is not None else None,
        ).crawl()
        result = _merge_results(result, seeded)
    return result


def _crawl(config: Dict[str, Any], driver: Any = None, cancel: Optional[threading.Event] = None) -> CrawlResult:
    """Crawl the app described by ``config`` (or use an injected ``driver``),
    passing any configured gates. Shared by run_kit and crawl_graph. Setting
    ``cancel`` ends the crawl at its next step, keeping the partial map (flagged
    ``ended_early``) — the daemon's kit/cancel."""
    owns = False
    if driver is None:
        driver, owns = _make_driver(config)
    try:
        # Gate-passing instructions (login/OTP/biometric/permission) as JSON dicts from
        # the CLI/plugin -> Waypoint objects, so the crawl explores behind gates. Inside the
        # try: a bad waypoint must still end the session and stop an auto-started Appium.
        from framework.crawler.waypoints import Waypoint

        waypoints = [Waypoint(**w) for w in config.get("waypoints") or []]
        # Opt-in device prep (grant permissions / reset state) before exploring;
        # self-gates on ``grant_permissions`` / ``reset_state`` and no-ops otherwise.
        from framework.devices.prepare import prepare_device

        prepare_device(config)
        result = AppCrawler(
            driver,
            config["package"],
            max_steps=int(config.get("max_steps", 40)),
            max_depth=int(config.get("max_depth", 8)),
            waypoints=waypoints,
            max_seconds=float(config.get("max_seconds", 0) or 0),
            max_novelty_gap=int(config.get("max_novelty_gap", 25)),
            # Sandbox mode (throwaway test app): the CLI's --allow-destructive. Dropping it
            # here made it a silent no-op for every daemon/MCP caller, who then got a crawl
            # that still skipped the controls they explicitly opted into.
            allow_destructive=bool(config.get("allow_destructive")),
            should_stop=cancel.is_set if cancel is not None else None,
            # Always a cold start: a crawl begun on whatever screen the app was left on (a kit's
            # last test) has another entry and other results each run.
            relaunch_on_start=True,
        ).crawl()
        # Extra entry way: seed the graph from deeplinks the UI walk can't reach.
        return _seed_deeplinks(config, driver, result, waypoints, cancel)
    finally:
        try:
            if owns and hasattr(driver, "quit"):
                driver.quit()
        finally:
            # Stop any Appium server we auto-started for this crawl (attached by _make_driver),
            # even if quitting the session failed.
            managed = getattr(driver, "_managed_appium", None)
            if managed is not None:
                managed.stop()


def _ios_crashes(config: Dict[str, Any], since: float) -> "List[tuple[str, bytes]]":
    """iOS crash reports (``.ips``) for the app that landed during the crawl window.

    Scans the standard DiagnosticReports locations (host + per-simulator) for
    ``<AppExecutable>-*.ips`` files newer than ``since``.
    """
    app = config.get("app_name") or str(config.get("package", "")).rsplit(".", 1)[-1]
    if not app:
        return []
    home = Path.home()
    roots = [home / "Library" / "Logs" / "DiagnosticReports"]
    udid = config.get("udid")
    if udid:
        roots.append(
            home
            / "Library"
            / "Developer"
            / "CoreSimulator"
            / "Devices"
            / udid
            / "data"
            / "Library"
            / "Logs"
            / "DiagnosticReports"
        )
    cutoff = since - 5.0  # the report lands a beat after the crash
    package = config.get("package")
    out: "List[tuple[str, bytes]]" = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for f in root.glob(f"{app}-*.ips"):
                if f.is_file() and f.stat().st_mtime >= cutoff:
                    data = f.read_bytes()
                    bundle = _ips_bundle(data)
                    if package and bundle and bundle != package:
                        continue  # another app whose executable has the same name
                    out.append((f.name, data))
        except OSError:
            continue
    return out


def _ips_bundle(data: bytes) -> Optional[str]:
    """The bundle id an ``.ips`` report names in its one-line JSON header, or None."""
    import json

    try:
        header = json.loads(data.split(b"\n", 1)[0])
    except ValueError:
        return None
    bundle = header.get("bundleID") if isinstance(header, dict) else None
    return bundle if isinstance(bundle, str) else None


# A ``logcat -v time`` line, "12-20 14:13:00.114 E/AndroidRuntime( 8264): ...": its PID.
_LOGCAT_PID = re.compile(r"^\d\d-\d\d \d\d:\d\d:\d\d\.\d+ [VDIWEFA]/[^(]*\(\s*(\d+)\):")


def _app_crash_logs(text: str, package: str) -> Dict[str, List[str]]:
    """The crash buffer's lines by PID, kept only for the processes of the app.

    The buffer holds every process's fatal exception, not just the app's: on a busy
    emulator the uiautomator dump tool's own ("Timeout while connecting UiAutomation")
    land there too, and kept whole they read as "the app crashed". A Java crash names
    its process in a ``Process: <name>, PID: <pid>`` line; a native one (NDK, Flutter,
    Hermes) is a tombstone, logged under crash_dump's PID, that names it as
    ``Cmdline: <name>`` and ``>>> <name> <<<``. The app's processes are the package and
    its ``<package>:<suffix>`` ones."""
    by_pid: Dict[str, List[str]] = {}
    for line in text.splitlines():
        match = _LOGCAT_PID.match(line)
        if match:
            by_pid.setdefault(match.group(1), []).append(line)
    name = rf"{re.escape(package)}(?::[^,\s<]+)?"
    own = re.compile(rf"\bProcess: {name}, PID: |\bCmdline: {name}\s*$|>>> {name} <<<")
    return {pid: lines for pid, lines in by_pid.items() if any(own.search(line) for line in lines)}


def _android_crashes(config: Dict[str, Any], since: float) -> "List[tuple[str, bytes]]":
    """Android crashes of the app from logcat's dedicated crash buffer, limited to the
    crawl window: one ``<package>-logcat-crash-<pid>.txt`` per crashed app process,
    nothing when only other processes crashed."""
    import subprocess
    import time

    serial = config.get("udid") or config.get("serial")
    package = config.get("package")
    if not serial or not package:
        return []  # no device to ask, or no telling whose crash it is
    since_arg = time.strftime("%m-%d %H:%M:%S.000", time.localtime(since))
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "logcat", "-b", "crash", "-d", "-v", "time", "-t", since_arg],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (subprocess.SubprocessError, OSError):
        return []
    stem = package.replace("/", "_")
    return [
        (f"{stem}-logcat-crash-{pid}.txt", ("\n".join(lines) + "\n").encode("utf-8"))
        for pid, lines in _app_crash_logs(r.stdout, package).items()
    ]


def _collect_crashes(config: Dict[str, Any], since: float) -> "List[tuple[str, bytes]]":
    """Crash artifacts the app dropped during the crawl, as ``(filename, bytes)``.

    A crash leaves the app but no test — so without this the kit silently loses the
    single most useful signal ("it crashed on screen N"). iOS reads ``.ips`` reports;
    Android reads logcat's crash buffer. Best-effort: any error yields no crashes
    rather than failing the kit.
    """
    platform = config.get("platform", "android")
    try:
        if platform == "ios":
            return _ios_crashes(config, since)
        if platform == "android":
            return _android_crashes(config, since)
    except Exception:
        return []
    return []


def run_kit(config: Dict[str, Any], driver: Any = None, cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
    """Crawl the app described by ``config`` (or use an injected ``driver``) and
    build the kit. The one call the CLI and the IDE plugin both drive.

    Also collects any crash the app dropped during the crawl (iOS ``.ips`` reports
    or Android logcat crashes) into the kit's ``crashes/`` folder, so "the app
    crashed while crawling" is a first-class artifact rather than a silent gap.
    """
    import time

    # Resolve the Android SDK onto PATH (a GUI-launched engine gets a minimal PATH
    # without adb/emulator); a no-op when already present or on iOS-only setups.
    from framework.devices.android_sdk import ensure_tooling_on_path

    ensure_tooling_on_path()

    started = time.time()
    # Opt-in (#312): capture the app's HTTP traffic during the crawl, so the kit gets API
    # tests from it — no external proxy/HAR needed.
    with network_capture_for(config) as capture:
        result = _crawl(config, driver, cancel)
    # Asked while the app is still up: an installed Flutter app given with no source or build
    # shows its FlutterView only in its running view hierarchy. Only of a named device, as the
    # crash collection below (no telling which device an unnamed one is).
    from framework.crawler import flutter_detect

    serial = config.get("serial") or config.get("udid")
    android = config.get("platform", "android") == "android"
    if android and serial and flutter_detect.flutter_on_device(serial, config["package"]):
        result = flutter_detect.as_flutter(result)
    config = _with_installed_namespace(config, android and bool(serial))
    captured = capture.captured if capture is not None else None
    if captured and not config.get("har"):
        config = {**config, "har": captured}
    summary = build_kit(result, config)
    if capture is not None:
        summary["network_capture"] = {"har": captured, "note": capture.instructions}

    crashes = _collect_crashes(config, started)
    if crashes:
        dest = Path(config.get("output", "crawl-kit")) / "crashes"
        dest.mkdir(parents=True, exist_ok=True)
        for name, data in crashes:
            try:
                (dest / name).write_bytes(data)
            except OSError:
                pass
        _attach_crash_file(summary, crashes, dest)
    summary["crashes"] = len(crashes)
    return summary


def _with_installed_namespace(config: Dict[str, Any], on_device: bool) -> Dict[str, Any]:
    """``config`` with the ``namespace`` the Espresso kit imports R from, read off the installed
    app, when the kit is wanted and neither the source nor the build tells: the IDE and the CLI
    crawl an installed app (R is not in the installed package when the build adds an
    ``applicationIdSuffix``). Else ``config`` itself."""
    from framework.devices import app_metadata

    if not (on_device and "kotlin_espresso" in (config.get("targets") or [])):
        return config
    if app_metadata.android_namespace(config):
        return config
    serial = config.get("serial") or config.get("udid")
    namespace = app_metadata.r_package_on_device(serial, config["package"])
    return {**config, "namespace": namespace} if namespace else config


def _attach_crash_file(summary: Dict[str, Any], crashes: "List[tuple[str, bytes]]", dest: Path) -> None:
    """Point each crash defect at the crash log the app left, in the summary and defects.json.

    Only when the crawl left exactly one: a crash report carries no tap, so with several
    there is no telling which defect left which — a wrong log is worse than none."""
    if len(crashes) != 1 or not summary.get("defects"):
        return
    import json

    from framework.crawler.kit_readme import defects_json

    crash_file = dest / crashes[0][0]
    path = Path(summary["defects_file"])
    on_disk = json.loads(path.read_text(encoding="utf-8"))  # kit-relative, unlike the summary's
    for stored, record in zip(on_disk, summary["defects"]):
        if record["kind"] == "crash":
            stored["crash_file"] = f"crashes/{crash_file.name}"
            record["crash_file"] = str(crash_file.absolute())
    _write(path, defects_json(on_disk))


def run_kits(
    configs: List[Dict[str, Any]], parallel: bool = True, cancel: Optional[threading.Event] = None
) -> List[Dict[str, Any]]:
    """Build a kit for each config — one crawl per app, so a project's Android and iOS
    apps (or several apps in a monorepo) generate in a single action. ``parallel`` runs
    configs on *distinct* devices at once (bounded pool); configs that resolve to the same
    device run one after another either way, since two crawls of one device interleave and
    corrupt each other. A config that fails yields an error entry instead of sinking the
    whole batch, so a bad app doesn't lose the others' kits."""
    if not configs:
        return []

    configs = _isolate_colliding_outputs(configs)

    def _one(config: Dict[str, Any]) -> Dict[str, Any]:
        if cancel is not None and cancel.is_set():
            # Cancelled before this app's turn: don't boot a driver just to stop it.
            return {
                "package": config.get("package", ""),
                "error": "cancelled before it started",
                "screens": 0,
                "cases": 0,
            }
        try:
            return run_kit(config, cancel=cancel)
        except Exception as exc:  # one app's failure must not kill the rest of the batch
            return {"package": config.get("package", ""), "error": str(exc), "screens": 0, "cases": 0}

    if not parallel or len(configs) == 1:
        return [_one(c) for c in configs]

    # Configs that drive the SAME device must never crawl at once: their taps and dumps
    # interleave, so each crawler reads a screen the other has already navigated away from
    # — corrupt graphs reported as success, and coordinate taps computed from a stale
    # screen (a control the safety classifier never vetted). Group by device — an unset
    # serial/udid means "the one attached device", the same device for every config that
    # omits it — and run each group in order; the pool spans distinct devices only.
    groups: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {}
    for i, config in enumerate(configs):
        groups.setdefault(_device_key(config), []).append((i, config))
    if len(groups) == 1:
        return [_one(c) for c in configs]

    from concurrent.futures import ThreadPoolExecutor

    def _sequentially(group: List[Tuple[int, Dict[str, Any]]]) -> List[Tuple[int, Dict[str, Any]]]:
        return [(i, _one(c)) for i, c in group]

    with ThreadPoolExecutor(max_workers=min(4, len(groups))) as pool:
        done = [pair for batch in pool.map(_sequentially, groups.values()) for pair in batch]
    return [summary for _, summary in sorted(done, key=lambda pair: pair[0])]  # back in config order


def _device_key(config: Dict[str, Any]) -> str:
    """The device a config will actually drive, resolved the way :func:`_make_driver` does:
    the udid for an Appium session (iOS, or Android with ``driver: appium``), and ``serial``
    or ``udid`` — whichever the config carries — on the adb path. An empty key is not "no
    device" but "whichever device is attached", i.e. the same one for every config that
    omits it."""
    if config.get("platform") == "ios" or config.get("driver") == "appium":
        return str(config.get("udid") or "")
    return str(config.get("serial") or config.get("udid") or "")


def _safe_dir(name: str) -> str:
    """A filesystem-safe directory name."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def _isolate_colliding_outputs(configs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Give each config its own output dir when several would otherwise write to the same
    one. ``run_kit`` writes a kit's files into ``config["output"]`` (default ``crawl-kit``),
    so two configs sharing an output dir would overwrite each other — silently interleaved
    when run in parallel, last-wins when sequential. Configs that already have distinct
    outputs (the usual case — the IDE gives each app its own subdir) are returned unchanged.

    Clashes are detected on the resolved path, so "kit" and "./kit" (one directory) count as
    one, and the isolated subdir falls back from the package name to the device and then to
    the config's position — the same app crawled on two devices shares a package, so naming
    the subdir after it alone left both kits in the very same directory."""
    keys = [str(Path(str(c.get("output", "crawl-kit"))).resolve()) for c in configs]
    clashing = {key for key, count in Counter(keys).items() if count > 1}
    if not clashing:
        return configs

    names = [_safe_dir(str(c.get("package") or f"app{i}")) for i, c in enumerate(configs)]
    shared = {pair for pair, count in Counter(zip(keys, names)).items() if count > 1}

    isolated: List[Dict[str, Any]] = []
    taken = {key for key in keys if key not in clashing}
    for i, (config, key, name) in enumerate(zip(configs, keys, names)):
        if key not in clashing:
            isolated.append(config)
            continue
        if (key, name) in shared:  # same app, two devices — the package alone names both
            name = f"{name}-{_safe_dir(_device_key(config)) or i}"
        out = Path(str(config.get("output", "crawl-kit")))
        path = out / name
        if str(path.resolve()) in taken:  # even the device repeats — fall back to the position
            path = out / f"{name}-{i}"
        taken.add(str(path.resolve()))
        isolated.append({**config, "output": str(path)})
    return isolated


def crawl_graph(config: Dict[str, Any], driver: Any = None, cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
    """Crawl and return just the interaction graph as a dict — the IDE plugin's
    ``flow/getGraph``, with no files written."""
    from framework.crawler.graph import build_graph

    return build_graph(_crawl(config, driver, cancel), config.get("package", "")).to_dict()


def build_cross_platform_kit(
    results: Dict[str, Tuple[CrawlResult, Dict[str, Any]]], output: str, targets: List[str]
) -> Dict[str, Any]:
    """One kit for both platforms from an Android and an iOS crawl of the same app. Device-free.

    Each platform's reports (inventory, graph, invariants, defects, coverage) go under
    ``platforms/<platform>/``; the tests of every target are rendered ONCE from the merged model
    (:func:`framework.codegen.cross_platform.merge_platform_models`) and pick their platform at
    run time (``MOBISCOUT_PLATFORM``). A target with no cross-platform form is named in
    ``generation-report.md`` and the summary's ``errors``, never silently dropped."""
    from framework.codegen.cross_platform import merge_platform_models
    from framework.codegen.framework_model import build_framework_model
    from framework.crawler.credentials import without_credentials
    from framework.codegen.ir import TargetRefused
    from framework.crawler.page_kit import (
        cross_platform_renderer,
        generation_error_note,
        generation_report,
        refused_note,
    )
    from framework.licensing import allow_targets, cap_screens, cap_tests

    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)
    from framework.crawler.graph import defect_reports
    from framework.crawler.kit_readme import (
        absolute_records,
        cross_platform_readme,
        defect_records,
        defect_tests,
        defects_json,
        kit_credentials,
        primary_test,
    )

    reports: Dict[str, Dict[str, Any]] = {}
    models = {}
    findings: Dict[str, List[Dict[str, Optional[str]]]] = {}
    for platform, (result, config) in results.items():
        result = without_credentials(result, config.get("waypoints"))  # as build_kit does, for the merged tests
        reports[platform] = build_kit(result, {**config, "output": str(out / "platforms" / platform), "tests": False})
        capped = _cap_screens(result, cap_screens(len(result.screens)))
        model = build_test_model(
            capped,
            app_package=config["package"],
            app_activity=config.get("app_activity"),
            launch_args=config.get("process_args"),
            waypoints=config.get("waypoints"),
            fuzz=bool(config.get("fuzz")),
        )
        model.cases = model.cases[: cap_tests(len(model.cases))]
        models[platform] = build_framework_model(capped, model, config["package"])
        findings[platform] = defect_reports(capped, config["package"])
    fm = merge_platform_models(models)

    written: List[str] = []
    rendered: Dict[str, Dict[str, str]] = {}
    errors: Dict[str, str] = {}
    refused: Dict[str, str] = {}  # targets that do not render these apps by design: not errors
    for target in allow_targets([t for t in targets if t] or _DEFAULT_TARGETS):
        render = cross_platform_renderer(target)
        if render is None:
            errors[target] = "has no cross-platform form; generate it per platform"
            continue
        try:
            files = render(fm)
        except TargetRefused as exc:  # a Flutter app a kit has no finder for: by design, as build_kit says
            refused[target] = str(exc)
            _write(out / target / "NOT_GENERATED.md", refused_note(target, refused[target]))
            continue
        except Exception as exc:  # one target's failure must not cost the kit the others
            errors[target] = f"{type(exc).__name__}: {exc}"
            _write(out / target / "GENERATION_ERROR.md", generation_error_note(target, errors[target]))
            continue
        for rel, content in files.items():
            _write(out / target / rel, content)
        written.append(target)
        rendered[target] = files
    _write(out / "generation-report.md", generation_report(fm, errors, refused=refused))
    # The README below names the sign-in variables the merged tests read: their values, in .env.
    _write_kit_env(
        out,
        rendered,
        [
            w
            for r, c in results.values()
            for w in [*(c.get("waypoints") or []), *(getattr(r, "auth_sequence", None) or [])]
        ],
    )

    # The tests are merged here, so this is where each platform's defects meet their tests.
    defects = [
        d
        for p, found in findings.items()
        for d in defect_records(found, fm, rendered, platform=p, pages=models[p].pages)
    ]
    _write(out / "defects.json", defects_json(defects))
    _write(
        out / "README.md",
        cross_platform_readme(
            platforms=reports,
            cases=len(fm.scenarios),
            targets=written,
            defects=defects,
            defect_tests=defect_tests(rendered, fm),
            not_generated=len(fm.skipped),
            errors=errors,
            out=out,
            credentials=kit_credentials(rendered),
            launch_args={p: app.launch_args for p, app in fm.apps.items()},
            refused=refused,
        ),
    )
    first_test = primary_test(rendered, fm)

    return {
        "cross_platform": True,
        "platforms": reports,
        "screens": sum(r["screens"] for r in reports.values()),
        "transitions": sum(r["transitions"] for r in reports.values()),
        "cases": len(fm.scenarios),
        "defects": absolute_records(defects, out),  # each with its ``platform``
        "defects_file": str((out / "defects.json").absolute()),
        "readme": str((out / "README.md").absolute()),
        "primary_test": str((out / first_test).absolute()) if first_test else None,
        "not_generated": len(fm.skipped),
        "errors": errors,
        "refused": refused,
        "targets": written,
        "style": "pom",
        "scaffolded": None,
        "output": str(out.absolute()),
    }


def run_cross_platform_kit(
    configs: List[Dict[str, Any]],
    drivers: Optional[Dict[str, Any]] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Crawl the Android and the iOS app of one project (at the same time — they are on
    different devices) and build ONE kit for both: :func:`build_cross_platform_kit`.

    ``configs``: exactly one kit config per platform; the Android one's ``output`` and
    ``targets`` name the kit. ``drivers`` injects a driver per platform (tests)."""
    by_platform = {str(c.get("platform", "android")).lower(): c for c in configs}
    if len(configs) != 2 or set(by_platform) != {"android", "ios"}:
        raise ValueError("a cross-platform kit needs exactly one Android and one iOS app config")
    from concurrent.futures import ThreadPoolExecutor

    from framework.devices.android_sdk import ensure_tooling_on_path

    ensure_tooling_on_path()
    order = ["android", "ios"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        crawls = dict(zip(order, pool.map(lambda p: _crawl(by_platform[p], (drivers or {}).get(p), cancel), order)))
    primary = by_platform["android"]
    return build_cross_platform_kit(
        {p: (crawls[p], by_platform[p]) for p in order},
        output=str(primary.get("output", "crawl-kit")),
        targets=list(primary.get("targets") or _DEFAULT_TARGETS),
    )


def network_capture_for(config: Dict[str, Any]) -> Any:
    """The network capture for a crawl when ``capture_network`` is on (a
    :class:`framework.crawler.network_capture.NetworkCapture` writing ``<output>/network.har``),
    else a no-op context yielding None."""
    from contextlib import nullcontext

    if not config.get("capture_network"):
        return nullcontext(None)
    from framework.crawler.network_capture import NetworkCapture

    platform = str(config.get("platform", "android")).lower()
    return NetworkCapture(
        Path(config.get("output", "crawl-kit")) / "network.har",
        platform=platform,
        serial=config.get("serial") or (config.get("udid") if platform == "android" else None),
    )

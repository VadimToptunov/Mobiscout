"""Service layer for ``mobiscout crawl``.

The orchestration — opening a crawler driver, getting the app to the foreground,
and writing the kit artifacts — lives here as plain functions so it is unit
-testable without a terminal (no ``click`` printing, no ``click.Abort``). The
command in :mod:`framework.cli.crawl_commands` stays a thin parse → call → print
shell: it turns these results into rich output and exit codes.

Failures a user needs to see are raised as :class:`CrawlServiceError` with a
ready-to-print message; the command catches it and aborts.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from framework.domain import MobiscoutError
from framework.utils.logger import get_logger

logger = get_logger(__name__)


class CrawlServiceError(MobiscoutError):
    """A user-facing failure while setting up or running a crawl.

    The message is already phrased for the tester (it names the likely cause and
    the fix); the command prints it verbatim and aborts.
    """


def preflight_or_raise(platform: str, driver: str, server: str) -> List[str]:
    """Run the environment preflight *before* opening a session and fail fast.

    The Appium path (iOS, or Android over the ``appium`` driver) needs a server and
    an SDK; a missing one otherwise surfaces only as an opaque session timeout deep
    inside the driver. Running :func:`framework.health.preflight.preflight` up front
    turns that into an immediate, actionable error.

    Args:
        platform: ``"android"`` or ``"ios"``.
        driver: Android UI backend — ``"adb"`` or ``"appium"``.
        server: Appium server URL to probe.

    Returns:
        The warn-level check details (non-fatal) for the caller to log.

    Raises:
        CrawlServiceError: If any check is a hard failure, with the combined
            actionable messages (name, detail, and fix per failed check).
    """
    from framework.health.preflight import preflight

    results = preflight(platform, driver, server)
    failures = [r for r in results if r.level == "fail"]
    if failures:
        lines = []
        for r in failures:
            line = f"{r.name}: {r.detail}"
            if r.fix:
                line += f"\n    Fix: {r.fix}"
            lines.append("  - " + line)
        raise CrawlServiceError("Preflight failed before opening a session:\n" + "\n".join(lines))
    return [r.detail + (f" (fix: {r.fix})" if r.fix else "") for r in results if r.level == "warn"]


def uninstall_app(*, platform: str, package: str, serial: Optional[str], udid: Optional[str]) -> Tuple[bool, str]:
    """Remove the app under test from the device after a crawl (opt-in cleanup).

    Uses ``adb -s <serial> uninstall <pkg>`` for Android and
    ``xcrun simctl uninstall <udid> <bundleid>`` for iOS. Never raises for an
    uninstall failure — the caller logs the message as a warning; a failed cleanup
    must not fail the crawl.

    Args:
        platform: ``"android"`` or ``"ios"``.
        package: Android package or iOS bundle id to remove.
        serial: adb device serial (Android); omitted from the command when None.
        udid: Simulator/device UDID (iOS); defaults to ``booted`` when None.

    Returns:
        ``(ok, message)`` — ``ok`` True on a clean removal, else a phrased reason.
    """
    if platform == "ios":
        cmd = ["xcrun", "simctl", "uninstall", udid or "booted", package]
    else:
        cmd = ["adb"]
        if serial:
            cmd += ["-s", serial]
        cmd += ["uninstall", package]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"Could not uninstall {package}: {e}"
    # adb prints "Failure ..." to stdout while still exiting 0, so check both.
    if proc.returncode == 0 and "Failure" not in (proc.stdout or ""):
        return True, f"Uninstalled {package} from the device."
    detail = (proc.stderr or "").strip() or (proc.stdout or "").strip() or f"exit code {proc.returncode}"
    return False, f"Could not uninstall {package}: {detail}"


@dataclass
class ForegroundCheck:
    """Outcome of trying to get the app under test to the foreground.

    Attributes:
        ok: True if the app is now the foreground package.
        current: The foreground package actually observed (last read).
        found: The foreground package seen *before* any launch attempt.
        launched: True if we invoked the driver's ``launch`` to get it there.
        hint: A copy-pasteable manual-launch command, set only when ``ok`` is False.
    """

    ok: bool
    current: str
    found: str
    launched: bool = False
    hint: str = ""


@dataclass
class KitReport:
    """What :func:`write_kit` produced, for the command to narrate.

    Attributes:
        info: Ordered human-readable lines about artifacts written.
        warnings: Non-fatal problems (e.g. an unknown codegen target skipped).
        no_tests: True if there were no locatable elements, so no tests were emitted.
    """

    info: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    no_tests: bool = False


def build_crawl_driver(
    *,
    package: str,
    platform: str,
    driver: str,
    serial: Optional[str],
    udid: Optional[str],
    device_name: Optional[str],
    server: str,
    extra_caps: dict,
    launch_args: Tuple[str, ...],
    app_activity: Optional[str],
) -> Tuple[Any, Optional[Any]]:
    """Open the crawler driver for the requested platform/backend.

    Args:
        package: Android package or iOS bundle id under test.
        platform: ``"android"`` or ``"ios"``.
        driver: Android UI backend — ``"adb"`` (no server) or ``"appium"``.
        serial: adb device serial (Android/adb path).
        udid: Device/simulator UDID for an Appium session.
        device_name: Device name for the Appium session (defaulted per platform).
        server: Appium server URL.
        extra_caps: Extra Appium capabilities (KEY=VALUE already parsed).
        launch_args: iOS launch arguments passed to the app on start.
        app_activity: Android entry activity (Appium path).

    Returns:
        A ``(crawl_driver, appium_session)`` pair. ``appium_session`` is the same
        object when an Appium-owned session must be ``quit()`` at the end, else None.

    Raises:
        CrawlServiceError: If an Appium session could not be opened.
    """
    from framework.crawler import AdbCrawlerDriver, AndroidAppiumDriver, IOSCrawlerDriver

    # When the chosen path needs a server (iOS, or Android over Appium), auto-start a
    # local Appium if none is reachable — the same behaviour the daemon/plugin path
    # already has (ensure_appium) — so `mobiscout crawl --driver appium` (and iOS)
    # works without a manually-started server, instead of aborting the preflight on
    # "No Appium server reachable". A remote hub that's down, or Appium not installed,
    # still raises an actionable error. `managed` is the process we started (if any);
    # it is attached to the driver so the caller stops it when the crawl ends.
    managed: Optional[Any] = None
    if platform == "ios" or driver == "appium":
        if driver == "appium":
            # Self-heal ANDROID_HOME in OUR environment BEFORE we (maybe) auto-start
            # Appium, so the server we spawn inherits it and UiAutomator2 can find the
            # SDK. A user's own already-running server can't be fixed this way — the
            # deeper handler below detects that and tells them how to relaunch it.
            from framework.health.preflight import ensure_android_home

            ensure_android_home()

        from framework.crawler.appium_server import ensure_appium
        from framework.crawler.errors import CrawlerDriverError

        try:
            server, managed = ensure_appium(server)
        except CrawlerDriverError as e:
            raise CrawlServiceError(str(e))
        # The preflight then confirms the rest of the environment (SDK, driver) against
        # the now-reachable server.
        for warning in preflight_or_raise(platform, driver, server):
            logger.warning("Preflight warning: %s", warning)

    if platform == "ios":
        try:
            crawl_driver: Any = IOSCrawlerDriver(
                bundle_id=package,
                udid=udid,
                device_name=device_name or "iPhone 17",
                server=server,
                process_args=list(launch_args) or None,
                answer_system_alerts=True,  # a crawl: get past a permission prompt (see the driver)
            )
        except Exception as e:
            if managed is not None:
                managed.stop()
            raise CrawlServiceError(
                f"Could not open an Appium iOS session ({e}). Is the Appium server running at {server}?"
            )
        if managed is not None:
            crawl_driver._managed_appium = managed
        return crawl_driver, crawl_driver

    if driver == "appium":
        from framework.health.preflight import resolve_android_home

        # ANDROID_HOME was already self-healed above (before any auto-start), so the
        # adb subprocesses this session spawns — and an Appium we started ourselves —
        # inherit it. resolve_android_home stays for the error path below.
        try:
            crawl_driver = AndroidAppiumDriver(
                app_package=package,
                app_activity=app_activity,
                udid=udid,
                device_name=device_name or "Android Device",
                server=server,
                extra_caps=extra_caps,
            )
        except Exception as e:
            if managed is not None:
                managed.stop()
            # The classic dead-end: the running Appium server has no ANDROID_HOME,
            # so UiAutomator2 fails deep with an opaque error. Detect the SDK here
            # and tell the tester exactly how to relaunch the server.
            text = str(e)
            if "ANDROID_HOME" in text or "ANDROID_SDK_ROOT" in text:
                detected = resolve_android_home()
                if detected:
                    raise CrawlServiceError(
                        f"The Appium server has no ANDROID_HOME. Detected an Android SDK at "
                        f"{detected}. Restart Appium with ANDROID_HOME={detected} "
                        f"(e.g. `ANDROID_HOME={detected} appium`)."
                    )
                raise CrawlServiceError(
                    "The Appium server has no ANDROID_HOME and no Android SDK was found on "
                    "this machine. Install the Android SDK and restart Appium with "
                    "ANDROID_HOME set to its path (e.g. `ANDROID_HOME=/path/to/sdk appium`)."
                )
            raise CrawlServiceError(
                f"Could not open an Appium Android session ({e}). Is the Appium server running at {server}?"
            )
        if managed is not None:
            crawl_driver._managed_appium = managed
        return crawl_driver, crawl_driver

    return AdbCrawlerDriver(serial=serial, launch_args=list(launch_args) or None), None


def ensure_foreground(crawl_driver: Any, package: str, platform: str) -> ForegroundCheck:
    """Make sure the app under test is the foreground app, launching it if we can.

    A capricious device often has the app not-yet-foreground (slow launch, splash,
    a stuck prior app). If the driver exposes ``launch`` we try it ourselves and
    re-check, so the crawl doesn't need a manual pre-launch every run.

    Args:
        crawl_driver: The driver to query/launch through.
        package: The package/bundle id that should be in the foreground.
        platform: ``"android"`` or ``"ios"`` — selects the manual-launch hint.

    Returns:
        A :class:`ForegroundCheck` describing what happened; ``ok`` False means the
        app never came forward and ``hint`` holds a manual command to try.
    """
    found = crawl_driver.current_package()
    if found == package:
        return ForegroundCheck(ok=True, current=found, found=found)

    launched = False
    launch = getattr(crawl_driver, "launch", None)
    current = found
    if callable(launch):
        launch(package)
        launched = True
        current = crawl_driver.current_package()

    if current == package:
        return ForegroundCheck(ok=True, current=current, found=found, launched=launched)

    hint = (
        f"adb shell monkey -p {package} -c android.intent.category.LAUNCHER 1"
        if platform == "android"
        else f"xcrun simctl launch booted {package}"
    )
    return ForegroundCheck(ok=False, current=current, found=found, launched=launched, hint=hint)


def _write_coverage(out: Path, package: str, result: Any, graph: Any, model: Any) -> Tuple[List[str], Any]:
    """Write coverage.md / coverage.json; return the lines to show in the summary and the
    report (the kit README reads it).

    Computed from the FULL model, before any diff filtering, so it describes the whole
    crawl rather than the delta.
    """
    from framework.crawler.coverage_report import build_coverage, locator_advice

    coverage = build_coverage(result, graph, model)
    advice = locator_advice(model.toolkit, model.platform.value, result)
    (out / "coverage.md").write_text(coverage.to_markdown(package, advice), encoding="utf-8", newline="\n")
    (out / "coverage.json").write_text(coverage.to_json(), encoding="utf-8", newline="\n")
    if not coverage.elements_total:  # 0/0 is nothing to measure, not 0%
        lines = [f"Coverage: nothing to measure, the crawl found no interactive element (see {out / 'coverage.md'})"]
    else:
        # With a "not reached" ledger, both numbers are of the screens mapped, not of the app.
        mapped = " of the screens the crawl mapped, not the whole app" if coverage.not_explored else ""
        lines = [
            f"Coverage{mapped}: {coverage.screens_tested}/{coverage.screens_total} screens, "
            f"{coverage.element_coverage_pct()}% of elements (see {out / 'coverage.md'})",
            f"Targetable: {coverage.targetability_pct()}% of interactive elements carry a stable id "
            f"({coverage.elements_targetable}/{coverage.elements_total}); the rest are located by text",
        ]
    return lines + [ln for ln in (_locator_advice_line(advice, model.platform.value),) if ln], coverage


def _locator_advice_line(advice: str, platform: str) -> str:
    """One-line locator guidance for the CLI summary, or "" when none applies.

    Neither toolkit gives the crawl a stable id of its own, so the kit locates by visible
    caption — which breaks on a copy change or a translation. coverage.md carries the long
    form; this is the version the user sees right after the numbers, because that is where
    they decide whether to act on it.
    """
    if not advice:
        return ""
    from framework.crawler.coverage_report import COMPOSE_TESTTAG_DOCS, IOS_A11Y_DOCS

    if platform.lower() == "ios":
        return (
            "iOS: most controls expose no accessibility identifier, so tests locate by visible "
            f'label. Add .accessibilityIdentifier("...") for stable locators — {IOS_A11Y_DOCS}'
        )
    return (
        "Jetpack Compose: tests locate by text/content-description. For stable locators add "
        "Modifier.testTag(...) and set testTagsAsResourceId = true in the DEBUG/test variant "
        f"only — {COMPOSE_TESTTAG_DOCS}"
    )


def _write_files(root: Path, files: dict) -> None:
    """Write ``files`` (relative path -> content) under ``root``, creating directories."""
    for rel, content in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n")


def _emit_targets(
    requested: List[str],
    target_ids: set,
    style: str,
    result: Any,
    model: Any,
    package: str,
    out: Path,
    report: Any,
    rendered: Dict[str, Dict[str, str]],
) -> Tuple[set, Any, Dict[str, str], Dict[str, str]]:
    """Write each requested target's tests under ``out/<target>/`` — a Page-Object framework
    when ``style == "pom"`` and the target has one, else the flat emitter — recording each
    written target's files in ``rendered``. Returns the targets written as frameworks (each is
    already a runnable project with its own build file, so the scaffold step skips them), the
    framework model (None for a flat kit), the targets that failed, and those not generated for
    this app by design (each with why)."""
    from framework.codegen.ir import TargetRefused
    from framework.crawler.page_kit import (
        generation_error_note,
        generation_report,
        refused_note,
        target_files,
        target_skips,
    )

    framework_targets: set = set()
    errors: Dict[str, str] = {}
    refused: Dict[str, str] = {}
    for target in requested:
        if target not in target_ids:
            report.warnings.append(f"Unknown target '{target}'. Available: {', '.join(sorted(target_ids))}")
            continue
        try:
            files, is_framework = target_files(target, result, model, package, style == "pom")
        except TargetRefused as exc:
            refused[target] = str(exc)
            _write_files(out / target, {"NOT_GENERATED.md": refused_note(target, refused[target])})
            report.info.append(f"{target} not generated, by design: {refused[target]}")
            continue
        except Exception as exc:  # one target's failure must not cost the kit the others
            errors[target] = f"{type(exc).__name__}: {exc}"
            _write_files(out / target, {"GENERATION_ERROR.md": generation_error_note(target, errors[target])})
            report.warnings.append(f"{target} failed to generate ({errors[target]}); the other targets are unaffected")
            continue
        if not files:
            report.warnings.append(f"No tests for {target}: the crawl found no testable screens.")
            continue
        _write_files(out / target, files)
        rendered[target] = files
        if is_framework:
            framework_targets.add(target)
            report.info.append(f"Framework ({target}, Page Objects + base test + tests): {out / target}")
        else:
            report.info.append(f"Tests ({target}): {out / target}")
    fm = _framework_model(result, model, package) if style == "pom" and model.cases else None
    skips = target_skips(fm, model.toolkit, framework_targets)
    _write_files(out, {"generation-report.md": generation_report(fm, errors, skips, refused)})
    if fm is not None and fm.skipped:
        report.warnings.append(f"{len(fm.skipped)} scenario(s) could not be generated: {out / 'generation-report.md'}")
    return framework_targets, fm, errors, refused


def _framework_model(result: Any, model: Any, package: str) -> Any:
    """The Page-Object framework model, for the generation report — None if it cannot be
    built (the targets already reported that failure)."""
    from framework.codegen.framework_model import build_framework_model

    try:
        return build_framework_model(result, model, package)
    except Exception:
        return None


def write_kit(
    *,
    result: Any,
    output: str,
    package: str,
    targets: str,
    style: str,
    scaffold: bool,
    server: str,
    app_activity: Optional[str],
    launch_args: Tuple[str, ...],
    assert_values: bool = False,
    har: Optional[str] = None,
    fuzz: bool = False,
    diff: bool = False,
    baseline: Optional[str] = None,
    only_changed: bool = False,
    udid: Optional[str] = None,
    namespace: Optional[str] = None,
) -> KitReport:
    """Write every artifact of a crawl kit to ``output`` and report what was written.

    Produces, under ``output``: the element inventory (Markdown + JSON), the
    interaction graph (Mermaid + DOT + JSON), the generated tests for each
    requested codegen target (flat files, or a Page-Object framework layout when
    ``style == "pom"``), and — if ``scaffold`` — a runnable project shell.

    Args:
        result: The :class:`CrawlResult` from the crawl.
        output: Destination directory (created if missing).
        package: App package/bundle id (labels the inventory and test setup).
        targets: Comma-separated codegen target ids.
        style: ``"flat"`` (standalone files) or ``"pom"`` (Page-Object framework).
        scaffold: Also write a runnable project shell around the tests.
        server: Appium server URL baked into a scaffolded project's config.
        app_activity: Android entry activity for the generated test setup.
        launch_args: iOS launch arguments recorded into the generated test setup.
        assert_values: Also pin observed static text values (TEXT_EQUALS) in the
            generated state tests. Opt-in; off keeps output VISIBLE-only.
        udid: The device the crawl ran on, named in the README's run instructions.
        namespace: Android: the package the app's R class is in (the Espresso kit imports it),
            when it is not the installed package; None: assume the installed package.

    Returns:
        A :class:`KitReport` with info lines, non-fatal warnings, and whether tests
        were skipped for lack of locatable elements.
    """
    from framework.codegen import available_targets
    from framework.crawler import build_test_model
    from framework.crawler.page_kit import FRAMEWORK_ONLY_TARGETS
    from framework.crawler.graph import build_graph, findings_markdown, screens_text, to_dot, to_json, to_mermaid
    from framework.crawler.report import inventory_json_str, inventory_markdown
    from framework.crawler.pipeline import _cap_screens  # noqa: WPS437 — shared quota trim
    from framework.licensing import allow_targets, cap_screens, cap_tests

    report = KitReport()
    out = Path(output)
    out.mkdir(parents=True, exist_ok=True)

    # Entitlement quota, same as the daemon's build_kit: trim the crawl to the tier's
    # screen limit up front so inventory, graph and model are built from one capped set.
    # Without this the CLI kit ignored a limit the IDE path enforces. No-op when unlimited.
    result = _cap_screens(result, cap_screens(len(result.screens)))
    # The sign-in the crawl passed belongs in the kit's .env only (see below): a value the app
    # showed back ("Signed in as <user>") is blanked before any report or test, as build_kit does.
    from framework.crawler.credentials import without_credentials

    result = without_credentials(result, getattr(result, "auth_sequence", None))

    # Build the interaction graph once and thread it through inventory, the graph
    # writers, and the test model (which would otherwise rebuild it several times).
    # Deterministic for a given result, so every artifact is byte-identical.
    graph = build_graph(result, package)

    # 1) Element inventory (Markdown + JSON) — the tester-facing map.
    (out / "inventory.md").write_text(inventory_markdown(result, package, graph=graph), encoding="utf-8", newline="\n")
    (out / "inventory.json").write_text(inventory_json_str(result, package), encoding="utf-8", newline="\n")
    report.info.append(f"Inventory: {out / 'inventory.md'}")

    # 2) Interaction graph — Mermaid (renders on GitHub), Graphviz DOT, JSON.
    (out / "graph.mmd").write_text(to_mermaid(graph), encoding="utf-8", newline="\n")
    (out / "graph.dot").write_text(to_dot(graph), encoding="utf-8", newline="\n")
    (out / "graph.json").write_text(to_json(graph), encoding="utf-8", newline="\n")
    gm = graph.metrics()
    report.info.append(f"Graph: {screens_text(graph)}, {gm['transitions']} transitions, {gm['dead_ends']} dead-end(s)")

    # Defects the crawl ran into — each also becomes a `defect`-marked test in the kit.
    (out / "defects.md").write_text(findings_markdown(result, package), encoding="utf-8", newline="\n")
    if result.findings:
        report.warnings.append(f"{len(result.findings)} defect(s) found by the crawl: {out / 'defects.md'}")

    # 3) Tests. flat = one standalone file per target; pom = a framework layout
    # (Page Objects + conftest + POM-style tests) for the Python targets.
    target_ids = {t.id for t in available_targets()} | set(FRAMEWORK_ONLY_TARGETS)
    model = build_test_model(
        result,
        app_package=package,
        app_activity=app_activity,
        launch_args=list(launch_args) or None,
        graph=graph,
        assert_values=assert_values,
        fuzz=fuzz,
    )
    model.namespace = namespace

    # Coverage artifact — an honest map of what the crawl reached vs what the kit tests
    # (screens reachable/gated/dead-end/unreachable, element + screen test coverage, gaps).
    # Computed from the FULL model, before any diff filtering, so it describes the whole crawl.
    coverage_lines, coverage = _write_coverage(out, package, result, graph, model)
    report.info.extend(coverage_lines)

    # Diff-aware regeneration: compare against a baseline manifest (a prior kit's
    # manifest.json) and write CHANGES.md; with only_changed, keep just the added+changed
    # cases so re-crawling an evolving app yields the delta, not the whole app regenerated.
    # The full case set is always recorded as manifest.json so the next run can diff. Same
    # premium family as only-new — a no-op filter on the unlimited open-core tier.
    if diff:
        from framework.crawler.diff import diff_models, filter_to_changed, load_manifest, write_manifest
        from framework.licensing import has_feature

        if has_feature("incremental"):
            report_diff = diff_models(load_manifest(baseline or out), model)
            (out / "CHANGES.md").write_text(report_diff.to_markdown(package), encoding="utf-8", newline="\n")
            write_manifest(out, model)  # baseline for the next crawl — the FULL case set
            report.info.append(f"Changes: {report_diff.summary()} (see {out / 'CHANGES.md'})")
            if only_changed:
                full = len(model.cases)
                model = filter_to_changed(model, report_diff)
                dropped = full - len(model.cases)
                if dropped:
                    # Flat emitters write fixed filenames, so this kit now contains ONLY the
                    # delta — the unchanged tests are not in it. Say so, loudly, rather than
                    # letting them silently vanish.
                    report.warnings.append(
                        f"--only-changed: emitting {len(model.cases)} changed/added case(s); "
                        f"{dropped} unchanged case(s) are omitted from this kit (the delta only)."
                    )

    # Entitlement quota: cap the generated cases (after any diff filtering, so the final
    # kit carries at most N), as build_kit does. No-op on the unlimited open-core tier.
    model.cases = model.cases[: cap_tests(len(model.cases))]

    if not model.cases:
        report.no_tests = True
        report.info.append("No locatable elements — no tests generated (see inventory.md).")

    # No-op on the open-core (unlimited) tier; a paid layer can cap the languages.
    requested = allow_targets([t.strip() for t in targets.split(",") if t.strip()])

    rendered: Dict[str, Dict[str, str]] = {}
    framework_targets, fm, errors, refused = _emit_targets(
        requested, target_ids, style, result, model, package, out, report, rendered
    )
    # How many tests each target holds is known only now: coverage.md says that, not the case count.
    from framework.crawler.coverage_report import locator_advice
    from framework.crawler.kit_readme import tests_per_target
    from framework.crawler.page_kit import target_skips

    skips = target_skips(fm, model.toolkit, framework_targets)  # what the Espresso kit alone skips
    coverage.tests = tests_per_target(rendered, sorted(framework_targets), fm, len(model.cases), skips)
    advice = locator_advice(model.toolkit, model.platform.value, result)
    (out / "coverage.md").write_text(coverage.to_markdown(package, advice), encoding="utf-8", newline="\n")
    (out / "coverage.json").write_text(coverage.to_json(), encoding="utf-8", newline="\n")

    # 4) Optional: a runnable project shell (deps + runner config + README) so the
    # output is `install && test` away from running — a new framework in place.
    scaffold_readme: Optional[str] = None
    if scaffold and model.cases:
        from framework.codegen.scaffold import scaffold_files

        wrote = False
        for target in requested:
            if target in framework_targets:
                # A framework kit is already a runnable project (its own build file).
                wrote = True
                continue
            if target in errors or target in refused:
                continue  # no tests to run: a shell would point at files that were never written
            files = scaffold_files(model, target, server=server)
            if not files:
                continue
            for rel, content in files.items():
                (out / rel).write_text(content, encoding="utf-8", newline="\n")
            scaffold_readme = files.get("README.md")  # folded into the kit's README below
            report.info.append(f"Scaffolded a runnable {target} project in {out} (see README.md)")
            wrote = True
            break  # one project shell per output dir
        pending = [t for t in requested if t not in refused]  # a target refused by design has no tests to wrap
        if not wrote and pending:
            report.warnings.append(
                f"No project scaffold for {', '.join(pending)} yet (specs written; add to your framework)."
            )

    # The sign-in the crawl passed, for the tests that reproduce it: the kit's .env (as build_kit).
    from framework.crawler.pipeline import _write_kit_env  # noqa: WPS437 — shared with build_kit

    _write_kit_env(out, rendered, getattr(result, "auth_sequence", None) or [])

    # 5) Optional: API contract tests from network traffic captured during the same
    # session (a proxy HAR). The crawl gives the UI tests; the capture adds tests
    # for the endpoints the app actually called — one kit, both facets.
    if har:
        from framework.crawler.credentials import credential_free_har
        from framework.crawler.pipeline import emit_api_tests_from_har, emit_mock_from_har

        # The sign-in request carries the password: the capture is read (and the kit's own copy
        # kept) with every credential replaced by the variable's name, as build_kit does.
        with credential_free_har(har, out, getattr(result, "auth_sequence", None)) as clean:
            covered = emit_api_tests_from_har(clean, out)
            # Mock layer: replay the captured responses deterministically (no live/flaky
            # backend needed to run the tests or re-crawl).
            mocked = emit_mock_from_har(clean, out)
        if covered:
            report.info.append(f"API tests from captured traffic ({covered} endpoint(s)): {out / 'test_api.py'}")
        else:
            report.warnings.append(f"No modelled API calls found in {har} — no API tests generated.")
        if mocked:
            report.info.append(
                f"Mock backend from captured traffic ({mocked} route(s)): {out / 'mock' / 'mock_server.py'}"
            )

    # 6) The kit explains itself: README.md (what was found, how to run each target, the
    # graph) and defects.json (each defect with its test) — the same as the IDE's kits.
    from framework.crawler.kit_readme import write_kit_docs

    write_kit_docs(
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
        udid=udid,
        launch_args=model.launch_args,
        cases=len(model.cases),
        skips=skips,
    )
    report.info.append(f"How to run it: {out / 'README.md'}")
    return report

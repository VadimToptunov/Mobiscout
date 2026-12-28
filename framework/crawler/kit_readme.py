"""
The kit explains itself: ``README.md`` and ``defects.json`` at the root of every kit.

A kit root holds a dozen reports and one folder per target; nothing in it said how to run
the tests, or that the defect tests are red by design. The README says what the crawl found
(screens, tests, defects, why it stopped), the exact commands to run each target with and
without its defect tests, and embeds the interaction graph. ``defects.json`` lists every
defect with the test that reproduces it, so a tool (the IDE plugin) can open it.

Both are deterministic for a given crawl — no timestamps, kit-relative paths only — so a
regenerated kit diffs cleanly. Shared by both kit writers (the daemon's ``build_kit`` and the
CLI's ``write_kit``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from framework.codegen.launch_args import non_extra_args
from framework.crawler.coverage_report import NOT_REACHED_HEADING, describe_stop_reason, skipped_text

# A target's rendered files: target id -> {kit-relative path under the target: content}.
Rendered = Dict[str, Dict[str, str]]


# How to run each Page-Object framework target, from inside its folder: setup, the whole
# suite, and — where the runner can filter by tag from the command line — the suite without
# the defect tests and the defect tests alone. ``note`` says how to leave the defect tests out
# where only the build file can.
_FRAMEWORK_RUN: Dict[str, Dict[str, Any]] = {
    "python_pytest": {
        "setup": ["pip install -r requirements.txt"],
        "all": "pytest",
        "without_defects": 'pytest -m "not defect"',
        "defects_only": "pytest -m defect",
    },
    "python_pytest_bdd": {
        "setup": ["pip install -r requirements.txt"],
        "all": "pytest",
        "without_defects": 'pytest -m "not defect"',
        "defects_only": "pytest -m defect",
    },
    "python_behave": {
        "setup": ["pip install -r requirements.txt"],
        "all": "behave",
        "without_defects": 'behave --tags="not @defect"',
        "defects_only": "behave --tags=@defect",
    },
    "java_testng": {
        "all": "mvn test",
        "note": (
            "Defect tests are in the TestNG group `defect`. The suite runs from `testng.xml`, so leave "
            'them out there: add `<groups><run><exclude name="defect"/></run></groups>` inside `<test>`.'
        ),
    },
    "java_cucumber": {
        "all": "mvn test",
        "without_defects": 'mvn test -Dcucumber.filter.tags="not @defect"',
        "defects_only": 'mvn test -Dcucumber.filter.tags="@defect"',
    },
    "kotlin_appium": {
        "all": "gradle test",
        "note": (
            'Defect tests carry `@Tag("defect")`. Gradle cannot filter tags from the command line: to '
            'leave them out, use `useJUnitPlatform { excludeTags("defect") }` in `build.gradle.kts`.'
        ),
    },
    "kotlin_cucumber": {
        "all": "gradle test",
        "note": (
            "Defect scenarios carry `@defect`. To leave them out, add "
            '`systemProperty("cucumber.filter.tags", "not @defect")` to `tasks.test` in `build.gradle.kts`.'
        ),
    },
    "js_webdriverio": {
        "setup": ["npm install"],
        "all": "npm test",
        "without_defects": "npx wdio run wdio.conf.js --mochaOpts.grep @defect --mochaOpts.invert",
        "defects_only": "npx wdio run wdio.conf.js --mochaOpts.grep @defect",
    },
    "js_cucumber": {
        "setup": ["npm install"],
        "all": "npm test",
        "without_defects": 'npx wdio run wdio.conf.js --cucumberOpts.tags "not @defect"',
        "defects_only": 'npx wdio run wdio.conf.js --cucumberOpts.tags "@defect"',
    },
    "csharp_nunit": {
        "all": "dotnet test",
        "without_defects": 'dotnet test --filter "TestCategory!=defect"',
        "defects_only": 'dotnet test --filter "TestCategory=defect"',
    },
    "csharp_reqnroll": {
        "all": "dotnet test",
        "without_defects": 'dotnet test --filter "TestCategory!=defect"',
        "defects_only": 'dotnet test --filter "TestCategory=defect"',
    },
}

# Flat (standalone) targets: no project around the tests, so say how to run them or where they go.
_FLAT_RUN: Dict[str, str] = {
    "python_pytest": "pip install Appium-Python-Client pytest && pytest {target}",
    "python_pytest_bdd": "pip install Appium-Python-Client pytest pytest-bdd && pytest {target}",
    "maestro": "maestro test {target}",
}
_FLAT_NOTE = (
    "Standalone test files: copy `{target}/` into your test project (or regenerate with the "
    "scaffold option for a runnable project shell)."
)
_ESPRESSO_NOTE = (
    "Instrumented tests: copy `{target}/src/` into your app module, which puts them in its "
    "`src/androidTest/kotlin/mobiscout/`, a source folder Gradle compiles for instrumented tests{deps}. "
    "Then run `./gradlew connectedAndroidTest` there."
)
# The Page-Object kit carries the dependencies to merge (the flat one gets them from the scaffold).
_ESPRESSO_DEPS = ", and merge `{target}/espresso.gradle.kts` into the module's `build.gradle(.kts)`"

# The kit-root reports, in the order the README lists them (only those present are listed).
_REPORTS = (
    ("coverage.md", "What the crawl reached vs what the kit tests (also `coverage.json`)"),
    ("defects.md", "Defects the crawl ran into (also `defects.json`, with the test for each)"),
    ("inventory.md", "Every screen's elements with their semantic type and locator (also `inventory.json`)"),
    ("graph.mmd", "The interaction graph (Mermaid; also `graph.dot` and `graph.json`)"),
    ("invariants.md", "Structural findings: unreachable screens, dead ends, screens with no way back"),
    ("generation-report.md", "Anything the crawl found that could not be turned into a test, and why"),
    ("deeplinks.md", "Deeplinks the app declares — shortcuts into deep screens"),
    ("CHANGES.md", "What changed since the baseline kit"),
)

# Targets whose tests connect to an Appium server you start, found by MOBISCOUT_APPIUM_SERVER
# (default localhost:4723) — in their framework and their flat form alike.
_READS_APPIUM_SERVER = frozenset(
    {
        "python_pytest",
        "python_pytest_bdd",
        "python_behave",
        "java_testng",
        "java_cucumber",
        "kotlin_appium",
        "kotlin_cucumber",
        "csharp_nunit",
        "csharp_reqnroll",
    }
)
# Framework targets whose wdio.conf.js starts Appium itself (the `appium` service, on 4723), with
# Appium and its driver from their package.json. Their flat form (copied into your own wdio
# project), Maestro and Espresso say nothing of an Appium server here.
_WDIO_STARTS_APPIUM = frozenset({"js_webdriverio", "js_cucumber"})

_TEST_NAME_TAIL = r"(?![A-Za-z0-9_])"
# The variables a kit reads the crawl's sign-in values from (see to_codegen.credential_env), and
# the authenticator secret it computes a one-time code from (to_codegen.OTP_SECRET_ENV).
_CREDENTIAL_VAR = re.compile(r"\bMOBISCOUT_(?:LOGIN_[A-Z0-9_]+|OTP_SECRET)\b")
_OTP_SECRET = "MOBISCOUT_OTP_SECRET"


def _write(path: Path, content: str) -> None:
    """Write ``content`` as UTF-8 with LF line endings (byte-identical on every OS)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def locate_test(files: Dict[str, str], scenario: Any) -> Optional[str]:
    """The file (key of ``files``) holding ``scenario``'s test, or None.

    Every renderer names a test after the scenario: its snake_case ``name`` (pytest's
    ``test_<name>``), or its title — the description's first sentence, which is the test name
    of the Kotlin, JS and BDD kits and the doc comment of the Java and C# ones. The name is
    exact (two scenarios never share one), so it is tried in every file first. The title is
    matched word by word, whatever separates the words, since a language may replace characters
    its test names can't hold ("1.0" -> "1 0"); two screens with the same title give two tests
    with the same title, in their own pages' files (``home``/``home2``), so the scenario's
    ``group`` picks between them. Either must end there, so ``x_2`` or "... opens Home2" is not
    mistaken for ``x`` or "... opens Home"."""
    by_name = re.compile(r"(?:(?<![A-Za-z0-9_])|(?<=test_))" + re.escape(scenario.name) + _TEST_NAME_TAIL)
    for rel, content in files.items():
        if by_name.search(content):
            return rel
    words = re.findall(r"\w+", scenario.title or "")
    if not words:
        return None
    by_title = re.compile(r"\W+".join(re.escape(word) for word in words) + _TEST_NAME_TAIL)
    hits = [rel for rel, content in files.items() if by_title.search(content)]
    if len(hits) > 1:
        hits = [rel for rel in hits if _names_group(rel, getattr(scenario, "group", ""))] or hits
    return hits[0] if hits else None


def _names_group(rel: str, group: str) -> bool:
    """Whether the file ``rel`` is named after the page ``group`` ("Home2" -> test_home2.py,
    Home2Test.kt, home2.e2e.js), and not after a same-titled page's ``Home<n>``."""
    stem = re.sub(r"[^a-z0-9]", "", group.lower())
    name = re.sub(r"[^a-z0-9]", "", Path(rel).name.lower())
    return bool(stem) and re.search(re.escape(stem) + r"(?![0-9])", name) is not None


def primary_test(rendered: Rendered, fm: Any) -> Optional[str]:
    """Kit-relative path of the test to open first: the first written target's tests of the
    entry screen (the first page), else that target's first file."""
    first = None
    if fm is not None and fm.scenarios:
        entry = fm.pages[0].name if fm.pages else None
        first = next((sc for sc in fm.scenarios if sc.group == entry), fm.scenarios[0])
    for target, files in rendered.items():
        if not files:
            continue
        rel = locate_test(files, first) if first is not None else None
        return f"{target}/{rel or next(iter(files))}"
    return None


def defect_records(
    reports: List[Dict[str, Optional[str]]],
    fm: Any,
    rendered: Rendered,
    platform: Optional[str] = None,
    pages: Optional[Sequence[Any]] = None,
) -> List[Dict[str, Optional[str]]]:
    """The rows of ``defects.json``: each finding (see ``graph.defect_reports``) with the test
    that reproduces it — ``test_file`` (kit-relative) and ``test_name`` (the scenario name every
    target derives its test name from), both None when no test could be built for it.

    ``platform`` (a cross-platform kit) keeps to the scenarios that run there; ``pages`` are the
    pages the findings' screens became — ``fm``'s own by default, the platform's own model's in
    a cross-platform kit (its merged pages keep one platform's fingerprints)."""
    scenarios = [
        sc
        for sc in (fm.scenarios if fm is not None else [])
        if sc.defect and (platform is None or not sc.platforms or platform in sc.platforms)
    ]
    page_of = {p.fingerprint: p.name for p in (pages if pages is not None else fm.pages if fm is not None else [])}
    out: List[Dict[str, Optional[str]]] = []
    for report in reports:
        scenario = _defect_scenario(report, scenarios, page_of)
        test_file = None
        if scenario is not None:
            for target, files in rendered.items():
                rel = locate_test(files, scenario)
                if rel is not None:
                    test_file = f"{target}/{rel}"
                    break
        record: Dict[str, Optional[str]] = {"platform": platform} if platform else {}
        record.update(
            {
                "kind": report["kind"],
                "screen": report["screen"],
                "control": report["control"],
                "evidence": report["evidence"],
                "test_file": test_file,
                "test_name": scenario.name if test_file is not None and scenario is not None else None,
            }
        )
        out.append(record)
    return out


def _defect_scenario(report: Dict[str, Optional[str]], scenarios: List[Any], page_of: Dict[str, str]) -> Any:
    """The defect scenario built for ``report``'s finding, or None. Two screens with the same
    title give two defect tests with the same description; the finding's is the one that taps
    its control on the page its own screen became."""
    same = [sc for sc in scenarios if sc.description == report["case"]]
    if len(same) <= 1:
        return same[0] if same else None
    page = page_of.get(report.get("fingerprint") or "")
    return next((sc for sc in same if _tapped_page(sc) == page), None)


def _tapped_page(scenario: Any) -> Optional[str]:
    """The page of a defect scenario's last tap — the control that broke the app."""
    return next((c.page for c in reversed(scenario.calls) if c.op == "tap"), None)


def defect_tests(rendered: Rendered, fm: Any) -> Dict[str, int]:
    """How many defect tests each written target holds — each target renders its own."""
    scenarios = [sc for sc in (fm.scenarios if fm is not None else []) if sc.defect]
    return {target: sum(1 for sc in scenarios if locate_test(files, sc)) for target, files in rendered.items()}


def defects_json(records: List[Dict[str, Optional[str]]]) -> str:
    """``defects.json``: the records, kit-relative, pretty-printed."""
    return json.dumps(records, indent=2, ensure_ascii=False) + "\n"


def absolute_records(records: List[Dict[str, Optional[str]]], out: Path) -> List[Dict[str, Optional[str]]]:
    """The records with ``test_file`` made absolute — what the summary returns, so a caller
    can open the test without knowing the kit layout."""
    root = out.absolute()
    return [{**r, "test_file": str(root / str(r["test_file"])) if r.get("test_file") else None} for r in records]


def kit_credentials(rendered: Rendered) -> Dict[str, List[str]]:
    """Per target, the sign-in variables its tests read at run time, in first-use order — read
    off the written files, so the README names exactly what the kit needs (never a value)."""
    found: Dict[str, List[str]] = {}
    for target, files in rendered.items():
        names = list(dict.fromkeys(m for content in files.values() for m in _CREDENTIAL_VAR.findall(content)))
        if names:
            found[target] = names
    return found


def write_kit_docs(
    out: Path,
    *,
    package: str,
    platform: str,
    result: Any,
    graph: Any,
    coverage: Any,
    fm: Any,
    rendered: Rendered,
    framework_targets: Sequence[str],
    errors: Dict[str, str],
    scaffold_readme: Optional[str] = None,
    tests_elsewhere: bool = False,
    udid: Optional[str] = None,
    launch_args: Sequence[str] = (),
    cases: Optional[int] = None,
    skips: Optional[Mapping[str, Sequence[Any]]] = None,
    refused: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Optional[str]]], Optional[str]]:
    """Write ``defects.json`` and ``README.md`` into the kit at ``out``; returns the defect
    records (kit-relative) and the kit-relative path of the test to open first. Call it last:
    the README lists the reports already in ``out``. ``udid``: the device the crawl ran on;
    ``launch_args``: the launch arguments it started the app with; ``cases``: the test cases a
    flat target was written from (default ``coverage.cases``); ``skips``: the scenarios a target
    alone skips (:func:`~framework.crawler.page_kit.target_skips`); ``refused``: the targets not
    generated for this app by design, each with why."""
    from framework.crawler.graph import defect_reports, mermaid_block

    defects = defect_records(defect_reports(result, package, graph), fm, rendered)
    _write(out / "defects.json", defects_json(defects))
    readme = kit_readme(
        package=package,
        platform=platform,
        result=result,
        coverage=coverage,
        mermaid=mermaid_block(graph),
        targets=list(rendered),
        framework_targets=framework_targets,
        defects=defects,
        defect_tests=defect_tests(rendered, fm),
        not_generated=len(fm.skipped) if fm is not None else 0,
        errors=errors,
        refused=refused,
        out=out,
        scaffold_readme=scaffold_readme,
        tests_elsewhere=tests_elsewhere,
        udid=udid,
        credentials=kit_credentials(rendered),
        launch_args=launch_args,
        tests=tests_per_target(rendered, framework_targets, fm, coverage.cases if cases is None else cases, skips),
        transitions=len(graph.edges),
    )
    _write(out / "README.md", readme)
    return defects, primary_test(rendered, fm)


def tests_per_target(
    rendered: Rendered,
    framework_targets: Sequence[str],
    fm: Any,
    cases: int,
    skips: Optional[Mapping[str, Sequence[Any]]] = None,
) -> Dict[str, int]:
    """How many tests each written target runs: a Page-Object framework one, the framework
    model's scenarios (cases merged per page, navigation and defect tests added) less those it
    alone skips (``skips``, :func:`~framework.crawler.page_kit.target_skips`); a flat one, the
    model's ``cases``. The two differ, so a kit is never summed up by one of them."""
    scenarios = len(fm.scenarios) if fm is not None else 0
    skips = skips or {}
    return {
        t: scenarios - len(skips.get(t, ())) if t in framework_targets and fm is not None else cases for t in rendered
    }


def kit_readme(
    *,
    package: str,
    platform: str,
    result: Any,
    coverage: Any,
    mermaid: str,
    targets: Sequence[str],
    framework_targets: Sequence[str],
    defects: List[Dict[str, Optional[str]]],
    defect_tests: Dict[str, int],
    not_generated: int,
    errors: Dict[str, str],
    out: Path,
    scaffold_readme: Optional[str] = None,
    tests_elsewhere: bool = False,
    udid: Optional[str] = None,
    credentials: Optional[Dict[str, List[str]]] = None,
    launch_args: Sequence[str] = (),
    tests: Optional[Dict[str, int]] = None,
    transitions: Optional[int] = None,
    refused: Optional[Dict[str, str]] = None,
) -> str:
    """The kit's ``README.md`` for a single-platform crawl. ``defect_tests``: how many defect
    tests each target holds (see :func:`defect_tests`); ``udid``: the device the crawl ran on;
    ``credentials``: the sign-in variables each target reads (see :func:`kit_credentials`);
    ``launch_args``: the launch arguments the crawl started the app with; ``tests``: how many
    tests each target holds (see :func:`tests_per_target`; default: ``coverage.cases`` each);
    ``transitions``: the transitions the graph holds, each once (default: the crawl's records);
    ``refused``: the targets not generated for this app by design, each with why."""
    stop = getattr(result, "stop_reason", None)
    found = []
    # Screens as coverage.md and the graph count them: one per logical screen (page), however many
    # states the crawl recorded of it.
    if stop:
        found.append(describe_stop_reason(stop, coverage.screens_total))
    states = len(result.screens)
    if getattr(result, "ended_early", None):
        found.append(f"Ended early: {ended_early_text(result.ended_early, coverage.screens_total, states)}.")
    found += _restart_lines(getattr(result, "restarts", []))
    for note in getattr(result, "system_alerts", []):
        found.append(f"A system alert came up over the app and the crawl answered it: {note}.")
    mapped = len(result.transitions) if transitions is None else transitions
    recorded = f" ({states} recorded states)" if states != coverage.screens_total else ""
    found.append(f"**{coverage.screens_total}** screen(s){recorded} and **{mapped}** transition(s) mapped.")
    if not tests_elsewhere:  # this platform's cases are merged with the other's: the top README counts them
        found.append(_tests_line(coverage.cases, targets, tests, coverage.skipped_tests, refused))
    found.append(_defects_line(len(defects)))

    lines = [
        f"# Test kit — `{package}`",
        "",
        f"{_platform_label(platform)} · generated by Mobiscout from a crawl of the app. "
        "Regenerate rather than hand-edit.",
        "",
        "## What the crawl found",
        "",
        *[f"- {line}" for line in found],
        "",
    ]
    # Right under what was found: what was not, so "N screens mapped" never reads as the whole app.
    if coverage.not_explored:
        lines += [f"## {NOT_REACHED_HEADING}", "", *coverage.not_explored_markdown(), ""]
    lines += _defects_section(defects, tests_elsewhere)
    lines += ["## Run the tests", ""]
    if tests_elsewhere:
        lines += [
            "This folder holds this platform's reports only. The tests for both platforms are in the "
            "cross-platform kit two folders up: see [`../../README.md`](../../README.md).",
            "",
        ]
    else:
        lines += _run_section(
            [platform],
            targets,
            framework_targets,
            defect_tests,
            errors,
            scaffold_readme,
            udid,
            credentials,
            {platform: list(launch_args)},
            {platform: package},
            refused,
        )
    lines += _not_covered_section(coverage, not_generated)
    lines += ["## Interaction graph", ""]
    if states != coverage.screens_total:
        lines += ["One node per screen: the states the crawl recorded of a screen share its node.", ""]
    lines += [mermaid, ""]
    lines += _files_section(out)
    return "\n".join(lines)


def cross_platform_readme(
    *,
    platforms: Dict[str, Dict[str, Any]],
    cases: int,
    targets: Sequence[str],
    defects: List[Dict[str, Optional[str]]],
    defect_tests: Dict[str, int],
    not_generated: int,
    errors: Dict[str, str],
    out: Path,
    credentials: Optional[Dict[str, List[str]]] = None,
    launch_args: Optional[Dict[str, List[str]]] = None,
    refused: Optional[Dict[str, str]] = None,
) -> str:
    """The ``README.md`` of a cross-platform kit: one suite for both platforms, each
    platform's reports (and its own README, with its graph) under ``platforms/<platform>/``.
    ``credentials``: the sign-in variables each target reads (see :func:`kit_credentials`);
    ``launch_args``: per platform, the launch arguments its crawl started the app with;
    ``refused``: the targets not generated for these apps by design, each with why."""
    packages = " + ".join(f"`{s['package']}`" for s in platforms.values())
    found = []
    for platform, summary in platforms.items():
        why = describe_stop_reason(summary["stop_reason"], summary["screens"]) if summary.get("stop_reason") else ""
        found.append(
            f"{_platform_label(platform)}: **{summary['screens']}** screens. {why} "
            f"See [`platforms/{platform}/README.md`](platforms/{platform}/README.md).".replace("  ", " ")
        )
    found.append(_tests_line(cases, targets, refused=refused))
    found.append(_defects_line(len(defects)))
    lines = [
        f"# Test kit — {packages}",
        "",
        "Android + iOS · one suite for both platforms, generated by Mobiscout from a crawl of each app. "
        "Regenerate rather than hand-edit.",
        "",
        "## What the crawls found",
        "",
        *[f"- {line}" for line in found],
        "",
    ]
    # Each platform's defects.md is with its reports; the root has only the merged defects.json.
    lines += _defects_section(
        defects,
        defects_md=[f"platforms/{p}/defects.md" for p in platforms if any(d.get("platform") == p for d in defects)],
    )
    lines += ["## Run the tests", ""]
    lines += _run_section(
        list(platforms),
        targets,
        targets,
        defect_tests,
        errors,
        None,
        credentials=credentials,
        launch_args=launch_args,
        packages={p: s["package"] for p, s in platforms.items()},
        refused=refused,
    )
    if not_generated:
        lines += [
            "## Not covered",
            "",
            f"- {not_generated} scenario(s) could not be generated: see "
            "[`generation-report.md`](generation-report.md).",
            "",
        ]
    lines += _files_section(out)
    return "\n".join(lines)


def _platform_label(platform: str) -> str:
    """'android' -> 'Android', 'ios' -> 'iOS'."""
    return {"android": "Android", "ios": "iOS"}.get(platform, platform)


def _tests_line(
    cases: int,
    targets: Sequence[str],
    tests: Optional[Dict[str, int]] = None,
    skipped_tests: Optional[Dict[str, int]] = None,
    refused: Optional[Dict[str, str]] = None,
) -> str:
    """The headline count of tests and where they are: the number each target holds (``tests``,
    default ``cases`` each), once when they all hold the same, else per target — with the skipped
    tests each target holds besides (``skipped_tests``), so the count adds up to what each runner
    reports. A kit whose every requested target was not generated, by design (``refused``), holds
    no test, and says so."""
    if not targets:
        if refused:
            return (
                "**No** tests: " + ", ".join(f"`{t}`" for t in refused) + " not generated, by design "
                "(see *Run the tests*)."
            )
        return f"**{cases}** test cases."
    counts = {t: (tests or {}).get(t, cases) for t in targets}
    if len(set(counts.values())) == 1:
        line = f"**{counts[targets[0]]}** test cases, in " + ", ".join(f"[`{t}/`]({t}/)" for t in targets)
    else:
        line = "Test cases: " + ", ".join(f"**{n}** in [`{t}/`]({t}/)" for t, n in counts.items())
    skipped = skipped_text(targets, skipped_tests or {}, lambda t: f"`{t}/`", "skipped test(s)")
    if skipped:
        line += f", plus {skipped} for what could not be generated (see [`generation-report.md`](generation-report.md))"
    return line + "."


def ended_early_text(ended_early: str, screens: int, states: int) -> str:
    """Why the crawl ended early (``CrawlResult.ended_early``), with its count of screens as every
    report gives it: the crawler counts the screen states it recorded ("after 14 screen(s)"), the
    reports logical screens (pages), so "after 12 screen(s) (14 recorded states)"."""
    if screens == states:
        return ended_early
    return ended_early.replace(f"after {states} screen(s)", f"after {screens} screen(s) ({states} recorded states)")


# A restart note (CrawlResult.restarts) with the step it was made at: "restarted the app at step 40 ...".
_RESTART_AT_STEP = re.compile(r"^restarted the app at step (\d+)(.*)$", re.DOTALL)


def _restart_lines(restarts: Sequence[str]) -> List[str]:
    """The crawl's restarts of the app, each reason once: the same restart made several times is one
    line with the steps it was made at ("restarted the app 3 times, at steps 4, 9 and 30, ...")."""
    steps: Dict[str, List[str]] = {}
    for note in restarts:
        found = _RESTART_AT_STEP.match(note)
        steps.setdefault(found.group(2) if found else note, []).append(found.group(1) if found else "")
    lines = []
    for rest, at in steps.items():
        numbers = [n for n in at if n]
        if len(at) == 1:
            lines.append(f"The crawl {f'restarted the app at step {numbers[0]}{rest}' if numbers else rest}.")
        elif numbers:
            listed = " and ".join(", ".join(numbers).rsplit(", ", 1))
            lines.append(f"The crawl restarted the app {len(at)} times, at steps {listed}{rest}.")
        else:
            lines.append(f"The crawl {rest} ({len(at)} times).")
    return lines


def _defects_line(count: int) -> str:
    """The headline count of defects."""
    if not count:
        return "**No defects**: no tap crashed the app or led to a generic error screen."
    return f"**{count}** defect(s) — see below."


def _defects_section(
    defects: List[Dict[str, Optional[str]]], tests_elsewhere: bool = False, defects_md: Sequence[str] = ("defects.md",)
) -> List[str]:
    """Each defect with the test that reproduces it; nothing when there are none. ``defects_md``:
    the kit-relative ``defects.md`` file(s) that list them too."""
    if not defects:
        return []
    lines = [
        "## Defects",
        "",
        "Each defect has a test that reproduces it: it **fails until the bug is fixed**. Run the suite "
        "without them for a green regression run (commands below).",
        "",
    ]
    for d in defects:
        what = "crashes the app" if d["kind"] == "crash" else "shows an error"
        where = f" on **{d['screen']}**" if d.get("screen") else ""
        on = f"{_platform_label(str(d['platform']))}: " if d.get("platform") else ""
        line = f"- {on}Tapping **{d.get('control') or 'a control'}**{where} {what} — {d['evidence']}."
        if d.get("test_file"):
            line += f" Test: [`{d['test_file']}`]({d['test_file']}) (`{d['test_name']}`)."
        elif not tests_elsewhere:
            line += " No test in this kit reproduces it."
        lines.append(line)
    also = " and ".join(f"[`{md}`]({md})" for md in defects_md)
    lines += ["", f"Also in {also} and, machine-readable, [`defects.json`](defects.json).", ""]
    return lines


def _run_section(
    platforms: Sequence[str],
    targets: Sequence[str],
    framework_targets: Sequence[str],
    defect_tests: Dict[str, int],
    errors: Dict[str, str],
    scaffold_readme: Optional[str],
    udid: Optional[str] = None,
    credentials: Optional[Dict[str, List[str]]] = None,
    launch_args: Optional[Dict[str, List[str]]] = None,
    packages: Optional[Dict[str, str]] = None,
    refused: Optional[Dict[str, str]] = None,
) -> List[str]:
    """Prerequisites, then the exact commands for each written target. ``udid``: the device the
    crawl ran on, if known; ``credentials``: the sign-in variables each target reads;
    ``launch_args``: per platform, the launch arguments the crawl started the app with;
    ``packages``: per platform, the app's package / bundle id; ``refused``: the targets not
    generated for this app by design, each with why."""
    credentials = credentials or {}
    refused = refused or {}
    if not targets and not errors:
        if refused:
            return [line for target, why in refused.items() for line in _refused_lines(target, why)]
        return ["No tests were generated: the crawl found no screen with a locatable element (see `inventory.md`).", ""]
    lines = ["### Before you run", ""]
    if "android" in platforms:
        lines.append("- Android: a booted emulator or device with the app installed (`adb devices` lists it).")
    if "ios" in platforms:
        lines.append("- iOS: a booted simulator (or device) with the app installed.")
    lines += _appium_lines(platforms, targets, framework_targets)
    # The JS tests read the device in their wdio.conf.js: a framework project's, or the scaffold's.
    wdio_conf = [t for t in targets if t in _WDIO_STARTS_APPIUM and (t in framework_targets or scaffold_readme)]
    if wdio_conf or any(t in _READS_APPIUM_SERVER for t in targets):
        lines += _device_lines(platforms, udid)
    if len(platforms) > 1:
        lines.append("- `MOBISCOUT_PLATFORM=android` or `MOBISCOUT_PLATFORM=ios` picks the platform the suite runs on.")
    lines += _launch_lines(launch_args or {}, targets)
    lines += _app_state_lines(platforms, [t for t in targets if t in framework_targets], packages or {})
    lines += _credential_lines(credentials)
    lines.append("")
    for target in targets:
        lines += _target_commands(
            target, target in framework_targets, defect_tests.get(target, 0), credentials.get(target, [])
        )
    for target, why in refused.items():
        lines += _refused_lines(target, why)
    for target, error in errors.items():
        lines += [f"### `{target}/`", "", f"Not generated ({error}): see `{target}/GENERATION_ERROR.md`.", ""]
    if scaffold_readme:
        lines += ["### Project shell", ""]
        lines += [
            "#" * 2 + line if line.startswith("## ") else line
            for line in scaffold_readme.strip().splitlines()
            if not line.startswith("# ")
        ]
        lines.append("")
    return lines


def _refused_lines(target: str, why: str) -> List[str]:
    """A target not generated for this app by design: why, and where the kit says so."""
    return [f"### `{target}/`", "", f"Not generated, by design: {why} See `{target}/NOT_GENERATED.md`.", ""]


def _appium_lines(platforms: Sequence[str], targets: Sequence[str], framework_targets: Sequence[str]) -> List[str]:
    """The Appium prerequisite, as each written target needs it: most connect to a server you
    start (and read ``MOBISCOUT_APPIUM_SERVER``); the JS projects start their own."""
    wdio = [t for t in targets if t in _WDIO_STARTS_APPIUM and t in framework_targets]
    external = [t for t in targets if t in _READS_APPIUM_SERVER]
    lines = []
    if external:
        drivers = " / ".join(
            f"`appium driver install {'xcuitest' if p == 'ios' else 'uiautomator2'}`" for p in platforms if p
        )
        whose = f"For {_folders(external)}: an" if wdio else "An"
        lines.append(
            f"- {whose} Appium 2 server with its driver ({drivers}), started with `appium`. The tests "
            "connect to `http://localhost:4723`; set `MOBISCOUT_APPIUM_SERVER` to use another server or a cloud grid."
        )
    if wdio:
        lines.append(
            f"- For {_folders(wdio)}: nothing to start. `npm install` brings Appium and its driver, and "
            "WebdriverIO's `appium` service starts it on port 4723 for the run — so no other `appium` may be "
            "running on 4723 then."
        )
    if "android" in platforms and (external or wdio):
        shell = " (for the JS projects, the one that runs `npm test`)" if wdio else ""
        lines.append(
            f"- `ANDROID_HOME` (or `ANDROID_SDK_ROOT`) set to your Android SDK in the shell that starts "
            f"Appium{shell}: UiAutomator2 cannot reach the device without it."
        )
    return lines


def _device_lines(platforms: Sequence[str], udid: Optional[str]) -> List[str]:
    """Which device the Appium tests drive, and how to name it (``udid``: the crawl's device)."""
    ids = {"android": "an `adb devices` serial", "ios": "a simulator/device udid"}
    unset = {"android": "the one connected Android device", "ios": "the booted iOS simulator"}
    lines = [
        f"- The device: `MOBISCOUT_UDID` ({' or '.join(ids[p] for p in platforms if p in ids)}), "
        "`MOBISCOUT_DEVICE_NAME` and `MOBISCOUT_PLATFORM_VERSION` become the session's `appium:udid`, "
        "`appium:deviceName` and `appium:platformVersion`, each only when set. With none set, the tests drive "
        f"{' or '.join(unset[p] for p in platforms if p in unset)}."
    ]
    if udid:
        lines += [
            "  To run on the device this kit was crawled on:",
            "",
            "  ```bash",
            f"  export MOBISCOUT_UDID={udid}",
            "  ```",
        ]
    return lines


def _launch_lines(launch_args: Dict[str, List[str]], targets: Sequence[str]) -> List[str]:
    """The launch arguments the crawl started the app with, per platform, and where the tests
    pass them: without them the app opens on the screen they let the crawl skip."""
    appium = [t for t in targets if t in _READS_APPIUM_SERVER or t in _WDIO_STARTS_APPIUM]
    lines = []
    for platform, args in launch_args.items():
        if not args or not appium:
            continue
        on = f"{_platform_label(platform)}: the" if len(launch_args) > 1 else "The"
        kind = "process arguments" if platform == "ios" else "`am start` options"
        lines.append(
            f"- {on} crawl started the app with the {kind} `{' '.join(args)}`. The Appium tests "
            "pass them when the session opens and again each time they restart the app, so every test "
            "starts where the crawl did."
        )
        if platform == "android" and non_extra_args(args):
            lines.append(
                f"  A restart re-sends the intent extras only: `{' '.join(non_extra_args(args))}` "
                "applies when the session opens."
            )
    others = [t for t in targets if t not in appium]
    if lines and others:
        lines.append(f"- The tests in {_folders(others)} start the app without them.")
    return lines


def _app_state_lines(platforms: Sequence[str], framework_targets: Sequence[str], packages: Dict[str, str]) -> List[str]:
    """What the Appium framework projects expect of the app before a run: the permission prompts a
    fresh install shows, which they get past themselves, and the app's data, which they keep."""
    appium = [t for t in framework_targets if t in _READS_APPIUM_SERVER or t in _WDIO_STARTS_APPIUM]
    if not appium:
        return []
    lines = []
    if "android" in platforms:
        lines.append(
            "- Android permissions: when the session opens, before the app starts, the tests grant it every "
            "runtime permission it asks for (`mobile: changePermissions`), so a permission dialog does not "
            "cover the app — Android 13+ asks to post notifications on a fresh install. "
            "(`appium:autoGrantPermissions` would not do it: it grants only when Appium installs or "
            "resets the app, and these tests keep it as it is.)"
        )
    if "ios" in platforms:
        lines.append(
            "- iOS alerts: the tests tap an alert's **Allow…** button whenever one comes up (the "
            "`autoClickAlertSelector` setting), so a permission prompt does not cover the app — a fresh "
            "install asks to send notifications. That includes the app's own alerts with an Allow… "
            "button; an alert without one is left for the test."
        )
    reset = {
        "android": f"`adb shell pm clear {packages.get('android') or '<package>'}`",
        "ios": f"`xcrun simctl uninstall booted {packages.get('ios') or '<bundle id>'}`, then install the app again",
    }
    how = "; ".join(f"{_platform_label(p)}: {reset[p]}" for p in platforms if p in reset)
    lines.append(
        "- The app's state: the tests keep the app's data between tests and between runs "
        "(`appium:noReset`) and never reset it, so they expect the app as it was when it was crawled. "
        "If the crawl began on a first-run screen (onboarding, a welcome, a sign-in), reset the app before "
        f"each run ({how}): once a test gets past that screen, the app no longer shows it."
    )
    return lines


def _credential_lines(credentials: Dict[str, List[str]]) -> List[str]:
    """The sign-in the crawl passed: the variables, and that their values are in the kit's
    ``.env`` — never the values themselves."""
    names = list(dict.fromkeys(name for found in credentials.values() for name in found))
    if not names:
        return []
    listed = " and ".join(", ".join(f"`{n}`" for n in names).rsplit(", ", 1))
    lines = [
        f"- The sign-in the crawl passed is in the kit's `.env`: {listed} (a test account). A test that "
        "signs in reads each variable from the environment when it is set there, else from `.env`, and "
        "fails naming the variable when it is in neither. Edit `.env` to sign in as another account."
    ]
    if _OTP_SECRET in names:
        lines.append(
            f"- `{_OTP_SECRET}` is the authenticator's base32 secret (the key behind its QR code): "
            "a test computes the current one-time code from it."
        )
    return lines


# Maestro and Espresso read neither the environment nor `.env` on their own: this loads the
# kit's `.env` into the shell, for the command that passes each value on.
_LOAD_ENV = "set -a; . ./.env; set +a"


def _folders(targets: Sequence[str]) -> str:
    """Targets as their folders: "`a/`, `b/`"."""
    return ", ".join(f"`{t}/`" for t in targets)


def _target_commands(target: str, framework: bool, defect_count: int, credentials: Sequence[str] = ()) -> List[str]:
    """How to run one target: its folder, setup, and the suite with and without defect tests.
    ``credentials``: the sign-in variables its tests read, for the runners that read neither the
    environment nor ``.env`` themselves (Maestro takes them as ``-e``, Espresso as instrumentation
    arguments) and for the flat tests copied out of the kit (which take its ``.env`` along)."""
    lines = [f"### `{target}/`", ""]
    run = _FRAMEWORK_RUN.get(target) if framework else None
    if run is None:
        if target == "kotlin_espresso":
            note = _ESPRESSO_NOTE.format(target=target, deps=_ESPRESSO_DEPS.format(target=target) if framework else "")
            if credentials:
                args = " ".join(f'-Pandroid.testInstrumentationRunnerArguments.{n}="${n}"' for n in credentials)
                note += (
                    " The tests run on the device, which cannot read the kit's `.env`: pass its sign-in values "
                    f"as instrumentation arguments. Load them in the kit folder (`{_LOAD_ENV}`), then run "
                    f"`./gradlew connectedAndroidTest {args}` from that shell."
                )
            return lines + [note, ""]
        command = _FLAT_RUN.get(target)
        if command is None:
            note = _FLAT_NOTE.format(target=target)
            if credentials:  # the tests look for .env above them, or above the directory they run in
                note += " Their sign-in values are in the kit's `.env`: copy it to that project's root too."
            return lines + [note, ""]
        passed = [n for n in credentials if n != _OTP_SECRET]
        commands = [command.format(target=target)]
        if target == "maestro" and passed:
            flags = " ".join(f'-e {n}="${n}"' for n in passed)
            commands = [
                f"{_LOAD_ENV}   # the sign-in from the kit's .env (skip it to pass your own variables)",
                commands[0].replace("maestro test", f"maestro test {flags}", 1),
            ]
        lines += ["```bash", *commands, "```", ""]
        if target == "maestro" and _OTP_SECRET in credentials:
            lines += ["Maestro cannot compute the one-time code: its flows behind it stop at the code screen.", ""]
        return lines
    commands = [f"cd {target}", *run.get("setup", [])]
    if defect_count and run.get("without_defects"):
        width = max(len(run["without_defects"]), len(run["defects_only"]))
        commands += [
            f"{run['without_defects']:<{width}}  # the regression suite: green on a healthy app",
            f"{run['defects_only']:<{width}}  # the {defect_count} defect test(s): red until each bug is fixed",
        ]
    else:
        commands.append(run["all"])
    lines += ["```bash", *commands, "```", ""]
    if defect_count and run.get("note"):
        lines += [run["note"], ""]
    return lines


def _not_covered_section(coverage: Any, not_generated: int) -> List[str]:
    """What the kit does not test, with where to read more; nothing when it all is."""
    gaps = []
    partly = [s for s in coverage.screens_untested if 0 < s.untested_states < s.states]
    if len(coverage.screens_untested) > len(partly):
        gaps.append(f"{len(coverage.screens_untested) - len(partly)} reachable screen(s) that no test exercises")
    if partly:
        gaps.append(f"{len(partly)} screen(s) tested in some of their recorded states, not all")
    if coverage.no_path:
        gaps.append(f"{len(coverage.no_path)} screen(s) mapped with no recorded path from the entry screen")
    if coverage.swipe_only_path:
        gaps.append(f"{len(coverage.swipe_only_path)} screen(s) the crawl reached only by a swipe, which no test makes")
    if not gaps and not not_generated:
        return []
    lines = ["## Not covered", ""]
    lines += [f"- {gap}: see [`coverage.md`](coverage.md)." for gap in gaps]
    if not_generated:
        lines.append(
            f"- {not_generated} scenario(s) could not be generated: see [`generation-report.md`](generation-report.md)."
        )
    return lines + [""]


def _files_section(out: Path) -> List[str]:
    """The kit-root reports present in ``out``."""
    present = [(name, what) for name, what in _REPORTS if (out / name).exists()]
    if not present:
        return []
    lines = ["## Reports in this kit", "", "| File | What it is |", "|---|---|"]
    lines += [f"| [`{name}`]({name}) | {what} |" for name, what in present]
    return lines + [""]

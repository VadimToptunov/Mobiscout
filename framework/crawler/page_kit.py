"""
Framework-structured output from a crawl — a Page-Object test framework, not one flat
smoke file.

Real teams keep locators inside page objects, the driver in a shared fixture, and tests
that read like intent. The crawl is first turned into the language-agnostic framework
model (:mod:`framework.codegen.framework_model`) — pages with intention methods and a
distinctive identity, scenarios as page calls — and then rendered per language. Python
(pytest + Appium) is rendered here::

    conftest.py              one Appium session per run + a cold app restart per test
    pages/base_page.py       locating / waiting / acting / settling, written once
    pages/<screen>_page.py   private locators + intention methods per screen
    tests/test_<screen>.py   scenarios about that screen
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable, Collection, Dict, List, Optional, Tuple

from framework.codegen.framework_bdd_js import render_js_cucumber
from framework.codegen.framework_csharp import render_csharp, render_reqnroll
from framework.codegen.framework_espresso import espresso_skips, render_espresso
from framework.codegen.framework_bdd_jvm import render_java_cucumber, render_kotlin_cucumber
from framework.codegen.framework_bdd_python import render_behave, render_pytest_bdd
from framework.codegen.framework_java import render_java
from framework.codegen.framework_js import render_js
from framework.codegen.framework_kotlin import render_kotlin
from framework.codegen.framework_model import FrameworkModel, Scenario, build_framework_model
from framework.codegen.framework_python import render_python
from framework.codegen.ir import TestModel
from framework.crawler.app_crawler import CrawlResult

# Non-Python targets with a Page-Object framework renderer. Each renders a self-contained,
# runnable project (its own build file) into the kit's ``<target>/`` directory. A target
# without one still gets the flat emitter.
_TARGET_FRAMEWORKS: Dict[str, Callable[[FrameworkModel], Dict[str, str]]] = {
    "java_testng": render_java,
    "js_webdriverio": render_js,
    "kotlin_appium": render_kotlin,
    "python_pytest": render_python,
    "python_pytest_bdd": render_pytest_bdd,
    "java_cucumber": render_java_cucumber,
    "js_cucumber": render_js_cucumber,
}

# Targets that exist ONLY as a Page-Object framework: they are generated from a crawl (the
# page structure comes from its screens), in either style, and have no flat emitter.
FRAMEWORK_ONLY_TARGETS: Dict[str, Callable[[FrameworkModel], Dict[str, str]]] = {
    "python_behave": render_behave,
    "kotlin_cucumber": render_kotlin_cucumber,
    "csharp_nunit": render_csharp,
    "csharp_reqnroll": render_reqnroll,
}


def build_framework_kit(result: CrawlResult, model: TestModel, app_package: str) -> Dict[str, str]:
    """A pytest Page-Object framework layout from a crawl (relative_path -> content)."""
    return render_python(build_framework_model(result, model, app_package))


def build_target_framework(
    target: str, result: CrawlResult, model: TestModel, app_package: str
) -> Optional[Dict[str, str]]:
    """The Page-Object framework for ``target`` (paths relative to ``<kit>/<target>/``), or
    ``None`` when the target has no framework renderer yet and should get the flat emitter."""
    if target == "kotlin_espresso":  # Android-only; also needs the crawl's toolkit and R namespace
        return render_espresso(build_framework_model(result, model, app_package), model)
    render = _TARGET_FRAMEWORKS.get(target) or FRAMEWORK_ONLY_TARGETS.get(target)
    if render is None:
        return None
    return render(build_framework_model(result, model, app_package))


def target_files(
    target: str, result: CrawlResult, model: TestModel, app_package: str, pom: bool
) -> Tuple[Dict[str, str], bool]:
    """(the files kit target ``target`` consists of, whether they form a framework project).

    A Page-Object framework when ``pom`` (or the target only exists as one) and it has a
    renderer; otherwise the flat emitter's files. Empty when a page-object-only target has
    no testable screen to build from."""
    if (pom or target in FRAMEWORK_ONLY_TARGETS) and model.cases:
        framework = build_target_framework(target, result, model, app_package)
        if framework:
            return framework, True
    if target in FRAMEWORK_ONLY_TARGETS:
        return {}, False
    from framework.codegen import get_emitter

    return get_emitter(target).emit(model), False


def generation_error_note(target: str, error: str) -> str:
    """``<kit>/<target>/GENERATION_ERROR.md`` — why a target has no tests, in its own folder."""
    return (
        f"# {target}: not generated\n\n"
        f"Generating this target failed, so it has no tests; the rest of the kit is unaffected.\n\n"
        f"```\n{error}\n```\n\n"
        "Please report it with this file and the crawl's inventory.json.\n"
    )


def refused_note(target: str, reason: str) -> str:
    """``<kit>/<target>/NOT_GENERATED.md`` — why a target the kit does not render for this app by
    design (:class:`~framework.codegen.ir.TargetRefused`) has no tests, in its own folder."""
    return (
        f"# {target}: not generated, by design\n\n"
        "This kit does not render this app, by design. It is no error, and the rest of the kit is unaffected.\n\n"
        f"{reason}\n"
    )


# Scenarios a written Page-Object target skips beyond the model's own (FrameworkModel.skipped),
# each with why: target -> [(scenario, reason)].
TargetSkips = Dict[str, List[Tuple[Scenario, str]]]


def target_skips(fm: Optional[FrameworkModel], toolkit: str, framework_targets: Collection[str]) -> TargetSkips:
    """What a written Page-Object target skips that the Appium kits run: the Espresso kit, a
    scenario using an element no View matcher locates (:func:`espresso_skips`). Its reports count
    and list these, so the kit never claims tests it does not run."""
    if fm is None or "kotlin_espresso" not in framework_targets:
        return {}
    skips = espresso_skips(fm, toolkit)
    return {"kotlin_espresso": skips} if skips else {}


def run_by_some_target(
    fm: Optional[FrameworkModel], skips: TargetSkips, targets: Collection[str]
) -> Optional[FrameworkModel]:
    """``fm`` with only the scenarios at least one written Page-Object target (``targets``) runs —
    what the coverage report counts as tested: a scenario every one of them skips (the Espresso kit,
    written alone) tests nothing."""
    if fm is None or not targets:
        return fm
    dropped = set.intersection(*({sc.name for sc, _ in skips.get(t, ())} for t in targets))
    return replace(fm, scenarios=[sc for sc in fm.scenarios if sc.name not in dropped]) if dropped else fm


def run_by_target(fm: Optional[FrameworkModel], skips: TargetSkips) -> Dict[str, FrameworkModel]:
    """Per target that skips some of ``fm``'s scenarios (``skips``), ``fm`` with only those it runs:
    the coverage report names each screen only that target's skipped tests reach as untested there,
    while the other targets' tests still test it."""
    if fm is None:
        return {}
    return {
        target: replace(fm, scenarios=[sc for sc in fm.scenarios if sc.name not in {s.name for s, _ in skipped}])
        for target, skipped in skips.items()
    }


def generation_report(
    fm: Optional[FrameworkModel],
    errors: Dict[str, str],
    skips: Optional[TargetSkips] = None,
    refused: Optional[Dict[str, str]] = None,
) -> str:
    """``generation-report.md``: every scenario that could not be built (and why), every scenario
    one target skips although the others run it (``skips``, :func:`target_skips`), every target the
    kit does not render for this app by design (``refused``), and every target whose generation
    failed — nothing the kit leaves out is left out silently."""
    out = ["# Generation report", ""]
    skipped = fm.skipped if fm is not None else []
    skips = skips or {}
    refused = refused or {}
    if not skipped and not errors and not skips and not refused:
        out.append("Everything the crawl found was generated.")
        return "\n".join(out) + "\n"
    titles = {p.name: p.title for p in fm.pages} if fm is not None else {}
    if skipped:
        out += ["## Not generated — needs attention", ""]
        out.append("Each is also in the kit as a skipped test that carries the reason.")
        out.append("")
        for sc in skipped:
            out.append(f"- **{titles.get(sc.group, sc.group)}** — {sc.title}: {sc.skip}")
        out.append("")
    for target, target_skipped in skips.items():
        out += [f"## Skipped in `{target}` only", ""]
        out.append("The other targets run these; this one holds each as a skipped test that carries the reason.")
        out.append("")
        for sc, why in target_skipped:
            out.append(f"- **{titles.get(sc.group, sc.group)}** — {sc.title}: {why}")
        out.append("")
    if refused:
        out += ["## Targets not generated, by design", ""]
        out += [f"- **{target}** — {why} (see `{target}/NOT_GENERATED.md`)" for target, why in refused.items()]
        out.append("")
    if errors:
        out += ["## Targets that failed", ""]
        out += [f"- **{target}** — {error} (see `{target}/GENERATION_ERROR.md`)" for target, error in errors.items()]
        out.append("")
    return "\n".join(out)


def cross_platform_renderer(target: str) -> Optional[Callable[[FrameworkModel], Dict[str, str]]]:
    """The renderer that writes ``target`` as one suite for both platforms, or None when the
    target has no cross-platform form (Maestro flows, Android-only Espresso)."""
    return _TARGET_FRAMEWORKS.get(target) or FRAMEWORK_ONLY_TARGETS.get(target)

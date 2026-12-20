"""
Adapter: framework.model.AppModel (the canonical, pydantic app model) -> codegen IR.

This is the bridge that lets the codegen pipeline (and the CLI) generate test
code in any registered language from a recorded app model. It consumes the
richer pydantic model.Screen /
model.Element / model.Selector instead of the legacy core.engine dataclasses.

v1 produces a smoke suite: per screen, launch the app and assert each element
with a usable locator is visible. As flows mature this grows into real paths.
"""

from __future__ import annotations

from typing import Any, List, Optional

from framework.codegen.ir import (
    ActionType,
    AssertionType,
    Platform,
    Selector,
    SelectorStrategy,
    Step,
    TestCase,
    TestModel,
)
from framework.model.app_model import AppModel
from framework.model.element import Element

# model.Selector encodes locators as "strategy:value" strings; map the prefix
# to an abstract IR strategy.
_PREFIX_TO_STRATEGY = {
    "id": SelectorStrategy.ID,
    "resource-id": SelectorStrategy.ID,
    "accessibility": SelectorStrategy.ACCESSIBILITY_ID,
    "accessibility_id": SelectorStrategy.ACCESSIBILITY_ID,
    "xpath": SelectorStrategy.XPATH,
    "class": SelectorStrategy.CLASS_NAME,
    "class_name": SelectorStrategy.CLASS_NAME,
    "text": SelectorStrategy.TEXT,
}

# Stability scores mirror selector_scorer's ranking.
_STRATEGY_SCORE = {
    SelectorStrategy.ACCESSIBILITY_ID: 0.95,
    SelectorStrategy.ID: 0.90,
    SelectorStrategy.TEXT: 0.60,
    SelectorStrategy.CLASS_NAME: 0.50,
    SelectorStrategy.XPATH: 0.30,
}


def _parse_locator(raw: str, description: str) -> Optional[Selector]:
    """Parse a model.Selector locator string ("id:foo", "accessibility:bar",
    a bare xpath, ...) into an IR Selector."""
    if not raw:
        return None
    prefix, sep, value = raw.partition(":")
    strategy = _PREFIX_TO_STRATEGY.get(prefix.strip().lower()) if sep else None
    if strategy is None:
        # No recognised prefix: treat a leading "/" as xpath, else an id.
        strategy = SelectorStrategy.XPATH if raw.startswith("/") else SelectorStrategy.ID
        value = raw
    return Selector(
        strategy=strategy,
        value=value.strip(),
        score=_STRATEGY_SCORE.get(strategy, 0.5),
        description=description,
    )


def _selector_for(element: Element) -> Optional[Selector]:
    """Build a ranked IR Selector (primary + fallbacks) from a model.Element."""
    sel = element.selector
    candidates: List[Selector] = []

    if sel.test_id:
        candidates.append(Selector(SelectorStrategy.ACCESSIBILITY_ID, sel.test_id, score=0.95, description=element.id))
    for raw in (sel.android, sel.xpath, *sel.android_fallback):
        parsed = _parse_locator(raw, element.id) if raw else None
        if parsed is not None:
            candidates.append(parsed)

    if not candidates:
        return None

    # Rank by stability, drop duplicate (strategy, value) pairs.
    seen = set()
    ranked: List[Selector] = []
    for cand in sorted(candidates, key=lambda c: c.score, reverse=True):
        key = (cand.strategy, cand.value)
        if key in seen:
            continue
        seen.add(key)
        ranked.append(cand)

    primary, *rest = ranked
    primary.fallbacks = rest
    return primary


def _case_name(screen_name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in screen_name.strip().lower())
    return "_".join(filter(None, cleaned.split("_"))) or "screen"


def _unique(name: str, used: set) -> str:
    """Ensure a case name is unique, appending _2, _3… on collision.

    Two screens can sanitise to the same name ('Home' and 'home!'), and the case
    name becomes a method name: the pytest module would define ``test_home``
    twice (the second silently shadowing the first, so a test disappears without
    a signal) and the Java class two ``home()`` methods, which is a compile error.
    """
    candidate, n = name, 2
    while candidate in used:
        candidate = f"{name}_{n}"
        n += 1
    used.add(candidate)
    return candidate


def build_smoke_model(
    app_model: AppModel,
    app_package: str,
    suite_name: str = "SmokeFlow",
    app_activity: Optional[str] = None,
    paths: Optional[Any] = None,
    toolkit: str = "native",
) -> TestModel:
    """Build a smoke TestModel from a recorded AppModel: one TestCase per screen that
    reaches the screen and asserts each locatable element is visible.

    ``paths`` (:class:`framework.codegen.source_app_model.NavigationPaths`) says how each
    screen is reached from the entry screen: its case taps that way first, so the checks run
    ON that screen. A screen with no known path keeps launch-only, and its launch step says
    so — the checks then assume the screen is what the app opens on.

    ``toolkit`` is the app's UI toolkit (:attr:`TestModel.toolkit`), e.g. ``compose`` for a source
    that locates controls by ``Modifier.testTag`` (see :func:`~framework.codegen.source_app_model.source_toolkit`)."""
    cases: List[TestCase] = []
    used_names: set = set()
    for screen in app_model.screens.values():
        steps = _reach(screen.name, paths)
        for element in screen.elements:
            selector = _selector_for(element)
            if selector is None:
                continue
            steps.append(
                Step(
                    ActionType.ASSERT,
                    selector=selector,
                    assertion=AssertionType.VISIBLE,
                    description=f"{element.type.value} {element.id} is visible",
                )
            )
        if any(step.action is ActionType.ASSERT for step in steps):  # only emit a case that checks something
            cases.append(
                TestCase(
                    name=_unique(_case_name(screen.name), used_names),
                    steps=steps,
                    description=f"Smoke test for {screen.name}",
                )
            )

    return TestModel(
        name=suite_name,
        app_package=app_package,
        # Honour the model's own platform (was hardwired to Android, so iOS models
        # emitted Android drivers/locators). Map by value; default Android.
        platform=_ir_platform(app_model),
        app_activity=app_activity,
        cases=cases,
        description="Auto-generated smoke suite from the recorded app model.",
        toolkit=toolkit,
    )


def _reach(screen: str, paths: Optional[Any]) -> List[Step]:
    """Launch, then the taps that reach ``screen`` from the entry screen (when known)."""
    if paths is None:
        return [Step(ActionType.LAUNCH, description=f"Open {screen}")]
    taps = paths.taps.get(screen)
    if taps is None:
        reason = "the app opens on it" if paths.entry is None else f"no known path from {paths.entry}"
        return [Step(ActionType.LAUNCH, description=f"Open the app ({reason}: checks assume {screen} is shown)")]
    steps = [Step(ActionType.LAUNCH, description="Open the app")]
    for element in taps:
        selector = _selector_for(element)
        if selector is not None:
            steps.append(Step(ActionType.TAP, selector=selector, description=f"Tap {element.text or element.id}"))
    return steps


def _ir_platform(app_model: AppModel) -> Platform:
    """The codegen-IR platform for an AppModel, from its meta (default Android)."""
    raw = getattr(getattr(app_model.meta, "platform", None), "value", None)
    try:
        return Platform(raw) if raw else Platform.ANDROID
    except ValueError:
        return Platform.ANDROID

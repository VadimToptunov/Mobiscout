"""
Kotlin + Espresso emitter (Android instrumented tests, BDD-free).

The Espresso flavour of Kotlin. Unlike every other target so far, Espresso is
NOT WebDriver/Appium: tests run on-device in the androidTest source set against
the real view hierarchy. The IR is reused unchanged, but this emitter maps it
onto a different surface and honestly handles the concepts Espresso lacks:

  * LAUNCH    -> an ActivityScenarioRule (not a runtime call)
  * XPATH     -> no equivalent; a form that names a view by its id, text and content
    description (also inside a container) is rendered as the View matchers that say the
    same, any other is annotated as skipped (a sign-in field is located by the words that
    name it instead, see _hinted_field)
  * fallbacks -> not expressed at runtime; the primary matcher is used
  * WAIT      -> Espresso auto-synchronizes; omitted
  * BACK      -> Espresso.pressBack()
  * DEEP_LINK / SWITCH_CONTEXT / non-back keys -> no equivalent; annotated as
    skipped rather than dropped, so the assertion that follows is explainable

Per-step rendering is done here (in Python) because of these special cases; the
template just lays out the class and emits the prepared lines.
"""

from __future__ import annotations

from typing import Dict, List

from framework.codegen.emitters._escape import single_line
from framework.codegen.emitters._espresso_common import (
    ANDROID_TEST_ROOT,
    activity_class,
    activity_fqn,
    matcher_expr,
    private_framework_id,
    r_import,
    refuse_flutter,
    uses_app_r,
)
from framework.codegen.emitters._kotlin_common import TOTP_CODE, kotlin_str
from framework.codegen.emitters._naming import camel, pascal
from framework.codegen.emitters.base import Emitter
from framework.codegen.ir import ActionType, AssertionType, Step, TestCase, TestModel
from framework.codegen.targets import Target, register
from framework.core.engine import Language


def _hinted_field(hints: List[str]) -> str:
    """A sign-in field by the words that name it (:attr:`Step.hints`) — the text field whose
    resource name, description or hint contains one — where the other targets use an XPath,
    which Espresso has not."""
    named = ", ".join(
        f"{matcher}(containsString({kotlin_str(h)}))"
        for h in hints
        for matcher in ("withResourceName", "withContentDescription", "withHint")
    )
    return f"allOf(isAssignableFrom(EditText::class.java), anyOf({named}))"


def _typed_value(step: Step) -> str:
    """The Kotlin expression a TYPE step types: a one-time code, a credential, or the literal."""
    if step.otp:
        return f"oneTimeCode({kotlin_str(step.env)})"
    if step.env:
        return f"credential({kotlin_str(step.env)})"
    return kotlin_str(step.text)


def _skipped(step: Step, what: str) -> str:
    """The comment standing in for a step on an element Espresso cannot locate, saying why."""
    hidden = private_framework_id(step.selector)
    if hidden:
        return f"// SKIPPED — {hidden} is not public in android.R, so Espresso cannot name it for this {what}"
    return f"// SKIPPED — Espresso has no XPath locator for this {what}"


def _element_action(step: Step, toolkit: str) -> str:
    """One Espresso statement for a tap, type, long press or scroll-to on an element."""
    a = step.action
    matcher = matcher_expr(step.selector, toolkit)
    if matcher is None and step.hints:
        matcher = _hinted_field(step.hints)
    if matcher is None:
        return _skipped(step, a.value)
    if a is ActionType.TAP:
        return f"onView({matcher}).perform(click())"
    if a is ActionType.LONG_PRESS:
        return f"onView({matcher}).perform(longClick())"
    if a is ActionType.SCROLL_TO:
        return f"onView({matcher}).perform(scrollTo())"
    return f"onView({matcher}).perform(typeText({_typed_value(step)}), closeSoftKeyboard())"


def _render_case(case: TestCase, toolkit: str) -> List[str]:
    """Render a case's steps to Espresso Kotlin statements (no indentation); ``toolkit`` is the
    model's, which says whether a bare id is a View id or a Compose testTag."""
    lines: List[str] = []
    for step in case.steps:
        if step.description:
            lines.append(f"// {single_line(step.description)}")
        a = step.action
        if a is ActionType.LAUNCH:
            lines.append("// (app launched by ActivityScenarioRule above)")
        elif a is ActionType.BACK:
            lines.append("pressBack()")
        elif a is ActionType.SWIPE:
            swipe = {
                "up": "swipeUp",
                "down": "swipeDown",
                "left": "swipeLeft",
                "right": "swipeRight",
            }.get((step.direction or "up").lower(), "swipeUp")
            lines.append(f"onView(isRoot()).perform({swipe}())")
        elif a is ActionType.WAIT:
            lines.append("// (Espresso auto-synchronizes with the UI thread; explicit wait omitted)")
        elif a in (ActionType.TAP, ActionType.TYPE, ActionType.LONG_PRESS, ActionType.SCROLL_TO):
            lines.append(_element_action(step, toolkit))
        elif a is ActionType.PRESS_KEY:
            # Espresso drives views, not the device: pressBack() is the only key it
            # exposes. Anything else needs UiAutomator, so say so instead of
            # dropping the step and leaving the next assertion to fail unexplained.
            if (step.text or "").upper() == "BACK":
                lines.append("pressBack()")
            else:
                lines.append(f"// SKIPPED — Espresso has no key press for {single_line(step.text) or 'this key'}")
        elif a is ActionType.DEEP_LINK:
            lines.append("// SKIPPED — Espresso has no deep-link action; launch the activity with the Intent instead")
        elif a is ActionType.SWITCH_CONTEXT:
            lines.append("// SKIPPED — Espresso drives the native hierarchy; WebView content needs Espresso-Web")
        elif a is ActionType.ASSERT:
            matcher = matcher_expr(step.selector, toolkit)
            if matcher is None:
                lines.append(_skipped(step, "assertion"))
            elif step.assertion is AssertionType.VISIBLE:
                lines.append(f"onView({matcher}).check(matches(isDisplayed()))")
            elif step.assertion is AssertionType.ENABLED:
                lines.append(f"onView({matcher}).check(matches(isEnabled()))")
            elif step.assertion is AssertionType.TEXT_EQUALS:
                lines.append(f"onView({matcher}).check(matches(withText({kotlin_str(step.expected)})))")
    return lines


class KotlinEspressoEmitter(Emitter):
    target_id = "kotlin_espresso"

    def _register_filters(self) -> None:
        self.env.globals["totp_code"] = TOTP_CODE

    def emit(self, model: TestModel) -> Dict[str, str]:
        refuse_flutter(model)
        class_name = f"{pascal(model.name)}Test"
        cases = [{"name": camel(c.name), "lines": _render_case(c, model.toolkit)} for c in model.cases]
        code = "\n".join(line for case in cases for line in case["lines"])
        content = self.env.get_template("test_file.kt.j2").render(
            model=model,
            class_name=class_name,
            activity=activity_class(model),
            activity_fqn=activity_fqn(model),
            cases=cases,
            # Only when a View id is used: an import of an R the package lacks fails even unused.
            r_import=r_import(model) if uses_app_r(code) else [],
            # The matchers a translated XPath composes (allOf(withText(..), isDescendantOfA(..))).
            composes={name: f"{name}(" in code for name in ("allOf", "anyOf", "isDescendantOfA")},
        )
        # In an androidTest source root, under mobiscout/ to match the file's `package mobiscout`:
        # copied into the app module as it is, Gradle compiles it.
        return {f"{ANDROID_TEST_ROOT}/mobiscout/{class_name}.kt": content}


register(
    Target(
        id="kotlin_espresso",
        language=Language.KOTLIN,
        runner="espresso",
        binding="espresso",
        file_extension=".kt",
        description="Kotlin + Espresso, Android instrumented tests (not WebDriver)",
    ),
    KotlinEspressoEmitter,
)

"""
Shared Espresso rendering helpers (Android instrumented tests).

Espresso is NOT WebDriver: tests run on-device against the real view hierarchy
using Hamcrest ViewMatchers, there is no remote driver, no XPath, and no
runtime fallback chain. So the IR selector strategies map onto a *different*
surface here, and some IR concepts have no Espresso equivalent:

  * XPATH      -> Espresso has no XPath. The forms a crawl writes that name a view by its
                  id, text and content description, also inside a container
                  (``//*[@resource-id="..:id/toolbar"]//*[@text="Queue"]``: the title, not
                  the tab), are translated to the View matchers that say the same
                  (``allOf(withText("Queue"), isDescendantOfA(withId(R.id.toolbar)))``);
                  any other form returns None so the emitter can skip/annotate it.
  * a framework id (``android:id/button1``, an AlertDialog's button) -> ``android.R.id``:
                  it is not in the app's R class. Only the ids ``android.R`` makes public;
                  a private one (``android:id/alertTitle``) has no matcher, since a reference
                  to it does not compile.
  * fallbacks  -> Espresso resolves a single matcher; the primary is used and
                  fallbacks are not expressed at runtime.
  * a Jetpack Compose testTag (a bare id that is no R.id name, any bare id in
                  a Compose app, or the ``//*[@resource-id="<tag>"]`` XPath a crawl
                  locates a bare id by) -> refused: it names a Compose node, which no
                  View matcher reaches.

This is the honest "separate model" the Espresso flavour requires.
"""

from __future__ import annotations

import re
from typing import List, Optional

from framework.codegen.emitters._kotlin_common import kotlin_str
from framework.codegen.ir import (
    FLUTTER_STRATEGIES,
    Selector,
    SelectorStrategy,
    TargetRefused,
    TestModel,
    bare_resource_id,
    unsupported_flutter,
)

# Where the tests sit, in the kit as in the app module: a source root Gradle compiles for
# androidTest (src/androidTest/kotlin), so copying the kit's src/ into the module puts them there.
ANDROID_TEST_ROOT = "src/androidTest/kotlin"

# The test dependencies Espresso needs in the app module's build.gradle(.kts).
GRADLE_SNIPPET = (
    "dependencies {\n"
    '    androidTestImplementation("androidx.test.ext:junit:1.2.1")\n'
    '    androidTestImplementation("androidx.test.espresso:espresso-core:3.6.1")\n'
    '    androidTestImplementation("androidx.test:runner:1.6.2")\n'
    "}\n\n"
    "android {\n"
    "    defaultConfig {\n"
    '        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"\n'
    "    }\n"
    "}\n"
)


def r_import(model: TestModel) -> List[str]:
    """The lines importing the app's R class: from its module's Gradle namespace when the kit
    read it (:attr:`TestModel.namespace`), else from the installed package, saying so — R is not
    there when the build adds an ``applicationIdSuffix``."""
    if model.namespace:
        return [f"import {model.namespace}.R"]
    return [
        "// R is generated in the app module's Gradle `namespace`, which neither the source, the build nor",
        "// the installed app told: this assumes the installed package. If the build adds an applicationIdSuffix",
        '// (".debug"), import <namespace>.R instead.',
        f"import {model.app_package}.R",
    ]


def uses_app_r(code: str) -> bool:
    """Whether Kotlin ``code`` names an id of the app's R class (``R.id.x``) — an import of an R the
    package lacks fails even unused, and a framework id (``android.R.id.button1``) needs none."""
    return re.search(r"(?<![\w.])R\.id\.", code) is not None


def resource_id_segment(value: str) -> str:
    """Reduce an Appium resource-id to the R.id segment Espresso needs.
    e.g. ``com.example:id/user_field`` or ``user_field`` -> ``user_field``."""
    return value.split("/")[-1].split(":")[-1]


def unsupported_compose_tag(tag: str) -> ValueError:
    """Why the Espresso kit refuses an app located by a Jetpack Compose testTag.

    A testTag exposed with ``testTagsAsResourceId`` reaches the crawl as a bare resource-id
    (``home.currencySegment.EUR``, ``loginButton``): no ``<package>:id/`` prefix. It names a
    Compose semantics node, not a View, so ``withId(R.id.home.currencySegment.EUR)`` would not
    compile, nor would ``withId(R.id.loginButton)`` in an app with no such R.id, and no View
    matcher would find the node if it did."""
    return TargetRefused(
        f"The Espresso kit refuses this app: {tag!r} is a Jetpack Compose testTag, not an Android "
        f"View id, and Espresso's View matchers (withId(R.id...)) can neither name nor find a Compose "
        f"node, so the tests would not compile. Generate an Appium kit instead (python_pytest, "
        f"java_testng, kotlin_appium, ...): it locates testTags exposed with testTagsAsResourceId by "
        f"XPath on @resource-id. "
        f"Mobiscout has no Compose test target (createComposeRule / onNodeWithTag) yet."
    )


def refuse_flutter(model: TestModel) -> None:
    """Refuse a Flutter app outright, whatever its locators look like.

    Flutter paints the whole UI into one ``FlutterView``; what a crawl locates there are semantics
    nodes projected into the accessibility tree (Route A) or integration-driver finders (Route B),
    never Android Views. A ``withContentDescription(...)`` on one compiles and finds nothing."""
    if model.toolkit != "flutter":
        return
    raise TargetRefused(
        "The Espresso kit refuses this app: it is a Flutter app. Flutter draws its UI into one "
        "FlutterView, and the controls the crawl found are Flutter semantics nodes, not Android Views, "
        "so Espresso's View matchers (withId, withContentDescription, withText) cannot find them. "
        "Generate the Appium Python, Java, or Kotlin kit instead (python_pytest, java_testng, "
        "kotlin_appium, ...): it reaches them through the accessibility tree, or through the Flutter "
        "integration driver on a build made for it (Route B). Tests that run inside a Flutter app are "
        "Flutter's own integration_test."
    )


def matcher_expr(sel: Optional[Selector], toolkit: str = "native") -> Optional[str]:
    """Render a Hamcrest ViewMatcher for one selector, or None if the strategy
    has no Espresso equivalent (XPath), it names a framework id ``android.R`` does not make public
    (:func:`private_framework_id`), or there is no selector. Raises for a
    locator Espresso cannot express at all: a Flutter finder or a Compose testTag.
    ``toolkit`` is the model's (:attr:`TestModel.toolkit`): in a Compose app a bare id is a testTag."""
    if sel is None:
        return None
    s = sel.strategy
    if s in FLUTTER_STRATEGIES:
        # Espresso runs in-process against the native view hierarchy; it cannot
        # see widgets inside the Flutter canvas at all.
        raise unsupported_flutter("The Espresso kit")
    if s is SelectorStrategy.ID:
        # A View id: crawled ``<package>:id/<name>``, an ``id/<name>`` reference, or a bare R.id name.
        # In a Compose app a bare name is a testTag even when it looks like an R.id name
        # (``loginButton``): uiautomator reports every View id with its ``<package>:id/`` prefix,
        # and the source path locates by id only a ``Modifier.testTag``.
        bare_view_id = sel.value.isidentifier() and toolkit != "compose"
        if not (":id/" in sel.value or sel.value.startswith("id/") or bare_view_id):
            raise unsupported_compose_tag(sel.value)
        return _with_id(sel.value)
    if s is SelectorStrategy.ACCESSIBILITY_ID:
        return f"withContentDescription({kotlin_str(sel.value)})"
    if s is SelectorStrategy.TEXT:
        return f"withText({kotlin_str(sel.value)})"
    if s is SelectorStrategy.CLASS_NAME:
        return f"withClassName(equalTo({kotlin_str(sel.value)}))"
    if s is SelectorStrategy.XPATH:
        # A bare resource-id is located by ``//*[@resource-id="<tag>"]``. In a Compose app that is a
        # testTag; elsewhere a WebView's HTML id or a React Native testID — XPath only, not refused.
        tag = bare_resource_id(sel)
        if tag is not None and toolkit == "compose":
            raise unsupported_compose_tag(tag)
        return xpath_matcher(sel.value, toolkit)
    raise ValueError(f"Unsupported selector strategy for Espresso: {s}")


# The framework View ids ``android.R.id`` makes public on every compileSdk from 29 on
# (``javap -cp <android-29 android.jar> 'android.R$id'``, less its accessibilityAction* ids, which name
# no View). The framework's other ids (alertTitle, parentPanel, search_src_text, ...) are private: a
# reference to one fails the whole androidTest compile.
PUBLIC_FRAMEWORK_IDS = frozenset("""
    addToDictionary autofill background button1 button2 button3 candidatesArea checkbox closeButton content
    copy copyUrl custom cut edit empty extractArea hint home icon icon1 icon2 icon_frame input inputArea
    inputExtractEditText keyboardView list list_container mask message navigationBarBackground paste
    pasteAsPlainText primary progress redo replaceText secondaryProgress selectAll selectTextMode
    selectedIcon shareText startSelectingText statusBarBackground stopSelectingText summary
    switchInputMethod switch_widget tabcontent tabhost tabs text1 text2 textAssist title toggle undo
    widget_frame
    """.split())
_FRAMEWORK_ID = re.compile(r"android:id/(\w+)")


def private_framework_id(sel: Optional[Selector]) -> Optional[str]:
    """The framework id an id or XPath locator names that ``android.R`` does not make public
    (``android:id/alertTitle``), or None: Espresso's ``withId`` cannot name it."""
    if sel is None or sel.strategy not in (SelectorStrategy.ID, SelectorStrategy.XPATH):
        return None
    hidden = [name for name in _FRAMEWORK_ID.findall(sel.value) if name not in PUBLIC_FRAMEWORK_IDS]
    return f"android:id/{hidden[0]}" if hidden else None


def _with_id(resource_id: str) -> Optional[str]:
    """``withId`` for a View id: a framework id (``android:id/button1``) from ``android.R``, which
    the app's R class does not hold; any other from the app's R. None for a framework id
    ``android.R`` does not make public (:data:`PUBLIC_FRAMEWORK_IDS`)."""
    name = resource_id_segment(resource_id)
    if not resource_id.startswith("android:id/"):
        return f"withId(R.id.{name})"
    return f"withId(android.R.id.{name})" if name in PUBLIC_FRAMEWORK_IDS else None


_XPATH_LITERAL = r"""(?:"[^"]*"|'[^']*')"""
# One ``@attr=value`` condition of an XPath step; a value may be a concat() of literals (it holds both quotes).
_XPATH_CONDITION = re.compile(
    rf"""\s*@([\w-]+)\s*=\s*({_XPATH_LITERAL}|concat\(\s*{_XPATH_LITERAL}(?:\s*,\s*{_XPATH_LITERAL})*\s*\))\s*"""
)
_XPATH_JOIN = re.compile(r"(and|or)\b")


def _condition_matcher(attr: str, literal: str, toolkit: str) -> Optional[str]:
    """The View matcher of one XPath condition, or None when no View matcher says the same: the
    accessibility class the crawl recorded (``android.widget.TextView`` for an AppCompatTextView,
    whose Java class ``withClassName`` reads differs), ``@clickable``, ``@package``, ``starts-with``."""
    value = "".join(piece[1:-1] for piece in re.findall(_XPATH_LITERAL, literal))
    if attr == "text":
        return f"withText({kotlin_str(value)})"
    if attr == "content-desc":
        return f"withContentDescription({kotlin_str(value)})"
    if attr != "resource-id":
        return None
    if ":id/" in value:
        return _with_id(value)
    if toolkit == "compose":
        raise unsupported_compose_tag(value)
    return None  # a WebView's HTML id or a React Native testID: no View id


def xpath_matcher(xpath: str, toolkit: str = "native") -> Optional[str]:
    """The View matcher that finds what an Android XPath of the crawl's ``//*[COND and|or COND]``
    family finds, also scoped inside the match of another (``//*[A]//*[B]``: a B inside an A) — or
    None for any other form, or a condition no View matcher expresses (:func:`_condition_matcher`).
    Raises for a Compose testTag in it, as :func:`matcher_expr` does for a bare one."""
    steps: List[str] = []
    pos = 0
    while pos < len(xpath):
        if not xpath.startswith("//*[", pos):
            return None
        pos += 4
        terms: List[str] = []
        joins = set()
        while True:
            m = _XPATH_CONDITION.match(xpath, pos)
            if m is None:
                return None
            term = _condition_matcher(m.group(1), m.group(2), toolkit)
            if term is None:
                return None
            terms.append(term)
            pos = m.end()
            if xpath.startswith("]", pos):
                pos += 1
                break
            j = _XPATH_JOIN.match(xpath, pos)
            if j is None:
                return None
            joins.add(j.group(1))
            pos = j.end()
        if len(joins) > 1:
            return None
        combine = "anyOf" if joins == {"or"} else "allOf"
        steps.append(terms[0] if len(terms) == 1 else f"{combine}({', '.join(terms)})")
    matcher = steps[0] if steps else None
    for step in steps[1:]:
        inner = step[len("allOf(") : -1] if step.startswith("allOf(") else step
        matcher = f"allOf({inner}, isDescendantOfA({matcher}))"
    return matcher


def activity_fqn(model: TestModel) -> str:
    """The fully-qualified Activity class to import.

    Appium accepts the activity either package-relative (``.MainActivity``) or
    fully qualified (``com.example.app.ui.LoginActivity``), and users normally
    paste the latter. Joining the app package onto a qualified name would import
    ``com.example.app.LoginActivity`` — a class that doesn't exist, so the
    generated instrumented test never compiles. Only the relative form is joined.
    """
    activity = model.app_activity or ".MainActivity"
    if activity.startswith("."):
        return f"{model.app_package}{activity}"
    return activity if "." in activity else f"{model.app_package}.{activity}"


def activity_class(model: TestModel) -> str:
    """The simple Activity class name for ActivityScenarioRule (from the IR's
    app_activity, defaulting to MainActivity)."""
    return activity_fqn(model).split(".")[-1] or "MainActivity"

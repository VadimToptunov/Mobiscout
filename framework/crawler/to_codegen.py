"""
Bridge: crawler output -> codegen IR + audits.

Turns a CrawlResult into a comprehensive codegen TestModel (not just a smoke
suite): per-screen state checks, navigation/interaction flows from the recorded
transitions, plus a standalone accessibility audit. This is the
"explore -> automate" seam that closes the golden path:

    AppCrawler.crawl() -> CrawlResult -> build_test_model -> emitter -> test code
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence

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
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.locator_check import resolve, resolves_to
from framework.crawler.models import GESTURE_KINDS, is_relative_time


def _auth_field_selector(hints: List[str], platform: str) -> Selector:
    """A best-effort locator for a login/gate input by its hints (username / password
    / code) — an id/label/text substring match, the same fuzz the crawl used. Low
    score: it's a generated-auth convenience, flagged fragile for a human to firm up."""
    attrs = ("@name", "@label", "@value") if platform == "ios" else ("@resource-id", "@content-desc", "@text")
    words = [h.strip() for h in hints]
    value = "//*[" + " or ".join(f"contains({a},'{h}')" for h in words for a in attrs) + "]"
    return Selector(SelectorStrategy.XPATH, value, score=0.4, description=f"{words[0]} field")


# The variable the crawl reads the authenticator secret from (--otp-secret's fallback); a kit
# reads it too, and computes the current code from it.
OTP_SECRET_ENV = "MOBISCOUT_OTP_SECRET"


def credential_env(hint: str) -> str:
    """The environment variable a kit reads a sign-in field's value from: ``user`` ->
    ``MOBISCOUT_LOGIN_USER``, ``password`` -> ``MOBISCOUT_LOGIN_PASSWORD`` — the names the
    crawl itself reads them from — and any other field likewise (``email`` ->
    ``MOBISCOUT_LOGIN_EMAIL``)."""
    return "MOBISCOUT_LOGIN_" + (re.sub(r"[^A-Z0-9]+", "_", hint.upper()).strip("_") or "VALUE")


def waypoints_to_steps(waypoints: Optional[List[Any]], platform: str = "android") -> List[Step]:
    """Turn the crawl's gate-passing waypoints (login / OTP / passcode / permission)
    into IR steps, so a generated test reproduces the auth a behind-it screen needs
    to be reached — without it, that test just stalls on the login. Accepts waypoint
    dicts (from config) or Waypoint objects.

    A filled value is a credential, and kits are committed: each field's step types an
    environment variable (:func:`credential_env`) at run time, never the value itself — and a
    one-time code is computed at run time from ``MOBISCOUT_OTP_SECRET``, the secret the crawl
    read it from."""
    steps: List[Step] = []
    for wp in waypoints or []:
        action = wp.get("action") if isinstance(wp, dict) else getattr(wp, "action", None)
        data = (wp.get("data") if isinstance(wp, dict) else getattr(wp, "data", None)) or {}
        if action == "fill":
            for hint in data.get("fields") or {}:
                steps.append(
                    Step(
                        ActionType.TYPE,
                        selector=_auth_field_selector([str(hint)], platform),
                        env=credential_env(str(hint)),
                        hints=[str(hint)],
                        description=f"Enter {hint}",
                    )
                )
        elif action == "totp":
            # The crawl types the code into the field named "otp" (or "code"): so does the kit.
            hints = [str(data.get("field") or "otp"), "code"]
            steps.append(
                Step(
                    ActionType.TYPE,
                    selector=_auth_field_selector(hints, platform),
                    env=OTP_SECRET_ENV,
                    otp=True,
                    hints=hints,
                    description="Enter the one-time code",
                )
            )
        if action in ("fill", "totp"):
            submit = data.get("submit")
            if submit:
                # Each gate's submit its own BDD target: one name for both would locate the second
                # by the first's label.
                name = "submit" if action == "fill" else "code submit"
                steps.append(
                    Step(
                        ActionType.TAP,
                        selector=Selector(SelectorStrategy.TEXT, str(submit), description=name),
                        description=f"Tap {submit}",
                    )
                )
        elif action in ("tap", "grant"):
            target = data.get("target") or data.get("button") or "Allow"
            steps.append(
                Step(ActionType.TAP, selector=Selector(SelectorStrategy.TEXT, str(target)), description=f"Tap {target}")
            )
    return steps


if TYPE_CHECKING:
    from framework.crawler.graph import InteractionGraph


def _looks_dynamic(text: str) -> bool:
    """Whether a visible-text value looks run-to-run *unstable* — so a locator
    built from it is fragile and should score lower. Harvested from the former
    ``selectors.selector_scorer``: flags multi-digit runs (counts, ids, times),
    currency amounts, and very short strings (often generated/opaque)."""
    if _has_data_digits(text):
        return True
    return len(text.strip()) < 3


def _has_data_digits(text: str) -> bool:
    """Whether a text carries app data — a multi-digit run (a count, an id, a time) or a
    currency amount. Narrower than :func:`_looks_like_data`: a lone key label such as ``5``
    is not data here, so a keypad key can still be located by its label."""
    return bool(re.search(r"\d{2,}", text)) or any(symbol in text for symbol in ("$", "€", "£", "¥"))


def _looks_verbose(text: str) -> bool:
    """Whether a visible-text value is a sentence/paragraph rather than a label — a
    help blurb, a screen description, a marketing line. Locating (let alone
    *asserting*) by such a string is brittle and meaningless: it breaks on any copy
    tweak and reads like a drunk transcript ('… is visible' on a 100-char paragraph).
    So a verbose string scores below the assert bar — still usable as a last-resort
    tap target, never as a state assertion or a screen/test name."""
    stripped = (text or "").strip()
    if len(stripped) > 40:
        return True
    if len(stripped.split()) > 6:
        return True
    # Sentence punctuation mid-string marks prose, not a control label.
    return bool(re.search(r"[.!?…]\s|\s[—–-]\s|[,;:]\s", stripped))


def _xpath_literal(value: str) -> str:
    """A quote-safe XPath string literal: whichever quote the value lacks, or concat()
    if it has both."""
    if '"' not in value:
        return f'"{value}"'
    if "'" not in value:
        return f"'{value}'"
    pieces = value.split('"')  # contains both quote kinds — build a concat() literal
    return "concat(" + ", '\"', ".join(f'"{p}"' for p in pieces) + ")"


def _resource_id_xpath(rid: str) -> str:
    """The Android XPath that locates a bare resource-id (a Compose testTag) as-is."""
    return f"//*[@resource-id={_xpath_literal(rid)}]"


def _xpath_by_label(value: str) -> str:
    """An iOS-safe XPath that locates an element by its visible label / name."""
    lit = _xpath_literal(value)
    return f"//*[@label={lit} or @name={lit}]"


def _flutter_widget_type(class_name: str) -> str:
    """The real Flutter widget type from the synthesized class name (``flutter_mode``
    prefixes it ``Flutter``). The two input sentinels collapse back to ``TextField`` —
    ``SecureTextField`` is not a Flutter widget type."""
    t = (class_name or "")[len("Flutter") :] or "Widget"
    return "TextField" if t == "SecureTextField" else t


def _flutter_selector_for(element: CrawlElement) -> Selector:
    """Ranked Flutter (Route B) locator for a widget enumerated through
    :func:`framework.crawler.flutter_mode.build_flutter_screen`.

    A closed family of integration-driver finders (see :class:`SelectorStrategy`),
    ranked by stability: a developer-assigned **ValueKey** (landed in ``resource_id``)
    outranks a **semantics label** (``content_desc``; shifts with localisation), which
    outranks the visible **text**, and a bare **widget type** is the last resort — it
    matches the first widget of its kind, the Flutter analogue of a positional locator,
    never stable enough to assert on (score below :data:`_ASSERTABLE_SCORE`). The widget
    type is always known, so a Flutter control is never unlocatable (no native fallback,
    which would not resolve on the canvas)."""
    candidates: List[Selector] = []
    key = (element.resource_id or "").strip()  # ValueKey landed in resource-id
    if key:
        candidates.append(Selector(SelectorStrategy.FLUTTER_KEY, key, score=0.95, description=element.label))
    label = (element.content_desc or "").strip()  # semantics label landed in content-desc
    if label:
        candidates.append(Selector(SelectorStrategy.FLUTTER_SEMANTICS, label, score=0.90, description=element.label))
    txt = (element.text or "").strip()
    if txt:
        # Same fragility penalty as a native text locator: a dynamic/verbose string
        # drops below the assert bar while staying a usable tap target.
        text_score = 0.42 if (_looks_dynamic(txt) or _looks_verbose(txt)) else 0.60
        candidates.append(Selector(SelectorStrategy.FLUTTER_TEXT, txt, score=text_score, description=element.label))
    widget_type = _flutter_widget_type(element.class_name)
    candidates.append(Selector(SelectorStrategy.FLUTTER_TYPE, widget_type, score=0.3, description=widget_type))
    primary, *rest = candidates
    primary.fallbacks = rest
    return primary


def _selector_for(element: CrawlElement, platform: str = "android") -> Optional[Selector]:
    """Ranked IR selector (primary + fallbacks) from a crawled element.

    Accessibility-id and resource-id map identically on both platforms, but a
    *visible-text* locator does not: Android wants a uiautomator ``text()``
    selector, whereas iOS has no such thing — it must match the element's
    ``label`` via XPath. So the text tier is rendered per platform.

    A Flutter (Route B) widget — its synthesized class name is ``Flutter*`` — takes
    the integration-driver finder family instead (see :func:`_flutter_selector_for`),
    since no native strategy resolves on the Flutter canvas.
    """
    if (element.class_name or "").startswith("Flutter"):
        return _flutter_selector_for(element)
    candidates: List[Selector] = []
    label = element.label
    if platform == "ios":
        # iOS field semantics (see parse._ios_element): the accessibility
        # IDENTIFIER lives in `resource_id` and is what Appium's accessibility-id
        # strategy matches (the element's `name`), so it is the primary locator.
        # The human-visible accessibility LABEL (`content_desc`) has no dedicated selector
        # on iOS — it is matched by XPath on @label/@name. The `value` (`text`) never keys
        # one: an XPath on @label/@name does not see it (a switch's "0"/"1" matched nothing
        # live), and it is the element's state, not its name.
        ident = (element.resource_id or "").strip()
        if ident:
            candidates.append(Selector(SelectorStrategy.ACCESSIBILITY_ID, ident, score=0.95, description=label))
        vis = (element.content_desc or "").strip()
        if vis and not (candidates and _looks_like_data(vis)):
            text_score = 0.42 if (_looks_dynamic(vis) or _looks_verbose(vis)) else 0.60
            candidates.append(
                Selector(SelectorStrategy.XPATH, _xpath_by_label(vis), score=text_score, description=label)
            )
    else:
        cd = (element.content_desc or "").strip()
        if cd:
            candidates.append(Selector(SelectorStrategy.ACCESSIBILITY_ID, cd, score=0.95, description=label))
        rid = (element.resource_id or "").strip()
        if rid and ":id/" in rid:
            candidates.append(Selector(SelectorStrategy.ID, rid, score=0.90, description=label))
        elif rid:
            # A bare resource-id is a Compose testTag (testTagsAsResourceId) or a React
            # Native testID. UiAutomator2 rewrites a bare ID lookup to "<pkg>:id/<id>" and
            # never finds it, but an XPath on @resource-id matches it as-is.
            candidates.append(Selector(SelectorStrategy.XPATH, _resource_id_xpath(rid), score=0.90, description=label))
        txt = (element.text or "").strip()
        # A displayed value (an amount, a count) is no fallback for a control that has an id:
        # it changes run to run, and the same value is often shown twice (a badge's "3").
        if txt and not (candidates and _looks_like_data(txt)):
            # A text locator is already the least-stable tier; if the text itself
            # looks dynamic (a count, price, timestamp) or verbose (a sentence/blurb,
            # not a label) it is more fragile still, so score it below the assert bar.
            # Order is unchanged — text stays last — it just stops a paragraph from
            # being asserted on while remaining a last-resort tap target.
            text_score = 0.42 if (_looks_dynamic(txt) or _looks_verbose(txt)) else 0.60
            candidates.append(Selector(SelectorStrategy.TEXT, txt, score=text_score, description=label))
    if not candidates:
        return None
    primary, *rest = candidates
    primary.fallbacks = rest
    return primary


def _contains(outer: CrawlElement, inner: CrawlElement) -> bool:
    ox1, oy1, ox2, oy2 = outer.bounds
    ix1, iy1, ix2, iy2 = inner.bounds
    return ox1 <= ix1 and oy1 <= iy1 and ix2 <= ox2 and iy2 <= oy2 and inner.bounds != outer.bounds


def _structural_selector(element: CrawlElement, siblings: List[CrawlElement], platform: str) -> Optional[Selector]:
    """A last-resort positional locator — the Nth element of its class on screen —
    for a control with no id/label/text at all (an icon button, an image). Fragile
    (score 0.3, flagged) and never good enough to assert on, but it keeps an
    otherwise-unlocatable element *tappable*, so navigation through it is still
    generated instead of dropped.

    The index is counted over the same nodes the emitted XPath will match at runtime, so
    the predicate mirrors how the parsed list was filtered: to the app's package on Android
    (a dump also carries system-UI / IME / dialog nodes) and to visible nodes on iOS (parse
    drops visible="false", the XCUITest source it runs against does not). Unscoped, any
    foreign or off-screen node of the same class ahead of the target shifts the index and
    the generated tap lands on a different element than the crawl recorded."""
    cls = (element.class_name or "").strip()
    if not cls:
        return None
    if platform == "ios":
        tag, predicate = f"XCUIElementType{cls}", '[@visible="true"]'
        same = [e for e in siblings if e.class_name == cls]
    else:
        package = (element.package or "").strip()
        tag, predicate = cls, f"[@package='{package}']" if package else ""
        same = [e for e in siblings if e.class_name == cls and (not package or e.package == package)]
    index = next((i for i, e in enumerate(same) if e is element), None)
    if index is None:
        return None
    return Selector(SelectorStrategy.XPATH, f"(//{tag}{predicate})[{index + 1}]", score=0.3, description=cls)


def selector_for(
    element: CrawlElement, siblings: Optional[List[CrawlElement]] = None, platform: str = "android"
) -> Optional[Selector]:
    """Locator for an element, with a Jetpack Compose fallback and a positional
    last resort.

    In Compose the clickable node is often an unlabelled wrapper while the
    visible text sits on a non-clickable child, so a direct locator is empty.
    When that happens for a clickable element, borrow the locator of the
    innermost labelled element contained within its bounds — tapping that child
    (inside the clickable) triggers the same action. If even that finds nothing
    (a truly label-less icon), fall back to a positional locator so the control is
    still reachable.

    A locator that also matches one of the screen's hidden nodes (see :class:`Owned`) scores
    below :data:`_ASSERTABLE_SCORE`: the driver may return that node, which is never
    displayed, so no assertion may rest on it (it stays the element's locator for a tap).
    """
    sel = _selector_among(element, siblings, platform)
    hidden = getattr(siblings, "hidden", None)
    if sel is not None and hidden and resolve(sel, hidden, platform):
        return replace(sel, score=min(sel.score, _FINDS_HIDDEN_SCORE))
    return sel


def _selector_among(element: CrawlElement, siblings: Optional[List[CrawlElement]], platform: str) -> Optional[Selector]:
    """:func:`selector_for` before the hidden-node score cap."""
    own = _selector_for(element, platform)
    # Uniqueness is judged against everything the driver searches: the screen's hidden
    # nodes too (see Owned), or a locator "unique" on screen finds a covered duplicate first.
    searched = [*siblings, *siblings.hidden] if isinstance(siblings, Owned) and siblings.hidden else siblings
    if own is not None and searched and _shares_resource_id(element, searched):
        return _exact_among_siblings(element, own, searched, platform)
    if own is not None or not element.clickable or not siblings:
        return _exact_fallbacks(own, element, searched, platform) if own is not None and searched else own
    best: Optional[Selector] = None
    best_area: Optional[int] = None
    best_element: Optional[CrawlElement] = None
    for other in siblings:
        if other is element or not _contains(element, other):
            continue
        sel = _selector_for(other, platform)
        if sel is None:
            continue
        x1, y1, x2, y2 = other.bounds
        area = (x2 - x1) * (y2 - y1)
        if best_area is None or area < best_area:
            best, best_area, best_element = sel, area, other
    if best is not None and best_element is not None:
        return _exact_fallbacks(best, best_element, searched or [], platform)
    scoped = _scoped_selector(element, siblings, searched or [], platform)
    if scoped is not None:
        return scoped
    return _structural_selector(element, siblings, platform)


def _exact_fallbacks(sel: Selector, element: CrawlElement, searched: List[CrawlElement], platform: str) -> Selector:
    """``sel`` without the fallback tiers that find another element in the recorded state (an
    icon's label shared by its button, a badge's "3" shared by the bell): self-healing onto one
    would tap, or check, something else. A tier the matcher cannot evaluate stays."""
    exact = [f for f in sel.fallbacks if resolves_to(f, element, searched, platform) is not False]
    return sel if len(exact) == len(sel.fallbacks) else replace(sel, fallbacks=exact)


def ios_scope(element: CrawlElement, siblings: List[CrawlElement]) -> Optional[CrawlElement]:
    """The smallest element with an accessibility identifier that contains ``element`` and no
    other element of its type — the SwiftUI ``Toggle`` around its unlabelled inner switch."""
    scopes = [
        o
        for o in siblings
        if o is not element and (o.resource_id or "").strip() and _contains(o, element)
        if not any(s is not element and s.class_name == element.class_name and _contains(o, s) for s in siblings)
    ]
    return min(scopes, key=_area, default=None)


def _scoped_selector(
    element: CrawlElement, siblings: List[CrawlElement], searched: List[CrawlElement], platform: str
) -> Optional[Selector]:
    """An iOS control with neither identifier nor label (a SwiftUI ``Toggle``'s inner switch,
    whose only text is its value) located through the identified element around it
    (:func:`ios_scope`): ``//*[@name="card.freezeToggle"]//XCUIElementTypeSwitch``. Rows that
    share one identifier (a ``ForEach`` of toggles) are told apart by their label too; a scope
    that still finds another such control in ``searched`` locates nothing — the driver would
    act on the first row's."""
    scope = ios_scope(element, siblings) if platform == "ios" and element.class_name else None
    if scope is None:
        return None
    ident, label = scope.resource_id.strip(), scope.content_desc.strip()
    predicates = [f"@name={_xpath_literal(ident)}"]
    if label and not _has_data_digits(label):
        predicates.append(f"@name={_xpath_literal(ident)} and @label={_xpath_literal(label)}")
    for predicate in predicates:
        xpath = f"//*[{predicate}]//XCUIElementType{element.class_name}"
        sel = Selector(SelectorStrategy.XPATH, xpath, score=0.85, description=ident)
        if resolves_to(sel, element, searched, platform):
            return sel
    return None


def _shares_resource_id(element: CrawlElement, siblings: List[CrawlElement]) -> bool:
    """Whether another sibling carries the same resource-id (keypad keys, a segmented
    control) — so a bare id locator taps whichever of them comes FIRST. A sibling equal to
    the element (the transition's own copy of it) is not another sharer."""
    rid = (element.resource_id or "").strip()
    if not rid or (element.class_name or "").startswith("Flutter"):
        return False
    return any((o.resource_id or "").strip() == rid and o != element for o in siblings)


def _exact_among_siblings(
    element: CrawlElement, own: Selector, siblings: List[CrawlElement], platform: str
) -> Selector:
    """A locator chain for a shared-id sibling whose every tier resolves to exactly this
    element in the recorded state: the label tier first (when that label is unique and
    assertable — it is the one Maestro/Espresso can render), then id + label (Android
    ``//*[@resource-id=.. and @text=..]``, iOS ``//*[@name=.. and @label=..]``). The bare
    shared id is dropped — as a fallback it would self-heal onto the first sibling. When
    neither tells it apart (the iOS "Home" tab, whose identifier and label are also the
    navigation bar's and its title's), its type does: ``//*[@name="Home" and
    @type="XCUIElementTypeButton"]``, then with the label too.

    Data text (an amount, a count) marks a list row rather than a static control: pinning a
    row to this run's data would break on the next, so it keeps today's locator, as does an
    element that neither its label nor its type tells apart."""
    rid = element.resource_id.strip()
    if platform == "ios":
        attr, label = ("label", element.content_desc) if element.content_desc.strip() else ("value", element.text)
        id_attr = "name"
    else:
        attr, label = ("text", element.text) if element.text.strip() else ("content-desc", element.content_desc)
        id_attr = "resource-id"
    label = label.strip()
    if _has_data_digits(label):
        return own
    id_score = max(s.score for s in [own, *own.fallbacks] if s.value in (rid, _resource_id_xpath(rid)))
    type_attr, kind = (
        ("type", f"XCUIElementType{element.class_name}") if platform == "ios" else ("class", element.class_name)
    )
    by_id = f"@{id_attr}={_xpath_literal(rid)}"
    by_label = f"{by_id} and @{attr}={_xpath_literal(label)}"
    combined = Selector(SelectorStrategy.XPATH, f"//*[{by_label}]", score=id_score, description=own.description)
    typed = [
        Selector(SelectorStrategy.XPATH, f"//*[{c} and @{type_attr}={_xpath_literal(kind)}]", score=id_score)
        for c in ([by_id, by_label] if label else [by_id])
    ]
    exact = [
        replace(s, fallbacks=[])
        for s in ([own, *own.fallbacks, combined] if label else [])
        if resolves_to(s, element, siblings, platform)
    ]
    if not exact:
        exact = [replace(s, description=own.description) for s in typed if resolves_to(s, element, siblings, platform)]
    if not exact:
        return own
    # A label too short to trust ("5" on a keypad) scores below the assert bar; callers that
    # gate on the primary would then drop the element, so an assertable tier leads instead.
    exact.sort(key=lambda s: s.score < _ASSERTABLE_SCORE)
    primary, *rest = exact
    primary.fallbacks = rest
    return primary


class Owned(List[CrawlElement]):
    """A screen's app-owned elements, carrying its app-owned ``hidden`` nodes (see
    ``CrawlScreen.hidden``) alongside: never page elements, but :func:`selector_for` checks a
    locator's uniqueness against them too, since the driver searches them."""

    hidden: List[CrawlElement]


def _owned(screen: CrawlScreen, app_package: str) -> Owned:
    owned = Owned(e for e in screen.elements if e.package in ("", app_package))
    owned.hidden = [e for e in screen.hidden if e.package in ("", app_package)]
    return owned


# What every screen shows whatever it is, so seeing it proves nothing about which screen is up:
# the framework's own containers (Android ``android:id/content``/``statusBarBackground``, the
# iOS application, window, status bar, tab bar and keyboard), a Back control (``nav.back``, an
# iOS ``BackButton``, "Navigate up") and a build badge (``build.badge`` reading
# ``sandbox · 1.0 · clean``). Asserting one passes on the wrong screen. Only the window's own
# containers: the rest of ``android:id/*`` is a dialog's title, message and buttons, or a
# settings row — a screen's own content.
_FRAMEWORK_IDS = {
    f"android:id/{name}"
    for name in (
        "content",
        "statusBarBackground",
        "navigationBarBackground",
        "action_bar_root",
        "action_bar_container",
        "decor_content_parent",
        "home",  # the action bar's Up control
    )
}
_FRAMEWORK_CLASSES = {"Application", "Window", "StatusBar", "TabBar", "Keyboard"}
# Of those, the bars whose items are on every screen too (a tab, a key, the clock).
_BAR_CLASSES = {"StatusBar", "TabBar", "Keyboard"}
# A Back control's id is "back" and words that say where it sits or what it is (``nav.back``,
# ``btn_back``, ``BackButton``, ``toolbarBack``) — never another word with it: ``cashBack``,
# ``card.chargeBack``, ``feedBack`` and ``btn_feed_back`` are the app's own.
_BACK_WORDS = {"nav", "navigation", "toolbar", "header", "appbar", "go", "btn", "button", "ic", "icon"}
# "Collapse" is Up on a toolbar showing an action view (androidx's default content-desc for the
# button that closes a SearchView).
_BACK_LABELS = {"back", "navigate up", "collapse"}
# A control that leaves the screen or opens a menu over it: it says nothing about the screen.
_LEAVES_SCREEN = re.compile(r"(back|close|cancel|dismiss|navigate up|(open|show|toggle)\b.*\bmenu|menu)\b", re.I)
# Controls a user sets a value on — a slider, a carousel's pager (Flutter draws a PageView's position as
# a SeekBar), a picker wheel: their label is the value they are set to.
_ADJUSTABLE_CLASSES = {"SeekBar", "Slider", "PageIndicator", "PickerWheel", "RatingBar"}
_POSITION = re.compile(r"\b\d+ of \d+\b")


def shows_adjusted_value(e: CrawlElement, owned: Sequence[CrawlElement]) -> bool:
    """Whether ``e``'s label is the value an adjustable control on its screen is set to: the control
    itself (a carousel's "the Great Wall"), a label quoting that value ("Explore details about The
    Great Wall.") or stating the position it is at ("wonder 1 of 8."). Swiped once, each reads
    otherwise: it names no screen, and a check on it proves nothing."""
    values = [
        " ".join((o.content_desc or o.text).split()).lower()
        for o in owned
        if o.class_name.split(".")[-1].removeprefix("XCUIElementType") in _ADJUSTABLE_CLASSES
    ]
    label = " ".join((e.content_desc or e.text).split()).lower()
    return bool(label) and any(values) and (any(v and v in label for v in values) or bool(_POSITION.search(label)))


_BADGE_ID = re.compile(r"(?:^|[._:/-])(?:build|version|env|environment)[._-]?(?:badge|stamp)$", re.I)
# A build stamp is made of nothing but build facts: an environment, a version, a build number,
# a commit, its state — ``sandbox · 1.0 · clean``, ``v2.3.1 (45) debug``. A label with any other
# word ("Interest 2.5% (beta)", "Release 2.4 notes") is the app's, and so is a bare "Beta 1.2".
_STAMP_ENVS = {"sandbox", "staging", "stage", "debug", "dev", "qa", "uat", "beta", "alpha", "release", "prod"}
_STAMP_WORDS = _STAMP_ENVS | {"build", "clean", "dirty", "snapshot"}
_STAMP_VERSION = re.compile(r"v?\d+(?:\.\d+)+(?:[-+][0-9a-z.]+)?", re.I)
_STAMP_OTHER = re.compile(r"#?\d+|[0-9a-f]{7,40}", re.I)


def _is_back_id(rid: str) -> bool:
    """Whether ``rid`` names a Back control (see ``_BACK_WORDS``)."""
    last = re.split(r"[.:/]", rid)[-1]
    words = [
        w.lower() for part in re.split(r"[_-]", last) for w in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", part)
    ]
    return words.count("back") == 1 and set(words) <= _BACK_WORDS | {"back"}


def _is_build_stamp(label: str) -> bool:
    """Whether ``label`` reads like a build badge (see ``_STAMP_WORDS``)."""
    tokens = [t for t in re.split(r"[\s·•|/,()\[\]]+", label.lower()) if t]
    if len(tokens) < 3 or len(label) > 40:
        return False
    versions = [t for t in tokens if _STAMP_VERSION.fullmatch(t)]
    others = [t for t in tokens if t not in versions and t not in _STAMP_WORDS and not _STAMP_OTHER.fullmatch(t)]
    return bool(versions) and not others and any(t in _STAMP_ENVS for t in tokens)


def _is_build_badge(e: CrawlElement) -> bool:
    """Whether ``e`` is a build badge (``build.badge``, ``sandbox · 1.0 · clean``): app-wide
    decoration however few screens the crawl saw — never a screen's name, never a control."""
    return bool(_BADGE_ID.search((e.resource_id or "").strip())) or _is_build_stamp(
        (e.content_desc or e.text or "").strip()
    )


def _is_universal_chrome(e: CrawlElement) -> bool:
    """Whether ``e`` is on every screen (see ``_FRAMEWORK_IDS``), so asserting it can never
    tell one screen from another."""
    rid = (e.resource_id or "").strip()
    label = (e.content_desc or e.text or "").strip()
    return (
        rid in _FRAMEWORK_IDS
        or e.class_name.removeprefix("XCUIElementType") in _FRAMEWORK_CLASSES
        or _is_back_id(rid)
        or label.lower() in _BACK_LABELS
        or _is_build_badge(e)
    )


def _assertable(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> Callable[[CrawlElement], bool]:
    """Whether an element of this screen may carry an assertion: not on every screen
    (:func:`_is_universal_chrome`, or an item of such a bar — the "Markets" tab), not in the
    screen beneath an overlay, and not crawl chrome (:func:`_chrome`). An element with an id of
    its own is chrome by that id, when the id is what locates it: a "Card" quick action is not
    the "Card" tab, but a settings row is found by its text, whatever id every row shares."""
    own = _own(owned, chrome)
    not_beneath = _own(owned, frozenset(key for key in chrome if key[0] == _SCREEN_ROOT))
    bars = [b for b in owned if b.class_name.removeprefix("XCUIElementType") in _BAR_CLASSES]

    def assertable(e: CrawlElement) -> bool:
        if _is_universal_chrome(e) or any(_contains(b, e) for b in bars):
            return False
        if e.resource_id and e.resource_id not in (e.text, e.content_desc) and not _shares_resource_id(e, owned):
            return ("id", e.resource_id) not in chrome and not_beneath(e)
        return own(e)

    return assertable


def persistent_chrome(result: CrawlResult, app_package: str, chrome: Chrome) -> Dict[str, List[CrawlElement]]:
    """Per platform, what the crawl's screens show as chrome (:func:`_assertable` says no) —
    a tab-bar item, a nav bar, a Back, a build badge — but not the screen beneath an overlay,
    which is another screen's content, not chrome. One copy of each: the same tab bar is on
    every screen, and only the attributes a locator reads tell copies apart."""
    out: Dict[str, Dict[tuple, CrawlElement]] = {}
    beneath_keys = frozenset(key for key in chrome if key[0] == _SCREEN_ROOT)
    for screen in result.screens.values():
        owned = _owned(screen, app_package)
        assertable, not_beneath = _assertable(owned, chrome), _own(owned, beneath_keys)
        seen = out.setdefault(screen.platform, {})
        for e in owned:
            if not assertable(e) and not_beneath(e):
                seen.setdefault((e.resource_id, e.text, e.content_desc, e.class_name, e.package), e)
    return {platform: list(seen.values()) for platform, seen in out.items()}


def proven(
    selector: Selector,
    element: CrawlElement,
    owned: List[CrawlElement],
    platform: str,
    chrome: Dict[str, List[CrawlElement]],
) -> Optional[Selector]:
    """The locator a check on ``element`` may rest on — ``selector`` without the fallback tiers
    that find chrome on some screen of the crawl (:func:`persistent_chrome`) — or None when it
    proves nothing: its primary finds such chrome, or a tier finds more than that element on
    its screen (or the one label inside it a Compose tappable is located by; hidden nodes
    count — see :class:`Owned`). ``Home`` that is also the tab button on every tab, or a
    ``"3"`` that is the bell and its badge, proves nothing; a unique id whose text fallback
    is a toolbar title elsewhere proves its element, through the id alone."""
    searched = [*owned, *owned.hidden] if isinstance(owned, Owned) else owned
    persistent = chrome.get(platform, [])
    if resolve(selector, persistent, platform):
        return None
    kept = [f for f in selector.fallbacks if not resolve(f, persistent, platform)]
    if len(kept) != len(selector.fallbacks):
        selector = replace(selector, fallbacks=kept)
    for tier in [selector, *selector.fallbacks]:
        hits = resolve(tier, searched, platform)
        if hits is not None and (len(hits) != 1 or not (hits[0] == element or _contains(element, hits[0]))):
            return None
    return selector


# Semantic types worth asserting on a screen — the things a user acts on. Static
# text, images, prices and decoration are left to the inventory, not the tests.
_MEANINGFUL_TYPES = {"button", "input", "checkbox", "switch", "radio"}
_MAX_SCREEN_ELEMENTS = 8
# The lowest locator score an assertion may rest on. Below it sit the fragile
# tiers — a dynamic/short text, and the positional XPath _structural_selector mints
# for an unlabelled control, which matches "the Nth View" on *any* screen. Asserting
# through one proves nothing, so every assertion path shares this bar.
_ASSERTABLE_SCORE = 0.5
# The score of a locator that also finds a hidden node (see selector_for): below the bar.
_FINDS_HIDDEN_SCORE = 0.3


def _slug(text: str, max_len: int = 32) -> str:
    """A short, human, identifier-safe token from a label — so generated test names
    read like sentences: 'See all' -> 'see_all', 'Markets' -> 'markets'. Pure-number
    / symbol-only labels ('€1,204.55') yield '' (they don't name anything)."""
    words = [w for w in re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).split("_") if w and not w.isdigit()]
    return "_".join(words)[:max_len].strip("_")


# An id that names a screen's own root container: ``notifications.root``, ``auth.gate``,
# ``com.app:id/home_screen``, ``checkoutPage``. Only a container that spans the screen counts
# (:func:`_screen_root`): a ``btn_next_page`` button or an ``item_root`` row ends the same way.
_ROOT_ID = re.compile(r"(?:[._:/-](?:root|screen|page|gate)|(?<=[a-z0-9])(?:Root|Screen|Page|Gate))$")
# A heading or control label on more than this share of a crawl's screens is app chrome — an
# app-bar title, a build badge, a tab bar — not what any one screen is about. On fewer than the
# minimum screens it is a coincidence, or one screen recorded in two states that swap an id (a
# helper text replaced by an error, a list scrolled to other rows) — never chrome.
_CHROME_SHARE = 0.5
_CHROME_MIN_SCREENS = 3
# Chrome as (kind, value) keys — see _chrome_key / _chrome. A key read inside a screen's own
# root container is also counted under this prefix (``("in root text", "Home")``).
Chrome = frozenset[tuple[str, str]]
_IN_ROOT = "in root "
# ``(_SCREEN_ROOT, id)``: an id that is some screen's own root in the crawl — met under another
# screen, it is the screen beneath (:func:`_own`). Not chrome, but carried with it.
_SCREEN_ROOT = "screen root"
# A root tag that names its screen: ``<screen>.root`` (a Compose testTag / accessibility id
# namespaced by the screen), not a layout id ending like one (``layout_root``) — see _root_title.
_TAG_ROOT = re.compile(r"(?:^|[.:/])([^.:/]+)\.(?:root|screen|page|gate)$")
# What a root tag says when it names no screen: ``main.root``, ``app.root``.
_GENERIC_ROOT_WORDS = {"root", "screen", "page", "gate", "main", "content", "container", "fragment", "activity", "app"}
# A count, amount or date reads as a signed number (``+0.40% today``), a number then one
# lowercase word (``4 transactions``), a time (``19:40``) or a day next to a month (``8 Jul``,
# ``May 2024``) — not a word then a number (``Step 1 of 3``, ``Level 2``, ``iPhone 15``) nor a
# number led name (``2-Step Verification``, ``3 Ways to Pay``, ``3 ways to pay``, ``7-Eleven``),
# which are names.
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_COUNT = re.compile(r"^(?:[+\-−]\d|\d[\d.,]*\s+[a-z]+$)")
# One count of a metadata line that joins several (``0 episodes • 0 minutes left``).
_COUNT_PART = re.compile(r"\d[\d.,]*\s+[a-z]+(?:\s+[a-z]+)?")
_VALUE = re.compile(rf"\d:\d\d|\b\d{{1,2}}\s+{_MONTH}\b|\b{_MONTH}\.?\s+\d", re.IGNORECASE)


def _looks_like_data(text: str) -> bool:
    """Whether a visible text is a value rather than a name — an amount (``€17,379.28``), a
    count (``3``, ``4 transactions``, ``0 episodes • 0 minutes left``), a date/time (``8 Jul ·
    19:40``, ``Updated 11 minutes ago``) or a bare symbol/emoji (``🔔``, ``⇄``). It changes run
    to run or names nothing, so it never titles a screen or keys a locator. A number inside a
    name (``Web3``, ``2FA``, ``Step 1 of 3``) is still a name."""
    stripped = (text or "").strip()
    if not any(ch.isalpha() for ch in stripped):
        return True
    if any(symbol in stripped for symbol in ("$", "€", "£", "¥")):
        return True
    parts = [p.strip() for p in re.split(r"[•·|]", stripped) if p.strip()]
    if len(parts) > 1 and all(_COUNT_PART.fullmatch(p) for p in parts):
        return True
    return bool(_COUNT.search(stripped) or _VALUE.search(stripped)) or is_relative_time(stripped)


def _area(e: CrawlElement) -> int:
    x1, y1, x2, y2 = e.bounds
    return max(0, x2 - x1) * max(0, y2 - y1)


def _screen_area(owned: List[CrawlElement]) -> int:
    """The area the screen's elements span."""
    if not owned:
        return 0
    x1, y1 = min(o.bounds[0] for o in owned), min(o.bounds[1] for o in owned)
    x2, y2 = max(o.bounds[2] for o in owned), max(o.bounds[3] for o in owned)
    return max(0, x2 - x1) * max(0, y2 - y1)


def _spans_screen(e: CrawlElement, screen_area: int) -> bool:
    """Whether ``e`` covers most (half or more) of the screen (:func:`_screen_area`)."""
    return screen_area > 0 and _area(e) * 2 >= screen_area


def _root_like(e: CrawlElement) -> bool:
    return bool(e.resource_id) and not e.clickable and bool(_ROOT_ID.search(e.resource_id))


def _screen_root(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> Optional[CrawlElement]:
    """The screen's own root container: a non-clickable element with a root-like id that spans
    most of the screen — not a button or a list row whose id merely ends like one, nor a tab
    bar's strip. A screen pushed over another often keeps the one beneath in the tree
    (``home.root`` still there, clipped, under ``notifications.root``); of the qualifying
    roots the last in document order is the one on top. A chrome root (a shell every screen
    sits in) is passed over. None when the screen has no root of its own."""
    area = _screen_area(owned)
    roots = [e for e in owned if _root_like(e) and _spans_screen(e, area) and ("root", e.resource_id) not in chrome]
    return roots[-1] if roots else None


def _controls(owned: List[CrawlElement]) -> List[CrawlElement]:
    """The screen's clickable controls — not a clickable spanning the screen (Compose's
    ``Modifier.clickable`` on a body that clears focus), which makes nothing in it a control."""
    area = _screen_area(owned)
    return [e for e in owned if e.clickable and not _spans_screen(e, area)]


def _chrome_key(e: CrawlElement, controls: List[CrawlElement]) -> tuple[str, str]:
    """An element's text in its role — ``("text", …)`` for a heading, ``("control", …)`` for a
    control or the label inside one (:func:`_controls`). The tab labelled "Markets" is on every
    screen; the "Markets" heading only on its own, and must still name it."""
    control = e.clickable or any(_contains(c, e) for c in controls)
    return ("control" if control else "text"), (e.text or e.content_desc or "").strip()


def _screen_keys(owned: List[CrawlElement]) -> tuple[set, set]:
    """The screen's chrome keys (:func:`_chrome_key`, and ``("id", id)`` for each id that is no
    label — see :func:`_shape`) and, apart, its root's: ``("root", id)`` and every key inside
    that root under :data:`_IN_ROOT`."""
    controls = _controls(owned)
    keys = {key for key in (_chrome_key(e, controls) for e in owned) if key[1]}
    keys |= {("id", rid) for rid in _shape(owned)}
    in_root: set = set()
    root = _screen_root(owned)
    if root is not None:
        in_root.add(("root", root.resource_id))
        for e in owned:
            kind, value = _chrome_key(e, controls)
            if value and _contains(root, e):
                in_root.add((_IN_ROOT + kind, value))
    return keys, in_root


def _shape(owned: List[CrawlElement]) -> set:
    """What a screen is made of, whatever state it is in: the ids of its elements. Their texts
    are the state (a hint replaced by the typed value, an error shown, the rows a list is
    scrolled to), so a screen with no ids has no shape: nothing tells it apart from another
    state of a screen it resembles. An id that is the element's own label is no id: XCUITest
    falls back to the label for an element with no accessibility identifier."""
    return {e.resource_id for e in owned if e.resource_id and e.resource_id not in (e.text, e.content_desc)}


def _variants(a: set, b: set) -> bool:
    """Whether two screens are states of one screen (their :func:`_shape`) — the same
    elements, one with a few more (an error shown, a dialog or sheet open over it, a toggle
    flipped)."""
    small, large = sorted((a, b), key=len)
    return small <= large and len(small) * 2 >= len(large)


def _chrome(result: CrawlResult, app_package: str) -> Chrome:
    """What is app chrome in this crawl: the headings and control labels (:func:`_chrome_key`)
    on more than half its distinct screens, and the root containers (``("root", id)``) that
    are the root of more than half — a shell every screen sits in — and in either case on at
    least :data:`_CHROME_MIN_SCREENS` of them: states whose ids do not nest (an error view
    swapped for a helper text, rows scrolled to) count apart, so two is no evidence. States of one screen
    (:func:`_variants`) count once: a login form recorded before and after a failed submit is
    one screen, and its heading is not chrome. A screen with no ids (no :func:`_shape`) could
    be such a state, so it does not count: with none to count, nothing is chrome — the names
    master gave. A key inside the screen's own root on more
    than half of them is chrome there too (``_IN_ROOT``): every root spans the window and
    holds the app bar. The entry screen's ``home.root``, still in the tree under every screen
    pushed over it but their root only on its own, is not. Chrome is on the entry screen too
    (the first the crawl recorded): app chrome is on the screen the app opens to, while a
    heading most screens share but the entry does not names a kind of screen the crawl dwelt
    on — item details, the pages of a settings list — and still names each of them.
    Deterministic: a pure count.

    Also carries every id that is some screen's own root (``_SCREEN_ROOT``), however few the
    screens: :func:`_own` tells the screen beneath an overlay from a header by it."""
    groups: List[tuple[set, set]] = []  # (the first state's shape, every key of all its states)
    screen_roots: set = set()
    entry: set = set()
    for index, screen in enumerate(result.screens.values()):
        owned = _owned(screen, app_package)
        if index == 0:
            entry = set().union(*_screen_keys(owned))
        area = _screen_area(owned)
        screen_roots.update((_SCREEN_ROOT, e.resource_id) for e in owned if _root_like(e) and _spans_screen(e, area))
        shape = _shape(owned)
        if not shape:
            continue  # no ids: maybe a state of a screen already counted, so it does not count
        keys, in_root = _screen_keys(owned)
        group = next((g for g in groups if _variants(g[0], shape)), None)
        if group is None:
            groups.append((shape, keys | in_root))
        else:
            group[1].update(keys | in_root)
    counts: Counter = Counter(key for _, keys in groups for key in keys)
    shared = {
        key
        for key, n in counts.items()
        if n >= _CHROME_MIN_SCREENS and n > len(groups) * _CHROME_SHARE and key in entry
    }
    return frozenset(screen_roots | shared)


def _own(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> Callable[[CrawlElement], bool]:
    """Whether an element is this screen's own — not ``chrome`` (:func:`_chrome`), and not the
    screen underneath an overlay. Inside the screen's root (:func:`_screen_root`) only what is
    inside most screens' roots is chrome: Home's header lingers under pushed screens but is
    Home's own. Text inside another screen's root (the screen beneath, ``_SCREEN_ROOT``) is not
    this screen's; text outside every root (an activity toolbar, a ``header_root``) is, unless
    chrome. A screen whose every text is chrome is the screen the others overlay, and nothing
    on it is chrome. Nor is anything on a form (a screen with an input): past its heading come
    field labels, helper and error texts, which name a field, not the screen — the heading
    names a form however many screens share it (a wizard's steps, a sign-in in three states)."""
    from framework.crawler.classify import classify

    root = _screen_root(owned, chrome)
    controls = _controls(owned)
    keys = {key for key in (_chrome_key(e, controls) for e in owned) if key[1]}
    beneath = [
        r
        for r in owned
        if root is not None
        and r is not root
        and _root_like(r)
        and not _contains(r, root)
        and (_SCREEN_ROOT, r.resource_id) in chrome
    ]
    if (keys and keys <= chrome) or any(classify(e)[0] == "input" for e in owned):
        chrome = frozenset()

    def own(e: CrawlElement) -> bool:
        kind, value = _chrome_key(e, controls)
        if root is not None and _contains(root, e):
            return (_IN_ROOT + kind, value) not in chrome
        if any(_contains(r, e) for r in beneath):
            return False
        return (kind, value) not in chrome

    return own


def _root_title(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> str:
    """A screen name read off its root container's tag, namespaced by the screen —
    ``notifications.root`` -> ``Notifications``, ``account_details.screen`` -> ``Account
    details``; '' when the screen has no root of its own, or its id names no screen
    (``main.root``) or not surely one: a layout id (``@+id/layout_root``, ``coordinator_root``,
    ``fullScreen``) names the container, and the screen keeps the name master gave it."""
    root = _screen_root(owned, chrome)
    match = _TAG_ROOT.search(root.resource_id) if root is not None else None
    if match is None:
        return ""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", match.group(1)).replace("_", " ").split()
    if all(word.lower() in _GENERIC_ROOT_WORDS for word in words):
        return ""
    return " ".join(words).capitalize()


# An id marking a list's empty-state text (``emptyViewTitle``, ``empty_view``, ``txtEmpty``): a hint
# about what is missing ("Type a query to search", "No episodes"), never the screen's name.
_EMPTY_STATE_ID = re.compile(r"empty", re.IGNORECASE)


def _bar_label(e: CrawlElement, owned: List[CrawlElement], chrome: Chrome) -> bool:
    """Whether a text is a label of an app-wide bar (a bottom navigation's tab labels): its id is
    chrome, and it is one of several on the screen carrying that id, or the caption of a chrome
    element — inside one whose id is chrome too and whose label it repeats (the selected tab's
    ``bottom_navigation_home`` "Home" around its "Home" text, the one tab that is no control on
    its own screen) — or of a control that is chrome. The first two read ids alone, which are on
    every screen; whether the tab's label counts as a chrome control depends on how many screens
    showed it selected. A heading named like a tab ("Markets") has no chrome id, and still names
    its screen; an activity toolbar's title repeats no label of the toolbar around it."""
    if ("id", e.resource_id) not in chrome:
        return False
    text = (e.text or e.content_desc or "").strip()
    captions = (
        c
        for c in owned
        if ("id", c.resource_id) in chrome and _contains(c, e) and text in (c.content_desc.strip(), c.text.strip())
    )
    return _shares_resource_id(e, owned) or ("control", text) in chrome or (bool(text) and any(captions))


def _title_element(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> Optional[CrawlElement]:
    """The static-text element that best names the screen — a short header/title,
    not a paragraph. Picking the *first* text made a screen's description blurb its
    landmark and its test name (``generate_realistic_test_data_car…`` off a marketing
    sentence); a title-like text (short, not a sentence, not a value — see
    :func:`_looks_like_data`) is the identity a human would read. First good candidate
    wins — headers come first. Only the screen's own text is a candidate (:func:`_own`):
    not the app-bar title every screen shows, nor the header of a screen underneath, nor what
    every screen shows (:func:`_is_universal_chrome`) — a build badge above the heading, on too
    few of the crawl's screens to count as its chrome, still names none of them. Nor a bar's
    label (:func:`_bar_label`), nor a list's empty-state hint (``_EMPTY_STATE_ID``), which says what the list lacks, not what the
    screen is."""
    from framework.crawler.classify import classify

    own = _own(owned, chrome)
    for e in owned:
        if classify(e)[0] != "text" or _is_universal_chrome(e) or _EMPTY_STATE_ID.search(e.resource_id or ""):
            continue
        if _bar_label(e, owned, chrome):
            continue
        text = (e.text or "").strip()
        if (
            text
            and not _looks_verbose(text)
            and not _looks_dynamic(text)
            and not _looks_like_data(text)
            and re.search(r"[A-Za-z]", text)
            and own(e)
        ):
            return e  # first title-like static text, in document order (headers come first)
    return None  # no good title (only a blurb / numbers) — the screen's controls carry its identity


def _screen_title(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> str:
    """A readable name for the screen, so a test reads like
    ``total_balance_screen_shows_expected_controls`` rather than ``screen_1``.
    Prefer its heading (:func:`heading_title`); failing that — a login or other control-only
    screen has no static text — name it after its most salient control (:func:`_control_title`),
    which still describes the screen."""
    return heading_title(owned, chrome) or _control_title(owned, chrome)


def heading_title(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> str:
    """The screen's own heading: a title-like static text (a header, not a blurb), then the
    screen's root container id, then a heading most screens share (:func:`_chrome` only names a
    screen with no heading of its own — a shared heading, a wizard's steps, still beats a
    control); '' when it has none."""
    title = _title_element(owned, chrome)
    if title is not None:
        return title.text.strip()
    root_title = _root_title(owned, chrome)
    if root_title:
        return root_title
    # A heading most screens share, but never a bar's label (:func:`_bar_label` reads ids and controls).
    shared = _title_element(
        owned, frozenset(key for key in chrome if key[0] in ("root", _SCREEN_ROOT, "id", "control"))
    )
    return shared.text.strip() if shared is not None else ""


# A control's label that tells the user how to move on ("Swipe left to continue", "Tap to
# start"): it names a gesture, not the screen it is on.
_GESTURE_HINT = re.compile(r"^(swipe|scroll|tap|drag|pull)\b", re.IGNORECASE)


def _control_title(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> str:
    """The label of the screen's most salient control — but never a way off it ("Open main menu",
    "back to wonder selection"), a gesture hint ("Swipe left to continue"), an identifier the
    control shows no one (an unlabelled segmented control's ``scopeBar``), a value (a selected
    segment's "1"), a segment of a segmented control (a search's "All Articles" scope: a choice the
    screen offers, not its name), nor one labelled by the value a carousel shows
    (:func:`shows_adjusted_value`: "Explore details about The Great Wall." reads otherwise once the
    carousel moves); '' when it has none."""
    from framework.crawler.classify import classify

    own = _own(owned, chrome)
    segments = [o for o in owned if o.class_name == "SegmentedControl"]
    for e in owned:
        label = (e.label or "").strip()
        if (
            classify(e)[0] in _MEANINGFUL_TYPES
            and label
            and (e.text or e.content_desc).strip()
            and not _looks_like_data(label)
            and not _looks_verbose(label)
            and own(e)
            and not _is_universal_chrome(e)
            and not _LEAVES_SCREEN.match(label)
            and not _GESTURE_HINT.match(label)
            and not any(_contains(o, e) for o in segments)
            and not shows_adjusted_value(e, owned)
        ):
            return label
    return ""


def _unique(name: str, used: set) -> str:
    """Ensure a case name is unique, appending _2, _3… on collision."""
    candidate, n = name, 2
    while candidate in used:
        candidate = f"{name}_{n}"
        n += 1
    used.add(candidate)
    return candidate


def _significant(owned: List[CrawlElement], chrome: Chrome = frozenset()) -> List[CrawlElement]:
    """The elements worth a state assertion: one title landmark (so the screen is
    identifiable) plus the actionable elements — not every label, and nothing that would be
    shown on another screen just the same (:func:`_assertable`). A Compose tappable — a
    clickable container with a test tag and its label on a child — classifies as generic, yet
    it is the control: the bell, an account card, a quick action. Real controls come first
    under the cap; such tappables fill what is left of it. A data row is no such tappable: one
    of many sharing an id (a list's rows) or tagged with a record key (``activity.txn_8f3a2c91``)
    — a check on it pins one account's data, and an empty list fails it."""
    from framework.crawler.classify import classify

    assertable = _assertable(owned, chrome)
    landmark = _title_element(owned, chrome)  # a real title, not the first (maybe paragraph) text
    ids = Counter((e.resource_id or "").strip() for e in owned)
    tagged = {
        id(e)
        for e in _controls(owned)
        if e.resource_id
        and ids[e.resource_id.strip()] == 1
        and not re.search(r"\d{2,}", re.split(r"[./:]", e.resource_id)[-1])
    }
    real = [e for e in owned if classify(e)[0] in _MEANINGFUL_TYPES and assertable(e)][:_MAX_SCREEN_ELEMENTS]
    rest = _MAX_SCREEN_ELEMENTS - len(real)
    tappables = [e for e in owned if classify(e)[0] == "generic" and id(e) in tagged and assertable(e)][:rest]
    chosen = {id(e) for e in real + tappables}
    controls = [e for e in owned if id(e) in chosen]  # in screen order
    return ([landmark] if landmark and assertable(landmark) else []) + controls


def _value_elements(owned: List[CrawlElement]) -> List[CrawlElement]:
    """The static text *values* worth pinning with a TEXT_EQUALS assertion.

    These are the displayed values a behavioural defect would corrupt — a money
    amount that rounds wrong, a P&L that flips sign, a validation message with the
    wrong text. They are precisely the static-text elements the VISIBLE-only path
    leaves to the inventory (``_significant`` drops them as decoration).

    Criteria: a text-type element (not an interactive control being tapped) whose
    text carries at least two non-whitespace characters. Deliberately *not* gated
    on :func:`_looks_dynamic`: money/counts look 'dynamic' but are exactly the
    thing to pin. Only empty/whitespace/single-char values are skipped.
    """
    from framework.crawler.classify import classify

    values: List[CrawlElement] = []
    for e in owned:
        text = (e.text or "").strip()
        if len(text) < 2:
            continue
        if classify(e)[0] != "text":
            continue  # not purely a control/interactive label being tapped
        values.append(e)
    return values


def _pins_its_own_locator(selector: Selector, text: str) -> bool:
    """Whether a TEXT_EQUALS pin on this element would compare it against the string it
    was located by — Android's ``UiSelector().text()`` and the iOS ``@label``/``@name``
    XPath are both exact matches, so such an assertion can never report a wrong value."""
    value = text.strip()
    if selector.strategy is SelectorStrategy.TEXT:
        return selector.value == value
    return selector.strategy is SelectorStrategy.XPATH and selector.value == _xpath_by_label(value)


def _screen_cases(
    index: int,
    screen: CrawlScreen,
    app_package: str,
    nav_prefix: Optional[List[Step]] = None,
    assert_values: bool = False,
    chrome: Chrome = frozenset(),
    persistent: Optional[Dict[str, List[CrawlElement]]] = None,
) -> Optional[TestCase]:
    """A per-screen state case — meaningful, not exhaustive: assert the screen's
    landmark and its actionable elements (buttons/inputs/…), not every label.

    ``nav_prefix`` are the steps that reach this screen from launch — the navigation
    taps, with the auth steps spliced in when the screen is behind a gate (empty for
    the entry screen). They run after launch so the assertions are made on the right
    screen, not a bare launch.

    When ``assert_values`` is True, ALSO pin the observed text of stable static
    values (TEXT_EQUALS) on top of the VISIBLE checks, so a defect that changes a
    displayed value makes the test fail. Off by default (byte-identical output).

    ``chrome`` (:func:`_chrome`) is what most of the crawl's screens share, never this screen's name;
    ``persistent`` (:func:`persistent_chrome`) is the chrome no check's locator may also find."""
    steps: List[Step] = [Step(ActionType.LAUNCH, description="Open app")]
    if nav_prefix:
        steps.extend(nav_prefix)
    web_prefix_len = len(steps)  # asserts appended below get wrapped in a web context switch
    seen = set()
    owned = _owned(screen, app_package)
    for element in _significant(owned, chrome):
        selector = selector_for(element, owned, screen.platform)
        if selector is None or selector.value in seen:
            continue
        # Don't assert on an element whose only locator is a fragile dynamic/short
        # text (e.g. a bare "0"/"1" value): it flakes and isn't a dependable state
        # check. Such elements are still tappable for navigation.
        proved = (
            proven(selector, element, owned, screen.platform, persistent or {})
            if selector.score >= _ASSERTABLE_SCORE
            else None
        )
        if proved is None:
            continue
        selector = proved
        seen.add(selector.value)
        label = element.label or element.class_name
        steps.append(
            Step(
                ActionType.ASSERT, selector=selector, assertion=AssertionType.VISIBLE, description=f"{label} is visible"
            )
        )
        # No blanket "… is enabled" on every control: a state smoke asserts the screen
        # is the right one and its key controls are present, not that each is enabled —
        # that pair on every element is the noise that made kits read like a transcript.
        # Enabled/disabled is a behavioural check, left to interaction tests.
    if assert_values:
        # Opt-in: pin observed values. Independent of the VISIBLE pass above — a
        # static value (a price, a P&L) is decoration to _significant but is the
        # very thing a behavioural defect corrupts. Dedup on locator so we don't
        # pin the same element twice (e.g. a value that is also the landmark).
        pinned = set()
        assertable = _assertable(owned, chrome)
        for element in filter(assertable, _value_elements(owned)):
            selector = selector_for(element, owned, screen.platform)
            if selector is None or selector.value in pinned:
                continue
            # Same fragility bar as the VISIBLE pass above, and skip a pin whose locator
            # is built from the very value it asserts: the lookup already matched that
            # string exactly, so the comparison cannot fail on a wrong value — only on
            # the lookup. Value pins are kept for elements with an id/content-desc
            # locator that is independent of what they display.
            if selector.score < _ASSERTABLE_SCORE or _pins_its_own_locator(selector, element.text or ""):
                continue
            proved = proven(selector, element, owned, screen.platform, persistent or {})
            if proved is None:
                continue
            selector = proved
            pinned.add(selector.value)
            label = element.label or element.class_name
            steps.append(
                Step(
                    ActionType.ASSERT,
                    selector=selector,
                    assertion=AssertionType.TEXT_EQUALS,
                    expected=element.text,
                    description=f"{label} shows {element.text.strip()!r}",
                )
            )
    if not any(step.action == ActionType.ASSERT for step in steps):
        return None
    # A WebView-served screen's elements live in the web DOM, not the native tree —
    # wrap its assertions in a native<->web context switch so the generated test can
    # actually find them (Mode 2). Only for toolkit "webview"; native screens are
    # untouched.
    if screen.toolkit == "webview":
        steps.insert(
            web_prefix_len,
            Step(ActionType.SWITCH_CONTEXT, text="web", description="Switch to the WebView context"),
        )
        steps.append(Step(ActionType.SWITCH_CONTEXT, text="native", description="Back to the native context"))
    title = _slug(_screen_title(owned, chrome))
    # A titleless screen is named from its crawl-stable fingerprint, NOT its enumeration index:
    # inserting a screen elsewhere used to renumber every later screen_N, so diff-aware
    # regeneration reported spurious added/removed churn. The fingerprint prefix is stable
    # across insertions (it moves only when this screen's own content changes).
    stable = title or f"screen_{screen.fingerprint[:8]}"
    stem = title.removesuffix("_screen")  # "Configure home screen" says "screen" once, not twice
    name = f"{stem}_screen_shows_expected_controls" if title else f"{stable}_shows_expected_controls"
    human = stem.replace("_", " ") if title else stable.replace("_", " ")
    return TestCase(name=name, steps=steps, description=f"The {human} screen shows its expected controls")


def _navigation_cases(result: CrawlResult, app_package: str) -> List[TestCase]:
    """Functional flows: from the start screen, tap an element and assert we
    reached the destination screen (an element only it shows is visible)."""
    from framework.crawler.graph import _locator_values, _unique_anchor  # lazy: graph imports this module

    if not result.screens:
        return []
    start_fp = next(iter(result.screens))
    chrome = _chrome(result, app_package)
    cases: List[TestCase] = []
    seen_taps = set()
    from_screen = result.screens.get(start_fp)
    from_elements = _owned(from_screen, app_package) if from_screen else []
    from_platform = from_screen.platform if from_screen else "android"
    locator_values = _locator_values(result, app_package)
    for t in result.transitions:
        if getattr(t, "kind", "tap") in ("probe", "gate", *GESTURE_KINDS):
            # a negative-data probe isn't a navigation; a synthetic gate edge (e.g.
            # tap-email -> home) isn't a real tap — reaching a gated screen needs the
            # auth prefix, handled by the per-screen cases; a swipe is no tap either.
            continue
        from_fp, element, to_fp = t
        if from_fp != start_fp or to_fp == start_fp:
            continue  # only depth-1, real navigations (path reconstruction is future work)
        if _is_build_badge(element):
            continue  # build metadata, no control of the app's: a debug menu behind it is no journey
        tap = selector_for(element, from_elements, from_platform)
        if tap is None or tap.value in seen_taps:
            continue
        target = result.screens.get(to_fp)
        target_elements = _owned(target, app_package) if target else []
        # Arrival is proven by what only the destination shows — a locator that resolves on no
        # other screen the crawl saw, its fallbacks stripped — never by what any screen could
        # show (shared chrome, a Back control, a build badge) or a generic error message (a
        # bug: once fixed and gone, the test would break for no reason). A fully unlabelled
        # destination's positional XPath scores below the bar and never qualifies either.
        landmark = _unique_anchor(to_fp, target, app_package, locator_values) if target else None
        if landmark is None:
            continue  # nothing on the destination can prove arrival — don't emit a case that cannot fail
        seen_taps.add(tap.value)
        tapped = element.label or element.class_name
        # Name the test after what it does. A label-less Compose wrapper has only a
        # class name ("android.view.View") — no meaningful "tapping_X", so name it
        # after the destination instead: navigate_to_<screen>. Use the *real* label
        # (text/desc/id), not the class-name fallback that element.label provides.
        tap_slug = _slug((element.text or element.content_desc or element.resource_id or "").strip())
        dest_slug = (
            _slug(_screen_title(target_elements, chrome)) or _slug(landmark.description or "") or "the_next_screen"
        )
        steps = [
            Step(ActionType.LAUNCH, description="Open app"),
            Step(ActionType.TAP, selector=tap, description=f"Tap {tapped}", element=element),
            Step(
                ActionType.ASSERT,
                selector=landmark,
                assertion=AssertionType.VISIBLE,
                description="Destination screen is shown",
            ),
        ]
        name = f"tapping_{tap_slug}_opens_{dest_slug}" if tap_slug else f"navigate_to_{dest_slug}"
        human = (
            f"Tapping {tapped} opens the {dest_slug.replace('_', ' ')} screen"
            if tap_slug
            else f"Navigating to the {dest_slug.replace('_', ' ')} screen"
        )
        cases.append(TestCase(name=name, steps=steps, description=human))
    return cases


def _trim_trailing_actions(steps: List[Step]) -> List[Step]:
    """``steps`` without the actions after the last assertion — nothing checks what they did,
    so a test ending on one claims more than it verifies. The switch back to the native
    context that closes a WebView screen's checks stays."""
    last = max((i for i, s in enumerate(steps) if s.action is ActionType.ASSERT), default=None)
    if last is None:
        return steps
    return steps[: last + 1] + [s for s in steps[last + 1 :] if s.action is ActionType.SWITCH_CONTEXT]


def _dedupe_cases(cases: List[TestCase]) -> List[TestCase]:
    """Collapse the near-identical cases a crawl's overlapping paths produce, which made
    kits read like a transcript (``…ShowsExpectedControls2/3/4``, ``journey…2``):

    - a per-screen state case (``…_shows_expected_controls``) reached by different
      navigations but asserting the SAME controls is one screen tested more than once —
      keep the copy that reaches it in the fewest steps;
    - a journey with the SAME sequence of taps as another is the same walk — keep the first.

    Cases that assert different controls, or walk a different path, are kept: that is real
    coverage, not a duplicate. Other case kinds (tapping_/rejects_/fuzz_) pass through."""
    kept: List[TestCase] = []
    state_by_asserts: Dict[frozenset, int] = {}  # asserted-control set -> index in `kept`
    seen_journey_taps: set = set()

    def _assert_sig(case: TestCase) -> frozenset:
        return frozenset(
            (s.assertion, s.selector.value)
            for s in case.steps
            if s.action is ActionType.ASSERT and s.selector is not None
        )

    def _tap_sig(case: TestCase) -> tuple:
        return tuple(s.selector.value for s in case.steps if s.action is ActionType.TAP and s.selector is not None)

    for case in cases:
        if case.name.endswith("_shows_expected_controls"):
            sig = _assert_sig(case)
            if not sig:
                kept.append(case)
                continue
            if sig in state_by_asserts:
                idx = state_by_asserts[sig]
                if len(case.steps) < len(kept[idx].steps):  # prefer the shortest path to the screen
                    kept[idx] = case
                continue
            state_by_asserts[sig] = len(kept)
            kept.append(case)
        elif case.name.startswith("journey"):
            taps = _tap_sig(case)
            if taps and taps in seen_journey_taps:
                continue
            seen_journey_taps.add(taps)
            kept.append(case)
        else:
            kept.append(case)
    return kept


def build_test_model(
    result: CrawlResult,
    app_package: str,
    suite_name: str = "CrawlFlow",
    app_activity: Optional[str] = None,
    launch_args: Optional[List[str]] = None,
    graph: Optional["InteractionGraph"] = None,
    assert_values: bool = False,
    waypoints: Optional[List[Any]] = None,
    fuzz: bool = False,
) -> TestModel:
    """Comprehensive TestModel from a crawl: per-screen state checks (visible +
    enabled) plus navigation flows from the recorded transitions.

    ``launch_args`` are the app launch arguments the crawl used (e.g. to skip a
    login gate); they're carried into the generated driver setup so the tests
    start in the same state.

    ``graph`` may be a pre-built interaction graph for this same crawl. The graph
    is otherwise rebuilt several times over (once each by navigation_steps,
    multi_step_cases and negative_form_cases); passing it in builds it once and
    threads it through. It is deterministic for a given result/package, so the
    generated model is byte-for-byte identical whether or not it is supplied.

    ``assert_values`` (opt-in, default False) additionally pins observed static
    text values in the per-screen state cases via TEXT_EQUALS, so a defect that
    changes a displayed value fails the test. Default False keeps the generated
    output byte-identical to the VISIBLE-only path."""
    # Navigation prefixes per screen (lazy import: graph.py imports this module).
    # Screens with no path from the entry are omitted — unreachable, so not
    # state-testable; this also fixes state checks asserting a deeper screen's
    # controls right after a bare launch.
    from framework.crawler.graph import build_graph, multi_step_cases, navigation_steps

    graph = graph if graph is not None else build_graph(result, app_package)

    # Auth steps (login/OTP/passcode) reproduced from the waypoints, spliced into the nav
    # path of screens the crawl reached only past a gate — so those tests can get there
    # instead of stalling on the login. Empty when no waypoints, so a gate-free crawl's
    # output is byte-identical.
    platform_str = next(iter(result.screens.values())).platform if result.screens else "android"
    # Prefer the order the gates were actually passed (login -> OTP -> passcode) over
    # the config's specificity order, so the emitted auth prefix is executable.
    auth_order = getattr(result, "auth_sequence", None) or waypoints
    auth_steps = waypoints_to_steps(auth_order, platform_str)
    nav = navigation_steps(result, app_package, graph=graph, auth_steps=auth_steps)

    chrome = _chrome(result, app_package)  # what most screens share names none of them
    persistent = persistent_chrome(result, app_package, chrome)
    cases: List[TestCase] = []
    for index, screen in enumerate(result.screens.values()):
        if screen.fingerprint not in nav:
            continue
        case = _screen_cases(
            index,
            screen,
            app_package,
            nav_prefix=nav[screen.fingerprint],
            assert_values=assert_values,
            chrome=chrome,
            persistent=persistent,
        )
        if case is not None:
            cases.append(case)
    cases.extend(_navigation_cases(result, app_package))

    # Multi-step, model-based paths through the interaction graph.
    cases.extend(multi_step_cases(result, app_package, graph=graph))

    # Negative-path coverage needs graph.negative_form_cases (lazy import:
    # graph.py imports this module, so importing here avoids a cycle).
    from framework.crawler.graph import back_navigation_cases, negative_form_cases

    # Negative-path coverage: submit each form with invalid data and assert it is
    # rejected — the counterpart to the valid-data filling multi_step_cases does,
    # so both branches of every form are exercised.
    cases.extend(negative_form_cases(result, app_package, graph=graph))

    # Back returns where the crawl saw it return (Android) — pinned, observed behaviour.
    cases.extend(back_navigation_cases(result, app_package, graph=graph))

    # Opt-in fuzz coverage: adversarial-input tests per form, only when the caller asked
    # for them (the user chooses whether they want fuzz tests in the kit).
    if fuzz:
        from framework.crawler.graph import fuzz_form_cases

        cases.extend(fuzz_form_cases(result, app_package, graph=graph))

    # A test ends on a check: an action after the last one is never verified.
    for case in cases:
        case.steps = _trim_trailing_actions(case.steps)

    # Collapse the near-duplicate cases overlapping crawl paths produce (a screen tested
    # via several routes, the same walk found twice) before naming — so the suite is a set
    # of distinct scenarios, not a transcript with _2/_3/_4 suffixes.
    cases = _dedupe_cases(cases)

    # Human-readable names can still collide (two screens titled the same, two taps on
    # the same control) — keep every test method name unique.
    used: set = set()
    for case in cases:
        case.name = _unique(case.name, used)

    # The suite's platform follows the crawled screens (any iOS screen -> iOS),
    # so the emitters pick the right Appium client and text locators.
    is_ios = any(s.platform == "ios" for s in result.screens.values())

    # UI toolkit drives locator caveats (Compose/Flutter/WebView locate differently).
    # A non-native toolkit anywhere wins, since it changes how the tester must locate.
    # parse tags a Mode-2 WebView page "webview"; at the model level that is "hybrid" (a
    # native shell serving web content), the value emitters carry the switch-to-web-context
    # guidance for. Unmapped, an all-WebView crawl claimed "native" and its kit shipped no
    # hint that the elements live in the web DOM.
    toolkits = {("hybrid" if s.toolkit == "webview" else s.toolkit) for s in result.screens.values()}
    toolkit = next((t for t in ("flutter", "hybrid", "compose") if t in toolkits), "native")
    from framework.crawler.coverage_report import has_stable_ids  # lazy: it imports the graph

    return TestModel(
        name=suite_name,
        app_package=app_package,
        platform=Platform.IOS if is_ios else Platform.ANDROID,
        app_activity=app_activity,
        cases=cases,
        description="Auto-generated from an autonomous crawl (state + navigation).",
        toolkit=toolkit,
        stable_ids=has_stable_ids(result),
        launch_args=list(launch_args or []),
    )


@dataclass
class AccessibilityFinding:
    screen_index: int
    class_name: str
    bounds: str
    issue: str


def audit_accessibility(result: CrawlResult, app_package: str = "") -> List[AccessibilityFinding]:
    """Flag interactive elements a screen reader cannot announce: clickable with
    no accessible label (no content-desc / text / resource-id)."""
    findings: List[AccessibilityFinding] = []
    for index, screen in enumerate(result.screens.values()):
        for element in _owned(screen, app_package) if app_package else screen.elements:
            if not element.clickable:
                continue
            has_label = element.content_desc or element.text or element.resource_id
            if not has_label:
                findings.append(
                    AccessibilityFinding(
                        screen_index=index + 1,
                        class_name=element.class_name,
                        bounds=str(element.bounds),
                        issue="clickable element has no accessible label (content-desc/text/id)",
                    )
                )
    return findings

"""
Locator self-check: does a generated locator resolve to exactly the element it claims?

A pure, device-free matcher that evaluates an IR :class:`Selector` against the elements
of one recorded screen state, the way the driver would at runtime. It covers the forms
Mobiscout emits — ID, ACCESSIBILITY_ID, TEXT (Android ``UiSelector().text()``, iOS
XPath-by-label), CLASS_NAME and the ``//*[@a=.. and|or @b=..]`` XPath family, whose conditions
may also be ``starts-with(@a, ..)`` (a list's rows: ``markets.asset.AAPL``, ``markets.asset.BTC``),
also scoped to a type inside a match (``//*[@name=..]//XCUIElementTypeSwitch``, on Android
``//*[@resource-id=..]//android.widget.TextView``) or to another such XPath inside one
(``//*[@resource-id="toolbar"]//*[@text="Home"]``). On Android a condition may also read
``@clickable`` (a list's toggles beside layout of their own class). Any other form (positional XPath,
``contains()``, Flutter finders) is *unchecked*: :func:`resolve` returns ``None`` rather than
guessing.

Attribute semantics mirror the parsers (``framework.crawler.parse``): on Android
``resource-id``/``text``/``content-desc``/``class``/``package``; on iOS the XCUITest
``name`` (the accessibility identifier, stored in ``resource_id``), ``label``
(``content_desc``), ``value`` (``text``) and ``type``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from framework.codegen.ir import Selector, SelectorStrategy
from framework.crawler.models import CrawlElement

if TYPE_CHECKING:
    from framework.crawler.models import CrawlResult

_LIT = r"""(?:"[^"]*"|'[^']*')"""
_VALUE = rf"(?:{_LIT}|concat\(\s*{_LIT}(?:\s*,\s*{_LIT})*\s*\))"
_COND = re.compile(rf"\s*(?:@([\w-]+)\s*=\s*({_VALUE})|starts-with\(\s*@([\w-]+)\s*,\s*({_VALUE})\s*\))\s*")
_JOIN = re.compile(r"(and|or)\b")
_ANDROID_ATTRS = frozenset({"resource-id", "text", "content-desc", "class", "package", "clickable"})
_IOS_ATTRS = frozenset({"name", "label", "value", "type"})


def _literal(token: str) -> str:
    """The string an XPath literal or ``concat(...)`` of literals evaluates to."""
    return "".join(piece[1:-1] for piece in re.findall(_LIT, token))


def _attributes(element: CrawlElement, platform: str) -> Dict[str, str]:
    """The attributes an XPath sees on this element, per platform."""
    if platform == "ios":
        return {
            "name": element.resource_id,
            "label": element.content_desc,
            "value": element.text,
            "type": f"XCUIElementType{element.class_name}",
        }
    return {
        "resource-id": element.resource_id,
        "text": element.text,
        "content-desc": element.content_desc,
        "class": element.class_name,
        "package": element.package,
        "clickable": "true" if element.clickable else "false",
    }


def _within(outer: CrawlElement, inner: CrawlElement) -> bool:
    """Whether ``inner`` lies inside ``outer`` — a descendant, as far as a recorded state's
    bounds tell."""
    ox1, oy1, ox2, oy2 = outer.bounds
    ix1, iy1, ix2, iy2 = inner.bounds
    return inner is not outer and ox1 <= ix1 and oy1 <= iy1 and ix2 <= ox2 and iy2 <= oy2


def _xpath_matches(xpath: str, elements: List[CrawlElement], platform: str) -> Optional[List[CrawlElement]]:
    """Evaluate ``//*[COND (and|or) COND ...]`` (one connective throughout; a COND is
    ``@a=LIT`` or ``starts-with(@a, LIT)``), and that scoped to the elements of one type inside a
    match (``...]//XCUIElementTypeSwitch``, an unlabelled switch located through its Toggle; on
    Android ``...]//android.widget.TextView``, a list's titles inside it) or to the matches of
    another such XPath inside one (``//*[@resource-id="toolbar"]//*[@text="Home"]``: the title,
    not the tab of that name) — or None for any other XPath shape or an attribute the platform
    does not expose."""
    tag = r"XCUIElementType\w+" if platform == "ios" else r"[A-Za-z_]\w*(?:\.\w+)+"
    scoped = re.fullmatch(rf"(//\*\[.*\])//({tag})", xpath)
    if scoped is not None:
        outers = _xpath_matches(scoped.group(1), elements, platform)
        if outers is None:
            return None
        return [
            e
            for e in elements
            if _attributes(e, platform)["type" if platform == "ios" else "class"] == scoped.group(2)
            and any(_within(o, e) for o in outers)
        ]
    for split in (m.start() for m in re.finditer(r"\]//\*\[", xpath)):
        outers, inners = (_xpath_matches(part, elements, platform) for part in (xpath[: split + 1], xpath[split + 1 :]))
        if outers is not None and inners is not None:
            return [e for e in inners if any(_within(o, e) for o in outers)]
    if not (xpath.startswith("//*[") and xpath.endswith("]")):
        return None
    body, pos = xpath[4:-1], 0
    conds: List[Tuple[str, str, bool]] = []  # (attribute, value, a prefix only)
    joins: Set[str] = set()
    while True:
        m = _COND.match(body, pos)
        if m is None:
            return None
        if m.group(1) is not None:
            conds.append((m.group(1), _literal(m.group(2)), False))
        else:
            conds.append((m.group(3), _literal(m.group(4)), True))
        pos = m.end()
        if pos == len(body):
            break
        j = _JOIN.match(body, pos)
        if j is None:
            return None
        joins.add(j.group(1))
        pos = j.end()
    known = _IOS_ATTRS if platform == "ios" else _ANDROID_ATTRS
    if len(joins) > 1 or any(attr not in known for attr, _, _ in conds):
        return None
    combine = any if joins == {"or"} else all

    def holds(attrs: Dict[str, str], attr: str, value: str, prefix: bool) -> bool:
        return attrs[attr].startswith(value) if prefix else attrs[attr] == value

    return [e for e in elements if combine(holds(_attributes(e, platform), *cond) for cond in conds)]


def resolve(selector: Selector, elements: List[CrawlElement], platform: str) -> Optional[List[CrawlElement]]:
    """The elements ``selector`` (its primary tier only) matches among ``elements``, in
    document order — or None when the form is unchecked."""
    v, s = selector.value, selector.strategy
    ios = platform == "ios"
    if s is SelectorStrategy.ID:
        # UiAutomator2 rewrites a bare Android id to "<pkg>:id/<id>", so an id without
        # ":id/" (a Compose testTag, a React Native testID) is never found at runtime.
        if not ios and ":id/" not in v:
            return []
        return [e for e in elements if e.resource_id == v]
    if s is SelectorStrategy.ACCESSIBILITY_ID:
        return [e for e in elements if (e.resource_id if ios else e.content_desc) == v]
    if s is SelectorStrategy.TEXT:
        if ios:  # rendered as //*[@label=v or @name=v]
            return [e for e in elements if v in (e.content_desc, e.resource_id)]
        return [e for e in elements if e.text == v]
    if s is SelectorStrategy.CLASS_NAME:
        return [e for e in elements if (f"XCUIElementType{e.class_name}" if ios else e.class_name) == v]
    if s is SelectorStrategy.XPATH:
        return _xpath_matches(v, elements, platform)
    return None


def resolves_to(
    selector: Selector, element: CrawlElement, elements: List[CrawlElement], platform: str
) -> Optional[bool]:
    """Whether ``selector`` matches exactly ``element`` and nothing else in ``elements``
    (None when unchecked)."""
    hits = resolve(selector, elements, platform)
    if hits is None:
        return None
    return len(hits) == 1 and hits[0] == element


def ambiguous_locators(result: "CrawlResult", app_package: str = "") -> List[str]:
    """Every generated locator tier (primary and fallbacks) that matches more than one
    element in the recorded state it was generated for — the locators that would tap or
    assert a different element than the one the crawl recorded. The state's hidden nodes
    count (``CrawlScreen.hidden``): the driver searches them too. Unchecked forms are skipped."""
    # Imported here: to_codegen imports this module to pick exact locators.
    from framework.crawler.to_codegen import _owned, selector_for

    findings: List[str] = []
    for fp, screen in result.screens.items():
        owned = _owned(screen, app_package)
        for element in owned:
            sel = selector_for(element, owned, screen.platform)
            for tier in [sel, *sel.fallbacks] if sel is not None else []:
                hits = resolve(tier, [*owned, *owned.hidden], screen.platform)
                if hits is not None and len(hits) > 1:
                    hidden = sum(1 for h in hits if any(h is n for n in owned.hidden))
                    findings.append(
                        f"{fp}: {tier.strategy.value} {tier.value!r} for {element.label!r} matches {len(hits)} elements"
                        + (f" ({hidden} not on screen)" if hidden else "")
                    )
    return findings

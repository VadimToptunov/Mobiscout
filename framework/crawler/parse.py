"""Page-source parsing: turn a uiautomator (Android) or XCUITest (iOS) UI dump
into a platform-neutral CrawlScreen.

Extracted from app_crawler.py. Self-contained: it depends only on the crawler
value types in :mod:`framework.crawler.models`.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Dict, List, Optional, Set, Tuple

from framework.crawler.models import RELATIVE_TIME, CrawlElement, CrawlScreen

_BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


def _parse_bounds(raw: str) -> Optional[Tuple[int, int, int, int]]:
    m = _BOUNDS_RE.search(raw or "")
    if not m:
        return None
    x1, y1, x2, y2 = (int(g) for g in m.groups())
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


# iOS element types that are tappable (used to infer "clickable" — XCUITest has
# no clickable attribute). Containers are deliberately absent: an
# XCUIElementTypeTabBar is the strip that *holds* the tab buttons, not a target. A tap
# at its centre lands on whatever sits there — on a four-tab bar, the seam between the
# 2nd and 3rd tab — so the tab Buttons inside it are what gets tapped.
_IOS_INTERACTIVE = {
    "Button",
    "Cell",
    "Link",
    "TextField",
    "SecureTextField",
    "SearchField",
    "Switch",
    "Slider",
    "MenuItem",
    "Tab",
    "SegmentedControl",
    "PickerWheel",
    "Stepper",
}


def _labelled_descendant(node: ET.Element) -> "Optional[ET.Element]":
    """The child that carries a clickable node's visible caption, or None.

    Jetpack Compose emits every tappable control as an **anonymous** ``android.view.View``
    with ``clickable="true"`` and no text or content-desc; the caption sits on a
    non-clickable descendant::

        [clickable] android.view.View  ""
            TextView  "Add plant"

    Read literally, that control has no label — it gets no locator, no generated test can
    target it, and coverage reports 0% on an app the crawl actually walked. Since Compose
    is the default for new Android apps, resolving this is what makes them testable.

    Returns the node itself rather than its text, because the *caption* is what a test can
    actually locate: the anonymous parent has nothing to match on, while the child has real
    text. Its bounds lie inside the parent's, so tapping it hits the same control.

    Takes the first labelled descendant in document order and ignores nested clickables,
    whose captions belong to *them*.
    """
    for child in node:
        if child.get("clickable") == "true":
            continue  # a nested control owns its own caption
        if (child.get("text") or child.get("content-desc") or "").strip():
            return child
        deeper = _labelled_descendant(child)
        if deeper is not None:
            return deeper
    return None


def _android_element(node: ET.Element, bounds: Tuple[int, int, int, int], parent: int = -1) -> CrawlElement:
    """Build a CrawlElement for one uiautomator node."""
    return CrawlElement(
        resource_id=node.get("resource-id", ""),
        text=node.get("text", ""),
        content_desc=node.get("content-desc", ""),
        class_name=node.get("class", node.tag),
        clickable=node.get("clickable") == "true",
        bounds=bounds,
        package=node.get("package", ""),
        scrollable=node.get("scrollable") == "true",
        focusable=node.get("focusable") == "true",
        checkable=node.get("checkable") == "true",
        password=node.get("password") == "true",
        enabled=node.get("enabled") != "false",
        parent=parent,
    )


# Android list widgets whose item rows are tapped through the list (AdapterView.onItemClick).
_ADAPTER_VIEWS = ("ListView", "GridView", "ExpandableListView")

# A Flutter TabBar tab's semantics label: MaterialLocalizations.tabLabel (English: "Tab 1 of 4")
# after the tab's own label. The node is reported clickable="false" (the tap is an accessibility action), so
# without this the tabs read as decoration and are never tried.
_FLUTTER_TAB = re.compile(r"\bTab \d+ of \d+$")


def _parse_android(root: ET.Element) -> Tuple[List[CrawlElement], List[CrawlElement]]:
    """The on-screen elements, and the zero-size nodes the dump also carries (see
    ``CrawlScreen.hidden``)."""
    by_node: Dict[int, CrawlElement] = {}
    elements: List[CrawlElement] = []
    hidden: List[CrawlElement] = []
    # Each node's parent, and each kept node's index in ``elements`` — so an element can
    # name its nearest kept ancestor (a node without bounds is skipped over).
    parent_of = {id(child): node for node in root.iter() for child in node}
    index_of: Dict[int, int] = {}
    for node in root.iter():
        bounds = _parse_bounds(node.get("bounds", ""))
        if bounds is None:
            # A zero-size node is not on screen, but it is in the source the driver searches:
            # a locator that also matches it is not unique.
            raw = _BOUNDS_RE.search(node.get("bounds") or "")
            if raw is not None:
                x1, y1, x2, y2 = (int(g) for g in raw.groups())
                hidden.append(_android_element(node, (x1, y1, x2, y2)))
            continue
        ancestor = parent_of.get(id(node))
        while ancestor is not None and id(ancestor) not in index_of:
            ancestor = parent_of.get(id(ancestor))
        element = _android_element(node, bounds, index_of[id(ancestor)] if ancestor is not None else -1)
        by_node[id(node)] = element
        index_of[id(node)] = len(elements)
        elements.append(element)

    # An AdapterView (a ListView, e.g. the rows of a ListPopupWindow / overflow menu, or a GridView)
    # takes the tap on its item rows itself, so the dump reports each row clickable="false". Each
    # enabled row is still a control: mark it so, and the pass below hands it to its caption.
    for node in root.iter():
        if node.get("class", "").rsplit(".", 1)[-1] not in _ADAPTER_VIEWS:
            continue
        for child in node:
            row = by_node.get(id(child))
            if row is not None and row.enabled:
                row.clickable = True
    for element in elements:
        if element.enabled and _FLUTTER_TAB.search(element.content_desc or element.text):
            element.clickable = True

    # Compose: hand each anonymous clickable's role to the child that carries its caption,
    # so the control has a locator that actually resolves on the device. Copying the caption
    # onto the parent instead would invent an accessibility id the UI tree does not have —
    # generated tests would then look correct and fail to find anything.
    for node in root.iter():
        wrapper = by_node.get(id(node))
        # NB: not `wrapper.label`, which falls back to the class name — for an anonymous
        # Compose wrapper that is always non-empty, so this guard would never fire.
        if wrapper is None or not wrapper.clickable:
            continue
        if (wrapper.text or wrapper.content_desc or wrapper.resource_id).strip():
            continue
        captioned = _labelled_descendant(node)
        target = by_node.get(id(captioned)) if captioned is not None else None
        if target is not None:
            target.clickable = True  # the caption is the handle; its bounds are inside ours
            # ...of the wrapper's state too: the caption of a disabled control ("Done" until a
            # topic is picked) is itself enabled, but tapping it does nothing.
            target.enabled = target.enabled and wrapper.enabled
            wrapper.clickable = False  # ...and this anonymous wrapper is no longer a duplicate
    return elements, hidden


# iOS applications that own system UI (permission alerts, the springboard / home
# screen) rather than the app under test. XCUITest reports these as a *separate*
# XCUIElementTypeApplication (e.g. name="SpringBoard") alongside the app; their
# elements must never be tapped — the same "don't tap a foreign app / system
# dialog" guard the Android crawler gets for free from each node's `package`.
_IOS_SYSTEM_APPS = {"springboard"}


def _ios_on_screen(node: ET.Element, element: CrawlElement) -> bool:
    """Whether an XCUITest node is actually on screen: it has a size, and is not reported
    visible="false".

    XCUITest reports off-screen / covered elements (e.g. everything behind a modal auth
    gate) with visible="false". Including them floods the inventory with phantom elements
    and makes the crawler waste steps tapping controls that aren't hittable — so only what
    is on screen becomes an element; the rest is kept as ``CrawlScreen.hidden``."""
    x1, y1, x2, y2 = element.bounds
    return x2 > x1 and y2 > y1 and node.get("visible") != "false"


def _ios_element(node: ET.Element, package: str) -> Optional[CrawlElement]:
    """Build a CrawlElement for one XCUITest node (owned by ``package``), or None
    if it isn't positioned (see :func:`_ios_on_screen` for whether it is on screen)."""
    try:
        x, y = int(float(node.get("x", ""))), int(float(node.get("y", "")))
        w, h = int(float(node.get("width", ""))), int(float(node.get("height", "")))
    except (TypeError, ValueError):
        return None
    itype = (node.get("type") or node.tag).replace("XCUIElementType", "")
    # XCUITest has no scrollable/checkable/focusable attributes, so infer them from
    # the element type — the same signal a human reads off the class.
    enabled = node.get("enabled") != "false"
    # iOS field semantics (matching Android's): `name` is the accessibility
    # IDENTIFIER — a locator like "order.placeButton", NOT a screen-reader label —
    # so it belongs in `resource_id` (the locator field). The screen-reader
    # description is the accessibility LABEL, so `label` -> `content_desc` (the same
    # semantics as Android's contentDescription); `value` remains the element `text`.
    # Conflating identifier with label previously hid every missing-label defect.
    return CrawlElement(
        resource_id=node.get("name", ""),
        text=node.get("value", ""),
        content_desc=node.get("label", ""),
        class_name=itype,
        clickable=itype in _IOS_INTERACTIVE and enabled,
        bounds=(x, y, x + w, y + h),
        package=package,
        scrollable=itype in ("ScrollView", "Table", "CollectionView"),
        focusable=itype in ("TextField", "SecureTextField", "SearchField"),
        checkable=itype in ("Switch",),
        password=itype == "SecureTextField",
        enabled=enabled,
    )


def _primary_app(root: ET.Element) -> Optional[str]:
    """Name of the application under test: the first XCUIElementTypeApplication that
    isn't system UI.

    Position alone is not enough. XCUITest can list SpringBoard *before* the app
    (a permission alert, the home screen after the app briefly backgrounds), and
    taking that as the app under test tags the real app's subtree as foreign — so
    ``_own`` rejects every element on the screen and the crawl maps nothing.
    """
    names = [node.get("name", "") for node in root.iter() if (node.get("type") or node.tag).endswith("Application")]
    for name in names:
        if name.lower() not in _IOS_SYSTEM_APPS:
            return name
    return names[0] if names else None


def _parse_ios(root: ET.Element) -> Tuple[List[CrawlElement], List[CrawlElement]]:
    """The on-screen elements, and the positioned nodes that are not on screen (see
    ``CrawlScreen.hidden``)."""
    elements: List[CrawlElement] = []
    hidden: List[CrawlElement] = []
    # The app under test's subtree carries package="" (owned). Any *other*
    # application (SpringBoard, a system permission alert) tags its subtree with that
    # app's name, so _own excludes it — giving iOS the foreign-app guard Android has
    # via `package`.
    primary = _primary_app(root)

    def _walk(node: ET.Element, package: str, parent: int) -> None:
        itype = node.get("type") or node.tag
        if itype.endswith("Application"):
            name = node.get("name", "")
            is_own = name == primary and name.lower() not in _IOS_SYSTEM_APPS
            package = "" if is_own else (name or "system")
        element = _ios_element(node, package)
        if element is not None and _ios_on_screen(node, element):
            element.parent = parent
            parent = len(elements)
            elements.append(element)
        elif element is not None:
            hidden.append(element)
        # A dropped node (invisible, unpositioned) passes its kept ancestor on to its children.
        for child in node:
            _walk(child, package, parent)

    _walk(root, "", -1)
    _tag_keyboard(elements)
    return elements, hidden


# The package the iOS software keyboard's elements are tagged with, so the crawler's ``_own`` and
# codegen's owned-element filter leave them out like another app's: the keyboard is system UI.
IOS_KEYBOARD = "keyboard"


def _tag_keyboard(elements: List[CrawlElement]) -> None:
    """Tag the software keyboard as system UI. iOS draws it in a window of its own inside the app's
    tree: its keys sit in the XCUIElementTypeKeyboard, and its "Next keyboard" (globe) and
    "Dictate" buttons in the same window below it. Every element of that window from the keyboard's
    top edge down is the keyboard's; an app's input accessory bar ("Done" above the keys) is not.
    Parents precede their children in ``elements``, so one ancestor walk per element finds its
    window."""
    for keyboard in (e for e in elements if e.class_name == "Keyboard"):
        window = keyboard.parent
        while window >= 0 and elements[window].class_name != "Window":
            window = elements[window].parent
        if window < 0:
            continue
        for element in elements:
            ancestor = element.parent
            while ancestor >= 0 and ancestor != window:
                ancestor = elements[ancestor].parent
            if ancestor == window and element.bounds[1] >= keyboard.bounds[1]:
                element.package = IOS_KEYBOARD


def _stable_text(text: str) -> str:
    """``text`` without what changes while the screen stays the same: digits (counts, prices,
    "3 likes"), the currency an amount is in ("Balance €4,820.55" / "Balance $4,820.55": the
    currency picked is the screen's state) and a time relative to now ("Updated Just Now" /
    "Updated 11 minutes ago")."""
    text = "".join(ch for ch in RELATIVE_TIME.sub("<time>", text) if unicodedata.category(ch) != "Sc")
    return re.sub(r"\d+", "", text)


def _ios_key(e: CrawlElement, in_tab_bar: bool) -> str:
    """What names an iOS element in the fingerprint: its accessibility identifier when it reports
    one, else its label (digits and relative times blanked).

    XCUITest's ``name`` (``resource_id``) is the identifier when the app sets one, else a copy of
    the label. Keyed by the identifier, an element keeps its key while its label follows state,
    data or the clock: "Show PIN" / "Hide PIN", "Play" / "Pause", "Good morning, Alex", a balance,
    a list row's payee. The exception is a tab bar's button: SwiftUI reports a tab item's name as
    its label ("Home") until the app is relaunched and as its identifier ("tabBar.home") after, so
    keyed by its name every root became a new screen after a restart. Its label reads the same
    either way."""
    label, ident = e.content_desc.strip(), e.resource_id.strip()
    if ident and ident != label and not in_tab_bar:
        return ident
    if e.class_name == "Cell":
        # A list row's label is its texts joined into one line, with the row's state in front
        # ("Unread, Manton Reece, …" / "Manton Reece, …"): the texts are keyed as the row's own
        # StaticTexts, so the state alone would fork the list into another screen.
        return ""
    return _stable_text(label or ident)


def _tab_bar_items(elements: List[CrawlElement]) -> Set[int]:
    """The indices of the elements inside an XCUIElementTypeTabBar (its buttons, their images).
    Parents precede their children in ``elements``, so one pass in order sees every ancestor."""
    inside: Set[int] = set()
    for i, e in enumerate(elements):
        parent = e.parent
        if 0 <= parent < i and (elements[parent].class_name == "TabBar" or parent in inside):
            inside.add(i)
    return inside


# XCUITest's scroll indicator: its page count follows how long the content is ("1 page" with the
# keyboard down, "2 pages" with it up), and it is only reported while it shows.
_SCROLL_INDICATOR = re.compile(r"^(?:Vertical|Horizontal) scroll bar, \d+ pages?$")
# iOS nodes that hold a screen rather than show it. XCUITest reports them by the moment: a second
# Window while the keyboard is up, the Application node in one dump and not the next, the
# NavigationBar left out of a dump while a sheet settles. What sits in them (its title, its
# buttons) is keyed on its own.
_IOS_HOSTS = {"Application", "Window", "NavigationBar"}
# A busy indicator: a spinner, or what a screen shows in its place ("Loading for you…").
_BUSY_CLASSES = {"android.widget.ProgressBar", "ActivityIndicator"}
_LOADING = re.compile(r"^loading\b", re.IGNORECASE)


def _momentary(e: CrawlElement, ios: bool) -> bool:
    """Whether an element is the moment the screen was read in rather than the screen: the iOS
    software keyboard (a field was focused), a host node (see :data:`_IOS_HOSTS`), a scroll
    indicator, or a busy indicator (the screen was still loading)."""
    label = (e.content_desc or e.text).strip()
    if ios and (e.package == IOS_KEYBOARD or e.class_name in _IOS_HOSTS):
        return True
    if is_busy(e):
        return True
    return bool(_SCROLL_INDICATOR.match(label))


def is_busy(e: CrawlElement) -> bool:
    """Whether an element is a busy indicator (see :data:`_BUSY_CLASSES`): a spinner, or the
    "Loading…" text a screen shows in its place — there only until the screen has loaded."""
    label = (e.content_desc or e.text).strip()
    return e.class_name in _BUSY_CLASSES or (not e.clickable and bool(_LOADING.match(label)))


# A screen beneath clipped to the strip the screen over it leaves uncovered (``markets.root`` at
# 66-132 px under ``asset.root`` from 132 px down): at most this fraction of the top root's area.
_CLIPPED_SHARE = 0.1


def _beneath_top_root(elements: List[CrawlElement]) -> Set[int]:
    """The indices of the screen beneath, when the dump still holds it: a Compose or JS-stack
    navigator keeps the previous destination in the tree (``markets.root``, clipped, under
    ``asset.root``), so one screen pushed from two places read as two. Of the screen roots
    (``to_codegen._screen_root``) the last in document order is on top. The screen beneath is a
    root-like element drawn before it (earlier in document order) that it hides: one inside its
    bounds, or one clipped to a strip of it (:data:`_CLIPPED_SHARE`) — with everything inside it.
    Never one of its ancestors (a shell holding every screen), one sharing its id (a pager's
    pages), what is drawn over it (a sheet, a drawer) or a pane beside it (a two-pane layout)."""
    from framework.crawler.to_codegen import _area, _root_like, _screen_root  # lazy: to_codegen loads the crawler

    top = _screen_root(elements)
    if top is None:
        return set()
    top_index = next(i for i, e in enumerate(elements) if e is top)
    ancestors: Set[int] = set()
    parent = top.parent
    while parent >= 0:
        ancestors.add(parent)
        parent = elements[parent].parent

    def hidden(e: CrawlElement) -> bool:
        """Whether ``top`` hides ``e``: ``e`` lies inside it, or is clipped to a strip of it."""
        (x1, y1, x2, y2), (tx1, ty1, tx2, ty2) = e.bounds, top.bounds
        inside = tx1 <= x1 and ty1 <= y1 and x2 <= tx2 and y2 <= ty2
        return inside or _area(e) <= _area(top) * _CLIPPED_SHARE

    beneath: Set[int] = set()
    for i, e in enumerate(elements[:top_index]):  # parents precede their children
        if e.parent in beneath or (
            i not in ancestors and _root_like(e) and e.resource_id != top.resource_id and hidden(e)
        ):
            beneath.add(i)
    return beneath


def _fp_token(e: CrawlElement, ios: bool = False, in_tab_bar: bool = False) -> str:
    # iOS: see _ios_key. Android: content-desc often carries volatile per-row data ("Post by
    # Alice, 3 likes") that makes identical feed rows look like distinct screens and defeats
    # dedup — an endless feed then reads as endless screens. So use content-desc only when
    # there's no resource-id to key on (Compose), and blank digits and relative times so
    # counts/prices ("3 likes", "$4.99") and the clock don't fork one screen into many.
    if ios:  # Android's shape, so a screen keyed as it was before keeps its fingerprint
        return f"{e.class_name}:{_ios_key(e, in_tab_bar)}::{int(e.clickable)}"
    desc = _stable_text(e.content_desc) if not e.resource_id else ""
    return f"{e.class_name}:{e.resource_id}:{desc}:{int(e.clickable)}"


def _fingerprint(elements: List[CrawlElement], ios: bool = False) -> str:
    # Structural signature, ignoring volatile text so the same screen with
    # different data matches.
    #
    # Token multiplicity is clamped to 2: a list's exact row count is volatile data
    # just like text and digits. As a feed scrolls or results load, the same logical
    # screen goes 3 rows -> 10 -> 50; keeping the raw count forked each into a
    # separate "screen" (over-split), wedging the crawl on a map of near-identical
    # list states. But "one" vs "several" of a control is a real structural
    # difference — on an app with no resource-ids (text is ignored), a 1-button
    # login and a 2-button OTP screen are told apart only by that count — so a lone
    # control stays distinct while any repeated run collapses. Growth-to-load is
    # detected separately via _content_count, so clamping here doesn't blind that.
    tab_bar = _tab_bar_items(elements) if ios else set()
    beneath = _beneath_top_root(elements)
    counts = Counter(
        _fp_token(e, ios, i in tab_bar) for i, e in enumerate(elements) if i not in beneath and not _momentary(e, ios)
    )
    sig = "|".join(f"{tok}#{min(n, 2)}" for tok, n in sorted(counts.items()))
    return hashlib.md5(sig.encode()).hexdigest() if elements else ""


def parse_screen(xml: str) -> CrawlScreen:
    """Parse a page source (Android uiautomator OR iOS XCUITest) into a
    platform-neutral CrawlScreen, auto-detecting the source format."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return CrawlScreen(fingerprint="", elements=[])

    is_ios = root.tag.startswith("XCUIElementType") or root.tag == "AppiumAUT"
    elements, hidden = _parse_ios(root) if is_ios else _parse_android(root)

    # Detect the UI toolkit so callers know how to test the app.
    classes = " ".join(e.class_name for e in elements)
    if root.get("mtr-web") == "1":
        toolkit = "webview"  # DOM served from a WebView context (Mode 2); drive via a context switch
    elif root.get("mtr-flutter") == "1":
        toolkit = "flutter"  # widget tree served from the Flutter integration server (Route B)
    elif "WebView" in classes:
        toolkit = "hybrid"  # native shell hosting web content
    elif "Flutter" in classes or "io.flutter." in classes:
        toolkit = "flutter"  # canvas-rendered native tree; positional/semantics fallback (Route A)
    elif "ComposeView" in classes or "androidx.compose" in classes:
        toolkit = "compose"  # single AndroidComposeView; locate by text/desc, not id
    else:
        toolkit = "native"

    return CrawlScreen(
        fingerprint=_fingerprint(elements, ios=is_ios),
        elements=elements,
        platform="ios" if is_ios else "android",
        toolkit=toolkit,
        hidden=hidden,
    )

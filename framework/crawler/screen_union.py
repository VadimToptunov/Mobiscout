"""Group crawl states into logical screens.

A fingerprint ignores text but changes with a screen's ids, so one screen a user sees is often
several fingerprints: a list filtered to nothing, a form showing an error, a search typed in. This
module decides which fingerprints are states of one logical screen. It is deliberately
conservative:

* a pair joins only on positive evidence, the must-link rules M1-M3 (see :func:`_links`);
* no join crosses a veto, the cannot-link rules checked between whole components (see
  :func:`_veto`), so a chain of joins cannot smuggle two different screens together;
* doubt left after grouping splits the group again (the core check and the identity check),
  because a false split is exactly what every screen got before grouping existed.

Pure: it reads a :class:`CrawlResult` and returns a :class:`ScreenAnalysis`. Nothing consumes it
yet; page objects and the IR become group-aware in later slices.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from framework.crawler.form_values import _invalid_value
from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, is_generic_error
from framework.crawler.to_codegen import (
    _ASSERTABLE_SCORE,
    _MEANINGFUL_TYPES,
    _SCREEN_ROOT,
    _VALUE,
    _area,
    Chrome,
    _chrome,
    _chrome_key,
    _contains,
    _controls,
    _looks_verbose,
    _own,
    _owned,
    _root_like,
    _root_title,
    _screen_area,
    _screen_root,
    _screen_title,
    _shape,
    _variants,
    selector_for,
)

# One recorded state of a screen: (fingerprint, snapshot index). Index 0 is
# ``CrawlScreen.elements``; 1.. are its ``extra_states`` in capture order.
StateRef = Tuple[str, int]


@dataclass
class Group:
    """One logical screen: the fingerprints that are its states."""

    members: List[str]  # fingerprints, in crawl order
    base: str  # the member first entered by a tap from another group, else members[0]
    anchor: Optional[str] = None  # the root id every anchored member shares, if any
    states: List[StateRef] = field(default_factory=list)  # base first, then the others, then extra states


@dataclass
class ScreenAnalysis:
    """Which logical screen each fingerprint belongs to, and why."""

    group_of: Dict[str, int]  # fingerprint -> index into groups
    groups: List[Group]  # ordered by first-seen member, so groups[0] holds the entry
    report: List[str]  # joins, refused joins and dissolved groups, in plain words


# An id's last segment that names an instance, not a kind of element: ``t01``, ``n1``, ``42``, a
# hex hash. ``EUR``, ``home`` and ``step1`` (four letters) are names and stay.
_OPAQUE_SEGMENT = re.compile(r"^(?:[A-Za-z]{0,3}\d[\w-]*|[0-9a-f]{8,})$")
_UUID_TAIL = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_SEPARATORS = "._:/-"
# M1: two states under one root still share at least this share of their other ids. Wizard steps
# that reuse one root container share little else, and what they share (Next, Back, a progress
# line) can reach it: their fields tell them apart (see :func:`_links`).
_ANCHOR_JACCARD = 0.3
# Core check: an unanchored group's members share at least this share of the smallest member's ids.
_CORE_SHARE = 0.5
# A value next to a digit: an amount (``€4.80``, ``1 EUR``), a decimal, a percentage.
_CURRENCY = r"(?:[$€£¥₽₹₩₺]|\b(?:USD|EUR|GBP|JPY|CHF|CNY|RUB|INR|AUD|CAD|BTC|ETH)\b)"
_NUMERIC = re.compile(rf"{_CURRENCY}\s?[+\-−]?\d|\d\s?{_CURRENCY}|\d[.,]\d|\d\s?%")
_PLURAL_COUNT = re.compile(r"^\d[\d,]*\s+[a-z]+s$")  # "16 transactions", not "3 Ways to Pay"
# Must-link rules, in the order their candidate pairs are tried.
_M1, _M2, _M3 = "M1", "M2", "M3"
_RULE_ORDER = {_M1: 0, _M2: 1, _M3: 2}
# What a form step asks for: a text field or a choice. Two steps of a wizard swap these.
_FIELDS = ("input", "checkbox", "radio", "switch")
# What a password field shows in place of what was typed into it.
_MASK = frozenset("•●*·")


def _data_value(text: str) -> bool:
    """Whether a text is app data: an amount or a currency next to a digit, a decimal, a
    percentage, a time, a day next to a month, or a count of a plural noun. Stricter than
    ``to_codegen._looks_like_data``: a bare digit, a single character, a symbol or an emoji is
    not data, so a keypad key or a quick-action icon is never mistaken for a value."""
    stripped = (text or "").strip()
    return bool(stripped) and bool(
        _NUMERIC.search(stripped) or _VALUE.search(stripped) or _PLURAL_COUNT.match(stripped)
    )


def _normalize(rid: str) -> str:
    """An id with an opaque instance suffix rewritten to ``stem*``: ``transactions.row.t01`` ->
    ``transactions.row.*``, so two states showing different rows of one list share a shape. The
    stem is part of the id's own name: an Android id's ``package:id/`` prefix is not one, else
    ``com.x:id/btn1`` and ``com.x:id/et2`` would both read ``com.x:id/*``."""
    head, sep, name = rid.rpartition(":id/")
    uuid = _UUID_TAIL.search(name)
    if uuid is not None and uuid.start() > 1 and name[uuid.start() - 1] in _SEPARATORS:
        return head + sep + name[: uuid.start()] + "*"
    cut = max(name.rfind(s) for s in _SEPARATORS)
    if cut > 0 and _OPAQUE_SEGMENT.match(name[cut + 1 :]):
        return head + sep + name[: cut + 1] + "*"
    return rid


@dataclass(frozen=True)
class _State:
    """The grouping signals of one fingerprint, read off its first snapshot."""

    owned: Tuple[CrawlElement, ...]  # the app's elements
    own: Tuple[CrawlElement, ...]  # owned minus chrome and the screen beneath
    shape: FrozenSet[str]  # normalized stable ids (the design's S)
    anchor: Optional[str]  # the screen's own tag root id (A)
    title: str  # the screen's own title (T), '' when none or a value
    labels: FrozenSet[Tuple[str, object]]  # label shape, for id-less screens only (M3)
    inputs: FrozenSet[object]  # its fields and choices: normalized ids, or on an id-less screen field ordinals
    choices: FrozenSet[str]  # normalized ids of its controls that show no value (:func:`_choices`)
    described: bool  # its ids name its fields and most of its controls (:func:`_described`)


def _has_id(e: CrawlElement) -> bool:
    """Whether an element carries a stable id (:func:`to_codegen._shape`)."""
    return bool(e.resource_id) and e.resource_id not in (e.text, e.content_desc)


def _described(own: List[CrawlElement]) -> bool:
    """Whether a screen's ids say what it is: every field and choice carries one, and so do at
    least half of its controls. A screen whose only ids are a navigation-bar title (iOS with no
    accessibility identifiers) or a wizard's Next and Back shows the same ids on every step of a
    flow, so two steps read as one screen in two states."""
    from framework.crawler.classify import classify

    controls = [e for e in own if classify(e)[0] in _MEANINGFUL_TYPES]
    if any(classify(e)[0] in _FIELDS and not _has_id(e) for e in controls):
        return False
    return bool(controls) and sum(map(_has_id, controls)) * 2 >= len(controls)


def _choices(owned: List[CrawlElement]) -> FrozenSet[str]:
    """The normalized ids of a screen's controls that show no value — a segment, a filter, an
    onboarding card, a button, a keypad's keys (``key.*``), a list of accounts to pick from
    (``account.*``). A list row that shows its item's values (a price, an amount, a date) is
    the list's state; which choices a screen offers is what it is. Read off every element of
    the app, chrome too: a selected segment can read like the selected tab (``1``), which is
    chrome."""
    controls = [e for e in owned if e.clickable and _has_id(e) and not _root_like(e)]
    return frozenset(
        _normalize(c.resource_id)
        for c in controls
        if not any(_data_value(e.text) or _data_value(e.content_desc) for e in owned if e is c or _contains(c, e))
    )


def _label_shape(own: List[CrawlElement]) -> FrozenSet[Tuple[str, object]]:
    """What an id-less screen is made of: its non-data texts and content-descs, with each input
    keyed by its ordinal among inputs, never by the text typed into it or masked in it."""
    from framework.crawler.classify import classify

    shape: Set[Tuple[str, object]] = set()
    inputs = 0
    for e in own:
        if classify(e)[0] == "input":
            shape.add(("input", inputs))
            inputs += 1
            continue
        for kind, value in (("text", e.text), ("desc", e.content_desc)):
            value = (value or "").strip()
            if value and not _data_value(value):
                shape.add((kind, value))
    return frozenset(shape)


def _probe_typed(before: _State, after: _State) -> bool:
    """Whether each field of an id-less form after a probe is the field it was — masked or not
    alike — and shows what it showed before, what the probe types into such a field
    (``form_values._invalid_value``), or a mask. Fields are matched by their order. A next step
    that shows as many fields shows its own hints in them, which the probe never typed, or a
    masked field where the step before asked for an email, or an empty field where it showed a
    hint: a field cleared after a failed submit shows its hint again."""
    from framework.crawler.classify import classify

    def inputs(state: _State) -> List[CrawlElement]:
        return [e for e in state.own if classify(e)[0] == "input"]

    for old, new in zip(inputs(before), inputs(after)):
        text = (new.text or "").strip()
        if old.password != new.password:
            return False
        if not (
            text in ((old.text or "").strip(), _invalid_value(old)) or new.password or (text and set(text) <= _MASK)
        ):
            return False
    return True


def _state(screen: CrawlScreen, app_package: str, chrome: Chrome) -> _State:
    """Read one fingerprint's signals (2.1): the shape over stable ids — #648's ``_shape``, which
    already treats an iOS ``name`` equal to the label as no id, minus data-valued ids, chrome and
    the clipped root of the screen beneath, with opaque suffixes normalized — the anchor, the
    title, its fields, and for an id-less screen its label shape."""
    from framework.crawler.classify import classify

    owned = _owned(screen, app_package)
    is_own = _own(owned, chrome)
    own = [e for e in owned if is_own(e)]
    root = _screen_root(owned, chrome)
    root_id = root.resource_id if root is not None else ""
    ids = _shape([e for e in own if not _data_value(e.resource_id)])
    shape = frozenset(_normalize(rid) for rid in ids if rid == root_id or (_SCREEN_ROOT, rid) not in chrome)
    title = _screen_title(owned, chrome)
    labels = frozenset() if shape else _label_shape(own)
    fields = {_normalize(e.resource_id) for e in own if e.resource_id and classify(e)[0] in _FIELDS}
    return _State(
        owned=tuple(owned),
        own=tuple(own),
        shape=shape,
        anchor=root_id if root is not None and _root_title(owned, chrome) else None,
        title="" if _data_value(title) else title,
        labels=labels,
        inputs=frozenset(fields & shape) if shape else frozenset(key for key in labels if key[0] == "input"),
        choices=_choices(owned),
        described=_described(own),
    )


def _rows(ids: FrozenSet[str]) -> FrozenSet[str]:
    """The normalized ids that name an instance of a kind (``account.*``, ``key.*``): rows."""
    return frozenset(rid for rid in ids if rid.endswith("*"))


def _same_screen_under_root(a: _State, b: _State) -> bool:
    """Whether two states under one root can be one screen by what they list and offer: one
    lists the other's rows (``account.*`` and ``key.*`` are two lists, not two states of one), and
    one offers the other's choices — and the same ones when each also shows ids the other lacks,
    rows aside. A list full, empty and searched adds or drops parts; a segment swaps its content
    and offers the same segments; a tab under a host root swaps its content and its own actions.
    A step that offers no choices of its own (rows that show values, only the flow's Continue) is
    no evidence the other step is the same screen."""
    rows_a, rows_b = _rows(a.shape), _rows(b.shape)
    if not (rows_a <= rows_b or rows_b <= rows_a):
        return False
    if not (a.choices <= b.choices or b.choices <= a.choices):
        return False
    swapped = (a.shape - b.shape - rows_a) and (b.shape - a.shape - rows_b)
    return not swapped or a.choices - _rows(a.choices) == b.choices - _rows(b.choices)


def _row_taps(result: CrawlResult, states: Dict[str, _State]) -> Set[FrozenSet[str]]:
    """Cannot-link pairs: a tap on a row of one state (``biller.*``) led to a state that lists no
    row of that list. Picking a row went somewhere — the next step of a flow, a detail — where a
    filter, a search or a toggle leaves the list in view."""
    pairs: Set[FrozenSet[str]] = set()
    for t in result.transitions:
        if getattr(t, "kind", "tap") != "tap" or t.src not in states or t.dst not in states or t.src == t.dst:
            continue
        rid = t.element.resource_id if t.element is not None and _has_id(t.element) else ""
        row = _normalize(rid) if rid else ""
        if row.endswith("*") and not any(_normalize(e.resource_id) == row for e in states[t.dst].owned):
            pairs.add(frozenset((t.src, t.dst)))
    return pairs


def _jaccard(a: FrozenSet[str], b: FrozenSet[str]) -> float:
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _element_key(e: CrawlElement) -> Tuple[object, ...]:
    """What makes an element the same in two states of a screen: its normalized id, else its
    class and label, else (a container) its class and place."""
    if _has_id(e):
        return ("id", _normalize(e.resource_id))
    label = (e.text or e.content_desc or "").strip()
    return ("label", e.class_name, label) if label else ("box", e.class_name, e.bounds)


def _over_part(a: _State, b: _State, count_rows: bool = True) -> bool:
    """Whether what one state adds to the other (its new ids, and the texts and containers with
    none) covers part of the screen — an error, a dialog, a sheet, a control loaded late — and
    not most of it: a page pushed over another that keeps the one beneath in its tree adds a whole
    page, and with no root tag nothing else tells the two apart (its first heading is still the
    one beneath). Nor does a root tag when the page pushed over has none of its own: it takes the
    one beneath as its root. A short page pushed over it covers little, but puts its own heading
    over the title of the one beneath, which a dialog, an error or a sheet leaves in view; or it
    sits in a container of its own that spans the screen, ids or none. A root container spans the
    window whatever it holds, so what it covers is not counted, nor is a value with no id (a
    count, an amount): it is the screen's state, not something laid over it. Without
    ``count_rows`` neither are the rows of a list (``row.*``) and what is in them: under one root
    tag, which rows a list shows is its state, however many fill the screen."""
    small, large = sorted((a, b), key=lambda s: len(s.shape))
    present = {_element_key(e) for e in small.owned}
    rows = [] if count_rows else [e for e in large.own if _has_id(e) and _normalize(e.resource_id).endswith("*")]
    added = [
        e
        for e in large.own
        if _element_key(e) not in present
        and not _root_like(e)
        and (_has_id(e) or not (_data_value(e.text) or _data_value(e.content_desc)))
        and not any(e is row or _contains(row, e) for row in rows)
    ]
    if _screen_area(added) * 2 >= _screen_area(list(large.owned)):
        return False
    titles = [e for e in large.owned if small.title and (e.text or "").strip() == small.title and e not in added]
    return not any(_covers(e, title) for e in added for title in titles)


def _drops_text(a: _State, b: _State) -> bool:
    """Whether the state with fewer ids shows a text with no id that the other does not — the
    other is then not that state plus a few ids, whatever those ids cover: a forgot-password page
    explains itself in a sentence its sign-in form lacks. A value is the screen's state, and an
    element with an id is compared by its id (``_variants``)."""
    small, large = sorted((a, b), key=lambda s: len(s.shape))
    present = {_element_key(e) for e in large.owned}
    return any(
        _element_key(e)[0] == "label"
        and _element_key(e) not in present
        and not (_data_value(e.text) or _data_value(e.content_desc))
        for e in small.own
    )


def _covers(over: CrawlElement, under: CrawlElement) -> bool:
    """Whether ``over`` overlaps half or more of ``under``."""
    width = min(over.bounds[2], under.bounds[2]) - max(over.bounds[0], under.bounds[0])
    height = min(over.bounds[3], under.bounds[3]) - max(over.bounds[1], under.bounds[1])
    return width > 0 and height > 0 and width * height * 2 >= _area(under)


def _is_navigation(element: CrawlElement, src: _State, dst: _State, chrome: Chrome) -> bool:
    """Whether a tap went somewhere rather than changed the screen's state: the control is app
    chrome (a tab bar entry, a shell button — the crawl's learned primary navigation shows up as
    chrome here), or its label is the destination's own title."""
    label = (element.label or "").strip().casefold()
    if label and dst.title and label == dst.title.casefold():
        return True
    controls = _controls(list(src.owned))
    inside = [e for e in src.owned if e.bounds == element.bounds or _contains(element, e)]
    return any(_chrome_key(e, controls) in chrome for e in [element, *inside] if (e.text or e.content_desc).strip())


def _links(result: CrawlResult, states: Dict[str, _State], chrome: Chrome) -> List[Tuple[str, str, str, str]]:
    """Candidate must-link pairs ``(rule, a, b, why)``, in a fixed order: by rule, then by the
    two fingerprints. The order does not depend on crawl order, so a permuted crawl groups the
    same way.

    * M1 anchor: one tag root (``transactions.root``), their other ids overlap (jaccard
      >= 0.3), they show the same fields (radios, checkboxes, switches too), list the same rows
      and offer the same choices (:func:`_same_screen_under_root`, :func:`_choices`) and what one
      adds covers part of the screen, rows aside (:func:`_over_part`) — a list full, empty and
      searched, never two steps of a wizard that reuse one root and swap them, nor tabs under a
      host root, nor a page with no root of its own pushed over the list.
    * M2 edge + variant: a direct probe, tap or back edge, both states' ids describe them
      (:func:`_described`), they show the same fields, and one is the other plus a few ids
      (``_variants``) over part of the screen (:func:`_over_part`), dropping no text
      (:func:`_drops_text`) — a root-less form and its error state, a lazily loaded control, a
      dialog. A tap counts only if it is not navigation (:func:`_is_navigation`).
    * M3 id-less form: neither has ids, a probe edge links them, they show as many fields, their
      label shapes are variants and each field shows what the probe left in it
      (:func:`_probe_typed`) — a form with no ids before and after a failed submit; a failed
      submit shows an error, never a new field nor a field of its own."""
    fps = sorted(states)
    pairs: Dict[Tuple[str, str], Tuple[str, str]] = {}

    def offer(rule: str, a: str, b: str, why: str) -> None:
        key = (min(a, b), max(a, b))
        if a != b and (key not in pairs or _RULE_ORDER[rule] < _RULE_ORDER[pairs[key][0]]):
            pairs[key] = (rule, why)

    for i, a in enumerate(fps):
        for b in fps[i + 1 :]:
            sa, sb = states[a], states[b]
            if (
                sa.anchor is not None
                and sa.anchor == sb.anchor
                and sa.inputs == sb.inputs
                and _same_screen_under_root(sa, sb)
            ):
                rest = frozenset({_normalize(sa.anchor)})
                overlap = _jaccard(sa.shape - rest, sb.shape - rest)
                if overlap >= _ANCHOR_JACCARD and _over_part(sa, sb, count_rows=False):
                    offer(_M1, a, b, f"same root {sa.anchor} (jaccard {overlap:.2f})")
    edges: List[Tuple[str, str, Optional[CrawlElement], str]] = [
        (t.src, t.dst, t.element, getattr(t, "kind", "tap")) for t in result.transitions
    ]
    edges += [(child, parent, None, "back") for child, parent in result.back_returns]
    for src, dst, element, kind in edges:
        if src not in states or dst not in states or src == dst or kind not in ("tap", "probe", "back"):
            continue
        sa, sb = states[src], states[dst]
        if kind == "tap" and element is not None and _is_navigation(element, sa, sb, chrome):
            continue
        if sa.shape and sb.shape and _variants(set(sa.shape), set(sb.shape)):
            same_form = sa.described and sb.described and sa.inputs == sb.inputs
            if same_form and _over_part(sa, sb) and not _drops_text(sa, sb):
                offer(_M2, src, dst, f"{kind} edge, one state is the other plus a few ids")
        elif kind == "probe" and not sa.shape and not sb.shape and sa.labels and sb.labels:
            if sa.inputs == sb.inputs and _variants(set(sa.labels), set(sb.labels)) and _probe_typed(sa, sb):
                offer(_M3, src, dst, "id-less form before and after a probe")
    return sorted(
        ((rule, a, b, why) for (a, b), (rule, why) in pairs.items()), key=lambda p: (_RULE_ORDER[p[0]], p[1], p[2])
    )


class _Components:
    """Union-find over fingerprints, each component carrying what the cannot-links compare."""

    def __init__(
        self, states: Dict[str, _State], defects: Set[str], toolkits: Dict[str, str], apart: Set[FrozenSet[str]]
    ) -> None:
        self.parent = {fp: fp for fp in states}
        self.apart = apart
        self.anchors: Dict[str, Set[str]] = {fp: {s.anchor} if s.anchor else set() for fp, s in states.items()}
        self.titles = {fp: {s.title} - {""} for fp, s in states.items()}
        self.defect = {fp: fp in defects for fp in states}
        self.toolkits = {fp: {toolkits[fp]} for fp in states}

    def find(self, fp: str) -> str:
        """The component root of ``fp`` (path-halving)."""
        while self.parent[fp] != fp:
            self.parent[fp] = self.parent[self.parent[fp]]
            fp = self.parent[fp]
        return fp

    def veto(self, a: str, b: str) -> str:
        """Why the components of ``a`` and ``b`` must not join ('' when nothing forbids it): two
        different anchors or own titles, a defect-only state, webview against native, or a tap on
        a row of a member of one that went to a member of the other (:func:`_row_taps`)."""
        ra, rb = self.find(a), self.find(b)
        if self.defect[ra] or self.defect[rb]:
            return "a defect-only state is never merged"
        if any({self.find(x) for x in pair} == {ra, rb} for pair in self.apart):
            return "a tap on a row of one went to the other"
        if self.anchors[ra] and self.anchors[rb] and self.anchors[ra] != self.anchors[rb]:
            return f"different roots ({' / '.join(sorted(self.anchors[ra] | self.anchors[rb]))})"
        if self.titles[ra] and self.titles[rb] and self.titles[ra] != self.titles[rb]:
            return f"different titles ({' / '.join(sorted(self.titles[ra] | self.titles[rb]))})"
        if self.toolkits[ra] != self.toolkits[rb]:
            return "webview and native"
        return ""

    def join(self, a: str, b: str) -> None:
        """Merge the components of ``a`` and ``b`` (the caller checked :meth:`veto`)."""
        ra, rb = sorted((self.find(a), self.find(b)))
        self.parent[rb] = ra
        self.anchors[ra] |= self.anchors[rb]
        self.titles[ra] |= self.titles[rb]
        self.defect[ra] = self.defect[ra] or self.defect[rb]
        self.toolkits[ra] |= self.toolkits[rb]


def _identity_key(e: CrawlElement) -> Optional[Tuple[str, str]]:
    """What makes an element the same element in another state: its stable id, else a label
    (content-desc, then a non-input's text) that is neither a value nor a sentence."""
    from framework.crawler.classify import classify

    rid = (e.resource_id or "").strip()
    if rid and rid not in (e.text, e.content_desc) and not _data_value(rid):
        return ("id", rid)
    desc = (e.content_desc or "").strip()
    if desc and not _data_value(desc) and not _looks_verbose(desc):
        return ("a11y", desc)
    text = (e.text or "").strip()
    if text and not _data_value(text) and not _looks_verbose(text) and classify(e)[0] != "input":
        return ("text", text)
    return None


def _locator_values(screen: CrawlScreen) -> Set[Tuple[object, str]]:
    """Every locator (primary and fallbacks) of every element in a snapshot's raw tree — the
    screen beneath and other packages included: an identity must resolve on none of them."""
    values: Set[Tuple[object, str]] = set()
    for e in screen.elements:
        sel = selector_for(e, screen.elements, screen.platform)
        for s in [sel, *sel.fallbacks] if sel is not None else []:
            values.add((s.strategy, s.value))
    return values


def _candidates(state: _State, platform: str, foreign: Set[Tuple[object, str]]) -> Dict[Tuple[str, str], int]:
    """The elements of one state that could prove its screen is on display, keyed by
    :func:`_identity_key` and ranked by preference (3.6): the label that is the screen's title
    (0), the anchor root (1), any other static element (2), an id-bearing element showing a value
    — by its presence, never its text — last (3). An identity is the screen's own, unique in the
    state, not a generic error, assertable, and its locator resolves in no other group."""
    owned = list(state.owned)
    keyed = [(e, _identity_key(e)) for e in state.own]
    counts = Counter(key for _, key in keyed if key is not None)
    ranked: Dict[Tuple[str, str], int] = {}
    for e, key in keyed:
        if key is None or counts[key] > 1 or key in ranked:
            continue
        if is_generic_error(e.text) or is_generic_error(e.content_desc):
            continue
        sel = selector_for(e, owned, platform)
        if sel is None or sel.score < _ASSERTABLE_SCORE or (sel.strategy, sel.value) in foreign:
            continue
        label = (e.text or e.content_desc or "").strip()
        if state.title and label == state.title:
            ranked[key] = 0
        elif state.anchor is not None and key == ("id", state.anchor):
            ranked[key] = 1
        else:
            ranked[key] = 3 if _data_value(e.text) else 2
    return ranked


def _base(members: List[str], result: CrawlResult) -> str:
    """The member first entered by a tap from outside the group, else the first member."""
    inside = set(members)
    for t in result.transitions:
        if getattr(t, "kind", "tap") == "tap" and t.dst in inside and t.src not in inside and t.src in result.screens:
            return t.dst
    return members[0]


def _states_of(members: List[str], base: str, result: CrawlResult) -> List[StateRef]:
    """A group's states in the order a page is built from them: the base snapshot, the other
    members' snapshots in crawl order, then every member's extra states."""
    ordered = [base] + [fp for fp in members if fp != base]
    first: List[StateRef] = [(fp, 0) for fp in ordered]
    extra = [(fp, i) for fp in ordered for i in range(1, len(result.screens[fp].extra_states) + 1)]
    return first + extra


def analyze(result: CrawlResult, app_package: str, chrome: Optional[Chrome] = None) -> ScreenAnalysis:
    """Group the crawl's fingerprints into logical screens.

    Must-link pairs (:func:`_links`) are joined in a fixed order unless a cannot-link holds
    between the two components (:meth:`_Components.veto`). Then every group is checked: an
    unanchored one must share a core of ids, and every one must have an identity element common
    to all its states; a group failing either dissolves into one screen per state. Keeping the
    part of it that shares some identity would mean picking a part, and every pick (the first
    state entered, the first crawled) follows crawl order. Identity is read off each member's
    first snapshot. ``chrome`` defaults to the crawl's own (``to_codegen._chrome``), read with
    the screens after the entry in fingerprint order: it counts each run of variant states once,
    keyed by the first it meets, so in crawl order a permuted crawl could count other screens."""
    from framework.codegen.framework_model import _defect_screens

    order = list(result.screens)
    if chrome is None:
        canonical = replace(result, screens={fp: result.screens[fp] for fp in order[:1] + sorted(order[1:])})
        chrome = _chrome(canonical, app_package)
    index = {fp: i for i, fp in enumerate(order)}
    states = {fp: _state(screen, app_package, chrome) for fp, screen in result.screens.items()}
    toolkits = {fp: "webview" if screen.hybrid else "native" for fp, screen in result.screens.items()}
    report: List[str] = []

    def name(fp: str) -> str:
        label = states[fp].title or states[fp].anchor or ""
        return f"{label} [{fp[:8]}]" if label else f"[{fp[:8]}]"

    components = _Components(states, _defect_screens(result), toolkits, _row_taps(result, states))
    for rule, a, b, why in _links(result, states, chrome):
        if components.find(a) == components.find(b):
            continue
        veto = components.veto(a, b)
        if veto:
            report.append(f"kept apart {name(a)} and {name(b)}: {rule} {why}, but {veto}")
        else:
            components.join(a, b)
            report.append(f"joined {name(a)} and {name(b)}: {rule} {why}")

    clusters: Dict[str, List[str]] = {}
    for fp in order:
        clusters.setdefault(components.find(fp), []).append(fp)
    values = {fp: _locator_values(screen) for fp, screen in result.screens.items()}
    final: List[List[str]] = []
    for members in clusters.values():
        if len(members) == 1:
            final.append(members)
            continue
        if not components.anchors[components.find(members[0])]:
            core = frozenset.intersection(*(states[fp].shape for fp in members))
            smallest = min(len(states[fp].shape) for fp in members)
            if len(core) < _CORE_SHARE * smallest:
                report.append(
                    f"dissolved {name(members[0])} ({len(members)} states): they share {len(core)} ids, "
                    f"under half of the smallest state's {smallest}"
                )
                final.extend([fp] for fp in members)
                continue
        inside = set(members)
        foreign = set().union(*(values[fp] for fp in order if fp not in inside))
        ranked = {fp: _candidates(states[fp], result.screens[fp].platform, foreign) for fp in members}
        if set.intersection(*(set(ranked[fp]) for fp in members)):
            final.append(members)
            continue
        report.append(
            f"dissolved {name(members[0])} ({len(members)} states): "
            f"no element common to all of them proves the screen"
        )
        final.extend([fp] for fp in members)

    final.sort(key=lambda members: index[members[0]])
    groups: List[Group] = []
    group_of: Dict[str, int] = {}
    for members in final:
        members.sort(key=index.__getitem__)
        base = _base(members, result)
        anchors = {states[fp].anchor for fp in members} - {None}
        for fp in members:
            group_of[fp] = len(groups)
        groups.append(Group(members, base, next(iter(anchors), None), _states_of(members, base, result)))
        if len(members) > 1:
            report.append(
                f"screen {name(base)}: {len(members)} states {', '.join(fp[:8] for fp in members)} (base {base[:8]})"
            )
    return ScreenAnalysis(group_of=group_of, groups=groups, report=report)

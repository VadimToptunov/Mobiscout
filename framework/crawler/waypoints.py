"""
Waypoints — teach the crawler to get *past* gates so it can explore behind them.

Autonomous crawling stops at gates: a login form, an OTP/TOTP prompt, a
permission dialog, a biometric check. A waypoint is a small instruction —
"when you reach a screen like this, do that to pass" — so the crawl reaches the
screens behind the gate and the graph/inventory cover the whole app, not just
its front door.

    Waypoint(when={"text_contains": "sign in"}, action="fill",
             data={"fields": {"email": "test@example.com", "password": "Pw123!"},
                   "submit": "Sign in"})

Matching is by screen content; the action is performed through the crawler
driver (tap + type_text) and the fixtures (TOTP, biometric). Kept deliberately
small and device-free-testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from framework.crawler.app_crawler import CrawlElement, CrawlScreen, _id_words
from framework.crawler.form_values import _label_has_token


@dataclass
class Waypoint:
    """A gate-passing instruction. ``when`` matches a screen; ``action`` + ``data``
    say how to pass it."""

    when: Dict[str, Any]
    action: str  # fill | totp | grant | tap | biometric
    data: Dict[str, Any] = field(default_factory=dict)


def _haystack(element: CrawlElement) -> str:
    return f"{element.text} {element.content_desc} {element.resource_id}".lower()


def matches(waypoint: Waypoint, screen: CrawlScreen) -> bool:
    """Does this screen match the waypoint's ``when`` condition?

    Supported keys: ``text_contains`` (substring on any element), ``resource_id``
    (substring on any id), ``has_input`` (screen contains a text field),
    ``has_password`` (screen contains a masked field — a sign-in form, not a search box
    or a chat composer), ``input_hint`` (a text field named by one of these words — e.g.
    an OTP box: "otp", "code"; see :func:`_hinted_inputs`), ``input_hint_not`` (with
    ``input_hint``: words that disqualify the field — "zip", "promo")."""
    when = waypoint.when
    els = screen.elements
    if "text_contains" in when:
        needle = str(when["text_contains"]).lower()
        if not any(needle in _haystack(e) for e in els):
            return False
    if "resource_id" in when:
        rid = str(when["resource_id"]).lower()
        if not any(rid in (e.resource_id or "").lower() for e in els):
            return False
    if when.get("has_input"):
        if not any(_is_input(e) for e in els):
            return False
    if when.get("has_password"):
        if not any(_is_input(e) and (e.password or "password" in _haystack(e)) for e in els):
            return False
    if "input_hint" in when:
        if not _hinted_inputs(els, when["input_hint"], when.get("input_hint_not", ())):
            return False
    return True


def _words(element: CrawlElement) -> str:
    """The element's text, desc and id as words ("com.x:id/otp_code" -> "otp code")."""
    return f"{element.text}\n{element.content_desc}\n{_id_words(element.resource_id)}".lower()


def _hinted_inputs(els: List[CrawlElement], hints: Any, exclude: Any = ()) -> List[CrawlElement]:
    """The text fields named by one of ``hints`` and none of ``exclude``, as whole words of
    their text/desc/id: "code" names "otp_code" and "codeInput" but not "et_postcode", and
    an ``exclude`` of "zip"/"promo" rules out "zip_code"/"promo_code". A field with no name
    at all — a segmented digit box — takes its hint from the screen's own text ("Enter the
    code we sent"); ``exclude`` reads only the field's own name, so an "Example Bank" logo on
    the screen can't disqualify the box."""
    hints = [hints] if isinstance(hints, str) else list(hints)
    exclude = [exclude] if isinstance(exclude, str) else list(exclude)
    caption = "\n".join(_words(e) for e in els if not _is_input(e))
    found = []
    for e in (e for e in els if _is_input(e)):
        own = _words(e)
        named = own if own.strip() else caption
        if any(_label_has_token(h.lower(), named) for h in hints) and not any(
            _label_has_token(x.lower(), own) for x in exclude
        ):
            found.append(e)
    return found


def _is_input(element: CrawlElement) -> bool:
    cls = element.class_name.lower()
    return any(k in cls for k in ("edittext", "textfield", "securetextfield", "searchfield"))


def _find(els: List[CrawlElement], hint: str, exclude_ids: Optional[set] = None) -> Optional[CrawlElement]:
    """First element whose text/desc/id mentions ``hint`` (case-insensitive),
    skipping any element whose ``id()`` is in ``exclude_ids`` (already consumed)."""
    h = hint.lower()
    skip = exclude_ids or set()
    return next((e for e in els if id(e) not in skip and h in _haystack(e)), None)


# Negation phrases that flip an otherwise-affirmative label into its opposite.
# "Don't Allow" / "Disallow" both contain "allow", so a plain substring match on
# "allow" would tap the DENY button and grant nothing — the grant finder skips these.
# Multi-word phrases ("not now", "no thanks") so a bare "not"/"no" can't exclude a
# real button like "Allow notifications".
_NEGATIONS = ("don't", "dont", "do not", "disallow", "deny", "never", "not now", "no thanks", "reject")


def _find_affirmative(els: List[CrawlElement], hint: str) -> Optional[CrawlElement]:
    """Like :func:`_find`, but skips a negated match so a grant waypoint taps the
    button that actually grants ("Allow"), not the deny button ("Don't Allow")."""
    h = hint.lower()
    return next(
        # "Don’t allow" (typographic apostrophe, as iOS writes it) is still a negation.
        (e for e in els if h in (hay := _haystack(e).replace("\u2019", "'")) and not any(n in hay for n in _NEGATIONS)),
        None,
    )


def _tap(driver: Any, element: CrawlElement) -> None:
    x, y = element.center
    driver.tap(x, y)


def apply(waypoint: Waypoint, driver: Any, screen: CrawlScreen) -> bool:
    """Perform the waypoint's action on the current screen via the driver/fixtures.
    Returns True if it did something (the crawler should then re-read the screen)."""
    els = screen.elements
    action = waypoint.action
    data = waypoint.data

    if action == "fill":
        return _fill(driver, els, data)
    if action == "totp":
        return _totp(driver, els, data)
    if action == "grant":
        target = _find_affirmative(els, data.get("button", "allow"))
        if target is None:
            return False
        _tap(driver, target)
        return True
    if action == "tap":
        target = _find(els, data.get("target", ""))
        if target is None:
            return False
        _tap(driver, target)
        return True
    if action == "biometric":
        from framework.fixtures.biometric import pass_biometric

        pass_biometric(driver, platform=data.get("platform", "android"))
        return True
    return False


def _submit_button(els: List[CrawlElement], hint: str, filled: List[CrawlElement]) -> Optional[CrawlElement]:
    """The submit control for a form. A login gate often repeats the same label on
    the launching screen *and* inside the form ("Log in" on the welcome screen AND
    on the sign-in form); a plain first-match taps the welcome button and never
    submits. So prefer a match *below* the inputs we just filled — the form's own
    submit — else fall back to the lowest match on screen."""
    matches = [e for e in els if hint.lower() in _haystack(e)]
    if not matches:
        return None
    if filled:
        floor = max(e.bounds[3] for e in filled)  # bottom edge of the filled inputs
        below = [e for e in matches if e.bounds[1] >= floor]
        if below:
            return min(below, key=lambda e: e.bounds[1])  # topmost below = the form's own submit
    return max(matches, key=lambda e: e.bounds[1])  # lowest match on screen


def _fill(driver: Any, els: List[CrawlElement], data: Dict[str, Any]) -> bool:
    """Fill inputs by field hint, then tap the submit control."""
    fields: Dict[str, str] = data.get("fields", {})
    inputs = [e for e in els if _is_input(e)]
    used_ids: set = set()  # inputs already filled — never reuse (so two unmatched
    # fields land in two different inputs instead of both overwriting inputs[0]).
    did = False
    for hint, value in fields.items():
        target = _find(inputs, hint, used_ids)
        # No hint match -> the masked field for a password, else the next unused input
        # positionally — but never a masked one: a username must not land in the password box.
        secret = "pass" in hint.lower()
        if target is None:
            target = next((e for e in inputs if id(e) not in used_ids and e.password == secret), None)
        if target is None:
            target = next((e for e in inputs if id(e) not in used_ids and (secret or not e.password)), None)
        if target is None:
            continue
        used_ids.add(id(target))
        _tap(driver, target)
        if hasattr(driver, "type_text"):
            driver.type_text(value)
            did = True
    filled = [e for e in inputs if id(e) in used_ids]
    submit = _submit_button(els, data["submit"], filled) if data.get("submit") else None
    if submit is not None:
        # Dismiss the keyboard before tapping submit. The coordinates come from the element
        # list read BEFORE typing, so an IME covering the lower part of the screen means the
        # tap lands on the keyboard instead of the button — and this is the gate-passing
        # path, so the login/OTP never submits and everything behind it stays uncrawled.
        _hide_keyboard(driver)
        _tap(driver, submit)
        did = True
    return did


def _hide_keyboard(driver: Any) -> None:
    """Best-effort keyboard dismissal; a driver without it (or one that fails) is fine."""
    hide = getattr(driver, "hide_keyboard", None)
    if callable(hide):
        try:
            hide()
        except Exception:
            pass


def _totp(driver: Any, els: List[CrawlElement], data: Dict[str, Any]) -> bool:
    from framework.fixtures.totp import totp

    secret = data.get("secret")
    if not secret:
        return False  # a misconfigured TOTP waypoint must skip, not KeyError out of the crawl
    # Only a text field takes the code — a "Enter the OTP we sent" caption mentions it too.
    # A field named otherwise ("pin_view", "mfa_input") or not at all is still the one box
    # the gate matched, so fall back to the first one.
    inputs = [e for e in els if _is_input(e)]
    field_el = _find(inputs, data.get("field", "otp")) or _find(inputs, "code") or next(iter(inputs), None)
    if field_el is None or not hasattr(driver, "type_text"):
        return False
    _tap(driver, field_el)
    driver.type_text(totp(secret))
    submit = _find(els, data["submit"]) if data.get("submit") else None
    if submit is not None:
        _hide_keyboard(driver)  # same IME hazard as _fill: submit coords predate the typing
        _tap(driver, submit)
    return True


def apply_first_match(waypoints: List[Waypoint], driver: Any, screen: CrawlScreen) -> bool:
    """Apply the first waypoint that matches the screen; True if one fired."""
    for wp in waypoints or []:
        if matches(wp, screen):
            return bool(apply(wp, driver, screen))
    return False

"""
Built-in obstacle handlers — auto-pass the common no-input screens that block an
autonomous crawl, with no configuration.

Unlike waypoints (user-supplied gate instructions that need *data* — credentials,
an OTP secret), an obstacle is recognised structurally and handled with a safe,
fixed action:

  * **non-terminal** — dismiss it and carry on: an onboarding/tutorial carousel,
    a cookie/consent banner (declined privacy-first), a rate-us / "enable
    notifications" / promo nag. :func:`clear_obstacle` taps a safe control and
    returns its name so the caller re-reads the screen.
  * **terminal** — a dead-end to map but never poke: an update wall, a paywall, a
    CAPTCHA / anti-bot check. :func:`terminal_obstacle` names it so the crawler
    records the screen and backs out instead of tapping "Update"/"Subscribe"
    (which leaves the app or spends money) or looping on a challenge it must not
    solve.

Matching is pure and device-free (unit tested); only :func:`clear_obstacle`
touches the driver.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Optional

from framework.crawler.form_values import _label_has_token
from framework.crawler.models import CrawlElement, CrawlScreen

# --- blocking system dialogs (an ANR "isn't responding", a runtime permission, a system prompt):
# a button that keeps the app alive and lets the crawl go on.

# Labels safe to tap WITHOUT leaving the app, best first. "Close app" / "Don't allow" / "Deny"
# would kill or block it, so they're out.
SAFE_DIALOG_LABELS = ("wait", "allow", "while using", "only this time", "ok", "continue", "got it")
# ...but never a *negated* affirmative: "Don't allow"/"Disallow" contain "allow", and tapping them
# denies the permission or blocks the app. A safe-label match that also reads as one of these is
# skipped (the substring match alone can't tell them apart, which is exactly how the deny button
# used to get tapped).
UNSAFE_DIALOG_LABELS = ("don't", "dont", "do not", "disallow", "deny", "not now", "no thanks")


def dialog_button_rank(label: str) -> Optional[int]:
    """Where a blocking dialog's button stands in SAFE_DIALOG_LABELS (lower is better), or None
    when the crawl must not tap it. Whole-word match, not substring: a bare `in` fired "ok" on
    "Book"/"Cookies"/"Unlock" and "allow" on "Allowance". Typographic apostrophes ("Don’t allow",
    as iOS and most localised apps write it) read as the ASCII ones the unsafe list spells."""
    label = label.strip().lower().replace("\u2019", "'")
    ranks = [i for i, k in enumerate(SAFE_DIALOG_LABELS) if _label_has_token(k, label)]
    if not label or not ranks or any(_label_has_token(n, label) for n in UNSAFE_DIALOG_LABELS):
        return None
    return min(ranks)


def safe_dialog_button(labels: Iterable[str]) -> Optional[str]:
    """The button of a blocking dialog the crawl taps to go on — the best-ranked safe label, the
    shortest on a tie — or None when it may tap none of them."""
    ranked = [(rank, len(label), label) for label in labels if (rank := dialog_button_rank(label)) is not None]
    return min(ranked)[2] if ranked else None


# App Tracking Transparency's decline ("Ask App Not to Track"). Its other button, "Allow", is what
# the permission policy would pick, but tracking is consent, and the crawl declines consent
# (privacy-first, as for a cookie banner below).
_TRACKING_DECLINE = "not to track"


def system_alert_button(labels: Iterable[str]) -> Optional[str]:
    """The button of a system alert (SpringBoard's, which the page source does not show) the crawl
    taps to go on, by the policy it already applies on screen:

    * tracking consent is declined ("Ask App Not to Track"), as a consent banner is;
    * a permission is granted (safe_dialog_button): the crawl needs the app usable;
    * a prompt with nothing to grant ("Save Password?", "Sign in to Apple Account", a review
      prompt) is dismissed with its "Not Now" (_NAG_DISMISS), as an in-app nag is.

    None when none of its buttons is one of these: "Settings" leaves the app."""
    labels = [label.strip() for label in labels]
    lowered = [label.lower().replace("\u2019", "'") for label in labels]
    for label, low in zip(labels, lowered):
        if _TRACKING_DECLINE in low:
            return label
    grant = safe_dialog_button(labels)
    if grant is not None:
        return grant
    dismiss = [
        (len(label), label)
        for label, low in zip(labels, lowered)
        if any(_label_has_token(t, low) for t in _NAG_DISMISS)
    ]
    return min(dismiss)[1] if dismiss else None


# --- non-terminal obstacles: signal words on the screen + a safe control to tap.

# Cookie/consent banners. Decline is preferred (privacy-first); accept is the
# fallback only so the crawl isn't stuck behind a mandatory banner.
_CONSENT_WORDS = ("cookie", "consent", "gdpr", "we use cookies", "we value your privacy", "your privacy", "tracking")
_CONSENT_DECLINE = (
    "reject all",
    "reject",
    "decline",
    "only necessary",
    "necessary only",
    "essential only",
    "no thanks",
)
_CONSENT_ACCEPT = ("accept all", "accept", "agree", "allow all", "i agree", "got it")

# Onboarding / tutorial carousels. Fire only on an explicit skip-like control so
# we never tap "Next"/"Continue" on a legitimate flow. "done" is deliberately NOT a
# skip token: it is ambiguous (a form/date-picker/keyboard "Done"), so on a real
# content screen that merely mentions "welcome" ("Welcome back") it would tap Done
# and submit/dismiss the actual flow. The remaining tokens are unambiguous skips.
# No skip token is a signal word too: a screen that only says "get started" (Now in
# Android's feed: "Follow some things to get started.") is no onboarding by that alone.
_ONBOARD_WORDS = ("welcome", "tutorial", "walkthrough", "tour", "swipe", "onboarding", "take a tour")
_ONBOARD_SKIP = ("skip", "get started", "let's go", "lets go", "start now")

# Rate-us / promo / "enable notifications" nags — a dismiss control that keeps us
# in the app.
_NAG_WORDS = (
    "rate us",
    "rate this app",
    "rate app",
    "enjoying",
    "leave a review",
    "write a review",
    "special offer",
    "limited time",
    "enable notifications",
    "allow notifications",
    "turn on notifications",
)
_NAG_DISMISS = ("no thanks", "not now", "maybe later", "remind me later", "later", "no, thanks", "dismiss", "skip")

# --- terminal obstacles: dead-ends to record and back out of (never act on).

_CAPTCHA_WORDS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "i'm not a robot",
    "i am not a robot",
    "verify you are human",
    "are you a robot",
)
_UPDATE_WORDS = (
    "update required",
    "please update",
    "update to continue",
    "must update",
    "update the app",
    "unsupported version",
    "outdated version",
)
# A paywall leads with its offer: a line that starts with one of these, or with a price per period.
_PAYWALL_OFFERS = (
    "start free trial",
    "start your free trial",
    "free trial",
    "subscribe",
    "unlock premium",
    "go premium",
    "upgrade to premium",
    "restore purchase",
    "restore purchases",
)
_PAYWALL_OFFER_LINE = re.compile(r"^(?:" + "|".join(re.escape(o) for o in _PAYWALL_OFFERS) + r")\b")
_PRICE_PER_PERIOD = re.compile(
    r"^(?:[$€£¥₽]\s?\d[\d.,]*|\d[\d.,]*\s?(?:[$€£¥₽]|usd|eur|gbp))\s*(?:per|/|a)\s*(?:week|month|year|mo|yr)\b"
)
# Root / jailbreak / emulator / integrity blocks — a hard dead-end the crawl can't
# (and shouldn't) get past; record it and move on rather than loop.
_INTEGRITY_WORDS = (
    "rooted device",
    "device is rooted",
    "jailbroken",
    "jailbreak detected",
    "device is not secure",
    "emulator is not supported",
    "cannot run on an emulator",
    "not supported on this device",
    "integrity check failed",
    "security check failed",
    "device not supported",
)

# --- transient errors: a flaky backend, not a real destination — retry, don't map.

_ERROR_WORDS = (
    "no internet",
    "no connection",
    "check your connection",
    "network error",
    "connection lost",
    "something went wrong",
    "server error",
    "unable to load",
    "failed to load",
    "request timed out",
    "try again later",
    "an error occurred",
)
_RETRY_LABELS = ("retry", "try again", "reload", "refresh")


def _blob(screen: CrawlScreen) -> str:
    return " ".join(f"{e.text} {e.content_desc}" for e in screen.elements).lower()


def _takes_taps(screen: CrawlScreen, element: CrawlElement) -> bool:
    """Whether a tap on ``element`` reaches a control of the app: it is clickable itself, or it is
    the caption inside one — a clickable container that keeps the tap because it has an id of its
    own (a React Native touchable's testID, a LinearLayout button with an id), so the caption on
    its child TextView stays clickable="false" (see parse._labelled_descendant)."""
    node = element
    while not node.clickable:
        if not 0 <= node.parent < len(screen.elements):
            return False
        node = screen.elements[node.parent]  # a parent precedes its children: the walk ends
    return True


def _find(
    screen: CrawlScreen, needles: Iterable[str], blocked: Optional[Callable[[CrawlElement], bool]] = None
) -> Optional[CrawlElement]:
    """The on-screen control whose visible label matches a needle, preferring the
    shortest label — a control reads "Retry" / "Reject all" / "Skip", while the
    same word buried in a sentence ("...please try again.") is body text we must
    not tap. Shortest-match picks the button, not the prose. Only a label the app
    takes taps on is a candidate (see :func:`_takes_taps`): a sentence that holds the
    word and nothing shorter does is still prose (Now in Android's "Follow some things
    to get started." was tapped five times on every read). A control the crawler's
    blocklist forbids is never a candidate: "Pay later" contains the nag's "later"."""
    needles = tuple(needles)
    best: Optional[CrawlElement] = None
    best_len = 0
    for e in screen.elements:
        if not e.bounds or not _takes_taps(screen, e) or (blocked is not None and blocked(e)):
            continue
        label = (e.text or e.content_desc or "").strip().lower()
        if label and any(n in label for n in needles):
            if best is None or len(label) < best_len:
                best = e
                best_len = len(label)
    return best


def clear_obstacle(
    driver: Any, screen: CrawlScreen, blocked: Optional[Callable[[CrawlElement], bool]] = None
) -> Optional[str]:
    """Dismiss one non-terminal obstacle on this screen by tapping a safe control.
    Returns the handler name if it acted (the caller should re-read the screen),
    else None. Ordered most- to least-specific so a consent banner isn't mistaken
    for a generic nag. ``blocked`` is the crawler's tap guard; a control it rejects
    is never tapped, whatever the obstacle."""
    blob = _blob(screen)

    if any(w in blob for w in _CONSENT_WORDS):
        target = _find(screen, _CONSENT_DECLINE, blocked) or _find(screen, _CONSENT_ACCEPT, blocked)
        if target is not None:
            driver.tap(*target.center)
            return "consent"

    if any(w in blob for w in _ONBOARD_WORDS):
        target = _find(screen, _ONBOARD_SKIP, blocked)
        if target is not None:
            driver.tap(*target.center)
            return "onboarding"

    if any(w in blob for w in _NAG_WORDS):
        target = _find(screen, _NAG_DISMISS, blocked)
        if target is not None:
            driver.tap(*target.center)
            return "nag"

    return None


def terminal_obstacle(screen: CrawlScreen) -> Optional[str]:
    """Name a dead-end obstacle the crawler must record and back out of without
    acting on it — a CAPTCHA/anti-bot check (never solved, by policy), an update
    wall, a paywall (never purchased), or a root/emulator integrity block. None if
    the screen isn't one."""
    blob = _blob(screen)
    if any(w in blob for w in _CAPTCHA_WORDS):
        return "captcha"
    if any(w in blob for w in _INTEGRITY_WORDS):
        return "integrity_block"
    if any(w in blob for w in _UPDATE_WORDS):
        return "update_wall"
    if _paywall_signal(screen):
        return "paywall"
    return None


# A paywall states its offer in short lines that lead with it — its buttons ("Start free trial",
# "Subscribe"), its price ("$4.99 per month"), its title ("Go Premium"). The same words inside a
# line are content: a feed reader's article "Why I no longer subscribe to newsletters", "Cloud
# costs: $20 per month is the new normal", or a row that mentions "kWh per month".
_PAYWALL_LINE_MAX = 60


def _paywall_signal(screen: CrawlScreen) -> bool:
    """Whether a short line of ``screen`` leads with a paywall offer or a price per period, word
    for word ("subscribed" and "subscription" are not "subscribe")."""
    for e in screen.elements:
        for text in (e.text, e.content_desc):
            for line in (text or "").lower().splitlines():
                line = line.strip(" \t-—–•·:")
                if (
                    line
                    and len(line) <= _PAYWALL_LINE_MAX
                    and (_PAYWALL_OFFER_LINE.match(line) or _PRICE_PER_PERIOD.match(line))
                ):
                    return True
    return False


def error_retry(driver: Any, screen: CrawlScreen) -> Optional[str]:
    """If the screen is a transient error (a flaky/offline backend — not a real
    destination) and offers a retry control, tap it and return "retry" so the
    caller re-reads. Bounded by the caller's loop, so a persistently-broken backend
    settles into the error screen being mapped once rather than looping forever.
    Returns None when there's no error, or an error with no retry control (that
    screen is a genuine state worth recording)."""
    blob = _blob(screen)
    if not any(w in blob for w in _ERROR_WORDS):
        return None
    target = _find(screen, _RETRY_LABELS)
    if target is None:
        return None
    driver.tap(*target.center)
    return "retry"

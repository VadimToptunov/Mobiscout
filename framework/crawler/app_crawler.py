"""
Autonomous app crawler — the missing "explore" half of the pipeline.

Given a driver that can read the current UI tree, tap coordinates, and press
back, the crawler walks an app depth-first: it fingerprints each screen, taps
each interactive element it hasn't tried, records the resulting transitions, and
backtracks — building a screen/flow map that can feed the codegen IR.

It is deliberately decoupled from Appium via the CrawlerDriver protocol so the
whole loop is unit-testable with a fake driver and canned page sources; the
AppiumCrawlerDriver adapter wires it to a real device.

The crawler value types (CrawlerDriver, CrawlElement, CrawlScreen, CrawlResult)
now live in :mod:`framework.crawler.models` and the page-source parsing in
:mod:`framework.crawler.parse`; both are re-exported here so existing imports
(``from framework.crawler.app_crawler import ...``) keep working unchanged.
"""

from __future__ import annotations

import re
import time
from collections import Counter, deque
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Callable, Deque, Dict, Iterable, List, Optional, Tuple

from framework.crawler.errors import CrawlerDriverError, SystemAlertError
from framework.crawler.form_values import (
    _CONTEXT_FINANCIAL_LABELS,
    _FINANCIAL_LABELS,
    _MONEY_REPORT,
    _SUBMIT_LABELS,
    _invalid_value,
    _is_money_screen,
    _label_has_token,
    _sample_value,
)
from framework.crawler.models import (
    BUDGET_STOPS,
    CrawlElement,
    CrawlResult,
    CrawlerDriver,
    CrawlScreen,
    ExtraState,
    Finding,
    MAX_EXTRA_STATES,
    Transition,
    is_generic_error,
    outranks,
)
from framework.crawler.obstacles import clear_obstacle, dialog_button_rank, error_retry, terminal_obstacle
from framework.crawler.parse import parse_screen
from framework.utils.logger import get_logger

logger = get_logger(__name__)


if TYPE_CHECKING:
    from framework.crawler.waypoints import Waypoint

__all__ = [
    "CrawlerDriver",
    "CrawlElement",
    "CrawlScreen",
    "CrawlResult",
    "parse_screen",
    "DEFAULT_BLOCKLIST",
    "AppCrawler",
]

# Labels that end the session / leave the app. Tapping these never deepens a
# crawl — it just strands it on a login screen or another app — so they stay
# blocked even in sandbox mode.
SESSION_BLOCKLIST = (
    "logout",
    "log out",
    "sign out",
    "signout",
    # The same in the languages a crawl most often meets (word-boundary matched).
    "abmelden",
    "déconnexion",
    "se déconnecter",
    "cerrar sesión",
    "выйти",
)

# Labels of controls that change an app-wide setting the app keeps: its language, theme, region or
# the signed-in account. One tap re-labels or re-styles every screen after it (Wonderous's language
# switch turned the whole app Chinese, and the app stayed Chinese for the kit's tests), so they are
# blocked like a destructive action. Matched only in a short label (see _SETTING_LABEL_WORDS): a
# feed row "Dark mode is coming to Android" names no control of a setting.
APP_SETTING_BLOCKLIST = (
    "language",
    "locale",
    "theme",
    "dark mode",
    "light mode",
    "region",
    "switch account",
    "change account",
    "add account",
)
# The most words a control's label has when it names a setting rather than talks about one.
_SETTING_LABEL_WORDS = 4
# A language switch often shows nothing but the language it switches to ("简体中文", "English"):
# each language's own name for itself, matched as the whole label.
_LANGUAGE_NAMES = frozenset(
    (
        "english",
        "deutsch",
        "français",
        "español",
        "italiano",
        "português",
        "nederlands",
        "polski",
        "русский",
        "українська",
        "türkçe",
        "ελληνικά",
        "svenska",
        "norsk",
        "dansk",
        "suomi",
        "čeština",
        "magyar",
        "română",
        "العربية",
        "עברית",
        "हिन्दी",
        "ไทย",
        "tiếng việt",
        "bahasa indonesia",
        "中文",
        "简体中文",
        "繁體中文",
        "日本語",
        "한국어",
    )
)

# Labels for destructive or financial actions. Blocked by default so a crawl of a
# real app never deletes data or completes a payment/transfer — but a deliberately
# throwaway app (a sandbox/test build) can opt to let the crawler through these
# to reach the screens behind them (see AppCrawler(..., allow_destructive=True)).
# The financial verbs (pay/buy/transfer/send/confirm/…) are single-sourced in
# form_values._FINANCIAL_LABELS so the submit picker and this blocklist can't drift:
# a control that's a "submit" must also be gated here if it moves money.
DESTRUCTIVE_BLOCKLIST = (
    (
        "delete",
        "remove account",
        "close account",
        "deactivate",
        "deregister",
        "unsubscribe",
        "cancel subscription",
        "factory reset",
        "erase",
        "wipe",
        "uninstall",
        "löschen",
        "supprimer",
        "eliminar",
        "borrar",
        "удалить",
    )
    + _FINANCIAL_LABELS
    + APP_SETTING_BLOCKLIST
)

# Element labels containing any of these are never tapped by default — they are
# destructive or would leave the app / session.
DEFAULT_BLOCKLIST = SESSION_BLOCKLIST + DESTRUCTIVE_BLOCKLIST


def _stopped(result: CrawlResult, reason: str) -> bool:
    """Record why the crawl stopped (see CrawlResult.stop_reason). Among equals the first
    wins: every exit re-checks the budgets on its way out, and a step cap that ended the crawl
    stays the reason even though the loops it unwinds also see it. A cancel or a device error
    (each with its ended_early) replaces a budget (see ``outranks``). Returns False, so a
    budget check can ``return _stopped(...)``."""
    if outranks(reason, result.stop_reason):
        result.stop_reason = reason
    return False


def _id_words(resource_id: str) -> str:
    """A resource id / accessibility identifier as the words it spells, so the blocklist
    can read it: "com.app:id/btn_delete" -> "btn delete", "deleteAccountButton" ->
    "delete account button". Word-boundary matching can't see "delete" inside either raw form."""
    name = (resource_id or "").rsplit("/", 1)[-1]
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return re.sub(r"[_\-.]+", " ", name).strip()


def _control_name(element: CrawlElement) -> str:
    """How the "not reached" ledger and the crawl's notes name a control: what it shows, else its
    id as words. An iOS control is named as its page object and the graph name it
    (``framework_model._label``): by its accessibility label or identifier, never by its XCUI value
    (the selected tab's "1", the bell's badge "3")."""
    if element.class_name.startswith("XCUIElementType"):
        from framework.codegen.framework_model import _label  # lazy: framework_model <- to_codegen <- crawler

        return _label(element, "ios") or "an unlabelled control"
    return element.label.strip() or _id_words(element.resource_id) or "an unlabelled control"


def _last_restart(result: CrawlResult) -> str:
    """The crawl's last restart of the app so far (CrawlResult.restarts), or "" before any: a way
    back lost after it is put down to the restart, one lost before it is not."""
    return result.restarts[-1] if result.restarts else ""


def note_empty_screens(result: CrawlResult, app_package: str) -> None:
    """Put every screen the crawl could read nothing on in the "not reached" ledger: no
    control of the app to tap and no text of it to check. That is a WebView, Flutter or game
    canvas the tree does not see into, or a screen still loading when it was read — the kit
    then holds that screen and nothing behind it."""
    for fingerprint, screen in result.screens.items():
        own = [e for e in screen.elements if e.package in ("", app_package)]
        if not any(e.clickable or (e.text or "").strip() or (e.content_desc or "").strip() for e in own):
            result.note_gap("empty_screen", where=fingerprint)


def note_disabled_controls(result: CrawlResult, app_package: str, seen_enabled: Iterable[tuple] = ()) -> None:
    """Put every control of the app the crawl saw only disabled in the "not reached" ledger: a
    disabled control is never tapped (it does nothing), so unless filling or toggling its screen
    enabled it, what it leads to stays unexplored. iOS reports a disabled control as not
    clickable, so there its type says it is one.

    ``seen_enabled``: the (fingerprint, element key) of each control the crawl found enabled
    later on its screen — after typing an amount, say. Whatever then kept it from being tapped (a
    "Send" the blocklist stops) has its own line; "it stayed disabled" would be false."""
    from framework.crawler.parse import _IOS_INTERACTIVE  # the iOS types a user can tap

    enabled = {(t[0], AppCrawler._element_key(t[1])) for t in result.transitions} | set(seen_enabled)
    for fingerprint, screen in result.screens.items():
        for e in screen.elements:
            if e.enabled or e.package not in ("", app_package):
                continue
            if not (e.clickable or (screen.platform == "ios" and e.class_name in _IOS_INTERACTIVE)):
                continue
            if (fingerprint, AppCrawler._element_key(e)) not in enabled:
                result.note_gap("disabled", _control_name(e), fingerprint)


# Tap-order priority by semantic role (lower = tapped sooner). High-leverage
# controls first so a bounded crawl spends its budget on navigation and primary
# actions, not decoration. Toggles come after the rows: a switch, checkbox or radio
# changes something in place and rarely leads anywhere (a toggle a disabled control
# waits on still goes first, see _own_interactive). Inputs sit low — focusing them
# rarely navigates and _fill_inputs already types into them; images/plain text sit
# lowest (often no-op).
_ROLE_PRIORITY = {
    "button": 1,
    "link": 1,
    "list": 3,
    "generic": 3,
    "switch": 4,
    "checkbox": 4,
    "radio": 4,
    "input": 4,
    "image": 5,
    "text": 5,
}
_ROLE_PRIORITY_DEFAULT = 3
# The roles of a control that looks like it leads to another screen (see AppCrawler._leads_on).
_NAVIGATION_ROLES = ("button", "link", "generic")

# Beyond this many structurally-identical siblings (a list of rows), tapping more
# just re-opens the same detail template with different data — so cap the queue.
_SIBLING_CAP = 3


@dataclass
class _Gesture(CrawlElement):
    """A swipe the crawl queues and makes like a tap: the driver's ``scroll(direction)``, which
    reveals what lies that way ("right": a pager's next page; "down": below the fold). Its other
    fields are the anchor's — the pager, or the container whose scroll opened another screen —
    which the transition the gesture makes is recorded on (see :func:`_anchor`)."""

    direction: str = "right"

    @property
    def kind(self) -> str:
        """The transition kind it records (models.Transition): ``swipe`` for a pager's page turn
        (sideways), ``scroll`` for a scroll that opened another screen (up / down)."""
        return "swipe" if self.direction in ("right", "left") else "scroll"


def _gesture(anchor: CrawlElement, direction: str) -> _Gesture:
    """A gesture made on ``anchor`` toward ``direction``."""
    return _Gesture(**{f.name: getattr(anchor, f.name) for f in fields(CrawlElement)}, direction=direction)


def _anchor(element: CrawlElement) -> CrawlElement:
    """The element a transition is recorded on: a gesture's anchor, else the tapped control."""
    if not isinstance(element, _Gesture):
        return element
    return CrawlElement(**{f.name: getattr(element, f.name) for f in fields(CrawlElement)})


# The swipe that undoes one: a pager's next page is left by swiping back, a scroll by scrolling back.
_REVERSE = {"right": "left", "left": "right", "down": "up", "up": "down"}


@dataclass
class _Frame:
    """One screen on the depth-first stack: the untried elements to tap, the
    element identities already queued for it (so scrolling doesn't re-enqueue
    them), and how many times we've scrolled it to reveal more."""

    fingerprint: str
    todo: Deque["CrawlElement"]
    seen: set
    scrolls: int = 0
    # Whether this screen shows a money field — gates the ambiguous financial verbs when
    # the depth-first loop taps this frame's controls (see _blocked).
    money: bool = False
    # False once a return-to-parent (_go_back) failed to land back on this frame's screen:
    # the frame's queued element coordinates are then stale, so the loop re-checks the live
    # screen before tapping rather than hitting whatever pixels those coordinates now point at.
    synced: bool = True
    # The control tapped on the frame below to open this screen (None on the walk's root):
    # replaying these taps from the root is how the crawl gets back here (see _replay_to). A
    # _Gesture when a swipe opened it: the replay swipes, and the way back is the reverse swipe.
    via: Optional["CrawlElement"] = None
    # Whether the screen's pager (classify.pager) was queued for a swipe yet, and how many swipes
    # turned its page without leaving the screen (pages that share one layout; see _turn_page).
    paged: bool = False
    pages: int = 0


# One walk of a tab crawl (see AppCrawler._walk_sections): the tab that gets back to its section's
# root (None for a start screen no tab opens), that root screen, and the walk's depth-first stack.
_Walk = Tuple[Optional[CrawlElement], CrawlScreen, List[_Frame]]


class AppCrawler:
    """Depth-first autonomous crawler over an app's screens."""

    # How many times to scroll one screen looking for more content before moving
    # on. The loop already stops early the moment a scroll reveals nothing new, so
    # this only caps genuinely long lists — where each extra scroll costs a full
    # settle (the crawl's dominant cost), so we keep the cap tight.
    _MAX_SCROLLS = 4

    def __init__(
        self,
        driver: CrawlerDriver,
        app_package: str,
        max_steps: int = 100,
        max_depth: int = 20,
        blocklist: Optional[Tuple[str, ...]] = None,
        waypoints: Optional[List["Waypoint"]] = None,
        allow_destructive: bool = False,
        max_seconds: float = 0.0,
        max_novelty_gap: int = 25,
        should_stop: Optional[Callable[[], bool]] = None,
        relaunch_on_start: bool = False,
    ) -> None:
        self.driver = driver
        self.app_package = app_package
        # Start from a cold launch (the app stopped and started again, with the crawl's launch
        # args), through the driver's ``relaunch`` or ``restart_app``, before the first read: a
        # crawl begun on whatever screen the app was left on has another entry and other results
        # each run, and launch args only reach a fresh start. Also what lets the crawl get back
        # to its start screen later (see _back_to_root). Off for seed crawls, whose deeplinked
        # screen a restart would throw away.
        self.relaunch_on_start = relaunch_on_start
        self.max_steps = max_steps
        self.max_depth = max_depth
        # External stop request (the IDE's Cancel, via the daemon's kit/cancel). Polled at
        # the same loop boundaries as the budgets, so a cancel ends the crawl at the next
        # step and keeps the map gathered so far — like an expired budget, but flagged.
        self._should_stop = should_stop
        # Wall-clock budget (0 = disabled). A step-only budget can't bound a crawl
        # whose per-step device reads are slow (e.g. an Android hybrid screen whose
        # uiautomator dump crawls) — the deadline caps total run time regardless.
        self.max_seconds = max_seconds
        self._deadline = float("inf")
        # Plateau / novelty stop (0 = disabled). The crawl ends once it goes this
        # many steps without discovering a new screen template — coverage has
        # saturated, so it stops instead of re-treading known ground to the hard
        # step cap (an endless feed or deep search would otherwise wander to it). A
        # newly-seen screen re-anchors the counter.
        self.max_novelty_gap = max_novelty_gap
        self._screens_high = 0
        self._step_at_last_new = 0
        # The root frames of the crawl's walks: the start screen's, or each tab section's. While
        # one of them still holds a control that looks like it leads somewhere, the plateau does
        # not end the crawl: the walk leaves the branch that went stale for its root (see _dfs).
        self._root_frames: List["_Frame"] = []
        # By default block both session-enders and destructive/financial actions.
        # ``allow_destructive`` (for throwaway sandbox/test apps) keeps only the
        # session-enders blocked, so the crawl can tap Pay/Buy/Delete/Confirm and
        # reach the screens behind them. An explicit ``blocklist`` overrides both.
        # Context-gate the ambiguous financial verbs (send/confirm/exchange) only in the
        # default profile — an explicit blocklist is taken literally, and --allow-destructive
        # drops the financial tier entirely.
        self._context_gated = blocklist is None and not allow_destructive
        if blocklist is None:
            blocklist = SESSION_BLOCKLIST if allow_destructive else DEFAULT_BLOCKLIST
        self.blocklist = tuple(b.lower() for b in blocklist)
        # Gate-passing instructions (login, TOTP, biometric, permission dialogs)
        # applied on sight of a matching screen so the crawl goes deeper. Re-firing
        # is bounded per screen (not one-shot) so a gate re-appearing mid-crawl —
        # a session expiring and dropping us back on the login — is passed again,
        # while a gate the fill can't clear can't loop forever.
        self.waypoints = list(waypoints or [])
        self._waypointed: Dict[str, int] = {}
        # Form fingerprints already probed with invalid input — probe each once.
        self._neg_probed: set = set()
        # Flips once any gate is passed; screens recorded afterward are "behind auth"
        # and tagged in result.gated so codegen can prepend the auth steps.
        self._passed_gate = False
        self._plain_back = False  # whether the last _go_back got there with Back alone
        # Whether _recover re-launched the app since the crawl last read the screen it stands
        # on: a return to the entry reached that way is the crawler's restart (Back that left
        # the app, a control that crashed it), not a way back the user has.
        self._relaunched = False
        # The screen the last _go_back ended on ("" before any): with it _note_back tells Back
        # that stayed put from Back that went somewhere else.
        self._back_landed = ""
        # Whether the last _reanchor gave up because a keyboard covered the tab bar.
        self._bar_covered = False
        # Fingerprints of the root screens: the start screen (and the one behind its gate) and
        # every tab's section root. Back on a root leaves the app, so the crawl never presses
        # it there to return somewhere (see _back_leaves). _start_fps are the ones a cold
        # launch opens.
        self._start_fps: set = set()
        self._roots: set = set()
        # The waypoints that fired, in execution order (login -> OTP -> passcode),
        # deduped — codegen emits the auth prefix in this order.
        self._fired_waypoints: List["Waypoint"] = []
        # Element keys of the app's persistent bottom bar, learned from the entry screen
        # (see _learn_nav_bar). Empty until the first screen is read, and for apps with no
        # bar at all.
        self._nav_keys: set = set()
        # (screen, control) taps already made again after a session lock came up in their
        # place (see _record_tap): each gets one retry.
        self._relock_retried: set = set()
        # (screen, control) taps already made again because a system alert answered on the read
        # after them may have swallowed them (see _swallowed_by_alert): each gets one retry.
        self._alert_retried: set = set()
        # (screen, control) of each control the crawl queued to tap, so found enabled there (see
        # note_disabled_controls).
        self._seen_enabled: set = set()
        # Start screens a cold launch was made to stand on again and did not bring back, the app
        # settled on another screen of its own instead (it opens elsewhere now: a one-time
        # onboarding passed, a language it saved): another cold launch would end the same, so none
        # is made for them (see _back_to_root).
        self._launch_misses: set = set()
        # Whether a cold launch made to clear a lock screen brought the lock back: the crawl's
        # launch args do not open this app unlocked, so it is not tried again (see _clear_lock).
        self._lock_stays = False
        # Lock-like screens a restart was made to clear, with the index of that restart's note in
        # CrawlResult.restarts: a tap that opens the screen again corrects the note (see
        # _lock_was_a_screen).
        self._lock_restarts: Dict[str, int] = {}

    def _note_screen(self, result: CrawlResult, fingerprint: str) -> None:
        """Tag a just-recorded screen as behind-auth if a gate has been passed."""
        if self._passed_gate:
            result.gated.add(fingerprint)

    @staticmethod
    def _note_extra_state(result: CrawlResult, fingerprint: str, kind: str, snapshot: CrawlScreen) -> None:
        """Keep ``snapshot`` as another state of the recorded screen ``fingerprint``, unless
        the screen isn't recorded, already holds MAX_EXTRA_STATES, or has this exact snapshot."""
        screen = result.screens.get(fingerprint)
        if screen is None or len(screen.extra_states) >= MAX_EXTRA_STATES:
            return
        if snapshot.elements == screen.elements or any(s.elements == snapshot.elements for s in screen.extra_states):
            return
        screen.extra_states.append(ExtraState(kind, snapshot.elements))

    # A gate screen's fill may leave the crawl on that same gate (or, through a chain of gates,
    # bring it back there) this many times before the gate is given up — enough for a slow fill,
    # not enough for one that never clears it to loop. A fill that gets past the gate does not
    # count: a session that re-locks every 90 s (ChaosBank's idle timeout) is passed as often as
    # it locks, not three times a crawl.
    _MAX_WAYPOINT_FIRES = 3
    # One gate-passing pass chains through at most this many *sequential* gates (a
    # login that reveals an OTP that reveals a passcode) before handing back to
    # normal exploration.
    _MAX_GATE_CHAIN = 6

    def _pass_gates(self, screen: CrawlScreen) -> bool:
        """Apply matching waypoints, chaining through a *sequence* of gates — a login
        that reveals an OTP that reveals a passcode — until none matches or the screen
        stops moving. True if any fired (the caller should re-read the screen).

        Chaining matters: without it, passing the login hands the revealed OTP screen
        straight to normal exploration, which types a sample value into it — and an
        auto-submitting OTP field then submits a wrong code. Passing each gate in turn
        with its own waypoint keeps that from happening. Fills that leave the crawl on the
        same gate, or bring it back to a gate the chain already filled, stay bounded per screen,
        so a gate a fill can't clear never loops."""
        if not self.waypoints:
            return False
        from framework.crawler.waypoints import apply, matches

        current = screen
        fired_any = False
        filled: set = set()  # gates this chain has filled
        for _ in range(self._MAX_GATE_CHAIN):
            if self._waypointed.get(current.fingerprint, 0) >= self._MAX_WAYPOINT_FIRES:
                break
            # First matching waypoint (specificity order), applied — but recorded in
            # *fire* order for codegen, so the generated auth prefix runs login ->
            # OTP -> passcode, not the config's specificity order.
            fired = next((wp for wp in self.waypoints if matches(wp, current)), None)
            if fired is None or not apply(fired, self.driver, current):
                break
            if fired not in self._fired_waypoints:
                self._fired_waypoints.append(fired)
            fired_any = True
            self._passed_gate = True  # everything recorded from here on is behind auth
            filled.add(current.fingerprint)
            nxt = self._read_content_screen()
            if not nxt.fingerprint or nxt.fingerprint in filled:
                # This gate didn't move us on, or the chain came back to a gate it already
                # filled (a wrong or expired OTP that returns to the login): that gate was not
                # cleared — count it and stop (a retry is covered by re-fire).
                stuck = nxt.fingerprint or current.fingerprint
                self._waypointed[stuck] = self._waypointed.get(stuck, 0) + 1
                break
            current = nxt
        return fired_any

    # Words a lock screen shows in a text, a description or an id ("Enter passcode", "Unlock",
    # auth.passcodeField).
    _LOCK_WORDS = ("passcode", "unlock", "locked", "pin code", "enter pin")
    # Words of a control that opens a code form of the app's own on purpose ("Change passcode",
    # "Set up PIN", "App lock", "Unlock Pro"): the screen it opens is where it leads, not a re-lock.
    _LOCK_CONTROL_WORDS = _LOCK_WORDS + ("pin", "lock")

    def _lock_screen(self, screen: CrawlScreen) -> bool:
        """Whether ``screen`` reads as the app's lock: a field to type the code into and a lock word.
        The start screen never is one here: an app that opens on its lock has it as its entry gate."""
        if not screen.fingerprint or screen.fingerprint in self._start_fps:
            return False
        words = "\n".join(
            f"{e.text}\n{e.content_desc}\n{_id_words(e.resource_id)}" for e in screen.elements if self._own(e)
        ).lower()
        return any(_label_has_token(w, words) for w in self._LOCK_WORDS) and self._has_input(screen)

    def _opens_lock_form(self, control: CrawlElement) -> bool:
        """Whether ``control`` says it opens a code form (see ``_LOCK_CONTROL_WORDS``)."""
        words = f"{control.label}\n{_id_words(control.resource_id)}".lower()
        return any(_label_has_token(w, words) for w in self._LOCK_CONTROL_WORDS)

    def _clear_lock(self, result: CrawlResult, screen: CrawlScreen, tapped: Optional[CrawlElement] = None) -> bool:
        """Get past a lock that came up on its own in the middle of the crawl (ChaosBank re-locks 90 s
        after it was unlocked) when no waypoint passes it: by a cold launch with the crawl's launch
        args, which opened the app unlocked at the start. True when the app came back past the lock;
        the crawl then stands on the start screen, and the restart is in ``result.restarts``.

        Nothing caused such a lock but a timer, so it is never where the last tap leads (see
        :meth:`_record_tap`), and its field is never typed into with a guessed code. A lock the
        restart brings back (the launch args do not unlock this app) is left to the crawl's usual
        handling from then on.

        A code form a control opens on purpose is no such lock: one ``tapped`` names (see
        :meth:`_opens_lock_form`), or one a tap was already recorded to lead to (Settings > Change
        passcode, when the crawl stands there again)."""
        if self._lock_stays or not self.relaunch_on_start or not self._lock_screen(screen):
            return False
        if tapped is not None and self._opens_lock_form(tapped):
            return False
        if any(t.kind == "tap" and t.dst == screen.fingerprint for t in result.transitions):
            return False
        from framework.crawler.waypoints import matches

        if any(matches(wp, screen) for wp in self.waypoints):
            return False  # _pass_gates passes it
        launched = self._cold_launch()
        if launched is None:
            return False
        result.steps += 1
        self._lock_restarts[screen.fingerprint] = len(result.restarts)
        result.restarts.append(
            f"restarted the app at step {result.steps}: a screen that reads as its lock (a code field and a "
            "lock word) came up in the middle of the crawl"
        )
        self._lock_stays = not launched or self._lock_screen(self._read_launched_screen())
        return not self._lock_stays

    def _lock_was_a_screen(self, result: CrawlResult, element: CrawlElement, fingerprint: str) -> None:
        """The tap of ``element`` made again after a restart cleared the lock-like screen
        ``fingerprint`` (see :meth:`_clear_lock`) opened it again: it is where the control leads,
        not a lock that came up on its own. The restart's note says so instead."""
        index = self._lock_restarts.pop(fingerprint, None)
        if index is None:
            return
        step = result.restarts[index].split(":", 1)[0]
        name = _control_name(element)
        result.restarts[index] = (
            f"{step}: a screen that reads as a lock came up in place of where {name} leads, but {name} "
            "opened it again after the restart: it is that control's screen, not a lock that came up on its own"
        )

    def _blocked(self, element: CrawlElement, money_context: bool = False) -> bool:
        """Whether this control must not be tapped. Matches blocklist tokens on WORD
        BOUNDARIES (so "send" never fires on "resend"/"sender", "pay" not on "PayPal") and,
        in the default profile, treats the ambiguous financial verbs (send/confirm/exchange)
        as blocked only when ``money_context`` — the screen shows a money field. So an OTP
        "Send code" or a chat "Send" is still crawled, while "Send" on a transfer form is not.
        """
        return self._block_token(element, money_context) is not None

    def _block_token(self, element: CrawlElement, money_context: bool = False) -> Optional[str]:
        """The blocklist token that keeps this control from being tapped, or None (see
        :meth:`_blocked`)."""
        # Every name the control shows (text and content-desc can differ: "Edit" / "Delete").
        # The id is read only when it shows none — an icon button ("btn_delete",
        # "deleteAccountButton"); a labelled control's id names its flow, not its action
        # ("Cancel" with id btn_cancel_transfer is the safe way off a transfer sheet).
        names = [n for n in (element.text, element.content_desc) if n and n.strip()] or [
            _id_words(element.resource_id) or element.label
        ]
        haystack = "\n".join(n.strip().lower() for n in names)
        # A row reporting money that already moved ("Transfer received, €85.00 from Mia") is read
        # without that report: what is left of it is what a tap would do.
        deeds = _MONEY_REPORT.sub(" ", haystack)
        short = any(len(n.split()) <= _SETTING_LABEL_WORDS for n in names)
        for b in self.blocklist:
            if b in APP_SETTING_BLOCKLIST and not short:
                continue  # a sentence that mentions a setting is no control of it
            if not _label_has_token(b, deeds if b in _FINANCIAL_LABELS else haystack):
                continue
            if self._context_gated and not money_context and b in _CONTEXT_FINANCIAL_LABELS:
                continue  # ambiguous verb, no money field on this screen → not blocked
            return b
        if "language" in self.blocklist and any(n.strip().lower() in _LANGUAGE_NAMES for n in names):
            return "language"  # a language switch labelled with the language it switches to
        return None

    def _note_blocked(self, result: CrawlResult, element: CrawlElement, where: str, money_context: bool) -> bool:
        """Whether ``element`` is blocked; a blocked control goes in the "not reached" ledger
        with why (it may move money, delete data, change an app-wide setting the app keeps, or is
        on the caller's blocklist). A session-ender (Log out) is left out: leaving the session
        reaches no screen of the app."""
        token = self._block_token(element, money_context)
        if token is None:
            return False
        if token in _FINANCIAL_LABELS:
            reason = "moves_money"
        elif token in APP_SETTING_BLOCKLIST:
            reason = "app_setting"
        elif token in DESTRUCTIVE_BLOCKLIST:
            reason = "destructive"
        elif token in SESSION_BLOCKLIST:
            return True
        else:
            reason = "blocklisted"
        result.note_gap(reason, _control_name(element), where)
        return True

    def _may_act(self, result: CrawlResult, element: CrawlElement, where: str, money_context: bool) -> bool:
        """Whether the crawl may tap ``element``, taken from the queue of screen ``where``: it is the
        app's and not blocked (a blocked one goes in the ledger, see :meth:`_note_blocked`). A
        control queued enabled is noted as found enabled there (see note_disabled_controls)."""
        if element.enabled and not isinstance(element, _Gesture):
            self._seen_enabled.add((where, self._element_key(element)))
        return self._own(element) and not self._note_blocked(result, element, where, money_context)

    def _money_screen(self, screen: CrawlScreen) -> bool:
        """Does this screen involve money (a currency symbol / amount field)? Gates the
        ambiguous financial verbs for :meth:`_blocked`."""
        return _is_money_screen(e for e in screen.elements if self._own(e))

    def _own(self, element: CrawlElement) -> bool:
        """Does this element belong to the app under test? System bars, dialogs
        and (after any drift) the launcher have a different package, so we never
        tap them — that is what caused random apps to launch."""
        return element.package in ("", self.app_package)

    def _read_the_app(self, screen: CrawlScreen) -> bool:
        """Did the device hand back the app's screen? Every screen of the app carries at least
        its own window's root. A dump with no element of the app — a null root, an empty tree,
        or only the status bar and other system UI while the app is in front — is the device
        failing to read the app (it stalled or timed out), not a screen of the app. A screen
        of the app with nothing on it to tap or read is still a screen (see note_empty_screens).

        A system gate a configured waypoint matches is an answer too: Android's BiometricPrompt
        is a SystemUI window over the app's still-resumed activity, so its dump holds only
        com.android.systemui nodes — and _pass_gates must still see it to pass the gate."""
        if any(self._own(e) for e in screen.elements):
            return True
        from framework.crawler.waypoints import matches

        return bool(screen.elements) and any(matches(wp, screen) for wp in self.waypoints)

    def _on_app(self) -> bool:
        return self.driver.current_package() == self.app_package

    def _alerts_answered(self) -> int:
        """How many system alerts the driver has answered so far (IOSCrawlerDriver answers the ones
        its page source cannot show); 0 for a driver that answers none."""
        return int(getattr(self.driver, "alerts_answered", 0))

    def _swallowed_by_alert(self, alerts_before: int, before_fp: str, after: CrawlScreen) -> bool:
        """Whether a tap made with ``alerts_before`` alerts answered, on ``before_fp``, may have
        landed on a system alert instead of the app. The alert came up after the read the tap was
        planned on (a permission asked for a beat after launch, or after a fetch) and was answered
        on the read after it; when that read still shows ``before_fp``, the tap went nowhere
        because of the alert, not because the control leads nowhere."""
        return self._alerts_answered() != alerts_before and after.fingerprint == before_fp

    # What the system shows when an app crashes, and the home screens a crash drops you on.
    # A tap that opens the browser or a share sheet leaves the app too — but lands in
    # another app, not on the home screen, so it is a hand-off, not a defect.
    _CRASH_TEXTS = ("keeps stopping", "has stopped", "unfortunately")
    _HOME_SCREENS = ("launcher", "com.apple.springboard")

    def _crash_evidence(self) -> Optional[str]:
        """Why leaving the app looks like a crash, or None when it looks like a hand-off."""
        try:
            source = self.driver.page_source().lower()
            package = (self.driver.current_package() or "").lower()
        except Exception:
            return None
        for text in self._CRASH_TEXTS:
            if text in source:
                return f"the system reported the app '{text}'"
        if any(home in package for home in self._HOME_SCREENS):
            return f"the app closed to the home screen ({package})"
        return None

    # Foreground packages that are the system asking something over the app (a permission prompt),
    # not another app a control handed the user to.
    _SYSTEM_PROMPTS = ("permissioncontroller", "com.android.systemui")

    def _note_left_app(self, result: CrawlResult, element: CrawlElement, where: str) -> None:
        """Record why tapping ``element`` on screen ``where`` left the app: a crash is a defect (the
        kit gets a test that reproduces it); another app it opened (a browser, a mail app) is a
        hand-off, in the "not reached" ledger — the kit has no test of what it hands over. The
        system asking something over the app is neither."""
        crash = self._crash_evidence()
        if crash:
            result.findings.append(Finding("crash", where, _anchor(element), evidence=crash))
            return
        package = (self.driver.current_package() or "").lower()
        if package and not any(p in package for p in self._SYSTEM_PROMPTS):
            result.note_gap("external_app", _control_name(element), where)

    def _handed_off(self, result: CrawlResult, element: CrawlElement, where: str, tapped_at: float) -> bool:
        """Whether tapping ``element`` on screen ``where`` (at ``tapped_at``) opened another app a
        beat after the tap. The read right after the tap still shows the app — the screen the tap
        was made on, or the one under a dialog the tap closed (Now in Android's Feedback closes
        Settings onto Saved, then Chrome comes up) — and recorded as such, a hand-off reads as an
        in-app transition. So the foreground is looked at again once the driver's
        ``handoff_wait`` has passed since the tap (how long another app may take to come to the
        front; none for a driver that does not say). A hand-off is noted (see
        :meth:`_note_left_app`) and the crawl returns to the app."""
        wait = float(getattr(self.driver, "handoff_wait", 0.0)) - (time.monotonic() - tapped_at)
        if wait > 0:
            time.sleep(wait)
        if self._on_app():
            return False
        self._note_left_app(result, element, where)
        self._recover()
        return True

    def _note_no_screen(self, result: CrawlResult, element: CrawlElement, frame: "_Frame") -> None:
        """The read after tapping ``element`` on ``frame``'s screen held nothing of the app. When
        another app is in front by then (a warm browser the tap opened, up between the foreground
        check after the tap and the read), that is a hand-off (see :meth:`_note_left_app`): the
        crawl goes back to the app. Else the device returned nothing of the app for the screen the
        tap opened (it stalled: a null root, a timeout, only system UI): no screen, no transition,
        and nothing on it or behind it was explored."""
        if self._on_app():
            result.note_gap("unreadable_screen", _control_name(element), frame.fingerprint)
            return
        self._note_left_app(result, element, frame.fingerprint)
        self._recover()
        frame.synced = self._current_fp() == frame.fingerprint

    def _new_error(self, before: Optional[CrawlScreen], after: CrawlScreen) -> Optional[str]:
        """The generic error text ``after`` shows that ``before`` did not, or None."""

        def errors(screen: Optional[CrawlScreen]) -> List[str]:
            if screen is None:
                return []
            texts = [f"{e.text} {e.content_desc}".strip() for e in screen.elements]
            return [t for t in texts if is_generic_error(t)]

        fresh = [t for t in errors(after) if t not in errors(before)]
        return fresh[0] if fresh else None

    def _clear_blocking_dialog(self) -> bool:
        """A capricious device throws blocking dialogs over the app — an ANR, a
        permission request, a system prompt — with no content of the app's own.
        Tap a benign button that keeps the app alive so the crawl can carry on.
        Returns whether it dismissed something."""
        try:
            screen = parse_screen(self.driver.page_source())
        except Exception:
            return False
        safe: List[Tuple[bool, int, int, CrawlElement]] = []
        for element in screen.elements:
            # The crawl's dialog policy (obstacles.SAFE_DIALOG_LABELS): None for "Don't allow" /
            # "Deny", which match "allow" but must not be tapped, and for an ordinary control.
            label = (element.text or element.content_desc or "").strip()
            rank = dialog_button_rank(label)
            if rank is None or not element.bounds:
                continue
            safe.append((not element.clickable, rank, len(label), element))
        if not safe:
            return False
        # The dialog's button, not its message: "Allow Example to send you notifications?"
        # contains "allow" too. A clickable control beats static text, then the label's place
        # in SAFE_DIALOG_LABELS ("While using the app" over "Only this time", whose one-time
        # grant comes back after every relaunch), then the shortest label.
        safe.sort(key=lambda t: t[:3])
        self.driver.tap(*safe[0][3].center)
        return True

    # How many stacked non-terminal obstacles (onboarding page, then a consent
    # banner, then a rate-us nag) to clear before treating a screen as content.
    _MAX_OBSTACLES = 5

    def _read_content_screen(self, tries: int = 4) -> CrawlScreen:
        """Read the current screen, retrying through a blank / still-loading launch
        — a slow cold start on a busy device yields an empty first dump. Uses the
        driver's refresh() (wait + re-read) when available. Then auto-clears any
        built-in obstacles (onboarding / consent / nag) sitting over the content."""
        screen = parse_screen(self.driver.page_source())
        refresh = getattr(self.driver, "refresh", None)
        attempts = 0
        while not self._read_the_app(screen) and attempts < tries and callable(refresh):
            attempts += 1
            try:
                screen = parse_screen(refresh())
            except Exception:
                break
        return self._clear_obstacles(screen)

    def _clear_obstacles(self, screen: CrawlScreen) -> CrawlScreen:
        """``screen`` with the built-in obstacles over the content cleared (see
        :meth:`_read_content_screen`): the screen the crawl then stands on."""
        # Dismiss stacked no-input obstacles and retry transient errors (a flaky
        # backend), re-reading after each, so the screen the crawler fingerprints
        # and explores is the real content behind them — not an onboarding page or
        # a "no connection / try again" error. The bounded loop means a persistent
        # error is mapped once instead of retried forever.
        for _ in range(self._MAX_OBSTACLES):
            try:
                money = self._money_screen(screen)
                blocked = lambda e, m=money: self._blocked(e, money_context=m)  # noqa: E731
                if clear_obstacle(self.driver, screen, blocked) is None and error_retry(self.driver, screen) is None:
                    break
                screen = parse_screen(self.driver.page_source())
            except Exception:
                break
        return screen

    # How long a launched app may take to show its first screen before the crawl takes what it
    # reads as the app's answer. Live gates: Wonderous served ~47 s of empty page sources after a
    # cold launch; AntennaPod's MainActivity was displayed 53 s after its launch on a busy emulator;
    # Now in Android showed its "Loading for you…" wheel for ~45 s.
    _READY_SECONDS = 60.0
    # What a loading indicator of the app says, in its text, description or id ("loadingWheel").
    _LOADING_WORDS = ("loading", "please wait")
    # How many system dialogs over a still-starting app (an ANR, a permission prompt) are answered.
    _LAUNCH_DIALOGS = 3

    def _shows_content(self, screen: CrawlScreen) -> bool:
        """Whether ``screen`` shows the app: a control of the app to tap, or a text of it to read.
        An app still starting reads as nothing (an empty tree) or as its bare window (one empty
        FrameLayout) — which :meth:`_read_the_app` takes for the app, since it is the app's. A system
        gate a waypoint passes counts too (see :meth:`_read_the_app`)."""
        own = (e for e in screen.elements if self._own(e))
        if any(e.clickable or e.text.strip() or e.content_desc.strip() for e in own):
            return True
        from framework.crawler.waypoints import matches

        return bool(screen.elements) and any(matches(wp, screen) for wp in self.waypoints)

    def _loading(self, screen: CrawlScreen) -> bool:
        """Whether ``screen`` shows a loading indicator of the app's (Now in Android's cold start:
        a ``loadingWheel`` described "Loading for you…")."""
        for e in screen.elements:
            words = f"{e.text}\n{e.content_desc}\n{_id_words(e.resource_id)}".lower()
            if self._own(e) and any(_label_has_token(w, words) for w in self._LOADING_WORDS):
                return True
        return False

    def _await_ready(self) -> CrawlScreen:
        """Read the screen a launch opened once the app is ready: it shows content (see
        :meth:`_shows_content`) and no loading indicator. Re-read with the driver's ``refresh`` for
        up to ``_READY_SECONDS`` (never past the crawl's deadline): how long a cold start takes is a
        matter of time, not of a number of reads. A system dialog with nothing of the app under it
        (an ANR, a permission prompt) is answered on the way. When the time runs out, the last read
        is returned: the caller decides what an app that never got ready means."""
        screen = parse_screen(self.driver.page_source())
        refresh = getattr(self.driver, "refresh", None)
        deadline = min(time.monotonic() + self._READY_SECONDS, self._deadline)
        dialogs = 0
        while callable(refresh) and not (self._shows_content(screen) and not self._loading(screen)):
            if time.monotonic() >= deadline:
                break
            foreign = screen.elements and not any(self._own(e) for e in screen.elements)
            if foreign and dialogs < self._LAUNCH_DIALOGS and self._clear_blocking_dialog():
                dialogs += 1
            try:
                screen = parse_screen(refresh())
            except Exception:
                break
        return screen

    def _read_launched_screen(self) -> CrawlScreen:
        """:meth:`_read_content_screen` for the screen a (cold) launch opened: the app is waited
        for (see :meth:`_await_ready`) before its obstacles are cleared."""
        return self._clear_obstacles(self._await_ready())

    def _recover(self, tries: int = 3) -> bool:
        """Get back onto the app under test after drift — clear any blocking system
        dialog (ANR/permission) that Back can't, else press Back. If the app has
        drifted away entirely (backgrounded, a foreign app took over), re-launch it
        to the foreground as a last resort. Capricious devices make this the
        difference between a real crawl and an empty one.

        On the home screen (the app was closed) Back does nothing, so the app is launched
        straight away."""
        for _ in range(tries):
            package = (self.driver.current_package() or "").lower()
            if package == self.app_package.lower():
                return True
            if any(home in package for home in self._HOME_SCREENS):
                break
            if not self._clear_blocking_dialog():
                self.driver.back()
        if not self._on_app():
            launch = getattr(self.driver, "launch", None)
            if callable(launch):
                self._relaunched = True
                try:
                    launch(self.app_package)
                except Exception:
                    pass
        return self._on_app()

    # Labels on controls that close a modal sheet when Back (an edge-swipe) won't.
    _DISMISS_LABELS = ("close", "cancel", "done", "dismiss", "×", "x", "✕")

    def _current_fp(self) -> str:
        return parse_screen(self.driver.page_source()).fingerprint

    def _go_back(self, parent_fp: str) -> bool:
        """Return to ``parent_fp``. Back pops a navigation push, but on iOS it is
        an edge-swipe that does *not* dismiss a modal sheet — so if we're still not
        on the parent we tap a Close/Cancel/Done control, then fall back to a
        swipe-down. Without this the crawl gets stranded on the first sheet it opens
        and every later tap lands on the wrong screen.

        Returns whether we actually ended up back on ``parent_fp`` — the caller marks
        the frame unsynced on False so it won't tap that frame's stale coordinates.

        Back that closed the app gets nothing more: the screen the relaunch opened is not the
        modal, and its own Close/Cancel/Done (an onboarding "Done") is not a way back."""
        self.driver.back()
        left_app = not self._on_app()
        self._recover()
        self._plain_back = False
        if not parent_fp:
            return True
        self._back_landed = self._current_fp()
        if self._back_landed == parent_fp:
            self._plain_back = True
            return True
        if left_app:
            return False
        # Still off the parent — likely a modal. Try an explicit dismissal control: an exact
        # "Close"/"Cancel"/"Done" first, a label merely containing close/cancel only after,
        # and never a blocked one — "Close account and delete all data" contains "close" — nor
        # a disabled one: an onboarding's "Done" before a topic is picked does nothing.
        screen = parse_screen(self.driver.page_source())
        money = self._money_screen(screen)
        candidates = [
            e
            for e in screen.interactive()
            if self._own(e)
            and e.enabled
            and not self._blocked(e, money_context=money)
            and (
                (label := e.label.strip().lower()) in self._DISMISS_LABELS
                or _label_has_token("close", label)
                or _label_has_token("cancel", label)
            )
        ]
        candidates.sort(key=lambda e: e.label.strip().lower() not in self._DISMISS_LABELS)
        if candidates:
            self.driver.tap(*candidates[0].center)
            self._recover()
            self._back_landed = self._current_fp()
            if self._back_landed == parent_fp:
                return True
        # Last resort: a downward swipe, the near-universal "dismiss sheet" gesture.
        self._scroll("up")
        self._recover()
        self._back_landed = self._current_fp()
        return self._back_landed == parent_fp

    def _note_back(self, result: CrawlResult, child_fp: str, parent_fp: str, returned: bool) -> None:
        """Record how the crawl got from ``child_fp`` back to ``parent_fp``: a plain Back in
        ``back_returns`` (observed behaviour a test can pin), a modal dismissed by its Close
        button or a swipe in ``returns_by_dismiss`` (a way back, not a Back test). Nothing
        when the crawl only got there by re-launching the app: Back that left the app, or a
        Cancel that crashed it, is no way back — that, or Back that left the crawl on the child
        itself, goes in ``back_failed``. Back that went to some other screen is neither."""
        if not parent_fp or child_fp == parent_fp:
            return
        if not returned or self._relaunched:
            if (self._relaunched or self._back_landed == child_fp) and child_fp not in result.back_failed:
                result.back_failed.append(child_fp)
            return
        pair = (child_fp, parent_fp)
        returns = result.back_returns if self._plain_back else result.returns_by_dismiss
        if pair not in returns:
            returns.append(pair)

    @staticmethod
    def _screen_bottom(screen: CrawlScreen) -> int:
        """Lowest pixel any element reaches — a proxy for screen height (the tree
        carries no viewport size), used to spot the bottom navigation strip."""
        return max((e.bounds[3] for e in screen.elements if e.bounds), default=0)

    def _in_bottom_strip(self, element: CrawlElement, bottom: int) -> bool:
        """Whether the element's vertical center sits in the bottom 15% of the
        screen — the band where a tab bar / bottom navigation lives."""
        return bool(element.bounds) and (element.bounds[1] + element.bounds[3]) / 2 >= bottom * 0.85

    def _is_primary_nav(self, element: CrawlElement, screen: CrawlScreen) -> bool:
        """Is this a primary-navigation control — an iOS UITabBar entry or an
        Android BottomNavigationView item?

        These are the highest-leverage things to tap: each opens a whole section
        of the app, and (unlike a pushed screen) the bar is *persistent*, so it is
        reachable from anywhere without relying on Back. Detected by explicit type, by
        sitting inside an iOS tab bar, or by being one of a *row* of controls in the
        bottom strip — a lone bottom button (a form's "Continue", a detail's "Buy") is
        not navigation.

        The iOS tab bar itself is never an entry: it is the container, and its Buttons
        are the tabs (see ``_IOS_INTERACTIVE``).
        """
        if element.class_name in ("Tab", "SegmentedControl") or self._in_tab_bar(element, screen):
            return True
        # Learned from the entry screen: the controls that make up the app's persistent
        # bottom bar (see _learn_nav_bar). Identity, not class name — the old check compared
        # against iOS's short type names ("Button", "Cell", "Tab"), which an Android class
        # name ("android.widget.Button", and under Compose "android.view.View") can never
        # equal, so on Android this returned False for every element and the tab-driven
        # crawl never ran at all.
        return self._element_key(element) in self._nav_keys

    @staticmethod
    def _in_tab_bar(element: CrawlElement, screen: CrawlScreen) -> bool:
        """Whether an XCUIElementTypeTabBar is among the element's ancestors — i.e. it
        is one of the bar's tab buttons. Parents always precede their children in
        ``screen.elements``, so the walk ends at the root."""
        index = element.parent
        while 0 <= index < len(screen.elements):
            ancestor = screen.elements[index]
            if ancestor.class_name == "TabBar":
                return True
            index = ancestor.parent
        return False

    # A bottom row of this many labelled controls reads as primary navigation. Two is
    # deliberate: real apps ship two-tab bars (Sunflower's "My garden" / "Plant list"), and
    # the persistence check below is what keeps a form's "Cancel"/"Save" pair out.
    _MIN_NAV_ENTRIES = 2

    def _learn_nav_bar(self, screen: CrawlScreen) -> None:
        """Record the entry screen's bottom bar so :meth:`_is_primary_nav` can recognise it.

        A tab bar's defining property is that it *persists* — the same controls sit at the
        bottom of every section. Learning it once from the entry screen identifies it by
        identity rather than by class name or geometry alone, which is what makes this work
        across iOS, Android views and Compose (where every control is a generic View).
        """
        bottom = self._screen_bottom(screen)
        if bottom <= 0:
            return
        row = [e for e in screen.interactive() if self._own(e) and self._in_bottom_strip(e, bottom)]
        # Every entry must be named, by its text, description or id (a Compose testTag): an
        # unnamed bottom control is decoration or a single action, not a named destination.
        # Not ``label``, which falls back to the class name and so names every control.
        row = [e for e in row if (e.text or e.content_desc or e.resource_id).strip()]
        # A bar is ONE row: the controls that share the lowest one's horizontal band. Cards or
        # list rows just above it are content, not navigation.
        row = self._lowest_row(row)
        # A blocked entry is never a tab: a banking bar's "Transfer" is dropped while Home /
        # Cards / Profile are still learned, and a "Cancel | Pay now" action bar falls below
        # _MIN_NAV_ENTRIES once "Pay now" is out.
        money = self._money_screen(screen)
        row = [e for e in row if not self._blocked(e, money_context=money)]
        if len(row) >= self._MIN_NAV_ENTRIES:
            self._nav_keys = {self._element_key(e) for e in row}

    @staticmethod
    def _lowest_row(elements: List[CrawlElement]) -> List[CrawlElement]:
        """The controls whose vertical span crosses the lowest control's center line."""
        if not elements:
            return []
        lowest = max(elements, key=lambda e: e.bounds[1] + e.bounds[3])
        middle = (lowest.bounds[1] + lowest.bounds[3]) / 2
        return [e for e in elements if e.bounds[1] <= middle <= e.bounds[3]]

    def _shows_bar(self, screen: CrawlScreen) -> bool:
        """Whether the screen carries the app's tab bar. The bar persists across the sections
        it opens, so a tab tap that lands on a screen without it did not land on a section.

        A learned tab that is not clickable while selected (Compose, ChaosBank Android) still
        counts once another tab on the screen is clickable: on a three-tab bar whose start tab
        was not learned, every other section shows only one clickable learned tab."""
        nav = [e for e in screen.interactive() if self._own(e) and self._is_primary_nav(e, screen)]
        selected = [
            e for e in screen.elements if not e.clickable and self._own(e) and self._element_key(e) in self._nav_keys
        ]
        return bool(nav) and len(nav) + len(selected) >= self._MIN_NAV_ENTRIES

    def _on_screen(self, screen: CrawlScreen, control: CrawlElement) -> Optional[CrawlElement]:
        """``control`` as it sits on ``screen`` (same identity), or None when it is not there.

        On iOS the element text is the XCUI ``value``, and a tab Button's value is its selection
        ("1" while selected, "" otherwise): the start tab, read while selected, would never be
        found on another section. So there identity leaves the value out.

        Nor is a tab button's name stable on iOS: SwiftUI reports it as the label ("Home") until
        the app is relaunched and as the identifier ("tabBar.home") after. A tab recorded before
        a restart is the one button of the tab bar with its class and label."""

        def identity(element: CrawlElement) -> Tuple[str, ...]:
            key = self._element_key(element)
            return key[:2] + key[3:] if screen.platform == "ios" else key

        key = identity(control)
        own = [e for e in screen.interactive() if self._own(e)]
        found = next((e for e in own if identity(e) == key), None)
        if found is None and screen.platform == "ios" and control.content_desc:
            tabs = [
                e
                for e in own
                if self._in_tab_bar(e, screen)
                and (e.class_name, e.content_desc) == (control.class_name, control.content_desc)
            ]
            found = tabs[0] if len(tabs) == 1 else None
        return found

    def _own_interactive(self, screen: CrawlScreen, exclude_nav: bool = False) -> Deque[CrawlElement]:
        """App-owned tappable elements, ordered by how much they're worth tapping.

        ``exclude_nav`` drops the primary-nav bar entirely — used while exploring
        inside one section so the crawl doesn't hop into a *sibling* tab (those are
        driven from the top level, where the persistent bar is a reliable anchor).
        """
        # Lazy import: to_codegen imports CrawlElement from this module.
        from framework.crawler.to_codegen import _is_build_badge

        # A build badge ("sandbox · 1.0 · clean") is on every screen and leads nowhere.
        own = [e for e in screen.interactive() if self._own(e) and not _is_build_badge(e)]
        if exclude_nav:
            own = [e for e in own if not self._is_primary_nav(e, screen)]
        # A disabled control does nothing when tapped. It waits on something on this screen — a
        # "Done" enabled once a topic is picked — so the checkable / selectable controls go first;
        # what they enable is queued the moment it is (see _queue_enabled).
        enabled = [e for e in own if e.enabled]
        queue = self._prioritize(enabled, screen)
        if len(enabled) == len(own):
            return queue
        toggles = [e for e in queue if self._toggles(e, screen)]
        return deque(toggles + [e for e in queue if not any(e is t for t in toggles)])

    @staticmethod
    def _toggles(element: CrawlElement, screen: CrawlScreen) -> bool:
        """Whether tapping ``element`` checks or selects something: it is checkable, or it is the
        caption of a checkable row (Compose hands a toggleable row's tap to its caption)."""
        parent = element.parent
        return element.checkable or (0 <= parent < len(screen.elements) and screen.elements[parent].checkable)

    def _queue_enabled(self, result: CrawlResult, frame: "_Frame", screen: CrawlScreen, exclude_nav: bool) -> None:
        """Queue next the controls of ``frame``'s screen that were disabled when it was recorded and
        are enabled on ``screen``, read after a tap that stayed on it (a toggle that enabled
        "Done"): what a selection unlocks is what the screen is for."""
        waiting = self._waiting(result.screens.get(frame.fingerprint))
        for element in reversed(self._own_interactive(screen, exclude_nav=exclude_nav)):
            key = self._element_key(element)
            if key in waiting and key not in frame.seen:
                frame.seen.add(key)
                frame.todo.appendleft(element)

    def _waiting(self, recorded: Optional[CrawlScreen]) -> set:
        """The keys of the app's controls ``recorded`` shows disabled: what they wait on is on the
        screen (a topic to pick before "Done")."""
        if recorded is None:
            return set()
        return {self._element_key(e) for e in recorded.interactive() if self._own(e) and not e.enabled}

    def _unlocked_first(self, before: Optional[CrawlScreen], todo: Deque[CrawlElement]) -> Deque[CrawlElement]:
        """``todo`` with the controls ``before`` showed disabled put first. A tap that enabled them
        also turned the screen into another one (Now in Android: picking a topic enables "Done" and
        shows the feed under it): what the selection unlocked is what the screen is for, and the
        toggles queued before it would only undo it."""
        waiting = self._waiting(before)
        first = [e for e in todo if self._element_key(e) in waiting]
        return deque(first + [e for e in todo if self._element_key(e) not in waiting])

    @staticmethod
    def _size_bucket(bounds: Tuple[int, int, int, int]) -> Tuple[int, int, int]:
        """A coarse (column, width, height) signature, so a column of identically
        shaped list rows shares one bucket regardless of vertical position."""
        x1, _y1, x2, y2 = bounds
        return (x1 // 25, (x2 - x1) // 25, (y2 - _y1) // 25)

    def _prioritize(self, elements: List[CrawlElement], screen: CrawlScreen) -> Deque[CrawlElement]:
        """Order tappable elements by semantic value and drop redundant list
        siblings — so a bounded crawl explores the app's *structure* (navigation,
        primary actions) instead of poking every decorative icon and every one of
        twenty identical rows. Primary nav is never dropped; structurally-identical
        siblings beyond :data:`_SIBLING_CAP` are (they re-open the same detail
        template with different data)."""
        # Lazy import: classify imports CrawlElement from this module.
        from framework.crawler.classify import classify

        roles = ["nav" if self._is_primary_nav(e, screen) else classify(e)[0] for e in elements]
        # Stable sort keeps tree order within a rank; nav (0) leads, decoration trails.
        order = sorted(
            range(len(elements)),
            key=lambda i: 0 if roles[i] == "nav" else _ROLE_PRIORITY.get(roles[i], _ROLE_PRIORITY_DEFAULT),
        )
        kept: List[CrawlElement] = []
        counts: dict = {}
        for i in order:
            element, role = elements[i], roles[i]
            if role == "nav":
                kept.append(element)  # every section entry matters — never capped
                continue
            sig = (role, self._size_bucket(element.bounds))
            counts[sig] = counts.get(sig, 0) + 1
            if counts[sig] <= _SIBLING_CAP:
                kept.append(element)
        return deque(kept)

    def crawl(self) -> CrawlResult:
        """Explore the app and return the screen/flow map.

        A transient driver failure (e.g. a wedged adb round-trip that outlived its
        retries, surfaced as :class:`CrawlerDriverError`) ends the crawl early but
        never loses work — every screen and transition gathered before the failure
        is returned, so a single device hiccup degrades to a partial kit instead of
        crashing the whole run.
        """
        result = CrawlResult()
        if self.max_seconds > 0:
            self._deadline = time.monotonic() + self.max_seconds
        try:
            self._explore(result)
        except SystemAlertError as exc:
            # Not a device failure: the app is behind an alert the crawl may not answer, and every
            # tap from here would land on the alert. What it mapped before stays; the ledger says
            # what holds the rest.
            logger.warning("crawl ended after %d screen(s): %s", len(result.screens), exc)
            result.ended_early = f"{exc}, after {len(result.screens)} screen(s)"
            result.note_gap("system_alert", exc.title)
        except CrawlerDriverError as exc:
            # Expected transient (a wedged round-trip, a command the device rejected):
            # keep the partial map — but never silently. A crawl that ended on a
            # device failure must not be indistinguishable from one that finished the
            # app, so the reason is logged with the screens gathered so far.
            logger.warning(
                "crawl ended early on a driver error after %d screen(s): %s; returning partial map",
                len(result.screens),
                exc,
            )
            result.ended_early = f"device error after {len(result.screens)} screen(s): {exc}"
            _stopped(result, "device_error")
        except Exception as exc:  # noqa: BLE001 — device flakiness must never lose work
            # An unexpected driver hiccup (a dropped WDA/Appium session, a socket
            # reset, a malformed dump) must not crash the run and throw away every
            # screen gathered so far — capricious devices are the norm, not a bug.
            logger.warning(
                "crawl ended early on an unexpected driver error (%s); returning partial map", type(exc).__name__
            )
            result.ended_early = f"unexpected device error after {len(result.screens)} screen(s): {type(exc).__name__}"
            _stopped(result, "device_error")
        if result.stop_reason == "device_error":
            result.note_gap("device_error")  # the rest of the app, past the screens mapped so far
        note_empty_screens(result, self.app_package)
        note_disabled_controls(result, self.app_package, self._seen_enabled)
        result.forget_reached()
        # No budget, cancel or device error ended it first: it ran out of things to try. That
        # reads "explored" only when it left nothing behind.
        _stopped(result, "explored_with_gaps" if result.not_explored else "explored")
        result.auth_sequence = list(self._fired_waypoints)  # gates in the order passed, for codegen
        result.system_alerts = list(getattr(self.driver, "system_alerts", []))
        return result

    def _explore(self, result: CrawlResult) -> None:
        # A cancel that arrived during driver setup (Appium start, a WDA build) must stop
        # the crawl before its first device action — the budget checks come later.
        if self._cancelled(result):
            return
        if self.relaunch_on_start:
            logger.info("cold-launching %s so the crawl starts on its start screen", self.app_package)
            self._cold_launch()
        # Only crawl if we actually start on the app under test — recover first from
        # any launch-time drift or blocking dialog (capricious devices are common).
        if not self._on_app():
            self._recover()
            if not self._on_app():
                return self._never_reached(result, "the app never came to the foreground")
        # Read through a blank/loading launch, then clear a blocking dialog (ANR /
        # permission) sitting over the app with none of its own content on screen.
        screen = self._read_launched_screen()
        for _ in range(3):
            if self._content_count(screen) > 0 or not self._clear_blocking_dialog():
                break
            screen = self._read_launched_screen()
        if not screen.fingerprint:
            return self._never_reached(result, "the app showed no screen the crawl could read")
        result.screens[screen.fingerprint] = screen
        if not self._shows_content(screen):
            # Still blank when the wait ran out (AP-21): nothing to tap, so the crawl ends here. The
            # screen stays mapped, so the ledger says why the crawl got no further (empty_screen: a
            # WebView, Flutter or game canvas the tree does not see into, or a start still going on),
            # and ended_early keeps the empty kit from reading as a finished crawl. Not a device
            # error: the device answered, with the app's own window.
            result.ended_early = (
                "the app showed only a blank screen after it started: it was still starting when the crawl's "
                "wait ran out, or it draws where the accessibility tree does not reach"
            )
            return
        if self._loading(screen):
            # Its loader outlasted the wait (NIA-10 on a slower device): the crawl starts from it, and
            # says so — what the app shows once loaded may be missing from the kit.
            logger.warning("the app still showed its loading indicator after %.0f s", self._READY_SECONDS)
            result.note_gap("still_loading", where=screen.fingerprint)
        self._start_fps.add(screen.fingerprint)
        # Learn the persistent bottom bar here, from the app's own entry screen, before any
        # exploration: every later screen is judged against it.
        self._learn_nav_bar(screen)

        # Pass any gate on the entry screen (e.g. a login form) before exploring.
        entry_fp = screen.fingerprint
        entry_link = next((e for e in screen.interactive() if self._own(e)), None)
        if entry_link is None and screen.elements:
            entry_link = screen.elements[0]
        # Gates and the entry form type and tap before the first budget check: honour a cancel first.
        if self._cancelled(result):
            return
        if self._pass_gates(screen):
            passed = parse_screen(self.driver.page_source())
            if passed.fingerprint:
                screen = passed
                # Re-learn the bottom bar from the post-auth screen. A login-first app
                # opens on a gate that has no nav bar, so the learn at the entry screen
                # above found nothing; the real tab bar only appears once we're signed in.
                # Without this, a gated multi-tab app falls to the plain _dfs and only
                # ever explores the first tab. _learn_nav_bar only sets _nav_keys when it
                # actually finds a bar, so this can't clobber a bar learned at entry.
                self._learn_nav_bar(screen)
                result.screens.setdefault(screen.fingerprint, screen)
                self._note_screen(result, screen.fingerprint)
                self._start_fps.add(screen.fingerprint)  # a cold launch gets here through the gate
                # Connect the entry to the post-auth screen so it — and everything
                # reachable from it — is nav-reachable in the graph and gets test
                # cases. The synthetic hop is trimmed by the gated nav re-rooting;
                # the prepended auth steps reproduce the crossing.
                if entry_link is not None and passed.fingerprint != entry_fp:
                    result.transitions.append(Transition(entry_fp, entry_link, passed.fingerprint, kind="gate"))

        if self._cancelled(result):
            return
        self._roots |= self._start_fps
        # Exercise this screen's form both ways (invalid→error, then valid) so
        # form-gated flows are reachable and validation states get discovered.
        on_start = self._handle_form(result, screen, root=True)

        # Tab-based apps (a persistent bottom bar with several entries) are the
        # common case a plain depth-first crawl gets wrong: it burns its step
        # budget deep in the first tab and never reaches the others, and Back
        # (an edge-swipe on iOS) does not switch tabs. So when we see a nav bar,
        # drive each section from its tab — a single tap on the persistent bar is
        # a reliable way to re-anchor between sections.
        nav = [e for e in screen.interactive() if self._own(e) and self._is_primary_nav(e, screen)]
        if len(nav) >= 2:
            self._explore_tabs(result, screen, nav, on_home=on_start)
        else:
            root = self._root_frame(screen, self._own_interactive(screen), synced=on_start)
            self._root_frames = [root]
            self._dfs(result, [root])

    @staticmethod
    def _never_reached(result: CrawlResult, why: str) -> None:
        """The crawl ends before reading a single screen of the app: say so, rather than let
        an empty map read as an app explored to the end."""
        result.ended_early = f"{why}, so no screen of it was mapped"
        _stopped(result, "device_error")

    # Extra reads to wait for a screen reached by a tab switch to stop changing, and the pause
    # between two reads that disagree.
    _SETTLE_READS = 4
    _SETTLE_POLL = 0.3

    def _settled_screen(self) -> CrawlScreen:
        """Read the screen until two reads in a row agree (bounded). Right after a tab switch
        iOS can serve a passing tree — the new section without its tab bar — that turns into the
        settled one a beat later. Recorded as the section root, that frame is one no re-anchor
        tap ever matches again; compared against, it fails a re-anchor that did land."""
        screen = parse_screen(self.driver.page_source())
        for _ in range(self._SETTLE_READS):
            again = parse_screen(self.driver.page_source())
            if again.fingerprint == screen.fingerprint:
                return again
            screen = again
            time.sleep(self._SETTLE_POLL)
        return screen

    def _keyboard_stuck(self) -> bool:
        """Whether a software keyboard is up and stays up after a dismissal attempt. It covers
        the bottom of the screen, tab bar included, so a tap there lands on its keys. A driver
        that can't tell whether a keyboard is up reads as no keyboard."""
        shown = getattr(self.driver, "is_keyboard_shown", None)
        if not callable(shown):
            return False
        try:
            if not shown():
                return False
            hide = getattr(self.driver, "hide_keyboard", None)
            if callable(hide):
                hide()
            return bool(shown())
        except Exception:
            return False

    def _bar_clear(self, result: CrawlResult, tab: CrawlElement) -> bool:
        """Whether the tab bar can be tapped: no keyboard is stuck over it, or the app was
        restarted to get rid of one. The restart is the driver's ``restart_app`` (the app
        relaunched with the crawl's launch args), used only here; a driver without it leaves
        the bar covered and the caller gives the tab up as lost."""
        if not self._keyboard_stuck():
            return True
        restart = getattr(self.driver, "restart_app", None)
        if not callable(restart):
            return False
        logger.info("a keyboard over the tab bar could not be dismissed; restarting the app")
        try:
            back = restart()
        except Exception:
            return False
        result.steps += 1
        result.restarts.append(
            f"restarted the app before tapping {_control_name(tab)}: a keyboard over the tab bar "
            "could not be dismissed"
        )
        if not back or not self._on_app():
            return False
        self._settled_screen()  # let the first screen settle before the tab is tapped
        return not self._keyboard_stuck()

    def _reanchor(self, tab: CrawlElement, target_fp: str, result: CrawlResult, tries: int = 3) -> bool:
        """Return to a tab's root screen by tapping its (persistent) bar entry.

        A previous section's exploration may have left us deep inside a pushed
        screen or modal where the bar is hidden, so we Back out and retry until the
        tap lands us back on the section root (or we give up). A gate that came up instead
        (a session that locked while the crawl was busy) is passed, and the tab tapped again.
        On giving up, ``_bar_covered`` says whether it was a keyboard over the bar."""
        self._bar_covered = False
        for _ in range(tries):
            if not self._bar_clear(result, tab):
                self._bar_covered = True
                return False  # a keyboard covers the bar: the tap would land on its keys, not on the tab
            src = parse_screen(self.driver.page_source())
            if self._clear_lock(result, src):
                continue  # the tab is not tapped blind on the lock that covers the bar
            self.driver.tap(*tab.center)
            result.steps += 1
            if not self._on_app():
                self._recover()
            landed = self._settled_screen()
            if landed.fingerprint == target_fp:
                shown = self._on_screen(src, tab) if src.fingerprint in result.screens else None
                if shown is not None and src.fingerprint != target_fp:
                    # A tap seen to work: the tab is a way out of the screen it was tapped on.
                    result.transitions.append(Transition(src.fingerprint, shown, target_fp))
                return True
            if self._pass_gates(landed) or self._clear_lock(result, landed):
                continue
            self.driver.back()  # dismiss whatever is covering the bar, then retry
            result.steps += 1
            self._recover()
        return False

    def _cold_launch(self) -> Optional[bool]:
        """Stop the app and start it again with the crawl's launch args, through the driver's
        ``relaunch`` (adb) or ``restart_app`` (iOS). Returns whether the app came back; None when
        the driver has neither, so nothing was restarted."""
        relaunch = getattr(self.driver, "relaunch", None)
        if callable(relaunch):
            return bool(relaunch(self.app_package))
        restart = getattr(self.driver, "restart_app", None)
        if callable(restart):
            return bool(restart())
        return None

    def _back_to_root(self, result: CrawlResult, root_fp: str, root_tab: Optional[CrawlElement]) -> bool:
        """Stand on a walk's root screen again. True when the crawl is there.

        Never by Back, which on a root screen closes the app: a tab's root is re-anchored by
        tapping its tab; the start screen (a root with no tab of its own, such as a start tab
        that is not clickable while selected) by a cold launch, which opens on it — only when
        this crawl itself began with one, so a seed crawl never throws its deeplinked screen
        away. A gate the launch brings up (a login) is passed on the way. Each such restart is
        recorded in ``result.restarts``: the walk was no longer one unbroken session.

        The launched app is waited for before it is compared with the start screen (see
        :meth:`_await_ready`). An app that restores its last screen on relaunch is climbed back up
        from where it landed (see :meth:`_climb_to`). A launch that still does not open on the start
        screen, but settles on another screen of the app, is not made again for it: the app opens
        elsewhere now, and that screen is a root. One that was still starting is made again."""
        self._bar_covered = False
        if self._current_fp() == root_fp:
            return True
        if root_tab is not None:
            return self._reanchor(root_tab, root_fp, result)
        if not (self.relaunch_on_start and root_fp in self._start_fps) or root_fp in self._launch_misses:
            return False
        launched = self._cold_launch()
        if launched is None:
            return False
        result.steps += 1
        result.restarts.append(
            f"restarted the app at step {result.steps} to get back to its start screen, which no tab leads to"
        )
        if not launched:
            return False
        screen = self._read_launched_screen()
        if screen.fingerprint != root_fp and self._pass_gates(screen):
            screen = self._read_content_screen()
        if screen.fingerprint != root_fp:
            screen = self._climb_to(result, screen, root_fp)
        if screen.fingerprint == root_fp:
            return True
        if self._on_app() and self._shows_content(screen) and not self._loading(screen):
            # The app started and settled on another screen of its own: it opens there now. A
            # miss on a launch still under way (a loader, a blank window, an ANR the wait left up)
            # says nothing of where the next launch opens, so it does not count.
            self._launch_misses.add(root_fp)
        if self._read_the_app(screen):
            self._roots.add(screen.fingerprint)  # a cold launch opens it: Back there closes the app
        return False

    # Moves made from where a cold launch landed toward the start screen (see _climb_to).
    _CLIMB_HOPS = 3

    def _climb_to(self, result: CrawlResult, screen: CrawlScreen, root_fp: str) -> CrawlScreen:
        """From ``screen``, where a cold launch landed instead of on the start screen ``root_fp``,
        go up to it: an app that restores its last screen on relaunch (NetNewsWire reopens the
        timeline it was left on, one Back from its Feeds list). Each move is a control already seen
        to lead to the start screen, else Back where Back is known not to close the app: on iOS,
        which has no Back that closes an app, or on a screen Back was seen to return from. Never
        Back on a root. Returns the screen the crawl ends on."""
        for _ in range(self._CLIMB_HOPS):
            here = screen.fingerprint
            if not here or here == root_fp or here in self._roots:
                break
            way = self._recorded_way(result, screen, here, root_fp)
            if way is not None:
                self.driver.tap(*way.center)
                if not self._on_app():
                    self._recover()
            elif screen.platform == "ios" or any(child == here for child, _parent in result.back_returns):
                self._go_back(root_fp)  # Back, or the Close / Cancel of a sheet or search Back leaves up
            else:
                break
            result.steps += 1
            screen = self._read_content_screen()
            if screen.fingerprint == here:
                break  # that move went nowhere
        return screen

    def _replay_to(self, result: CrawlResult, stack: List["_Frame"], root_tab: Optional[CrawlElement]) -> bool:
        """Stand on the top frame's screen again by replaying the taps that first opened it.
        True when the crawl is there.

        From the deepest frame the crawl is standing on, or else from the walk's root (see
        :meth:`_back_to_root`), each frame's ``via`` control is found on the screen by identity
        and tapped (a ``via`` swipe is made again); every tap must open the frame's own screen. A
        control no longer on screen (it sat below the fold), a form's submit (see
        :meth:`_is_form_submit`) or a tap that opens something else ends the replay: the caller
        then gives the frame up as before. So does a budget that runs out on the way: each tap is
        one of its steps, and a walk cut short deep in a chain replays the whole chain."""
        here = self._current_fp()
        start = next((i for i in range(len(stack) - 1, -1, -1) if stack[i].fingerprint == here), None)
        if start is None:
            if not self._back_to_root(result, stack[0].fingerprint, root_tab):
                return False
            start = 0
        for frame in stack[start + 1 :]:
            if not self._within_budget(result):
                return False
            if isinstance(frame.via, _Gesture):
                self._scroll(frame.via.direction)  # a swipe opened this screen: swipe again
            else:
                screen = parse_screen(self.driver.page_source())
                control = self._on_screen(screen, frame.via) if frame.via else None
                if control is None or self._is_form_submit(screen, control):
                    return False
                self.driver.tap(*control.center)
            result.steps += 1
            if not self._on_app():
                self._recover()
                return False
            landed = self._read_content_screen()
            if landed.fingerprint != frame.fingerprint:
                landed = self._await_content(landed)
            if landed.fingerprint != frame.fingerprint:
                return False
        return True

    def _is_form_submit(self, screen: CrawlScreen, control: CrawlElement) -> bool:
        """Whether ``control`` commits the form on ``screen``. Never tapped only to move the crawl
        somewhere (a replay, a way back): the form's typed input is gone by then, and a submit can
        send a code or count toward a lockout."""
        return self._has_input(screen) and control == self._submit_control(screen)

    def _tap_way_back(self, result: CrawlResult, child_fp: str, parent_fp: str) -> Optional[bool]:
        """Leave ``child_fp`` for ``parent_fp`` by a control of the app already seen to make that
        move, when the child still shows the tab bar. Such a child is another state of its
        section (a segment that flipped the list, a toggle), not a screen pushed over it, and
        Back there closes the app or switches tabs. A form's submit is not such a control (see
        :meth:`_is_form_submit`). None when that does not apply (the caller presses Back); else
        whether the tap landed on the parent."""
        child = result.screens.get(child_fp)
        if child is None or not self._shows_bar(child):
            return None
        here = parse_screen(self.driver.page_source())
        way = self._recorded_way(result, here, child_fp, parent_fp)
        if way is None:
            return None
        self.driver.tap(*way.center)
        result.steps += 1
        if not self._on_app():
            self._recover()
            return False
        return self._current_fp() == parent_fp

    def _recorded_way(self, result: CrawlResult, here: CrawlScreen, src_fp: str, dst_fp: str) -> Optional[CrawlElement]:
        """A control on ``here`` (screen ``src_fp`` as read now) already seen to lead to ``dst_fp``
        by a tap, or None. Never a form's submit (see :meth:`_is_form_submit`)."""
        return next(
            (
                control
                for t in result.transitions
                if t.kind == "tap" and t.src == src_fp and t.dst == dst_fp
                if (control := self._on_screen(here, t.element)) is not None and not self._is_form_submit(here, control)
            ),
            None,
        )

    def _back_leaves(self, result: CrawlResult, fingerprint: str, stack: List["_Frame"]) -> bool:
        """Whether Back from ``fingerprint`` is known not to return to the top frame: it is a
        root (Back there closes the app or switches tabs), a screen already below on the stack
        (a tap went back up, so Back would go further up still), or one Back already failed on."""
        return (
            fingerprint in self._roots
            or any(f.fingerprint == fingerprint for f in stack)
            or fingerprint in result.back_failed
        )

    # How many times one pass-1 tab is tapped when a gate keeps coming up in its section's place.
    _TAB_TRIES = 2

    def _stand_on_start(
        self, result: CrawlResult, here: CrawlScreen, home: CrawlScreen, home_tab: Optional[CrawlElement]
    ) -> CrawlScreen:
        """Get back to the start screen before the next tab tap and return the screen the
        crawl then stands on, read from the device.

        A gate that came up (a session that locked) is passed with the crawl's waypoints. From a
        screen that shows the bar, the start screen's own tab gets back; from one without it (a
        modal a tab opened), Back. When the start tab is not known yet and the bar is on screen,
        the crawl stays: the next tap is made on a screen that shows the tab, and its edge says
        so."""
        for _ in range(3):
            if here.fingerprint == home.fingerprint:
                break
            if self._pass_gates(here) or self._clear_lock(result, here):
                here = self._settled_screen()
                continue
            back_tab = self._on_screen(here, home_tab) if home_tab is not None else None
            if back_tab is None and self._shows_bar(here):
                break
            result.steps += 1
            if back_tab is not None:
                self.driver.tap(*back_tab.center)
                if not self._on_app():
                    self._recover()
            else:
                self._go_back(home.fingerprint)
            src, here = here, self._settled_screen()
            if back_tab is not None and here.fingerprint == home.fingerprint and src.fingerprint in result.screens:
                # A tap seen to work: the start tab is a way out of the screen it was tapped on.
                result.transitions.append(Transition(src.fingerprint, back_tab, home.fingerprint))
        return here

    def _sweep_tab(
        self,
        result: CrawlResult,
        here: CrawlScreen,
        home: CrawlScreen,
        home_tab: Optional[CrawlElement],
        tab: CrawlElement,
    ) -> Tuple[CrawlScreen, Optional[CrawlElement], Optional[CrawlScreen]]:
        """Tap one tab for pass 1. Returns the screen the tap was made on, the tab as it sits
        there (None when that screen does not show it: nothing was tapped), and the screen the
        tap opened (None when it left the app, or a gate kept coming up instead).

        A gate in place of a section that shows the bar is a session that locked while the
        crawl was busy, not where the tab leads: it is passed and the tab tapped again. So is a
        tap a system alert took (see :meth:`_swallowed_by_alert`)."""
        target: Optional[CrawlElement] = None
        tries = 0
        while tries < self._TAB_TRIES:
            here = self._stand_on_start(result, here, home, home_tab)
            target = self._on_screen(here, tab)
            if target is None:
                return here, None, None
            alerts = self._alerts_answered()
            self.driver.tap(*target.center)
            result.steps += 1
            if not self._on_app():
                self._recover()
                return here, target, None
            section = self._settled_screen()
            retry = (here.fingerprint, self._element_key(tab))
            if self._swallowed_by_alert(alerts, here.fingerprint, section) and retry not in self._alert_retried:
                self._alert_retried.add(retry)  # the alert took the tap: make it again
                here = section
                continue
            if self._shows_bar(section) or not (self._pass_gates(section) or self._clear_lock(result, section)):
                return here, target, section
            here = self._settled_screen()
            tries += 1
        result.note_gap("gate_over_tab", _control_name(tab), home.fingerprint)
        return here, target, None

    def _explore_tabs(
        self, result: CrawlResult, home: CrawlScreen, nav: List[CrawlElement], on_home: bool = True
    ) -> None:
        """Crawl a tab-based app breadth-first, then depth-first.

        Pass 1 taps every tab once to register all section roots — so even on a
        tight step budget the whole top level is mapped, instead of the crawl
        sinking all its steps into the first tab. Pass 2 re-anchors on each tab
        (the bar is persistent) and depth-first explores inside it, excluding the
        nav bar so it never wanders into a sibling tab.

        Every pass-1 tap starts from the start screen (see :meth:`_stand_on_start`) and its
        edge names the screen the tap was really made on — never coordinates read on Home,
        tapped on whatever screen the previous tap left up, and credited to Home.

        The start screen is a section too. When no tab tap opened it (its tab is not clickable
        while selected, as on ChaosBank Android's Home), pass 2 still walks it — first, with no
        tab to get back to it by (see :meth:`_back_to_root`).

        ``on_home``: the crawl still stands on ``home`` as read (typing into its form did not turn
        it into another screen); else where it stands is read before the first tab tap.
        """
        roots: List[Tuple[Optional[CrawlElement], CrawlScreen]] = []
        seen_fps = set()
        money = self._money_screen(home)
        # Where the crawl stands; the tab whose root is the start screen.
        here, home_tab = (home if on_home else self._settled_screen()), None
        for index, tab in enumerate(nav):
            if not self._within_budget(result):
                self._note_untried(result, home.fingerprint, nav[index:], money)
                break
            if self._note_blocked(result, tab, home.fingerprint, money):
                continue
            restarts = len(result.restarts)
            if not self._bar_clear(result, tab):
                # A section's form left up a keyboard nothing dismisses, over the bar.
                for untapped in nav[index:]:
                    result.note_gap("keyboard_over_tabs", _control_name(untapped), home.fingerprint)
                break
            if len(result.restarts) != restarts:
                here = self._settled_screen()  # the app was restarted to clear the keyboard
            here, target, section = self._sweep_tab(result, here, home, home_tab, tab)
            if target is None:
                # No screen the crawl can get to shows this tab: it and the rest are not reached.
                for untapped in nav[index:]:
                    result.note_gap("tab_bar_lost", _control_name(untapped), home.fingerprint)
                break
            if section is None:
                here = self._settled_screen()  # left the app, or a gate kept coming back
                continue
            if not self._read_the_app(section):
                result.note_gap("unreadable_screen", _control_name(tab), here.fingerprint)
                here = section
                continue
            if section.fingerprint in seen_fps and section.elements == here.elements:
                # The tap changed nothing: the screen it was made on stayed up, to the last text (a
                # fingerprint is structural, so two tabs showing one layout with their own data
                # share one), and an earlier tab opened that screen. This tab did not reach a
                # section of its own (it missed, or the crawl took a control for a tab). Where it
                # leads is unknown, so it is a gap, not a transition the kit would test as "tapping
                # it opens <that screen>".
                result.note_gap("tab_not_reached", _control_name(tab), here.fingerprint)
                continue
            result.transitions.append(Transition(here.fingerprint, target, section.fingerprint))
            if section.fingerprint == home.fingerprint and home_tab is None:
                home_tab = tab
            here = section
            if section.fingerprint in seen_fps:
                continue  # its own section, in an earlier tab's layout: that screen is mapped already
            seen_fps.add(section.fingerprint)
            result.screens.setdefault(section.fingerprint, section)
            self._note_screen(result, section.fingerprint)
            self._handle_form(result, section, root=True)  # exercise a section root's form both ways
            if self._has_input(section):
                here = self._settled_screen()  # the form's submit may have moved the crawl on
            roots.append((tab, section))
        self._roots |= seen_fps
        if home.fingerprint not in seen_fps:
            roots.insert(0, (None, home))
        self._walk_sections(result, roots)

    def _walk_sections(self, result: CrawlResult, roots: List[Tuple[Optional[CrawlElement], CrawlScreen]]) -> None:
        """Pass 2 of :meth:`_explore_tabs`: walk each section from its root (the tab that gets back
        there, or None for a start screen no tab opens), in two rounds. In the first, each walk gets
        its share of the steps left (they divided by the sections still to walk, so what one leaves
        unspent goes to the next): a section that sinks every step it is given into toggles and
        state variants can't starve the tabs after it (AntennaPod never got to Subscriptions or
        More). The second round goes on with every walk cut short, from where it was cut (see
        :meth:`_dfs`). Whatever a cut walk still had to try when the crawl ends goes in the ledger
        (see :meth:`_note_cut_walks`)."""
        walks: List[_Walk] = [
            (tab, section, [self._root_frame(section, self._own_interactive(section, exclude_nav=True))])
            for tab, section in roots
        ]
        self._root_frames = [stack[0] for _tab, _section, stack in walks]
        for shared in (True, False):
            cut: List[_Walk] = []
            for index, (section_tab, section, stack) in enumerate(walks):
                if not self._within_budget(result):
                    # The walks this round already cut short, and the ones it never got to.
                    self._note_cut_walks(result, cut + walks[index:])
                    return
                if not self._back_to_root(result, section.fingerprint, section_tab):
                    # Can't get back to this section: its root is mapped, what it still had to try is not.
                    left = sum(1 for f in stack for e in f.todo if not self._blocked(e, money_context=f.money))
                    del stack[1:]
                    stack[0].todo.clear()
                    if left:
                        reason = "keyboard_over_tabs" if self._bar_covered else "lost_navigation"
                        result.note_gap(
                            reason,
                            _control_name(section_tab) if section_tab else "",
                            section.fingerprint,
                            left,
                            after_restart=_last_restart(result),
                        )
                    continue
                # On the section's root: a walk cut short above it gets back up by replaying its path.
                stack[0].synced = True
                stack[-1].synced = len(stack) == 1
                share = max(1, (self.max_steps - result.steps) // (len(walks) - index)) if shared else 0
                if self._dfs(result, stack, exclude_nav=True, root_tab=section_tab, allowance=share):
                    cut.append((section_tab, section, stack))
            walks = cut
        # A walk the second round still cut short ended for another walk's root (see _walk_cut):
        # its own root's toggles and fields were left untried.
        self._note_cut_walks(result, walks)

    def _note_cut_walks(self, result: CrawlResult, walks: List[_Walk]) -> None:
        """Put what the frames of ``walks`` still had to try in the "not reached" ledger: under the
        budget's name when a budget ended the crawl (see :meth:`_note_untried`), else as
        ``moved_on`` (the crawl left them to spend its steps on the rest of the app)."""
        for _tab, _section, stack in walks:
            for frame in stack:
                if result.stop_reason is None:
                    self._note_moved_on(result, frame)
                else:
                    self._note_untried(result, frame.fingerprint, frame.todo, frame.money)

    @staticmethod
    def _element_key(element: CrawlElement) -> Tuple[str, str, str, str]:
        """Identity of an element within one screen — stable across scrolling, so
        we don't re-enqueue a control we've already queued after a scroll. The id is part
        of it: under Jetpack Compose every control is an "android.view.View" with no text or
        description, and its testTag (exposed as the resource-id) is all that tells one
        from another."""
        return (element.class_name, element.content_desc, element.text, element.resource_id)

    def _scroll(self, direction: str = "down") -> bool:
        """Ask the driver to scroll, if it can. Returns whether a scroll happened."""
        scroll = getattr(self.driver, "scroll", None)
        if not callable(scroll):
            return False
        try:
            scroll(direction)
        except Exception:
            return False
        return True

    @staticmethod
    def _snapshots(screen: CrawlScreen) -> List[List[CrawlElement]]:
        """Every recorded snapshot of ``screen``: its first, then its extra states."""
        return [screen.elements, *(state.elements for state in screen.extra_states)]

    def _swipeable_pager(self, screen: CrawlScreen) -> Optional[CrawlElement]:
        """The app's pager on ``screen`` (classify.pager) when the crawl may swipe it, else None.

        The drivers swipe across the middle of the screen, not on the pager itself, so the crawl
        swipes only where that turns the pager and nothing else: a pager widget (a ViewPager,
        whose bounds are its pages) must lie across that line, and no list row may. A row's own
        sideways swipe is often swipe-to-delete or archive, which a page turn must never fire
        (a full swipe on an iOS table cell runs its first trailing action). The pager is then
        left unswiped, and the report names it as a pager the crawl did not page through."""
        from framework.crawler.classify import PAGER_WIDGETS, pager  # lazy: classify imports this module

        found = pager(screen, self.app_package)
        if found is None:
            return None
        line = self._screen_bottom(screen) // 2
        top, bottom = found.bounds[1], found.bounds[3]
        if found.class_name.rsplit(".", 1)[-1] in PAGER_WIDGETS and not top <= line < bottom:
            return None
        return None if self._list_row_across(screen, line, found) else found

    def _list_row_across(self, screen: CrawlScreen, line: int, pager: CrawlElement) -> bool:
        """Whether a row of a list of the app's crosses the horizontal ``line``: an iOS cell, or
        a child of a scrollable container holding several (a RecyclerView's, a ListView's, a
        LazyColumn's rows). The pager's own children are its pages, not rows."""
        children = Counter(e.parent for e in screen.elements)
        for e in screen.elements:
            if not self._own(e) or not e.bounds[1] <= line < e.bounds[3]:
                continue
            if e.class_name == "Cell":
                return True
            if 0 <= e.parent < len(screen.elements):
                container = screen.elements[e.parent]
                if container is not pager and container.scrollable and children[e.parent] >= 2:
                    return True
        return False

    def _reveal_more(self, frame: "_Frame", exclude_nav: bool, result: CrawlResult) -> Deque[CrawlElement]:
        """Scroll down and return app elements newly brought on screen (not already
        seen on this frame). Off-screen content — long lists, below-the-fold links —
        is the single biggest thing a tap-only crawl misses. The scrolled snapshot is kept
        as an extra state of the frame's screen.

        Also re-checks the revealed screen for a money field and makes the frame
        *sticky*-money: a screen whose amount field sits below the fold would
        otherwise keep frame.money False, so a Send/Confirm scrolled into view stays
        ungated and a default crawl could move money.

        A scroll that opened another screen (a vertical pager: Wonderous scrolls from a wonder to
        its detail) revealed nothing of this one. The crawl returns, stops scrolling this screen,
        and queues that scroll as a gesture of it, so the screen it opens is recorded and explored
        as where the gesture leads — not its controls tapped as this screen's."""
        fresh: Deque[CrawlElement] = deque()
        if not self._scroll("down") or not self._on_app():
            return fresh
        screen = parse_screen(self.driver.page_source())
        container = self._scrolled_away(result, frame.fingerprint, screen)
        if container is not None:
            frame.scrolls = self._MAX_SCROLLS
            result.steps += 1
            if not (self._scroll("up") and self._current_fp() == frame.fingerprint):
                frame.synced = self._go_back(frame.fingerprint)
            fresh.append(_gesture(container, "down"))
            return fresh
        self._note_extra_state(result, frame.fingerprint, "scroll", screen)
        frame.money = frame.money or self._money_screen(screen)
        for element in self._own_interactive(screen, exclude_nav=exclude_nav):
            key = self._element_key(element)
            if key not in frame.seen:
                frame.seen.add(key)
                fresh.append(element)
        return fresh

    def _scrolled_away(self, result: CrawlResult, fingerprint: str, screen: CrawlScreen) -> Optional[CrawlElement]:
        """The scroll container of the recorded screen ``fingerprint`` when a scroll on it brought up
        ``screen``, another screen; else None. A screen with no container to judge by keeps the old
        reading: more of itself.

        A scroll in place keeps the container it moved (its class, id and description) and some of
        what the screen showed — the rows that moved up, its title bar, its tab bar. One that
        navigated took every container with it, or left nothing the screen showed: an anonymous
        Compose / SwiftUI container reads the same on both screens, but what is in it does not."""
        recorded = result.screens.get(fingerprint)
        if recorded is None or screen.fingerprint in ("", fingerprint) or not self._read_the_app(screen):
            return None
        containers = [e for e in recorded.elements if self._own(e) and e.scrollable]
        if not containers:
            return None

        def identity(e: CrawlElement) -> Tuple[str, str, str]:
            return (e.class_name, e.resource_id, e.content_desc)

        def shown(elements: List[CrawlElement]) -> set:
            """What a user reads on the screen: its own elements with a text or a description."""
            return {
                self._element_key(e) for e in elements if self._own(e) and (e.text.strip() or e.content_desc.strip())
            }

        still = {identity(e) for e in screen.elements if e.scrollable}
        kept_container = any(identity(c) in still for c in containers)
        before = set().union(*(shown(state) for state in self._snapshots(recorded)))
        kept_content = not before or bool(before & shown(screen.elements))
        return None if kept_container and kept_content else containers[0]

    # Below this many content (non-nav) controls a freshly-entered screen looks
    # empty — likely still loading — so we give async content a second look.
    _SPARSE_CONTENT = 1

    def _content_count(self, screen: CrawlScreen) -> int:
        """Number of app-owned, non-navigation interactive controls on the screen —
        how much *content* it has, ignoring the ever-present nav bar. A near-zero
        count means the screen looks empty (often still loading)."""
        return sum(1 for e in screen.interactive() if self._own(e) and not self._is_primary_nav(e, screen))

    def _await_content(self, screen: CrawlScreen) -> CrawlScreen:
        """A screen that lands looking empty may just be loading (SwiftUI `.task`,
        a network fetch): wait once more and re-read, keeping whichever view has
        more content. Without this, async screens are captured as blank skeletons
        and their real content is never mapped.

        A *hybrid* screen always gets the second look, however full it appears. A WebView
        loads its document asynchronously by definition, so its first read is the native
        shell — a chrome bar and a Cancel button, enough controls to look settled. That is
        how a web sign-in was captured with no username or password field at all: the crawl
        found no form to fill, tapped Cancel, and everything behind the login stayed
        unmapped. Web logins are the common shape of a real gate, so this one is worth the
        extra read."""
        refresh = getattr(self.driver, "refresh", None)
        if not callable(refresh):
            return screen
        if not screen.hybrid and self._content_count(screen) > self._SPARSE_CONTENT:
            return screen
        try:
            reloaded = parse_screen(refresh())
        except Exception:
            return screen
        if reloaded.fingerprint and self._content_count(reloaded) > self._content_count(screen):
            return reloaded
        return screen

    def _fill_inputs(self, screen: CrawlScreen, valid: bool = True) -> bool:
        """Type into each text field on the screen, then dismiss the keyboard.

        With ``valid`` (the default) it types realistic data so form-gated flows
        become reachable — a tap-only crawl stalls at any screen that gates
        progress behind text entry (login, exchange amount, search). With
        ``valid=False`` it types deliberately-invalid data to exercise the
        validation-error branch; fields with no meaningful invalid value are left
        blank. Returns whether it typed into at least one field.
        """
        # Imported lazily: classify imports CrawlElement from this module, so a
        # top-level import would be a circular import at load time.
        from framework.crawler.classify import classify

        typed = False
        clear = getattr(self.driver, "clear_field", None)
        for element in screen.elements:
            if not self._own(element) or classify(element)[0] != "input":
                continue
            value = _sample_value(element) if valid else _invalid_value(element)
            if not value:
                continue  # nothing meaningful to type (invalid-mode, untyped field)
            try:
                self.driver.tap(*element.center)
                # Clear any prior text before typing so a re-fill (the negative probe
                # then the positive fill on the same form, or a revisit) *replaces* the
                # field instead of appending — otherwise a field ends up holding
                # "invalid@valid" and neither branch is really exercised.
                if callable(clear):
                    clear()
                self.driver.type_text(value)
                typed = True
            except Exception:  # a field that won't accept input must not abort the crawl
                continue
        if typed:
            hide = getattr(self.driver, "hide_keyboard", None)
            if callable(hide):
                try:
                    hide()
                except Exception:
                    pass
        return typed

    def _submit_control(self, screen: CrawlScreen) -> Optional[CrawlElement]:
        """The button on this screen that commits a form (login/continue/…), or
        None. Skips blocked controls so a probe never taps Pay/Buy/Delete."""
        from framework.crawler.classify import classify

        money = self._money_screen(screen)
        for element in screen.interactive():
            if not self._own(element) or self._blocked(element, money_context=money):
                continue
            if classify(element)[0] != "button":
                continue
            label = element.label.strip().lower()
            if any(k in label for k in _SUBMIT_LABELS):
                return element
        return None

    def _has_input(self, screen: CrawlScreen) -> bool:
        from framework.crawler.classify import classify

        return any(self._own(e) and classify(e)[0] == "input" for e in screen.elements)

    def _handle_form(self, result: CrawlResult, screen: CrawlScreen, root: bool = False) -> bool:
        """Exercise a form both ways. First probe the *negative* branch (invalid
        input → submit → the app should reject it), so the validation-error state
        is discovered; then fill *valid* data so the depth-first walk drives the
        *positive* branch. Covering both is how the generated suite catches
        validation defects instead of only happy paths.

        Returns whether the crawl still stands on ``screen`` with the controls it read there, so
        the caller may tap them (see :meth:`_kept_after_typing`; ``root``: ``screen`` is a walk's
        root, where Back may close the app)."""
        # Only drive the positive branch once the negative probe confirms we are back
        # on the form. If its submit advanced the app and we couldn't return, filling
        # here would tap this form's field coordinates on whatever screen is now
        # showing — typing into the wrong fields, or onto a destructive control the
        # current screen happens to place there. Skipping is safe: the form is mapped,
        # so a later revisit (where the probe short-circuits and reports us on the
        # form) drives the positive branch.
        if not self._probe_negative_form(result, screen):
            return False
        if not self._fill_inputs(screen, valid=True):
            return True
        return self._kept_after_typing(screen, root)

    def _kept_after_typing(self, screen: CrawlScreen, root: bool) -> bool:
        """Whether, after typing into ``screen``'s fields, the crawl still stands on ``screen`` with
        the controls it read there. Typing can turn a screen into another one: NetNewsWire's
        timeline becomes the search scope bar, and its BackButton is gone. The controls queued from
        the first read would then be tapped on that other screen — a tap at the BackButton's place
        hits the scope bar — and each recorded as what the control does. A screen whose typing
        only added or took away a hint, an error line or a field's text keeps its controls.

        Otherwise the screen is brought back: by a Close / Cancel the typing brought up (the
        search's own), else by clearing what was typed (a search field whose mic button turned
        into Clear gets its mic back), else by Back — never on an Android ``root``, where Back
        closes the app. When none gets back, False: the caller gets back to ``screen`` its own way
        (a replay, a cold launch, the tab) before tapping anything there."""
        from framework.crawler.classify import classify

        here = parse_screen(self.driver.page_source())
        if here.fingerprint == screen.fingerprint:
            return True
        gone = [
            e for e in self._own_interactive(screen) if classify(e)[0] != "input" and self._on_screen(here, e) is None
        ]
        if not gone:
            return True
        closer = next(
            (
                e
                for e in self._own_interactive(here)
                if e.enabled and e.label.strip().lower() in self._DISMISS_LABELS and self._on_screen(screen, e) is None
            ),
            None,
        )
        if closer is not None:
            self.driver.tap(*closer.center)
            self._recover()
            return self._current_fp() == screen.fingerprint
        if self._clear_inputs(here):
            here = parse_screen(self.driver.page_source())
            if here.fingerprint == screen.fingerprint:
                return True
        if screen.platform != "ios" and root:
            return False
        self.driver.back()
        self._recover()
        return self._current_fp() == screen.fingerprint

    def _clear_inputs(self, screen: CrawlScreen) -> bool:
        """Empty every text field of the app on ``screen`` with the driver's ``clear_field``, then
        dismiss the keyboard. Returns whether the driver can clear a field at all."""
        from framework.crawler.classify import classify

        clear = getattr(self.driver, "clear_field", None)
        if not callable(clear):
            return False
        for element in screen.elements:
            if self._own(element) and classify(element)[0] == "input":
                self.driver.tap(*element.center)
                clear()
        hide = getattr(self.driver, "hide_keyboard", None)
        if callable(hide):
            hide()
        return True

    def _probe_negative_form(self, result: CrawlResult, screen: CrawlScreen) -> bool:
        """Fill a form with invalid data and submit once, recording the outcome as
        a real discovered state — the error screen if the app rejects it, or the
        next screen if it wrongly advances (that *is* the validation bug). Bounded
        to once per form.

        Returns whether the form is the current screen afterwards, i.e. whether the
        caller may safely drive the positive branch by filling *this* screen's fields.
        False means the submit advanced the app and we could not get back, so the
        crawl is standing on some other screen and filling would tap stale
        coordinates."""
        if screen.fingerprint in self._neg_probed:
            return True  # probed on an earlier visit; nothing moved us, positive fill is safe
        submit = self._submit_control(screen)
        if submit is None or not self._has_input(screen):
            return True  # not a submittable form — still on this screen
        self._neg_probed.add(screen.fingerprint)
        if not self._fill_inputs(screen, valid=False):
            return True  # no strongly-typed field to make invalid; no submit tapped — still on the form
        try:
            self.driver.tap(*submit.center)
        except Exception:
            return False  # the tap raised mid-gesture; our position is unknown, don't fill blind
        result.steps += 1
        if not self._on_app():  # a probe must never strand the crawl off the app
            self._recover()
            return False  # recovered onto the app, but not necessarily back on this form
        outcome = self._read_content_screen()
        if not outcome.fingerprint:
            return False  # unreadable state — don't fill blind
        result.transitions.append(Transition(screen.fingerprint, submit, outcome.fingerprint, kind="probe"))
        if outcome.fingerprint == screen.fingerprint:
            self._note_extra_state(result, screen.fingerprint, "probe", outcome)  # the form showing its error
            return True  # rejected inline, still on the form
        result.screens.setdefault(outcome.fingerprint, outcome)  # error / next state
        self._note_screen(result, outcome.fingerprint)
        return self._go_back(screen.fingerprint)  # positive branch only if we actually landed back

    def _cancelled(self, result: CrawlResult) -> bool:
        """True when an external stop was requested (see ``should_stop``); flags the result."""
        if self._should_stop is not None and self._should_stop():
            # Partial, never silent: the kit built from this map must read as "as far as
            # we got", not as the app's real shape (see CrawlResult.ended_early).
            if not result.ended_early:
                result.ended_early = f"cancelled by the user after {len(result.screens)} screen(s)"
            _stopped(result, "cancelled")
            return True
        return False

    def _note_untried(self, result: CrawlResult, where: str, todo: Iterable[CrawlElement], money: bool) -> None:
        """A budget ran out with ``todo`` still queued on screen ``where``: put the controls of
        the app it would have tapped in the "not reached" ledger, under the budget's name. Not
        after a cancel or a device error — those already say the kit is partial."""
        if result.stop_reason not in BUDGET_STOPS:
            return
        left = sum(1 for e in todo if self._own(e) and not self._blocked(e, money_context=money))
        if left:
            result.note_gap(result.stop_reason, where=where, count=left)

    def _within_budget(self, result: CrawlResult) -> bool:
        """All three budgets: the step count, the wall clock (when set), and the
        novelty plateau (when set). Checked at every loop boundary so a slow device
        caps total run time and a saturated crawl stops instead of re-treading."""
        if self._cancelled(result):
            return False
        if result.steps >= self.max_steps:
            return _stopped(result, "step_budget")
        if time.monotonic() >= self._deadline:
            return _stopped(result, "time_budget")
        # The plateau ends the crawl only once no root has anywhere left to go (see _dfs).
        if self._plateaued(result) and not any(self._owes_navigation(result, f) for f in self._root_frames):
            return _stopped(result, "novelty_plateau")
        return True

    def _resync(
        self,
        frame: "_Frame",
        stack: List["_Frame"],
        pending: Dict[str, Deque["CrawlElement"]],
        result: CrawlResult,
        root_tab: Optional[CrawlElement] = None,
    ) -> bool:
        """Re-establish that we are standing on ``frame``'s screen. True when we are.

        A prior return-to-parent didn't land us back here, so the frame's queued coordinates
        are stale — tapping them would hit whatever is on screen now. If the screen did come
        back, or replaying its path brings it back (see :meth:`_replay_to`), carry on;
        otherwise park what this frame still owed us (so a later visit can finish it), drop the
        frame and head for its parent: by Back where Back is a way back, else by replaying the
        parent's path on the next turn.
        """
        if self._replay_to(result, stack, root_tab):
            frame.synced, self._relaunched = True, False
            return True
        if frame.todo:
            pending.setdefault(frame.fingerprint, deque()).extend(frame.todo)
        stack.pop()
        if stack:
            if self._back_leaves(result, self._current_fp(), stack):
                stack[-1].synced = False  # Back here closes the app or goes further up
            else:
                result.steps += 1
                stack[-1].synced = self._go_back(stack[-1].fingerprint)
        return False

    def _refill(
        self,
        frame: "_Frame",
        pending: Dict[str, Deque["CrawlElement"]],
        result: CrawlResult,
        exclude_nav: bool,
    ) -> bool:
        """Find this screen more to do before we call it finished. True if the queue refilled.

        Three sources, cheapest first: work parked from an earlier visit that was cut short
        here, a swipe of the screen's pager to its next page, then a scroll to reveal what sits
        below the fold.
        """
        parked = pending.pop(frame.fingerprint, None)
        if parked:
            frame.todo.extend(parked)
            return True
        if not frame.paged:
            # A pager's next page holds what no tap reaches (an onboarding passed only by swiping):
            # swipe it once its controls are tried, before scrolling for more of the page.
            frame.paged = True
            recorded = result.screens.get(frame.fingerprint)
            found = self._swipeable_pager(recorded) if recorded is not None else None
            if found is not None:
                frame.todo.append(_gesture(found, "right"))
                return True
        if frame.scrolls >= self._MAX_SCROLLS:
            return False
        frame.scrolls += 1
        result.steps += 1
        fresh = self._reveal_more(frame, exclude_nav, result)
        if not fresh:
            return False
        frame.todo.extend(fresh)
        return True

    def _resume_parked(
        self, pending: Dict[str, Deque["CrawlElement"]], screen: CrawlScreen, depth: int, via: CrawlElement
    ) -> Optional["_Frame"]:
        """A frame to finish this screen's parked work, or None when there is none.

        Work is parked when a tap carried the crawl off a screen it had not finished (a tab,
        a "home" link) and Back could not bring it back. Standing on that screen again is the
        only moment the leftovers are reachable, so pick them up rather than back out twice.
        """
        parked = pending.pop(screen.fingerprint, None)
        if not parked or depth >= self.max_depth:
            return None
        return _Frame(
            screen.fingerprint,
            parked,
            {self._element_key(e) for e in parked},
            money=self._money_screen(screen),
            via=via,
        )

    def _record_tap(
        self,
        result: CrawlResult,
        current_fp: str,
        element: CrawlElement,
        new_screen: CrawlScreen,
        anchor: Optional[CrawlElement] = None,
    ) -> Optional[CrawlScreen]:
        """Record what tapping ``element`` on ``current_fp`` opened and pass a gate it opened.
        Returns the screen the crawl carries on from — the one behind a passed gate — or None
        when the tap is to be made again: a gate came up and passing it put the crawl back on
        ``current_fp``, or — when ``current_fp`` is a tab's root and ``anchor`` that tab — on a
        tab root, from which the tab gets back (an app that rebuilds its tab scaffold on
        unlock comes back on its first tab). That is a session that locked while the crawl was
        busy (an idle timeout), not where the control leads, so no edge names the gate as its
        destination. A control that brings the gate up again on its retry does lead there, and
        is recorded. A gesture (``_Gesture``) is recorded as a ``swipe`` on its anchor."""
        # Pass a gate on this screen — a login/OTP/biometric step, OR a gate
        # that *re-appears* mid-crawl (a session expiring drops us back on
        # login). Firing here, before the seen/new split (bounded re-fire in
        # _pass_gates), is what makes re-auth work: a re-appearing login is
        # passed again, not written off as "already seen".
        retry = (current_fp, self._element_key(element))
        moved = new_screen.fingerprint != current_fp
        if moved and retry in self._relock_retried:
            self._lock_was_a_screen(result, element, new_screen.fingerprint)
        elif moved and self._clear_lock(result, new_screen, tapped=element):
            # A lock no waypoint passes came up in the tap's place and a restart cleared it: the
            # caller replays its way back here and taps the control again, and only a lock that
            # comes up again then is where the control leads.
            self._relock_retried.add(retry)
            return None
        gated = moved and self._pass_gates(new_screen)
        behind = self._read_content_screen() if gated else new_screen
        if gated and retry not in self._relock_retried:
            if behind.fingerprint == current_fp:
                self._relock_retried.add(retry)
                return None
            if anchor is not None and self._shows_bar(behind):
                # The caller re-checks where the crawl stands before tapping again.
                self._relock_retried.add(retry)
                self._reanchor(anchor, current_fp, result)
                return None
        kind = element.kind if isinstance(element, _Gesture) else "tap"
        result.transitions.append(Transition(current_fp, _anchor(element), new_screen.fingerprint, kind=kind))

        if new_screen.fingerprint == current_fp:
            return new_screen

        error = self._new_error(result.screens.get(current_fp), new_screen)
        if error:
            result.findings.append(Finding("error_screen", current_fp, _anchor(element), new_screen.fingerprint, error))

        if gated:
            if self._read_the_app(behind) and behind.fingerprint != new_screen.fingerprint:
                # Record the crossing as a synthetic gate edge (kind="gate"), labelled
                # with a control on the GATE screen — not `element`, which is the parent
                # control that led *into* the gate. kind="gate" is what stops codegen
                # replaying it as a real tap / positive journey (it uses the auth prefix
                # instead); mirrors the entry-gate crossing above.
                gate_link = next((e for e in new_screen.interactive() if self._own(e)), None)
                if gate_link is None and new_screen.elements:
                    gate_link = new_screen.elements[0]
                # Record the GATE screen itself. build_graph drops any transition whose
                # endpoint isn't in result.screens, so without this both the tap-into-gate
                # edge and the gate edge below vanish, every screen behind the gate lands
                # at depth -1 ("unreachable"), and the kit emits no tests for the whole
                # post-auth app — while coverage.md simultaneously reports it as explored.
                # Not tagged gated: the gate screen is what you reach *before* authing.
                result.screens.setdefault(new_screen.fingerprint, new_screen)
                result.transitions.append(
                    Transition(new_screen.fingerprint, gate_link or element, behind.fingerprint, kind="gate")
                )
                # Hand the behind-gate screen to the seen/new block below to record AND
                # explore — don't pre-insert it into result.screens here, or that block
                # sees it as "already seen" and backs out, mapping the whole post-auth
                # app as a single unexplored node. _note_screen still tags it gated there
                # (self._passed_gate stays True once any gate fires).
                return behind
        return new_screen

    # How many pages of one screen a pager turns through in place (pages that share a layout).
    _MAX_PAGES = 5

    def _turn_page(
        self, result: CrawlResult, frame: "_Frame", gesture: _Gesture, screen: CrawlScreen, exclude_nav: bool
    ) -> None:
        """A swipe of ``frame``'s pager that left the crawl on the same screen: pages that share one
        layout (an Android ViewPager whose pages differ only in text). When the page did turn, it is
        kept as another state of the screen (its controls belong to the screen's page object), its
        new controls are queued, and the pager is swiped again — up to ``_MAX_PAGES``. A swipe that
        changed nothing is the pager's last page, and so is one that only took something away (a
        row the swipe removed from a list is no page): a turned page shows something new. The next
        swipe is made only while the page still holds a pager the crawl may swipe
        (:meth:`_swipeable_pager`)."""
        recorded = result.screens.get(frame.fingerprint)
        if gesture.direction != "right" or recorded is None or frame.pages >= self._MAX_PAGES:
            return
        shown = {self._element_key(e) for state in self._snapshots(recorded) for e in state}
        if all(self._element_key(e) in shown for e in screen.elements) or self._swipeable_pager(screen) is None:
            return
        frame.pages += 1
        self._note_extra_state(result, frame.fingerprint, "swipe", screen)
        for element in self._own_interactive(screen, exclude_nav=exclude_nav):
            key = self._element_key(element)
            if key not in frame.seen:
                frame.seen.add(key)
                frame.todo.append(element)
        frame.todo.append(gesture)

    def _swipe_back(self, result: CrawlResult, gesture: Optional[CrawlElement], parent_fp: str) -> bool:
        """Undo ``gesture`` (the swipe that opened the screen the crawl stands on) with the reverse
        swipe, back to ``parent_fp``: Back on a pager's page closes the app more often than it turns
        the page. True when the crawl is back on ``parent_fp``; False, with nothing done, when
        ``gesture`` is a tap."""
        if not isinstance(gesture, _Gesture):
            return False
        result.steps += 1
        if not self._scroll(_REVERSE[gesture.direction]):
            return False
        if not self._on_app():
            self._recover()
            return False
        return self._current_fp() == parent_fp

    def _stayed(
        self, result: CrawlResult, frame: "_Frame", element: CrawlElement, screen: CrawlScreen, exclude_nav: bool
    ) -> None:
        """``element`` left the crawl on ``frame``'s screen, now read as ``screen``: queue what that
        made available (see :meth:`_turn_page` for a swipe, :meth:`_queue_enabled` for a tap)."""
        if isinstance(element, _Gesture):
            self._turn_page(result, frame, element, screen, exclude_nav)
        else:
            self._queue_enabled(result, frame, screen, exclude_nav)

    def _act(self, element: CrawlElement) -> bool:
        """Tap ``element``, or make the swipe it stands for. False when the driver cannot swipe."""
        if isinstance(element, _Gesture):
            return self._scroll(element.direction)
        self.driver.tap(*element.center)
        return True

    def _leave_frame(self, result: CrawlResult, stack: List["_Frame"]) -> None:
        """The top frame is finished: drop it and return to its parent's screen — by the reverse
        swipe when a swipe opened it, by a control already seen to make the move, else by Back
        (dismissing any modal). The parent frame is unsynced when that did not land on it."""
        child = stack.pop()
        if not stack:
            return
        parent_fp = stack[-1].fingerprint
        if self._swipe_back(result, child.via, parent_fp):
            stack[-1].synced = True  # a swipe opened the child: the reverse swipe left it
            return
        tapped = self._tap_way_back(result, child.fingerprint, parent_fp)
        if tapped is not None:
            stack[-1].synced = tapped
            return
        if self._closed_onto(child):
            stack[-1].synced = False  # the parent's path is replayed instead
            return
        result.steps += 1
        stack[-1].synced = self._go_back(parent_fp)
        self._note_back(result, child.fingerprint, parent_fp, stack[-1].synced)

    # Words of in-app controls that go back or close a screen, in their label or id ("Back",
    # "Navigate up", Compose's nav.back, iOS's BackButton labelled with the previous title),
    # besides the exact _DISMISS_LABELS ("Done", "×").
    _BACK_WORDS = ("back", "navigate up", "close", "dismiss")

    def _closed_onto(self, frame: "_Frame") -> bool:
        """Whether a control that closes or goes back (Close, Done, Back, Navigate up) opened
        ``frame``'s screen. That screen lay under the one closed; it was not pushed over the frame
        below, so Back from it does not return there — on a root it closes the app (Wonderous: the
        menu's "back" closed onto a home its language switch had re-keyed as a new screen)."""
        via = frame.via
        if via is None or isinstance(via, _Gesture):
            return False
        label = via.label.strip().lower()
        words = f"{label}\n{_id_words(via.resource_id)}".lower()
        return label in self._DISMISS_LABELS or any(_label_has_token(w, words) for w in self._BACK_WORDS)

    def _root_frame(self, screen: CrawlScreen, todo: Deque[CrawlElement], synced: bool = True) -> "_Frame":
        """The frame a walk starts from on ``screen`` (see :meth:`_dfs`). ``synced``: the crawl
        stands on the screen as read; else the walk first gets back there."""
        return _Frame(
            screen.fingerprint,
            todo,
            {self._element_key(e) for e in todo},
            money=self._money_screen(screen),
            synced=synced,
        )

    def _leads_on(self, element: CrawlElement, screen: CrawlScreen) -> bool:
        """Whether ``element`` looks like it opens another screen: a tab, a button, a link or a row
        (see ``_NAVIGATION_ROLES``) — not a toggle, a field or a label."""
        from framework.crawler.classify import classify

        if isinstance(element, _Gesture) or self._toggles(element, screen):
            return False
        return self._is_primary_nav(element, screen) or classify(element)[0] in _NAVIGATION_ROLES

    def _owes_navigation(self, result: CrawlResult, frame: "_Frame") -> bool:
        """Whether a walk's root ``frame`` still holds a control of the app it may tap that looks
        like it leads somewhere (see :meth:`_leads_on`)."""
        screen = result.screens.get(frame.fingerprint)
        return screen is not None and any(
            self._own(e) and not self._blocked(e, money_context=frame.money) and self._leads_on(e, screen)
            for e in frame.todo
        )

    def _plateaued(self, result: CrawlResult) -> bool:
        """Whether ``max_novelty_gap`` steps in a row found no new screen (0 turns it off)."""
        if len(result.screens) > self._screens_high:
            self._screens_high = len(result.screens)
            self._step_at_last_new = result.steps
        return self.max_novelty_gap > 0 and result.steps - self._step_at_last_new >= self.max_novelty_gap

    def _fresh_window(self, result: CrawlResult) -> None:
        """Count the novelty gap from now: the crawl starts on a branch or walk of its own."""
        self._step_at_last_new = result.steps

    def _note_moved_on(self, result: CrawlResult, frame: "_Frame") -> None:
        """Put what ``frame`` still had to try in the ledger as ``moved_on``: the crawl left it to
        spend its budget on the rest of the app."""
        left = sum(1 for e in frame.todo if self._own(e) and not self._blocked(e, money_context=frame.money))
        if left:
            result.note_gap("moved_on", where=frame.fingerprint, count=left)

    def _move_on(self, result: CrawlResult, stack: List["_Frame"]) -> None:
        """Leave the branch above the walk's root for the root: what its screens still had to try
        goes in the ledger (``moved_on``), and the crawl goes back the way it goes back from any
        screen it is done with (see :meth:`_leave_frame`). A step that does not land where it
        should leaves the root to be stood on again (see :meth:`_resync`). Each step back is one
        of the budget's: an exhausted budget stops the way back (the walk ends there anyway)."""
        for frame in stack[1:]:
            self._note_moved_on(result, frame)
            frame.todo.clear()
        while len(stack) > 1 and self._within_budget(result):
            if not stack[-1].synced:
                del stack[1:]
                stack[0].synced = False
                break
            self._leave_frame(result, stack)

    def _dfs(
        self,
        result: CrawlResult,
        stack: List["_Frame"],
        exclude_nav: bool = False,
        root_tab: Optional[CrawlElement] = None,
        allowance: int = 0,
    ) -> bool:
        """Depth-first walk from one root screen, tapping untried elements and
        backing out of dead ends. Shared by the single-root and per-tab crawls. ``stack`` holds
        the walk's root frame, or the frames a walk cut short before left (its top frame unsynced:
        the walk first replays its way back there); ``root_tab`` is the tab whose root the walk
        starts from (see :meth:`_record_tap`).

        The novelty plateau ends a branch, not the crawl, while a root still holds a control that
        looks like it leads somewhere (see :meth:`_owes_navigation`): ChaosBank's Exchange churned
        through currency states for 25 steps while Home's Add money and See all were never tapped
        (its Transfer stays held back as moving money). The walk then leaves the branch for its
        root, or — when its root owes nothing and another walk's does — ends for that one.
        ``allowance`` (0: none) is the most steps the walk may take, its share of the budget (see
        :meth:`_explore_tabs`).

        Returns whether the walk was cut short: its allowance spent (``stack`` keeps every frame
        it was on, for a later walk to go on from), or it ended for another walk's root (``stack``
        keeps only its root; what the branch above had to try is in the ledger, ``moved_on``)."""
        root = stack[0]
        self._fresh_window(result)
        started = result.steps
        # Controls a screen still owed us when we were forced off it. Tapping a persistent
        # control (a tab, a "home" link) navigates to a screen we have already mapped, and
        # Back does not come back — so the frame we were exploring is abandoned with its
        # queue half-full, and everything it still had to offer is lost. On Sunflower that
        # cost the entire plant list: the crawl left for the "My garden" tab and never
        # returned to tap a single plant. Keyed by fingerprint, so the work is picked up
        # again the next time the crawl stands on that screen.
        pending: Dict[str, Deque[CrawlElement]] = {}

        # The walk ends when it is done, cut short for another (see _walk_cut), or out of budget.
        cut = False
        while stack and not (cut := self._walk_cut(result, stack, started, allowance)) and self._within_budget(result):
            frame = stack[-1]
            current_fp, todo = frame.fingerprint, frame.todo

            # A prior return-to-parent didn't land us back on this frame's screen, so its
            # queued coordinates are stale. Re-check the live screen before doing anything
            # with them; if we still can't get here, abandon the frame and head for its
            # parent instead of tapping (or scrolling) blind. Only runs when a go_back
            # reported failure, so the happy path pays no extra dump.
            if not frame.synced and not self._resync(frame, stack, pending, result, root_tab):
                continue

            if not todo:
                if not self._refill(frame, pending, result, exclude_nav):
                    self._leave_frame(result, stack)
                continue

            element = todo.popleft()
            if not self._may_act(result, element, current_fp, frame.money):
                continue

            alerts = self._alerts_answered()
            tapped_at = time.monotonic()
            if not self._act(element):
                continue  # a swipe the driver cannot make
            result.steps += 1

            # Left the app (opened another app / launcher / chooser) -> come back
            # and abandon this branch. Never crawl a foreign screen. Leaving by crashing is
            # a defect, not a hand-off: record it so the kit gets a test that reproduces it.
            if not self._on_app():
                self._note_left_app(result, element, current_fp)
                self._recover()
                continue

            # Read through a racing/partial UI dump (uiautomator can return an empty
            # or half-built tree right after a transition) rather than dropping the
            # screen on the first empty read.
            new_screen = self._read_content_screen()
            if not self._read_the_app(new_screen):
                self._note_no_screen(result, element, frame)
                continue
            self._relaunched = False  # the crawl stands on a screen it has just read

            retry = (current_fp, self._element_key(element))
            if self._swallowed_by_alert(alerts, current_fp, new_screen) and retry not in self._alert_retried:
                # Not a self-loop: the alert took the tap. Make it again, now that it is answered.
                self._alert_retried.add(retry)
                todo.appendleft(element)
                continue

            if new_screen.fingerprint in result.screens and self._handed_off(result, element, current_fp, tapped_at):
                frame.synced = self._current_fp() == current_fp  # the hand-off is no transition
                continue

            if new_screen.fingerprint != current_fp:
                # Navigated somewhere new — give async-loaded content a second look
                # before we fingerprint and record it.
                new_screen = self._await_content(new_screen)

            anchor = root_tab if current_fp == root.fingerprint else None
            landed = self._record_tap(result, current_fp, element, new_screen, anchor)
            if landed is None:
                todo.appendleft(element)  # a session lock got in the way: tap the control again
                frame.synced = False  # once the crawl is seen to stand on this screen again
                continue
            if new_screen.fingerprint == current_fp:
                # No navigation; keep trying elements on this screen — and the ones this made
                # available: the next page of a pager that turned in place, a control it enabled.
                self._stayed(result, frame, element, new_screen, exclude_nav)
                continue
            new_screen = landed

            if new_screen.fingerprint not in result.screens and len(stack) < self.max_depth:
                result.screens[new_screen.fingerprint] = new_screen
                self._note_screen(result, new_screen.fingerprint)
                # A terminal obstacle (paywall / update wall / CAPTCHA) is mapped
                # but never explored — don't tap Subscribe/Update (spends money /
                # leaves the app) or loop on a challenge we must not solve; record
                # it and back out to the parent.
                obstacle = terminal_obstacle(new_screen)
                if obstacle is not None:
                    result.note_gap(obstacle, _control_name(element), current_fp)
                    result.steps += 1
                    frame.synced = self._go_back(current_fp)
                    continue
                # Exercise its form both ways (invalid→error, valid). When that left the crawl off
                # the screen, its controls are tapped only once it stands there again.
                on_it = self._handle_form(result, new_screen, root=new_screen.fingerprint in self._roots)
                child = self._unlocked_first(
                    result.screens.get(current_fp), self._own_interactive(new_screen, exclude_nav=exclude_nav)
                )
                parked = pending.pop(new_screen.fingerprint, None)
                if parked:  # a previous visit was cut short here — finish what it started
                    child.extend(parked)
                stack.append(
                    _Frame(
                        new_screen.fingerprint,
                        child,
                        {self._element_key(e) for e in child},
                        money=self._money_screen(new_screen),
                        synced=on_it,
                        via=element,
                    )
                )
            else:
                if new_screen.fingerprint not in result.screens:
                    # A new screen past the depth limit: neither recorded nor explored.
                    result.note_gap("depth_limit", _control_name(element), current_fp, leads_to=new_screen.fingerprint)
                # Already seen — but if an earlier visit was cut short here, we are standing
                # on that screen again, which is the one moment its parked work is reachable.
                # Take it now instead of backing out and losing it a second time.
                resumed = self._resume_parked(pending, new_screen, len(stack), element)
                if resumed is not None:
                    stack.append(resumed)
                    continue
                if self._swipe_back(result, element, current_fp):
                    frame.synced = True  # a swipe led there: the reverse swipe came back
                    continue
                # Otherwise: don't re-explore, return to this screen. Back only where it goes
                # back: on a root (the start screen, a tab) it closes the app, and on a screen
                # below on the stack (an in-app back arrow, a segment that flips the list back)
                # it goes further up. There the path to this screen is replayed instead.
                if self._back_leaves(result, new_screen.fingerprint, stack):
                    frame.synced = self._replay_to(result, stack, root_tab)
                    continue
                result.steps += 1
                frame.synced = self._go_back(current_fp)
                self._note_back(result, new_screen.fingerprint, current_fp, frame.synced)
        return self._end_walk(result, stack, pending, cut)

    def _walk_cut(self, result: CrawlResult, stack: List["_Frame"], started: int, allowance: int) -> bool:
        """Whether the walk on ``stack`` (begun at step ``started``) ends here for another walk: it
        has spent its ``allowance``, or the plateau came while its root owes nothing that looks like
        it leads somewhere and another walk's root does. A plateau while some root owes such a
        control ends only the branch: the crawl leaves it for the walk's root (see :meth:`_move_on`)
        and counts the novelty gap afresh."""
        if allowance and result.steps - started >= allowance:
            return True
        if self._plateaued(result) and any(self._owes_navigation(result, f) for f in self._root_frames):
            self._move_on(result, stack)
            if not self._owes_navigation(result, stack[0]):
                return True
            self._fresh_window(result)
        return False

    def _end_walk(
        self, result: CrawlResult, stack: List["_Frame"], pending: Dict[str, Deque["CrawlElement"]], cut: bool
    ) -> bool:
        """Close a walk (see :meth:`_dfs`) and return whether it was ``cut`` short. A finished walk,
        or one a budget ended, puts what it still owed in the ledger (see :meth:`_note_left_behind`).
        A cut one keeps its frames, with the work parked for them put back, and goes back down to
        its root the way the crawl leaves any screen it is done with, so the next walk starts from a
        screen that shows the tab bar — while the budget lasts: max_steps is a cap, and a crawl out
        of budget walks nothing after it."""
        if not cut:
            self._note_left_behind(result, stack, pending)
            return False
        for frame in stack:
            frame.todo.extend(pending.pop(frame.fingerprint, ()))
        for fingerprint, parked in pending.items():
            self._note_moved_on(result, _Frame(fingerprint, parked, set()))
        path = list(stack)
        while len(path) > 1 and path[-1].synced and self._within_budget(result):
            self._leave_frame(result, path)
        return True

    def _note_left_behind(
        self, result: CrawlResult, stack: List["_Frame"], pending: Dict[str, Deque["CrawlElement"]]
    ) -> None:
        """What one depth-first walk still owed when it ended, in the "not reached" ledger:
        queued on the frames a budget cut short (under the budget's name), or parked on a
        screen the crawl never got back to (``lost_navigation``)."""
        for frame in stack:
            self._note_untried(result, frame.fingerprint, frame.todo, frame.money)
        for fingerprint, parked in pending.items():
            if stack or result.stop_reason in BUDGET_STOPS:
                self._note_untried(result, fingerprint, parked, False)
                continue
            money = self._money_screen(result.screens[fingerprint]) if fingerprint in result.screens else False
            left = sum(1 for e in parked if self._own(e) and not self._blocked(e, money_context=money))
            if left:
                result.note_gap("lost_navigation", where=fingerprint, count=left, after_restart=_last_restart(result))

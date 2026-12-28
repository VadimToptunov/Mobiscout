"""
Shared identifier-casing helpers for emitters.

Every emitter needs to turn a suite/case name into a language-appropriate
identifier (snake_case file, PascalClass, camelMethod, kebab-file). These were
copy-pasted across ~7 emitter modules; centralise them so the casing rules have
one definition.
"""

from __future__ import annotations

import re

# Everything that cannot appear inside an identifier. Screen and case titles
# reach the emitters as the app wrote them ("Checkout (guest)", "btn.confirm"),
# so they are split on these characters instead of being copied into a name.
_NON_IDENT = re.compile(r"[^0-9A-Za-z]+")


def _no_leading_digit(name: str) -> str:
    """Prefix an underscore when an identifier would start with a digit.

    "2FA Setup" / "4G" / "5G" are ordinary screen titles, but ``public void
    2faSetup()`` and ``fun 2faSetup()`` are rejected by javac and kotlinc — the
    whole generated kit then fails to compile.
    """
    return f"_{name}" if name[:1].isdigit() else name


def snake(name: str) -> str:
    """``LoginFlow`` / ``Login flow`` -> ``login_flow``."""
    out = []
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0 and not name[i - 1].isupper():
            out.append("_")
        out.append(ch.lower())
    return _no_leading_digit(_NON_IDENT.sub("_", "".join(out)).strip("_"))


def kebab(name: str) -> str:
    """``LoginFlow`` -> ``login-flow``."""
    out = []
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0 and not name[i - 1].isupper():
            out.append("-")
        out.append(ch.lower())
    return "".join(out).replace(" ", "-").replace("_", "-")


def camel(name: str) -> str:
    """``login_flow`` / ``login-flow`` -> ``loginFlow``."""
    parts = [p for p in _NON_IDENT.split(name) if p]
    if not parts:
        return "test"
    return _no_leading_digit(parts[0] + "".join(p.capitalize() for p in parts[1:]))


def pascal(name: str) -> str:
    """``login_flow`` / ``login flow`` -> ``LoginFlow``."""
    parts = [p for p in _NON_IDENT.split(name) if p]
    return _no_leading_digit("".join(p[:1].upper() + p[1:] for p in parts)) or "Generated"


def ua_escape(value: str) -> str:
    """Escape a value for embedding inside a UiAutomator expression string.

    UiAutomator selectors are strings like ``new UiSelector().text("...")`` that
    are *themselves* embedded in a host-language string literal (Python/Java/
    Kotlin/JS). The value therefore lives in two nested string contexts; this
    escapes the inner (UiAutomator) layer — backslash and double-quote — so a
    value such as ``he said "hi"`` cannot produce an unbalanced expression that
    Appium mis-parses. The host-language literal is escaped separately by
    ``py_str``/``java_str``/``kotlin_str``/``js_str``.
    """
    return value.replace("\\", "\\\\").replace('"', '\\"')


def ios_text_xpath(value: str) -> str:
    """An iOS-safe XPath that locates an element by its visible label / name.

    iOS/XCUITest has no UiAutomator ``text()`` strategy, so a ``TEXT`` selector
    must be rendered as an XPath matching the element's ``@label`` or ``@name``.
    Mirrors ``framework.crawler.to_codegen._xpath_by_label`` (used for the iOS
    text *fallback*) so the primary and fallback text locators agree.

    Quote-safe: uses whichever quote the value lacks, or ``concat()`` if it has
    both. The result is a plain XPath string; each language's own literal
    escaper wraps it for its host syntax.
    """
    lit = _xpath_string(value)
    return f"//*[@label={lit} or @name={lit}]"


def android_text_xpath(value: str) -> str:
    """An XPath that locates an Android element by its exact visible text (``@text``) — what
    ``new UiSelector().text(...)`` matches, through a strategy no Appium client deprecates.
    Quote-safe as :func:`ios_text_xpath`."""
    return f"//*[@text={_xpath_string(value)}]"


def android_text_contains_xpath(value: str) -> str:
    """An XPath that finds the Android element whose visible text contains ``value`` — what
    ``new UiSelector().textContains(...)`` matches. Quote-safe as :func:`ios_text_xpath`."""
    return f"//*[contains(@text, {_xpath_string(value)})]"


def _xpath_string(value: str) -> str:
    """``value`` as an XPath string literal: in whichever quote it lacks, or ``concat()`` if it
    has both."""
    if '"' not in value:
        return f'"{value}"'
    if "'" not in value:
        return f"'{value}'"
    pieces = value.split('"')  # contains both quote kinds — build a concat() literal
    return "concat(" + ", '\"', ".join(f'"{p}"' for p in pieces) + ")"


# An id naming an app's tab bar (``tabBar.card``, ``bottom_navigation_home``).
TAB_BAR_ID = re.compile(r"tab[._-]?bar|bottom[._-]?nav", re.IGNORECASE)

# An Android view id's package prefix (``de.danoeh.antennapod:id/``).
_ANDROID_ID_PREFIX = re.compile(r"^[\w.]+:id/")


def screen_name(title: str) -> str:
    """A screen's title as prose names the screen: "Queue screen", and "Configure home screen" —
    never "Configure home screen screen"."""
    return title if title.lower().endswith(" screen") else f"{title} screen"


def id_words(ident: str) -> str:
    """An id (a resource id, a testTag, a list's id prefix) as the words in it: its namespace (the
    screen it is on) dropped, the rest read last part first, camelCase and underscores split —
    ``home.notificationsBell`` -> "notifications bell", ``markets.segment.stocks`` -> "stocks
    segment", ``tabBar.portfolio`` -> "portfolio tab", ``de.pkg:id/filter_chips`` -> "filter chips"."""
    parts = [p for p in re.split(r"[.:/]", _ANDROID_ID_PREFIX.sub("", ident)) if p]
    tab = len(parts) > 1 and bool(TAB_BAR_ID.search(parts[0]))
    words = [
        w if w.isupper() else w.lower()
        for part in reversed(parts[1:] if len(parts) > 1 else parts)
        for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", part)
    ]
    return " ".join(words + (["tab"] if tab else [])) or ident

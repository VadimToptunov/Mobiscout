"""
Shared Python rendering helpers.

The mapping from the abstract IR (selector strategies) onto the Appium Python
client is identical whether we emit an imperative pytest module or BDD step
definitions. Keeping it here lets both emitters share one source of truth for
"how a locator looks in Python", so the two output styles can never drift.
"""

from __future__ import annotations

from typing import List, Tuple

from framework.codegen.emitters._bdd_common import collect_targets, target_key  # noqa: F401
from framework.codegen.emitters._escape import make_escaper
from framework.codegen.ir import Selector, SelectorStrategy, TestModel
from framework.codegen.emitters._naming import ios_text_xpath, ua_escape
from framework.codegen.keys import keycode  # noqa: F401  (re-exported for emitter filters)

# Abstract strategy -> AppiumBy member used in generated Python code.
APPIUM_BY = {
    SelectorStrategy.ID: "AppiumBy.ID",
    SelectorStrategy.ACCESSIBILITY_ID: "AppiumBy.ACCESSIBILITY_ID",
    SelectorStrategy.XPATH: "AppiumBy.XPATH",
    SelectorStrategy.CLASS_NAME: "AppiumBy.CLASS_NAME",
    # Android text -> uiautomator selector; readable and stable enough for v1.
    # iOS has no UiAutomator; a TEXT selector is rendered as an XPath-by-label
    # instead (see by_value / locator_value), so this entry is Android-only.
    SelectorStrategy.TEXT: "AppiumBy.ANDROID_UIAUTOMATOR",
    # Flutter Route B — appium-flutter-integration-driver finders. These AppiumBy
    # members carry the W3C strategy strings "-flutter key" / "-flutter semantics
    # label" / "-flutter text" / "-flutter type"; the raw value needs no wrapping.
    SelectorStrategy.FLUTTER_KEY: "AppiumBy.FLUTTER_INTEGRATION_KEY",
    SelectorStrategy.FLUTTER_SEMANTICS: "AppiumBy.FLUTTER_INTEGRATION_SEMANTICS_LABEL",
    SelectorStrategy.FLUTTER_TEXT: "AppiumBy.FLUTTER_INTEGRATION_TEXT",
    SelectorStrategy.FLUTTER_TYPE: "AppiumBy.FLUTTER_INTEGRATION_TYPE",
}


# The Android keycode table + `keycode` filter live in framework.codegen.keys
# (single source of truth); `keycode` is re-exported above for the emitters that
# register it as a Jinja filter.


# Python double-quoted string literal, safely escaped. Control characters
# (newline/tab/cr) are escaped too, or an element's multi-line text (common in
# Jetpack Compose paragraphs) would break the literal.
py_str = make_escaper('"')


def locator_value(sel: Selector, platform: str = "android") -> str:
    """Produce the locator value string as it should appear in Python."""
    if sel.strategy is SelectorStrategy.TEXT:
        if platform == "ios":
            # iOS has no UiAutomator text() strategy — match @label/@name by XPath.
            return py_str(ios_text_xpath(sel.value))
        # ua_escape handles the inner UiAutomator string layer; py_str the outer
        # Python literal (two nested string contexts).
        return py_str(f'new UiSelector().text("{ua_escape(sel.value)}")')
    return py_str(sel.value)


def by_value(sel: Selector, platform: str = "android") -> str:
    """Render a ``(AppiumBy.X, "value")`` tuple for the _find helper."""
    strategy = SelectorStrategy.XPATH if (sel.strategy is SelectorStrategy.TEXT and platform == "ios") else sel.strategy
    return f"({APPIUM_BY[strategy]}, {locator_value(sel, platform)})"


def locator_chain(sel: Selector, platform: str = "android") -> str:
    """Render ``primary, [fallback, ...]`` flattened to a single list literal:
    ``[(AppiumBy.ID, "x"), (AppiumBy.XPATH, "//y")]`` — primary first."""
    items: List[str] = [by_value(sel, platform)] + [by_value(fb, platform) for fb in sel.fallbacks]
    return "[" + ", ".join(items) + "]"


def collect_locators(model: TestModel) -> List[Tuple[str, str]]:
    """(target_key, python locator_chain) for every selector in the model.
    Targets/ordering come from the shared BDD helper; only the rendering of the
    chain is Python-specific."""
    platform = model.platform.value
    return [(key, locator_chain(sel, platform)) for key, sel in collect_targets(model)]


# The one-time code a kit types for an authenticator gate (Step.otp): RFC 6238 — HMAC-SHA1 over
# the 30-second counter, 6 digits — from the base32 secret the test reads at run time. Rendered
# into the test module (standard library only), so the kit needs no TOTP package.
TOTP_CODE = '''\
def _totp(secret, epoch_seconds):
    """The current one-time code (RFC 6238: HMAC-SHA1, 30 s, 6 digits) for a base32 secret."""
    import base64
    import hashlib
    import hmac
    import struct

    key = "".join(c for c in secret.upper() if not c.isspace() and c not in "=-")
    key = base64.b32decode(key + "=" * (-len(key) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(epoch_seconds) // 30), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return "%06d" % ((struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1000000)
'''


# A sign-in value the kit's tests read (Step.env) when it is not set in the environment: the
# kit's ``.env``, which holds the values the crawl signed in with. Found by walking up from the
# test file, so it is read whatever directory the tests are run from. A tiny KEY=VALUE reader
# (whole-line ``#`` comments, blank lines, CRLF, '...' literal, "..." with backslash escapes),
# standard library only, so the kit needs no dotenv package.
DOTENV_CODE = r'''def _dotenv(name):
    """``name``'s value in the kit's ``.env`` (the nearest one above this file), or None."""
    import pathlib
    import re

    here = pathlib.Path(__file__).resolve().parent
    for folder in (here, *here.parents):
        if (folder / ".env").is_file():
            lines = (folder / ".env").read_text(encoding="utf-8").splitlines()
            break
    else:
        return None
    for line in lines:
        key, eq, value = line.strip().partition("=")
        if key.startswith("#") or not eq or key.strip() != name:
            continue
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] == "'":
            return value[1:-1]
        if len(value) > 1 and value[0] == value[-1] == '"':
            return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), value[1:-1])
        return value
    return None
'''

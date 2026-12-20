"""
Shared JavaScript rendering helpers (WebdriverIO mobile selectors).

Maps the abstract IR selector strategies onto WebdriverIO's documented mobile
selector strings. Resource id / class name / text all go through Android
uiAutomator so the mapping is unambiguous and provably correct (no guessing at
shorthand prefixes); accessibility id and xpath use WebdriverIO's native
``~`` and raw-xpath forms.

Extracted so an imperative spec emitter and a future Cucumber.js (BDD) emitter
share one definition of "how a locator looks in WebdriverIO".
"""

from __future__ import annotations

from framework.codegen.emitters._escape import make_escaper
from framework.codegen.ir import FLUTTER_STRATEGIES, Selector, SelectorStrategy, unsupported_flutter
from framework.codegen.emitters._naming import ios_text_xpath, ua_escape

# Single-quoted JS string literal, safely escaped. Single quotes keep the common
# double-quoted uiAutomator expressions readable.
js_str = make_escaper("'")


def _wdio_selector(sel: Selector, platform: str = "android") -> str:
    """The raw WebdriverIO selector string for one selector (pre-escaping)."""
    s = sel.strategy
    if s in FLUTTER_STRATEGIES:
        raise unsupported_flutter("The WebdriverIO kit")
    if s is SelectorStrategy.ACCESSIBILITY_ID:
        return f"~{sel.value}"
    if s is SelectorStrategy.XPATH:
        return sel.value
    if s is SelectorStrategy.ID:
        return f'android=new UiSelector().resourceId("{ua_escape(sel.value)}")'
    if s is SelectorStrategy.CLASS_NAME:
        return f'android=new UiSelector().className("{ua_escape(sel.value)}")'
    if s is SelectorStrategy.TEXT:
        # iOS has no UiAutomator text() strategy — match @label/@name by XPath
        # (a leading "/" is WebdriverIO's native xpath selector form).
        if platform == "ios":
            return ios_text_xpath(sel.value)
        return f'android=new UiSelector().text("{ua_escape(sel.value)}")'
    raise ValueError(f"Unsupported selector strategy for WebdriverIO: {s}")


def selector_array(sel: Selector, platform: str = "android") -> str:
    """Render ``['primary', 'fallback', ...]`` as a JS array literal."""
    items = [js_str(_wdio_selector(sel, platform))] + [js_str(_wdio_selector(fb, platform)) for fb in sel.fallbacks]
    return "[" + ", ".join(items) + "]"


# The one-time code a kit types for an authenticator gate (Step.otp): RFC 6238 — HMAC-SHA1 over
# the 30-second counter, 6 digits — from the base32 secret the test reads at run time. Rendered
# into the test file (Node's crypto), so the kit needs no TOTP package.
TOTP_CODE = """\
// The current one-time code (RFC 6238: HMAC-SHA1, 30 s, 6 digits) for a base32 secret.
function totp(base32Secret, epochSeconds) {
    const key = [];
    let buffer = 0;
    let bits = 0;
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' + '234567';
    for (const c of base32Secret.toUpperCase().replace(/[\\s=-]/g, '')) {
        const v = alphabet.indexOf(c);
        if (v < 0) {
            throw new Error('The one-time-code secret is not base32.');
        }
        buffer = ((buffer << 5) | v) & 0xffff;
        bits += 5;
        if (bits >= 8) {
            key.push((buffer >> (bits - 8)) & 0xff);
            bits -= 8;
        }
    }
    const counter = Buffer.alloc(8);
    counter.writeBigUInt64BE(BigInt(Math.floor(epochSeconds / 30)));
    const h = require('crypto').createHmac('sha1', Buffer.from(key)).update(counter).digest();
    const code = (h.readUInt32BE(h[h.length - 1] & 0x0f) & 0x7fffffff) % 1000000;
    return String(code).padStart(6, '0');
}
"""


# A sign-in value the kit's tests read (Step.env) when it is not set in the environment: the
# kit's ``.env``, which holds the values the crawl signed in with. Found by walking up from the
# test file, so it is read whatever directory the tests are run from. A tiny KEY=VALUE reader
# (whole-line ``#`` comments, blank lines, CRLF, '...' literal, "..." with backslash escapes)
# rendered into the test file (Node's fs), so the kit needs no dotenv package.
DOTENV_CODE = r"""// `name`'s value in the kit's .env (the nearest one above this file), or undefined.
function dotenv(name) {
    const fs = require('fs');
    const path = require('path');
    let dir = __dirname;
    while (!(fs.existsSync(path.join(dir, '.env')) && fs.statSync(path.join(dir, '.env')).isFile())) {
        if (path.dirname(dir) === dir) {
            return undefined;
        }
        dir = path.dirname(dir);
    }
    for (const raw of fs.readFileSync(path.join(dir, '.env'), 'utf8').split('\n')) {
        const line = raw.trim();
        const eq = line.indexOf('=');
        if (line.startsWith('#') || eq < 0 || line.slice(0, eq).trim() !== name) {
            continue;
        }
        const value = line.slice(eq + 1).trim();
        if (value.length > 1 && value.startsWith("'") && value.endsWith("'")) {
            return value.slice(1, -1);
        }
        if (value.length > 1 && value.startsWith('"') && value.endsWith('"')) {
            return value.slice(1, -1).replace(/\\(.)/g, (_, c) => (c === 'n' ? '\n' : c));
        }
        return value;
    }
    return undefined;
}
"""

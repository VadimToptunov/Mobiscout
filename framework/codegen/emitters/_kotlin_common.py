"""
Shared Kotlin rendering helpers (Appium Java client v9, used from Kotlin).

Kotlin drives Appium through the same ``io.appium.java_client.AppiumBy``
factories as Java; only the surrounding syntax differs (val/fun, no semicolons,
``arrayOf(...)`` instead of ``new By[]{}``, string templates). Extracted so an
imperative and a future BDD Kotlin emitter share one locator definition.
"""

from __future__ import annotations

from framework.codegen.emitters._escape import make_escaper
from framework.codegen.ir import Selector, SelectorStrategy
from framework.codegen.emitters._naming import ios_text_xpath, ua_escape

# Abstract strategy -> AppiumBy factory method (same names as the Java client).
# TEXT maps to androidUIAutomator on Android; iOS has no such strategy and is
# rendered as an xpath() factory instead (see by_expr).
_BY_FACTORY = {
    SelectorStrategy.ID: "id",
    SelectorStrategy.ACCESSIBILITY_ID: "accessibilityId",
    SelectorStrategy.XPATH: "xpath",
    SelectorStrategy.CLASS_NAME: "className",
    SelectorStrategy.TEXT: "androidUIAutomator",
    # Flutter Route B — same java-client AppiumBy.flutter* factory methods as Java.
    SelectorStrategy.FLUTTER_KEY: "flutterKey",
    SelectorStrategy.FLUTTER_SEMANTICS: "flutterSemanticsLabel",
    SelectorStrategy.FLUTTER_TEXT: "flutterText",
    SelectorStrategy.FLUTTER_TYPE: "flutterType",
}


# Kotlin double-quoted string literal, safely escaped. ``$`` is escaped too,
# since it begins a string template in Kotlin.
kotlin_str = make_escaper('"', extra={"$": "\\$"})


def by_expr(sel: Selector, platform: str = "android") -> str:
    """Render an ``AppiumBy.x("value")`` expression for one selector."""
    if sel.strategy is SelectorStrategy.TEXT:
        if platform == "ios":
            # iOS has no UiAutomator text() — match @label/@name by XPath.
            return f"AppiumBy.xpath({kotlin_str(ios_text_xpath(sel.value))})"
        value = kotlin_str(f'new UiSelector().text("{ua_escape(sel.value)}")')
    else:
        value = kotlin_str(sel.value)
    return f"AppiumBy.{_BY_FACTORY[sel.strategy]}({value})"


def by_array(sel: Selector, platform: str = "android") -> str:
    """Render the fallbacks as a Kotlin ``arrayOf(...)`` of By (may be empty)."""
    items = ", ".join(by_expr(fb, platform) for fb in sel.fallbacks)
    return f"arrayOf({items})"


def by_list(sel: Selector, platform: str = "android") -> str:
    """Render primary + fallbacks as one ``arrayOf(...)``. For a BDD LOCATORS map."""
    items = ", ".join(by_expr(s, platform) for s in [sel, *sel.fallbacks])
    return f"arrayOf({items})"


# The one-time code a kit types for an authenticator gate (Step.otp): RFC 6238 — HMAC-SHA1 over
# the 30-second counter, 6 digits — from the base32 secret the test reads at run time. Rendered
# into the test class, so the kit needs no TOTP library (javax.crypto is on the JVM and Android).
TOTP_CODE = """\
/** The current one-time code (RFC 6238: HMAC-SHA1, 30 s, 6 digits) for a base32 secret. */
private fun totp(base32Secret: String, epochSeconds: Long): String {
    val key = java.io.ByteArrayOutputStream()
    var buffer = 0
    var bits = 0
    for (c in base32Secret.uppercase(java.util.Locale.ROOT)) {
        if (c.isWhitespace() || c == '=' || c == '-') continue
        val v = ("ABCDEFGHIJKLMNOPQRSTUVWXYZ" + "234567").indexOf(c)
        require(v >= 0) { "The one-time-code secret is not base32." }
        buffer = ((buffer shl 5) or v) and 0xFFFF
        bits += 5
        if (bits >= 8) {
            key.write((buffer shr (bits - 8)) and 0xFF)
            bits -= 8
        }
    }
    val mac = javax.crypto.Mac.getInstance("HmacSHA1")
    mac.init(javax.crypto.spec.SecretKeySpec(key.toByteArray(), "HmacSHA1"))
    val h = mac.doFinal(java.nio.ByteBuffer.allocate(8).putLong(epochSeconds / 30).array())
    val o = h[h.size - 1].toInt() and 0x0F
    val code = ((h[o].toInt() and 0x7F) shl 24) or ((h[o + 1].toInt() and 0xFF) shl 16) or
        ((h[o + 2].toInt() and 0xFF) shl 8) or (h[o + 3].toInt() and 0xFF)
    return String.format(java.util.Locale.ROOT, "%06d", code % 1_000_000)
}
"""


# A sign-in value the kit's tests read (Step.env) when it is not set in the environment: the
# kit's ``.env``, which holds the values the crawl signed in with. Found by walking up from the
# working directory (Gradle runs the tests in the project's). A tiny KEY=VALUE reader (whole-line
# ``#`` comments, blank lines, CRLF, '...' literal, "..." with backslash escapes) rendered into the
# test class, so the kit needs no dotenv library.
DOTENV_CODE = r"""/** [name]'s value in the kit's .env (the nearest one above the working directory), or null. */
private fun dotenv(name: String): String? {
    var dir: java.io.File? = java.io.File("").absoluteFile
    while (dir != null && !java.io.File(dir, ".env").isFile) dir = dir.parentFile
    if (dir == null) return null
    for (raw in java.io.File(dir, ".env").readLines(Charsets.UTF_8)) {
        val line = raw.trim()
        val eq = line.indexOf('=')
        if (line.startsWith("#") || eq < 0 || line.substring(0, eq).trim() != name) continue
        val value = line.substring(eq + 1).trim()
        if (value.length > 1 && value.startsWith("'") && value.endsWith("'")) return value.substring(1, value.length - 1)
        if (value.length > 1 && value.startsWith("\"") && value.endsWith("\"")) {
            return Regex("\\\\(.)").replace(value.substring(1, value.length - 1)) {
                if (it.groupValues[1] == "n") "\n" else it.groupValues[1]
            }
        }
        return value
    }
    return null
}
"""

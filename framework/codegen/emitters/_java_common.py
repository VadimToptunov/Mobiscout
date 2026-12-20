"""
Shared Java rendering helpers (Appium Java client v9 API).

Maps the abstract IR selector strategies onto ``io.appium.java_client.AppiumBy``
factory calls. Extracted so an imperative TestNG/JUnit emitter and a future
Cucumber-JVM (BDD) emitter share one definition of "how a locator looks in
Java" and can never drift.
"""

from __future__ import annotations

from framework.codegen.emitters._escape import make_escaper
from framework.codegen.ir import Selector, SelectorStrategy
from framework.codegen.emitters._naming import ios_text_xpath, ua_escape

# Abstract strategy -> AppiumBy factory method (returns an org.openqa.selenium.By).
# TEXT maps to androidUIAutomator on Android; iOS has no such strategy and is
# rendered as an xpath() factory instead (see by_expr).
_BY_FACTORY = {
    SelectorStrategy.ID: "id",
    SelectorStrategy.ACCESSIBILITY_ID: "accessibilityId",
    SelectorStrategy.XPATH: "xpath",
    SelectorStrategy.CLASS_NAME: "className",
    SelectorStrategy.TEXT: "androidUIAutomator",
    # Flutter Route B — appium-flutter-integration-driver finders (java-client
    # AppiumBy.flutter* factory methods, each returning an AppiumBy.FlutterBy).
    SelectorStrategy.FLUTTER_KEY: "flutterKey",
    SelectorStrategy.FLUTTER_SEMANTICS: "flutterSemanticsLabel",
    SelectorStrategy.FLUTTER_TEXT: "flutterText",
    SelectorStrategy.FLUTTER_TYPE: "flutterType",
}


# Java double-quoted string literal, safely escaped. Control characters
# (newline/tab/cr) are escaped too, or multi-line element text would break the
# literal.
java_str = make_escaper('"')


def by_expr(sel: Selector, platform: str = "android") -> str:
    """Render an ``AppiumBy.x("value")`` expression for one selector."""
    if sel.strategy is SelectorStrategy.TEXT:
        if platform == "ios":
            # iOS has no UiAutomator text() — match @label/@name by XPath.
            return f"AppiumBy.xpath({java_str(ios_text_xpath(sel.value))})"
        value = java_str(f'new UiSelector().text("{ua_escape(sel.value)}")')
    else:
        value = java_str(sel.value)
    return f"AppiumBy.{_BY_FACTORY[sel.strategy]}({value})"


def by_array(sel: Selector, platform: str = "android") -> str:
    """Render the fallbacks as a Java ``By[]`` array literal (may be empty)."""
    items = ", ".join(by_expr(fb, platform) for fb in sel.fallbacks)
    return "new By[]{" + items + "}"


def by_list(sel: Selector, platform: str = "android") -> str:
    """Render primary + fallbacks as one Java ``By[]`` array literal. Used by the
    BDD LOCATORS registry where there is no separate 'primary' argument."""
    items = ", ".join(by_expr(s, platform) for s in [sel, *sel.fallbacks])
    return "new By[]{" + items + "}"


# The one-time code a kit types for an authenticator gate (Step.otp): RFC 6238 — HMAC-SHA1 over
# the 30-second counter, 6 digits — from the base32 secret the test reads at run time. Rendered
# into the test class (a static method), so the kit needs no TOTP library.
TOTP_CODE = """\
/** The current one-time code (RFC 6238: HMAC-SHA1, 30 s, 6 digits) for a base32 secret. */
private static String totp(String base32Secret, long epochSeconds) {
    java.io.ByteArrayOutputStream key = new java.io.ByteArrayOutputStream();
    int buffer = 0;
    int bits = 0;
    for (char c : base32Secret.toUpperCase(java.util.Locale.ROOT).toCharArray()) {
        if (Character.isWhitespace(c) || c == '=' || c == '-') {
            continue;
        }
        int v = ("ABCDEFGHIJKLMNOPQRSTUVWXYZ" + "234567").indexOf(c);
        if (v < 0) {
            throw new IllegalArgumentException("The one-time-code secret is not base32.");
        }
        buffer = ((buffer << 5) | v) & 0xFFFF;
        bits += 5;
        if (bits >= 8) {
            key.write((buffer >> (bits - 8)) & 0xFF);
            bits -= 8;
        }
    }
    try {
        javax.crypto.Mac mac = javax.crypto.Mac.getInstance("HmacSHA1");
        mac.init(new javax.crypto.spec.SecretKeySpec(key.toByteArray(), "HmacSHA1"));
        byte[] h = mac.doFinal(java.nio.ByteBuffer.allocate(8).putLong(epochSeconds / 30).array());
        int o = h[h.length - 1] & 0x0F;
        int code = ((h[o] & 0x7F) << 24) | ((h[o + 1] & 0xFF) << 16) | ((h[o + 2] & 0xFF) << 8) | (h[o + 3] & 0xFF);
        return String.format(java.util.Locale.ROOT, "%06d", code % 1_000_000);
    } catch (java.security.GeneralSecurityException e) {
        throw new IllegalStateException(e);
    }
}
"""


# A sign-in value the kit's tests read (Step.env) when it is not set in the environment: the
# kit's ``.env``, which holds the values the crawl signed in with. Found by walking up from the
# working directory (Maven runs the tests in the project's). A tiny KEY=VALUE reader (whole-line
# ``#`` comments, blank lines, CRLF, '...' literal, "..." with backslash escapes) rendered into the
# test class, so the kit needs no dotenv library.
DOTENV_CODE = r"""/** {@code name}'s value in the kit's .env (the nearest one above the working directory), or null. */
private static String dotenv(String name) {
    java.nio.file.Path dir = java.nio.file.Paths.get("").toAbsolutePath();
    while (dir != null && !java.nio.file.Files.isRegularFile(dir.resolve(".env"))) {
        dir = dir.getParent();
    }
    if (dir == null) {
        return null;
    }
    java.util.List<String> lines;
    try {
        lines = java.nio.file.Files.readAllLines(dir.resolve(".env"), java.nio.charset.StandardCharsets.UTF_8);
    } catch (java.io.IOException e) {
        throw new java.io.UncheckedIOException(e);
    }
    for (String raw : lines) {
        String line = raw.trim();
        int eq = line.indexOf('=');
        if (line.startsWith("#") || eq < 0 || !line.substring(0, eq).trim().equals(name)) {
            continue;
        }
        String value = line.substring(eq + 1).trim();
        if (value.length() > 1 && value.startsWith("'") && value.endsWith("'")) {
            return value.substring(1, value.length() - 1);
        }
        if (value.length() > 1 && value.startsWith("\"") && value.endsWith("\"")) {
            return java.util.regex.Pattern.compile("\\\\(.)").matcher(value.substring(1, value.length() - 1))
                .replaceAll(m -> m.group(1).equals("n") ? "\n" : java.util.regex.Matcher.quoteReplacement(m.group(1)));
        }
        return value;
    }
    return null;
}
"""

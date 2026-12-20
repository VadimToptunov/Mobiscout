"""Canonical secret / PII detection patterns for the security subsystem.

Historically the same secret- and PII-detection regexes were re-implemented in
about six modules (the scanner, the config validator, the APK/binary
decompilers, the advanced secrets scanner and the DAST traffic analyzer) with
divergent quality — three of them even carried a buggy ``[A-Z|a-z]`` email
character class (which quietly also matches a literal ``|``).

This module is the single source of truth. It exposes:

* atomic named regex constants (the *union* of every pattern used across the
  subsystem — deduplicated where the regex text was identical, and with the
  email class fixed to ``[A-Za-z]`` in the one place it now lives), and
* per-caller pattern *groups* (dicts / spec lists) that preserve each caller's
  exact category labels and finding shape, and
* a placeholder / false-positive helper shared by the callers that need it.

Nothing here changes what any caller emits: callers keep their own finding
construction and category names, they simply source the regex text from here.
"""

import math
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- #
# Atomic patterns — shared across multiple callers (identical text collapsed).
# --------------------------------------------------------------------------- #
URL = r'https?://[^\s"\'<>]+'
IPV4 = r"\b(?:\d{1,3}\.){3}\d{1,3}\b"
# Fixed email class: the historical ``[A-Z|a-z]`` also matched a literal ``|``.
# Local part / domain bounded to the RFC 5321 maxima (64 / 253): unbounded, the local part
# re-scanned to the end of the text from every word boundary — quadratic on dotted runs.
EMAIL = r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}\b"
AWS_ACCESS_KEY_ID = r"AKIA[0-9A-Z]{16}"
GOOGLE_API_KEY = r"AIza[0-9A-Za-z\-_]{35}"
FIREBASE_DB_URL = r"[a-z0-9-]+\.firebaseio\.com"
JWT = r"eyJ[A-Za-z0-9-_]+\.eyJ[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+"
SQL_QUERY = r"(?:SELECT|INSERT|UPDATE|DELETE)\s+.+\s+(?:FROM|INTO|SET)"
CREDIT_CARD = r"\b(?:\d{4}[-\s]?){3}\d{4}\b"
SSN = r"\b\d{3}-\d{2}-\d{4}\b"

# --------------------------------------------------------------------------- #
# Assignment-style (labelled) secret patterns.
# --------------------------------------------------------------------------- #
# ``password = "..."`` style, key/value form. Shared by the APK decompiler and
# the generic string extractor.
PASSWORD_ASSIGNMENT = r'(?:password|passwd|pwd)["\s:=]+["\']?([^\s"\']{4,})["\']?'
# ``api_key = "..."`` with an explicit ``api_secret`` alias and a 20-char floor
# (APK decompiler).
API_KEY_ASSIGNMENT = r'(?:api[_-]?key|apikey|api_secret)["\s:=]+["\']?([\w\-]{20,})["\']?'
# Same idea with a 16-char floor and no ``api_secret`` alias (string extractor).
API_KEY_ASSIGNMENT_16 = r'(?:api[_-]?key|apikey)["\s:=]+["\']?([\w\-]{16,})["\']?'
# ``token``/``secret`` key/value (string extractor).
TOKEN_ASSIGNMENT = r'(?:token|secret)["\s:=]+["\']?([\w\-]{16,})["\']?'
# Word-boundary-anchored api-key variant used over network traffic (DAST).
DAST_API_KEY = r'\b(?:api[_-]?key|apikey|api_secret)["\s:=]+["\']?[\w\-]{20,}["\']?'
# Credentials leaked through a URL query string (DAST).
PASSWORD_IN_URL = r"[?&](?:password|passwd|pwd|pass)=([^&\s]+)"
# ``Authorization: Bearer <token>`` header value (DAST).
BEARER_TOKEN_HEADER = r"Bearer\s+[\w\-\.]+"

# --------------------------------------------------------------------------- #
# PEM private-key headers — three historical variants, kept distinct because
# they match subtly different key types (collapsing them would change matches).
# --------------------------------------------------------------------------- #
PRIVATE_KEY_APK = r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
PRIVATE_KEY_SCANNER = r"-----BEGIN (RSA|DSA|EC) PRIVATE KEY-----"
PRIVATE_KEY_CONFIG = r"-----BEGIN (?:RSA|DSA|EC) PRIVATE KEY-----"

# --------------------------------------------------------------------------- #
# Scanner- / config-specific quoted-literal patterns.
# --------------------------------------------------------------------------- #
SCANNER_API_KEY = r"api[_-]?key['\"]?\s*[:=]\s*['\"][a-zA-Z0-9]{20,}['\"]"
SCANNER_PASSWORD = r"password['\"]?\s*[:=]\s*['\"][^'\"]{8,}['\"]"
CONFIG_API_KEY = r'["\']([A-Za-z0-9]{32,})["\']'
CONFIG_PASSWORD = r'password\s*=\s*["\'](?!.*env|.*config)[^"\']{8,}["\']'
CONFIG_TOKEN = r'token\s*=\s*["\'][A-Za-z0-9_-]{20,}["\']'

# --------------------------------------------------------------------------- #
# Per-caller pattern groups. Each preserves its caller's exact category labels
# and ordering so the finding shape is unchanged.
# --------------------------------------------------------------------------- #

# framework/security/scanner.py :: AndroidSecurityScanner._check_hardcoded_secrets
SCANNER_SECRET_PATTERNS: Dict[str, str] = {
    "API Key": SCANNER_API_KEY,
    "AWS Key": AWS_ACCESS_KEY_ID,
    "Private Key": PRIVATE_KEY_SCANNER,
    "Password": SCANNER_PASSWORD,
}

# framework/security/config.py :: validate_no_hardcoded_secrets
CONFIG_SECRET_PATTERNS: Dict[str, str] = {
    "Potential API Key": CONFIG_API_KEY,
    "Potential AWS Key": AWS_ACCESS_KEY_ID,
    "Potential Private Key": PRIVATE_KEY_CONFIG,
    "Hardcoded Password": CONFIG_PASSWORD,
    "Potential Token": CONFIG_TOKEN,
}

# framework/security/decompile/apk.py :: APKDecompiler.SENSITIVE_PATTERNS
DECOMPILE_SENSITIVE_PATTERNS: Dict[str, str] = {
    "url": URL,
    "ip_address": IPV4,
    "api_key": API_KEY_ASSIGNMENT,
    "aws_key": AWS_ACCESS_KEY_ID,
    "google_api": GOOGLE_API_KEY,
    "firebase": FIREBASE_DB_URL,
    "password": PASSWORD_ASSIGNMENT,
    "private_key": PRIVATE_KEY_APK,
    "jwt": JWT,
    "sql_query": SQL_QUERY,
}

# framework/security/decompile/orchestrator.py :: Decompiler._extract_strings_from_bytes
EXTRACT_STRING_PATTERNS: Dict[str, str] = {
    "url": URL,
    "ip_address": IPV4,
    "api_key": API_KEY_ASSIGNMENT_16,
    "email": EMAIL,
    "password": PASSWORD_ASSIGNMENT,
    "token": TOKEN_ASSIGNMENT,
}

# framework/security/dast/traffic.py :: NetworkTrafficAnalyzer.SENSITIVE_PATTERNS
DAST_SENSITIVE_PATTERNS: Dict[str, str] = {
    "credit_card": CREDIT_CARD,
    "ssn": SSN,
    "email": EMAIL,
    "api_key": DAST_API_KEY,
    "jwt": JWT,
    "password_in_url": PASSWORD_IN_URL,
    "bearer_token": BEARER_TOKEN_HEADER,
}

# framework/security/advanced/secrets.py :: HardcodedSecretsScanner._initialize_patterns
# Spec tuples: (name, regex, risk_level_name, entropy_threshold). The scanner
# maps ``risk_level_name`` onto its RiskLevel enum so this module stays free of
# any dependency on the advanced package. Patterns are matched case-SENSITIVELY: a token format
# is defined by its case (an AWS key id is uppercase A-Z0-9 only, so ``A3tT...`` inside base64 PNG
# data is not one). A pattern keyed on a LABEL (``aws_secret_access_key``, ``password``) opts into
# case-insensitivity itself with a leading ``(?i)``.
ADVANCED_SECRET_SPECS: List[Tuple[str, str, str, float]] = [
    # AWS
    ("AWS Access Key ID", r"(?:A3T[A-Z0-9]|AKIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|ASIA)[A-Z0-9]{16}", "CRITICAL", 4.0),
    (
        "AWS Secret Access Key",
        r'(?i)(?:aws)?[_\-]?secret[_\-]?(?:access)?[_\-]?key["\'\s:=]+[A-Za-z0-9/+=]{40}',
        "CRITICAL",
        4.5,
    ),
    # Google. Google/Firebase API keys (AIza...) are designed to ship inside apps and are protected
    # by API-key restrictions, not secrecy: low (the scanner explains why). One spec per key
    # format, so an AIza key is one finding (the old "Google Maps API Key" spec duplicated it).
    ("Google API Key", GOOGLE_API_KEY, "LOW", 4.0),
    ("Google OAuth Client ID", r"[0-9]+-[a-z0-9_]{32}\.apps\.googleusercontent\.com", "MEDIUM", 3.5),
    (
        "Firebase API Key",
        r'(?i)firebase[_\-]?(?:API)?[_\-]?KEY["\'\s:=]+[A-Za-z0-9\-_]{39}',
        "LOW",
        4.0,
    ),
    # GitHub
    ("GitHub Token", r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{36,255}", "CRITICAL", 4.5),
    ("GitHub OAuth", r'(?i)github[_\-]?(?:oauth)?[_\-]?(?:token|secret)["\'\s:=]+[A-Za-z0-9_]{40}', "CRITICAL", 4.0),
    # Stripe
    ("Stripe API Key", r"(?:sk|pk)_(?:test|live)_[A-Za-z0-9]{24,}", "CRITICAL", 4.5),
    # Twilio
    ("Twilio API Key", r"SK[a-f0-9]{32}", "HIGH", 4.0),
    ("Twilio Auth Token", r'(?i)twilio[_\-]?auth[_\-]?token["\'\s:=]+[a-f0-9]{32}', "HIGH", 4.0),
    # Slack
    ("Slack Token", r"xox[baprs]-[0-9]{10,13}-[0-9]{10,13}[a-zA-Z0-9-]*", "HIGH", 4.0),
    (
        "Slack Webhook",
        r"https://hooks\.slack\.com/services/T[A-Z0-9]{8,}/B[A-Z0-9]{8,}/[A-Za-z0-9]{24}",
        "MEDIUM",
        3.5,
    ),
    # Generic tokens and keys
    ("Generic API Key", r'(?i)(?:api[_\-]?key|apikey)["\'\s:=]+[A-Za-z0-9\-_]{20,}', "HIGH", 3.5),
    ("Generic Secret", r'(?i)secret[_\-]?(?:key)?["\'\s:=]+[A-Za-z0-9\-_/+=]{16,}', "HIGH", 4.0),
    ("Bearer Token", r"[Bb]earer\s+[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+", "HIGH", 4.0),
    # Private keys (no entropy check needed)
    ("RSA Private Key", r"-----BEGIN (?:RSA )?PRIVATE KEY-----", "CRITICAL", 0.0),
    ("EC Private Key", r"-----BEGIN EC PRIVATE KEY-----", "CRITICAL", 0.0),
    ("PGP Private Key", r"-----BEGIN PGP PRIVATE KEY BLOCK-----", "CRITICAL", 0.0),
    # Database
    (
        "Database Connection String",
        r'(?i)(?:mongodb|mysql|postgres|redis)://[^"\'\s]+:[^"\'\s]+@[^"\'\s]+',
        "CRITICAL",
        3.0,
    ),
    # Passwords. The value is one quoted single-line literal (it may be wrapped onto the next line
    # after ``=``): the old ``["'\s:=]+["'][^"']{8,}`` read ``password = ""`` as the opening quote,
    # the closing quote, then the next line(s) up to some later quote — or the text between two
    # literals (``'password '),\n  TextSpan(text: '``) as the value.
    (
        "Password in Code",
        r'(?i)(?:password|passwd|pwd)["\']?[ \t]*(?::|==?)\s*@?["\'][^"\'\n]{8,}["\']',
        "HIGH",
        3.0,
    ),
    # JWT
    ("JWT Token", JWT, "MEDIUM", 4.0),
    # Mobile-specific
    ("Facebook App Secret", r'(?i)(?:facebook|fb)[_\-]?(?:app)?[_\-]?secret["\'\s:=]+[a-f0-9]{32}', "HIGH", 4.0),
]

# --------------------------------------------------------------------------- #
# Placeholder / false-positive helpers.
# --------------------------------------------------------------------------- #

# Obvious non-secret placeholder values (test data, fuzz labels, docs) that must
# never be reported as leaked credentials. Matched by *exact value*.
PLACEHOLDER_VALUES = frozenset(
    {
        "password",
        "wrong_password",
        "changeme",
        "placeholder",
        "your_password",
        "test_password",
        "dummy",
        "example",
        "sample",
        "redacted",
    }
)

# Token indicators for obvious non-secrets (test fixtures, placeholders).
# Matched on WORD BOUNDARIES so a genuine secret sitting next to words like
# "latest"/"manifest"/"greatest" is not silently dropped.
TOKEN_FP_PATTERN = re.compile(
    r"\b(?:example|test|sample|demo|fake|mock|placeholder|dummy)\b|\bx{3,}|\byour[_-]?",
    re.I,
)

# Structural placeholders (never a real secret regardless of context).
STRUCTURAL_FP_PATTERNS = [
    re.compile(r"\$\{[^}]+\}"),  # Variable substitution
    re.compile(r"%[sd]"),  # Format strings
]
# An angle-bracket placeholder (`<your-key>`) only when it is in the match itself: an HTML/XML tag
# merely next to a key (`...js?key=AIza..."></script>`, `<string name="k">sk_live_...</string>`)
# is markup around a real value, not a placeholder.
ANGLE_PLACEHOLDER = re.compile(r"<[^>]+>")


# A preference-key constant NAMES a stored setting (`PASSWORD_KEY = "user_password_pref"`); it is
# not a hardcoded password. The identifier is the signal, never the value alone: a real password
# can look like a name ("correct-horse-battery-staple"). Such a match is reported at low,
# "possible", only when the value is name-shaped AND the identifier says it is a setting name:
#   - it starts or ends with pref/prefs/preference(s): PREF_PASSWORD, authTokenPref;
#   - it is a stored field + "key": PASSWORD_KEY, TOKEN_KEY, passwordKey (not AES_KEY, secretKey);
#   - it ends in "key", names no key material (aes, secret, api, ...) and its value is a name of
#     lowercase words: onboardingSeenKey = "onboarding_seen_flag", themeModeKey = "settings.theme_mode";
#   - a constant whose value restates it, in any case style: SECRET_KEY = "secret_key",
#     KEY_PASSWORD = "password", lastModifiedKey = "lastModified" (a leading KEY_/PREF_/EXTRA_/ARG_
#     or a trailing Key dropped);
#   - a bare KEY constant holding a dotted namespace: KEY = "chaosbank.session.token".
_ASSIGNMENT = re.compile(r"""["']?([A-Za-z_$][\w$]*)["']?\s*(?::\s*[\w.<>?\[\], ]+?\s*)?[=:]\s*@?["']([^"'\n]*)["']""")
_NAME_SHAPED = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)*")
_IDENTIFIER_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_PREF_WORDS = {"pref", "prefs", "preference", "preferences"}
_STORED_FIELDS = {"password", "passwd", "pwd", "passcode", "pin", "token", "username", "user", "login", "email"}
_NAME_PREFIXES = {"key", "pref", "prefs", "extra", "arg"}
# Words that make a "...key" identifier name a credential besides the secret words of
# ``names_a_secret``: an API / access / client / app / master key (see ``names_key_material``).
_CREDENTIAL_KEY_WORDS = {"api", "access", "client", "app", "master"}
# A setting name made of lowercase words: "onboarding_seen_flag", "settings.theme_mode".
_WORDS_NAME = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z][a-z0-9]*)+")


def identifier_words(name: str) -> List[str]:
    """``name`` split into lowercase words (snake, kebab, dotted and camelCase)."""
    return [w.lower() for w in _IDENTIFIER_WORD.findall(name)]


def assignment(text: str) -> Tuple[str, str]:
    """The first ``identifier = "value"`` (or ``"key": "value"``) in ``text``; ``("", "")`` if none."""
    m = _ASSIGNMENT.search(text)
    return (m.group(1), m.group(2)) if m else ("", "")


def names_a_setting(text: str) -> bool:
    """Whether the assignment in ``text`` is a constant naming a stored setting (see above)."""
    identifier, value = assignment(text)
    words = identifier_words(identifier)
    if not words or not _NAME_SHAPED.fullmatch(value):
        return False
    if words[0] in _PREF_WORDS or words[-1] in _PREF_WORDS:
        return True
    if len(words) > 1 and words[-1] == "key" and words[-2] in _STORED_FIELDS:
        return True
    if len(words) > 1 and words[-1] == "key" and not names_key_material(identifier) and _WORDS_NAME.fullmatch(value):
        return True
    stated = words[1:] if words[0] in _NAME_PREFIXES else words
    unsuffixed = stated[:-1] if len(stated) > 1 and stated[-1] == "key" else stated
    if identifier_words(value) in (words, stated, unsuffixed):
        return True
    return identifier.isupper() and words == ["key"] and value.count(".") >= 2


# A hardcoded KEY is reported by what its VALUE looks like (SAST ``hardcoded_key``). On real apps the
# rule's ``...key = "..."`` match is mostly a key NAME: a UserDefaults / Bundle / SavedState /
# preference / analytics-param name (``lastModifiedKey = "lastModified"``, ``android:key="prefTheme"``,
# ``key = "topic-$topicId"``), an Info.plist / NSError dictionary label (``forInfoDictionaryKey:``,
# ``NSLocalizedDescriptionKey:``) or a message (``"Key: " + key``). Key material is none of those: it
# is one unbroken run of base64 / hex / base62 characters, not words, with high per-char entropy.
_KEY_MATERIAL = re.compile(r"[A-Za-z0-9+/=_.~!@#^&*?-]{8,}")
_NAME_PATH = re.compile(r"/?[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*")
_NAME_SEPARATOR = re.compile(r"[._/-]")
# Words of a name: ``IDs``/``URLs`` stay one word, so ``articleIDs`` reads as two words, not five.
_VALUE_WORD = re.compile(r"[A-Z]{2,}s?(?![a-z])|[A-Z]?[a-z]+|[A-Z]|\d+")
# An identifier ending in one of these labels what follows as a key / secret / password.
_KEY_IDENTIFIER = re.compile(r"(?:key|secret|password)$", re.IGNORECASE)
# ...unless it labels a dictionary key: a Swift/ObjC ``for...Key:`` argument (``forKey:``,
# ``forInfoDictionaryKey:``) or an Apple framework userInfo key (``NSLocalizedDescriptionKey``).
_KEY_LABEL = re.compile(r"for[A-Z]\w*|(?:NS|UI|CF)[A-Z]\w*Key")
# Words that make an identifier name a secret (``aesKey``, ``clientSecret``, ``DB_PASSWORD``), as
# opposed to naming a stored value (``statusKey``, ``iosKey``, ``SCROLL_POSITION_KEY``).
_SECRET_WORDS = (
    "secret",
    "password",
    "passwd",
    "passphrase",
    "private",
    "encrypt",
    "cipher",
    "hmac",
    "signing",
    "token",
)
_SHORT_SECRET_WORDS = {"pwd", "aes", "des", "rsa", "crypto"}
# Test sources: ``src/test/``, ``src/androidTest/``, SwiftPM ``Tests/``, ``FooTests/``, ``__tests__/``;
# ``FooTests.swift``, ``test_foo.py``, ``foo_test.go``. A singular ``Test`` / ``Spec`` suffix is a
# production name too (an ``ABTest/`` feature folder, ``SpeedTest.kt``, ``EncryptionSpec.kt``): a JUnit
# ``FooTest.java`` is test code by its ``src/test/`` source set, not by its name.
_TEST_DIR = re.compile(r"(?:^|/)(?:tests?|\w*Tests|androidTest\w*|__tests__|spec)/")
_TEST_FILE = re.compile(r"(?:^|/)(?:\w+Tests|test_\w+|\w+_test)\.\w+$")


def shannon_entropy(value: str) -> float:
    """Shannon entropy of ``value`` in bits per character."""
    if not value:
        return 0.0
    return -sum(n / len(value) * math.log2(n / len(value)) for n in (value.count(c) for c in set(value)))


def is_name_like(value: str) -> bool:
    """Whether ``value`` reads as a NAME: words joined by ``. _ - /`` or camelCase
    (``group.com.app.widget``, ``lastModified``, ``readerAPIKey``, ``scroll_position``, ``/var/data``),
    not random characters. Random base62 breaks into one-letter words and scattered digits, and
    random base32 / uppercase (``AKIAIOSFODNN7EXAMPLE``) into long all-caps runs glued to other words
    (an all-caps word longer than an acronym is a name only as its own segment: ``SKIP_TESTS``)."""
    if not _NAME_PATH.fullmatch(value):
        return False
    letters: List[str] = []
    for segment in _NAME_SEPARATOR.split(value.lstrip("/")):
        words = _VALUE_WORD.findall(segment)
        if sum(w.isdigit() for w in words) > 1:
            return False
        alpha = [w for w in words if not w.isdigit()]
        # One-letter words only lead a segment (iPhone, xOffset, v2).
        if any(len(w) == 1 for w in alpha[1:]):
            return False
        if len(words) > 1 and any(w.isupper() and len(w.rstrip("s")) > 5 for w in alpha):
            return False
        letters += alpha
    return not letters or sum(map(len, letters)) / len(letters) >= 3


# A raw cipher key written as a string literal (``SecretKeySpec(KEY.getBytes(), "AES")``): an AES-128/
# 192/256 key is 16/24/32 characters, words or not (``"MySecretKey12345"``, ``"1234567890123456"``).
_CIPHER_KEY_LENGTHS = (16, 24, 32)
_HEX_KEY = re.compile(r"(?:[0-9a-fA-F]{2}){8,}")
# A template is a name, not a key: ``"topic-$topicId"``, ``"item-${id}"``, ``"\\(id)"``, ``"%@"``.
_TEMPLATE = re.compile(r"\$\{|\$[a-z_]|\\\(|%[@sdif]|\{\w*\}")


def is_raw_cipher_key(value: str) -> bool:
    """Whether ``value`` reads as a raw cipher key even though it is not random (OWASP MSTG /
    InsecureBankv2 ``key = "This is the super secret key 123"``): a hex string of 16+ digits, or an
    AES-length literal that is not a template, a plain name (``selectedLanguage``,
    ``dark_theme_cfg_1``) or a message (one with spaces is a key only if it names a secret)."""
    if _TEMPLATE.search(value):
        return False
    if _HEX_KEY.fullmatch(value):
        return True
    if len(value) not in _CIPHER_KEY_LENGTHS:
        return False
    if any(c.isspace() for c in value):
        return names_a_secret(value)
    plain_name = is_name_like(value) and (not any(c.isdigit() for c in value) or bool(_NAME_SEPARATOR.search(value)))
    return not plain_name


def looks_like_key_material(value: str) -> bool:
    """Whether a quoted value looks like a key / secret: one unbroken run of key characters (no
    whitespace, interpolation, format specifiers or URL), not all digits, not a name, high entropy."""
    return (
        bool(_KEY_MATERIAL.fullmatch(value))
        and not value.isdigit()
        and not is_name_like(value)
        and shannon_entropy(value) >= 3.0
    )


def names_a_key(identifier: str) -> bool:
    """Whether ``identifier`` labels a key/secret/password value (and is not a dictionary-key label)."""
    return bool(_KEY_IDENTIFIER.search(identifier)) and not _KEY_LABEL.fullmatch(identifier)


def names_a_secret(identifier: str) -> bool:
    """Whether ``identifier`` names a secret (``aesKey``, ``clientSecret``, ``PASSWORD_KEY``), not
    just any key (``statusKey``, ``iosKey``)."""
    lowered = identifier.lower()
    return any(w in lowered for w in _SECRET_WORDS) or bool(_SHORT_SECRET_WORDS & set(identifier_words(identifier)))


def names_key_material(identifier: str) -> bool:
    """Whether a "...key" ``identifier`` names key material (``aesKey``, ``signingKey``, ``apiKey``,
    ``clientKey``), not a stored setting (``onboardingSeenKey``, ``themeModeKey``)."""
    return names_a_secret(identifier) or bool(_CREDENTIAL_KEY_WORDS & set(identifier_words(identifier)))


def assignments(text: str) -> List[Tuple[str, str]]:
    """Every ``identifier = "value"`` (or ``"key": "value"``, ``label: "value"``) in ``text``."""
    return [(m.group(1), m.group(2)) for m in _ASSIGNMENT.finditer(text)]


def is_test_path(path: str) -> bool:
    """Whether ``path`` is test code (a test source set / directory, or a test-named file). Pass the
    path below the scan root (``path_below``): the directories above it are not the project's."""
    posix = path.replace("\\", "/")
    return bool(_TEST_DIR.search(posix) or _TEST_FILE.search(posix))


def path_below(path: Path, root: Optional[Path]) -> str:
    """``path`` relative to the scan ``root`` (its file name when there is no root, or it is not
    below it), so a checkout under ``~/tests/`` or ``~/work/UITests/`` is not judged test code."""
    try:
        return path.relative_to(root).as_posix() if root is not None else path.name
    except ValueError:
        return path.name


def is_google_api_key(value: str) -> bool:
    """Whether ``value`` is a Google/Firebase API key (``AIza...``), public by design."""
    return bool(re.fullmatch(GOOGLE_API_KEY, value))


def is_placeholder_value(value: str) -> bool:
    """Return True when ``value`` is an obvious non-secret placeholder token."""
    return value.lower() in PLACEHOLDER_VALUES


def is_false_positive(match: str, context: str) -> bool:
    """Return True when a matched secret is likely a false positive.

    Token indicators ("test", "demo", ...) are matched on word boundaries so an
    unrelated longer word ("latest", "manifest", "greatest") near a real secret
    does not suppress it. ``context`` is expected to be a narrow window around
    the match, not a wide span.
    """
    if TOKEN_FP_PATTERN.search(match) or TOKEN_FP_PATTERN.search(context):
        return True
    if ANGLE_PLACEHOLDER.search(match):
        return True

    for fp_pattern in STRUCTURAL_FP_PATTERNS:
        if fp_pattern.search(match) or fp_pattern.search(context):
            return True

    return False

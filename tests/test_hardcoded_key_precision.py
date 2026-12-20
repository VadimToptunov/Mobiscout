"""Hardcoded-key / secret precision (corpus run on NetNewsWire, AntennaPod, Now in Android, Wonderous).

Every fixture below is a minimal synthetic copy of a pattern that was reported on those apps:

- SAST ``hardcoded_key`` was CRITICAL on every ``...Key = "..."`` line: setting-name constants
  (camelCase too), ``forInfoDictionaryKey:`` / ``NSLocalizedDescriptionKey:`` labels, ``key:``
  arguments, enum raw values, preference XML, log text and test fixtures. It now reports a key by
  what the VALUE looks like (key material, not a name or message) and by whether the identifier
  names a secret; test code is low.
- The secrets scanner matched every pattern case-insensitively, so the uppercase-only AWS key-id
  format matched lowercase base64 PNG data; and a key-shaped window inside a base64 blob / data URI
  is not a key.
- "Password in Code" read ``password = ""`` across the newline into the next line.
- The APK scan located a hardcoded password at "Source code" and counted SDK doc comments and
  field-name constants as passwords.
"""

import base64
import textwrap
import zipfile

import pytest

from framework.security import patterns
from framework.security.advanced.base import RiskLevel
from framework.security.advanced.secrets import HardcodedSecretsScanner
from framework.security.sast.base import Severity, VulnerabilityType
from framework.security.sast.crypto import CryptoAnalyzer
from framework.security.scanner import AndroidSecurityScanner

# Random-looking fake key material, assembled at runtime so no key-shaped literal sits in the repo
# (push protection scans literals; none of these is a real credential).
_RANDOM_43 = "dQ7xZr2Kp9LwVb4N" + "cT8mHs1YgF6jUe3RaX0iOkEq5Bn"
_RANDOM_40 = "wJ8rXUtnFEMI" + "/K7MDENG+bPxRfiCYq2NvBw9Lk3Z"


def _write(tmp_path, rel, code):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(code).lstrip("\n"), encoding="utf-8")
    return path


def _keys(path):
    return [f for f in CryptoAnalyzer().analyze(path) if f.vulnerability_type == VulnerabilityType.HARDCODED_KEY]


# --------------------------------------------------------------------------- SAST hardcoded_key


@pytest.mark.parametrize(
    "name, line",
    [
        # UserDefaults / SavedState / notification key-name constants, camelCase and UPPER_SNAKE.
        ("Settings.swift", 'private static let lastModifiedKey = "lastModified"'),
        ("Account.swift", 'public static let statusKey = "statusKey"'),
        ("Widget.swift", 'let appGroupKey = "group.com.example.reader.widget"'),
        ("Widget.swift", 'let counterKey = "discoveredCounter"'),
        ("Cache.swift", 'private static let didMigrateKey = "didMigrateImageCache-2026-10-27"'),
        ("Prefs.swift", 'let appcastDefaultsKey = "SUFeedURL"'),
        ("Images.swift", 'public static let articleIDsKey = "articleIDs"'),
        ("Notifier.kt", 'const val DEEP_LINK_ITEM_ID_KEY = "linkedItemId"'),
        ("Queue.java", 'private static final String GROUP_KEY = "com.example.reader.EPISODES";'),
        ("ViewModel.kt", 'private val selectedTopicIdKey = "selectedTopicIdKey"'),
        # Info.plist / NSError dictionary labels and argument labels.
        ("Defaults.swift", 'let org = Bundle.main.object(forInfoDictionaryKey: "OrganizationIdentifier") as! String'),
        (
            "Refresher.swift",
            'NSError(domain: "R", code: 0, userInfo: [NSLocalizedDescriptionKey: "Refresh interrupted"])',
        ),
        ("Encoding.swift", 'guard let r = find(input, key: "encoding", start: i, end: e) else {'),
        # Enum raw value restating a non-secret case name.
        ("Credentials.swift", 'case readerAPIKey = "readerAPIKey"'),
        # Compose item key / analytics param name (Kotlin named argument `key`), with interpolation.
        ("Search.kt", 'key = "topic-$topicId",'),
        ("Analytics.kt", 'Param(key = "dark_theme_config", value = configName),'),
        # Preference XML and checkstyle messages.
        ("prefs.xml", '<SwitchPreferenceCompat android:key="prefShowPreview" />'),
        ("checkstyle.xml", '<message key="name.invalidPattern" value="Name must match"/>'),
        # Log text and a regex.
        ("Reader.java", 'Log.d(TAG, "Key: " + key + ", value: " + value);'),
        ("Reader.java", 'private static final String CHAPTER_KEY = "chapter\\\\d\\\\d\\\\d.*";'),
    ],
)
def test_key_names_labels_and_messages_are_not_hardcoded_keys(tmp_path, name, line):
    assert _keys(_write(tmp_path, name, line + "\n")) == []


@pytest.mark.parametrize(
    "line",
    [
        'case oauthAccessTokenSecret = "oauthAccessTokenSecret"',
        'private static final String PREF_PROXY_PASSWORD = "prefProxyPassword";',
        'public static final String KEY_PASSWORD = "password";',
    ],
)
def test_a_secret_named_setting_constant_is_low_possible(tmp_path, line):
    keys = _keys(_write(tmp_path, "Prefs.java", line + "\n"))
    assert [(f.severity, f.metadata) for f in keys] == [(Severity.LOW, {"confidence": "possible"})]


@pytest.mark.parametrize(
    "rel, line",
    [
        (
            "Modules/Account/Tests/AccountTests/CredentialsTest.swift",
            'Credentials(username: "u", secret: "hardpasswd")',
        ),
        ("app/src/test/java/com/example/RequestBuilderTest.java", 'String password = "fixturePass";'),
        ("Tests/HMACTests.swift", f'let signingKey = "{_RANDOM_43}"'),
    ],
)
def test_keys_in_test_code_are_low(tmp_path, rel, line):
    keys = _keys(_write(tmp_path, rel, line + "\n"))
    assert [(f.severity, f.title) for f in keys] == [(Severity.LOW, "Hardcoded key in test code")]


@pytest.mark.parametrize(
    "line",
    [
        f'private const val unsplashSecretKey = "{_RANDOM_43}"',  # the shape of Wonderous's real secret
        f'static let clientSecret = "{_RANDOM_43}"',
        'let aesKey = "0123456789abcdef0123"',  # hex
        f'let key = "{_RANDOM_40}"',  # base64 under a bare key
        f'"api_secret": "{_RANDOM_43}"',
        'val DB_PASSWORD = "correct-horse-battery-staple"',  # a word-like password under a secret name
        'String password = "hunter2hunter2";',
    ],
)
def test_real_hardcoded_keys_stay_critical(tmp_path, line):
    keys = _keys(_write(tmp_path, "Keys.kt", line + "\n"))
    assert [f.severity for f in keys] == [Severity.CRITICAL]


def test_the_most_severe_assignment_on_a_line_wins(tmp_path):
    line = f'register(nameKey = "displayName", secretKey = "{_RANDOM_43}")\n'
    assert [f.severity for f in _keys(_write(tmp_path, "Mixed.kt", line))] == [Severity.CRITICAL]


@pytest.mark.parametrize(
    "value, name_like",
    [
        ("lastModified", True),
        ("group.com.example.reader.widget", True),
        ("readerAPIKey", True),
        ("articleIDs", True),
        ("SKIP_SCRIPTING_TESTS", True),
        ("didMigrateImageCache-2026-10-27", True),
        ("/var/mobile/Containers", True),
        (_RANDOM_43, False),
        ("AKIA" + "Q3EGRLWX2PZ7HJKM", False),  # long all-caps run glued to digits: not a name
        ("k8Hq2Lx9Vt3Rz7Wp", False),
    ],
)
def test_name_like_values(value, name_like):
    assert patterns.is_name_like(value) is name_like
    assert patterns.looks_like_key_material(value) is (not name_like)


@pytest.mark.parametrize("value", ["Refresh interrupted", "topic-$topicId", "https://example.com/a1b2c3", "12345678"])
def test_messages_templates_urls_and_numbers_are_not_key_material(value):
    assert not patterns.looks_like_key_material(value)


@pytest.mark.parametrize(
    "line, setting",
    [
        ('private static let lastModifiedKey = "lastModified"', True),  # camelCase, trailing Key
        ('case oauthAccessTokenSecret = "oauthAccessTokenSecret"', True),
        ('const val SECRET_KEY = "secret_key"', True),
        ('private val secretKey = "my_super_secret_signing_key"', False),
        ('val password = "superSecretPassword"', False),
    ],
)
def test_names_a_setting_reads_camel_case(line, setting):
    assert patterns.names_a_setting(line) is setting


@pytest.mark.parametrize(
    "path, is_test",
    [
        ("Modules/Account/Tests/AccountTests/X.swift", True),
        ("app/src/test/java/a/B.java", True),
        ("app/src/androidTest/java/a/B.kt", True),
        ("lib/FooTest.java", True),
        ("lib/test_foo.py", True),
        ("app/src/main/java/a/Contest.java", False),
        ("app/src/main/res/xml/prefs.xml", False),
    ],
)
def test_is_test_path(path, is_test):
    assert patterns.is_test_path(path) is is_test


# --------------------------------------------------------------------------- secrets scanner


def _png_base64_with(window):
    # A base64 "PNG" (JSON-escaped like a widget sample) with ``window`` somewhere in the middle.
    blob = base64.b64encode(bytes(range(256)) * 4).decode().replace("/", "\\/")
    return blob[:300] + window + blob[300:]


def test_aws_key_id_is_case_sensitive_and_ignored_inside_base64(tmp_path):
    lowercase_window = "A3tTCEDGsguHlXQRDKgV"  # the NetNewsWire widget-sample.json match
    uppercase_window = "AKIA" + "Q3EGRLWX2PZ7HJKM"
    _write(
        tmp_path,
        "widget-sample.json",
        '{"items": [{"icon": "%s"}, {"icon": "%s"}, {"img": "data:image/png;base64,%s"}]}\n'
        % (_png_base64_with(lowercase_window), _png_base64_with(uppercase_window), uppercase_window),
    )
    assert HardcodedSecretsScanner().scan_directory(tmp_path) == []


def test_standalone_aws_key_id_and_labelled_secret_are_still_found(tmp_path):
    src = _write(
        tmp_path,
        "Config.kt",
        f"""
        val awsAccessKeyId = "AKIA{"Q3EGRLWX2PZ7HJKM"}"
        val AWS_SECRET_ACCESS_KEY = "{_RANDOM_40}"
        val lowercaseLookalike = "akia{"q3egrlwx2pz7hjkm"}"
        """,
    )
    found = {(s.title, s.risk_level) for s in HardcodedSecretsScanner().scan_file(src)}
    assert ("Hardcoded AWS Access Key ID Detected", RiskLevel.CRITICAL) in found
    assert ("Hardcoded AWS Secret Access Key Detected", RiskLevel.CRITICAL) in found
    assert not any(s.location.endswith(":3") for s in HardcodedSecretsScanner().scan_file(src))


def test_empty_password_field_does_not_read_into_the_next_line(tmp_path):
    src = _write(
        tmp_path,
        "AccountView.swift",
        """
        @State private var password = ""
        @State private var apiToken = ""
        @State private var username = "placeholder-user"
        """,
    )
    assert [s for s in HardcodedSecretsScanner().scan_file(src) if "Password" in s.title] == []


@pytest.mark.parametrize(
    "line",
    ['let password = "Xk9#mP2vLq7z"', '"password": "Xk9#mP2vLq7z",', '[self login:@"u" password:@"Xk9#mP2vLq7z"];'],
)
def test_a_real_password_literal_is_still_high(tmp_path, line):
    secrets = HardcodedSecretsScanner().scan_file(_write(tmp_path, "Login.swift", line + "\n"))
    assert [(s.title, s.risk_level) for s in secrets] == [("Hardcoded Password in Code Detected", RiskLevel.HIGH)]


def test_a_password_in_test_code_is_low(tmp_path):
    src = _write(tmp_path, "src/test/java/a/DownloadRequestBuilderTest.java", 'String password = "Xk9#mP2vLq7z";\n')
    assert [(s.title, s.risk_level) for s in HardcodedSecretsScanner().scan_file(src)] == [
        ("Password in Code in test code", RiskLevel.LOW)
    ]


# --------------------------------------------------------------------------- APK scan


def test_apk_password_is_located_at_its_entry_and_sdk_text_is_not_a_password(tmp_path):
    apk = tmp_path / "app.apk"
    with zipfile.ZipFile(apk, "w") as z:
        # Flutter debug kernel: SDK doc comment + AutofillHints-style field-name constants.
        z.writestr(
            "assets/flutter_assets/kernel_blob.bin",
            b"\x00///     ..usePrivateKey(key, password: 'dartdart');\x00"
            b"  static const String newPassword = 'newPassword';\x00"
            b"  static const String password = 'password';\x00",
        )
        z.writestr("classes2.dex", b"\x00\x01const-string password = 'Xk9#mP2vLq7z'\x00")
    secrets = [f for f in AndroidSecurityScanner().scan(apk) if f.title == "Hardcoded Password"]
    assert [(f.location, f.severity.value) for f in secrets] == [("classes2.dex", "critical")]
    assert "classes2.dex" in secrets[0].description

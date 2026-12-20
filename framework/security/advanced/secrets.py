"""Analyzer extracted from advanced_security (mechanical split; see advanced/base.py)."""

import hashlib
import logging
import re
from pathlib import Path
from typing import ClassVar, List, Optional, Set

from framework.security import patterns
from framework.security.coverage import files_under
from framework.security.advanced.base import (
    OWASPMobileTop10,
    RiskLevel,
    SecurityVulnerability,
    SecretPattern,
)

logger = logging.getLogger(__name__)

# Google/Firebase API keys (AIza...) ship inside every app that uses Maps or Firebase, by design;
# what protects one is its API-key restrictions, not secrecy. Reported at low, with that advice.
_PUBLIC_BY_DESIGN = {"Google API Key", "Firebase API Key"}
_PUBLIC_KEY_DESCRIPTION = (
    "A Google API key (AIza...) was found. These keys are designed to ship inside apps "
    "(google-services.json, strings.xml, Info.plist), so finding one in the code is expected; "
    "what protects it is its API-key restrictions."
)
_PUBLIC_KEY_REMEDIATION = (
    "In the Google Cloud console, restrict this key: to your app (Android package name + "
    "signing-certificate SHA-1, or iOS bundle id) and to only the APIs it needs."
)
# Base64 characters. A match made only of them (an AWS key id) and glued to a long run of them sits
# inside an embedded blob (a base64 PNG in sample JSON, a ``data:...;base64,`` URI), where any
# 20-character window can spell a key format by chance; real tokens stand alone between quotes or
# separators. A match with other characters (a PEM header, ``API_KEY = "...``) is never a blob window.
_BASE64_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")
_BLOB_RUN = 64


def _is_base64_at(content: str, i: int) -> bool:
    """Whether ``content[i]`` belongs to a base64 run: a base64 character, or the backslash of the
    JSON-escaped slash ``\\/`` (never of ``\\n``)."""
    return content[i] in _BASE64_CHARS or (content[i] == "\\" and content[i + 1 : i + 2] == "/")


def _inside_base64_blob(content: str, start: int, end: int) -> bool:
    """Whether the base64-only match ``content[start:end]`` is a window of a base64 blob or data URI
    (see above)."""
    if not set(content[start:end]) <= _BASE64_CHARS:
        return False
    left = start
    while left > 0 and start - left < _BLOB_RUN and _is_base64_at(content, left - 1):
        left -= 1
    right = end
    while right < len(content) and right - end < _BLOB_RUN and _is_base64_at(content, right):
        right += 1
    return (start - left) + (right - end) >= _BLOB_RUN or content[max(0, left - 7) : left] == "base64,"


# Labelled patterns (`password = "..."`) whose value may be a setting NAME: a preference-key
# constant (`PASSWORD_KEY = "user_password_pref"`) is reported at low, "possible".
_NAMEABLE = {"Password in Code", "Generic Secret", "Generic API Key", "Secret in Environment File"}
# A Flutter localization file (.arb) maps message ids to UI text: in `"loginPassword": "Contraseña"`
# the value is the label of a password field. The one labelled pattern whose value is free text is
# not applied there; key formats (AKIA..., AIza..., sk_live_...) still are.
_UI_TEXT_SUFFIX, _FREE_TEXT_PATTERN = ".arb", "Password in Code"
# A dotenv file (.env, .env.local, .env-dev, direnv's .envrc) holds `NAME=value` lines, the value
# mostly unquoted: the labelled patterns above want a quoted value (or high entropy), so
# `DB_PASSWORD=Hk8#...` and a hex `JWT_SECRET=...` went unreported. There, a variable whose NAME
# says it holds a secret is reported when its value is not a reference, URL or placeholder.
_DOTENV_SECRET = SecretPattern(
    "Secret in Environment File",
    r"(?im)^[ \t]*(?:export[ \t]+)?(?P<name>[A-Za-z0-9_.]*"
    r"(?:PASSWORD|PASSWD|PWD|PASSPHRASE|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY)[A-Za-z0-9_.]*)"
    r"[ \t]*=[ \t]*([\"']?)(?P<value>(?!\$)[^\s\"']{8,})\2(?:[ \t]+#.*)?[ \t]*$",
    RiskLevel.HIGH,
    3.0,
)


def _is_dotenv(name: str) -> bool:
    """Whether a file named ``name`` is a dotenv file (see ``_DOTENV_SECRET``)."""
    return name in (".env", ".envrc") or name.startswith((".env.", ".env-"))


class HardcodedSecretsScanner:
    """
    Advanced hardcoded secrets detection

    Detects API keys, tokens, passwords, private keys with high accuracy
    using pattern matching, entropy analysis, and context validation.
    """

    # File suffixes scan_directory reads by default (plus dotenv files, see ``reads``). ``.kts``
    # is a Gradle Kotlin build script (build.gradle.kts); ``.arb`` a Flutter localization file.
    SCAN_EXTENSIONS: ClassVar[List[str]] = [
        ".py",
        ".java",
        ".kt",
        ".kts",
        ".swift",
        ".dart",
        ".arb",
        ".html",
        ".m",
        ".h",
        ".js",
        ".ts",
        ".jsx",
        ".tsx",
        ".json",
        ".xml",
        ".yml",
        ".yaml",
        ".properties",
        ".gradle",
        ".plist",
        ".env",
        ".config",
        ".cfg",
        ".ini",
    ]

    def __init__(self) -> None:
        self.patterns = self._initialize_patterns()

    def _initialize_patterns(self) -> List[SecretPattern]:
        """Build the secret-detection patterns from the canonical spec list.

        The regex/severity/entropy data lives in ``framework.security.patterns``
        (``ADVANCED_SECRET_SPECS``); this maps the severity name onto the local
        ``RiskLevel`` enum so the shared module stays dependency-free.
        """
        risk_by_name = {level.name: level for level in RiskLevel}
        return [
            SecretPattern(name, regex, risk_by_name[severity], entropy)
            for name, regex, severity, entropy in patterns.ADVANCED_SECRET_SPECS
        ]

    def calculate_shannon_entropy(self, data: str) -> float:
        """Calculate Shannon entropy of a string"""
        if not data:
            return 0.0

        entropy = 0.0
        for char_count in [data.count(c) for c in set(data)]:
            if char_count > 0:
                freq = char_count / len(data)
                entropy -= freq * (freq and __import__("math").log2(freq))

        return entropy

    def is_false_positive(self, match: str, context: str) -> bool:
        """Check if match is likely a false positive.

        Delegates to the canonical helper in ``framework.security.patterns``:
        token indicators ("test", "demo", ...) are matched on word boundaries so
        an unrelated longer word ("latest", "manifest", "greatest") near a real
        secret does not suppress it. ``context`` is expected to be a narrow
        window around the match (see ``scan_content``), not a wide 200-char span.
        """
        return patterns.is_false_positive(match, context)

    def scan_content(
        self, content: str, filename: str = "unknown", in_test: Optional[bool] = None
    ) -> List[SecurityVulnerability]:
        """Scan content for hardcoded secrets. ``in_test`` says whether the file is test code; by
        default ``filename`` is judged as given (``scan_file`` judges the path below the scan root)."""
        vulnerabilities = []
        if in_test is None:
            in_test = patterns.is_test_path(filename)

        for pattern in self.patterns:
            for match in pattern.pattern.finditer(content):
                matched_text = match.group(0)

                # Get a narrow surrounding context (a placeholder/test marker
                # only suppresses a secret when it is immediately adjacent, not
                # anywhere within a wide 200-char span).
                start = max(0, match.start() - 20)
                end = min(len(content), match.end() + 20)
                context = content[start:end]

                # Check for false positives
                if self.is_false_positive(matched_text, context):
                    continue
                if pattern.name == _FREE_TEXT_PATTERN and filename.endswith(_UI_TEXT_SUFFIX):
                    continue
                if _inside_base64_blob(content, match.start(), match.end()):
                    continue
                # A Google API key is reported once, by its own spec: a generic label pattern
                # (`MAPS_API_KEY = "AIza..."`) matching the same key would report it again, at high.
                if pattern.name != "Google API Key" and re.search(patterns.GOOGLE_API_KEY, matched_text):
                    continue

                # Entropy check (if threshold > 0)
                if pattern.entropy_threshold > 0:
                    # Extract the actual secret value from the match
                    secret_value = re.sub(r'^[^:=]+[:=\s"\']+', "", matched_text)
                    secret_value = secret_value.strip("\"'")

                    entropy = self.calculate_shannon_entropy(secret_value)
                    if entropy < pattern.entropy_threshold:
                        continue

                # Calculate line number
                line_num = content[: match.start()].count("\n") + 1

                vuln_id = hashlib.sha256(f"{filename}:{line_num}:{pattern.name}".encode()).hexdigest()[:12]
                # The whole assignment (`const val PASSWORD_KEY = "..."`): the identifier decides
                # whether the value names a stored setting.
                line_start = content.rfind("\n", 0, match.start()) + 1
                line_end = content.find("\n", match.end())
                statement = content[line_start : line_end if line_end != -1 else len(content)]
                vulnerabilities.append(
                    self._vulnerability(pattern, matched_text, statement, filename, line_num, vuln_id, in_test)
                )

        return vulnerabilities

    @staticmethod
    def _vulnerability(
        pattern: SecretPattern,
        matched_text: str,
        statement: str,
        filename: str,
        line_num: int,
        vuln_id: str,
        in_test: bool = False,
    ) -> SecurityVulnerability:
        """The finding for one match: low for a public-by-design Google key, low and "possible" for
        a labelled value whose ``statement`` is a constant naming a stored setting, otherwise at the
        pattern's severity."""
        risk_level = pattern.severity
        title = f"Hardcoded {pattern.name} Detected"
        description = (
            f"A hardcoded {pattern.name} was found in the source code. "
            f"This could lead to unauthorized access if the code is exposed."
        )
        remediation = (
            "Remove hardcoded secrets and use secure secret management:\n"
            "1. Use environment variables\n"
            "2. Use secure vaults (AWS Secrets Manager, HashiCorp Vault)\n"
            "3. Use Android Keystore / iOS Keychain for mobile apps\n"
            "4. Rotate the compromised credentials immediately"
        )
        metadata = {}
        if pattern.name in _PUBLIC_BY_DESIGN:
            description, remediation = _PUBLIC_KEY_DESCRIPTION, _PUBLIC_KEY_REMEDIATION
        elif in_test:
            risk_level = RiskLevel.LOW
            title = f"{pattern.name} in test code"
            description = (
                f"A {pattern.name} is hardcoded in a test source (a fixture or test vector). "
                "Test code does not ship in the app."
            )
            remediation = (
                "Nothing to do if this is a test fixture; if it is a real credential, rotate it and load it "
                "from the test environment instead."
            )
            metadata = {"confidence": "possible"}
        elif pattern.name in _NAMEABLE and patterns.names_a_setting(statement):
            risk_level = RiskLevel.LOW
            title = f"Possible {pattern.name}: the constant looks like a storage key name"
            description = (
                "The constant reads as the name of a stored setting (a preferences / UserDefaults key), "
                "not as a secret. Check that it is not used as a password or key."
            )
            remediation = "If this is only a setting name, nothing to do; otherwise move the secret out of the code."
            metadata = {"confidence": "possible"}
        cvss = {RiskLevel.CRITICAL: 8.5, RiskLevel.LOW: 3.0}.get(risk_level, 7.0)
        return SecurityVulnerability(
            id=f"SECRET-{vuln_id}",
            title=title,
            description=description,
            owasp_category=OWASPMobileTop10.M1_IMPROPER_CREDENTIAL_USAGE,
            risk_level=risk_level,
            cvss_score=cvss,
            cwe_ids=[798, 259],  # CWE-798: Hardcoded Credentials
            location=f"{filename}:{line_num}",
            evidence=f"Pattern: {pattern.name}\nMatch: {matched_text[:50]}...",
            remediation=remediation,
            references=[
                "https://owasp.org/www-community/vulnerabilities/Use_of_hard-coded_password",
                "https://cwe.mitre.org/data/definitions/798.html",
            ],
            metadata=metadata,
        )

    def scan_file(self, file_path: Path, root: Optional[Path] = None) -> List[SecurityVulnerability]:
        """Scan a file for hardcoded secrets. Whether it is test code is judged on its path below
        ``root`` (the scanned directory), so a checkout under ``~/tests/`` is not all test code."""
        try:
            content = file_path.read_text(encoding="utf-8", errors="ignore")
            in_test = patterns.is_test_path(patterns.path_below(file_path, root))
            found = self.scan_content(content, str(file_path), in_test)
            if _is_dotenv(file_path.name):
                found += self._dotenv_secrets(content, str(file_path), {f.location for f in found}, in_test)
            return found
        except Exception as e:
            logger.warning(f"Could not scan {file_path}: {e}")
            return []

    def _dotenv_secrets(
        self, content: str, filename: str, reported: Set[str], in_test: bool = False
    ) -> List[SecurityVulnerability]:
        """``_DOTENV_SECRET`` findings in a dotenv file, on lines no other pattern ``reported``
        (``in_test``: the file is test code, see ``scan_content``)."""
        found = []
        for m in _DOTENV_SECRET.pattern.finditer(content):
            name, value = m.group("name"), m.group("value")
            line_num = content.count("\n", 0, m.start()) + 1
            if (
                f"{filename}:{line_num}" in reported
                or "://" in value
                or patterns.is_placeholder_value(value)
                or self.is_false_positive(value, m.group(0))
                or self.calculate_shannon_entropy(value) < _DOTENV_SECRET.entropy_threshold
            ):
                continue
            vuln_id = hashlib.sha256(f"{filename}:{line_num}:{_DOTENV_SECRET.name}".encode()).hexdigest()[:12]
            found.append(
                self._vulnerability(
                    _DOTENV_SECRET, m.group(0), f'{name} = "{value}"', filename, line_num, vuln_id, in_test
                )
            )
        return found

    def reads(self, path: Path) -> bool:
        """Whether ``scan_directory`` reads ``path``: a ``SCAN_EXTENSIONS`` suffix, or a dotenv
        file (``.env``, ``.env.local``, ``.env-dev``, ``.envrc`` — whose ``Path.suffix`` is empty or
        not ``.env``)."""
        return path.suffix in self.SCAN_EXTENSIONS or _is_dotenv(path.name)

    def reads_any(self, directory: Path) -> bool:
        """Whether ``scan_directory`` would read at least one file under ``directory``."""
        return any(self.reads(p) for p in files_under(directory))

    def scan_directory(self, directory: Path, extensions: Optional[List[str]] = None) -> List[SecurityVulnerability]:
        """Scan ``directory`` recursively (or the one file it names) for hardcoded secrets."""
        vulnerabilities = []
        root = directory if directory.is_dir() else None
        for file_path in files_under(directory):
            if file_path.suffix in extensions if extensions is not None else self.reads(file_path):
                vulnerabilities.extend(self.scan_file(file_path, root))

        return vulnerabilities


# ============================================================================
# Certificate Pinning Analyzer
# ============================================================================

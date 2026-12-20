"""Analyzer extracted from sast_analyzer (mechanical split; see sast/base.py)."""

import logging
import re
from pathlib import Path
from typing import Dict, List, Optional

from framework.security import patterns
from framework.security.sast._scan import regex_hits
from framework.security.sast.base import (
    VulnerabilityType,
    Severity,
    SASTFinding,
)

logger = logging.getLogger(__name__)


class CryptoAnalyzer:
    """
    Cryptographic Weakness Analyzer

    Detects insecure cryptographic implementations.
    """

    # Weak algorithms
    WEAK_ALGORITHMS = {
        "MD5": ("CWE-327", "MD5 is cryptographically broken"),
        "SHA1": ("CWE-327", "SHA1 is considered weak for security purposes"),
        # (SHA1 uses a custom match pattern below to also catch SHA-1 / SHA_1.)
        "DES": ("CWE-327", "DES has insufficient key length"),
        "3DES": ("CWE-327", "Triple DES is deprecated"),
        "RC4": ("CWE-327", "RC4 has multiple vulnerabilities"),
        "RC2": ("CWE-327", "RC2 is considered weak"),
        "Blowfish": ("CWE-327", "Blowfish with small key sizes is weak"),
        "ECB": ("CWE-327", "ECB mode doesn't provide semantic security"),
        # CommonCrypto (iOS/macOS) spells these as C identifiers — `\bMD5\b` cannot match
        # inside CC_MD5 / kCCAlgorithmDES because '_' and letters are word characters.
        "CC_MD5": ("CWE-327", "CommonCrypto CC_MD5 computes MD5, which is cryptographically broken"),
        "CC_SHA1": ("CWE-327", "CommonCrypto CC_SHA1 computes SHA1, which is weak for security purposes"),
        "kCCAlgorithmDES": ("CWE-327", "CommonCrypto DES has insufficient key length"),
        "kCCAlgorithm3DES": ("CWE-327", "CommonCrypto Triple DES is deprecated"),
        "kCCAlgorithmRC4": ("CWE-327", "CommonCrypto RC4 has multiple vulnerabilities"),
        "kCCOptionECBMode": ("CWE-327", "CommonCrypto ECB mode doesn't provide semantic security"),
    }

    # Match-pattern overrides for algorithms whose written form varies. Without
    # this, `\bSHA1\b` misses the common "SHA-1" / "SHA_1" / "SHA 1" spellings.
    ALGO_PATTERN_OVERRIDES = {
        "SHA1": r"\bSHA[-_ ]?1\b",
        # Also the CC_MD5_Init / _Update / _Final / _DIGEST_LENGTH family.
        "CC_MD5": r"\bCC_MD5\w*",
        "CC_SHA1": r"\bCC_SHA1\w*",
    }

    # Insecure random. NB: arc4random / arc4random_uniform are intentionally
    # excluded — on Apple platforms they are backed by a CSPRNG, so flagging
    # them produced false positives.
    INSECURE_RANDOM = [
        "random.random",
        "random.randint",
        "random.choice",
        "Math.random",
        "java.util.Random",
    ]

    # Hardcoded key patterns
    KEY_PATTERNS = [
        r'["\']?(?:aes|des|rsa|hmac)?[_-]?(?:key|secret|password)["\']?\s*[=:]\s*["\'][^"\']{8,}["\']',
        r'(?:private|secret|encryption)[_-]?key\s*=\s*["\'][^"\']+["\']',
        r'iv\s*=\s*["\'][0-9a-fA-F]{16,}["\']',
        r'nonce\s*=\s*["\'][0-9a-fA-F]+["\']',
    ]

    # Key rules whose hit is only a candidate: the line's ``name = "value"`` assignments are then
    # judged by the value's shape and the identifier (see ``_key_kind``), because on real apps
    # these regexes mostly match key NAMES (UserDefaults / preference / Bundle / analytics keys).
    LABELLED_KEY_RULES = (0, 1)
    # Dart: a bare ``key:`` named argument names a widget or controller
    # (``YoutubePlayerController(key: 'youtube-player')``), and a value holding ``$`` interpolation
    # (``'$resourceId$suffix'``) is built at run time — neither is key material (see ``_key_kind``).
    DART_KEY_ARGUMENT = re.compile(r"""(?<![\w$'"])key\s*:\s*['"][^'"\n]*['"]""")

    # Regex rules as ordered pattern STRINGS, so the whole scan runs through ONE batched
    # native.scan_lines call (RegexSet — one pass, files in parallel) instead of a re.search
    # per rule per line. Indices 0..len(algos)-1 are the weak-algorithm rules; the remaining
    # indices are the hardcoded-key rules. Built once and cached on the class.
    _patterns: "List[str] | None" = None
    _algo_meta: "List[tuple] | None" = None

    @classmethod
    def _rules(cls) -> "tuple[list, list]":
        """(ordered pattern strings, algo metadata). Algo rules come first, then key rules."""
        pats, meta = cls._patterns, cls._algo_meta
        if pats is None or meta is None:
            meta = [(a, cwe, desc) for a, (cwe, desc) in cls.WEAK_ALGORITHMS.items()]
            algo_pats = [cls.ALGO_PATTERN_OVERRIDES.get(a, rf"\b{re.escape(a)}\b") for a, _cwe, _d in meta]
            pats = algo_pats + list(cls.KEY_PATTERNS)
            cls._patterns, cls._algo_meta = pats, meta
        return pats, meta

    def _findings(self, file_path: str, content: str, hits: Dict[int, set], in_test: bool) -> List[SASTFinding]:
        """Build findings for one file from its precomputed regex hits (``{line: {rule_idx}}``)
        plus the inline case-insensitive substring insecure-random check. The emission order is
        identical to the per-line scan: weak-algorithm, then insecure-random, then hardcoded-key,
        in line order — so the batched path yields exactly the same findings as ``analyze``."""
        _pats, meta = self._rules()
        n_algo = len(meta)
        dart = file_path.lower().endswith(".dart")
        findings: List[SASTFinding] = []
        for i, line in enumerate(content.splitlines(), 1):
            line_hits = hits.get(i, ())
            lower_line = line.lower()

            # Weak algorithms (word-boundary regex). A match inside a comment is not a real use.
            for ai in range(n_algo):
                if ai in line_hits:
                    stripped = line.strip()
                    if stripped.startswith(("#", "//", "/*", "*")):
                        continue
                    algo, cwe, desc = meta[ai]
                    findings.append(
                        SASTFinding(
                            vulnerability_type=VulnerabilityType.WEAK_CRYPTO,
                            severity=Severity.HIGH,
                            title=f"Weak cryptographic algorithm: {algo}",
                            description=desc,
                            file_path=file_path,
                            line_number=i,
                            code_snippet=line.strip(),
                            recommendation=f"Replace {algo} with a stronger algorithm (AES-256, SHA-256, etc.)",
                            cwe_id=cwe,
                            owasp_category="M5: Insufficient Cryptography",
                        )
                    )

            # Insecure random (case-insensitive substring — kept inline, not a regex rule).
            for pattern in self.INSECURE_RANDOM:
                if pattern.lower() in lower_line:
                    findings.append(
                        SASTFinding(
                            vulnerability_type=VulnerabilityType.INSECURE_RANDOM,
                            severity=Severity.MEDIUM,
                            title="Insecure random number generator",
                            description=f"'{pattern}' is not cryptographically secure",
                            file_path=file_path,
                            line_number=i,
                            code_snippet=line.strip(),
                            recommendation="Use secrets module (Python), SecureRandom (Java), or SecRandomCopyBytes (iOS)",
                            cwe_id="CWE-338",
                        )
                    )

            # Hardcoded keys (regex rules, indices after the algo rules). The labelled rules judge
            # the same assignments, so a line they hit is one finding however many of them hit.
            for ki in range(len(self.KEY_PATTERNS)):
                if (n_algo + ki) in line_hits and ki not in self.LABELLED_KEY_RULES:
                    findings.append(self._hardcoded_key(file_path, i, line))
            if any(n_algo + ki in line_hits for ki in self.LABELLED_KEY_RULES):
                kind = self._key_kind(line, in_test, dart)
                if kind is not None:
                    findings.append(self._hardcoded_key(file_path, i, line, kind))
        return findings

    @classmethod
    def _key_kind(cls, line: str, in_test: bool, dart: bool = False) -> "str | None":
        """How a labelled-key hit on ``line`` is reported, judged per ``name = "value"`` assignment
        (the most severe wins); ``None`` when no assignment on the line holds a key:

        - ``google``: an AIza Google API key (public by design);
        - ``key``: the value looks like key material (``patterns.looks_like_key_material``) or a raw
          cipher key (``patterns.is_raw_cipher_key``: ``key = "MySecretKey12345"``), or a
          word-like value under an identifier that names a secret (a ``DB_PASSWORD`` holding
          correct-horse: a real password can be words);
        - ``setting``: the identifier names a secret but the constant names a stored setting
          (``PASSWORD_KEY = "user_password_pref"``, see ``patterns.names_a_setting``);
        - ``test``: a ``key`` in test code (fixtures, test vectors: not shipped).

        Not a key: a value under a key-NAME identifier that reads as a name or message
        (``lastModifiedKey = "lastModified"``, ``forInfoDictionaryKey: "AppGroup"``,
        ``NSLocalizedDescriptionKey: "HTTP error"``, ``key = "topic-$topicId"``), and in ``dart``
        a widget ``key:`` argument or an interpolated value (see ``DART_KEY_ARGUMENT``)."""
        kinds = []
        if dart:
            line = cls.DART_KEY_ARGUMENT.sub("", line)
        for name, value in patterns.assignments(line):
            if not patterns.names_a_key(name) or len(value) < 8 or (dart and "$" in value):
                continue
            if patterns.is_google_api_key(value):
                kinds.append("google")
            elif patterns.looks_like_key_material(value) or patterns.is_raw_cipher_key(value):
                kinds.append("test" if in_test else "key")
            elif not patterns.names_a_secret(name):
                continue
            elif patterns.names_a_setting(f'{name} = "{value}"'):
                kinds.append("setting")
            else:
                kinds.append("test" if in_test else "key")
        return min(kinds, key=["key", "test", "setting", "google"].index, default=None)

    @staticmethod
    def _hardcoded_key(file_path: str, line_number: int, line: str, kind: str = "") -> SASTFinding:
        """A hardcoded-key finding of ``kind`` (see ``_key_kind``; the unlabelled iv / nonce rules
        pass none and are judged here): ``low`` for a Google API key (public by design, protected
        by its restrictions), ``low``, "possible" for a constant naming a stored setting
        (``PASSWORD_KEY = "user_password_pref"``, see ``patterns.names_a_setting``) and ``low`` in
        test code."""
        if not kind:
            kind = "google" if patterns.is_google_api_key(patterns.assignment(line)[1]) else "key"
            kind = "setting" if kind == "key" and patterns.names_a_setting(line) else kind
        if kind == "test":
            return SASTFinding(
                vulnerability_type=VulnerabilityType.HARDCODED_KEY,
                severity=Severity.LOW,
                title="Hardcoded key in test code",
                description="A key-like value is hardcoded in a test source (a fixture or test vector). "
                "Test code does not ship in the app.",
                file_path=file_path,
                line_number=line_number,
                code_snippet=line.strip()[:100],
                recommendation="Nothing to do if this is a test fixture; if it is a real credential, "
                "rotate it and load it from the test environment instead",
                cwe_id="CWE-321",
                owasp_category="M10: Insufficient Cryptography",
                metadata={"confidence": "possible"},
            )
        if kind == "google":
            return SASTFinding(
                vulnerability_type=VulnerabilityType.HARDCODED_KEY,
                severity=Severity.LOW,
                title="Google API key in code (public by design)",
                description="A Google API key (AIza...) is designed to ship inside apps; what protects it "
                "is its API-key restrictions, not secrecy.",
                file_path=file_path,
                line_number=line_number,
                code_snippet=line.strip()[:100],
                recommendation="In the Google Cloud console, restrict this key to your app (Android package "
                "name + signing-certificate SHA-1, or iOS bundle id) and to only the APIs it needs",
                cwe_id="CWE-321",
                owasp_category="M10: Insufficient Cryptography",
            )
        if kind == "setting":
            return SASTFinding(
                vulnerability_type=VulnerabilityType.HARDCODED_KEY,
                severity=Severity.LOW,
                title="Possible hardcoded key: the constant looks like a storage key name",
                description="The constant reads as the name of a stored setting (a preferences / UserDefaults "
                "key), not as key material. Check that it is not used as a key or password.",
                file_path=file_path,
                line_number=line_number,
                code_snippet=line.strip()[:100],
                recommendation="If this is only a setting name, nothing to do. If it is used as a key or "
                "password, move it to the Android Keystore / iOS Keychain",
                cwe_id="CWE-321",
                owasp_category="M10: Insufficient Cryptography",
                metadata={"confidence": "possible"},
            )
        return SASTFinding(
            vulnerability_type=VulnerabilityType.HARDCODED_KEY,
            severity=Severity.CRITICAL,
            title="Hardcoded cryptographic key",
            description="Cryptographic key is hardcoded in source code",
            file_path=file_path,
            line_number=line_number,
            code_snippet=line.strip()[:100],
            recommendation="Store keys in secure key management systems or environment variables",
            cwe_id="CWE-321",
            owasp_category="M10: Insufficient Cryptography",
        )

    def analyze(self, file_path: Path, root: Optional[Path] = None) -> List[SASTFinding]:
        """Analyze one file for cryptographic weaknesses. Whether it is test code is judged on its
        path below ``root`` (the scanned directory; by default, its file name)."""
        try:
            content = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            logger.debug("SAST crypto: skipped %s: %s", file_path, e)
            return []
        hits = regex_hits([content], self._rules()[0], True)[0]
        return self._findings(
            str(file_path), content, hits, patterns.is_test_path(patterns.path_below(file_path, root))
        )

    def analyze_files(self, files: List["tuple[Path, str]"], root: Optional[Path] = None) -> List[SASTFinding]:
        """Batch many ``(path, content)`` through ONE native.scan_lines call (RegexSet, parallel
        over files); identical findings to calling :meth:`analyze` on each, but one pass total."""
        contents = [content for _path, content in files]
        per_file = regex_hits(contents, self._rules()[0], True)
        out: List[SASTFinding] = []
        for (path, content), hits in zip(files, per_file):
            out.extend(self._findings(str(path), content, hits, patterns.is_test_path(patterns.path_below(path, root))))
        return out

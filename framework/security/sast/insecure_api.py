"""Analyzer extracted from sast_analyzer (mechanical split; see sast/base.py)."""

import logging
import re
from pathlib import Path
from typing import Dict, List, Optional

from framework.security.sast._scan import regex_hits
from framework.security.sast.base import (
    VulnerabilityType,
    Severity,
    SASTFinding,
    default_severity_and_cwe,
)

logger = logging.getLogger(__name__)

VT = VulnerabilityType

# The languages a rule is about, by file extension.
_PY = frozenset({".py"})
_JS = frozenset({".js", ".ts"})
_JVM = frozenset({".java", ".kt"})
_APPLE = frozenset({".swift", ".m", ".h"})
_XML = frozenset({".xml"})
_PLIST = frozenset({".plist"})
_DART = frozenset({".dart"})

# TLS validation that accepts everything (Java/Kotlin). Naming a TrustManager/HostnameVerifier
# type is not a finding: TrustManagerFactory is how correct pinning code is written. These match
# only an override that trusts every certificate/hostname, across lines.
_COMMENTS = r"(?:\s*(?://[^\n]*|/\*.*?\*/))*"
# A checkServerTrusted declaration: `{` opens a body checked by ``_does_nothing``; `= Unit` is empty.
_CHECK_SERVER_TRUSTED = re.compile(
    r"\bcheckServerTrusted\s*\([^)]*\)\s*(?::\s*Unit\s*)?(?:throws\s+[\w.,\s]+?)?\s*(?:\{|=\s*Unit\b)", re.S
)
# What a body that accepts every certificate may still hold: comments, strings, log calls, `;`
# and a bare `return`. Anything else (a throw, a delegate call, a helper) may validate.
_STRIPPED = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"', re.S)
_LOG_CALL = re.compile(
    r"\b(?:(?:android\.util\.)?Log|Timber|System\.(?:out|err)|log|logger|LOG|LOGGER)\.\w+\s*"
    r"\((?:[^()]|\([^()]*\))*\)|\bprintln\s*\((?:[^()]|\([^()]*\))*\)"
)
_NO_OP = re.compile(r"[\s;]*(?:return\b[\s;]*)?")


def _body(content: str, open_brace: int) -> Optional[str]:
    """The text inside the ``{...}`` block opening at ``open_brace`` (None if it never closes)."""
    depth = 0
    for i in range(open_brace, len(content)):
        depth += {"{": 1, "}": -1}.get(content[i], 0)
        if depth == 0:
            return content[open_brace + 1 : i]
    return None


def _does_nothing(content: str, open_brace: int) -> bool:
    """Whether the ``{...}`` body opening at ``open_brace`` only logs (or is empty)."""
    body = _body(content, open_brace)
    return body is not None and bool(_NO_OP.fullmatch(_LOG_CALL.sub("", _STRIPPED.sub("", body))))


_TRUST_ALL = (
    (
        # checkServerTrusted whose body does nothing but log ({}, comments, `;`, a bare return,
        # Log.d(...)) or Kotlin `= Unit`.
        _CHECK_SERVER_TRUSTED,
        "X509TrustManager",
        "Custom X509TrustManager accepts every server certificate (checkServerTrusted does nothing)",
    ),
    (
        # HostnameVerifier.verify(hostname, SSLSession) that returns true.
        re.compile(
            r"\bverify\s*\([^)]*SSLSession[^)]*\)\s*(?::\s*Boolean\s*)?"
            r"(?:=\s*true\b|\{" + _COMMENTS + r"\s*return\s+true\s*;?\s*\})",
            re.S,
        ),
        "HostnameVerifier",
        "HostnameVerifier accepts every hostname (verify returns true)",
    ),
    (
        # A hostname-verifier lambda that returns true: `HostnameVerifier { _, _ -> true }`,
        # OkHttp `hostnameVerifier { _, _ -> true }`, Java `setHostnameVerifier((h, s) -> true)`;
        # or a library verifier that accepts all hostnames.
        re.compile(
            r"(?i:hostnameverifier)\s*[({]\s*\(?[^(){};]*?\)?\s*->\s*\{?\s*(?:return(?:@\w+)?\s+)?true\b"
            r"|\b(?:AllowAllHostnameVerifier\s*\(|NoopHostnameVerifier(?:\.INSTANCE|\s*\())",
            re.S,
        ),
        "HostnameVerifier",
        "HostnameVerifier accepts every hostname",
    ),
)


# Dart (dart:io): a bad-certificate callback that returns true accepts every certificate —
# `client.badCertificateCallback = (cert, host, port) => true`, a `{ ... return true; }` body that
# only logs before it (as for checkServerTrusted), SecureSocket's `onBadCertificate: (_) => true`,
# or a tear-off (`= _acceptAll`) of a function or closure in the file that does the same. A callback
# that decides (`=> host == ...`) is not.
_DART_BAD_CERT = re.compile(
    r"\b(?:badCertificateCallback|onBadCertificate)\s*[=:]\s*"
    r"(?:\([^)]*\)\s*(?:=>\s*true\b|\{)|(?P<ref>[A-Za-z_$][\w$]*)\b(?!\s*\())",
    re.S,
)
# Dart bodies hold single- as well as double-quoted strings, and log with print/debugPrint/log().
_DART_STRIPPED = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", re.S)
_DART_LOG_CALL = re.compile(
    r"\b(?:debugPrint|print|log|(?:developer|_?log(?:ger)?|_?LOG(?:GER)?|Log)\.\w+)\s*\((?:[^()]|\([^()]*\))*\)"
)
_RETURNS_TRUE = re.compile(r"[\s;]*return\s+true\s*;[\s;]*")


def _dart_accepts_all(content: str, m: "re.Match[str]") -> bool:
    """Whether the callback ``m`` (a ``_DART_BAD_CERT`` match) returns true and does nothing else
    but log. A tear-off is resolved to a function or closure of that name in the same file."""
    if m.group("ref") is None:
        ends = [m.end()]
    else:
        decl = re.compile(
            r"(?<![\w$.])" + re.escape(m.group("ref")) + r"\s*(?:=\s*)?\([^)]*\)\s*(?:=>\s*true\b|\{)", re.S
        )
        ends = [d.end() for d in decl.finditer(content)]
    for end in ends:
        if content[end - 1] != "{":
            return True
        body = _body(content, end - 1)
        if body is not None and _RETURNS_TRUE.fullmatch(_DART_LOG_CALL.sub("", _DART_STRIPPED.sub("", body))):
            return True
    return False


_DART_TRUST_ALL = (
    (
        _DART_BAD_CERT,
        "Bad-certificate callback",
        "Bad-certificate callback returns true: every server certificate is accepted",
    ),
)
_TRUST_ALL_BY_SUFFIX = {**{s: _TRUST_ALL for s in _JVM}, **{s: _DART_TRUST_ALL for s in _DART}}


class InsecureAPIAnalyzer:
    """
    Insecure API Usage Analyzer

    Detects usage of dangerous or deprecated APIs.
    """

    # Each entry: (extensions, VulnerabilityType, severity_override, cwe_override, description).
    # ``extensions`` scopes the rule to the language it is about: a Python rule must not fire on
    # Kotlin ``Pattern.compile(`` or a JS ``regex.exec(``. The vulnerability type is the *correct*
    # class for the API; severity/cwe override the per-type defaults from VULN_TYPE_DEFAULTS only
    # when the specific API warrants it; None means "inherit the canonical default".
    INSECURE_APIS = {
        # Python (eval is also arbitrary code execution in JavaScript)
        "eval(": (_PY | _JS, VT.COMMAND_INJECTION, Severity.CRITICAL, "CWE-95", "Arbitrary code execution via eval()"),
        "exec(": (_PY, VT.COMMAND_INJECTION, Severity.CRITICAL, "CWE-95", "Arbitrary code execution via exec()"),
        "compile(": (_PY, VT.COMMAND_INJECTION, None, "CWE-95", "Dynamic code compilation"),
        "pickle.load": (_PY, VT.UNSAFE_DESERIALIZATION, None, None, "Unsafe deserialization with pickle"),
        "yaml.load(": (_PY, VT.UNSAFE_DESERIALIZATION, None, None, "Unsafe YAML deserialization (use safe_load)"),
        "marshal.load": (_PY, VT.UNSAFE_DESERIALIZATION, None, None, "Unsafe deserialization with marshal"),
        "shelve.open": (_PY, VT.UNSAFE_DESERIALIZATION, Severity.MEDIUM, None, "Shelve uses pickle internally"),
        "os.system(": (_PY, VT.COMMAND_INJECTION, None, None, "Command injection risk with os.system"),
        "subprocess.call.*shell=True": (_PY, VT.COMMAND_INJECTION, None, None, "Shell injection with shell=True"),
        "tempfile.mktemp": (_PY, VT.RACE_CONDITION, None, "CWE-377", "Race condition in temp file creation"),
        "assert ": (_PY, VT.DEAD_CODE, Severity.LOW, "CWE-617", "Assert can be disabled in production"),
        # Android/Java. Running an OS command (CWE-78): command injection when an argument is
        # user-controlled.
        "Runtime.exec": (_JVM, VT.COMMAND_INJECTION, None, None, "OS command execution via Runtime.exec"),
        "ProcessBuilder": (_JVM, VT.COMMAND_INJECTION, None, None, "OS command execution via ProcessBuilder"),
        "setJavaScriptEnabled(true)": (_JVM, VT.INSECURE_WEBVIEW, None, "CWE-79", "JavaScript enabled in WebView"),
        "setAllowFileAccess(true)": (_JVM, VT.INSECURE_WEBVIEW, None, "CWE-200", "File access enabled in WebView"),
        "addJavascriptInterface": (
            _JVM,
            VT.INSECURE_WEBVIEW,
            Severity.CRITICAL,
            None,
            "JavaScript interface injection risk",
        ),
        "MODE_WORLD_READABLE": (_JVM, VT.INSECURE_STORAGE, Severity.HIGH, "CWE-732", "World-readable file permissions"),
        "MODE_WORLD_WRITEABLE": (
            _JVM,
            VT.INSECURE_STORAGE,
            Severity.CRITICAL,
            "CWE-732",
            "World-writable file permissions",
        ),
        'allowBackup="true"': (_XML, VT.BACKUP_ENABLED, None, None, "App backup enabled"),
        'debuggable="true"': (_XML, VT.DEBUGGABLE, None, None, "Debug mode enabled"),
        'usesCleartextTraffic="true"': (_XML, VT.CLEARTEXT_TRANSMISSION, None, None, "Cleartext traffic allowed"),
        "ALLOW_ALL_HOSTNAME_VERIFIER": (
            _JVM,
            VT.IMPROPER_CERT_VALIDATION,
            Severity.CRITICAL,
            "CWE-297",
            "All hostnames accepted",
        ),
        # iOS/Swift
        "NSAllowsArbitraryLoads": (_PLIST, VT.CLEARTEXT_TRANSMISSION, None, None, "ATS disabled - cleartext allowed"),
        "allowsInvalidSSLCertificate": (
            _APPLE,
            VT.IMPROPER_CERT_VALIDATION,
            Severity.CRITICAL,
            None,
            "Invalid SSL certificates allowed",
        ),
        "SecTrustSetAnchorCertificates": (
            _APPLE,
            VT.IMPROPER_CERT_VALIDATION,
            Severity.MEDIUM,
            None,
            "Custom trust anchor",
        ),
        "kSecAttrAccessibleAlways": (
            _APPLE,
            VT.INSECURE_STORAGE,
            Severity.HIGH,
            "CWE-311",
            "Keychain item always accessible",
        ),
        "evaluateJavaScript": (
            _APPLE,
            VT.INSECURE_WEBVIEW,
            Severity.MEDIUM,
            "CWE-79",
            "JavaScript evaluation in WebView",
        ),
    }

    # Rules whose match is not the literal key. The builtins match only as a bare call — never
    # ``re.compile(``, ``ast.literal_eval(`` or a method — via a "not a word char or dot" guard
    # (the Rust RegexSet has no lookbehind). Every other key is matched as an exact substring.
    PATTERN_OVERRIDES = {
        "eval(": r"(?:^|[^\w.$])eval\(",
        "exec(": r"(?:^|[^\w.])exec\(",
        "compile(": r"(?:^|[^\w.])compile\(",
        "subprocess.call.*shell=True": r"subprocess\.call.*shell=True",
        "Runtime.exec": r"Runtime\.getRuntime\(\)\s*\.exec\(",
        "ProcessBuilder": r"\bProcessBuilder\s*\(",
    }

    # Regex rules as ordered pattern STRINGS, so the whole set matches in ONE case-sensitive
    # RegexSet pass via native.scan_lines instead of a search per rule per line.
    _patterns: "List[str] | None" = None
    _metas: "List[tuple] | None" = None

    @classmethod
    def _rules(cls) -> "tuple[list, list]":
        """(ordered pattern strings, [(original_pattern, meta)]), built once and cached."""
        pats, metas = cls._patterns, cls._metas
        if pats is None or metas is None:
            pats, metas = [], []
            for pattern, meta in cls.INSECURE_APIS.items():
                pats.append(cls.PATTERN_OVERRIDES.get(pattern, re.escape(pattern)))
                metas.append((pattern, meta))
            cls._patterns, cls._metas = pats, metas
        return pats, metas

    @staticmethod
    def _trust_all(file_path: str, content: str) -> Dict[int, List[SASTFinding]]:
        """Trust-all TLS overrides in a Java/Kotlin or Dart file, by line (see ``_TRUST_ALL``,
        ``_DART_TRUST_ALL``)."""
        out: Dict[int, List[SASTFinding]] = {}
        rules = _TRUST_ALL_BY_SUFFIX.get(Path(file_path).suffix.lower(), ())
        if not rules:
            return out
        lines = content.splitlines()
        for rx, name, desc in rules:
            for m in rx.finditer(content):
                if rx is _CHECK_SERVER_TRUSTED and m.group().endswith("{") and not _does_nothing(content, m.end() - 1):
                    continue
                if rx is _DART_BAD_CERT and not _dart_accepts_all(content, m):
                    continue
                line_no = content.count("\n", 0, m.start()) + 1
                severity, cwe = default_severity_and_cwe(VT.IMPROPER_CERT_VALIDATION)
                out.setdefault(line_no, []).append(
                    SASTFinding(
                        vulnerability_type=VT.IMPROPER_CERT_VALIDATION,
                        severity=severity,
                        title=f"Insecure API usage: {name} accepts everything",
                        description=desc,
                        file_path=file_path,
                        line_number=line_no,
                        code_snippet=lines[line_no - 1].strip() if line_no <= len(lines) else "",
                        cwe_id="CWE-297" if name == "HostnameVerifier" else cwe,
                    )
                )
        return out

    def _findings(self, file_path: str, content: str, hits: Dict[int, set]) -> List[SASTFinding]:
        """Build findings for one file from its precomputed hits (``{line: {rule_idx}}``). Same
        emission as the per-line scan: comment lines are skipped whole, matched rules emit in
        rule order — so the batched path yields exactly the same findings as ``analyze``. Only
        the rules for the file's language apply."""
        _pats, metas = self._rules()
        suffix = Path(file_path).suffix.lower()
        trust_all = self._trust_all(file_path, content)
        findings: List[SASTFinding] = []
        for i, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(("#", "//", "/*", "*", '"""', "'''")):
                continue  # comment line — no findings
            line_hits = hits.get(i, ())
            if not line_hits and i not in trust_all:
                continue
            for ri in range(len(metas)):
                if ri in line_hits:
                    pattern, (extensions, vuln_type, severity_override, cwe_override, desc) = metas[ri]
                    if suffix not in extensions:
                        continue
                    default_severity, default_cwe = default_severity_and_cwe(vuln_type)
                    findings.append(
                        SASTFinding(
                            vulnerability_type=vuln_type,
                            severity=severity_override or default_severity,
                            title=f"Insecure API usage: {pattern.split('(')[0] if '(' in pattern else pattern}",
                            description=desc,
                            file_path=file_path,
                            line_number=i,
                            code_snippet=line.strip(),
                            cwe_id=cwe_override or default_cwe,
                        )
                    )
            findings.extend(trust_all.get(i, ()))
        return findings

    def analyze(self, file_path: Path) -> List[SASTFinding]:
        """Analyze one file for insecure API usage."""
        try:
            content = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            logger.debug("SAST insecure-api: skipped %s: %s", file_path, e)
            return []
        hits = regex_hits([content], self._rules()[0], False)[0]
        return self._findings(str(file_path), content, hits)

    def analyze_files(self, files: List["tuple[Path, str]"]) -> List[SASTFinding]:
        """Batch many ``(path, content)`` through ONE native.scan_lines call (RegexSet, parallel
        over files); identical findings to calling :meth:`analyze` on each, but one pass total."""
        contents = [content for _path, content in files]
        per_file = regex_hits(contents, self._rules()[0], False)
        out: List[SASTFinding] = []
        for (path, content), hits in zip(files, per_file):
            out.extend(self._findings(str(path), content, hits))
        return out

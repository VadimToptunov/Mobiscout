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


def _body(content: str, open_brace: int, brackets: str = "{}") -> Optional[str]:
    """The text inside the ``{...}`` block (or the ``brackets`` pair, ``"()"`` for a call's
    arguments) opening at ``open_brace``; None if it never closes."""
    depth = 0
    for i in range(open_brace, len(content)):
        depth += {brackets[0]: 1, brackets[1]: -1}.get(content[i], 0)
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


# OS command execution: the call that starts a command, per rule key. A command built only
# from string literals takes no input, so it cannot be injected.
_COMMAND_CALLS = {
    "os.system(": re.compile(r"\bos\.system\s*\("),
    "subprocess.call.*shell=True": re.compile(r"\bsubprocess\.call\s*\("),
    "Runtime.exec": re.compile(r"\.exec\s*\("),
    "ProcessBuilder": re.compile(r"\bProcessBuilder\s*\("),
}
# Runtime.exec / ProcessBuilder run the program directly, with no shell parsing the command.
_NO_SHELL = frozenset({"Runtime.exec", "ProcessBuilder"})
_SHELLS = frozenset({"sh", "bash", "zsh", "ksh", "dash", "su", "cmd", "cmd.exe", "powershell", "pwsh"})
_STRING_LITERAL = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
# What may sit between the literals of a constant command: `+`, `,`, brackets, array/list
# builders and keyword arguments (``shell=True``).
_COMMAND_SYNTAX = re.compile(
    r"\bnew\s+String\s*\[\s*\]|\b(?:arrayOf|listOf|mutableListOf|Arrays\.asList|List\.of)\b|\b\w+\s*=\s*\w+|[\s+,(){}\[\]]"
)
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
# A string template is not a constant: Kotlin "$x" / "${x}", Swift "\(x)".
_INTERPOLATION = re.compile(r"\$\{|\$[A-Za-z_]|\\\(")


def _assigned_value(lines: List[str], line_number: int, before_call: str, name: str) -> Optional[str]:
    """The expression assigned to ``name`` above the call (``String cmd = ...``, ``val cmd = ...``,
    ``cmd = ...``), or None unless that assignment is the only place ``name`` appears in the 30
    lines up to the call (``before_call`` is the call line's text before the call). Any other
    mention — a parameter or field it reassigns (``if (cmd == null) cmd = "ls"``), a later
    ``cmd += host``, a parameter shadowing a field — means the value at the call is not known."""
    text = "\n".join(lines[max(0, line_number - 30) : line_number - 1] + [before_call])
    assignment = re.compile(rf"(?:^|[^\w.])(?P<name>{re.escape(name)})\s*(?::\s*[\w.<>?]+\s*)?=(?!=)\s*([^;\n]+)", re.M)
    found = list(assignment.finditer(text))
    if not found:
        return None
    last = found[-1]
    mention = re.compile(rf"(?<![\w.$]){re.escape(name)}\b")
    if mention.search(text, 0, last.start("name")) or mention.search(text, last.end()):
        return None
    return last.group(2).strip()


def _constant_command(rule: str, lines: List[str], line_number: int) -> Optional[str]:
    """Why the commands run on ``line_number`` cannot be injected, or None when one might be:
    "constant" when only string literals make them up, "fixed program" when a literal names a
    program that is not a shell and Runtime.exec / ProcessBuilder runs it with no shell (so
    the dynamic part can only add arguments). The line is graded by its worst call: one finding
    stands for every call on it."""
    grades = [
        _call_grade(rule, lines, line_number, call) for call in _COMMAND_CALLS[rule].finditer(lines[line_number - 1])
    ]
    if not grades or None in grades:
        return None
    return "fixed program" if "fixed program" in grades else "constant"


def _call_grade(rule: str, lines: List[str], line_number: int, call: "re.Match[str]") -> Optional[str]:
    """:func:`_constant_command` for the one command ``call`` on ``line_number``."""
    line = lines[line_number - 1]
    # The call's arguments, read across the lines after it (a call split over several lines).
    args = _body("\n".join(lines[line_number - 1 : line_number + 9]), call.end() - 1, "()")
    if args is None:
        return None
    expr = args.strip()
    if _IDENTIFIER.fullmatch(expr):
        expr = _assigned_value(lines, line_number, line[: call.start()], expr) or expr
    literals = _STRING_LITERAL.findall(expr)
    if not literals:
        return None
    words = [word for literal in literals for word in literal[1:-1].split()]
    # A shell given no command (``exec("su")``, ``ProcessBuilder("sh")``) reads its commands from
    # stdin — the usual way to run root commands — so input reaches it although the call is constant.
    stdin_shell = len(words) == 1 and words[0].rsplit("/", 1)[-1] in _SHELLS
    templated = any(_INTERPOLATION.search(literal) for literal in literals)
    if not templated and not stdin_shell and not _COMMAND_SYNTAX.sub("", _STRING_LITERAL.sub("", expr)):
        return "constant"
    leading = _COMMAND_SYNTAX.sub("", expr.split(literals[0], 1)[0])
    first = literals[0][1:-1].split()
    program = first[0].rsplit("/", 1)[-1] if first else ""
    fixed = program and not _INTERPOLATION.search(program) and program not in _SHELLS
    if rule in _NO_SHELL and not leading and fixed:
        return "fixed program"
    return None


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
        lines = content.splitlines()
        findings: List[SASTFinding] = []
        for i, line in enumerate(lines, 1):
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
                    finding = SASTFinding(
                        vulnerability_type=vuln_type,
                        severity=severity_override or default_severity,
                        title=f"Insecure API usage: {pattern.split('(')[0] if '(' in pattern else pattern}",
                        description=desc,
                        file_path=file_path,
                        line_number=i,
                        code_snippet=line.strip(),
                        cwe_id=cwe_override or default_cwe,
                    )
                    if pattern in _COMMAND_CALLS:
                        self._grade_command(finding, pattern, lines, i)
                    findings.append(finding)
            findings.extend(trust_all.get(i, ()))
        return findings

    @staticmethod
    def _grade_command(finding: SASTFinding, rule: str, lines: List[str], line_number: int) -> None:
        """Lower an OS-command finding whose command cannot be injected: low for a constant
        command, medium for a fixed non-shell program with dynamic arguments (no shell parses
        them, but an argument can still change what the program does)."""
        why = _constant_command(rule, lines, line_number)
        if why == "constant":
            finding.severity = Severity.LOW
            finding.description += ": the command is a constant (only string literals), so no input reaches it"
            finding.recommendation = "Nothing to fix unless the command later takes outside input"
        elif why == "fixed program":
            finding.severity = Severity.MEDIUM
            finding.description += (
                ": the program is a fixed literal and no shell parses the command, so the dynamic part "
                "can only add arguments to it"
            )
            finding.recommendation = "Make sure the dynamic arguments cannot come from outside the app"
        else:
            return
        finding.metadata = {"confidence": "possible"}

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

"""Analyzer extracted from sast_analyzer (mechanical split; see sast/base.py)."""

import json
import zipfile
from collections import defaultdict
from html import escape
from pathlib import Path
from typing import Dict, Any, List, Optional

from framework.security import coverage
from framework.security.sast.base import (
    Severity,
    SASTFinding,
    SASTResult,
    VulnerabilityType,
    default_severity_and_cwe,
)

from framework.security.sast.taint import TaintAnalyzer
from framework.security.sast.control_flow import ControlFlowAnalyzer
from framework.security.sast.crypto import CryptoAnalyzer
from framework.security.sast.insecure_api import InsecureAPIAnalyzer
from framework.security.sast.android_manifest import AndroidManifestAnalyzer
from framework.security.sast.ios_plist import IOSPlistAnalyzer

# Dependency / build-output folders (third-party or generated code), matched as whole path
# components — plus the ``cmake-build-*`` prefix (CLion build dirs) for the default set.
_DEFAULT_EXCLUDES = [
    "node_modules",
    "venv",
    ".venv",
    ".git",
    "__pycache__",
    "build",
    ".build",
    "dist",
    "site-packages",
    "dist-packages",
    "Pods",
    "Carthage",
    ".gradle",
    "DerivedData",
]
_DEFAULT_EXCLUDE_PREFIXES = ("cmake-build-",)
_SOURCE_EXTENSIONS = {".py", ".java", ".kt", ".swift", ".m", ".h", ".js", ".ts", ".dart", ".xml", ".plist"}
_SPECIAL_FILES = ("AndroidManifest.xml", "Info.plist")
# ``language`` -> the source extensions it selects ("auto" = every analyzable file). The
# platform's config files come with it: Android XML for java/kotlin, ObjC + plists for swift.
_LANGUAGE_EXTENSIONS = {
    "python": {".py"},
    "java": {".java", ".xml"},
    "kotlin": {".kt", ".xml"},
    "swift": {".swift", ".m", ".h", ".plist"},
    "javascript": {".js", ".ts"},
    "dart": {".dart"},
}
# SARIF ``properties.security-severity`` from our severity scale, on GitHub code scanning's
# CVSS-like bands (>= 9.0 critical, 7.0-8.9 high, 4.0-6.9 medium, 0.1-3.9 low).
_SECURITY_SEVERITY = {
    Severity.CRITICAL: "9.5",
    Severity.HIGH: "8.0",
    Severity.MEDIUM: "5.5",
    Severity.LOW: "3.0",
    Severity.INFO: "0.0",
}
# App binaries are zip archives of compiled code: SAST over them as text analyzes nothing.
_BINARY_SUFFIXES = {".apk", ".aab", ".ipa"}


def _is_app_binary(path: Path) -> bool:
    """True for an app archive (.apk/.aab/.ipa, or any zip) — not source SAST can read."""
    return path.suffix.lower() in _BINARY_SUFFIXES or zipfile.is_zipfile(path)


def _has_rules(path: Path) -> bool:
    """Whether SAST has rules for ``path``'s language (whatever ``language`` was selected)."""
    return path.name in _SPECIAL_FILES or path.suffix.lower() in _SOURCE_EXTENSIONS


def _language_accepts(path: Path, language: str) -> bool:
    """Whether ``path`` is a file the selected ``language`` covers. AndroidManifest.xml and
    Info.plist are always analyzed — a language filter must not drop the manifest checks."""
    if path.name in _SPECIAL_FILES:
        return True
    if language == "auto":
        return path.suffix.lower() in _SOURCE_EXTENSIONS
    return path.suffix.lower() in _LANGUAGE_EXTENSIONS[language]


_SEVERITY_RANK = {Severity.INFO: 0, Severity.LOW: 1, Severity.MEDIUM: 2, Severity.HIGH: 3, Severity.CRITICAL: 4}
# A mobile project is one with app sources or an app manifest.
_MOBILE_SUFFIXES = {".java", ".kt", ".swift", ".m", ".dart"}
# Folders that hold a mobile project's build / CI scripts (AntennaPod ``scripts/``, NetNewsWire
# ``buildscripts/``, Wonderous ``py/``). Python elsewhere may be the app itself (Kivy /
# python-for-android ``main.py``, Chaquopy ``src/main/python``) or a backend in the same repo.
_TOOLING_DIRS = frozenset(
    {"scripts", "script", "buildscripts", "build-scripts", "tools", "tooling", "ci", "py", "fastlane", "buildSrc"}
    | {"build-logic", "gradle", ".github", ".circleci"}
)
_TOOLING_NOTE = (
    " (in build tooling: a Python script of a mobile app runs on a developer or CI machine, it is not "
    "shipped in the app)"
)


def _is_mobile_project(paths: List[Path]) -> bool:
    """Whether the scanned files are a mobile app's: an app manifest or mobile source code."""
    return any(p.name in _SPECIAL_FILES or p.suffix.lower() in _MOBILE_SUFFIXES for p in paths)


def _is_build_tooling(path: Path, root: Path) -> bool:
    """A Python script in one of a mobile project's build / CI script folders (relative to the
    scanned ``root``)."""
    try:
        folders = path.relative_to(root).parts[:-1]
    except ValueError:
        folders = path.parts[:-1]
    return path.suffix.lower() == ".py" and bool(_TOOLING_DIRS.intersection(folders))


def _as_build_tooling(findings: List[SASTFinding]) -> List[SASTFinding]:
    """Findings in a build/tooling script are at most low: nothing in it reaches the app. A
    hardcoded secret keeps its severity: committed to the repository, it leaks wherever it runs."""
    for f in findings:
        if f.vulnerability_type == VulnerabilityType.HARDCODED_KEY:
            continue
        if f.severity in (Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM):
            f.severity = Severity.LOW
            f.description += _TOOLING_NOTE
            f.metadata = {**f.metadata, "scope": "build tooling"}
    return findings


def _one_per_location(findings: List[SASTFinding], config: List[SASTFinding]) -> List[SASTFinding]:
    """``findings`` plus the manifest / plist analyzer's ``config`` findings, without duplicates.
    The generic insecure-API rule and the manifest / plist analyzer both report
    ``usesCleartextTraffic``, ``allowBackup``, ``debuggable`` and ``NSAllowsArbitraryLoads``: the
    analyzer that parsed the file (and knows the value) keeps it, with the line's code. A traced
    taint flow and the API rule on its sink line (one ``os.system``) are one issue: the more
    severe stays (the flow, with its trace, on a tie). So does one of two identical findings (same line, type and title). Other
    findings of one type on one line are different issues (``"DES/ECB/..."`` is DES and ECB)."""
    covered = {(f.line_number, f.vulnerability_type): f for f in config}
    kept: List[SASTFinding] = []
    seen = set()
    for f in findings:
        key = (f.line_number, f.vulnerability_type)
        twin = covered.get(key)
        if twin is not None:
            twin.code_snippet = twin.code_snippet or f.code_snippet
        elif (key, f.title) not in seen:
            seen.add((key, f.title))
            kept.append(f)
    rules: Dict[tuple, SASTFinding] = {}
    for f in kept:
        key = (f.line_number, f.vulnerability_type)
        if f.taint_flow is None and (
            key not in rules or _SEVERITY_RANK[f.severity] > _SEVERITY_RANK[rules[key].severity]
        ):
            rules[key] = f
    dropped = set()
    for flow in (f for f in kept if f.taint_flow is not None):
        rule = rules.get((flow.line_number, flow.vulnerability_type))
        if rule is not None:
            dropped.add(id(rule) if _SEVERITY_RANK[flow.severity] >= _SEVERITY_RANK[rule.severity] else id(flow))
    return [f for f in kept if id(f) not in dropped] + config


def _group_by_path(findings: List[SASTFinding]) -> Dict[str, List[SASTFinding]]:
    """Index findings by their file_path, preserving each file's finding order."""
    out: Dict[str, List[SASTFinding]] = defaultdict(list)
    for f in findings:
        out[f.file_path].append(f)
    return out


class SASTAnalyzer:
    """
    Comprehensive SAST Analyzer

    Combines all static analysis techniques.
    """

    def __init__(self) -> None:
        self.taint_analyzer = TaintAnalyzer()
        self.control_flow_analyzer = ControlFlowAnalyzer()
        self.crypto_analyzer = CryptoAnalyzer()
        self.api_analyzer = InsecureAPIAnalyzer()
        self.android_analyzer = AndroidManifestAnalyzer()
        self.ios_analyzer = IOSPlistAnalyzer()

    def _taint_findings(self, file_path: Path) -> List[SASTFinding]:
        """Taint-flow findings for one file, typed by the flow's vulnerability class."""
        findings: List[SASTFinding] = []
        # Python flows are traced through the AST. Any other language gets a file-wide substring
        # heuristic (a name assigned near "getText()" and later named on a "Log.d(" line), which
        # is not a traced flow: at most low, "possible".
        heuristic = file_path.suffix.lower() != ".py"
        for flow in self.taint_analyzer.analyze_file(file_path):
            # Severity and CWE must reflect the actual vulnerability type of the flow
            # (SQLi -> CWE-89, command injection -> CWE-78, ...) rather than a blanket
            # HIGH / CWE-20 for every taint finding.
            severity, cwe_id = default_severity_and_cwe(flow.vulnerability_type)
            description = f"User-controlled data flows from {flow.source.name} to {flow.sink.name}"
            if heuristic:
                severity = Severity.LOW
                description = (
                    f"Possible flow from {flow.source.name} to {flow.sink.name} "
                    "(a line-based guess for non-Python code, not a traced data flow)"
                )
            findings.append(
                SASTFinding(
                    vulnerability_type=flow.vulnerability_type,
                    severity=severity,
                    title=f"{'Possible tainted' if heuristic else 'Tainted'} data flow to {flow.sink.sink_type}",
                    description=description,
                    file_path=str(file_path),
                    line_number=flow.sink.line_number,
                    taint_flow=flow,
                    cwe_id=cwe_id,
                    metadata={"confidence": "possible"} if heuristic else {},
                )
            )
        return findings

    def analyze_file(self, file_path: Path, enable_taint: bool = True, enable_crypto: bool = True) -> List[SASTFinding]:
        """Analyze a single file"""
        findings = self._taint_findings(file_path) if enable_taint else []

        # Control flow analysis (Python)
        if file_path.suffix.lower() == ".py":
            findings.extend(self.control_flow_analyzer.analyze_python(file_path))

        # Cryptographic + insecure-API analysis (regex line scanners)
        if enable_crypto:
            findings.extend(self.crypto_analyzer.analyze(file_path))
        findings.extend(self.api_analyzer.analyze(file_path))
        return _one_per_location(findings, self._config_findings(file_path))

    def _config_findings(self, file_path: Path, root: Optional[Path] = None) -> List[SASTFinding]:
        """The Android manifest / iOS Info.plist analyzer's findings for ``file_path`` (scanned
        from ``root``)."""
        if file_path.name == "AndroidManifest.xml":
            return self.android_analyzer.analyze(file_path, root)
        if file_path.name == "Info.plist":
            return self.ios_analyzer.analyze(file_path)
        return []

    @staticmethod
    def _walk(directory: Path, recursive: bool, exclude_patterns: Optional[List[str]]) -> List[Path]:
        """The files under ``directory`` SAST looks at, whatever their language.

        An exclude entry drops a file when it equals one of the file's path components
        RELATIVE to ``directory`` — so a checkout under ``/builds/...`` (every GitLab CI job)
        or ``rebuild-2026/`` is still scanned, and ``.git`` does not swallow ``.github``.
        """
        exclude = set(exclude_patterns or _DEFAULT_EXCLUDES)
        prefixes: tuple[str, ...] = () if exclude_patterns else _DEFAULT_EXCLUDE_PREFIXES

        def excluded(parts: tuple[str, ...]) -> bool:
            return bool(exclude.intersection(parts)) or any(part.startswith(prefixes) for part in parts)

        return [
            p
            for p in directory.glob("**/*" if recursive else "*")
            if p.is_file() and not excluded(p.relative_to(directory).parts)
        ]

    @classmethod
    def _collect_files(
        cls, directory: Path, recursive: bool, exclude_patterns: Optional[List[str]], language: str
    ) -> List[Path]:
        """The files under ``directory`` that SAST analyzes (see :meth:`_walk`)."""
        return [p for p in cls._walk(directory, recursive, exclude_patterns) if _language_accepts(p, language)]

    def analyze_directory(
        self,
        directory: Path,
        recursive: bool = True,
        exclude_patterns: Optional[List[str]] = None,
        language: str = "auto",
        enable_taint: bool = True,
        enable_crypto: bool = True,
    ) -> List[SASTFinding]:
        """Analyze all files in a directory.

        The crypto + insecure-API regex scans run as ONE batched ``native.scan_lines`` pass each
        (RegexSet — a single DFA, files scanned in parallel) rather than a search per rule per
        line per file; the other analyzers (taint / control-flow / manifest / plist) stay
        per-file. Finding order is unchanged — per file: taint, control-flow, crypto,
        insecure-API, manifest, plist — so results are identical to the per-file path.
        """
        file_paths = self._collect_files(directory, recursive, exclude_patterns, language)
        return self._analyze_paths(file_paths, enable_taint, enable_crypto, directory)

    def _analyze_paths(
        self, file_paths: List[Path], enable_taint: bool, enable_crypto: bool, root: Path
    ) -> List[SASTFinding]:
        """Batched analysis of already-selected files under ``root`` (see :meth:`analyze_directory`)."""
        # Read each file once; batch the two regex analyzers across all readable files.
        loaded: List[tuple] = []
        for path in file_paths:
            try:
                loaded.append((path, path.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError):
                loaded.append((path, None))
        scan_input = [(p, c) for p, c in loaded if c is not None]
        crypto_by = _group_by_path(self.crypto_analyzer.analyze_files(scan_input, root)) if enable_crypto else {}
        api_by = _group_by_path(self.api_analyzer.analyze_files(scan_input))

        mobile = _is_mobile_project(file_paths)
        findings: List[SASTFinding] = []
        for path, content in loaded:
            file_findings = self._taint_findings(path) if enable_taint else []
            if path.suffix.lower() == ".py":
                file_findings.extend(self.control_flow_analyzer.analyze_python(path))
            file_findings.extend(crypto_by.get(str(path), []))
            file_findings.extend(api_by.get(str(path), []))
            file_findings = _one_per_location(file_findings, self._config_findings(path, root))
            tooling = mobile and _is_build_tooling(path, root)
            findings.extend(_as_build_tooling(file_findings) if tooling else file_findings)
        return findings

    def get_summary(self, findings: List[SASTFinding]) -> Dict[str, Any]:
        """Get analysis summary"""
        by_severity: Dict[str, int] = {}
        by_type: Dict[str, int] = {}
        by_cwe: Dict[str, int] = {}

        for finding in findings:
            # By severity
            sev = finding.severity.value
            by_severity[sev] = by_severity.get(sev, 0) + 1

            # By type
            vtype = finding.vulnerability_type.value
            by_type[vtype] = by_type.get(vtype, 0) + 1

            # By CWE
            if finding.cwe_id:
                by_cwe[finding.cwe_id] = by_cwe.get(finding.cwe_id, 0) + 1

        return {
            "total_findings": len(findings),
            "by_severity": by_severity,
            "by_type": by_type,
            "by_cwe": by_cwe,
            "critical": by_severity.get("critical", 0),
            "high": by_severity.get("high", 0),
            "medium": by_severity.get("medium", 0),
            "low": by_severity.get("low", 0),
        }

    def export_sarif(self, findings: List[SASTFinding], output_path: Path) -> None:
        """Export findings in SARIF format"""
        sarif: Dict[str, Any] = {
            "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json",
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "Mobiscout SAST",
                            "version": "1.0.0",
                            "informationUri": "https://mobiscout-framework.dev",
                            "rules": [],
                        }
                    },
                    "results": [],
                }
            ],
        }

        rules = {}
        results = []

        for finding in findings:
            # Code scanning reads security-severity from the RULE, so one rule holds one severity:
            # a finding below or above its type's default (a "possible" low hardcoded key, an
            # eval() critical) gets its own "<type>/<severity>" rule.
            rule_id = finding.vulnerability_type.value
            if finding.severity != default_severity_and_cwe(finding.vulnerability_type)[0]:
                rule_id = f"{rule_id}/{finding.severity.value}"

            if rule_id not in rules:
                rules[rule_id] = {
                    "id": rule_id,
                    "name": finding.title,
                    "shortDescription": {"text": finding.title},
                    "fullDescription": {"text": finding.description},
                    "defaultConfiguration": {
                        "level": "error" if finding.severity in [Severity.CRITICAL, Severity.HIGH] else "warning"
                    },
                    "properties": {
                        "security-severity": _SECURITY_SEVERITY[finding.severity],
                    },
                }

            results.append(
                {
                    "ruleId": rule_id,
                    "level": "error" if finding.severity in [Severity.CRITICAL, Severity.HIGH] else "warning",
                    "message": {"text": finding.description},
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": finding.file_path},
                                "region": {"startLine": finding.line_number, "startColumn": finding.column or 1},
                            }
                        }
                    ],
                }
            )

        sarif["runs"][0]["tool"]["driver"]["rules"] = list(rules.values())
        sarif["runs"][0]["results"] = results

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(sarif, f, indent=2)

    def analyze(
        self,
        source_path: Path,
        language: str = "auto",
        enable_taint: bool = True,
        enable_crypto: bool = True,
        recursive: bool = True,
        exclude_patterns: Optional[List[str]] = None,
    ) -> SASTResult:
        """
        CLI-compatible analyze method that returns SASTResult wrapper.

        Args:
            source_path: Path to file or directory to analyze
            language: Target language (auto, python, java, kotlin, swift, javascript, dart); "all"
                is "auto", recorded as requested
            enable_taint: Enable taint analysis
            enable_crypto: Enable cryptographic weakness detection
            recursive: Recursively analyze directories
            exclude_patterns: Folder/file names to exclude (matched as whole path components)

        Returns:
            SASTResult with findings and metadata. ``files_scanned == 0`` means nothing was
            analyzed — callers must not present that as a clean result. ``not_analysed`` counts,
            by extension, the source files of a language SAST has no rules for.

        Raises:
            ValueError: for an unknown ``language``, or an app binary (.apk/.aab/.ipa) as
                ``source_path`` — SAST reads source, so it would analyze nothing in one.
        """
        requested = language
        language = "auto" if language == "all" else language
        if language != "auto" and language not in _LANGUAGE_EXTENSIONS:
            raise ValueError(f"Unsupported language {language!r}; choose auto or one of {sorted(_LANGUAGE_EXTENSIONS)}")
        if source_path.is_file() and _is_app_binary(source_path):
            raise ValueError(
                f"{source_path} is an app binary, not source code — SAST would analyze nothing in it. "
                f"Use `mobiscout security comprehensive {source_path} -p android|ios -n <AppName>` "
                "(decompiles it, then runs SAST on the output) or `mobiscout security scan` for binary checks."
            )

        findings: List[SASTFinding] = []
        files_scanned = 0
        not_analysed: Dict[str, int] = {}

        if source_path.is_file():
            # A file named explicitly is analyzed whatever its extension — unless a language was
            # chosen, or it is source in a language SAST has no rules for (counted, not analyzed).
            not_analysed = coverage.split_by_reads([source_path], _has_rules)[1]
            if not not_analysed and (language == "auto" or _language_accepts(source_path, language)):
                findings = self.analyze_file(source_path, enable_taint=enable_taint, enable_crypto=enable_crypto)
                files_scanned = 1
        elif source_path.is_dir():
            walked = self._walk(source_path, recursive, exclude_patterns)
            file_paths = [p for p in walked if _language_accepts(p, language)]
            findings = self._analyze_paths(file_paths, enable_taint, enable_crypto, source_path)
            files_scanned = len(file_paths)
            not_analysed = coverage.split_by_reads(walked, _has_rules)[1]

        return SASTResult(
            findings=findings,
            source_path=str(source_path),
            language=requested,
            files_scanned=files_scanned,
            not_analysed=not_analysed,
        )

    def export_html(self, result: SASTResult, output_path: Path) -> None:
        """Export SAST results to HTML report"""
        summary = result.get_summary()

        html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>SAST Analysis Report</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; margin: 0; padding: 20px; background: #f5f5f5; }}
        .container {{ max-width: 1200px; margin: 0 auto; }}
        h1 {{ color: #333; border-bottom: 2px solid #007bff; padding-bottom: 10px; }}
        .summary {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 20px; margin: 20px 0; }}
        .summary-card {{ background: white; padding: 20px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); text-align: center; }}
        .summary-card h3 {{ margin: 0 0 10px; color: #666; font-size: 14px; text-transform: uppercase; }}
        .summary-card .value {{ font-size: 36px; font-weight: bold; }}
        .critical {{ color: #dc3545; }}
        .high {{ color: #fd7e14; }}
        .medium {{ color: #ffc107; }}
        .low {{ color: #28a745; }}
        .findings {{ background: white; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }}
        .finding {{ padding: 20px; border-bottom: 1px solid #eee; }}
        .finding:last-child {{ border-bottom: none; }}
        .finding-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }}
        .finding-title {{ font-weight: bold; font-size: 16px; }}
        .severity-badge {{ padding: 4px 12px; border-radius: 4px; font-size: 12px; font-weight: bold; text-transform: uppercase; }}
        .severity-critical {{ background: #dc3545; color: white; }}
        .severity-high {{ background: #fd7e14; color: white; }}
        .severity-medium {{ background: #ffc107; color: #333; }}
        .severity-low {{ background: #28a745; color: white; }}
        .severity-info {{ background: #17a2b8; color: white; }}
        .finding-details {{ color: #666; font-size: 14px; }}
        .finding-location {{ font-family: monospace; background: #f8f9fa; padding: 4px 8px; border-radius: 4px; font-size: 12px; }}
        .code-snippet {{ background: #2d2d2d; color: #f8f8f2; padding: 10px; border-radius: 4px; font-family: monospace; overflow-x: auto; margin-top: 10px; }}
        .metadata {{ margin-top: 10px; display: flex; gap: 15px; flex-wrap: wrap; }}
        .metadata span {{ font-size: 12px; color: #666; }}
        .metadata strong {{ color: #333; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>SAST Analysis Report</h1>
        <p><strong>Source:</strong> {escape(result.source_path)}</p>
        <p><strong>Scan Time:</strong> {escape(result.scan_time)}</p>
        <p><strong>Files Scanned:</strong> {result.files_scanned}</p>

        <div class="summary">
            <div class="summary-card">
                <h3>Total Findings</h3>
                <div class="value">{summary['total_findings']}</div>
            </div>
            <div class="summary-card">
                <h3>Critical</h3>
                <div class="value critical">{summary['critical']}</div>
            </div>
            <div class="summary-card">
                <h3>High</h3>
                <div class="value high">{summary['high']}</div>
            </div>
            <div class="summary-card">
                <h3>Medium</h3>
                <div class="value medium">{summary['medium']}</div>
            </div>
            <div class="summary-card">
                <h3>Low</h3>
                <div class="value low">{summary['low']}</div>
            </div>
        </div>

        <h2>Findings</h2>
        <div class="findings">
"""

        if not result.findings:
            html_content += '            <div class="finding"><p>No vulnerabilities found.</p></div>\n'
        else:
            for finding in result.findings:
                severity_class = f"severity-{finding.severity.value}"
                html_content += f"""            <div class="finding">
                <div class="finding-header">
                    <span class="finding-title">{escape(finding.title)}</span>
                    <span class="severity-badge {severity_class}">{finding.severity.value}</span>
                </div>
                <p class="finding-details">{escape(finding.description)}</p>
                <p class="finding-location">{escape(finding.file_path)}:{finding.line_number}</p>
"""
                if finding.code_snippet:
                    escaped_snippet = escape(finding.code_snippet)
                    html_content += f'                <pre class="code-snippet">{escaped_snippet}</pre>\n'

                if finding.recommendation:
                    html_content += (
                        f"                <p><strong>Recommendation:</strong> {escape(finding.recommendation)}</p>\n"
                    )

                html_content += '                <div class="metadata">\n'
                if finding.cwe_id:
                    html_content += f"                    <span><strong>CWE:</strong> {escape(finding.cwe_id)}</span>\n"
                if finding.owasp_category:
                    html_content += (
                        f"                    <span><strong>OWASP:</strong> {escape(finding.owasp_category)}</span>\n"
                    )
                html_content += (
                    f"                    <span><strong>Type:</strong> {finding.vulnerability_type.value}</span>\n"
                )
                html_content += "                </div>\n"
                html_content += "            </div>\n"

        html_content += """        </div>
    </div>
</body>
</html>
"""

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_content)

"""Analyzer extracted from advanced_security (mechanical split; see advanced/base.py)."""

import fnmatch
import hashlib
import logging
import re
from pathlib import Path
from typing import ClassVar, List

from framework.security.coverage import files_under
from framework.security.advanced.base import (
    OWASPMobileTop10,
    RiskLevel,
    SecurityVulnerability,
)

logger = logging.getLogger(__name__)


class SecureCodingAnalyzer:
    """
    Analyzes code for secure coding practices
    """

    # Source files analyze reads.
    SOURCE_GLOBS: ClassVar[List[str]] = ["*.java", "*.kt", "*.swift", "*.m", "*.py", "*.js", "*.ts"]

    def __init__(self) -> None:
        self.insecure_patterns = [
            # Insecure random. Require a word boundary and reject the secure
            # variants: "SecureRandom()" / "MockRandom()" must NOT match, while
            # "new Random()" must. The negative lookbehind stops the "Random"
            # alternative from firing when preceded by "Secure"/"Mock".
            (
                re.compile(r"(?<!Secure)(?<!Mock)\bRandom\s*\(|Math\.random|\brand\(\)", re.I),
                "Insecure Random Number Generator",
                "Use SecureRandom/arc4random for security-sensitive operations",
                [330],
            ),
            # SQL Injection
            (
                re.compile(r"rawQuery\s*\([^)]*\+|execSQL\s*\([^)]*\+", re.I),
                "Potential SQL Injection",
                "Use parameterized queries instead of string concatenation",
                [89],
            ),
            # WebView JavaScript
            (
                re.compile(r"setJavaScriptEnabled\s*\(\s*true\s*\)", re.I),
                "WebView JavaScript Enabled",
                "Only enable JavaScript if necessary and validate all inputs",
                [79],
            ),
            # Insecure WebView
            (
                re.compile(r"setAllowFileAccess\s*\(\s*true\s*\)", re.I),
                "WebView File Access Enabled",
                "Disable file access in WebView unless absolutely necessary",
                [200],
            ),
            # Clipboard
            (
                re.compile(r"ClipboardManager|UIPasteboard", re.I),
                "Clipboard Usage Detected",
                "Avoid storing sensitive data in clipboard; it's accessible to other apps",
                [200],
            ),
            # World-readable/writable files
            (
                re.compile(r"MODE_WORLD_READABLE|MODE_WORLD_WRITEABLE", re.I),
                "World-Accessible File Mode",
                "Use MODE_PRIVATE for files containing sensitive data",
                [732],
            ),
            # Hardcoded IV
            (
                re.compile(r'IvParameterSpec\s*\(\s*["\'][^"\']+["\']\s*\.getBytes', re.I),
                "Hardcoded Initialization Vector",
                "Generate random IVs for each encryption operation",
                [329],
            ),
        ]

    def reads(self, path: Path) -> bool:
        """Whether ``analyze`` reads ``path`` (a ``SOURCE_GLOBS`` file)."""
        return any(fnmatch.fnmatchcase(path.name, g) for g in self.SOURCE_GLOBS)

    def reads_any(self, source_dir: Path) -> bool:
        """Whether ``analyze`` would read at least one file under ``source_dir``."""
        return any(next(source_dir.rglob(g), None) is not None for g in self.SOURCE_GLOBS)

    def analyze(self, source_dir: Path) -> List[SecurityVulnerability]:
        """Analyze the source files under ``source_dir`` (or the one file it names) for insecure practices."""
        vulnerabilities = []

        for file_path in files_under(source_dir):
            if self.reads(file_path):
                try:
                    content = file_path.read_text(encoding="utf-8", errors="ignore")

                    for pattern, title, remediation, cwes in self.insecure_patterns:
                        for match in pattern.finditer(content):
                            line_num = content[: match.start()].count("\n") + 1

                            vulnerabilities.append(
                                SecurityVulnerability(
                                    id=f"CODE-{hashlib.md5(f'{file_path}:{line_num}:{title}'.encode()).hexdigest()[:8]}",
                                    title=title,
                                    description=f"Insecure coding practice detected: {title}",
                                    owasp_category=OWASPMobileTop10.M4_INSUFFICIENT_INPUT_OUTPUT,
                                    risk_level=RiskLevel.MEDIUM,
                                    cvss_score=5.5,
                                    cwe_ids=cwes,
                                    location=f"{file_path}:{line_num}",
                                    evidence=match.group(0)[:100],
                                    remediation=remediation,
                                    references=[],
                                )
                            )

                except Exception as e:
                    logger.warning(f"Could not analyze {file_path}: {e}")

        return vulnerabilities


# ============================================================================
# Advanced Security Scanner (Main Interface)
# ============================================================================

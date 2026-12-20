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


class PrivacyComplianceChecker:
    """
    Checks for privacy compliance issues (GDPR, CCPA)
    """

    # Source files check_pii_logging reads.
    SOURCE_GLOBS: ClassVar[List[str]] = ["*.java", "*.kt", "*.swift", "*.m", "*.py", "*.js", "*.ts"]

    def __init__(self) -> None:
        self.pii_patterns = {
            "email": re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"),
            # Require real phone formatting so a bare integer like "12345" is
            # not flagged. Either strict E.164 (leading '+' and >= 7 digits),
            # or digit groups joined by separators (space/dot/dash/parens).
            "phone": re.compile(
                r"\+[1-9]\d{6,14}\b" r"|(?:\+?\d{1,4}[\s.\-])?\(?\d{2,4}\)?[\s.\-]\d{2,4}[\s.\-]\d{2,4}"
            ),
            "ssn": re.compile(r"\d{3}-\d{2}-\d{4}"),
            "credit_card": re.compile(r"\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}"),
            "ip_address": re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}"),
        }

        self.tracking_patterns = [
            re.compile(r"google[_-]?analytics", re.I),
            re.compile(r"facebook[_-]?sdk", re.I),
            re.compile(r"firebase[_-]?analytics", re.I),
            re.compile(r"amplitude", re.I),
            re.compile(r"mixpanel", re.I),
            re.compile(r"appsflyer", re.I),
            re.compile(r"adjust\.com", re.I),
        ]

    def reads(self, path: Path, source_dir: Path) -> bool:
        """Whether the logging or tracking-SDK check run on ``source_dir`` reads ``path``: a
        ``SOURCE_GLOBS`` file, a Gradle file, or ``source_dir``'s Podfile."""
        globs = [*self.SOURCE_GLOBS, "*.gradle*"]
        return path == source_dir / "Podfile" or any(fnmatch.fnmatchcase(path.name, g) for g in globs)

    def reads_any(self, source_dir: Path) -> bool:
        """Whether the logging or tracking-SDK check would read at least one file under ``source_dir``."""
        globs = [*self.SOURCE_GLOBS, "*.gradle*"]
        return (source_dir / "Podfile").exists() or any(next(source_dir.rglob(g), None) is not None for g in globs)

    def check_pii_logging(self, source_dir: Path) -> List[SecurityVulnerability]:
        """Check for PII being logged"""
        vulnerabilities = []

        log_patterns = [
            re.compile(r"Log\.[divwe]\s*\([^)]*", re.I),
            re.compile(r"NSLog\s*\([^)]*", re.I),
            re.compile(r"print\s*\([^)]*", re.I),
            re.compile(r"console\.log\s*\([^)]*", re.I),
            re.compile(r"logger\.\w+\s*\([^)]*", re.I),
        ]

        for file_path in files_under(source_dir):
            if any(fnmatch.fnmatchcase(file_path.name, g) for g in self.SOURCE_GLOBS):
                try:
                    content = file_path.read_text(encoding="utf-8", errors="ignore")

                    for log_pattern in log_patterns:
                        for match in log_pattern.finditer(content):
                            log_statement = match.group(0)

                            for pii_type, pii_pattern in self.pii_patterns.items():
                                if pii_pattern.search(log_statement):
                                    line_num = content[: match.start()].count("\n") + 1
                                    vulnerabilities.append(
                                        SecurityVulnerability(
                                            id=f"PRIVACY-LOG-{hashlib.md5(f'{file_path}:{line_num}'.encode()).hexdigest()[:8]}",
                                            title=f"PII ({pii_type}) Potentially Logged",
                                            description=f"A log statement may be logging {pii_type} data, "
                                            "which violates GDPR/CCPA requirements.",
                                            owasp_category=OWASPMobileTop10.M6_INADEQUATE_PRIVACY,
                                            risk_level=RiskLevel.HIGH,
                                            cvss_score=7.0,
                                            cwe_ids=[532],  # CWE-532: Insertion of Sensitive Info into Log
                                            location=f"{file_path}:{line_num}",
                                            evidence=f"Log statement: {log_statement[:100]}...",
                                            remediation="Remove PII from log statements or redact sensitive data.",
                                            references=["https://gdpr-info.eu/art-5-gdpr/"],
                                        )
                                    )

                except Exception as e:
                    logger.warning(f"Could not analyze {file_path}: {e}")

        return vulnerabilities

    def check_tracking_sdks(self, source_dir: Path) -> List[SecurityVulnerability]:
        """Check for third-party tracking SDKs without consent"""
        vulnerabilities = []
        found_trackers = set()

        # Check Gradle files
        for gradle_file in (p for p in files_under(source_dir) if fnmatch.fnmatchcase(p.name, "*.gradle*")):
            try:
                content = gradle_file.read_text(encoding="utf-8", errors="ignore")
                for pattern in self.tracking_patterns:
                    if pattern.search(content):
                        found_trackers.add(pattern.pattern)
            except Exception:
                pass

        # Check Podfile
        podfile = source_dir / "Podfile"
        if podfile.exists():
            try:
                content = podfile.read_text(encoding="utf-8")
                for pattern in self.tracking_patterns:
                    if pattern.search(content):
                        found_trackers.add(pattern.pattern)
            except Exception:
                pass

        if found_trackers:
            vulnerabilities.append(
                SecurityVulnerability(
                    id="PRIVACY-TRACKERS",
                    title="Third-Party Tracking SDKs Detected",
                    description=f"The app includes tracking SDKs: {', '.join(found_trackers)}. "
                    "Ensure proper user consent is obtained before tracking.",
                    owasp_category=OWASPMobileTop10.M6_INADEQUATE_PRIVACY,
                    risk_level=RiskLevel.MEDIUM,
                    cvss_score=5.0,
                    cwe_ids=[359],  # CWE-359: Privacy Violation
                    location="Dependencies",
                    evidence=f"Found trackers: {found_trackers}",
                    remediation="Implement consent management platform (CMP) and obtain "
                    "explicit user consent before enabling tracking.",
                    references=["https://gdpr-info.eu/art-7-gdpr/"],
                )
            )

        return vulnerabilities


# ============================================================================
# Root/Jailbreak Detection Analyzer
# ============================================================================

"""Analyzer extracted from advanced_security (mechanical split; see advanced/base.py)."""

import json
import logging
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from framework.security.advanced.base import (
    OWASPMobileTop10,
    RiskLevel,
    SecurityVulnerability,
)

from framework.security import coverage
from framework.security.advanced.secrets import HardcodedSecretsScanner
from framework.security.advanced.pinning import CertificatePinningAnalyzer
from framework.security.advanced.binary import BinarySecurityAnalyzer
from framework.security.advanced.privacy import PrivacyComplianceChecker
from framework.security.advanced.jailbreak import RootJailbreakAnalyzer
from framework.security.advanced.secure_coding import SecureCodingAnalyzer

logger = logging.getLogger(__name__)

# The checks that read a project's source tree (they cannot run on an app binary).
_SOURCE_CHECKS = (
    "Hardcoded secrets",
    "Certificate pinning",
    "Privacy compliance",
    "Root/jailbreak detection",
    "Secure coding",
)
# The platform source the pinning/root checks look for; without it they would report every
# protection as missing.
_SOURCE_GLOBS = {"android": ("*.java", "*.kt"), "ios": ("*.swift", "*.m", "*.mm")}


class AdvancedSecurityScanner:
    """
    Enterprise-grade security scanner

    Provides comprehensive security analysis for mobile applications
    """

    def __init__(self) -> None:
        self.secrets_scanner = HardcodedSecretsScanner()
        self.cert_analyzer = CertificatePinningAnalyzer()
        self.binary_analyzer = BinarySecurityAnalyzer()
        self.privacy_checker = PrivacyComplianceChecker()
        self.root_analyzer = RootJailbreakAnalyzer()
        self.code_analyzer = SecureCodingAnalyzer()

        self.all_vulnerabilities: List[SecurityVulnerability] = []
        # Names of the checks the last full_scan ran, and (name, reason) for those it could not.
        self.checks_run: List[str] = []
        self.not_analysed: List[Tuple[str, str]] = []
        self.scan_start_time: Optional[datetime] = None
        self.scan_end_time: Optional[datetime] = None

    def full_scan(self, project_dir: Path, platform: str = "android") -> Dict[str, Any]:
        """
        Perform comprehensive security scan

        Every check that could not run is recorded in ``self.not_analysed`` with its reason
        instead of contributing findings: the pinning and root/jailbreak checks report a
        protection as *missing* when no pattern matched, so run over no source (an APK/IPA
        path, or a folder without platform source) they would claim missing protections in
        code that was never read.

        Args:
            project_dir: Path to project directory
            platform: 'android' or 'ios'

        Returns:
            Comprehensive security report
        """
        self.scan_start_time = datetime.now()
        self.all_vulnerabilities = []
        self.checks_run = []
        self.not_analysed = []

        logger.info(f"Starting security scan of {project_dir}")

        if project_dir.is_file():
            self.not_analysed.append(
                (
                    "Source checks (" + ", ".join(_SOURCE_CHECKS).lower() + ")",
                    f"{project_dir.name} is a file; these checks read a project's source — pass the project directory",
                )
            )
            if project_dir.suffix.lower() == ".apk":
                self._binary_checks([project_dir], [])
            else:
                self.not_analysed.append(("Binary analysis", f"not supported for {project_dir.suffix or 'this'} files"))
            self.scan_end_time = datetime.now()
            return self.generate_report()

        exts = _SOURCE_GLOBS.get(platform, _SOURCE_GLOBS["android"])
        has_source = any(next(project_dir.rglob(ext), None) is not None for ext in exts)
        no_source = f"no {'/'.join(e[1:] for e in exts)} files under {project_dir}"
        files = coverage.files_under(project_dir)

        # 1. Hardcoded secrets scan (a check that read no file found nothing because it read nothing)
        if self.secrets_scanner.reads_any(project_dir):
            logger.info("Scanning for hardcoded secrets...")
            self.all_vulnerabilities.extend(self.secrets_scanner.scan_directory(project_dir))
            self.checks_run.append("Hardcoded secrets")
            self._note_unread("Hardcoded secrets", files, self.secrets_scanner.reads)
        else:
            self.not_analysed.append(("Hardcoded secrets", f"no source or config file it reads under {project_dir}"))

        # 2. Certificate pinning analysis (claims "missing" on no match, so it needs source)
        if has_source:
            logger.info("Analyzing certificate pinning...")
            if platform == "android":
                self.all_vulnerabilities.extend(self.cert_analyzer.analyze_android(project_dir))
            else:
                self.all_vulnerabilities.extend(self.cert_analyzer.analyze_ios(project_dir))
            self.checks_run.append("Certificate pinning")
            self._note_unread("Certificate pinning", files, lambda p: self.cert_analyzer.reads(p, platform))
        else:
            self.not_analysed.append(("Certificate pinning", no_source))

        # 3. Privacy compliance
        if self.privacy_checker.reads_any(project_dir):
            logger.info("Checking privacy compliance...")
            self.all_vulnerabilities.extend(self.privacy_checker.check_pii_logging(project_dir))
            self.all_vulnerabilities.extend(self.privacy_checker.check_tracking_sdks(project_dir))
            self.checks_run.append("Privacy compliance")
            self._note_unread("Privacy compliance", files, lambda p: self.privacy_checker.reads(p, project_dir))
        else:
            self.not_analysed.append(("Privacy compliance", f"no source, Gradle file or Podfile under {project_dir}"))

        # 4. Root/Jailbreak detection (claims "missing" on no match, so it needs source)
        if has_source:
            logger.info("Analyzing root/jailbreak detection...")
            self.all_vulnerabilities.extend(self.root_analyzer.analyze(project_dir, platform))
            self.checks_run.append("Root/jailbreak detection")
            self._note_unread("Root/jailbreak detection", files, lambda p: self.root_analyzer.reads(p, platform))
        else:
            self.not_analysed.append(("Root/jailbreak detection", no_source))

        # 5. Secure coding practices
        if self.code_analyzer.reads_any(project_dir):
            logger.info("Analyzing secure coding practices...")
            self.all_vulnerabilities.extend(self.code_analyzer.analyze(project_dir))
            self.checks_run.append("Secure coding")
            self._note_unread("Secure coding", files, self.code_analyzer.reads)
        else:
            self.not_analysed.append(("Secure coding", f"no source file under {project_dir}"))

        # 6./7. Binary analysis of any APK and native library in the project
        self._binary_checks(list(project_dir.rglob("*.apk")), list(project_dir.rglob("*.so")))

        self.scan_end_time = datetime.now()

        return self.generate_report()

    def _note_unread(self, check: str, files: List[Path], reads: Callable[[Path], bool]) -> None:
        """Record under ``not_analysed`` the source files, by language, a ``check`` that ran did
        not read (it has no rules for them): its result covers only the files it read."""
        unread = coverage.split_by_reads(files, reads)[1]
        if unread:
            self.not_analysed.append((f"{check} (in part)", "no rules for " + ", ".join(coverage.describe(unread))))

    def _binary_checks(self, apk_files: List[Path], so_files: List[Path]) -> None:
        """Run the APK (apktool) and native-library (readelf) checks on each file.

        Both analyzers return an empty list when they could not read a file, which alone would
        read as "no binary issues"; such a file is recorded as not analysed with the reason.
        """
        for files, name, analyze in (
            (apk_files, "Binary analysis (APK)", self.binary_analyzer.analyze_android_apk),
            (so_files, "Native library analysis", self.binary_analyzer.analyze_native_libraries),
        ):
            analysed = 0
            for path in files:
                logger.info(f"{name}: {path}")
                found = analyze(path)
                if self.binary_analyzer.last_error:
                    self.not_analysed.append((f"{name}: {path.name}", self.binary_analyzer.last_error))
                    continue
                self.all_vulnerabilities.extend(found)
                analysed += 1
            if analysed:
                self.checks_run.append(name)

    def generate_report(self) -> Dict[str, Any]:
        """Generate comprehensive security report"""
        # Calculate risk score — none when no check ran: "0.0 / MINIMAL" would read as clean.
        nothing_ran = not self.checks_run and bool(self.not_analysed)
        risk_score: Optional[float] = None if nothing_ran else self._calculate_risk_score()

        # Group by category
        by_category: Dict[str, List[Dict[str, Any]]] = {}
        for vuln in self.all_vulnerabilities:
            cat = vuln.owasp_category.value
            if cat not in by_category:
                by_category[cat] = []
            by_category[cat].append(vuln.to_dict())

        # Group by severity
        by_severity: Dict[str, List[Dict[str, Any]]] = {level.name: [] for level in RiskLevel}
        for vuln in self.all_vulnerabilities:
            by_severity[vuln.risk_level.name].append(vuln.to_dict())

        return {
            "scan_info": {
                "start_time": self.scan_start_time.isoformat() if self.scan_start_time else None,
                "end_time": self.scan_end_time.isoformat() if self.scan_end_time else None,
                "duration_seconds": (
                    (self.scan_end_time - self.scan_start_time).total_seconds()
                    if self.scan_start_time and self.scan_end_time
                    else 0
                ),
                "total_vulnerabilities": len(self.all_vulnerabilities),
            },
            "risk_assessment": {
                "overall_score": risk_score,
                "rating": "NOT ANALYSED" if risk_score is None else self._get_risk_rating(risk_score),
                "critical_count": len([v for v in self.all_vulnerabilities if v.risk_level == RiskLevel.CRITICAL]),
                "high_count": len([v for v in self.all_vulnerabilities if v.risk_level == RiskLevel.HIGH]),
                "medium_count": len([v for v in self.all_vulnerabilities if v.risk_level == RiskLevel.MEDIUM]),
                "low_count": len([v for v in self.all_vulnerabilities if v.risk_level == RiskLevel.LOW]),
            },
            "checks_run": list(self.checks_run),
            "not_analysed": [{"check": name, "reason": reason} for name, reason in self.not_analysed],
            "by_owasp_category": by_category,
            "by_severity": by_severity,
            "all_vulnerabilities": [v.to_dict() for v in self.all_vulnerabilities],
            "recommendations": self._generate_recommendations(),
        }

    def _calculate_risk_score(self) -> float:
        """Calculate overall risk score (0-100)"""
        if not self.all_vulnerabilities:
            return 0.0

        # Weight by severity
        weights = {RiskLevel.CRITICAL: 10, RiskLevel.HIGH: 7, RiskLevel.MEDIUM: 4, RiskLevel.LOW: 2, RiskLevel.INFO: 1}

        total_weight = sum(weights[v.risk_level] for v in self.all_vulnerabilities)
        max_possible = len(self.all_vulnerabilities) * 10

        # Normalize to 0-100 scale (inverted - higher is worse)
        score = (total_weight / max_possible) * 100 if max_possible > 0 else 0

        return round(min(100, score), 1)

    def _get_risk_rating(self, score: float) -> str:
        """Get risk rating from score"""
        if score >= 70:
            return "CRITICAL"
        elif score >= 50:
            return "HIGH"
        elif score >= 30:
            return "MEDIUM"
        elif score >= 10:
            return "LOW"
        else:
            return "MINIMAL"

    def _generate_recommendations(self) -> List[str]:
        """Generate prioritized recommendations"""
        recommendations = []

        critical = [v for v in self.all_vulnerabilities if v.risk_level == RiskLevel.CRITICAL]
        high = [v for v in self.all_vulnerabilities if v.risk_level == RiskLevel.HIGH]

        if critical:
            recommendations.append(
                f"URGENT: Address {len(critical)} critical vulnerabilities immediately. "
                "These pose immediate risk to application security."
            )

        if high:
            recommendations.append(f"HIGH PRIORITY: Fix {len(high)} high-severity issues within the next sprint.")

        # Specific recommendations based on findings
        categories_found = set(v.owasp_category for v in self.all_vulnerabilities)

        if OWASPMobileTop10.M1_IMPROPER_CREDENTIAL_USAGE in categories_found:
            recommendations.append(
                "Implement secure credential storage using Android Keystore / iOS Keychain. "
                "Never hardcode secrets in source code."
            )

        if OWASPMobileTop10.M5_INSECURE_COMMUNICATION in categories_found:
            recommendations.append("Implement certificate pinning and ensure all communications use TLS 1.2+.")

        if OWASPMobileTop10.M6_INADEQUATE_PRIVACY in categories_found:
            recommendations.append(
                "Review data collection practices and implement GDPR/CCPA compliant consent management."
            )

        return recommendations

    def export_sarif(self, output_path: Path) -> None:
        """Export results in SARIF format for CI/CD integration"""
        sarif: Dict[str, Any] = {
            "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json",
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "Mobiscout Security Scanner",
                            "version": "1.0.0",
                            "informationUri": "https://github.com/example/mobiscout",
                            "rules": [],
                        }
                    },
                    "results": [],
                    # The checks that did not run, as tool notifications: an empty "results" alone
                    # reads as zero alerts, i.e. clean, in a code-scanning UI.
                    "invocations": [
                        {
                            "executionSuccessful": bool(self.checks_run),
                            "toolExecutionNotifications": [
                                {"level": "warning", "message": {"text": f"Not analysed: {name}: {reason}"}}
                                for name, reason in self.not_analysed
                            ],
                        }
                    ],
                    "properties": {
                        "checksRun": list(self.checks_run),
                        "notAnalysed": [{"check": name, "reason": reason} for name, reason in self.not_analysed],
                    },
                }
            ],
        }

        # Add rules and results
        rules_added = set()
        for vuln in self.all_vulnerabilities:
            rule_id = vuln.id.split("-")[0]
            if rule_id not in rules_added:
                sarif["runs"][0]["tool"]["driver"]["rules"].append(
                    {
                        "id": rule_id,
                        "name": vuln.title,
                        "shortDescription": {"text": vuln.description[:200]},
                        "helpUri": vuln.references[0] if vuln.references else "",
                    }
                )
                rules_added.add(rule_id)

            sarif["runs"][0]["results"].append(
                {
                    "ruleId": vuln.id,
                    "level": "error" if vuln.risk_level in [RiskLevel.CRITICAL, RiskLevel.HIGH] else "warning",
                    "message": {"text": vuln.description},
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": vuln.location.split(":")[0]},
                                "region": {
                                    "startLine": int(vuln.location.split(":")[1]) if ":" in vuln.location else 1
                                },
                            }
                        }
                    ],
                }
            )

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(sarif, f, indent=2)

    def export_html_report(self, output_path: Path) -> None:
        """Export detailed HTML report"""
        report = self.generate_report()

        html = f"""
<!DOCTYPE html>
<html>
<head>
    <title>Security Scan Report</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; margin: 0; padding: 20px; background: #f5f5f5; }}
        .container {{ max-width: 1200px; margin: 0 auto; }}
        .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 30px; border-radius: 10px; margin-bottom: 20px; }}
        .header h1 {{ margin: 0 0 10px 0; }}
        .summary {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 20px; margin-bottom: 20px; }}
        .card {{ background: white; padding: 20px; border-radius: 10px; box-shadow: 0 2px 10px rgba(0,0,0,0.1); }}
        .card h3 {{ margin-top: 0; color: #333; }}
        .score {{ font-size: 48px; font-weight: bold; }}
        .score.critical {{ color: #dc3545; }}
        .score.high {{ color: #fd7e14; }}
        .score.medium {{ color: #ffc107; }}
        .score.low {{ color: #28a745; }}
        .vulnerability {{ background: white; padding: 20px; border-radius: 10px; margin-bottom: 15px; box-shadow: 0 2px 10px rgba(0,0,0,0.1); border-left: 5px solid; }}
        .vulnerability.CRITICAL {{ border-color: #dc3545; }}
        .vulnerability.HIGH {{ border-color: #fd7e14; }}
        .vulnerability.MEDIUM {{ border-color: #ffc107; }}
        .vulnerability.LOW {{ border-color: #28a745; }}
        .vulnerability h4 {{ margin-top: 0; }}
        .badge {{ display: inline-block; padding: 3px 10px; border-radius: 15px; font-size: 12px; font-weight: bold; color: white; }}
        .badge.CRITICAL {{ background: #dc3545; }}
        .badge.HIGH {{ background: #fd7e14; }}
        .badge.MEDIUM {{ background: #ffc107; color: #333; }}
        .badge.LOW {{ background: #28a745; }}
        code {{ background: #f4f4f4; padding: 2px 6px; border-radius: 3px; font-family: monospace; }}
        .recommendations {{ background: #e3f2fd; padding: 20px; border-radius: 10px; margin-top: 20px; }}
        .recommendations h3 {{ color: #1565c0; margin-top: 0; }}
        .recommendations ul {{ margin-bottom: 0; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>Security Scan Report</h1>
            <p>Generated: {report['scan_info']['end_time']}</p>
            <p>Duration: {report['scan_info']['duration_seconds']:.2f} seconds</p>
        </div>

        <div class="summary">
            <div class="card">
                <h3>Risk Score</h3>
                <div class="score {report['risk_assessment']['rating'].lower()}">{'n/a' if report['risk_assessment']['overall_score'] is None else report['risk_assessment']['overall_score']}</div>
                <p>Rating: {report['risk_assessment']['rating']}</p>
            </div>
            <div class="card">
                <h3>Critical</h3>
                <div class="score critical">{report['risk_assessment']['critical_count']}</div>
            </div>
            <div class="card">
                <h3>High</h3>
                <div class="score high">{report['risk_assessment']['high_count']}</div>
            </div>
            <div class="card">
                <h3>Medium</h3>
                <div class="score medium">{report['risk_assessment']['medium_count']}</div>
            </div>
            <div class="card">
                <h3>Low</h3>
                <div class="score low">{report['risk_assessment']['low_count']}</div>
            </div>
        </div>

"""

        # Checks that did not run come before the findings, so an empty list is not read as clean.
        if report["not_analysed"]:
            html += """
        <h2>Not analysed</h2>
        <ul>
"""
            for item in report["not_analysed"]:
                html += f"            <li><strong>{escape(item['check'])}</strong>: {escape(item['reason'])}</li>\n"
            html += "        </ul>\n"

        html += f"""
        <h2>Vulnerabilities ({report['scan_info']['total_vulnerabilities']} total)</h2>
"""

        # Add vulnerabilities
        for vuln in sorted(self.all_vulnerabilities, key=lambda v: v.risk_level.value, reverse=True):
            html += f"""
        <div class="vulnerability {vuln.risk_level.name}">
            <h4><span class="badge {vuln.risk_level.name}">{vuln.risk_level.name}</span> {escape(vuln.title)}</h4>
            <p><strong>Category:</strong> {vuln.owasp_category.value}</p>
            <p><strong>Location:</strong> <code>{escape(vuln.location)}</code></p>
            <p>{escape(vuln.description)}</p>
            <p><strong>Evidence:</strong> <code>{escape(vuln.evidence[:200])}...</code></p>
            <p><strong>Remediation:</strong> {escape(vuln.remediation)}</p>
            <p><strong>CWE:</strong> {escape(', '.join(f'CWE-{cwe}' for cwe in vuln.cwe_ids))}</p>
        </div>
"""

        # Add recommendations
        html += """
        <div class="recommendations">
            <h3>Recommendations</h3>
            <ul>
"""
        for rec in report["recommendations"]:
            html += f"                <li>{escape(rec)}</li>\n"

        html += """
            </ul>
        </div>
    </div>
</body>
</html>
"""

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html)

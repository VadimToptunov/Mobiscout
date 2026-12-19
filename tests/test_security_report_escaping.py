"""Every security HTML report must escape the scanned content it interpolates.

Finding text comes from the thing being scanned (a server's certificate CN, a file path, a
code line, a dependency name), so markup in it must render as text, not as live HTML.
"""

from framework.security.advanced.base import OWASPMobileTop10, RiskLevel, SecurityVulnerability
from framework.security.advanced.scanner import AdvancedSecurityScanner
from framework.security.dast.analyzer import DASTAnalyzer
from framework.security.dast.base import DASTFinding, DASTResult, DASTSeverity, DASTTestType
from framework.security.runtime.analyzer import RuntimeProtectionAnalyzer
from framework.security.runtime.base import BypassMethod, RuntimeProtectionResult
from framework.security.sast.analyzer import SASTAnalyzer
from framework.security.sast.base import SASTFinding, SASTResult, Severity, VulnerabilityType
from framework.security.scanner import SecurityCheckCategory, SecurityFinding, SecurityScanner, SecurityScanResult
from framework.security.supplychain.analyzer import SupplyChainAnalyzer
from framework.security.supplychain.base import DependencyWithVulns, SupplyChainResult, VulnerabilityInfo

MARKUP = "<img src=x onerror=alert(1)>"
ESCAPED = "&lt;img src=x onerror=alert(1)&gt;"


def _assert_escaped(path):
    text = path.read_text(encoding="utf-8")
    assert MARKUP not in text
    assert ESCAPED in text


def test_dast_report_escapes(tmp_path):
    f = DASTFinding(
        test_type=list(DASTTestType)[0],
        severity=DASTSeverity.MEDIUM,
        title=MARKUP,
        description=MARKUP,
        evidence=f"Issuer equals Subject: {MARKUP}",
        recommendation=MARKUP,
    )
    out = tmp_path / "dast.html"
    DASTAnalyzer().export_html(DASTResult(findings=[f], target=MARKUP, port=443), out)
    _assert_escaped(out)


def test_sast_report_escapes(tmp_path):
    f = SASTFinding(
        vulnerability_type=VulnerabilityType.WEAK_CRYPTO,
        severity=Severity.HIGH,
        title=MARKUP,
        description=MARKUP,
        file_path=f"src/{MARKUP}.py",
        line_number=1,
        code_snippet=MARKUP,
        recommendation=MARKUP,
    )
    out = tmp_path / "sast.html"
    SASTAnalyzer().export_html(SASTResult(findings=[f], source_path=MARKUP), out)
    _assert_escaped(out)


def test_basic_scan_report_escapes(tmp_path):
    f = SecurityFinding(
        category=SecurityCheckCategory.DATA_LEAKAGE,
        severity=Severity.HIGH,
        title=MARKUP,
        description=MARKUP,
        location=MARKUP,
        recommendation=MARKUP,
    )
    out = tmp_path / "scan.html"
    SecurityScanner().generate_report(SecurityScanResult(MARKUP, "1.0", "android", [f]), out, "html")
    _assert_escaped(out)


def test_advanced_report_escapes(tmp_path):
    scanner = AdvancedSecurityScanner()
    scanner.all_vulnerabilities = [
        SecurityVulnerability(
            id="X-1",
            title=MARKUP,
            description=MARKUP,
            owasp_category=list(OWASPMobileTop10)[0],
            risk_level=RiskLevel.HIGH,
            cvss_score=7.0,
            cwe_ids=[79],
            location=MARKUP,
            evidence=MARKUP,
            remediation=MARKUP,
        )
    ]
    out = tmp_path / "advanced.html"
    scanner.export_html_report(out)
    _assert_escaped(out)


def test_runtime_report_escapes(tmp_path):
    result = RuntimeProtectionResult(
        recommendations=[MARKUP], bypass_methods=[BypassMethod(method=MARKUP, description=MARKUP, difficulty="easy")]
    )
    out = tmp_path / "runtime.html"
    RuntimeProtectionAnalyzer().export_html(result, out)
    _assert_escaped(out)


def test_supply_chain_report_escapes(tmp_path):
    result = SupplyChainResult(
        dependencies=[DependencyWithVulns(name=MARKUP, version="1", ecosystem=MARKUP)],
        vulnerabilities=[VulnerabilityInfo(MARKUP, MARKUP, MARKUP, "high", MARKUP)],
    )
    out = tmp_path / "supply.html"
    SupplyChainAnalyzer().export_html(result, out)
    _assert_escaped(out)

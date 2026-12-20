"""Analyzer extracted from dast_analyzer (mechanical split; see dast/base.py)."""

import json
import socket
from html import escape
import ssl
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

from framework.security.dast.base import (
    DASTTestType,
    DASTSeverity,
    NetworkRequest,
    DASTFinding,
    SSLAnalysisResult,
    DASTResult,
    APITestResult,
)

from framework.security.dast.active import ActiveScanConfig, same_origin
from framework.security.dast.ssl_tls import SSLTLSAnalyzer
from framework.security.dast.api import APISecurityTester
from framework.security.dast.traffic import NetworkTrafficAnalyzer
from framework.security.dast.session import SessionAnalyzer


def _out_of_scope_finding(url: str, base_url: str, method: str, path: str) -> DASTFinding:
    """The INFO finding for an endpoint whose URL left the authorized host. A path like
    "@other.example/x" or ":8080/x" moves the concatenated URL to another host: it is never sent."""
    return DASTFinding(
        test_type=DASTTestType.API,
        severity=DASTSeverity.INFO,
        title="Not tested: endpoint outside the authorized host",
        description=f"The endpoint path resolves to {url}, which is not on the authorized target "
        f"{base_url}, so no request was sent to it.",
        evidence=f"{method} {url}",
        recommendation="Fix the endpoint path, or scan that host separately if you are authorized to.",
        endpoint=path,
        method=method,
    )


def _no_connection(host: str, port: int, error: BaseException) -> str:
    """The "not analysed" reason for a host no TLS connection could be made to."""
    return f"no TLS connection to {host}:{port} ({error}) — nothing was tested"


class DASTAnalyzer:
    """
    Comprehensive DAST Analyzer

    Combines all dynamic analysis techniques.

    ``active_config`` is the single opt-in for active API probing: without it (the default),
    API testing stays passive and reports "not tested". With an authorized
    :class:`ActiveScanConfig` it runs the real checks (see :mod:`framework.security.dast.active`).
    """

    def __init__(self, active_config: Optional[ActiveScanConfig] = None) -> None:
        self.ssl_analyzer = SSLTLSAnalyzer()
        self.api_tester = APISecurityTester(active_config)
        self.network_analyzer = NetworkTrafficAnalyzer()
        self.session_analyzer = SessionAnalyzer()

    def analyze_host(self, hostname: str, port: int = 443) -> List[DASTFinding]:
        """Analyze a host for SSL/TLS issues"""
        return self.ssl_analyzer.analyze_host(hostname, port)

    def analyze_api(
        self, base_url: str, endpoints: List[Dict[str, Any]], auth_header: Optional[str] = None
    ) -> List[DASTFinding]:
        """Analyze API endpoints"""
        findings = []

        headers = {"Authorization": auth_header} if auth_header else None

        for endpoint in endpoints:
            url = f"{base_url}{endpoint.get('path', '')}"
            method = endpoint.get("method", "GET")
            params = endpoint.get("params", {})

            if not same_origin(url, base_url):
                findings.append(_out_of_scope_finding(url, base_url, method, endpoint.get("path", "")))
                continue

            findings.extend(self.api_tester.test_endpoint(url, method, headers, params, scope=base_url))

        return findings

    def analyze_traffic(self, requests: List[NetworkRequest]) -> List[DASTFinding]:
        """Analyze captured network traffic"""
        findings = []

        for request in requests:
            findings.extend(self.network_analyzer.analyze_request(request))

        return findings

    def get_summary(self, findings: List[DASTFinding]) -> Dict[str, Any]:
        """Get analysis summary"""
        by_severity: Dict[str, int] = {}
        by_type: Dict[str, int] = {}

        for finding in findings:
            sev = finding.severity.value
            by_severity[sev] = by_severity.get(sev, 0) + 1

            test_type = finding.test_type.value
            by_type[test_type] = by_type.get(test_type, 0) + 1

        return {
            "total_findings": len(findings),
            "by_severity": by_severity,
            "by_type": by_type,
            "critical": by_severity.get("critical", 0),
            "high": by_severity.get("high", 0),
            "medium": by_severity.get("medium", 0),
            "low": by_severity.get("low", 0),
        }

    def export_report(self, findings: List[DASTFinding], output_path: Path) -> None:
        """Export findings to JSON"""
        output_path.parent.mkdir(parents=True, exist_ok=True)

        report = {
            "scan_time": datetime.now().isoformat(),
            "summary": self.get_summary(findings),
            "findings": [f.to_dict() for f in findings],
        }

        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)

    def analyze(self, target: str, port: int = 443) -> DASTResult:
        """
        Run comprehensive DAST analysis on a target.

        This is the main entry point for CLI.
        """
        # The SSL/TLS checks each swallow a connection error, so an unreachable host would
        # come back with no findings — "0 issues" about a host that was never tested.
        try:
            self._tls_handshake(target, port)
        except (socket.error, ssl.SSLError, OSError) as e:
            return DASTResult(target=target, port=port, not_analysed=_no_connection(target, port, e))

        findings = []

        # Run SSL/TLS analysis
        findings.extend(self.ssl_analyzer.analyze_host(target, port))

        return DASTResult(
            findings=findings,
            target=target,
            port=port,
        )

    @staticmethod
    def _tls_handshake(host: str, port: int) -> Tuple[str, str, str]:
        """Open one TLS connection (certificate not verified) and read its details.

        Returns:
            ``(protocol, cipher_suite, cert_expiry)``; an empty string for a detail the
            server did not give.

        Raises:
            OSError: (incl. ``ssl.SSLError``) when no TLS connection could be made.
        """
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        with socket.create_connection((host, port), timeout=5) as sock:
            with context.wrap_socket(sock, server_hostname=host) as ssock:
                cipher = ssock.cipher()
                cert = ssock.getpeercert()
                return (
                    ssock.version() or "",
                    cipher[0] if cipher else "",
                    str(cert.get("notAfter", "")) if cert else "",
                )

    def analyze_ssl(self, host: str, port: int = 443) -> SSLAnalysisResult:
        """
        Analyze SSL/TLS configuration of a host.

        Returns detailed SSL info including protocol and cipher.
        """
        # Connection details first: without a TLS connection nothing can be tested, and the
        # checks' empty findings would read as "configuration is secure".
        try:
            protocol, cipher_suite, cert_expiry = self._tls_handshake(host, port)
        except (socket.error, ssl.SSLError, OSError) as e:
            return SSLAnalysisResult(not_analysed=_no_connection(host, port, e))

        findings = self.ssl_analyzer.analyze_host(host, port)

        return SSLAnalysisResult(
            findings=findings,
            protocol=protocol,
            cipher_suite=cipher_suite,
            cert_expiry=cert_expiry,
        )

    def test_api(
        self, base_url: str, headers: Optional[Dict[str, str]] = None, endpoints: Optional[List[Dict[str, Any]]] = None
    ) -> APITestResult:
        """
        Test API endpoints for security vulnerabilities.

        Args:
            base_url: Base URL of the API
            headers: Optional headers including authorization
            endpoints: Optional list of endpoint definitions
        """
        findings = []

        # If no endpoints provided, test base URL
        if not endpoints:
            endpoints = [{"path": "/", "method": "GET"}]

        for endpoint in endpoints:
            url = f"{base_url.rstrip('/')}{endpoint.get('path', '/')}"
            method = endpoint.get("method", "GET")
            params = endpoint.get("params", {})

            if not same_origin(url, base_url):
                findings.append(_out_of_scope_finding(url, base_url, method, endpoint.get("path", "/")))
                continue

            endpoint_findings = self.api_tester.test_endpoint(url, method, headers, params, scope=base_url)

            # Add endpoint info to findings
            for finding in endpoint_findings:
                finding.endpoint = endpoint.get("path", "/")
                finding.method = method

            findings.extend(endpoint_findings)

        return APITestResult(
            findings=findings,
            base_url=base_url,
            endpoints_tested=len(endpoints),
        )

    def export_html(self, result: DASTResult, output_path: Path) -> None:
        """Export DAST results to HTML report"""
        output_path.parent.mkdir(parents=True, exist_ok=True)

        html_content = f"""<!DOCTYPE html>
<html>
<head>
    <title>DAST Security Report - {escape(str(result.target))}</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; margin: 40px; background: #f5f5f5; }}
        .container {{ max-width: 1200px; margin: 0 auto; background: white; padding: 30px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }}
        h1 {{ color: #333; border-bottom: 2px solid #007bff; padding-bottom: 10px; }}
        h2 {{ color: #555; margin-top: 30px; }}
        .summary {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 20px; margin: 20px 0; }}
        .stat {{ padding: 20px; border-radius: 8px; text-align: center; }}
        .stat.critical {{ background: #f8d7da; color: #721c24; }}
        .stat.high {{ background: #fff3cd; color: #856404; }}
        .stat.medium {{ background: #d1ecf1; color: #0c5460; }}
        .stat.low {{ background: #d4edda; color: #155724; }}
        .stat-value {{ font-size: 36px; font-weight: bold; }}
        .stat-label {{ font-size: 14px; text-transform: uppercase; }}
        .finding {{ border: 1px solid #ddd; border-radius: 8px; margin: 15px 0; overflow: hidden; }}
        .finding-header {{ padding: 15px; font-weight: bold; }}
        .finding-header.critical {{ background: #f8d7da; }}
        .finding-header.high {{ background: #fff3cd; }}
        .finding-header.medium {{ background: #d1ecf1; }}
        .finding-header.low {{ background: #d4edda; }}
        .finding-body {{ padding: 15px; }}
        .finding-meta {{ color: #666; font-size: 14px; margin: 5px 0; }}
        .recommendation {{ background: #e7f3ff; padding: 10px; border-radius: 4px; margin-top: 10px; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>DAST Security Report</h1>
        <p><strong>Target:</strong> {escape(str(result.target))}:{escape(str(result.port))}</p>
        <p><strong>Scan Time:</strong> {escape(str(result.scan_time))}</p>

        <h2>Summary</h2>
        <div class="summary">
            <div class="stat critical">
                <div class="stat-value">{len([f for f in result.findings if f.severity == DASTSeverity.CRITICAL])}</div>
                <div class="stat-label">Critical</div>
            </div>
            <div class="stat high">
                <div class="stat-value">{len([f for f in result.findings if f.severity == DASTSeverity.HIGH])}</div>
                <div class="stat-label">High</div>
            </div>
            <div class="stat medium">
                <div class="stat-value">{len([f for f in result.findings if f.severity == DASTSeverity.MEDIUM])}</div>
                <div class="stat-label">Medium</div>
            </div>
            <div class="stat low">
                <div class="stat-value">{len([f for f in result.findings if f.severity == DASTSeverity.LOW])}</div>
                <div class="stat-label">Low</div>
            </div>
        </div>

        <h2>Findings ({len(result.findings)})</h2>
"""

        for finding in result.findings:
            severity_class = finding.severity.value
            html_content += f"""
        <div class="finding">
            <div class="finding-header {severity_class}">
                [{finding.severity.value.upper()}] {escape(finding.title)}
            </div>
            <div class="finding-body">
                <p>{escape(finding.description)}</p>
                <p class="finding-meta"><strong>Category:</strong> {escape(str(finding.category))}</p>
                <p class="finding-meta"><strong>Evidence:</strong> {escape(str(finding.evidence))}</p>
                {f'<p class="finding-meta"><strong>CWE:</strong> {escape(str(finding.cwe_id))}</p>' if finding.cwe_id else ''}
                <div class="recommendation">
                    <strong>Recommendation:</strong> {escape(finding.recommendation)}
                </div>
            </div>
        </div>
"""

        html_content += """
    </div>
</body>
</html>
"""

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_content)

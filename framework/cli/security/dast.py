"""
DAST (Dynamic Application Security Testing) CLI Commands

Commands: dast, ssl, api
"""

from pathlib import Path
from typing import Optional
import json

import click
from rich.panel import Panel
from rich.table import Table

from framework.security.dast_analyzer import ActiveScanConfig, DASTAnalyzer
from framework.cli.rich_output import output_format, write_report
from framework.cli.security.base import (
    security,
    console,
    create_progress_context,
    exit_with_severity,
)


@security.command()
@click.argument("target", type=str)
@click.option("--port", "-p", type=int, default=443, help="Target port")
@click.option("--output", "-o", type=Path, help="Output report path")
@output_format("json", "html")
def dast(target: str, port: int, output: Optional[Path], format: str) -> None:
    """
    Run Dynamic Application Security Testing (DAST).

    Tests running application for SSL/TLS, API security, and session vulnerabilities.

    Example:
        mobiscout security dast api.example.com
        mobiscout security dast 192.168.1.100 --port 8443 -o dast_report.json
    """
    console.print(
        Panel.fit(
            "Dynamic Application Security Testing (DAST)\n\n"
            f"Target: {target}:{port}\n"
            f"Tests: SSL/TLS, API Security, Session Analysis",
            style="bold yellow",
        )
    )

    analyzer = DASTAnalyzer()

    with create_progress_context() as progress:
        task = progress.add_task("Running DAST analysis...", total=None)
        result = analyzer.analyze(target, port)
        progress.update(task, completed=True)

    console.print()
    console.print(Panel.fit("DAST Analysis Results", style="bold green"))

    if result.not_analysed:
        # Nothing was tested, so this is no pass: exit 1 like any other check that could not run.
        console.print(f"[yellow]Not analysed:[/yellow] {result.not_analysed}")
        raise SystemExit(1)

    if not result.findings:
        console.print("[green]✓[/green] No vulnerabilities found!")
        raise SystemExit(0)

    table = Table(title=f"Found {len(result.findings)} Issues")
    table.add_column("Category", style="cyan")
    table.add_column("Severity", style="bold")
    table.add_column("Finding")

    for finding in result.findings:
        severity_style = {
            "critical": "red bold",
            "high": "red",
            "medium": "yellow",
            "low": "dim",
        }.get(finding.severity.value, "white")

        table.add_row(
            finding.category,
            f"[{severity_style}]{finding.severity.value.upper()}[/{severity_style}]",
            finding.title[:50] + ("..." if len(finding.title) > 50 else ""),
        )

    console.print(table)

    console.print("\n[bold]Detailed Findings:[/bold]\n")

    for finding in result.findings[:10]:
        severity_style = "red" if finding.severity.value in ["critical", "high"] else "yellow"
        console.print(f"[{severity_style}]•[/{severity_style}] [{severity_style}]{finding.title}[/{severity_style}]")
        console.print(f"  [dim]Category:[/dim] {finding.category}")
        console.print(f"  {finding.description}")
        console.print(f"  [cyan]Recommendation:[/cyan] {finding.recommendation}")
        console.print()

    if output:
        write_report(
            result.to_dict(),
            output,
            format,
            {"html": lambda p: analyzer.export_html(result, p)},
        )
        console.print(f"\n[green]✓[/green] Report saved to {output}")

    # Only critical/high findings are treated as failing; medium/low exit 0.
    critical = len([f for f in result.findings if f.severity.value == "critical"])
    high = len([f for f in result.findings if f.severity.value == "high"])
    exit_with_severity(critical, high)


@security.command()
@click.argument("host", type=str)
@click.option("--port", "-p", type=int, default=443, help="Target port")
def ssl(host: str, port: int) -> None:
    """
    Analyze SSL/TLS configuration.

    Checks for weak protocols, cipher suites, and certificate issues.

    Example:
        mobiscout security ssl api.example.com
        mobiscout security ssl 192.168.1.100 --port 8443
    """
    console.print(Panel.fit(f"SSL/TLS Analysis: {host}:{port}", style="bold cyan"))

    analyzer = DASTAnalyzer()

    with console.status("[cyan]Analyzing SSL/TLS configuration..."):
        result = analyzer.analyze_ssl(host, port)

    if result.not_analysed:
        # No protocol, cipher or certificate was read: that is not a secure configuration.
        console.print(f"[yellow]Not analysed:[/yellow] {result.not_analysed}")
        raise SystemExit(1)

    if not result.findings:
        console.print("[green]✓[/green] SSL/TLS configuration is secure!")
        console.print(f"\n[dim]Protocol: {result.protocol}[/dim]")
        console.print(f"[dim]Cipher: {result.cipher_suite}[/dim]")
        console.print(f"[dim]Certificate Valid Until: {result.cert_expiry}[/dim]")
        raise SystemExit(0)

    console.print(f"\n[yellow]Found {len(result.findings)} SSL/TLS issue(s)[/yellow]\n")

    table = Table()
    table.add_column("Severity", style="bold", width=10)
    table.add_column("Issue", style="white")
    table.add_column("Recommendation", style="cyan")

    for finding in result.findings:
        severity_style = {
            "critical": "red",
            "high": "yellow",
            "medium": "blue",
            "low": "dim",
        }.get(finding.severity.value, "white")

        table.add_row(
            f"[{severity_style}]{finding.severity.value.upper()}[/{severity_style}]",
            finding.title,
            finding.recommendation[:40] + "...",
        )

    console.print(table)

    raise SystemExit(1)


@security.command()
@click.argument("base_url", type=str)
@click.option("--auth-header", "-a", type=str, help="Authorization header value")
@click.option("--endpoints", "-e", type=Path, help="File with endpoint definitions")
@click.option(
    "--active",
    is_flag=True,
    help="Actively probe endpoints (sends attack traffic). Requires authorization; off by default.",
)
@click.option(
    "--authorize",
    is_flag=True,
    help="Confirm you are authorized to actively test this target (skips the interactive prompt).",
)
@click.option("--rate", type=float, default=5.0, show_default=True, help="Max requests/second when --active.")
@click.option(
    "--allow-unsafe-methods",
    is_flag=True,
    help="With --active, also probe endpoints using any method other than GET/HEAD/OPTIONS (e.g. POST/PUT/PATCH/"
    "DELETE, which can change data; skipped by default).",
)
def api(
    base_url: str,
    auth_header: Optional[str],
    endpoints: Optional[Path],
    active: bool,
    authorize: bool,
    rate: float,
    allow_unsafe_methods: bool,
) -> None:
    """
    Test API security vulnerabilities.

    Passive by default: reports what was NOT tested rather than sending any traffic. With
    ``--active`` it probes each endpoint for injection, auth bypass, missing rate limiting and
    CORS misconfiguration — which sends attack traffic, so it only runs against a target you
    confirm you are authorized to test (``--authorize`` or the interactive prompt), rate-limited
    by ``--rate``. Requests never leave the base URL's host (redirects are not followed), and
    endpoints using any method other than GET/HEAD/OPTIONS are skipped unless
    ``--allow-unsafe-methods`` is passed.

    Example:
        mobiscout security api https://api.example.com
        mobiscout security api https://api.example.com -a "Bearer token123"
        mobiscout security api https://api.example.com --active --authorize --rate 2
    """
    console.print(Panel.fit(f"API Security Testing: {base_url}", style="bold green"))

    active_config = None
    if active:
        authorized = authorize or click.confirm(
            f"Active scanning sends attack traffic to {base_url}. " "Confirm you are authorized to test this target",
            default=False,
        )
        if not authorized:
            console.print("[yellow]Active scanning not authorized — nothing was sent.[/yellow]")
            raise SystemExit(2)
        active_config = ActiveScanConfig(
            active=True, authorized=True, rate_limit_rps=rate, allow_unsafe_methods=allow_unsafe_methods
        )

    analyzer = DASTAnalyzer(active_config)

    headers = {}
    if auth_header:
        headers["Authorization"] = auth_header

    endpoint_list = None
    if endpoints and endpoints.exists():
        with open(endpoints, encoding="utf-8") as f:
            endpoint_list = json.load(f)

    with create_progress_context() as progress:
        task = progress.add_task("Testing API endpoints...", total=None)
        result = analyzer.test_api(base_url, headers, endpoint_list)
        progress.update(task, completed=True)

    if not result.findings:
        console.print("[green]✓[/green] No API security issues found!")
        raise SystemExit(0)

    console.print(f"\n[red]Found {len(result.findings)} API vulnerability(ies)[/red]\n")

    for finding in result.findings:
        severity_style = "red" if finding.severity.value in ["critical", "high"] else "yellow"

        panel = Panel(
            f"[bold]{finding.title}[/bold]\n\n"
            f"[dim]Endpoint:[/dim] {finding.endpoint}\n"
            f"[dim]Method:[/dim] {finding.method}\n"
            f"[dim]Vulnerability:[/dim] {finding.vulnerability_type}\n\n"
            f"{finding.description}\n\n"
            f"[cyan]Recommendation:[/cyan] {finding.recommendation}",
            title=f"[{severity_style}]{finding.severity.value.upper()}[/{severity_style}]",
            border_style=severity_style,
        )
        console.print(panel)
        console.print()

    raise SystemExit(1)

"""
SAST (Static Application Security Testing) CLI Commands

Commands: sast, taint
"""

from pathlib import Path
from typing import Optional, Dict, List

import click
from rich.panel import Panel
from rich.table import Table

from framework.security.sast_analyzer import SASTAnalyzer
from framework.security.sast.base import Severity
from framework.cli.rich_output import output_format, write_report
from framework.cli.security.base import (
    security,
    console,
    validate_path,
    create_progress_context,
    exit_with_severity,
    exit_without_findings,
    print_unread,
    save_json_report,
)


def _fail_if_nothing_scanned(files_scanned: int, source_path: Path, unread: Dict[str, int]) -> None:
    """An empty scan is not a clean pass: list what was left unread, say so and exit non-zero."""
    if files_scanned == 0:
        print_unread(unread, "SAST")
        console.print(
            f"[red]✗[/red] No analyzable source files found in {source_path} — nothing was scanned, "
            "so this is NOT a clean result."
        )
        raise SystemExit(1)


@security.command()
@click.argument("source_path", type=Path)
@click.option(
    "--language",
    "-l",
    type=click.Choice(["python", "java", "kotlin", "swift", "javascript", "dart", "all"]),
    default="all",
)
@click.option("--output", "-o", type=Path, help="Output report path")
@output_format("json", "sarif", "html")
@click.option("--taint/--no-taint", default=True, help="Enable taint analysis")
@click.option("--crypto/--no-crypto", default=True, help="Enable cryptography analysis")
def sast(
    source_path: Path,
    language: str,
    output: Optional[Path],
    format: str,
    taint: bool,
    crypto: bool,
) -> None:
    """
    Run Static Application Security Testing (SAST).

    Comprehensive static analysis with taint tracking, control flow analysis,
    and cryptography vulnerability detection.

    Example:
        mobiscout security sast ./src --language python
        mobiscout security sast ./app -l java -o sast_report.sarif --format sarif
        mobiscout security sast ./project --taint --crypto
    """
    if not validate_path(source_path):
        raise SystemExit(1)

    console.print(
        Panel.fit(
            "Static Application Security Testing (SAST)\n\n"
            f"Source: {source_path}\n"
            f"Language: {language.upper()}\n"
            f"Taint Analysis: {'Enabled' if taint else 'Disabled'}\n"
            f"Crypto Analysis: {'Enabled' if crypto else 'Disabled'}",
            style="bold cyan",
        )
    )

    analyzer = SASTAnalyzer()

    try:
        with create_progress_context() as progress:
            task = progress.add_task("Running SAST analysis...", total=None)
            result = analyzer.analyze(
                source_path,
                language=language,
                enable_taint=taint,
                enable_crypto=crypto,
            )
            progress.update(task, completed=True)
    except ValueError as e:  # an app binary / unknown language: nothing analyzable
        console.print(f"[red]✗[/red] {e}")
        raise SystemExit(1)
    _fail_if_nothing_scanned(result.files_scanned, source_path, result.not_analysed)

    console.print()
    console.print(Panel.fit("SAST Analysis Results", style="bold green"))

    if not result.findings:
        exit_without_findings(
            "No vulnerabilities found", result.files_scanned, result.not_analysed, source_path, "SAST"
        )

    by_type: Dict[str, List] = {}
    for vuln in result.findings:
        vtype = vuln.vulnerability_type.value
        if vtype not in by_type:
            by_type[vtype] = []
        by_type[vtype].append(vuln)

    table = Table(title=f"Found {len(result.findings)} Vulnerabilities")
    table.add_column("Type", style="cyan")
    table.add_column("Count", justify="right")
    table.add_column("Critical", style="red", justify="right")
    table.add_column("High", style="yellow", justify="right")

    for vtype, vulns in sorted(by_type.items(), key=lambda x: len(x[1]), reverse=True):
        critical = len([v for v in vulns if v.severity == Severity.CRITICAL])
        high = len([v for v in vulns if v.severity == Severity.HIGH])
        table.add_row(vtype, str(len(vulns)), str(critical) if critical else "-", str(high) if high else "-")

    console.print(table)

    console.print("\n[bold]Top Findings:[/bold]")
    critical_vulns = [v for v in result.findings if v.severity == Severity.CRITICAL]
    high_vulns = [v for v in result.findings if v.severity == Severity.HIGH]

    for vuln in (critical_vulns + high_vulns)[:10]:
        severity_style = "red bold" if vuln.severity == Severity.CRITICAL else "yellow"
        console.print(
            f"  [{severity_style}]•[/{severity_style}] [{severity_style}]{vuln.vulnerability_type.value}[/{severity_style}]"
        )
        console.print(f"    [dim]File:[/dim] {vuln.file_path}:{vuln.line_number}")
        console.print(f"    [dim]CWE:[/dim] {vuln.cwe_id} | {vuln.description[:60]}...")
        if vuln.taint_flow:
            console.print(f"    [dim]Taint Flow:[/dim] {vuln.taint_flow.source} -> {vuln.taint_flow.sink}")
        console.print()
    print_unread(result.not_analysed, "SAST")

    if output:
        write_report(
            result.to_dict(),
            output,
            format,
            {
                "sarif": lambda p: analyzer.export_sarif(result.findings, p),
                "html": lambda p: analyzer.export_html(result, p),
            },
        )
        console.print(f"\n[green]✓[/green] Report saved to {output}")

    exit_with_severity(len(critical_vulns), len(high_vulns))


@security.command()
@click.argument("source_path", type=Path)
@click.option("--output", "-o", type=Path, help="Output report path")
def taint(source_path: Path, output: Optional[Path]) -> None:
    """
    Run taint analysis to track data flow from sources to sinks.

    Identifies injection vulnerabilities by tracing untrusted input.

    Example:
        mobiscout security taint ./src
        mobiscout security taint ./app -o taint_report.json
    """
    if not validate_path(source_path):
        raise SystemExit(1)

    console.print(Panel.fit("Taint Flow Analysis", style="bold magenta"))

    analyzer = SASTAnalyzer()

    try:
        with console.status("[cyan]Analyzing taint flows..."):
            result = analyzer.analyze(source_path, enable_taint=True, enable_crypto=False)
    except ValueError as e:  # an app binary: nothing analyzable
        console.print(f"[red]✗[/red] {e}")
        raise SystemExit(1)
    _fail_if_nothing_scanned(result.files_scanned, source_path, result.not_analysed)

    taint_vulns = [v for v in result.findings if v.taint_flow]

    if not taint_vulns:
        exit_without_findings(
            "No taint flow vulnerabilities found",
            result.files_scanned,
            result.not_analysed,
            source_path,
            "taint",
        )

    console.print(f"\n[red]Found {len(taint_vulns)} taint flow issue(s)[/red]\n")

    for vuln in taint_vulns[:15]:
        flow = vuln.taint_flow
        assert flow is not None  # taint_vulns is filtered on `v.taint_flow` above
        severity_style = "red" if vuln.severity in [Severity.CRITICAL, Severity.HIGH] else "yellow"

        panel = Panel(
            f"[bold]{vuln.vulnerability_type.value}[/bold]\n\n"
            f"[dim]Source:[/dim] {flow.source}\n"
            f"[dim]Sink:[/dim] {flow.sink}\n"
            f"[dim]File:[/dim] {vuln.file_path}\n"
            f"[dim]Path Length:[/dim] {len(flow.path)} nodes\n\n"
            f"[cyan]Flow Path:[/cyan]\n"
            + " -> ".join(flow.path[:5])
            + (f" -> ... ({len(flow.path) - 5} more)" if len(flow.path) > 5 else "")
            + f"\n\n[yellow]CWE-{vuln.cwe_id}:[/yellow] {vuln.description}",
            title=f"[{severity_style}]{vuln.severity.value.upper()}[/{severity_style}]",
            border_style=severity_style,
        )
        console.print(panel)
        console.print()
    print_unread(result.not_analysed, "taint")

    if output:
        data = [v.to_dict() for v in taint_vulns]
        save_json_report(data, output)
        console.print(f"\n[green]✓[/green] Report saved to {output}")

    raise SystemExit(1)

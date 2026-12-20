"""
Base Security CLI Module

Shared utilities, console instance, and main security CLI group.
"""

from pathlib import Path
from typing import Any, Dict, NoReturn, Sequence, Tuple

import click
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn

from framework.security.scanner import (
    PARTIAL_ANALYSIS_TITLE,
    SeverityLevel,
    SecurityScanResult,
)
from framework.security.advanced_security import RiskLevel
from framework.security import coverage
from framework.cli.rich_output import console

# Shared console instance for all security commands


def get_severity_style(severity: SeverityLevel) -> str:
    """Get rich style for severity level."""
    return {
        SeverityLevel.CRITICAL: "red",
        SeverityLevel.HIGH: "yellow",
        SeverityLevel.MEDIUM: "blue",
        SeverityLevel.LOW: "dim",
    }.get(severity, "white")


def get_risk_style(risk_level: RiskLevel) -> str:
    """Get rich style for risk level."""
    return {
        RiskLevel.CRITICAL: "red bold",
        RiskLevel.HIGH: "red",
        RiskLevel.MEDIUM: "yellow",
        RiskLevel.LOW: "dim",
        RiskLevel.INFO: "blue",
    }.get(risk_level, "white")


def validate_path(path: Path, must_exist: bool = True) -> bool:
    """Validate path and print error if not found."""
    if must_exist and not path.exists():
        console.print(f"[red]✗[/red] Path not found: {path}")
        return False
    return True


def print_scan_summary(result: SecurityScanResult) -> None:
    """Print security scan summary."""
    console.print(f"[bold]Security Scan Results: {result.app_name}[/bold]")
    console.print(f"Platform: {result.platform} | Version: {result.app_version}\n")

    table = Table()
    table.add_column("Severity", style="cyan")
    table.add_column("Count", justify="right", style="bold")

    severity_counts = [
        ("Critical", result.critical_count, "red"),
        ("High", result.high_count, "yellow"),
        ("Medium", result.medium_count, "blue"),
        ("Low", result.low_count, "dim"),
    ]

    for severity, count, style in severity_counts:
        if count > 0:
            table.add_row(severity, f"[{style}]{count}[/{style}]")
        else:
            table.add_row(severity, "[dim]0[/dim]")

    console.print(table)

    # What the scan could not inspect comes first: the risk level covers only the rest.
    partial = [f.description for f in result.findings if f.title == PARTIAL_ANALYSIS_TITLE]
    for note in partial:
        console.print(f"\n[yellow]Partial analysis:[/yellow] {note}")
    scope = " (from the parts that were analysed)" if partial else ""

    # Overall risk level
    if result.critical_count > 0:
        risk = f"[red bold]CRITICAL RISK[/red bold]{scope}"
    elif result.high_count > 0:
        risk = f"[yellow bold]HIGH RISK[/yellow bold]{scope}"
    elif result.medium_count > 0:
        risk = f"[blue]MEDIUM RISK[/blue]{scope}"
    elif partial:
        risk = "[bold]not determined[/bold] — no issues in the parts that were analysed, which is not a clean result"
    else:
        risk = "[green]LOW RISK[/green]"

    console.print(f"\nRisk Level: {risk}")


def create_progress_context() -> Progress:
    """Create a progress context with spinner."""
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    )


def save_json_report(data: Any, output_path: Path) -> None:
    """Save data as JSON report."""
    import json

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)


def print_not_analysed(items: Sequence[Tuple[str, str]]) -> None:
    """List the checks that did not run, one ``name: reason`` line each (nothing if all ran)."""
    if not items:
        return
    console.print("\n[bold yellow]Not analysed:[/bold yellow]")
    for name, reason in items:
        console.print(f"  [yellow]•[/yellow] {name}: {reason}")


def print_unread(unread: Dict[str, int], check: str) -> None:
    """List, under "Not analysed", the source files no ``check`` rule covers, by language."""
    print_not_analysed([(files, f"no {check} rules for this language") for files in coverage.describe(unread)])


def print_read_only(files_read: int, unread: Dict[str, int], check: str) -> None:
    """For a check that reports a protection MISSING when it finds none: list the files it left
    unread and say the "missing" covers only the files read."""
    print_unread(unread, check)
    if unread:
        console.print(
            f"[yellow]![/yellow] A protection reported missing was looked for in the {files_read} file(s) "
            "read only — the files above were not analysed."
        )


def exit_if_nothing_read(files_read: int, unread: Dict[str, int], source_path: Path, check: str) -> None:
    """A run that read no file is NOT a clean result: list what was left unread, say so, exit 1."""
    if files_read == 0:
        print_unread(unread, check)
        console.print(
            f"[red]✗[/red] No file in {source_path} is one the {check} rules cover — nothing was analysed, "
            "so this is NOT a clean result."
        )
        raise SystemExit(1)


def exit_without_findings(
    clean: str, files_read: int, unread: Dict[str, int], source_path: Path, check: str
) -> NoReturn:
    """End a run that found nothing. Nothing read is NOT a clean result (exit 1); files left
    unread make it a clean result for the files read only; otherwise print ``clean`` (exit 0)."""
    exit_if_nothing_read(files_read, unread, source_path, check)
    print_unread(unread, check)
    if unread:
        console.print(
            f"[yellow]![/yellow] {clean} in the {files_read} file(s) read — not a clean result: "
            "the files above were not analysed."
        )
    else:
        console.print(f"[green]✓[/green] {clean}!")
    raise SystemExit(0)


def exit_with_severity(critical_count: int, high_count: int = 0) -> None:
    """Exit with appropriate code based on severity counts."""
    if critical_count > 0:
        raise SystemExit(2)
    elif high_count > 0:
        raise SystemExit(1)
    raise SystemExit(0)


@click.group()
def security() -> None:
    """
    Security scanning commands.

    Automated security testing following OWASP Mobile guidelines.
    """
    from framework.cli._gating import SECURITY_SCAN, require_feature

    require_feature(SECURITY_SCAN, "Security scanning")

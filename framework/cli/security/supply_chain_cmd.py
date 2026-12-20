"""
Supply Chain Security CLI Commands

Commands: supply-chain, sbom
"""

from pathlib import Path
from typing import Optional, Dict

import click
from rich.panel import Panel
from rich.table import Table

from framework.security.supply_chain import (
    CocoaPodsDependencyParser,
    GradleDependencyParser,
    JavaScriptDependencyParser,
    PythonDependencyParser,
    SupplyChainAnalyzer,
    SupplyChainResult,
)
from framework.cli.rich_output import output_format, write_report
from framework.cli.security.base import (
    security,
    console,
    validate_path,
    create_progress_context,
    exit_with_severity,
)

_PARSERS = (PythonDependencyParser, JavaScriptDependencyParser, GradleDependencyParser, CocoaPodsDependencyParser)


def _print_inventory_notes(result: SupplyChainResult, check_vulns: bool) -> None:
    """Say what the inventory holds beyond plain name@version: BOMs, BOM-managed modules, unresolved refs."""
    boms = [d for d in result.dependencies if d.bom]
    versionless = [d for d in result.dependencies if not d.version]
    if boms:
        console.print(
            f"[dim]{len(boms)} BOM(s) (platform): {', '.join(f'{d.name}@{d.version}' for d in boms[:5])}[/dim]"
        )
    if versionless:
        unchecked = "; not checked against the advisory list" if check_vulns else ""
        # Only name a BOM when the project declares one; otherwise a plugin or resolution rule sets it.
        source = "set by a BOM/platform at build time" if boms else "set outside the build files read"
        console.print(f"[dim]{len(versionless)} module(s) declare no version ({source}){unchecked}[/dim]")
    if result.unresolved:
        shown = ", ".join(result.unresolved[:3]) + (", ..." if len(result.unresolved) > 3 else "")
        console.print(f"[yellow]{len(result.unresolved)} build-file reference(s) not resolved:[/yellow] {shown}")


@security.command(name="supply-chain")
@click.argument("project_path", type=Path)
@click.option("--output", "-o", type=Path, help="Output report path")
@output_format("json", "sbom", "html")
@click.option("--check-vulns/--no-vulns", default=True, help="Check for known vulnerabilities")
def supply_chain(
    project_path: Path,
    output: Optional[Path],
    format: str,
    check_vulns: bool,
) -> None:
    """
    Analyze supply chain security.

    Scans dependencies for vulnerabilities, generates SBOM, and checks licenses.

    Example:
        mobiscout security supply-chain ./project
        mobiscout security supply-chain ./app -o sbom.json --format sbom
        mobiscout security supply-chain ./src --check-vulns
    """
    if not validate_path(project_path):
        raise SystemExit(1)

    advisories = sum(len(v) for p in _PARSERS for v in p.KNOWN_VULNERABILITIES.values())
    vuln_check = (
        f"Enabled (offline: {advisories} built-in advisories, not a CVE database)" if check_vulns else "Disabled"
    )
    console.print(
        Panel.fit(
            f"Supply Chain Security Analysis\n\nProject: {project_path}\nVulnerability Check: {vuln_check}",
            style="bold blue",
        )
    )

    analyzer = SupplyChainAnalyzer()

    with create_progress_context() as progress:
        task = progress.add_task("Analyzing dependencies...", total=None)
        result = analyzer.analyze(project_path, check_vulnerabilities=check_vulns)
        progress.update(task, completed=True)

    console.print()
    if result.not_analysed:
        # No dependency was read, so none was checked: an empty table with a check mark would
        # read as "no vulnerable dependencies". Exit 1 like every other check that could not run.
        console.print(f"[yellow]Not analysed:[/yellow] {result.not_analysed}")
        raise SystemExit(1)

    console.print(Panel.fit("Supply Chain Analysis Results", style="bold green"))

    dep_table = Table(title=f"Dependencies ({len(result.dependencies)})")
    dep_table.add_column("Ecosystem", style="cyan")
    dep_table.add_column("Count", justify="right")
    dep_table.add_column("Vulnerable", style="red", justify="right")

    by_ecosystem: Dict[str, Dict[str, int]] = {}
    for dep in result.dependencies:
        eco = dep.ecosystem
        if eco not in by_ecosystem:
            by_ecosystem[eco] = {"total": 0, "vulnerable": 0}
        by_ecosystem[eco]["total"] += 1
        if dep.vulnerabilities:
            by_ecosystem[eco]["vulnerable"] += 1

    for eco, counts in by_ecosystem.items():
        dep_table.add_row(
            eco,
            str(counts["total"]),
            str(counts["vulnerable"]) if counts["vulnerable"] else "-",
        )

    console.print(dep_table)
    _print_inventory_notes(result, check_vulns)

    if result.vulnerabilities:
        console.print(f"\n[bold red]Vulnerable Dependencies ({len(result.vulnerabilities)}):[/bold red]\n")

        vuln_table = Table()
        vuln_table.add_column("Package", style="cyan")
        vuln_table.add_column("Version", style="dim")
        vuln_table.add_column("CVE", style="red")
        vuln_table.add_column("Severity", style="bold")
        vuln_table.add_column("Fixed In", style="green")

        for vuln in result.vulnerabilities[:20]:
            severity_style = {
                "critical": "red bold",
                "high": "red",
                "medium": "yellow",
                "low": "dim",
            }.get(vuln.severity, "white")

            vuln_table.add_row(
                vuln.package_name,
                vuln.installed_version,
                vuln.cve_id or "N/A",
                f"[{severity_style}]{vuln.severity.upper()}[/{severity_style}]",
                vuln.fixed_version or "Unknown",
            )

        console.print(vuln_table)

        if len(result.vulnerabilities) > 20:
            console.print(f"\n[dim]... and {len(result.vulnerabilities) - 20} more vulnerabilities[/dim]")

    if result.license_issues:
        console.print(f"\n[bold yellow]License Issues ({len(result.license_issues)}):[/bold yellow]")

        for issue in result.license_issues[:10]:
            console.print(f"  [yellow]•[/yellow] {issue.package_name}: {issue.license} - {issue.issue}")

    if output:
        write_report(
            result.to_dict(),
            output,
            format,
            {
                "sbom": lambda p: analyzer.generate_sbom_file(result, p),
                "html": lambda p: analyzer.export_html(result, p),
            },
        )
        saved_message = {
            "sbom": f"\n[green]✓[/green] SBOM saved to {output}",
            "html": f"\n[green]✓[/green] HTML report saved to {output}",
        }.get(format, f"\n[green]✓[/green] Report saved to {output}")
        console.print(saved_message)

    # critical → exit 2; any remaining vulnerability → exit 1; otherwise 0.
    critical_vulns = len([v for v in result.vulnerabilities if v.severity == "critical"])
    exit_with_severity(critical_vulns, len(result.vulnerabilities))


@security.command()
@click.argument("project_path", type=Path)
@click.option("--output", "-o", type=Path, required=True, help="Output SBOM file path")
@click.option("--format", "-f", type=click.Choice(["cyclonedx", "spdx"]), default="cyclonedx")
def sbom(project_path: Path, output: Path, format: str) -> None:
    """
    Generate Software Bill of Materials (SBOM).

    Creates a comprehensive inventory of all dependencies.

    Example:
        mobiscout security sbom ./project -o sbom.json
        mobiscout security sbom ./app -o sbom.xml --format spdx
    """
    if not validate_path(project_path):
        raise SystemExit(1)

    console.print(Panel.fit(f"SBOM Generation ({format.upper()})", style="bold cyan"))

    analyzer = SupplyChainAnalyzer()

    with console.status("[cyan]Generating SBOM..."):
        result = analyzer.analyze(project_path, check_vulnerabilities=False)

    if result.not_analysed:
        # An SBOM with no components would claim the app has none; write nothing instead.
        console.print(f"\n[yellow]Not analysed:[/yellow] {result.not_analysed}")
        raise SystemExit(1)

    analyzer.generate_sbom_file(result, output, format=format)
    console.print(f"\n[green]✓[/green] SBOM generated: {output}")
    console.print(f"[dim]Format: {format.upper()}[/dim]")
    console.print(f"[dim]Components: {len(result.dependencies)}[/dim]")
    _print_inventory_notes(result, check_vulns=False)

    raise SystemExit(0)

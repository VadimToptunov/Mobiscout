"""
Code generation commands for creating test artifacts.
"""

from pathlib import Path
from typing import Any, Dict, Optional

import click

from framework.cli.generate_service import load_app_model
from framework.cli.rich_output import print_header, print_success, print_error, print_info
from framework.utils.logger import get_logger

logger = get_logger(__name__)


@click.group()
def generate() -> None:
    """Generate test code"""


@generate.command()
@click.option("--model", required=True, type=click.Path(exists=True), help="App model YAML file")
@click.option("--output", default="tests/pages", help="Output directory for page objects")
@click.option("--platform", type=click.Choice(["android", "ios", "cross"]), default="cross")
def pages(model: str, output: str, platform: str) -> None:
    """
    Generate Page Object classes from app model

    Example:
        mobiscout generate pages --model app_model.yaml --output tests/pages
    """
    print_header("📄 Generating Page Objects", f"Platform: {platform}")

    try:
        from framework.codegen.page_object import emit_page_objects

        app_model = load_app_model(Path(model))
        output_path = Path(output)
        output_path.mkdir(parents=True, exist_ok=True)

        # Generate page objects via the codegen pipeline
        generated = []
        for filename, content in emit_page_objects(app_model).items():
            dest = output_path / filename
            dest.write_text(content, encoding="utf-8", newline="\n")
            generated.append(dest)

        print_success(f"Generated {len(generated)} page objects")
        print_info(f"Output directory: {output_path.absolute()}")

        logger.info(f"Generated {len(generated)} page objects from {model}")

    except Exception as e:
        print_error(f"Generation failed: {e}")
        logger.error(f"Page object generation failed: {e}", exc_info=True)
        raise click.Abort()


@generate.command()
@click.option("--model", required=True, type=click.Path(exists=True), help="App model YAML file")
@click.option("--output", default="tests/api", help="Output directory for API clients")
def api(model: str, output: str) -> None:
    """Generate API client classes"""
    print_header("🌐 Generating API Clients")

    try:
        from framework.codegen.api_client import emit_api_client

        app_model = load_app_model(Path(model))
        output_path = Path(output)
        output_path.mkdir(parents=True, exist_ok=True)

        # Generate API client via the codegen pipeline
        files = emit_api_client(app_model)
        if files:
            for filename, content in files.items():
                (output_path / filename).write_text(content, encoding="utf-8", newline="\n")
            print_success(f"Generated API client with {len(app_model.api_calls)} endpoints")
            print_info(f"Output file: {output_path / 'api_client.py'}")
        else:
            print_error("No API calls found in model")

        logger.info(f"Generated API client from {model}")

    except Exception as e:
        print_error(f"Generation failed: {e}")
        logger.error(f"API client generation failed: {e}", exc_info=True)
        raise click.Abort()


@generate.command()
@click.option("--model", required=True, type=click.Path(exists=True), help="App model YAML file")
@click.option("--output", default="tests/features", help="Output directory for BDD features")
def features(model: str, output: str) -> None:
    """Generate BDD feature files"""
    print_header("🥒 Generating BDD Features")

    try:
        from framework.codegen.bdd_feature import emit_feature_files

        app_model = load_app_model(Path(model))
        output_path = Path(output)
        output_path.mkdir(parents=True, exist_ok=True)

        # Generate feature files via the codegen pipeline
        generated = []
        for filename, content in emit_feature_files(app_model).items():
            dest = output_path / filename
            dest.write_text(content, encoding="utf-8", newline="\n")
            generated.append(dest)

        print_success(f"Generated {len(generated)} feature files")
        print_info(f"Output directory: {output_path.absolute()}")

        logger.info(f"Generated {len(generated)} feature files from {model}")

    except Exception as e:
        print_error(f"Generation failed: {e}")
        logger.error(f"BDD feature generation failed: {e}", exc_info=True)
        raise click.Abort()


@generate.command()
@click.option("--model", type=click.Path(exists=True), help="App model YAML file")
@click.option(
    "--source",
    "source",
    type=click.Path(exists=True),
    help="App SOURCE directory: build UI tests from the screens/elements in the code "
    "(Android/Compose + iOS/SwiftUI)",
)
@click.option("--app-package", required=True, help="App under test, e.g. com.example.app")
@click.option("--target", default="python_pytest", help="Codegen target (see --list-targets)")
@click.option("--output", default="tests/generated", help="Output directory")
@click.option("--app-activity", default=None, help="Android entry activity, e.g. .MainActivity")
@click.option("--suite-name", default="SmokeFlow", help="Generated suite/class name")
@click.option("--list-targets", is_flag=True, help="List available codegen targets and exit")
def tests(
    model: str,
    source: str,
    app_package: str,
    target: str,
    output: str,
    app_activity: Optional[str],
    suite_name: str,
    list_targets: bool,
) -> None:
    """
    Generate runnable test code in any supported language from an app model, or
    straight from the app's SOURCE (--source builds the model by static analysis).

    Uses the language-agnostic codegen pipeline (one IR, many emitters), so the
    same model can produce Python/Java/JS/Kotlin, imperative or BDD.

    Example:
        mobiscout generate tests --source ./app/src --app-package com.x.app
        mobiscout generate tests --model app.yaml --app-package com.x.app \\
            --target java_testng --output tests/java
    """
    from framework.codegen import available_targets, get_emitter
    from framework.codegen.app_model_adapter import build_smoke_model

    if list_targets:
        print_header("🎯 Available codegen targets")
        for t in available_targets():
            print_info(f"{t.id}  —  {t.description}")
        return

    if not model and not source:
        print_error("Provide --source or --model.")
        raise click.Abort()

    target_ids = [t.id for t in available_targets()]
    if target not in target_ids:
        print_error(f"Unknown target '{target}'. Available: {', '.join(sorted(target_ids))}")
        raise click.Abort()

    print_header("🧪 Generating tests", f"Target: {target}")

    try:
        paths = None
        toolkit = "native"
        if source:
            from framework.codegen.source_app_model import source_smoke_inputs, source_toolkit

            # The source also says how each screen is reached: its case taps there first.
            app_model, paths = source_smoke_inputs(source)
            toolkit = source_toolkit(app_model, paths)  # a testTag-located app is Compose
        else:
            app_model = load_app_model(Path(model))

        test_model = build_smoke_model(
            app_model,
            app_package=app_package,
            suite_name=suite_name,
            app_activity=app_activity,
            paths=paths,
            toolkit=toolkit,
        )
        if not test_model.cases:
            print_error("App model produced no test cases (no locatable elements found).")
            raise click.Abort()

        output_path = Path(output)
        files = get_emitter(target).emit(test_model)
        for rel_path, content in files.items():
            dest = output_path / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            # utf-8 + LF: generated code contains non-ASCII (em dash) and the
            # emitter produces LF; the platform default (cp1252 on Windows) would
            # corrupt it.
            dest.write_text(content, encoding="utf-8", newline="\n")

        print_success(f"Generated {len(files)} file(s) for {len(test_model.cases)} screen(s)")
        print_info(f"Output directory: {output_path.absolute()}")
        logger.info(f"Generated {len(files)} {target} files from {source or model}")

    except click.Abort:
        raise
    except Exception as e:
        print_error(f"Generation failed: {e}")
        logger.error(f"Test generation failed: {e}", exc_info=True)
        raise click.Abort()


@generate.command("api-tests")
@click.option("--model", type=click.Path(exists=True), help="App model YAML file (recorded api_calls)")
@click.option("--openapi", help="OpenAPI/Swagger spec: local file OR http(s) URL (JSON or YAML)")
@click.option(
    "--source",
    "source",
    type=click.Path(exists=True),
    help="App SOURCE directory: extract the API the app itself calls (Android/Retrofit + iOS/URLSession)",
)
@click.option("--output", default="tests/api", help="Output directory")
@click.option("--base-url", default="http://localhost:8000", help="Backend base URL for the tests")
def api_tests(model: str, openapi: str, source: str, output: str, base_url: str) -> None:
    """
    Generate runnable API contract tests (pytest + requests).

    Source the endpoints from the app's own SOURCE (--source, extracts the API it
    calls), a recorded app model (--model), or — for the richest context — the
    backend's OpenAPI/Swagger spec (--openapi).

    Example:
        mobiscout generate api-tests --source ./app/src --base-url https://api.example.com
        mobiscout generate api-tests --openapi openapi.yaml --base-url https://api.example.com
    """
    from framework.codegen.api_test import emit_api_tests

    if not model and not openapi and not source:
        print_error("Provide --source, --model, or --openapi.")
        raise click.Abort()

    print_header("🔌 Generating API tests", f"Base URL: {base_url}")
    try:
        from types import SimpleNamespace

        if openapi:
            from framework.codegen.openapi import load_spec, parse_openapi

            calls = parse_openapi(load_spec(openapi))
            app_model: Any = SimpleNamespace(api_calls={c.name: c for c in calls})
        elif source:
            from framework.codegen.source_api_adapter import source_api_calls

            calls = source_api_calls(source)
            app_model = SimpleNamespace(api_calls={c.name: c for c in calls})
        else:
            app_model = load_app_model(Path(model))

        files = emit_api_tests(app_model, base_url=base_url)
        if not files:
            print_error("No endpoints found — nothing to generate.")
            raise click.Abort()

        output_path = Path(output)
        for filename, content in files.items():
            dest = output_path / filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8", newline="\n")

        print_success(f"Generated API tests: {len(files)} file(s)")
        print_info(f"Output directory: {output_path.absolute()}")
        logger.info(f"Generated API tests from {openapi or source or model}")

    except click.Abort:
        raise
    except Exception as e:
        print_error(f"Generation failed: {e}")
        logger.error(f"API test generation failed: {e}", exc_info=True)
        raise click.Abort()


@generate.command("api-review")
@click.option("--openapi", required=True, help="OpenAPI/Swagger spec: local file OR http(s) URL (JSON or YAML)")
@click.option("--output", default=None, help="Write the API context sheet to this Markdown file")
def api_review(openapi: str, output: str) -> None:
    """
    Review an OpenAPI/Swagger spec: emit an endpoint inventory (context for
    writing tests) plus findings about gaps that weaken generated tests
    (missing schemas, undocumented responses, undeclared path params, no auth).

    Accepts a local file or a live URL (e.g. https://host/openapi.json).

    Example:
        mobiscout generate api-review --openapi https://petstore3.swagger.io/api/v3/openapi.json
    """
    from framework.codegen.openapi import load_spec, parse_openapi, review_markdown, review_openapi

    print_header("🔎 Reviewing API spec", openapi)
    try:
        spec = load_spec(openapi)
        calls = parse_openapi(spec)
        findings = review_openapi(spec)
        md = review_markdown(spec, calls, findings)

        if output:
            Path(output).write_text(md, encoding="utf-8", newline="\n")
            print_info(f"API context written to: {Path(output).absolute()}")
        else:
            print_info(md)

        sev: Dict[str, int] = {}
        for f in findings:
            sev[f.severity] = sev.get(f.severity, 0) + 1
        summary = ", ".join(f"{n} {s}" for s, n in sev.items()) or "no issues"
        print_success(f"{len(calls)} endpoint(s) reviewed — {summary}")
        logger.info(f"Reviewed OpenAPI spec {openapi}: {len(calls)} endpoints, {len(findings)} findings")

    except click.Abort:
        raise
    except Exception as e:
        print_error(f"Review failed: {e}")
        logger.error(f"API review failed: {e}", exc_info=True)
        raise click.Abort()

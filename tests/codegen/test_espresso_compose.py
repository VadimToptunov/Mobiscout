"""The Espresso kit refuses a Jetpack Compose app instead of writing tests that cannot compile (KQ-3).

A Compose ``testTag`` exposed with ``testTagsAsResourceId`` reaches the crawl as a bare
resource-id (``home.currencySegment.EUR``): no ``<package>:id/`` prefix, no valid ``R.id`` name.
The Espresso kit rendered it as ``withId(R.id.home.currencySegment.EUR)``, which does not compile,
and no View matcher would find a Compose node if it did. Now the target is refused, by design, with a
``NOT_GENERATED.md`` that says why and what to generate instead (never counted as a failure); View apps are unchanged, and
their Espresso kit compiles against real Espresso in an Android project where
``MOBISCOUT_REAL_COMPILE=1`` and an Android SDK are available."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from framework.codegen import get_emitter
from framework.codegen.emitters._espresso_common import matcher_expr
from framework.codegen.ir import Selector, SelectorStrategy
from framework.codegen.scaffold import scaffold_files
from framework.crawler.app_crawler import CrawlElement, CrawlResult, CrawlScreen
from framework.crawler.to_codegen import build_test_model

_TAG = "home.currencySegment.EUR"  # the ChaosBank testTag the Espresso kit shipped as R.id.home.currencySegment.EUR


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(cls, text="", rid="", clk=True):
    return CrawlElement(
        resource_id=rid,
        text=text,
        content_desc="",
        class_name=cls,
        clickable=clk,
        bounds=(0, 0, 300, 60),
        package="com.x",
    )


def _view_screens():
    home = CrawlScreen(
        "home",
        [
            _el("android.widget.TextView", "Home", "com.x:id/title", clk=False),
            _el("android.widget.Button", "Accounts", "com.x:id/accounts"),
        ],
    )
    accounts = CrawlScreen(
        "accounts", [_el("android.widget.TextView", "Accounts", "com.x:id/accounts_title", clk=False)]
    )
    return home, accounts


def _compose_screen():
    return CrawlScreen(
        "rates",
        [
            _el("android.view.View", "Rates", "rates.title", clk=False),
            _el("android.view.View", "EUR", _TAG),
        ],
        toolkit="compose",
    )


def _result(*screens, edges=()):
    res = CrawlResult(screens={s.fingerprint: s for s in screens})
    res.transitions = list(edges)
    return res


def _view_result():
    home, accounts = _view_screens()
    return _result(home, accounts, edges=[("home", home.elements[1], "accounts")])


def _compose_result():
    rates = _compose_screen()
    return _result(rates, edges=[("rates", rates.elements[1], "rates")])


def _mixed_result():
    """A View app with one Compose screen (a ComposeView inside a View hierarchy)."""
    home, accounts = _view_screens()
    to_rates = _el("android.widget.Button", "Rates", "com.x:id/rates")
    home.elements.append(to_rates)
    rates = _compose_screen()
    return _result(home, accounts, rates, edges=[("home", home.elements[1], "accounts"), ("home", to_rates, "rates")])


def test_a_compose_test_tag_is_refused_with_why_and_what_instead():
    with pytest.raises(ValueError) as err:
        matcher_expr(Selector(SelectorStrategy.ID, _TAG))
    message = str(err.value)
    assert "Espresso kit refuses" in message and _TAG in message and "Jetpack Compose testTag" in message
    assert "Appium kit" in message and "python_pytest" in message  # what to generate instead


@pytest.mark.parametrize(
    "rid, matcher",
    [
        ("com.x:id/accounts", "withId(R.id.accounts)"),  # a crawled View id
        ("android:id/button1", "withId(android.R.id.button1)"),  # a framework id: not in the app's R (AP-14)
        ("user_field", "withId(R.id.user_field)"),  # a bare R.id name (hand IR, a recorded model)
        ("id/ok", "withId(R.id.ok)"),
    ],
)
def test_a_view_id_still_renders_as_with_id(rid, matcher):
    assert matcher_expr(Selector(SelectorStrategy.ID, rid)) == matcher


@pytest.mark.parametrize("tag", ["loginButton", "login_button", "LoginScreen"])
def test_an_identifier_shaped_test_tag_is_refused_in_a_compose_app(tag):
    # A testTag usually looks like an R.id name; in a Compose app a bare id is one all the same
    # (uiautomator reports every View id as <package>:id/<name>), and R.id.loginButton does not exist.
    with pytest.raises(ValueError, match="Jetpack Compose testTag"):
        matcher_expr(Selector(SelectorStrategy.ID, tag), "compose")
    assert matcher_expr(Selector(SelectorStrategy.ID, tag)) == f"withId(R.id.{tag})"  # a View app's bare R.id


def test_a_view_id_inside_a_compose_app_still_renders_as_with_id():
    # A View the Compose app hosts (AndroidView interop) is crawled with its package prefix.
    assert matcher_expr(Selector(SelectorStrategy.ID, "com.x:id/map"), "compose") == "withId(R.id.map)"


@pytest.mark.parametrize("tag", ["loginButton", "login_button", "LoginScreen"])
def test_a_compose_crawl_with_identifier_shaped_tags_is_refused_and_reported(tag, tmp_path):
    from framework.crawler.pipeline import build_kit

    login = CrawlScreen(
        "login",
        [_el("android.view.View", "Login", "login_title", clk=False), _el("android.view.View", "Sign in", tag)],
        toolkit="compose",
    )
    home = CrawlScreen("home", [_el("android.view.View", "Home", "home_title", clk=False)], toolkit="compose")
    summary = build_kit(
        _result(login, home, edges=[("login", login.elements[1], "home")]),
        {"package": "com.x", "output": str(tmp_path), "targets": ["kotlin_espresso"], "scaffold": True},
    )
    # Refused by design (NIA-16): said as such, and never counted as a failed target.
    assert "Jetpack Compose testTag" in summary["refused"]["kotlin_espresso"], summary
    assert not summary["errors"], summary
    assert (tmp_path / "kotlin_espresso" / "NOT_GENERATED.md").exists()
    assert not (tmp_path / "kotlin_espresso" / "GENERATION_ERROR.md").exists()
    assert not any("R.id." in p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.kt"))


def test_generate_tests_from_a_compose_source_refuses_the_espresso_target(tmp_path):
    # The source path locates a control by id only through Modifier.testTag("open_details").
    from click.testing import CliRunner

    from framework.cli.generate_commands import generate

    app = tmp_path / "app"
    app.mkdir()
    shutil.copy(Path(__file__).parents[1] / "fixtures" / "source_navigation" / "App.kt", app / "App.kt")
    out = tmp_path / "out"
    args = [
        "tests",
        "--source",
        str(app),
        "--app-package",
        "com.x",
        "--target",
        "kotlin_espresso",
        "--output",
        str(out),
    ]
    result = CliRunner().invoke(generate, args)
    assert result.exit_code != 0 and "Jetpack Compose testTag" in result.output, result.output
    assert not any("R.id." in p.read_text(encoding="utf-8") for p in out.rglob("*.kt"))


def test_the_source_toolkit_is_compose_only_for_an_android_source_located_by_test_tag():
    from framework.codegen.source_app_model import NavigationPaths, source_toolkit
    from framework.model.app_model import AppModel, AppModelMeta
    from framework.model.element import Element
    from framework.model.enums import ElementType, Platform
    from framework.model.screen import Screen
    from framework.model.selector import Selector as ModelSelector

    def model(platform, *locators):
        elements = [
            Element(id=f"e{i}", type=ElementType.BUTTON, selector=ModelSelector(android=raw))
            for i, raw in enumerate(locators)
        ]
        return AppModel(
            meta=AppModelMeta(app_version="1", platform=platform),
            screens={"s": Screen(name="s", elements=elements)},
        )

    paths = NavigationPaths(entry=None)
    assert source_toolkit(model(Platform.ANDROID, "text:Sign in", "id:loginButton"), paths) == "compose"
    assert source_toolkit(model(Platform.ANDROID, "text:Sign in"), paths) == "native"
    assert source_toolkit(model(Platform.IOS, "id:loginButton"), paths) == "native"


def test_the_espresso_emitter_refuses_a_compose_crawl():
    with pytest.raises(ValueError, match="Jetpack Compose testTag"):
        get_emitter("kotlin_espresso").emit(build_test_model(_compose_result(), app_package="com.x"))


def test_a_mixed_app_is_refused_as_a_whole():
    # KQ-3's rule is per locator: any Compose testTag the tests would use refuses the kit, since
    # a kit that compiles only once its Compose tests are deleted is not a kit QA can run.
    with pytest.raises(ValueError, match="Jetpack Compose testTag"):
        get_emitter("kotlin_espresso").emit(build_test_model(_mixed_result(), app_package="com.x"))


def test_a_view_app_still_gets_its_espresso_tests():
    source = "\n".join(get_emitter("kotlin_espresso").emit(build_test_model(_view_result(), "com.x")).values())
    assert "onView(withId(R.id.accounts)).perform(click())" in source, source


def test_the_kit_writes_the_refusal_and_reports_it(tmp_path):
    from framework.crawler.pipeline import build_kit

    summary = build_kit(
        _compose_result(),
        {
            "package": "com.x",
            "output": str(tmp_path),
            "targets": ["kotlin_espresso", "python_pytest"],
            "scaffold": True,
        },
    )
    espresso = tmp_path / "kotlin_espresso"
    assert [p.name for p in espresso.rglob("*") if p.is_file()] == ["NOT_GENERATED.md"]
    note = (espresso / "NOT_GENERATED.md").read_text(encoding="utf-8")
    assert "Jetpack Compose testTag" in note and "Appium kit" in note, note
    # NIA-16: a refusal by design, never presented as a failure ("failed", "report it").
    assert "by design" in note and "failed" not in note and "report it" not in note.lower(), note
    # Reported, not silently empty: in the summary, the generation report and the README.
    assert (
        "kotlin_espresso" not in summary["targets"]
        and "Jetpack Compose testTag" in summary["refused"]["kotlin_espresso"]
        and not summary["errors"]
    )
    report = (tmp_path / "generation-report.md").read_text(encoding="utf-8")
    assert "kotlin_espresso/NOT_GENERATED.md" in report and "Jetpack Compose testTag" in report, report
    assert "Targets that failed" not in report and "not generated, by design" in report, report
    readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "Espresso kit refuses" in readme and "kotlin_espresso/NOT_GENERATED.md" in readme, readme
    assert "Not generated, by design" in readme, readme
    # No project shell for a target with no tests, and nowhere the uncompilable locator.
    assert not (tmp_path / "espresso.gradle.kts").exists()
    assert not any(f"R.id.{_TAG}" in p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file())
    # The other targets are unaffected.
    assert "python_pytest" in summary["targets"] and (tmp_path / "python_pytest").is_dir()


def test_the_cli_kit_skips_the_project_shell_of_a_refused_target(tmp_path):
    from framework.cli.crawl_service import write_kit

    report = write_kit(
        result=_compose_result(),
        output=str(tmp_path),
        package="com.x",
        targets="kotlin_espresso",
        style="flat",
        scaffold=True,
        server="http://localhost:4723",
        app_activity=None,
        launch_args=(),
    )
    assert (tmp_path / "kotlin_espresso" / "NOT_GENERATED.md").exists()
    assert not (tmp_path / "espresso.gradle.kts").exists()
    # Refused by design (NIA-16): said so, and no warning that it failed.
    assert any("kotlin_espresso not generated, by design" in i and "Jetpack Compose" in i for i in report.info)
    assert not any("kotlin_espresso" in w for w in report.warnings), report.warnings


# --- the View fixture compiles against real Espresso --------------------------------------------


def _android_sdk():
    for candidate in (
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        str(Path.home() / "Library" / "Android" / "sdk"),
        str(Path.home() / "Android" / "Sdk"),
    ):
        if candidate and (Path(candidate) / "platforms").is_dir():
            return candidate
    return None


# The Android Gradle Plugin the compile gate builds with (built-in Kotlin; runs on Gradle 9.3).
_AGP_VERSION = "9.1.1"
_COMPILE_SDK = 36


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _android_project(root: Path, model, sdk: str, tests: dict) -> None:
    """An Android app module with the kit's ``src/`` copied in, as the kit's README tells QA to do:
    the scaffold's dependency block, the activity it launches, the ids it names. The build adds an
    applicationIdSuffix, so the installed package is not where R is generated (AP-3)."""
    for rel, content in tests.items():
        if rel.startswith("src/"):
            _write(root / rel, content)
    ids = sorted(set(re.findall(r"R\.id\.(\w+)", "\n".join(tests.values()))))
    _write(
        root / "src" / "main" / "res" / "values" / "ids.xml",
        "<resources>\n" + "".join(f'    <item name="{i}" type="id"/>\n' for i in ids) + "</resources>\n",
    )
    _write(
        root / "src" / "main" / "java" / "com" / "x" / "Main.kt",
        "package com.x\n\nclass Main : android.app.Activity()\n",
    )
    _write(
        root / "src" / "main" / "AndroidManifest.xml",
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <application><activity android:name=".Main" android:exported="true"/></application>\n'
        "</manifest>\n",
    )
    _write(
        root / "settings.gradle.kts",
        "pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }\n"
        "dependencyResolutionManagement { repositories { google(); mavenCentral() } }\n"
        'rootProject.name = "espresso-compile"\n',
    )
    _write(root / "gradle.properties", "android.useAndroidX=true\n")
    _write(root / "local.properties", f"sdk.dir={Path(sdk).as_posix()}\n")
    _write(
        root / "build.gradle.kts",
        f'plugins {{ id("com.android.application") version "{_AGP_VERSION}" }}\n\n'
        "android {\n"
        '    namespace = "com.x"\n'
        f"    compileSdk = {_COMPILE_SDK}\n"
        '    defaultConfig { applicationId = "com.x"; minSdk = 24 }\n'
        '    buildTypes { getByName("debug") { applicationIdSuffix = ".debug" } }\n'
        "}\n\n" + scaffold_files(model, "kotlin_espresso")["espresso.gradle.kts"],
    )


@pytest.mark.skipif(
    not (os.environ.get("MOBISCOUT_REAL_COMPILE") and shutil.which("gradle") and _android_sdk()),
    reason="real compile needs Gradle, an Android SDK and network (set MOBISCOUT_REAL_COMPILE=1)",
)
@pytest.mark.parametrize("style", ["flat", "pom"])
def test_a_view_app_espresso_kit_compiles_against_real_espresso(tmp_path, style):
    from framework.crawler.page_kit import target_files

    # Sign-in steps too, so the credential and one-time-code helpers compile as well.
    sign_in = [
        {"action": "fill", "data": {"fields": {"user": "u", "password": "p"}, "submit": "Sign in"}},
        {"action": "totp", "data": {"secret": "JBSWY3DPEHPK3PXP", "submit": "Verify"}},
    ]
    result = _view_result()
    result.gated = {"accounts"}
    # The installed package carries the debug suffix, and the crawl reads it on every node and id;
    # R is generated in the namespace, com.x.
    for screen in result.screens.values():
        for e in screen.elements:
            e.package, e.resource_id = "com.x.debug", e.resource_id.replace("com.x:", "com.x.debug:")
    model = build_test_model(result, app_package="com.x.debug", app_activity="com.x.Main", waypoints=sign_in)
    model.namespace = "com.x"
    tests, is_framework = target_files("kotlin_espresso", result, model, "com.x.debug", style == "pom")
    assert is_framework == (style == "pom")
    assert any(rel.startswith("src/androidTest/kotlin/mobiscout/") for rel in tests), sorted(tests)
    sdk = _android_sdk()
    assert sdk is not None
    _android_project(tmp_path, model, sdk, tests)
    gradle = shutil.which("gradle")
    assert gradle is not None
    proc = subprocess.run(
        [gradle, "-q", "--no-daemon", "compileDebugAndroidTestKotlin"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert proc.returncode == 0, f"the Espresso kit does not compile:\n{proc.stdout}\n{proc.stderr}"

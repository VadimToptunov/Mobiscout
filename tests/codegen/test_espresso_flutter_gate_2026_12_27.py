"""The Espresso kit compiles where it lands and says what the Appium kits say; a Flutter app is
recognised as one and the Espresso kit refuses it.

Live gates of 2026-12-27 (AntennaPod, Wonderous). The crawls and project files below are minimal
synthetic models of what those gates recorded, not their dumps or sources:

- AP-3: the Espresso kit imported ``R`` from the installed package (``<app>.debug.R``, an
  ``applicationIdSuffix``) instead of the module's Gradle ``namespace``, where R is generated.
- AP-4: the kit said to copy ``kotlin_espresso/`` into ``src/androidTest/``, which puts the test
  outside ``src/androidTest/java`` and ``src/androidTest/kotlin``: Gradle compiled none of it.
- AP-10: the Espresso kit asserted a screen every Appium kit skipped as unprovable: it was built
  from the crawl's flat cases, the Appium kits from the Page-Object model.
- WND (Espresso): the Espresso kit was written for a Flutter app, whose widgets no View matcher
  reaches.
- WND-2: Flutter was not detected on API 34, where the uiautomator tree shows only
  ``android.view.View`` / ``FrameLayout`` nodes.
- WND-7: Flutter tab bars (``"<label>: Tab 1 of 4"``, not clickable) were typed generic, never tried.
- WND-9: doctor's Route B advice left out that the app itself must be built for Route B.
"""

import re
import zipfile
from pathlib import Path

import pytest

from framework.codegen import get_emitter
from framework.codegen.framework_model import build_framework_model
from framework.crawler.models import CrawlElement, CrawlResult, CrawlScreen, Transition
from framework.crawler.page_kit import target_files
from framework.crawler.parse import parse_screen
from framework.crawler.pipeline import build_kit
from framework.crawler.to_codegen import build_test_model

_PKG = "de.example.pod.debug"  # the installed package: applicationId + ".debug"
_NAMESPACE = "de.example.pod"  # the module's Gradle namespace, where R lives
_ACTIVITY = "de.example.pod.activity.MainActivity"


@pytest.fixture(autouse=True)
def _heuristic_only(monkeypatch):
    monkeypatch.setenv("MOBISCOUT_ML_AUTOTRAIN", "0")
    monkeypatch.setenv("MOBISCOUT_ML_MODEL", "/nonexistent.pkl")


def _el(cls, rid="", text="", desc="", clickable=False, bounds=(0, 0, 100, 100), package=_PKG):
    return CrawlElement(f"{package}:id/{rid}" if rid else "", text, desc, cls, clickable, bounds, package=package)


def _nav(package=_PKG):
    return [
        _el("android.widget.FrameLayout", "bottom_navigation_home", "", "Home", True, (0, 2000, 360, 2100), package),
        _el(
            "android.widget.FrameLayout", "bottom_navigation_inbox", "", "Inbox", True, (360, 2000, 720, 2100), package
        ),
        _el(
            "android.widget.FrameLayout", "bottom_navigation_queue", "", "Queue", True, (720, 2000, 1080, 2100), package
        ),
    ]


def _podcast_crawl():
    """AntennaPod's shape: Home with a bottom bar; Queue with a distinctive info bar; Inbox, which
    shows only what other screens show too (its Search action and the bar), so no check can prove
    a tap arrived there."""
    home = [_el("android.widget.TextView", "home_title", "Welcome to the app", bounds=(0, 100, 1080, 200))]
    home += _nav()
    queue = [_el("android.widget.TextView", "info_bar", "Queue info", bounds=(0, 100, 1080, 200))]
    queue += [_el("android.widget.Button", "action_search", "", "Search", True, (900, 0, 1080, 100))]
    queue += _nav()
    inbox = [_el("android.widget.Button", "action_search", "", "Search", True, (900, 0, 1080, 100))]
    inbox += _nav()
    result = CrawlResult(stop_reason="explored")
    for fp, elements in (("s0", home), ("s1", queue), ("s2", inbox)):
        result.screens[fp] = CrawlScreen(fp, elements)
    result.transitions = [Transition("s0", home[3], "s1"), Transition("s0", home[2], "s2")]
    return result


def _gradle_project(root: Path, dsl: str = "groovy") -> Path:
    """An Android project whose app module's namespace differs from the installed package."""
    app = root / "app"
    (app / "src" / "main").mkdir(parents=True)
    (app / "src" / "main" / "AndroidManifest.xml").write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application/></manifest>\n',
        encoding="utf-8",
    )
    if dsl == "groovy":
        gradle = (
            "plugins { id 'com.android.application' }\n"
            "android {\n"
            f'    namespace "{_NAMESPACE}"\n'
            f'    defaultConfig {{ applicationId "{_NAMESPACE}" }}\n'
            '    buildTypes { debug { applicationIdSuffix ".debug" } }\n'
            "}\n"
        )
        (app / "build.gradle").write_text(gradle, encoding="utf-8")
    else:
        gradle = (
            'plugins { id("com.android.application") }\n'
            "android {\n"
            f'    namespace = "{_NAMESPACE}"\n'
            f'    defaultConfig {{ applicationId = "{_NAMESPACE}" }}\n'
            '    buildTypes { getByName("debug") { applicationIdSuffix = ".debug" } }\n'
            "}\n"
        )
        (app / "build.gradle.kts").write_text(gradle, encoding="utf-8")
    # A library module: its own namespace, no applicationId — R of the app is not there.
    lib = root / "core"
    lib.mkdir()
    (lib / "build.gradle").write_text("android { namespace 'de.example.pod.core' }\n", encoding="utf-8")
    return root


def _kit(tmp_path, result=None, **config):
    out = tmp_path / "kit"
    summary = build_kit(
        result or _podcast_crawl(),
        {"package": _PKG, "app_activity": _ACTIVITY, "output": str(out), "targets": ["kotlin_espresso"], **config},
    )
    return summary, out


def _sources(out: Path):
    return {p.relative_to(out).as_posix(): p.read_text(encoding="utf-8") for p in out.rglob("*.kt")}


# --- AP-3: R comes from the module's Gradle namespace -------------------------------------------


@pytest.mark.parametrize("dsl", ["groovy", "kotlin"])
@pytest.mark.parametrize("style", ["pom", "flat"])
def test_espresso_imports_r_from_the_gradle_namespace_not_the_application_id(tmp_path, dsl, style):
    project = _gradle_project(tmp_path / "project", dsl)
    _, out = _kit(tmp_path, source=str(project), style=style)
    sources = _sources(out / "kotlin_espresso")
    r_imports = {line for text in sources.values() for line in text.splitlines() if line.endswith(".R")}
    assert r_imports == {f"import {_NAMESPACE}.R"}, r_imports
    assert "R.id." in "".join(sources.values())


def test_the_namespace_comes_from_the_app_module_not_a_library_module(tmp_path):
    from framework.devices.app_metadata import android_namespace

    project = _gradle_project(tmp_path)
    assert android_namespace({"source": str(project), "package": _PKG}) == _NAMESPACE
    # A source folder that is the app module itself.
    assert android_namespace({"source": str(project / "app"), "package": _PKG}) == _NAMESPACE


def test_an_old_project_without_namespace_falls_back_to_the_manifest_package(tmp_path):
    from framework.devices.app_metadata import android_namespace

    main = tmp_path / "app" / "src" / "main"
    main.mkdir(parents=True)
    (main / "AndroidManifest.xml").write_text(f'<manifest package="{_NAMESPACE}"><application/></manifest>\n')
    (tmp_path / "app" / "build.gradle").write_text(f'android {{ defaultConfig {{ applicationId "{_NAMESPACE}" }} }}\n')
    assert android_namespace({"source": str(tmp_path), "package": _PKG}) == _NAMESPACE


def _module(root: Path, name: str, gradle: str, activity: str = "") -> None:
    """A module dir with its build.gradle and, for ``activity``, a manifest declaring it."""
    main = root / name / "src" / "main"
    main.mkdir(parents=True)
    (root / name / "build.gradle").write_text(gradle, encoding="utf-8")
    if activity:
        (main / "AndroidManifest.xml").write_text(
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application>'
            f'<activity android:name="{activity}"/></application></manifest>\n',
            encoding="utf-8",
        )


def _phone_and_watch_project(root: Path) -> Path:
    """AntennaPod's shape: the phone app module sets no applicationId (so it installs as its
    namespace) and is an application only by its plugin, applied through a version-catalog alias;
    a Wear OS app module sets the phone's applicationId explicitly under its own namespace. Both
    debug builds install as ``<namespace>.debug``; only the phone's manifest has the crawled
    activity. A library module has a namespace of its own."""
    _module(
        root,
        "app",
        "plugins { alias(libs.plugins.android.application) }\n"
        f'android {{\n    namespace "{_NAMESPACE}"\n'
        '    buildTypes { debug { applicationIdSuffix ".debug" } }\n}\n',
        ".activity.MainActivity",
    )
    _module(
        root,
        "app-wearos",
        "plugins { alias(libs.plugins.android.application) }\n"
        f'android {{\n    namespace "{_NAMESPACE}.wearos"\n'
        f'    defaultConfig {{ applicationId "{_NAMESPACE}" }}\n'
        '    buildTypes { debug { applicationIdSuffix ".debug" } }\n}\n',
        ".WatchActivity",
    )
    _module(
        root,
        "core",
        f'plugins {{ alias(libs.plugins.android.library) }}\nandroid {{ namespace "{_NAMESPACE}.core" }}\n',
    )
    return root


def test_the_app_module_is_found_by_its_plugin_and_told_from_a_second_app_by_its_activity(tmp_path):
    from framework.devices.app_metadata import android_namespace

    project = _phone_and_watch_project(tmp_path)
    config = {"package": _PKG, "app_activity": _ACTIVITY}
    assert android_namespace({**config, "source": str(project)}) == _NAMESPACE
    # A relative activity, as Appium also takes it.
    assert android_namespace({**config, "source": str(project), "app_activity": ".activity.MainActivity"}) == _NAMESPACE
    # The app module itself, with no applicationId of its own: it installs as its namespace.
    assert android_namespace({**config, "source": str(project / "app")}) == _NAMESPACE
    # Nothing tells the two apps apart: no guess (the kit says what it assumed instead).
    assert android_namespace({"package": _PKG, "source": str(project)}) is None


@pytest.mark.parametrize("plugin", ["id 'com.android.application'", "alias(libs.plugins.acme.android.application)"])
def test_an_app_module_without_an_application_id_is_still_the_app(tmp_path, plugin):
    from framework.devices.app_metadata import android_namespace

    _module(tmp_path, "app", f'plugins {{ {plugin} }}\nandroid {{ namespace "{_NAMESPACE}" }}\n')
    assert android_namespace({"package": _NAMESPACE, "source": str(tmp_path)}) == _NAMESPACE


def test_the_kit_of_a_phone_and_watch_project_imports_the_phone_apps_r(tmp_path):
    project = _phone_and_watch_project(tmp_path / "project")
    _, out = _kit(tmp_path, source=str(project))
    text = "\n".join(_sources(out / "kotlin_espresso").values())
    assert {line for line in text.splitlines() if line.endswith(".R")} == {f"import {_NAMESPACE}.R"}


# R read off the build: a dex names each R class it holds as a type descriptor, the app's and
# every library's.
_DEX = (
    b"dex\n035\0"
    + b"\0Landroidx/appcompat/R$id;\0Lde/example/pod/R;\0Lde/example/pod/R$id;"
    + b"\0Lde/example/pod/core/R$id;\0Lde/example/pod/activity/MainActivity;\0"
)


def _apk(path: Path, dex: bytes = _DEX) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("AndroidManifest.xml", b"\0")
        z.writestr("classes.dex", b"dex\n035\0")
        z.writestr("classes2.dex", dex)  # a multidex app: R can be in any of them
    return path


def test_the_r_package_is_read_off_the_apk(tmp_path):
    from framework.devices.app_metadata import r_package_in_apk

    apk = _apk(tmp_path / "app-debug.apk")
    assert r_package_in_apk(str(apk), _PKG) == _NAMESPACE  # not androidx's, not the library's
    assert r_package_in_apk(str(apk), "org.other.app") is None
    assert r_package_in_apk(str(tmp_path / "missing.apk"), _PKG) is None


def test_build_kit_reads_r_off_the_build_when_there_is_no_source(tmp_path):
    _, out = _kit(tmp_path, build_path=str(_apk(tmp_path / "app-debug.apk")))
    text = "\n".join(_sources(out / "kotlin_espresso").values())
    assert {line for line in text.splitlines() if line.endswith(".R")} == {f"import {_NAMESPACE}.R"}
    assert "neither the source" not in text  # nothing assumed


def test_the_r_package_is_read_off_the_installed_app(tmp_path, monkeypatch):
    import shutil
    import subprocess

    from framework.devices import app_metadata

    apk = _apk(tmp_path / "device-base.apk")
    remote = f"/data/app/~~x/{_PKG}-1/base.apk"
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[3:6] == ["shell", "pm", "path"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"package:{remote}\npackage:/x/split_config.apk\n")
        assert cmd[3] == "pull", cmd
        shutil.copy(apk, cmd[-1])  # adb pull <remote> <local>
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(app_metadata.subprocess, "run", run)
    assert app_metadata.r_package_on_device("emulator-5554", _PKG) == _NAMESPACE
    assert calls[0] == ["adb", "-s", "emulator-5554", "shell", "pm", "path", _PKG]
    assert calls[1][:5] == ["adb", "-s", "emulator-5554", "pull", remote]


def _run_kit(tmp_path, monkeypatch, targets, asked):
    from framework.crawler import flutter_detect, pipeline
    from framework.devices import app_metadata

    monkeypatch.setattr(pipeline, "_crawl", lambda config, driver=None, cancel=None: _podcast_crawl())
    monkeypatch.setattr(pipeline, "_collect_crashes", lambda config, since: [])
    monkeypatch.setattr(flutter_detect, "flutter_on_device", lambda serial, package: False)
    monkeypatch.setattr(
        app_metadata, "r_package_on_device", lambda serial, package: asked.append((serial, package)) or _NAMESPACE
    )
    out = tmp_path / "kit"
    # As the gate and the IDE run it: an installed app, a device, no source and no build.
    pipeline.run_kit(
        {
            "package": _PKG,
            "platform": "android",
            "udid": "emulator-5554",
            "app_activity": _ACTIVITY,
            "output": str(out),
            "targets": targets,
        },
        driver=object(),
    )
    return out


def test_run_kit_reads_r_off_the_installed_app(tmp_path, monkeypatch):
    asked = []
    out = _run_kit(tmp_path, monkeypatch, ["kotlin_espresso"], asked)
    assert asked == [("emulator-5554", _PKG)]
    text = "\n".join(_sources(out / "kotlin_espresso").values())
    assert {line for line in text.splitlines() if line.endswith(".R")} == {f"import {_NAMESPACE}.R"}


@pytest.mark.parametrize("style", ["pom", "flat"])
def test_the_cli_kit_imports_r_from_the_namespace_it_is_given(tmp_path, style):
    from framework.cli.crawl_service import write_kit

    write_kit(
        result=_podcast_crawl(),
        output=str(tmp_path),
        package=_PKG,
        targets="kotlin_espresso",
        style=style,
        scaffold=False,
        server="http://localhost:4723",
        app_activity=_ACTIVITY,
        launch_args=(),
        namespace=_NAMESPACE,
    )
    text = "\n".join(_sources(tmp_path / "kotlin_espresso").values())
    assert {line for line in text.splitlines() if line.endswith(".R")} == {f"import {_NAMESPACE}.R"}


def test_run_kit_pulls_no_apk_for_a_kit_without_espresso(tmp_path, monkeypatch):
    asked = []
    _run_kit(tmp_path, monkeypatch, ["python_pytest"], asked)
    assert asked == []


def test_without_the_source_the_r_import_says_what_it_assumed(tmp_path):
    _, out = _kit(tmp_path)
    text = "\n".join(_sources(out / "kotlin_espresso").values())
    assert f"import {_PKG}.R" in text
    assert "namespace" in text and "applicationIdSuffix" in text  # says how to correct it


def test_r_is_not_imported_where_no_view_id_is_used(tmp_path):
    # Every locator is a content description: an unused import of a guessed R would still fail.
    result = _podcast_crawl()
    for screen in result.screens.values():
        for e in screen.elements:
            e.resource_id = ""
    _, out = _kit(tmp_path, result)
    for path, text in _sources(out / "kotlin_espresso").items():
        assert ".R\n" not in text, path


# --- AP-4: the files sit in an androidTest source root -------------------------------------------


@pytest.mark.parametrize("style", ["pom", "flat"])
def test_every_espresso_source_sits_in_src_android_test_kotlin(tmp_path, style):
    _, out = _kit(tmp_path, style=style)
    sources = _sources(out / "kotlin_espresso")
    assert sources
    for path, text in sources.items():
        package = re.search(r"^package ([\w.]+)", text, re.M).group(1)
        assert path == f"src/androidTest/kotlin/{package.replace('.', '/')}/{Path(path).name}", path
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert "kotlin_espresso/src/" in readme and "src/androidTest/kotlin/" in readme, readme


# --- AP-10: Espresso and the Appium kits come from the same model --------------------------------


def test_espresso_has_the_appium_kits_scenarios_and_skips_the_same_ones():
    result = _podcast_crawl()
    model = build_test_model(result, _PKG, app_activity=_ACTIVITY)
    fm = build_framework_model(result, model, _PKG)
    assert fm.skipped, "the fixture must hold a screen no check can prove"
    espresso, is_framework = target_files("kotlin_espresso", result, model, _PKG, True)
    appium, _ = target_files("kotlin_appium", result, model, _PKG, True)
    assert is_framework
    tests = "\n".join(text for path, text in espresso.items() if "/tests/" in path)
    for sc in fm.scenarios:
        assert re.search(rf"fun {sc.name}\(\)", tests), sc.name
    for sc in fm.skipped:  # skipped where Appium skips it, with the same reason
        assert re.search(rf'@Ignore\("{re.escape(sc.skip)}"\)\s+fun {sc.name}\(\)', tests), sc.name
    assert tests.count("@Test") == len(fm.scenarios) + len(fm.skipped)
    appium_tests = "\n".join(text for path, text in appium.items() if "/tests/" in path)
    assert tests.count("@Ignore(") == appium_tests.count("@Disabled(")


def test_espresso_page_objects_locate_with_view_matchers():
    result = _podcast_crawl()
    model = build_test_model(result, _PKG, app_activity=_ACTIVITY)
    files, _ = target_files("kotlin_espresso", result, model, _PKG, True)
    pages = {Path(p).name: t for p, t in files.items() if "/pages/" in p}
    assert "QueueInfoPage.kt" in pages, sorted(pages)
    queue = pages["QueueInfoPage.kt"]
    assert "withId(R.id.info_bar)" in queue and 'withContentDescription("Inbox")' in queue
    assert "AppiumBy" not in "".join(files.values())


def _with_bare_ids(*, used: bool):
    """The podcast crawl with a bare resource-id (a WebView's HTML id, a React Native testID) on
    the Queue screen: an unused text, or (``used``) an icon button the crawl tapped to a notes
    screen — located by XPath only, which Espresso has no matcher for."""
    result = _podcast_crawl()
    queue = result.screens["s1"]
    text = CrawlElement(
        "release-notes", "Release notes for version 3", "", "android.view.View", False, (0, 300, 1080, 400)
    )
    queue.elements.append(text)
    if used:
        button = CrawlElement("open-notes", "", "", "android.widget.ImageButton", True, (0, 500, 200, 600))
        queue.elements.append(button)
        notes = [_el("android.widget.TextView", "notes_title", "Version 3 notes", bounds=(0, 100, 1080, 200))]
        result.screens["s3"] = CrawlScreen("s3", notes)
        result.transitions.append(Transition("s1", button, "s3"))
    return result


@pytest.mark.parametrize("style", ["pom", "flat"])
def test_a_bare_id_no_test_uses_does_not_refuse_a_view_apps_kit(tmp_path, style):
    summary, out = _kit(tmp_path, _with_bare_ids(used=False), style=style)
    assert summary["errors"] == {}, summary["errors"]
    assert summary["targets"] == ["kotlin_espresso"]
    assert "Compose" not in "\n".join(_sources(out / "kotlin_espresso").values())


def test_a_used_bare_id_in_a_view_app_is_skipped_not_called_a_compose_test_tag(tmp_path):
    summary, out = _kit(tmp_path, _with_bare_ids(used=True), targets=["kotlin_espresso", "python_pytest"])
    assert summary["errors"] == {}, summary["errors"]
    tests = "\n".join(text for path, text in _sources(out / "kotlin_espresso").items() if "/tests/" in path)
    assert "located it by XPath only" in tests and "Compose" not in tests


def test_the_reports_count_only_the_tests_the_espresso_kit_runs(tmp_path):
    import json

    result = _with_bare_ids(used=True)
    model = build_test_model(result, _PKG, app_activity=_ACTIVITY)
    fm = build_framework_model(result, model, _PKG)
    from framework.codegen.framework_espresso import espresso_skips

    skipped = espresso_skips(fm, model.toolkit)
    assert skipped, "the fixture must hold a scenario only Espresso cannot run"
    _, out = _kit(tmp_path, result, targets=["kotlin_espresso", "python_pytest"])
    coverage = json.loads((out / "coverage.json").read_text(encoding="utf-8"))
    tests = coverage["tests"]
    # The notes screen only Espresso's skipped tests reach: tested — pytest's tests test it —, and
    # named as untested in the Espresso kit, never taken from it (antennapod AP-13, 2026-12-28).
    _, pytest_only = _kit(tmp_path / "pytest", result, targets=["python_pytest"])
    pytest_coverage = json.loads((pytest_only / "coverage.json").read_text(encoding="utf-8"))
    assert {s["fingerprint"]: s["tested"] for s in pytest_coverage["screens"]}["s3"]
    s3 = {s["fingerprint"]: s for s in coverage["screens"]}["s3"]
    assert s3["tested"] and s3["untested_in"] == ["kotlin_espresso"], s3
    assert coverage["screens_tested"] == pytest_coverage["screens_tested"]
    in_espresso = sum(1 for s in coverage["screens"] if s["tested"] and not s["untested_in"])
    assert (
        coverage["screens_tested_in"] == {"kotlin_espresso": in_espresso} and in_espresso < coverage["screens_tested"]
    )
    md = (out / "coverage.md").read_text(encoding="utf-8")
    assert "untested in `kotlin_espresso`" in md and "`kotlin_espresso` tests **" in md, md
    assert tests == {"kotlin_espresso": len(fm.scenarios) - len(skipped), "python_pytest": len(fm.scenarios)}, tests
    espresso = "\n".join(text for path, text in _sources(out / "kotlin_espresso").items() if "/tests/" in path)
    assert espresso.count("@Test") - espresso.count("@Ignore(") == tests["kotlin_espresso"]  # what the runner runs
    report = (out / "generation-report.md").read_text(encoding="utf-8")
    assert "## Skipped in `kotlin_espresso` only" in report, report
    for sc, why in skipped:
        assert f"{sc.title}: {why}" in report, report
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert f"**{tests['kotlin_espresso']}** in [`kotlin_espresso/`]" in readme, readme


def test_a_compose_test_tag_no_test_uses_does_not_refuse_the_kit():
    from framework.codegen.framework_espresso import render_espresso

    result = _podcast_crawl()
    for screen in result.screens.values():
        screen.toolkit = "compose"  # a View-id app hosting Compose: the ids are View ids still
    tag = CrawlElement("queue.header", "Up next", "", "android.view.View", False, (0, 300, 1080, 400))
    result.screens["s1"].elements.append(tag)
    model = build_test_model(result, _PKG, app_activity=_ACTIVITY)
    fm = build_framework_model(result, model, _PKG)
    assert model.toolkit == "compose"
    used = {c.element for sc in fm.scenarios for c in sc.calls}
    assert "up_next" not in used, used
    files = render_espresso(fm, model)
    assert "queue.header" not in "".join(files.values())


def test_every_espresso_lookup_takes_the_first_match_as_appium_does():
    # Espresso throws AmbiguousViewMatcherException where a locator finds two views (two "Play"
    # buttons); the Appium kits act on the first. Every page lookup goes through the first match.
    result = _podcast_crawl()
    model = build_test_model(result, _PKG, app_activity=_ACTIVITY)
    files, _ = target_files("kotlin_espresso", result, model, _PKG, True)
    base = next(text for path, text in files.items() if path.endswith("/BasePage.kt"))
    assert "onView(locators.getValue(name))" not in base
    assert "private fun the(name: String): Matcher<View> = nth(locators.getValue(name), 0)" in base
    assert base.count("onView(the(name))") >= 6, base


def test_a_fallback_another_control_shares_is_no_espresso_locator():
    from framework.codegen.framework_espresso import _page_locators
    from framework.codegen.framework_model import ElementDef, PageDef
    from framework.codegen.ir import Selector, SelectorStrategy

    # A positional XPath, which no View matcher expresses (a container-scoped one is: AP-15).
    scoped = Selector(
        SelectorStrategy.XPATH, '(//*[@text="Play"])[2]', fallbacks=[Selector(SelectorStrategy.TEXT, "Play")]
    )
    page = PageDef(
        "Home",
        "Home",
        [
            ElementDef("play", Selector(SelectorStrategy.TEXT, "Play"), "tap", "Play"),
            ElementDef("play_episode", scoped, "tap", "Play"),
        ],
    )
    loc = _page_locators(page, "native")
    # The first is found by its own primary locator, as the Appium kits find it; the second only
    # by a fallback that finds the first as well — Espresso could tap the wrong one: no locator.
    assert loc.matchers == {"play": 'withText("Play")'}
    assert "matches another control there as well" in loc.missing["play_episode"]


# --- Flutter: the Espresso kit refuses it ---------------------------------------------------------


def _flutter_crawl():
    package = "com.example.wonders"
    entry = [
        _el("android.view.View", "", "", "Swipe left to continue", True, (0, 1800, 1080, 1900), package),
        _el("android.widget.Button", "", "", "Open main menu", True, (900, 0, 1080, 100), package),
    ]
    menu = [_el("android.view.View", "", "", "Main menu", False, (0, 100, 1080, 200), package)]
    result = CrawlResult(stop_reason="explored")
    result.screens["a"] = CrawlScreen("a", entry, toolkit="flutter")
    result.screens["b"] = CrawlScreen("b", menu, toolkit="flutter")
    result.transitions = [Transition("a", entry[1], "b")]
    return result


@pytest.mark.parametrize("style", ["pom", "flat"])
def test_the_espresso_kit_refuses_a_flutter_app_with_why(tmp_path, style):
    out = tmp_path / "kit"
    config = {"package": "com.example.wonders", "output": str(out), "style": style}
    summary = build_kit(_flutter_crawl(), {**config, "targets": ["kotlin_espresso", "python_pytest"]})
    assert "Flutter" in summary["refused"]["kotlin_espresso"], summary["refused"]
    espresso = out / "kotlin_espresso"
    assert [p.name for p in espresso.rglob("*") if p.is_file()] == ["NOT_GENERATED.md"]
    note = (espresso / "NOT_GENERATED.md").read_text(encoding="utf-8")
    assert "Flutter" in note and "Appium" in note and "by design" in note, note
    assert "python_pytest" in summary["targets"]


def test_the_flat_espresso_emitter_refuses_a_flutter_model():
    model = build_test_model(_flutter_crawl(), "com.example.wonders")
    assert model.toolkit == "flutter"
    with pytest.raises(ValueError, match="Flutter"):
        get_emitter("kotlin_espresso").emit(model)


# --- WND-2: Flutter is detected without a Flutter class name in the dump -------------------------

_WONDERS_DUMP = (
    '<hierarchy rotation="0">'
    '<node class="android.widget.FrameLayout" package="com.example.wonders" bounds="[0,0][1080,2220]">'
    '<node class="android.widget.FrameLayout" focusable="true" package="com.example.wonders" bounds="[0,0][1080,2154]">'
    '<node class="android.view.View" content-desc="Swipe left to continue" package="com.example.wonders" '
    'bounds="[0,1800][1080,1900]"/>'
    "</node></node></hierarchy>"
)


def test_an_api_34_flutter_dump_alone_cannot_tell(tmp_path):
    # What the gate saw: nothing in the tree names Flutter. Detection has to look elsewhere.
    assert parse_screen(_WONDERS_DUMP).toolkit == "native"


def test_an_io_flutter_class_in_the_dump_is_flutter():
    dump = _WONDERS_DUMP.replace(
        'class="android.widget.FrameLayout" focusable',
        'class="io.flutter.plugin.platform.PlatformViewWrapper" focusable',
    )
    assert parse_screen(dump).toolkit == "flutter"


def _flutter_project(root: Path) -> Path:
    """A Flutter project: pubspec.yaml at the root, the Android app module in android/app."""
    (root / "android" / "app" / "src" / "main").mkdir(parents=True)
    (root / "pubspec.yaml").write_text(
        "name: wonders\ndependencies:\n  flutter:\n    sdk: flutter\nflutter:\n  uses-material-design: true\n",
        encoding="utf-8",
    )
    return root


def _native_crawl_of_a_flutter_app():
    result = _flutter_crawl()
    for screen in result.screens.values():
        screen.toolkit = "native"  # what parse_screen tags an API 34 Flutter dump
    return result


def test_a_pubspec_in_the_source_makes_the_app_flutter(tmp_path):
    from framework.crawler.flutter_detect import flutter_in_source

    project = _flutter_project(tmp_path / "wonders")
    assert flutter_in_source(str(project))
    assert flutter_in_source(str(project / "android" / "app"))  # the module the IDE detects
    (tmp_path / "native").mkdir()
    (tmp_path / "native" / "pubspec.yaml").write_text("name: tool\ndependencies:\n  path: any\n", encoding="utf-8")
    assert not flutter_in_source(str(tmp_path / "native"))


def test_libflutter_in_the_apk_makes_the_app_flutter(tmp_path):
    from framework.crawler.flutter_detect import flutter_in_apk

    apk = tmp_path / "app-debug.apk"
    with zipfile.ZipFile(apk, "w") as z:
        z.writestr("lib/arm64-v8a/libflutter.so", b"\0")
        z.writestr("classes.dex", b"\0")
    native = tmp_path / "native.apk"
    with zipfile.ZipFile(native, "w") as z:
        z.writestr("lib/arm64-v8a/libsqlite.so", b"\0")
    assert flutter_in_apk(str(apk)) and not flutter_in_apk(str(native))
    assert not flutter_in_apk(str(tmp_path / "missing.apk"))


_DUMPSYS_TOP = """TASK 12 id=7 userId=0
  ACTIVITY com.example.wonders/.MainActivity 5c2d4f0 pid=4242
    View Hierarchy:
      DecorView@b7cd2d[MainActivity]
        android.widget.LinearLayout{3f1 V.E...... ........ 0,0-1080,2154}
          android.widget.FrameLayout{8a2 V.E...... ........ 0,0-1080,2154 #1020002 android:id/content}
            io.flutter.embedding.android.FlutterView{1b3 VFE...... .F...... 0,0-1080,2154 #1}
              io.flutter.embedding.android.FlutterSurfaceView{9c4 V.E...... ........ 0,0-1080,2154}
TASK 1 id=1 userId=0
  ACTIVITY com.example.launcher/.Home 77 pid=100
"""


def test_a_flutter_view_in_the_running_app_makes_it_flutter(monkeypatch):
    import subprocess

    from framework.crawler import flutter_detect

    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=_DUMPSYS_TOP, stderr="")

    monkeypatch.setattr(flutter_detect.subprocess, "run", run)
    assert flutter_detect.flutter_on_device("emulator-5554", "com.example.wonders")
    assert calls[0][:3] == ["adb", "-s", "emulator-5554"]
    # Another app's Flutter view says nothing about this one.
    assert not flutter_detect.flutter_on_device("emulator-5554", "com.example.launcher")


def test_build_kit_reads_flutter_off_the_source_and_refuses_espresso(tmp_path):
    project = _flutter_project(tmp_path / "wonders")
    out = tmp_path / "kit"
    summary = build_kit(
        _native_crawl_of_a_flutter_app(),
        {
            "package": "com.example.wonders",
            "output": str(out),
            "source": str(project / "android" / "app"),
            "targets": ["kotlin_espresso", "python_pytest"],
        },
    )
    assert "Flutter" in summary["refused"]["kotlin_espresso"], summary["refused"]
    assert "· flutter · android" in (out / "inventory.md").read_text(encoding="utf-8")


def test_build_kit_reads_flutter_off_the_apk(tmp_path):
    apk = tmp_path / "app-debug.apk"
    with zipfile.ZipFile(apk, "w") as z:
        z.writestr("lib/x86_64/libflutter.so", b"\0")
    summary = build_kit(
        _native_crawl_of_a_flutter_app(),
        {
            "package": "com.example.wonders",
            "output": str(tmp_path / "kit"),
            "build_path": str(apk),
            "targets": ["kotlin_espresso"],
        },
    )
    assert "Flutter" in summary["refused"]["kotlin_espresso"], summary["refused"]


def test_run_kit_asks_the_device_when_nothing_else_tells(tmp_path, monkeypatch):
    from framework.crawler import flutter_detect, pipeline

    monkeypatch.setattr(pipeline, "_crawl", lambda config, driver=None, cancel=None: _native_crawl_of_a_flutter_app())
    monkeypatch.setattr(pipeline, "_collect_crashes", lambda config, since: [])
    asked = []
    monkeypatch.setattr(flutter_detect, "flutter_on_device", lambda serial, package: asked.append(package) or True)
    summary = pipeline.run_kit(
        {
            "package": "com.example.wonders",
            "platform": "android",
            "serial": "emulator-5554",
            "output": str(tmp_path / "kit"),
            "targets": ["kotlin_espresso"],
        },
        driver=object(),
    )
    assert asked == ["com.example.wonders"]
    assert "Flutter" in summary["refused"]["kotlin_espresso"], summary["refused"]


# --- WND-7: a Flutter tab bar is a row of tabs ----------------------------------------------------


def test_flutter_tabs_are_controls_the_crawl_tries():
    tabs = "".join(
        f'<node class="android.view.View" content-desc="{label}: Tab {i} of 4" clickable="false" '
        f'selected="{str(i == 1).lower()}" package="com.example.wonders" '
        f'bounds="[{200 * i},1975][{200 * i + 200},2140]"/>'
        for i, label in enumerate(["information and history", "photo gallery", "artifacts", "events"], start=1)
    )
    dump = (
        '<hierarchy rotation="0"><node class="android.widget.FrameLayout" package="com.example.wonders" '
        f'bounds="[0,0][1080,2220]">{tabs}'
        '<node class="android.view.View" content-desc="Facts and History" clickable="false" '
        'package="com.example.wonders" bounds="[0,1631][1080,1962]"/></node></hierarchy>'
    )
    from framework.crawler.classify import classify

    screen = parse_screen(dump)
    tried = [e.content_desc for e in screen.interactive()]
    assert tried == [
        "information and history: Tab 1 of 4",
        "photo gallery: Tab 2 of 4",
        "artifacts: Tab 3 of 4",
        "events: Tab 4 of 4",
    ]
    assert {classify(e)[0] for e in screen.interactive()} == {"button"}  # a tappable control, not "generic"
    assert "Facts and History" not in tried  # a heading stays text


# --- WND-9: doctor says what Route B needs of the app ---------------------------------------------


@pytest.mark.parametrize("drivers", [{"uiautomator2": "2.34.1"}, {"flutter": "4.1.0"}])
def test_route_b_advice_names_the_app_build_it_needs(drivers):
    from framework.health.preflight import flutter_route_b_status

    status = flutter_route_b_status(drivers)
    advice = f"{status.detail} {status.fix}"
    assert status.fix == "appium driver install --source npm appium-flutter-integration-driver"  # a command only
    assert "appium_flutter_server" in advice and "integration_test/appium_test.dart" in advice, advice
    assert "Route A" in advice  # what a stock APK gets instead


def test_route_b_pass_still_says_the_app_must_be_built_for_it():
    from framework.health.preflight import flutter_route_b_status

    status = flutter_route_b_status({"flutter-integration": "2.0.3"})
    assert status.level == "pass" and status.fix == ""
    assert "appium_flutter_server" in status.detail, status.detail


@pytest.mark.parametrize("drivers", [{"uiautomator2": "2.34.1"}, {"flutter": "4.1.0"}])
def test_doctor_fix_installs_the_flutter_integration_driver(monkeypatch, drivers):
    # `doctor --fix` reads the driver name off the fix command's last word: advice appended to the
    # command made it run `appium driver install driver.`.
    import io

    from rich.console import Console

    import framework.cli.doctor_command as dc
    from framework.health.doctor import SystemDoctor

    monkeypatch.setattr("framework.health.doctor.shutil.which", lambda _: "/usr/local/bin/appium")
    monkeypatch.setattr("framework.health.preflight.installed_appium_drivers", lambda: drivers)
    check = SystemDoctor(Console(file=io.StringIO()))._check_flutter(verbose=False)
    installed = []
    monkeypatch.setattr(dc, "_install_appium_driver", lambda name: installed.append(name) or f"Installed {name}")
    dc.apply_fixes([check], Console(file=io.StringIO()))
    assert installed == ["appium-flutter-integration-driver"]
    assert "appium_flutter_server" in check.message  # the advice is still there, in the message

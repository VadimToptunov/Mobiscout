"""Supply chain reads modern Gradle: Kotlin DSL build files and version catalogs.

On Now in Android (39 build.gradle.kts + gradle/libs.versions.toml) and AntennaPod
(Groovy ``implementation libs.x`` + a catalog) ``supply-chain`` and ``sbom`` found 0
dependencies, printed a clean empty table and exited 0: the parser matched only the
Groovy literal ``implementation 'g:a:v'``. These fixtures reproduce each declaration
form with synthetic projects. The catalog semantics follow the Gradle docs
("Sharing dependency versions between projects"): ``[versions]``, ``[libraries]``
with ``module`` or ``group``+``name`` and ``version.ref``, ``[bundles]``, and alias
separators ``-``, ``_`` and ``.`` all mapping to the accessor's ``.``.
"""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from framework.cli.security import security
from framework.security.supplychain.analyzer import SupplyChainAnalyzer
from framework.security.supplychain.parsers import GradleDependencyParser

CATALOG = """
[versions]
okhttp = "4.8.0"
composeBom = "2024.09.00"
room = { strictly = "2.6.1" }

[libraries]
okhttp = { module = "com.squareup.okhttp3:okhttp", version.ref = "okhttp" }
androidx-appcompat = { group = "androidx.appcompat", name = "appcompat", version = "1.7.0" }
androidx_lifecycle_runtimeCompose = { module = "androidx.lifecycle:lifecycle-runtime-compose", version = "2.8.7" }
compose-bom = { group = "androidx.compose", name = "compose-bom", version.ref = "composeBom" }
compose-material3 = { group = "androidx.compose.material3", name = "material3" }
compose-ui-test = { group = "androidx.compose.ui", name = "ui-test-junit4" }
compose-ui-testManifest = { group = "androidx.compose.ui", name = "ui-test-manifest" }
room-runtime = { module = "androidx.room:room-runtime", version.ref = "room" }
room-compiler = { module = "androidx.room:room-compiler", version.ref = "room" }
junit = "junit:junit:4.13.2"
unused-lib = "com.example:never-used:1.0"

[bundles]
compose-ui-test = ["compose-ui-test", "compose-ui-testManifest"]

[plugins]
android-application = { id = "com.android.application", version = "8.5.0" }
"""


def _write(root: Path, files: dict) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _deps(scan):
    return {(d.name, d.version): d for d in scan.dependencies}


# --------------------------------------------------------------------------- #
# Kotlin DSL string notation
# --------------------------------------------------------------------------- #
def test_kotlin_dsl_string_notation_in_every_configuration(tmp_path):
    _write(
        tmp_path,
        {
            "app/build.gradle.kts": """
plugins { id("com.android.application") }
dependencies {
    implementation("com.squareup.retrofit2:retrofit:2.11.0")
    api("com.google.code.gson:gson:2.10.1")
    kapt("com.google.dagger:dagger-compiler:2.51")
    ksp("androidx.room:room-compiler:2.6.1")
    debugImplementation("com.squareup.leakcanary:leakcanary-android:2.14")
    testImplementation("junit:junit:4.13.2")
    androidTestImplementation("androidx.test:runner:1.6.1")
    implementation(platform("com.google.firebase:firebase-bom:33.1.0"))
    implementation("com.google.firebase:firebase-analytics")
    implementation("com.example:lib:1.0:sources@aar") { isTransitive = false }
    // implementation("com.example:commented-out:9.9")
    implementation(project(":core:data"))
    implementation(projects.core.model)
    testImplementation(kotlin("test"))
}
""",
        },
    )

    deps = _deps(GradleDependencyParser().scan_project(tmp_path))

    assert set(deps) == {
        ("com.squareup.retrofit2:retrofit", "2.11.0"),
        ("com.google.code.gson:gson", "2.10.1"),
        ("com.google.dagger:dagger-compiler", "2.51"),
        ("androidx.room:room-compiler", "2.6.1"),
        ("com.squareup.leakcanary:leakcanary-android", "2.14"),
        ("junit:junit", "4.13.2"),
        ("androidx.test:runner", "1.6.1"),
        ("com.google.firebase:firebase-bom", "33.1.0"),
        ("com.google.firebase:firebase-analytics", ""),  # its version comes from the BOM
        ("com.example:lib", "1.0"),
    }
    assert deps[("com.google.firebase:firebase-bom", "33.1.0")].bom is True
    assert deps[("com.squareup.retrofit2:retrofit", "2.11.0")].bom is False
    assert deps[("junit:junit", "4.13.2")].dev_dependency is True
    assert deps[("androidx.test:runner", "1.6.1")].dev_dependency is True
    assert deps[("com.squareup.retrofit2:retrofit", "2.11.0")].dev_dependency is False


def test_groovy_forms_still_parse(tmp_path):
    _write(
        tmp_path,
        {
            "build.gradle": """
buildscript { dependencies { classpath 'com.android.tools.build:gradle:8.5.0' } }
dependencies {
    implementation 'com.squareup.okhttp3:okhttp:4.12.0'
    implementation("io.reactivex.rxjava3:rxjava:3.1.8") { exclude group: 'x' }
    implementation platform('org.jetbrains.kotlin:kotlin-bom:1.9.24')
    playApi "com.google.android.gms:play-services-cast:21.4.0"
    annotationProcessor "com.github.bumptech.glide:compiler:4.16.0"
}
""",
        },
    )

    deps = _deps(GradleDependencyParser().scan_project(tmp_path))

    assert set(deps) == {
        ("com.android.tools.build:gradle", "8.5.0"),
        ("com.squareup.okhttp3:okhttp", "4.12.0"),
        ("io.reactivex.rxjava3:rxjava", "3.1.8"),
        ("org.jetbrains.kotlin:kotlin-bom", "1.9.24"),
        ("com.google.android.gms:play-services-cast", "21.4.0"),
        ("com.github.bumptech.glide:compiler", "4.16.0"),
    }
    assert deps[("org.jetbrains.kotlin:kotlin-bom", "1.9.24")].bom is True


def test_interpolated_version_resolves_from_root_ext_or_is_left_unknown(tmp_path):
    # Flutter's android/ template: ext.kotlin_version in the root script, "$kotlin_version" in the app.
    _write(
        tmp_path,
        {
            "android/build.gradle": "buildscript {\n    ext.kotlin_version = '1.7.10'\n}\n",
            "android/app/build.gradle": (
                'dependencies {\n    implementation "org.jetbrains.kotlin:kotlin-stdlib-jdk7:$kotlin_version"\n'
                '    implementation "com.example:thing:${rootProject.thingVersion}"\n}\n'
            ),
        },
    )

    scan = GradleDependencyParser().scan_project(tmp_path)
    deps = _deps(scan)

    assert ("org.jetbrains.kotlin:kotlin-stdlib-jdk7", "1.7.10") in deps
    # Never emit "${rootProject.thingVersion}" as a version (it made an invalid purl); say it was not resolved.
    assert ("com.example:thing", "") in deps
    assert any("thingVersion" in u for u in scan.unresolved)


# --------------------------------------------------------------------------- #
# Version catalogs
# --------------------------------------------------------------------------- #
def test_version_catalog_entry_forms(tmp_path):
    catalog = GradleDependencyParser().parse_version_catalog(
        _write(tmp_path, {"gradle/libs.versions.toml": CATALOG}) / "gradle/libs.versions.toml"
    )

    assert catalog.libraries["okhttp"] == ("com.squareup.okhttp3:okhttp", "4.8.0")  # module + version.ref
    assert catalog.libraries["androidx.appcompat"] == ("androidx.appcompat:appcompat", "1.7.0")  # group + name
    assert catalog.libraries["androidx.lifecycle.runtimecompose"][1] == "2.8.7"  # "_" maps like "-"
    assert catalog.libraries["room.runtime"] == ("androidx.room:room-runtime", "2.6.1")  # rich version
    assert catalog.libraries["junit"] == ("junit:junit", "4.13.2")  # string notation
    assert catalog.libraries["compose.material3"] == ("androidx.compose.material3:material3", "")  # BOM-managed
    assert catalog.bundles["compose.ui.test"] == ["compose.ui.test", "compose.ui.testmanifest"]


def _catalog_project(root: Path) -> Path:
    return _write(
        root,
        {
            "gradle/libs.versions.toml": CATALOG,
            "settings.gradle.kts": 'include(":app", ":legacy")\n',
            "build.gradle.kts": "plugins {\n    alias(libs.plugins.android.application) apply false\n}\n",
            "app/build.gradle.kts": """
plugins { alias(libs.plugins.android.application) }
dependencies {
    implementation(libs.okhttp)
    implementation(libs.androidx.lifecycle.runtimeCompose)
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.material3)
    androidTestImplementation(libs.bundles.compose.ui.test)
    ksp(libs.room.compiler)
    testImplementation(libs.junit)
}
""",
            # AntennaPod's form: Groovy command syntax with catalog accessors.
            "legacy/build.gradle": "dependencies {\n    implementation libs.androidx.appcompat\n"
            "    implementation libs.okhttp\n    testImplementation libs.junit\n}\n",
            # A convention plugin (build-logic), Now in Android's form.
            "build-logic/convention/src/main/kotlin/RoomConventionPlugin.kt": """
class RoomConventionPlugin : Plugin<Project> {
    override fun apply(target: Project) {
        dependencies {
            "implementation"(libs.findLibrary("room.runtime").get())
            add("ksp", libs.findLibrary("room-compiler").get())
        }
    }
}
""",
            # Build outputs are not the project's build files.
            "app/build/tmp/build.gradle": "dependencies { implementation 'com.example:generated:1.0' }\n",
        },
    )


def test_catalog_references_resolve_across_kts_groovy_and_convention_plugins(tmp_path):
    scan = GradleDependencyParser().scan_project(_catalog_project(tmp_path))
    deps = _deps(scan)

    assert set(deps) == {
        ("com.squareup.okhttp3:okhttp", "4.8.0"),
        ("androidx.lifecycle:lifecycle-runtime-compose", "2.8.7"),
        ("androidx.compose:compose-bom", "2024.09.00"),
        ("androidx.compose.material3:material3", ""),
        ("androidx.compose.ui:ui-test-junit4", ""),
        ("androidx.compose.ui:ui-test-manifest", ""),
        ("androidx.room:room-compiler", "2.6.1"),
        ("androidx.room:room-runtime", "2.6.1"),
        ("junit:junit", "4.13.2"),
        ("androidx.appcompat:appcompat", "1.7.0"),
    }
    assert scan.unresolved == []
    # Declared in two modules, reported once.
    assert sum(1 for d in scan.dependencies if d.name == "com.squareup.okhttp3:okhttp") == 1
    assert deps[("androidx.compose:compose-bom", "2024.09.00")].bom is True
    assert deps[("androidx.compose.ui:ui-test-junit4", "")].dev_dependency is True
    assert deps[("junit:junit", "4.13.2")].dev_dependency is True
    assert deps[("androidx.room:room-compiler", "2.6.1")].dev_dependency is False
    assert all(name != "com.example:never-used" for name, _ in deps)  # in the catalog, never declared
    assert all(name != "com.example:generated" for name, _ in deps)


def test_unknown_alias_and_missing_catalog_are_reported_unresolved(tmp_path):
    _write(
        tmp_path,
        {
            "gradle/libs.versions.toml": CATALOG,
            "app/build.gradle.kts": "dependencies {\n    implementation(libs.not.in.catalog)\n}\n",
            "other/build.gradle.kts": "dependencies {\n    implementation(deps.retrofit)\n}\n",
        },
    )
    scan = GradleDependencyParser().scan_project(tmp_path)
    assert scan.dependencies == []
    # deps.retrofit is no catalog and nothing defines it: listed, never dropped silently.
    assert scan.unresolved == [
        str(Path("app/build.gradle.kts")) + ": libs.not.in.catalog",
        str(Path("other/build.gradle.kts")) + ": deps.retrofit",
    ]


def test_catalog_reference_without_a_catalog_is_reported_unresolved(tmp_path):
    lone = _write(tmp_path, {"build.gradle": "dependencies { implementation libs.okhttp }\n"})
    assert GradleDependencyParser().scan_project(lone).unresolved == [
        "build.gradle: libs.okhttp (no gradle/libs.versions.toml found)"
    ]


def test_catalog_version_still_meets_the_vulnerability_table(tmp_path):
    # A real advisory must still be found when the version lives in the catalog.
    result = SupplyChainAnalyzer().analyze(_catalog_project(tmp_path))

    assert result.not_analysed is None
    okhttp = [v for v in result.vulnerabilities if v.package_name == "com.squareup.okhttp3:okhttp"]
    assert [(v.installed_version, v.cve_id, v.severity) for v in okhttp] == [("4.8.0", "CVE-2021-0341", "high")]


def test_sbom_marks_boms_and_invents_no_version(tmp_path):
    analyzer = SupplyChainAnalyzer()
    result = analyzer.analyze(_catalog_project(tmp_path), check_vulnerabilities=False)
    out = tmp_path / "sbom.json"
    analyzer.generate_sbom_file(result, out)

    components = {c["name"]: c for c in json.loads(out.read_text(encoding="utf-8"))["components"]}
    material3 = components["androidx.compose.material3:material3"]
    assert "version" not in material3 and not material3["purl"].endswith("@")
    assert components["androidx.compose:compose-bom"]["properties"] == [
        {"name": "mobiscout:gradle:platform", "value": "BOM"}
    ]
    assert "properties" not in components["junit:junit"]


# --------------------------------------------------------------------------- #
# Nothing resolved is "Not analysed", never a clean empty inventory
# --------------------------------------------------------------------------- #
def test_analyze_says_why_nothing_was_analysed(tmp_path):
    _write(tmp_path / "unresolved", {"app/build.gradle.kts": "dependencies {\n    implementation(libs.okhttp)\n}\n"})
    unresolved = SupplyChainAnalyzer().analyze(tmp_path / "unresolved")
    assert unresolved.dependencies == []
    assert unresolved.not_analysed.startswith("read 1 dependency manifest(s)")
    assert "libs.okhttp" in unresolved.not_analysed
    assert unresolved.to_dict()["not_analysed"] == unresolved.not_analysed

    (tmp_path / "empty").mkdir()
    empty = SupplyChainAnalyzer().analyze(tmp_path / "empty")
    assert empty.not_analysed.startswith("no dependency manifest it can read in")


@pytest.fixture()
def runner(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")  # Rich wraps long tmp paths at the detected width
    return CliRunner()


def test_cli_supply_chain_and_sbom_refuse_an_empty_inventory(runner, tmp_path):
    project = _write(tmp_path / "p", {"app/build.gradle.kts": "dependencies {\n    implementation(libs.okhttp)\n}\n"})
    out = tmp_path / "sbom.json"

    sc = runner.invoke(security, ["supply-chain", str(project), "-o", str(tmp_path / "sc.json"), "-f", "json"])
    sbom = runner.invoke(security, ["sbom", str(project), "-o", str(out)])

    for result in (sc, sbom):
        assert result.exit_code == 1, result.output
        assert "Not analysed:" in result.output
        assert "Dependencies (0)" not in result.output and "Components: 0" not in result.output
    assert not out.exists() and not (tmp_path / "sc.json").exists()


def test_cli_supply_chain_reports_catalog_dependencies(runner, tmp_path):
    project = _catalog_project(tmp_path / "p")

    result = runner.invoke(security, ["supply-chain", str(project), "-o", str(tmp_path / "sc.json"), "-f", "json"])

    assert result.exit_code == 1, result.output  # the HIGH okhttp advisory fails the run
    assert "Dependencies (10)" in result.output
    assert "CVE-2021-0341" in result.output
    assert "1 BOM(s) (platform): androidx.compose:compose-bom@2024.09.00" in result.output
    assert "3 module(s) declare no version" in result.output
    assert json.loads((tmp_path / "sc.json").read_text(encoding="utf-8"))["total_dependencies"] == 10


# --------------------------------------------------------------------------- #
# Review round 2 (PR #678): forms that were dropped silently or misread
# --------------------------------------------------------------------------- #
OKHTTP_CVE = ("com.squareup.okhttp3:okhttp", "3.12.0", "CVE-2021-0341")


def _vulns(root: Path):
    return {
        (v.package_name, v.installed_version, v.cve_id) for v in SupplyChainAnalyzer().analyze(root).vulnerabilities
    }


def test_react_native_library_gradle_files_under_node_modules_are_read(tmp_path):
    # SC-1: a React Native library's native Gradle deps are compiled into the APK, and
    # package.json names only the JS package, so its android/build.gradle must be read.
    project = _write(
        tmp_path,
        {
            "package.json": '{"dependencies": {"react-native": "0.72.0", "react-native-foo": "1.0.0"}}',
            "node_modules/react-native-foo/android/build.gradle": (
                "dependencies {\n    implementation 'com.squareup.okhttp3:okhttp:3.12.0'\n}\n"
            ),
            "android/app/build.gradle": 'dependencies {\n    implementation("com.facebook.react:react-android")\n}\n',
        },
    )

    assert OKHTTP_CVE in _vulns(project)


def test_dependencies_in_comments_are_not_declared(tmp_path):
    # SC-2: a dependency inside a /* */ block comment, or after a trailing //, is not declared;
    # string literals holding "//" or "/*" (URLs, globs) are not comments.
    project = _write(
        tmp_path,
        {
            "app/build.gradle.kts": """
dependencies {
    implementation("androidx.core:core-ktx:1.12.0")
    /*
    implementation("org.apache.logging.log4j:log4j-core:2.14.1")
    */
    implementation(fileTree(mapOf("dir" to "libs", "include" to listOf("**/*.jar"))))
    implementation("com.google.code.gson:gson:2.10.1") // was: implementation("com.google.code.gson:gson:2.8.5")
    implementation("com.squareup.okhttp3:okhttp:3.12.0") /* inline */
}
""",
            "legacy/build.gradle": "repositories { maven { url 'https://jitpack.io' } }\n"
            "dependencies { /* implementation 'org.apache.logging.log4j:log4j-core:2.14.1' */ }\n",
        },
    )

    deps = _deps(GradleDependencyParser().scan_project(project))

    assert set(deps) == {
        ("androidx.core:core-ktx", "1.12.0"),
        ("com.google.code.gson:gson", "2.10.1"),
        ("com.squareup.okhttp3:okhttp", "3.12.0"),
    }
    assert {cve for _, _, cve in _vulns(project)} == {"CVE-2021-0341"}  # no Log4Shell


def test_map_notation_and_kotlin_named_arguments(tmp_path):
    # SC-3 (a), (b): Gradle docs' "group: name: version:" map form and the Kotlin DSL named arguments.
    project = _write(
        tmp_path,
        {
            "app/build.gradle": """
ext.log4jVersion = '2.14.1'
dependencies {
    implementation 'androidx.core:core-ktx:1.12.0'
    implementation group: 'org.apache.logging.log4j', name: 'log4j-core', version: log4jVersion
    implementation(group: 'com.google.code.gson', name: 'gson', version: '2.8.5')
    implementation group: 'com.example', name: 'managed'
    implementation('com.example:lib:1.0') { exclude group: 'com.example', module: 'transitive' }
}
""",
            "kts/build.gradle.kts": 'dependencies {\n    implementation(group = "com.squareup.okhttp3", '
            'name = "okhttp", version = "3.12.0")\n}\n',
        },
    )

    deps = _deps(GradleDependencyParser().scan_project(project))

    assert set(deps) == {
        ("androidx.core:core-ktx", "1.12.0"),
        ("org.apache.logging.log4j:log4j-core", "2.14.1"),
        ("com.google.code.gson:gson", "2.8.5"),
        ("com.example:managed", ""),
        ("com.example:lib", "1.0"),
        ("com.squareup.okhttp3:okhttp", "3.12.0"),
    }
    assert {cve for _, _, cve in _vulns(project)} == {"CVE-2021-0341", "CVE-2021-44228", "CVE-2022-25647"}


def test_buildsrc_constant_objects_resolve(tmp_path):
    # SC-3 (c): implementation(Deps.okhttp) with object Deps { const val okhttp = "g:a:${Versions.okhttp}" }.
    project = _write(
        tmp_path,
        {
            "buildSrc/src/main/kotlin/Deps.kt": """
object Versions {
    const val okhttp = "3.12.0"
}

object Deps {
    const val coreKtx = "androidx.core:core-ktx:1.12.0"
    const val okhttp = "com.squareup.okhttp3:okhttp:${Versions.okhttp}"

    object Test {
        const val junit = "junit:junit:4.13.2"
    }
}
""",
            "app/build.gradle.kts": """
dependencies {
    implementation("androidx.annotation:annotation:1.7.0")
    implementation(Deps.coreKtx)
    implementation(Deps.okhttp)
    testImplementation(Deps.Test.junit)
    implementation(Deps.missing)
    implementation(projects.core.model)
}
""",
        },
    )

    scan = GradleDependencyParser().scan_project(project)

    assert set(_deps(scan)) == {
        ("androidx.annotation:annotation", "1.7.0"),
        ("androidx.core:core-ktx", "1.12.0"),
        ("com.squareup.okhttp3:okhttp", "3.12.0"),
        ("junit:junit", "4.13.2"),
    }
    assert scan.unresolved == [str(Path("app/build.gradle.kts")) + ": Deps.missing"]
    assert OKHTTP_CVE in _vulns(project)


def test_root_ext_map_references_resolve(tmp_path):
    # SC-3 (d): ext { deps = [okhttp: "g:a:v"] } in the root script, "implementation deps.okhttp" in a module.
    project = _write(
        tmp_path,
        {
            "build.gradle": """
ext {
    versions = [okhttp: '3.12.0']
    deps = [
        okhttp: "com.squareup.okhttp3:okhttp:3.12.0",
        gson  : 'com.google.code.gson:gson:2.8.5',
        androidx: [core: 'androidx.core:core-ktx:1.12.0'],
    ]
}
""",
            "app/build.gradle": """
dependencies {
    implementation deps.okhttp
    implementation rootProject.ext.deps.gson
    implementation deps.androidx.core
    implementation "com.squareup.okhttp3:logging-interceptor:${versions.okhttp}"
}
""",
        },
    )

    scan = GradleDependencyParser().scan_project(project)

    assert set(_deps(scan)) == {
        ("com.squareup.okhttp3:okhttp", "3.12.0"),
        ("com.google.code.gson:gson", "2.8.5"),
        ("androidx.core:core-ktx", "1.12.0"),
        ("com.squareup.okhttp3:logging-interceptor", "3.12.0"),
    }
    assert scan.unresolved == []
    assert {cve for _, _, cve in _vulns(project)} == {"CVE-2021-0341", "CVE-2022-25647"}


def test_rich_version_block_sets_the_version(tmp_path):
    # SC-4: implementation("g:a") { version { strictly("v") } } declares v; it is not BOM-managed.
    project = _write(
        tmp_path,
        {
            "app/build.gradle.kts": """
dependencies {
    implementation("androidx.core:core-ktx:1.12.0")
    implementation("com.squareup.okhttp3:okhttp") { version { strictly("3.12.0") } }
    implementation("com.google.code.gson:gson") {
        because("pinned")
        version {
            require("2.8.5")
        }
    }
}
""",
            "legacy/build.gradle": "dependencies {\n    implementation('org.apache.logging.log4j:log4j-core') "
            "{ version { prefer '2.14.1' } }\n}\n",
        },
    )

    deps = _deps(GradleDependencyParser().scan_project(project))

    assert set(deps) == {
        ("androidx.core:core-ktx", "1.12.0"),
        ("com.squareup.okhttp3:okhttp", "3.12.0"),
        ("com.google.code.gson:gson", "2.8.5"),
        ("org.apache.logging.log4j:log4j-core", "2.14.1"),
    }
    assert {cve for _, _, cve in _vulns(project)} == {"CVE-2021-0341", "CVE-2021-44228", "CVE-2022-25647"}


def test_cli_does_not_blame_a_bom_when_the_project_has_none(runner, tmp_path):
    # SC-4: "set by a BOM/platform at build time" was printed for a project with no BOM.
    project = _write(tmp_path / "p", {"app/build.gradle.kts": 'dependencies {\n    implementation("g.x:a")\n}\n'})

    result = runner.invoke(security, ["supply-chain", str(project), "-o", str(tmp_path / "sc.json"), "-f", "json"])

    assert result.exit_code == 0, result.output
    assert "1 module(s) declare no version" in result.output
    assert "BOM" not in result.output

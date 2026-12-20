"""Detect the app(s) in a project dir (device-free): the 'point at your project'
foundation. A repo can hold several apps (Android + iOS, or a monorepo), so detection
returns a list; the config is derived, not hand-typed."""

import json

from framework.devices.project_scan import detect_apps


def _android_module(root, module, application_id=None, manifest_package="com.x.app", with_apk=False):
    m = root / module / "src" / "main"
    m.mkdir(parents=True)
    (m / "AndroidManifest.xml").write_text(
        f'<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="{manifest_package}"/>',
        encoding="utf-8",
    )
    if application_id:
        (root / module / "build.gradle.kts").write_text(
            f'android {{ defaultConfig {{ applicationId = "{application_id}" }} }}'
        )
    if with_apk:
        out = root / module / "build" / "outputs" / "apk" / "debug"
        out.mkdir(parents=True)
        (out / "app-debug.apk").write_text("apk")


def _ios_project(root, name, bundle_id):
    proj = root / name / f"{name}.xcodeproj"
    proj.mkdir(parents=True)
    (proj / "project.pbxproj").write_text(f"PRODUCT_BUNDLE_IDENTIFIER = {bundle_id};", encoding="utf-8")


def test_android_prefers_gradle_application_id_over_manifest(tmp_path):
    _android_module(tmp_path, "app", application_id="com.acme.prod", manifest_package="com.acme")
    apps = detect_apps(str(tmp_path))
    assert apps == [
        {
            "platform": "android",
            "package": "com.acme.prod",
            "source": str(tmp_path / "app"),
            "build_path": None,
            "variant": "debug",
        }
    ]


def test_android_falls_back_to_manifest_package(tmp_path):
    _android_module(tmp_path, "app", application_id=None, manifest_package="com.acme.app")
    apps = detect_apps(str(tmp_path))
    assert len(apps) == 1 and apps[0]["package"] == "com.acme.app"


def test_android_reports_a_built_apk(tmp_path):
    _android_module(tmp_path, "app", application_id="com.acme.app", with_apk=True)
    apps = detect_apps(str(tmp_path))
    assert apps[0]["build_path"].endswith("app-debug.apk")


def test_ios_bundle_id_from_pbxproj(tmp_path):
    _ios_project(tmp_path, "MyApp", "com.acme.MyApp")
    apps = detect_apps(str(tmp_path))
    assert apps == [
        {"platform": "ios", "package": "com.acme.MyApp", "source": str(tmp_path / "MyApp"), "build_path": None}
    ]


def test_ios_skips_unresolved_variable_bundle_id(tmp_path):
    proj = tmp_path / "MyApp" / "MyApp.xcodeproj"
    proj.mkdir(parents=True)
    (proj / "project.pbxproj").write_text("PRODUCT_BUNDLE_IDENTIFIER = $(PRODUCT_BUNDLE_IDENTIFIER);")
    assert detect_apps(str(tmp_path)) == []


def test_monorepo_finds_both_android_and_ios(tmp_path):
    _android_module(tmp_path, "android", application_id="com.acme.android")
    _ios_project(tmp_path, "iosapp", "com.acme.ios")
    apps = detect_apps(str(tmp_path))
    platforms = {a["platform"] for a in apps}
    assert platforms == {"android", "ios"} and len(apps) == 2


def test_build_dir_manifests_are_skipped(tmp_path):
    # a processed manifest under build/ must not be reported as a second app
    _android_module(tmp_path, "app", application_id="com.acme.app")
    stale = tmp_path / "app" / "build" / "intermediates" / "merged_manifests"
    stale.mkdir(parents=True)
    (stale / "AndroidManifest.xml").write_text('<manifest package="com.acme.app"/>')
    apps = detect_apps(str(tmp_path))
    assert len(apps) == 1


def test_missing_or_empty_dir_is_empty(tmp_path):
    assert detect_apps(str(tmp_path / "nope")) == []
    assert detect_apps(str(tmp_path)) == []


def test_daemon_rpc_returns_apps(tmp_path):
    from framework.cli.daemon_commands import JSONRPCServer

    _android_module(tmp_path, "app", application_id="com.acme.app")
    result = JSONRPCServer().handle_project_detect({"path": str(tmp_path)})
    assert result["apps"][0]["package"] == "com.acme.app"


# --- Build variants: the package a debug build is INSTALLED under -----------------------
# Reference: developer.android.com/build/build-variants and /build/manage-manifests — a
# "free" flavor with applicationIdSuffix ".free" plus a debug build type with ".debug"
# installs as "com.example.myapp.free.debug" (the build type suffix comes last).


def _gradle_module(root, gradle_text, *, name="build.gradle.kts", module="app", manifest_package="com.x.manifest"):
    _android_module(root, module, manifest_package=manifest_package)
    (root / module / name).write_text(gradle_text, encoding="utf-8")
    return root / module


def _built(module_dir, flavor, application_id, variant=None):
    """A Gradle debug build output: the APK plus AGP's output-metadata.json."""
    out = (
        module_dir / "build" / "outputs" / "apk" / flavor / "debug"
        if flavor
        else module_dir / "build" / "outputs" / "apk" / "debug"
    )
    out.mkdir(parents=True)
    apk = f"app-{flavor}-debug.apk" if flavor else "app-debug.apk"
    (out / apk).write_text("apk")
    meta = {
        "version": 3,
        "applicationId": application_id,
        "variantName": variant or (f"{flavor}Debug" if flavor else "debug"),
        "elements": [{"type": "SINGLE", "outputFile": apk}],
    }
    (out / "output-metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    return str(out / apk)


def _packages(apps):
    return [(a["variant"], a["package"]) for a in apps]


def test_debug_suffix_kotlin_dsl(tmp_path):
    _gradle_module(
        tmp_path,
        """
        android {
            defaultConfig { applicationId = "com.acme.app" }
            buildTypes {
                getByName("debug") { applicationIdSuffix = ".debug" }
                release { isMinifyEnabled = true }
            }
        }
        """,
    )
    assert _packages(detect_apps(str(tmp_path))) == [("debug", "com.acme.app.debug")]


def test_debug_suffix_groovy_dsl(tmp_path):
    _gradle_module(
        tmp_path,
        """
        android {
            defaultConfig {
                applicationId "com.acme.app"
                testApplicationId "com.acme.app.test"
            }
            buildTypes {
                release { applicationIdSuffix '.release' }
                debug {
                    // applicationIdSuffix ".old"  (commented out: must not count)
                    applicationIdSuffix ".debug"
                    debuggable true
                }
            }
        }
        """,
        name="build.gradle",
    )
    assert _packages(detect_apps(str(tmp_path))) == [("debug", "com.acme.app.debug")]


def test_suffix_without_a_leading_dot_gets_one(tmp_path):
    _gradle_module(
        tmp_path,
        'android { defaultConfig { applicationId = "com.acme.app" }\n buildTypes { debug { applicationIdSuffix = "dev" } } }',
    )
    assert _packages(detect_apps(str(tmp_path))) == [("debug", "com.acme.app.dev")]


def test_flavors_only_groovy(tmp_path):
    # the manage-manifests reference project, verbatim in shape
    _gradle_module(
        tmp_path,
        """
        android {
            defaultConfig {
                applicationId "com.example.myapp"
            }
            flavorDimensions "type"
            productFlavors {
                free {
                    applicationIdSuffix ".free"
                    dimension "type"
                }
                pro {
                    applicationIdSuffix ".pro"
                    dimension "type"
                }
            }
        }
        """,
        name="build.gradle",
    )
    assert _packages(detect_apps(str(tmp_path))) == [
        ("freeDebug", "com.example.myapp.free"),
        ("proDebug", "com.example.myapp.pro"),
    ]


def test_flavors_plus_debug_suffix_kotlin_dsl(tmp_path):
    _gradle_module(
        tmp_path,
        """
        android {
            defaultConfig { applicationId = "com.example.myapp" }
            buildTypes { getByName("debug") { applicationIdSuffix = ".debug" } }
            flavorDimensions += "version"
            productFlavors {
                create("free") {
                    dimension = "version"
                    applicationIdSuffix = ".free"
                }
                create("paid") {
                    dimension = "version"
                    applicationId = "com.example.paid"
                }
            }
        }
        """,
    )
    assert _packages(detect_apps(str(tmp_path))) == [
        ("freeDebug", "com.example.myapp.free.debug"),
        ("paidDebug", "com.example.paid.debug"),  # a flavor's own applicationId replaces the base
    ]


def test_each_flavor_points_at_its_own_apk_and_a_built_one_comes_first(tmp_path):
    module = _gradle_module(
        tmp_path,
        """
        android {
            defaultConfig { applicationId = "com.acme" }
            productFlavors {
                create("prod") { }
                create("dev") { applicationIdSuffix = ".dev" }
            }
        }
        """,
    )
    out = module / "build" / "outputs" / "apk" / "dev" / "debug"
    out.mkdir(parents=True)
    (out / "app-dev-debug.apk").write_text("apk")
    apps = detect_apps(str(tmp_path))
    # dev is built (so the likelier one on the device) and fills the form first
    assert [(a["variant"], a["package"], a["build_path"]) for a in apps] == [
        ("devDebug", "com.acme.dev", str(out / "app-dev-debug.apk")),
        ("prodDebug", "com.acme", None),
    ]


def test_build_output_metadata_is_the_package_that_was_built(tmp_path):
    module = _gradle_module(
        tmp_path,
        'android { defaultConfig { applicationId = "com.acme.app" }\n buildTypes { debug { applicationIdSuffix = ".debug" } } }',
    )
    apk = _built(module, "", "com.acme.app.dbg")  # the build that is installed predates an edit
    assert [(a["package"], a["build_path"]) for a in detect_apps(str(tmp_path))] == [("com.acme.app.dbg", apk)]


def test_flavor_dimensions_make_the_variant_matrix(tmp_path):
    _gradle_module(
        tmp_path,
        """
        android {
            defaultConfig { applicationId "com.acme" }
            flavorDimensions "mode", "api"
            productFlavors {
                demo { dimension "mode"; applicationIdSuffix ".demo" }
                full { dimension "mode"; applicationId "com.acme.full" }
                minApi24 { dimension "api"; applicationIdSuffix ".v24" }
                minApi21 { dimension "api" }
            }
            buildTypes { debug { applicationIdSuffix ".debug" } }
        }
        """,
        name="build.gradle",
    )
    assert _packages(detect_apps(str(tmp_path))) == [
        ("demoMinApi24Debug", "com.acme.demo.v24.debug"),
        ("demoMinApi21Debug", "com.acme.demo.debug"),
        ("fullMinApi24Debug", "com.acme.full.v24.debug"),
        ("fullMinApi21Debug", "com.acme.full.debug"),
    ]


def test_many_declared_flavors_with_conditional_suffix(tmp_path):
    names = ["standard", "ui", "validation", "accessibility", "state", "security", "everything"]
    flavors = "\n".join(
        f'create("{n}") {{ dimension = "profile"'
        + ("" if n == "standard" else f'; applicationIdSuffix = ".{n}"')
        + " }"
        for n in names
    )
    _gradle_module(
        tmp_path,
        'android {\n defaultConfig { applicationId = "com.bank" }\n flavorDimensions += "profile"\n'
        f" productFlavors {{\n{flavors}\n }}\n}}",
    )
    assert _packages(detect_apps(str(tmp_path))) == [
        (f"{n}Debug", "com.bank" if n == "standard" else f"com.bank.{n}") for n in names
    ]


# ChaosBank-like: flavors are created in a loop, so only Gradle knows their names.
_CODE_MADE_FLAVORS = """
android {
    namespace = "com.bank.android"
    defaultConfig {
        applicationId = "com.bank.android"
        buildConfigField("String", "API", "\\"https://api.example.test/v1\\"")
    }
    buildTypes {
        debug { enableUnitTestCoverage = true }
        release { optimization { enable = false } }
    }
    flavorDimensions += "profile"
    val chaosFlavors = listOf(
        Triple("standard", "Bank", ""),
        Triple("ui", "Bank UI", "ui"),
        Triple("senior", "Bank Senior", "senior"),
    )
    productFlavors {
        chaosFlavors.forEach { (flavorName, label, profile) ->
            create(flavorName) {
                dimension = "profile"
                if (flavorName != "standard") applicationIdSuffix = ".$flavorName"
                resValue("string", "app_name", label)
            }
        }
    }
}
"""


def test_code_made_flavors_come_from_the_build_outputs(tmp_path):
    module = _gradle_module(tmp_path, _CODE_MADE_FLAVORS)
    stale = _built(module, "", "com.bank.android")  # a pre-flavor build left in apk/debug/
    senior = _built(module, "senior", "com.bank.android.senior")
    standard = _built(module, "standard", "com.bank.android")
    ui = _built(module, "ui", "com.bank.android.ui")
    apps = detect_apps(str(tmp_path))
    assert [(a["variant"], a["package"], a["build_path"]) for a in apps] == [
        ("standardDebug", "com.bank.android", standard),  # the plain app first
        ("seniorDebug", "com.bank.android.senior", senior),
        ("uiDebug", "com.bank.android.ui", ui),
    ]
    assert stale not in {a["build_path"] for a in apps}


def test_code_made_flavors_with_nothing_built_fall_back_to_the_base_package(tmp_path):
    _gradle_module(tmp_path, _CODE_MADE_FLAVORS)
    apps = detect_apps(str(tmp_path))
    assert [(a["variant"], a["package"], a["build_path"]) for a in apps] == [(None, "com.bank.android", None)]


def test_suffix_applies_to_the_manifest_package_too(tmp_path):
    _gradle_module(
        tmp_path,
        "android { buildTypes { debug { applicationIdSuffix '.debug' } } }",
        name="build.gradle",
        manifest_package="com.legacy.app",
    )
    assert _packages(detect_apps(str(tmp_path))) == [("debug", "com.legacy.app.debug")]


def test_convention_plugin_flavors_come_from_the_build_outputs(tmp_path):
    # Now-in-Android style: the flavors come from a build-logic convention plugin, so the
    # module's own file declares no productFlavors and its debug suffix is not a literal.
    module = _gradle_module(
        tmp_path,
        """
        android {
            defaultConfig { applicationId = "com.google.samples.apps.nowinandroid" }
            buildTypes { debug { applicationIdSuffix = NiaBuildType.DEBUG.applicationIdSuffix } }
        }
        """,
    )
    demo = _built(module, "demo", "com.google.samples.apps.nowinandroid.demo.debug")
    prod = _built(module, "prod", "com.google.samples.apps.nowinandroid.debug")
    assert [(a["variant"], a["package"], a["build_path"]) for a in detect_apps(str(tmp_path))] == [
        ("demoDebug", "com.google.samples.apps.nowinandroid.demo.debug", demo),
        ("prodDebug", "com.google.samples.apps.nowinandroid.debug", prod),
    ]


def test_multiline_flavor_dimensions_make_the_variant_matrix(tmp_path):
    _gradle_module(
        tmp_path,
        """
        android {
            defaultConfig { applicationId = "com.acme.app" }
            flavorDimensions += listOf(
                "env",
                "tier",
            )
            productFlavors {
                create("dev") { dimension = "env"; applicationIdSuffix = ".dev" }
                create("prod") { dimension = "env" }
                create("free") { dimension = "tier"; applicationIdSuffix = ".free" }
                create("paid") { dimension = "tier" }
            }
            buildTypes { debug { applicationIdSuffix = ".debug" } }
        }
        """,
    )
    assert _packages(detect_apps(str(tmp_path))) == [
        ("devFreeDebug", "com.acme.app.dev.free.debug"),
        ("devPaidDebug", "com.acme.app.dev.debug"),
        ("prodFreeDebug", "com.acme.app.free.debug"),
        ("prodPaidDebug", "com.acme.app.debug"),
    ]


def test_daemon_rpc_returns_one_app_per_flavor(tmp_path):
    from framework.cli.daemon_commands import JSONRPCServer

    _gradle_module(
        tmp_path,
        'android { defaultConfig { applicationId = "com.acme" }\n'
        ' productFlavors { create("a") { applicationIdSuffix = ".a" }\n create("b") { applicationIdSuffix = ".b" } } }',
    )
    result = JSONRPCServer().handle_project_detect({"path": str(tmp_path)})
    assert [(a["package"], a["variant"]) for a in result["apps"]] == [
        ("com.acme.a", "aDebug"),
        ("com.acme.b", "bDebug"),
    ]

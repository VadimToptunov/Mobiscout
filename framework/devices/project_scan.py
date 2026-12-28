"""
Detect the app(s) in a project directory — the "point at your project" foundation.

A repo can hold more than one app: an Android module and an iOS project side by side,
or several apps in a monorepo. So this returns a **list** of detected apps, each with
what a crawl needs derived automatically — platform, package/bundle id, the source
module, and a build artifact if one is already sitting in the usual output dir. The
user then picks which app(s) to generate for (and, later, run in parallel) instead of
typing any of it by hand.

Best-effort and offline: unreadable/odd projects are skipped, never fatal. Heuristic —
it favours the common Gradle/Xcode layouts and does not shell out to the build tools.
"""

from __future__ import annotations

import itertools
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

_ANDROID_NS = "http://schemas.android.com/apk/res/android"
# Dirs that never hold source we care about — skip them so a huge build/ or node_modules
# doesn't dominate the scan.
_SKIP_DIRS = {"build", ".gradle", ".git", "node_modules", "DerivedData", "Pods", ".idea"}


def _under_skipped(path: Path, root: Path) -> bool:
    return any(part in _SKIP_DIRS for part in path.relative_to(root).parts[:-1])


# A string literal (kept) or a comment (dropped), so a ``//`` inside a URL survives and a
# commented-out ``applicationIdSuffix`` is not read.
_COMMENT_OR_STRING = re.compile(r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|//[^\n]*|/\*.*?\*/""", re.S)
# A child block's header that names a flavor or build type: Groovy ``free {``, Kotlin DSL
# ``create("free") {`` / ``getByName("debug") {`` / ``"free" {``.
_NAMED_HEADER = re.compile(
    r"""^(?:(?:create|register|maybeCreate|getByName|named)\s*\(\s*["'](\w+)["']\s*\)|["'](\w+)["']|(\w+))$"""
)
# Container calls that look like a bare name but configure several flavors in code.
_NOT_A_NAME = {"all", "configureEach", "each", "forEach", "matching", "whenObjectAdded"}


def _gradle_text(module_dir: Path) -> str:
    """The module's build.gradle(.kts) with comments removed; empty when there is none."""
    for name in ("build.gradle.kts", "build.gradle"):
        gradle = module_dir / name
        if not gradle.is_file():
            continue
        try:
            text = gradle.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        return _COMMENT_OR_STRING.sub(lambda m: m.group(1) if m.group(1) is not None else " ", text)
    return ""


def _block_body(text: str, open_brace: int) -> str:
    """The text between the ``{`` at ``open_brace`` and its matching ``}``."""
    depth = 0
    for i in range(open_brace, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace + 1 : i]
    return text[open_brace + 1 :]


def _named_block(text: str, name: str) -> Optional[str]:
    """The body of the first ``name { … }`` block, or None."""
    m = re.search(rf"\b{name}\s*\{{", text)
    return _block_body(text, m.end() - 1) if m else None


def _children(body: str) -> List[Tuple[str, str]]:
    """The top-level ``header { body }`` blocks of a block body, in order."""
    out: List[Tuple[str, str]] = []
    start = i = 0
    while i < len(body):
        if body[i] == "{":
            inner = _block_body(body, i)
            out.append((body[start:i].strip(), inner))
            i += len(inner) + 2
            start = i
            continue
        if body[i] in ";\n":
            start = i + 1
        i += 1
    return out


def _block_name(header: str) -> Optional[str]:
    """The flavor/build-type name a child block's header declares; None for code
    (``list.forEach``, ``create(name)``) whose name only exists when Gradle runs."""
    m = _NAMED_HEADER.match(header)
    if not m:
        return None
    name = m.group(1) or m.group(2) or m.group(3)
    return None if name in _NOT_A_NAME else name


def _prop(body: str, name: str) -> Optional[str]:
    """A property set to a plain string literal (Groovy ``name "v"`` or ``name = "v"``,
    Kotlin ``name = "v"``). A template like ``".$flavor"`` is not a literal: None."""
    m = re.search(rf"""\b{name}\s*[=(]?\s*["']([\w.]+)["']""", body)
    return m.group(1) if m else None


def _flavor_dimensions(text: str) -> List[str]:
    """The declared flavor dimensions, in priority order (``flavorDimensions "a", "b"``,
    ``flavorDimensions += listOf("a", "b")``, ``flavorDimensions.add("a")`` …), including
    an argument list that spans lines (``listOf(\\n "a",\\n "b",\\n)``)."""
    dims: List[str] = []
    for stmt in re.findall(r"\bflavorDimensions\b[^\n(\[]*(?:\([^)]*\)|\[[^\]]*\])?[^\n]*", text):
        dims += [d for d in re.findall(r"""["'](\w+)["']""", stmt) if d not in dims]
    return dims


def _flavor_combos(
    flavors: List[Dict[str, Optional[str]]], dimensions: List[str]
) -> List[List[Dict[str, Optional[str]]]]:
    """One flavor per dimension, highest-priority dimension first (AGP's variant matrix)."""
    if len(dimensions) < 2:
        return [[f] for f in flavors]
    groups = [[f for f in flavors if f["dimension"] == d] for d in dimensions]
    if not all(groups):
        return [[f] for f in flavors]  # flavors not assigned to the dimensions: no matrix to build
    return [list(combo) for combo in itertools.product(*groups)]


def _with_suffixes(app_id: str, *suffixes: Optional[str]) -> str:
    """``app_id`` plus each non-empty suffix; AGP adds the separating dot when one omits it."""
    return app_id + "".join(s if s.startswith(".") else "." + s for s in suffixes if s)


def _built_debug_outputs(module_dir: Path) -> Dict[str, Tuple[str, str]]:
    """The debug variants Gradle has built: variant name -> (applicationId, apk path), read
    from AGP's ``output-metadata.json`` — the package the build really produced."""
    built: Dict[str, Tuple[str, str]] = {}
    for meta in sorted((module_dir / "build" / "outputs" / "apk").glob("**/output-metadata.json")):
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            variant, app_id = str(data["variantName"]), str(data["applicationId"])
            apk = meta.parent / str(data["elements"][0]["outputFile"])
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            continue
        if (variant == "debug" or variant.endswith("Debug")) and apk.is_file():
            built[variant] = (app_id, str(apk))
    return built


def _debug_apk(module_dir: Path, flavor_dir: str) -> Optional[str]:
    """A built .apk in the variant's own output dir (``apk/<flavor>/debug/``)."""
    out = module_dir / "build" / "outputs" / "apk" / flavor_dir / "debug"
    apks = sorted(out.glob("*.apk")) if out.is_dir() else []
    return str(apks[0]) if apks else None


def _android_variants(module_dir: Path, manifest_package: Optional[str]) -> List[Dict[str, Optional[str]]]:
    """The debug variants the module builds: ``{variant, package, build_path}`` each, the
    package with every flavor/build-type ``applicationIdSuffix`` applied, as it is installed.

    A variant Gradle has already built is taken from its build output (authoritative). When
    flavors are made in code (``list.forEach { create(it) }``) or by a convention plugin their
    names are not in the file, so the built outputs are the only source; with none built, the
    base package."""
    text = _gradle_text(module_dir)
    default_config = _named_block(text, "defaultConfig")
    base = _prop(default_config if default_config is not None else text, "applicationId") or manifest_package
    default_suffix = _prop(default_config or "", "applicationIdSuffix")
    debug_suffix = next(
        (
            _prop(body, "applicationIdSuffix")
            for header, body in _children(_named_block(text, "buildTypes") or "")
            if _block_name(header) == "debug"
        ),
        None,
    )
    built = _built_debug_outputs(module_dir)
    flavors_body = _named_block(text, "productFlavors")
    flavors = [
        {
            "name": name,
            "applicationId": _prop(body, "applicationId"),
            "suffix": _prop(body, "applicationIdSuffix"),
            "dimension": _prop(body, "dimension"),
        }
        for header, body in _children(flavors_body or "")
        if (name := _block_name(header))
    ]
    plain = _with_suffixes(base, default_suffix, debug_suffix) if base else None
    if not flavors and (flavors_body is not None or "debug" not in built):
        # Flavors made in code, or declared outside this file (a convention plugin): only
        # Gradle knows their names, so use what it built (a plain ``debug`` output there
        # predates the flavors and is stale), the unsuffixed app first.
        found: List[Dict[str, Optional[str]]] = [
            {"variant": v, "package": p, "build_path": apk} for v, (p, apk) in built.items() if v != "debug"
        ]
        if found:
            return sorted(found, key=lambda a: (a["package"] != plain, a["variant"] or ""))
        if flavors_body is not None:
            return [{"variant": None, "package": plain, "build_path": None}] if plain else []
    variants: List[Dict[str, Optional[str]]] = []
    for combo in _flavor_combos(flavors, _flavor_dimensions(text)) if flavors else [[]]:
        names = [str(f["name"]) for f in combo]
        flavor_dir = "".join(names[:1] + [n[:1].upper() + n[1:] for n in names[1:]])
        variant = flavor_dir + "Debug" if flavor_dir else "debug"
        app_id = next((f["applicationId"] for f in combo if f["applicationId"]), base)
        package: str
        build_path: Optional[str]
        if variant in built:
            package, build_path = built[variant]
        elif app_id:
            package = _with_suffixes(app_id, default_suffix, *[f["suffix"] for f in combo], debug_suffix)
            build_path = _debug_apk(module_dir, flavor_dir)
        else:
            continue
        variants.append({"variant": variant, "package": package, "build_path": build_path})
    # A variant that has been built is the one most likely on the device: list it first,
    # since the IDE fills the form from the first detected app.
    return sorted(variants, key=lambda a: a["build_path"] is None)


# An Android application module's plugin, however it is applied: ``id 'com.android.application'``,
# ``apply plugin:``, a version-catalog alias (``alias(libs.plugins.android.application)``) or a
# convention plugin named for it (``alias(libs.plugins.nowinandroid.android.application)``).
_APP_PLUGIN = re.compile(
    r"com\.android\.application"
    r"|\bplugins\.(?:\w+\.)*android\.application\b"
    r"""|["'][\w.-]*android[.-]application["']"""
)


class AndroidModule(NamedTuple):
    """An Android module of a Gradle project, as far as its build files say."""

    directory: Path
    namespace: str  # where its R class is generated: the Gradle ``namespace``, else the manifest ``package``
    # The packages its builds install as (each applicationId with its debug suffixes); empty for a
    # library module. An application module that sets no applicationId installs as its namespace.
    packages: Tuple[str, ...]


def android_modules(root: Path) -> List[AndroidModule]:
    """Every Android module at or under ``root`` that names its namespace. A module is an
    application when it applies the application plugin (or sets an ``applicationId``, which only
    an application can); its packages are what :func:`_android_variants` reads, plus the
    unsuffixed applicationId."""
    found: List[AndroidModule] = []
    gradle_files = sorted({*root.rglob("build.gradle"), *root.rglob("build.gradle.kts")})
    for module_dir in dict.fromkeys(g.parent for g in gradle_files if not _under_skipped(g, root)):
        text = _gradle_text(module_dir)
        manifest_package = _android_manifest_package(module_dir / "src" / "main" / "AndroidManifest.xml")
        namespace = _prop(text, "namespace") or manifest_package
        if not namespace:
            continue
        default_config = _named_block(text, "defaultConfig")
        app_id = _prop(default_config if default_config is not None else text, "applicationId")
        packages: Tuple[str, ...] = ()
        if app_id or _APP_PLUGIN.search(text):
            base = app_id or manifest_package or namespace
            variants = [v["package"] for v in _android_variants(module_dir, manifest_package or namespace)]
            packages = tuple(dict.fromkeys(p for p in [base, *variants] if p))
        found.append(AndroidModule(module_dir, namespace, packages))
    return found


def _android_manifest_package(manifest: Path) -> Optional[str]:
    try:
        root = ET.parse(manifest).getroot()
    except (ET.ParseError, OSError):
        return None
    pkg = root.get("package")
    return pkg or None


def _detect_android(root: Path) -> List[Dict[str, Any]]:
    """One entry per debug variant of every Android module under ``root``."""
    apps: List[Dict[str, Any]] = []
    for manifest in root.rglob("AndroidManifest.xml"):
        if _under_skipped(manifest, root):
            continue
        # …/<module>/src/main/AndroidManifest.xml -> module is three parents up.
        parents = manifest.parents
        module_dir = parents[2] if len(parents) >= 3 else manifest.parent
        for variant in _android_variants(module_dir, _android_manifest_package(manifest)):
            apps.append(
                {
                    "platform": "android",
                    "package": variant["package"],
                    "source": str(module_dir),
                    "build_path": variant["build_path"],
                    "variant": variant["variant"],
                }
            )
    return apps


def _ios_bundle_id(xcodeproj: Path) -> Optional[str]:
    """The app target's PRODUCT_BUNDLE_IDENTIFIER from the .pbxproj, skipping test targets
    and unresolved ``$(...)`` values."""
    pbxproj = xcodeproj / "project.pbxproj"
    try:
        text = pbxproj.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for m in re.finditer(r"PRODUCT_BUNDLE_IDENTIFIER\s*=\s*([^;]+);", text):
        value = m.group(1).strip().strip('"')
        if "$" in value or not value:
            continue  # a build-variable reference we can't resolve statically
        if value.lower().endswith((".tests", ".uitests", "tests")):
            continue
        return value
    return None


def _detect_ios(root: Path) -> List[Dict[str, Any]]:
    apps: List[Dict[str, Any]] = []
    for xcodeproj in root.rglob("*.xcodeproj"):
        if not xcodeproj.is_dir() or _under_skipped(xcodeproj, root):
            continue
        bundle_id = _ios_bundle_id(xcodeproj)
        if not bundle_id:
            continue
        apps.append(
            {
                "platform": "ios",
                "package": bundle_id,
                "source": str(xcodeproj.parent),
                "build_path": None,
            }
        )
    return apps


def detect_apps(root: str) -> List[Dict[str, Any]]:
    """The apps found under ``root`` — a list of ``{platform, package, source, build_path}``,
    de-duplicated by (platform, package). Empty when nothing is recognised. Never raises.

    An Android module yields one entry per debug variant (product flavor), each with its
    installed package (``applicationIdSuffix`` applied), its own APK and a ``variant`` name
    such as ``freeDebug`` (None when the flavors are made in code and none is built yet)."""
    root_path = Path(root)
    if not root_path.is_dir():
        return []
    apps = _detect_android(root_path) + _detect_ios(root_path)
    seen: set = set()
    unique: List[Dict[str, Any]] = []
    for app in apps:
        key = (app["platform"], app["package"])
        if key not in seen:
            seen.add(key)
            unique.append(app)
    return unique

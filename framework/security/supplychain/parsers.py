"""Extracted from supply_chain (mechanical split; see supplychain/base.py)."""

import json
import logging
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from framework.security.supplychain.base import (
    DependencyType,
    VulnerabilitySeverity,
    Dependency,
)

logger = logging.getLogger(__name__)


class PythonDependencyParser:
    """
    Python Dependency Parser

    Parses requirements.txt, setup.py, pyproject.toml, Pipfile
    """

    # Known vulnerable packages (simplified - in production use PyPI Advisory Database)
    KNOWN_VULNERABILITIES = {
        "pyyaml": [
            ("< 5.4", "CVE-2020-14343", VulnerabilitySeverity.CRITICAL, "Arbitrary code execution via yaml.load()"),
        ],
        "django": [
            ("< 3.2.4", "CVE-2021-33203", VulnerabilitySeverity.MEDIUM, "Potential directory traversal"),
        ],
        "flask": [
            ("< 2.0.0", "CVE-2019-1010083", VulnerabilitySeverity.HIGH, "Denial of service via crafted JSON"),
        ],
        "requests": [
            ("< 2.20.0", "CVE-2018-18074", VulnerabilitySeverity.MEDIUM, "Information disclosure"),
        ],
        "urllib3": [
            ("< 1.26.5", "CVE-2021-33503", VulnerabilitySeverity.HIGH, "ReDoS vulnerability"),
        ],
        "pillow": [
            ("< 8.2.0", "CVE-2021-27921", VulnerabilitySeverity.HIGH, "Buffer overflow"),
        ],
        "cryptography": [
            ("< 3.3.2", "CVE-2020-36242", VulnerabilitySeverity.HIGH, "Integer overflow"),
        ],
        "jinja2": [
            ("< 2.11.3", "CVE-2020-28493", VulnerabilitySeverity.MEDIUM, "ReDoS via regex"),
        ],
    }

    # License classification
    PERMISSIVE_LICENSES = ["MIT", "Apache", "BSD", "ISC", "Unlicense", "WTFPL", "Zlib"]

    COPYLEFT_LICENSES = ["GPL", "LGPL", "AGPL", "MPL", "CC-BY-SA"]

    def parse_requirements(self, requirements_path: Path) -> List[Dependency]:
        """Parse requirements.txt"""
        dependencies: List[Dependency] = []

        try:
            content = requirements_path.read_text(encoding="utf-8")
            for line in content.splitlines():
                line = line.strip()

                # Skip comments and empty lines
                if not line or line.startswith("#"):
                    continue

                # Skip options
                if line.startswith("-"):
                    continue

                # Parse package==version or package>=version
                match = re.match(r"^([a-zA-Z0-9_\-\.]+)\s*([<>=!]+)?\s*(.+)?$", line)
                if match:
                    name = match.group(1)
                    version = match.group(3) or "unknown"

                    dependencies.append(
                        Dependency(
                            name=name.lower(),
                            version=version,
                            dep_type=DependencyType.PYTHON,
                        )
                    )

        except OSError as e:
            # An unreadable requirements file silently drops its deps from the scan.
            logger.debug("supply-chain: could not read %s: %s", requirements_path, e)

        return dependencies

    def parse_pyproject(self, pyproject_path: Path) -> List[Dependency]:
        """Parse pyproject.toml"""
        dependencies: List[Dependency] = []

        try:
            import tomllib  # Python 3.11+
        except ImportError:
            try:
                import tomli as tomllib  # type: ignore[no-redef]  # Fallback
            except ImportError:
                return dependencies

        try:
            with open(pyproject_path, "rb") as f:
                data = tomllib.load(f)

            # Poetry style
            if "tool" in data and "poetry" in data["tool"]:
                poetry = data["tool"]["poetry"]
                for name, spec in poetry.get("dependencies", {}).items():
                    if name == "python":
                        continue
                    version = spec if isinstance(spec, str) else spec.get("version", "unknown")
                    dependencies.append(
                        Dependency(
                            name=name.lower(),
                            version=version.lstrip("^~>=<"),
                            dep_type=DependencyType.PYTHON,
                        )
                    )

                for name, spec in poetry.get("dev-dependencies", {}).items():
                    version = spec if isinstance(spec, str) else spec.get("version", "unknown")
                    dependencies.append(
                        Dependency(
                            name=name.lower(),
                            version=version.lstrip("^~>=<"),
                            dep_type=DependencyType.PYTHON,
                            dev_dependency=True,
                        )
                    )

            # PEP 621 style
            if "project" in data:
                for dep in data["project"].get("dependencies", []):
                    match = re.match(r"^([a-zA-Z0-9_\-\.]+)\s*([<>=!]+)?\s*(.+)?$", dep)
                    if match:
                        dependencies.append(
                            Dependency(
                                name=match.group(1).lower(),
                                version=match.group(3) or "unknown",
                                dep_type=DependencyType.PYTHON,
                            )
                        )

        except Exception as e:
            # Broad by design (a malformed pyproject must not abort the scan), but
            # a skipped file is a real gap, so make it diagnosable.
            logger.debug("supply-chain: could not parse %s: %s", pyproject_path, e)

        return dependencies


class JavaScriptDependencyParser:
    """
    JavaScript/Node.js Dependency Parser

    Parses package.json and package-lock.json
    """

    # Known npm vulnerabilities (simplified)
    KNOWN_VULNERABILITIES = {
        "lodash": [
            ("< 4.17.21", "CVE-2021-23337", VulnerabilitySeverity.HIGH, "Command injection via template"),
        ],
        "axios": [
            ("< 0.21.1", "CVE-2020-28168", VulnerabilitySeverity.MEDIUM, "SSRF vulnerability"),
        ],
        "minimist": [
            ("< 1.2.3", "CVE-2020-7598", VulnerabilitySeverity.MEDIUM, "Prototype pollution"),
        ],
        "node-fetch": [
            ("< 2.6.1", "CVE-2020-15168", VulnerabilitySeverity.MEDIUM, "Denial of service"),
        ],
        "serialize-javascript": [
            ("< 3.1.0", "CVE-2020-7660", VulnerabilitySeverity.CRITICAL, "Remote code execution"),
        ],
    }

    def parse_package_json(self, package_path: Path) -> List[Dependency]:
        """Parse package.json"""
        dependencies: List[Dependency] = []

        try:
            with open(package_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            # Production dependencies
            for name, version in data.get("dependencies", {}).items():
                dependencies.append(
                    Dependency(
                        name=name,
                        version=version.lstrip("^~>=<"),
                        dep_type=DependencyType.JAVASCRIPT,
                    )
                )

            # Dev dependencies
            for name, version in data.get("devDependencies", {}).items():
                dependencies.append(
                    Dependency(
                        name=name,
                        version=version.lstrip("^~>=<"),
                        dep_type=DependencyType.JAVASCRIPT,
                        dev_dependency=True,
                    )
                )

        except (OSError, json.JSONDecodeError) as e:
            logger.debug("supply-chain: could not parse %s: %s", package_path, e)

        return dependencies


# Configurations that put a module on a classpath: the standard ones, annotation
# processors (kapt/ksp), and their variant/flavour/test forms (debugImplementation,
# prodImplementation, testDemoImplementation, kspTest, playApi, ...).
_GRADLE_CONFIGURATION = re.compile(
    r"(?:implementation|api|compile|compileOnly|runtimeOnly|classpath|annotationProcessor|lintChecks"
    r"|coreLibraryDesugaring|kapt\w*|ksp\w*"
    r"|[a-z]\w*(?:Implementation|Api|Compile|CompileOnly|RuntimeOnly|AnnotationProcessor))"
)

# One dependency declaration. The configuration is a Groovy command
# (``implementation 'g:a:v'``), a Kotlin DSL call (``implementation("g:a:v")``), the
# quoted form convention plugins use (``"implementation"(...)``) or ``add("ksp", ...)``.
# The notation is a string literal, a catalog accessor (``libs.x.y``,
# ``libs.bundles.z``) or ``libs.findLibrary("x")``, optionally wrapped in
# ``platform(...)`` / ``enforcedPlatform(...)`` (a BOM).
_GRADLE_DECLARATION = re.compile(
    r"""(?:\badd\(\s*["'](?P<added>\w+)["']\s*,\s*"""
    r"""|(?<![\w.])["']?(?P<config>[A-Za-z]\w*)["']?(?:[ \t]*\(\s*|[ \t]+))"""
    r"""(?:(?P<platform>platform|enforcedPlatform)\s*\(\s*)?"""
    r"""(?P<ref>"[^"\n]*"|'[^'\n]*'|\w+\.find(?:Library|Bundle)\(\s*"[^"]+"\s*\)|\w+(?:\.\w+)+)"""
)

_GRADLE_STRING = r"""(?:"[^"\n]*"|'[^'\n]*')"""

# Map notation (``implementation group: 'g', name: 'a', version: 'v'``) and the Kotlin DSL
# named arguments (``implementation(group = "g", name = "a", version = "v")``).
_GRADLE_MAP_DECLARATION = re.compile(
    r"""(?<![\w.])["']?(?P<config>[A-Za-z]\w*)["']?(?:[ \t]*\(\s*|[ \t]+)"""
    rf"""(?P<args>\w+\s*[:=]\s*(?:{_GRADLE_STRING}|[\w.]+)(?:\s*,\s*\w+\s*[:=]\s*(?:{_GRADLE_STRING}|[\w.]+))+)"""
)
_GRADLE_MAP_ARG = re.compile(rf"""(\w+)\s*[:=]\s*({_GRADLE_STRING}|[\w.]+)""")

# The rich-version block after a versionless notation: ``("g:a") { version { strictly("v") } }``.
_GRADLE_RICH_VERSION = re.compile(
    r"""\s*\)?\s*\{[^{}]*\bversion\s*\{[^{}]*?\b(?:strictly|require|prefer)\s*\(?\s*["']([^"'\n]+)["']"""
)

# Comments, matched together with string literals so ``"https://..."`` and ``"**/*.jar"`` stay strings.
_GRADLE_COMMENT_OR_STRING = re.compile(rf"""{_GRADLE_STRING}|//[^\n]*|/\*.*?\*/""", re.DOTALL)

# ``name = "value"`` / ``ext.name = '...'`` / ``val name = "..."`` - the variables a
# ``"g:a:$name"`` literal may interpolate.
_GRADLE_VARIABLE = re.compile(
    r"""^[ \t]*(?:ext\.|def[ \t]+|(?:const[ \t]+)?val[ \t]+|var[ \t]+)?(\w+)[ \t]*=[ \t]*["']([^"'$\n]*)["']""",
    re.MULTILINE,
)
# A Groovy map variable (root ``ext { deps = [okhttp: "g:a:v"] }``), read as ``deps.okhttp``.
_GRADLE_MAP_VARIABLE = re.compile(r"""^[ \t]*(?:ext\.|def[ \t]+)?(\w+)[ \t]*=[ \t]*\[""", re.MULTILINE)
_GRADLE_MAP_TOKEN = re.compile(rf"""(\w+|{_GRADLE_STRING})\s*:\s*(?:({_GRADLE_STRING})|(\[))|(\])""")
# Constants in buildSrc / build-logic sources: ``object Deps { const val okhttp = "g:a:v" }`` -> Deps.okhttp.
_GRADLE_SCOPED_CONSTANT = re.compile(
    r"""\b(?:object|class|interface)\s+(?P<scope>\w+)[^{};\n]*\{"""
    r"""|\b(?:(?:const|static|final|private|internal|public)\s+)*(?:val|var|def|String)\s+(?P<name>\w+)"""
    rf"""\s*(?::\s*String\s*)?=\s*(?P<value>{_GRADLE_STRING})"""
    rf"""|{_GRADLE_STRING}|(?P<brace>[{{}}])"""
)
_GRADLE_INTERPOLATION = re.compile(r"\$\{([\w.]+)\}|\$(\w+)")
_GRADLE_COORDINATE = re.compile(r"[\w.\-]+")
_GRADLE_CALL = re.compile(r"\s*\(")
# ``rootProject.ext.deps.x`` and ``deps.x`` name the same root ``ext`` property.
_GRADLE_PROPERTY_PREFIX = re.compile(r"^(?:(?:rootProject|project|ext)\.)+")

# Directories that hold build outputs, never the project's own build files. node_modules is
# read: a React Native library's android/build.gradle declares native deps that go into the APK.
_GRADLE_SKIP_DIRS = {"build", ".gradle", ".git", ".idea"}
# Convention plugins (buildSrc / build-logic) declare dependencies in plain Kotlin/Groovy
# sources, e.g. ``"implementation"(libs.findLibrary("hilt.android").get())``.
_GRADLE_CONVENTION_DIRS = {"buildSrc", "build-logic"}


def _catalog_key(alias: str) -> str:
    """Gradle maps ``-``, ``_`` and ``.`` in a catalog alias to the same accessor separator."""
    return re.sub(r"[-_.]", ".", alias).lower()


def _strip_comments(text: str) -> str:
    """Blank out ``//`` and ``/* */`` comments (a commented-out dependency is not declared), keeping line breaks."""
    return _GRADLE_COMMENT_OR_STRING.sub(
        lambda m: m.group(0) if m.group(0)[0] in "\"'" else "\n" * m.group(0).count("\n"), text
    )


def _unquote(value: str) -> str:
    return value[1:-1] if value[:1] in "\"'" else value


def _map_variables(text: str) -> Dict[str, str]:
    """String entries of Groovy map variables, nested maps included: ``deps = [a: [b: "x"]]`` -> deps.a.b."""
    found: Dict[str, str] = {}
    for start in _GRADLE_MAP_VARIABLE.finditer(text):
        path = [start.group(1)]
        for token in _GRADLE_MAP_TOKEN.finditer(text, start.end()):
            key, value, opens, closes = token.groups()
            if closes:
                path.pop()
                if not path:
                    break
            elif opens:
                path.append(_unquote(key))
            else:
                found[".".join([*path, _unquote(key)])] = _unquote(value)
    return found


def _scoped_constants(text: str) -> Dict[str, str]:
    """String constants of buildSrc / build-logic sources, named as referenced: ``Deps.okhttp``, ``Deps.Test.junit``."""
    found: Dict[str, str] = {}
    scopes: List[Optional[str]] = []  # None for a block that is not an object/class body
    for token in _GRADLE_SCOPED_CONSTANT.finditer(text):
        if token.group("scope"):
            scopes.append(token.group("scope"))
        elif token.group("brace") == "{":
            scopes.append(None)
        elif token.group("brace") == "}":
            if scopes:
                scopes.pop()
        elif token.group("name") and (not scopes or scopes[-1] is not None):  # a member, not a local
            found[".".join([*(s for s in scopes if s), token.group("name")])] = _unquote(token.group("value"))
    return found


@dataclass
class GradleCatalog:
    """One Gradle version catalog (``gradle/<name>.versions.toml``), keyed by accessor."""

    libraries: Dict[str, Tuple[str, str]] = field(default_factory=dict)  # key -> ("group:name", version or "")
    bundles: Dict[str, List[str]] = field(default_factory=dict)  # key -> library keys


@dataclass
class GradleScan:
    """What the Gradle side of a project scan read and resolved."""

    dependencies: List[Dependency] = field(default_factory=list)
    files_read: List[Path] = field(default_factory=list)
    unresolved: List[str] = field(default_factory=list)  # "<file>: <reference>" not resolved to a module


class GradleDependencyParser:
    """
    Gradle Dependency Parser

    Parses Groovy (build.gradle, *.gradle) and Kotlin DSL (build.gradle.kts) build files,
    resolving version-catalog references (``libs.x``, ``libs.bundles.x``) against
    ``gradle/*.versions.toml``.
    """

    # Known Java/Android vulnerabilities (simplified)
    KNOWN_VULNERABILITIES = {
        "com.squareup.okhttp3:okhttp": [
            ("< 4.9.0", "CVE-2021-0341", VulnerabilitySeverity.HIGH, "Certificate validation bypass"),
        ],
        "com.google.code.gson:gson": [
            ("< 2.8.9", "CVE-2022-25647", VulnerabilitySeverity.HIGH, "Denial of service"),
        ],
        "org.apache.logging.log4j:log4j-core": [
            ("< 2.17.0", "CVE-2021-44228", VulnerabilitySeverity.CRITICAL, "Remote code execution (Log4Shell)"),
        ],
    }

    def parse_version_catalog(self, catalog_path: Path) -> GradleCatalog:
        """Parse a ``*.versions.toml`` version catalog ([versions], [libraries], [bundles])."""
        catalog = GradleCatalog()
        try:
            with open(catalog_path, "rb") as f:
                data = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError) as e:
            logger.debug("supply-chain: could not parse %s: %s", catalog_path, e)
            return catalog

        versions = data.get("versions", {})

        def version_of(spec: Any) -> str:
            # "1.0" | {ref = "x"} | {strictly/require/prefer = "1.0"}; "" when none is given.
            if isinstance(spec, str):
                return spec
            if not isinstance(spec, dict):
                return ""
            if "ref" in spec:
                return version_of(versions.get(spec["ref"]))
            return next((spec[k] for k in ("strictly", "require", "prefer") if isinstance(spec.get(k), str)), "")

        for alias, spec in data.get("libraries", {}).items():
            if isinstance(spec, str):  # "group:name:version" or "group:name"
                group, _, rest = spec.partition(":")
                name, _, version = rest.partition(":")
            elif isinstance(spec, dict):
                group, _, name = str(spec.get("module", "")).partition(":")
                group, name = (group, name) if name else (spec.get("group", ""), spec.get("name", ""))
                version = version_of(spec.get("version"))
            else:
                continue
            if group and name:
                catalog.libraries[_catalog_key(alias)] = (f"{group}:{name}", version)

        for alias, members in data.get("bundles", {}).items():
            if isinstance(members, list):
                catalog.bundles[_catalog_key(alias)] = [_catalog_key(str(m)) for m in members]
        return catalog

    def parse_build_gradle(
        self,
        gradle_path: Path,
        catalogs: Optional[Dict[str, GradleCatalog]] = None,
        variables: Optional[Dict[str, str]] = None,
    ) -> List[Dependency]:
        """Parse one Gradle build file (Groovy or Kotlin DSL)."""
        return self._parse_file(gradle_path, catalogs or {}, variables or {})[0]

    def scan_project(self, root: Path) -> GradleScan:
        """Parse every Gradle build file under ``root`` with the version catalogs it can see.

        A dependency declared in several modules is reported once; it counts as a dev
        dependency only if every declaration is a test configuration.
        """
        scan = GradleScan()
        files = self._build_files(root)
        if not files:
            return scan
        catalog_cache: Dict[Path, Dict[str, GradleCatalog]] = {}
        variable_cache: Dict[Path, Dict[str, str]] = {}
        # buildSrc / build-logic constants are on every build script's classpath.
        constants = self._convention_constants(root, files)
        merged: Dict[Tuple[str, str, bool], Dependency] = {}
        for path in files:
            catalogs = self._catalogs_for(path.parent, catalog_cache, scan.files_read)
            variables = {**constants, **self._variables_for(path, root, variable_cache)}
            deps, unresolved = self._parse_file(path, catalogs, variables)
            scan.files_read.append(path)
            scan.unresolved.extend(f"{path.relative_to(root)}: {ref}" for ref in unresolved)
            for dep in deps:
                key = (dep.name, dep.version, dep.bom)
                if key in merged:
                    merged[key].dev_dependency = merged[key].dev_dependency and dep.dev_dependency
                else:
                    merged[key] = dep
        scan.dependencies = list(merged.values())
        return scan

    @staticmethod
    def _build_files(root: Path) -> List[Path]:
        """Gradle scripts under ``root`` plus convention-plugin sources, minus build outputs."""
        found = []
        for directory, subdirs, names in os.walk(root):
            subdirs[:] = [d for d in subdirs if d not in _GRADLE_SKIP_DIRS]  # never descend into build outputs
            in_convention = bool(_GRADLE_CONVENTION_DIRS.intersection(Path(directory).relative_to(root).parts))
            for name in names:
                is_script = name.endswith((".gradle", ".gradle.kts")) and not name.startswith("settings.")
                if is_script or (in_convention and name.endswith((".kt", ".groovy"))):
                    found.append(Path(directory) / name)
        return sorted(found)

    def _catalogs_for(
        self, directory: Path, cache: Dict[Path, Dict[str, GradleCatalog]], files_read: List[Path]
    ) -> Dict[str, GradleCatalog]:
        """The catalogs in the nearest ``gradle/`` folder at or above ``directory`` (as Gradle names them)."""
        for candidate in (directory, *directory.parents):
            if candidate in cache:
                return cache[candidate]
            tomls = sorted((candidate / "gradle").glob("*.versions.toml"))
            if tomls:
                files_read.extend(tomls)
                cache[candidate] = {t.name.removesuffix(".versions.toml"): self.parse_version_catalog(t) for t in tomls}
                return cache[candidate]
        return {}

    @staticmethod
    def _convention_constants(root: Path, files: List[Path]) -> Dict[str, str]:
        """``Deps.okhttp``-style constants declared in the buildSrc / build-logic sources among ``files``."""
        constants: Dict[str, str] = {}
        for path in files:
            if _GRADLE_CONVENTION_DIRS.intersection(path.relative_to(root).parts):
                try:
                    constants.update(_scoped_constants(_strip_comments(path.read_text(encoding="utf-8"))))
                except (OSError, UnicodeDecodeError):
                    continue
        return constants

    @staticmethod
    def _file_variables(path: Path) -> Dict[str, str]:
        """String variables and map entries (``deps.okhttp``) a build file defines; {} if unreadable."""
        try:
            text = _strip_comments(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            return {}
        return {**dict(_GRADLE_VARIABLE.findall(text)), **_map_variables(text)}

    @classmethod
    def _variables_for(cls, path: Path, root: Path, cache: Dict[Path, Dict[str, str]]) -> Dict[str, str]:
        """Variables of this file, falling back to the build scripts above it (root ``ext``)."""
        variables: Dict[str, str] = {}
        ancestors = [d for d in (path.parent, *path.parent.parents) if d == root or root in d.parents]
        for directory in reversed(ancestors):
            if directory not in cache:
                cache[directory] = {}
                for name in ("build.gradle", "build.gradle.kts"):
                    cache[directory].update(cls._file_variables(directory / name))
            variables.update(cache[directory])
        variables.update(cls._file_variables(path))
        return variables

    def _parse_file(
        self, gradle_path: Path, catalogs: Dict[str, GradleCatalog], variables: Dict[str, str]
    ) -> Tuple[List[Dependency], List[str]]:
        """Dependencies declared in one file, and the references in it that could not be resolved."""
        dependencies: List[Dependency] = []
        unresolved: List[str] = []
        try:
            content = gradle_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            logger.debug("supply-chain: could not read %s: %s", gradle_path, e)
            return dependencies, unresolved

        content = _strip_comments(content)
        for config, bom, coordinates in self._declarations(content, catalogs, variables, unresolved):
            for name, version in coordinates:
                dependencies.append(
                    Dependency(
                        name=name,
                        version=version,
                        dep_type=DependencyType.GRADLE,
                        dev_dependency=config.startswith("test") or "Test" in config,
                        bom=bom,
                    )
                )
        return dependencies, unresolved

    def _declarations(
        self, content: str, catalogs: Dict[str, GradleCatalog], variables: Dict[str, str], unresolved: List[str]
    ) -> Iterator[Tuple[str, bool, List[Tuple[str, str]]]]:
        """(configuration, is BOM, [(group:name, version)]) for every declaration in ``content``."""
        for match in _GRADLE_DECLARATION.finditer(content):
            config = match.group("added") or match.group("config")
            if not _GRADLE_CONFIGURATION.fullmatch(config):
                continue
            ref = match.group("ref")
            if ref[0] in "\"'":
                notation = ref[1:-1]
                rich = _GRADLE_RICH_VERSION.match(content, match.end())
                if rich and notation.count(":") == 1 and "@" not in notation:
                    notation += ":" + rich.group(1)  # ("g:a") { version { strictly("v") } }
                coordinates = self._literal(notation, variables, unresolved)
            elif ref.partition(".")[0] in catalogs or ref.startswith("libs."):
                coordinates = self._catalog_entries(ref, catalogs, unresolved)
            elif ref.startswith("projects.") or _GRADLE_CALL.match(content, match.end()):
                continue  # a project accessor or a method call (rootProject.files(...)), not a module
            else:
                coordinates = self._symbol_entries(ref, variables, unresolved)
            yield config, match.group("platform") is not None, coordinates
        for match in _GRADLE_MAP_DECLARATION.finditer(content):
            args = {key: value for key, value in _GRADLE_MAP_ARG.findall(match.group("args"))}
            if not _GRADLE_CONFIGURATION.fullmatch(match.group("config")) or not {"group", "name"} <= args.keys():
                continue  # exclude group: ..., module: ...; a flatDir name: ..., ext: ...
            # An unquoted value is a variable: hand it to the literal as "${variable}".
            parts = [v[1:-1] if v[0] in "\"'" else f"${{{v}}}" for v in (args["group"], args["name"])]
            if "version" in args:
                version = args["version"]
                parts.append(version[1:-1] if version[0] in "\"'" else f"${{{version}}}")
            coordinates = self._literal(":".join(parts), variables, unresolved)
            if not coordinates:
                unresolved.append(" ".join(match.group("args").split()))
            yield match.group("config"), False, coordinates

    @classmethod
    def _symbol_entries(cls, ref: str, variables: Dict[str, str], unresolved: List[str]) -> List[Tuple[str, str]]:
        """``deps.okhttp`` (root ``ext`` map) / ``Deps.okhttp`` (buildSrc constant) -> its coordinate."""
        value = variables.get(_GRADLE_PROPERTY_PREFIX.sub("", ref))
        entries = cls._literal(value, variables, unresolved) if value else []
        if not entries:
            unresolved.append(ref)
        return entries

    @staticmethod
    def _literal(notation: str, variables: Dict[str, str], unresolved: List[str]) -> List[Tuple[str, str]]:
        """``group:name[:version[:classifier]][@ext]`` -> [(group:name, version)]; [] if not a coordinate."""
        parts = notation.split("@")[0].split(":")
        if len(parts) < 2 or not all(_GRADLE_COORDINATE.fullmatch(p) for p in parts[:2]):
            return []
        name = f"{parts[0]}:{parts[1]}"
        raw_version = parts[2] if len(parts) > 2 else ""

        def value_of(m: "re.Match[str]") -> str:
            ref = m.group(1) or m.group(2)
            key = _GRADLE_PROPERTY_PREFIX.sub("", ref)
            return variables.get(key, variables.get(ref.split(".")[-1], m.group(0)))

        version = _GRADLE_INTERPOLATION.sub(value_of, raw_version)
        if "$" in version:
            # An unresolved "$var" is not a version: keep the module, leave the version unknown.
            unresolved.append(f"version {raw_version} of {name}")
            version = ""
        return [(name, version)]

    @staticmethod
    def _catalog_entries(ref: str, catalogs: Dict[str, GradleCatalog], unresolved: List[str]) -> List[Tuple[str, str]]:
        """Resolve ``libs.a.b`` / ``libs.bundles.x`` / ``libs.findLibrary("a-b")`` to catalog modules."""
        catalog_name, _, path = ref.partition(".")
        found = re.fullmatch(r'find(Library|Bundle)\(\s*"([^"]+)"\s*\)', path)
        if found:
            is_bundle, key = found.group(1) == "Bundle", _catalog_key(found.group(2))
        else:
            segments = [s for s in path.split(".") if s not in ("get", "asProvider")]
            if segments[:1] in (["plugins"], ["versions"]):
                return []  # a plugin or version alias, not a library
            is_bundle = segments[:1] == ["bundles"]
            key = ".".join(segments[1:] if is_bundle else segments).lower()
        catalog = catalogs.get(catalog_name)
        if catalog is None:
            unresolved.append(f"{ref} (no gradle/{catalog_name}.versions.toml found)")
            return []
        keys = catalog.bundles.get(key, []) if is_bundle else [key]
        entries = [catalog.libraries[k] for k in keys if k in catalog.libraries]
        if not entries:
            unresolved.append(ref)
        return entries


class CocoaPodsDependencyParser:
    """
    CocoaPods Dependency Parser

    Parses Podfile and Podfile.lock
    """

    # Known CocoaPods vulnerabilities (simplified). CocoaPods deps were parsed
    # but never vulnerability-checked before; this table gives them coverage.
    KNOWN_VULNERABILITIES = {
        "libwebp": [
            ("< 1.3.2", "CVE-2023-4863", VulnerabilitySeverity.CRITICAL, "Heap buffer overflow in WebP (0-click RCE)"),
        ],
    }

    def parse_podfile_lock(self, podfile_lock_path: Path) -> List[Dependency]:
        """Parse Podfile.lock"""
        dependencies: List[Dependency] = []

        try:
            content = podfile_lock_path.read_text(encoding="utf-8")

            # Parse PODS section
            in_pods_section = False
            for line in content.splitlines():
                if line.strip() == "PODS:":
                    in_pods_section = True
                    continue
                elif line.strip().endswith(":") and not line.startswith(" "):
                    in_pods_section = False
                    continue

                if in_pods_section and line.startswith("  - "):
                    # Parse "  - PodName (version)"
                    match = re.match(r"\s+-\s+([^\s(]+)\s*\(([^)]+)\)", line)
                    if match:
                        dependencies.append(
                            Dependency(
                                name=match.group(1),
                                version=match.group(2),
                                dep_type=DependencyType.COCOAPODS,
                            )
                        )

        except OSError as e:
            logger.debug("supply-chain: could not read %s: %s", podfile_lock_path, e)

        return dependencies

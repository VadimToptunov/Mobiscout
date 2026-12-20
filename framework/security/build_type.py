"""Whether an Android build is a debug build, for the ``android:debuggable`` checks.

The Android Gradle Plugin sets ``android:debuggable="true"`` on every debug build and signs it
with the SDK's debug keystore (``CN=Android Debug``). So a debuggable debug build is expected,
not a vulnerability; what matters is that the release build is not debuggable. The checks
use this module to tell the two apart instead of calling every debug APK "debuggable in
production".
"""

import re
import struct
import zipfile
from pathlib import Path
from typing import Optional

# The subject of the SDK debug keystore's certificate (CN=Android Debug,O=Android,C=US). DER
# stores the name as plain ASCII, so it shows up as these bytes in the signature.
_DEBUG_CERT_SUBJECT = b"Android Debug"
# v1 (JAR) signature blocks; v2/v3 certificates live in the APK Signing Block instead.
_V1_SIGNATURE = re.compile(r"^META-INF/[^/]+\.(?:RSA|DSA|EC)$", re.IGNORECASE)
_SIGNING_BLOCK_MAGIC = b"APK Sig Block 42"
_EOCD = b"PK\x05\x06"
_PACKAGE = re.compile(r'\bpackage="([^"]+)"')
# A debug source set or variant directory: src/debug, build/.../debug, demoDebug, app-debug.
_DEBUG_DIR = re.compile(r"^(?:debug|[a-z]\w*Debug|.+[-_]debug)$")

# What the debuggable checks say about an expected debuggable debug build.
DEBUG_BUILD_TITLE = "Debuggable: debug build (expected)"
DEBUG_BUILD_ADVICE = "Make sure the release build is not debuggable (do not set android:debuggable in the manifest)"


def _signing_block(apk: Path) -> bytes:
    """The APK Signing Block (v2/v3 signatures), or b"" when the APK has none. It sits just before
    the central directory, whose offset the end-of-central-directory record gives."""
    with open(apk, "rb") as f:
        length = f.seek(0, 2)
        f.seek(max(0, length - 65557))  # the EOCD record plus the longest possible comment
        tail = f.read()
        eocd = tail.rfind(_EOCD)
        if eocd < 0 or eocd + 20 > len(tail):
            return b""
        (central_directory,) = struct.unpack_from("<I", tail, eocd + 16)
        if central_directory < 24 or central_directory > length:
            return b""
        f.seek(central_directory - 24)
        footer = f.read(24)
        if footer[8:] != _SIGNING_BLOCK_MAGIC:
            return b""
        (size,) = struct.unpack_from("<Q", footer)
        start = central_directory - size - 8
        if size > length or start < 0:
            return b""
        f.seek(start)
        return f.read(central_directory - start)


def apk_debug_signed(apk: Path) -> Optional[bool]:
    """True when ``apk`` is signed with the SDK debug certificate, False when it is signed with
    another (release) certificate, None when no signature could be read."""
    try:
        signatures = [_signing_block(apk)]
        with zipfile.ZipFile(apk) as zf:
            signatures += [zf.read(name) for name in zf.namelist() if _V1_SIGNATURE.match(name)]
    except (OSError, zipfile.BadZipFile, struct.error):
        return None
    signatures = [s for s in signatures if s]
    if not signatures:
        return None
    return any(_DEBUG_CERT_SUBJECT in s for s in signatures)


def _variant_folders(path: Path, root: Optional[Path]) -> "tuple[str, ...]":
    """The folders of ``path`` that can name its build variant: only those below the scan ``root``
    (the folders above it are not the project's), and in a source set only its name, so the
    ``src/main`` shared by every variant is never a debug one."""
    try:
        folders = path.relative_to(root).parts[:-1] if root is not None else path.parts[:-1]
    except ValueError:
        folders = path.parts[:-1]
    if "src" in folders:
        source_set = len(folders) - folders[::-1].index("src")
        return folders[source_set : source_set + 1]
    return folders


def manifest_debug_reason(manifest: str, path: Optional[Path] = None, root: Optional[Path] = None) -> Optional[str]:
    """Why a manifest belongs to a debug build — its package ends in ``.debug`` (the usual
    ``applicationIdSuffix``), or it sits in a debug source set / variant directory below the scan
    ``root`` — else None."""
    package = _PACKAGE.search(manifest)
    if package and (package.group(1).endswith(".debug") or ".debug." in package.group(1)):
        return f"its package {package.group(1)} is a debug application id"
    for part in _variant_folders(path, root) if path else ():
        if _DEBUG_DIR.match(part):
            return f"it is in the debug source set or variant directory '{part}'"
    return None


def apk_debug_reason(apk: Path, manifest: str) -> Optional[str]:
    """Why ``apk`` is a debug build (signed with the debug certificate, or its manifest says so),
    or None. An APK signed with a release certificate is never a debug build."""
    signed = apk_debug_signed(apk)
    if signed:
        return "it is signed with the Android debug certificate (CN=Android Debug)"
    if signed is False:
        return None
    return manifest_debug_reason(manifest)

"""Shared Install SOP v1 values and state paths."""

from __future__ import annotations

import importlib.metadata
import os
import re
from pathlib import Path
from typing import NamedTuple, Optional, Tuple

INSTALL_EXIT_OK = 0
INSTALL_EXIT_PREFLIGHT = 10
INSTALL_EXIT_ACQUIRE = 20
INSTALL_EXIT_INSTALL = 30
INSTALL_EXIT_VERIFY = 40
INSTALL_EXIT_REQUIRES_RESTART = 50
MIN_CORE_VERSION = "0.22.2"
MAX_CORE_VERSION_EXCLUSIVE = "0.23.0"
CORE_SPECIFIER = ">=0.22.2,<0.23.0"
# First release with authenticated session-free broker identity and canonical
# process-start tokens. Older SDK/CLI combinations cannot pass live verification.
ADOBEPY_MIN_VERSION = "0.12.0"
# `ADOBEPY_SPECIFIER` names the pinned official CLI release bundle that the checksum
# table authenticates. The installed SDK is held to `ADOBEPY_FLOOR_SPECIFIER` instead,
# so a newer wheel does not invalidate an official CLI the operator already installed.
ADOBEPY_SPECIFIER = f"=={ADOBEPY_MIN_VERSION}"
ADOBEPY_FLOOR_SPECIFIER = f">={ADOBEPY_MIN_VERSION}"
MIN_PYTHON_VERSION = (3, 8)
# Provenance value for the wheel-only bridge installer. The PyPI `adobepy` wheel ships the
# `adobe` import package and no standalone executable, so this surface has no binary to
# checksum; it is proven by resolving `adobe.__main__` in the selected interpreter.
ADOBEPY_MODULE_PROVENANCE = "python_module_entry_point"
ADOBEPY_MODULE = "adobe"
ADOBEPY_MODULE_ENTRY_POINT = "adobe.__main__"
INSTALL_SOP_SCHEMA_ID = "https://dcc-mcp.github.io/schemas/adapter-install-sop-v1.schema.json"
# Opt-in relaxation of host provenance. See install_discovery.attest_photoshop_executable: a
# repackaged host whose signature hash no longer matches cannot be distinguished from a forged
# signature blob, so the mismatch stays fatal unless an operator accepts the risk explicitly.
ALLOW_UNVERIFIED_HOST_ENV = "DCC_MCP_PHOTOSHOP_ALLOW_UNVERIFIED_HOST"
# Extra host search roots for package-managed or portable Photoshop layouts.
HOST_ROOTS_ENV = "DCC_MCP_PHOTOSHOP_HOST_ROOTS"
_MAX_VERSION_LENGTH = 39
_MAX_SCHEMA_SIZE = 16_777_216
_SHA256_HEX_LENGTH = 64
_FINAL_RELEASE_VERSION = re.compile(
    r"(0|[1-9][0-9]{0,8})(?:\.(0|[1-9][0-9]{0,8}))?"
    r"(?:\.(0|[1-9][0-9]{0,8}))?(?:\.(0|[1-9][0-9]{0,8}))?"
)


def package_version(distribution: str, default: str = "unknown") -> str:
    """Return an installed distribution version without raising when absent."""
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return default


def version_tuple(value: str) -> tuple[int, ...]:
    """Return bounded numeric components for a final-release version."""
    if not isinstance(value, str) or not value or len(value) > _MAX_VERSION_LENGTH:
        return ()
    match = _FINAL_RELEASE_VERSION.fullmatch(value)
    if match is None:
        return ()
    return tuple(int(part) for part in match.groups() if part is not None)


def satisfies_core_specifier(value: str) -> bool:
    """Return whether a final Core version satisfies the adapter's bounds."""
    parsed = version_tuple(value)
    if not parsed:
        return False
    normalized = parsed + (0,) * (3 - len(parsed))
    minimum = version_tuple(MIN_CORE_VERSION) + (0,) * (3 - len(version_tuple(MIN_CORE_VERSION)))
    maximum = version_tuple(MAX_CORE_VERSION_EXCLUSIVE) + (0,) * (3 - len(version_tuple(MAX_CORE_VERSION_EXCLUSIVE)))
    return minimum <= normalized < maximum


def _padded_version_tuple(value: str, width: int = 3) -> tuple[int, ...]:
    """Return a comparable numeric tuple, or ``()`` when the value is not a final release."""
    parsed = version_tuple(value)
    if not parsed:
        return ()
    return parsed + (0,) * (width - len(parsed))


def satisfies_adobepy_specifier(value: str) -> bool:
    """Return whether a final adobepy SDK version matches the pinned runtime."""
    return _padded_version_tuple(value) == _padded_version_tuple(ADOBEPY_MIN_VERSION)


def satisfies_adobepy_floor(value: str) -> bool:
    """Return whether a final adobepy SDK version is the pinned runtime or newer.

    The wheel-only ``python -m adobe`` surface ships no platform bundle, so it has no
    checksum table to key on and only needs a release new enough to carry the entry
    point. The CLI surface still pins exactly: ``_ADOBEPY_CLI_RELEASES`` holds a row
    for the pinned version alone, so any other SDK version resolves no identity and
    is rejected by the existing acquire check.
    """
    parsed = _padded_version_tuple(value)
    return bool(parsed) and parsed >= _padded_version_tuple(ADOBEPY_MIN_VERSION)


class CoreSchemaAnchor(NamedTuple):
    """Measured byte identity of one published revision of the Core Install SOP schema."""

    size: int
    sha256: str


# Core republishes `adapter-install-sop-v1.schema.json` under the same `-v1` revision id, so
# its byte identity is a function of the Core release rather than a constant of the contract.
# Key each measured revision by the first Core release that shipped it and append new rows;
# editing an existing row would silently re-pin a digest that was already published.
CORE_SCHEMA_ANCHORS: Tuple[Tuple[Tuple[int, int, int], CoreSchemaAnchor], ...] = (
    ((0, 20, 14), CoreSchemaAnchor(4_261, "3ca25788439917b4d4c0617230a762f9797756b5b54f45c8c4149f975b90f904")),
    ((0, 20, 30), CoreSchemaAnchor(4_899, "2b3a8a101384a5163c7569c4a2b0de6586c672c5ee291735f94334a33b7d37a0")),
    # Core 0.22.2 republishes the same v1 schema bytes measured at 0.20.30. Record the
    # floor explicitly so the supported range starts at a measured, pinned revision.
    ((0, 22, 2), CoreSchemaAnchor(4_899, "2b3a8a101384a5163c7569c4a2b0de6586c672c5ee291735f94334a33b7d37a0")),
)

# Highest Core release whose schema bytes were measured into CORE_SCHEMA_ANCHORS. A newer Core
# release verifies without a pinned digest instead of failing, so a Core release can never
# strand an installed adapter; add its row here (and bump this floor) once it is measured.
CORE_SCHEMA_ANCHOR_MEASURED_THROUGH = "0.22.2"


def core_schema_anchor(core_version: str) -> Optional[CoreSchemaAnchor]:
    """Return the measured Core Install SOP schema identity for a Core version.

    Callers must apply `satisfies_core_specifier` first. Returns `None` for versions this
    adapter has not measured yet, which is the forward-compatible path for new Core releases.
    """
    parsed = version_tuple(core_version)
    if not parsed:
        return None
    normalized = parsed + (0,) * (3 - len(parsed))
    if normalized > version_tuple(CORE_SCHEMA_ANCHOR_MEASURED_THROUGH):
        return None
    anchor: Optional[CoreSchemaAnchor] = None
    for floor, candidate in CORE_SCHEMA_ANCHORS:
        if normalized >= floor:
            anchor = candidate
    return anchor


def core_schema_identity_is_bounded(identity: object) -> bool:
    """Return whether a reported Core schema size/sha256 pair is safe to compare."""
    if not isinstance(identity, dict):
        return False
    size = identity.get("size")
    digest = identity.get("sha256")
    if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= _MAX_SCHEMA_SIZE:
        return False
    return isinstance(digest, str) and len(digest) == _SHA256_HEX_LENGTH


def truthy_env(name: str) -> bool:
    """Return whether an environment opt-in is set to an affirmative value."""
    return os.environ.get(name, "").strip().casefold() in {"1", "true", "yes", "on"}


def state_dir() -> Path:
    """Return the adapter-owned lifecycle state directory."""
    configured = os.environ.get("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".dcc-mcp" / "photoshop"

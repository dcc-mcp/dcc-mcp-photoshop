"""Verify-to-usable checks for the installed Photoshop bridge."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Mapping

from dcc_mcp_photoshop.install_contract import (
    ADOBEPY_SPECIFIER,
    CORE_SCHEMA_ANCHOR_MEASURED_THROUGH,
    CORE_SPECIFIER,
    INSTALL_SOP_SCHEMA_ID,
    core_schema_anchor,
    core_schema_identity_is_bounded,
    satisfies_adobepy_floor,
    satisfies_core_specifier,
    version_tuple,
)
from dcc_mcp_photoshop.runtime_probe import probe_broker, probe_photoshop


def _venv_safe_python_path(value: str | Path) -> Path:
    """Return an absolute interpreter path that matches filesystem resolution.

    ``Path.resolve()`` follows the ``python`` symlink inside a virtual
    environment (created by ``uv venv`` or a standard POSIX venv) to the base
    interpreter and drops access to that venv's site-packages. Instead, resolve
    only the parent directory so a ``..`` after a symlinked directory selects
    the same interpreter the OS would execute, and keep the final ``python``
    component lexical so the venv link is preserved.
    """
    absolute = Path(os.path.expanduser(str(value)))
    parent = Path(os.path.realpath(str(absolute.parent)))
    return parent / absolute.name


Probe = Callable[[str, float], Dict[str, Any]]
PythonProbe = Callable[[str, float], Dict[str, Any]]
ProcessProbe = Callable[[int], Dict[str, Any]]


_WINDOWS_DEVICE_PREFIX = "\\\\?\\"
_WINDOWS_UNC_DEVICE_PREFIX = "\\\\?\\UNC\\"


def _canonical_device_path(value: str) -> str:
    """Rewrite a Win32 device-namespace path into its ordinary spelling.

    A runtime can report its executable with the extended-length device prefix
    while an install receipt stores the ordinary drive-absolute spelling.
    ``pathlib`` resolves the prefixed form to a drive-relative path on Windows,
    so the two spellings never compare equal even though they name the same
    file. Only the prefix is rewritten; the remaining path and every identity
    check that consumes it are unchanged.
    """
    if value.startswith(_WINDOWS_UNC_DEVICE_PREFIX):
        return "\\\\" + value[len(_WINDOWS_UNC_DEVICE_PREFIX) :]
    if value.startswith(_WINDOWS_DEVICE_PREFIX):
        remainder = value[len(_WINDOWS_DEVICE_PREFIX) :]
        if len(remainder) >= 3 and remainder[0].isalpha() and remainder[1] == ":" and remainder[2] in "\\/":
            return remainder
    return value


def _same_path(left: Any, right: Any) -> bool:
    try:
        left_text = os.fspath(left)
        right_text = os.fspath(right)
    except TypeError:
        return False
    if not _bounded_text(left_text, 4_096) or not _bounded_text(right_text, 4_096):
        return False
    try:
        left_resolved = Path(_canonical_device_path(left_text)).resolve()
        right_resolved = Path(_canonical_device_path(right_text)).resolve()
        return os.path.normcase(str(left_resolved)) == os.path.normcase(str(right_resolved))
    except (OSError, TypeError, ValueError):
        return False


def _bounded_text(value: Any, maximum: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and value == value.strip()
        and not any(ord(character) < 32 for character in value)
    )


def _process_executable_path(pid: int) -> Path | None:
    if pid <= 0:
        return None
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            buffer = ctypes.create_unicode_buffer(32_768)
            length = wintypes.DWORD(len(buffer))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
                return None
            return Path(buffer.value).resolve()
        finally:
            kernel32.CloseHandle(handle)
    if sys.platform == "darwin":
        import ctypes  # noqa: PLC0415

        buffer = ctypes.create_string_buffer(4096)
        try:
            libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
            length = int(libproc.proc_pidpath(int(pid), buffer, len(buffer)))
        except (OSError, AttributeError):
            return None
        return Path(buffer.value.decode("utf-8")).resolve() if length > 0 else None
    try:
        return Path(f"/proc/{pid}/exe").resolve(strict=True)
    except OSError:
        return None


def _process_start_identity(pid: int) -> str | None:
    if pid <= 0:
        return None
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            if not kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                return None
            value = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
            return f"windows-filetime:{value}"
        finally:
            kernel32.CloseHandle(handle)
    if sys.platform == "darwin":
        import ctypes  # noqa: PLC0415

        # Mirror the broker's canonical macOS start token (ADR 0002): read
        # pbi_start_tvsec/pbi_start_tvusec from proc_pidinfo(PROC_PIDTBSDINFO)
        # and format as macos:{seconds}:{microseconds:06}. This is byte-identical
        # to what the broker reports for its own process, so a PID can be matched
        # across the broker/adapter boundary. The struct layout follows XNU
        # <sys/proc_info.h>: 12 uint32 fields, pbi_comm[MAXCOMLEN=16],
        # pbi_name[2*MAXCOMLEN=32], five uint32, one int32, two uint64.
        class ProcBsdInfo(ctypes.Structure):
            _fields_ = [
                ("flags", ctypes.c_uint32),
                ("status", ctypes.c_uint32),
                ("xstatus", ctypes.c_uint32),
                ("pid", ctypes.c_uint32),
                ("ppid", ctypes.c_uint32),
                ("uid", ctypes.c_uint32),
                ("gid", ctypes.c_uint32),
                ("ruid", ctypes.c_uint32),
                ("rgid", ctypes.c_uint32),
                ("svuid", ctypes.c_uint32),
                ("svgid", ctypes.c_uint32),
                ("reserved", ctypes.c_uint32),
                ("command", ctypes.c_char * 16),
                ("name", ctypes.c_char * 32),
                ("nfiles", ctypes.c_uint32),
                ("pgid", ctypes.c_uint32),
                ("pjobc", ctypes.c_uint32),
                ("controlling_tty", ctypes.c_uint32),
                ("foreground_pgid", ctypes.c_uint32),
                ("nice", ctypes.c_int32),
                ("start_seconds", ctypes.c_uint64),
                ("start_microseconds", ctypes.c_uint64),
            ]

        try:
            libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        except OSError:
            return None
        libproc.proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        libproc.proc_pidinfo.restype = ctypes.c_int
        info = ProcBsdInfo()
        size = ctypes.sizeof(info)
        read = libproc.proc_pidinfo(int(pid), 3, 0, ctypes.byref(info), size)
        if read != size or info.start_seconds == 0:
            return None
        return f"macos:{info.start_seconds}:{info.start_microseconds:06}"
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        closing = stat.rfind(") ")
        start_ticks = stat[closing + 2 :].split()[19]
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except (IndexError, OSError, ValueError):
        return None
    return f"linux:{boot_id}:{start_ticks}"


def observe_process_identity(pid: int) -> dict[str, Any]:
    """Resolve a PID independently of broker-controlled metadata."""
    path = _process_executable_path(pid)
    start_identity = _process_start_identity(pid)
    if path is None or start_identity is None:
        return {"ok": False}
    try:
        size = path.stat().st_size
        if size <= 0 or size > 2_147_483_647:
            return {"ok": False}
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return {"ok": False}
    return {
        "ok": True,
        "executable": str(path),
        "process_start_identity": start_identity,
        "bytes": size,
        "sha256": digest.hexdigest(),
    }


def _binary_observation_matches(
    observation: Mapping[str, Any],
    expected_path: object,
    expected_bytes: object = None,
    expected_sha256: object = None,
) -> bool:
    if not _same_path(observation.get("executable"), expected_path):
        return False
    if expected_bytes is not None and observation.get("bytes") != expected_bytes:
        return False
    if expected_sha256 is not None and observation.get("sha256") != expected_sha256:
        return False
    return True


def _failure(stage: str, reason: str, error_type: str) -> dict[str, Any]:
    return {
        "directly_usable": False,
        "failure_stage": stage,
        "failure_reason": reason,
        "error_type": error_type,
    }


def _probe_target_import_payload(executable: str, timeout: float) -> dict[str, Any]:
    """Run the target interpreter probe and return a bounded payload/error."""
    env = os.environ.copy()
    for name in ("ADOBEPY_TOKEN", "ADOBE_TOKEN"):
        env.pop(name, None)
    code = r"""
import importlib.metadata as metadata
import importlib.resources as resources
import hashlib
import json
import pathlib
import sys
import urllib.parse
import urllib.request

import adobe.photoshop
import dcc_mcp_core
import dcc_mcp_photoshop


def describe_core_schema():
    filename = "adapter-install-sop-v1.schema.json"
    contents = resources.read_binary("dcc_mcp_core.schemas", filename)
    schema = json.loads(contents.decode("utf-8"))
    distribution = metadata.distribution("dcc-mcp-core")
    record_path = "dcc_mcp_core/schemas/" + filename
    return {
        "id": schema.get("$id"),
        "size": len(contents),
        "sha256": hashlib.sha256(contents).hexdigest(),
        "record_owned": any(
            str(item).replace("\\", "/") == record_path
            for item in tuple(distribution.files or ())
        ),
    }


def describe(distribution_name, package_name, module):
    distribution = metadata.distribution(distribution_name)
    module_path = pathlib.Path(module.__file__).resolve()
    record_paths = {
        pathlib.Path(distribution.locate_file(item)).resolve()
        for item in tuple(distribution.files or ())
    }
    record_owned = module_path in record_paths
    editable_root = None
    try:
        raw = distribution.read_text("direct_url.json")
        direct_url = json.loads(raw) if raw else None
        url = direct_url.get("url") if isinstance(direct_url, dict) else None
        editable = (
            direct_url.get("dir_info", {}).get("editable") is True
            if isinstance(direct_url, dict)
            else False
        )
        parsed = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        if editable and parsed is not None and parsed.scheme == "file" and not parsed.query and not parsed.fragment:
            editable_root = pathlib.Path(
                urllib.request.url2pathname(urllib.parse.unquote(parsed.path))
            ).resolve()
    except Exception:
        editable_root = None
    editable_owned = bool(
        editable_root
        and module_path
        in {
            editable_root / "src" / pathlib.Path(*package_name.split(".")) / "__init__.py",
            editable_root / pathlib.Path(*package_name.split(".")) / "__init__.py",
        }
    )
    return {
        "distribution": distribution_name,
        "version": distribution.version,
        "module_path": str(module_path),
        "owned": record_owned or editable_owned,
    }


print(json.dumps({
    "python_executable": sys.executable,
    "modules": {
        "adapter": describe("dcc-mcp-photoshop", "dcc_mcp_photoshop", dcc_mcp_photoshop),
        "core": describe("dcc-mcp-core", "dcc_mcp_core", dcc_mcp_core),
        "adobepy": describe("adobepy", "adobe.photoshop", adobe.photoshop),
    },
    "core_schema": describe_core_schema(),
}))
""".strip()
    try:
        result = subprocess.run(
            [executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except OSError:
        return {"__error_type": "invalid_executable"}
    except subprocess.TimeoutExpired:
        return {"__error_type": "timeout"}
    except subprocess.SubprocessError:
        return {"__error_type": "probe_failed"}
    if result.returncode != 0:
        return {"__error_type": "import_failed"}
    stdout = result.stdout or ""
    if len(stdout.encode("utf-8", errors="replace")) > 262_144:
        return {"__error_type": "unbounded_output"}
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, UnicodeError):
        return {"__error_type": "invalid_json"}
    if not isinstance(payload, dict) or not isinstance(payload.get("modules"), dict):
        return {"__error_type": "invalid_payload"}
    return payload


# Budget for spawning the target interpreter and importing adobe, dcc-mcp-core and this
# adapter. Cold start measured ~1.6s on a warm desktop; a 10s budget timed out
# intermittently on loaded multi-lane CI runners and made preflight report a spurious
# "imports are not owned by their selected distributions" failure.
TARGET_IMPORT_PROBE_TIMEOUT = 60.0


def probe_target_import(executable: str, timeout: float) -> dict[str, Any]:
    """Prove target imports belong to their selected distributions and bounds."""
    payload = _probe_target_import_payload(executable, timeout)
    if "__error_type" in payload:
        return {"ok": False, "error_type": payload["__error_type"]}
    if not isinstance(payload, dict) or not isinstance(payload.get("modules"), dict):
        return {"ok": False, "error_type": "invalid_payload"}
    core_schema = payload.get("core_schema")
    if (
        not isinstance(core_schema, dict)
        or core_schema.get("id") != INSTALL_SOP_SCHEMA_ID
        or core_schema.get("record_owned") is not True
        or not core_schema_identity_is_bounded(core_schema)
    ):
        return {"ok": False, "error_type": "core_schema_mismatch"}
    try:
        reported_python = _venv_safe_python_path(payload["python_executable"])
        selected_python = _venv_safe_python_path(executable)
    except (KeyError, OSError, TypeError):
        return {"ok": False, "error_type": "invalid_payload"}
    if reported_python != selected_python:
        return {"ok": False, "error_type": "python_identity_mismatch"}
    expected = {
        "adapter": "dcc-mcp-photoshop",
        "core": "dcc-mcp-core",
        "adobepy": "adobepy",
    }
    for key, distribution in expected.items():
        module = payload["modules"].get(key)
        if not isinstance(module, dict):
            return {"ok": False, "error_type": "invalid_payload"}
        if module.get("distribution") != distribution or module.get("owned") is not True:
            return {"ok": False, "error_type": "untrusted_module_origin"}
        if not version_tuple(module.get("version")):
            return {"ok": False, "error_type": "invalid_version"}
        try:
            module_path_value = module["module_path"]
            if not _bounded_text(module_path_value, 4_096):
                raise TypeError
            module_path = Path(module_path_value)
        except (KeyError, TypeError):
            return {"ok": False, "error_type": "invalid_payload"}
        if not module_path.is_file():
            return {"ok": False, "error_type": "untrusted_module_origin"}
    core_version = payload["modules"]["core"]["version"]
    if not satisfies_core_specifier(core_version):
        return {"ok": False, "error_type": "core_version_out_of_range"}
    anchor = core_schema_anchor(core_version)
    if anchor is not None and (core_schema["size"] != anchor.size or core_schema["sha256"] != anchor.sha256):
        return {"ok": False, "error_type": "core_schema_mismatch"}
    adobepy_version = payload["modules"]["adobepy"]["version"]
    # Admit the pinned runtime or newer so the wheel-only `python -m adobe` surface is
    # reachable. The CLI surface keeps its exact pin: _ADOBEPY_CLI_RELEASES carries a row
    # for the pinned version alone, so any other SDK version resolves no CLI identity.
    if not satisfies_adobepy_floor(adobepy_version):
        return {"ok": False, "error_type": "adobepy_version_mismatch"}
    return {
        "ok": True,
        "python_executable": str(reported_python),
        "modules": payload["modules"],
        "core_schema": core_schema,
        "core_schema_anchor": {
            "status": "pinned" if anchor is not None else "unpinned",
            "core_version": core_version,
            "measured_through": CORE_SCHEMA_ANCHOR_MEASURED_THROUGH,
            "size": anchor.size if anchor is not None else None,
            "sha256": anchor.sha256 if anchor is not None else None,
        },
        "requirements": {
            "core": CORE_SPECIFIER,
            "adobepy": ADOBEPY_SPECIFIER,
        },
    }


def verify_photoshop_rpc(
    broker_url: str,
    *,
    python_executable: str,
    expected_host: Mapping[str, Any] | None = None,
    expected_bridge: Mapping[str, Any] | None = None,
    expected_bridge_root: str | Path | None = None,
    expected_python: Mapping[str, Any] | None = None,
    python_probe: PythonProbe = probe_target_import,
    broker_probe: Probe = probe_broker,
    photoshop_probe: Probe = probe_photoshop,
    process_probe: ProcessProbe = observe_process_identity,
) -> dict[str, Any]:
    """Require one receipt-bound UXP session and independently bound host PID."""
    target_import = python_probe(python_executable, TARGET_IMPORT_PROBE_TIMEOUT)
    if not target_import.get("ok"):
        return _failure(
            "target_import",
            "The selected Python cannot import trusted adapter, Core, and adobepy modules",
            str(target_import.get("error_type", "import_failed")),
        )
    modules = target_import.get("modules")
    if (
        not isinstance(modules, dict)
        or set(modules) != {"adapter", "core", "adobepy"}
        or not _same_path(target_import.get("python_executable"), python_executable)
    ):
        return _failure(
            "target_import_identity",
            "The selected Python omitted its trusted distribution identity",
            "invalid_identity",
        )
    if expected_python is not None:
        expected_modules = expected_python.get("modules")
        if not isinstance(expected_modules, dict) or modules != expected_modules:
            return _failure(
                "target_import_identity",
                "Target module origins differ from the install receipt",
                "identity_mismatch",
            )

    broker = broker_probe(broker_url, 5.0)
    if not broker.get("ok"):
        return _failure(
            "broker_health",
            "The adobepy broker health probe failed",
            str(broker.get("error_type", "broker_unavailable")),
        )
    broker_identity = broker.get("identity")
    if not isinstance(broker_identity, dict):
        return _failure(
            "broker_identity",
            "The broker omitted its executable and process identity",
            "invalid_identity",
        )
    try:
        broker_pid = int(broker_identity["pid"])
    except (KeyError, TypeError, ValueError):
        return _failure(
            "broker_identity",
            "The broker omitted a bounded process id",
            "invalid_identity",
        )
    expected_broker_path = (
        expected_bridge.get("installer") if expected_bridge is not None else broker_identity.get("executable")
    )
    expected_broker_version = (
        expected_bridge.get("installer_version") if expected_bridge is not None else broker_identity.get("version")
    )
    if (
        broker_pid <= 0
        or broker_pid > 2_147_483_647
        or not version_tuple(broker_identity.get("version"))
        or broker_identity.get("version") != expected_broker_version
        or not _bounded_text(broker_identity.get("executable"), 4_096)
        or not _same_path(broker_identity.get("executable"), expected_broker_path)
        or not _bounded_text(broker_identity.get("process_start_identity"), 256)
        or not _bounded_text(broker_identity.get("instance_id"), 256)
    ):
        return _failure(
            "broker_identity",
            "The broker process differs from the selected adobepy runtime",
            "identity_mismatch",
        )
    broker_before = process_probe(broker_pid)
    broker_after = process_probe(broker_pid)
    expected_broker_bytes = expected_bridge.get("installer_bytes") if expected_bridge else None
    expected_broker_sha256 = expected_bridge.get("installer_sha256") if expected_bridge else None
    if (
        broker_before.get("ok") is not True
        or broker_after.get("ok") is not True
        or broker_before != broker_after
        or not _binary_observation_matches(
            broker_before,
            expected_broker_path,
            expected_broker_bytes,
            expected_broker_sha256,
        )
        or broker_before.get("process_start_identity") != broker_identity["process_start_identity"]
    ):
        return _failure(
            "broker_identity",
            "The adobepy broker PID/start/path identity is stale or foreign",
            "process_identity_mismatch",
        )
    target = os.environ.get("ADOBEPY_TARGET", "default")
    if not isinstance(target, str) or re.fullmatch(r"[A-Za-z0-9._-]{1,128}", target) is None:
        return _failure(
            "broker_identity",
            "The selected adobepy target is not a bounded canonical identifier",
            "invalid_configuration",
        )
    capabilities = broker.get("capabilities")
    if not isinstance(capabilities, list):
        return _failure(
            "broker_identity",
            "The broker omitted authenticated capability sessions",
            "invalid_identity",
        )
    matches = []
    for session in capabilities:
        if not isinstance(session, dict):
            continue
        capability = session.get("capabilities")
        if (
            isinstance(capability, dict)
            and session.get("target") == target
            and capability.get("host") == "photoshop"
            and capability.get("bridgeKind") == "uxp"
        ):
            matches.append(session)
    if len(matches) != 1:
        return _failure(
            "broker_identity",
            "Exactly one authenticated Photoshop UXP target must be connected",
            "ambiguous_or_missing_session",
        )
    session = matches[0]
    capability = session["capabilities"]
    bridge_version = capability.get("bridgeVersion")
    session_host_version = capability.get("hostVersion")
    connected_at = session.get("connectedAtEpochMs")
    if (
        not version_tuple(bridge_version)
        or not version_tuple(session_host_version)
        or isinstance(connected_at, bool)
        or not isinstance(connected_at, int)
        or connected_at <= 0
        or connected_at > 9_223_372_036_854_775_807
    ):
        return _failure(
            "broker_identity",
            "The Photoshop UXP session contains noncanonical identity fields",
            "invalid_identity",
        )

    expected_product_version = expected_host.get("version") if expected_host else session_host_version
    session_version_parts = version_tuple(session_host_version)
    product_version_parts = version_tuple(expected_product_version)
    versions_match = bool(
        session_version_parts
        and product_version_parts
        and session_version_parts[0] == product_version_parts[0]
        and (
            len(session_version_parts) < 2
            or len(product_version_parts) < 2
            or session_version_parts[1] == product_version_parts[1]
        )
    )
    if not versions_match:
        return _failure(
            "photoshop_identity",
            "The Photoshop runtime version differs from the authenticated Adobe product",
            "wrong_host_version",
        )

    photoshop = photoshop_probe(broker_url, 5.0)
    if not photoshop.get("ok"):
        return _failure(
            "photoshop_rpc",
            "A real typed Photoshop RPC failed",
            str(photoshop.get("error_type", "host_rpc_failed")),
        )
    identity = photoshop.get("identity")
    if not isinstance(identity, dict):
        return _failure(
            "photoshop_identity",
            "The typed Photoshop RPC omitted runtime identity attestation",
            "invalid_identity",
        )
    try:
        host_pid = int(identity["host_pid"])
    except (KeyError, TypeError, ValueError):
        return _failure(
            "photoshop_identity",
            "The typed Photoshop RPC omitted a bounded host PID",
            "invalid_identity",
        )
    string_fields = {
        "host": "photoshop",
        "bridge_kind": "uxp",
        "target": target,
        "host_version": session_host_version,
        "bridge_version": bridge_version,
        "process_start_identity": identity.get("process_start_identity"),
        "process_executable": identity.get("process_executable"),
        "instance_id": identity.get("instance_id"),
        "profile_id": identity.get("profile_id"),
        "plugin_root": identity.get("plugin_root"),
        "plugin_module_origin": identity.get("plugin_module_origin"),
        "broker_url": broker.get("broker_url"),
    }
    for key, expected in string_fields.items():
        actual = identity.get(key)
        if not _bounded_text(actual, 4_096) or (isinstance(expected, str) and actual != expected):
            return _failure(
                "photoshop_identity",
                "The typed Photoshop RPC identity does not match its broker session",
                "identity_mismatch",
            )
    if host_pid <= 0 or host_pid > 2_147_483_647:
        return _failure(
            "photoshop_identity",
            "The typed Photoshop RPC reported an invalid host PID",
            "invalid_identity",
        )
    if photoshop.get("version") != session_host_version:
        return _failure(
            "photoshop_identity",
            "The typed Photoshop version differs from its UXP session",
            "identity_mismatch",
        )
    if identity.get("connected_at_epoch_ms") != connected_at:
        return _failure(
            "photoshop_identity",
            "The typed Photoshop RPC belongs to a stale broker connection",
            "stale_session",
        )
    host_executable = expected_host.get("executable") if expected_host else identity["process_executable"]
    if not _same_path(identity["process_executable"], host_executable):
        return _failure(
            "photoshop_identity",
            "The ready Photoshop process differs from the selected executable",
            "wrong_host",
        )
    bridge_root = expected_bridge_root or identity["plugin_root"]
    if not _same_path(identity["plugin_root"], bridge_root):
        return _failure(
            "photoshop_identity",
            "The ready UXP bridge differs from the receipted installation",
            "wrong_plugin_origin",
        )
    try:
        module_origin = Path(identity["plugin_module_origin"]).resolve()
        module_origin.relative_to(Path(bridge_root).resolve())
    except (OSError, TypeError, ValueError):
        return _failure(
            "photoshop_identity",
            "The ready UXP module origin is outside the receipted installation",
            "wrong_plugin_origin",
        )
    if not module_origin.is_file():
        return _failure(
            "photoshop_identity",
            "The ready UXP module origin is missing",
            "wrong_plugin_origin",
        )
    before = process_probe(host_pid)
    after = process_probe(host_pid)
    expected_host_bytes = expected_host.get("bytes") if expected_host else None
    expected_host_sha256 = expected_host.get("sha256") if expected_host else None
    if (
        before.get("ok") is not True
        or after.get("ok") is not True
        or before != after
        or not _binary_observation_matches(
            before,
            host_executable,
            expected_host_bytes,
            expected_host_sha256,
        )
        or before.get("process_start_identity") != identity["process_start_identity"]
    ):
        return _failure(
            "photoshop_identity",
            "The Photoshop PID/start/path identity is stale or foreign",
            "process_identity_mismatch",
        )
    return {
        "directly_usable": True,
        "failure_stage": None,
        "failure_reason": None,
        "error_type": None,
    }

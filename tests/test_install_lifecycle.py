from __future__ import annotations

import hashlib
import importlib.resources
import json
import os
import platform
import shutil
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from dcc_mcp_photoshop.cli import _build_parser
from dcc_mcp_photoshop.config import PhotoshopMcpConfig
from dcc_mcp_photoshop.install_contract import (
    CORE_SCHEMA_ANCHOR_MEASURED_THROUGH,
    CORE_SCHEMA_ANCHORS,
    INSTALL_SOP_SCHEMA_ID,
    MIN_CORE_VERSION,
    core_schema_anchor,
    satisfies_adobepy_floor,
    satisfies_adobepy_specifier,
    version_tuple,
)
from dcc_mcp_photoshop.install_io import commit_bridge
from dcc_mcp_photoshop.install_lifecycle import run_install_lifecycle
from dcc_mcp_photoshop.install_verification import (
    _venv_safe_python_path,
    probe_target_import,
    verify_photoshop_rpc,
)
from dcc_mcp_photoshop.server import StartupState


def _lexical_python_executable() -> str:
    """Return the interpreter path the way the installer normalizes it.

    Fixtures that feed or assert against the installer must use the same helper
    as production so a venv symlink keeps its site-packages and a ``..`` after
    a symlinked directory resolves like the OS. ``Path.resolve()`` follows the
    link to the base interpreter and canonicalizes case on Windows.
    """
    return str(_venv_safe_python_path(sys.executable))


def _canonical_install_validator() -> Draft202012Validator:
    schema_text = importlib.resources.read_text(
        "dcc_mcp_photoshop.schemas",
        "adapter-install-sop-v1.schema.json",
        encoding="utf-8",
    )
    schema = json.loads(schema_text)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def test_packaged_install_schema_is_a_measured_core_contract_revision() -> None:
    contents = importlib.resources.read_binary(
        "dcc_mcp_photoshop.schemas",
        "adapter-install-sop-v1.schema.json",
    )
    schema = json.loads(contents.decode("utf-8"))
    Draft202012Validator.check_schema(schema)
    measured_revisions = {anchor.sha256 for _, anchor in CORE_SCHEMA_ANCHORS}

    assert b"\r\n" not in contents
    assert schema["$id"] == INSTALL_SOP_SCHEMA_ID
    assert hashlib.sha256(contents).hexdigest() in measured_revisions


def test_core_schema_anchor_is_keyed_by_the_core_release() -> None:
    initial = core_schema_anchor("0.20.14")
    refreshed = core_schema_anchor("0.20.30")
    floor = core_schema_anchor(MIN_CORE_VERSION)

    assert initial is not None and refreshed is not None and floor is not None
    assert initial.sha256 != refreshed.sha256
    assert core_schema_anchor("0.20.29") == initial
    assert core_schema_anchor("0.20.33") == refreshed
    assert core_schema_anchor("0.22.1") == refreshed
    assert core_schema_anchor(CORE_SCHEMA_ANCHOR_MEASURED_THROUGH) == floor
    assert core_schema_anchor("0.22.3") is None
    assert core_schema_anchor("0.22.2rc1") is None


def test_core_schema_anchor_requires_a_measurable_core_version() -> None:
    assert core_schema_anchor("") is None
    assert core_schema_anchor("not-a-version") is None


def _bound_runtime_probes(host: Path, state_dir: Path):
    connected_at = 1_777_000_000_000
    host_start_identity = "test-host-start:12345"
    broker_start_identity = "test-broker-start:67890"
    broker_executable = Path(os.environ["ADOBEPY_CLI"]).resolve()
    broker_contents = broker_executable.read_bytes()
    host_contents = host.read_bytes()

    def broker_probe(*_):
        return {
            "ok": True,
            "sessions": 1,
            "broker_url": "http://127.0.0.1:47391",
            "identity": {
                "pid": 2424,
                "process_start_identity": broker_start_identity,
                "executable": str(broker_executable),
                "version": "0.12.0",
                "instance_id": "adobepy-test-instance",
            },
            "capabilities": [
                {
                    "target": "default",
                    "connectedAtEpochMs": connected_at,
                    "capabilities": {
                        "host": "photoshop",
                        "bridgeKind": "uxp",
                        "bridgeVersion": "0.12.0",
                        "hostVersion": "26.0",
                    },
                }
            ],
        }

    def photoshop_probe(*_):
        bridge_root = state_dir / "bridge"
        return {
            "ok": True,
            "version": "26.0",
            "identity": {
                "host": "photoshop",
                "bridge_kind": "uxp",
                "target": "default",
                "host_version": "26.0",
                "bridge_version": "0.12.0",
                "host_pid": 4242,
                "process_start_identity": host_start_identity,
                "process_executable": str(host.resolve()),
                "instance_id": "photoshop-test-instance",
                "profile_id": "photoshop-test-profile",
                "plugin_root": str(bridge_root.resolve()),
                "plugin_module_origin": str((bridge_root / "manifest.json").resolve()),
                "broker_url": "http://127.0.0.1:47391",
                "connected_at_epoch_ms": connected_at,
            },
        }

    def process_probe(_pid):
        if _pid == 2424:
            return {
                "ok": True,
                "executable": str(broker_executable),
                "process_start_identity": broker_start_identity,
                "bytes": len(broker_contents),
                "sha256": hashlib.sha256(broker_contents).hexdigest(),
            }
        return {
            "ok": True,
            "executable": str(host.resolve()),
            "process_start_identity": host_start_identity,
            "bytes": len(host_contents),
            "sha256": hashlib.sha256(host_contents).hexdigest(),
        }

    return broker_probe, photoshop_probe, process_probe


def _fake_adobepy_cli(root: Path, version: str = "0.12.0") -> Path:
    bundle = root / f"adobepy-{version}-windows-x64"
    executable = bundle / "bin" / ("adobepy.exe" if os.name == "nt" else "adobepy")
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(b"test-adobepy-runtime")
    (bundle / "package-manifest.json").write_text(
        json.dumps(
            {
                "name": "adobepy",
                "version": version,
                "runtime": "windows-x64" if os.name == "nt" else "test-runtime",
                "includes": ["bin/adobepy.exe" if os.name == "nt" else "bin/adobepy"],
            }
        ),
        encoding="utf-8",
    )
    return executable


@pytest.fixture(autouse=True)
def _trusted_install_artifact_test_doubles(monkeypatch, request) -> None:
    """Keep lifecycle tests host-free while production provenance stays fail-closed."""
    from dcc_mcp_photoshop import install_planning

    def fake_host_attestation(path: Path, *, allow_unverified: bool = False):
        try:
            resolved = path.resolve(strict=True)
        except OSError:
            return None
        valid_name = resolved.name.casefold() == "photoshop.exe" or bool(
            __import__("re").fullmatch(r"Adobe Photoshop 20[0-9]{2}", resolved.name, __import__("re").IGNORECASE)
        )
        if not resolved.is_file() or resolved.is_symlink() or not valid_name:
            return None
        return {
            "executable": str(resolved),
            "version": "26.0",
            "product": "Adobe Photoshop",
            "publisher": "Adobe Inc.",
            "signature": "test_double",
            "bytes": resolved.stat().st_size,
            "sha256": hashlib.sha256(resolved.read_bytes()).hexdigest(),
        }

    monkeypatch.setattr(install_planning, "attest_photoshop_executable", fake_host_attestation)
    if request.node.name in {
        "test_self_authored_adobepy_manifest_cannot_authenticate_arbitrary_cli",
        "test_declared_adobepy_floor_cli_matches_the_official_checksum_release",
    }:
        return

    def fake_cli_attestation(path: Path | None) -> dict | None:
        # Test double for the checksum table: it stands in for a verified official
        # release and, like production, never consults the installed SDK version.
        if path is None:
            return None
        try:
            resolved = path.resolve(strict=True)
            manifest = resolved.parent.parent / "package-manifest.json"
            executable_bytes = resolved.read_bytes()
            manifest_bytes = manifest.read_bytes()
        except OSError:
            return None
        if resolved.name.casefold() not in {"adobepy", "adobepy.exe"} or resolved.parent.name != "bin":
            return None
        return {
            "executable": str(resolved),
            "version": "0.12.0",
            "runtime": "test-runtime",
            "bytes": len(executable_bytes),
            "sha256": hashlib.sha256(executable_bytes).hexdigest(),
            "manifest_path": str(manifest.resolve()),
            "manifest_bytes": len(manifest_bytes),
            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "release_asset": "test-only-adobepy.zip",
            "release_asset_sha256": "0" * 64,
            "release_url": "https://github.com/dcc-mcp/adobepy/releases/tag/adobepy-v0.12.0",
            "provenance": "official_checksum_release",
        }

    monkeypatch.setattr(install_planning, "_adobepy_cli_identity", fake_cli_attestation)


def _bridge_stage_receipt(command: list[str]) -> str:
    destination_path = Path(command[command.index("--dest") + 1]).resolve()
    config_path = destination_path / "adobepy.config.js"
    if not config_path.exists():
        config_path.write_text("test-config", encoding="utf-8")
    destination = str(destination_path)
    return json.dumps(
        {
            "success": True,
            "host": "photoshop",
            "kind": "uxp",
            "destination": destination,
            "config": str(config_path),
            "token_configured": True,
        }
    )


def test_public_cli_exposes_a_secret_safe_cross_platform_install_plan(tmp_path: Path) -> None:
    host = tmp_path / "Adobe Photoshop 2024" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2024")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    secret = "never-serialize-this-token"
    env = os.environ.copy()
    env.update(
        {
            "ADOBEPY_CLI": str(adobepy_cli),
            "ADOBEPY_TOKEN": secret,
            "DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR": str(state_dir),
        }
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "dcc_mcp_photoshop",
            "install",
            "--json",
            "--dry-run",
            "--dcc-path",
            str(host),
            "--python",
            sys.executable,
        ],
        cwd=Path(__file__).parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 10, result.stderr
    report = json.loads(result.stdout)
    _canonical_install_validator().validate(report)
    assert report["schema_version"] == 1
    assert report["dcc_type"] == "photoshop"
    assert report["verb"] == "install"
    assert report["mode"] == "plan"
    assert report["exit_code"] == 10
    assert report["verify"]["failure_stage"] == "preflight"
    assert "product provenance" in report["verify"]["failure_reason"]
    assert report["plan"]["python"]["executable"] == _lexical_python_executable()
    assert secret not in result.stdout
    assert not (state_dir / "receipts" / "photoshop.json").exists()


def test_upgrade_cli_leaves_python_unset_for_receipt_reuse() -> None:
    args = _build_parser().parse_args(["upgrade", "--json", "--dry-run"])

    assert args.python == ""


def test_install_cli_exposes_an_explicit_unverified_host_opt_in() -> None:
    args = _build_parser().parse_args(["install", "--json", "--allow-unverified-host"])

    assert args.allow_unverified_host is True
    assert _build_parser().parse_args(["install", "--json"]).allow_unverified_host is False


def test_lifecycle_forwards_the_unverified_host_environment_opt_in(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_planning

    host = tmp_path / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"repackaged-product-bytes")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_ALLOW_UNVERIFIED_HOST", "1")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))
    recorded: list[bool] = []

    def fake_attestation(path: Path, *, allow_unverified: bool = False):
        recorded.append(allow_unverified)
        return None

    monkeypatch.setattr(install_planning, "attest_photoshop_executable", fake_attestation)

    run_install_lifecycle(
        Namespace(command="install", json=False, yes=False, dry_run=True, dcc_path=str(host), python=sys.executable)
    )

    assert recorded == [True]


def test_install_plan_records_a_warning_for_an_opted_in_repackaged_host(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_planning

    host = tmp_path / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"repackaged-product-bytes")
    monkeypatch.setenv("ADOBEPY_CLI", str(_fake_adobepy_cli(tmp_path)))
    monkeypatch.setenv("ADOBEPY_TOKEN", "repackaged-host-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(
        install_planning,
        "probe_target_import",
        lambda *_args, **_kwargs: {
            "ok": True,
            "modules": {"core": {"version": "0.22.2"}, "adobepy": {"version": "0.12.0"}},
        },
    )

    def repackaged(path: Path, *, allow_unverified: bool = False):
        if not allow_unverified:
            return None
        return {
            "executable": str(path),
            "version": "26.10",
            "product": "Adobe Photoshop 2025",
            "publisher": "Adobe Inc.",
            "signature": "authenticode_hash_mismatch",
            "signature_status": "HashMismatch",
        }

    monkeypatch.setattr(install_planning, "attest_photoshop_executable", repackaged)

    report, exit_code = install_planning.build_install_report(
        verb="install", dcc_path=str(host), python=sys.executable, dry_run=True
    )

    assert exit_code == 10
    assert "product provenance" in report["verify"]["failure_reason"]
    assert report["warnings"] == []

    for source, expected in (
        ("flag", "--allow-unverified-host"),
        ("environment", "DCC_MCP_PHOTOSHOP_ALLOW_UNVERIFIED_HOST"),
        (None, "unknown"),
    ):
        report, exit_code = install_planning.build_install_report(
            verb="install",
            dcc_path=str(host),
            python=sys.executable,
            dry_run=True,
            allow_unverified_host=True,
            allow_unverified_source=source,
        )

        _canonical_install_validator().validate(report)
        assert exit_code == 0
        assert report["status"] == "planned"
        assert report["plan"]["host"]["signature"] == "authenticode_hash_mismatch"
        assert [warning["code"] for warning in report["warnings"]] == ["host_signature_hash_mismatch"]
        # The report must credit the mechanism the operator actually used.
        assert report["warnings"][0]["accepted_by"] == expected
        assert "repackaged-host-token" not in json.dumps(report)


def test_lifecycle_credits_the_environment_opt_in_not_the_flag(tmp_path: Path, monkeypatch, capsys) -> None:
    from dcc_mcp_photoshop import install_planning

    host = tmp_path / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"repackaged-product-bytes")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_ALLOW_UNVERIFIED_HOST", "1")
    monkeypatch.setenv("ADOBEPY_CLI", str(_fake_adobepy_cli(tmp_path)))
    monkeypatch.setenv("ADOBEPY_TOKEN", "env-opt-in-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(
        install_planning,
        "probe_target_import",
        lambda *_args, **_kwargs: {
            "ok": True,
            "modules": {"core": {"version": "0.22.2"}, "adobepy": {"version": "0.12.0"}},
        },
    )

    def repackaged(path: Path, *, allow_unverified: bool = False):
        if not allow_unverified:
            return None
        return {
            "executable": str(path),
            "version": "26.10",
            "product": "Adobe Photoshop 2025",
            "publisher": "Adobe Inc.",
            "signature": "authenticode_hash_mismatch",
            "signature_status": "HashMismatch",
        }

    monkeypatch.setattr(install_planning, "attest_photoshop_executable", repackaged)

    exit_code = run_install_lifecycle(
        Namespace(command="install", json=True, yes=False, dry_run=True, dcc_path=str(host), python=sys.executable)
    )

    report = json.loads(capsys.readouterr().out)
    _canonical_install_validator().validate(report)
    assert exit_code == 0
    assert report["plan"]["host"]["signature"] == "authenticode_hash_mismatch"
    # The namespace carries no flag, so the report must credit the environment variable.
    assert report["warnings"][0]["accepted_by"] == "DCC_MCP_PHOTOSHOP_ALLOW_UNVERIFIED_HOST"


def test_preflight_names_the_provenance_check_that_rejected_the_host(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_planning

    host = tmp_path / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"repackaged-product-bytes")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(install_planning, "attest_photoshop_executable", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        install_planning,
        "host_provenance_reason",
        lambda *_args, **_kwargs: "Authenticode status is HashMismatch",
    )

    report, exit_code = install_planning.build_install_report(
        verb="install", dcc_path=str(host), python="", dry_run=True
    )

    assert exit_code == 10
    assert report["verify"]["failure_reason"] == (
        "Photoshop executable lacks valid Adobe product provenance: Authenticode status is HashMismatch"
    )


def test_install_plan_honors_environment_interpreter_override(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_planning

    selected = tmp_path / "embedded-python"
    selected.write_bytes(b"python")
    monkeypatch.setenv("DCC_MCP_INSTALL_PYTHON", str(selected))
    monkeypatch.setattr(install_planning, "_python_version", lambda _path: "3.12.0")
    monkeypatch.setattr(install_planning, "probe_target_import", lambda *_: {"ok": False})
    monkeypatch.setattr(
        install_planning, "package_version", lambda name: "0.22.2" if name == "dcc-mcp-core" else "0.1.38"
    )
    monkeypatch.setattr(install_planning, "discover_photoshop_executable", lambda: (None, None))

    report, _ = install_planning.build_install_report(verb="install", dcc_path="", python="", dry_run=True)

    assert report["plan"]["python"]["executable"] == str(selected.resolve())
    assert report["plan"]["python"]["resolution_source"] == "environment"


def test_python_version_reports_unknown_when_the_probe_exits_zero_with_empty_output(
    tmp_path: Path, monkeypatch
) -> None:
    """`python --version` intermittently succeeds with both pipes empty on Windows.

    An empty probe is a detection failure, not an old interpreter, so it must surface as
    "could not be executed" instead of the misleading "Python 3.8 or newer is required".
    """
    from dcc_mcp_photoshop import install_planning

    executable = tmp_path / "python"
    executable.write_bytes(b"interpreter")
    calls: list[list[str]] = []

    def fake_run(command, **_kwargs):
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(install_planning.subprocess, "run", fake_run)
    monkeypatch.setattr(install_planning.time, "sleep", lambda _seconds: None)

    assert install_planning._python_version(executable) is None
    # The retry exists to ride out a transient empty read, not to mask a real failure.
    assert len(calls) == install_planning._PYTHON_VERSION_ATTEMPTS
    assert all(command[1:] == ["--version"] for command in calls)


def test_preflight_does_not_blame_the_python_version_when_the_probe_output_is_empty(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Regression: an empty `python --version` must not read as an unsupported version."""
    from dcc_mcp_photoshop import install_planning

    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    monkeypatch.setattr(install_planning, "_python_version", lambda _path: None)
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    exit_code = run_install_lifecycle(
        Namespace(
            command="install",
            json=True,
            yes=False,
            dry_run=True,
            dcc_path=str(host),
            python=sys.executable,
        )
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 10
    assert report["verify"]["failure_stage"] == "preflight"
    assert report["verify"]["failure_reason"] == "Target Python could not be executed"
    assert "Python 3.8 or newer is required" not in report["verify"]["failure_reason"]
    _canonical_install_validator().validate(report)


def test_version_parser_accepts_only_bounded_final_release_values() -> None:
    assert version_tuple("0.20.14") == (0, 20, 14)
    assert version_tuple("2025") == (2025,)
    for value in (
        "",
        " 0.20.14",
        "0.20.14 ",
        "0.20.14rc1",
        "0.20.14garbage",
        "00.20.14",
        "0.020.14",
        "1.2.3.4.5",
        "9" * 128,
    ):
        assert version_tuple(value) == (), value


def test_target_import_rejects_core_versions_outside_the_declared_specifier(monkeypatch) -> None:
    from dcc_mcp_photoshop import install_verification

    floor_anchor = core_schema_anchor(MIN_CORE_VERSION)
    assert floor_anchor is not None

    monkeypatch.setattr(
        install_verification,
        "_probe_target_import_payload",
        lambda *_: {
            "python_executable": _lexical_python_executable(),
            "modules": {
                "adapter": {
                    "distribution": "dcc-mcp-photoshop",
                    "version": "0.1.38",
                    "module_path": __file__,
                    "owned": True,
                },
                "core": {"distribution": "dcc-mcp-core", "version": "1.0.0", "module_path": __file__, "owned": True},
                "adobepy": {"distribution": "adobepy", "version": "0.12.0", "module_path": __file__, "owned": True},
            },
            "core_schema": {
                "id": install_verification.INSTALL_SOP_SCHEMA_ID,
                "size": floor_anchor.size,
                "sha256": floor_anchor.sha256,
                "record_owned": True,
            },
        },
    )

    result = install_verification.probe_target_import(sys.executable, 5.0)

    assert result == {"ok": False, "error_type": "core_version_out_of_range"}


def test_bootstrap_diagnostics_redacts_local_paths_and_credentials(monkeypatch) -> None:
    from dcc_mcp_photoshop.bootstrap_diagnostics import redact_bootstrap_message

    monkeypatch.setenv("ADOBEPY_TOKEN", "path-secret")
    message = r"failed C:\Users\alice\Photoshop\plugin.js token=path-secret"

    redacted = redact_bootstrap_message(message)

    assert "path-secret" not in redacted
    assert "C:\\Users\\alice" not in redacted
    assert "<redacted-path>" in redacted


def test_bootstrap_diagnostics_redacts_all_absolute_posix_paths_without_touching_urls() -> None:
    from dcc_mcp_photoshop.bootstrap_diagnostics import redact_bootstrap_message

    paths = (
        "/Applications/Adobe Photoshop 2025/Plug-ins/plugin.js",
        "/Volumes/Work/Photoshop/plugin.js",
        "/mnt/secret/plugin.js",
        "/root/.config/adobepy/token",
    )
    url = "https://example.com/Applications/Adobe-Photoshop/plugin.js"
    message = " ".join((*paths, url))

    redacted = redact_bootstrap_message(message)

    for path in paths:
        assert path not in redacted
    assert url in redacted
    assert redacted.count("<redacted-path>") == len(paths)


def test_bootstrap_diagnostics_protects_all_supported_url_spans_and_full_posix_paths() -> None:
    from dcc_mcp_photoshop.bootstrap_diagnostics import redact_bootstrap_message

    quoted_path = "/Applications/Adobe Photoshop 2025/Photoshop.app/Contents/Resources/plugin.js"
    unquoted_path = "/Applications/Adobe Photoshop 2025/Photoshop.app/Contents/Resources/plugin.js"
    urls = (
        "https://example.com/C:/foo",
        "file:///Applications/Adobe%20Photoshop/plugin.js",
        "ftp://example.com/mnt/secret/plugin.js",
        "ws://example.com/root/socket",
    )
    message = f'quoted="{quoted_path}" unquoted={unquoted_path} urls={" ".join(urls)}'

    redacted = redact_bootstrap_message(message)

    assert quoted_path not in redacted
    assert unquoted_path not in redacted
    for url in urls:
        assert url in redacted
    assert redacted.count("<redacted-path>") == 2


def test_bootstrap_diagnostics_preserves_credentialed_urls_and_redacts_full_windows_paths() -> None:
    from dcc_mcp_photoshop.bootstrap_diagnostics import redact_bootstrap_message

    quoted_drive_path = r"C:\Program Files\Adobe Photoshop 2025\Plug-ins\plugin.js"
    unquoted_drive_path = r"C:\Adobe\Photoshop.exe"
    unc_path = r"\\server\Shared Photoshop 2025\plugin.js"
    credentialed_url = '"https://alice:secret@example.com/C:/foo"'
    message = f'quoted="{quoted_drive_path}" unquoted={unquoted_drive_path} unc="{unc_path}" url={credentialed_url}'

    redacted = redact_bootstrap_message(message)

    for path in (quoted_drive_path, unquoted_drive_path, unc_path):
        assert path not in redacted
    assert credentialed_url.replace("alice:secret", "<redacted>") in redacted
    assert "alice:secret" not in redacted
    assert redacted.count("<redacted-path>") == 3


def test_bootstrap_diagnostics_does_not_swallow_multiple_unquoted_windows_paths() -> None:
    from dcc_mcp_photoshop.bootstrap_diagnostics import redact_bootstrap_message

    first_path = r"C:\Program Files\Adobe\Photoshop.exe"
    second_path = r"C:\Other Path\x.dll"
    message = f"one {first_path} two {second_path}"

    redacted = redact_bootstrap_message(message)

    assert "one" in redacted
    assert "two" in redacted
    assert first_path in redacted
    assert second_path in redacted
    assert "<redacted-path>" not in redacted


def test_bootstrap_diagnostics_redacts_unique_windows_paths_at_line_end() -> None:
    from dcc_mcp_photoshop.bootstrap_diagnostics import redact_bootstrap_message

    messages = (
        r"C:\Adobe\Photoshop.exe",
        r"path=C:\Adobe\Photoshop.exe",
        "first line\n" + r"\\server\share\plugin.dll",
    )

    for message in messages:
        redacted = redact_bootstrap_message(message)
        assert "<redacted-path>" in redacted
        assert message not in redacted


def test_runtime_identity_rejects_an_unbounded_target(monkeypatch) -> None:
    monkeypatch.setenv("ADOBEPY_TARGET", "x" * 129)

    result = verify_photoshop_rpc(
        "http://127.0.0.1:47391",
        python_executable=sys.executable,
        python_probe=lambda *_: {
            "ok": True,
            "python_executable": _lexical_python_executable(),
            "modules": {
                key: {"distribution": distribution, "version": "1.0", "module_path": __file__, "owned": True}
                for key, distribution in {
                    "adapter": "dcc-mcp-photoshop",
                    "core": "dcc-mcp-core",
                    "adobepy": "adobepy",
                }.items()
            },
        },
        broker_probe=lambda *_: {
            "ok": True,
            "identity": {
                "pid": 1,
                "version": "1.0",
                "executable": sys.executable,
                "process_start_identity": "start",
                "instance_id": "instance",
            },
            "capabilities": [],
        },
        process_probe=lambda _pid: {
            "ok": True,
            "executable": sys.executable,
            "process_start_identity": "start",
        },
    )

    assert result["error_type"] == "invalid_configuration"


def test_target_import_rejects_a_shadow_adapter_module(tmp_path: Path, monkeypatch) -> None:
    shadow = tmp_path / "dcc_mcp_photoshop"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("SHADOW = True\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    result = probe_target_import(sys.executable, 5.0)

    assert result == {"ok": False, "error_type": "untrusted_module_origin"}


def test_target_import_binds_the_installed_core_schema_resource() -> None:
    result = probe_target_import(sys.executable, 5.0)

    assert result["ok"] is True
    core_schema = result["core_schema"]
    anchor = result["core_schema_anchor"]
    assert core_schema["id"] == INSTALL_SOP_SCHEMA_ID
    assert core_schema["record_owned"] is True
    assert anchor["core_version"] == result["modules"]["core"]["version"]
    if anchor["status"] == "pinned":
        assert core_schema["size"] == anchor["size"]
        assert core_schema["sha256"] == anchor["sha256"]
    else:
        assert anchor["status"] == "unpinned"
        assert anchor["sha256"] is None


def test_target_import_rejects_a_core_schema_that_drifted_from_its_measured_revision(monkeypatch) -> None:
    from dcc_mcp_photoshop import install_verification

    floor_anchor = core_schema_anchor(MIN_CORE_VERSION)
    assert floor_anchor is not None

    monkeypatch.setattr(
        install_verification,
        "_probe_target_import_payload",
        lambda *_: {
            "python_executable": _lexical_python_executable(),
            "modules": {
                "adapter": {
                    "distribution": "dcc-mcp-photoshop",
                    "version": "0.1.39",
                    "module_path": __file__,
                    "owned": True,
                },
                "core": {
                    "distribution": "dcc-mcp-core",
                    "version": MIN_CORE_VERSION,
                    "module_path": __file__,
                    "owned": True,
                },
                "adobepy": {"distribution": "adobepy", "version": "0.12.0", "module_path": __file__, "owned": True},
            },
            "core_schema": {
                "id": install_verification.INSTALL_SOP_SCHEMA_ID,
                "size": floor_anchor.size + 1,
                "sha256": floor_anchor.sha256,
                "record_owned": True,
            },
        },
    )

    result = install_verification.probe_target_import(sys.executable, 5.0)

    assert result == {"ok": False, "error_type": "core_schema_mismatch"}


def test_target_import_accepts_an_unmeasured_core_release_without_a_pinned_digest(monkeypatch) -> None:
    from dcc_mcp_photoshop import install_verification

    unmeasured_version = "0.22.3"
    assert core_schema_anchor(unmeasured_version) is None

    monkeypatch.setattr(
        install_verification,
        "_probe_target_import_payload",
        lambda *_: {
            "python_executable": _lexical_python_executable(),
            "modules": {
                "adapter": {
                    "distribution": "dcc-mcp-photoshop",
                    "version": "0.1.39",
                    "module_path": __file__,
                    "owned": True,
                },
                "core": {
                    "distribution": "dcc-mcp-core",
                    "version": unmeasured_version,
                    "module_path": __file__,
                    "owned": True,
                },
                "adobepy": {"distribution": "adobepy", "version": "0.12.0", "module_path": __file__, "owned": True},
            },
            "core_schema": {
                "id": install_verification.INSTALL_SOP_SCHEMA_ID,
                "size": 4_899,
                "sha256": "0" * 64,  # synthetic digest: an unmeasured release has no pinned bytes
                "record_owned": True,
            },
        },
    )

    result = install_verification.probe_target_import(sys.executable, 5.0)

    assert result["ok"] is True
    assert result["core_schema_anchor"]["status"] == "unpinned"
    assert result["core_schema_anchor"]["sha256"] is None


def test_verify_rejects_unbound_broker_and_photoshop_success_payloads() -> None:
    result = verify_photoshop_rpc(
        "http://127.0.0.1:47391",
        python_executable=sys.executable,
        python_probe=lambda *_: {"ok": True},
        broker_probe=lambda *_: {"ok": True, "sessions": 1},
        photoshop_probe=lambda *_: {"ok": True, "version": "26.0"},
    )

    assert result["directly_usable"] is False
    assert result["failure_stage"] in {"target_import_identity", "broker_identity", "photoshop_identity"}


def test_verify_binds_exact_photoshop_uxp_process_and_module_identity(tmp_path: Path) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / "Photoshop.exe"
    host.parent.mkdir()
    host.write_bytes(b"host")
    bridge_root = tmp_path / "bridge"
    bridge_root.mkdir()
    module_origin = bridge_root / "index.js"
    module_origin.write_text("bridge", encoding="utf-8")
    broker_executable = tmp_path / "adobepy.exe"
    broker_executable.write_bytes(b"broker")
    modules = {
        key: {
            "distribution": distribution,
            "version": "1.2.3",
            "module_path": str(tmp_path / f"{key}.py"),
            "owned": True,
        }
        for key, distribution in {
            "adapter": "dcc-mcp-photoshop",
            "core": "dcc-mcp-core",
            "adobepy": "adobepy",
        }.items()
    }
    selected_python = _lexical_python_executable()
    python_identity = {"ok": True, "python_executable": selected_python, "modules": modules}
    connected_at = 1_777_000_000_000
    broker_identity = {
        "ok": True,
        "sessions": 1,
        "broker_url": "http://127.0.0.1:47391",
        "identity": {
            "pid": 2424,
            "process_start_identity": "windows-filetime:broker",
            "executable": str(broker_executable),
            "version": "0.12.0",
            "instance_id": "adobepy-instance-1",
        },
        "capabilities": [
            {
                "target": "default",
                "connectedAtEpochMs": connected_at,
                "capabilities": {
                    "host": "photoshop",
                    "bridgeKind": "uxp",
                    "bridgeVersion": "0.12.0",
                    "hostVersion": "26.0",
                },
            }
        ],
    }
    identity = {
        "host": "photoshop",
        "bridge_kind": "uxp",
        "target": "default",
        "host_version": "26.0",
        "bridge_version": "0.12.0",
        "host_pid": 4242,
        "process_start_identity": "windows-filetime:12345",
        "process_executable": str(host),
        "instance_id": "photoshop-instance-1",
        "profile_id": "photoshop-profile-1",
        "plugin_root": str(bridge_root),
        "plugin_module_origin": str(module_origin),
        "broker_url": "http://127.0.0.1:47391",
        "connected_at_epoch_ms": connected_at,
    }
    process_identity = {
        "ok": True,
        "executable": str(host),
        "process_start_identity": "windows-filetime:12345",
    }

    def process_probe(pid):
        if pid == 2424:
            return {
                "ok": True,
                "executable": str(broker_executable),
                "process_start_identity": "windows-filetime:broker",
            }
        return process_identity

    result = verify_photoshop_rpc(
        "http://127.0.0.1:47391",
        python_executable=selected_python,
        expected_host={"executable": str(host), "version": "26.0"},
        expected_bridge={"installer": str(broker_executable), "installer_version": "0.12.0"},
        expected_bridge_root=bridge_root,
        expected_python={"executable": selected_python, "modules": modules},
        python_probe=lambda *_: python_identity,
        broker_probe=lambda *_: broker_identity,
        photoshop_probe=lambda *_: {"ok": True, "version": "26.0", "identity": identity},
        process_probe=process_probe,
    )
    assert result["directly_usable"] is True

    wrong_product_version = verify_photoshop_rpc(
        "http://127.0.0.1:47391",
        python_executable=selected_python,
        expected_host={"executable": str(host), "version": "25.0"},
        expected_bridge={"installer": str(broker_executable), "installer_version": "0.12.0"},
        expected_bridge_root=bridge_root,
        expected_python={"executable": selected_python, "modules": modules},
        python_probe=lambda *_: python_identity,
        broker_probe=lambda *_: broker_identity,
        photoshop_probe=lambda *_: {"ok": True, "version": "26.0", "identity": identity},
        process_probe=process_probe,
    )
    assert wrong_product_version["error_type"] == "wrong_host_version"

    observations = iter(
        [
            process_identity,
            {**process_identity, "process_start_identity": "windows-filetime:reused"},
        ]
    )

    def stale_process_probe(pid):
        return process_probe(pid) if pid == 2424 else next(observations)

    stale = verify_photoshop_rpc(
        "http://127.0.0.1:47391",
        python_executable=selected_python,
        expected_host={"executable": str(host), "version": "26.0"},
        expected_bridge={"installer": str(broker_executable), "installer_version": "0.12.0"},
        expected_bridge_root=bridge_root,
        expected_python={"executable": selected_python, "modules": modules},
        python_probe=lambda *_: python_identity,
        broker_probe=lambda *_: broker_identity,
        photoshop_probe=lambda *_: {"ok": True, "version": "26.0", "identity": identity},
        process_probe=stale_process_probe,
    )
    assert stale["directly_usable"] is False
    assert stale["error_type"] == "process_identity_mismatch"


def test_install_stages_bridge_writes_redacted_receipt_and_requires_real_host_rpc(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    host = tmp_path / "Adobe Photoshop 2024" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2024")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    secret = "receipt-must-never-contain-this"
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", secret)
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command, *, env, capture_output, text, timeout):
        calls.append((command, env))
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text('{"id":"photoshop"}', encoding="utf-8")
        (destination / "adobepy.config.js").write_text(secret, encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    exit_code = run_install_lifecycle(
        Namespace(
            command="install",
            json=True,
            yes=True,
            dry_run=False,
            dcc_path=str(host),
            python=sys.executable,
        ),
        external_runner=fake_run,
    )

    stdout = capsys.readouterr().out
    report = json.loads(stdout)
    _canonical_install_validator().validate(report)
    receipt_path = state_dir / "receipts" / "photoshop.json"
    assert exit_code == 50, json.dumps(report, indent=2)
    assert report["status"] == "requires_restart"
    assert report["verify"]["directly_usable"] is False
    assert report["verify"]["failure_stage"] == "broker_health"
    assert report["next_steps"] == []
    assert report["blocker"]["reason"] == "bounded_photoshop_uxp_bootstrap_unavailable"
    assert report["blocker"]["continuation_command"] == ["dcc-mcp-photoshop", "verify", "--json"]
    assert (state_dir / "bridge" / "manifest.json").is_file()
    assert receipt_path.is_file()
    assert secret not in stdout
    assert secret not in receipt_path.read_text(encoding="utf-8")
    assert "--token" not in calls[0][0]
    assert calls[0][1]["ADOBEPY_TOKEN"] == secret


def test_install_is_usable_only_after_broker_session_and_real_photoshop_rpc(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "runtime-only-token")
    state_dir = tmp_path / "state"
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))
    broker_probe, photoshop_probe, process_probe = _bound_runtime_probes(host, state_dir)

    def fake_run(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text('{"id":"photoshop"}', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    exit_code = run_install_lifecycle(
        Namespace(
            command="install",
            json=True,
            yes=True,
            dry_run=False,
            dcc_path=str(host),
            python=sys.executable,
        ),
        external_runner=fake_run,
        broker_probe=broker_probe,
        photoshop_probe=photoshop_probe,
        process_probe=process_probe,
    )

    report = json.loads(capsys.readouterr().out)
    _canonical_install_validator().validate(report)
    assert exit_code == 0
    assert report["status"] == "ok"
    assert report["verify"] == {
        "directly_usable": True,
        "failure_stage": None,
        "failure_reason": None,
        "error_type": None,
    }
    assert report["next_steps"] == []


def test_status_verify_and_receipt_only_uninstall_round_trip(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "round-trip-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    def fake_run(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text('{"id":"photoshop"}', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    live_broker, live_photoshop, process_probe = _bound_runtime_probes(host, state_dir)

    install_args = Namespace(
        command="install",
        json=True,
        yes=True,
        dry_run=False,
        dcc_path=str(host),
        python=sys.executable,
    )
    assert (
        run_install_lifecycle(
            install_args,
            external_runner=fake_run,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    capsys.readouterr()

    monkeypatch.delenv("ADOBEPY_CLI")
    status_args = Namespace(command="status", json=True, yes=False, dry_run=False, dcc_path="", python=sys.executable)
    monkeypatch.delenv("ADOBEPY_TOKEN")
    assert (
        run_install_lifecycle(
            status_args,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    no_token_status = json.loads(capsys.readouterr().out)
    _canonical_install_validator().validate(no_token_status)
    assert no_token_status["installed_state"] == "installed"
    assert no_token_status["verify"]["failure_stage"] == "authentication"

    monkeypatch.setenv("ADOBEPY_TOKEN", "round-trip-token")
    assert (
        run_install_lifecycle(
            status_args,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    status_report = json.loads(capsys.readouterr().out)
    _canonical_install_validator().validate(status_report)
    assert status_report["installed_state"] == "installed"
    assert status_report["verify"]["directly_usable"] is True

    verify_args = Namespace(command="verify", json=True, yes=False, dry_run=False, dcc_path="", python=sys.executable)
    assert (
        run_install_lifecycle(
            verify_args,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    verify_report = json.loads(capsys.readouterr().out)
    _canonical_install_validator().validate(verify_report)
    assert verify_report["verify"]["directly_usable"] is True

    uninstall_args = Namespace(
        command="uninstall", json=True, yes=True, dry_run=False, dcc_path="", python=sys.executable
    )
    assert run_install_lifecycle(uninstall_args) == 0
    uninstall_report = json.loads(capsys.readouterr().out)
    _canonical_install_validator().validate(uninstall_report)
    assert uninstall_report["status"] == "ok"
    assert not (state_dir / "bridge").exists()
    assert not (state_dir / "receipts" / "photoshop.json").exists()


def test_status_rejects_a_receipt_without_a_manifest_digest(tmp_path: Path, monkeypatch, capsys) -> None:
    state_dir = tmp_path / "state"
    bridge_root = state_dir / "bridge"
    receipt_path = state_dir / "receipts" / "photoshop.json"
    bridge_root.mkdir(parents=True)
    receipt_path.parent.mkdir(parents=True)
    (bridge_root / "manifest.json").write_text("{}", encoding="utf-8")
    receipt_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "dcc_type": "photoshop",
                "bridge_root": str(bridge_root),
                "files": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    exit_code = run_install_lifecycle(
        Namespace(command="status", json=True, yes=False, dry_run=False, dcc_path="", python="")
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["installed_state"] == "partial"
    assert report["verify"]["failure_stage"] == "receipt_integrity"


def test_status_treats_malformed_receipt_json_as_partial_state(tmp_path: Path, monkeypatch, capsys) -> None:
    state_dir = tmp_path / "state"
    bridge_root = state_dir / "bridge"
    receipt_path = state_dir / "receipts" / "photoshop.json"
    bridge_root.mkdir(parents=True)
    receipt_path.parent.mkdir(parents=True)
    (bridge_root / "manifest.json").write_text("{}", encoding="utf-8")
    receipt_path.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    exit_code = run_install_lifecycle(
        Namespace(command="status", json=True, yes=False, dry_run=False, dcc_path="", python="")
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["installed_state"] == "partial"
    assert report["verify"]["failure_stage"] == "receipt_integrity"


def test_unowned_empty_directory_blocks_status_and_uninstall(tmp_path: Path, monkeypatch, capsys) -> None:
    state_dir = tmp_path / "state"
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text('{"id":"photoshop"}', encoding="utf-8")
    bridge_root = state_dir / "bridge"
    receipt_path = state_dir / "receipts" / "photoshop.json"
    status, error = commit_bridge(
        staging=staging,
        destination=bridge_root,
        receipt_path=receipt_path,
        receipt={
            "schema_version": 1,
            "dcc_type": "photoshop",
            "bridge_root": str(bridge_root),
        },
    )
    assert (status, error) == ("ok", None)
    unowned = bridge_root / "operator-owned-empty"
    unowned.mkdir()
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    status_args = Namespace(command="status", json=True, yes=False, dry_run=False, dcc_path="", python="")
    assert run_install_lifecycle(status_args) == 0
    status_report = json.loads(capsys.readouterr().out)
    assert status_report["installed_state"] == "partial"

    uninstall_args = Namespace(command="uninstall", json=True, yes=True, dry_run=False, dcc_path="", python="")
    assert run_install_lifecycle(uninstall_args) == 10
    uninstall_report = json.loads(capsys.readouterr().out)
    assert uninstall_report["verify"]["failure_stage"] == "receipt_integrity"
    assert unowned.is_dir()
    assert receipt_path.is_file()


def test_receipt_rejects_duplicate_escape_wrong_type_and_tamper(tmp_path: Path) -> None:
    from copy import deepcopy

    from dcc_mcp_photoshop import install_io

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("{}", encoding="utf-8")
    (staging / "empty").mkdir()
    bridge_root = tmp_path / "state" / "bridge"
    receipt_path = tmp_path / "state" / "receipts" / "photoshop.json"
    assert commit_bridge(
        staging=staging,
        destination=bridge_root,
        receipt_path=receipt_path,
        receipt={"schema_version": 1, "dcc_type": "photoshop", "bridge_root": str(bridge_root)},
    ) == ("ok", None)
    receipt = install_io.load_receipt(receipt_path, bridge_root)
    assert receipt is not None and install_io.receipt_files_match(receipt, bridge_root)

    tampered_binding = deepcopy(receipt)
    tampered_binding["host"] = {"executable": "C:/foreign/Photoshop.exe", "version": "26.0"}
    receipt_path.write_text(json.dumps(tampered_binding), encoding="utf-8")
    assert install_io.load_receipt(receipt_path, bridge_root) is None
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    duplicate = deepcopy(receipt)
    duplicate["owned_entries"].append(deepcopy(duplicate["owned_entries"][0]))
    escape = deepcopy(receipt)
    escape["owned_entries"][0]["path"] = "../operator.txt"
    wrong_type = deepcopy(receipt)
    wrong_type["owned_entries"][0]["type"] = "socket"
    tampered = deepcopy(receipt)
    tampered["owned_entries"][0]["sha256"] = "0" * 64
    for invalid in (duplicate, escape, wrong_type, tampered):
        assert install_io.receipt_files_match(invalid, bridge_root) is False

    (bridge_root / "operator-owned.txt").write_text("keep", encoding="utf-8")
    assert install_io.receipt_files_match(receipt, bridge_root) is False


def test_owned_link_targets_are_bounded_to_the_install_root() -> None:
    from dcc_mcp_photoshop import install_io

    assert install_io._safe_symlink_target("assets/current.js", "../versions/bridge.js") is True
    for target in ("", "../operator.js", "../../operator.js", "/tmp/operator.js", "C:\\operator.js", "x" * 4097):
        assert install_io._safe_symlink_target("bridge.js", target) is False


@pytest.mark.skipif(os.name != "nt", reason="requires a native Windows directory junction")
def test_receipt_manifest_rejects_directory_junction_without_touching_target(tmp_path: Path) -> None:
    external = tmp_path / "operator-owned"
    external.mkdir()
    external_file = external / "do-not-own.txt"
    external_file.write_bytes(b"operator-owned-bytes")
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("{}", encoding="utf-8")
    junction = staging / "external"
    created = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(external)],
        capture_output=True,
        text=True,
        check=False,
    )
    if created.returncode != 0:
        pytest.skip("native directory junction creation is unavailable")

    bridge_root = tmp_path / "state" / "bridge"
    receipt_path = tmp_path / "state" / "receipts" / "photoshop.json"
    status, error = commit_bridge(
        staging=staging,
        destination=bridge_root,
        receipt_path=receipt_path,
        receipt={"schema_version": 1, "dcc_type": "photoshop", "bridge_root": str(bridge_root)},
    )

    assert status == "failed", error
    assert external_file.read_bytes() == b"operator-owned-bytes"
    assert external.is_dir()
    assert not receipt_path.exists()


def test_uninstall_partial_cleanup_restores_complete_bridge_and_receipt(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_io

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text('{"id":"photoshop"}', encoding="utf-8")
    (staging / "bridge.js").write_text("bridge", encoding="utf-8")
    bridge_root = tmp_path / "state" / "bridge"
    receipt_path = tmp_path / "state" / "receipts" / "photoshop.json"
    assert commit_bridge(
        staging=staging,
        destination=bridge_root,
        receipt_path=receipt_path,
        receipt={"schema_version": 1, "dcc_type": "photoshop", "bridge_root": str(bridge_root)},
    ) == ("ok", None)
    expected = {path.name: path.read_bytes() for path in bridge_root.iterdir() if path.is_file()}
    old_receipt = receipt_path.read_bytes()
    real_rmtree = shutil.rmtree

    def partial_remove(path, *args, **kwargs):
        candidate = Path(path)
        if ".uninstall-" in candidate.name:
            (candidate / "manifest.json").unlink()
            raise OSError("injected partial cleanup failure")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(install_io.shutil, "rmtree", partial_remove)

    status, error = install_io.remove_receipt_install(
        bridge_root=bridge_root,
        receipt_path=receipt_path,
    )

    assert status == "requires_restart", error
    assert {path.name: path.read_bytes() for path in bridge_root.iterdir() if path.is_file()} == expected
    assert receipt_path.read_bytes() == old_receipt
    receipt = install_io.load_receipt(receipt_path, bridge_root)
    assert receipt is not None and install_io.receipt_files_match(receipt, bridge_root)


def test_uninstall_snapshot_failure_never_removes_the_original_bridge(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_io

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("{}", encoding="utf-8")
    (staging / "bridge.js").write_text("bridge", encoding="utf-8")
    bridge_root = tmp_path / "state" / "bridge"
    receipt_path = tmp_path / "state" / "receipts" / "photoshop.json"
    assert commit_bridge(
        staging=staging,
        destination=bridge_root,
        receipt_path=receipt_path,
        receipt={"schema_version": 1, "dcc_type": "photoshop", "bridge_root": str(bridge_root)},
    ) == ("ok", None)
    expected = {path.name: path.read_bytes() for path in bridge_root.iterdir() if path.is_file()}
    old_receipt = receipt_path.read_bytes()
    real_copytree = shutil.copytree

    def fail_snapshot(source, destination, *args, **kwargs):
        if Path(source) == bridge_root:
            Path(destination).mkdir(parents=True)
            shutil.copy2(bridge_root / "manifest.json", Path(destination) / "manifest.json")
            raise OSError("injected snapshot failure")
        return real_copytree(source, destination, *args, **kwargs)

    monkeypatch.setattr(install_io.shutil, "copytree", fail_snapshot)
    status, error = install_io.remove_receipt_install(
        bridge_root=bridge_root,
        receipt_path=receipt_path,
    )

    assert status != "ok", error
    assert {path.name: path.read_bytes() for path in bridge_root.iterdir() if path.is_file()} == expected
    assert receipt_path.read_bytes() == old_receipt


def test_uninstall_receipt_delete_failure_restores_bridge(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_io

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text('{"id":"photoshop"}', encoding="utf-8")
    bridge_root = tmp_path / "state" / "bridge"
    receipt_path = tmp_path / "state" / "receipts" / "photoshop.json"
    assert commit_bridge(
        staging=staging,
        destination=bridge_root,
        receipt_path=receipt_path,
        receipt={"schema_version": 1, "dcc_type": "photoshop", "bridge_root": str(bridge_root)},
    ) == ("ok", None)
    old_receipt = receipt_path.read_bytes()
    real_unlink = Path.unlink

    def fail_receipt_unlink(path, *args, **kwargs):
        if path == receipt_path:
            raise OSError("injected receipt delete failure")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_receipt_unlink)

    status, error = install_io.remove_receipt_install(
        bridge_root=bridge_root,
        receipt_path=receipt_path,
    )

    assert status == "failed", error
    assert (bridge_root / "manifest.json").is_file()
    assert receipt_path.read_bytes() == old_receipt


def test_uninstall_never_reports_success_with_a_recovery_orphan(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_io

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text("{}", encoding="utf-8")
    bridge_root = tmp_path / "state" / "bridge"
    receipt_path = tmp_path / "state" / "receipts" / "photoshop.json"
    assert commit_bridge(
        staging=staging,
        destination=bridge_root,
        receipt_path=receipt_path,
        receipt={"schema_version": 1, "dcc_type": "photoshop", "bridge_root": str(bridge_root)},
    ) == ("ok", None)
    real_rmtree = shutil.rmtree

    def fail_recovery_cleanup(path, *args, **kwargs):
        if ".recovery-" in Path(path).name:
            raise OSError("injected recovery cleanup failure")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(install_io.shutil, "rmtree", fail_recovery_cleanup)
    status, error = install_io.remove_receipt_install(
        bridge_root=bridge_root,
        receipt_path=receipt_path,
    )

    assert status != "ok", error
    assert bridge_root.is_dir()
    assert receipt_path.is_file()


def test_failed_upgrade_restores_the_previous_receipt_backed_bridge(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "upgrade-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    generated_version = ["old"]

    def fake_run(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text(generated_version[0], encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    live_broker, live_photoshop, process_probe = _bound_runtime_probes(host, state_dir)

    args = Namespace(
        command="install",
        json=True,
        yes=True,
        dry_run=False,
        dcc_path=str(host),
        python=sys.executable,
    )
    assert (
        run_install_lifecycle(
            args,
            external_runner=fake_run,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    capsys.readouterr()
    receipt_path = state_dir / "receipts" / "photoshop.json"
    old_receipt = receipt_path.read_text(encoding="utf-8")

    generated_version[0] = "new"
    real_replace = os.replace

    def fail_new_bridge_commit(source, destination):
        if ".bridge-stage-" in Path(source).name and Path(destination).name == "bridge":
            raise OSError("simulated atomic commit failure")
        return real_replace(source, destination)

    args.command = "upgrade"
    exit_code = run_install_lifecycle(
        args,
        external_runner=fake_run,
        broker_probe=live_broker,
        photoshop_probe=live_photoshop,
        process_probe=process_probe,
        atomic_replace=fail_new_bridge_commit,
    )
    capsys.readouterr()

    assert exit_code == 30
    assert (state_dir / "bridge" / "manifest.json").read_text(encoding="utf-8") == "old"
    assert receipt_path.read_text(encoding="utf-8") == old_receipt


def test_upgrade_verification_failure_rolls_back_bridge_and_receipt(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "upgrade-verify-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))
    generated = ["old"]

    def fake_run(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text(generated[0], encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    live_broker, live_photoshop, process_probe = _bound_runtime_probes(host, state_dir)

    args = Namespace(
        command="install",
        json=True,
        yes=True,
        dry_run=False,
        dcc_path=str(host),
        python=sys.executable,
    )
    assert (
        run_install_lifecycle(
            args,
            external_runner=fake_run,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    capsys.readouterr()
    receipt_path = state_dir / "receipts" / "photoshop.json"
    old_receipt = receipt_path.read_bytes()
    generated[0] = "new"
    args.command = "upgrade"

    exit_code = run_install_lifecycle(
        args,
        external_runner=fake_run,
        broker_probe=lambda *_: {"ok": False, "error_type": "connection_refused"},
        photoshop_probe=lambda *_: {"ok": True, "version": "26.0"},
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 40
    _canonical_install_validator().validate(report)
    assert report["status"] == "failed"
    assert report["verify"]["failure_stage"] == "broker_health"
    assert (state_dir / "bridge" / "manifest.json").read_text(encoding="utf-8") == "old"
    assert receipt_path.read_bytes() == old_receipt
    assert not list(state_dir.glob(".bridge.*"))


def test_install_repair_verification_failure_restores_receipt_backed_bridge(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "install-repair-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))
    generated = ["old"]

    def fake_run(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text(generated[0], encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    live_broker, live_photoshop, process_probe = _bound_runtime_probes(host, state_dir)
    args = Namespace(
        command="install",
        json=True,
        yes=True,
        dry_run=False,
        dcc_path=str(host),
        python=sys.executable,
    )
    assert (
        run_install_lifecycle(
            args,
            external_runner=fake_run,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    capsys.readouterr()
    receipt_path = state_dir / "receipts" / "photoshop.json"
    old_receipt = receipt_path.read_bytes()

    generated[0] = "new"
    exit_code = run_install_lifecycle(
        args,
        external_runner=fake_run,
        broker_probe=lambda *_: {"ok": False, "error_type": "connection_refused"},
        photoshop_probe=lambda *_: {"ok": True, "version": "26.0"},
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 40
    _canonical_install_validator().validate(report)
    assert report["status"] == "failed"
    assert report["previous_install_restored"] is True
    assert (state_dir / "bridge" / "manifest.json").read_text(encoding="utf-8") == "old"
    assert receipt_path.read_bytes() == old_receipt
    assert not list(state_dir.glob(".bridge.*"))


def test_install_rejects_broker_url_credentials_without_serializing_them(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "safe-env-token")
    monkeypatch.setenv("ADOBEPY_BROKER_URL", "http://operator:broker-password@127.0.0.1:47391")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    exit_code = run_install_lifecycle(
        Namespace(
            command="install",
            json=True,
            yes=False,
            dry_run=True,
            dcc_path=str(host),
            python=sys.executable,
        )
    )

    stdout = capsys.readouterr().out
    report = json.loads(stdout)
    assert exit_code == 10
    assert report["verify"]["failure_stage"] == "security"
    assert "broker-password" not in stdout


def test_runtime_configuration_never_invents_an_adobepy_token(monkeypatch) -> None:
    monkeypatch.delenv("ADOBEPY_TOKEN", raising=False)

    assert PhotoshopMcpConfig.from_env().broker_token == ""


def test_runtime_configuration_bounds_nonfinite_and_extreme_timeouts(monkeypatch) -> None:
    for value in ("nan", "inf", "-1", "0", "301", "garbage"):
        monkeypatch.setenv("DCC_MCP_PHOTOSHOP_TIMEOUT", value)
        assert PhotoshopMcpConfig.from_env().timeout == 30.0


def test_startup_failures_are_captured_without_secrets(tmp_path: Path, monkeypatch) -> None:
    secret = "bootstrap-secret"
    monkeypatch.setenv("ADOBEPY_TOKEN", secret)
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path))

    StartupState().set_failed("broker_connect", f"broker rejected {secret}")

    diagnostic_path = tmp_path / "bootstrap-errors.json"
    payload = diagnostic_path.read_text(encoding="utf-8")
    assert "broker_connect" in payload
    assert secret not in payload


def test_photoshop_discovery_uses_real_windows_and_macos_application_layouts(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import discover_photoshop_executable

    windows_root = tmp_path / "Program Files" / "Adobe"
    windows_host = windows_root / "Adobe Photoshop 2024" / "Photoshop.exe"
    windows_host.parent.mkdir(parents=True)
    windows_host.write_bytes(b"")
    mac_root = tmp_path / "Applications"
    mac_host = (
        mac_root / "Adobe Photoshop 2025" / "Adobe Photoshop 2025.app" / "Contents" / "MacOS" / "Adobe Photoshop 2025"
    )
    mac_host.parent.mkdir(parents=True)
    mac_host.write_bytes(b"")

    assert discover_photoshop_executable("Windows", [windows_root]) == (windows_host, "2024")
    assert discover_photoshop_executable("Darwin", [mac_root]) == (mac_host, "2025")


def test_photoshop_discovery_finds_package_managed_portable_layouts(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import discover_photoshop_executable

    package_root = tmp_path / "packages"
    portable_host = package_root / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    portable_host.parent.mkdir(parents=True)
    portable_host.write_bytes(b"")

    executable, version = discover_photoshop_executable("Windows", [package_root])

    assert executable == portable_host
    assert version == "26.10"


def _layout(root: Path, *relative_executables: str) -> dict[str, Path]:
    created: dict[str, Path] = {}
    for relative in relative_executables:
        executable = root / relative / "Photoshop.exe"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_bytes(b"")
        created[relative] = executable
    return created


def test_photoshop_discovery_prefers_the_newest_known_layout(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import discover_photoshop_executable

    root = tmp_path / "Adobe"
    created = _layout(
        root,
        "Adobe Photoshop 2024",
        str(Path("portable_photoshop") / "26.10" / "bin"),
    )

    # Photoshop 2024 is product major 25, so the portable 26.10 payload is the newer host.
    assert discover_photoshop_executable("Windows", [root]) == (
        created[str(Path("portable_photoshop") / "26.10" / "bin")],
        "26.10",
    )


def test_photoshop_discovery_compares_every_version_component(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import discover_photoshop_executable

    root = tmp_path / "Adobe"
    created = _layout(
        root,
        str(Path("portable_photoshop") / "26.9" / "bin"),
        str(Path("portable_photoshop") / "26.10" / "bin"),
    )

    assert discover_photoshop_executable("Windows", [root]) == (
        created[str(Path("portable_photoshop") / "26.10" / "bin")],
        "26.10",
    )


def test_photoshop_discovery_ranks_package_directories_against_a_classic_install(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import discover_photoshop_executable

    root = tmp_path / "Adobe"
    created = _layout(
        root,
        "Adobe Photoshop 2024",
        str(Path("portable_photoshop") / "2025.26.5.0" / "bin"),
    )

    assert discover_photoshop_executable("Windows", [root]) == (
        created[str(Path("portable_photoshop") / "2025.26.5.0" / "bin")],
        "2025.26.5.0",
    )


def test_layout_tokens_normalize_onto_one_comparable_scale() -> None:
    from dcc_mcp_photoshop.install_discovery import _candidate_rank, _directory_version_token

    # A release year maps to its product major; a package directory keeps the components
    # after the year; a product version is used as written.
    assert _candidate_rank(_directory_version_token("Adobe Photoshop 2024")) == (25,)
    assert _candidate_rank(_directory_version_token("2024")) == (25,)
    assert _candidate_rank(_directory_version_token("2025.26.5.0")) == (26, 5, 0)
    assert _candidate_rank(_directory_version_token("2024.25.0.0")) == (25, 0, 0)
    assert _candidate_rank(_directory_version_token("26.9")) == (26, 9)
    assert _candidate_rank(_directory_version_token("26.10")) == (26, 10)
    assert _candidate_rank(_directory_version_token("unversioned")) == ()
    assert _candidate_rank(None) == ()

    assert _candidate_rank(_directory_version_token("26.10")) > _candidate_rank(_directory_version_token("26.9"))
    assert _candidate_rank(_directory_version_token("2025.26.5.0")) > _candidate_rank(
        _directory_version_token("2024.25.0.0")
    )


def test_photoshop_discovery_honors_configured_host_roots(tmp_path: Path, monkeypatch) -> None:
    from dcc_mcp_photoshop.install_discovery import discover_photoshop_executable

    portable_root = tmp_path / "portable_photoshop"
    portable_host = portable_root / "2025" / "bin" / "Photoshop.exe"
    portable_host.parent.mkdir(parents=True)
    portable_host.write_bytes(b"")
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_HOST_ROOTS", str(portable_root))

    assert discover_photoshop_executable("Windows") == (portable_host, "2025")


def test_preflight_rejects_arbitrary_host_and_cli_executables(tmp_path: Path, monkeypatch, capsys) -> None:
    fake_host = tmp_path / "Adobe Photoshop 2025" / "not-photoshop.exe"
    fake_host.parent.mkdir()
    fake_host.write_bytes(b"host")
    fake_cli = tmp_path / "runner.exe"
    fake_cli.write_bytes(b"cli")
    monkeypatch.setenv("ADOBEPY_CLI", str(fake_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "preflight-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    exit_code = run_install_lifecycle(
        Namespace(
            command="install",
            json=True,
            yes=False,
            dry_run=True,
            dcc_path=str(fake_host),
            python=sys.executable,
        )
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 10
    assert report["verify"]["failure_stage"] == "preflight"
    assert report["plan"]["bridge"]["installer"] is None
    _canonical_install_validator().validate(report)


def test_install_preflight_enforces_the_minimum_core_version(tmp_path: Path, monkeypatch, capsys) -> None:
    import dcc_mcp_photoshop.install_contract as contract

    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "core-floor-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    real_version = contract.importlib.metadata.version

    def old_core_version(name: str) -> str:
        return "0.19.44" if name == "dcc-mcp-core" else real_version(name)

    monkeypatch.setattr(contract.importlib.metadata, "version", old_core_version)
    exit_code = run_install_lifecycle(
        Namespace(
            command="install",
            json=True,
            yes=False,
            dry_run=True,
            dcc_path=str(host),
            python=sys.executable,
        )
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 10
    assert report["verify"]["failure_stage"] == "core_version"


def test_install_plan_classifies_partial_state_as_repair(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    (state_dir / "bridge").mkdir(parents=True)
    (state_dir / "bridge" / "manifest.json").write_text("orphaned", encoding="utf-8")
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "repair-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    assert (
        run_install_lifecycle(
            Namespace(
                command="install",
                json=True,
                yes=False,
                dry_run=True,
                dcc_path=str(host),
                python=sys.executable,
            )
        )
        == 0
    )

    report = json.loads(capsys.readouterr().out)
    assert report["installed_state"] == "partial"
    assert report["plan"]["action"] == "repair"


def test_install_yes_refuses_an_unreceipted_partial_bridge_before_staging(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    bridge_root = state_dir / "bridge"
    bridge_root.mkdir(parents=True)
    operator_file = bridge_root / "operator-owned.txt"
    operator_file.write_bytes(b"keep-me")
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "partial-repair-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))
    staging_calls: list[list[str]] = []

    def fake_run(command, *, env, capture_output, text, timeout):
        staging_calls.append(command)
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text("replacement", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    exit_code = run_install_lifecycle(
        Namespace(
            command="install",
            json=True,
            yes=True,
            dry_run=False,
            dcc_path=str(host),
            python=sys.executable,
        ),
        external_runner=fake_run,
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 10
    _canonical_install_validator().validate(report)
    assert report["verify"]["failure_stage"] == "receipt_integrity"
    assert staging_calls == []
    assert operator_file.read_bytes() == b"keep-me"


def test_install_repair_rechecks_receipt_closure_after_external_staging(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "repair-race-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))
    generation = ["old"]
    stage_count = [0]

    def fake_run(command, *, env, capture_output, text, timeout):
        stage_count[0] += 1
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text(generation[0], encoding="utf-8")
        if stage_count[0] == 2:
            (state_dir / "bridge" / "operator-owned.txt").write_bytes(b"keep-me")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    live_broker, live_photoshop, process_probe = _bound_runtime_probes(host, state_dir)
    args = Namespace(
        command="install",
        json=True,
        yes=True,
        dry_run=False,
        dcc_path=str(host),
        python=sys.executable,
    )
    assert (
        run_install_lifecycle(
            args,
            external_runner=fake_run,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    capsys.readouterr()
    generation[0] = "new"

    exit_code = run_install_lifecycle(
        args,
        external_runner=fake_run,
        broker_probe=live_broker,
        photoshop_probe=live_photoshop,
        process_probe=process_probe,
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 10
    _canonical_install_validator().validate(report)
    assert report["verify"]["failure_stage"] == "receipt_integrity"
    assert (state_dir / "bridge" / "manifest.json").read_text(encoding="utf-8") == "old"
    assert (state_dir / "bridge" / "operator-owned.txt").read_bytes() == b"keep-me"


def test_upgrade_reuses_receipt_host_and_python_when_overrides_are_omitted(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "upgrade-receipt-token")
    state_dir = tmp_path / "state"
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    def fake_run(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text("bridge", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    live_broker, live_photoshop, process_probe = _bound_runtime_probes(host, state_dir)

    install_args = Namespace(
        command="install",
        json=True,
        yes=True,
        dry_run=False,
        dcc_path=str(host),
        python=sys.executable,
    )
    assert (
        run_install_lifecycle(
            install_args,
            external_runner=fake_run,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    capsys.readouterr()

    upgrade_args = Namespace(
        command="upgrade",
        json=True,
        yes=True,
        dry_run=False,
        dcc_path="",
        python="",
    )
    assert (
        run_install_lifecycle(
            upgrade_args,
            external_runner=fake_run,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    _canonical_install_validator().validate(report)
    assert report["plan"]["host"]["executable"] == str(host)
    assert report["plan"]["python"]["executable"] == _lexical_python_executable()


def test_preflight_missing_token_returns_an_honest_context_preserving_blocker(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.delenv("ADOBEPY_TOKEN", raising=False)
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    assert (
        run_install_lifecycle(
            Namespace(
                command="install",
                json=True,
                yes=False,
                dry_run=True,
                dcc_path=str(host),
                python=sys.executable,
            )
        )
        == 10
    )

    report = json.loads(capsys.readouterr().out)
    assert report["next_steps"] == []
    assert report["blocker"]["reason"] == "operator_broker_token_required"
    assert report["blocker"]["configuration"] == "ADOBEPY_TOKEN"
    assert report["blocker"]["continuation_command"] == [
        "dcc-mcp-photoshop",
        "install",
        "--json",
        "--dcc-path",
        str(host.resolve()),
        "--python",
        _lexical_python_executable(),
        "--dry-run",
    ]


def test_verify_stops_at_target_import_before_photoshop_rpc(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "import-order-token")
    state_dir = tmp_path / "state"
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    def fake_run(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text("bridge", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    live_broker, live_photoshop, process_probe = _bound_runtime_probes(host, state_dir)

    install_args = Namespace(
        command="install",
        json=True,
        yes=True,
        dry_run=False,
        dcc_path=str(host),
        python=sys.executable,
    )
    assert (
        run_install_lifecycle(
            install_args,
            external_runner=fake_run,
            broker_probe=live_broker,
            photoshop_probe=live_photoshop,
            process_probe=process_probe,
        )
        == 0
    )
    capsys.readouterr()

    photoshop_calls: list[bool] = []

    def must_not_probe_photoshop(*_):
        photoshop_calls.append(True)
        return {"ok": True}

    verify_args = Namespace(command="verify", json=True, yes=False, dry_run=False, dcc_path="", python="")
    exit_code = run_install_lifecycle(
        verify_args,
        python_probe=lambda *_: {"ok": False},
        broker_probe=live_broker,
        photoshop_probe=must_not_probe_photoshop,
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 40
    assert report["verify"]["failure_stage"] == "target_import"
    assert photoshop_calls == []


def test_external_installer_secret_output_is_discarded_before_commit(tmp_path: Path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state_dir = tmp_path / "state"
    secret = "external-output-secret"
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", secret)
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state_dir))

    def leaking_runner(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text("bridge", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, secret, "")

    exit_code = run_install_lifecycle(
        Namespace(
            command="install",
            json=True,
            yes=True,
            dry_run=False,
            dcc_path=str(host),
            python=sys.executable,
        ),
        external_runner=leaking_runner,
    )

    stdout = capsys.readouterr().out
    assert exit_code == 30
    assert secret not in stdout
    assert not (state_dir / "bridge").exists()
    assert not (state_dir / "receipts" / "photoshop.json").exists()


def _probe_command_carries_host(command: list[str], host: Path) -> bool:
    """Assert the probe carries the host path in the command text, never as a trailing argument.

    `powershell -Command <script> <arg>` leaves `$args` empty and runs the trailing argument as its
    own statement, so a path appended after the script never reaches the probe.
    """
    resolved = str(host.resolve())
    return len(command) > 1 and command[-2] == "-Command" and resolved in command[-1]


def test_windows_probe_passes_the_host_inside_the_command_text(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    host = tmp_path / "Adobe Photoshop 2024" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"signed-product-bytes")
    commands: list[list[str]] = []

    def recording_probe(command, **_kwargs):
        commands.append(list(command))
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                {
                    "status": "Valid",
                    "subject": "CN=Adobe Inc., O=Adobe Inc., C=US",
                    "company": "Adobe Inc.",
                    "product": "Adobe Photoshop",
                    "product_version": "26.4.0.0",
                }
            ),
            "",
        )

    attest_photoshop_executable(host, platform_name="Windows", runner=recording_probe)

    assert len(commands) == 1
    assert _probe_command_carries_host(commands[0], host)
    # Nothing may follow the script: a trailing argument would be executed as its own statement.
    assert commands[0][-4:] == ["-NoProfile", "-NonInteractive", "-Command", commands[0][-1]]
    assert len(commands[0]) == 5


def test_windows_probe_quotes_a_host_path_containing_an_apostrophe(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    host = tmp_path / "Adobe's Photoshop 2024" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"signed-product-bytes")
    commands: list[list[str]] = []

    def recording_probe(command, **_kwargs):
        commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, "{}", "")

    attest_photoshop_executable(host, platform_name="Windows", runner=recording_probe)

    assert "'" + str(host.resolve()).replace("'", "''") + "'" in commands[0][-1]


def test_windows_probe_runs_a_real_powershell_with_the_host_path(tmp_path: Path) -> None:
    """Exercise the real probe end to end so argument-passing regressions cannot hide behind doubles."""
    if os.name != "nt":
        pytest.skip("the live Authenticode probe is Windows-only")

    from dcc_mcp_photoshop.install_discovery import _windows_host_identity

    control_target = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "notepad.exe"
    try:
        control = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"[string](Get-AuthenticodeSignature -LiteralPath '{control_target}').Status",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        control = None
    if control is None or control.returncode != 0 or not (control.stdout or "").strip():
        pytest.skip("this host cannot evaluate Authenticode signatures")

    host = tmp_path / "Adobe Photoshop 2024" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"signed-product-bytes")
    commands: list[list[str]] = []

    def live_runner(command, **_kwargs):
        commands.append(list(command))
        return subprocess.run(command, capture_output=True, text=True, timeout=30)

    _identity, reason = _windows_host_identity(host, live_runner)

    assert _probe_command_carries_host(commands[0], host)
    # With the path inlined the probe reaches a decision and reports the status it saw. The broken
    # form surfaced as "unusable metadata" because `$args[0]` was null.
    assert reason is not None
    assert "unusable metadata" not in reason, reason


def test_windows_host_attestation_uses_signed_product_metadata_not_the_filename(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    host = tmp_path / "Adobe Photoshop 2024" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"signed-product-bytes")

    def valid_probe(command, **_kwargs):
        assert _probe_command_carries_host(command, host)
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                {
                    "status": "Valid",
                    "subject": "CN=Adobe Inc., O=Adobe Inc., C=US",
                    "company": "Adobe Inc.",
                    "product": "Adobe Photoshop",
                    "product_version": "26.4.0.0",
                }
            ),
            "",
        )

    identity = attest_photoshop_executable(host, platform_name="Windows", runner=valid_probe)

    assert identity is not None
    assert identity["version"] == "26.4.0.0"
    assert identity["product"] == "Adobe Photoshop"
    assert identity["publisher"] == "Adobe Inc."

    def wrong_signer(command, **_kwargs):
        payload = {
            "status": "Valid",
            "subject": "CN=Example Corp., O=Example Corp.",
            "company": "Adobe Inc.",
            "product": "Adobe Photoshop",
            "product_version": "26.4.0.0",
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    assert attest_photoshop_executable(host, platform_name="Windows", runner=wrong_signer) is None

    def spoofed_signer_name(command, **_kwargs):
        payload = {
            "status": "Valid",
            "subject": "CN=Not Adobe Inc. Support, O=Example Corp.",
            "company": "Adobe Inc.",
            "product": "Adobe Photoshop",
            "product_version": "26.4.0.0",
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    assert attest_photoshop_executable(host, platform_name="Windows", runner=spoofed_signer_name) is None


def _repackaged_probe(payload: dict[str, str]):
    def probe(command, **_kwargs):
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    return probe


_REPACKAGED_HOST = {
    "status": "HashMismatch",
    "subject": "CN=Adobe Inc., OU=Photoshop, Bridge, O=Adobe Inc.",
    "company": "Adobe Inc.",
    "product": "Adobe Photoshop 2025",
    "product_version": "26.10.0",
}


def test_repackaged_host_is_rejected_without_an_operator_opt_in(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    host = tmp_path / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"repackaged-product-bytes")

    assert (
        attest_photoshop_executable(host, platform_name="Windows", runner=_repackaged_probe(_REPACKAGED_HOST)) is None
    )


def test_repackaged_host_is_accepted_only_with_an_operator_opt_in(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    host = tmp_path / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"repackaged-product-bytes")

    identity = attest_photoshop_executable(
        host,
        platform_name="Windows",
        runner=_repackaged_probe(_REPACKAGED_HOST),
        allow_unverified=True,
    )

    assert identity is not None
    assert identity["signature"] == "authenticode_hash_mismatch"
    assert identity["signature_status"] == "HashMismatch"
    assert identity["version"] == "26.10.0"
    assert identity["product"] == "Adobe Photoshop 2025"


def test_unsigned_and_untrusted_hosts_are_never_accepted(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    host = tmp_path / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"unsigned-product-bytes")

    for status in ("NotSigned", "UnknownError", "InvalidSignature", "", None):
        payload = dict(_REPACKAGED_HOST, status=status)
        assert attest_photoshop_executable(host, platform_name="Windows", runner=_repackaged_probe(payload)) is None
        assert (
            attest_photoshop_executable(
                host,
                platform_name="Windows",
                runner=_repackaged_probe(payload),
                allow_unverified=True,
            )
            is None
        )


def test_repackaged_host_with_foreign_product_metadata_is_rejected(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    host = tmp_path / "portable_photoshop" / "26.10" / "bin" / "Photoshop.exe"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"repackaged-product-bytes")

    forged = dict(_REPACKAGED_HOST, product="Photo Editor Pro", company="Example Corp.")

    assert (
        attest_photoshop_executable(
            host,
            platform_name="Windows",
            runner=_repackaged_probe(forged),
            allow_unverified=True,
        )
        is None
    )


def test_host_attestation_rejects_zero_byte_and_symlink_spoofs(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    zero = tmp_path / "Adobe Photoshop 2025" / "Photoshop.exe"
    zero.parent.mkdir(parents=True)
    zero.write_bytes(b"")
    assert attest_photoshop_executable(zero, platform_name="Windows") is None

    target = tmp_path / "real.exe"
    target.write_bytes(b"not-adobe")
    link = tmp_path / "Adobe Photoshop 2026" / "Photoshop.exe"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation is unavailable on this Windows test host")
    assert attest_photoshop_executable(link, platform_name="Windows") is None


def test_macos_host_attestation_binds_info_plist_and_adobe_team(tmp_path: Path) -> None:
    import plistlib

    from dcc_mcp_photoshop.install_discovery import attest_photoshop_executable

    bundle = tmp_path / "Adobe Photoshop 2025.app"
    host = bundle / "Contents" / "MacOS" / "Adobe Photoshop 2025"
    host.parent.mkdir(parents=True)
    host.write_bytes(b"signed-macos-product")
    info = bundle / "Contents" / "Info.plist"
    with info.open("wb") as stream:
        plistlib.dump(
            {
                "CFBundleIdentifier": "com.adobe.Photoshop",
                "CFBundleName": "Adobe Photoshop 2025",
                "CFBundleExecutable": host.name,
                "CFBundleShortVersionString": "26.1.0",
            },
            stream,
        )

    def codesign_probe(command, **_kwargs):
        if "--verify" in command:
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(
            command,
            0,
            "",
            "Identifier=com.adobe.Photoshop\nTeamIdentifier=JQ525L2MZD\nAuthority=Developer ID Application: Adobe Inc.\n",
        )

    identity = attest_photoshop_executable(host, platform_name="Darwin", runner=codesign_probe)
    assert identity is not None
    assert identity["version"] == "26.1.0"
    assert identity["bundle_identifier"] == "com.adobe.Photoshop"
    assert identity["team_identifier"] == "JQ525L2MZD"

    def wrong_team(command, **_kwargs):
        if "--verify" in command:
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(
            command,
            0,
            "",
            "Identifier=com.adobe.Photoshop\nTeamIdentifier=EVILTEAM\nAuthority=Example Corp.\n",
        )

    assert attest_photoshop_executable(host, platform_name="Darwin", runner=wrong_team) is None


def test_self_authored_adobepy_manifest_cannot_authenticate_arbitrary_cli(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_planning import _adobepy_cli_identity

    attacker_cli = _fake_adobepy_cli(tmp_path)

    assert _adobepy_cli_identity(attacker_cli) is None


def test_declared_adobepy_floor_cli_matches_the_official_checksum_release() -> None:
    from dcc_mcp_photoshop.install_planning import _adobepy_cli_identity

    selected = os.environ.get("DCC_MCP_PHOTOSHOP_ADOBEPY_FLOOR_CLI")
    if not selected:
        pytest.skip("official adobepy CLI floor is supplied by the pinned CI job")

    identity = _adobepy_cli_identity(Path(selected))

    assert identity is not None
    assert identity["bytes"] == 4_945_920
    assert identity["sha256"] == "5ab96c36a913bd39a30af5d77ee3af17e5e080a50d1a27823be97a4eee67bf0d"
    assert identity["manifest_bytes"] == 815
    assert identity["manifest_sha256"] == "9a19ef5517e570070f20d95d876dd68c5cc6f0073c04a0855e2b7f095060713a"
    assert identity["release_asset_sha256"] == ("b7c4923b474f01447f6f05666a8bd48c0beb4e0b7409b2842e1b506d1f12b48a")


def test_stage_bridge_rejects_adobepy_cli_replacement_before_execution(tmp_path: Path) -> None:
    from dcc_mcp_photoshop.install_io import stage_bridge

    bundle = tmp_path / "adobepy-0.12.0-windows-x64"
    executable = bundle / "bin" / "adobepy.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"official-cli")
    manifest = bundle / "package-manifest.json"
    manifest.write_text("official-manifest", encoding="utf-8")
    expected_identity = {
        "executable": str(executable.resolve()),
        "bytes": len(b"official-cli"),
        "sha256": hashlib.sha256(b"official-cli").hexdigest(),
        "manifest_path": str(manifest.resolve()),
        "manifest_bytes": len(b"official-manifest"),
        "manifest_sha256": hashlib.sha256(b"official-manifest").hexdigest(),
        "provenance": "official_checksum_release",
    }
    executable.write_bytes(b"replaced-cli")
    calls = []

    staging, error = stage_bridge(
        executable=executable,
        expected_identity=expected_identity,
        state_dir=tmp_path / "state",
        token="secret",
        runner=lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    assert staging is None
    assert error == "adobepy CLI identity changed before bridge staging"
    assert calls == []


def test_runtime_failure_returns_honest_uxp_bootstrap_blocker_not_doctor_loop(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    host = tmp_path / "Adobe Photoshop 2025" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2025")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"signed-host-test-double")
    adobepy_cli = _fake_adobepy_cli(tmp_path)
    state = tmp_path / "state"
    monkeypatch.setenv("ADOBEPY_CLI", str(adobepy_cli))
    monkeypatch.setenv("ADOBEPY_TOKEN", "runtime-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(state))

    def fake_run(command, *, env, capture_output, text, timeout):
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text("bridge", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    exit_code = run_install_lifecycle(
        Namespace(command="install", json=True, yes=True, dry_run=False, dcc_path=str(host), python=sys.executable),
        external_runner=fake_run,
        broker_probe=lambda *_: {"ok": False, "error_type": "broker_unavailable"},
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 50
    assert report["next_steps"] == []
    assert report["blocker"]["reason"] == "bounded_photoshop_uxp_bootstrap_unavailable"
    assert report["blocker"]["dependency_issue"].endswith("/dcc-mcp/adobepy/issues/67")
    assert report["blocker"]["continuation_command"] == ["dcc-mcp-photoshop", "verify", "--json"]


def test_repeated_absent_uninstall_is_a_schema_valid_successful_noop(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))
    args = Namespace(command="uninstall", json=True, yes=True, dry_run=False, dcc_path="", python="")

    for _ in range(2):
        assert run_install_lifecycle(args) == 0
        report = json.loads(capsys.readouterr().out)
        _canonical_install_validator().validate(report)
        assert report["status"] == "ok"
        assert report["installed_state"] == "fresh"
        assert report["receipt_path"] is None
        assert report["steps"][-1] == {"id": "uninstall", "status": "not_installed"}


# --- adobepy CLI resolution: official binary first, `python -m adobe` as fallback ---

# A synthetic release row for the checksum table. Using an injected row keeps these
# tests independent of the host platform: _adobepy_platform_key() is None on macOS and
# Linux, so the real table has no rows there and the CLI branch is unreachable.
_SYNTHETIC_PLATFORM = "test-runtime"


def _synthetic_bundle(root: Path, version: str = "0.12.0", payload: bytes = b"official-release-bytes") -> Path:
    """Build a bundle laid out exactly like an extracted official release."""
    bundle = root / f"adobepy-{version}-{_SYNTHETIC_PLATFORM}"
    # Match the real bundle layout: Windows releases ship `adobepy.exe`, POSIX ships `adobepy`.
    cli_name = "adobepy.exe" if os.name == "nt" else "adobepy"
    executable = bundle / "bin" / cli_name
    executable.parent.mkdir(parents=True)
    executable.write_bytes(payload)
    # shutil.which() only reports files with an execute bit, and PATH lookup is what this
    # helper's callers exercise. Windows ignores the bit; POSIX needs it.
    executable.chmod(0o755)
    (bundle / "package-manifest.json").write_text(
        json.dumps(
            {
                "name": "adobepy",
                "version": version,
                "runtime": _SYNTHETIC_PLATFORM,
                "includes": [f"bin/{cli_name}"],
            }
        ),
        encoding="utf-8",
    )
    return executable


def _synthetic_release_row(executable: Path, payload: bytes = b"official-release-bytes") -> dict[str, Any]:
    """Return a release row whose digests match the given bundle."""
    manifest_path = executable.parent.parent / "package-manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    return {
        "asset_name": "adobepy-test-runtime.zip",
        "asset_sha256": "0" * 64,
        "release_url": "https://github.com/dcc-mcp/adobepy/releases/tag/adobepy-v0.12.0",
        "cli_name": executable.name,
        "cli_bytes": len(payload),
        "cli_sha256": hashlib.sha256(payload).hexdigest(),
        "manifest_bytes": len(manifest_bytes),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }


def _module_identity(interpreter: Path, version: str = "0.13.0") -> dict[str, Any]:
    """Build the identity a wheel-only install would resolve.

    Mirrors production, which records the interpreter *as selected*. A POSIX venv's
    ``bin/python`` resolves to the base interpreter, which cannot import a package
    installed only into that venv.
    """
    selected = interpreter.absolute()
    return {
        "executable": str(selected),
        "version": version,
        "runtime": _SYNTHETIC_PLATFORM,
        "module": "adobe",
        "entry_point": "adobe.__main__",
        "command_prefix": [str(selected), "-m", "adobe"],
        "bytes": None,
        "sha256": None,
        "manifest_path": None,
        "manifest_bytes": None,
        "manifest_sha256": None,
        "release_asset": None,
        "release_asset_sha256": None,
        "release_url": None,
        "provenance": "python_module_entry_point",
    }


def _target_import_probe(adobepy_version: str):
    """Stand in for the real import probe at a chosen installed adobepy version."""

    def _probe(executable: str, timeout: float) -> dict[str, Any]:
        return {
            "ok": True,
            "python_executable": str(Path(executable).resolve()),
            "modules": {
                "adapter": {
                    "distribution": "dcc-mcp-photoshop",
                    "owned": True,
                    "version": "0.1.40",
                    "module_path": __file__,
                },
                "core": {
                    "distribution": "dcc-mcp-core",
                    "owned": True,
                    "version": "0.22.2",
                    "module_path": __file__,
                },
                "adobepy": {
                    "distribution": "adobepy",
                    "owned": True,
                    "version": adobepy_version,
                    "module_path": __file__,
                },
            },
            "core_schema": {
                "id": INSTALL_SOP_SCHEMA_ID,
                "record_owned": True,
                "size": 4_899,
                "sha256": "2b3a8a101384a5163c7569c4a2b0de6586c672c5ee291735f94334a33b7d37a0",
            },
        }

    return _probe


def test_adobepy_version_floor_admits_the_pinned_runtime_and_newer() -> None:
    assert satisfies_adobepy_floor("0.12.0") is True
    assert satisfies_adobepy_floor("0.13.0") is True
    assert satisfies_adobepy_floor("0.11.3") is False
    assert satisfies_adobepy_floor("0.6.2") is False
    assert satisfies_adobepy_floor("0.5.2") is False
    assert satisfies_adobepy_floor("") is False
    assert satisfies_adobepy_floor("not-a-version") is False
    # The exact pin still names the official release bundle the checksum table authenticates.
    assert satisfies_adobepy_specifier("0.12.0") is True
    assert satisfies_adobepy_specifier("0.13.0") is False


def test_missing_adobepy_cli_names_the_release_asset_and_the_wheel_entry_point(tmp_path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2024" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2024")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    from dcc_mcp_photoshop import install_planning

    monkeypatch.setattr(install_planning, "_adobepy_module_identity", lambda *_args, **_kwargs: None)
    monkeypatch.delenv("ADOBEPY_CLI", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    monkeypatch.setenv("ADOBEPY_TOKEN", "wheel-only-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    exit_code = run_install_lifecycle(
        Namespace(command="install", json=True, yes=True, dry_run=True, dcc_path=str(host), python=sys.executable)
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 20
    assert report["verify"]["failure_stage"] == "acquire"
    reason = report["verify"]["failure_reason"]
    # A bare FileNotFoundError is no longer acceptable: the operator needs a URL and a
    # next command. Only Windows x64 has a published bundle row, so the hint names the
    # asset plus ADOBEPY_CLI there and the releases page on other platforms.
    assert "https://github.com/dcc-mcp/adobepy/releases" in reason
    assert "python -m adobe doctor" in reason
    assert "0.12.0" in reason
    if os.name == "nt" and platform.machine().lower() in {"amd64", "x86_64"}:
        assert "adobepy-0.12.0-windows-x64.zip" in reason
        assert "ADOBEPY_CLI" in reason


def test_official_cli_on_path_is_preferred_without_adobepy_cli_env(tmp_path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2024" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2024")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    from dcc_mcp_photoshop import install_planning

    payload = b"path-release-bytes"
    on_path = _synthetic_bundle(tmp_path / "on-path", payload=payload)
    row = _synthetic_release_row(on_path, payload)
    seen: list[Path | None] = []
    real_cli_identity = install_planning._adobepy_cli_identity

    def recording_cli_identity(path: Path | None):
        seen.append(path)
        return real_cli_identity(path)

    # Inject a platform row so the CLI branch is exercised everywhere: _adobepy_platform_key()
    # is None on macOS and Linux, where the real table has no rows at all.
    monkeypatch.setattr(install_planning, "_adobepy_cli_rows", lambda: [("0.12.0", _SYNTHETIC_PLATFORM, row)])
    monkeypatch.setattr(install_planning, "_adobepy_cli_identity", recording_cli_identity)
    monkeypatch.delenv("ADOBEPY_CLI", raising=False)
    monkeypatch.setenv("PATH", str(on_path.parent))
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD" if os.name == "nt" else "")
    monkeypatch.setenv("ADOBEPY_TOKEN", "path-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    run_install_lifecycle(
        Namespace(command="install", json=True, yes=True, dry_run=True, dcc_path=str(host), python=sys.executable)
    )
    report = json.loads(capsys.readouterr().out)

    assert report["plan"]["bridge"]["installer"] == str(on_path.resolve())
    assert report["plan"]["bridge"]["installer_provenance"] == "official_checksum_release"
    assert seen and seen[0] is not None


def test_wheel_only_install_falls_back_to_python_m_adobe(tmp_path, monkeypatch, capsys) -> None:
    host = tmp_path / "Adobe Photoshop 2024" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2024")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    from dcc_mcp_photoshop import install_planning

    monkeypatch.setattr(
        install_planning, "_adobepy_module_identity", lambda interpreter, _version: _module_identity(interpreter)
    )
    monkeypatch.delenv("ADOBEPY_CLI", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    monkeypatch.setenv("ADOBEPY_TOKEN", "wheel-only-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    exit_code = run_install_lifecycle(
        Namespace(command="install", json=True, yes=True, dry_run=True, dcc_path=str(host), python=sys.executable)
    )
    report = json.loads(capsys.readouterr().out)

    _canonical_install_validator().validate(report)
    assert exit_code == 0
    bridge = report["plan"]["bridge"]
    assert bridge["installer_provenance"] == "python_module_entry_point"
    assert bridge["installer_module"] == "adobe"
    # Expect the interpreter *as selected*: a POSIX venv's bin/python resolves to a base
    # interpreter that cannot import venv-only packages. Compare case-insensitively
    # because hostedtoolcache's sys.executable differs in case from the absolute path.
    assert [part.replace("\\", "/").lower() for part in bridge["installer_command"]] == [
        str(Path(sys.executable).absolute()).replace("\\", "/").lower(),
        "-m",
        "adobe",
        "install-bridge",
        "photoshop",
        "--dest",
        "<staging>",
        "--json",
    ]


def test_configured_adobepy_cli_never_falls_back_to_the_module_surface(tmp_path, monkeypatch, capsys) -> None:
    """An explicit pin is authoritative: it is never downgraded to the module path."""
    host = tmp_path / "Adobe Photoshop 2024" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2024")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")
    from dcc_mcp_photoshop import install_planning

    module_calls: list[Path] = []

    def spy_module_identity(interpreter: Path, _version: str | None):
        module_calls.append(interpreter)
        return _module_identity(interpreter)

    monkeypatch.setattr(install_planning, "_adobepy_module_identity", spy_module_identity)
    # Deliberately not laid out as an extracted release bundle, so the CLI branch cannot
    # verify it (the autouse test double only stands in for a real `bin/adobepy`).
    untrusted = tmp_path / "adobepy-somewhere-else"
    untrusted.write_bytes(b"not the official release")
    monkeypatch.setenv("ADOBEPY_CLI", str(untrusted))
    monkeypatch.setenv("ADOBEPY_TOKEN", "wheel-only-token")
    monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state"))

    exit_code = run_install_lifecycle(
        Namespace(command="install", json=True, yes=True, dry_run=True, dcc_path=str(host), python=sys.executable)
    )
    report = json.loads(capsys.readouterr().out)

    assert exit_code == 20
    assert report["verify"]["failure_stage"] == "acquire"
    assert module_calls == []
    assert "ADOBEPY_CLI is set" in report["verify"]["failure_reason"]


def test_adobepy_cli_release_identity_rejects_substituted_bytes(tmp_path: Path) -> None:
    """The checksum comparison really runs; a substituted binary is rejected."""
    from dcc_mcp_photoshop.install_planning import _adobepy_cli_release_identity

    payload = b"official-release-bytes"
    executable = _synthetic_bundle(tmp_path, payload=payload)
    row = _synthetic_release_row(executable, payload)

    assert _adobepy_cli_release_identity(executable, "0.12.0", _SYNTHETIC_PLATFORM, row) is not None

    executable.write_bytes(b"tampered-release-bytes")
    assert _adobepy_cli_release_identity(executable, "0.12.0", _SYNTHETIC_PLATFORM, row) is None


def test_official_cli_is_kept_when_the_sdk_version_is_newer(tmp_path: Path, monkeypatch) -> None:
    """Raising the SDK must not silently discard an official binary."""
    from dcc_mcp_photoshop import install_planning

    executable = _synthetic_bundle(tmp_path)
    row = _synthetic_release_row(executable)
    monkeypatch.setattr(install_planning, "_adobepy_cli_rows", lambda: [("0.12.0", _SYNTHETIC_PLATFORM, row)])

    def fail_module_identity(interpreter: Path, _version: str | None):
        raise AssertionError("an official CLI must be used, not the module fallback")

    monkeypatch.setattr(install_planning, "_adobepy_module_identity", fail_module_identity)

    for configured, on_path in ((executable, None), (None, str(executable))):
        identity = install_planning.resolve_adobepy_installer(
            configured=configured, interpreter=Path(sys.executable), sdk_version="0.13.0", on_path=on_path
        )
        assert identity is not None
        assert identity["provenance"] == "official_checksum_release"
        assert identity["version"] == "0.12.0"


def test_report_accepts_an_official_cli_with_a_newer_sdk(tmp_path: Path, monkeypatch) -> None:
    """Report-level guard for the floor decision.

    The acquire branch judges the installed SDK by floor, not by exact pin, so an
    official CLI stays usable after the SDK is raised. Without this test that decision
    is unprotected: reintroducing the exact pin makes the combination fail with
    "adobepy ==0.12.0 is required" while the operator has done nothing wrong.
    """
    from dcc_mcp_photoshop import install_planning

    host = tmp_path / "Adobe Photoshop 2024" / ("Photoshop.exe" if os.name == "nt" else "Adobe Photoshop 2024")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"")

    executable = _synthetic_bundle(tmp_path / "official")
    for sdk_version in ("0.12.0", "0.13.0"):
        monkeypatch.setattr(
            install_planning,
            "_adobepy_cli_rows",
            lambda: [("0.12.0", _SYNTHETIC_PLATFORM, _synthetic_release_row(executable))],
        )
        monkeypatch.setattr(install_planning, "probe_target_import", _target_import_probe(sdk_version))
        monkeypatch.setenv("ADOBEPY_CLI", str(executable))
        monkeypatch.setenv("ADOBEPY_TOKEN", "official-cli-token")
        monkeypatch.setenv("DCC_MCP_PHOTOSHOP_INSTALL_STATE_DIR", str(tmp_path / "state" / sdk_version))

        report, exit_code = install_planning.build_install_report(
            verb="install", dcc_path=str(host), python=sys.executable, dry_run=True
        )

        bridge = report["plan"]["bridge"]
        assert exit_code == 0, (sdk_version, report["verify"]["failure_reason"])
        # A dry-run always reports not_installed; the regression being guarded against is
        # an `acquire` rejection, which is what exit 20 would mean.
        assert report["verify"]["failure_stage"] == "not_installed", (
            sdk_version,
            report["verify"]["failure_reason"],
        )
        assert bridge["installer_provenance"] == "official_checksum_release"
        assert bridge["installer_version"] == "0.12.0"


def test_module_identity_records_the_selected_interpreter_not_its_link_target(tmp_path: Path, monkeypatch) -> None:
    """A POSIX venv's bin/python is a symlink to a base that cannot see venv packages.

    Recording the resolved target would probe one interpreter and then execute another
    that cannot import the module. This test simulates that layout so the guard holds
    on every platform, including Windows, where resolve() happens to be a no-op.
    """
    from dcc_mcp_photoshop import install_planning

    base = tmp_path / "base-python"
    base.write_bytes(b"base interpreter")
    base.chmod(0o755)
    venv = tmp_path / "venv-python"
    try:
        venv.symlink_to(base)
    except (OSError, NotImplementedError):  # pragma: no cover - Windows without privileges
        pytest.skip("symlinks are unavailable on this runner")

    monkeypatch.setattr(install_planning, "adobepy_module_available", lambda _interpreter: True)
    identity = install_planning._adobepy_module_identity(venv, "0.13.0")

    assert identity is not None
    assert identity["executable"] == str(venv.absolute())
    assert identity["command_prefix"][0] == str(venv.absolute())
    # The link target must not be what gets executed.
    assert identity["executable"] != str(base.resolve())

    # The staging re-check must compare the same selected path, or it would accept an
    # identity built for the venv and then execute the base interpreter that cannot see
    # it. Drive it through stage_bridge so the guard is exercised on the real path.
    from dcc_mcp_photoshop import install_io
    from dcc_mcp_photoshop.install_io import stage_bridge

    commands: list[list[str]] = []

    def fake_run(command, *, env, capture_output, text, timeout):
        commands.append(list(command))
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    monkeypatch.setattr(install_io, "adobepy_module_available", lambda _interpreter: True)
    staging, error = stage_bridge(
        executable=venv,
        expected_identity=identity,
        state_dir=tmp_path / "state",
        token="venv-token",
        runner=fake_run,
    )

    assert error is None, error
    assert staging is not None
    assert commands and commands[0][0] == str(venv.absolute())
    # The base interpreter must never be what runs.
    assert commands[0][0] != str(base.resolve())

    # Decisive: the link target is a different interpreter and must be rejected. If the
    # re-check compared resolved paths instead of selected ones, both would collapse to
    # the same path and this would wrongly succeed.
    staging, error = stage_bridge(
        executable=base,
        expected_identity=identity,
        state_dir=tmp_path / "state",
        token="venv-token",
        runner=lambda *args, **kwargs: pytest.fail("the link target must not be executed"),
    )
    assert staging is None
    assert error == "adobepy CLI identity changed before bridge staging"


def test_unverifiable_platform_falls_through_to_the_module_surface(tmp_path: Path, monkeypatch) -> None:
    """With no published row nothing can be verified, so the fallback stays reachable."""
    from dcc_mcp_photoshop import install_planning

    any_executable = tmp_path / "adobepy"
    any_executable.write_bytes(b"someone's build")
    any_executable.chmod(0o755)
    monkeypatch.setattr(install_planning, "_adobepy_cli_rows", lambda: [])
    # Make the module surface resolvable so the assertion is about fall-through, not
    # about whether this runner happens to have `adobe` installed. Patch the symbol
    # where _adobepy_module_identity looks it up.
    monkeypatch.setattr(install_planning, "adobepy_module_available", lambda _interpreter: True)

    identity = install_planning.resolve_adobepy_installer(
        configured=None,
        interpreter=Path(sys.executable),
        sdk_version="0.13.0",
        on_path=str(any_executable),
    )

    assert identity is not None, "an unverifiable PATH executable must not block the fallback"
    assert identity["provenance"] == "python_module_entry_point"
    assert identity["version"] == "0.13.0"

    # An explicit pin stays authoritative even when nothing can be verified.
    assert (
        install_planning.resolve_adobepy_installer(
            configured=any_executable, interpreter=Path(sys.executable), sdk_version="0.13.0"
        )
        is None
    )


def test_adobepy_module_probe_does_not_expose_the_broker_token(tmp_path: Path, monkeypatch) -> None:
    """The probe imports the `adobe` package, so it must not inherit ADOBEPY_TOKEN."""
    from dcc_mcp_photoshop import install_io

    captured: list[dict[str, str]] = []

    def fake_run(command, **kwargs):
        captured.append(kwargs.get("env", {}))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(install_io.subprocess, "run", fake_run)
    monkeypatch.setenv("ADOBEPY_TOKEN", "super-secret-bridge-token")

    assert install_io.adobepy_module_available(Path(sys.executable)) is True
    assert captured and "ADOBEPY_TOKEN" not in captured[0]


def test_stage_bridge_invokes_python_m_adobe_for_the_wheel_only_surface(tmp_path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_io
    from dcc_mcp_photoshop.install_io import stage_bridge

    identity = _module_identity(Path(sys.executable))
    # The runner below stands in for the entry point; the identity guard is covered by
    # test_stage_bridge_refuses_the_wheel_only_surface_when_the_entry_point_vanishes.
    monkeypatch.setattr(install_io, "adobepy_module_available", lambda _interpreter: True)
    commands: list[list[str]] = []

    def fake_run(command, *, env, capture_output, text, timeout):
        commands.append(list(command))
        destination = Path(command[command.index("--dest") + 1])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "manifest.json").write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, _bridge_stage_receipt(command), "")

    staging, error = stage_bridge(
        executable=Path(identity["executable"]),
        expected_identity=identity,
        state_dir=tmp_path / "state",
        token="wheel-only-token",
        runner=fake_run,
    )

    assert error is None, error
    assert staging is not None
    assert commands and commands[0][:5] == [
        identity["executable"],
        "-m",
        "adobe",
        "install-bridge",
        "photoshop",
    ]
    assert "--json" in commands[0]
    assert (staging / "adobepy.config.js").is_file()


def test_stage_bridge_refuses_the_wheel_only_surface_when_the_entry_point_vanishes(tmp_path, monkeypatch) -> None:
    from dcc_mcp_photoshop import install_io
    from dcc_mcp_photoshop.install_io import stage_bridge

    identity = _module_identity(Path(sys.executable))
    monkeypatch.setattr(install_io, "adobepy_module_available", lambda _interpreter: False)

    def fail_run(command, *, env, capture_output, text, timeout):  # pragma: no cover - must not run
        raise AssertionError("bridge staging must not execute without a proven entry point")

    staging, error = stage_bridge(
        executable=Path(identity["executable"]),
        expected_identity=identity,
        state_dir=tmp_path / "state",
        token="wheel-only-token",
        runner=fail_run,
    )

    assert staging is None
    assert error == "adobepy CLI identity changed before bridge staging"


def test_stage_bridge_failure_carries_the_installer_remediation(tmp_path, monkeypatch) -> None:
    """A wheel-only install fails on missing templates; that reason must reach the report."""
    from dcc_mcp_photoshop import install_io
    from dcc_mcp_photoshop.install_io import stage_bridge

    identity = _module_identity(Path(sys.executable))
    monkeypatch.setattr(install_io, "adobepy_module_available", lambda _interpreter: True)
    remediation = (
        "adobepy bridge templates not found.\n"
        "probed: wheel bridge assets (not bundled in this install)\n"
        "install the runtime bundle published at https://github.com/dcc-mcp/adobepy/releases/latest"
    )

    def fake_run(command, *, env, capture_output, text, timeout):
        return subprocess.CompletedProcess(command, 1, "", remediation)

    staging, error = stage_bridge(
        executable=Path(identity["executable"]),
        expected_identity=identity,
        state_dir=tmp_path / "state",
        token="wheel-only-token",
        runner=fake_run,
    )

    assert staging is None
    assert error is not None
    assert "adobepy bridge staging failed" in error
    assert "adobepy bridge templates not found" in error
    assert "https://github.com/dcc-mcp/adobepy/releases" in error
    assert "wheel-only-token" not in error


def test_stage_bridge_failure_never_echoes_the_token(tmp_path, monkeypatch) -> None:
    """A token echoed back by the installer aborts before any detail is reported."""
    from dcc_mcp_photoshop import install_io
    from dcc_mcp_photoshop.install_io import stage_bridge

    identity = _module_identity(Path(sys.executable))
    monkeypatch.setattr(install_io, "adobepy_module_available", lambda _interpreter: True)
    token = "leaked-bridge-token"

    def fake_run(command, *, env, capture_output, text, timeout):
        return subprocess.CompletedProcess(command, 1, "", f"boom {token}")

    staging, error = stage_bridge(
        executable=Path(identity["executable"]),
        expected_identity=identity,
        state_dir=tmp_path / "state",
        token=token,
        runner=fake_run,
    )

    assert staging is None
    assert error == "adobepy emitted sensitive output; installation stopped"


def test_stage_bridge_failure_bounds_the_reported_detail(tmp_path, monkeypatch) -> None:
    """Upstream detail is folded in for remediation, but never floods the report."""
    from dcc_mcp_photoshop import install_io
    from dcc_mcp_photoshop.install_io import stage_bridge

    identity = _module_identity(Path(sys.executable))
    monkeypatch.setattr(install_io, "adobepy_module_available", lambda _interpreter: True)

    def fake_run(command, *, env, capture_output, text, timeout):
        return subprocess.CompletedProcess(command, 1, "", "boom " + ("x" * 900))

    staging, error = stage_bridge(
        executable=Path(identity["executable"]),
        expected_identity=identity,
        state_dir=tmp_path / "state",
        token="wheel-only-token",
        runner=fake_run,
    )

    assert staging is None
    assert error is not None
    assert error.startswith("adobepy bridge staging failed: boom ")
    assert error.endswith("...")
    assert len(error) < 600

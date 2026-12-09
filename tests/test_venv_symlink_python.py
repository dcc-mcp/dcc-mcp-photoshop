"""Regression tests for interpreter paths that are symlinks inside a venv."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from dcc_mcp_photoshop.install_planning import _venv_safe_python_path as planning_python_path
from dcc_mcp_photoshop.install_verification import _venv_safe_python_path as verification_python_path


@pytest.mark.parametrize("normalize", (planning_python_path, verification_python_path))
def test_venv_python_symlink_stays_inside_venv(tmp_path: Path, normalize) -> None:
    bin_dir = tmp_path / "venv" / ("Scripts" if os.name == "nt" else "bin")
    bin_dir.mkdir(parents=True)
    link = bin_dir / ("python.exe" if os.name == "nt" else "python")
    try:
        os.symlink(sys.executable, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks are unavailable on this host: {exc}")

    normalized = normalize(link)
    assert normalized == link
    assert normalized == normalize(str(link))
    assert normalized != link.resolve()


def test_venv_safe_python_path_normalizes_without_resolving(tmp_path: Path) -> None:
    expected = tmp_path / "venv" / "bin" / "python"
    actual = planning_python_path(tmp_path / "venv" / "bin" / ".." / "bin" / "python")
    assert actual == expected

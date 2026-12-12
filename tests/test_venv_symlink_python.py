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


@pytest.mark.parametrize("normalize", (planning_python_path, verification_python_path))
def test_dotdot_after_symlinked_dir_selects_filesystem_interpreter(tmp_path: Path, normalize) -> None:
    """A ``..`` after a symlinked directory must match OS filesystem resolution.

    With ``alias -> real/child``, the path ``alias/../bin/python`` must resolve
    the same way the OS executes it. On POSIX that follows the symlink and
    selects ``real/bin/python``; a lexical ``normpath`` would collapse to the
    decoy ``bin/python`` and could execute a different interpreter. Windows
    resolves ``..`` lexically, so the OS oracle here is ``realpath`` itself.
    """
    root = tmp_path.resolve()
    real = root / "real"
    real_child = real / "child"
    (real_child / "bin").mkdir(parents=True)
    decoy_dir = root / "bin"
    decoy_dir.mkdir()

    # ``alias/../bin`` OS-resolves to ``real/bin``: the symlink is followed
    # before ``..`` is applied. That is the interpreter the helper must select;
    # a lexical normpath would instead collapse to the decoy at ``root/bin``.
    selected_dir = real / "bin"
    selected_dir.mkdir()
    selected = selected_dir / "python"
    decoy = decoy_dir / "python"
    selected.write_text("selected")
    decoy.write_text("decoy")

    alias = root / "alias"
    try:
        alias.symlink_to(real_child, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"directory symlinks are unavailable on this host: {exc}")

    raw = alias / ".." / "bin" / "python"
    result = normalize(raw)

    # The helper must resolve the parent with filesystem semantics and keep
    # the leaf link, so it agrees with the platform's own resolution.
    assert result == Path(os.path.realpath(str(raw.parent))) / raw.name

    if os.name != "nt":
        # POSIX resolves ``..`` through the symlinked directory to ``real/bin``;
        # a lexical ``normpath`` collapses to the decoy ``bin``. This is the
        # exact regression the reviewer reproduced on Linux CI.
        assert result == selected
        assert result.read_text() == "selected"
        assert result != decoy


@pytest.mark.parametrize("normalize", (planning_python_path, verification_python_path))
def test_two_venv_interpreters_keep_separate_paths(tmp_path: Path, normalize) -> None:
    """Two venvs with the same leaf name must keep distinct resolved paths."""
    root = tmp_path.resolve()
    paths = []
    for name in ("venv-a", "venv-b"):
        bin_dir = root / name / ("Scripts" if os.name == "nt" else "bin")
        bin_dir.mkdir(parents=True)
        leaf = bin_dir / ("python.exe" if os.name == "nt" else "python")
        try:
            leaf.symlink_to(sys.executable)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks are unavailable on this host: {exc}")
        paths.append(normalize(leaf))

    assert paths[0] != paths[1]
    assert paths[0] == root / "venv-a" / ("Scripts" if os.name == "nt" else "bin") / (
        "python.exe" if os.name == "nt" else "python"
    )
    assert paths[1] == root / "venv-b" / ("Scripts" if os.name == "nt" else "bin") / (
        "python.exe" if os.name == "nt" else "python"
    )

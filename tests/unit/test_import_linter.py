"""Import-linter verification: real repo passes, deliberate upward import fails."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _lint_imports_executable() -> str:
    scripts_dir = Path(sys.executable).parent
    for name in ("lint-imports.exe", "lint-imports"):
        candidate = scripts_dir / name
        if candidate.exists():
            return str(candidate)
    return "lint-imports"


def test_architecture_layers_pass() -> None:
    result = subprocess.run(
        [_lint_imports_executable()],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"lint-imports failed:\n{result.stdout}\n{result.stderr}"


def test_deliberate_upward_import_fails(tmp_path: Path) -> None:
    """Copy minimal package tree to tmp_path and inject domain -> guardrails import."""
    pkg_src = REPO_ROOT / "src" / "groww_ops"
    tmp_src = tmp_path / "src" / "groww_ops"
    shutil.copytree(
        pkg_src,
        tmp_src,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copy2(REPO_ROOT / "pyproject.toml", tmp_path / "pyproject.toml")

    # Inject a deliberate upward import: domain importing guardrails
    bad_file = tmp_src / "domain" / "_bad_upward_import.py"
    bad_file.write_text("import groww_ops.guardrails  # noqa: F401\n", encoding="utf-8")

    env = os.environ.copy()
    env["PYTHONPATH"] = str(tmp_path / "src")

    result = subprocess.run(
        [_lint_imports_executable()],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0, (
        "Expected lint-imports to fail on upward domain -> guardrails import"
    )

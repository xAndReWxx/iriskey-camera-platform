"""Planted-violation tests for the sprint gate (P0-T5). Evidence type: synthetic.

Builds a throwaway git repo in a temp dir, so the real repo is never touched.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

GATE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "sprint_gate.py"
_spec = importlib.util.spec_from_file_location("sprint_gate", GATE_PATH)
assert _spec is not None and _spec.loader is not None
gate = importlib.util.module_from_spec(_spec)
sys.modules["sprint_gate"] = gate
_spec.loader.exec_module(gate)

GIT = shutil.which("git")


def _fake_aws_key() -> str:
    # Built at runtime so this source file itself holds no secret-looking literal.
    return "AKIA" + "Z7Q2" * 4


pytestmark = pytest.mark.skipif(GIT is None, reason="git not installed")


def _git(repo: Path, *args: str) -> None:
    # Fixed git executable; arguments are test constants.
    subprocess.run(  # noqa: S603
        [str(GIT), "-c", "user.name=gate-test", "-c", "user.email=gate@test.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        timeout=60,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("data/\n*.npy\n", encoding="utf-8")
    (tmp_path / "app.py").write_text('"""App."""\n', encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "clean")
    return tmp_path


def test_clean_repo_passes_s3_and_s4(repo: Path) -> None:
    assert gate.check_s3(repo).status == "PASS"
    assert gate.check_s4(repo).status == "PASS"


def test_planted_secret_in_working_tree_fails_s3(repo: Path) -> None:
    (repo / "config.py").write_text(f'KEY = "{_fake_aws_key()}"\n', encoding="utf-8")
    result = gate.check_s3(repo)
    assert result.status == "FAIL"
    assert "config.py" in result.detail


def test_secret_removed_but_still_in_history_fails_s3(repo: Path) -> None:
    leaky = repo / "config.py"
    leaky.write_text(f'KEY = "{_fake_aws_key()}"\n', encoding="utf-8")
    _git(repo, "add", "config.py")
    _git(repo, "commit", "-q", "-m", "oops")
    leaky.unlink()
    _git(repo, "commit", "-q", "-am", "remove")
    result = gate.check_s3(repo)
    assert result.status == "FAIL"
    assert "history" in result.detail


def test_secret_in_history_with_invalid_utf8_fails_s3(repo: Path) -> None:
    # Regression for ISSUE-012: invalid UTF-8 in `git log -p` made the history scan skip.
    (repo / "blob.txt").write_bytes(b"\x93\xff not utf-8\n")
    (repo / "notes.md").write_text("plan \U0001f4bb\n", encoding="utf-8")
    leaky = repo / "config.py"
    leaky.write_text(f'KEY = "{_fake_aws_key()}"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "mixed")
    leaky.unlink()
    _git(repo, "commit", "-q", "-am", "remove")
    result = gate.check_s3(repo)
    assert result.status == "FAIL"
    assert "history" in result.detail


def test_secret_added_only_in_merge_commit_fails_s3(repo: Path) -> None:
    # ISSUE-013: content added while resolving a merge was not in `git log -p`.
    _git(repo, "switch", "-q", "-c", "side")
    (repo / "side.py").write_text('"""Side."""\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "side")
    _git(repo, "switch", "-q", "-")
    _git(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
    (repo / "merge_only.py").write_text(f'KEY = "{_fake_aws_key()}"\n', encoding="utf-8")
    _git(repo, "add", "merge_only.py")
    _git(repo, "commit", "-q", "-m", "merge")
    # Delete on disk only (no commit), so the key exists only in the merge commit.
    (repo / "merge_only.py").unlink()
    result = gate.check_s3(repo)
    assert result.status == "FAIL"
    assert "history" in result.detail


def test_force_added_npy_fails_s4(repo: Path) -> None:
    (repo / "data").mkdir()
    (repo / "data" / "x.npy").write_bytes(b"\x93NUMPY")
    _git(repo, "add", "-f", "data/x.npy")
    result = gate.check_s4(repo)
    assert result.status == "FAIL"
    assert "data/x.npy" in result.detail


def test_data_dir_not_ignored_fails_s4(repo: Path) -> None:
    (repo / ".gitignore").write_text("", encoding="utf-8")
    assert gate.check_s4(repo).status == "FAIL"

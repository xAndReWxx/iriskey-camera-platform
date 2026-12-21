"""S7-T3: a subject's data lives in ``subjects/<code>/`` and one command deletes it.

Evidence: synthetic (files in tmp_path; the runner with a fake encoder source).
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_app import _find, _runner
from test_preview_stream import StreamingSource

from iriskey.app.exit_codes import EXIT_OK
from iriskey.app.runner import RunRequest
from iriskey.camera.ownership import CameraLock
from iriskey.sinks.datadir import DataDir, DataDirError, delete_subject, subject_code

POSIX = os.name == "posix"


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    if POSIX:
        root.chmod(0o700)
    return root


def _fill(data: DataDir, subject: str) -> DataDir:
    sub = data.for_subject(subject)
    (sub.root / "burst-1").mkdir()
    (sub.root / "burst-1" / "frames.y").write_bytes(b"x" * 1000)
    (sub.root / "burst-2.partial").mkdir()
    (sub.root / "burst-2.partial" / "frames.jsonl").write_bytes(b"y" * 10)
    (sub.root / "video-1.ts").write_bytes(b"z" * 500)
    return sub


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "S001", "a b", "x" * 33, "-a", ".a", "é", 5])
def test_subject_codes_are_strict(bad: object) -> None:
    with pytest.raises(DataDirError):
        subject_code(bad)


def test_subject_dirs_are_private_and_inside_the_root(data_root: Path) -> None:
    data = DataDir(data_root, reserve_bytes=0, allow_plaintext=True)
    sub = data.for_subject("s001")
    assert sub.root == data_root.resolve() / "subjects" / "s001"
    assert sub.reserve_bytes == 0 and sub.key is data.key
    if POSIX:
        import stat

        for path in (data_root / "subjects", sub.root):
            assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert data.for_subject("s001").root == sub.root  # idempotent


def test_delete_removes_everything_of_one_subject_only(data_root: Path) -> None:
    data = DataDir(data_root, reserve_bytes=0, allow_plaintext=True)
    _fill(data, "s001")
    other = _fill(data, "s002")
    (data_root / "unrelated.ts").write_bytes(b"keep")
    result = delete_subject(data, "s001")
    assert result.found and result.verified
    assert result.files == 3 and result.bytes == 1510
    assert not (data_root / "subjects" / "s001").exists()
    assert len([p for p in other.root.rglob("*") if p.is_file()]) == 3
    assert (data_root / "unrelated.ts").read_bytes() == b"keep"


def test_dry_run_deletes_nothing(data_root: Path) -> None:
    data = DataDir(data_root, reserve_bytes=0, allow_plaintext=True)
    sub = _fill(data, "s001")
    result = delete_subject(data, "s001", dry_run=True)
    assert result.found and result.files == 3 and not result.verified
    assert len([p for p in sub.root.rglob("*") if p.is_file()]) == 3


def test_an_unknown_subject_is_reported_not_an_error(data_root: Path) -> None:
    result = delete_subject(DataDir(data_root, reserve_bytes=0, allow_plaintext=True), "s999")
    assert not result.found and result.files == 0 and result.verified


@pytest.mark.skipif(not POSIX, reason="symlinks")
def test_a_symlink_inside_is_removed_but_never_followed(data_root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").write_bytes(b"keep")
    data = DataDir(data_root, reserve_bytes=0, allow_plaintext=True)
    sub = _fill(data, "s001")
    (sub.root / "link").symlink_to(outside)
    result = delete_subject(data, "s001")
    assert result.verified
    assert (outside / "precious").read_bytes() == b"keep"


@pytest.mark.skipif(not POSIX, reason="symlinks")
def test_a_symlinked_subject_dir_is_refused(data_root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").write_bytes(b"keep")
    (data_root / "subjects").mkdir(mode=0o700)
    (data_root / "subjects" / "s001").symlink_to(outside)
    with pytest.raises(DataDirError, match="symlink"):
        delete_subject(DataDir(data_root, reserve_bytes=0, allow_plaintext=True), "s001")
    assert (outside / "precious").exists()


def test_the_runner_records_a_subject_into_its_folder(tmp_path: Path, data_root: Path) -> None:
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root)
    code = runner.run(RunRequest(seconds=0.4, video=True, stills=1, subject="s001"))
    assert code == EXIT_OK
    name = _find(out, "still_taken")["name"]
    assert (data_root / "subjects" / "s001" / f"{name}.pgm").exists()
    assert not list(data_root.glob("*.ts"))  # nothing outside the subject's folder


# --- CLI --------------------------------------------------------------------------------


def _cli(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("IRISKEY_")}
    return subprocess.run(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "iriskey", "--config", str(config), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )


def _config(tmp_path: Path, data_root: Path) -> Path:
    path = tmp_path / "cfg.yaml"
    path.write_text(
        f"data_dir: '{data_root.as_posix()}'\nkeys_dir: '{(tmp_path / 'keys').as_posix()}'\n",
        encoding="utf-8",
    )
    return path


def test_cli_delete_subject_needs_yes_then_deletes(tmp_path: Path, data_root: Path) -> None:
    _fill(DataDir(data_root, reserve_bytes=0, allow_plaintext=True), "s001")
    cfg = _config(tmp_path, data_root)
    dry = _cli(cfg, "delete-subject", "s001")
    assert dry.returncode == 0, dry.stderr
    report = json.loads(dry.stdout)
    assert report["dry_run"] is True and report["files"] == 3
    assert (data_root / "subjects" / "s001").exists()
    done = _cli(cfg, "delete-subject", "s001", "--yes")
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["verified"] is True and report["files"] == 3
    assert not (data_root / "subjects" / "s001").exists()
    assert str(data_root) not in done.stdout  # no paths in the output


def test_cli_delete_subject_refuses_while_the_camera_is_owned(
    tmp_path: Path, data_root: Path
) -> None:
    """The camera owner is the only writer: no deletion while it may be recording."""
    _fill(DataDir(data_root, reserve_bytes=0, allow_plaintext=True), "s001")
    lock = CameraLock()
    try:
        lock.acquire()
    except Exception:  # noqa: BLE001 - something else holds it; the refusal is still checked
        lock = None
    try:
        result = _cli(_config(tmp_path, data_root), "delete-subject", "s001", "--yes")
    finally:
        if lock is not None:
            lock.release()
    assert result.returncode == 2 and "camera" in result.stderr
    assert (data_root / "subjects" / "s001").exists()


def test_cli_subject_option_is_checked(tmp_path: Path, data_root: Path) -> None:
    result = _cli(_config(tmp_path, data_root), "delete-subject", "../etc", "--yes")
    assert result.returncode == 2


def test_a_delete_that_fails_partway_says_so(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Code review: an incomplete deletion is reported with what remains, never as a
    generic internal error."""
    from iriskey.sinks import datadir as datadir_module

    data = DataDir(data_root, reserve_bytes=0, allow_plaintext=True)
    _fill(data, "s001")
    real_unlink = os.unlink
    calls = {"n": 0}

    def flaky_unlink(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 2:
            raise PermissionError(13, "Permission denied")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(datadir_module.os, "unlink", flaky_unlink)
    with pytest.raises(DataDirError, match="incomplete: 2 files remain"):
        delete_subject(data, "s001")

"""S7-T1 in the app: key location in the config, ``init-keys``, ``cat``, and the runner
never records without the data key. Evidence: synthetic."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_app import _events, _find, _runner
from test_preview_stream import StreamingSource

from iriskey.app.config import AppConfig, ConfigError, parse_config
from iriskey.app.exit_codes import EXIT_OK
from iriskey.app.runner import RunRequest, UsageError
from iriskey.core.sealed import MAGIC, DataKey, SealedWriter, context_for
from iriskey.core.secret_file import create_secret_file

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    if os.name == "posix":
        root.chmod(0o700)
    return root


def _cli(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("IRISKEY_")}
    return subprocess.run(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "iriskey", *args],
        capture_output=True,
        timeout=60,
        env=env,
        input=stdin,
        check=False,
    )


def _config_file(tmp_path: Path, keys: Path) -> Path:
    path = tmp_path / "cfg.yaml"
    path.write_text(f"keys_dir: '{keys.as_posix()}'\n", encoding="utf-8")
    return path


def test_default_keys_dir_is_outside_the_repo_and_data() -> None:
    cfg = AppConfig()
    assert cfg.keys_dir == "~/.config/iriskey"
    assert cfg.data_key_path.name == "data.key"
    assert cfg.preview_token_path.name == "preview.token"


@pytest.mark.parametrize("bad", ["../keys", "a/../../b", "", 5, "x\x00"])
def test_keys_dir_traversal_and_junk_are_rejected(bad: object) -> None:
    with pytest.raises(ConfigError):
        parse_config({"keys_dir": bad})


def test_recording_without_a_key_is_refused_before_the_camera_opens(
    tmp_path: Path, data_root: Path
) -> None:
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root, make_keys=False)
    with pytest.raises(UsageError, match="init-keys"):
        runner.run(RunRequest(seconds=0.2, video=True))
    assert "camera_started" not in [e["event"] for e in _events(out)]


def test_keys_inside_the_data_dir_are_refused(tmp_path: Path, data_root: Path) -> None:
    keys = data_root / "keys"
    create_secret_file(keys / "data.key")
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root, keys_dir=str(keys))
    with pytest.raises(UsageError, match="outside the data"):
        runner.run(RunRequest(seconds=0.2, video=True))


def test_keys_inside_the_repo_are_refused(tmp_path: Path, data_root: Path) -> None:
    out = io.StringIO()
    runner = _runner(
        tmp_path,
        out,
        lambda _c: StreamingSource(),
        data_root,
        keys_dir=str(ROOT / "config"),
        make_keys=False,
    )
    with pytest.raises(UsageError, match="outside the repository"):
        runner.run(RunRequest(seconds=0.2, video=True))


def test_the_app_writes_only_sealed_files(tmp_path: Path, data_root: Path) -> None:
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root)
    code = runner.run(RunRequest(seconds=0.5, video=True, stills=1))
    assert code == EXIT_OK
    assert _find(out, "recording_started")["encrypted"] is True
    files = [p for p in data_root.rglob("*") if p.is_file()]
    assert len(files) >= 3  # video segments + still image + still metadata
    assert all(p.read_bytes().startswith(MAGIC) for p in files)


def test_cli_init_keys_creates_once(tmp_path: Path) -> None:
    keys = tmp_path / "keys"
    cfg = _config_file(tmp_path, keys)
    first = _cli("--config", str(cfg), "init-keys")
    assert first.returncode == 0, first.stderr
    assert b'"data_key": "created"' in first.stdout
    assert b'"preview_token": "created"' in first.stdout
    assert b'"eye_key": "created"' in first.stdout
    secret = (keys / "data.key").read_bytes()
    second = _cli("--config", str(cfg), "init-keys")
    assert second.returncode == 0
    assert b'"data_key": "exists"' in second.stdout
    assert (keys / "data.key").read_bytes() == secret  # never overwritten
    assert secret.strip().decode() not in first.stdout.decode()  # the key is never printed


def test_cli_cat_decrypts_to_stdout(tmp_path: Path) -> None:
    keys = tmp_path / "keys"
    cfg = _config_file(tmp_path, keys)
    assert _cli("--config", str(cfg), "init-keys").returncode == 0
    key = DataKey.load(keys / "data.key")
    sealed = tmp_path / "v.ts"
    with open(sealed, "wb") as raw:  # noqa: PTH123
        writer = SealedWriter(raw, key, context=context_for(sealed), close_raw=False)
        writer.write(b"\x47" * 5000)
        writer.close()
    result = _cli("--config", str(cfg), "cat", str(sealed))
    assert result.returncode == 0, result.stderr
    assert result.stdout == b"\x47" * 5000
    plain = tmp_path / "plain.bin"
    plain.write_bytes(b"not sealed")
    refused = _cli("--config", str(cfg), "cat", str(plain))
    assert refused.returncode == 2 and b"not a sealed file" in refused.stderr


def test_preview_without_a_token_is_refused_before_the_camera_opens(
    tmp_path: Path, data_root: Path
) -> None:
    from iriskey.sinks.preview_stream import PreviewSettings

    out = io.StringIO()
    runner = _runner(
        tmp_path,
        out,
        lambda _c: StreamingSource(),
        data_root,
        preview=PreviewSettings(enabled=True, port=0),
    )
    (tmp_path / "keys" / "preview.token").unlink()
    with pytest.raises(UsageError, match="preview"):
        runner.run(RunRequest(seconds=0.2, preview=True))
    assert "camera_started" not in [e["event"] for e in _events(out)]


def test_cli_init_keys_refuses_a_keys_dir_inside_the_data_dir(
    tmp_path: Path, data_root: Path
) -> None:
    cfg = tmp_path / "cfg.yaml"
    keys = data_root / "keys"
    cfg.write_text(
        f"data_dir: '{data_root.as_posix()}'\nkeys_dir: '{keys.as_posix()}'\n", encoding="utf-8"
    )
    result = _cli("--config", str(cfg), "init-keys")
    assert result.returncode == 2 and b"outside the data" in result.stderr
    assert not keys.exists()


def test_cli_cat_never_writes_plaintext_into_a_file(tmp_path: Path) -> None:
    keys = tmp_path / "keys"
    cfg = _config_file(tmp_path, keys)
    assert _cli("--config", str(cfg), "init-keys").returncode == 0
    sealed = tmp_path / "v.ts"
    key = DataKey.load(keys / "data.key")
    with open(sealed, "wb") as raw:  # noqa: PTH123
        writer = SealedWriter(raw, key, context=context_for(sealed), close_raw=False)
        writer.write(b"\x47" * 100)
        writer.close()
    env = {k: v for k, v in os.environ.items() if not k.startswith("IRISKEY_")}
    out_file = tmp_path / "plain.ts"
    with open(out_file, "wb") as out:  # noqa: PTH123
        result = subprocess.run(  # noqa: S603 - our own module, fixed arguments
            [sys.executable, "-m", "iriskey", "--config", str(cfg), "cat", str(sealed)],
            stdout=out,
            stderr=subprocess.PIPE,
            timeout=60,
            env=env,
            check=False,
        )
    assert result.returncode == 2 and b"never writes plaintext" in result.stderr
    assert out_file.read_bytes() == b""

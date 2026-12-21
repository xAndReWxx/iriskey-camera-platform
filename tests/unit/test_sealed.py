"""S7-T1: sealed (encrypted, authenticated) files and key files. Evidence: synthetic."""

from __future__ import annotations

import io
import os
import stat
import struct
from pathlib import Path

import pytest

from iriskey.core.sealed import (
    HEADER_BYTES,
    MAGIC,
    DataKey,
    SealedFormatError,
    SealedKeyError,
    SealedReader,
    SealedWriter,
    context_for,
    is_sealed,
    sealed_plain_size,
)
from iriskey.core.secret_file import KeyFileError, create_secret_file, load_secret_file

CHUNK = 1024  # small chunks make boundaries easy to test


def _seal(data: bytes, key: DataKey, chunk: int = CHUNK, writes: int = 7) -> bytes:
    raw = io.BytesIO()
    writer = SealedWriter(raw, key, chunk_size=chunk, close_raw=False)
    step = max(1, len(data) // writes)
    for i in range(0, len(data), step):
        writer.write(data[i : i + step])
    writer.close()
    return raw.getvalue()


def _open(blob: bytes, key: DataKey, **kw: object) -> SealedReader:
    return SealedReader(io.BytesIO(blob), key, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize("size", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK, 5000])
def test_round_trip_any_size(size: int) -> None:
    key = DataKey.generate()
    data = os.urandom(size)
    blob = _seal(data, key)
    assert blob.startswith(MAGIC)
    assert _open(blob, key).read() == data
    assert sealed_plain_size(io.BytesIO(blob)) == size


def test_no_plaintext_in_the_sealed_bytes() -> None:
    key = DataKey.generate()
    data = b"EYE-PIXELS!" * 2000
    blob = _seal(data, key)
    assert b"EYE-PIXELS" not in blob


def test_reads_in_small_pieces_and_lines_across_chunks() -> None:
    key = DataKey.generate()
    lines = [f'{{"index": {i}, "pad": "{"x" * (i % 300)}"}}\n'.encode() for i in range(200)]
    blob = _seal(b"".join(lines), key)
    reader = _open(blob, key)
    got = [reader.readline(64 * 1024) for _ in range(200)]
    assert got == lines
    assert reader.readline() == b""
    reader = _open(blob, key)
    pieces = []
    while piece := reader.read(333):
        pieces.append(piece)
    assert b"".join(pieces) == b"".join(lines)


def test_readline_limit_is_respected() -> None:
    key = DataKey.generate()
    reader = _open(_seal(b"a" * 5000 + b"\n", key), key)
    assert reader.readline(100) == b"a" * 100


def test_wrong_key_is_named_clearly() -> None:
    blob = _seal(b"data" * 100, DataKey.generate())
    with pytest.raises(SealedKeyError, match="different key"):
        _open(blob, DataKey.generate())


def test_a_flipped_bit_fails_authentication() -> None:
    key = DataKey.generate()
    blob = bytearray(_seal(os.urandom(3 * CHUNK), key))
    blob[HEADER_BYTES + 4 + 10] ^= 0x01
    with pytest.raises(SealedFormatError, match="authentication"):
        _open(bytes(blob), key).read()


def test_a_changed_header_fails_authentication() -> None:
    key = DataKey.generate()
    blob = bytearray(_seal(os.urandom(100), key))
    blob[20] ^= 0x01  # inside the salt
    with pytest.raises(SealedFormatError):
        _open(bytes(blob), key).read()


def _records(blob: bytes) -> list[bytes]:
    out, pos = [], HEADER_BYTES
    while pos < len(blob):
        (n,) = struct.unpack(">I", blob[pos : pos + 4])
        out.append(blob[pos : pos + 4 + n])
        pos += 4 + n
    return out


def test_swapped_chunks_fail() -> None:
    key = DataKey.generate()
    blob = _seal(os.urandom(4 * CHUNK + 10), key)
    recs = _records(blob)
    swapped = blob[:HEADER_BYTES] + recs[1] + recs[0] + b"".join(recs[2:])
    with pytest.raises(SealedFormatError):
        _open(swapped, key).read()


def test_a_missing_final_chunk_is_truncation_unless_salvaging() -> None:
    key = DataKey.generate()
    data = os.urandom(4 * CHUNK + 10)
    blob = _seal(data, key)
    recs = _records(blob)
    cut = blob[:HEADER_BYTES] + b"".join(recs[:-1])  # final record removed
    with pytest.raises(SealedFormatError, match="truncated"):
        _open(cut, key).read()
    assert _open(cut, key, salvage=True).read() == data[: 4 * CHUNK]


def test_a_final_chunk_can_not_be_dropped_when_it_is_full() -> None:
    """A file of exactly n chunks: the last full chunk carries the final flag, so
    removing it leaves a file without a final chunk (truncated), never a valid one."""
    key = DataKey.generate()
    data = os.urandom(3 * CHUNK)
    recs = _records(_seal(data, key))
    blob = _seal(data, key)
    cut = blob[:HEADER_BYTES] + b"".join(_records(blob)[:-1])
    assert len(recs) == 4  # three full chunks + an empty final record
    with pytest.raises(SealedFormatError, match="truncated"):
        _open(cut, key).read()


def test_a_torn_last_record_is_salvaged() -> None:
    key = DataKey.generate()
    data = os.urandom(3 * CHUNK + 5)
    blob = _seal(data, key)
    torn = blob[:-7]
    with pytest.raises(SealedFormatError):
        _open(torn, key).read()
    assert _open(torn, key, salvage=True).read() == data[: 3 * CHUNK]
    assert sealed_plain_size(io.BytesIO(torn)) == 3 * CHUNK


def test_trailing_bytes_after_the_final_chunk_are_refused() -> None:
    key = DataKey.generate()
    blob = _seal(b"abc", key) + b"junk"
    with pytest.raises(SealedFormatError):
        _open(blob, key).read()


@pytest.mark.parametrize(
    "blob",
    [b"", b"IKSEAL1", MAGIC + b"\0" * 10, b"P5\n640 480\n255\n" + b"\0" * 100],
)
def test_short_or_foreign_files_are_refused(blob: bytes) -> None:
    with pytest.raises(SealedFormatError):
        _open(blob, DataKey.generate())


def test_a_huge_record_length_is_refused_without_reading_it() -> None:
    key = DataKey.generate()
    blob = _seal(b"x", key)
    bad = blob[:HEADER_BYTES] + struct.pack(">I", 2**31) + b"\0" * 32
    with pytest.raises(SealedFormatError):
        _open(bad, key).read()


def test_is_sealed_peeks_without_moving() -> None:
    key = DataKey.generate()
    stream = io.BytesIO(_seal(b"x", key))
    assert is_sealed(stream)
    assert stream.tell() == 0
    assert not is_sealed(io.BytesIO(b"plain"))


def test_writer_emits_full_chunks_before_close() -> None:
    """Crash safety: everything but the last partial chunk is on the stream already."""
    key = DataKey.generate()
    raw = io.BytesIO()
    writer = SealedWriter(raw, key, chunk_size=CHUNK, close_raw=False)
    writer.write(os.urandom(3 * CHUNK + 5))
    writer.flush()
    assert len(raw.getvalue()) == HEADER_BYTES + 3 * (4 + CHUNK + 16)
    writer.close()
    writer.close()  # idempotent
    with pytest.raises(ValueError):
        writer.write(b"x")


def test_commit_seals_pending_bytes_for_crash_safety() -> None:
    key = DataKey.generate()
    raw = io.BytesIO()
    writer = SealedWriter(raw, key, chunk_size=CHUNK, close_raw=False)
    writer.write(b"line one\n")
    writer.commit()
    writer.write(b"line two\n" * 300)
    writer.commit()
    crashed = raw.getvalue()  # no final record yet
    assert _open(crashed, key, salvage=True).read() == b"line one\n" + b"line two\n" * 300
    assert sealed_plain_size(io.BytesIO(crashed)) == 9 + 2700
    writer.write(b"end")
    writer.close()
    assert _open(raw.getvalue(), key).read().endswith(b"two\nend")


def test_key_repr_never_shows_the_secret() -> None:
    key = DataKey.generate()
    assert key.secret.hex() not in repr(key)
    assert key.secret.hex() not in str(key)


def test_secret_file_create_and_load(tmp_path) -> None:
    path = tmp_path / "keys" / "data.key"
    create_secret_file(path)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    secret = load_secret_file(path)
    assert len(secret) == 32
    assert DataKey.load(path).secret == secret
    with pytest.raises(FileExistsError):
        create_secret_file(path)  # never overwrites a key


@pytest.mark.parametrize("content", [b"", b"zz" * 32 + b"\n", b"ab" * 31 + b"\n", b"ab" * 200])
def test_bad_secret_files_are_refused(tmp_path, content: bytes) -> None:
    path = tmp_path / "data.key"
    path.write_bytes(content)
    if os.name == "posix":
        path.chmod(0o600)
    with pytest.raises(KeyFileError):
        load_secret_file(path)


def test_missing_secret_file_is_named(tmp_path) -> None:
    with pytest.raises(KeyFileError, match="not found"):
        load_secret_file(tmp_path / "nope.key")


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_a_group_readable_key_is_refused(tmp_path) -> None:
    path = tmp_path / "data.key"
    create_secret_file(path)
    path.chmod(0o640)
    with pytest.raises(KeyFileError, match="0600"):
        load_secret_file(path)


@pytest.mark.skipif(os.name != "posix", reason="symlinks need privileges on Windows")
def test_a_symlinked_key_is_refused(tmp_path) -> None:
    real = tmp_path / "real.key"
    create_secret_file(real)
    link = tmp_path / "link.key"
    link.symlink_to(real)
    with pytest.raises(KeyFileError):
        load_secret_file(link)


def test_a_different_context_fails() -> None:
    """The file's place (subject, recording, role) is bound into its key and tags."""
    key = DataKey.generate()
    raw = io.BytesIO()
    writer = SealedWriter(raw, key, context=b"iriskey:s001/burst-a/frames.y", close_raw=False)
    writer.write(b"pixels" * 100)
    writer.close()
    blob = raw.getvalue()
    ok = SealedReader(io.BytesIO(blob), key, context=b"iriskey:s001/burst-a/frames.y")
    assert ok.read() == b"pixels" * 100
    with pytest.raises(SealedFormatError):
        SealedReader(io.BytesIO(blob), key, context=b"iriskey:s002/burst-a/frames.y").read()


def test_context_for_the_data_layout(tmp_path) -> None:
    root = tmp_path / "data"
    sub = root / "subjects" / "s001"
    assert context_for(sub / "burst-1" / "frames.y") == b"iriskey:s001/burst-1/frames.y"
    assert context_for(sub / "burst-1.partial" / "frames.y") == b"iriskey:s001/burst-1/frames.y"
    assert context_for(sub / "video-1.ts") == b"iriskey:s001/video-1.ts"
    assert context_for(root / "still-1.pgm") == b"iriskey:-/still-1.pgm"


class _FailingRaw(io.BytesIO):
    def __init__(self, fail_after: int) -> None:
        super().__init__()
        self.writes = 0
        self.fail_after = fail_after

    def write(self, data) -> int:  # type: ignore[no-untyped-def, override]
        self.writes += 1
        if self.writes > self.fail_after:
            raise OSError(28, "No space left on device")
        return super().write(data)


def test_a_writer_is_broken_after_a_write_error() -> None:
    """Code review: never seal again under a nonce that may already be on disk."""
    raw = _FailingRaw(fail_after=2)  # header + one record
    writer = SealedWriter(raw, DataKey.generate(), chunk_size=CHUNK, close_raw=False)
    with pytest.raises(OSError):
        writer.write(os.urandom(3 * CHUNK))
    for call in (lambda: writer.write(b"x"), writer.commit):
        with pytest.raises(ValueError, match="broken"):
            call()
    size = len(raw.getvalue())
    writer.close()  # no final record is written
    assert len(raw.getvalue()) == size


class _ShortRaw(io.BytesIO):
    def write(self, data) -> int:  # type: ignore[no-untyped-def, override]
        return super().write(bytes(data)[:7])  # an unbuffered stream may write less


def test_short_raw_writes_are_completed() -> None:
    key = DataKey.generate()
    raw = _ShortRaw()
    writer = SealedWriter(raw, key, chunk_size=CHUNK, close_raw=False)
    data = os.urandom(2 * CHUNK + 3)
    writer.write(data)
    writer.close()
    assert _open(raw.getvalue(), key).read() == data


def test_context_for_a_relative_path_is_the_same(tmp_path, monkeypatch) -> None:
    """Code review: 'cat video.ts' run inside the subject folder must not look tampered."""
    sub = tmp_path / "data" / "subjects" / "s001"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert context_for(Path("video-1.ts")) == context_for(sub / "video-1.ts")
    assert context_for(Path("video-1.ts")) == b"iriskey:s001/video-1.ts"

"""Sealed files: encryption at rest for biometric data (S7-T1), and secret files.

**Format** (``iriskey-sealed`` v1). A sealed file is a header and a list of records::

    header = MAGIC (8) | key_id (8) | salt (16) | chunk_size (u32, big-endian)
    record = length (u32, big-endian) | ciphertext (plaintext chunk + 16-byte tag)

Each file gets its own key: HKDF-SHA256 of the data key with the file's random salt.
Chunk ``i`` is sealed with ChaCha20-Poly1305 (the Pi 4 has no AES instructions; ChaCha20
is fast in software), nonce = ``i`` (11 bytes, big-endian) + final flag (1 byte), and the
header as associated data. So a changed byte, a changed header, swapped or removed
chunks and a cut-off end are all detected. A record holds 0..``chunk_size`` plaintext
bytes: full chunks while writing, a shorter one at each ``commit()``, and the last one
(final flag set) at ``close()``.

**Crash safety:** the writer puts every full chunk on its stream at once, and
``commit()`` (called by ``ReplayWriter.sync()``) seals what is pending, so after a crash
nothing before the last commit is lost; ``salvage=True`` reads such a file up to its last
complete record. Without salvage a missing final record is an error.

**Keys** are secret files (``core.secret_file``): 64 hex characters (32 random bytes),
mode 0600 in a 0700 directory, owned by this user, never a symlink. They live outside
the repo and outside the data directory (default ``~/.config/iriskey/``; see ``app.config``). A lost
data key means every sealed recording is lost: back it up somewhere safe (not on the
Pi's SD card next to the data). The key id (8 bytes of a hash) in the header only tells
which key a file needs; it does not reveal the key.

No plaintext is ever written: the writer encrypts in memory before the bytes reach the
stream. Plaintext frames can still reach the SD card through swap (ISSUE-050).
"""

from __future__ import annotations

import hashlib
import os
import secrets
import struct
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from iriskey.core.secret_file import KeyFileError, load_secret_file

MAGIC = b"IKSEAL1\n"
KEY_BYTES = 32
KEY_ID_BYTES = 8
SALT_BYTES = 16
TAG_BYTES = 16
HEADER = struct.Struct(">8s8s16sI")
HEADER_BYTES = HEADER.size  # 36
LENGTH = struct.Struct(">I")
DEFAULT_CHUNK = 64 * 1024
MIN_CHUNK, MAX_CHUNK = 1024, 16 * 1024 * 1024
MAX_INDEX = 2**88 - 1  # 11-byte chunk counter


class SealedFormatError(ValueError):
    """Not a sealed file, or it was changed, damaged or cut off."""


class SealedKeyError(KeyFileError):
    """The key is malformed, or not the one the file was sealed with."""


# --- keys -----------------------------------------------------------------------------


def _key_id(secret: bytes) -> bytes:
    return hashlib.sha256(b"iriskey key id v1\0" + secret).digest()[:KEY_ID_BYTES]


class DataKey:
    """The data key (32 bytes). ``repr`` never shows the secret."""

    __slots__ = ("_secret", "key_id")

    def __init__(self, secret: bytes) -> None:
        if not isinstance(secret, bytes) or len(secret) != KEY_BYTES:
            raise SealedKeyError(f"a data key is {KEY_BYTES} bytes")
        self._secret = secret
        self.key_id = _key_id(secret)

    @property
    def secret(self) -> bytes:
        return self._secret

    @classmethod
    def generate(cls) -> DataKey:
        """A new random key in memory only (tests, scripts that delete their data)."""
        return cls(secrets.token_bytes(KEY_BYTES))

    @classmethod
    def load(cls, path: Path) -> DataKey:
        return cls(load_secret_file(path))

    def file_key(self, salt: bytes, context: bytes = b"") -> bytes:
        info = b"iriskey sealed file v1\0" + context
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(self._secret)

    def __repr__(self) -> str:
        return f"DataKey(id={self.key_id.hex()})"

    __str__ = __repr__


# --- sealing --------------------------------------------------------------------------


def _nonce(index: int, final: bool) -> bytes:
    if index > MAX_INDEX:
        raise SealedFormatError("too many chunks")
    return index.to_bytes(11, "big") + (b"\x01" if final else b"\x00")


RECORDING_FILES = frozenset({"frames.y", "frames.jsonl"})  # = core.recording names
SUBJECTS_DIR = "subjects"  # = sinks.datadir.SUBJECTS_DIR
PARTIAL = ".partial"  # = core.recording.PARTIAL_SUFFIX


def context_for(path: Path) -> bytes:
    """What a sealed file belongs to, bound into its key and tag (code review: a file
    moved to another recording, role or subject must fail): ``<subject>/<name>`` with
    the subject folder (``-`` outside ``subjects/``) and, for the two files of a
    recording, ``<recording>/<file>`` (``.partial`` removed, so a crashed recording
    still reads). Renaming a sealed file or recording makes it unreadable."""
    path = Path(path)
    container, name = path.parent, path.name
    if name in RECORDING_FILES:
        name = f"{container.name.removesuffix(PARTIAL)}/{name}"
        container = container.parent
    subject = container.name if container.parent.name == SUBJECTS_DIR else "-"
    return f"iriskey:{subject}/{name}".encode()


class SealedWriter:
    """File-like writer: encrypts in memory, writes records to ``raw``.

    ``raw`` is a binary stream (``write``, ``flush``, ``fileno`` if it is synced; short
    writes of an unbuffered stream are handled). The header is written at once.
    ``close()`` writes the final record, flushes, syncs (if ``raw`` has a file
    descriptor) and closes ``raw`` (unless ``close_raw=False``). ``context`` (see
    ``context_for``) goes into the key and every tag. After any write error the writer
    is broken for good (a nonce is never used twice): later calls raise, close() and
    abort() only close ``raw``.
    """

    def __init__(
        self,
        raw: BinaryIO,
        key: DataKey,
        *,
        context: bytes = b"",
        chunk_size: int = DEFAULT_CHUNK,
        close_raw: bool = True,
    ) -> None:
        if not MIN_CHUNK <= chunk_size <= MAX_CHUNK:
            raise ValueError(f"chunk_size must be in {MIN_CHUNK}..{MAX_CHUNK}")
        salt = secrets.token_bytes(SALT_BYTES)
        self._header = HEADER.pack(MAGIC, key.key_id, salt, chunk_size)
        self._aad = self._header + context
        self._aead = ChaCha20Poly1305(key.file_key(salt, context))
        self._raw = raw
        self._chunk = chunk_size
        self._close_raw = close_raw
        self._buffer = bytearray()
        self._index = 0
        self._closed = False
        self._broken = False
        self.plain_bytes = 0
        self._write_raw(self._header)

    def writable(self) -> bool:
        return True

    def _write_raw(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            n = self._raw.write(view)
            if n is None:  # a non-blocking stream; never used here
                raise OSError("raw stream would block")
            view = view[n:]

    def _emit(self, data: bytes, final: bool) -> None:
        if self._broken:
            raise ValueError("the SealedWriter failed before: it is broken")
        index = self._index
        self._index += 1  # used once, whatever happens next
        sealed = self._aead.encrypt(_nonce(index, final), data, self._aad)
        try:
            self._write_raw(LENGTH.pack(len(sealed)) + sealed)
        except BaseException:
            self._broken = True
            raise

    def write(self, data: bytes | bytearray | memoryview) -> int:
        if self._closed or self._broken:
            raise ValueError("write to a closed or broken SealedWriter")
        view = memoryview(data).cast("B")
        self._buffer += view
        self.plain_bytes += len(view)
        while len(self._buffer) >= self._chunk:
            self._emit(bytes(self._buffer[: self._chunk]), final=False)
            del self._buffer[: self._chunk]
        return len(view)

    def commit(self) -> None:
        """Seal the pending bytes now as a (short) record, so a crash cannot lose them."""
        if self._closed or self._broken:
            raise ValueError("commit on a closed or broken SealedWriter")
        if self._buffer:
            self._emit(bytes(self._buffer), final=False)
            self._buffer.clear()

    def abort(self) -> None:
        """Close without a final record (after an error): the file reads as truncated."""
        if self._closed:
            return
        self._closed = True
        self._buffer.clear()
        if self._close_raw:
            self._raw.close()

    def flush(self) -> None:
        self._raw.flush()

    def fileno(self) -> int:
        return self._raw.fileno()

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        if self._broken:
            self.abort()
            return
        self._closed = True
        try:
            self._emit(bytes(self._buffer), final=True)
            self._buffer.clear()
            self._raw.flush()
            try:
                fd = self._raw.fileno()
            except (AttributeError, OSError, ValueError):  # io.BytesIO in tests
                fd = None
            if fd is not None:
                os.fsync(fd)
        finally:
            if self._close_raw:
                self._raw.close()


def _read_exact(raw: BinaryIO, n: int) -> bytes:
    parts, left = [], n
    while left:
        piece = raw.read(left)
        if not piece:
            break
        parts.append(piece)
        left -= len(piece)
    return b"".join(parts)


def _parse_header(data: bytes) -> tuple[bytes, bytes, int]:
    if len(data) < HEADER_BYTES:
        raise SealedFormatError("not a sealed file (too short)")
    magic, key_id, salt, chunk = HEADER.unpack(data)
    if magic != MAGIC:
        raise SealedFormatError("not a sealed file")
    if not MIN_CHUNK <= chunk <= MAX_CHUNK:
        raise SealedFormatError("sealed header: bad chunk size")
    return key_id, salt, chunk


class SealedReader:
    """File-like reader of a sealed file (``read``, ``readline``). Every byte it returns
    was authenticated. ``salvage=True`` ends quietly at a torn or missing last record
    (crash); a failed authentication always raises."""

    def __init__(
        self, raw: BinaryIO, key: DataKey, *, context: bytes = b"", salvage: bool = False
    ) -> None:
        header = _read_exact(raw, HEADER_BYTES)
        key_id, salt, chunk = _parse_header(header)
        if key_id != key.key_id:
            raise SealedKeyError("this file was sealed with a different key")
        self._raw = raw
        self._header = header + context  # associated data
        self._aead = ChaCha20Poly1305(key.file_key(salt, context))
        self._chunk = chunk
        self._salvage = salvage
        self._index = 0
        self._buffer = bytearray()
        self._eof = False

    def readable(self) -> bool:
        return True

    def _end(self, why: str) -> None:
        if not self._salvage:
            raise SealedFormatError(f"sealed file is truncated ({why})")
        self._eof = True

    def _fill(self) -> bool:
        """Decrypt the next record into the buffer; False at the end."""
        if self._eof:
            return False
        head = _read_exact(self._raw, LENGTH.size)
        if len(head) < LENGTH.size:
            self._end("no final record" if not head else "torn record length")
            return False
        (size,) = LENGTH.unpack(head)
        if not TAG_BYTES <= size <= self._chunk + TAG_BYTES:
            raise SealedFormatError("sealed record has a bad length")
        body = _read_exact(self._raw, size)
        if len(body) < size:
            self._end("torn record")
            return False
        for final in (False, True):  # only the last record of a file has the flag
            try:
                plain = self._aead.decrypt(_nonce(self._index, final), body, self._header)
            except InvalidTag:
                continue
            self._index += 1
            self._buffer += plain
            if final:
                self._eof = True
                if self._raw.read(1):
                    raise SealedFormatError("bytes after the final record")
            return True
        raise SealedFormatError(
            "sealed record failed authentication (changed, damaged, or moved/renamed)"
        )

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            while self._fill():
                pass
            out = bytes(self._buffer)
            self._buffer.clear()
            return out
        while len(self._buffer) < size and self._fill():
            pass
        out = bytes(self._buffer[:size])
        del self._buffer[:size]
        return out

    def readline(self, limit: int = -1) -> bytes:
        while True:
            end = self._buffer.find(b"\n")
            if end >= 0 and (limit < 0 or end < limit):
                n = end + 1
                break
            if limit >= 0 and len(self._buffer) >= limit:
                n = limit
                break
            if not self._fill():
                n = len(self._buffer)
                break
        out = bytes(self._buffer[:n])
        del self._buffer[:n]
        return out

    def fileno(self) -> int:
        return self._raw.fileno()

    def close(self) -> None:
        self._raw.close()

    def __enter__(self) -> SealedReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def copy_plain(path: Path, key: DataKey, out: BinaryIO, *, salvage: bool = False) -> int:
    """Decrypt the sealed file ``path`` into the stream ``out`` (a pipe to a viewer or a
    tool, never a file on the card); return the number of bytes."""
    total = 0
    with SealedReader(
        Path(path).open("rb"), key, context=context_for(path), salvage=salvage
    ) as reader:
        while piece := reader.read(1024 * 1024):
            out.write(piece)
            total += len(piece)
    out.flush()
    return total


def writer_for(raw: BinaryIO, key: DataKey | None, path: Path) -> BinaryIO | SealedWriter:
    """The one place writers choose: ``raw`` itself without a key, else a SealedWriter
    on it bound to ``path`` (``context_for``); ``raw`` is closed if that fails."""
    if key is None:
        return raw
    try:
        return SealedWriter(raw, key, context=context_for(path))
    except BaseException:
        raw.close()
        raise


def reader_for(
    raw: BinaryIO, key: DataKey | None, path: Path, *, salvage: bool = False
) -> tuple[BinaryIO | SealedReader, int]:
    """The one place readers choose: (stream, data size). Without a key only a plain
    file is read; with a key only a sealed one (code review: a plain file put in place of
    a sealed one must never pass as authentic). ``raw`` must be seekable."""
    if not is_sealed(raw):
        if key is not None:
            raise SealedFormatError("not sealed, but sealed data was expected (key given)")
        size = raw.seek(0, os.SEEK_END)
        raw.seek(0)
        return raw, size
    if key is None:
        raise SealedKeyError("the file is encrypted: a data key is needed")
    size = sealed_plain_size(raw)
    return SealedReader(raw, key, context=context_for(path), salvage=salvage), size


def is_sealed(stream: BinaryIO) -> bool:
    """True if the seekable ``stream`` starts with the sealed magic; position unchanged."""
    pos = stream.tell()
    try:
        return stream.read(len(MAGIC)) == MAGIC
    finally:
        stream.seek(pos)


def sealed_plain_size(stream: BinaryIO) -> int:
    """Plaintext bytes in a sealed file from its record lengths, without decrypting (an
    upper bound until the records are read: they are authenticated then). A torn last
    record counts as missing. Position unchanged."""
    pos = stream.tell()
    try:
        stream.seek(0)
        _key_id, _salt, chunk = _parse_header(_read_exact(stream, HEADER_BYTES))
        total = stream.seek(0, os.SEEK_END)
        at, size = HEADER_BYTES, 0
        while at + LENGTH.size <= total:
            stream.seek(at)
            (length,) = LENGTH.unpack(_read_exact(stream, LENGTH.size))
            if not TAG_BYTES <= length <= chunk + TAG_BYTES or at + LENGTH.size + length > total:
                break  # damaged or torn: reading will report it
            size += length - TAG_BYTES
            at += LENGTH.size + length
        return size
    finally:
        stream.seek(pos)

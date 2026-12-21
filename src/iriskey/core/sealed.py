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

**Keys** are secret files: one line of 64 hex characters (32 random bytes), mode 0600 in
a 0700 directory, owned by this user, never a symlink. They live outside the repo and
outside the data directory (default ``~/.config/iriskey/``; see ``app.config``). A lost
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
import stat
import struct
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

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
SECRET_FILE_MAX = 256  # bytes


class SealedFormatError(ValueError):
    """Not a sealed file, or it was changed, damaged or cut off."""


class SealedKeyError(ValueError):
    """The key is missing, unsafe, malformed, or not the one the file was sealed with."""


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

    def file_key(self, salt: bytes) -> bytes:
        return HKDF(
            algorithm=hashes.SHA256(), length=32, salt=salt, info=b"iriskey sealed file v1"
        ).derive(self._secret)

    def __repr__(self) -> str:
        return f"DataKey(id={self.key_id.hex()})"

    __str__ = __repr__


def _private_parent(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        info = directory.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid():
            raise SealedKeyError("the key directory must be a real directory of this user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            directory.chmod(0o700)


def create_secret_file(path: Path) -> None:
    """Create a new secret file (32 random bytes as hex, 0600; parent 0700). Never
    overwrites: FileExistsError if it exists."""
    path = Path(path).expanduser()
    _private_parent(path.parent)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(secrets.token_bytes(KEY_BYTES).hex().encode("ascii") + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def load_secret_file(path: Path) -> bytes:
    """Read a secret file; refuse it unless it is a regular file of this user with mode
    0600 (POSIX), not a symlink, holding exactly 64 hex characters."""
    path = Path(path).expanduser()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        raise SealedKeyError(
            f"key file {path.name} not found: create it with 'python -m iriskey init-keys'"
        ) from None
    except OSError as exc:  # ELOOP: a symlink
        raise SealedKeyError(f"cannot open key file {path.name}: {exc.strerror}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SealedKeyError(f"key file {path.name} is not a regular file")
        if os.name == "posix":
            if info.st_uid != os.getuid():
                raise SealedKeyError(f"key file {path.name} must belong to this user")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise SealedKeyError(f"key file {path.name} must be private (mode 0600)")
        data = os.read(fd, SECRET_FILE_MAX + 1)
    finally:
        os.close(fd)
    text = data.strip()
    if len(data) > SECRET_FILE_MAX or len(text) != 2 * KEY_BYTES:
        raise SealedKeyError(f"key file {path.name} must hold {2 * KEY_BYTES} hex characters")
    try:
        return bytes.fromhex(text.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise SealedKeyError(f"key file {path.name} is not hex") from None


# --- sealing --------------------------------------------------------------------------


def _nonce(index: int, final: bool) -> bytes:
    if index > MAX_INDEX:
        raise SealedFormatError("too many chunks")
    return index.to_bytes(11, "big") + (b"\x01" if final else b"\x00")


class SealedWriter:
    """File-like writer: encrypts in memory, writes records to ``raw``.

    ``raw`` is a binary stream (``write``, ``flush``, ``fileno`` if it is synced). The
    header is written at once. ``close()`` writes the final record, flushes, syncs (if
    ``raw`` has a file descriptor) and closes ``raw`` (unless ``close_raw=False``).
    """

    def __init__(
        self,
        raw: BinaryIO,
        key: DataKey,
        *,
        chunk_size: int = DEFAULT_CHUNK,
        close_raw: bool = True,
    ) -> None:
        if not MIN_CHUNK <= chunk_size <= MAX_CHUNK:
            raise ValueError(f"chunk_size must be in {MIN_CHUNK}..{MAX_CHUNK}")
        salt = secrets.token_bytes(SALT_BYTES)
        self._header = HEADER.pack(MAGIC, key.key_id, salt, chunk_size)
        self._aead = ChaCha20Poly1305(key.file_key(salt))
        self._raw = raw
        self._chunk = chunk_size
        self._close_raw = close_raw
        self._buffer = bytearray()
        self._index = 0
        self._closed = False
        self.plain_bytes = 0
        raw.write(self._header)

    def writable(self) -> bool:
        return True

    def _emit(self, data: bytes, final: bool) -> None:
        sealed = self._aead.encrypt(_nonce(self._index, final), data, self._header)
        self._raw.write(LENGTH.pack(len(sealed)) + sealed)
        self._index += 1

    def write(self, data: bytes | bytearray | memoryview) -> int:
        if self._closed:
            raise ValueError("write to a closed SealedWriter")
        view = memoryview(data).cast("B")
        self._buffer += view
        self.plain_bytes += len(view)
        if len(self._buffer) >= self._chunk:
            full = len(self._buffer) // self._chunk * self._chunk
            for start in range(0, full, self._chunk):
                self._emit(bytes(self._buffer[start : start + self._chunk]), final=False)
            del self._buffer[:full]
        return len(view)

    def commit(self) -> None:
        """Seal the pending bytes now as a (short) record, so a crash cannot lose them."""
        if self._closed:
            raise ValueError("commit on a closed SealedWriter")
        if self._buffer:
            self._emit(bytes(self._buffer), final=False)
            self._buffer.clear()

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

    def __init__(self, raw: BinaryIO, key: DataKey, *, salvage: bool = False) -> None:
        header = _read_exact(raw, HEADER_BYTES)
        key_id, salt, chunk = _parse_header(header)
        if key_id != key.key_id:
            raise SealedKeyError("this file was sealed with a different key")
        self._raw = raw
        self._header = header
        self._aead = ChaCha20Poly1305(key.file_key(salt))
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
        raise SealedFormatError("sealed record failed authentication (changed or damaged)")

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
    with SealedReader(Path(path).open("rb"), key, salvage=salvage) as reader:
        while piece := reader.read(1024 * 1024):
            out.write(piece)
            total += len(piece)
    out.flush()
    return total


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

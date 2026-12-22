"""BackgroundFile: a file object whose writes never wait for the disk (P1-T6, ISSUE-023).

The H.264 output is written from Picamera2's encoder thread. On the Pi's SD card a write
can block for seconds while the kernel flushes other dirty data (a raw burst), and a
blocked encoder thread stops the whole camera pipeline (measured: a 5 s stall).

``write()`` only appends the bytes to a bounded in-memory queue; one writer thread puts
them on the disk. If the queue is over ``max_queued_bytes`` the data is dropped and the
file is marked broken (``error``), so the camera is never blocked. ``seek``/``tell`` work
on the logical position (muxers may seek back to patch a header). ``close()`` waits for
the queue to drain, syncs and closes; it raises the first error.

**Sealed (S7-T1):** with ``key`` the writer thread encrypts (``core.sealed``) before the
bytes reach the disk. A sealed file is written strictly in order: it is not seekable, and
a write anywhere but at the end marks the file broken (data dropped, never an exception
into the encoder thread). MPEG-TS needs no seek.
"""

from __future__ import annotations

import os
import threading
from collections import deque

from iriskey.core.sealed import DataKey, SealedWriter

DEFAULT_MAX_QUEUED = 64 * 1024 * 1024  # ~60 s of 8 Mbit/s video


class BackgroundFileError(OSError):
    """Writing in the background failed, or the queue overflowed (data was dropped)."""


class BackgroundFile:
    def __init__(
        self,
        fd: int,
        *,
        max_queued_bytes: int = DEFAULT_MAX_QUEUED,
        key: DataKey | None = None,
        context: bytes = b"",
    ) -> None:
        if max_queued_bytes < 1:
            raise ValueError("max_queued_bytes must be >= 1")
        self._fd = fd
        self._sealer: SealedWriter | None = None
        if key is not None:  # header written here, before any frame
            # Unbuffered: the SealedWriter buffers by chunk, and no Python buffer may
            # outlive the fd (code review: a late flush could hit a reused fd number).
            raw = os.fdopen(fd, "wb", buffering=0, closefd=False)
            self._sealer = SealedWriter(raw, key, context=context)
        self._end = 0  # sealed: the next write must start here
        self._max = max_queued_bytes
        self._cond = threading.Condition()
        self._queue: deque[tuple[int, bytes]] = deque()
        self._queued = 0
        self._pos = 0
        self._closing = False
        self._closed = False
        self.error: BaseException | None = None
        self.bytes_written = 0
        self.max_queued = 0
        self._thread = threading.Thread(target=self._run, name="iriskey-bg-file", daemon=True)
        self._thread.start()

    # --- file-object API used by muxers -----------------------------------------------

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return self._sealer is None

    def readable(self) -> bool:
        return False

    def write(self, data: bytes | bytearray | memoryview) -> int:
        chunk = bytes(data)
        with self._cond:
            if self._closing:
                # Never raise into the encoder thread (ISSUE-024): drop and mark broken.
                if self.error is None:
                    self.error = BackgroundFileError("write after close: data dropped")
                return len(chunk)
            if self._sealer is not None and self.error is None and self._pos != self._end:
                self.error = BackgroundFileError("a sealed file needs sequential writes")
            if self.error is None and self._queued + len(chunk) > self._max:
                self.error = BackgroundFileError("video writer fell behind: data dropped")
            if self.error is None:
                self._queue.append((self._pos, chunk))
                self._queued += len(chunk)
                self.max_queued = max(self.max_queued, self._queued)
                self._cond.notify()
            self._pos += len(chunk)
            self._end = max(self._end, self._pos)
        return len(chunk)

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        with self._cond:
            if whence == os.SEEK_SET:
                pos = offset
            elif whence == os.SEEK_CUR:
                pos = self._pos + offset
            else:
                raise ValueError("BackgroundFile supports SEEK_SET and SEEK_CUR only")
            if pos < 0:
                raise ValueError("negative seek position")
            self._pos = pos
            return pos

    def flush(self) -> None:
        """No-op: data reaches the disk in the background; close() waits for it."""

    @property
    def closed(self) -> bool:
        return self._closed

    def fileno(self) -> int:
        return self._fd

    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            self._closing = True
            self._cond.notify_all()
        self._thread.join()
        error = self.error
        try:
            if self._sealer is not None:
                if error is None:
                    self._sealer.close()  # final record, fsync, closes its raw stream
                else:
                    self._sealer.abort()  # no final record: reads as truncated
            elif error is None:
                os.fsync(self._fd)
        except OSError as exc:
            error = exc
        finally:
            self._closed = True
            os.close(self._fd)
        if error is not None:
            raise error

    # --- writer thread ----------------------------------------------------------------

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._closing:
                    self._cond.wait()
                if not self._queue:
                    return  # closing and drained
                pos, chunk = self._queue.popleft()
                self._queued -= len(chunk)
            if self.error is not None:
                continue  # broken: drain the queue without writing
            try:
                if self._sealer is not None:
                    self._sealer.write(chunk)
                    self.bytes_written += len(chunk)
                    continue
                os.lseek(self._fd, pos, os.SEEK_SET)
                view = memoryview(chunk)
                while view:
                    n = os.write(self._fd, view)
                    view = view[n:]
                self.bytes_written += len(chunk)
            except Exception as exc:  # noqa: BLE001 - any error: the file is broken, say so
                if not isinstance(exc, OSError):
                    exc = BackgroundFileError(f"{type(exc).__name__}: {exc}")
                with self._cond:
                    self.error = self.error or exc

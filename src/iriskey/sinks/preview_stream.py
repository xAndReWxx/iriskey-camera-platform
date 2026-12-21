"""PreviewStream: live H.264 preview over TCP from the camera-owning process (P1-T7, A4).

Replaces a separate ``rpicam-vid`` (which made the camera busy, ISSUE-001): the stream
comes from a second hardware encoder on the owned camera, through the CaptureManager
(``EncoderCapable``, A11). Viewers connect to ``tcp://<host>:<port>``, log in (S7-T2) and
get an MPEG-TS stream; VLC goes through ``scripts/preview_proxy.py``, which logs in.

**Security (P1 gate, S7-T2):** the preview is **off by default** (``enabled: false``).
When on, it listens only on the one configured IP address: wildcard addresses
(``0.0.0.0``, ``::``, IPv4-mapped forms), host names and multicast are refused. The
default host is loopback: view it through an SSH tunnel (``ssh -L 8090:127.0.0.1:8090
<pi>``), which also encrypts. A LAN address needs ``allow_lan: true`` as well (the video
is then not encrypted on the network). **Every viewer must authenticate** (S7-T2,
``sinks.preview_auth``: challenge-response with the ``preview.token``) before it gets a
single video byte; the encoder starts only for an authenticated viewer. The handshake
runs on the viewer's own thread, so a silent client never blocks the others. Logins in
progress have their own limit (``PENDING_LIMIT``, dropped after ``auth_timeout``), so
they never take one of the ``max_clients`` viewer slots; a viewer that logs in while
every slot is taken is refused (``clients_rejected``). After the
handshake viewers never send anything we read.

**The camera never waits for a viewer.** The encoder thread only appends to bounded
per-viewer queues; each viewer has its own sender thread. Queue policy ``disconnect``: a
viewer whose queue is full (too slow) is disconnected (H.264 bytes cannot be dropped in
the middle of a stream without corrupting it). A viewer that joins late starts on an
MPEG-TS packet boundary and can decode from the next I-frame (``iperiod``).

**Encoder:** runs only while at least one viewer is connected (no load when nobody
watches). A still pauses it (D17) and it restarts afterwards for the connected viewers.
One control thread accepts viewers and starts/stops the encoder. If stopping the
encoder fails, the preview ends (``encoder_failed``) instead of retrying: the camera
close stops any encoder left, and a real camera failure ends the capture (A12).
"""

from __future__ import annotations

import ipaddress
import secrets
import select
import socket
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from iriskey.camera.capabilities import CapabilityError, EncoderCapable, EncoderSettings
from iriskey.camera.capture import CaptureManager
from iriskey.camera.source import SourceError
from iriskey.core.recording import error_text
from iriskey.sinks.preview_auth import (
    NONCE_BYTES,
    OK_LINE,
    PreviewAuthError,
    challenge_line,
    check_token,
    read_line,
    verify,
)

TS_PACKET = 188  # MPEG-TS packet size
DEFAULT_PORT = 8090
# Every 6th frame (~13-20 fps): enough to aim the camera. On the Pi each extra encoded
# frame costs capture rate next to the recorder video (ISSUE-026, physical camera).
PREVIEW_ENCODER = EncoderSettings(bitrate=2_000_000, frame_skip=6, iperiod=20)
DEFAULT_AUTH_TIMEOUT = 3.0  # seconds for the viewer's answer (S7-T2)
AUTH_FAIL_DELAY = 0.2  # seconds before a refused viewer is closed (slows guessing)
PENDING_LIMIT = 4  # logins in progress at once, on top of the viewer slots (code review)


class PreviewDisabledError(RuntimeError):
    """The preview stream is off in the configuration (the default)."""


def _check_int(name: str, value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"preview {name} must be an int in {low}..{high}, got {value!r}")
    return value


@dataclass(frozen=True)
class PreviewSettings:
    """``host`` must be one IP address of this machine: loopback by default, a LAN
    address only with ``allow_lan``. ``port`` 0 picks a free port (tests only; refused
    from a config file)."""

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    allow_lan: bool = False
    max_clients: int = 2
    client_buffer_bytes: int = 4 * 1024 * 1024  # ~16 s at 2 Mbit/s
    send_timeout: float = 5.0
    encoder: EncoderSettings = field(default_factory=lambda: PREVIEW_ENCODER)

    def __post_init__(self) -> None:
        for name in ("enabled", "allow_lan"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"preview {name} must be true or false")
        if not isinstance(self.host, str):
            raise ValueError("preview host must be an IP address string")
        try:
            address = ipaddress.ip_address(self.host)
        except ValueError:
            raise ValueError(
                f"preview host must be one IP address (no names, no wildcard), got {self.host!r}"
            ) from None
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            # ::ffff:0.0.0.0 binds every IPv4 interface on Linux (ISSUE-027).
            raise ValueError(f"preview host must not be IPv4-mapped, got {self.host!r}")
        if address.is_unspecified or address.is_multicast:
            raise ValueError(f"preview host must be one interface address, got {self.host!r}")
        if not address.is_loopback and not self.allow_lan:
            raise ValueError(
                f"preview host {self.host!r} is not loopback: LAN video is not encrypted; "
                "set allow_lan: true for a trusted LAN, or use an SSH tunnel"
            )
        if type(self.port) is not int:
            raise ValueError("preview port must be an int")
        if self.port != 0:
            _check_int("port", self.port, 1024, 65535)
        _check_int("max_clients", self.max_clients, 1, 4)
        _check_int("client_buffer_bytes", self.client_buffer_bytes, 64 * 1024, 64 * 1024 * 1024)
        timeout = self.send_timeout
        if isinstance(timeout, bool) or not isinstance(timeout, int | float):
            raise ValueError("preview send_timeout must be a number")
        if not 0.1 <= timeout <= 60:
            raise ValueError("preview send_timeout must be in 0.1..60 s")
        if not isinstance(self.encoder, EncoderSettings):
            raise ValueError("preview encoder must be EncoderSettings")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> PreviewSettings:
        """From an untrusted config mapping (``yaml.safe_load``): unknown keys and wrong
        types are rejected (gate S7)."""
        if not isinstance(data, Mapping):
            raise ValueError("preview config must be a mapping")
        known = {
            "enabled",
            "host",
            "port",
            "allow_lan",
            "max_clients",
            "client_buffer_bytes",
            "send_timeout",
        }
        unknown = set(data) - known - {"encoder"}
        if unknown:
            raise ValueError(f"unknown preview keys: {sorted(map(str, unknown))}")
        kwargs: dict[str, Any] = {k: data[k] for k in known if k in data}
        if kwargs.get("port", DEFAULT_PORT) == 0:
            raise ValueError("preview port must be in 1024..65535 in a config file")
        if "encoder" in data:
            enc = data["encoder"]
            if not isinstance(enc, Mapping):
                raise ValueError("preview encoder must be a mapping")
            enc_known = {"bitrate", "frame_skip", "iperiod"}
            bad = set(enc) - enc_known
            if bad:
                raise ValueError(f"unknown preview encoder keys: {sorted(map(str, bad))}")
            defaults = PREVIEW_ENCODER
            kwargs["encoder"] = EncoderSettings(
                bitrate=enc.get("bitrate", defaults.bitrate),
                frame_skip=enc.get("frame_skip", defaults.frame_skip),
                iperiod=enc.get("iperiod", defaults.iperiod),
            )
        return cls(**kwargs)


@dataclass(frozen=True)
class PreviewStats:
    listening: bool
    clients: int  # connected now
    clients_total: int  # accepted since start
    clients_rejected: int  # refused: max_clients reached
    clients_dropped_slow: int  # disconnected: their queue was full
    encoder_starts: int
    encoder_errors: int
    bytes_sent: int
    stopped_by: str | None = None  # user, capture_ended, encoder_failed
    last_error: str | None = None  # type and reason only
    clients_auth_failed: int = 0  # refused: no or wrong answer to the challenge (S7-T2)


class _Viewer:
    """One connected viewer: a bounded queue filled by the encoder thread and a sender
    thread that empties it. ``offer`` never blocks for long and never raises."""

    def __init__(self, sock: socket.socket, peer: str, limit: int) -> None:
        self.sock = sock
        self.peer = peer
        self.limit = limit
        self.cond = threading.Condition()
        self.queue: deque[bytes] = deque()
        self.queued = 0
        self.synced = False  # starts at the next TS packet boundary
        self.closed = False
        self.authenticated = False  # S7-T2: no video before the handshake
        self.reason = ""
        self.bytes_sent = 0

    def offer(self, chunk: bytes, pos: int) -> None:
        with self.cond:
            if self.closed:
                return
            if not self.synced:
                skip = (-pos) % TS_PACKET
                if skip >= len(chunk):
                    return
                chunk = chunk[skip:]
                self.synced = True
            if self.queue and self.queued + len(chunk) > self.limit:
                # An empty queue always takes one chunk (a muxer write may exceed the limit).
                self._close_locked("slow")
                return
            self.queue.append(chunk)
            self.queued += len(chunk)
            self.cond.notify()

    def resync(self) -> None:
        """A new encoder run starts a new TS stream at position 0."""
        with self.cond:
            self.synced = False

    def close(self, reason: str) -> None:
        with self.cond:
            self._close_locked(reason)

    def _close_locked(self, reason: str) -> None:
        if self.closed:
            return
        self.closed = True
        self.reason = reason
        self.queue.clear()
        self.queued = 0
        self.cond.notify_all()
        try:  # wakes a sendall() that waits for a slow viewer
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def run(
        self, on_end: Callable[[_Viewer], None], authenticate: Callable[[_Viewer], bool]
    ) -> None:
        try:
            if not authenticate(self):
                self.close("auth_failed")
                return
            while True:
                with self.cond:
                    while not self.queue and not self.closed:
                        self.cond.wait()
                    if self.closed:
                        return
                    chunk = self.queue.popleft()
                    self.queued -= len(chunk)
                self.sock.sendall(chunk)  # socket timeout = send_timeout
                self.bytes_sent += len(chunk)
        except OSError:
            self.close("disconnected")
        finally:
            try:
                self.sock.close()
            except OSError:
                pass
            on_end(self)


class _FanOut:
    """The encoder's output stream: hands every write to the viewers' queues. Not
    seekable (MPEG-TS needs no seek). Never raises into the encoder thread."""

    def __init__(self, deliver: Callable[[_FanOut, bytes, int], None]) -> None:
        self._deliver = deliver
        self.pos = 0

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def readable(self) -> bool:
        return False

    def write(self, data: bytes | bytearray | memoryview) -> int:
        chunk = bytes(data)
        pos, self.pos = self.pos, self.pos + len(chunk)
        try:
            self._deliver(self, chunk, pos)
        except Exception:  # noqa: BLE001, S110 - never raise into Picamera2's encoder thread
            pass
        return len(chunk)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        return None


class PreviewStream:
    def __init__(
        self,
        manager: CaptureManager,
        settings: PreviewSettings,
        *,
        token: bytes,
        poll_interval: float = 0.1,
        auth_timeout: float = DEFAULT_AUTH_TIMEOUT,
    ) -> None:
        if not 0 < poll_interval <= 1:
            raise ValueError("poll_interval must be in (0, 1] s")
        if not 0.05 <= auth_timeout <= 30:
            raise ValueError("auth_timeout must be in 0.05..30 s")
        self._token = check_token(token)
        self._auth_timeout = float(auth_timeout)
        self._auth_failed = 0
        self._manager = manager
        self._settings = settings
        self._poll = poll_interval
        self._lock = threading.Lock()  # viewers and counters
        self._enc_lock = threading.Lock()  # encoder state; order: still guard, enc, lock
        self._viewers: list[_Viewer] = []
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = False
        self._handle: int | None = None
        self._output: _FanOut | None = None
        self._paused = False
        self._remove_hooks: Callable[[], None] | None = None
        self._address: tuple[str, int] | None = None
        self._total = self._rejected = self._slow = 0
        self._starts = self._errors = 0
        self._bytes_done = 0
        self._stopped_by: str | None = None
        self._last_error: str | None = None
        self._final: PreviewStats | None = None

    # --- lifecycle --------------------------------------------------------------------

    @property
    def address(self) -> tuple[str, int] | None:
        """(host, port) while listening."""
        return self._address if self._server is not None else None

    def start(self) -> tuple[str, int]:
        """Listen on the configured address; return (host, port)."""
        if not self._settings.enabled:
            raise PreviewDisabledError("the preview stream is off (preview.enabled: false)")
        if not self._manager.supports(EncoderCapable):
            raise CapabilityError("the camera source has no hardware encoder for the preview")
        with self._lock:
            if self._started:
                raise RuntimeError("PreviewStream is single-use and already started")
            self._started = True
        host = self._settings.host
        family = socket.AF_INET6 if ipaddress.ip_address(host).version == 6 else socket.AF_INET
        server = socket.socket(family, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: no port sharing
                server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:  # POSIX: allow a quick restart after the process exits (A12)
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((host, self._settings.port))
            server.listen(self._settings.max_clients + 1)
            server.settimeout(self._poll)
        except BaseException:
            server.close()
            raise
        try:
            with self._manager.still_guard():
                self._remove_hooks = self._manager.add_still_hooks(self._pause, self._resume)
            thread = threading.Thread(target=self._run, name="iriskey-preview", daemon=True)
            self._server = server
            self._address = (host, server.getsockname()[1])
            thread.start()
        except BaseException:
            self._server = None
            if self._remove_hooks is not None:
                self._remove_hooks()
                self._remove_hooks = None
            server.close()
            raise
        self._thread = thread
        return self._address

    def stop(self, timeout: float = 10.0) -> PreviewStats:
        """Close the viewers, stop the encoder and the listener; return the final stats."""
        if self._stopped_by is None:
            self._stopped_by = "user"
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        if self._final is None:
            if thread is None:
                self._final = self.stats()
            elif thread.is_alive():
                return self.stats()
        return self._final if self._final is not None else self.stats()

    def stats(self) -> PreviewStats:
        if self._final is not None:
            return self._final
        with self._lock:
            sent = self._bytes_done + sum(v.bytes_sent for v in self._viewers)
            return PreviewStats(
                listening=self._server is not None,
                clients=len(self._viewers),
                clients_total=self._total,
                clients_rejected=self._rejected,
                clients_dropped_slow=self._slow,
                encoder_starts=self._starts,
                encoder_errors=self._errors,
                bytes_sent=sent,
                stopped_by=self._stopped_by if self._stop.is_set() else None,
                last_error=self._last_error,
                clients_auth_failed=self._auth_failed,
            )

    # --- control thread ---------------------------------------------------------------

    def _run(self) -> None:
        server = self._server
        assert server is not None  # noqa: S101 - set by start()
        try:
            while not self._stop.is_set():
                if not self._manager.running:
                    self._stopped_by = "capture_ended"
                    return
                try:
                    sock, peer = server.accept()
                except TimeoutError:
                    pass
                except OSError as exc:
                    self._last_error = error_text(exc)
                    self._stop.wait(self._poll)  # e.g. EMFILE: do not spin
                else:
                    self._add_viewer(sock, f"{peer[0]}:{peer[1]}")
                self._reap_viewers()
                self._reconcile()
        finally:
            self._shutdown()

    def _add_viewer(self, sock: socket.socket, peer: str) -> None:
        with self._lock:
            pending = sum(1 for v in self._viewers if not v.authenticated)
            if pending >= PENDING_LIMIT:
                self._rejected += 1
                sock.close()
                return
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            viewer = _Viewer(sock, peer, self._settings.client_buffer_bytes)
            self._viewers.append(viewer)
            self._total += 1
        threading.Thread(
            target=viewer.run,
            args=(self._viewer_ended, self._authenticate),
            name="iriskey-preview-tx",
            daemon=True,
        ).start()

    def _authenticate(self, viewer: _Viewer) -> bool:
        """On the viewer's thread: challenge, check the answer (S7-T2). Never logs or
        stores the answer; a failure is counted and the viewer closed. ``OK`` is sent
        only when the viewer also has a free slot (otherwise: ``clients_rejected``)."""
        nonce = secrets.token_bytes(NONCE_BYTES)
        deadline = time.monotonic() + self._auth_timeout
        try:
            viewer.sock.settimeout(self._auth_timeout)
            viewer.sock.sendall(challenge_line(nonce))
            ok = verify(self._token, nonce, read_line(viewer.sock, deadline))
        except (PreviewAuthError, OSError):
            ok = False
        if not ok:
            with self._lock:
                self._auth_failed += 1
            self._stop.wait(AUTH_FAIL_DELAY)
            return False
        with self._lock:  # check and take the slot at once (two logins may race)
            watching = sum(1 for v in self._viewers if v.authenticated and not v.closed)
            if watching >= self._settings.max_clients:
                self._rejected += 1  # logged in, but every viewer slot is taken
                return False
            with viewer.cond:
                if viewer.closed:
                    return False
                viewer.authenticated = True
        try:  # queued video goes out after this line, from this same thread
            viewer.sock.settimeout(self._settings.send_timeout)
            viewer.sock.sendall(OK_LINE)
        except OSError:
            return False
        return True

    def _reap_viewers(self) -> None:
        """Notice viewers that left even while no data flows (e.g. during a still).
        Viewers never send after the handshake: a readable socket is a close (or junk,
        which is dropped). A viewer still in the handshake reads its own socket."""
        with self._lock:
            viewers = [v for v in self._viewers if v.authenticated and not v.closed]
        if not viewers:
            return
        try:
            readable, _, _ = select.select([v.sock for v in viewers], [], [], 0)
        except (OSError, ValueError):
            return  # a socket closed meanwhile; its sender thread handles it
        for viewer in viewers:
            if viewer.sock not in readable:
                continue
            try:
                data = viewer.sock.recv(
                    4096, socket.MSG_DONTWAIT if hasattr(socket, "MSG_DONTWAIT") else 0
                )
            except BlockingIOError:
                continue
            except OSError:
                data = b""
            if not data:
                viewer.close("disconnected")

    def _viewer_ended(self, viewer: _Viewer) -> None:
        with self._lock:
            if viewer in self._viewers:
                self._viewers.remove(viewer)
            self._bytes_done += viewer.bytes_sent
            if viewer.reason == "slow":
                self._slow += 1

    def _reconcile(self) -> None:
        """Encoder runs iff a viewer is connected, the preview runs and no still is on."""
        with self._enc_lock:
            with self._lock:
                watching = any(v.authenticated and not v.closed for v in self._viewers)
                want = watching and not self._paused and not self._stop.is_set()
            if want and self._handle is None:
                self._start_encoder()
            elif not want and self._handle is not None:
                try:
                    self._stop_encoder()
                except (SourceError, TimeoutError) as exc:
                    # No retry loop (each retry is a capability call): end the preview.
                    self._encoder_failed(exc, close_viewers=True)
                    if self._stopped_by is None:
                        self._stopped_by = "encoder_failed"
                    self._stop.set()

    def _start_encoder(self) -> None:
        """Caller holds _enc_lock."""
        output = self._new_output()
        with self._lock:
            for viewer in self._viewers:
                viewer.resync()
        # Set before the start: the muxer may write the stream header during the start.
        self._output = output
        try:
            handle = self._manager.start_video(self._settings.encoder, output)
        except (SourceError, TimeoutError) as exc:
            self._output = None
            self._encoder_failed(exc, close_viewers=True)
            return
        self._handle = handle
        self._starts += 1

    def _stop_encoder(self) -> None:
        """Caller holds _enc_lock. On failure the handle is kept (the encoder may still
        run) and the error raised (ISSUE-025)."""
        handle = self._handle
        if handle is None:
            return
        self._manager.stop_video(handle)
        self._handle, self._output = None, None

    def _encoder_failed(self, exc: BaseException, *, close_viewers: bool) -> None:
        self._errors += 1
        self._last_error = error_text(exc)
        if close_viewers:
            with self._lock:
                viewers = list(self._viewers)
            for viewer in viewers:
                viewer.close("encoder_unavailable")

    def _new_output(self) -> _FanOut:
        return _FanOut(self._deliver)

    def _deliver(self, output: _FanOut, chunk: bytes, pos: int) -> None:
        """On the encoder thread: queue the chunk for every viewer of this encoder run."""
        if output is not self._output:
            return  # an old run or a stopped preview
        with self._lock:
            viewers = [v for v in self._viewers if v.authenticated]
        for viewer in viewers:
            viewer.offer(chunk, pos)

    def _shutdown(self) -> None:
        # First: no still may resume us any more (same lock order as start()).
        self._stop.set()
        with self._manager.still_guard():
            if self._remove_hooks is not None:
                self._remove_hooks()
                self._remove_hooks = None
        with self._enc_lock:
            try:
                self._stop_encoder()
            except (SourceError, TimeoutError) as exc:
                self._encoder_failed(exc, close_viewers=False)
            # A failed stop keeps the handle; the camera close stops that encoder.
            self._output = None
        server, self._server = self._server, None
        if server is not None:
            server.close()
        with self._lock:
            viewers = list(self._viewers)
        for viewer in viewers:
            viewer.close("stopped")
        self._final = self.stats()

    # --- still hooks (D17; on the still caller's thread) ------------------------------

    def _pause(self) -> None:
        """Stop the encoder for the still. A failure aborts the still (the real cause)."""
        with self._enc_lock:
            self._paused = True
            try:
                self._stop_encoder()
            except BaseException:
                self._paused = False
                raise

    def _resume(self) -> None:
        with self._enc_lock:
            self._paused = False
        self._reconcile()

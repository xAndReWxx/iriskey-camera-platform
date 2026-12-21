"""PreviewStream: live H.264 preview over TCP from the owner process (P1-T7).

Evidence: synthetic. A fake encoder source writes MPEG-TS-like packets (188 bytes, sync
byte 0x47, a counter byte) from its own thread, in chunks that do not line up with the
packets, like PyAV does. Sockets are on the loopback interface.
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import BinaryIO

import numpy as np
import pytest

from iriskey.camera.capabilities import CapabilityError, EncoderSettings
from iriskey.camera.capture import CaptureManager
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.bus import FrameBus
from iriskey.core.frame import Frame
from iriskey.sinks.datadir import DataDir
from iriskey.sinks.preview_auth import PreviewAuthError, client_handshake
from iriskey.sinks.preview_stream import (
    TS_PACKET,
    PreviewDisabledError,
    PreviewSettings,
    PreviewStream,
)
from iriskey.sinks.video import VideoRecorder

W, H = 64, 32


class StreamingSource(SyntheticSource):
    """Synthetic frames plus fake hardware encoders that stream TS-like packets."""

    def __init__(self, *, max_encoders: int = 2, chunk: int = 1000, interval: float = 0.002):
        super().__init__(W, H, 120.0, realtime=True)
        self.max_encoders = max_encoders
        self.chunk = chunk
        self.interval = interval
        self.write_times: list[float] = []
        self.starts = 0
        self.settings: list[EncoderSettings] = []
        self.fail_start = False
        self._encoders: dict[int, tuple[threading.Event, threading.Thread]] = {}
        self._next = 0

    @property
    def encoders_running(self) -> int:
        return len(self._encoders)

    def start_encoder(self, settings: EncoderSettings, output: BinaryIO) -> int:
        if self.fail_start or len(self._encoders) >= self.max_encoders:
            raise CapabilityError("no hardware encoder free")
        self._next += 1
        stop = threading.Event()
        thread = threading.Thread(target=self._encode, args=(stop, output), daemon=True)
        self._encoders[self._next] = (stop, thread)
        self.starts += 1
        self.settings.append(settings)
        thread.start()
        return self._next

    def _encode(self, stop: threading.Event, output: BinaryIO) -> None:
        counter, buf = 0, b""
        while not stop.is_set():
            while len(buf) < self.chunk:
                buf += bytes([0x47, counter & 0xFF]) + bytes(TS_PACKET - 2)
                counter += 1
            data, buf = buf[: self.chunk], buf[self.chunk :]
            t0 = time.monotonic()
            output.write(data)
            self.write_times.append(time.monotonic() - t0)
            time.sleep(self.interval)

    def stop_encoder(self, handle: int) -> None:
        entry = self._encoders.pop(handle, None)
        if entry is not None:
            entry[0].set()
            entry[1].join(2)

    def capture_still(self, timeout: float) -> Frame:
        if self._encoders:
            raise CapabilityError("stop the video before taking a still")
        return Frame(index=0, sensor_ts_ns=1, pixels=np.zeros((4, 6), np.uint8))


def _wait_until(predicate, timeout: float = 5.0) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def _settings(**kw: object) -> PreviewSettings:
    base: dict[str, object] = {"enabled": True, "host": "127.0.0.1", "port": 0}
    base.update(kw)
    return PreviewSettings(**base)  # type: ignore[arg-type]


def _recv(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        part = sock.recv(n - len(data))
        assert part, "server closed the connection"
        data += part
    return data


TOKEN = bytes(range(32))  # S7-T2: every viewer logs in


def _connect(address: tuple[str, int]) -> socket.socket:
    """A viewer that passed the S7-T2 handshake."""
    sock = socket.create_connection(address, timeout=3)
    try:
        client_handshake(sock, TOKEN)
    except BaseException:
        sock.close()
        raise
    sock.settimeout(3)
    return sock


def _closed_without_data(sock: socket.socket) -> bool:
    sock.settimeout(3)
    try:
        return sock.recv(1) == b""
    except ConnectionResetError:  # Windows may reset instead of a clean close
        return True


def _check_packets(data: bytes) -> None:
    """Every 188-byte packet starts with 0x47 and the counter has no gap."""
    assert len(data) % TS_PACKET == 0
    counters = []
    for i in range(0, len(data), TS_PACKET):
        assert data[i] == 0x47, f"no sync byte at {i}"
        counters.append(data[i + 1])
    for a, b in zip(counters, counters[1:], strict=False):
        assert b == (a + 1) & 0xFF, "a packet was lost inside one client"


@pytest.fixture
def capture():  # type: ignore[no-untyped-def]
    source = StreamingSource()
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    yield source, manager
    manager.stop()
    source.stop()


# --- settings (security: off by default, one interface, strict config) -----------------


def test_preview_is_off_by_default() -> None:
    assert PreviewSettings().enabled is False
    assert PreviewSettings.from_mapping({}).enabled is False


def test_start_refuses_when_disabled(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=PreviewSettings())
    with pytest.raises(PreviewDisabledError):
        preview.start()
    assert preview.address is None


@pytest.mark.parametrize(
    "host",
    [
        "0.0.0.0",  # noqa: S104 - must be rejected
        "::",
        "",
        "localhost",
        "camera.local",
        "224.0.0.1",
        "::ffff:0.0.0.0",  # binds every IPv4 interface on Linux (ISSUE-027)
        "::ffff:127.0.0.1",
        "::ffff:224.0.0.1",
        3232235796,
    ],
)
def test_wildcard_names_and_multicast_hosts_are_rejected(host: object) -> None:
    with pytest.raises(ValueError, match="host"):
        PreviewSettings(enabled=True, host=host, allow_lan=True)  # type: ignore[arg-type]


def test_a_lan_address_needs_allow_lan() -> None:
    with pytest.raises(ValueError, match="allow_lan"):
        PreviewSettings(enabled=True, host="192.168.1.20")
    assert PreviewSettings(enabled=True, host="192.168.1.20", allow_lan=True).allow_lan
    assert PreviewSettings(enabled=True, host="::1").host == "::1"


@pytest.mark.parametrize(
    "bad",
    [
        {"port": 80},
        {"port": 70000},
        {"port": True},
        {"port": "8090"},
        {"port": 0},  # a random port only in tests, never from a config file
        {"port": 8090.0},
        {"allow_lan": "yes"},
        {"max_clients": 0},
        {"max_clients": 9},
        {"client_buffer_bytes": 10},
        {"client_buffer_bytes": 32 * 1024},  # below one PyAV write (64 KiB minimum)
        {"send_timeout": 0},
        {"enabled": "yes"},
        {"surprise": 1},
        {"encoder": {"bitrate": 1}},
        {"encoder": {"iperiod": 0}},
        {"encoder": {"what": 1}},
        {"encoder": "fast"},
    ],
)
def test_hostile_config_is_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        PreviewSettings.from_mapping({"enabled": True, "host": "127.0.0.1", **bad})


def test_config_mapping_is_read() -> None:
    s = PreviewSettings.from_mapping(
        {
            "enabled": True,
            "host": "192.168.1.20",
            "allow_lan": True,
            "port": 8090,
            "max_clients": 1,
            "encoder": {"bitrate": 2_000_000, "frame_skip": 4, "iperiod": 15},
        }
    )
    assert (s.host, s.port, s.max_clients) == ("192.168.1.20", 8090, 1)
    assert s.encoder == EncoderSettings(bitrate=2_000_000, frame_skip=4, iperiod=15)


def test_default_encoder_has_frequent_keyframes() -> None:
    # A viewer that joins late needs an I-frame (with SPS/PPS) soon.
    enc = PreviewSettings().encoder
    assert enc.iperiod is not None and enc.iperiod <= 60


# --- serving --------------------------------------------------------------------------


def test_binds_only_the_configured_interface(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    host, port = preview.start()
    try:
        assert host == "127.0.0.1" and port > 0
        assert preview.stats().listening
    finally:
        preview.stop()
    assert not preview.stats().listening
    with pytest.raises(OSError):
        socket.create_connection((host, port), timeout=1).close()


def test_encoder_runs_only_while_a_viewer_is_connected(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        time.sleep(0.3)
        assert source.encoders_running == 0
        with _connect(address) as client:
            data = _recv(client, 50 * TS_PACKET)
            assert source.encoders_running == 1
            _check_packets(data)
        _wait_until(lambda: source.encoders_running == 0)
        assert preview.stats().clients == 0
    finally:
        preview.stop()


def test_a_late_viewer_starts_on_a_packet_boundary(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        with _connect(address) as first:
            _recv(first, 20 * TS_PACKET + 7)  # the stream is now mid-packet
            with _connect(address) as second:
                _check_packets(_recv(second, 40 * TS_PACKET))
                assert preview.stats().clients == 2
    finally:
        stats = preview.stop()
    assert stats.clients_total == 2 and stats.encoder_starts == 1


def test_extra_viewers_are_refused(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings(max_clients=1))
    address = preview.start()
    try:
        with _connect(address) as first:
            _recv(first, TS_PACKET)
            with socket.create_connection(address, timeout=3) as extra:
                with pytest.raises(PreviewAuthError):  # logs in, but every slot is taken
                    client_handshake(extra, TOKEN)
                assert _closed_without_data(extra)
            _recv(first, 10 * TS_PACKET)  # the first viewer is not affected
        _wait_until(lambda: preview.stats().clients_rejected == 1)
    finally:
        preview.stop()


def test_a_slow_viewer_is_dropped_and_never_blocks_the_encoder() -> None:
    source = StreamingSource(chunk=8 * 1024, interval=0.002)  # ~4 MB/s
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    preview = PreviewStream(
        manager, token=TOKEN, settings=_settings(client_buffer_bytes=512 * 1024, send_timeout=0.5)
    )
    address = preview.start()
    try:
        slow = _connect(address)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        with _connect(address) as fast:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and preview.stats().clients_dropped_slow == 0:
                _recv(fast, 64 * 1024)
            assert preview.stats().clients_dropped_slow >= 1
            _recv(fast, 64 * 1024)  # the fast viewer keeps getting data
            assert preview.stats().clients == 1
        slow.close()
        assert max(source.write_times) < 0.05, "a viewer blocked the encoder thread"
    finally:
        preview.stop()
        manager.stop()
        source.stop()


def test_encoder_start_failure_closes_the_viewer_and_keeps_listening(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    source.fail_start = True
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        with _connect(address) as client:
            assert _closed_without_data(client)
        assert preview.stats().encoder_errors >= 1
        assert "no hardware encoder free" in (preview.stats().last_error or "")
        source.fail_start = False
        with _connect(address) as client:
            _check_packets(_recv(client, 10 * TS_PACKET))
    finally:
        preview.stop()


def test_preview_and_recording_together(capture, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    recorder = VideoRecorder(manager, DataDir(root, reserve_bytes=0, allow_plaintext=True))
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        recorder.start("rec")
        with _connect(address) as client:
            _check_packets(_recv(client, 100 * TS_PACKET))
            assert source.encoders_running == 2
    finally:
        result = recorder.stop()
        preview.stop()
    assert result is not None and result.error is None and result.size_bytes > 0


def test_a_still_pauses_the_preview_and_it_continues(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        with _connect(address) as client:
            _recv(client, 10 * TS_PACKET)
            manager.capture_still()  # fails if the preview encoder still runs
            _wait_until(lambda: source.starts == 2)
            client.settimeout(3)
            assert client.recv(4096), "the viewer gets data again after the still"
        assert manager.stats().stills == 1
        assert preview.stats().encoder_starts == 2
    finally:
        preview.stop()


def test_capture_end_stops_the_preview(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    with _connect(address) as client:
        _recv(client, TS_PACKET)
        manager.stop()
        client.settimeout(3)
        _wait_until(lambda: not preview.stats().listening)
    stats = preview.stop()
    assert stats.stopped_by == "capture_ended"
    assert source.encoders_running == 0


def test_a_failing_viewer_never_raises_into_the_encoder(
    capture, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        with _connect(address) as client:
            _recv(client, TS_PACKET)
            output = preview._output  # the active encoder output
            assert output is not None and output.seekable() is False
            from iriskey.sinks import preview_stream

            def boom(self, chunk, pos):  # type: ignore[no-untyped-def]
                raise RuntimeError("viewer broke")

            monkeypatch.setattr(preview_stream._Viewer, "offer", boom)
            assert output.write(b"\x47" * TS_PACKET) == TS_PACKET  # no exception
    finally:
        preview.stop()
    preview_after = preview._new_output()
    assert preview_after.write(b"\x47" * TS_PACKET) == TS_PACKET  # after stop: dropped


def test_preview_needs_an_encoder_capable_source() -> None:
    with SyntheticSource(W, H, 120.0, realtime=True) as source:
        with CaptureManager(source, FrameBus()) as manager:
            with pytest.raises(CapabilityError):
                PreviewStream(manager, token=TOKEN, settings=_settings()).start()


def test_stop_is_idempotent_and_start_is_single_use(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    preview.start()
    with pytest.raises(RuntimeError):
        preview.start()
    first = preview.stop()
    assert preview.stop() == first


class HeaderSource(StreamingSource):
    """Writes a header packet inside start_encoder(), like PyAV's muxer may do."""

    def start_encoder(self, settings: EncoderSettings, output: BinaryIO) -> int:
        output.write(bytes([0x47, 0xEE]) + bytes(TS_PACKET - 2))
        self.chunk = 10**9  # no further data: only the header can arrive
        return super().start_encoder(settings, output)

    def _encode(self, stop: threading.Event, output: BinaryIO) -> None:
        stop.wait()


def test_the_header_written_during_the_encoder_start_reaches_the_viewer() -> None:
    source = HeaderSource()
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        with _connect(address) as client:
            assert _recv(client, TS_PACKET)[:2] == bytes([0x47, 0xEE])
    finally:
        preview.stop()
        manager.stop()
        source.stop()


def test_an_empty_queue_takes_one_large_chunk() -> None:
    from iriskey.sinks.preview_stream import _Viewer

    a, b = socket.socketpair()
    try:
        viewer = _Viewer(a, "test", limit=64 * 1024)
        viewer.offer(bytes(100 * 1024), 0)  # larger than the limit, queue empty
        assert not viewer.closed and viewer.queued == 100 * 1024
        viewer.offer(bytes(1024), 100 * 1024)  # now over the limit: slow
        assert viewer.closed and viewer.reason == "slow"
    finally:
        a.close()
        b.close()


class FailingStopSource(StreamingSource):
    """stop_encoder fails while ``fail_stop`` is set (the encoder keeps running)."""

    def __init__(self, **kw: object) -> None:
        super().__init__(**kw)  # type: ignore[arg-type]
        self.fail_stop = False
        self.stop_calls = 0

    def stop_encoder(self, handle: int) -> None:
        self.stop_calls += 1
        if self.fail_stop:
            raise CapabilityError("stopping the H.264 encoder failed")
        super().stop_encoder(handle)


@pytest.fixture
def failing():  # type: ignore[no-untyped-def]
    source = FailingStopSource()
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    yield source, manager
    source.fail_stop = False
    manager.stop()
    source.stop()


def test_failed_pause_aborts_the_still_and_keeps_the_preview(failing) -> None:  # type: ignore[no-untyped-def]
    source, manager = failing
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        with _connect(address) as client:
            _recv(client, TS_PACKET)
            source.fail_stop = True
            with pytest.raises(CapabilityError, match="stopping"):
                manager.capture_still()
            source.fail_stop = False
            assert source.encoders_running == 1 and preview._handle is not None
            _recv(client, 10 * TS_PACKET)  # the preview keeps running
        assert manager.stats().stills == 0
    finally:
        preview.stop()
    assert source.encoders_running == 0


def test_failed_restart_after_a_still_closes_the_viewers(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        with _connect(address) as client:
            _recv(client, TS_PACKET)
            hooks_resume = manager._still_hooks[0][1]
            preview._pause()
            source.fail_start = True
            hooks_resume()  # the resume cannot start the encoder
            client.settimeout(3)
            data = b""
            try:
                while part := client.recv(65536):
                    data += part
            except ConnectionResetError:
                pass
        assert preview.stats().encoder_errors == 1
        assert source.encoders_running == 0
    finally:
        preview.stop()


def test_a_failed_encoder_stop_ends_the_preview_without_a_retry_loop(failing) -> None:  # type: ignore[no-untyped-def]
    source, manager = failing
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    with _connect(address) as client:
        _recv(client, TS_PACKET)
        source.fail_stop = True
    # The viewer left: the control thread tries to stop the encoder and fails.
    _wait_until(lambda: not preview.stats().listening)
    stats = preview.stop()
    assert stats.stopped_by == "encoder_failed"
    assert source.stop_calls <= 2  # once in the loop, once at shutdown: no retry loop
    assert "stopping" in (stats.last_error or "")


def test_the_last_viewer_leaving_during_a_still_leaves_the_encoder_off(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = PreviewStream(manager, token=TOKEN, settings=_settings())
    address = preview.start()
    try:
        with _connect(address) as client:
            _recv(client, TS_PACKET)
            preview._pause()
        _wait_until(lambda: preview.stats().clients == 0)
        preview._resume()
        time.sleep(0.3)
        assert source.encoders_running == 0 and source.starts == 1
    finally:
        preview.stop()

"""S7-T2: the preview stream refuses every viewer that does not prove it holds the token.

Challenge-response (HMAC-SHA256 over a fresh random nonce): the token never crosses the
network and an old answer is useless. Evidence: synthetic (fake encoder source,
loopback sockets).
"""

from __future__ import annotations

import socket
import threading
import time

import pytest
from test_preview_stream import (  # tests/unit is on sys.path
    StreamingSource,
    _check_packets,
    _closed_without_data,
    _recv,
    _settings,
    _wait_until,
)

from iriskey.camera.capture import CaptureManager
from iriskey.core.bus import FrameBus
from iriskey.sinks.preview_auth import (
    CHALLENGE_PREFIX,
    PreviewAuthError,
    client_handshake,
    response_line,
)
from iriskey.sinks.preview_stream import PENDING_LIMIT, TS_PACKET, PreviewStream

TOKEN = bytes(range(32))


@pytest.fixture
def capture():  # type: ignore[no-untyped-def]
    source = StreamingSource()
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    yield source, manager
    manager.stop()
    source.stop()


def _preview(manager: CaptureManager, **kw: object) -> PreviewStream:
    return PreviewStream(manager, _settings(), token=TOKEN, **kw)  # type: ignore[arg-type]


def _read_line(sock: socket.socket) -> bytes:
    line = b""
    while not line.endswith(b"\n"):
        part = sock.recv(1)
        if not part:
            break
        line += part
    return line


def test_the_right_token_gets_the_stream(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = _preview(manager)
    address = preview.start()
    try:
        with socket.create_connection(address, timeout=3) as client:
            client_handshake(client, TOKEN)
            _check_packets(_recv(client, 20 * TS_PACKET))
            assert source.encoders_running == 1
    finally:
        stats = preview.stop()
    assert stats.clients_total == 1 and stats.clients_auth_failed == 0


def test_a_wrong_token_is_refused_and_the_encoder_never_starts(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = _preview(manager)
    address = preview.start()
    try:
        with socket.create_connection(address, timeout=3) as client:
            with pytest.raises(PreviewAuthError):
                client_handshake(client, bytes(32))
            assert _closed_without_data(client)
        _wait_until(lambda: preview.stats().clients_auth_failed == 1)
        assert source.starts == 0
    finally:
        preview.stop()


def test_a_viewer_that_never_answers_gets_nothing(capture) -> None:  # type: ignore[no-untyped-def]
    """Plain VLC (no handshake): it only sees the challenge line, never a video byte."""
    source, manager = capture
    preview = _preview(manager, auth_timeout=0.3)
    address = preview.start()
    try:
        with socket.create_connection(address, timeout=3) as client:
            assert _read_line(client).startswith(CHALLENGE_PREFIX)
            assert _closed_without_data(client)
        assert source.starts == 0
        _wait_until(lambda: preview.stats().clients_auth_failed == 1)
    finally:
        preview.stop()


@pytest.mark.parametrize(
    "junk", [b"\n", b"x" * 500, b"\x00" * 64 + b"\n", b"GET / HTTP/1.1\r\n\r\n"]
)
def test_junk_answers_are_refused(capture, junk: bytes) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = _preview(manager, auth_timeout=0.5)
    address = preview.start()
    try:
        with socket.create_connection(address, timeout=3) as client:
            _read_line(client)
            client.sendall(junk)
            assert _closed_without_data(client)
        assert source.starts == 0
    finally:
        preview.stop()


def test_an_old_answer_can_not_be_replayed(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager = capture
    preview = _preview(manager)
    address = preview.start()
    try:
        with socket.create_connection(address, timeout=3) as first:
            nonce = bytes.fromhex(_read_line(first).split()[1].decode())
            answer = response_line(TOKEN, nonce)
            first.sendall(answer)
            assert _read_line(first) == b"OK\n"
        with socket.create_connection(address, timeout=3) as second:
            _read_line(second)  # a new nonce
            second.sendall(answer)  # the recorded answer of the first viewer
            assert _closed_without_data(second)
    finally:
        stats = preview.stop()
    assert stats.clients_auth_failed == 1


def test_the_token_never_crosses_the_network(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager = capture
    preview = _preview(manager)
    address = preview.start()
    sent: list[bytes] = []
    try:
        with socket.create_connection(address, timeout=3) as client:
            challenge = _read_line(client)
            nonce = bytes.fromhex(challenge.split()[1].decode())
            answer = response_line(TOKEN, nonce)
            sent.append(answer)
            client.sendall(answer)
            got = _read_line(client) + _recv(client, 5 * TS_PACKET)
    finally:
        preview.stop()
    for blob in (challenge, got, *sent):
        assert TOKEN not in blob and TOKEN.hex().encode() not in blob


def test_idle_connections_never_block_a_real_viewer(capture) -> None:  # type: ignore[no-untyped-def]
    """Code review: logins in progress have their own small limit, so connections that
    never answer cannot take the viewer slots; they are dropped after auth_timeout."""
    _source, manager = capture
    preview = PreviewStream(manager, _settings(max_clients=1), token=TOKEN, auth_timeout=1.0)
    address = preview.start()
    idle = [socket.create_connection(address, timeout=3) for _ in range(2)]
    try:
        _wait_until(lambda: preview.stats().clients == 2)
        with socket.create_connection(address, timeout=3) as client:
            client_handshake(client, TOKEN)
            _recv(client, TS_PACKET)
        for sock in idle:
            assert _read_line(sock).startswith(CHALLENGE_PREFIX)
            assert _closed_without_data(sock)  # dropped after auth_timeout
    finally:
        for sock in idle:
            sock.close()
        preview.stop()


def test_too_many_logins_in_progress_are_refused_at_once(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager = capture
    preview = PreviewStream(manager, _settings(max_clients=1), token=TOKEN, auth_timeout=2.0)
    address = preview.start()
    idle = [socket.create_connection(address, timeout=3) for _ in range(PENDING_LIMIT)]
    try:
        _wait_until(lambda: preview.stats().clients == PENDING_LIMIT)
        with socket.create_connection(address, timeout=3) as extra:
            assert _closed_without_data(extra)  # not even a challenge
        _wait_until(lambda: preview.stats().clients_rejected == 1)
    finally:
        for sock in idle:
            sock.close()
        preview.stop()


def test_a_preview_without_a_token_is_refused(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager = capture
    for bad in (None, b"", b"short"):
        with pytest.raises(ValueError, match="token"):
            PreviewStream(manager, _settings(), token=bad)  # type: ignore[arg-type]


def test_the_handshake_never_blocks_the_control_thread(capture) -> None:  # type: ignore[no-untyped-def]
    """A silent client must not stop a second, real viewer from connecting."""
    _source, manager = capture
    preview = _preview(manager, auth_timeout=5.0)
    address = preview.start()
    try:
        silent = socket.create_connection(address, timeout=3)
        done = threading.Event()

        def real() -> None:
            with socket.create_connection(address, timeout=3) as client:
                client_handshake(client, TOKEN)
                _recv(client, TS_PACKET)
                done.set()

        t0 = time.monotonic()
        thread = threading.Thread(target=real, daemon=True)
        thread.start()
        assert done.wait(3)
        assert time.monotonic() - t0 < 3
        silent.close()
    finally:
        preview.stop()

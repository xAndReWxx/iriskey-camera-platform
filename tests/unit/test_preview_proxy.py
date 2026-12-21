"""S7-T2 viewer tools: the laptop proxy for VLC and the acceptance checker log in.

Evidence: synthetic (fake encoder source, loopback sockets).
"""

from __future__ import annotations

import importlib.util
import socket
import sys
import threading
from pathlib import Path
from types import ModuleType

import pytest
from test_preview_stream import (  # tests/unit is on sys.path
    TOKEN,
    StreamingSource,
    _check_packets,
    _closed_without_data,
    _recv,
    _settings,
)

from iriskey.camera.capture import CaptureManager
from iriskey.core.bus import FrameBus
from iriskey.sinks.preview_stream import TS_PACKET, PreviewStream

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def preview():  # type: ignore[no-untyped-def]
    source = StreamingSource()
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    stream = PreviewStream(manager, _settings(), token=TOKEN, auth_timeout=1.0)
    address = stream.start()
    yield stream, address
    stream.stop()
    manager.stop()
    source.stop()


def _proxy(address: tuple[str, int], token: bytes) -> tuple[threading.Event, int, list]:
    proxy = _script("preview_proxy")
    stop, ready, logs = threading.Event(), threading.Event(), []
    port: list[int] = []

    def on_ready(p: int) -> None:
        port.append(p)
        ready.set()

    threading.Thread(
        target=proxy.serve,
        args=(address, token),
        kwargs={"listen_port": 0, "stop": stop, "on_ready": on_ready, "log": logs.append},
        daemon=True,
    ).start()
    assert ready.wait(5)
    return stop, port[0], logs


def test_the_proxy_logs_in_and_relays_the_stream(preview) -> None:  # type: ignore[no-untyped-def]
    _stream, address = preview
    stop, port, _logs = _proxy(address, TOKEN)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as vlc:
            _check_packets(_recv(vlc, 30 * TS_PACKET))  # plain TS, as VLC expects
    finally:
        stop.set()


def test_the_proxy_with_a_wrong_token_gives_vlc_nothing(preview) -> None:  # type: ignore[no-untyped-def]
    stream, address = preview
    stop, port, _logs = _proxy(address, bytes(32))
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as vlc:
            assert _closed_without_data(vlc)
        assert stream.stats().clients_auth_failed >= 1
    finally:
        stop.set()


def test_the_checker_logs_in(preview) -> None:  # type: ignore[no-untyped-def]
    _stream, (host, port) = preview
    checker = _script("preview_check")
    summary = checker.watch(host, port, 1.0, token=TOKEN)
    assert summary["bytes"] > 0 and summary["sync_errors"] == 0

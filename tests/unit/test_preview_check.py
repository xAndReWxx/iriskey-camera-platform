"""The MPEG-TS checker used for the P1-T7 acceptance (scripts/preview_check.py).

Evidence: synthetic (hand-built TS packets; a loopback server).
"""

from __future__ import annotations

import importlib.util
import socket
import sys
import threading
from pathlib import Path
from types import ModuleType

PATH = Path(__file__).resolve().parents[2] / "scripts" / "preview_check.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("preview_check", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["preview_check"] = module  # dataclasses look the module up
    spec.loader.exec_module(module)
    return module


pc = _load()
VIDEO = 0x100
PMT = 0x1000


def _packet(pid: int, cc: int, payload: bytes, *, pusi: bool = False, rai: bool = False) -> bytes:
    head = bytes([0x47, (0x40 if pusi else 0) | (pid >> 8), pid & 0xFF])
    if rai:
        body = bytes([1, 0x40]) + payload
        afc = 0x3
    else:
        body = payload
        afc = 0x1
    pad = 188 - 4 - len(body)
    if pad > 0:  # pad with an adaptation field (or stuff the existing one)
        if afc == 0x3:
            body = bytes([1 + pad, 0x40]) + b"\xff" * pad + payload
        else:
            body = bytes([pad - 1]) + (bytes([0]) + b"\xff" * (pad - 2) if pad > 1 else b"") + body
            afc = 0x3
    return head + bytes([(afc << 4) | (cc & 0x0F)]) + body[:184]


def _section(table_id: int, body: bytes) -> bytes:
    length = len(body) + 4  # + CRC (not checked)
    return bytes([0, table_id, 0xB0 | (length >> 8), length & 0xFF]) + body + b"\0\0\0\0"


def _pat() -> bytes:
    return _section(0x00, bytes([0, 1, 0xC1, 0, 0]) + bytes([0, 1, 0xE0 | (PMT >> 8), PMT & 0xFF]))


def _pmt() -> bytes:
    body = bytes([0, 1, 0xC1, 0, 0, 0xE0 | (VIDEO >> 8), VIDEO & 0xFF, 0xF0, 0])
    body += bytes([0x1B, 0xE0 | (VIDEO >> 8), VIDEO & 0xFF, 0xF0, 0])
    return _section(0x02, body)


def _pes(pts: int) -> bytes:
    p = bytes(
        [
            0x21 | ((pts >> 29) & 0x0E),
            (pts >> 22) & 0xFF,
            ((pts >> 14) & 0xFE) | 1,
            (pts >> 7) & 0xFF,
            ((pts << 1) & 0xFE) | 1,
        ]
    )
    return b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05" + p + b"\x00\x00\x00\x01\x65"


def _stream(frames: int, *, skip_cc_at: int | None = None) -> bytes:
    out = _packet(0, 0, _pat(), pusi=True) + _packet(PMT, 0, _pmt(), pusi=True)
    cc = 0
    for n in range(frames):
        if n == skip_cc_at:
            cc += 1  # a lost packet
        out += _packet(VIDEO, cc, _pes(n * 3000), pusi=True, rai=n % 10 == 0)  # 30 fps
        cc += 1
        out += _packet(VIDEO, cc, b"\x00" * 50)
        cc += 1
    return out


def test_counts_frames_keyframes_and_fps() -> None:
    stats = pc.TsStats()
    data = _stream(31)
    for i in range(0, len(data), 1000):  # chunks that cut packets
        stats.feed(data[i : i + 1000])
    assert stats.video_pid == VIDEO
    assert (stats.frames, stats.keyframes) == (31, 4)
    assert stats.fps() == 30.0
    assert stats.sync_errors == 0 and stats.cc_errors == 0


def test_lost_packet_and_bad_sync_are_counted() -> None:
    stats = pc.TsStats()
    data = bytearray(_stream(10, skip_cc_at=5))
    stats.feed(bytes(data[:500]) + b"\x00\x01" + bytes(data[500:]))
    assert stats.cc_errors == 1
    assert stats.sync_errors >= 1


def test_watch_reads_a_live_stream() -> None:
    server = socket.create_server(("127.0.0.1", 0))
    port = server.getsockname()[1]

    def serve() -> None:
        conn, _ = server.accept()
        with conn:
            conn.sendall(_stream(30))
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    summary = pc.watch("127.0.0.1", port, 3.0)
    assert summary["frames"] == 30 and summary["closed_early"] is True


def test_a_short_table_is_counted_not_a_crash() -> None:
    stats = pc.TsStats()
    stats.feed(_packet(0, 0, bytes([0, 0x00, 0xB0, 0x40]), pusi=True))  # claims 64 bytes
    assert stats.table_errors == 1 and stats.video_pid is None


def test_a_frozen_or_slow_stream_does_not_pass() -> None:
    """ISSUE-074: the stall and the frame rate were printed but never judged."""
    good = {
        "closed_early": False, "seconds": 60.0, "sync_errors": 0, "cc_errors": 0,
        "table_errors": 0, "frames": 1800, "fps": 30.0, "max_stall_s": 0.2,
    }  # fmt: skip
    limits = {"min_seconds": 60.0, "min_fps": 10.0, "max_stall": 3.0}
    assert pc.judge(good, **limits)
    for change in ({"max_stall_s": 30.0}, {"fps": 1.0}, {"fps": None}, {"frames": 0},
                   {"cc_errors": 1}, {"closed_early": True, "seconds": 5.0}):  # fmt: skip
        assert not pc.judge({**good, **change}, **limits), change

"""Watch the IrisKey preview stream and check it, without saving it (P1-T7).

Stands in for VLC in the acceptance run: connects to ``tcp://<host>:<port>``, reads for
``--seconds`` and parses the MPEG-TS in memory (nothing is written to disk: the stream
shows the camera image). Prints one JSON summary with numbers only:

- ``sync_errors``: packets without the 0x47 sync byte (stream corrupted);
- ``cc_errors``: continuity-counter jumps (packets lost inside the stream);
- ``frames`` / ``keyframes``: video access units (PES starts) and random-access points;
- ``fps``: video frames per second from the PTS (90 kHz clock);
- ``max_stall_s``: longest wall-clock time without any data;
- ``table_errors``: PAT/PMT sections too short to parse.

A still restarts the preview encoder, whose continuity counters restart too: a run that
takes stills shows a few ``cc_errors`` per still that are not lost packets.

Pure Python (no PyAV needed), so it runs on the laptop. It logs in with the preview
token (S7-T2; ``--token-file``, default ``~/.config/iriskey/preview.token``).

    python scripts/preview_check.py --host <pi-address> --port 8090 --seconds 660 --min-seconds 600

``--min-seconds``: the server may end the stream after this long (the acceptance run
stops first); a close before it is a failure.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from iriskey.core.secret_file import load_secret_file
from iriskey.sinks.preview_auth import client_handshake

TS_PACKET = 188
PAT_PID = 0
STREAM_TYPE_H264 = 0x1B


@dataclass
class TsStats:
    packets: int = 0
    sync_errors: int = 0
    cc_errors: int = 0
    table_errors: int = 0
    frames: int = 0
    keyframes: int = 0
    video_pid: int | None = None
    first_pts: int | None = None
    last_pts: int | None = None
    _pmt_pids: set[int] = field(default_factory=set)
    _cc: dict[int, int] = field(default_factory=dict)
    _buf: bytes = b""

    def feed(self, data: bytes) -> None:
        buf = self._buf + data
        i = 0
        while len(buf) - i >= TS_PACKET:
            if buf[i] != 0x47:
                self.sync_errors += 1
                nxt = buf.find(b"\x47", i + 1)
                if nxt < 0:
                    i = len(buf)
                    break
                i = nxt
                continue
            self._packet(buf[i : i + TS_PACKET])
            i += TS_PACKET
        self._buf = buf[i:]

    def _packet(self, pkt: bytes) -> None:
        self.packets += 1
        pusi = bool(pkt[1] & 0x40)
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        afc = (pkt[3] >> 4) & 0x3
        cc = pkt[3] & 0x0F
        if pid == 0x1FFF:
            return
        pos = 4
        rai = False
        discontinuity = False
        if afc & 0x2:  # adaptation field
            length = pkt[4]
            if length:
                flags = pkt[5]
                discontinuity = bool(flags & 0x80)
                rai = bool(flags & 0x40)
            pos = 5 + length
        has_payload = bool(afc & 0x1)
        if has_payload:
            last = self._cc.get(pid)
            if last is not None and not discontinuity and cc != (last + 1) & 0x0F:
                self.cc_errors += 1
            self._cc[pid] = cc
        if not has_payload or pos >= TS_PACKET:
            return
        payload = pkt[pos:]
        try:
            if pid == PAT_PID and pusi:
                self._pat(payload)
            elif pid in self._pmt_pids and pusi:
                self._pmt(payload)
        except IndexError:
            self.table_errors += 1
            return
        if pid in (PAT_PID, *self._pmt_pids):
            return
        elif pid == self.video_pid:
            if rai:
                self.keyframes += 1
            if pusi:
                self.frames += 1
                self._pes(payload)

    @staticmethod
    def _section(payload: bytes) -> bytes:
        start = 1 + payload[0]  # pointer field
        sec = payload[start:]
        length = ((sec[1] & 0x0F) << 8) | sec[2]
        if len(sec) < 3 + length or length < 9:
            raise IndexError("short section")
        return sec[: 3 + length]

    def _pat(self, payload: bytes) -> None:
        sec = self._section(payload)
        for j in range(8, len(sec) - 4, 4):
            program = (sec[j] << 8) | sec[j + 1]
            if program != 0:
                self._pmt_pids.add(((sec[j + 2] & 0x1F) << 8) | sec[j + 3])

    def _pmt(self, payload: bytes) -> None:
        sec = self._section(payload)
        info_len = ((sec[10] & 0x0F) << 8) | sec[11]
        j = 12 + info_len
        while j + 5 <= len(sec) - 4:
            stream_type = sec[j]
            pid = ((sec[j + 1] & 0x1F) << 8) | sec[j + 2]
            es_len = ((sec[j + 3] & 0x0F) << 8) | sec[j + 4]
            if stream_type == STREAM_TYPE_H264 and self.video_pid is None:
                self.video_pid = pid
            j += 5 + es_len

    def _pes(self, payload: bytes) -> None:
        if len(payload) < 14 or payload[:3] != b"\x00\x00\x01":
            return
        if not payload[7] & 0x80:  # no PTS
            return
        p = payload[9:14]
        pts = ((p[0] >> 1) & 0x07) << 30 | p[1] << 22 | (p[2] >> 1) << 15 | p[3] << 7 | (p[4] >> 1)
        if self.first_pts is None:
            self.first_pts = pts
        self.last_pts = pts

    def fps(self) -> float | None:
        if self.first_pts is None or self.last_pts is None or self.frames < 2:
            return None
        span = (self.last_pts - self.first_pts) / 90_000
        return round((self.frames - 1) / span, 2) if span > 0 else None


def watch(host: str, port: int, seconds: float, token: bytes | None = None) -> dict[str, object]:
    stats = TsStats()
    total = 0
    max_stall = 0.0
    t0 = time.monotonic()
    closed_early = False
    with socket.create_connection((host, port), timeout=10) as sock:
        if token is not None:
            client_handshake(sock, token)  # S7-T2
        sock.settimeout(1.0)
        last = time.monotonic()
        while time.monotonic() - t0 < seconds:
            try:
                data = sock.recv(65536)
            except TimeoutError:
                max_stall = max(max_stall, time.monotonic() - last)
                continue
            now = time.monotonic()
            if not data:
                closed_early = True
                break
            max_stall = max(max_stall, now - last)
            last = now
            total += len(data)
            stats.feed(data)
    elapsed = time.monotonic() - t0
    summary = {k: v for k, v in asdict(stats).items() if not k.startswith("_")}
    summary.update(
        seconds=round(elapsed, 1),
        bytes=total,
        mbit_s=round(total * 8 / elapsed / 1e6, 3) if elapsed else 0,
        fps=stats.fps(),
        max_stall_s=round(max_stall, 2),
        closed_early=closed_early,
    )
    return summary


def judge(
    summary: dict[str, object], *, min_seconds: float, min_fps: float, max_stall: float
) -> bool:
    """Did the viewer get a real stream? (ISSUE-074: a frozen one passed.)"""
    s = summary
    whole = not s["closed_early"] or float(s["seconds"]) >= min_seconds  # type: ignore[arg-type]
    clean = not (s["sync_errors"] or s["cc_errors"] or s["table_errors"])
    fps = s["fps"]
    moving = isinstance(fps, int | float) and fps >= min_fps
    return bool(whole and clean and s["frames"] and moving and s["max_stall_s"] <= max_stall)  # type: ignore[operator]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--seconds", type=float, default=60.0, help="read at most this long")
    parser.add_argument("--min-seconds", type=float, help="pass if the stream lasted this long")
    parser.add_argument("--min-fps", type=float, default=10.0)
    parser.add_argument("--max-stall", type=float, default=3.0, help="longest pause, seconds")
    parser.add_argument("--token-file", type=Path, default=Path("~/.config/iriskey/preview.token"))
    args = parser.parse_args(argv)
    minimum = args.seconds if args.min_seconds is None else args.min_seconds
    summary = watch(args.host, args.port, args.seconds, token=load_secret_file(args.token_file))
    summary["min_seconds"] = minimum
    print(json.dumps(summary))
    ok = judge(summary, min_seconds=minimum, min_fps=args.min_fps, max_stall=args.max_stall)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

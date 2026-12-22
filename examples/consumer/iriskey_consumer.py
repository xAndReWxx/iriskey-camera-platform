"""Example external consumer of IrisKey events (Sprint 12, P9-T2).

It reads event lines (JSON, one per line) from stdin or a file, and accepts an event
only if:

1. its HMAC-SHA256 signature (``sig``) matches, with the shared ``events.key``
   (copy it from the Pi's keys dir over SSH; never commit it);
2. its ``event_id`` was not seen before (replay/duplicate);
3. it is not stale: ``ts_wall`` within ``--max-age`` seconds of now (and not more than
   5 s in the future; ``--max-age 0`` turns this off when the clocks are not synced:
   the Pi has no hardware clock), and ``ts_mono_ns`` is not more than
   ``MONO_TOLERANCE_S`` behind the newest event of the same ``run_id`` (the producer
   delivers its two lanes slightly out of stamp order, so a strict order would refuse
   real events; a duplicate is caught by ``event_id``).

It **imports nothing from IrisKey** (standard library only), so it shows the contract
a real consumer (a door controller, a logger) must implement. It decides nothing about
doors or locks (D5): it only prints what it accepted and why it refused the rest.

    python examples/consumer/iriskey_consumer.py --key-file events.key < events.jsonl
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import re
import sys
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import TextIO

SCHEMA = "iriskey.event/v1"
MAX_LINE = 64 * 1024
SEEN_LIMIT = 100_000
RUNS_LIMIT = 1_000
FUTURE_S = 5.0
MONO_TOLERANCE_S = 5.0
SIG_RE = re.compile(r"[0-9a-f]{64}")


def canonical(record: Mapping[str, object]) -> bytes:
    body = {k: v for k, v in record.items() if k != "sig"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def load_key(path: Path) -> bytes:
    text = path.read_text(encoding="ascii").strip()
    key = bytes.fromhex(text)
    if len(key) < 32:
        raise ValueError("the events key must be at least 32 bytes")
    return key


class Consumer:
    def __init__(self, key: bytes, max_age_s: float = 30.0) -> None:
        if len(key) < 32 or not 0 <= max_age_s <= 86_400:
            raise ValueError("need a 32-byte key and 0 <= max_age_s <= 86400 (0 = off)")
        self._key = key
        self._max_age = max_age_s
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._last_mono: OrderedDict[str, int] = OrderedDict()

    def check(self, line: str, now: dt.datetime | None = None) -> tuple[bool, str]:
        """(accepted, reason). Never raises on bad input."""
        if len(line) > MAX_LINE:
            return False, "too_long"
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):  # also huge integers (ValueError)
            return False, "not_json"
        if not isinstance(record, dict) or record.get("schema") != SCHEMA:
            return False, "schema"
        sig = record.get("sig")
        if sig is None:
            return False, "unsigned"
        if not isinstance(sig, str) or not SIG_RE.fullmatch(sig):
            return False, "bad_signature"
        try:
            expected = hmac.new(self._key, canonical(record), hashlib.sha256).hexdigest()
        except (TypeError, ValueError):
            return False, "bad_signature"
        if not hmac.compare_digest(sig, expected):
            return False, "bad_signature"
        event_id, run_id = record.get("event_id"), record.get("run_id")
        mono, wall = record.get("ts_mono_ns"), record.get("ts_wall")
        if not all(isinstance(v, str) for v in (event_id, run_id, wall)) or not isinstance(
            mono, int
        ):
            return False, "envelope"
        if event_id in self._seen:
            return False, "duplicate"
        try:
            when = dt.datetime.strptime(wall, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.UTC)
        except ValueError:
            return False, "envelope"
        if self._max_age > 0:
            now = now or dt.datetime.now(dt.UTC)
            age = (now - when).total_seconds()
            if age > self._max_age or age < -FUTURE_S:
                return False, "stale"
        last = self._last_mono.get(run_id)
        if last is not None and mono < last - MONO_TOLERANCE_S * 1e9:
            return False, "stale"
        self._remember(event_id)
        self._last_mono[run_id] = max(mono, last or mono)
        self._last_mono.move_to_end(run_id)
        if len(self._last_mono) > RUNS_LIMIT:
            self._last_mono.popitem(last=False)
        return True, str(record.get("event_type"))

    def _remember(self, event_id: str) -> None:
        self._seen[event_id] = None
        if len(self._seen) > SEEN_LIMIT:
            self._seen.popitem(last=False)


def bounded_lines(stream: TextIO) -> Iterator[str]:
    """Lines of ``stream``; of a line that is too long only the first part (which ``check``
    refuses), so a sender can not fill the memory."""
    while part := stream.readline(MAX_LINE + 1):
        yield part
        while part and not part.endswith("\n"):
            part = stream.readline(MAX_LINE + 1)  # skip the rest of that line


def run(lines: Iterable[str], consumer: Consumer) -> dict[str, int]:
    counts: dict[str, int] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        ok, reason = consumer.check(line)
        key = f"accepted:{reason}" if ok else f"refused:{reason}"
        counts[key] = counts.get(key, 0) + 1
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--max-age", type=float, default=30.0)
    parser.add_argument("events", nargs="?", type=Path, help="default: stdin")
    args = parser.parse_args(argv)
    consumer = Consumer(load_key(args.key_file), args.max_age)
    if args.events is None:
        sys.stdin.reconfigure(errors="replace")  # type: ignore[union-attr]
        counts = run(bounded_lines(sys.stdin), consumer)
    else:
        with args.events.open(encoding="utf-8", errors="replace") as stream:
            counts = run(bounded_lines(stream), consumer)
    print(json.dumps(counts, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

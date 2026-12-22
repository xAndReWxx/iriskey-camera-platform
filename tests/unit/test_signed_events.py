"""Sprint 12, P9-T2: HMAC-signed events and the example external consumer
(imports nothing from IrisKey). Evidence: synthetic."""

from __future__ import annotations

import ast
import datetime as dt
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

from iriskey.core.events import EventWriter, sign, verify_signature

ROOT = Path(__file__).resolve().parents[2]
CONSUMER = ROOT / "examples" / "consumer" / "iriskey_consumer.py"
spec = importlib.util.spec_from_file_location("iriskey_consumer", CONSUMER)
assert spec is not None and spec.loader is not None
cons = importlib.util.module_from_spec(spec)
sys.modules["iriskey_consumer"] = cons
spec.loader.exec_module(cons)

KEY = bytes(range(32))


def _events(n: int = 3, key: bytes = KEY) -> list[str]:
    out = io.StringIO()
    writer = EventWriter(out, source="iriskey-run", sign_key=key)
    for i in range(n):
        writer.emit("process_restarted", attempt=i, exit_code=3, delay_s=1.0)
    return out.getvalue().splitlines()


def test_events_are_signed_and_any_change_breaks_the_signature() -> None:
    line = _events(1)[0]
    record = json.loads(line)
    assert len(record["sig"]) == 64 and verify_signature(record, KEY)
    assert not verify_signature(record, bytes(32))  # another key
    record["payload"]["exit_code"] = 0
    assert not verify_signature(record, KEY)
    unsigned = json.loads(_events(1)[0])
    del unsigned["sig"]
    assert not verify_signature(unsigned, KEY)


def test_a_short_key_is_refused_and_unsigned_writers_add_no_sig() -> None:
    with pytest.raises(ValueError):
        EventWriter(io.StringIO(), sign_key=b"short")
    out = io.StringIO()
    EventWriter(out).emit("events_dropped", count=1)
    assert "sig" not in json.loads(out.getvalue())


def test_the_consumer_accepts_signed_events_once() -> None:
    c = cons.Consumer(KEY)
    lines = _events(3)
    assert [c.check(line)[0] for line in lines] == [True, True, True]
    assert c.check(lines[1]) == (False, "duplicate")


def test_the_consumer_refuses_forged_unsigned_stale_and_reordered_events() -> None:
    c = cons.Consumer(KEY, max_age_s=30)
    good = json.loads(_events(1)[0])
    forged = dict(good, payload={**good["payload"], "exit_code": 0})
    assert c.check(json.dumps(forged)) == (False, "bad_signature")
    unsigned = {k: v for k, v in good.items() if k != "sig"}
    assert c.check(json.dumps(unsigned)) == (False, "unsigned")
    other_key = _events(1, key=bytes(32))[0]
    assert c.check(other_key)[1] == "bad_signature"
    later = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=120)
    assert c.check(_events(1)[0], now=later) == (False, "stale")
    first, second = _events(2)
    assert c.check(second)[0] and c.check(first)[0]  # small reordering is allowed
    old = json.loads(_events(1)[0])
    c2 = cons.Consumer(KEY)
    newer = dict(old, event_id="f" * 32, ts_mono_ns=old["ts_mono_ns"] + 60 * 10**9)
    newer["sig"] = sign(newer, KEY)
    assert c2.check(json.dumps(newer))[0]
    assert c2.check(json.dumps(old)) == (False, "stale")  # a minute behind its run
    for junk in [
        "",
        "{",
        "[]",
        '{"schema": "x"}',
        "x" * 70_000,
        json.dumps({"schema": None}),
        '{"schema": "iriskey.event/v1", "sig": "\u00e9"}',  # non-ASCII sig: no crash
        '{"schema": "iriskey.event/v1", "n": ' + "9" * 5000 + "}",  # huge integer
    ]:
        assert c.check(junk)[0] is False


def test_the_consumer_imports_nothing_from_iriskey() -> None:
    tree = ast.parse(CONSUMER.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    assert "iriskey" not in names
    assert names <= set(sys.stdlib_module_names) | {"__future__"}


def test_the_consumer_has_no_door_logic() -> None:
    text = CONSUMER.read_text(encoding="utf-8").lower()
    code = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith(("#", '"', "'"))
    )
    for word in ("unlock", "relay", "gpio"):
        assert word not in code  # D5: the platform reports; it never opens a door


def test_the_consumer_main_on_a_file(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    key_file = tmp_path / "events.key"
    key_file.write_text(KEY.hex(), encoding="ascii")
    events = tmp_path / "events.jsonl"
    lines = _events(2)
    events.write_text("\n".join([*lines, lines[0]]) + "\n", encoding="utf-8")
    assert cons.main(["--key-file", str(key_file), str(events)]) == 0
    counts = json.loads(capsys.readouterr().out)
    assert counts == {"accepted:process_restarted": 2, "refused:duplicate": 1}


def test_the_cli_signs_when_the_events_key_exists(tmp_path: Path) -> None:
    from iriskey.app.config import parse_config
    from iriskey.cli import _signed_writer
    from iriskey.core.secret_file import create_secret_file, load_secret_file

    keys = tmp_path / "keys"
    data = tmp_path / "data"
    config = parse_config({"keys_dir": str(keys), "data_dir": str(data)})
    plain = EventWriter(io.StringIO(), source="iriskey-run")
    assert _signed_writer(plain, config) is plain  # no key file: unsigned
    create_secret_file(keys / "events.key")
    signed = _signed_writer(plain, config)
    assert signed.sign_key == load_secret_file(keys / "events.key")
    assert sign({"a": 1}, signed.sign_key) != sign({"a": 2}, signed.sign_key)


def test_real_bus_output_with_both_lanes_passes_the_consumer() -> None:
    """Code review: the bus delivers its two lanes out of stamp order."""
    from iriskey.core.events import EventBus, StreamSink

    out = io.StringIO()
    writer = EventWriter(out, source="iriskey-run", sign_key=KEY)
    bus = EventBus([StreamSink(writer)], source="iriskey-run", run_id=writer.run_id, sign_key=KEY)
    bus.register("frame_stats", frozenset({"mean"}))
    for i in range(50):
        bus.publish("frame_stats", module="frame_stats", mean=float(i))
        if i % 10 == 0:
            bus.publish("events_dropped", count=i)
    bus.close(2.0)
    c = cons.Consumer(KEY)
    results = [c.check(line) for line in out.getvalue().splitlines()]
    assert results and all(ok for ok, _ in results), results


def test_signature_check_refuses_non_hex() -> None:
    record = json.loads(_events(1)[0])
    record["sig"] = "é" * 64
    assert not verify_signature(record, KEY)


def test_a_line_without_an_end_is_never_read_into_memory() -> None:
    """ISSUE-078: the length was checked only after the whole line had been read."""
    import io

    class Counting(io.StringIO):
        longest = 0

        def readline(self, size: int = -1) -> str:  # type: ignore[override]
            text = super().readline(size)
            self.longest = max(self.longest, len(text))
            return text

        def __next__(self) -> str:
            text = super().__next__()
            self.longest = max(self.longest, len(text))
            return text

    stream = Counting("x" * (5 * cons.MAX_LINE) + "\n" + "{}\n")
    counts = cons.run(cons.bounded_lines(stream), cons.Consumer(b"k" * 32))
    assert counts == {"refused:too_long": 1, "refused:schema": 1}
    assert stream.longest <= cons.MAX_LINE + 1

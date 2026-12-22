"""Sprint 7 gate extra (network check): parsing and judging ``ss`` output.

Evidence: synthetic (recorded ``ss -tuanpH`` lines)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "network_check.py"
spec = importlib.util.spec_from_file_location("network_check", SCRIPT)
assert spec is not None and spec.loader is not None
nc = importlib.util.module_from_spec(spec)
sys.modules["network_check"] = nc
spec.loader.exec_module(nc)

SS = """\
tcp   LISTEN 0 3 127.0.0.1:8090 0.0.0.0:* users:(("python",pid=4242,fd=9))
tcp   ESTAB  0 0 127.0.0.1:8090 127.0.0.1:51000 users:(("python",pid=4242,fd=11))
tcp   LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=3))
tcp   ESTAB  0 0 192.168.1.5:22 192.168.1.9:6000 users:(("sshd",pid=900,fd=4))
"""


def test_only_the_process_sockets_are_read() -> None:
    listening, peers = nc.parse_ss(SS, 4242)
    assert listening == {"127.0.0.1:8090"}
    assert peers == {"127.0.0.1:51000"}


def test_loopback_preview_with_a_tunnel_viewer_passes() -> None:
    assert nc.judge({"127.0.0.1:8090"}, {"127.0.0.1:51000"}, "127.0.0.1:8090") == []


def test_no_preview_means_no_socket_at_all() -> None:
    assert nc.judge(set(), set(), None) == []
    assert nc.judge({"127.0.0.1:8090"}, set(), None)
    assert nc.judge(set(), {"93.184.216.34:443"}, None)


def test_a_connection_off_the_pi_fails_with_a_loopback_preview() -> None:
    problems = nc.judge({"127.0.0.1:8090"}, {"93.184.216.34:443"}, "127.0.0.1:8090")
    assert problems == ["connection to 93.184.216.34:443"]


def test_another_listener_fails() -> None:
    assert nc.judge({"127.0.0.1:8090", "0.0.0.0:9000"}, set(), "127.0.0.1:8090")


def test_nothing_seen_is_not_a_pass() -> None:
    """ISSUE-074: a failing ``ss``, or a preview that was never seen, printed pass."""
    good = {"listening": {"127.0.0.1:8090"}, "peers": set(), "preview": "127.0.0.1:8090"}
    assert nc.verdict(**good, samples=5, ss_failures=0, code=0) == []
    assert nc.verdict(**good, samples=5, ss_failures=1, code=0)
    assert nc.verdict(**good, samples=0, ss_failures=0, code=0)
    assert nc.verdict(**good, samples=5, ss_failures=0, code=3)
    never = {**good, "listening": set()}
    assert nc.verdict(**never, samples=5, ss_failures=0, code=0) == ["the preview was never seen"]

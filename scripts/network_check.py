"""Sprint 7 gate extra: no frames leave the Pi except the enabled preview (Pi only).

Starts the platform (``python -m iriskey run --seconds N`` plus the given options),
samples its sockets with ``ss`` once per second, and prints one JSON object: every
listening address and every connection of that process (TCP and UDP). Pass when the
process listens only on the configured preview address (if ``--preview``) and has no
connection to any other address. Numbers and addresses only; no frame data.

    .venv/bin/python scripts/network_check.py --seconds 20 -- --preview --video
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from iriskey.app.config import load_config


def parse_ss(text: str, pid: int) -> tuple[set[str], set[str]]:
    """(listening local addresses, peers of connections) of ``pid`` from ``ss -tuanpH``."""
    listening, peers = set(), set()
    tag = f"pid={pid},"
    for line in text.splitlines():
        if tag not in line:
            continue
        parts = line.split()
        if len(parts) < 6:
            continue
        state, local, peer = parts[1], parts[4], parts[5]
        if state in ("LISTEN", "UNCONN"):
            listening.add(local)
        else:
            peers.add(peer)
    return listening, peers


def _host(address: str) -> str:
    host = address.rsplit(":", 1)[0]
    return host.strip("[]").split("%")[0]


def judge(listening: set[str], peers: set[str], preview: str | None) -> list[str]:
    """Problems found (empty: pass). ``preview`` is ``host:port`` or None. With a
    loopback preview only loopback peers (SSH tunnel viewers) are allowed; with a LAN
    preview (``allow_lan``) its logged-in viewers may be anywhere on the LAN."""
    loopback = {"127.0.0.1", "::1"}
    lan_preview = preview is not None and _host(preview) not in loopback
    problems = [f"unexpected listener {a}" for a in sorted(listening) if a != preview]
    for peer in sorted(peers):
        if preview is None or (not lan_preview and _host(peer) not in loopback):
            problems.append(f"connection to {peer}")
    return problems


def verdict(
    listening: set[str],
    peers: set[str],
    preview: str | None,
    samples: int,
    ss_failures: int,
    code: int,
) -> list[str]:
    """``judge`` plus: did this check see anything at all? (ISSUE-074)"""
    problems = judge(listening, peers, preview)
    if samples == 0 or ss_failures:
        problems.append(f"ss gave no answer {ss_failures} times in {samples} samples")
    if preview is not None and preview not in listening:
        problems.append("the preview was never seen")
    if code != 0:
        problems.append(f"the platform ended with exit {code}")
    return problems


def _global(extra: list[str]) -> list[str]:
    """``--config FILE`` goes before the command."""
    i = extra.index("--config") if "--config" in extra else -1
    return extra[i : i + 2] if i >= 0 else []


def _local(extra: list[str]) -> list[str]:
    i = extra.index("--config") if "--config" in extra else -1
    return extra[:i] + extra[i + 2 :] if i >= 0 else list(extra)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("run_args", nargs=argparse.REMAINDER, help="-- options for 'run'")
    args = parser.parse_args(argv)
    extra = [a for a in args.run_args if a != "--"]
    ss = shutil.which("ss")
    if ss is None:
        print("network_check: 'ss' not found (Pi only)", file=sys.stderr)
        return 2
    config_arg = next((extra[i + 1] for i, a in enumerate(extra[:-1]) if a == "--config"), None)
    config = load_config(Path(config_arg) if config_arg else None)
    preview = f"{config.preview.host}:{config.preview.port}" if "--preview" in extra else None
    child = subprocess.Popen(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "iriskey", *_global(extra), "run", "--seconds", str(args.seconds)]
        + _local(extra),
        stdout=subprocess.DEVNULL,
    )
    listening: set[str] = set()
    peers: set[str] = set()
    samples = ss_failures = 0
    try:
        while child.poll() is None:
            out = subprocess.run(  # noqa: S603 - fixed tool
                [ss, "-tuanpH"], capture_output=True, text=True, check=False
            )
            ss_failures += out.returncode != 0
            got_l, got_p = parse_ss(out.stdout, child.pid)
            listening |= got_l
            peers |= got_p
            samples += 1
            time.sleep(1.0)
    finally:
        if child.poll() is None:
            child.terminate()
        code = child.wait(30)
    problems = verdict(listening, peers, preview, samples, ss_failures, code)
    print(
        json.dumps(
            {
                "evidence": "physical camera",
                "samples": samples,
                "exit_code": code,
                "listening": sorted(listening),
                "peers": sorted(peers),
                "preview": preview,
                "problems": problems,
                "pass": not problems,
            }
        )
    )
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())

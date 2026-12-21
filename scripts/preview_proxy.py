"""Watch the authenticated IrisKey preview in VLC (S7-T2). Runs on the viewer's machine.

VLC cannot answer the preview's token challenge. This proxy listens on **this
machine's loopback only**, logs in to the preview for every VLC connection, then relays
the MPEG-TS stream. Nothing is written to disk.

    # 1. tunnel to the Pi (encrypts the stream; the preview listens on the Pi's loopback)
    ssh -L 8090:127.0.0.1:8090 <pi-user>@<pi-host>
    # 2. copy the token once (it stays 0600 on both machines; never commit it)
    scp <pi-user>@<pi-host>:.config/iriskey/preview.token ~/.config/iriskey/preview.token
    # 3. run the proxy, then open tcp://127.0.0.1:8091 in VLC
    python scripts/preview_proxy.py --connect 127.0.0.1:8090 --listen-port 8091

Prints one JSON line per viewer (numbers only) to stderr.

**Note:** the local port has no login of its own: any program or user on this machine
can connect to 127.0.0.1:8091 while the proxy runs. Use it on your own single-user
laptop, and stop it (Ctrl+C) when you are done.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
from pathlib import Path

from iriskey.core.secret_file import load_secret_file
from iriskey.sinks.preview_auth import PreviewAuthError, client_handshake

DEFAULT_TOKEN = Path("~/.config/iriskey/preview.token")
MAX_VIEWERS = 2


def _relay(local: socket.socket, upstream_address: tuple[str, int], token: bytes) -> dict:
    result: dict[str, object] = {"bytes": 0, "error": None}
    local.settimeout(10)  # a viewer that stops reading frees its slot (code review)
    try:
        with socket.create_connection(upstream_address, timeout=10) as upstream:
            client_handshake(upstream, token)
            upstream.settimeout(30)
            while True:
                data = upstream.recv(65536)
                if not data:
                    break
                local.sendall(data)
                result["bytes"] = int(result["bytes"]) + len(data)  # type: ignore[arg-type]
    except PreviewAuthError as exc:
        result["error"] = f"login refused: {exc}"
    except OSError as exc:
        result["error"] = type(exc).__name__
    finally:
        local.close()
    return result


def serve(
    upstream: tuple[str, int],
    token: bytes,
    *,
    listen_port: int = 8091,
    stop: threading.Event | None = None,
    on_ready=None,  # type: ignore[no-untyped-def]
    log=None,  # type: ignore[no-untyped-def]
) -> None:
    """Accept local viewers on 127.0.0.1:``listen_port`` until ``stop`` is set."""
    stop = stop or threading.Event()
    slots = threading.Semaphore(MAX_VIEWERS)
    with socket.create_server(("127.0.0.1", listen_port)) as server:
        server.settimeout(0.2)
        if on_ready is not None:
            on_ready(server.getsockname()[1])
        while not stop.is_set():
            try:
                local, _peer = server.accept()
            except TimeoutError:
                continue
            if not slots.acquire(blocking=False):
                local.close()
                continue

            def run(conn: socket.socket = local) -> None:
                try:
                    result = _relay(conn, upstream, token)
                    if log is not None:
                        log(result)
                finally:
                    slots.release()

            threading.Thread(target=run, daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--connect", default="127.0.0.1:8090", help="preview host:port")
    parser.add_argument("--listen-port", type=int, default=8091, help="VLC: tcp://127.0.0.1:PORT")
    parser.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN)
    args = parser.parse_args(argv)
    host, _, port = args.connect.rpartition(":")
    token = load_secret_file(args.token_file)

    def log(result: dict) -> None:
        print(json.dumps(result), file=sys.stderr, flush=True)

    def ready(port_: int) -> None:
        print(f"open tcp://127.0.0.1:{port_} in VLC (Ctrl+C to stop)", file=sys.stderr)

    try:
        serve((host, int(port)), token, listen_port=args.listen_port, on_ready=ready, log=log)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

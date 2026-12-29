"""The screen for ``who_is_it.py``: the live picture, a name and which eye (laptop, demo only).
Also for ``alarm_live.py``: only MATCH, NO MATCH or NO DECISION.

    python scripts/who_screen.py --names names.json --speak -- \\
        ssh -L 8092:127.0.0.1:8092 <user>@<pi> "cd <project> && .venv/bin/python \\
        scripts/who_is_it.py --config config/red-light.yaml --subjects s001 s002 \\
        --live-token {token}"

**The names are only here**, in a private file outside the repository (``{"s001": "...", ...}``);
the Pi knows codes, never names (A19). The page is served on 127.0.0.1 and opens in the browser; its
address holds a random token. Nothing is stored. ``--speak``: also says it (Windows).

A photo of the eye passes, so this is a demo: open nothing with it. Standard library only.
"""

from __future__ import annotations

import argparse
import html
import http.server
import json
import secrets
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path

PLACEHOLDER = "{token}"
MAX_LINE = 4096
HINTS = {
    "show": "Show your {side} now.",
    "no_eye": "Look into the camera.",
    "closer": "Come closer.",
    "further": "Move back a little.",
    "open_eye": "Open your eye wide.",
    "reflection": "Turn your head a little.",
    "hold_still": "Hold still.",
    "ok": "Good. Hold still.",
    "too_dark": "The picture is too dark.",
    "too_bright": "The picture is too bright.",
    "again": "Move away. Then come back for the next try.",
}
WAIT, NEARLY_DONE = "wait", "Nearly done."  # said without the rest: that would take 3.9 s, and
# a person who looks to the side to raise the alarm waits for the end of the words (ISSUE-115)
ANSWERS = {  # of alarm_live.py: never which eye it was, or whether an alarm was sent
    WAIT: ("...", "Nearly done. Keep looking into the camera."),
    "match": ("MATCH", "Test. Not a check of a living eye."),
    "no_match": ("NO MATCH", "I do not know this eye."),
    "no_decision": ("NO DECISION", "Not clear. Try again."),
}
WHY = {
    "saved_as_other_eye": "This eye is already saved as the other one.",
    "not_the_saved_eye": "This is not the eye that was saved before.",
    "too_few_bits": "Too little of the iris was visible.",
}
SIDES = {"right": "right eye", "left": "left eye"}
SPEAKER = """
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
while ($null -ne ($line = [Console]::In.ReadLine())) {
  $voice.SpeakAsyncCancelAll()
  [void]$voice.SpeakAsync($line)
}
while ($voice.State -ne "Ready") { Start-Sleep -Milliseconds 100 }
"""
PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>IrisKey demo</title>
<style>
 body { margin: 0; font-family: system-ui, sans-serif; text-align: center;
        background: #111827; color: #fff }
 #big { font-size: 12vh; font-weight: 700; line-height: 1.15; padding-top: 2vh }
 #small { font-size: 6vh; min-height: 8vh }
 img { max-width: 96vw; max-height: 62vh; margin-top: 1vh; background: #000 }
 p { font-size: 2.2vh; color: #cbd5e1 }
 .known, .match { background: #0a7d32 }
 .stranger, .refused, .no_match { background: #b3261e }
 .saved { background: #1d4ed8 }
</style></head><body><div id="big">...</div><div id="small"></div>
<img id="live" alt="live picture">
<p>Demo: a photo of the eye would pass too. Nothing is stored.</p>
<script>
 let live = 0;
 function picture() { document.getElementById("live").src = "@LIVE@?n=" + live + "-" + Date.now(); }
 document.getElementById("live").onerror = () => setTimeout(picture, 1000);
 async function ask() {
  try {
   const s = await (await fetch("@STATE@", {cache: "no-store"})).json();
   document.getElementById("big").textContent = s.big;
   document.getElementById("small").textContent = s.small;
   document.body.className = s.kind;
   if (s.live !== live) { live = s.live; picture(); }
  } catch (e) { document.getElementById("small").textContent = "The program has ended."; }
  setTimeout(ask, 150);
 }
 ask();
</script></body></html>"""


def load_names(path: Path) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(v, str) and v for v in data.values()):
        raise ValueError('the names file must look like {"s001": "a name"}')
    return data


def words(line: str, names: dict[str, str]) -> dict[str, str] | None:
    """What the screen shows for one line of the tool; None: not a line of the tool."""
    try:
        said = json.loads(line[:MAX_LINE])
    except ValueError:
        return None
    if not isinstance(said, dict):
        return None
    state, code, eye = (str(said.get(key, "")) for key in ("state", "who", "eye"))
    name, side = names.get(code, code), SIDES.get(eye, "")
    if state in ANSWERS:
        return _show(state, *ANSWERS[state])
    if state == "known":
        return _show(state, name, side or "which eye: not noted")
    if state == "stranger":
        return _show(state, "Unknown", "I do not know this eye.")
    if state == "unclear":
        return _show(state, "Not clear", "Look into the camera again.")
    if state == "saved":
        done = said.get("count") == 2
        return _show(
            state,
            "Saved" if done else "Good",
            f"{name}, {side}. " + ("Finished." if done else "Now move away and come back."),
        )  # noqa: E501
    if state == "refused":
        why = WHY.get(str(said.get("reason")), "")
        return _show(state, "Not saved", f"{why} Now show your {side}.")
    if state == "reaction":  # of plr_try.py: one flash
        return _show(state, *_reaction(said))
    if state == "looking":
        hint = HINTS.get(str(said.get("hint")), "").replace("{side}", side)
        return _show(state, f"{name}, {side}" if side else "...", hint)
    return None


def _reaction(said: dict[str, object]) -> tuple[str, str]:
    which = f"Flash {said.get('n')} of {said.get('of')}."
    percent, after = said.get("percent"), said.get("after_ms")
    if not isinstance(percent, int):
        return "Again", f"{which} Not usable: {said.get('why')}."
    when = f" after {after / 1000:.2f} seconds" if isinstance(after, int) and percent else ""
    return f"{percent} %", f"{which} The pupil got {percent} percent smaller{when}."


def _show(kind: str, big: str, small: str) -> dict[str, str]:
    return {"kind": kind, "big": big, "small": small}


def spoken(shown: dict[str, str]) -> str:
    if shown["kind"] == WAIT:
        return NEARLY_DONE
    if shown["kind"] in ("looking", "reaction"):
        return shown["small"]
    return f"{shown['big']}, {shown['small']}"


class Screen:
    def __init__(self, names: dict[str, str], live: str, port: int = 0) -> None:
        self._names = names
        self.shown = _show("looking", "...", "Starting the camera.")
        self._started = 0  # each start of the tool is a new live picture for the page
        self.path = "/" + secrets.token_urlsafe(18)
        page = PAGE.replace("@LIVE@", html.escape(live)).replace("@STATE@", self.path + "/state")
        screen = self

        class Page(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:  # noqa: N802
                if self.path == screen.path:
                    kind, body = "text/html; charset=utf-8", page
                elif self.path == screen.path + "/state":
                    state = {**screen.shown, "live": screen._started}
                    kind, body = "application/json", json.dumps(state)
                else:
                    self.send_error(404)
                    return
                data = body.encode()
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Page)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}{self.path}"

    def feed(self, line: str, say: Callable[[str], None]) -> None:
        self._started += line.strip() == '{"state": "started"}'
        shown = words(line, self._names)
        if shown is not None and shown != self.shown:
            self.shown = shown
            say(spoken(shown))

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _speaker() -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 - fixed command, the text goes in through a pipe
        ["powershell.exe", "-NoProfile", "-Command", SPEAKER],  # noqa: S607
        stdin=subprocess.PIPE,
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0], epilog="Put the command for the Pi after --"
    )
    parser.add_argument("--names", type=Path, required=True, help="private file: code to name")
    parser.add_argument("--speak", action="store_true", help="also say it (Windows)")
    parser.add_argument("--live-port", type=int, default=8092, help="of the ssh tunnel")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("command", nargs="+", help="starts the tool on the Pi, with {token} in it")
    args = parser.parse_args(argv)
    if not any(PLACEHOLDER in part for part in args.command):
        parser.error(f"the command must contain {PLACEHOLDER}")
    try:
        names = load_names(args.names)
    except (OSError, ValueError) as exc:
        parser.error(f"cannot use the names file ({type(exc).__name__})")
    token = secrets.token_hex(16)
    screen = Screen(names, f"http://127.0.0.1:{args.live_port}/{token}")
    speaker = _speaker() if args.speak and sys.platform == "win32" else None

    def say(text: str) -> None:
        print(text, flush=True)
        if speaker is not None and speaker.stdin is not None and speaker.poll() is None:
            speaker.stdin.write(text + "\n")
            speaker.stdin.flush()

    command = [part.replace(PLACEHOLDER, token) for part in args.command]
    process = subprocess.Popen(  # noqa: S603 - the operator's own command, no shell
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
    )
    if not args.no_browser:
        webbrowser.open(screen.url)
    try:
        assert process.stdout is not None  # noqa: S101
        for line in process.stdout:
            screen.feed(line, say)
        return process.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        if process.poll() is None:
            process.terminate()
        screen.close()
        if speaker is not None and speaker.stdin is not None:
            speaker.stdin.close()
            speaker.wait(20)


if __name__ == "__main__":
    sys.exit(main())

"""Example screen for IrisKey: MATCH, NO MATCH or NO DECISION in large letters (Sprint 16).

It is a separate program and **imports nothing from IrisKey** (standard library, and the
signature check of ``iriskey_consumer.py`` next to it). For each attempt it

1. makes a new random ``attempt_id``,
2. starts the verify command you give it (on this computer, or on the Pi through ``ssh``),
3. shows the words for the person ("Come closer."),
4. shows the answer only if the event is signed with the shared ``events.key``, is fresh, was
   not seen before, **and carries this attempt's own id**.

Everything else is NO DECISION: no answer in time, a forged, old, repeated or foreign event, a
program that stops. A door program can use ``Attempt`` in the same way: open only on ``MATCH``.

**DEMO:** a result made with a match limit that was not tested on enough people (``demo``), or
from a recording instead of the camera (``input``), is never shown as a match, unless this
program was started with ``--demo``. Then the word DEMO stays on the screen all the time.

    python examples/consumer/iriskey_screen.py --key-file events.key -- \\
        ssh <user>@<pi> "cd <project> && .venv/bin/python -m iriskey verify \\
        --subject s001 --attempt-id {attempt_id}"

**Silent alarm** (Sprint 18): with ``--alarm settings.json`` one message goes to a receiver after
**every** attempt. This program never looks at what it says: ``iriskey_alarm.py`` does that later,
on its own thread, so the screen, its words and its timing are the same for every match.

``{attempt_id}`` must be in the command; it is replaced for every attempt. SPACE starts an
attempt, ESC ends the program. ``--text`` writes to the terminal instead of a window. The exit
code never says whether the eye matched.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import queue
import secrets
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from iriskey_alarm import AlarmError, AlarmSender, load_settings
from iriskey_consumer import Consumer, bounded_lines, load_key

PLACEHOLDER = "{attempt_id}"
MATCH, NO_MATCH, NO_DECISION = "MATCH", "NO MATCH", "NO DECISION"
READY = "READY"
MAX_LINES = 10_000  # of one attempt; an attempt has fewer than 100

HINTS = {
    "no_eye": "Look into the camera.",
    "closer": "Come closer.",
    "further": "Move back a little.",
    "hold_still": "Hold still.",
    "open_eye": "Open your eye wide.",
    "reflection": "Turn a little: there is a reflection.",
    "too_dark": "Too dark.",
    "too_bright": "Too bright.",
    "ok": "Good. Hold still.",
    "wait": "Nearly done. Look into the camera.",
    "done": "Done.",
}
WHY = {
    "too_many_tries": "Too many tries. Wait some minutes.",
    "no_templates": "Nobody is enrolled under this code.",
    "gallery_error": "The saved iris code cannot be read.",
    "no_threshold": "There is no tested match limit yet.",
    "not_calibrated": "The pupil test is not set up yet.",
    "no_stimulus": "The flash light is not ready.",
    "light_limit": "The infrared light has reached its limit. Try again later.",
    "no_light": "The infrared light did not switch on.",
    "aim_timeout": "The eye was not in the right place in time.",
    "frames_ended": "The camera stopped too early.",
    "quality": "The pictures were not good enough.",
    "too_few_bits": "Too little of the iris was visible.",
    "too_many_templates": "Too many saved codes for this person.",
    "liveness": "The pupil did not react like a living eye.",
    "unclear": "The answer is not clear. Try again.",
}


@dataclass(frozen=True)
class Answer:
    verdict: str  # MATCH, NO_MATCH or NO_DECISION
    why: str = ""


class Attempt:
    """One question and its one answer. Feed it every line the platform sends."""

    def __init__(self, consumer: Consumer, attempt_id: str, *, allow_demo: bool) -> None:
        if len(attempt_id) < 16:
            raise ValueError("the attempt id must be random and at least 16 characters long")
        self._consumer = consumer
        self._id = attempt_id
        self._allow_demo = allow_demo
        self.hint = ""
        self.answer: Answer | None = None
        self.record: dict[str, object] | None = None  # the event behind the answer
        self.refused: Counter[str] = Counter()

    def feed(self, line: str, now: dt.datetime | None = None) -> None:
        """Never raises on bad input. After the first valid answer nothing changes it."""
        if not line.strip() or self.answer is not None:
            return
        ok, reason = self._consumer.check(line.strip(), now)
        if not ok:
            self.refused[reason] += 1
            return
        record = json.loads(line)
        payload = record.get("payload")
        if not isinstance(payload, dict) or payload.get("attempt_id") != self._id:
            if record.get("event_type") == "verify_result":
                self.refused["foreign"] += 1  # a real answer, but to another question
            return
        if record["event_type"] == "guide":
            self.hint = HINTS.get(str(payload.get("hint")), "")
        elif record["event_type"] == "verify_result":
            self.answer, self.record = self._judge(payload), record

    def _judge(self, payload: dict[str, object]) -> Answer:
        decision = payload.get("decision")
        if decision == "no_match":
            return Answer(NO_MATCH)
        if decision != "match":
            return Answer(NO_DECISION, WHY.get(str(payload.get("reason")), ""))
        # Exactly False and exactly "camera": a missing or strange field is not a match.
        real = payload.get("demo") is False and payload.get("input") == "camera"
        if real or self._allow_demo:
            return Answer(MATCH)
        return Answer(NO_DECISION, "This was only a demo result (see --demo).")

    def end(self, why: str) -> Answer:
        """The platform stopped or the time is over."""
        if self.answer is None:
            if self.refused["stale"]:
                why = "Check the clocks: the answer was too old or from the future."
            elif self.refused["bad_signature"] or self.refused["unsigned"]:
                why = "The answer was not signed with the right key."
            self.answer = Answer(NO_DECISION, why)
        return self.answer


class Session:
    """Runs the verify command for one attempt at a time; ``poll`` never blocks."""

    def __init__(
        self,
        command: list[str],
        consumer: Consumer,
        *,
        allow_demo: bool,
        timeout_s: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._command = command
        self._consumer = consumer
        self._allow_demo = allow_demo
        self._timeout = timeout_s
        self._clock = clock
        self._process: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._until = 0.0
        self.attempt: Attempt | None = None

    def start(self) -> None:
        attempt_id = secrets.token_hex(16)
        self.attempt = Attempt(self._consumer, attempt_id, allow_demo=self._allow_demo)
        self._until = self._clock() + self._timeout
        if self._process is not None and self._process.poll() is None:
            self.attempt.end("The attempt before this one is still ending. Try again.")
            return
        command = [part.replace(PLACEHOLDER, attempt_id) for part in self._command]
        try:
            self._process = subprocess.Popen(  # noqa: S603 - the operator's own command, no shell
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            self.attempt.end(f"The verify command did not start ({type(exc).__name__}).")
            return
        self._lines = queue.Queue()
        args = (self._process, self._lines)
        threading.Thread(target=self._read, args=args, daemon=True).start()

    @staticmethod
    def _read(process: subprocess.Popen[str], lines: queue.Queue[str | None]) -> None:
        if process.stdout is not None:
            with process.stdout as stream:
                # Always read to the end, so the platform never waits for this program.
                for n, line in enumerate(bounded_lines(stream)):
                    if n < MAX_LINES:
                        lines.put(line)
        lines.put(None)

    def poll(self) -> Attempt:
        attempt = self.attempt
        if attempt is None:
            raise RuntimeError("start() first")
        while attempt.answer is None:
            try:
                line = self._lines.get_nowait()
            except queue.Empty:
                break
            if line is None:
                attempt.end("The platform stopped without an answer.")
            else:
                attempt.feed(line)
        if attempt.answer is None and self._clock() >= self._until:
            attempt.end("No answer in time.")
            self.stop()
        return attempt

    def stop(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()


AfterAnswer = Callable[[Attempt], None]  # what follows when the answer is on the screen


def nothing_follows(_attempt: Attempt) -> None:
    pass


def run_text(session: Session, demo: bool, after: AfterAnswer = nothing_follows) -> None:
    if demo:
        print("*** DEMO ***", flush=True)
    session.start()
    shown = ""
    while (attempt := session.poll()).answer is None:
        if attempt.hint and attempt.hint != shown:
            shown = attempt.hint
            print(shown, flush=True)
        time.sleep(0.02)
    print(attempt.answer.verdict + (" (DEMO)" if demo else ""), flush=True)
    if attempt.answer.why:
        print(attempt.answer.why, flush=True)
    after(attempt)


COLOURS = {MATCH: "#0a7d32", NO_MATCH: "#b3261e", NO_DECISION: "#5f6368", READY: "#111827"}


class Window:
    """The large letters. After ``hold_s`` the answer goes away: it is for one person."""

    def __init__(
        self,
        session: Session,
        demo: bool,
        hold_s: float,
        fullscreen: bool,
        after: AfterAnswer = nothing_follows,
    ) -> None:
        import tkinter as tk  # not needed for --text

        self._session = session
        self._after = after
        self._hold = hold_s
        self._running = False
        self._clear_at: float | None = None
        self.root = tk.Tk()
        self.root.title("IrisKey" + (" DEMO" if demo else ""))
        self.root.geometry("900x500")
        self.root.attributes("-fullscreen", fullscreen)
        if demo:  # its own line, never covered by an answer
            tk.Label(
                self.root, text="DEMO", bg="#facc15", fg="black", font=("TkDefaultFont", 36, "bold")
            ).pack(side="top", fill="x")
        self._big = tk.Label(self.root, fg="white", font=("TkDefaultFont", 72, "bold"))
        self._big.pack(expand=True, fill="both")
        self._small = tk.Label(self.root, fg="white", font=("TkDefaultFont", 28), wraplength=860)
        self._small.pack(side="bottom", fill="x", ipady=24)
        self.root.bind("<space>", lambda _event: self.start())
        self.root.bind("<Escape>", lambda _event: self.close())
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.show(READY, "Press SPACE.")

    def show(self, big: str, small: str) -> None:
        colour = COLOURS.get(big, COLOURS[READY])
        self.root.configure(bg=colour)
        self._big.configure(text=big, bg=colour)
        self._small.configure(text=small, bg=colour)

    @property
    def text(self) -> tuple[str, str]:
        return str(self._big.cget("text")), str(self._small.cget("text"))

    def start(self) -> None:
        if not self._running:
            self._running, self._clear_at = True, None
            self.show("...", "Look into the camera.")
            self._session.start()

    def tick(self) -> None:
        if self._running:
            attempt = self._session.poll()
            if attempt.answer is not None:
                self._running = False
                self._clear_at = time.monotonic() + self._hold
                self.show(attempt.answer.verdict, attempt.answer.why)
                self._after(attempt)
            elif attempt.hint:
                self.show("...", attempt.hint)
        elif self._clear_at is not None and time.monotonic() >= self._clear_at:
            self._clear_at = None
            self.show(READY, "Press SPACE.")
        self.root.after(50, self.tick)

    def close(self) -> None:
        self._session.stop()
        self.root.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0], epilog="Put the verify command after --"
    )
    parser.add_argument("--key-file", type=Path, required=True, help="copy of events.key")
    parser.add_argument("--demo", action="store_true", help="also show untested matches, as DEMO")
    parser.add_argument("--text", action="store_true", help="terminal instead of a window")
    parser.add_argument("--fullscreen", action="store_true")
    parser.add_argument("--alarm", type=Path, help="settings of the silent alarm (private file)")
    parser.add_argument("--timeout", type=float, default=60.0, help="seconds for one attempt")
    parser.add_argument("--max-age", type=float, default=10.0, help="seconds an event stays valid")
    parser.add_argument("--hold", type=float, default=5.0, help="seconds the answer stays visible")
    parser.add_argument("command", nargs="+", help="the verify command, with {attempt_id} in it")
    args = parser.parse_args(argv)
    if not any(PLACEHOLDER in part for part in args.command):
        parser.error(f"the command must contain {PLACEHOLDER}")
    if not (1 <= args.timeout <= 600 and 1 <= args.max_age <= 300 and 1 <= args.hold <= 60):
        parser.error("--timeout must be 1..600, --max-age 1..300, --hold 1..60 seconds")
    try:
        consumer = Consumer(load_key(args.key_file), args.max_age)
    except (OSError, ValueError) as exc:
        parser.error(f"cannot use the key file ({type(exc).__name__})")
    sender = None
    if args.alarm is not None:
        try:  # a mistake is shown now, to the operator, and never later at the door
            sender = AlarmSender(load_settings(args.alarm))
        except (AlarmError, OSError) as exc:
            why = exc if isinstance(exc, AlarmError) else type(exc).__name__
            parser.error(f"cannot use the alarm settings: {why}")

    def after(attempt: Attempt) -> None:  # the same for every answer: it only fills a queue
        if sender is not None and attempt.answer is not None:
            sender.report(attempt.record, attempt.answer.verdict == MATCH)

    session = Session(args.command, consumer, allow_demo=args.demo, timeout_s=args.timeout)
    try:
        if args.text:
            run_text(session, args.demo, after)
        else:
            window = Window(session, args.demo, args.hold, args.fullscreen, after)
            window.tick()
            window.root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        session.stop()
        if sender is not None:
            sender.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

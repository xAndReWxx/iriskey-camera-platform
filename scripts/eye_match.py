"""Is this the enrolled eye? A test tool for one's own eye (Sprint 15, A39).

``iriskey verify`` never says MATCH without a flash and a check of the pupil reaction, and those
are not ready. This script shows how well the **iris comparison alone** works: it aims like
``iriskey enrol``, takes pictures for two seconds, saves nothing, and compares the iris code with
the saved one (demo limit from published work, ``config/verify/threshold-demo.yaml``).

    .venv/bin/python -m iriskey --config config/red-light.yaml enrol --subject s001 --eye right
    .venv/bin/python scripts/eye_match.py --config config/red-light.yaml --subject s001

**A photo or a video of the eye passes this test.** So it is not a verification: it sends no
``verify_result`` event, nothing may be opened because of it, and its last line always says so.
It prints words and one JSON line (``demo: true``), never a distance or a score. Exit code
0: the test ran, whatever the answer is; anything else: it did not.

``--source replay --recording <folder> --lock-dir <private folder>``: the same on a recording.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

from iriskey.app.biometrics import AnyThreshold, Gallery
from iriskey.app.config import ConfigError, load_config
from iriskey.app.exit_codes import EXIT_OK, EXIT_USAGE
from iriskey.app.live import IterFeed, LiveSession
from iriskey.app.recognise import WHY, Recogniser, RecogniseRequest
from iriskey.app.runner import UsageError
from iriskey.app.verify_files import load_threshold
from iriskey.camera.capture import CaptureManager
from iriskey.cli import Words, camera_source
from iriskey.core.events import EventWriter
from iriskey.sinks.datadir import DataDirError

ANSWERS = {
    "match": ("same_eye", "SAME EYE."),
    "no_match": ("other_eye", "NOT THE SAME EYE."),
    "no_decision": ("no_answer", "NO ANSWER."),
}
NOTE = (
    "Test of the iris comparison only: a photo of the eye would pass too, and the limit was not "
    "tested on enough people. Open nothing with it."
)


class EyeMatch(Recogniser):
    def match(self, request: RecogniseRequest, show: Callable[[str], None]) -> int:
        limit = load_threshold(self._config.verify.files_path, demo=True)
        if limit is None:
            raise UsageError("threshold-demo.yaml is missing")
        try:
            gallery = self._gallery(request.subject)
        except DataDirError as exc:
            return self._storage(exc)
        if gallery is None or gallery.errors:
            raise UsageError(WHY["no_templates" if gallery is None else "gallery_error"])

        def look(session: LiveSession) -> None:
            show(json.dumps(compare(session, gallery, request, limit, self._tell)))

        if request.recording is not None:
            with self._replay(request) as source:
                look(self._session(IterFeed(source), request, source.info.width, source))
            return EXIT_OK

        def task(manager: CaptureManager) -> int:
            self._live(manager, request, look)
            return EXIT_OK

        return self._run_camera(request.lock(), task)


def compare(
    session: LiveSession,
    gallery: Gallery,
    request: RecogniseRequest,
    limit: AnyThreshold,
    tell: Callable[[str], None],
) -> dict[str, object]:
    best = session.best_code()
    if isinstance(best, str):
        decision, reason = "no_decision", best
    else:
        result = gallery.verify(request.subject, best[0], limit)
        decision, reason = result.decision, result.reason
    answer, words = ANSWERS[decision]
    tell(f"{words} {WHY.get(reason, '')}".strip())
    tell(NOTE)
    marks = {"liveness": False, "demo": True}  # the limit is always the untested one (A36)
    return {"test": "iris comparison only", "answer": answer, "reason": reason, **marks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path)
    parser.add_argument("--subject", required=True, help="the code, never a name")
    parser.add_argument("--source", choices=("camera", "replay"), default="camera")
    parser.add_argument("--recording", type=Path, help="with --source replay")
    parser.add_argument("--lock-dir", type=Path, help="with --source replay")
    args = parser.parse_args(argv)
    if (args.source == "replay") != (args.recording is not None):
        parser.error("--source replay and --recording belong together")
    if args.source == "camera" and args.lock_dir is not None:
        parser.error("--lock-dir is only for --source replay (A6: one lock path)")

    tell = Words()  # a terminal that nobody reads must not keep the camera (ISSUE-086)
    try:
        request = RecogniseRequest(args.subject, recording=args.recording, lock_dir=args.lock_dir)
        tool = EyeMatch(load_config(args.config), EventWriter(sys.stderr), camera_source, tell)
        return tool.match(request, lambda line: print(line, flush=True))
    except (UsageError, ConfigError) as exc:
        tell(f"eye_match: {exc}")
        return EXIT_USAGE
    finally:
        tell.close()


if __name__ == "__main__":
    sys.exit(main())

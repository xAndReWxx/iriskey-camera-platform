# Sprint 14: algorithms and live path

Date: 2026-12-23 · Branch `sprint14/live-path` · Evidence: **synthetic** and **replay**. No camera, no
infrared and no person was used for these results. Gate: PASS on the laptop and the Pi (`sprint-16.md`).

| Task | State |
|---|---|
| S14-T1 old infrared videos | **waits for the user**: which files show only the user's eye (ISSUE-081). Nobody opened them |
| S14-T2 pupil, iris edge, masks | done on drawn eyes: wrong finds 102 → 1 of 200 (infrared scenes). Iris edge and mask measured, no change needed. `s14-t2.md` |
| S14-T3 public pictures | **waits** for pictures in `data/public/` |
| S14-T4 focus, exposure, px/mm | **waits** for the light and a printed eye |
| S14-T5 `enrol` and `verify` | built and tested on drawn eyes. `docs/verify.md` |

## Found by the code review and fixed (ISSUE-083 to 087)

Three attacks gave a MATCH on drawn eyes and are refused now: a print that is swapped for another
living eye with bad pictures, a print that is pulled back after the flash, and two photos with
different pupils. The limit on tries could be reset by a match or by a jump of the clock. The
attacks are now part of the gate.

## What works

- `iriskey enrol` and `iriskey verify` with one camera owner, fixed exposure, words for the person,
  the sharpest picture, a flash at a random time, and 5 tries in 10 minutes.
- The right drawn eye matches (only with `--demo`), another one does not, a print is refused, and
  lost frames or a changed eye give no decision.
- A missing match limit or liveness file always gives `no_decision`.

## What does not

- **A real MATCH is not possible yet.** Missing: liveness ranges (Sprint 15), a tested match limit
  (Sprint 17), the confirmed flash LED, and the approved infrared light.
- One attempt needs more infrared time than the limits allow (ISSUE-082).
- **A device that sees the flash and then plays a video of the enrolled eye would pass** (ISSUE-087).
- A picture without a pupil costs about 50 ms on the Pi (ISSUE-056).
- The pupil detector is still not shown to work on a real eye.

# Events (v1)

Written by `src/iriskey/core/events.py`, one JSON object per line (stdout by default;
P1-T8). Schema v1 (P4-T3) keeps the v0 envelope and adds a field list per event:
**unknown event types and unknown payload fields are refused** (`EVENT_FIELDS`). A new
event type is one new entry there; the envelope never changes.

- `EventWriter.emit()`: synchronous, main thread (runner, supervisor).
- `EventBus.publish()`: capture thread and module threads. Checked in the caller's
  thread, then queued and delivered by a writer thread to the sinks: the stream
  (stdout), `JsonlSink` (`src/iriskey/sinks/jsonl.py`, file mode 0600, no symlinks) and
  `CallbackSink` (in-process). Two lanes: core events (lifecycle, errors) are delivered
  first and never wait behind module data events; module data events are bounded and a
  full queue drops new ones (count follows as `events_dropped`). A slow sink never
  blocks the camera, and `close()` never blocks longer than its timeout.

**Module events** are declared by each module in its manifest (`emits = {event:
fields}`) and registered on the EventBus by the `ModuleRunner`; they are not in the
core list and a module can never reuse a core name. Every module event has the field
`module`. Per-frame payloads should carry `frame_index` (and `sensor_ts_ns` when
timing matters): `ts_mono_ns` is the publish time, not the capture time. Per-frame
results at the full frame rate do not belong in events (A16).

## Envelope

| Key | Type | Meaning |
|---|---|---|
| `schema` | str | `iriskey.event/v1` (v0 had the same envelope) |
| `event_type` | str | one of the names below |
| `event_id` | str | 32 hex characters, unique per event |
| `ts_wall` | str | UTC, ISO-8601 with `Z` |
| `ts_mono_ns` | int | monotonic clock of the process (ns) |
| `source` | str | `iriskey-<command>` (`iriskey-run`, `iriskey-supervise`, ...) |
| `run_id` | str | 16 hex characters, one per process (ties a process's events together) |
| `attempt` | int | restart attempt under the supervisor (0 = first start) |
| `payload` | object | the fields below; **scalars only** (str, int, float, bool, null) |
| `sig` | str | only when `events.key` exists (Sprint 12, A29): 64 hex characters, HMAC-SHA256 with that key over the record **without** `sig`, serialised as Python `json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)` (ASCII-escaped). Consumers: check it with a constant-time compare, refuse a repeated `event_id`, refuse old `ts_wall` only if the clocks are synced (the Pi has no hardware clock), and allow a few seconds of `ts_mono_ns` reordering within a `run_id` (the two bus lanes are delivered out of stamp order); see `examples/consumer` |

No event may carry an image, template, frame data, a path or a subject name (rule 6,
gate S9): arrays, bytes, lists, dicts, non-finite numbers and text longer than 200
characters are refused (only `error` texts are cut to 200 characters); integers must
fit in 64 bits.

## Events

| `event_type` | Payload | When |
|---|---|---|
| `camera_started` | `profile`, `camera`, `width`, `height`, `fps` | the camera is owned and the capture loop runs |
| `camera_stopped` | `exit_code`, `frames`, `sensor_gaps` (times the sensor skipped frames, ISSUE-015) | end of every session that started. `exit_code` is the session's result; a signal held during cleanup is raised after the camera close and reported by `process_stopped`. Only a close failure (`camera_error: close_failed`) can follow it |
| `camera_error` | `reason`, `error` | the process will exit 3 (restart); only after a `close_failed` of a session that had already ended it keeps that session's exit code (A33). `reason`: `busy`, `start_failed`, `close_failed`, `failed` (source failure, incl. stall), `simulated` (fault injection), `unresponsive` (an encoder or still call failed or timed out, or the capture thread is stuck in the camera library) |
| `storage_error` | `error` | exit 4 (no restart): data dir unsafe or missing, disk full at a start, output file failed. A burst or video that was not written completely also ends the session with exit 4 (ISSUE-076) |
| `internal_error` | `error` | exit 1 (no restart): a bug, not the camera |
| `recording_started` | `kind` (`video`, `burst`), `name`, `encrypted` (S7-T1: always true from the app) | a recording began (name only, no path) |
| `recording_stopped` | `kind`, `name`, `seconds`, `size_bytes`, `segments`, `stopped_by`, `error` | video ended. `stopped_by`: `user`, `max_seconds`, `disk_space`, `write_error`, `capture_ended`, `resume_failed` |
| `burst_written` | `name`, `complete`, `frames`, `recorder_drops`, `error` | a raw Y burst is on the card |
| `still_taken` | `name`, `width`, `height` | a still was written (PGM + JSON) |
| `preview_listening` | `host`, `port`, `authenticated` (true since S7-T2) | the preview stream accepts viewers (each must answer the token challenge) |
| `preview_stopped` | `stopped_by`, `clients_total`, `clients_dropped_slow`, `encoder_errors`, `clients_auth_failed` (S7-T2) (and `error` for `bind_failed`) | `stopped_by`: `user`, `capture_ended`, `encoder_failed`, `bind_failed` |
| `process_stopped` | `reason` (`signal`, `supervisor_gone`), `exit_code` | the process ends on a signal (128+n), or because its supervisor is gone (0) |
| `process_restarted` | `attempt`, `exit_code`, `delay_s` | the supervisor starts the child again |
| `supervisor_stopped` | `reason` (`child_exited`, `too_many_restarts`, `interrupted`), `exit_code`, (`restarts`, `window_s`) | the supervisor ends |

| `module_started` | `module`, `version`, `policy`, `budget_ms` | a vision module's runner started (P4-T2) |
| `module_stopped` | `module`, `frames`, `events`, `overruns`, `errors`, `bus_dropped`, `processing_p95_ms` | the runner stopped normally |
| `module_failed` | `module`, `reason` (`exception`, `hang`, `budget`, `bad_event`), `error`, `frames` | the module was stopped; the camera keeps running |
| `events_dropped` | `count` | the EventBus data queue was full; this many module events were lost |
| `verify_result` | `decision`, `reason`, `templates`, `demo`, `attempt_id`, `input`, `eye` | 1:1 verification (Sprint 10, A26): `match` / `no_match` / `no_decision` (`reason`: `no_templates`, `gallery_error`, `too_few_bits`, `unclear` (it could be either of the two saved eyes: try again), `too_many_templates` (more than the evaluation compared, A32), `liveness`, `quality`, and from the live path (A36) `too_many_tries`, `no_threshold`, `not_calibrated`, `no_stimulus`, `aim_timeout`, `frames_ended`, with infrared also `light_limit`, `no_light` (A38), see `docs/verify.md`); number of templates compared. `demo: true`: made with a limit nobody tested on enough people. **A consumer that opens or switches something must accept only `decision: match` with `demo: false`, `input: camera` and its own `attempt_id`.** **No distance, no score list, no subject code.** `eye` (Sprint 18, A41): 64 hex characters in **every** `verify_result`: HMAC-SHA256 with `eye.key` over `iriskey.eye/v2`, `event_id`, `attempt_id` and the value, joined by a zero byte. The value is `<eye>/<look>`, each word filled to 5 characters. The eye: `none `, `right` or `left ` (of the person). The look: `none `, `right`, `left `, `up   ` or `blind` (the eye was not seen long enough to say it). Version 2 since 2026-12-29 (A42): platform and door program must be updated together; until then no value fits. Only a match says something, every other answer is `none /none `. A program without `eye.key` cannot read it and must ignore it; the writer refuses a plain word there |
| `enrol_result` | `decision`, `reason`, `templates`, `attempt_id`, `input` | enrolment (Sprint 14): `stored` / `refused` (`reason`: `aim_timeout`, `frames_ended`, `light_limit`, `no_light`, `few_good_pictures`, `pictures_disagree`, `too_few_bits`, `saved_as_other_eye`, `not_the_saved_eye`); number of templates of this person now |
| `guide` | `hint`, `attempt_id`, `input` | the word for the person changed (Sprint 14): `no_eye`, `closer`, `further`, `hold_still`, `open_eye`, `reflection`, `too_dark`, `too_bright`, `ok`, `wait` (the measurement is over, keep looking: the same for everybody), `done`. Words only, never a size or distance |
| `identify_result` | `identified`, `skipped` | 1:N identification: whether a subject was found (not which one) and how many subjects were skipped for a gallery error |
| `liveness_result` | `decision`, `reasons`, `attempt_id`, `input` | PLR liveness of one attempt (Sprint 12, A28): `live` / `not_live` / `not_calibrated` / `invalid`; reason names joined by commas, e.g. `no_constriction`, `latency`, `velocity`, `coverage`, `jump` (smaller in one step: photos, ISSUE-087), `dropped_frames`, `eye_changed` (another eye after the flash), `no_reflex_frame` (no good picture of the smallest pupil, A34, ISSUE-083), `size_changed` (the eye came nearer or went away, or the pupil did not get smaller within its iris, ISSUE-084) |
| `ir_on` / `ir_off` / `ir_refused` / `ir_fault` | `seconds` / `reason` | IR interlock (Sprint 8, A23): a pulse, its end (`deadline`, `requested`, `watchdog`, `disarm`, `close`, `fault_retry`), a refusal, a GPIO fault |
| `stimulus_on` / `stimulus_off` / `stimulus_refused` / `stimulus_fault` | `flash_ms` / `reason` | PLR stimulus LED (Sprint 11, A28); the onset time itself goes through the results channel, not events |
| `gallery_error` | `damaged`, `stale_format` | counts of subjects whose templates could not be used (refused, never skipped silently) |

### Module events (declared in the module's manifest)

| Module | `event_type` | Payload | When |
|---|---|---|---|
| `frame_stats` | `frame_stats` | `module`, `frame_index`, `mean`, `std`, `frames` | Y-plane level every N frames (setting `every_n`) |
| `eye` | `pupil_found` | `module`, `frame_index`, `diameter_mm` | first pupil, or again after `pupil_lost` |
| `eye` | `pupil_lost` | `module`, `frame_index` | no pupil for longer than `max_blink_ms` |
| `eye` | `blink` | `module`, `frame_index`, `duration_ms` | a short loss that ended (duration from `SensorTimestamp`) |
| `eye` | `iris_quality_passed` | `module`, `frame_index`, `iris_px`, `edge_blur_px`, `occlusion` | quality result changed to pass |
| `eye` | `iris_quality_failed` | the same + `reasons` (comma list: `iris_small`, `blur`, `occluded`, `pupil_ratio`, `glints`, `weak_pupil`, `no_iris`) | quality result or reasons changed |
| `eye` | `pupil_summary` | `module`, `frame_index`, `frames`, `found_pct`, `diameter_mm_median`, `diameter_mm_min`, `diameter_mm_max`, `occluded_pct`, `blinks`, `quality_pass_pct`, `scale` (`calculated`/`configured`) | every `summary_every` frames |

The `eye` module never emits pupil positions per frame (A16).

Exit codes: `src/iriskey/app/exit_codes.py` (decision A14).

## Known limits
- Fields are checked by name and type (scalar), not by value range; required fields are
  not enforced (emitters are in this repo and covered by tests).

# Events (v1)

Written by `src/iriskey/core/events.py`, one JSON object per line (stdout by default;
P1-T8). Schema v1 (P4-T3) keeps the v0 envelope and adds a field list per event:
**unknown event types and unknown payload fields are refused** (`EVENT_FIELDS`). A new
event type is one new entry there; the envelope never changes.

- `EventWriter.emit()`: synchronous, main thread (runner, supervisor).
- `EventBus.publish()`: capture thread and module threads. Checked in the caller's
  thread, then a bounded queue and a writer thread deliver it to the sinks: the stream
  (stdout), `JsonlSink` (`src/iriskey/sinks/jsonl.py`, file mode 0600, no symlinks) and
  `CallbackSink` (in-process). A full queue drops the event; the count follows as
  `events_dropped`. A slow sink never blocks the camera.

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

No event may carry an image, template, frame data, a path or a subject name (rule 6,
gate S9): arrays, bytes, lists, dicts, non-finite numbers and text longer than 200
characters are refused (only `error` texts are cut to 200 characters).

## Events

| `event_type` | Payload | When |
|---|---|---|
| `camera_started` | `profile`, `camera`, `width`, `height`, `fps` | the camera is owned and the capture loop runs |
| `camera_stopped` | `exit_code`, `frames` | end of every session that started. `exit_code` is the session's result; a signal held during cleanup is raised after the camera close and reported by `process_stopped`. Only a close failure (`camera_error: close_failed`) can follow it |
| `camera_error` | `reason`, `error` | the process will exit 3 (restart). `reason`: `busy`, `start_failed`, `close_failed`, `failed` (source failure, incl. stall), `simulated` (fault injection), `unresponsive` (an encoder or still call failed or timed out) |
| `storage_error` | `error` | exit 4 (no restart): data dir unsafe or missing, disk full at a start, output file failed. Exception: a burst not written in time at the end of a session is reported without changing the exit code |
| `internal_error` | `error` | exit 1 (no restart): a bug, not the camera |
| `recording_started` | `kind` (`video`, `burst`), `name` | a recording began (name only, no path) |
| `recording_stopped` | `kind`, `name`, `seconds`, `size_bytes`, `segments`, `stopped_by`, `error` | video ended. `stopped_by`: `user`, `max_seconds`, `disk_space`, `write_error`, `capture_ended`, `resume_failed` |
| `burst_written` | `name`, `complete`, `frames`, `recorder_drops`, `error` | a raw Y burst is on the card |
| `still_taken` | `name`, `width`, `height` | a still was written (PGM + JSON) |
| `preview_listening` | `host`, `port`, `authenticated` (false) | the preview stream accepts viewers |
| `preview_stopped` | `stopped_by`, `clients_total`, `clients_dropped_slow`, `encoder_errors` (and `error` for `bind_failed`) | `stopped_by`: `user`, `capture_ended`, `encoder_failed`, `bind_failed` |
| `process_stopped` | `reason` (`signal`, `supervisor_gone`), `exit_code` | the process ends on a signal (128+n), or because its supervisor is gone (0) |
| `process_restarted` | `attempt`, `exit_code`, `delay_s` | the supervisor starts the child again |
| `supervisor_stopped` | `reason` (`child_exited`, `too_many_restarts`, `interrupted`), `exit_code`, (`restarts`, `window_s`) | the supervisor ends |

| `module_started` | `module`, `version`, `policy`, `budget_ms` | a vision module's runner started (P4-T2) |
| `module_stopped` | `module`, `frames`, `events`, `overruns`, `errors`, `bus_dropped`, `processing_p95_ms` | the runner stopped normally |
| `module_failed` | `module`, `reason` (`exception`, `hang`, `budget`, `bad_event`), `error`, `frames` | the module was stopped; the camera keeps running |
| `frame_stats` | `module`, `frame_index`, `mean`, `std`, `frames` | module `frame_stats`: Y-plane level every N frames |
| `events_dropped` | `count` | the EventBus queue was full; this many events were lost |

Exit codes: `src/iriskey/app/exit_codes.py` (decision A14).

## Known limits
- Fields are checked by name and type (scalar), not by value range; required fields are
  not enforced (emitters are in this repo and covered by tests).

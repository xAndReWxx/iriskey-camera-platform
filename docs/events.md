# Events (v0)

Written by `src/iriskey/core/events.py`, one JSON object per line on stdout (P1-T8).
The envelope already has the shape planned for schema v1 (P4-T3); P4-T3 adds schema
validation, the EventBus and sinks (JSONL file, callbacks).

## Envelope

| Key | Type | Meaning |
|---|---|---|
| `schema` | str | `iriskey.event/v0` |
| `event_type` | str | one of the names below |
| `event_id` | str | 32 hex characters, unique per event |
| `ts_wall` | str | UTC, ISO-8601 with `Z` |
| `ts_mono_ns` | int | monotonic clock of the process (ns) |
| `source` | str | `iriskey-<command>` (`iriskey-run`, `iriskey-supervise`, ...) |
| `run_id` | str | 16 hex characters, one per process (ties a process's events together) |
| `attempt` | int | restart attempt under the supervisor (0 = first start) |
| `payload` | object | the fields below; **scalars only** (str, int, float, bool, null) |

No event may carry an image, template, frame data, a path or a subject name (rule 6,
gate S9): arrays, bytes, lists and dicts are refused by the writer.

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

Exit codes: `src/iriskey/app/exit_codes.py` (decision A14).

## Known limits of v0
- `emit()` is synchronous and for the main thread only. Events from the capture thread
  or module threads (`frames_dropped`, `module_failed`) need the bounded queue and
  writer thread of P4-T3 first.
- No schema file yet; the field lists above are the contract until P4-T3.

---
name: camera-benchmarking
description: Running and reading IrisKey camera benchmarks (workloads W1-W4, FPS, drops, latency percentiles, CPU, RSS, thermal) for the Sprint 3 characterization and the Sprint 4 language gate G1. Use when planning, running or interpreting any performance measurement.
---

# Camera benchmarking (IrisKey)

Full benchmark plan: `docs/reference/plan-detailed.md` section 9 (Gate G1).

## Workloads
| ID | Content |
|---|---|
| W1 | Capture only (Y plane), 120 fps crop and 56 fps |
| W2 | W1 + crop + CLAHE + blur |
| W3 | W2 + pupil detection + ellipse fit |
| W4 | W2 + one ONNX segmentation model on the ROI |

Same sensor mode, controls and target in every run; 10 minutes each; W1 and W3 also a
60-minute soak. Tests are `@pytest.mark.perf` and run on the Pi only.

## Metrics (all required)
- sustained FPS; drop % from `SensorTimestamp` gaps (not wall clock);
- latency `SensorTimestamp` → end of processing: p50, p95, p99;
- CPU per core, RSS and peak RSS;
- temperature and `vcgencmd get_throttled`, sampled every second;
- startup time; recovery after the process is killed.

## Decision rule G1 (fixed before running)
- W3 at 120 fps, < 1 % drops, p95 < 8 ms → stay with Python.
- W1 fails → option D. Only W3 fails → option C for the detector only.
- C++/Rust are benchmarked on W1/W2 only if Python fails them.
Present the numbers; the **user** decides.

## Honest reporting
- Label each number **synthetic**, **replay** or **physical camera**. Synthetic and
  replay numbers never stand in for physical-camera numbers.
- Record mode, controls, target, duration, Pi temperature and throttle state with every
  result; report failures and outliers, not only the best run.
- Check for leftover camera processes before each run (see `pi-camera-engineering`).
- Results go to `docs/reports/`; raw recordings stay under `data/` (never committed).

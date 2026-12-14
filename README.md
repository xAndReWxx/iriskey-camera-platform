# IrisKey Camera Platform

A modular camera platform for Raspberry Pi. It owns the camera, delivers timestamped
frames to pluggable vision modules, and publishes versioned events that other
applications can subscribe to.

The first use case is close-range eye imaging on a Raspberry Pi 4 with a Camera
Module 3 NoIR: pupil tracking, pupillary-light-reflex liveness and iris recognition.
The platform reports what it observes; it never controls doors or locks.

## Status
Sprint 0 (setup) is done; Sprint 1 (camera core) is in progress. See
[`docs/PLAN.md`](docs/PLAN.md) and the "Current status" table in [`AGENTS.md`](AGENTS.md).

## Start here
- [`AGENTS.md`](AGENTS.md): orientation for contributors and AI agents
- [`docs/PLAN.md`](docs/PLAN.md): sprint plan and gates
- [`docs/DECISIONS.md`](docs/DECISIONS.md): decisions and assumptions
- [`docs/ISSUES.md`](docs/ISSUES.md): known problems and fixes

## Privacy
Eye images and iris templates are biometric data. They are never committed to this
repository and never leave the device unencrypted.

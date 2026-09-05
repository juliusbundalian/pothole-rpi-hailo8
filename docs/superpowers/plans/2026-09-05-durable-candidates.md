# Durable first-sighting evidence implementation plan

**Goal:** Preserve candidate evidence immediately, remove automatic three-day deletion, and support review uploads without weakening validated detections.

**Spec:** User-approved six-stage design in this conversation, plus explicit removal of three-day automatic deletion.

**Architecture:** Capture each new track into SQLite and an fsynced JPEG before returning from its first frame. Keep captured bundles mutable only before finalization; freeze their payload and selected JPEG before queueing. Recover interrupted captured bundles as review candidates. Existing valid confirmed events use /detections; uncertain or incomplete bundles use an independently deployable /candidates API.

**Constraints:** Preserve existing dirty edits and recovered evidence. No automatic image deletion. No invented location/measurement values. No live API test submissions or deployment. Strong-single confirmation remains disabled until calibrated on field footage. The candidate endpoint is opt-in on the Pi until the server is deployed. Road validation at 40, 50, 60 km/h cannot be performed in this session.

## Tasks

- [x] Pi persistence: first-frame JPEG survival, process-exit/restart recovery, frozen ready payloads, best-frame revision, audit events, no startup pruning.
- [x] Pi tracking: prediction, elapsed-time expiration, isolated nearby tracks, all short tracks retained by candidate pipeline; legacy tracker defaults compatible.
- [x] Pi pipeline/upload: single sightings queue review candidates, repeated valid tracks queue detections, unavailable data remain null, identical retries, capability gating. Startup allows offline capture with valid local configuration/storage.
- [x] API/web: authenticated idempotent candidate endpoint, nullable metadata, migration, operator review, separate web list/detail. Replay/measurement/JPEG/auth tests and web build/lint pass.
- [x] Diagnostics: per-frame stage timings, sighting-to-event audit, offline audit CLI, speed-test and activation documentation.
- [x] Local verification: full Pi tests, API regression tests, real Pi pipeline/serializer round trip against local API, PostgreSQL offline migration SQL, code/diff review.
- [ ] Independent final reviewer: delegation became unavailable because the agent service reached its usage limit; root completed integration review locally.
- [ ] Deployment and physical validation: apply API migration/deploy web/API, enable candidate uploads and restart Pi, then measure camera geometry and run labelled tests at 40/50/60 km/h. Not executed in this session.

## Design rulings

- Existing checkout contains uncommitted field configuration needed for this task; keep it intact and work on a new local feature branch rather than copying incomplete state into another checkout.
- Candidate API and Pi are independently testable with the contract above; they are implemented concurrently in separate repositories.
- Retention removal means no automatic expiry or automatic disk-pressure deletion. Report low capacity; operator chooses what to remove.
- Performance work in this session is instrumentation and measurement support. A larger asynchronous vision pipeline needs baseline evidence before restructuring.

## Verification record

- Pi: `.venv/bin/python -m pytest tests -q` — 77 passed, 56 subtests passed.
- API: `ROADWATCH_PI_ROOT=/home/axiom/pothole-rpi-hailo8 .venv/bin/python -m pytest app/tests -q --disable-warnings` — 328 passed, 2 skipped (before the additional production storage-fallback test).
- Cross-repo round trip validates the Pi's actual candidate form and JPEG against API ingestion, exact replay and image retrieval, with and without GPS.
- Final candidate/API integration suite: 23 passed, including the production storage-fallback regression and actual Pi round trips.
- API dependency warnings are pre-existing deprecations; no new runtime deployment was performed.
- Web: TypeScript/Vite production build and oxlint passed.
- `python -m alembic upgrade 007_repair_outcomes:008_candidates --sql` generated PostgreSQL SQL; no live migration applied.
- See `docs/durable-candidate-rollout.md` for activation and field validation steps.

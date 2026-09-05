# Durable candidate capture and rollout

The camera pipeline now saves a JPEG and SQLite `captured` event on the first
model sighting, before JSONL/video output. This does not save frames where the
model detects nothing, and cannot reconstruct past unsaved images.

Matching subsequent sightings update the selected evidence while the event is
captured. Replaced JPEG versions are retained locally. On track expiration or
normal shutdown, the selected bundle is frozen and queued. On restart, unfinished
captured events are queued as review candidates with `interrupted_before_finalization`.
Every upload retry uses the same event ID, metadata and selected image checksum.

## Confirmation and upload

- Valid confirmed tracks use the existing `/detections` contract.
- Short tracks or unavailable GPS/measurements use `/candidates`; missing values
  stay null locally and are omitted from multipart forms.
- Default confirmation still uses repeated matching sightings, but failing that
  rule no longer discards the evidence: the event is retained for review.
- Optional `ROADWATCH_SINGLE_SIGHTING_CONFIDENCE` allows a strong single sighting
  to qualify. It is unset by default; confidence must be calibrated on labelled
  road footage before enabling it. Missing required measurements still need review.
- Tracking predicts box motion and expires by elapsed time, with an initial
  `ROADWATCH_TRACK_MAX_GAP_S=0.8`. This is a tuning value, not a validated road-speed
  guarantee. Nearby potholes may still produce duplicate or fragmented tracks.

Deploy the API worktree's `008_candidates` migration and candidate endpoint,
then build/deploy its web review screen. Follow its `contracts/candidates.md`.
Verify the endpoint on staging before setting `ROADWATCH_CANDIDATE_UPLOAD_ENABLED=true`
in the Pi environment and restarting the runtime. Until enabled, candidates stay
ready locally and do not block existing detection uploads. A running process must
restart to load code changes. No API deployment or service restart is performed
by this implementation session.

Candidate reviews do not add incomplete evidence to existing detection totals or
repair estimates. Operator confirmation/rejection has separate history, preserving
the original upload for idempotent retries.

## Retention and offline operation

The three-day startup cleanup has been removed. There is no automatic age-based
or disk-pressure deletion. Monitor free storage and back up the database, its WAL
(or use SQLite backup), and the entire evidence directory together. An exhausted
disk will prevent new capture; retention is not unlimited storage capacity.
The legacy explicit `prune_delivered` helper remains available to code callers,
but nothing in startup or the runtime invokes it automatically.

Startup preflight now allows an unreachable API when local configuration and
storage are valid. Network failures queue retries; bad configuration or unwritable
storage still prevent startup. A 401 pauses uploads and requires credential repair
and runtime restart. Permanent validation failures remain in local review.

## Audit and speed validation

SQLite `event_audit` records capture, sightings (box, confidence and frame index),
candidate updates, queueing, retries and delivery. A `.timings.jsonl` sidecar next
to each run JSONL records every processed frame, including frames without
detections, and separates capture, inference, geometry measurement, annotation/
output and evidence-persistence time. Lines are flushed but not fsynced per frame;
abrupt power loss can damage trailing diagnostics. Durable event evidence uses
file/directory fsync and SQLite FULL synchronous mode.

```bash
.venv/bin/python scripts/audit_field_run.py results/RUN.timings.jsonl \
  --event-db roadwatch_state/events.sqlite3
```

The event section covers the entire supplied database, not just that timing run.
The command is read-only and reports malformed timing lines and available space.

Before collecting at 40, 50 and 60 km/h:

1. Use real GPS and measured camera calibration. The existing production launcher
   still forces `fixed_test` GPS and synthetic calibration from the previous test;
   it must be configured for real collection before those runs. Simulated locations
   and synthetic measurements cannot validate pothole mapping or geometry.
2. Measure usable road-view length, exposure/blur and actual processing intervals.
   Record reference video and label physical potholes independently of detections.
3. Report physical-pothole capture recall, false candidates, duplicate candidates,
   queue/delivery counts and processing p50/p95 at each speed. Count each physical
   pothole once; observations and image revisions are not distinct potholes.
4. Test a disconnected network, restoration, and controlled process interruption.
   Every persisted candidate must remain recoverable with its selected JPEG; retry
   must not create a second server event.
5. Use stage timings to identify throughput bottlenecks before changing depth
   scheduling, capture buffering or worker concurrency. No field FPS improvement
   or 60 km/h reliability claim has been established by these software tests.

# RoadWatch Pi-to-Production API Connection Design

**Date:** 2026-08-29

**Status:** Proposed for implementation planning

**Repositories:**

- Raspberry Pi runtime: `/home/axiom/pothole-rpi-hailo8`
- RoadWatch API worktree: `/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree`

## Purpose

Connect the existing Raspberry Pi event pipeline to the deployed RoadWatch API with the smallest safe, testable scope. Prove that one finalized pothole event can survive local queuing, cross the authenticated multipart API contract, be acknowledged idempotently, and reach a terminal local state without requiring the wider production-readiness program.

This milestone establishes connectivity and contract compatibility. It does not declare the complete RoadWatch platform production-ready.

## Success criteria

The milestone is complete when all of the following are true:

1. The Pi and API share one versioned multipart event fixture and validate the same required fields, limits, and response semantics.
2. A dependency-free Pi test builds a queued event and proves all uploader state transitions without network or hardware.
3. An API test ingests the same fixture, returns `201`, accepts an identical replay with `200`, returns the original detection ID, and creates no duplicate detection.
4. A cross-repository local test exercises the Pi request against the API test application without cloud services, physical hardware, or a production database.
5. A Pi preflight validates production URL policy, credential presence, writable queue storage, and API reachability without uploading an event or printing the credential.
6. A staging smoke command uploads a clearly identified synthetic event, replays it, and prints an evidence-backed pass/fail result.
7. A real Pi connection is performed only after a human supplies the endpoint and device credential and explicitly authorizes the canary.

## Scope

### Included

- Freeze and test the current `POST /detections` multipart contract.
- Validate required event fields, UUID identities, timestamp timezone, measurement bounds, SHA-256 checksum, JPEG content, and the 10 MiB image limit.
- Preserve the current NEO-M8N-only location rule: an event without an acceptable fix remains in local `review` and is not uploaded.
- Require HTTPS whenever `ROADWATCH_ENVIRONMENT=production`.
- Load the production endpoint and device key from environment variables only.
- Keep the SQLite event ledger authoritative through timeouts, throttling, server errors, validation failures, authentication failures, and process restarts.
- Honor a valid bounded `Retry-After` response on `429`; otherwise use the existing bounded exponential backoff with jitter.
- Add a non-mutating Pi connection preflight.
- Add a deterministic staging smoke client and an operator runbook for the first connection.
- Record exact automated and manual verification evidence.

### Deferred

- Google Cloud Storage migration and durable API evidence hardening.
- `/health`, `/ready`, and `/version` endpoints.
- Redis-backed distributed throttling.
- Phone, Wi-Fi, cellular, secondary-GNSS, or dead-reckoning location sources.
- Antenna-to-pothole coordinate correction.
- New depth-heatmap evidence rendering.
- Pi disk-pressure policy and systemd packaging.
- Terraform, CI/CD deployment, dashboards, backup drills, and automated rollback.
- Production traffic migration or any declaration of full production readiness.

The runbook must state that deferred durable storage can cause evidence loss on a Cloud Run restart if the deployed API still uses local container storage. A successful connection test does not waive that risk.

## Existing baseline

The Pi already provides:

- Three-frame multi-pothole finalization.
- NEO-M8N fix association using monotonic time.
- SQLite evidence and event persistence.
- Authenticated multipart upload with connect/read timeouts.
- Idempotent client event identifiers.
- Retry, review, delivered, and authentication-pause handling.

The API already provides:

- `POST /detections` authenticated by `X-Device-API-Key`.
- A 10 MiB evidence-image limit.
- SHA-256 verification.
- Uniqueness on device and client event identity.
- `201` for a new event and `200` for an identical replay.
- Durable recommendation-job creation when event inputs are eligible.

## Architecture

The implementation uses the current single-event multipart endpoint. It does not use the legacy batch endpoint.

```text
camera/inference
    -> confirmed pothole track
    -> NEO-M8N fix + validated measurement
    -> atomic JPEG and SQLite row
    -> background uploader
    -> HTTPS POST /detections
    -> API idempotency lookup and persistence
    -> 201 new / 200 duplicate acknowledgement
    -> ledger marks delivered
```

Network calls remain outside the camera loop. The SQLite row and evidence file remain the source of retry state until the API returns a valid success body containing the server detection ID.

## Contract

### Request

The Pi sends `multipart/form-data` to `${ROADWATCH_API_URL}/detections` with:

- Header: `X-Device-API-Key: <secret>`
- File field: `image`, `image/jpeg`, no larger than `10 * 1024 * 1024` bytes
- Required scalar fields: `detected_at`, `lat`, `lng`, `accuracy_m`, `model_version`, `area_cm2`, `diameter_cm`, `depth_cm`, and `segmentation_confidence`
- Required connection-milestone identity fields: `client_event_id`, `scene_id`, and `evidence_sha256`
- Existing optional provenance fields emitted by the Pi when available

`client_event_id` and `scene_id` are canonical lowercase UUID strings. `detected_at` is timezone-aware ISO 8601. All measurements are finite and inside the API's existing domain bounds. The checksum is lowercase hexadecimal SHA-256 over the exact uploaded JPEG bytes.

### Success response

A new event returns HTTP `201`; an identical replay returns HTTP `200`. Both responses must contain:

- `id`: the same server detection UUID
- `duplicate`: `false` for the new event and `true` for replay
- Stable ingestion, measurement, and recommendation status fields defined by the API contract

The Pi treats a response as successful only when the status is `200` or `201` and `id` is a valid UUID string. It then stores that ID and marks the local event `delivered`.

### Failure classification

- Network exception or timeout: schedule retry.
- `429`: schedule retry, honoring an integer `Retry-After` from 1 through 300 seconds; invalid or absent values use exponential backoff.
- `500` through `599`: schedule retry.
- `401`: return the claimed event to retry state, pause further uploads, and require credential correction plus process restart.
- Other `400` through `499`, including `422`: move the event to local `review`.
- Malformed `200` or `201`: schedule retry; never mark delivered without a valid detection ID.

Public error text stored locally is bounded to 500 characters and must not include the API key.

## Configuration and secret handling

The Pi uses these environment variables:

- `ROADWATCH_ENVIRONMENT=development|staging|production`
- `ROADWATCH_API_URL`
- `ROADWATCH_DEVICE_API_KEY`
- `ROADWATCH_STATE_DIR`
- Existing GPS and model/calibration identity variables

Production mode rejects non-HTTPS URLs. Development and local tests may use HTTP. The key is never accepted as a command-line argument, written to SQLite, included in the status output, or printed by preflight and smoke commands.

The runbook creates a dedicated staging/test device through the authorized API operator flow. The returned one-time device key is stored in a root/user-readable environment file outside Git with mode `0600`. No script registers a device, rotates a key, or modifies production data without explicit operator action.

## Preflight

`scripts/preflight_api_connection.py` performs only non-mutating checks:

1. Parse and validate `ROADWATCH_ENVIRONMENT` and the API URL.
2. Require HTTPS in production.
3. Confirm that a non-empty device key exists without displaying it.
4. Confirm the state directory is writable and can safely hold SQLite and evidence files.
5. Resolve and establish a bounded TLS connection to the deployed API using a non-event request.
6. Return stable machine-readable exit codes and a redacted JSON summary.

Reachability does not authenticate or prove ingestion. The staging smoke test provides that proof.

## Staging smoke test

`scripts/smoke_api_connection.py` is an explicitly mutating command and requires all of:

- `--confirm-staging-write`
- A staging environment setting
- A valid staging device credential
- A checked-in deterministic JPEG fixture and event JSON

It performs:

1. Submit the fixture and require `201` with `duplicate=false`.
2. Replay the exact fixture and require `200` with `duplicate=true`.
3. Require the same valid detection ID in both responses.
4. Print a redacted JSON result containing endpoint host, client event ID, server ID, status codes, and elapsed time.

The fixture uses a fresh namespace-derived UUID based on an explicit smoke-run identifier. Re-running the same identifier tests replay; a different identifier creates a new staging record. The script refuses `ROADWATCH_ENVIRONMENT=production`.

## First real Pi connection

The runbook separates preparation from authorization:

1. Run all Pi, API, and cross-repository tests locally.
2. Run preflight against the deployed endpoint.
3. Run the synthetic smoke test against staging.
4. Confirm the deployed API's evidence-storage mode and document whether evidence is durable or carries the known local-storage risk.
5. Install the production URL and dedicated device key outside Git.
6. Verify the Pi clock, NEO-M8N fix, model identity, calibration identity, and writable state directory.
7. Ask the operator for explicit authorization to start one bounded canary session.
8. Start the Pi manually in headless/no-record mode.
9. Confirm one event reaches `delivered` with a server detection ID and confirm it in the operator API/UI.
10. Stop the session and preserve the ledger, evidence, and redacted verification record.

The implementation does not automatically start a production session or fabricate an event from live hardware.

## Testing strategy

### Pi unit tests

- Production rejects HTTP while development accepts it.
- Required environment values fail closed and error messages contain no secret.
- Multipart fields and checksum match the golden fixture.
- `201` and `200` with valid UUIDs mark delivered.
- Malformed success bodies retry.
- `429` honors bounded `Retry-After` and rejects invalid values.
- `5xx` and network errors retry.
- `401` pauses uploads without losing the event.
- `422` moves the event to review.
- Oversized or non-JPEG evidence is not uploaded.
- Restart recovery makes a stale uploading event retryable.

### API tests

- The golden fixture is accepted once and replayed idempotently.
- A replay with changed immutable content is rejected.
- Checksum, JPEG signature, UUID, timestamp, measurement, and size failures occur before persistence.
- The response contract contains a valid detection ID and correct duplicate flag.

### Cross-repository test

The test imports the Pi fixture/request builder and invokes the API through its in-process test client. It asserts one database detection, one evidence reference, one recommendation job where eligible, and stable replay behavior. It uses temporary SQLite and local evidence storage only.

### External checks

- Preflight is read-only.
- Staging smoke writes only through a dedicated staging device.
- The production canary is manual and explicitly authorized.

## Delivery boundaries

Pi and API edits remain in their respective repositories and commits. The Pi root is not currently an operational Git repository, so no Pi commit, repository initialization, remote creation, or push is part of this milestone without separate user authorization. API work remains on `feature/roadwatch-event-pipeline` until the user chooses an integration path.

## Completion statement

Completion means the Pi-to-deployed-API connection is contract-tested and a controlled connection procedure exists. It does not mean evidence storage, cloud infrastructure, disaster recovery, distributed throttling, field measurement accuracy, or the overall RoadWatch platform is production-ready.

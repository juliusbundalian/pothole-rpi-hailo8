# Feature Implementation Plan

## RoadWatch Edge Event Pipeline

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Convert the Raspberry Pi/Hailo dashcam runtime into a headless, event-driven pothole recorder that creates one durable event per confirmed pothole, attaches calibrated measurements and a time-matched NEO-M8N location, and uploads evidence reliably to `roadwatchph-api`.

**Architecture:** Keep camera capture and Hailo inference continuous, but persist nothing until a tracker confirms an instance in at least three frames. Finalization chooses the best evidence frame, obtains the nearest valid GPS fix, computes per-pothole measurements and a corrected coordinate, atomically commits image plus metadata to SQLite, and lets an independent uploader deliver queued events idempotently. Each pothole is independent even when several share a scene.

**Tech Stack:** Python 3.13, NumPy, OpenCV from Raspberry Pi OS, HailoRT, Picamera2/V4L2, PyYAML, pyserial, requests, SQLite, pytest, systemd.

---

## Execution prerequisites

- The paired API plan is `/home/axiom/roadwatchph-api/docs/superpowers/plans/2026-08-28-roadwatch-api-integration.md`; complete its ingestion contract through Task 3 before edge/API integration testing.
- This directory is not currently a Git working tree. Before Task 1, attach the canonical repository/clone or explicitly authorize `git init`. Do not run the commit steps until source-control ownership is resolved.
- Do not connect to or configure the real NEO-M8N, production API, or production device key while unit tests are running.

## File structure

### New files

- `pothole_runtime/events.py` — canonical edge event, GPS, evidence, and lifecycle types.
- `pothole_runtime/tracking.py` — multi-instance temporal confirmation and finalization.
- `pothole_runtime/evidence.py` — best-frame scoring and annotated JPEG creation.
- `pothole_runtime/gps.py` — NEO-M8N serial reader, NMEA parser, and fix ring buffer.
- `pothole_runtime/geolocation.py` — antenna/camera offset and pothole coordinate correction.
- `pothole_runtime/event_store.py` — atomic evidence files, SQLite outbox, retries, and retention.
- `pothole_runtime/uploader.py` — multipart API client and retry classification.
- `pothole_runtime/event_pipeline.py` — capture-loop-facing orchestration.
- `pothole_runtime/health.py` — structured counters and periodic health snapshots.
- `systemd/roadwatch-edge.service` — boot-time service definition.
- `requirements-dev.txt` — test-only dependencies.
- `tests/conftest.py`
- `tests/test_config.py`
- `tests/test_events.py`
- `tests/test_tracking.py`
- `tests/test_evidence.py`
- `tests/test_gps.py`
- `tests/test_geolocation.py`
- `tests/test_event_store.py`
- `tests/test_uploader.py`
- `tests/test_event_pipeline.py`
- `tests/test_golden_event.py`
- `tests/fixtures/neo_m8n.nmea`
- `tests/fixtures/golden_event.json`
- `docs/calibration-and-field-validation.md`

### Existing files to modify

- `pothole_runtime/config.py` — validate tracker, GPS, storage, API, and vehicle settings.
- `pothole_runtime/app.py` — invoke the event pipeline and remove per-frame persistence.
- `pothole_runtime/inference.py` — expose instance masks and depth freshness needed by tracking.
- `pothole_runtime/output.py` — render a single finalized event image.
- `pothole_runtime/measurement.py` — expose quality/provenance with calibrated measurements.
- `pothole_analysis/measurement.py` — add area and equivalent-diameter fields where absent.
- `config/runtime.yaml` — make headless event mode the default.
- `config/camera.sample.yaml`, `config/dji-action4.sample.yaml`, `config/global-shutter.sample.yaml` — add antenna and vehicle offsets.
- `requirements-base.txt` — add the pinned serial dependency.
- `start.sh`, `setup.sh`, `README.md` — configure and operate the service.

## Task 1: Test scaffold and headless configuration

**Files:**
- Create: `requirements-dev.txt`
- Create: `tests/conftest.py`
- Create: `tests/test_config.py`
- Modify: `pothole_runtime/config.py`
- Modify: `config/runtime.yaml`

- [ ] **Step 1: Add the isolated test dependency file**

```text
-r requirements.txt
pytest==8.4.2
```

- [ ] **Step 2: Write failing configuration tests**

```python
from pathlib import Path

from pothole_runtime.config import RuntimeConfig


def test_event_runtime_defaults_are_headless(runtime_yaml, camera_yaml):
    config = RuntimeConfig.from_files(runtime_yaml, camera_yaml)
    assert config.output.preview is False
    assert config.tracking.confirm_frames == 3
    assert config.gps.max_fix_age_seconds == 2.0
    assert config.storage.retention_days == 3
    assert config.api.timeout_seconds == 15.0


def test_invalid_confirmation_count_is_rejected(runtime_yaml, camera_yaml):
    runtime_yaml.write_text(runtime_yaml.read_text().replace("confirm_frames: 3", "confirm_frames: 0"))
    with pytest.raises(ValueError, match="confirm_frames"):
        RuntimeConfig.from_files(runtime_yaml, camera_yaml)
```

- [ ] **Step 3: Run the tests and verify the missing configuration failure**

Run: `.venv/bin/python -m pytest tests/test_config.py -v`

Expected: FAIL because the new sections and `RuntimeConfig` attributes do not exist.

- [ ] **Step 4: Add validated immutable configuration sections**

Add frozen `TrackingConfig`, `GpsConfig`, `StorageConfig`, `ApiConfig`, and `VehicleConfig` dataclasses. Reject non-positive frame counts, timeouts, capacities, and retention. Resolve storage paths relative to the runtime file. Keep secrets out of YAML: `ApiConfig` stores `device_key_env`, not a credential.

Add these values to `config/runtime.yaml`:

```yaml
tracking:
  confirm_frames: 3
  max_missed_frames: 4
  match_iou: 0.25
gps:
  port: /dev/ttyAMA0
  baudrate: 9600
  max_fix_age_seconds: 2.0
  buffer_size: 120
storage:
  database: results/events.sqlite3
  evidence_directory: results/events
  retention_days: 3
  minimum_free_mb: 512
api:
  base_url: http://127.0.0.1:8000
  device_key_env: ROADWATCH_DEVICE_API_KEY
  timeout_seconds: 15.0
  upload_poll_seconds: 2.0
vehicle:
  device_id: roadwatch-pi-001
  configured_surface: unknown
output:
  directory: results
  preview: false
  jsonl: null
  run_manifest: null
  video: null
  fps: 30.0
```

- [ ] **Step 5: Run the focused tests**

Run: `.venv/bin/python -m pytest tests/test_config.py -v`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add requirements-dev.txt tests/conftest.py tests/test_config.py pothole_runtime/config.py config/runtime.yaml
git commit -m "test: establish headless event runtime configuration"
```

## Task 2: Canonical event model and severity

**Files:**
- Create: `pothole_runtime/events.py`
- Create: `tests/test_events.py`
- Modify: `pothole_runtime/measurement.py`
- Modify: `pothole_analysis/measurement.py`

- [ ] **Step 1: Write failing event and boundary tests**

```python
from pothole_runtime.events import EventState, Severity, severity_for_depth


def test_depth_boundaries_match_api_contract():
    assert severity_for_depth(2.99) is Severity.LOW
    assert severity_for_depth(3.0) is Severity.MEDIUM
    assert severity_for_depth(7.99) is Severity.MEDIUM
    assert severity_for_depth(8.0) is Severity.HIGH


def test_event_states_are_stable_wire_values():
    assert [state.value for state in EventState] == [
        "pending", "uploading", "delivered", "retry", "location_invalid"
    ]
```

- [ ] **Step 2: Run the test and verify the module is missing**

Run: `.venv/bin/python -m pytest tests/test_events.py -v`

Expected: FAIL with `ModuleNotFoundError: No module named 'pothole_runtime.events'`.

- [ ] **Step 3: Implement strict immutable event types**

```python
class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


def severity_for_depth(depth_cm: float) -> Severity:
    if not math.isfinite(depth_cm) or depth_cm <= 0:
        raise ValueError("depth_cm must be a positive finite number")
    if depth_cm < 3.0:
        return Severity.LOW
    if depth_cm < 8.0:
        return Severity.MEDIUM
    return Severity.HIGH
```

Add frozen `GpsFix`, `PotholeMetrics`, `EvidenceMetadata`, and `PotholeEvent` dataclasses. A `PotholeEvent` must include UUID `event_id`, UUID `scene_id`, capture UTC, monotonic capture time, coordinates, GPS quality, road surface and source, calibrated area cm², equivalent diameter cm, robust depth cm, maximum depth cm, severity, confidence, calibration version, model versions, evidence checksum, and local state. Validate all numeric fields as finite and all physical dimensions as positive.

Extend measurement output so area, equivalent diameter, robust depth, and measurement-quality/provenance are explicit rather than reconstructed by the uploader.

- [ ] **Step 4: Verify unit tests**

Run: `.venv/bin/python -m pytest tests/test_events.py -v`

Expected: PASS, including rejection of NaN, infinity, zero depth, and malformed UUIDs.

- [ ] **Step 5: Commit**

```bash
git add pothole_runtime/events.py pothole_runtime/measurement.py pothole_analysis/measurement.py tests/test_events.py
git commit -m "feat: define canonical pothole event records"
```

## Task 3: Multi-pothole temporal tracking

**Files:**
- Create: `pothole_runtime/tracking.py`
- Create: `tests/test_tracking.py`
- Modify: `pothole_runtime/inference.py`

- [ ] **Step 1: Write failing tracker tests**

```python
def test_two_potholes_confirm_independently(tracker, frame_factory):
    first, second = frame_factory.two_separate_masks()
    assert tracker.update([first, second], frame_index=1) == []
    assert tracker.update([first, second], frame_index=2) == []
    confirmed = tracker.update([first, second], frame_index=3)
    assert len(confirmed) == 2
    assert len({item.track_id for item in confirmed}) == 2


def test_one_frame_false_positive_never_finalizes(tracker, frame_factory):
    tracker.update([frame_factory.mask_at(100, 100)], frame_index=1)
    for index in range(2, 7):
        finalized = tracker.update([], frame_index=index)
    assert finalized == []


def test_potholes_in_one_frame_share_scene_but_not_event_ids(tracker, frame_factory):
    events = confirm_and_finalize_two(tracker, frame_factory)
    assert events[0].scene_id == events[1].scene_id
    assert events[0].event_id != events[1].event_id
```

- [ ] **Step 2: Run and verify the tracker is missing**

Run: `.venv/bin/python -m pytest tests/test_tracking.py -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement deterministic instance association**

Create an `Observation` for every segmentation instance with mask, bounding box, centroid, confidence, frame index, capture times, and optional fresh depth. Match active tracks by descending mask IoU, then normalized centroid distance as the deterministic tie-breaker. Permit one observation per track and one track per observation. Confirm only after observations in at least three distinct frames. Finalize a confirmed track after `max_missed_frames`; discard an unconfirmed track.

Assign one `scene_id` to tracks whose first observations occur in the same frame. Generate each `event_id` once when its track is confirmed. Bound stored candidates to the best five observations per track so long drives do not leak memory.

- [ ] **Step 4: Add split/merge and ordering regressions**

Test changed model output order, brief occlusion, a mask splitting into two, two masks merging, and an object leaving the frame. For v1, keep the oldest matched identity during a merge and do not create a new confirmed event from a one-frame split fragment.

- [ ] **Step 5: Run tracker tests**

Run: `.venv/bin/python -m pytest tests/test_tracking.py -v`

Expected: PASS with two simultaneous potholes producing two finalized tracks.

- [ ] **Step 6: Commit**

```bash
git add pothole_runtime/tracking.py pothole_runtime/inference.py tests/test_tracking.py
git commit -m "feat: confirm and separate potholes across frames"
```

## Task 4: Best-frame evidence and annotation

**Files:**
- Create: `pothole_runtime/evidence.py`
- Create: `tests/test_evidence.py`
- Modify: `pothole_runtime/output.py`

- [ ] **Step 1: Write failing evidence-selection tests**

```python
def test_best_evidence_rejects_edge_clipped_mask(selector, candidate_factory):
    centered = candidate_factory(confidence=0.82, edge_fraction=0.0, sharpness=110.0, fresh_depth=True)
    clipped = candidate_factory(confidence=0.95, edge_fraction=0.35, sharpness=120.0, fresh_depth=True)
    assert selector.choose([clipped, centered]) is centered


def test_annotation_contains_only_the_finalized_instance(sample_event, sample_frame):
    result = render_event_evidence(sample_frame, sample_event)
    assert result.jpeg.startswith(b"\xff\xd8")
    assert result.sha256 == hashlib.sha256(result.jpeg).hexdigest()
```

- [ ] **Step 2: Run and verify the evidence module is missing**

Run: `.venv/bin/python -m pytest tests/test_evidence.py -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement bounded, documented scoring**

Use normalized terms and this versioned formula:

```python
score = (
    0.40 * confidence
    + 0.25 * sharpness_score
    + 0.20 * mask_completeness
    + 0.15 * depth_quality
    - 0.35 * edge_fraction
)
```

Reject candidates without valid calibrated measurement or with stale depth. Break equal scores by the earlier frame index. Render the chosen frame with only that pothole's segmentation overlay, outline, event ID prefix, area, equivalent diameter, robust depth, severity, GPS quality, and `PRELIMINARY MEASUREMENT` label. Encode JPEG once and calculate SHA-256 from the exact uploaded bytes.

- [ ] **Step 4: Run evidence tests**

Run: `.venv/bin/python -m pytest tests/test_evidence.py -v`

Expected: PASS with deterministic selection and checksum.

- [ ] **Step 5: Commit**

```bash
git add pothole_runtime/evidence.py pothole_runtime/output.py tests/test_evidence.py
git commit -m "feat: select and render finalized pothole evidence"
```

## Task 5: NEO-M8N reader and capture-time fix selection

**Files:**
- Create: `pothole_runtime/gps.py`
- Create: `tests/test_gps.py`
- Create: `tests/fixtures/neo_m8n.nmea`
- Modify: `requirements-base.txt`

- [ ] **Step 1: Pin the serial dependency**

Add `pyserial==3.5` to `requirements-base.txt` in alphabetical order.

- [ ] **Step 2: Write failing parser and ring-buffer tests**

```python
def test_valid_rmc_and_gga_produce_quality_fix(nmea_lines):
    fix = parse_epoch(nmea_lines)
    assert fix.valid is True
    assert fix.latitude == pytest.approx(14.5995, abs=1e-5)
    assert fix.longitude == pytest.approx(120.9842, abs=1e-5)
    assert fix.satellites >= 4


def test_nearest_fix_must_be_within_two_seconds(fix_buffer):
    fix_buffer.append(fix(monotonic_seconds=100.0))
    assert fix_buffer.nearest(101.9, max_age_seconds=2.0) is not None
    assert fix_buffer.nearest(102.1, max_age_seconds=2.0) is None
```

- [ ] **Step 3: Run and verify the GPS module is missing**

Run: `.venv/bin/python -m pytest tests/test_gps.py -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 4: Implement strict NMEA handling and a background reader**

Validate checksums before parsing `$GNRMC`/`$GPRMC` and `$GNGGA`/`$GPGGA`. Combine RMC UTC/date and GGA quality, satellite count, HDOP, and altitude from the same one-second epoch. Mark void RMC, quality zero, non-finite coordinates, and out-of-range coordinates invalid. Capture `time.monotonic()` immediately after each complete line and store fixes in a locked bounded deque.

`GpsReader.start()` opens the configured serial port on a daemon thread. Reconnect with a capped backoff after serial errors. `close()` stops and joins the thread. The camera loop only calls `nearest()` and never waits on serial I/O.

- [ ] **Step 5: Run GPS tests without hardware**

Run: `.venv/bin/python -m pytest tests/test_gps.py -v`

Expected: PASS using the recorded fixture and a fake serial stream.

- [ ] **Step 6: Commit**

```bash
git add requirements-base.txt pothole_runtime/gps.py tests/test_gps.py tests/fixtures/neo_m8n.nmea
git commit -m "feat: time-align NEO-M8N fixes with detections"
```

## Task 6: Per-pothole coordinate correction

**Files:**
- Create: `pothole_runtime/geolocation.py`
- Create: `tests/test_geolocation.py`
- Modify: `config/camera.sample.yaml`
- Modify: `config/dji-action4.sample.yaml`
- Modify: `config/global-shutter.sample.yaml`
- Modify: `pothole_runtime/config.py`

- [ ] **Step 1: Write failing geometry tests**

```python
def test_forward_offset_moves_coordinate_north_at_zero_heading():
    result = offset_coordinate(14.5995, 120.9842, east_m=0.0, north_m=5.0)
    assert result.latitude > 14.5995
    assert result.longitude == pytest.approx(120.9842, abs=1e-8)


def test_two_potholes_receive_different_coordinates(base_fix, projector):
    left = projector.locate(base_fix, ground_point_camera_m=(-1.0, 6.0))
    right = projector.locate(base_fix, ground_point_camera_m=(1.0, 6.0))
    assert left.longitude != right.longitude
    assert left.quality == "corrected"
```

- [ ] **Step 2: Run and verify the module is missing**

Run: `.venv/bin/python -m pytest tests/test_geolocation.py -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement calibrated offsets with honest quality states**

Add camera YAML fields for antenna-to-camera forward/right offsets, camera-to-vehicle yaw, and a fixed vehicle heading only for controlled trials. Prefer valid GPS course-over-ground when speed is at least the configured heading threshold. Use the calibrated mask ground centroid as the pothole's camera-relative point, rotate it through camera yaw and vehicle heading, then apply the short-distance WGS84 offset.

Return quality `corrected` only with calibrated ground geometry and a valid heading. Return `gps_only` when the fix is valid but correction inputs are unavailable. Never manufacture coordinates when no valid nearby fix exists; such events become `location_invalid` and stay local.

- [ ] **Step 4: Run geolocation and configuration tests**

Run: `.venv/bin/python -m pytest tests/test_geolocation.py tests/test_config.py -v`

Expected: PASS, including dateline/heading wrap and invalid-fix cases.

- [ ] **Step 5: Commit**

```bash
git add pothole_runtime/geolocation.py pothole_runtime/config.py config/camera.sample.yaml config/dji-action4.sample.yaml config/global-shutter.sample.yaml tests/test_geolocation.py tests/test_config.py
git commit -m "feat: locate individual potholes from camera geometry"
```

## Task 7: Atomic SQLite event outbox and retention

**Files:**
- Create: `pothole_runtime/event_store.py`
- Create: `tests/test_event_store.py`

- [ ] **Step 1: Write failing durability tests**

```python
def test_commit_persists_image_before_queue_row(store, event, jpeg):
    stored = store.commit_event(event, jpeg)
    assert stored.evidence_path.read_bytes() == jpeg
    assert store.get(event.event_id).state == "pending"


def test_restart_requeues_interrupted_upload(store, event, jpeg):
    store.commit_event(event, jpeg)
    store.mark_uploading(event.event_id)
    reopened = reopen_store(store)
    assert reopened.get(event.event_id).state == "retry"


def test_cleanup_never_removes_undelivered_events(store, old_pending, old_delivered):
    removed = store.cleanup_delivered(retention_days=3, now=FIXED_NOW)
    assert old_delivered.event_id in removed
    assert store.get(old_pending.event_id) is not None
```

- [ ] **Step 2: Run and verify the store is missing**

Run: `.venv/bin/python -m pytest tests/test_event_store.py -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement the schema and atomic event commit**

Enable WAL, foreign keys, and a five-second busy timeout. Create an `events` table keyed by `event_id` with `scene_id`, JSON payload, evidence path/checksum, state, attempts, next attempt UTC, response detection ID, created/delivered timestamps, and last bounded error. Add indexes on `(state, next_attempt_at)` and `delivered_at`.

Write JPEG to a same-directory temporary file, flush and `fsync`, atomically replace the final path, then insert the SQLite row. If insertion fails, retain the file for startup reconciliation. On startup, validate checksums, requeue `uploading` rows as `retry`, recover complete orphan pairs, quarantine corrupt evidence, and report counts.

Only delete image plus row when state is `delivered` and `delivered_at` is older than three days. Under disk pressure, stop accepting newly finalized events and expose a health fault; never delete pending, retry, uploading, or location-invalid evidence.

- [ ] **Step 4: Run durability tests**

Run: `.venv/bin/python -m pytest tests/test_event_store.py -v`

Expected: PASS, including simulated process interruption and full-disk refusal.

- [ ] **Step 5: Commit**

```bash
git add pothole_runtime/event_store.py tests/test_event_store.py
git commit -m "feat: persist pothole events in a durable outbox"
```

## Task 8: Idempotent multipart uploader

**Files:**
- Create: `pothole_runtime/uploader.py`
- Create: `tests/test_uploader.py`

- [ ] **Step 1: Write failing request and retry tests**

```python
def test_upload_uses_event_id_and_exact_evidence_bytes(http_server, queued_event):
    result = uploader(http_server.url, "device-secret").upload(queued_event)
    request = http_server.last_request
    assert request.headers["X-Device-API-Key"] == "device-secret"
    assert request.form["event_id"] == str(queued_event.event_id)
    assert request.files["image"].body == queued_event.evidence_bytes
    assert result.delivered is True


@pytest.mark.parametrize("status,retryable", [(400, False), (401, False), (429, True), (500, True)])
def test_status_classification(status, retryable):
    assert classify_status(status).retryable is retryable
```

- [ ] **Step 2: Run and verify the uploader is missing**

Run: `.venv/bin/python -m pytest tests/test_uploader.py -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement one controlled uploader worker**

Read the device key from the environment variable named in configuration and fail startup if it is absent. Use one `requests.Session`; send `POST {base_url}/detections` with image plus the exact fields in `roadwatch-api-contract.yaml`: `client_event_id`, `scene_id`, `detected_at`, corrected `lat`/`lng`, `accuracy_m`, `antenna_lat`, `antenna_lng`, `gps_fix_age_ms`, `gps_quality`, `satellite_count`, `hdop`, `heading_deg`, `pothole_offset_east_m`, `pothole_offset_north_m`, `coordinates_corrected`, `surface_type`, `surface_source`, `area_cm2`, `diameter_cm`, robust `depth_cm`, `max_depth_cm`, `edge_severity_level`, `segmentation_confidence`, `measurement_confidence`, `calibration_version`, segmentation `model_version`, `depth_model_version`, `measurement_method`, and `evidence_sha256`.

Treat `201` and idempotent duplicate `200` as delivered. Treat network failures, `408`, `425`, `429`, and `5xx` as retryable. Treat other `4xx` as a permanent upload rejection that remains stored for operator inspection. Use full-jitter exponential backoff capped at one hour; honor bounded `Retry-After`. Claim one due record transactionally, upload outside the transaction, and persist the outcome. Never run network I/O on the capture thread.

- [ ] **Step 4: Run uploader tests**

Run: `.venv/bin/python -m pytest tests/test_uploader.py -v`

Expected: PASS for success, duplicate, timeout, authentication rejection, throttling, server failure, and restart recovery.

- [ ] **Step 5: Commit**

```bash
git add pothole_runtime/uploader.py tests/test_uploader.py
git commit -m "feat: upload queued events idempotently"
```

## Task 9: Integrate the non-blocking event pipeline

**Files:**
- Create: `pothole_runtime/event_pipeline.py`
- Create: `tests/test_event_pipeline.py`
- Modify: `pothole_runtime/app.py`
- Modify: `pothole_runtime/inference.py`

- [ ] **Step 1: Write failing end-to-end pipeline tests with fakes**

```python
def test_multiple_potholes_create_independent_events(pipeline, three_frame_scene):
    for frame in three_frame_scene.confirming_frames:
        pipeline.process(frame)
    pipeline.process(three_frame_scene.empty_frame)
    pipeline.process(three_frame_scene.empty_frame)
    finalized = pipeline.flush()
    assert len(finalized) == 2
    assert len({event.event_id for event in finalized}) == 2
    assert len({event.scene_id for event in finalized}) == 1


def test_invalid_location_remains_local(pipeline, scene, store):
    pipeline.gps_buffer.clear()
    finalize(scene, pipeline)
    row = store.only_event()
    assert row.state == "location_invalid"
    assert pipeline.uploader.calls == []
```

- [ ] **Step 2: Run and verify orchestration is missing**

Run: `.venv/bin/python -m pytest tests/test_event_pipeline.py -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement orchestration without changing the inference cadence**

`EventPipeline.process()` converts each segmentation instance into an observation, attaches a fresh depth map when available, updates the tracker, and finalizes completed tracks. Finalization chooses evidence, computes that instance's measurement, asks for the nearest fix to the evidence capture time, calculates its coordinate, creates the event, and atomically commits it. One bad instance must not discard other instances in the frame.

Start the GPS and uploader threads before capture and close them in `finally`. Keep preview disabled by default. Do not write JSONL, video, or per-frame images in event mode. Add dependency injection for clock, ID factory, GPS, store, uploader, and tracker so tests never require Hailo, camera, serial, or network hardware.

- [ ] **Step 4: Run integration and existing verification tests**

Run: `.venv/bin/python -m pytest tests/test_event_pipeline.py tests/test_tracking.py tests/test_event_store.py -v`

Run: `.venv/bin/python scripts/verify_runtime.py --help`

Expected: tests PASS and the existing verification CLI still imports successfully.

- [ ] **Step 5: Commit**

```bash
git add pothole_runtime/event_pipeline.py pothole_runtime/app.py pothole_runtime/inference.py tests/test_event_pipeline.py
git commit -m "feat: run headless event-driven pothole capture"
```

## Task 10: Health reporting and boot service

**Files:**
- Create: `pothole_runtime/health.py`
- Create: `systemd/roadwatch-edge.service`
- Modify: `start.sh`
- Modify: `setup.sh`
- Modify: `README.md`

- [ ] **Step 1: Add a failing health snapshot test**

```python
def test_health_snapshot_exposes_operational_failures(health):
    health.record_gps_fix(valid=False)
    health.record_upload(retry=True)
    health.record_disk_pressure(free_mb=300)
    snapshot = health.snapshot()
    assert snapshot["gps"]["valid"] is False
    assert snapshot["queue"]["retry"] == 1
    assert snapshot["storage"]["accepting_events"] is False
```

- [ ] **Step 2: Run and verify the health module is missing**

Run: `.venv/bin/python -m pytest tests/test_event_pipeline.py -k health -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement structured health logging**

Emit a single JSON health snapshot at startup and every 60 seconds: camera/inference status, last valid GPS age, GPS fix quality, active tracks, confirmed/finalized counts, queue counts by state, oldest pending age, upload result counts, disk free space, calibration/model versions, and last bounded errors. Never log API keys, image bytes, or full request headers.

- [ ] **Step 4: Add a least-privilege systemd service**

```ini
[Unit]
Description=RoadWatch pothole event recorder
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=roadwatch
WorkingDirectory=/opt/roadwatch-edge
EnvironmentFile=/etc/roadwatch-edge.env
ExecStart=/opt/roadwatch-edge/start.sh --camera-config config/global-shutter.yaml
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

Update `setup.sh` to install the service only when explicitly passed `--install-service`; do not enable it during ordinary dependency setup. Document UART permissions, `/etc/roadwatch-edge.env`, device registration, log inspection, queue inspection, retry recovery, and safe shutdown.

- [ ] **Step 5: Run shell and import checks**

Run: `bash -n start.sh setup.sh`

Run: `.venv/bin/python -m pytest tests/test_event_pipeline.py -v`

Expected: shell syntax and tests PASS.

- [ ] **Step 6: Commit**

```bash
git add pothole_runtime/health.py systemd/roadwatch-edge.service start.sh setup.sh README.md tests/test_event_pipeline.py
git commit -m "ops: run RoadWatch edge recorder as a monitored service"
```

## Task 11: Golden contract, calibration, and field acceptance

**Files:**
- Create: `tests/fixtures/golden_event.json`
- Create: `tests/test_golden_event.py`
- Create: `docs/calibration-and-field-validation.md`
- Modify: `README.md`

- [ ] **Step 1: Copy one shared golden payload from the API contract**

The fixture must represent two medium-severity potholes in one scene with different event IDs and corrected coordinates. Include no repair recommendation, repair duration, or cost because those are server-side results and cost can be unavailable.

- [ ] **Step 2: Write the failing serialization test**

```python
def test_edge_payload_matches_shared_golden_event(golden_event, event_factory):
    payload = event_factory.from_golden(golden_event).to_multipart_fields()
    assert payload == golden_event["multipart_fields"]
    assert payload["severity"] == "medium"
    assert "repair_duration" not in payload
```

- [ ] **Step 3: Run the edge golden test before the API is available**

Run: `.venv/bin/python -m pytest tests/test_golden_event.py -v`

Expected: FAIL until serialization exactly matches the API plan's `roadwatch-api-contract.yaml`.

- [ ] **Step 4: Complete the documented validation protocol**

Document these pass/fail gates:

1. Printed/calibration targets verify area and equivalent-diameter error at near, middle, and far road positions.
2. Known-depth test depressions verify robust-depth severity boundaries around 3 cm and 8 cm.
3. Recorded drives verify false confirmations, missed potholes, and two-or-more-pothole scenes.
4. Surveyed coordinates verify GPS-only and corrected-location error.
5. Network-loss, API `500`, power interruption, reboot, bad credentials, and disk-pressure tests verify evidence retention.
6. API worker tests verify unknown surfaces need review and recommendation failure never deletes a detection.
7. Catalog tests verify costs remain unavailable without a complete active validated Philippine catalog.

Record calibration/model/config versions and acceptance results; do not claim production accuracy from unvalidated trials.

- [ ] **Step 5: Run all edge verification gates**

Run: `.venv/bin/python -m pytest tests -v --tb=short`

Run: `bash -n start.sh setup.sh diagnose.sh`

Run: `.venv/bin/python scripts/check_models.py`

Run: `.venv/bin/python scripts/verify_runtime.py --help`

Expected: all tests PASS, shell scripts parse, models validate, and runtime verification imports. Hardware-specific checks are recorded separately on the target Pi.

- [ ] **Step 6: Run the shared contract check against a local API**

Run from `roadwatchph-api`: `OPERATOR_API_KEY=test-operator-key python -m pytest app/tests/test_ingestion_events.py -k golden -v`

Run from this repository: `.venv/bin/python -m pytest tests/test_golden_event.py -v`

Expected: both repositories accept the same field names, enum values, checksum, duplicate response, and nullable recommendation/cost states.

- [ ] **Step 7: Commit**

```bash
git add tests/fixtures/golden_event.json tests/test_golden_event.py docs/calibration-and-field-validation.md README.md
git commit -m "test: verify edge events against the RoadWatch contract"
```

## Completion criteria

- Each pothole requires at least three confirming frames and results in one event, even when several potholes occupy one scene.
- The evidence JPEG contains that pothole's segmentation and calibrated area, equivalent diameter, robust depth, severity, and location quality.
- A GPS fix farther than two seconds from evidence capture cannot be uploaded as a valid location.
- Event metadata and the exact JPEG bytes survive process failure, reboot, and extended network loss.
- Duplicate uploads return the original API detection without duplicating evidence or recommendation work.
- Delivered evidence is retained for three days; undelivered and invalid-location evidence is never removed by normal retention.
- No live preview, continuous video, repair duration, edge-side repair prediction, or unvalidated cost estimate is produced.

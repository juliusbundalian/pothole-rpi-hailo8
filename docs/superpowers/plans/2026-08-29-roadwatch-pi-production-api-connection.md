# RoadWatch Pi-to-Production API Connection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prove the Raspberry Pi can safely queue, authenticate, upload, retry, and idempotently reconcile one pothole event with the deployed RoadWatch API before any real production canary is authorized.

**Architecture:** Keep the SQLite ledger as the Pi's delivery authority and the existing single-event `POST /detections` endpoint as the only upload path. First align the API's implemented validation with its published optional-provenance contract, then add strict Pi-side event validation, response handling, preflight, a shared golden fixture, a local cross-repository gate, and a staging-only smoke command. Deployment and the real Pi canary remain explicit human gates after local implementation passes.

**Tech Stack:** Python 3.13, dependency-free Pi `unittest`, requests, SQLite, FastAPI, SQLAlchemy, pytest, OpenAPI 3.0, Bash.

**Spec:** `docs/superpowers/specs/2026-08-29-roadwatch-pi-production-api-connection-design.md`

## Global Constraints

- The Pi uses only the single-event multipart `POST /detections` endpoint; do not use `/detections/batch`.
- Never commit, print, log, or pass a real device API key on the command line.
- Require HTTPS when `ROADWATCH_ENVIRONMENT=production`; permit HTTP only for development and local tests.
- An event without an acceptable NEO-M8N fix or valid calibrated measurement remains in local `review` and is not uploaded.
- Do not invent missing heading, satellite count, HDOP, coordinate offsets, or maximum depth merely to satisfy the API.
- Network calls remain outside the camera/inference loop.
- A new event succeeds only on `201` with `duplicate=false`; a replay succeeds only on `200` with `duplicate=true`; both require the same valid server detection UUID.
- `429` honors an integer `Retry-After` from 1 through 300 seconds; absent or invalid values use the existing bounded exponential backoff with jitter.
- The staging smoke command must refuse production.
- Do not push, merge, deploy, run migrations against a remote database, upload a staging event, or start a production canary without separate user authorization.
- Keep Pi and API changes in separate commits in their existing repositories.

---

## File Structure

### Raspberry Pi repository

- Create `pothole_runtime/api_contract.py` — Pi-side wire vocabulary, permanent event validation, and success/retry parsing.
- Create `pothole_runtime/connection.py` — environment-derived API connection configuration with redacted secret representation.
- Modify `pothole_runtime/event_pipeline.py` — emit API-compatible GPS quality and measurement method values without fabricating optional provenance.
- Modify `pothole_runtime/uploader.py` — validate queued evidence, classify strict acknowledgements, and honor bounded `Retry-After`.
- Modify `pothole_runtime/headless.py` — construct resources from validated connection configuration.
- Create `pothole_runtime/staging_smoke.py` — deterministic staging-only idempotency smoke flow.
- Create `contracts/pi-connection-v1.json` — versioned form and base64 JPEG fixture.
- Create `scripts/preflight_api_connection.py` — non-event reachability and local-state preflight.
- Create `scripts/smoke_api_connection.py` — explicit staging-write CLI wrapper.
- Create `scripts/run_cross_repo_contract.py` — launch the API-side cross-repository test with explicit paths.
- Create `tests/test_api_contract.py` — wire vocabulary and queued-event validation tests.
- Create `tests/test_connection.py` — environment policy and secret-redaction tests.
- Modify `tests/test_event_pipeline.py` — assert API-compatible event vocabulary with partial NMEA provenance.
- Modify `tests/test_uploader.py` — strict success, permanent failure, `Retry-After`, and response-classification tests.
- Create `tests/test_preflight_api_connection.py` — preflight behavior with an injected HTTP probe.
- Create `tests/test_staging_smoke.py` — staging refusal and idempotent response tests.
- Create `docs/pi-api-connection-runbook.md` — staging deployment prerequisites and manually authorized production canary procedure.
- Modify `config/roadwatch.env.example` — add the environment selector and safety comments.
- Modify `README.md` — link the preflight, contract, smoke, and runbook commands.

### API repository

- Modify `app/services/ingestion.py` — require only event identity/checksum fields while validating supplied provenance.
- Modify `app/tests/test_ingestion_events.py` — cover optional provenance and required idempotency identity.
- Create `contracts/pi-connection-v1.json` — byte-identical copy of the Pi golden contract fixture.
- Create `app/tests/test_pi_connection_contract.py` — endpoint-level `201`/`200` replay and cross-repository fixture gate.
- Modify `roadwatch-api-contract.yaml` — explicitly document identity requirements and optional provenance.

---

### Task 1: Align API validation with the published optional-provenance contract

**Files:**

- Modify: `.roadwatch-api-worktree/app/services/ingestion.py`
- Modify: `.roadwatch-api-worktree/app/tests/test_ingestion_events.py`
- Modify: `.roadwatch-api-worktree/roadwatch-api-contract.yaml`

**Interfaces:**

- Consumes: `normalize_submission(**multipart_fields) -> DetectionSubmission`
- Produces: idempotent events require `scene_id` and `evidence_sha256`; every other provenance field remains optional but is validated when supplied.

- [ ] **Step 1: Write the failing optional-provenance test**

Add to `app/tests/test_ingestion_events.py`:

```python
def test_idempotent_event_allows_honestly_missing_optional_gnss_provenance():
    fields = full_event_fields(
        satellite_count=None,
        hdop=None,
        heading_deg=None,
        pothole_offset_east_m=None,
        pothole_offset_north_m=None,
        max_depth_cm=None,
    )

    submission = normalize_submission(**fields)

    assert submission.client_event_id == fields["client_event_id"]
    assert submission.scene_id == fields["scene_id"]
    assert submission.satellite_count is None
    assert submission.heading_deg is None
```

- [ ] **Step 2: Run the focused test and verify it fails**

Run:

```bash
cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest \
  app/tests/test_ingestion_events.py::test_idempotent_event_allows_honestly_missing_optional_gnss_provenance -v
```

Expected: FAIL with `satellite_count is required when client_event_id is provided`.

- [ ] **Step 3: Write required-identity tests before changing validation**

```python
@pytest.mark.parametrize(
    ("field", "detail"),
    [
        ("scene_id", "scene_id is required when client_event_id is provided"),
        ("evidence_sha256", "evidence_sha256 is required when client_event_id is provided"),
    ],
)
def test_idempotent_event_requires_scene_and_checksum(field, detail):
    with pytest.raises(HTTPException) as exc:
        normalize_submission(**full_event_fields(**{field: None}))

    assert exc.value.status_code == 422
    assert exc.value.detail == detail
```

- [ ] **Step 4: Implement the minimal API requirement set**

Replace `FULL_EVENT_FIELDS` with:

```python
IDEMPOTENT_EVENT_REQUIRED_FIELDS = (
    "scene_id",
    "evidence_sha256",
)
```

In `normalize_submission`, iterate over `IDEMPOTENT_EVENT_REQUIRED_FIELDS`. Keep every existing per-field parser unchanged so any supplied optional value is still bounded and normalized.

- [ ] **Step 5: Make the OpenAPI contract explicit**

In `roadwatch-api-contract.yaml`, add `client_event_id`, `scene_id`, and `evidence_sha256` to the connection-event description and state:

```yaml
description: >-
  When client_event_id is supplied, scene_id and evidence_sha256 are also
  required. GNSS and measurement provenance fields remain optional and are
  validated when supplied; clients must omit unavailable values rather than
  fabricate them.
```

- [ ] **Step 6: Run focused and full API tests**

Run:

```bash
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest \
  app/tests/test_ingestion_events.py -v
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest app/tests -q --tb=short
```

Expected: both commands PASS; the full count is at least 270 tests.

- [ ] **Step 7: Commit the API contract correction**

```bash
git add app/services/ingestion.py app/tests/test_ingestion_events.py roadwatch-api-contract.yaml
git commit -m "fix: accept honest partial Pi event provenance"
```

---

### Task 2: Add Pi-side wire vocabulary and permanent event validation

**Files:**

- Create: `pothole_runtime/api_contract.py`
- Create: `tests/test_api_contract.py`
- Modify: `pothole_runtime/event_pipeline.py`
- Modify: `tests/test_event_pipeline.py`

**Interfaces:**

- Consumes: `PendingEvent` from `pothole_runtime.event_ledger`
- Produces: `gps_quality_for_nmea(quality: int) -> str`, `multipart_form(event: PendingEvent) -> dict[str, str]`, and `validate_event_for_upload(event: PendingEvent, max_evidence_bytes: int = 10 * 1024 * 1024) -> None`
- Raises: `PermanentEventError` for an event that retrying cannot repair.

- [ ] **Step 1: Write failing vocabulary tests**

Create `tests/test_api_contract.py`:

```python
import unittest

from pothole_runtime.api_contract import gps_quality_for_nmea


class ApiContractTests(unittest.TestCase):
    def test_nmea_quality_maps_to_api_vocabulary(self):
        self.assertEqual(gps_quality_for_nmea(1), "gps")
        self.assertEqual(gps_quality_for_nmea(2), "dgps")
        self.assertEqual(gps_quality_for_nmea(4), "rtk_fixed")
        self.assertEqual(gps_quality_for_nmea(5), "rtk_float")
        self.assertEqual(gps_quality_for_nmea(6), "valid")
```

- [ ] **Step 2: Run and verify the module is missing**

Run: `.venv/bin/python -m unittest discover -s tests -p 'test_api_contract.py' -v`

Expected: FAIL with `ModuleNotFoundError: pothole_runtime.api_contract`.

- [ ] **Step 3: Implement the vocabulary mapper**

Create `pothole_runtime/api_contract.py` with:

```python
from __future__ import annotations

from datetime import datetime
import hashlib
import math
from pathlib import Path
from uuid import UUID

from .event_ledger import PendingEvent

MAX_EVIDENCE_BYTES = 10 * 1024 * 1024


class PermanentEventError(ValueError):
    pass


def gps_quality_for_nmea(quality: int) -> str:
    if type(quality) is not int or quality <= 0:
        raise PermanentEventError("NMEA quality must describe a valid fix")
    return {1: "gps", 2: "dgps", 4: "rtk_fixed", 5: "rtk_float"}.get(
        quality, "valid"
    )
```

- [ ] **Step 4: Write failing queued-event validation tests**

Extend `tests/test_api_contract.py` with a temporary `EventLedger` fixture using `unittest.TestCase`. Assert:

```python
def test_valid_event_builds_canonical_string_form(self):
    event = self.capture_valid_event()
    form = multipart_form(event)
    self.assertEqual(form["client_event_id"], "11111111-1111-4111-8111-111111111111")
    self.assertEqual(form["coordinates_corrected"], "false")
    self.assertEqual(form["evidence_sha256"], event.evidence_sha256)


def test_corrupt_non_jpeg_and_oversized_evidence_fail_permanently(self):
    event = self.capture_valid_event(evidence=b"not-jpeg")
    with self.assertRaisesRegex(PermanentEventError, "JPEG"):
        validate_event_for_upload(event)

    event.evidence_path.write_bytes(b"\xff\xd8\xff" + b"x" * 20)
    with self.assertRaisesRegex(PermanentEventError, "size"):
        validate_event_for_upload(event, max_evidence_bytes=10)
```

Also cover malformed UUIDs, a timezone-naive `detected_at`, nonfinite required numeric fields, checksum mismatch, missing evidence, and missing required form fields.

- [ ] **Step 5: Implement canonical form and evidence validation**

Add these required fields and functions to `api_contract.py`:

```python
REQUIRED_FORM_FIELDS = (
    "client_event_id", "scene_id", "detected_at", "lat", "lng",
    "accuracy_m", "model_version", "area_cm2", "diameter_cm", "depth_cm",
    "segmentation_confidence",
)


def _wire(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def multipart_form(event: PendingEvent) -> dict[str, str]:
    form = {name: _wire(value) for name, value in event.payload.items() if value is not None}
    form["evidence_sha256"] = event.evidence_sha256
    return form


def validate_event_for_upload(
    event: PendingEvent,
    max_evidence_bytes: int = MAX_EVIDENCE_BYTES,
) -> None:
    form = multipart_form(event)
    missing = [name for name in REQUIRED_FORM_FIELDS if not form.get(name, "").strip()]
    if missing:
        raise PermanentEventError(f"missing required event field: {missing[0]}")
    for name in ("client_event_id", "scene_id"):
        try:
            canonical = str(UUID(form[name]))
        except ValueError as exc:
            raise PermanentEventError(f"{name} must be a UUID") from exc
        if canonical != form[name]:
            raise PermanentEventError(f"{name} must be canonical")
    detected_at = datetime.fromisoformat(form["detected_at"].replace("Z", "+00:00"))
    if detected_at.tzinfo is None or detected_at.utcoffset() is None:
        raise PermanentEventError("detected_at must include timezone")
    for name in ("lat", "lng", "accuracy_m", "area_cm2", "diameter_cm", "depth_cm", "segmentation_confidence"):
        if not math.isfinite(float(form[name])):
            raise PermanentEventError(f"{name} must be finite")
    path = Path(event.evidence_path)
    if not path.is_file() or path.is_symlink():
        raise PermanentEventError("evidence file is missing or unsafe")
    size = path.stat().st_size
    if size == 0 or size > max_evidence_bytes:
        raise PermanentEventError("evidence size is outside API limit")
    evidence = path.read_bytes()
    if not evidence.startswith(b"\xff\xd8\xff"):
        raise PermanentEventError("evidence must be JPEG")
    if hashlib.sha256(evidence).hexdigest() != event.evidence_sha256:
        raise PermanentEventError("evidence checksum mismatch")
```

- [ ] **Step 6: Emit compatible event vocabulary**

In `event_pipeline.py`, import `gps_quality_for_nmea` and change:

```python
"gps_quality": gps_quality_for_nmea(fix.quality) if fix else None,
"measurement_method": "road-plane-p95-v1",
```

Do not add placeholder values for absent heading, satellite count, HDOP, offsets, or maximum depth.

- [ ] **Step 7: Extend the event-pipeline test**

Assert the finalized event contains:

```python
self.assertEqual(events[0].payload["gps_quality"], "gps")
self.assertEqual(events[0].payload["measurement_method"], "road-plane-p95-v1")
self.assertNotIn("pothole_offset_east_m", events[0].payload)
```

- [ ] **Step 8: Run Pi tests and commit**

Run:

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_api_contract.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_event_pipeline.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python scripts/check_clean_release.py
```

Expected: all commands PASS.

Commit:

```bash
git add pothole_runtime/api_contract.py pothole_runtime/event_pipeline.py \
  tests/test_api_contract.py tests/test_event_pipeline.py
git commit -m "fix: emit API-compatible Pi events"
```

---

### Task 3: Make uploader acknowledgements and retries contract-strict

**Files:**

- Modify: `pothole_runtime/api_contract.py`
- Modify: `pothole_runtime/uploader.py`
- Modify: `tests/test_uploader.py`

**Interfaces:**

- Consumes: `validate_event_for_upload`, `multipart_form`, HTTP response status/body/headers.
- Produces: `detection_id_from_success(status_code: int, body: object) -> str` and `bounded_retry_after(value: object) -> float | None`.

- [ ] **Step 1: Replace test IDs with valid UUIDs and write failing strict-success tests**

Use `SERVER_ID = "33333333-3333-4333-8333-333333333333"`. Add:

```python
def test_new_and_duplicate_acknowledgements_require_matching_semantics(self):
    self.capture("11111111-1111-4111-8111-111111111111")
    uploader, _ = self.uploader(Response(201, {"id": SERVER_ID, "duplicate": False}))
    self.assertEqual(uploader.run_once().action, "delivered")

    self.capture("22222222-2222-4222-8222-222222222222")
    uploader, _ = self.uploader(Response(200, {"id": SERVER_ID, "duplicate": True}))
    self.assertEqual(uploader.run_once().action, "delivered")


def test_malformed_or_semantically_wrong_success_retries(self):
    for status, body in [
        (201, {"id": "not-a-uuid", "duplicate": False}),
        (201, {"id": SERVER_ID, "duplicate": True}),
        (200, {"id": SERVER_ID, "duplicate": False}),
    ]:
        event_id = str(uuid.uuid4())
        self.capture(event_id)
        uploader, _ = self.uploader(Response(status, body))
        self.assertEqual(uploader.run_once().action, "retry")
```

- [ ] **Step 2: Write failing permanent-event and `Retry-After` tests**

```python
def test_permanently_invalid_evidence_moves_to_review_without_network(self):
    event = self.capture(str(uuid.uuid4()), evidence=b"not-jpeg")
    uploader, session = self.uploader(Response(201, {"id": SERVER_ID, "duplicate": False}))
    self.assertEqual(uploader.run_once().action, "review")
    self.assertEqual(self.ledger.get(event.client_event_id).state, "review")
    self.assertEqual(session.calls, [])


def test_429_honors_only_bounded_integer_retry_after(self):
    event = self.capture(str(uuid.uuid4()))
    uploader, _ = self.uploader(
        Response(429, {"detail": "slow down"}, headers={"Retry-After": "120"})
    )
    self.assertEqual(uploader.run_once().action, "retry")
    self.assertEqual(self.next_retry_at(event.client_event_id), 220.0)
```

Expose retry timing through a query helper in the test file, not a production-only method. Cover `0`, `301`, `1.5`, an HTTP date, and a missing header falling back to jittered exponential delay.

- [ ] **Step 3: Implement parsers in `api_contract.py`**

```python
def detection_id_from_success(status_code: int, body: object) -> str:
    if not isinstance(body, dict):
        raise ValueError("success response must be an object")
    expected_duplicate = {201: False, 200: True}.get(status_code)
    if expected_duplicate is None or body.get("duplicate") is not expected_duplicate:
        raise ValueError("success response duplicate flag does not match status")
    try:
        return str(UUID(str(body["id"])))
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError("success response id must be a UUID") from exc


def bounded_retry_after(value: object) -> float | None:
    try:
        seconds = int(str(value))
    except (TypeError, ValueError):
        return None
    if str(seconds) != str(value).strip() or not 1 <= seconds <= 300:
        return None
    return float(seconds)
```

- [ ] **Step 4: Integrate validation and parsers into the uploader**

Before `_post`, call `validate_event_for_upload(event)`. Catch `PermanentEventError`, call `mark_review`, and do not open a network connection. Build form fields with `multipart_form(event)`.

For `200`/`201`, call `detection_id_from_success(status, response.json())`; retry on parsing failure. For `429`, use `bounded_retry_after(response.headers.get("Retry-After"))`; pass the explicit delay to `_retry`, otherwise preserve existing exponential backoff. Keep `401`, `422`, `5xx`, and bounded error-text behavior unchanged.

- [ ] **Step 5: Run focused and full Pi tests**

Run:

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_uploader.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_api_contract.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add pothole_runtime/api_contract.py pothole_runtime/uploader.py tests/test_uploader.py
git commit -m "fix: enforce upload acknowledgement contract"
```

---

### Task 4: Add production-safe connection configuration and non-mutating preflight

**Files:**

- Create: `pothole_runtime/connection.py`
- Modify: `pothole_runtime/headless.py`
- Modify: `config/roadwatch.env.example`
- Create: `scripts/preflight_api_connection.py`
- Create: `tests/test_connection.py`
- Create: `tests/test_preflight_api_connection.py`

**Interfaces:**

- Produces: `ApiConnectionConfig.from_environment(environ: Mapping[str, str]) -> ApiConnectionConfig`.
- Produces: `run_preflight(environ: Mapping[str, str], probe: Callable[[str, tuple[float, float]], int]) -> dict[str, object]`.
- Preflight output contains environment, endpoint host, state-directory result, HTTP status, and `ok`; it never contains the key or URL user-info.

- [ ] **Step 1: Write failing connection-policy tests**

Create `tests/test_connection.py`:

```python
import unittest

from pothole_runtime.connection import ApiConnectionConfig


class ConnectionConfigTests(unittest.TestCase):
    def test_production_requires_https_and_redacts_key(self):
        values = {
            "ROADWATCH_ENVIRONMENT": "production",
            "ROADWATCH_API_URL": "https://api.roadwatch.example",
            "ROADWATCH_DEVICE_API_KEY": "example-device-key",
            "ROADWATCH_STATE_DIR": "/var/lib/roadwatch",
        }
        config = ApiConnectionConfig.from_environment(values)
        self.assertEqual(config.environment, "production")
        self.assertNotIn(values["ROADWATCH_DEVICE_API_KEY"], repr(config))

        values["ROADWATCH_API_URL"] = "http://api.roadwatch.example"
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            ApiConnectionConfig.from_environment(values)

    def test_development_allows_loopback_http(self):
        config = ApiConnectionConfig.from_environment({
            "ROADWATCH_ENVIRONMENT": "development",
            "ROADWATCH_API_URL": "http://127.0.0.1:8000",
            "ROADWATCH_DEVICE_API_KEY": "test-key",
            "ROADWATCH_STATE_DIR": "roadwatch_state",
        })
        self.assertEqual(config.api_url, "http://127.0.0.1:8000")
```

Also reject unknown environments, URL credentials, query/fragment components, empty keys, and non-HTTP(S) schemes.

- [ ] **Step 2: Run and verify the module is missing**

Run: `.venv/bin/python -m unittest discover -s tests -p 'test_connection.py' -v`

Expected: FAIL with `ModuleNotFoundError: pothole_runtime.connection`.

- [ ] **Step 3: Implement immutable redacted configuration**

Create `pothole_runtime/connection.py`:

```python
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ApiConnectionConfig:
    environment: str
    api_url: str
    device_api_key: str = field(repr=False)
    state_dir: Path = Path("roadwatch_state")

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> "ApiConnectionConfig":
        environment = environ.get("ROADWATCH_ENVIRONMENT", "development").strip().lower()
        if environment not in {"development", "staging", "production"}:
            raise ValueError("ROADWATCH_ENVIRONMENT must be development, staging, or production")
        api_url = environ.get("ROADWATCH_API_URL", "").strip().rstrip("/")
        parsed = urlsplit(api_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("ROADWATCH_API_URL must be HTTP(S)")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("ROADWATCH_API_URL must not contain credentials, query, or fragment")
        if environment == "production" and parsed.scheme != "https":
            raise ValueError("production ROADWATCH_API_URL must use HTTPS")
        key = environ.get("ROADWATCH_DEVICE_API_KEY", "").strip()
        if not key:
            raise ValueError("ROADWATCH_DEVICE_API_KEY is required")
        return cls(environment, api_url, key, Path(environ.get("ROADWATCH_STATE_DIR", "roadwatch_state")))
```

- [ ] **Step 4: Use the configuration from `HeadlessResources`**

Replace direct API URL, key, and state-directory reads with one `ApiConnectionConfig.from_environment(os.environ)` call. Pass its URL/key to `RoadWatchUploader` and use `state_dir` for the ledger. Do not change GPS/model settings in this task.

- [ ] **Step 5: Write failing preflight tests**

Create `tests/test_preflight_api_connection.py` and import `run_preflight` from `scripts.preflight_api_connection`. Use a temporary state directory and injected probe:

```python
def test_preflight_is_redacted_and_does_not_send_device_key():
    calls = []
    report = run_preflight(environment_values(self.temp.name), lambda url, timeout: calls.append((url, timeout)) or 200)
    self.assertTrue(report["ok"])
    self.assertEqual(calls, [("https://api.roadwatch.example/", (5.0, 10.0))])
    self.assertNotIn("example-device-key", json.dumps(report))


def test_preflight_reports_bounded_probe_failure():
    def fail(url, timeout):
        raise TimeoutError("credential example-device-key must not leak")
    report = run_preflight(environment_values(self.temp.name), fail)
    self.assertFalse(report["ok"])
    self.assertEqual(report["checks"]["api"], "unreachable")
    self.assertNotIn("credential", json.dumps(report))
```

- [ ] **Step 6: Implement preflight**

`run_preflight` must:

1. Build `ApiConnectionConfig`.
2. Create the state directory and atomically create/remove a temporary file inside it.
3. Call the injected probe only with `${api_url}/` and `(5.0, 10.0)`.
4. Treat any integer HTTP status from 100 through 599 as network reachability.
5. Return stable `configuration`, `state`, and `api` codes without exception text.

The CLI probe uses `requests.get(url, timeout=timeout, allow_redirects=False)` without authentication and emits sorted JSON. Exit `0` when `ok=true`, otherwise `1`.

- [ ] **Step 7: Document environment selector**

Add to `config/roadwatch.env.example`:

```dotenv
# development permits local HTTP; staging and production should use HTTPS.
ROADWATCH_ENVIRONMENT=development
```

- [ ] **Step 8: Run tests, preflight help, and commit**

Run:

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_connection.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_preflight_api_connection.py' -v
.venv/bin/python scripts/preflight_api_connection.py --help
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
```

Expected: PASS; `--help` performs no network call.

Commit:

```bash
git add pothole_runtime/connection.py pothole_runtime/headless.py \
  config/roadwatch.env.example scripts/preflight_api_connection.py \
  tests/test_connection.py tests/test_preflight_api_connection.py
git commit -m "feat: preflight deployed API connections"
```

---

### Task 5: Add the versioned golden fixture and API endpoint replay test

**Files:**

- Pi create: `contracts/pi-connection-v1.json`
- API create: `contracts/pi-connection-v1.json`
- API create: `app/tests/test_pi_connection_contract.py`

**Interfaces:**

- Fixture schema: `fixture_version`, `form`, `evidence_base64`.
- API test consumes the fixture through the real FastAPI route and local test storage.

- [ ] **Step 1: Create the Pi fixture first**

Create `contracts/pi-connection-v1.json` with a valid JSON object containing:

```json
{
  "fixture_version": "pi-connection-v1",
  "form": {
    "client_event_id": "11111111-1111-4111-8111-111111111111",
    "scene_id": "22222222-2222-4222-8222-222222222222",
    "detected_at": "2026-08-29T00:00:00+00:00",
    "lat": "14.5995",
    "lng": "120.9842",
    "accuracy_m": "4.0",
    "antenna_lat": "14.5995",
    "antenna_lng": "120.9842",
    "gps_fix_age_ms": "250",
    "gps_quality": "gps",
    "satellite_count": "10",
    "hdop": "0.8",
    "coordinates_corrected": "false",
    "model_version": "hailo-seg-v1",
    "area_cm2": "120.0",
    "diameter_cm": "12.4",
    "depth_cm": "4.5",
    "max_depth_cm": "5.0",
    "edge_severity_level": "medium",
    "segmentation_confidence": "0.9",
    "surface_type": "unknown",
    "surface_source": "configured",
    "measurement_confidence": "0.9",
    "calibration_version": "cal-v1",
    "depth_model_version": "depth-v1",
    "measurement_method": "road-plane-p95-v1",
    "evidence_sha256": "b6694b7a1b1eaa1228fcea9a46d4987cd406b650ce2e3c59e62be638ac166ced"
  },
  "evidence_base64": "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////2wBDAf//////////////////////////////////////////////////////////////////////////////////////wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAX/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIQAxAAAAEf/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABBQJ//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAwEBPwF//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAgEBPwF//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQAGPwJ//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPyF//9oADAMBAAIAAwAAABD/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAEDAQE/EH//xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAECAQE/EH//xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAE/EH//2Q=="
}
```

- [ ] **Step 2: Verify the fixture checksum before copying it**

Run:

```bash
.venv/bin/python -c 'import base64,hashlib,json,pathlib; p=json.loads(pathlib.Path("contracts/pi-connection-v1.json").read_text()); b=base64.b64decode(p["evidence_base64"], validate=True); assert hashlib.sha256(b).hexdigest()==p["form"]["evidence_sha256"]; assert b.startswith(b"\xff\xd8\xff")'
```

Expected: exit `0`, no output.

- [ ] **Step 3: Copy the exact fixture to the API repository**

Use `apply_patch` to create the API fixture with the exact JSON from Step 1,
then verify byte equality:

```bash
cmp contracts/pi-connection-v1.json .roadwatch-api-worktree/contracts/pi-connection-v1.json
```

Expected: `cmp` exits `0`.

- [ ] **Step 4: Write the failing API endpoint replay test**

Create `app/tests/test_pi_connection_contract.py`:

```python
import base64
import io
import json
from pathlib import Path
from uuid import UUID

from app.models import DetectedPothole


OPERATOR_HEADERS = {"X-Operator-API-Key": "test-operator-key"}
FIXTURE = Path(__file__).resolve().parents[2] / "contracts" / "pi-connection-v1.json"


def test_pi_fixture_is_created_once_and_replayed_idempotently(client, db):
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    evidence = base64.b64decode(fixture["evidence_base64"], validate=True)
    device = client.post(
        "/devices", headers=OPERATOR_HEADERS, json={"label": "pi-contract-v1"}
    ).json()
    headers = {"X-Device-API-Key": device["api_key"]}

    first = client.post(
        "/detections", headers=headers, data=fixture["form"],
        files={"image": ("connection.jpg", io.BytesIO(evidence), "image/jpeg")},
    )
    second = client.post(
        "/detections", headers=headers, data=fixture["form"],
        files={"image": ("connection.jpg", io.BytesIO(evidence), "image/jpeg")},
    )

    assert first.status_code == 201
    assert first.json()["duplicate"] is False
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert UUID(first.json()["id"])
    assert second.json()["id"] == first.json()["id"]
    assert db.query(DetectedPothole).filter_by(
        device_id=device["device_id"],
        client_event_id=fixture["form"]["client_event_id"],
    ).count() == 1
```

- [ ] **Step 5: Run the test and diagnose only contract failures**

Run:

```bash
cd .roadwatch-api-worktree
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest \
  app/tests/test_pi_connection_contract.py -v
```

Expected before Task 1: FAIL with missing optional provenance. Expected after Task 1: PASS.

- [ ] **Step 6: Commit each repository separately**

Pi:

```bash
cd /home/axiom/pothole-rpi-hailo8
git add contracts/pi-connection-v1.json
git commit -m "test: publish Pi connection fixture"
```

API:

```bash
cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
git add contracts/pi-connection-v1.json app/tests/test_pi_connection_contract.py
git commit -m "test: verify Pi event replay contract"
```

---

### Task 6: Add a local cross-repository contract gate

**Files:**

- Pi create: `scripts/run_cross_repo_contract.py`
- API modify: `app/tests/test_pi_connection_contract.py`

**Interfaces:**

- `ROADWATCH_PI_REPO` points the API test at the Pi repository.
- Runner accepts `--api-repo`; default is `.roadwatch-api-worktree` under the Pi root.

- [ ] **Step 1: Write the failing external-fixture equality test**

Add to the API test file:

```python
import os
import pytest


def test_external_pi_fixture_matches_api_fixture_byte_for_byte():
    pi_root = os.environ.get("ROADWATCH_PI_REPO")
    if not pi_root:
        pytest.skip("ROADWATCH_PI_REPO is set by the cross-repository gate")
    external = Path(pi_root) / "contracts" / "pi-connection-v1.json"
    assert external.read_bytes() == FIXTURE.read_bytes()
```

Run without the environment variable and verify it skips, then run with a deliberately different temporary fixture and verify it fails.

- [ ] **Step 2: Write the runner**

Create `scripts/run_cross_repo_contract.py` using `argparse`, `os.environ.copy`, and `subprocess.run`. Resolve both repositories, require `${api_repo}/.venv/bin/python`, set `ROADWATCH_PI_REPO` to the Pi root, and execute exactly:

```text
<api-python> -m pytest app/tests/test_pi_connection_contract.py -v
```

Return the subprocess exit code. Reject an API path outside the Pi root unless the user explicitly supplied `--api-repo`.

- [ ] **Step 3: Run the full local cross-repository gate**

Run:

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python scripts/run_cross_repo_contract.py
```

Expected: two API tests PASS with local SQLite/local storage; no network or hardware access.

- [ ] **Step 4: Commit the runner and API equality test separately**

Pi commit:

```bash
git add scripts/run_cross_repo_contract.py
git commit -m "test: run local Pi API contract gate"
```

API commit:

```bash
git add app/tests/test_pi_connection_contract.py
git commit -m "test: detect cross-repository contract drift"
```

---

### Task 7: Add a staging-only idempotency smoke command

**Files:**

- Pi create: `pothole_runtime/staging_smoke.py`
- Pi create: `scripts/smoke_api_connection.py`
- Pi create: `tests/test_staging_smoke.py`

**Interfaces:**

- `run_staging_smoke(config: ApiConnectionConfig, fixture: Mapping[str, object], run_id: str, session: object) -> dict[str, object]`
- Client and scene IDs are UUIDv5 values derived from `pi-connection-v1` and `run_id`.

- [ ] **Step 1: Write failing staging-safety tests**

Create `tests/test_staging_smoke.py`:

```python
def test_smoke_refuses_non_staging_environment(self):
    for environment in ("development", "production"):
        config = config_for(environment)
        with self.assertRaisesRegex(ValueError, "staging"):
            run_staging_smoke(config, self.fixture, "run-001", FakeSession([]))


def test_smoke_requires_201_then_200_with_same_id(self):
    session = FakeSession([
        Response(201, {"id": SERVER_ID, "duplicate": False}),
        Response(200, {"id": SERVER_ID, "duplicate": True}),
    ])
    report = run_staging_smoke(
        config_for("staging"), self.fixture, "run-001", session
    )
    self.assertTrue(report["ok"])
    self.assertEqual(report["server_detection_id"], SERVER_ID)
    self.assertEqual(len(session.calls), 2)
    self.assertEqual(session.calls[0]["data"], session.calls[1]["data"])
```

Also assert timeout `(5.0, 20.0)`, JPEG content type, device header presence in the request but absence from the returned report, deterministic IDs for the same run ID, and failure when response IDs differ.

- [ ] **Step 2: Run and verify the module is missing**

Run: `.venv/bin/python -m unittest discover -s tests -p 'test_staging_smoke.py' -v`

Expected: FAIL with `ModuleNotFoundError: pothole_runtime.staging_smoke`.

- [ ] **Step 3: Implement the staging smoke flow**

Use:

```python
SMOKE_NAMESPACE = UUID("44444444-4444-4444-8444-444444444444")
client_event_id = str(uuid5(SMOKE_NAMESPACE, f"pi-connection-v1:{run_id}:event"))
scene_id = str(uuid5(SMOKE_NAMESPACE, f"pi-connection-v1:{run_id}:scene"))
```

Require `config.environment == "staging"`, decode base64 with `validate=True`, recompute the checksum, replace the fixture IDs with UUIDv5 IDs, and send two identical multipart requests. Parse both responses with `detection_id_from_success`; require matching IDs. Return only:

```python
{
    "ok": True,
    "endpoint_host": urlsplit(config.api_url).hostname,
    "client_event_id": client_event_id,
    "server_detection_id": first_id,
    "status_codes": [201, 200],
}
```

- [ ] **Step 4: Implement the explicit-write CLI**

`scripts/smoke_api_connection.py` requires `--confirm-staging-write` and `--run-id`. Without the confirmation flag, exit `2` before loading credentials or creating a session. Load `contracts/pi-connection-v1.json`, build configuration from `os.environ`, invoke the flow, and print sorted redacted JSON.

- [ ] **Step 5: Run tests and prove help/refusal are non-mutating**

Run:

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_staging_smoke.py' -v
.venv/bin/python scripts/smoke_api_connection.py --help
env -u ROADWATCH_DEVICE_API_KEY .venv/bin/python scripts/smoke_api_connection.py --run-id refusal-check
```

Expected: tests PASS; help exits `0`; missing confirmation exits `2` without asking for or displaying a credential.

- [ ] **Step 6: Commit**

```bash
git add pothole_runtime/staging_smoke.py scripts/smoke_api_connection.py tests/test_staging_smoke.py
git commit -m "feat: verify staging API idempotency"
```

---

### Task 8: Publish the connection runbook and local release gate

**Files:**

- Pi create: `docs/pi-api-connection-runbook.md`
- Pi modify: `README.md`

**Interfaces:**

- Runbook consumes completed Tasks 1–7.
- Produces exact local, staging, deployment, preflight, and canary gates with named evidence to retain.

- [ ] **Step 1: Write the runbook with five explicit phases**

Document these phases and commands:

1. Local Pi suite and `scripts/check_clean_release.py`.
2. Full API suite, Alembic single head, and offline SQL rendering.
3. `scripts/run_cross_repo_contract.py`.
4. API branch review and staging deployment request.
5. Staging preflight/smoke, followed by a separately authorized production preflight/canary.

State that the API branch is 64 commits ahead of the locally fetched `origin/main` at plan-writing time and must be reviewed rather than deployed blindly. Require the deployment operator to record image digest, migration head, environment, evidence-storage mode, previous revision, and rollback command.

State prominently:

```text
A passing connection smoke test proves authentication, contract compatibility,
idempotency, and acknowledgement. It does not prove durable cloud evidence,
field measurement accuracy, full production readiness, or disaster recovery.
```

- [ ] **Step 2: Add exact no-write local verification commands**

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python -m py_compile pothole_runtime/*.py pothole_analysis/*.py scripts/*.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python scripts/check_clean_release.py
.venv/bin/python scripts/run_cross_repo_contract.py

cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest app/tests -q --tb=short
.venv/bin/python -m alembic heads
.venv/bin/python -m alembic upgrade head --sql > /tmp/roadwatch-connection-migrations.sql
```

- [ ] **Step 3: Add staged external commands with warnings**

Preflight:

```bash
set -a
. /secure/path/roadwatch-staging.env
set +a
.venv/bin/python scripts/preflight_api_connection.py
```

Smoke, only after explicit staging-write authorization:

```bash
.venv/bin/python scripts/smoke_api_connection.py \
  --confirm-staging-write \
  --run-id 20260829-jb
```

Do not include a production smoke command. Production uses preflight plus the manually authorized real-Pi canary checklist from the spec.

- [ ] **Step 4: Link the runbook from README and verify commands**

Run every local no-write command above. Run `--help` for both external scripts. Do not source a real environment file or contact a deployed endpoint during this task.

- [ ] **Step 5: Commit documentation**

```bash
git add docs/pi-api-connection-runbook.md README.md
git commit -m "docs: publish Pi API connection procedure"
```

---

## Final Local Verification Gate

Run after all eight tasks and before requesting any push or deployment:

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python -m py_compile pothole_runtime/*.py pothole_analysis/*.py scripts/*.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python scripts/check_clean_release.py
.venv/bin/python scripts/run_cross_repo_contract.py
git status --short --branch

cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest app/tests -q --tb=short
.venv/bin/python -m alembic heads
.venv/bin/python -m alembic upgrade head --sql > /tmp/roadwatch-connection-migrations.sql
git status --short --branch
```

Expected:

- All Pi tests pass.
- Release hygiene reports zero findings.
- Both cross-repository contract tests pass.
- All API tests pass.
- Alembic reports exactly one head.
- Offline SQL rendering exits `0`.
- Each repository is clean after its task commits.

## External Handoff Gates

Local completion stops before all actions below:

1. Review the 64-commit API delta and choose merge/cherry-pick integration.
2. Push an API branch and create a pull request.
3. Deploy the reviewed API image and migrations to staging.
4. Supply a dedicated staging device credential.
5. Authorize and run the staging smoke write.
6. Promote the verified API revision to production.
7. Supply the production device credential to the Pi outside Git.
8. Authorize one bounded real-Pi canary.

Each gate requires a new explicit user instruction; plan execution alone authorizes none of them.

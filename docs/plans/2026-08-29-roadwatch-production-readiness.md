# RoadWatch Production Readiness Implementation Plan

**Date:** 2026-08-29  
**Scope:** Automatable software, testing, infrastructure-as-code, deployment preparation, and operational hardening across the Raspberry Pi and API repositories.  
**Excluded:** Tasks that require physical hardware, field measurements, secret values, approval decisions, or live production traffic changes.

## Goal

Make the RoadWatch headless dashcam and API safe to deploy as a production candidate: persistent evidence, health/readiness, distributed throttling, location provenance and fallback seams, corrected pothole coordinates, depth-visible evidence, hardened Pi service operation, reproducible cloud deployment, end-to-end tests, monitoring, and rollback automation.

## Current baseline

### Raspberry Pi workspace

Path: `/home/axiom/pothole-rpi-hailo8`

Implemented:

- Headless Hailo capture seam.
- NEO-M8N NMEA parsing and monotonic fix association.
- Three-frame multi-pothole tracking.
- Annotated evidence JPEG persistence.
- SQLite event ledger and restart recovery.
- Idempotent authenticated RoadWatch uploader.
- Retry/review classification and three-day delivered retention.
- 17 dependency-free host tests.

Important baseline limitation: this directory is not a Git repository.

### API worktree

Path: `/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree`

Branch: `feature/roadwatch-event-pipeline`  
Baseline commit: `6f7b107 docs: publish event and outcome operations`

Implemented:

- Idempotent detection ingestion.
- Durable recommendation jobs and immutable histories.
- DPWH-derived rules and deterministic bootstrap Random Forest.
- Versioned materials/cost catalogs.
- Operator authorization/audits.
- Repair outcomes and training eligibility.
- Cloud Run API/worker container wiring.
- Migrations through `007_repair_outcomes`.

Verified baseline: API full suite 268 passed before final documentation-only changes; focused operator/outcome suite 46 passed after them.

## Rules for execution

- Implement one task at a time in the order below.
- Start each task with a failing test or a failing validation gate.
- Keep Pi and API changes in separate commits/repositories.
- Do not put secrets, real device keys, production database URLs, or Google API keys in Git.
- Do not deploy production traffic automatically.
- Do not train on unvalidated outcomes.
- Do not invent repair duration, GPS accuracy, material prices, or coordinate corrections.
- Any insufficient location or measurement remains local/reviewable instead of being presented as authoritative.

---

## Task 1: Establish source-control and release boundaries

**Purpose:** Make the Pi work reviewable and prevent API worktree changes from being lost.

**Automatable work:**

- Add a Pi `.gitignore` covering virtual environments, model binaries as appropriate, local state, SQLite/WAL files, evidence, results, environment files, logs, caches, and calibration captures.
- Add `config/roadwatch.env.example` but ignore `config/roadwatch.env`.
- Add a repository-level `AGENTS.md` or contributor note documenting the two-repository boundary.
- Add `scripts/check_clean_release.py` to reject secrets, local databases, evidence JPEGs, and generated model artifacts not explicitly allowlisted.
- Add a test for the release checker.

**Files:**

- Pi create: `.gitignore`
- Pi create: `AGENTS.md`
- Pi create: `scripts/check_clean_release.py`
- Pi create: `tests/test_release_hygiene.py`

**Tests:**

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python -m unittest discover -s tests -p 'test_release_hygiene.py' -v
.venv/bin/python scripts/check_clean_release.py
```

**Acceptance:**

- The checker fails on a fixture containing a device key or event database.
- It passes on the intended source tree.
- No repository initialization, remote creation, push, or merge is performed without user approval.

**Commit after repository initialization:** `chore: establish Pi release hygiene`

---

## Task 2: Replace ephemeral API evidence storage

**Purpose:** Prevent Cloud Run revisions/restarts from losing evidence.

**Design:**

- Introduce a storage protocol with `put`, `delete`, and deterministic reference behavior.
- Add a Google Cloud Storage implementation using workload identity/application default credentials.
- Keep local filesystem storage only for development/test.
- In `ENVIRONMENT=production`, fail startup/readiness if durable storage is unavailable.
- Never silently fall back from cloud storage to local filesystem in production.
- Preserve ingestion compensation: if database persistence fails after upload, delete only the newly owned object.
- Keep checksum-based deterministic evidence keys.

**Files:**

- API create: `app/services/storage.py`
- API modify or replace: `app/services/s3.py`
- API modify: `app/services/ingestion.py`
- API modify: `app/main.py`
- API modify: `.env.example`
- API modify: `requirements.txt`
- API create: `app/tests/test_storage.py`
- API modify: `app/tests/test_ingestion_events.py`

**Tests first:**

- Production refuses local storage.
- Storage outage returns a stable retryable public response without persisting a detection.
- Duplicate replay does not re-upload evidence.
- Database failure deletes only the object created by the failed attempt.
- Object paths cannot escape the configured prefix.
- GCS errors never expose bucket names, credentials, or raw SDK exceptions.

**Commands:**

```bash
cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest app/tests/test_storage.py app/tests/test_ingestion_events.py -v
```

**Acceptance:** Cloud Run production mode has no local evidence fallback.

**Commit:** `feat: persist evidence in production object storage`

---

## Task 3: Add health, readiness, and build identity

**Purpose:** Give Cloud Run and operators trustworthy startup/readiness signals.

**Endpoints:**

- `GET /health`: process liveness only; no secrets or dependency details.
- `GET /ready`: bounded checks for database, migration head, model/rules load, and durable storage configuration.
- `GET /version`: release commit, rules version, model version/checksum, schema head; no secret values.

**Files:**

- API create: `app/api/endpoints/health.py`
- API create: `app/services/readiness.py`
- API modify: `app/main.py`
- API modify: `Dockerfile`
- API modify: `.env.example`
- API create: `app/tests/test_health.py`

**Tests first:**

- Liveness succeeds even when a mocked downstream dependency is unavailable.
- Readiness fails closed with stable component codes.
- Every readiness probe has a strict timeout.
- Version response contains no environment values or credentials.
- Tests do not contact real cloud services.

**Commands:**

```bash
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest app/tests/test_health.py -v
```

**Commit:** `feat: expose bounded health and readiness probes`

---

## Task 4: Add distributed request throttling

**Purpose:** Protect ingestion and operator endpoints consistently across multiple Cloud Run instances.

**Design decision:** Use a shared Redis-compatible limiter in production; allow an in-memory deterministic limiter only in tests/development. Fail readiness if production throttling is required but unavailable.

**Policies:**

- Device limits keyed by a digest of the authenticated device identity, never the raw API key.
- Operator limits keyed by authenticated operator identity.
- Separate burst and sustained limits for detection uploads and mutation endpoints.
- Return stable `429` with `Retry-After`.
- Do not rate-limit idempotent duplicate lookup so aggressively that a recovering Pi cannot reconcile events.
- Bound limiter timeouts so Redis failure does not hang ingestion.

**Files:**

- API create: `app/services/rate_limit.py`
- API create: `app/middleware/rate_limit.py`
- API modify: `app/main.py`
- API modify: `app/services/auth.py`
- API modify: `.env.example`
- API modify: `requirements.txt`
- API create: `app/tests/test_rate_limit.py`

**Tests first:**

- Burst exhaustion produces `429` and integer `Retry-After`.
- Different devices have independent budgets.
- Raw credentials never appear in keys/logs.
- Production configuration without the shared limiter fails readiness.
- Multipart bodies remain bounded before expensive work.

**Commit:** `feat: enforce distributed API throttling`

---

## Task 5: Add canonical location provenance to the API

**Purpose:** Represent primary and fallback locations honestly.

**Canonical fields:**

- `location_source`: `neo_m8n | secondary_gnss | phone_fused | wifi_geolocation | cell_geolocation | dead_reckoned | unavailable`
- `location_status`: `primary | fallback | estimated | insufficient`
- `location_observed_at`
- `location_accuracy_m`
- `location_age_ms`
- `location_provider` as a bounded non-secret label
- Preserve existing antenna coordinate, heading, HDOP, satellite, offset, and correction fields.

**Files:**

- API modify: `app/domain.py`
- API modify: `app/models.py`
- API modify: `app/schemas.py`
- API modify: `app/services/ingestion.py`
- API modify: `app/api/endpoints/detections.py`
- API create: `migrations/versions/008_location_provenance.py`
- API create: `app/tests/test_location_provenance.py`
- API modify: `roadwatch-api-contract.yaml`

**Tests first:**

- Unknown enum values fail.
- Nonfinite/out-of-range accuracy and age fail.
- `unavailable/insufficient` cannot create a recommendation-ready event.
- Legacy events remain readable after migration.
- Migration upgrades/downgrades in isolated SQLite and renders PostgreSQL offline SQL.
- Device replay requires identical immutable location provenance.

**Commit:** `feat: preserve canonical location provenance`

---

## Task 6: Implement Pi location-source arbitration

**Purpose:** Select the best available location without pretending a fallback is primary GNSS.

**Design:**

- Create a `LocationObservation` and `LocationResolver`.
- Keep NEO-M8N as primary.
- Add adapter interfaces for phone fused location, network geolocation, and bounded dead reckoning.
- Rank candidates by freshness, declared accuracy, source priority, and integrity.
- Make thresholds configurable.
- Preserve the rejected candidates and reason codes locally for diagnostics.
- If no candidate satisfies policy, persist the event in `review` and do not upload.
- Google Geolocation integration remains optional and disabled unless an API key/provider is configured.
- IP-only geolocation is never accepted for automatic pothole placement.

**Files:**

- Pi create: `pothole_runtime/location.py`
- Pi create: `pothole_runtime/location_phone.py`
- Pi create: `pothole_runtime/location_google.py`
- Pi create: `pothole_runtime/dead_reckoning.py`
- Pi modify: `pothole_runtime/gps.py`
- Pi modify: `pothole_runtime/event_pipeline.py`
- Pi modify: `pothole_runtime/headless.py`
- Pi modify: `config/roadwatch.env.example`
- Pi create: `tests/test_location.py`
- Pi create: `tests/test_location_google.py`

**Tests first:**

- Fresh NEO-M8N beats every fallback.
- Stale GNSS is rejected.
- Accurate phone fix beats cellular fallback.
- Wi-Fi/cell response retains its returned accuracy radius.
- IP-only response is rejected.
- Dead reckoning uncertainty grows monotonically and expires.
- Provider timeout never blocks the camera loop.
- Missing credentials disable only that provider.

**Commit:** `feat: arbitrate resilient location sources`

---

## Task 7: Compute corrected pothole coordinates

**Purpose:** Convert the antenna/vehicle fix into the estimated road-surface pothole position.

**Design:**

- Extend geometry output with mask centroid, camera-frame 3D point, ground-plane forward/lateral offsets, bearing, and uncertainty.
- Use calibration intrinsics and mounting extrinsics.
- Apply the camera-to-GPS antenna offset.
- Rotate vehicle-relative offsets using a fresh reliable heading.
- Convert east/north offsets to latitude/longitude using a bounded local tangent approximation or audited geodesic library.
- Propagate uncertainty from GPS accuracy, calibration uncertainty, depth quality, and heading uncertainty.
- Set `coordinates_corrected=true` only when every required input is valid.
- Otherwise keep antenna coordinates and a false correction flag; never write zero coordinates as real location.

**Files:**

- Pi modify: `pothole_analysis/geometry.py`
- Pi modify: `pothole_analysis/measurement.py`
- Pi modify: `pothole_runtime/measurement.py`
- Pi create: `pothole_runtime/geolocation.py`
- Pi modify: `pothole_runtime/event_pipeline.py`
- Pi modify: calibration schema/loader as required
- Pi create: `tests/test_geolocation.py`
- Pi modify: `tests/test_event_pipeline.py`

**Tests first:**

- Zero offset preserves antenna coordinates.
- Known north/east offsets produce known coordinates at representative Philippine latitudes.
- Heading rotation handles 0/90/180/270 degrees.
- Longitude scaling changes correctly with latitude.
- Nonfinite inputs and excessive uncertainty fail closed.
- Unreliable heading prevents correction.
- Synthetic calibration fixture produces a known camera-relative point.

**Commit:** `feat: correct GPS antenna fixes to pothole coordinates`

---

## Task 8: Produce depth-visible evidence images

**Purpose:** Meet the evidence requirement with segmentation and an interpretable depth visualization.

**Design:**

- Keep the original road image as the main view.
- Overlay each independent segmentation mask/contour using stable colors.
- Add a bounded depth heatmap inset with a color scale.
- Add area, diameter, robust depth, maximum depth, severity, measurement quality, location source, and accuracy.
- Clearly label invalid/stale depth.
- Avoid exposing credentials, exact local file paths, or internal exception text.
- Keep JPEG under the API body limit.
- Preserve an evidence schema/render version in the event payload or ledger.

**Files:**

- Pi modify: `pothole_runtime/output.py`
- Pi create: `pothole_runtime/evidence.py`
- Pi modify: `pothole_runtime/event_pipeline.py`
- Pi create: `tests/test_evidence.py`

**Tests first:**

- Heatmap is present and bounded.
- Multiple potholes have separate contours/labels.
- Constant and invalid depth maps do not divide by zero.
- Output is valid JPEG and under configured size.
- Render is deterministic for a fixed fixture.
- No live preview or continuous recording is enabled.

**Commit:** `feat: render segmentation and depth evidence`

---

## Task 9: Harden the Pi event ledger and disk-pressure behavior

**Purpose:** Preserve unsent evidence through outages without exhausting storage.

**Add:**

- Schema version/migrations for the local SQLite ledger.
- Evidence identity/inode protection where deletion occurs.
- Queue counts and oldest-event age.
- Configured maximum disk utilization and minimum free bytes.
- Cleanup priority: expired delivered evidence first.
- Pause new capture rather than delete unsent/review evidence under critical pressure.
- A machine-readable local status file written atomically.
- Bounded error history.
- Integrity check and quarantine behavior for checksum mismatch.

**Files:**

- Pi modify: `pothole_runtime/event_ledger.py`
- Pi create: `pothole_runtime/disk_policy.py`
- Pi create: `pothole_runtime/status.py`
- Pi modify: `pothole_runtime/headless.py`
- Pi modify: `config/roadwatch.env.example`
- Pi modify: `tests/test_event_ledger.py`
- Pi create: `tests/test_disk_policy.py`

**Tests first:**

- Unsent/review evidence is never age-pruned.
- Replaced/symlinked evidence cannot cause deletion outside the evidence root.
- Checksum mismatch moves an event to review.
- Critical disk policy pauses capture and preserves pending events.
- Restart migrates older ledger schema atomically.
- Status writes never expose API keys.

**Commit:** `fix: preserve queued evidence under disk pressure`

---

## Task 10: Package the Pi as a managed headless service

**Purpose:** Make unattended boot/restart behavior reproducible.

**Files:**

- Pi create: `deploy/systemd/roadwatch.service`
- Pi create: `deploy/systemd/roadwatch.env.example`
- Pi create: `scripts/install_service.sh`
- Pi create: `scripts/preflight.py`
- Pi create: `scripts/status.py`
- Pi modify: `README.md`
- Pi create: `tests/test_service_assets.py`

**Service behavior:**

- Dedicated unprivileged user.
- Explicit state/log directories.
- Root-readable credential environment.
- Restart on recoverable failure with bounded delay.
- Graceful SIGTERM and ledger recovery.
- No live preview.
- Filesystem and privilege hardening compatible with camera, serial, and Hailo device access.
- Preflight validates configuration, calibration identity, serial path, model set, writable state, and HTTPS API URL without transmitting an event.

**Tests first:**

- Unit file passes static validation.
- No secrets embedded.
- Command always includes headless mode.
- Restart policy is bounded.
- Preflight returns stable codes for every missing dependency.

**Commit:** `feat: package unattended RoadWatch service`

---

## Task 11: Add API/Pi contract and end-to-end golden tests

**Purpose:** Prove both repositories agree without requiring physical hardware.

**Design:**

- Build a deterministic two-pothole scene fixture.
- Run Pi event finalization with fake GPS and encoded fixture evidence.
- Feed the resulting multipart request into the API TestClient.
- Assert two independent detections share one scene.
- Replay both events and assert no duplicates.
- Run the recommendation worker.
- Assert canonical severity, rules/model provenance, materials, and nullable/available costs.
- Record and validate one repair outcome.
- Test network timeout, `429`, `5xx`, `401`, and `422` queue transitions.

**Files:**

- Pi create: `tests/fixtures/golden_scene.json`
- Pi create: `tests/test_contract.py`
- API create: `app/tests/test_golden_event.py`
- API modify: `roadwatch-api-contract.yaml`
- Create: `scripts/run_cross_repo_tests.sh`

**Commands:**

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v

cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest app/tests -v --tb=short
```

**Acceptance:** No network, hardware, or production database is required for the golden flow.

**Commits:**

- Pi: `test: verify Pi to API event contract`
- API: `test: cover golden event recommendation flow`

---

## Task 12: Create reproducible Cloud Run infrastructure

**Purpose:** Represent cloud resources and configuration as reviewable code.

**Recommended resources:**

- Cloud Run API service.
- Cloud Run worker pool for continuous processing, or Cloud Run Job + Scheduler for `app.worker --once`; choose one before implementation.
- One-time migration Cloud Run Job.
- Artifact Registry.
- Cloud Storage bucket and lifecycle policy.
- Secret Manager bindings.
- Dedicated least-privilege service accounts.
- Shared Redis-compatible rate-limit service if Task 4 selects Redis.
- Log-based metrics, alert policies, uptime checks, and dashboards.
- Explicit region, CPU, memory, concurrency, min/max instances, timeouts, and ingress.

**Files:**

- API create: `infra/terraform/main.tf`
- API create: `infra/terraform/variables.tf`
- API create: `infra/terraform/outputs.tf`
- API create: `infra/terraform/versions.tf`
- API create: `infra/terraform/example.tfvars`
- API create: `infra/README.md`
- API create: `scripts/render_release_env.py`
- API create: `app/tests/test_infra_contract.py`

**Validation:**

```bash
terraform fmt -check -recursive infra/terraform
terraform init -backend=false
terraform validate
docker build .
```

**Acceptance:**

- No secret values in Terraform state inputs committed to Git.
- API and worker use the same immutable image digest.
- Migration job uses that digest.
- Worker is not accidentally run inside the request-based API service.
- Production evidence bucket cannot be public by default.
- Infrastructure plan can be reviewed without applying it.

**Commit:** `infra: define RoadWatch Cloud Run production stack`

---

## Task 13: Add CI/CD and release gates

**Purpose:** Prevent untested commits from becoming production revisions.

**Pi CI:**

- Compile Python modules.
- Run all host unit tests.
- Run release-hygiene checker.
- Validate shell scripts with ShellCheck.
- Validate systemd assets.
- Do not attempt Hailo/camera execution on generic CI.

**API CI:**

- Full pytest suite.
- Alembic single-head check.
- PostgreSQL offline migration rendering.
- Fresh supported PostgreSQL migration integration test.
- Deterministic bootstrap model checksum.
- OpenAPI/contract YAML validation.
- Docker image build.
- Dependency and secret scanning.

**Files:**

- Pi create: `.github/workflows/ci.yml`
- API create: `.github/workflows/ci.yml`
- API create: `.github/workflows/release.yml`
- API create: `scripts/verify_release.py`

**Release workflow:**

- Build once.
- Store image by digest.
- Run migrations explicitly.
- Deploy API revision with no traffic.
- Deploy/update worker using same digest.
- Run tagged-revision smoke tests.
- Stop for human approval before traffic migration.
- Preserve one-command rollback instructions.

**Commits:**

- Pi: `ci: verify headless event runtime`
- API: `ci: gate RoadWatch production releases`

---

## Task 14: Add observability and privacy-safe telemetry

**Purpose:** Detect operational failures without collecting unnecessary sensitive data.

**API metrics/logs:**

- Accepted vs duplicate events.
- Stable validation/auth/storage failure codes.
- Ingestion latency and evidence size.
- Pending/leased/failed recommendation jobs and oldest age.
- Model/rules/catalog versions.
- Outcome validation counts.
- No raw API keys, database URLs, or full request bodies.

**Pi status:**

- Last camera frame, valid measurement, GPS fix, event capture, and successful upload times.
- Queue counts by state.
- Oldest pending age.
- GPS parse errors and selected source.
- Authentication pause.
- Disk free/thermal/throttle codes.
- No secret values or full precise location in routine logs.

**Files:**

- API create: `app/services/telemetry.py`
- API modify: ingestion/worker/operator paths
- API create: `app/tests/test_telemetry.py`
- Pi modify: `pothole_runtime/status.py`
- Pi create: `tests/test_status.py`
- API modify: `PRODUCTION.md`

**Acceptance:** Alerts can distinguish storage, database, worker, authentication, and device-staleness failures without inspecting sensitive payloads.

**Commits:**

- API: `feat: emit privacy-safe operational telemetry`
- Pi: `feat: expose privacy-safe device status`

---

## Task 15: Automate staging smoke tests and rollback preparation

**Purpose:** Verify a no-traffic/tagged revision and prepare rollback without changing production traffic automatically.

**Files:**

- API create: `scripts/smoke_cloud_run.py`
- API create: `scripts/check_migration_state.py`
- API create: `scripts/prepare_rollback.sh`
- API create: `app/tests/test_smoke_script.py`
- API modify: `PRODUCTION.md`

**Smoke flow:**

- Check `/health`, `/ready`, and `/version`.
- Register/use a dedicated staging device.
- Upload a golden event.
- Replay it and verify duplicate behavior.
- Wait boundedly for a recommendation.
- Verify evidence retrieval/reference.
- Create/validate a disposable outcome only in staging.
- Print the exact previous revision and rollback command.
- Never migrate traffic or execute rollback automatically.

**Commit:** `ops: automate tagged revision smoke verification`

---

## Full automated verification gate

After all tasks:

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python -m py_compile pothole_runtime/*.py pothole_analysis/*.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python scripts/check_clean_release.py

cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest app/tests -v --tb=short
.venv/bin/python -m alembic heads
.venv/bin/python -m alembic upgrade head --sql
.venv/bin/python -m ml.train_bootstrap --output /tmp/roadwatch-bootstrap.joblib
docker build .
docker compose config

cd infra/terraform
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
```

A missing local Docker or Terraform binary is an environment limitation, not a passing result; run those gates in CI before release.

## Manual/physical/external actions intentionally excluded

These remain required for production but are not implementation tasks for Codex to perform autonomously:

- Physically mount, focus, wire, power, cool, or repair the Pi/camera/Hailo/GPS hardware.
- Capture checkerboard images and approve the physical calibration.
- Measure camera height/pose or antenna offset on the vehicle.
- Obtain outdoor NEO-M8N fixes and conduct road trials.
- Manually survey potholes for measurement-accuracy validation.
- Select/approve material and labor prices.
- Supply or rotate real secrets and device credentials.
- Approve Neon backups, production migrations, DNS, IAM, billing, or traffic changes.
- Approve a location fallback provider and its commercial/privacy terms.
- Create the Pi GitHub repository or choose its visibility without user direction.
- Merge pull requests, apply Terraform, deploy production, migrate live traffic, or execute rollback without explicit authorization.
- Declare the bootstrap Random Forest field-validated without reviewed real outcomes.

## Recommended execution order

1. Task 1 release hygiene.
2. Task 2 persistent evidence.
3. Task 3 health/readiness.
4. Task 4 distributed throttling.
5. Task 5 API location provenance.
6. Task 6 Pi location arbitration.
7. Task 7 coordinate correction.
8. Task 8 depth-visible evidence.
9. Task 9 ledger/disk hardening.
10. Task 10 system service packaging.
11. Task 11 cross-repository golden test.
12. Task 12 infrastructure as code.
13. Task 13 CI/CD.
14. Task 14 observability.
15. Task 15 staging smoke and rollback preparation.

## First implementation task

Begin with Task 1, but stop before `git init` because repository ownership/remote visibility requires user direction. The first code change should be the Pi release-hygiene checker and its tests. In parallel only after repository boundaries are clear, Task 2 can begin in the already-versioned API worktree.

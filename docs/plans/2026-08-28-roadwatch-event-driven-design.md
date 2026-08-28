# RoadWatch Event-Driven Dashcam and Repair Recommendation Design

**Date:** 2026-08-28  
**Status:** Approved design  
**Repositories:**

- `/home/axiom/pothole-rpi-hailo8`
- `/home/axiom/roadwatchph-api`

## 1. Purpose

RoadWatch will operate as an unattended Raspberry Pi dashcam system without a live preview or continuous video recording. It will identify potholes while a vehicle is moving, confirm them across nearby frames, measure them using segmentation and depth, associate them with a corrected NEO-M8N GPS position, retain evidence locally, and upload one reliable event per pothole to the RoadWatch API.

The API will preserve the detection independently of downstream recommendation failures. It will use DPWH-derived eligibility rules, a transparently labeled bootstrap Random Forest classifier, deterministic material formulas, and a validated price catalog to produce a preliminary repair recommendation. Actual repair outcomes will be captured so the bootstrap model can eventually be replaced by a historically trained model.

## 2. Goals

- Produce one server record per physical pothole rather than one record per frame.
- Support several potholes visible in the same road scene.
- Attach an auditable segmentation/depth evidence image to every accepted event.
- Report area, equivalent diameter, robust depth, canonical severity, and corrected location.
- Continue detecting while the network is unavailable.
- Make uploads safe to retry without creating duplicate API records.
- Keep detection ingestion independent from repair-recommendation processing.
- Recommend only repair methods allowed by explicit DPWH-derived rules.
- Clearly identify bootstrap-model recommendations as preliminary.
- Calculate costs only from validated, versioned rates.
- Collect validated repair outcomes for future model training.

## 3. Non-goals for V1

- Live camera preview.
- Continuous video recording or upload.
- Repair-duration prediction.
- Claiming that a bootstrap model has learned an optimal Philippine repair method.
- Training a supervised model directly from PDFs or document photographs.
- Using the current synthetic labor-cost regressor as a real cost estimator.
- Automatically classifying asphalt versus concrete without suitable labeled data.
- Inventing unit prices when no validated price catalog is active.

## 4. System boundaries

### 4.1 Raspberry Pi responsibilities

- Capture and process camera frames in memory.
- Run Hailo pothole segmentation.
- Track and confirm potholes across frames.
- Select the best evidence frame for each confirmed track.
- Calculate calibrated area, equivalent diameter, and robust depth.
- Associate the event with a nearby NEO-M8N GPS fix.
- Project the vehicle/antenna position to the estimated pothole position.
- Generate an annotated segmentation/depth evidence image.
- Persist an atomic local event bundle.
- Retry uploads and retain delivered evidence for three days.

### 4.2 API responsibilities

- Authenticate devices and operators.
- Validate and idempotently store detections and evidence.
- Recompute canonical severity.
- Preserve detection records even when recommendation processing fails.
- Manage road-surface review.
- Run rules, Random Forest ranking, material formulas, and optional costing.
- Preserve versioned recommendation history.
- Record actual repair actions, costs, and follow-up outcomes.
- Export only reviewed outcome records as future training data.

## 5. End-to-end event flow

```text
Camera frames
  -> instance segmentation
  -> multi-pothole tracking
  -> three-frame confirmation
  -> best-frame selection
  -> calibrated size and depth
  -> GPS association and coordinate correction
  -> local event bundle
  -> retrying single-event upload
  -> idempotent API ingestion
  -> persisted recommendation job
  -> rules and bootstrap Random Forest
  -> materials and optional cost
  -> operator review and repair outcome
```

Each pothole has a globally unique `client_event_id`. Potholes that occur in the same camera scene share a `scene_id` but remain separate API records.

## 6. Edge detection lifecycle

### 6.1 Track states

```text
candidate -> confirmed -> finalized -> ready for upload
     |                         |
     +-------> rejected <------+
```

- **Candidate:** The pothole is visible in fewer than three qualifying nearby frames.
- **Confirmed:** The instance is consistently associated across at least three frames.
- **Finalized:** The instance leaves the region of interest or is absent for the configured miss window.
- **Rejected:** The instance disappears before confirmation or fails validation.

Association will use instance-mask overlap and spatial consistency. Separate visible instances remain separate tracks. A short-lived spatial/time deduplication cache prevents repeated events when the vehicle is stopped or moving slowly.

### 6.2 Best-frame selection

Candidate evidence frames are scored using:

- Segmentation confidence.
- Mask completeness.
- Distance from frame edges.
- Image sharpness.
- Depth-map quality.
- Measurement validity.

The highest-quality valid frame becomes the event evidence frame. Depth inference may be scheduled less frequently than segmentation, but a finalized event must have a valid depth result associated with its chosen evidence.

### 6.3 Measurement

- Surface area is calculated from the calibrated segmentation mask and reported in `cm2`.
- Equivalent diameter is calculated from the measured area and reported in `cm`.
- Depth is measured relative to an estimated surrounding road plane and reported in `cm`.
- A robust low-point statistic is used instead of a single extreme depth pixel.

Events without an active calibration, valid mask geometry, reliable depth, or physically plausible measurements remain local for review.

### 6.4 Severity

The Pi may include its locally calculated severity for diagnostics, but the API is authoritative:

- `low`: depth below 3 cm.
- `medium`: depth from 3 cm to below 8 cm.
- `high`: depth of 8 cm or more.

For compatibility, the API can continue exposing the current aliases:

- `low` -> `minor`
- `medium` -> `moderate`
- `high` -> `severe`

## 7. GPS and pothole coordinate correction

A dedicated reader continuously consumes NEO-M8N output and maintains a timestamped ring buffer. A fix records the available latitude, longitude, receiver time, fix quality, horizontal accuracy or HDOP, satellite count, ground speed, and movement heading.

The reader records both GPS time and the Pi's monotonic receipt time. Camera frames also use monotonic timestamps, preventing operating-system clock changes from corrupting association.

When an event is finalized, the closest valid fix within approximately two seconds of the evidence frame is selected. The system then:

1. Uses segmentation position and depth to estimate the pothole's camera-relative distance and bearing.
2. Applies camera intrinsics and mounting extrinsics.
3. Applies the camera-to-GPS-antenna offset.
4. Rotates the relative offset using a reliable recent direction of travel.
5. Converts the resulting offset into corrected pothole coordinates.

When current low-speed heading is unreliable, a recent stable movement heading may be used for a limited configured period. If no valid fix or heading is available, the event remains local with `location_quality=insufficient`.

The API stores the corrected result plus its provenance, including fix age, reported accuracy, satellite count, heading, calculated offset distance, and whether correction was applied.

## 8. Evidence and local persistence

### 8.1 Evidence

The required upload is an annotated JPEG showing:

- Source road image.
- Pothole segmentation mask or contour.
- Depth visualization.
- Area, diameter, depth, and severity.

Optional diagnostic artifacts may remain local and are not required in every API upload.

### 8.2 Local event ledger

SQLite is the authoritative local event ledger. Evidence files are written atomically and linked from the ledger. The event states are:

```text
captured -> ready -> uploading -> delivered
                       |
                       +-> review
```

The ledger stores retry count, next retry time, last error, server detection ID, acknowledgement time, checksum, and artifact paths. On restart, stale `uploading` events return to `ready`.

The uploader uses HTTPS, `X-Device-API-Key`, exponential retry with jitter, explicit timeouts, checksum validation, and controlled concurrency. Camera processing must not wait on network requests.

### 8.3 Response classification

- Timeout, `429`, and `5xx`: retry.
- Existing idempotent event: accept the server record and mark delivered.
- Event validation error: move the event to local review.
- Authentication error: pause the uploader and expose a device-level fault.

Delivered evidence is retained locally for three days and then removed. Undelivered and review events are not removed because of age. Under critical disk pressure, expired delivered artifacts are removed first; if space remains critical, new evidence capture pauses and raises an alert rather than silently deleting unsent evidence.

## 9. Ingestion API

The existing single multipart detection endpoint remains the primary device endpoint and gains optional additive fields. Existing clients continue to work.

New event fields include:

- `client_event_id`
- `scene_id`
- Corrected and antenna coordinates.
- GPS quality and correction provenance.
- Road-surface type and source.
- Calibration, segmentation, and depth-model versions.
- Measurement confidence and method.
- Evidence checksum.

The database enforces uniqueness on `(device_id, client_event_id)`.

Ingestion performs:

1. Device authentication.
2. Form and evidence validation.
3. Idempotency lookup.
4. Deterministic evidence storage.
5. Detection and measurement persistence.
6. Pending recommendation-job creation when inputs are ready.
7. Transaction commit.
8. Immediate acknowledgement.

A new event returns `201`. An existing event returns the original server detection with `duplicate=true`. A successful response includes the server detection ID and recommendation status.

The existing base64 batch endpoint may remain for compatibility, but the Pi uses single-event multipart requests so every local event receives an unambiguous acknowledgement.

## 10. Road-surface handling

V1 accepts:

- `asphalt`
- `concrete`
- `unknown`

Surface provenance accepts:

- `configured`
- `operator_review`
- A future `vision_model` source.

A known device or route may provide a configured default. When the surface is unknown, the API stores the detection and sets `recommendation_status=needs_surface_review`. An operator can supply the surface type, which queues recommendation processing. V1 does not guess the surface from imagery.

## 11. Recommendation architecture

### 11.1 Eligibility rules

Explicit, versioned DPWH-derived rules filter the allowable repair methods before model inference. Internal canonical methods are:

- `hot_mix_patching`
- `cold_mix_patching`
- `pavement_reblocking`
- `scaling_repair`

UI/API compatibility aliases may be maintained, but `pavement_reblocking` is preferred over the ambiguous label `blocking`.

The Random Forest cannot select a method excluded by the rules.

### 11.2 Bootstrap Random Forest

The current untracked synthetic generation approach is replaced with a reproducible, versioned bootstrap dataset derived from the approved rule table. Initial classifier features are:

- Road-surface type.
- Area.
- Equivalent diameter.
- Depth.
- Severity.

The model ranks eligible methods. Its artifact records its checksum, feature schema, rule source, training-data provenance, and version. Low-confidence results become `needs_review`.

Bootstrap holdout metrics only show that the classifier reproduces its constructed labels. They must not be presented as real-world optimality or repair-outcome accuracy.

### 11.3 Materials

Material quantities are deterministic and versioned:

```text
quantity = measured geometry * method factor * preparation/waste allowance
```

Each result records the formula version and method assumptions.

### 11.4 Cost

The current synthetic labor-cost regressor is disabled for V1. Cost is calculated only from a validated price catalog:

```text
material_cost = sum(material_quantity * validated_unit_price)
labor_cost = configured_labor_units * validated_labor_rate
total_cost = material_cost + labor_cost
```

The catalog records currency, source, region, effective date, version, and validation status. If any required validated rate is unavailable, the recommendation returns quantities with `cost_status=unavailable` rather than a partial or invented total.

No repair-duration estimate is produced.

## 12. API data model evolution

Schema changes use versioned database migrations.

### 12.1 Detection data

`DetectedPothole` gains event identity, scene grouping, road-surface provenance, GPS/correction provenance, evidence checksum, and separated status fields.

`PotholeInfo` gains measurement confidence, calibration version, depth-model version, measurement method, and edge severity.

Statuses are separated into:

- `ingestion_status`
- `measurement_status`
- `recommendation_status`
- `repair_status`

### 12.2 Recommendation history

Repair recommendations become versioned records instead of a silently overwritten one-to-one result. A recommendation stores:

- Method and confidence.
- Alternative scores.
- Rule explanations.
- Rule, model, formula, and price-catalog versions.
- Training-data provenance.
- Nullable labor, material, and total costs.
- Status and failure reason.

Material identities remain separate from versioned catalog prices. Repair-material rows link calculated quantities and optional subtotals to a recommendation version.

### 12.3 Repair outcomes

A repair outcome stores the actual method, material quantities, actual labor and material costs, completion status, follow-up condition, rework requirement, and validation status. Actual completion timestamps may be recorded operationally, but are not used to predict duration.

Only reviewed, validated outcomes are eligible for future training export.

## 13. Recommendation jobs

Detection ingestion does not run recommendation inference in the request transaction. A database-backed job table records detection ID, state, attempt count, retry time, lease time, and last error.

The worker:

1. Leases a pending job.
2. Verifies measurement and surface readiness.
3. Applies eligibility rules.
4. Runs the classifier.
5. Calculates materials.
6. Calculates cost only with a validated catalog.
7. Stores a new recommendation version and materials in one transaction.
8. Updates recommendation status.

Transient failures retry. Invalid inputs move to review. A recommendation failure never deletes or rolls back an accepted detection.

The worker can initially run as a separate process against the same database, avoiding a Redis dependency. The job design remains compatible with a future external queue.

## 14. Endpoint evolution

Existing endpoint behavior is preserved where practical:

- Single detection multipart submission.
- Detection retrieval and update.
- Current prediction retrieval.
- Manual prediction rerun.

New or expanded operations provide:

- Idempotent ingestion acknowledgement.
- Recommendation history.
- Surface and measurement review.
- Recommendation retry/job status.
- Repair outcomes and follow-ups.
- Price-catalog management.

The existing prediction endpoints can expose the latest active recommendation as a compatibility view while newer endpoints expose full history and provenance.

## 15. Security and auditability

- Device API keys remain hashed and support rotation/revocation.
- Device credentials can ingest and inspect their own events only.
- Operator/admin authorization protects review, catalog, outcome, and device-management operations.
- Secrets are loaded from restricted environment configuration and are never committed.
- HTTPS is required outside local development.
- Upload content type, size, checksum, and per-device rate limits are enforced.
- Internal exception strings are logged but not returned directly to clients.
- Model artifacts are checksum-validated before loading.
- Operator corrections record actor, timestamp, reason, old value, and new value.
- Corrections produce a new recommendation instead of mutating recommendation history.

V1 may use a separate operator/admin API key while preserving a path to role-based authentication.

## 16. Monitoring and service operation

Structured logs and health status include:

- Camera and Hailo state.
- GPS fix age and quality.
- Queue depth and disk pressure.
- Upload attempts and acknowledgements.
- API ingestion latency and duplicate counts.
- Recommendation queue depth, retry count, and failures.
- Active calibration, model, rule, formula, and price versions.

Logs must not include API secrets or image contents.

Pi processes run under `systemd` with restart policies. Device-specific configuration and secrets remain outside source code. The API runs ingestion and recommendation workers as separately observable processes.

## 17. Testing strategy

### 17.1 Edge tests

- Three-frame confirmation and rejection.
- Multiple simultaneous tracks.
- Best-frame selection.
- Spatial/time deduplication.
- Mask area and equivalent diameter.
- Robust road-plane depth.
- GPS ring-buffer association.
- Coordinate projection and heading quality.
- Atomic event persistence and reboot recovery.
- Retry classification and delivered-evidence cleanup.
- Critical disk-pressure behavior.

Recorded camera frames and GPS streams provide deterministic replay tests.

### 17.2 API tests

- Forward and rollback database migrations.
- Legacy and expanded request compatibility.
- Idempotent first and duplicate uploads.
- Evidence validation and checksum failures.
- Unknown-surface review.
- Recommendation worker leases, retries, and recovery.
- Eligibility filtering before classification.
- Deterministic model loading and provenance.
- Versioned recommendation history.
- Missing and validated price-catalog behavior.
- Operator authorization and audit logging.
- Repair-outcome validation and training eligibility.

A shared golden event fixture is used by the Pi uploader tests and API integration tests.

## 18. Calibration and rollout

Field reporting requires an active calibration version. Calibration covers camera intrinsics, mounting height/pitch/yaw, GPS-antenna offset, and measured reference targets. Area, diameter, depth, distance, and corrected coordinates are compared with surveyed values. Acceptance thresholds are set from controlled trials before calibration is marked active.

Rollout stages are:

1. Bench tests.
2. Recorded-data replay.
3. Parked and controlled-road tests.
4. Staging API uploads.
5. Supervised field pilot.
6. Production operation.

The field pilot must exercise multiple potholes, weak GPS, stopped traffic, mixed surfaces, network loss, API failure, reboot recovery, and storage pressure.

Production readiness requires:

- No duplicate detection records during retry tests.
- Recovery of every unsent valid event after restart.
- Invalid GPS or measurements never submitted as valid.
- Unknown surface never forced into a repair method.
- Accepted detections retained when recommendation processing fails.
- No fabricated cost when validated rates are missing.

## 19. Data limitations and future transition

The supplied documents are appropriate for rule extraction, engineering references, defect observations, and schema development. They do not consistently connect a measured pothole to method, material quantities, labor, actual cost, and long-term outcome. They therefore do not support a defensible historical-outcome Random Forest today.

The production feedback loop is designed to close this gap. After enough reviewed completed cases exist, a replacement model may be trained using actual inputs, actions, costs, and outcomes. Model promotion must compare the candidate with the bootstrap baseline and preserve versioned provenance and rollback capability.

## 20. Remaining prerequisites, not unresolved architecture

The architecture is approved. The following inputs are still required before their related production features can be enabled:

- A validated regional material and labor price catalog for cost output.
- Field-derived measurement and location acceptance thresholds.
- Device-specific camera/GPS mounting calibration.
- Production operator credential management.

Their absence does not block detection ingestion. It causes the related result to remain unavailable or require review, as specified above.

# RoadWatch Codex Handoff

**Checkpoint date:** 2026-08-28 (Asia/Manila)  
**Reason for checkpoint:** approaching the current Codex session time limit  
**Implementation status:** API Tasks 1-4 complete and approved; API Task 5 is implemented but has one final, test-first file-handling fix in progress; API Tasks 6-10 and all Raspberry Pi implementation tasks remain.

## 1. Original goal

Build RoadWatch as an unattended, headless dashcam system mounted in a car. It must not provide a live preview or continuously upload video. Instead, it must:

1. Run Raspberry Pi + Hailo pothole segmentation continuously in memory.
2. Confirm a pothole across nearby frames so a transient false positive does not become an event.
3. Support multiple potholes in the same road scene as independent events.
4. Select the best frame for each confirmed pothole and save an annotated JPEG containing the road image, segmentation mask/contour, depth visualization, measurements, and severity.
5. Measure area, equivalent diameter, robust depth, maximum depth, and confidence using calibrated segmentation and depth.
6. Attach a capture-time-matched location from a NEO-M8N GPS module, including GPS-quality provenance and a corrected pothole coordinate based on heading and camera/antenna geometry.
7. Store each event durably on the Pi, continue detecting while offline, retry uploads safely, and retain delivered evidence locally for three days.
8. Send each event to `roadwatchph-api` through authenticated, idempotent multipart ingestion.
9. Preserve detections even if repair recommendation processing fails.
10. Recommend a repair method from the canonical set:
    - `hot_mix_patching`
    - `cold_mix_patching`
    - `pavement_reblocking` (canonical replacement for ambiguous “blocking”)
    - `scaling_repair`
11. Apply explicit, versioned DPWH-derived eligibility rules before a Random Forest ranks the eligible methods.
12. Estimate deterministic material quantities. Only calculate material/labor costs when a complete, active, validated regional price catalog exists.
13. Do **not** estimate repair duration, because the supplied data does not support it.
14. Capture validated actual repair outcomes later so the bootstrap model can eventually be replaced with a model trained on real Philippine repair history.

The supplied PDFs and photos are useful for domain/rule/formula provenance but are not a row-level supervised training dataset. The approved V1 approach is therefore a transparently labeled rules-derived bootstrap classifier, not a claim that the model learned the optimal method from historical Philippine outcomes.

## 2. Repository and worktree layout

### Raspberry Pi repository/directory

- Working directory: `/home/axiom/pothole-rpi-hailo8`
- This directory is **not currently a Git repository** (`git rev-parse` returns “not a git repository”).
- It contains the existing Pi/Hailo runtime, the supplied datasets, the approved design, and the Pi implementation plan.
- No Pi implementation tasks have been started yet.
- Source-control ownership must be resolved before Pi Task 1: attach/clone the canonical Git repository or explicitly authorize `git init`.

Important documents:

- `docs/plans/2026-08-28-roadwatch-event-driven-design.md`
- `docs/superpowers/plans/2026-08-28-roadwatch-edge-event-pipeline.md`
- This handoff: `CODEX_HANDOFF.md`

Supplied source material:

- `DATA (PDF)/`
- `DATA (PHOTOS)/`

### API original checkout

- Original checkout: `/home/axiom/roadwatchph-api`
- Branch: `feature/random-forest-integration`
- HEAD: `be2cdfbea040f1b78ec6fda836b976a23c6303be`
- Repo-local Git identity is configured correctly:
  - `user.name=JuliusBundalian`
  - `user.email=julius.jervin@gmail.com`
- This checkout has pre-existing checkpoint state that must not be accidentally mixed into API feature commits:
  - staged `.gitignore` change adding `.worktrees/`
  - untracked `docs/superpowers/plans/2026-08-28-roadwatch-api-integration.md`
- Preserve these changes unless intentionally deciding how to commit them.

### API implementation worktree

- Active isolated worktree: `/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree`
- Branch: `feature/roadwatch-event-pipeline`
- Current committed HEAD: `c8b9b6daced05f1e6e2f74f5092960ebed59ca75`
- Current HEAD message: `fix: validate and atomically publish repair artifacts`
- Python environment: `.venv`
- Important environment quirk: the `.venv/bin/alembic` wrapper has an old/broken shebang after the worktree was moved. Use `.venv/bin/python -m alembic` instead.
- FastAPI `TestClient` commonly stalls inside the filesystem sandbox. Full controller runs succeed when executed outside the sandbox/with approval.
- Git commits in this worktree may require escalation because its shared Git metadata belongs to `/home/axiom/roadwatchph-api/.git`, outside the writable workspace root.

Current uncommitted state in this worktree:

```text
 M app/tests/test_bootstrap_model.py
```

This is intentional RED-state work for the final Task 5 quality findings. Do not discard it.

The generated artifact exists locally but is ignored and must remain uncommitted:

```text
ml/models/repair_method_bootstrap_v1.joblib
```

At the checkpoint it has mode `0600`; the pending fix must publish it as `0644`.

## 3. Approved plans

API implementation plan:

`/home/axiom/roadwatchph-api/docs/superpowers/plans/2026-08-28-roadwatch-api-integration.md`

Pi implementation plan:

`/home/axiom/pothole-rpi-hailo8/docs/superpowers/plans/2026-08-28-roadwatch-edge-event-pipeline.md`

The plans were being executed task-by-task with strict TDD and a review gate after every task:

1. Fresh implementer subagent.
2. Specification reviewer.
3. Code-quality reviewer.
4. Fix all findings and re-review before advancing.

Continue that process. Do not start a later task while an earlier task has an open review finding.

## 4. Completed API work

### Task 1 — canonical domain vocabulary and numeric validation

Commits:

- `3cc3b3a refactor: define canonical repair domain vocabulary`
- `9046b29 test: lock canonical repair wire values`
- `38c1cca fix: reject non-finite detection measurements`

Implemented:

- Canonical enums in `app/domain.py`:
  - `RoadSurface`: asphalt, concrete, unknown
  - `SurfaceSource`
  - `SeverityLevel`: low, medium, high
  - `RepairMethod`: hot mix, cold mix, pavement reblocking, scaling
- Canonical severity thresholds:
  - low: depth `< 3.0 cm`
  - medium: `3.0 <= depth < 8.0 cm`
  - high: depth `>= 8.0 cm`
- Legacy severity mapping remains for compatibility.
- Multipart detection ingestion rejects NaN and infinity before any evidence upload.

### Task 2 — event/job schema and migration

Commits:

- `d6401fe feat: add idempotent detection event schema`
- `c546551 fix: harden event job and response schema`

Implemented:

- `migrations/versions/003_detection_events.py`
- Device/client event IDs and database uniqueness.
- GPS, location correction, surface, evidence, measurement, provenance, and lifecycle fields.
- `RecommendationJob` model and due-job index.
- Timezone-aware job timestamps/defaults.
- Strict lifecycle response schema.
- `duplicate` is required on the ingestion-specific response, not stored as domain state.

### Task 3 — retry-safe asynchronous event ingestion

Commits:

- `e140ca6 feat: ingest retry-safe device events asynchronously`
- `87d6f36 fix: preserve legacy detection image formats`
- `ccebcd9 fix: harden retry-safe detection ingestion`
- `13a6aea fix: fence and recover detection ingestion claims`
- `b362fd0 fix: preserve ingestion IDs across session boundaries`
- `1cfaf04 fix: isolate ingestion claim transaction lifecycle`

Implemented:

- New event normalization/ingestion service in `app/services/ingestion.py`.
- New event response behavior:
  - first accepted event: HTTP `201`, `duplicate=false`
  - exact replay: HTTP `200`, returns original record, `duplicate=true`
- Idempotency is scoped by `(device_id, client_event_id)`.
- DB-backed claim election ensures only one concurrent request uploads evidence.
- Claim UUID/token, UTC claim timestamp, lease, stale-claim takeover, and async waiting.
- Token-fenced finalization and compensation prevent a losing request from deleting winner evidence.
- Ambiguous commit resolution; successful commit and refresh are separated.
- Captures immutable scalar IDs across SQLAlchemy transaction/session boundaries.
- PostgreSQL Engine paths use independent sessions where required; SQLite/direct-connection tests avoid competing sessions on the same underlying connection.
- Soft-deleted accepted events remain idempotent originals rather than being re-created.
- Evidence checksum validation and deterministic full-event JPEG paths.
- Full dashcam events are JPEG-only and validate JPEG magic; legacy API clients retain JPEG/PNG/WebP support.
- Evidence reads are bounded to `MAX_IMAGE_SIZE + 1`.
- Pure ASGI multipart body limiter checks both `Content-Length` and authoritative streamed bytes; dishonest/missing lengths are handled.
- Evidence upload/DB failure compensation and generic public upload errors.
- Full event timestamp normalized to UTC and persisted with timezone semantics.
- Migration renamed/combined as `migrations/versions/003a_detection_timestamp_utc.py`, preserving revision `004` for recommendation history.
- Planned contract values accepted, including `gps_quality=valid` and `measurement_method=road-plane-p95-v1`.
- Missing/unknown surface becomes `needs_surface_review` and does not create a recommendation job.
- Known asphalt/concrete surface creates a pending job.
- No model inference, report generation, or repair recommendation runs inline during ingestion.

Task 3 passed both specification and final quality review. The final relevant full suite was `120 passed`.

Deployment note still applicable: configure a reverse-proxy request-body limit as defense in depth, even though the app now enforces a streamed limit.

### Task 4 — versioned DPWH repair eligibility rules

Commit:

- `8cd8d1a feat: add versioned DPWH repair eligibility rules`

Implemented:

- `ml/repair_rules.yaml` with ruleset `dpwh-bootstrap-rules-v1`.
- Complete asphalt/concrete × low/medium/high matrix.
- Deterministic eligible and preferred method ordering.
- Frozen `RuleDecision(version, eligible, preferred, explanations)`.
- Complete load-time validation for missing/unexpected combinations, enum values, duplicates, preferred-membership, and explanations.
- File-relative configuration loading independent of current working directory.
- Unknown surface raises `NeedsSurfaceReview("road surface must be reviewed")`.
- The `.yaml` uses JSON syntax, which is a valid YAML 1.2 subset and avoids a new parser dependency.

Task 4 passed specification review, code-quality review, 14 focused tests, and a 134-test regression suite.

### Task 5 — reproducible classifier-only bootstrap model (almost complete)

Committed implementation:

- `81bed1c feat: train reproducible bootstrap repair classifier`
- `c8b9b6d fix: validate and atomically publish repair artifacts`

Implemented and already approved at the specification level:

- Deterministic 160-row Cartesian training set covering:
  - surfaces: asphalt, concrete
  - depths: 1.5, 4.0, 6.5, 9.0, 12.0 cm
  - areas: 100, 500, 1500, 3500 cm²
  - diameters: 12, 30, 55, 80 cm
- Labels come from the Task 4 preferred eligibility rule.
- Exact model pipeline:
  - one-hot encode `road_surface`
  - passthrough remaining numeric/internal ordinal fields
  - `RandomForestClassifier(n_estimators=200, random_state=42, min_samples_leaf=2, n_jobs=1)`
- Public `rank_methods()` accepts canonical string severity and returns class probabilities.
- Golden source-row fingerprint:
  - `70a4f81cce4eb37ac7bd00aec6586b4c2697b9bf3481083057e6fd364a66d254`
- Artifact metadata contains:
  - model version `repair-method-bootstrap-v1`
  - rules version `dpwh-bootstrap-rules-v1`
  - training source `dpwh_rules_bootstrap`
  - ordered feature names
  - row count
  - source-row hash
  - exact scikit-learn, pandas, NumPy, and joblib versions
- Loader validates the actual fitted transformer topology, encoder categories, remainder routing, output feature names/count, classifier feature count, classes, parameters, probabilities, and metadata.
- Invalid/missing model inference raises exactly:
  - `RuntimeError("validated repair model is unavailable")`
- Artifact generation uses a same-directory temporary file, reloads and validates it, fsyncs, and atomically replaces the target; a failed generation preserves the previous artifact.
- Unsafe symlink, non-regular, and group/world-writable model paths are rejected before `joblib.load`.
- Joblib/pickle trust boundary is documented in `PRODUCTION.md`: model artifacts must be deployment-controlled, never user uploads/request-selected paths.
- Generated `.joblib` files are ignored and uncommitted.
- The new dataset/artifact contains no labor, material cost, total cost, or duration target/regressor.

Important compatibility note:

- The legacy `PotholeMLService.predict()` still contains its old fallback cost formula for existing legacy callers.
- Task 6 must replace new workflow callers with immutable recommendations and `rank_methods()`.
- Task 7 must be the sole source of validated costs.
- The fallback must not remain reachable from the final V1 recommendation workflow.

## 5. Current implementation state / exact stopping point

The Task 5 code-quality reviewer approved all semantic model validation, version provenance, golden hash, atomic replacement, cleanup, and joblib trust-boundary work, then found two final deployment file-handling issues:

1. `app/services/ml_model.py` opens the artifact before checking that it is a regular file. Without `O_NONBLOCK`, opening a FIFO can block indefinitely. It also currently uses `getattr(os, "O_NOFOLLOW", 0)`, which follows symlinks on platforms without `O_NOFOLLOW` instead of failing closed.
2. `ml/train_bootstrap.py` publishes the `mkstemp()` mode unchanged (`0600`). If a model is generated as root during image build and the API runs as a different non-root UID, the service cannot read it. The final published artifact must have explicit mode `0644` (readable, but not group/world writable).

The previous implementer was interrupted at a deliberate RED checkpoint. Only tests were added; production code was not yet changed.

Uncommitted tests in `app/tests/test_bootstrap_model.py`:

- `test_published_artifact_has_explicit_safe_mode_and_loads`
- `test_service_rejects_fifo_promptly_before_deserialization`
- `test_service_fails_closed_when_nofollow_is_unavailable`

Latest focused run:

```text
3 failed, 24 passed
```

Expected failures:

- artifact mode is `0600` instead of `0644`
- artifact open flags omit `O_NONBLOCK`
- loader calls `joblib.load` when `O_NOFOLLOW` is unavailable instead of failing closed

No other uncommitted API files exist at the checkpoint.

## 6. Files modified or created so far

Relative to API base commit `be2cdfb`, the feature branch changes these committed files:

```text
PRODUCTION.md
app/api/endpoints/detections.py
app/domain.py
app/main.py
app/middleware/__init__.py
app/middleware/body_limit.py
app/models.py
app/schemas.py
app/services/ingestion.py
app/services/ml_model.py
app/services/repair_rules.py
app/services/s3.py
app/tests/test_api.py
app/tests/test_body_limit.py
app/tests/test_bootstrap_model.py
app/tests/test_domain.py
app/tests/test_event_models.py
app/tests/test_ingestion_events.py
app/tests/test_ml_model.py
app/tests/test_repair_rules.py
app/tests/test_soft_delete.py
migrations/versions/003_detection_events.py
migrations/versions/003a_detection_timestamp_utc.py
ml/repair_rules.yaml
ml/train_bootstrap.py
```

Current uncommitted modification:

```text
app/tests/test_bootstrap_model.py
```

Planning/documentation created outside the feature worktree:

```text
/home/axiom/pothole-rpi-hailo8/docs/plans/2026-08-28-roadwatch-event-driven-design.md
/home/axiom/pothole-rpi-hailo8/docs/superpowers/plans/2026-08-28-roadwatch-edge-event-pipeline.md
/home/axiom/roadwatchph-api/docs/superpowers/plans/2026-08-28-roadwatch-api-integration.md
```

## 7. Important architectural decisions

### Event capture and multiple potholes

- No live preview and no continuous recording/upload in V1.
- Confirm a track in at least three frames before finalization.
- Multiple potholes in one frame/scene are tracked independently.
- They share a `scene_id` but receive distinct event IDs and server records.
- Each confirmed track selects its own best evidence frame.

### Measurements and severity

- Segmentation provides footprint/area and equivalent diameter.
- Depth uses a robust road-plane method and records provenance/version.
- API recomputes canonical severity; edge severity is diagnostic.
- Thresholds are low `<3 cm`, medium `3-<8 cm`, high `>=8 cm`.

### GPS

- NEO-M8N fixes are buffered and selected by capture time, not upload time.
- Corrected pothole coordinates retain antenna coordinates, heading, fix age, accuracy, satellites, HDOP, offset, and correction flag.
- If location/heading quality is insufficient, the event remains local rather than uploading a misleading coordinate.

### Reliability

- Pi SQLite outbox is authoritative for local delivery state.
- Camera processing must never wait on the network.
- Uploads are idempotent and safe to retry.
- Delivered evidence is retained three days; undelivered/review events are not age-deleted.
- API detection persistence is independent of recommendation generation.
- API recommendation processing is a durable worker/job concern, never ingestion-inline work.

### Surface and recommendations

- V1 surface is configured or operator-reviewed: asphalt, concrete, unknown.
- Unknown never gets guessed from imagery; it goes to review.
- Versioned DPWH rules filter eligible methods before ML ranking.
- Bootstrap Random Forest is explicitly preliminary/rules-derived.
- Confidence below 0.60 will require review in Task 6.

### Materials, cost, and duration

- Material quantities are deterministic, versioned formulas (Task 7).
- Costs remain null/unavailable unless every material and labor rate comes from an active validated catalog.
- Never read legacy demo `Material.unit_cost` in the new cost engine.
- No duration prediction in V1.
- Do not invent missing prices, labor costs, repair outcomes, or training labels.

### Model artifact security and deployment

- Joblib is pickle-based and unsafe for untrusted inputs.
- Only a deployment-controlled model path may be loaded.
- Model path must never come from an API request or upload.
- Pre-load path checks reduce path risks; post-load model validation is compatibility validation, not a sandbox for malicious pickle.
- Exact library versions are part of the artifact contract.

## 8. Tests already run

Notable successful gates, in chronological order:

- Task 1 focused/regression gates: passed (52 tests at that checkpoint).
- Task 2 full suite: `69 passed`.
- Task 3 before final hardening: `100 passed`, later `108 passed`.
- Task 3 final full suite: `120 passed, 130 warnings in 78.43s`.
- Task 4 focused: `14 passed`.
- Task 4 regression: `134 passed`.
- Task 5 initial focused: `16 passed`.
- Task 5 initial full regression: `149 passed`.
- Task 5 artifact-hardening focused: `24 passed`.
- Task 5 artifact-hardening/domain focused: `49 passed`.
- Last fully green committed-code suite at `c8b9b6d`: `158 passed in 93.65s`.
- Task 3 Alembic offline PostgreSQL upgrade and downgrade SQL passed; migration head was verified as `003a`.
- Task 5 CLI generated the same artifact metadata from repository root and `/tmp`:
  - 160 rows
  - source SHA-256 `70a4f81cce4eb37ac7bd00aec6586b4c2697b9bf3481083057e6fd364a66d254`

Current deliberate RED gate after adding the three final file-handling tests:

```text
.venv/bin/python -m pytest app/tests/test_bootstrap_model.py -q
3 failed, 24 passed
```

There are many existing deprecation warnings (FastAPI/Starlette, Pydantic v2 migration, `datetime.utcnow`, and joblib/NumPy). They are not current feature blockers but should be tracked as technical debt.

## 9. Bugs/issues still unresolved

### Immediate blocking issues (finish before Task 6)

1. Add non-blocking, fail-closed trusted artifact opening:
   - `app/services/ml_model.py`, currently around line 68.
   - Require `os.O_NOFOLLOW`; if missing, fail with the stable unavailable path before deserialization.
   - Open with `os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | optional O_CLOEXEC`.
   - Keep `fstat()` regular-file and mode checks.
   - The FIFO test must finish promptly and `joblib.load` must not be called.
2. Publish generated model mode `0644`:
   - `ml/train_bootstrap.py`, around `tempfile.mkstemp()` near line 225.
   - Use `os.fchmod(descriptor, 0o644)` before closing the descriptor (or an equivalently race-safe explicit mode operation before replacement).
   - Preserve atomic replace, fsync, validation, and cleanup semantics.
3. Run the focused suite, full suite, and final Task 5 quality re-review.
4. Commit the production changes together with the existing RED tests.

### Later workflow issues/constraints

- Task 6 must prevent the legacy fallback cost formula from being used by the new recommendation flow.
- Reverse proxy should enforce a multipart/request-body cap as defense in depth.
- The generated model binary is intentionally ignored and must be rebuilt in deployment (Task 10 Dockerfile work).
- Pi source control is unresolved; no Pi tasks should be committed until the canonical repo is attached or `git init` is explicitly authorized.
- No production GPS module, production API, or real credentials should be touched during unit tests.

## 10. Exact next task

**Finish API Task 5’s last two code-quality findings, get final quality approval, and commit.**

Do not begin Task 6 until:

- all 27 bootstrap tests pass,
- the full API suite passes,
- `git diff --check` passes,
- the quality reviewer returns `APPROVED`, and
- the worktree is clean.

Suggested commit message:

```text
fix: harden repair artifact file handling
```

After approval, begin API Task 6: **Immutable recommendation history and durable worker**. Task 6 creates migration `004_recommendation_history.py`, immutable recommendation/material history, the durable worker, retry/backoff behavior, recommendation endpoints, and legacy prediction mapping.

## 11. Exact commands to run next

### A. Resume and confirm the checkpoint

```bash
cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
git status --short
git log -1 --oneline
git diff -- app/tests/test_bootstrap_model.py
.venv/bin/python -m pytest app/tests/test_bootstrap_model.py -q
```

Expected before implementation:

```text
HEAD c8b9b6d
only app/tests/test_bootstrap_model.py modified
3 failed, 24 passed
```

### B. Implement the two production fixes

Edit only the necessary production/test files:

```text
app/services/ml_model.py
ml/train_bootstrap.py
app/tests/test_bootstrap_model.py  # already contains the RED tests
```

Required behavior:

```python
# ml_model.py conceptually
nofollow = getattr(os, "O_NOFOLLOW", None)
if nofollow is None:
    raise OSError("O_NOFOLLOW is required for trusted model loading")
flags = os.O_RDONLY | os.O_NONBLOCK | nofollow | getattr(os, "O_CLOEXEC", 0)
```

```python
# train_bootstrap.py conceptually, immediately after mkstemp
os.fchmod(descriptor, 0o644)
```

Preserve existing descriptor cleanup and exception safety.

### C. Verify Task 5

```bash
.venv/bin/python -m pytest app/tests/test_bootstrap_model.py -q
.venv/bin/python -m pytest app/tests/test_bootstrap_model.py app/tests/test_ml_model.py app/tests/test_repair_rules.py app/tests/test_domain.py -q
.venv/bin/python -m ml.train_bootstrap --output ml/models/repair_method_bootstrap_v1.joblib
stat -c '%a %s %n' ml/models/repair_method_bootstrap_v1.joblib
git check-ignore -v ml/models/repair_method_bootstrap_v1.joblib
git diff --check
```

Expected:

- bootstrap suite: 27 passed
- artifact mode: `644`
- artifact remains ignored
- no whitespace errors

Then run the full suite. It may require running outside the sandbox/approval because `TestClient` stalls inside the sandbox:

```bash
.venv/bin/python -m pytest -q
```

Expected: all tests pass (at least 158 previous tests plus the 3 new tests; exact collection count may be 161 depending on parametrization/collection).

### D. Commit after final quality approval

```bash
git status --short
git diff --check
git add app/services/ml_model.py ml/train_bootstrap.py app/tests/test_bootstrap_model.py
git commit -m "fix: harden repair artifact file handling"
git status --short
```

If Git reports that it cannot write the shared worktree metadata, rerun the `git add`/`git commit` operation with the environment’s required escalation/approval. Do not move or recreate the worktree.

### E. Start API Task 6 only after Task 5 approval

Read the exact Task 6 section first:

```bash
sed -n '/## Task 6/,/## Task 7/p' /home/axiom/roadwatchph-api/docs/superpowers/plans/2026-08-28-roadwatch-api-integration.md
```

Initial TDD command after writing Task 6 tests:

```bash
.venv/bin/python -m pytest app/tests/test_recommendation_worker.py -v
```

Use migration revision `004_recommendation_history` with down-revision `003a_detection_timestamp_utc` (verify exact Alembic revision identifier in the migration file before writing it).

Migration commands must use:

```bash
.venv/bin/python -m alembic heads
.venv/bin/python -m alembic upgrade head --sql
```

Do not use `.venv/bin/alembic` because its shebang may still point to the worktree’s previous location.

## 12. Remaining implementation roadmap

### API

1. Finish Task 5 file handling and quality approval.
2. Task 6: immutable recommendation history and durable worker.
3. Task 7: deterministic material quantities and validated cost catalogs.
4. Task 8: operator authentication, surface review, catalog mutation, and audit events.
5. Task 9: validated repair outcomes and training eligibility.
6. Task 10: final API contract, Docker worker/model build, deployment docs, and golden end-to-end verification.

### Raspberry Pi (all pending)

1. Test scaffold and headless configuration.
2. Canonical event model and severity.
3. Multi-pothole temporal tracking.
4. Best-frame evidence and annotation.
5. NEO-M8N reader and capture-time fix selection.
6. Per-pothole coordinate correction.
7. Atomic SQLite event outbox and three-day retention.
8. Idempotent multipart uploader.
9. Non-blocking event-pipeline integration.
10. Health reporting and systemd boot service.
11. Golden contract, calibration, and field acceptance.

Before Pi Task 1, resolve its missing Git repository as described above.

## 13. Do-not-forget constraints

- No live preview in the deployed dashcam workflow.
- Multiple potholes in one scene must work independently.
- No per-frame API events; one confirmed track becomes one event.
- No network calls in the camera/inference loop.
- No recommendation processing inline in ingestion.
- No automatic surface guessing in V1.
- No repair-duration estimate.
- No invented cost data.
- No generated model binary in Git.
- Never load an untrusted joblib artifact.
- Preserve legacy JPEG/PNG/WebP API compatibility while keeping full dashcam events JPEG-only.
- Preserve original-checkout staged/untracked work.
- Do not initialize Git in the Pi directory without explicit authorization.

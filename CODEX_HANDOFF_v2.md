# Codex Handoff v2 — RoadWatch pothole dashcam and repair workflow

Date: 2026-08-28 (Asia/Manila)

## Original goal

Build a headless Raspberry Pi/Hailo dashcam for a car with no live preview. On each pothole detection, capture an image showing segmentation and depth, read location from a u-blox NEO-M8N GPS, derive pothole size and Low/Medium/High severity from depth, and send the event to RoadWatch APIs. Use the Philippine repair-report PDFs/images in `DATA (PDF)/` and `DATA (PHOTOS)/` for a deterministic bootstrap random-forest recommendation of repair method, materials, and material/labor cost. Do not estimate repair duration because the supplied data does not support it.

## Repositories and working state

- Pi project: `/home/axiom/pothole-rpi-hailo8` (not currently a Git repository).
- API source checkout: `/home/axiom/roadwatchph-api`, branch `feature/random-forest-integration`.
- API worktree: `/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree`, branch `feature/roadwatch-event-pipeline`.
- API HEAD at stop: `e143e49 fix: refresh locked catalog activation state`.
- API local identity: `JuliusBundalian <julius.jervin@gmail.com>`.
- Preserve original checkout user changes: staged `.gitignore` addition for `.worktrees/` and untracked `docs/`.
- Worktree has `.venv`; use `.venv/bin/python -m alembic` (wrapper has stale shebang).

## Completed API work

1. Domain contract/finite validation: `3cc3b3a`, `9046b29`, `38c1cca`. Canonical enums in `app/domain.py`; severity Low <3 cm, Medium 3–<8 cm, High >=8 cm; reject NaN/Infinity.
2. Events/jobs: `d6401fe`, `c546551`. Event schema, provenance, idempotency, migration 003, job model, response schemas.
3. Idempotent multipart ingestion: `e140ca6`, `87d6f36`, `ccebcd9`, `13a6aea`, `b362fd0`, `1cfaf04`. First event 201; replay 200 `duplicate=true`; full and legacy image formats; bounded reads; UTC; no inline recommendations.
4. Repair rules: `8cd8d1a`. Versioned JSON-compatible YAML 1.2 matrix for asphalt/concrete × Low/Medium/High; immutable validated decisions; unknown surfaces fail closed.
5. Bootstrap RF: `81bed1c`, `c8b9b6d`, `c0bb1ef`. Deterministic 160 rows, fixed parameters/versions, fitted-pipeline checks, trusted joblib boundary, atomic artifact, mode 0644, fail-closed file flags. Golden SHA256: `70a4f81cce4eb37ac7bd00aec6586b4c2697b9bf3481083057e6fd364a66d254`.
6. Recommendations/worker: `4cce396`, `8f533e5`, `4cfa578`. Leases/claims, retries/backoff, fencing, immutable history, rule-filtered RF output, confidence <0.60 => `needs_review`, history/retry APIs, no legacy cost fallback.
7. Materials/cost/catalogs: `2a6a100`, `a6b44c0`, `61ef5b3`, `ccc7d74`. Decimal formulas/versioning, scoped catalogs, active uniqueness, Numeric columns, safe zero-preserving downgrade, shared measurement bounds (area 10,000,000 cm²; diameter 2,000 cm; depth 500 cm), max money `999999999999.99`; no duration invention.
8. Operator/audit/catalog workflow: `dd5a3f4`, `d30aadd`, `e143e49`. Fixed-digest operator key/stable 401, protected mutations, review endpoint, immutable audits, catalog CRUD/rates/activation, published immutability, deterministic pagination, scope locks and stale activation refresh.

## Current implementation state

Task9 (“capture validated repair outcomes”) was started and intentionally stopped. Worktree status:

```
 M app/models.py
?? app/tests/test_outcomes.py
```

No Task9 commit exists. The model draft adds a `RepairOutcome` relationship/model with unique detection linkage, actual method/materials, nullable Decimal material/labor/total costs, completion/follow-up/rework fields, validation/training flags, validator/time fields, UTC timestamps, and soft delete. The untracked test suite is the contract for create/get/list/validate/edit behavior: exact Decimal total (1260.35 example), reject client totals and nonfinite/negative values, operator auth, duplicate/missing/deleted handling, bounded pagination, idempotent validation with one audit, bounded reasons, edit auditing/reset, and no-effect 409.

Focused Task9 pytest stalled in the sandbox and was interrupted (exit 130); it is not a pass/fail result. Do not treat Task9 as implemented.

## Files changed across the API

Production: `PRODUCTION.md`, `.env.example`, `app/domain.py`, `app/models.py`, `app/schemas.py`, `app/main.py`, `app/middleware/body_limit.py`, endpoint modules for detections/predictions/recommendations/catalogs/devices, services for auth/ingestion/materials_engine/ml_model/repair_rules/recommendation_jobs/report_gen/report_manager/prediction_engine/s3, `ml/repair_rules.yaml`, `ml/train_bootstrap.py`, and migrations 003, 003a, 004, 005, 006. Tests include domain/event/ingestion/ML/worker/rules/soft-delete/operator suites and untracked `app/tests/test_outcomes.py`. Pi runtime code was not implemented in this stop point.

## Architectural decisions

- Headless/event-driven capture; multiple potholes in one frame become separate events with independent geometry/depth/severity/GPS/idempotency.
- Fast idempotent ingestion; recommendations run asynchronously.
- Rules are the safety gate; RF only recommends allowed methods/materials.
- Recommendation and cost outputs are immutable snapshots tied to catalog/rules/model versions.
- Operator actions are authenticated/audited; published catalogs are immutable.
- Only explicitly validated repair outcomes are `training_eligible`; no automatic retraining.
- Unknown/missing data stays null/unknown; never invent duration or unsupported costs.

## Unresolved issues

- Fresh SQLite Alembic upgrades hit the pre-existing migration-003 unique-constraint/batch limitation. Isolated migration checks and PostgreSQL offline SQL passed; resolve/document before relying on fresh SQLite.
- FastAPI/TestClient and the outcome focused run can stall in sandbox; use an escalated external run when needed.
- Full suites emit dependency/deprecation/joblib/NumPy warnings, but no known functional failures.
- Production still needs reverse-proxy/body-size and secrets review.
- Pi project lacks Git history/remote; decide whether to initialize/attach it before Pi implementation.

## Tests already run

- Task3: 120 passed.
- Task4: focused 14 passed; regression 134 passed.
- Task5: 161 passed.
- Task6: 187 passed.
- Task7: 222 passed.
- Task8 final: 249 passed, 40969 warnings, 114.42s.
- Task9 attempt: interrupted after sandbox stall, exit 130, no result.

## Exact next task

Finish Task9 in the API worktree: implement `app/api/endpoints/outcomes.py`, migration `migrations/versions/007_repair_outcomes.py` (down revision `006_audit_events`), and required `app/models.py`, `app/schemas.py`, `app/main.py` changes covered by `app/tests/test_outcomes.py`. Create is operator-only and server-computes total only when both costs exist; get/list are deterministic and hide soft-deleted rows; validate is operator-only, bounded-reason, idempotent, and writes one immutable audit; edit audits changed fields, recomputes total, resets validation, and rejects no-effect edits. Do not add duration or automatic retraining.

## Exact commands to resume

```bash
cd /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree
git status --short
git log -1 --oneline
git diff -- app/models.py app/tests/test_outcomes.py
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest app/tests/test_outcomes.py -v
# implement Task9, then:
.venv/bin/python -m alembic heads
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m alembic downgrade 006_audit_events
.venv/bin/python -m alembic upgrade head
OPERATOR_API_KEY=test-operator-key .venv/bin/python -m pytest -q
git diff --check
git status --short
git add app migrations
git commit -m "feat: capture validated repair outcomes"
```

After commit, request spec review and quality review for Task9, fix findings, rerun the full suite, then proceed to Task10 (integration contract/device delivery). Preserve the original checkout’s staged `.gitignore` and untracked `docs/` changes.


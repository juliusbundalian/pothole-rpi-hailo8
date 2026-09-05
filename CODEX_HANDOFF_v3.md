# CODEX HANDOFF v3 — RoadWatch Raspberry Pi to deployed API connection

Last updated: 2026-08-29 (Asia/Manila)

This document is the continuation point for a new Codex session. Read it before
editing either repository. Do not assume that the merged code is ready for a
production device test: one API replay bug remains unresolved.

## 1. Original goal and scope changes

The user initially asked to verify RoadWatch production readiness using the
Superpowers workflow. The scope was deliberately narrowed: first prepare only
what is necessary to connect the Raspberry Pi/Hailo-8 device to the deployed
RoadWatch APIs, without completing the larger production-readiness program.

The concrete goal became:

1. Establish `/home/axiom/pothole-rpi-hailo8` as a local Git repository.
2. Define and implement the Pi-to-API multipart event contract.
3. Add local validation, durable upload handling, configuration, and a safe
   read-only connection preflight.
4. Add a shared golden fixture and a local cross-repository contract gate.
5. Add an explicitly staging-only idempotency smoke command.
6. Publish an operator runbook separating local, staging, and production gates.
7. Merge the Pi work into local `main` and the API work into local
   `feature/random-forest-integration`, without pushing or deploying.
8. Next, test locally, deploy the reviewed API to GCP staging, and connect the
   physical Pi to that deployed staging API. Production testing remains out of
   scope until separately authorized.

The user explicitly requested that the completed changes live only on these
named branches:

- Pi repository: `main`
- API repository: `feature/random-forest-integration`

Temporary source branch names were deleted after their fast-forward merges.
Their worktrees remain detached only to preserve review evidence and the
existing verified API virtual environment/model artifact.

## 2. Repository locations and exact current Git state

### Pi repository

- Canonical checkout: `/home/axiom/pothole-rpi-hailo8`
- Current branch: `main`
- Current commit: `f15c32394c85493ad024768461e2bfcaee94f6e8`
- No Git remote is configured.
- Local identity:
  - name: `juliusbundalian`
  - email: `julius.jervin@bundalian`
- Detached evidence worktree:
  `/home/axiom/pothole-rpi-hailo8/.worktrees/pi-production-api-connection`
- Deleted temporary branch: `feature/pi-production-api-connection`

At handoff creation, Pi `main` was clean before this handoff file was created.
`CODEX_HANDOFF_v3.md` itself is expected to appear as a new uncommitted file
unless the next session is explicitly asked to commit it.

### API repository

- Canonical checkout: `/home/axiom/roadwatchph-api`
- Current branch: `feature/random-forest-integration`
- Current commit: `1f82979006bc26c00843a8f476f175a26396991c`
- Remote: `https://github.com/HeroAppsDev/roadwatchph-api.git`
- The local branch is 32 commits ahead of
  `origin/feature/random-forest-integration` at `be2cdfb`.
- Nothing has been pushed.
- Detached verified worktree:
  `/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree`
- Deleted temporary branch: `feature/roadwatch-event-pipeline`

Important: `/home/axiom/roadwatchph-api` contains pre-existing user work that
must be preserved exactly:

- staged: `.gitignore`, adding `/.worktrees/`
- untracked: `docs/superpowers/plans/2026-08-28-roadwatch-api-integration.md`

These files were temporarily stashed during the merge and restored with their
original staged/untracked state. Do not accidentally include them in a replay
bugfix commit. A safe workflow is to stash them with `--include-untracked`, make
and commit the focused fix, then restore using `git stash pop --index`.

The detached API worktree has:

- a working `.venv`
- an ignored validated model artifact at
  `ml/models/repair_method_bootstrap_v1.joblib`

The canonical API checkout currently has neither. Tests that exercise repair
recommendations fail with `validated repair model is unavailable` unless the
artifact exists at the checkout-relative `ml/models` path. This is an
environment issue, not a branch merge failure.

## 3. Everything completed so far

### Repository and planning setup

- Initialized the Pi Git repository locally.
- Created the initial commit:
  `493d8fd chore: establish RoadWatch Pi repository`.
- Created the approved Superpowers design:
  `docs/superpowers/specs/2026-08-29-roadwatch-pi-production-api-connection-design.md`.
- Created the implementation plan:
  `docs/superpowers/plans/2026-08-29-roadwatch-pi-production-api-connection.md`.
- Committed the plan as `a170b72 docs: plan Pi production API connection`.
- Ignored isolated worktrees in `31d72ba chore: ignore isolated worktrees`.
- Executed the eight-task plan with implementer reviews and a final holistic
  review/fix wave.

### API contract and ingestion work

- API optional provenance was relaxed honestly: `scene_id` and
  `evidence_sha256` remain required for idempotent Pi events, while optional
  provenance is validated whenever supplied.
- Added and tested the golden Pi event fixture.
- Added endpoint-level `201` new-event and `200` duplicate replay tests.
- Added cross-repository fixture and Pi serializer coverage.
- Added a `409` rejection for changed immutable replay content. This last part
  is incomplete because it currently compares against operator-mutable live
  database fields; see the unresolved issue below.

Connection-specific API commits made during this session:

- `76bb579 fix: accept honest partial Pi event provenance`
- `dbfc72e test: verify Pi event replay contract`
- `f57264e test: detect cross-repository contract drift`
- `1f82979 fix: reject conflicting event replays`

The API feature branch already contained 28 broader event, recommendation,
catalog, outcome, migration, and deployment commits before these four commits.
The entire 32-commit descendant was fast-forwarded onto
`feature/random-forest-integration` at the user's request.

### Pi wire contract and validation

- Added canonical multipart serialization in
  `pothole_runtime/api_contract.py`.
- Required Pi connection events to include `client_event_id`, `detected_at`,
  `model_version`, `scene_id`, and `evidence_sha256`.
- Enforced exact API numeric bounds before opening a network connection:
  - latitude `[-90, 90]`
  - longitude `[-180, 180]`
  - accuracy `>= 0`
  - area `(0, 10_000_000]`
  - diameter `(0, 2_000]`
  - depth/max depth `(0, 500]`
  - confidences `[0, 1]`
- Mapped NMEA GPS vocabulary to the API vocabulary, including `gps`.
- Standardized measurement method as `road-plane-p95-v1`.
- Permanently invalid local events move to review without making a network
  request.

### Uploader behavior

- New events succeed only on `201` with `duplicate=false` and a valid UUID.
- Replays succeed only on `200` with `duplicate=true` and a valid UUID.
- Malformed or semantically mismatched acknowledgements retry.
- `401` pauses future claims until credentials are corrected and the process is
  restarted.
- `422` moves the event to review.
- `5xx` schedules retry.
- `429` honors an integer `Retry-After` clamped to 1–300 seconds; otherwise it
  uses jittered exponential delay.
- Public/persisted HTTP error text redacts reflected credentials and is bounded
  to 500 total characters, including the HTTP prefix.

### Connection configuration and preflight

- Added immutable `ApiConnectionConfig` with the key excluded from `repr`.
- Production requires HTTPS.
- URL credentials, queries, fragments, invalid schemes, malformed Unicode
  hosts, empty keys, and unknown environments are rejected with secret-safe
  error messages.
- `HeadlessResources` uses the unified connection config.
- Added `scripts/preflight_api_connection.py`.
- Preflight checks local state-directory writability and performs only an
  unauthenticated root endpoint `GET` with redirects disabled and bounded
  `(5.0, 10.0)` timeouts.
- Preflight reports stable redacted JSON and never includes raw exception text.

### Golden fixture and cross-repository gate

- Added byte-identical `contracts/pi-connection-v1.json` to both repositories.
- Verified strict base64 decoding, JPEG signature, and SHA-256.
- Added API replay through the real FastAPI route and local SQLite/test storage.
- Added `scripts/run_cross_repo_contract.py`.
- The runner works from the canonical checkout or an isolated worktree and
  supports explicit `--api-repo` override.
- The final gate imports and invokes the production Pi `multipart_form` builder,
  rather than testing only a manually copied API fixture.

### Staging-only smoke and runbook

- Added `pothole_runtime/staging_smoke.py` and
  `scripts/smoke_api_connection.py`.
- Smoke refuses development and production environments before any session use.
- CLI requires both `--confirm-staging-write` and `--run-id`; missing
  confirmation exits before loading credentials, fixture, or session.
- IDs are deterministic UUIDv5 values scoped by smoke run ID.
- Smoke validates base64, checksum, and JPEG locally, submits two identical
  requests, and requires `201/false` followed by `200/true` with the same UUID.
- Redacted result includes endpoint host, IDs, statuses, and
  `elapsed_seconds`.
- Only help/refusal paths were run; no live staging smoke was executed.
- Published `docs/pi-api-connection-runbook.md` and linked it from `README.md`.

The runbook still contains historical references to the old API worktree and
branch (`.roadwatch-api-worktree` and `feature/roadwatch-event-pipeline`). It
must be updated to the current canonical API checkout
`/home/axiom/roadwatchph-api` and branch
`feature/random-forest-integration` before operator handoff.

### Branch integration completed

- Fast-forwarded Pi `main` from `31d72ba` to `f15c323`.
- Fast-forwarded API `feature/random-forest-integration` from `be2cdfb` to
  `1f82979`.
- Verified merged results.
- Deleted the two temporary feature branch names so the named branches carrying
  the work are only `main` and `feature/random-forest-integration`.
- Preserved both worktrees detached because they contain useful review evidence
  and, for the API, the verified ignored test environment.
- No pull, push, pull request, GCP deployment, remote migration, staging write,
  production smoke, or physical-device canary was performed.

## 4. Current implementation state

The Pi connection implementation is locally complete and merged into `main`.
Its validation, uploader, preflight, contract gate, staging smoke, and runbook
all have passing local tests.

The API connection implementation is merged locally into
`feature/random-forest-integration`, but the branch is **not approved for
staging or production deployment** because of the replay bug described below.
The branch also remains unpushed and 32 commits ahead of its remote tracking
branch.

The intended eventual test sequence is:

1. Fix the replay bug locally.
2. Re-run local Pi/API/contract/migration gates.
3. Review and push the API branch.
4. Deploy the exact reviewed API revision and migrations to GCP staging.
5. Register a dedicated staging device key.
6. Run the Pi read-only preflight against the deployed GCP staging URL.
7. With explicit staging-write authorization, run the synthetic idempotency
   smoke against GCP staging.
8. Run one bounded physical Pi canary against staging.
9. Production requires a separate approval and is not part of the current task.

## 5. Files modified or created for this connection milestone

### Pi repository implementation delta (`31d72ba..f15c323`)

- `README.md`
- `config/roadwatch.env.example`
- `contracts/pi-connection-v1.json`
- `docs/pi-api-connection-runbook.md`
- `pothole_runtime/api_contract.py`
- `pothole_runtime/connection.py`
- `pothole_runtime/event_pipeline.py`
- `pothole_runtime/headless.py`
- `pothole_runtime/staging_smoke.py`
- `pothole_runtime/uploader.py`
- `scripts/preflight_api_connection.py`
- `scripts/run_cross_repo_contract.py`
- `scripts/smoke_api_connection.py`
- `tests/test_api_contract.py`
- `tests/test_connection.py`
- `tests/test_event_pipeline.py`
- `tests/test_preflight_api_connection.py`
- `tests/test_staging_smoke.py`
- `tests/test_uploader.py`

Planning/setup files created or changed before the implementation delta:

- `.gitignore`
- `docs/superpowers/specs/2026-08-29-roadwatch-pi-production-api-connection-design.md`
- `docs/superpowers/plans/2026-08-29-roadwatch-pi-production-api-connection.md`
- the initial repository contents committed in `493d8fd`
- `CODEX_HANDOFF_v3.md` (this uncommitted handoff)

### API repository connection-specific files

- `app/services/ingestion.py`
- `app/tests/test_ingestion_events.py`
- `app/tests/test_pi_connection_contract.py`
- `contracts/pi-connection-v1.json`
- `roadwatch-api-contract.yaml`

Do not confuse the staged API `.gitignore` and untracked August 28 API plan
with connection-session changes; they were already present in the target
worktree and belong to the user.

## 6. Important architectural decisions and rulings

1. **Staged safety, not direct production testing.** Local tests come first;
   device integration targets a deployed GCP staging API. There is no production
   smoke command.
2. **API deployment precedes real end-to-end Pi upload.** Local preflight and
   contract tests can run first, but the Pi cannot test the changed deployed
   behavior until the reviewed API revision and migrations are deployed to
   staging.
3. **Local permanent validation precedes network.** Invalid UUIDs, timestamps,
   numeric domains, evidence, checksums, GPS vocabulary, and required fields
   never open an HTTP connection.
4. **Strict acknowledgement contract.** Only `201/duplicate=false` for a new
   event and `200/duplicate=true` for a replay count as delivery; both require a
   valid server detection UUID.
5. **At-least-once delivery with API idempotency.** The Pi retains its durable
   SQLite queue and evidence until a strict acknowledgement is received. API
   idempotency is keyed by `(device_id, client_event_id)`.
6. **Credentials stay outside Git.** Configuration comes from environment
   files with intended `0600` permissions. Keys are excluded from `repr`, error
   reports, preflight output, and persisted public errors.
7. **Production URL policy.** Production requires HTTPS; development permits
   loopback HTTP; staging should use HTTPS.
8. **Preflight is non-mutating toward the API.** It checks only configuration,
   local state writability, and unauthenticated root reachability.
9. **Smoke is an explicit staging write.** The CLI refuses production and
   requires a confirmation flag before reading credentials or creating a
   session.
10. **Golden contract is executable across repositories.** The API test must
    invoke the production Pi request builder, not only compare copied fixture
    bytes.
11. **Optional API provenance versus required Pi connection identity.** The API
    accepts honest partial optional provenance, but the new Pi connection path
    requires `client_event_id`, `detected_at`, and `model_version` plus
    `scene_id` and `evidence_sha256` for idempotency.
12. **Exact numeric domains are binding.** The Pi enforces the same bounds as
    the API to prevent malformed events from being sent merely to become API
    review records.
13. **Existing API warnings are baseline debt.** Roughly 40–41k deprecation
    warnings arise from existing dependencies/tests. No new warning category
    attributable to the connection changes was accepted.
14. **Evidence durability is not proven by connection success.** If the GCP
    deployment still uses local Cloud Run container storage, an instance restart
    can lose evidence. A smoke pass proves auth/contract/idempotency/acknowledge-
    ment only—not durable cloud evidence, field measurement accuracy, disaster
    recovery, or full production readiness.

## 7. Bugs and issues still unresolved

### Merge/deployment blocker: replay comparison uses mutable live fields

Current code in `/home/axiom/roadwatchph-api/app/services/ingestion.py` uses
`_require_matching_immutable_content(existing, submission)` to compare an
incoming retry with current `DetectedPothole` and `PotholeInfo` columns.

That is incorrect because operator endpoints legitimately mutate several of
those columns after ingestion:

- surface review changes `surface_type` and `surface_source`
- general detection update changes coordinates, model version, and measurements

After such an operator edit, replaying the *original identical device request*
can incorrectly return `409` instead of the required idempotent `200` with the
original server ID. Final review therefore did not approve the API branch for
deployment.

Required architecture: store a write-once normalized ingestion snapshot or
fingerprint at initial event creation and compare replays against that immutable
record—not against current operator-editable detection state.

Recommended minimal design:

- Add a nullable, indexed or ordinary `ingestion_fingerprint` SHA-256 column to
  the appropriate event/detection model, or store a canonical immutable JSON
  snapshot plus its digest.
- Canonicalize every immutable accepted request scalar with explicit handling
  for `None`, timezone-aware timestamps, booleans, numeric string/decimal
  normalization, enum wire values, and `evidence_sha256`.
- Compute/store the digest exactly once when the event claim row is created.
- On an existing idempotency key, compare the incoming digest to the stored
  digest before returning duplicate or reading evidence.
- Never recompute the stored digest after an operator update.
- For legacy rows whose digest is null, do not derive it from mutable current
  state. Preserve legacy duplicate behavior or define/document a conservative
  transition policy. The safest compatibility choice is usually: new rows
  enforce fingerprints; legacy null rows retain the former duplicate behavior
  until naturally retired. Make this policy explicit in tests and API docs.
- Add a new Alembic revision; do not apply it remotely during implementation.

Required regression cases:

1. Initial event returns `201` and stores a fingerprint.
2. Exact replay returns `200/duplicate=true` and does not read/store evidence.
3. Changed immutable content with the same idempotency key returns stable `409`.
4. Operator changes surface fields, coordinates, model version, or measurements;
   replaying the original request still returns `200` with the original ID.
5. A changed replay after an operator mutation still returns `409`.
6. Stored fingerprint remains unchanged after operator mutations.
7. Concurrent/IntegrityError claim paths use the same digest comparison.
8. Legacy null-fingerprint behavior is explicitly tested.
9. Golden Pi fixture exact replay and changed replay remain covered.

### Documentation issue

`docs/pi-api-connection-runbook.md` still refers to the historical API branch
and worktree. Update it after the replay fix to use:

- API checkout: `/home/axiom/roadwatchph-api`
- API branch: `feature/random-forest-integration`

Retain the statement that no production smoke command exists.

### External work not yet authorized or performed

- No API push or pull request.
- No GCP staging deployment.
- No remote Alembic migration.
- No staging credential registration/supply.
- No live preflight.
- No staging smoke write.
- No physical Pi canary.
- No production promotion or production canary.

Each external gate requires an explicit user instruction.

## 8. Tests and verification already run

### Baselines before connection implementation

- Pi: 23 tests passed.
- API: 268 tests passed with 40,989 pre-existing warnings.

### Task-level/final feature verification

- Pi progressed through 31, 36, 43, 45, 51, and finally 53 passing tests as
  tasks and final fixes were added.
- Golden API replay test passed through real FastAPI routes and local SQLite.
- Cross-repository gate ultimately passed 4 tests:
  - byte-for-byte fixture drift
  - direct golden replay
  - changed golden replay conflict
  - Pi-builder-produced multipart replay
- Pi bytecode compilation passed.
- Pi release hygiene passed with 75 candidate files.
- API ingestion focused suite passed 77 tests during the final fix wave.
- Full API suite passed 302 tests with 2 intentional skips and 41,051 existing
  deprecation warnings in the verified API worktree.
- Alembic reported exactly one head: `007_repair_outcomes (head)`.
- Offline migration SQL rendering exited 0 and produced 20,360 bytes.
- Fixture copies matched byte-for-byte; decoded JPEG SHA-256 matched the declared
  `evidence_sha256`.

### Verification after merging to requested target branches

- Pi `main` at `f15c323`: 53 tests passed.
- API `feature/random-forest-integration` at `1f82979`:
  302 passed, 2 intentional skips.

The first API merged-checkout run failed 8 tests with
`validated repair model is unavailable`. Systematic debugging proved that the
canonical checkout lacked the ignored model artifact while the verified
worktree had it. A temporary symlink to the verified ignored model directory
made the same merged checkout pass 302/2; the symlink was removed immediately
afterward. No source or tracked file was changed to mask that environment issue.

No live endpoint was contacted by these tests.

## 9. Exact next task

The next task is **not** to connect the physical Pi yet.

The exact next task is:

> Replace the API's comparison against operator-mutable detection fields with a
> write-once canonical ingestion fingerprint/snapshot, add its Alembic migration
> and regression tests, update the contract/OpenAPI as needed, run full local
> verification, and obtain a clean focused code review. Then update the Pi
> runbook to the current API branch/path.

Use strict test-driven development and the Superpowers systematic-debugging,
test-driven-development, verification-before-completion, and code-review
workflows. Do not deploy or run a remote migration as part of this task.

## 10. Exact commands to run next

### A. Audit and preserve the current API target worktree

```bash
cd /home/axiom/roadwatchph-api
git status --short --branch
git rev-parse HEAD
git diff --cached -- .gitignore
git ls-files --others --exclude-standard
```

Expected HEAD:

```text
1f82979006bc26c00843a8f476f175a26396991c
```

Preserve the user's staged and untracked files before implementation:

```bash
git stash push --include-untracked \
  --message codex-preserve-before-ingestion-fingerprint-fix
git status --short --branch
```

Do not begin if the post-stash worktree is not clean. Record the created stash
entry so it can be restored after the focused fix commit.

### B. Establish the expected failing replay regressions first

Edit tests before production code. The primary files are:

```text
app/tests/test_ingestion_events.py
app/tests/test_pi_connection_contract.py
```

Run the focused RED tests with the already verified interpreter:

```bash
cd /home/axiom/roadwatchph-api
OPERATOR_API_KEY=test-operator-key \
  /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python \
  -m pytest \
  app/tests/test_ingestion_events.py \
  app/tests/test_pi_connection_contract.py \
  -v --tb=short
```

At least the new `operator mutation followed by original exact replay` test must
fail against `1f82979`, demonstrating the current incorrect `409`.

### C. Implement the fingerprint/snapshot and migration

Likely files:

```text
app/models.py
app/services/ingestion.py
app/tests/test_ingestion_events.py
app/tests/test_pi_connection_contract.py
roadwatch-api-contract.yaml
migrations/versions/008_ingestion_fingerprint.py
```

Choose the migration filename/revision ID after checking the existing Alembic
chain. Do not assume `008` is unused:

```bash
cd /home/axiom/roadwatchph-api
ls migrations/versions
/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python \
  -m alembic heads
```

Re-run focused tests until green:

```bash
OPERATOR_API_KEY=test-operator-key \
  /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python \
  -m pytest \
  app/tests/test_ingestion_events.py \
  app/tests/test_pi_connection_contract.py \
  -v --tb=short
```

### D. Generate the ignored local repair model for full tests

The canonical API checkout needs a local ignored artifact for the recommendation
tests. Generate it locally; it is ignored and must not be committed:

```bash
cd /home/axiom/roadwatchph-api
/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python \
  -m ml.train_bootstrap \
  --output ml/models/repair_method_bootstrap_v1.joblib
```

### E. Run the full API verification gate

```bash
cd /home/axiom/roadwatchph-api
OPERATOR_API_KEY=test-operator-key \
  /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python \
  -m pytest app/tests -q --tb=short

/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python \
  -m alembic heads

/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python \
  -m alembic upgrade head --sql \
  > /tmp/roadwatch-ingestion-fingerprint-migrations.sql

git diff --check
git status --short --branch
```

Expected: full suite passes, exactly one Alembic head, offline SQL exits 0, and
the generated model remains ignored.

### F. Commit only the focused API fix and restore user work

Explicitly add only files belonging to the fingerprint fix. Do not use
`git add .`:

```bash
git add \
  app/models.py \
  app/services/ingestion.py \
  app/tests/test_ingestion_events.py \
  app/tests/test_pi_connection_contract.py \
  roadwatch-api-contract.yaml \
  migrations/versions/<actual-new-revision>.py

git diff --cached --check
git diff --cached --stat
git commit -m "fix: preserve immutable ingestion replay identity"
git stash pop --index
git status --short --branch
```

After `stash pop --index`, confirm the user's `.gitignore` change is still staged
and the August 28 plan is still untracked. If a conflict occurs, do not discard
the stash or force-resolve; report it and preserve both versions.

### G. Update the Pi runbook on `main`

Update only the stale API path/branch references in:

```text
/home/axiom/pothole-rpi-hailo8/docs/pi-api-connection-runbook.md
```

Then run:

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python -m py_compile pothole_runtime/*.py pothole_analysis/*.py scripts/*.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python scripts/check_clean_release.py
.venv/bin/python scripts/run_cross_repo_contract.py \
  --api-repo /home/axiom/roadwatchph-api
git diff --check
```

Commit only the runbook update if explicitly authorized.

### H. Only after the replay fix is reviewed and local gates are green

The next external steps require separate user authorization:

1. Push `feature/random-forest-integration`.
2. Create/review the API pull request or approved deployment revision.
3. Deploy the exact API revision and migrations to GCP staging.
4. Register/supply a dedicated staging device key outside Git.
5. On the Pi, create a `0600` staging environment file containing at least:

```dotenv
ROADWATCH_ENVIRONMENT=staging
ROADWATCH_API_URL=https://<deployed-gcp-staging-host>
ROADWATCH_DEVICE_API_KEY=<dedicated-staging-device-key>
ROADWATCH_STATE_DIR=/var/lib/roadwatch
```

6. Run the read-only deployed-endpoint preflight:

```bash
cd /home/axiom/pothole-rpi-hailo8
chmod 600 /secure/path/roadwatch-staging.env
set -a
. /secure/path/roadwatch-staging.env
set +a
.venv/bin/python scripts/preflight_api_connection.py
```

7. Only with explicit staging-write authorization, run:

```bash
.venv/bin/python scripts/smoke_api_connection.py \
  --confirm-staging-write \
  --run-id <unique-staging-run-id>
```

8. Only after the staging smoke passes, perform one bounded physical-device
   canary in staging:

```bash
./start-headless.sh --camera-config config/my-calibrated-camera.yaml
```

Before the canary, confirm the Pi clock, Hailo model identity, camera calibration
identity, writable state directory, NEO-M8N outdoor fix, and deployed evidence
storage mode. Stop after exactly one eligible event reaches local `delivered`
with a server detection ID and that same detection is visible through the
staging API/operator UI.

## 11. Non-negotiable safety constraints for the next session

- Do not print, commit, or pass real device credentials on a command line.
- Do not alter the user's staged `.gitignore` or untracked API plan.
- Do not use `git add .` in the dirty API target checkout.
- Do not push, open a PR, deploy, run remote migrations, create staging records,
  or start a physical Pi session without a new explicit user instruction.
- Do not run the smoke command against production.
- Do not claim production readiness from a connection smoke pass.
- Preserve the detached worktrees until the replay blocker is fixed and reviewed.
- Treat the existing warning volume as baseline debt; investigate any new warning
  category introduced by changed code.

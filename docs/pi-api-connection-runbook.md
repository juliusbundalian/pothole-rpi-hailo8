# RoadWatch Pi API connection runbook

Use this procedure to release the Pi/API connection in controlled stages. The
local commands below use the canonical checkout at
`/home/axiom/pothole-rpi-hailo8`; an isolated feature worktree may be used to
prepare and review documentation, but it does not replace the canonical
operator checkout or its `.venv`.

While the connection branch is still isolated, run the same relative Pi
commands from
`/home/axiom/pothole-rpi-hailo8/.worktrees/pi-production-api-connection` with
`/home/axiom/pothole-rpi-hailo8/.venv/bin/python`. After integration, use the
canonical commands shown in each phase.

> A passing connection smoke test proves authentication, contract compatibility,
> idempotency, and acknowledgement. It does not prove durable cloud evidence,
> field measurement accuracy, full production readiness, or disaster recovery.

This milestone does not include durable cloud evidence hardening. Before a
staging deployment or production canary, confirm the deployed API's
evidence-storage mode. If it still uses local Cloud Run container storage, an
instance restart can lose evidence; a successful connection test does not waive
that risk.

## Phase 1 — verify the local Pi release candidate

Run these no-write checks from the canonical Pi checkout. Retain the complete
test output, release-hygiene result, Git commit IDs, and `git status` output in
the release evidence record.

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python -m py_compile pothole_runtime/*.py pothole_analysis/*.py scripts/*.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python scripts/check_clean_release.py
```

Do not proceed on a test failure or a release-hygiene finding. `check_clean_release.py`
must report zero findings; it protects against committing credentials, local
state, generated assets, and evidence.

## Phase 2 — verify the API release candidate and migration plan

Run the API suite and render the migration SQL locally. The final Alembic
command is offline SQL rendering only: do not run a migration against a remote
database as part of this procedure.

```bash
cd /home/axiom/roadwatchph-api
API_PYTHON=/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python
OPERATOR_API_KEY=test-operator-key "$API_PYTHON" -m pytest app/tests -q --tb=short
"$API_PYTHON" -m alembic heads
"$API_PYTHON" -m alembic upgrade head --sql > /tmp/roadwatch-connection-migrations.sql
```

Retain the API test output, the single Alembic head, and the rendered SQL (or a
controlled artifact reference and checksum). A result with anything other than
one Alembic head blocks the deployment request.

## Phase 3 — verify the cross-repository contract

Return to the canonical Pi checkout and run the gate that checks the shared
fixture against the API's in-process test application. It must report all four
contract tests passing.

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python scripts/run_cross_repo_contract.py \
  --api-repo /home/axiom/roadwatchph-api \
  --api-python /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python
```

Retain its output and the Pi/API fixture revision or checksum. This command is
local only; it does not contact the deployed API or require Pi hardware.

## Phase 4 — review the API branch and request a staging deployment

The API release candidate is in the canonical checkout
`/home/axiom/roadwatchph-api` on
`feature/random-forest-integration`. Review its current delta from
`origin/feature/random-forest-integration` and record the exact reviewed commit
before any deployment. Do not deploy the branch blindly.

After review, an authorized deployment operator may request a staging release
through the approved API delivery process. The request must identify the
reviewed image and rendered migration plan; it does not authorize a production
promotion. Before and after that approved staging deployment, the operator must
record all of the following in the deployment evidence record:

- Image digest.
- Migration head.
- Environment.
- Evidence-storage mode, including any local-container-storage risk.
- Previous revision.
- Exact rollback command.

Retain the branch-review record, integration decision, deployment request,
deployment result, and the six fields above. Staging deployment and migrations
are external, authorized operations, not local verification commands.

## Phase 5 — stage the connection, then separately authorize production

### Staging preflight

After an operator supplies a dedicated staging device credential in a
root/user-readable `0600` environment file outside Git, run the non-mutating
preflight from the Pi checkout. The preflight confirms configuration, local
state writability, and unauthenticated endpoint reachability; it does not prove
ingestion or authenticate a device.

```bash
cd /home/axiom/pothole-rpi-hailo8
set -a
. /secure/path/roadwatch-staging.env
set +a
.venv/bin/python scripts/preflight_api_connection.py
```

Retain the redacted JSON preflight result, timestamp, endpoint host,
environment, and state-directory outcome. Never place a real device key in Git,
in a command-line argument, or in the evidence record.

### Staging smoke — explicit write authorization required

Only after a new, explicit authorization to create a staging record, run the
synthetic smoke command below. It submits a deterministic fixture and replays
it, requiring `201`/`duplicate:false` followed by `200`/`duplicate:true` with
the same server detection ID.

```bash
.venv/bin/python scripts/smoke_api_connection.py \
  --confirm-staging-write \
  --run-id 20260829-jb
```

Retain the redacted smoke JSON, client event ID, server detection ID, both HTTP
statuses, elapsed time, and the staging environment/endpoint host. Do not run
this command against production.

### Production preflight and bounded real-Pi canary

Production has no smoke command in this runbook. It requires a separately
authorized production preflight followed by one manually authorized real-Pi
canary:

1. Supply the production URL and dedicated device credential outside Git in a
   `0600` environment file, and confirm production uses HTTPS.
2. Run the same preflight procedure with the production environment file and
   retain its redacted result. Do not start a Pi session from preflight.
3. Confirm the Pi clock, NEO-M8N outdoor fix, model identity, calibration
   identity, writable state directory, and the deployment evidence-storage mode.
4. Obtain an explicit operator authorization for one bounded canary session.
5. Start the Pi manually in headless/no-record mode. Confirm exactly one
   eligible event reaches local `delivered` with a server detection ID, then
   confirm that record in the operator API/UI.
6. Stop the session and retain the SQLite ledger, local evidence, redacted
   verification record, server detection ID, and any rollback decision.

Do not fabricate an event from live hardware, start a production session, or
promote a staging revision without the required explicit authorization.

## External authorization gates

Local completion stops before every action below. Each gate requires a new
explicit user instruction; plan execution alone authorizes none of them.

1. Review the current `feature/random-forest-integration` delta from its remote
   tracking branch and record the exact candidate commit.
2. Push an API branch and create a pull request.
3. Deploy the reviewed API image and migrations to staging.
4. Supply a dedicated staging device credential.
5. Authorize and run the staging smoke write.
6. Promote the verified API revision to production.
7. Supply the production device credential to the Pi outside Git.
8. Authorize one bounded real-Pi canary.

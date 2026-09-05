# RoadWatch test-only production API and Raspberry Pi deployment guide

This guide deploys the reviewed RoadWatch API candidate to the existing Cloud
Run service and connects the Raspberry Pi to it. It uses the local Google Cloud
CLI only; Google Cloud Console and Cloud Shell are not required.

The existing resources are named as production resources, but the team has
explicitly classified them as **test-only** for this phase:

- Cloud Run service: `roadwatch-api`
- URL: `https://roadwatch-api-344731689328.us-central1.run.app`
- Google Cloud project number: `344731689328`
- Existing Neon database

This exception is valid only while the service has no real users or valuable
production data. Before a real launch, follow [Convert the test system to real
production](#convert-the-test-system-to-real-production).

> A successful connection smoke proves API reachability, authentication,
> multipart-contract compatibility, and idempotent replay. It does not prove
> field measurement accuracy, durable evidence storage, disaster recovery, or
> full production readiness.

## Safety rules

- Do not create a second Cloud Run service or Google Cloud project.
- Do not deploy from an uncommitted working tree.
- Do not change Cloud Run environment variables or secrets during the source
  deployment. The new revision must inherit the existing service configuration.
- Do not print or commit the database URL, operator key, or device key.
- The database migration in this release is additive. Do not automatically
  downgrade it during rollback.
- Deploy the candidate with zero traffic first. Move traffic only after the
  tagged revision passes the connection smoke.
- Stop if the project number, service URL, commit, migration head, or previous
  serving revision differs from the expected value.

## Current release candidate

The reviewed candidate recorded by this guide is API commit:

```text
dd58b368628758746a9d8b79dd051e84de3c6f03
```

It contains the conflicting-replay fix and migration
`008_ingestion_fingerprint`. If a newer commit is selected, review it, rerun all
local gates, and deliberately replace the expected commit below. Never deploy
whatever happens to be checked out without recording its exact commit.

## What you need

- The API checkout at `/home/axiom/roadwatchph-api`.
- The Pi checkout at `/home/axiom/pothole-rpi-hailo8`.
- Google Cloud CLI installed on the machine that will deploy.
- A Google account authorized to deploy source revisions to the existing
  `roadwatch-api` service and use its service identity.
- The existing Neon database URL, supplied without placing it in shell history,
  or the other developer available to run the migration commands.
- The existing operator API key, or the other developer available to register
  a dedicated Pi device and transfer its one-time key securely.

If a `gcloud` command returns `PERMISSION_DENIED`, the project owner must grant
the required IAM role or run that command. Console access is not a substitute
for IAM permission. A source deploy commonly requires Cloud Run Source
Developer, Service Usage Consumer, Service Account User, and a correctly
authorized Cloud Run build service account.

Use two terminals:

- **Deployment terminal:** local shell with the API checkout and `gcloud`.
- **Pi terminal:** shell on the Raspberry Pi checkout.

## Step 1 — install and authenticate the Google Cloud CLI

The Pi did not have `gcloud` installed when this guide was written. Install it
using Google's official instructions for the host operating system, then run:

```bash
gcloud version
gcloud auth login --no-launch-browser
gcloud auth list
```

Use your own authorized Google identity. Do not copy another developer's cached
credentials, service-account key, or CLI configuration.

Set the fixed deployment values:

```bash
export RW_GCP_REGION="us-central1"
export RW_API_SERVICE="roadwatch-api"
export RW_EXPECTED_PROJECT_NUMBER="344731689328"
export RW_EXPECTED_SERVICE_URL="https://roadwatch-api-344731689328.us-central1.run.app"
export RW_API_COMMIT="dd58b368628758746a9d8b79dd051e84de3c6f03"
export RW_CANDIDATE_TAG="pi-test-20260830"
```

Select the project ID given by the existing deployment owner:

```bash
gcloud config set project <PRODUCTION_PROJECT_ID>
export RW_GCP_PROJECT_ID="$(gcloud config get-value project)"
```

Replace `<PRODUCTION_PROJECT_ID>` before running the command. Verify the project
by number, not by a similar-looking name:

```bash
export RW_ACTUAL_PROJECT_NUMBER="$(
  gcloud projects describe "$RW_GCP_PROJECT_ID" \
    --format='value(projectNumber)'
)"
test "$RW_ACTUAL_PROJECT_NUMBER" = "$RW_EXPECTED_PROJECT_NUMBER"
```

Verify the existing service without displaying its environment variables:

```bash
export RW_SERVICE_URL="$(
  gcloud run services describe "$RW_API_SERVICE" \
    --project="$RW_GCP_PROJECT_ID" \
    --region="$RW_GCP_REGION" \
    --format='value(status.url)'
)"
test "$RW_SERVICE_URL" = "$RW_EXPECTED_SERVICE_URL"
```

Stop if either `test` command fails.

## Step 2 — record the current revision and rollback target

Display only URL, revision, traffic, and service-account metadata. Do not export
the full service YAML because it may contain secret environment values.

```bash
gcloud run services describe "$RW_API_SERVICE" \
  --project="$RW_GCP_PROJECT_ID" \
  --region="$RW_GCP_REGION" \
  --format='yaml(status.url,status.latestReadyRevisionName,status.traffic,spec.template.spec.serviceAccountName)'
```

The traffic output must identify the revision currently receiving 100 percent.
Copy that exact revision name:

```bash
export RW_PREVIOUS_REVISION="<REVISION_CURRENTLY_RECEIVING_100_PERCENT>"
```

Confirm it exists before continuing:

```bash
gcloud run revisions describe "$RW_PREVIOUS_REVISION" \
  --project="$RW_GCP_PROJECT_ID" \
  --region="$RW_GCP_REGION" \
  --format='value(metadata.name)'
```

Record `RW_PREVIOUS_REVISION` in the deployment evidence. The rollback command
will be:

```bash
gcloud run services update-traffic "$RW_API_SERVICE" \
  --project="$RW_GCP_PROJECT_ID" \
  --region="$RW_GCP_REGION" \
  --to-revisions="${RW_PREVIOUS_REVISION}=100"
```

Do not run the rollback command now.

## Step 3 — verify the API and Pi candidates locally

Run these commands in the **deployment terminal**:

```bash
cd /home/axiom/roadwatchph-api
git status --short --branch
git branch --show-current
git rev-parse HEAD
test "$(git rev-parse HEAD)" = "$RW_API_COMMIT"
```

The checkout currently has pre-existing staged `.gitignore` work and untracked
documentation. Do not add, discard, or deploy those files.

Use the verified API virtual environment and run the API gates:

```bash
export RW_API_PYTHON="/home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python"
OPERATOR_API_KEY=test-operator-key \
  "$RW_API_PYTHON" -m pytest app/tests -q --tb=short
"$RW_API_PYTHON" -m alembic heads
"$RW_API_PYTHON" -m alembic upgrade head --sql \
  > /tmp/roadwatch-connection-migrations.sql
```

Expected Alembic head:

```text
008_ingestion_fingerprint
```

Then run the Pi and cross-repository gates in the **Pi terminal**:

```bash
cd /home/axiom/pothole-rpi-hailo8
.venv/bin/python -m py_compile \
  pothole_runtime/*.py pothole_analysis/*.py scripts/*.py
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python scripts/check_clean_release.py
.venv/bin/python scripts/run_cross_repo_contract.py \
  --api-repo /home/axiom/roadwatchph-api \
  --api-python /home/axiom/pothole-rpi-hailo8/.roadwatch-api-worktree/.venv/bin/python
```

All commands must pass. The cross-repository gate must report four passing
tests. These commands do not contact Google Cloud or Neon.

## Step 4 — create a clean source tree for the exact commit

Return to the **deployment terminal**. Create a detached worktree so the source
upload cannot include the canonical checkout's staged or untracked files:

```bash
cd /home/axiom/roadwatchph-api
export RW_DEPLOY_ROOT="$(mktemp -d)"
export RW_DEPLOY_DIR="${RW_DEPLOY_ROOT}/roadwatch-api"
git worktree add --detach "$RW_DEPLOY_DIR" "$RW_API_COMMIT"
test "$(git -C "$RW_DEPLOY_DIR" rev-parse HEAD)" = "$RW_API_COMMIT"
test -z "$(git -C "$RW_DEPLOY_DIR" status --short)"
```

Keep this terminal open through deployment so these variables remain set.

## Step 5 — inspect and migrate the existing test database

This step changes the existing Neon database. Confirm again that it is test-only
and that its data may be discarded or recovered by the owner:

```bash
read -rp "Type TEST-ONLY to authorize inspection and migration: " RW_DB_CONFIRM
test "$RW_DB_CONFIRM" = "TEST-ONLY"
unset RW_DB_CONFIRM
```

If the data matters, stop and have the Neon owner create and verify a backup
before proceeding.

Load the database URL without echoing it or storing it in shell history:

```bash
read -rsp "Paste the existing Neon DATABASE_URL, then press Enter: " RW_DATABASE_URL
printf '\n'
```

If you do not possess the URL, do not extract or expose it from Cloud Run. Ask
the existing deployment owner to run the following three Alembic commands from
the same reviewed commit instead.

Inspect the current revision, apply the additive migration, and confirm the
head:

```bash
cd "$RW_DEPLOY_DIR"
DATABASE_URL="$RW_DATABASE_URL" "$RW_API_PYTHON" -m alembic current
DATABASE_URL="$RW_DATABASE_URL" "$RW_API_PYTHON" -m alembic upgrade head
DATABASE_URL="$RW_DATABASE_URL" "$RW_API_PYTHON" -m alembic current
unset RW_DATABASE_URL
```

The final result must be `008_ingestion_fingerprint (head)`. Stop if migration
or verification fails.

Do not use `alembic downgrade -1` as an automatic response. Revision `008` adds
a nullable column and is compatible with the previous service revision, so
leaving it in place is safer during an application rollback.

## Step 6 — deploy a tagged candidate with zero traffic

Deploy from the clean source tree to the existing service. Do not add
`--set-env-vars`, `--update-env-vars`, `--set-secrets`, or `--update-secrets`:

```bash
gcloud run deploy "$RW_API_SERVICE" \
  --source="$RW_DEPLOY_DIR" \
  --project="$RW_GCP_PROJECT_ID" \
  --region="$RW_GCP_REGION" \
  --no-traffic \
  --tag="$RW_CANDIDATE_TAG"
```

Source deployment uses the repository Dockerfile, which builds the frontend and
generates the validated repair classifier artifact. The new revision inherits
the existing service's environment and secret configuration.

Capture the ready revision:

```bash
export RW_CANDIDATE_REVISION="$(
  gcloud run services describe "$RW_API_SERVICE" \
    --project="$RW_GCP_PROJECT_ID" \
    --region="$RW_GCP_REGION" \
    --format='value(status.latestReadyRevisionName)'
)"
printf 'previous_revision=%s\ncandidate_revision=%s\ncommit=%s\n' \
  "$RW_PREVIOUS_REVISION" "$RW_CANDIDATE_REVISION" "$RW_API_COMMIT"
```

Confirm traffic still points entirely at the previous revision:

```bash
gcloud run services describe "$RW_API_SERVICE" \
  --project="$RW_GCP_PROJECT_ID" \
  --region="$RW_GCP_REGION" \
  --format='yaml(status.traffic)'
```

Copy the candidate tag URL shown in the traffic metadata:

```bash
export RW_CANDIDATE_URL="<HTTPS_URL_FOR_PI_TEST_TAG>"
```

It normally begins with `https://pi-test-20260830---roadwatch-api-`. Stop if it
is not HTTPS or does not belong to the `roadwatch-api` service.

Check the candidate without credentials:

```bash
curl --fail --silent --show-error "$RW_CANDIDATE_URL/" \
  --output /dev/null
curl --fail --silent --show-error "$RW_CANDIDATE_URL/health"
```

If either check fails, inspect only the candidate revision's logs:

```bash
gcloud logging read \
  "resource.type=cloud_run_revision AND resource.labels.revision_name=${RW_CANDIDATE_REVISION}" \
  --project="$RW_GCP_PROJECT_ID" \
  --limit=100 \
  --format='value(textPayload)'
```

Do not move traffic on a failed check.

## Step 7 — register a dedicated Raspberry Pi device

Do not use the demo credential shown in `PRODUCTION.md`. Device registration is
an authenticated database write, and the returned device key is shown once.

Load the operator key without echoing it:

```bash
read -rsp "Paste the operator API key, then press Enter: " RW_OPERATOR_API_KEY
printf '\n'
```

Register the device against the tagged candidate. This Python snippet keeps the
operator key out of the process command line:

```bash
RW_OPERATOR_API_KEY="$RW_OPERATOR_API_KEY" "$RW_API_PYTHON" - <<'PY'
import json
import os

import requests

response = requests.post(
    f"{os.environ['RW_CANDIDATE_URL']}/devices",
    headers={"X-Operator-API-Key": os.environ["RW_OPERATOR_API_KEY"]},
    json={"label": "rpi5-hailo8-test-01"},
    timeout=(5, 30),
)
response.raise_for_status()
print(json.dumps(response.json(), indent=2))
PY
unset RW_OPERATOR_API_KEY
```

Expected response shape:

```json
{
  "device_id": "dev_...",
  "label": "rpi5-hailo8-test-01",
  "registered_at": "...",
  "api_key": "..."
}
```

Transfer the one-time `api_key` directly to the protected Pi environment file
or an approved password manager. Do not paste it into chat, Git, screenshots,
or command-line arguments. If you lack the operator key, ask the existing
deployment owner to perform this step and securely transfer only the new device
key.

## Step 8 — configure the Pi for the test-only service

In the **Pi terminal**:

```bash
install -d -m 700 /home/axiom/.config/roadwatch
umask 077
nano /home/axiom/.config/roadwatch/test-api.env
```

Enter the following, using the tagged candidate URL and one-time device key:

```bash
ROADWATCH_ENVIRONMENT=staging
ROADWATCH_API_URL=<RW_CANDIDATE_URL>
ROADWATCH_DEVICE_API_KEY=<ONE_TIME_DEVICE_API_KEY>
ROADWATCH_STATE_DIR=/home/axiom/roadwatch-test-state

ROADWATCH_GPS_PORT=/dev/serial0
ROADWATCH_GPS_BAUD=9600

ROADWATCH_SEGMENTATION_VERSION=20260824-platform-trial
ROADWATCH_DEPTH_VERSION=20260824-platform-trial
ROADWATCH_CALIBRATION_VERSION=<VALIDATED_CALIBRATION_ID>
ROADWATCH_SURFACE_TYPE=unknown
```

`ROADWATCH_ENVIRONMENT=staging` is intentional: although the Google resources
have production names, this system is currently classified as test-only. This
enables the explicitly authorized synthetic smoke. It must be changed to
`production` before real launch.

Protect and inspect the file without displaying values:

```bash
chmod 600 /home/axiom/.config/roadwatch/test-api.env
stat -c '%a %n' /home/axiom/.config/roadwatch/test-api.env
sed -n 's/^\([A-Z0-9_]*\)=.*/\1/p' \
  /home/axiom/.config/roadwatch/test-api.env
```

Expected mode is `600`. Never copy this file into the repository.

## Step 9 — run the read-only Pi preflight

```bash
cd /home/axiom/pothole-rpi-hailo8
set -a
. /home/axiom/.config/roadwatch/test-api.env
set +a
.venv/bin/python scripts/preflight_api_connection.py
```

Expected shape:

```json
{
  "checks": {
    "api": "reachable",
    "configuration": "valid",
    "state": "writable"
  },
  "environment": "staging",
  "http_status": 200,
  "ok": true
}
```

The preflight sends only `GET /`; it does not submit a detection or transmit the
device key. Stop unless `ok` is `true`.

## Step 10 — run one explicit idempotency smoke

This step writes one synthetic detection to the shared test database. Verify
the loaded target first:

```bash
printf 'environment=%s\nurl=%s\n' \
  "$ROADWATCH_ENVIRONMENT" "$ROADWATCH_API_URL"
```

The environment must be `staging` and the URL must equal the tagged candidate
URL. Then use a new run ID:

```bash
.venv/bin/python scripts/smoke_api_connection.py \
  --confirm-staging-write \
  --run-id 20260830-prod-test-01
```

Expected result:

- `ok` is `true`.
- Status codes are `[201, 200]`.
- The first response has `duplicate: false`.
- The replay has `duplicate: true`.
- Both responses identify the same server detection UUID.

Retain the redacted output, client event ID, server detection ID, candidate
revision, and timestamp. Never use this command after the service is declared
real production.

## Step 11 — move existing service traffic to the candidate

Only after the candidate health checks and smoke pass, return to the
**deployment terminal** and promote the exact tested revision:

```bash
gcloud run services update-traffic "$RW_API_SERVICE" \
  --project="$RW_GCP_PROJECT_ID" \
  --region="$RW_GCP_REGION" \
  --to-revisions="${RW_CANDIDATE_REVISION}=100"
```

Verify the canonical URL and traffic:

```bash
curl --fail --silent --show-error "$RW_EXPECTED_SERVICE_URL/" \
  --output /dev/null
curl --fail --silent --show-error "$RW_EXPECTED_SERVICE_URL/health"
gcloud run services describe "$RW_API_SERVICE" \
  --project="$RW_GCP_PROJECT_ID" \
  --region="$RW_GCP_REGION" \
  --format='yaml(status.url,status.traffic)'
```

Update only `ROADWATCH_API_URL` in the protected Pi environment file from the
tag URL to the canonical URL. Keep `ROADWATCH_ENVIRONMENT=staging` while the
system remains test-only, then rerun the read-only preflight. Do not create a
second synthetic record merely to retest the canonical routing.

## Step 12 — optional bounded physical Pi canary

The synthetic smoke does not require valid GPS or metric calibration. A real
event does. Before a physical canary:

1. Run `./diagnose.sh --camera global-shutter` and require every hardware check
   to pass.
2. Calibrate the IMX296 at the final mount pose and 1456x1088 capture size.
3. Confirm a valid outdoor NEO-M8N fix without recording coordinates in logs.
4. Replace `ROADWATCH_CALIBRATION_VERSION` with the validated calibration ID.
5. Obtain explicit authorization for one bounded observation.

Then run:

```bash
cd /home/axiom/pothole-rpi-hailo8
set -a
. /home/axiom/.config/roadwatch/test-api.env
set +a
./start-headless.sh \
  --camera global-shutter \
  --camera-config config/<CALIBRATED_CAMERA_CONFIG>.yaml \
  --max-frames 300
```

Do not fabricate a road event. After one eligible event is delivered, stop the
session and verify the server detection ID through the operator API. Retain the
local ledger and evidence until acknowledgement is confirmed.

## Rollback

If the new revision fails after traffic promotion, restore the recorded
revision:

```bash
gcloud run services update-traffic "$RW_API_SERVICE" \
  --project="$RW_GCP_PROJECT_ID" \
  --region="$RW_GCP_REGION" \
  --to-revisions="${RW_PREVIOUS_REVISION}=100"
```

Verify the canonical URL and traffic after rollback. Do not automatically
downgrade the database; migration `008_ingestion_fingerprint` is additive and
the previous revision tolerates its nullable column.

Stop immediately if:

- The active project number is not `344731689328`.
- The service URL is not the documented `roadwatch-api` URL.
- The source commit is not the reviewed candidate.
- Any local verification fails.
- The database is not confirmed test-only or recoverable.
- Migration does not finish at `008_ingestion_fingerprint`.
- The candidate receives ordinary traffic before verification.
- The smoke does not return `[201, 200]` and one server UUID.
- A credential appears in Git, logs, chat, screenshots, or evidence.

## Convert the test system to real production

Before real users or valuable data are admitted:

1. Stop all synthetic smoke writes.
2. Change the Pi environment to `ROADWATCH_ENVIRONMENT=production`; production
   requires HTTPS and the smoke CLI will refuse it.
3. Rotate test operator and device credentials and remove the documented demo
   credential.
4. Configure and verify durable evidence storage. Cloud Run container-local
   `local_storage` is not durable.
5. Deploy and monitor the separate recommendation worker if asynchronous
   recommendations are required.
6. Establish verified Neon backups and recovery, monitoring, alerting, IAM
   ownership, billing ownership, and an operational rollback procedure.
7. Validate GPS, calibration, field measurement accuracy, and the physical
   canary evidence before claiming production readiness.

Until these gates are complete, refer to this deployment as the **test-only
production-named service**, not a production-ready system.

## Troubleshooting

### `gcloud` is not installed

Install the Google Cloud CLI using the official host-specific instructions. The
deployment cannot be performed through this guide without it.

### Authentication succeeds but deployment is denied

Ask the existing project owner to grant the necessary least-privilege IAM roles
or perform the denied command. Do not exchange cached CLI credentials or a
service-account JSON key.

### Source deployment fails

Confirm the source commit and clean worktree, then inspect Cloud Build output.
Do not fall back to deploying the dirty canonical checkout.

### Candidate returns HTTP `500`

Read logs filtered to `RW_CANDIDATE_REVISION`. Check the database migration,
inherited environment variables, repair model build, and startup seeding. Do
not print secret values.

### Device registration returns `401`

The operator key does not match the key configured on Cloud Run. Ask the
deployment owner to register the device or securely provide the current
operator key; do not guess or use the demo device credential.

### Smoke returns `200` on the first request

The run ID was already used. Verify that the returned record is the intended
prior smoke. Use a new run ID only when another test write is explicitly
authorized.

### Smoke returns `409`

The same deterministic event identity was reused with different immutable
content. Preserve the response and investigate the request fixture, deployed
revision, and existing database row. Do not repeatedly retry it.

## Official references

- [Install the Google Cloud CLI](https://cloud.google.com/sdk/docs/install-sdk)
- [Deploy Cloud Run services from source](https://cloud.google.com/run/docs/deploying-source-code)
- [Cloud Run rollouts, tags, traffic migration, and rollback](https://cloud.google.com/run/docs/rollouts-rollbacks-traffic-migration)
- [Cloud Run deployment permissions](https://cloud.google.com/run/docs/reference/iam/roles)

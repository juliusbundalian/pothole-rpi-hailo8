# RoadWatch production RPi and API field test guide

This is the step-by-step procedure for testing the registered Raspberry Pi
against the API currently deployed at:

```text
https://roadwatch-api-344731689328.us-central1.run.app
```

Registered test device:

```text
Device ID: dev_e8214b9cf3
Label: rpi-axiom-field-test-01
```

Run the phases in order. Phases 1 through 7 do **not** upload a detection.
Phase 8 is the first phase that can write a real detection to the production
API.

> This environment is named production but is still being used as the team's
> test environment. Do not point the camera at people, license plates, private
> property, or any scene whose image and coordinates should not be uploaded.

## Before you start

Use the Raspberry Pi 5 that has the Hailo-8 and IMX296 global-shutter camera.
The NEO-M8N GPS is optional only when using the explicitly confirmed fixed
test-location mode in Phase 5. Do not attach or reseat the camera, Hailo board,
GPS, or GPIO wiring while the Pi is powered.

You will need:

- An internet connection from the Pi.
- The repository at `/home/axiom/pothole-rpi-hailo8`.
- The existing protected configuration file at
  `/home/axiom/.config/roadwatch/production.env`.
- A rigid final camera mount.
- A printed or screen-displayed checkerboard with known interior-corner and
  square dimensions for real metric calibration. An approved synthetic
  integration-test substitute is documented in Phase 6, but it does not
  validate measurement accuracy.
- Either an outdoor location where the GPS can obtain a fix, or the explicitly
  confirmed San Lorenzo Ruiz Road fixed-location test mode described in Phase
  5. Fixed mode is for controlled testing only.
- One safe test pothole or pothole-like road defect. Use only one target for
  the first API canary.

Open two terminal windows on the Pi. The guide calls them **Terminal 1** and
**Terminal 2**.

## Phase 1 — open the repository and load the production configuration

In **Terminal 1**:

```bash
cd /home/axiom/pothole-rpi-hailo8
pwd
```

Expected path:

```text
/home/axiom/pothole-rpi-hailo8
```

Check the credential file permissions without displaying its values:

```bash
stat -c '%a %n' /home/axiom/.config/roadwatch
stat -c '%a %n' /home/axiom/.config/roadwatch/production.env
sed -n 's/^\([A-Z0-9_]*\)=.*/\1/p' \
  /home/axiom/.config/roadwatch/production.env
```

Expected modes are `700` for the directory and `600` for the file. The output
must list at least these names:

```text
ROADWATCH_ENVIRONMENT
ROADWATCH_API_URL
ROADWATCH_DEVICE_API_KEY
ROADWATCH_STATE_DIR
ROADWATCH_DEVICE_ID
ROADWATCH_DEVICE_LABEL
```

Do not run `cat`, `grep`, `env`, `export -p`, or `set -x` on this credential
file. Those commands may expose the device key.

Load it into the current shell:

```bash
set -a
. /home/axiom/.config/roadwatch/production.env
set +a
```

Verify only non-secret settings:

```bash
printf 'environment=%s\napi=%s\ndevice_id=%s\nlabel=%s\nstate_dir=%s\n' \
  "$ROADWATCH_ENVIRONMENT" \
  "$ROADWATCH_API_URL" \
  "$ROADWATCH_DEVICE_ID" \
  "$ROADWATCH_DEVICE_LABEL" \
  "$ROADWATCH_STATE_DIR"
```

Require the expected production target:

```bash
test "$ROADWATCH_ENVIRONMENT" = "production"
test "$ROADWATCH_API_URL" = \
  "https://roadwatch-api-344731689328.us-central1.run.app"
test "$ROADWATCH_DEVICE_ID" = "dev_e8214b9cf3"
```

Stop if any `test` command returns an error.

## Phase 2 — run the read-only API preflight

Still in **Terminal 1**:

```bash
.venv/bin/python scripts/preflight_api_connection.py
```

Expected result:

```json
{"checks": {"api": "reachable", "configuration": "valid", "state": "writable"}, "endpoint_host": "roadwatch-api-344731689328.us-central1.run.app", "environment": "production", "http_status": 200, "ok": true}
```

Field ordering may differ. Require all of the following:

- `configuration` is `valid`.
- `state` is `writable`.
- `api` is `reachable`.
- `http_status` is `200`.
- `ok` is `true`.

This sends only `GET /`. It does not authenticate the device and does not
create a detection.

Record the current number of API detections belonging to this device:

```bash
.venv/bin/python - <<'PY'
import os
import requests

response = requests.get(
    os.environ["ROADWATCH_API_URL"].rstrip("/") + "/detections",
    params={"device_id": os.environ["ROADWATCH_DEVICE_ID"], "limit": 100},
    timeout=(5, 20),
)
response.raise_for_status()
items = response.json()
print(f"device_api_detections_before={len(items)}")
for item in items[:5]:
    print(item["id"], item["detected_at"], item["ingestion_status"])
PY
```

For a newly registered device, the expected count is `0`.

## Phase 3 — verify the Pi clock, Hailo-8, and temperature

API timestamps depend on the Pi clock. Run:

```bash
date --iso-8601=seconds
timedatectl status
```

Require `System clock synchronized: yes`. If it is not synchronized, restore
network time before continuing:

```bash
sudo timedatectl set-ntp true
timedatectl status
```

Identify the accelerator:

```bash
hailortcli fw-control identify
```

It must identify **Hailo-8 / HAILO8**, not Hailo-8L.

Check Pi temperature and throttling:

```bash
vcgencmd measure_temp
vcgencmd get_throttled
```

`get_throttled=0x0` is the healthy result. Stop and fix cooling or power if
throttling is reported.

Run the repository's full hardware check:

```bash
.venv/bin/python scripts/check_hardware.py
```

Every line must start with `[ok]`.

## Phase 4 — verify the camera and run inference without the API

List the cameras:

```bash
rpicam-hello --list-cameras
```

Require the IMX296 camera at index `0`.

Show a preview for manual focus and framing. Press Ctrl+C when finished:

```bash
rpicam-hello --timeout 0
```

Capture one frame through the same Picamera2 adapter used by the application:

```bash
.venv/bin/python scripts/check_camera.py \
  --camera-config config/global-shutter.sample.yaml
```

Expected resolution:

```text
resolution=1456x1088
```

Run the complete diagnostic. It checks the platform, camera, both compiled
models, Hailo execution, and ten live frames. It does not start the uploader:

```bash
./diagnose.sh --camera global-shutter
```

Then run a 100-frame local inference smoke with uniquely named local outputs:

```bash
export RW_LOCAL_RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p results
./start.sh \
  --camera global-shutter \
  --max-frames 100 \
  --no-preview \
  --no-record \
  --jsonl "results/${RW_LOCAL_RUN_ID}-local.jsonl" \
  --run-manifest "results/${RW_LOCAL_RUN_ID}-manifest.json"
```

Inspect only the local artifacts:

```bash
wc -l "results/${RW_LOCAL_RUN_ID}-local.jsonl"
.venv/bin/python -m json.tool \
  "results/${RW_LOCAL_RUN_ID}-manifest.json" | less
```

Press `q` to exit `less`. This phase can prove capture and inference, but the
sample camera configuration is uncalibrated and cannot produce upload-eligible
centimeter measurements.

## Phase 5 — choose and verify the location source

Use exactly one of the following options. Real GPS remains the normal runtime
default. The fixed test option is an RPi-only substitute for stationary tests;
it does not require an API or frontend change.

### Option A — NEO-M8N GPS

Set the serial defaults for this shell:

```bash
export ROADWATCH_GPS_PORT="${ROADWATCH_GPS_PORT:-/dev/serial0}"
export ROADWATCH_GPS_BAUD="${ROADWATCH_GPS_BAUD:-9600}"
ls -l "$ROADWATCH_GPS_PORT"
groups
```

The current user must be able to read the serial device. If access is denied,
add the current user to `dialout`, then log out and back in before retrying:

```bash
sudo usermod -aG dialout "$USER"
```

Move the GPS antenna outdoors with a clear view of the sky. Run this 60-second
check; it deliberately does not print latitude or longitude:

```bash
.venv/bin/python - <<'PY'
import os
import time
import serial
from pothole_runtime.gps import parse_gga, parse_rmc

port = os.environ.get("ROADWATCH_GPS_PORT", "/dev/serial0")
baud = int(os.environ.get("ROADWATCH_GPS_BAUD", "9600"))
deadline = time.monotonic() + 60
valid = None
errors = 0

with serial.Serial(port, baud, timeout=1.0) as stream:
    while time.monotonic() < deadline:
        raw = stream.readline()
        if not raw:
            continue
        try:
            sentence = raw.decode("ascii", errors="strict").strip()
            now = time.monotonic()
            if sentence[3:6] == "GGA":
                fix = parse_gga(sentence, now)
            elif sentence[3:6] == "RMC":
                fix = parse_rmc(sentence, now)
            else:
                continue
            if fix.valid:
                valid = fix
                break
        except (UnicodeError, ValueError, IndexError):
            errors += 1

if valid is None:
    raise SystemExit(f"FAIL: no valid GPS fix in 60 seconds; parse_errors={errors}")
print(
    "PASS: valid GPS fix; "
    f"quality={valid.quality} satellites={valid.satellite_count} "
    f"hdop={valid.hdop} parse_errors={errors}"
)
PY
```

Require `PASS: valid GPS fix`. The headless pipeline accepts only a fix within
two seconds of the selected camera frame, so the GPS must remain connected and
outdoors during the real canary.

Require normal GPS mode explicitly:

```bash
export ROADWATCH_LOCATION_SOURCE=gps
unset ROADWATCH_FIXED_LOCATION_CONFIRM
```

### Option B — fixed test locations without a GPS module

Use this option only for the controlled test session on San Lorenzo Ruiz Road.
It bypasses `/dev/serial0` and assigns the next point to every finalized
pothole event. Event 11 wraps to point 1. Restarting the program restarts the
sequence at point 1.

The ten hardcoded points are OpenStreetMap centerline vertices on San Lorenzo
Ruiz Road's Magang-side segment:

| Point | Latitude | Longitude |
|---:|---:|---:|
| 1 | 14.1007621 | 122.9548663 |
| 2 | 14.0992907 | 122.9523167 |
| 3 | 14.0978566 | 122.9500561 |
| 4 | 14.0962851 | 122.9478188 |
| 5 | 14.0943860 | 122.9453363 |
| 6 | 14.0922712 | 122.9429337 |
| 7 | 14.0904754 | 122.9411534 |
| 8 | 14.0886116 | 122.9392736 |
| 9 | 14.0862484 | 122.9369127 |
| 10 | 14.0843759 | 122.9348591 |

Enable the safety-gated mode in the current terminal:

```bash
export ROADWATCH_LOCATION_SOURCE=fixed_test
export ROADWATCH_FIXED_LOCATION_CONFIRM=SAN_LORENZO_RUIZ_TEST_ONLY
```

Validate the provider without starting the camera or contacting the API:

```bash
.venv/bin/python - <<'PY'
import os
from pothole_runtime.headless import build_location_resources

provider, reader, stream = build_location_resources(os.environ)
assert reader is None
assert stream is None
fix = provider.closest(0.0)
assert fix.quality == 6
assert fix.accuracy_m == 10.0
print("PASS: fixed test location mode is enabled; first point is ready")
PY
```

Do not add these two settings permanently to the protected production
credential file. Export them for each controlled test session. Uploaded
records use `gps_quality=valid`, `accuracy_m=10`, and omit satellite count and
HDOP so they are not represented as physical GPS readings.

## Phase 6 — calibrate the final camera installation

Skip this phase only if this exact camera, lens focus, 1456x1088 resolution,
mount height, and pose already have a validated calibration YAML. Moving the
camera or changing focus invalidates the old calibration.

The commands below assume a checkerboard with 9 by 6 **interior corners**.
Measure one checker square; do not assume it is 25 mm.

Create a protected calibration location outside Git:

```bash
export RW_CALIBRATION_ROOT="/home/axiom/.config/roadwatch/calibration"
install -d -m 700 "$RW_CALIBRATION_ROOT"
export RW_CALIBRATION_RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
export RW_CALIBRATION_VIEWS="${RW_CALIBRATION_ROOT}/${RW_CALIBRATION_RUN_ID}-views"
export RW_CALIBRATION_FILE="${RW_CALIBRATION_ROOT}/${RW_CALIBRATION_RUN_ID}-imx296.yaml"
```

Capture 20 varied checkerboard views:

```bash
.venv/bin/python calibration/capture_checkerboard.py \
  --camera-config config/global-shutter.sample.yaml \
  --output "$RW_CALIBRATION_VIEWS" \
  --columns 9 \
  --rows 6 \
  --count 20
```

Move and tilt the board across the full image between captures. The command
finishes only after it has saved 20 valid, sufficiently different views.

Enter the measured installation values when prompted:

```bash
read -rp "Checker square size in millimeters: " RW_SQUARE_SIZE_MM
read -rp "Camera lens height above the road in meters: " RW_CAMERA_HEIGHT_M
read -rp "Downward camera pitch in degrees: " RW_CAMERA_PITCH_DEG
read -rp "Camera roll in degrees: " RW_CAMERA_ROLL_DEG
read -rp "Camera yaw in degrees: " RW_CAMERA_YAW_DEG
```

Solve the calibration. Adjust the three note strings if they do not describe
the installation:

```bash
.venv/bin/python calibration/calibrate_camera.py \
  --images "$RW_CALIBRATION_VIEWS" \
  --camera-config config/global-shutter.sample.yaml \
  --columns 9 \
  --rows 6 \
  --square-size-mm "$RW_SQUARE_SIZE_MM" \
  --camera-height-m "$RW_CAMERA_HEIGHT_M" \
  --pitch-deg "$RW_CAMERA_PITCH_DEG" \
  --roll-deg "$RW_CAMERA_ROLL_DEG" \
  --yaw-deg "$RW_CAMERA_YAW_DEG" \
  --stabilization off \
  --lens-notes "IMX296 lens, no digital crop" \
  --focus-notes "locked focus" \
  --mount-notes "rpi-axiom-field-test-01 rigid field mount" \
  --output "$RW_CALIBRATION_FILE"
```

The command prints an RMS reprojection error and a calibration ID. Validate
that the file has the expected identity and camera properties:

```bash
.venv/bin/python - "$RW_CALIBRATION_FILE" <<'PY'
import sys
from pathlib import Path
import yaml

path = Path(sys.argv[1])
data = yaml.safe_load(path.read_text(encoding="utf-8"))
assert data["calibrated"] is True
assert data["camera_kind"] == "global-shutter"
assert data["camera_device"] == "0"
assert data["capture_resolution"] == [1456, 1088]
assert data["calibration_id"].startswith("sha256:")
assert len(data["calibration_id"]) == 71
print("calibration_file=", path)
print("calibration_id=", data["calibration_id"])
print("reprojection_error_pixels=", data["reprojection_error"])
PY
```

Create a protected camera configuration that points at this calibration:

```bash
export RW_CAMERA_CONFIG="${RW_CALIBRATION_ROOT}/${RW_CALIBRATION_RUN_ID}-camera.yaml"
test ! -e "$RW_CAMERA_CONFIG"
umask 077
sed "s|calibration: null|calibration: \"$RW_CALIBRATION_FILE\"|" \
  config/global-shutter.sample.yaml > "$RW_CAMERA_CONFIG"
chmod 600 "$RW_CAMERA_CONFIG" "$RW_CALIBRATION_FILE"
```

Load the generated calibration ID and model release ID into this shell:

```bash
export ROADWATCH_CALIBRATION_VERSION="$(.venv/bin/python -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["calibration_id"])' "$RW_CALIBRATION_FILE")"
export ROADWATCH_SEGMENTATION_VERSION="20260824-platform-trial"
export ROADWATCH_DEPTH_VERSION="20260824-platform-trial"
export ROADWATCH_SURFACE_TYPE="unknown"
```

Verify the calibrated configuration with ten local frames. This still does not
start the API uploader:

```bash
./diagnose.sh \
  --camera global-shutter \
  --camera-config "$RW_CAMERA_CONFIG"
```

Before relying on centimeter measurements, compare the reported measurements
against known physical dimensions in the field. A successful mathematical
calibration alone does not prove field accuracy.

### Temporary synthetic calibration for this integration test only

If bright conditions prevent checkerboard capture, the approved Mirage G4
integration-test substitute is installed at:

```text
/home/axiom/.config/roadwatch/calibration/synthetic-test-imx296-6mm-mirage-g4-v1.yaml
/home/axiom/.config/roadwatch/calibration/synthetic-test-imx296-6mm-mirage-g4-v1-camera.yaml
```

It assumes an IMX296 at 1456x1088, a nominal 6 mm lens, 1.30 m lens height,
14.5742 degrees downward pitch, zero roll/yaw, and zero lens distortion. Its
reprojection error is deliberately `999.0` to identify that no checkerboard
solve occurred. It allows pipeline integration testing only. Area, diameter,
and depth can be substantially inaccurate.

Skip the checkerboard capture and solve commands only for this controlled
test. Load the protected paths and a visibly synthetic API label:

```bash
export RW_CALIBRATION_FILE="/home/axiom/.config/roadwatch/calibration/synthetic-test-imx296-6mm-mirage-g4-v1.yaml"
export RW_CAMERA_CONFIG="/home/axiom/.config/roadwatch/calibration/synthetic-test-imx296-6mm-mirage-g4-v1-camera.yaml"
export ROADWATCH_CALIBRATION_VERSION="synthetic-test-imx296-6mm-mirage-g4-v1"
export ROADWATCH_SEGMENTATION_VERSION="20260824-platform-trial"
export ROADWATCH_DEPTH_VERSION="20260824-platform-trial"
export ROADWATCH_SURFACE_TYPE="unknown"
```

Validate the installed file without printing sensitive configuration:

```bash
.venv/bin/python - "$RW_CALIBRATION_FILE" <<'PY'
import sys
from pathlib import Path
import yaml

path = Path(sys.argv[1])
data = yaml.safe_load(path.read_text(encoding="utf-8"))
assert data["calibrated"] is True
assert data["camera_kind"] == "global-shutter"
assert data["capture_resolution"] == [1456, 1088]
assert data["reprojection_error"] == 999.0
assert "SYNTHETIC TEST ONLY" in data["mount_notes"]
print("PASS: synthetic integration-test calibration is selected")
print("calibration_id=", data["calibration_id"])
PY
```

Then run the same local diagnostic used for a real calibration:

```bash
./diagnose.sh \
  --camera global-shutter \
  --camera-config "$RW_CAMERA_CONFIG"
```

Do not add these paths or labels permanently to `production.env`. Replace the
synthetic files with a real checkerboard calibration before evaluating metric
accuracy or collecting real road data.

## Phase 7 — inspect the local queue before enabling uploads

The headless uploader will retry any old event in `ready` state when it starts.
Inspect the queue before the canary:

```bash
.venv/bin/python - <<'PY'
import os
import sqlite3
from pathlib import Path

db = Path(os.environ["ROADWATCH_STATE_DIR"]) / "events.sqlite3"
if not db.exists():
    print("queue_database=not_created")
    print("ready_or_uploading=0")
    raise SystemExit(0)

with sqlite3.connect(db) as connection:
    rows = connection.execute(
        "SELECT state, COUNT(*) FROM events GROUP BY state ORDER BY state"
    ).fetchall()
for state, count in rows:
    print(f"{state}={count}")
active = sum(count for state, count in rows if state in {"ready", "uploading"})
print(f"ready_or_uploading={active}")
if active:
    raise SystemExit("STOP: old events could upload when headless mode starts")
PY
```

Require `ready_or_uploading=0`. Do not delete old records merely to make this
check pass. Investigate them first.

Verify all required canary variables without printing the device key:

```bash
test -n "$ROADWATCH_DEVICE_API_KEY"
test -n "$ROADWATCH_CALIBRATION_VERSION"
test -r "$RW_CAMERA_CONFIG"
test -r "$RW_CALIBRATION_FILE"
printf 'api=%s\ndevice=%s\ncamera_config=%s\ncalibration_id=%s\ngps=%s@%s\n' \
  "$ROADWATCH_API_URL" \
  "$ROADWATCH_DEVICE_ID" \
  "$RW_CAMERA_CONFIG" \
  "$ROADWATCH_CALIBRATION_VERSION" \
  "$ROADWATCH_GPS_PORT" \
  "$ROADWATCH_GPS_BAUD"
```

When using fixed test mode, replace that final `printf` check with:

```bash
test "$ROADWATCH_LOCATION_SOURCE" = "fixed_test"
test "$ROADWATCH_FIXED_LOCATION_CONFIRM" = \
  "SAN_LORENZO_RUIZ_TEST_ONLY"
printf 'api=%s\ndevice=%s\ncamera_config=%s\ncalibration_id=%s\nlocation_source=%s\n' \
  "$ROADWATCH_API_URL" \
  "$ROADWATCH_DEVICE_ID" \
  "$RW_CAMERA_CONFIG" \
  "$ROADWATCH_CALIBRATION_VERSION" \
  "$ROADWATCH_LOCATION_SOURCE"
```

Run the API preflight once more:

```bash
.venv/bin/python scripts/preflight_api_connection.py
```

Stop unless it reports `"ok": true`.

## Phase 8 — run one real production canary

**This phase can upload real image evidence, measurement data, and GPS
coordinates to the production API.** Complete it only in an approved test
location.

Use a scene with one target. Start with the target visible, then move past it
so the tracker can finalize the event. When using real GPS, keep its antenna
outdoors. When using fixed test mode, confirm the two fixed-mode exports are
still present in Terminal 1 before starting.

First, in **Terminal 2**, load the production configuration and start the
local-ledger monitor. The monitor remembers existing delivered records and
will pass only when a new one appears:

```bash
cd /home/axiom/pothole-rpi-hailo8
set -a
. /home/axiom/.config/roadwatch/production.env
set +a
.venv/bin/python - <<'PY'
import os
import sqlite3
import time
from pathlib import Path

db = Path(os.environ["ROADWATCH_STATE_DIR"]) / "events.sqlite3"

def delivered_ids():
    if not db.exists():
        return set()
    with sqlite3.connect(db, timeout=5) as connection:
        return {
            row[0]
            for row in connection.execute(
                "SELECT server_detection_id FROM events "
                "WHERE state='delivered' AND server_detection_id IS NOT NULL"
            )
        }

baseline = delivered_ids()
print(
    f"monitor_ready: existing_delivered={len(baseline)}; "
    "start Terminal 1 now",
    flush=True,
)
deadline = time.monotonic() + 300
last_rows = None

while time.monotonic() < deadline:
    if db.exists():
        try:
            with sqlite3.connect(db, timeout=5) as connection:
                rows = connection.execute(
                    "SELECT state, COUNT(*) FROM events GROUP BY state ORDER BY state"
                ).fetchall()
                delivered = connection.execute(
                    "SELECT client_event_id, server_detection_id "
                    "FROM events WHERE state='delivered' "
                    "ORDER BY acknowledged_at DESC"
                ).fetchall()
            if rows != last_rows:
                print("states:", dict(rows), flush=True)
                last_rows = rows
            new_rows = [row for row in delivered if row[1] not in baseline]
            if new_rows:
                print("latest_new_delivered:", new_rows[0], flush=True)
                print("PASS: a new event is locally acknowledged as delivered")
                break
        except sqlite3.OperationalError:
            pass
    time.sleep(2)
else:
    raise SystemExit("No new delivered event observed within 300 seconds")
PY
```

Wait until Terminal 2 prints `monitor_ready`. Then, in **Terminal 1**, load the
same variables if this is a new shell:

```bash
cd /home/axiom/pothole-rpi-hailo8
set -a
. /home/axiom/.config/roadwatch/production.env
set +a
export ROADWATCH_GPS_PORT="${ROADWATCH_GPS_PORT:-/dev/serial0}"
export ROADWATCH_GPS_BAUD="${ROADWATCH_GPS_BAUD:-9600}"
export ROADWATCH_SEGMENTATION_VERSION="20260824-platform-trial"
export ROADWATCH_DEPTH_VERSION="20260824-platform-trial"
export ROADWATCH_SURFACE_TYPE="unknown"
```

For the no-GPS stationary test, replace the two GPS exports above with:

```bash
export ROADWATCH_LOCATION_SOURCE=fixed_test
export ROADWATCH_FIXED_LOCATION_CONFIRM=SAN_LORENZO_RUIZ_TEST_ONLY
```

Restore the calibration variables from the paths created in Phase 6. Replace
the two values below with the paths printed during that phase:

```bash
export RW_CAMERA_CONFIG="/home/axiom/.config/roadwatch/calibration/<CALIBRATION_RUN_ID>-camera.yaml"
export RW_CALIBRATION_FILE="/home/axiom/.config/roadwatch/calibration/<CALIBRATION_RUN_ID>-imx296.yaml"
export ROADWATCH_CALIBRATION_VERSION="$(.venv/bin/python -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["calibration_id"])' "$RW_CALIBRATION_FILE")"
```

Start a bounded 900-frame, headless, no-video session:

```bash
./start-headless.sh \
  --camera global-shutter \
  --camera-config "$RW_CAMERA_CONFIG" \
  --max-frames 900 \
  --no-preview \
  --no-record
```

The `--max-frames 900` bound makes the process stop automatically. You may
also press Ctrl+C after the first event is delivered.

When Terminal 2 reports `PASS`, immediately press Ctrl+C in Terminal 1 if it is
still running. The local state meanings are:

- `delivered`: the API returned a server detection ID.
- `ready`: waiting to upload or retrying a temporary error.
- `uploading`: currently being submitted.
- `review`: not upload-eligible or rejected permanently. Common causes are no
  fresh GPS fix, no calibrated metric measurement, or a validation error.

## Phase 9 — verify the uploaded record locally and through the API

In either terminal, reload the production environment if necessary:

```bash
cd /home/axiom/pothole-rpi-hailo8
set -a
. /home/axiom/.config/roadwatch/production.env
set +a
```

Show the latest delivered local record without exposing the device key or
coordinates:

```bash
.venv/bin/python - <<'PY'
import os
import sqlite3
from pathlib import Path

db = Path(os.environ["ROADWATCH_STATE_DIR"]) / "events.sqlite3"
with sqlite3.connect(db) as connection:
    connection.row_factory = sqlite3.Row
    row = connection.execute(
        "SELECT client_event_id, scene_id, state, retry_count, last_error, "
        "server_detection_id, created_at, acknowledged_at, evidence_path "
        "FROM events WHERE state='delivered' "
        "ORDER BY acknowledged_at DESC LIMIT 1"
    ).fetchone()
if row is None:
    raise SystemExit("No delivered local event was found")
for key in row.keys():
    print(f"{key}={row[key]}")
PY
```

Require `state=delivered` and a non-empty `server_detection_id`.

Fetch the server record using that ID. This endpoint is currently public and
does not require the operator or device key:

```bash
.venv/bin/python - <<'PY'
import os
import sqlite3
from pathlib import Path
import requests

db = Path(os.environ["ROADWATCH_STATE_DIR"]) / "events.sqlite3"
with sqlite3.connect(db) as connection:
    row = connection.execute(
        "SELECT server_detection_id FROM events "
        "WHERE state='delivered' ORDER BY acknowledged_at DESC LIMIT 1"
    ).fetchone()
if row is None or not row[0]:
    raise SystemExit("No delivered server detection ID found")

detection_id = row[0]
response = requests.get(
    os.environ["ROADWATCH_API_URL"].rstrip("/") + f"/detections/{detection_id}",
    timeout=(5, 20),
)
response.raise_for_status()
item = response.json()
print("id=", item["id"])
print("device_id=", item["device_id"])
print("client_event_id=", item["client_event_id"])
print("detected_at=", item["detected_at"])
print("ingestion_status=", item["ingestion_status"])
print("measurement_status=", item["measurement_status"])
print("recommendation_status=", item["recommendation_status"])
print("surface_type=", item["surface_type"])
print("gps_quality=", item["gps_quality"])
print("satellite_count=", item["satellite_count"])
print("has_image_ref=", bool(item.get("image_ref")))
print("has_measurement=", item.get("info") is not None)
assert item["device_id"] == os.environ["ROADWATCH_DEVICE_ID"]
assert item["ingestion_status"] == "accepted"
PY
```

Finally, list all server detections for this registered device:

```bash
.venv/bin/python - <<'PY'
import os
import requests

response = requests.get(
    os.environ["ROADWATCH_API_URL"].rstrip("/") + "/detections",
    params={"device_id": os.environ["ROADWATCH_DEVICE_ID"], "limit": 100},
    timeout=(5, 20),
)
response.raise_for_status()
items = response.json()
print(f"device_api_detections_after={len(items)}")
for item in items:
    print(
        item["id"], item["detected_at"], item["ingestion_status"],
        item["measurement_status"], item["recommendation_status"]
    )
PY
```

For the first successful canary, the new device's count should change from
`0` to `1`.

Keep the SQLite ledger and evidence JPEG until the server record has been
confirmed:

```bash
find "$ROADWATCH_STATE_DIR" -maxdepth 2 -type f -printf '%M %s %p\n'
```

Do not delete the state directory as part of testing.

## If no event uploads

Stop the headless process with Ctrl+C, then inspect the latest local event:

```bash
.venv/bin/python - <<'PY'
import os
import sqlite3
from pathlib import Path

db = Path(os.environ["ROADWATCH_STATE_DIR"]) / "events.sqlite3"
if not db.exists():
    raise SystemExit("No ledger exists: headless mode did not create an event")
with sqlite3.connect(db) as connection:
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT client_event_id, state, retry_count, last_error, "
        "server_detection_id, created_at FROM events "
        "ORDER BY created_at DESC LIMIT 10"
    ).fetchall()
if not rows:
    raise SystemExit("Ledger exists, but no pothole track was finalized")
for row in rows:
    print(dict(row))
PY
```

Use this interpretation:

| Result | Meaning | Next action |
|---|---|---|
| No ledger | Startup failed before event storage | Read Terminal 1's error and rerun Phases 3–7 |
| Empty ledger | No track was finalized | Improve framing/lighting and keep one target visible for at least three frames, then move past it |
| `review` with missing/invalid measurement | Calibration or model measurement was not valid | Recheck Phase 6 and validate against known dimensions |
| `review` with GPS-related fields absent | No fix was close enough to the camera frame | Move outdoors and rerun Phase 5 |
| `review` with `HTTP 4xx` | API rejected the payload | Preserve the ledger and report `last_error` |
| `ready` with network/`5xx` error | Temporary API/network failure | Restore connectivity; the next headless start retries it |
| `ready` after `401` | Device authentication failed and uploader paused | Stop; do not register another device until the stored key and device status are checked |
| `delivered` | API acknowledged the record | Complete Phase 9 |

Never paste the device API key into a chat, ticket, screenshot, command-line
argument, frontend code, Git file, or test report.

## Short repeat-test checklist

After the first complete test, use this abbreviated sequence for later bounded
field sessions:

```bash
cd /home/axiom/pothole-rpi-hailo8
set -a
. /home/axiom/.config/roadwatch/production.env
set +a
export ROADWATCH_GPS_PORT="${ROADWATCH_GPS_PORT:-/dev/serial0}"
export ROADWATCH_GPS_BAUD="${ROADWATCH_GPS_BAUD:-9600}"
export ROADWATCH_SEGMENTATION_VERSION="20260824-platform-trial"
export ROADWATCH_DEPTH_VERSION="20260824-platform-trial"
export ROADWATCH_SURFACE_TYPE="unknown"
export RW_CAMERA_CONFIG="/home/axiom/.config/roadwatch/calibration/<CALIBRATION_RUN_ID>-camera.yaml"
export RW_CALIBRATION_FILE="/home/axiom/.config/roadwatch/calibration/<CALIBRATION_RUN_ID>-imx296.yaml"
export ROADWATCH_CALIBRATION_VERSION="$(.venv/bin/python -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["calibration_id"])' "$RW_CALIBRATION_FILE")"
.venv/bin/python scripts/preflight_api_connection.py
./diagnose.sh --camera global-shutter --camera-config "$RW_CAMERA_CONFIG"
./start-headless.sh --camera global-shutter \
  --camera-config "$RW_CAMERA_CONFIG" \
  --max-frames 900 --no-preview --no-record
```

For a no-GPS repeat test, replace the two GPS exports in the abbreviated
sequence with:

```bash
export ROADWATCH_LOCATION_SOURCE=fixed_test
export ROADWATCH_FIXED_LOCATION_CONFIRM=SAN_LORENZO_RUIZ_TEST_ONLY
```

Replace `<CALIBRATION_RUN_ID>` with the real ID portion of the filenames. Do
not reuse the calibration after changing the camera, lens, focus, resolution,
mount height, or pose.


  set -euo pipefail

  cd /home/axiom/pothole-rpi-hailo8

  set -a
  . /home/axiom/.config/roadwatch/production.env
  set +a

  export ROADWATCH_LOCATION_SOURCE=fixed_test
  export ROADWATCH_FIXED_LOCATION_CONFIRM=SAN_LORENZO_RUIZ_TEST_ONLY

  export ROADWATCH_SEGMENTATION_VERSION=20260824-platform-trial
  export ROADWATCH_DEPTH_VERSION=20260824-platform-trial
  export ROADWATCH_SURFACE_TYPE=unknown

  RW_CAL_DIR=/home/axiom/.config/roadwatch/calibration
  RW_CAL_NAME=synthetic-test-imx296-6mm-mirage-g4-v1

  export RW_CALIBRATION_FILE="$RW_CAL_DIR/$RW_CAL_NAME.yaml"
  export RW_CAMERA_CONFIG="$RW_CAL_DIR/$RW_CAL_NAME-camera.yaml"
  export ROADWATCH_CALIBRATION_VERSION="$RW_CAL_NAME"

  test -r "$RW_CALIBRATION_FILE"
  test -r "$RW_CAMERA_CONFIG"

  printf 'Calibration files are readable.\n'

  .venv/bin/python scripts/preflight_api_connection.py

  RW_RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
  RW_JSONL="results/$RW_RUN_ID-headless.jsonl"
  RW_MANIFEST="results/$RW_RUN_ID-manifest.json"

  mkdir -p results

  printf 'Starting RPi program.\n'
  printf 'JSONL: %s\n' "$RW_JSONL"
  printf 'Manifest: %s\n' "$RW_MANIFEST"

  ./start-headless.sh \
    --camera global-shutter \
    --camera-config "$RW_CAMERA_CONFIG" \
    --max-frames 0 \
    --no-preview \
    --no-record \
    --jsonl "$RW_JSONL" \
    --run-manifest "$RW_MANIFEST"

  printf 'RPi session finished.\n'
  )
# Pothole measurement on Raspberry Pi 5, Hailo-8, and IMX296

> **Delivery state: inference-ready trial bundle.** This ZIP includes a
> validated two-model Hailo model set at `models/hailo/current`, so no Colab
> compilation or model installation is needed for the first run. The embedded
> model set is a trial release, not proof of field accuracy or production
> readiness.

This guide targets a Raspberry Pi 5 running 64-bit Raspberry Pi OS Trixie,
the 26-TOPS Raspberry Pi AI HAT+ (Hailo-8), and the Raspberry Pi Global Shutter
Camera (IMX296). Segmentation runs on every frame and YOLO26 depth runs every
second frame by default. There is no silent CPU fallback.

## 1. Assemble the hardware while powered off

Shut the Pi down and remove power before fitting the AI HAT+ to the PCIe
connector and GPIO header. Follow its installation guide, use the supplied
spacers, and never work on an energized board. Fit an Active Cooler and use an
adequate Raspberry Pi 5 power supply before sustained inference.

With the Pi still powered off, connect the Global Shutter Camera ribbon cable.
Check connector orientation, mount the camera rigidly, set and lock lens focus,
then power on. The release configuration uses Picamera2 camera index `0` at
1456 by 1088. Never attach or reseat the CSI cable while powered.

Physical hardware is a release gate: this bundle cannot prove correct AI HAT+
seating, a Hailo-8 (rather than Hailo-8L), camera enumeration, focus, cable
orientation, cooling, available power, or on-device inference. Stop and fix a
failed physical check before continuing.

## 2. Update Raspberry Pi OS, unpack, and install

Start from a fresh 64-bit Raspberry Pi OS **Trixie** installation. Update its
firmware and packages before unpacking the trial bundle:

```sh
sudo apt update
sudo apt full-upgrade -y
sudo rpi-eeprom-update -a
sudo reboot
```

After the reboot, unpack the bundle and install its dependencies:

```sh
unzip pothole-rpi5-hailo8-imx296-trial.zip
cd pothole-rpi-hailo8
./setup.sh
sudo reboot
```

`setup.sh` verifies Linux/aarch64, Raspberry Pi 5, Raspberry Pi OS, and Trixie
before installing `hailo-all`, Picamera2, rpicam-apps, system OpenCV, and the
pinned Python environment. Do not substitute a host-built environment.

## 3. Verify the accelerator and IMX296 camera

After the second reboot, run these checks in order:

```sh
hailortcli fw-control identify
rpicam-hello --list-cameras
rpicam-hello --timeout 0
./diagnose.sh --camera global-shutter
```

`hailortcli` must identify **Hailo-8 / HAILO8**, not Hailo-8L. The camera list
must show the IMX296 at index `0`; `rpicam-hello` must show a usable preview.
The diagnostic validates the embedded trial model set, captures a camera frame,
parses both HEFs, runs one inference per model, and processes 10 frames. It is
the final pre-run gate: resolve any failed stage instead of trying a live run.

The segmentation export was calibrated with `coco128-seg.yaml`. That model
calibration is not a field measurement calibration, and it does not establish
segmentation accuracy on local road scenes. Treat the trial output as a review
aid until it has been evaluated against representative, held-out data.

## 4. Run a bounded smoke test

First run 100 frames without a preview or recording:

```sh
./start.sh --camera global-shutter --max-frames 100 --no-preview --no-record \
  --jsonl results/imx296-smoke.jsonl \
  --run-manifest results/imx296-smoke-manifest.json
```

The JSONL file contains detections and provenance; the run manifest records the
camera, model-set identity, HEF checksums, and calibration status. Output paths
refuse overwrite, so choose new names for later runs.

## 5. Run a live preview

When the smoke test succeeds, start the live preview:

```sh
./start.sh --camera global-shutter \
  --jsonl results/imx296-live-001.jsonl \
  --run-manifest results/imx296-live-001-manifest.json
```

Press `q`, Escape, or Ctrl+C to exit. Add `--record results/imx296-live-001.avi`
only when you need annotated video; recording can reduce throughput. A zero
frame bound continues until you exit, while `--max-frames N` gives a repeatable
run.

## 6. Calibrate before using centimeter measurements

No camera metric calibration is included. The default IMX296 configuration is
intentionally uncalibrated: detections can be reported, but centimeter
measurements are suppressed. A valid calibration is tied to this camera,
1456x1088 capture size, lens focus, rigid mount, height, and pose. Recalibrate
after any of those change.

Capture checkerboard views and solve a separate calibration for this physical
installation:

```sh
./.venv/bin/python calibration/capture_checkerboard.py \
  --camera-config config/global-shutter.sample.yaml \
  --output calibration/imx296-1456x1088-views \
  --columns 9 --rows 6 --count 20

./.venv/bin/python calibration/calibrate_camera.py \
  --images calibration/imx296-1456x1088-views \
  --camera-config config/global-shutter.sample.yaml \
  --columns 9 --rows 6 --square-size-mm 25 \
  --camera-height-m 1.4 --pitch-deg 40 --roll-deg 0 --yaw-deg 0 \
  --stabilization off --lens-notes "IMX296 lens, no digital crop" \
  --focus-notes "locked focus" --mount-notes "IMX296 field mount" \
  --output calibration/imx296-1456x1088.yaml
```

Copy `config/global-shutter.sample.yaml`, set `camera.calibration` to the new
validated YAML, and use that copied configuration for metric runs. Do not edit
a published calibration file: its identity is checked at runtime. Validate
field measurements against known dimensions before operational use.

## 7. Monitor thermal and field-release gates

During sustained runs, keep the Active Cooler fitted, maintain adequate power,
and monitor temperature and throttling:

```sh
vcgencmd measure_temp
vcgencmd get_throttled
hailortcli fw-control identify
```

Before any field release, verify on the physical Pi: sustained thermals and
throughput; Hailo utilization; IMX296 focus and framing; segmentation and depth
accuracy against representative road scenes; and calibrated metric accuracy
against known pothole dimensions. These gates are not passed by installation,
diagnostics, host-side tests, or the trial model manifest alone.

## 8. Integration seam

The JSONL and run manifest remain the diagnostic record for the headless/API
integration. Event delivery preserves model provenance, calibration status,
measurement warnings, and the same physical release gates.

## 9. Run the RoadWatch headless event service

The event-driven integration is now available through `start-headless.sh`. It
keeps camera inference independent from networking, confirms each pothole over
three frames, supports multiple simultaneous tracks, associates the closest
NEO-M8N fix, writes an annotated JPEG and payload to a crash-safe SQLite queue,
and retries the authenticated multipart API request in the background.

Install the updated pinned requirements, copy the environment template, and
set the API URL and device key issued by the RoadWatch API:

```sh
./.venv/bin/pip install -r requirements.txt
cp config/roadwatch.env.example config/roadwatch.env
set -a
. config/roadwatch.env
set +a
./start-headless.sh --camera-config config/my-calibrated-camera.yaml
```

No preview or continuous video is enabled by this entrypoint. Ready events are
stored under `ROADWATCH_STATE_DIR`; events missing a valid nearby GPS fix or a
calibrated metric measurement are retained in local `review` state and are not
uploaded. HTTP timeouts, `429`, and `5xx` responses retry with bounded
exponential backoff. Validation errors move only that event to review, while a
`401` pauses the uploader until the device credential is corrected and the
service is restarted.

Host-side logic tests do not require camera, GPS, or Hailo hardware:

```sh
./.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
```

Field release still requires a calibrated camera, a real NEO-M8N outdoor fix,
and an end-to-end upload against the deployed API.

For the controlled Pi/API connection release procedure—including local contract
gates, staging-only smoke authorization, and the separately authorized
production canary—see [the Pi API connection runbook](docs/pi-api-connection-runbook.md).

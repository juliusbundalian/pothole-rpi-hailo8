# Camera calibration

Calibrate each camera installation separately. A DJI Action 4 UVC calibration
cannot be used for the global-shutter Picamera2 camera, and vice versa.

Capture views with the same camera YAML and exact resolution used by the
runtime. The capture command creates a new directory and only saves frames in
which OpenCV detects the requested interior checkerboard corners:

```sh
./.venv/bin/python calibration/capture_checkerboard.py \
  --camera-config config/dji-action4.sample.yaml \
  --output calibration/dji-1280x720-views --columns 9 --rows 6 --count 20
```

Move and tilt the board throughout the full frame. Capture at least 10 valid,
varied views; 20 or more is preferable. The automatic capture is
headless-friendly: it requires no preview or keypress, but after the first saved
view it accepts another only after both a minimum elapsed time and sufficient
corner displacement among the detected points. The defaults are 1 second and
12 pixels of mean corner displacement. If the board remains stationary, the
command keeps scanning and prints that it is waiting; move or tilt the board to
continue. The thresholds can be increased with `--minimum-interval-seconds` and
`--minimum-corner-displacement-px`. The destination is exclusive so a capture
session can never silently mix stale images with a new one.

Then solve and write a new calibration file:

```sh
./.venv/bin/python calibration/calibrate_camera.py \
  --images calibration/dji-1280x720-views \
  --camera-config config/dji-action4.sample.yaml \
  --columns 9 --rows 6 --square-size-mm 25 \
  --camera-height-m 1.4 --pitch-deg 40 --roll-deg 0 --yaw-deg 0 \
  --stabilization off --lens-notes "linear, no crop" \
  --focus-notes "fixed focus" --mount-notes "front bumper rig A" \
  --output calibration/dji-1280x720.yaml
```

`--stabilization` is required and must be `on` or `off`. Lens, focus, and mount
notes are required as well; use the explicit token `unknown` only when a value
cannot be determined. The output retains the established `CameraCalibration` fields and adds the
selected camera kind/device, exact capture resolution, lens/focus/mount notes,
stabilization state, and a SHA-256 calibration ID. Configure the resulting
file as the camera YAML's `calibration` value.

Calibration is invalid after any stabilization, crop, lens, focus, camera
mount, camera height, or camera pose change. Re-capture and solve a new file
after any such change; do not share a file between DJI and global-shutter
setups.

The calibrated image set is included in the calibration identity. Do not edit a
published calibration YAML: runtime validation recomputes the identity before
measurements and rejects any changed calibration-critical value. The setup
lock uses official PyPI releases, installs system OpenCV only through
`python3-opencv`, and still requires Pi 5 / Trixie / Hailo-8 hardware
validation after installation.

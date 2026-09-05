#!/usr/bin/env bash
set -euo pipefail

RW_PREVIEW_FLAG=--no-preview
if [[ "${1:-}" == "--preview" ]]; then
    RW_PREVIEW_FLAG=--preview
    shift
fi

RW_APP_DIR="${RW_APP_DIR:-/home/axiom/pothole-rpi-hailo8}"
RW_CONFIG_DIR="${RW_CONFIG_DIR:-/home/axiom/.config/roadwatch}"
RW_PRODUCTION_ENV="$RW_CONFIG_DIR/production.env"
RW_CAL_NAME=synthetic-test-imx296-6mm-mirage-g4-v1

if ! test -r "$RW_PRODUCTION_ENV"; then
    printf 'ERROR: production environment is missing or unreadable: %s\n' \
        "$RW_PRODUCTION_ENV" >&2
    exit 1
fi

cd "$RW_APP_DIR"

set -a
# shellcheck disable=SC1090
. "$RW_PRODUCTION_ENV"
set +a

export ROADWATCH_LOCATION_SOURCE=fixed_test
export ROADWATCH_FIXED_LOCATION_CONFIRM=SAN_LORENZO_RUIZ_TEST_ONLY
export ROADWATCH_SEGMENTATION_VERSION=20260824-platform-trial
export ROADWATCH_DEPTH_VERSION=20260824-platform-trial
export ROADWATCH_SURFACE_TYPE=concrete

export RW_CALIBRATION_FILE="$RW_CONFIG_DIR/calibration/$RW_CAL_NAME.yaml"
export RW_CAMERA_CONFIG="$RW_CONFIG_DIR/calibration/$RW_CAL_NAME-camera.yaml"
export ROADWATCH_CALIBRATION_VERSION="$RW_CAL_NAME"

if ! test -r "$RW_CALIBRATION_FILE" || ! test -r "$RW_CAMERA_CONFIG"; then
    printf 'ERROR: synthetic calibration files are missing or unreadable:\n' >&2
    printf '  %s\n  %s\n' "$RW_CALIBRATION_FILE" "$RW_CAMERA_CONFIG" >&2
    exit 1
fi

printf 'Calibration files are readable.\n'
.venv/bin/python scripts/preflight_api_connection.py --allow-offline

RW_RUN_ID="$(date -u +%Y%m%dT%H%M%S%NZ)-$$"
RW_JSONL="results/$RW_RUN_ID-headless.jsonl"
RW_MANIFEST="results/$RW_RUN_ID-manifest.json"
mkdir -p results

printf 'Starting continuous RPi program.\n'
printf 'JSONL: %s\n' "$RW_JSONL"
printf 'Manifest: %s\n' "$RW_MANIFEST"

exec ./start-headless.sh \
    --camera global-shutter \
    --camera-config "$RW_CAMERA_CONFIG" \
    --max-frames 0 \
    "$RW_PREVIEW_FLAG" \
    --no-record \
    --jsonl "$RW_JSONL" \
    --run-manifest "$RW_MANIFEST" "$@"

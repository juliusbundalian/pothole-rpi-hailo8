#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON="$SCRIPT_DIR/.venv/bin/python"
CAMERA="global-shutter"
RUNTIME_CONFIG="$SCRIPT_DIR/config/runtime.yaml"
CAMERA_CONFIG=""
MODEL_SET=""

TIMEOUT_COMMAND=$(command -v timeout || command -v gtimeout || true)
if [ -z "$TIMEOUT_COMMAND" ]; then
    echo "error: GNU timeout is required for bounded diagnostics" >&2
    exit 1
fi

usage() {
    echo "usage: $0 [--camera dji|global-shutter] [--runtime-config PATH] [--camera-config PATH] [--model-set PATH]"
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --camera)
            [ "$#" -ge 2 ] || { usage >&2; exit 2; }
            CAMERA=$2
            shift 2
            ;;
        --runtime-config)
            [ "$#" -ge 2 ] || { usage >&2; exit 2; }
            RUNTIME_CONFIG=$2
            shift 2
            ;;
        --camera-config)
            [ "$#" -ge 2 ] || { usage >&2; exit 2; }
            CAMERA_CONFIG=$2
            shift 2
            ;;
        --model-set)
            [ "$#" -ge 2 ] || { usage >&2; exit 2; }
            MODEL_SET=$2
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

case "$CAMERA" in
    dji)
        DEFAULT_CAMERA_CONFIG="$SCRIPT_DIR/config/dji-action4.sample.yaml"
        ;;
    global-shutter)
        DEFAULT_CAMERA_CONFIG="$SCRIPT_DIR/config/global-shutter.sample.yaml"
        ;;
    *)
        echo "error: --camera must be dji or global-shutter" >&2
        exit 2
        ;;
esac

if [ -z "$CAMERA_CONFIG" ]; then
    CAMERA_CONFIG=$DEFAULT_CAMERA_CONFIG
fi

cd "$SCRIPT_DIR"
"$TIMEOUT_COMMAND" 60 "$PYTHON" "$SCRIPT_DIR/scripts/check_hardware.py"
"$TIMEOUT_COMMAND" 60 "$PYTHON" "$SCRIPT_DIR/scripts/check_camera.py" --camera-config "$CAMERA_CONFIG"

DIAGNOSTIC_DIR=$(mktemp -d "${TMPDIR:-/tmp}/pothole-hailo8-diagnose.XXXXXX")
cleanup() {
    rm -rf -- "$DIAGNOSTIC_DIR"
}
trap cleanup EXIT HUP INT TERM
DIAGNOSTIC_JSONL="$DIAGNOSTIC_DIR/run.jsonl"
DIAGNOSTIC_MANIFEST="$DIAGNOSTIC_DIR/run-manifest.json"

if [ -n "$MODEL_SET" ]; then
    "$TIMEOUT_COMMAND" 180 "$PYTHON" "$SCRIPT_DIR/scripts/check_models.py" "$MODEL_SET"
    "$TIMEOUT_COMMAND" 300 "$PYTHON" -m pothole_runtime.app \
        --camera "$CAMERA" \
        --runtime-config "$RUNTIME_CONFIG" \
        --camera-config "$CAMERA_CONFIG" \
        --model-set "$MODEL_SET" \
        --jsonl "$DIAGNOSTIC_JSONL" \
        --run-manifest "$DIAGNOSTIC_MANIFEST" \
        --no-record \
        --max-frames 10 \
        --no-preview
else
    "$TIMEOUT_COMMAND" 180 "$PYTHON" "$SCRIPT_DIR/scripts/check_models.py" --runtime-config "$RUNTIME_CONFIG"
    "$TIMEOUT_COMMAND" 300 "$PYTHON" -m pothole_runtime.app \
        --camera "$CAMERA" \
        --runtime-config "$RUNTIME_CONFIG" \
        --camera-config "$CAMERA_CONFIG" \
        --jsonl "$DIAGNOSTIC_JSONL" \
        --run-manifest "$DIAGNOSTIC_MANIFEST" \
        --no-record \
        --max-frames 10 \
        --no-preview
fi

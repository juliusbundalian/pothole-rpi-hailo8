#!/bin/sh
# Install the Raspberry Pi 5 / Raspberry Pi OS Trixie Hailo-8 runtime.
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"

MODEL_FILE=${PROC_DEVICE_TREE_MODEL:-/proc/device-tree/model}
OS_RELEASE_FILE=${OS_RELEASE_FILE:-/etc/os-release}
RPI_ISSUE_FILE=${RPI_ISSUE_FILE:-/etc/rpi-issue}
VENV_DIR=${VENV_DIR:-.venv}

if [ "$(uname -s)" != "Linux" ]; then
    echo "error: this setup script must run on Linux" >&2
    exit 1
fi
if [ "$(uname -m)" != "aarch64" ]; then
    echo "error: this setup script requires 64-bit ARM (aarch64) on Raspberry Pi 5" >&2
    exit 1
fi
if [ ! -r "$MODEL_FILE" ] || ! grep -Fq "Raspberry Pi 5" "$MODEL_FILE"; then
    echo "error: this setup script requires the Raspberry Pi 5 family" >&2
    exit 1
fi
if [ ! -r "$RPI_ISSUE_FILE" ] || ! grep -Fq "Raspberry Pi" "$RPI_ISSUE_FILE"; then
    echo "error: this setup script requires a Raspberry Pi OS installation" >&2
    exit 1
fi
if [ ! -r "$OS_RELEASE_FILE" ]; then
    echo "error: cannot verify Raspberry Pi OS Trixie" >&2
    exit 1
fi
. "$OS_RELEASE_FILE"
if [ "${VERSION_CODENAME:-}" != "trixie" ]; then
    echo "error: this setup script requires Raspberry Pi OS Trixie" >&2
    exit 1
fi

if [ -e "$VENV_DIR" ]; then
    if [ ! -d "$VENV_DIR" ] || [ ! -f "$VENV_DIR/pyvenv.cfg" ] || \
        [ ! -r "$VENV_DIR/pyvenv.cfg" ] || [ ! -x "$VENV_DIR/bin/python" ] || \
        ! grep -Eq '^[[:space:]]*include-system-site-packages[[:space:]]*=[[:space:]]*true[[:space:]]*$' "$VENV_DIR/pyvenv.cfg"; then
        echo "error: existing $VENV_DIR is incompatible; remove and recreate it with --system-site-packages" >&2
        exit 1
    fi
    if ! "$VENV_DIR/bin/python" "$SCRIPT_DIR/scripts/verify_runtime.py" --preinstall; then
        echo "error: existing venv preinstall inspection failed; review the verifier error above, then repair or recreate it only with user action" >&2
        exit 1
    fi
fi

if [ "$(id -u)" -eq 0 ]; then
    apt_update() { apt update; }
    apt_install() { apt install "$@"; }
else
    SUDO=$(command -v sudo || true)
    if [ -z "$SUDO" ] || [ ! -x "$SUDO" ]; then
        echo "error: sudo is required when setup is not run as root" >&2
        exit 1
    fi
    apt_update() { "$SUDO" apt update; }
    apt_install() { "$SUDO" apt install "$@"; }
fi

apt_update
apt_install -y dkms hailo-all rpicam-apps python3-picamera2 python3-opencv python3-venv

if [ ! -e "$VENV_DIR" ]; then
    if [ "$VENV_DIR" = ".venv" ]; then
        python3 -m venv --system-site-packages .venv
    else
        python3 -m venv --system-site-packages "$VENV_DIR"
    fi
fi
"$VENV_DIR/bin/python" -m pip --version
"$VENV_DIR/bin/python" -m pip install --no-deps -r requirements-base.txt
"$VENV_DIR/bin/python" -m pip install --no-deps "ultralytics==8.4.115"
"$VENV_DIR/bin/python" "$SCRIPT_DIR/scripts/verify_runtime.py"

echo "Setup complete. Reboot before first Hailo use if the package installation updated its driver."
echo "After reboot, verify the accelerator with: hailortcli fw-control identify"

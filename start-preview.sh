#!/usr/bin/env bash
# Uses the same environment and test calibration as the production launcher.
set -euo pipefail
RW_SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$RW_SCRIPT_DIR/scripts/run_production_boot.sh" --preview "$@"

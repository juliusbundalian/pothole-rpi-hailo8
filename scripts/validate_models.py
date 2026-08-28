#!/usr/bin/env python3
"""Validate a compiled Hailo-8 model set."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


BUNDLE_ROOT = Path(__file__).resolve().parents[1]
if str(BUNDLE_ROOT) not in sys.path:
    sys.path.insert(0, str(BUNDLE_ROOT))

from pothole_runtime.model_manifest import load_and_validate_model_set


def _calibration_json(calibration: object) -> str:
    mapping = {
        "kind": getattr(calibration, "kind"),
        "dataset": getattr(calibration, "dataset"),
        "count": getattr(calibration, "count"),
        "selection_sha256": getattr(calibration, "selection_sha256"),
    }
    return json.dumps(mapping, sort_keys=True, separators=(",", ":"))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("MODEL_SET", type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    model_set = load_and_validate_model_set(args.MODEL_SET)
    print(f"model_set_id={model_set.model_set_id}")
    print(f"manifest={model_set.manifest_path}")
    print(f"segmentation={model_set.segmentation_dir}")
    print(f"segmentation_source_sha256={model_set.segmentation_source_sha256}")
    print(f"segmentation_hef_sha256={model_set.segmentation_hef_sha256}")
    print(f"depth={model_set.depth_dir}")
    print(f"depth_source_sha256={model_set.depth_source_sha256}")
    print(f"depth_hef_sha256={model_set.depth_hef_sha256}")
    print(f"release_status={model_set.release_status}")
    print(f"warning_codes={','.join(model_set.warnings)}")
    print(
        "segmentation_calibration="
        f"{_calibration_json(model_set.segmentation_calibration)}"
    )
    print(f"depth_calibration={_calibration_json(model_set.depth_calibration)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

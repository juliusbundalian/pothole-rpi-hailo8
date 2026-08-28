"""Construct a validated calibration from one immutable YAML byte snapshot."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING

import numpy as np

from .calibration_identity import (
    parse_calibration_yaml_bytes,
    verified_calibration_identity_from_mapping,
)

if TYPE_CHECKING:
    from .config import CameraConfig


def calibration_from_mapping(raw: Any) -> Any:
    """Adapter for the established schema without rereading its source path."""
    from pothole_analysis.calibration import CameraCalibration

    return CameraCalibration(
        image_width=int(raw["image_width"]),
        image_height=int(raw["image_height"]),
        camera_matrix=np.asarray(raw["camera_matrix"], dtype=float),
        distortion_coefficients=np.asarray(raw["distortion_coefficients"], dtype=float),
        reprojection_error=float(raw["reprojection_error"]),
        height_m=float(raw["height_m"]),
        pitch_deg=float(raw["pitch_deg"]),
        roll_deg=float(raw["roll_deg"]),
        yaw_deg=float(raw["yaw_deg"]),
        calibrated=bool(raw["calibrated"]),
        timestamp=str(raw["timestamp"]),
        config_version=int(raw["config_version"]),
    )


def load_calibration_snapshot(
    path: Path,
    config: "CameraConfig",
    *,
    read_bytes: Callable[[Path], bytes] | None = None,
) -> tuple[Any, str]:
    """Read once, verify once, and construct from the exact verified mapping."""
    reader = read_bytes or (lambda candidate: Path(candidate).read_bytes())
    try:
        raw = parse_calibration_yaml_bytes(reader(Path(path)))
    except OSError as exc:
        raise ValueError(f"could not read calibration YAML: {path}") from exc
    identity = verified_calibration_identity_from_mapping(
        raw,
        camera_kind=config.kind,
        camera_device=config.device,
        capture_resolution=config.capture_size,
    )
    return calibration_from_mapping(raw), identity

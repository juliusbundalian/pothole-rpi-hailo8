"""Validated camera calibration configuration."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any

import numpy as np
import yaml


@dataclass(frozen=True)
class CameraCalibration:
    image_width: int
    image_height: int
    camera_matrix: np.ndarray
    distortion_coefficients: np.ndarray
    reprojection_error: float
    height_m: float
    pitch_deg: float
    roll_deg: float
    yaw_deg: float
    calibrated: bool
    timestamp: str
    config_version: int

    def __post_init__(self) -> None:
        matrix = np.asarray(self.camera_matrix, dtype=float)
        distortion = np.asarray(self.distortion_coefficients, dtype=float).reshape(-1)
        object.__setattr__(self, "camera_matrix", matrix)
        object.__setattr__(self, "distortion_coefficients", distortion)
        if self.image_width <= 0 or self.image_height <= 0:
            raise ValueError("image dimensions must be positive")
        if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
            raise ValueError("camera_matrix must be a finite 3x3 matrix")
        if matrix[0, 0] <= 0 or matrix[1, 1] <= 0:
            raise ValueError("camera focal lengths must be positive")
        if not np.allclose(matrix[2], [0.0, 0.0, 1.0], atol=1e-9):
            raise ValueError("camera_matrix final row must be [0, 0, 1]")
        if distortion.size < 4 or not np.isfinite(distortion).all():
            raise ValueError("distortion_coefficients must contain at least four finite values")
        numeric = (
            self.reprojection_error,
            self.height_m,
            self.pitch_deg,
            self.roll_deg,
            self.yaw_deg,
        )
        if not all(math.isfinite(value) for value in numeric):
            raise ValueError("calibration values must be finite")
        if self.reprojection_error < 0:
            raise ValueError("reprojection_error cannot be negative")
        if self.height_m <= 0:
            raise ValueError("camera height must be positive")
        if self.config_version < 1:
            raise ValueError("config_version must be at least 1")

    @property
    def image_size(self) -> tuple[int, int]:
        return (self.image_width, self.image_height)

    @classmethod
    def from_yaml(cls, path: Path) -> "CameraCalibration":
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("camera calibration YAML must contain a mapping")
        try:
            return cls(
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
        except KeyError as exc:
            raise ValueError(f"missing camera calibration field: {exc.args[0]}") from exc

    def to_mapping(self) -> dict[str, Any]:
        return {
            "image_width": self.image_width,
            "image_height": self.image_height,
            "camera_matrix": self.camera_matrix.tolist(),
            "distortion_coefficients": self.distortion_coefficients.tolist(),
            "reprojection_error": self.reprojection_error,
            "height_m": self.height_m,
            "pitch_deg": self.pitch_deg,
            "roll_deg": self.roll_deg,
            "yaw_deg": self.yaw_deg,
            "calibrated": self.calibrated,
            "timestamp": self.timestamp,
            "config_version": self.config_version,
        }

    def to_yaml(self, path: Path) -> None:
        path.write_text(yaml.safe_dump(self.to_mapping(), sort_keys=False), encoding="utf-8")


"""Structured pothole measurements and explicit quality assessment."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from typing import Any

from .geometry import GeometryMeasurement, MeasurementSettings


@dataclass(frozen=True)
class PotholeMeasurement:
    timestamp: str
    pothole_id: int
    segmentation_confidence: float
    mask_area_pixels: int
    estimated_surface_area_cm2: float | None
    estimated_equivalent_diameter_cm: float | None
    estimated_robust_depth_cm: float | None
    estimated_maximum_depth_cm: float | None
    valid_depth_fraction: float | None
    road_sample_count: int | None
    road_plane_rms_cm: float | None
    calibration_status: str
    quality_status: str
    warnings: tuple[str, ...]

    @classmethod
    def from_geometry(
        cls,
        *,
        timestamp: datetime,
        pothole_id: int,
        segmentation_confidence: float,
        geometry: GeometryMeasurement,
        calibration_status: str,
        quality_status: str,
        warnings: tuple[str, ...],
    ) -> "PotholeMeasurement":
        return cls(
            timestamp=timestamp.isoformat().replace("+00:00", "Z"),
            pothole_id=pothole_id,
            segmentation_confidence=float(segmentation_confidence),
            mask_area_pixels=geometry.mask_pixels,
            estimated_surface_area_cm2=geometry.surface_area_cm2,
            estimated_equivalent_diameter_cm=geometry.equivalent_diameter_cm,
            estimated_robust_depth_cm=geometry.robust_depth_cm,
            estimated_maximum_depth_cm=geometry.maximum_depth_cm,
            valid_depth_fraction=geometry.valid_depth_fraction,
            road_sample_count=geometry.road_sample_count,
            road_plane_rms_cm=geometry.plane_rms_m * 100.0,
            calibration_status=calibration_status,
            quality_status=quality_status,
            warnings=tuple(warnings),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "pothole_id": self.pothole_id,
            "segmentation_confidence": self.segmentation_confidence,
            "mask_area_pixels": self.mask_area_pixels,
            "estimated_surface_area_cm2": self.estimated_surface_area_cm2,
            "estimated_equivalent_diameter_cm": self.estimated_equivalent_diameter_cm,
            "estimated_robust_depth_cm": self.estimated_robust_depth_cm,
            "estimated_maximum_depth_cm": self.estimated_maximum_depth_cm,
            "valid_depth_fraction": self.valid_depth_fraction,
            "road_sample_count": self.road_sample_count,
            "road_plane_rms_cm": self.road_plane_rms_cm,
            "calibration_status": self.calibration_status,
            "quality_status": self.quality_status,
            "warnings": list(self.warnings),
        }

    @classmethod
    def failure(
        cls,
        *,
        timestamp: datetime,
        pothole_id: int,
        segmentation_confidence: float,
        mask_area_pixels: int,
        calibration_status: str,
        warnings: tuple[str, ...],
    ) -> "PotholeMeasurement":
        return cls(
            timestamp=timestamp.isoformat().replace("+00:00", "Z"),
            pothole_id=pothole_id,
            segmentation_confidence=float(segmentation_confidence),
            mask_area_pixels=mask_area_pixels,
            estimated_surface_area_cm2=None,
            estimated_equivalent_diameter_cm=None,
            estimated_robust_depth_cm=None,
            estimated_maximum_depth_cm=None,
            valid_depth_fraction=None,
            road_sample_count=None,
            road_plane_rms_cm=None,
            calibration_status=calibration_status,
            quality_status="invalid",
            warnings=tuple(warnings),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), separators=(",", ":"), allow_nan=False)


def assess_quality(
    *,
    calibrated: bool,
    mask_touches_border: bool,
    mask_pixels: int,
    valid_depth_fraction: float,
    road_sample_count: int,
    plane_rms_m: float,
    settings: MeasurementSettings,
) -> tuple[str, tuple[str, ...]]:
    """Return stable warning codes for conditions that weaken a measurement."""
    warnings: list[str] = []
    if not calibrated:
        warnings.append("UNCALIBRATED_CAMERA")
    if mask_touches_border:
        warnings.append("MASK_TOUCHES_FRAME_BORDER")
    if mask_pixels < settings.min_mask_pixels:
        warnings.append("MASK_TOO_SMALL")
    if valid_depth_fraction < settings.min_valid_depth_fraction:
        warnings.append("LOW_VALID_DEPTH_COVERAGE")
    if road_sample_count < settings.min_road_samples:
        warnings.append("INSUFFICIENT_ROAD_SAMPLES")
    if plane_rms_m > settings.max_plane_rms_m:
        warnings.append("POOR_ROAD_PLANE_FIT")
    return ("ok" if not warnings else "warning", tuple(warnings))

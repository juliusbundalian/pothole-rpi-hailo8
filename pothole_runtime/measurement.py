"""Calibration-gated fusion of segmentation masks and monocular depth."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import numpy as np

from pothole_analysis.calibration import CameraCalibration
from pothole_analysis.geometry import (
    MeasurementError,
    MeasurementSettings,
    measure_mask,
)
from pothole_analysis.measurement import PotholeMeasurement, assess_quality

from .inference import FrameInference
from .model_manifest import ModelSet


def _opencv(cv2_module: object | None = None) -> Any:
    if cv2_module is not None:
        return cv2_module
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - exercised on the Pi host
        raise RuntimeError("OpenCV is required for measurement resizing") from exc
    return cv2


def _frame_dimensions(frame_shape: tuple[int, int]) -> tuple[int, int]:
    if len(frame_shape) != 2:
        raise ValueError("frame_shape must contain height and width")
    height, width = frame_shape
    if type(height) is not int or type(width) is not int or height < 1 or width < 1:
        raise ValueError("frame dimensions must be positive integers")
    return height, width


def _resize_mask(mask: np.ndarray, height: int, width: int, cv2: Any) -> np.ndarray:
    source = np.asarray(mask)
    if source.ndim != 2:
        raise ValueError("segmentation masks must be two-dimensional")
    resized = cv2.resize(source, (width, height), interpolation=cv2.INTER_NEAREST)
    return np.ascontiguousarray(resized > 0.5, dtype=bool)


def _resize_depth(depth: np.ndarray, height: int, width: int, cv2: Any) -> np.ndarray:
    source = np.asarray(depth)
    if source.ndim != 2:
        raise ValueError("depth map must be two-dimensional")
    resized = cv2.resize(source, (width, height), interpolation=cv2.INTER_LINEAR)
    return np.ascontiguousarray(resized, dtype=np.float32)


def _touches_border(mask: np.ndarray) -> bool:
    return bool(
        np.any(mask[0, :])
        or np.any(mask[-1, :])
        or np.any(mask[:, 0])
        or np.any(mask[:, -1])
    )


def _measurement_warning(error: MeasurementError) -> str:
    message = str(error).lower()
    if "minimum pixel area" in message:
        return "MASK_TOO_SMALL"
    if "valid depth inside" in message:
        return "LOW_VALID_DEPTH_COVERAGE"
    if "road-ring" in message or "road samples" in message:
        return "INSUFFICIENT_ROAD_SAMPLES"
    return "GEOMETRY_UNAVAILABLE"


def _failure(
    *,
    timestamp: datetime,
    pothole_id: int,
    confidence: float,
    mask: np.ndarray,
    calibration_status: str,
    primary_warning: str,
    depth_age_frames: int,
) -> PotholeMeasurement:
    warnings: list[str] = []
    if primary_warning == "UNCALIBRATED_CAMERA":
        warnings.append(primary_warning)
    if _touches_border(mask):
        warnings.append("MASK_TOUCHES_FRAME_BORDER")
    if primary_warning != "UNCALIBRATED_CAMERA":
        warnings.append(primary_warning)
    if depth_age_frames > 0:
        warnings.append("STALE_DEPTH")
    return PotholeMeasurement.failure(
        timestamp=timestamp,
        pothole_id=pothole_id,
        segmentation_confidence=confidence,
        mask_area_pixels=int(mask.sum()),
        calibration_status=calibration_status,
        warnings=tuple(warnings),
    )


def measure_frame(
    inference: FrameInference,
    calibration: CameraCalibration | None,
    frame_shape: tuple[int, int],
    *,
    cv2_module: object | None = None,
) -> list[PotholeMeasurement]:
    """Measure every detection, suppressing metrics without matching calibration."""

    height, width = _frame_dimensions(frame_shape)
    masks = np.asarray(inference.segmentation.masks)
    confidences = np.asarray(inference.segmentation.confidences)
    if masks.ndim != 3 or confidences.ndim != 1:
        raise ValueError("inference masks and confidences have invalid dimensions")
    if masks.shape[0] != confidences.shape[0]:
        raise ValueError("segmentation mask and confidence count must match")

    cv2 = _opencv(cv2_module)
    resized_masks = [
        _resize_mask(mask, height, width, cv2)
        for mask in masks
    ]
    timestamp = datetime.now(timezone.utc)

    if calibration is None or calibration.calibrated is not True:
        return [
            _failure(
                timestamp=timestamp,
                pothole_id=index,
                confidence=float(confidences[index]),
                mask=mask,
                calibration_status="uncalibrated",
                primary_warning="UNCALIBRATED_CAMERA",
                depth_age_frames=inference.depth_age_frames,
            )
            for index, mask in enumerate(resized_masks)
        ]

    if calibration.image_size != (width, height):
        return [
            _failure(
                timestamp=timestamp,
                pothole_id=index,
                confidence=float(confidences[index]),
                mask=mask,
                calibration_status="calibration_size_mismatch",
                primary_warning="GEOMETRY_UNAVAILABLE",
                depth_age_frames=inference.depth_age_frames,
            )
            for index, mask in enumerate(resized_masks)
        ]

    depth = _resize_depth(inference.depth.depth_m, height, width, cv2)
    settings = MeasurementSettings()
    measurements: list[PotholeMeasurement] = []
    for index, mask in enumerate(resized_masks):
        confidence = float(confidences[index])
        try:
            geometry = measure_mask(mask, depth, calibration)
        except MeasurementError as exc:
            measurements.append(
                _failure(
                    timestamp=timestamp,
                    pothole_id=index,
                    confidence=confidence,
                    mask=mask,
                    calibration_status="calibrated",
                    primary_warning=_measurement_warning(exc),
                    depth_age_frames=inference.depth_age_frames,
                )
            )
            continue

        quality_status, warnings = assess_quality(
            calibrated=True,
            mask_touches_border=_touches_border(mask),
            mask_pixels=geometry.mask_pixels,
            valid_depth_fraction=geometry.valid_depth_fraction,
            road_sample_count=geometry.road_sample_count,
            plane_rms_m=geometry.plane_rms_m,
            settings=settings,
        )
        if inference.depth_age_frames > 0:
            warnings = (*warnings, "STALE_DEPTH")
            quality_status = "warning"
        measurements.append(
            PotholeMeasurement.from_geometry(
                timestamp=timestamp,
                pothole_id=index,
                segmentation_confidence=confidence,
                geometry=geometry,
                calibration_status="calibrated",
                quality_status=quality_status,
                warnings=warnings,
            )
        )
    return measurements


def measurement_record(
    measurement: PotholeMeasurement,
    *,
    frame_index: int,
    camera_identity: str,
    calibration_id: str | None,
    model_set: ModelSet,
    inference: FrameInference,
) -> dict[str, object]:
    """Attach exact per-frame camera, calibration, model, and depth provenance."""

    return {
        **measurement.to_dict(),
        "frame_index": frame_index,
        "camera": camera_identity,
        "calibration_id": calibration_id,
        "model_set_id": model_set.model_set_id,
        "segmentation_source_sha256": model_set.segmentation_source_sha256,
        "depth_source_sha256": model_set.depth_source_sha256,
        "segmentation_hef_sha256": model_set.segmentation_hef_sha256,
        "depth_hef_sha256": model_set.depth_hef_sha256,
        "depth_source_frame": inference.depth.source_frame,
        "depth_age_frames": inference.depth_age_frames,
    }


__all__ = ["measure_frame", "measurement_record"]

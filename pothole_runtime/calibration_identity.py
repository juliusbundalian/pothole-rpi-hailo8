"""Stable, calibration-critical identity for generated camera calibration YAML."""

from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Any, Mapping

import yaml


def _mapping_value(mapping: Mapping[str, Any], key: str) -> Any:
    try:
        return mapping[key]
    except KeyError as exc:
        raise ValueError(f"missing calibration identity field: {key}") from exc


def _integer(mapping: Mapping[str, Any], key: str, *, minimum: int = 0) -> int:
    value = _mapping_value(mapping, key)
    if isinstance(value, bool):
        raise ValueError(f"calibration identity field {key} must be an integer")
    try:
        converted = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"calibration identity field {key} must be an integer") from exc
    if converted < minimum or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(f"calibration identity field {key} is invalid")
    return converted


def _number(mapping: Mapping[str, Any], key: str, *, positive: bool = False) -> float:
    value = _mapping_value(mapping, key)
    if isinstance(value, bool):
        raise ValueError(f"calibration identity field {key} must be numeric")
    try:
        converted = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"calibration identity field {key} must be numeric") from exc
    if not math.isfinite(converted) or (positive and converted <= 0):
        raise ValueError(f"calibration identity field {key} is invalid")
    return converted


def _text(mapping: Mapping[str, Any], key: str) -> str:
    value = _mapping_value(mapping, key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"calibration identity field {key} must be nonblank")
    return value.strip()


def _numeric_list(value: Any, key: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"calibration identity field {key} must be a list")
    result: list[Any] = []
    for item in value:
        if isinstance(item, list):
            result.append(_numeric_list(item, key))
        else:
            if isinstance(item, bool):
                raise ValueError(f"calibration identity field {key} must be numeric")
            try:
                number = float(item)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"calibration identity field {key} must be numeric") from exc
            if not math.isfinite(number):
                raise ValueError(f"calibration identity field {key} must be finite")
            result.append(number)
    return result


def canonical_calibration_mapping(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Return the complete identity payload, intentionally excluding timestamp/ID."""
    width = _integer(raw, "image_width", minimum=1)
    height = _integer(raw, "image_height", minimum=1)
    resolution = _mapping_value(raw, "capture_resolution")
    if not isinstance(resolution, list) or len(resolution) != 2:
        raise ValueError("calibration identity field capture_resolution must be [width, height]")
    if [_integer({"value": resolution[0]}, "value", minimum=1), _integer({"value": resolution[1]}, "value", minimum=1)] != [width, height]:
        raise ValueError("calibration identity capture_resolution must match image dimensions")
    source_digest = _text(raw, "source_images_sha256")
    if len(source_digest) != 64 or any(character not in "0123456789abcdef" for character in source_digest):
        raise ValueError("calibration identity field source_images_sha256 must be lowercase SHA-256")
    calibrated = _mapping_value(raw, "calibrated")
    if calibrated is not True:
        raise ValueError("calibration identity requires calibrated: true")
    return {
        "schema_version": 1,
        "calibration": {
            "image_width": width,
            "image_height": height,
            "camera_matrix": _numeric_list(_mapping_value(raw, "camera_matrix"), "camera_matrix"),
            "distortion_coefficients": _numeric_list(
                _mapping_value(raw, "distortion_coefficients"), "distortion_coefficients"
            ),
            "reprojection_error": _number(raw, "reprojection_error"),
            "camera_height_m": _number(raw, "height_m", positive=True),
            "pitch_deg": _number(raw, "pitch_deg"),
            "roll_deg": _number(raw, "roll_deg"),
            "yaw_deg": _number(raw, "yaw_deg"),
            "config_version": _integer(raw, "config_version", minimum=1),
        },
        "camera": {
            "kind": _text(raw, "camera_kind"),
            "device": _text(raw, "camera_device"),
            "capture_resolution": [width, height],
            "stabilization": _text(raw, "stabilization"),
            "lens_notes": _text(raw, "lens_notes"),
            "focus_notes": _text(raw, "focus_notes"),
            "mount_notes": _text(raw, "mount_notes"),
        },
        "checkerboard": {
            "columns": _integer(raw, "checkerboard_columns", minimum=2),
            "rows": _integer(raw, "checkerboard_rows", minimum=2),
            "square_size_mm": _number(raw, "square_size_mm", positive=True),
            "source_images_sha256": source_digest,
        },
    }


def canonical_calibration_bytes(raw: Mapping[str, Any]) -> bytes:
    return json.dumps(
        canonical_calibration_mapping(raw), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def calibration_identity(raw: Mapping[str, Any]) -> str:
    return f"sha256:{sha256(canonical_calibration_bytes(raw)).hexdigest()}"


def parse_calibration_yaml_bytes(data: bytes) -> Mapping[str, Any]:
    try:
        raw = yaml.safe_load(data)
    except yaml.YAMLError as exc:
        raise ValueError("could not parse calibration YAML") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("calibration YAML must contain a mapping")
    return raw


def verified_calibration_identity_from_mapping(
    raw: Mapping[str, Any],
    *,
    camera_kind: str | None = None,
    camera_device: str | None = None,
    capture_resolution: tuple[int, int] | None = None,
) -> str:
    canonical = canonical_calibration_mapping(raw)
    expected = calibration_identity(raw)
    if raw.get("calibration_id") != expected:
        raise ValueError("calibration ID mismatch; recalibrate or restore the complete YAML")
    camera = canonical["camera"]
    if camera_kind is not None and camera["kind"] != camera_kind:
        raise ValueError("calibration camera metadata does not match selected camera kind")
    if camera_device is not None and camera["device"] != camera_device:
        raise ValueError("calibration camera metadata does not match selected camera device")
    if capture_resolution is not None and camera["capture_resolution"] != list(capture_resolution):
        raise ValueError("calibration camera metadata does not match selected capture resolution")
    return expected


def verified_calibration_identity(
    path: Path,
    *,
    camera_kind: str | None = None,
    camera_device: str | None = None,
    capture_resolution: tuple[int, int] | None = None,
) -> str:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise ValueError(f"could not read calibration YAML: {path}") from exc
    return verified_calibration_identity_from_mapping(
        parse_calibration_yaml_bytes(data),
        camera_kind=camera_kind,
        camera_device=camera_device,
        capture_resolution=capture_resolution,
    )

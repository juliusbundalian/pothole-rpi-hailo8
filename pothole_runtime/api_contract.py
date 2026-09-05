"""Pi-side vocabulary and validation for RoadWatch upload events."""

from __future__ import annotations

from datetime import datetime
import hashlib
import math
from pathlib import Path
from uuid import UUID

from .event_ledger import PendingEvent


MAX_EVIDENCE_BYTES = 10 * 1024 * 1024
REQUIRED_FORM_FIELDS = (
    "client_event_id", "scene_id", "detected_at", "lat", "lng",
    "accuracy_m", "model_version", "area_cm2", "diameter_cm", "depth_cm",
    "segmentation_confidence",
)


class PermanentEventError(ValueError):
    """An event that cannot be repaired by retrying its upload."""


def gps_quality_for_nmea(quality: int) -> str:
    if type(quality) is not int or quality <= 0:
        raise PermanentEventError("NMEA quality must describe a valid fix")
    return {1: "gps", 2: "dgps", 4: "rtk_fixed", 5: "rtk_float"}.get(
        quality, "valid"
    )


def _wire(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def multipart_form(event: PendingEvent) -> dict[str, str]:
    form = {name: _wire(value) for name, value in event.payload.items() if value is not None and name != "event_kind"}
    form["evidence_sha256"] = event.evidence_sha256
    return form


def _finite_number(form: dict[str, str], name: str) -> float:
    try:
        value = float(form[name])
    except (KeyError, TypeError, ValueError) as exc:
        raise PermanentEventError(f"{name} must be a finite number") from exc
    if not math.isfinite(value):
        raise PermanentEventError(f"{name} must be finite")
    return value


def _in_range(form: dict[str, str], name: str, minimum: float, maximum: float) -> None:
    value = _finite_number(form, name)
    if not minimum <= value <= maximum:
        raise PermanentEventError(f"{name} is outside API limits")


def validate_event_for_upload(
    event: PendingEvent,
    max_evidence_bytes: int = MAX_EVIDENCE_BYTES,
) -> None:
    form = multipart_form(event)
    candidate = event.payload.get("event_kind") == "candidate"
    optional_candidate = {"lat", "lng", "accuracy_m", "area_cm2", "diameter_cm", "depth_cm"}
    required_fields = [name for name in REQUIRED_FORM_FIELDS if not candidate or name not in optional_candidate]
    missing = [name for name in required_fields if not form.get(name, "").strip()]
    if missing:
        raise PermanentEventError(f"missing required event field: {missing[0]}")
    for name in ("client_event_id", "scene_id"):
        try:
            canonical = str(UUID(form[name]))
        except (ValueError, AttributeError) as exc:
            raise PermanentEventError(f"{name} must be a UUID") from exc
        if canonical != form[name]:
            raise PermanentEventError(f"{name} must be canonical")
    try:
        detected_at = datetime.fromisoformat(form["detected_at"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise PermanentEventError("detected_at must be ISO-8601") from exc
    if detected_at.tzinfo is None or detected_at.utcoffset() is None:
        raise PermanentEventError("detected_at must include timezone")
    for name, minimum, maximum in (
        ("lat", -90.0, 90.0), ("lng", -180.0, 180.0), ("accuracy_m", 0.0, math.inf),
        ("area_cm2", math.nextafter(0.0, math.inf), 10_000_000.0),
        ("diameter_cm", math.nextafter(0.0, math.inf), 2_000.0),
        ("depth_cm", math.nextafter(0.0, math.inf), 500.0),
    ):
        if not candidate or name in form:
            _in_range(form, name, minimum, maximum)
    if candidate:
        if ("lat" in form) != ("lng" in form):
            raise PermanentEventError("candidate coordinates must be supplied together")
        if form.get("detection_status") not in {"needs_review", "confirmed"}:
            raise PermanentEventError("candidate detection_status is invalid")
        try:
            count = int(form.get("sighting_count", ""))
        except ValueError as exc:
            raise PermanentEventError("sighting_count must be a positive integer") from exc
        if count < 1 or str(count) != form["sighting_count"]:
            raise PermanentEventError("sighting_count must be a positive integer")
    _in_range(form, "segmentation_confidence", 0.0, 1.0)
    if "measurement_confidence" in form:
        _in_range(form, "measurement_confidence", 0.0, 1.0)
    path = Path(event.evidence_path)
    if not path.is_file() or path.is_symlink():
        raise PermanentEventError("evidence file is missing or unsafe")
    size = path.stat().st_size
    if size == 0 or size > max_evidence_bytes:
        raise PermanentEventError("evidence size is outside API limit")
    evidence = path.read_bytes()
    if not evidence.startswith(b"\xff\xd8\xff"):
        raise PermanentEventError("evidence must be JPEG")
    if hashlib.sha256(evidence).hexdigest() != event.evidence_sha256:
        raise PermanentEventError("evidence checksum mismatch")


def detection_id_from_success(status_code: int, body: object) -> str:
    if not isinstance(body, dict):
        raise ValueError("success response must be an object")
    expected_duplicate = {201: False, 200: True}.get(status_code)
    if expected_duplicate is None or body.get("duplicate") is not expected_duplicate:
        raise ValueError("success response duplicate flag does not match status")
    try:
        return str(UUID(str(body["id"])))
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError("success response id must be a UUID") from exc


def bounded_retry_after(value: object) -> float | None:
    try:
        seconds = int(str(value))
    except (TypeError, ValueError):
        return None
    if str(seconds) != str(value).strip() or not 1 <= seconds <= 300:
        return None
    return float(seconds)


__all__ = [
    "MAX_EVIDENCE_BYTES", "PermanentEventError", "gps_quality_for_nmea",
    "bounded_retry_after", "detection_id_from_success", "multipart_form",
    "validate_event_for_upload",
]

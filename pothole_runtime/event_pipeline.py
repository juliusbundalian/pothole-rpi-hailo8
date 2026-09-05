"""Turn confirmed tracks into durable RoadWatch multipart event bundles."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Callable

import numpy as np

from .event_ledger import EventLedger, PendingEvent
from .api_contract import gps_quality_for_nmea
from .gps import GpsFixBuffer
from .tracking import FinalizedTrack, MultiPotholeTracker, Observation


def severity_for_depth(depth_cm: float) -> str:
    if not math.isfinite(depth_cm) or depth_cm <= 0:
        raise ValueError("depth must be a positive finite number")
    return "low" if depth_cm < 3.0 else "medium" if depth_cm < 8.0 else "high"


def _bbox(mask: np.ndarray) -> tuple[float, float, float, float]:
    rows, columns = np.nonzero(mask)
    if rows.size == 0:
        raise ValueError("cannot track an empty mask")
    return (float(columns.min()), float(rows.min()), float(columns.max() + 1), float(rows.max() + 1))


def _default_encoder(frame: np.ndarray) -> bytes:
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("OpenCV is required to encode evidence JPEGs") from exc
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise RuntimeError("could not encode evidence JPEG")
    return bytes(encoded)


@dataclass(frozen=True)
class EventPipelineConfig:
    model_version: str
    calibration_version: str
    depth_model_version: str
    surface_type: str = "unknown"
    surface_source: str = "configured"
    gps_max_age_s: float = 2.0
    track_max_gap_s: float = 0.8
    single_sighting_confidence: float | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.track_max_gap_s) or self.track_max_gap_s <= 0:
            raise ValueError("track_max_gap_s must be positive and finite")
        if self.single_sighting_confidence is not None and not 0 < self.single_sighting_confidence <= 1:
            raise ValueError("single_sighting_confidence must be in (0,1]")


class RoadWatchEventPipeline:
    def __init__(
        self,
        ledger: EventLedger,
        gps_fixes: GpsFixBuffer,
        config: EventPipelineConfig,
        *,
        tracker: MultiPotholeTracker | None = None,
        jpeg_encoder: Callable[[np.ndarray], bytes] = _default_encoder,
    ) -> None:
        self.ledger = ledger
        self.gps_fixes = gps_fixes
        self.config = config
        self.tracker = tracker or MultiPotholeTracker(keep_unconfirmed=True, max_gap_s=config.track_max_gap_s)
        self.tracker.keep_unconfirmed = True
        self.jpeg_encoder = jpeg_encoder
        self._saved: dict[str, tuple[int, int, dict[str, object]]] = {}

    def process_frame(
        self,
        *,
        frame_index: int,
        frame_monotonic: float,
        annotated_frame: np.ndarray,
        masks: np.ndarray,
        measurements: list[Any],
    ) -> list[PendingEvent]:
        observations: list[Observation] = []
        for index, measurement in enumerate(measurements):
            if index >= len(masks):
                break
            mask = np.asarray(masks[index]) > 0.5
            if not mask.any():
                continue
            confidence = float(measurement.segmentation_confidence)
            valid_fraction = float(measurement.valid_depth_fraction or 0.0)
            warning_penalty = min(0.5, len(measurement.warnings) * 0.1)
            score = max(0.0, confidence * 0.7 + valid_fraction * 0.3 - warning_penalty)
            observations.append(Observation(
                bbox=_bbox(mask), confidence=confidence, frame_index=frame_index,
                frame_monotonic=frame_monotonic, measurement=measurement,
                evidence=np.array(annotated_frame, copy=True), quality_score=score,
            ))
        ended = self.tracker.update(observations, frame_monotonic=frame_monotonic)
        # Persist active tracks on their first sighting, before they can expire.
        for track in self.tracker.active_tracks():
            self._capture_candidate(track)
        self.ledger.record_sightings([
            (event_id, {"frame_index": obs.frame_index, "frame_monotonic": obs.frame_monotonic,
                        "bbox": obs.bbox, "confidence": obs.confidence})
            for event_id, obs in self.tracker.last_assignments
        ])
        return [self._queue(track) for track in ended]

    def flush(self) -> list[PendingEvent]:
        return [self._queue(track) for track in self.tracker.flush()]

    def _capture_candidate(self, track: FinalizedTrack) -> None:
        saved = self._saved.get(track.track_id)
        if saved is not None and saved[1] == track.hits:
            return
        improved = saved is None or saved[0] != track.best.frame_index
        payload = self._payload(track) if improved else dict(saved[2])
        payload.update(event_kind="candidate", detection_status="needs_review",
                       review_reason="awaiting_confirmation", sighting_count=track.hits)
        jpeg = self.jpeg_encoder(track.best.evidence) if improved else None
        if saved is None:
            self.ledger.capture(payload, jpeg, state="captured")
        else:
            self.ledger.update_captured(track.track_id, payload, jpeg)
        self._saved[track.track_id] = (track.best.frame_index, track.hits, payload)

    def _queue(self, track: FinalizedTrack) -> PendingEvent:
        self._capture_candidate(track)
        payload = dict(self._saved[track.track_id][2])
        threshold = self.config.single_sighting_confidence
        confirmed = track.confirmed or (threshold is not None and track.best.confidence >= threshold)
        reasons = []
        if not confirmed:
            reasons.append("insufficient_sightings")
        if payload["lat"] is None or payload["lng"] is None:
            reasons.append("missing_gps")
        if any(payload[name] is None for name in ("area_cm2", "diameter_cm", "depth_cm")):
            reasons.append("invalid_measurement")
        payload.update(event_kind="candidate" if reasons else "detection",
                       detection_status="needs_review" if reasons else "confirmed",
                       review_reason=",".join(reasons), sighting_count=track.hits)
        event = self.ledger.finalize_capture(track.track_id, payload)
        del self._saved[track.track_id]
        return event

    def _payload(self, track: FinalizedTrack) -> dict[str, object]:
        measurement = track.best.measurement
        client_event_id = track.track_id
        fix = self.gps_fixes.closest(track.best.frame_monotonic, self.config.gps_max_age_s)
        valid_measurement = (
            measurement.quality_status != "invalid"
            and measurement.estimated_surface_area_cm2 is not None
            and measurement.estimated_equivalent_diameter_cm is not None
            and measurement.estimated_robust_depth_cm is not None
        )
        def metric(value: float | None, maximum: float) -> float | None:
            return value if valid_measurement and value is not None and math.isfinite(value) and 0 < value <= maximum else None
        area = metric(measurement.estimated_surface_area_cm2, 10_000_000.0)
        diameter = metric(measurement.estimated_equivalent_diameter_cm, 2_000.0)
        depth = metric(measurement.estimated_robust_depth_cm, 500.0)
        payload: dict[str, object] = {
            "client_event_id": client_event_id,
            "scene_id": track.scene_id,
            "detected_at": measurement.timestamp,
            "lat": fix.latitude if fix else None,
            "lng": fix.longitude if fix else None,
            "accuracy_m": (
                fix.accuracy_m
                if fix and fix.accuracy_m is not None
                else max(1.0, (fix.hdop or 10.0) * 5.0) if fix else None
            ),
            "antenna_lat": fix.latitude if fix else None,
            "antenna_lng": fix.longitude if fix else None,
            "gps_fix_age_ms": round(abs(fix.received_monotonic - track.best.frame_monotonic) * 1000) if fix else None,
            "gps_quality": gps_quality_for_nmea(fix.quality) if fix else None,
            "satellite_count": fix.satellite_count if fix else None,
            "hdop": fix.hdop if fix else None,
            "heading_deg": fix.heading_deg if fix else None,
            "coordinates_corrected": False,
            "model_version": self.config.model_version,
            "area_cm2": area,
            "diameter_cm": diameter,
            "depth_cm": depth,
            "max_depth_cm": metric(measurement.estimated_maximum_depth_cm, 500.0),
            "edge_severity_level": severity_for_depth(depth) if depth is not None else None,
            "segmentation_confidence": measurement.segmentation_confidence,
            "surface_type": self.config.surface_type,
            "surface_source": self.config.surface_source,
            "measurement_confidence": max(0.0, min(1.0, track.best.quality_score)),
            "calibration_version": self.config.calibration_version,
            "depth_model_version": self.config.depth_model_version,
            "measurement_method": "road-plane-p95-v1",
        }
        return payload


__all__ = ["EventPipelineConfig", "RoadWatchEventPipeline", "severity_for_depth"]

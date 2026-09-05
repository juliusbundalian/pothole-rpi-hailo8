"""Small deterministic multi-pothole tracker for event finalization."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any
from uuid import uuid4


BBox = tuple[float, float, float, float]


@dataclass(frozen=True)
class Observation:
    bbox: BBox
    confidence: float
    frame_index: int
    frame_monotonic: float
    measurement: Any
    evidence: Any
    quality_score: float

    def __post_init__(self) -> None:
        x1, y1, x2, y2 = self.bbox
        values = (*self.bbox, self.confidence, self.frame_monotonic, self.quality_score)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("observation values must be finite")
        if x2 <= x1 or y2 <= y1:
            raise ValueError("bbox must have positive area")
        if not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between zero and one")


@dataclass(frozen=True)
class FinalizedTrack:
    track_id: str
    scene_id: str
    hits: int
    best: Observation
    confirmed: bool = True


@dataclass
class _Track:
    track_id: str
    scene_id: str
    bbox: BBox
    hits: int = 0
    misses: int = 0
    confirmed: bool = False
    best: Observation | None = None
    last_frame: int = -1
    last_monotonic: float | None = None
    velocity: BBox = (0.0, 0.0, 0.0, 0.0)

    def update(self, observation: Observation, confirmation_hits: int) -> None:
        if self.last_monotonic is not None and observation.frame_monotonic > self.last_monotonic:
            dt = observation.frame_monotonic - self.last_monotonic
            self.velocity = tuple((new - old) / dt for old, new in zip(self.bbox, observation.bbox))
        self.bbox = observation.bbox
        self.last_monotonic = observation.frame_monotonic
        self.hits += 1
        self.misses = 0
        self.last_frame = observation.frame_index
        self.confirmed = self.hits >= confirmation_hits
        if self.best is None or observation.quality_score > self.best.quality_score:
            self.best = observation

    def predicted_bbox(self, now: float) -> BBox:
        dt = max(0.0, now - self.last_monotonic) if self.last_monotonic is not None else 0.0
        predicted = tuple(value + speed * dt for value, speed in zip(self.bbox, self.velocity))
        return predicted if predicted[2] > predicted[0] and predicted[3] > predicted[1] else self.bbox


def bbox_iou(left: BBox, right: BBox) -> float:
    x1 = max(left[0], right[0])
    y1 = max(left[1], right[1])
    x2 = min(left[2], right[2])
    y2 = min(left[3], right[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    left_area = (left[2] - left[0]) * (left[3] - left[1])
    right_area = (right[2] - right[0]) * (right[3] - right[1])
    union = left_area + right_area - intersection
    return 0.0 if union <= 0 else intersection / union


class MultiPotholeTracker:
    def __init__(self, *, confirmation_hits: int = 3, max_misses: int = 3, iou_threshold: float = 0.25,
                 keep_unconfirmed: bool = False, max_gap_s: float | None = None) -> None:
        if confirmation_hits < 1 or max_misses < 0 or not 0 < iou_threshold <= 1:
            raise ValueError("invalid tracker configuration")
        self.confirmation_hits = confirmation_hits
        self.max_misses = max_misses
        self.iou_threshold = iou_threshold
        if max_gap_s is not None and (not math.isfinite(max_gap_s) or max_gap_s <= 0):
            raise ValueError("max_gap_s must be positive and finite")
        self.keep_unconfirmed = keep_unconfirmed
        self.max_gap_s = max_gap_s
        self.scene_id = str(uuid4())
        self._tracks: dict[str, _Track] = {}
        self.last_assignments: list[tuple[str, Observation]] = []

    def update(self, observations: list[Observation], *, frame_monotonic: float | None = None) -> list[FinalizedTrack]:
        self.last_assignments = []
        now = frame_monotonic if frame_monotonic is not None else max((o.frame_monotonic for o in observations), default=None)
        finalized: list[FinalizedTrack] = []
        if self.max_gap_s is not None and now is not None:
            for track_id, track in list(self._tracks.items()):
                if track.last_monotonic is not None and now - track.last_monotonic > self.max_gap_s:
                    del self._tracks[track_id]
                    if track.best is not None and (track.confirmed or self.keep_unconfirmed):
                        finalized.append(self._snapshot(track))
        unmatched_tracks = set(self._tracks)
        matches: list[tuple[str, Observation]] = []
        unmatched_observations: list[Observation] = []

        # Highest-quality observations get first choice, while each active track
        # and observation can be associated only once.
        for observation in sorted(observations, key=lambda item: item.quality_score, reverse=True):
            candidates = [(bbox_iou(self._tracks[track_id].predicted_bbox(observation.frame_monotonic), observation.bbox), track_id) for track_id in unmatched_tracks]
            overlap, track_id = max(candidates, default=(0.0, ""))
            if overlap >= self.iou_threshold:
                unmatched_tracks.remove(track_id)
                matches.append((track_id, observation))
            else:
                unmatched_observations.append(observation)

        for track_id, observation in matches:
            self._tracks[track_id].update(observation, self.confirmation_hits)
            self.last_assignments.append((track_id, observation))
        for track_id in unmatched_tracks:
            self._tracks[track_id].misses += 1
        for observation in unmatched_observations:
            track_id = str(uuid4())
            track = _Track(track_id=track_id, scene_id=self.scene_id, bbox=observation.bbox)
            track.update(observation, self.confirmation_hits)
            self._tracks[track_id] = track
            self.last_assignments.append((track_id, observation))

        for track_id, track in list(self._tracks.items()):
            if self.max_gap_s is not None or track.misses <= self.max_misses:
                continue
            del self._tracks[track_id]
            if (track.confirmed or self.keep_unconfirmed) and track.best is not None:
                finalized.append(self._snapshot(track))
        return finalized

    @staticmethod
    def _snapshot(track: _Track) -> FinalizedTrack:
        return FinalizedTrack(track.track_id, track.scene_id, track.hits, track.best, track.confirmed)

    def active_tracks(self) -> list[FinalizedTrack]:
        return [self._snapshot(track) for track in self._tracks.values() if track.best is not None]

    def flush(self) -> list[FinalizedTrack]:
        finalized = [
            self._snapshot(track)
            for track in self._tracks.values()
            if (track.confirmed or self.keep_unconfirmed) and track.best is not None
        ]
        self._tracks.clear()
        return finalized


__all__ = ["FinalizedTrack", "MultiPotholeTracker", "Observation", "bbox_iou"]

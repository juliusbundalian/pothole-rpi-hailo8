"""NEO-M8N NMEA parsing and monotonic camera-frame association."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import threading
import time
from typing import Callable, Protocol


@dataclass(frozen=True)
class GpsFix:
    latitude: float
    longitude: float
    received_monotonic: float
    receiver_time: datetime | None = None
    quality: int = 0
    satellite_count: int | None = None
    hdop: float | None = None
    altitude_m: float | None = None
    speed_mps: float | None = None
    heading_deg: float | None = None
    accuracy_m: float | None = None

    @property
    def valid(self) -> bool:
        return self.quality > 0 and math.isfinite(self.latitude) and math.isfinite(self.longitude)


class LineReader(Protocol):
    def readline(self) -> bytes: ...


def _coordinate(raw: str, hemisphere: str, *, latitude: bool) -> float:
    if not raw or hemisphere not in ({"N", "S"} if latitude else {"E", "W"}):
        raise ValueError("invalid NMEA coordinate")
    degree_digits = 2 if latitude else 3
    degrees = int(raw[:degree_digits])
    minutes = float(raw[degree_digits:])
    value = degrees + minutes / 60.0
    if hemisphere in {"S", "W"}:
        value = -value
    limit = 90.0 if latitude else 180.0
    if not math.isfinite(value) or abs(value) > limit:
        raise ValueError("NMEA coordinate out of range")
    return value


def _fields(sentence: str) -> list[str]:
    text = sentence.strip()
    if not text.startswith("$") or "*" not in text:
        raise ValueError("invalid NMEA sentence")
    body, supplied = text[1:].rsplit("*", 1)
    checksum = 0
    for character in body:
        checksum ^= ord(character)
    try:
        expected = int(supplied[:2], 16)
    except ValueError as exc:
        raise ValueError("invalid NMEA checksum") from exc
    if checksum != expected:
        raise ValueError("NMEA checksum mismatch")
    return body.split(",")


def parse_gga(sentence: str, received_monotonic: float) -> GpsFix:
    fields = _fields(sentence)
    if not fields[0].endswith("GGA") or len(fields) < 10:
        raise ValueError("not a GGA sentence")
    quality = int(fields[6] or 0)
    return GpsFix(
        latitude=_coordinate(fields[2], fields[3], latitude=True),
        longitude=_coordinate(fields[4], fields[5], latitude=False),
        received_monotonic=received_monotonic,
        quality=quality,
        satellite_count=int(fields[7]) if fields[7] else None,
        hdop=float(fields[8]) if fields[8] else None,
        altitude_m=float(fields[9]) if fields[9] else None,
    )


def parse_rmc(sentence: str, received_monotonic: float) -> GpsFix:
    fields = _fields(sentence)
    if not fields[0].endswith("RMC") or len(fields) < 10:
        raise ValueError("not an RMC sentence")
    if fields[2] != "A":
        raise ValueError("RMC fix is not active")
    receiver_time = None
    if len(fields[1]) >= 6 and len(fields[9]) == 6:
        receiver_time = datetime.strptime(fields[9] + fields[1][:6], "%d%m%y%H%M%S").replace(tzinfo=timezone.utc)
    speed_mps = float(fields[7]) * 0.514444 if fields[7] else None
    heading = float(fields[8]) if fields[8] else None
    return GpsFix(
        latitude=_coordinate(fields[3], fields[4], latitude=True),
        longitude=_coordinate(fields[5], fields[6], latitude=False),
        received_monotonic=received_monotonic,
        receiver_time=receiver_time,
        quality=1,
        speed_mps=speed_mps,
        heading_deg=heading,
    )


class GpsFixBuffer:
    """Thread-safe bounded fix history indexed by monotonic receipt time."""

    def __init__(self, capacity: int = 120) -> None:
        if type(capacity) is not int or capacity < 1:
            raise ValueError("capacity must be a positive integer")
        self._fixes: deque[GpsFix] = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def add(self, fix: GpsFix) -> None:
        if not fix.valid:
            return
        with self._lock:
            self._fixes.append(fix)

    def closest(self, frame_monotonic: float, max_age_s: float = 2.0) -> GpsFix | None:
        if not math.isfinite(frame_monotonic) or not math.isfinite(max_age_s) or max_age_s < 0:
            raise ValueError("frame time and maximum age must be finite")
        with self._lock:
            result = min(self._fixes, key=lambda item: abs(item.received_monotonic - frame_monotonic), default=None)
        if result is None or abs(result.received_monotonic - frame_monotonic) > max_age_s:
            return None
        return result


class FixedTestLocationProvider:
    """Deterministic test-only locations on San Lorenzo Ruiz Road."""

    _LOCATIONS = (
        (14.1007621, 122.9548663),
        (14.0992907, 122.9523167),
        (14.0978566, 122.9500561),
        (14.0962851, 122.9478188),
        (14.0943860, 122.9453363),
        (14.0922712, 122.9429337),
        (14.0904754, 122.9411534),
        (14.0886116, 122.9392736),
        (14.0862484, 122.9369127),
        (14.0843759, 122.9348591),
    )

    def __init__(self, *, accuracy_m: float = 10.0) -> None:
        if not math.isfinite(accuracy_m) or accuracy_m < 0:
            raise ValueError("fixed test accuracy must be a non-negative finite number")
        self._accuracy_m = float(accuracy_m)
        self._next_index = 0
        self._lock = threading.Lock()

    def closest(self, frame_monotonic: float, max_age_s: float = 2.0) -> GpsFix:
        if not math.isfinite(frame_monotonic) or not math.isfinite(max_age_s) or max_age_s < 0:
            raise ValueError("frame time and maximum age must be finite")
        with self._lock:
            latitude, longitude = self._LOCATIONS[self._next_index]
            self._next_index = (self._next_index + 1) % len(self._LOCATIONS)
        return GpsFix(
            latitude,
            longitude,
            frame_monotonic,
            quality=6,
            accuracy_m=self._accuracy_m,
        )


class NeoM8NReader:
    """Background NMEA consumer; malformed sentences are ignored and counted."""

    def __init__(self, stream: LineReader, fixes: GpsFixBuffer, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._stream = stream
        self._fixes = fixes
        self._monotonic = monotonic
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.parse_errors = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="neo-m8n-reader", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            raw = self._stream.readline()
            if not raw:
                continue
            try:
                sentence = raw.decode("ascii", errors="strict").strip()
                now = self._monotonic()
                if sentence[3:6] == "GGA":
                    self._fixes.add(parse_gga(sentence, now))
                elif sentence[3:6] == "RMC":
                    self._fixes.add(parse_rmc(sentence, now))
            except (UnicodeError, ValueError, IndexError):
                self.parse_errors += 1

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


__all__ = [
    "FixedTestLocationProvider", "GpsFix", "GpsFixBuffer", "NeoM8NReader",
    "parse_gga", "parse_rmc",
]

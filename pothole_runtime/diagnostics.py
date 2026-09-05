"""Per-frame processing timings and read-only field-run summaries."""
from collections import Counter
import json
import math
from pathlib import Path
import shutil
import sqlite3


class FrameTimings:
    def __init__(self, path: Path):
        self._stream = Path(path).open("x", encoding="utf-8")

    def write(self, record: dict) -> None:
        self._stream.write(json.dumps(record, allow_nan=False, separators=(",", ":")) + "\n")
        self._stream.flush()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._stream.close()


def _percentile(values, fraction):
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def audit_field_run(timings_path: Path, event_db: Path | None = None) -> dict:
    records = []
    damaged = 0
    with Path(timings_path).open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get("frame_monotonic"), (int, float)):
                    raise ValueError("missing frame timestamp")
                if any(isinstance(v, (float, int)) and not math.isfinite(v) for v in row.values()):
                    raise ValueError("nonfinite value")
                if not isinstance(row.get("observation_count", 0), int) or row.get("observation_count", 0) < 0:
                    raise ValueError("invalid observation count")
                records.append(row)
            except (ValueError, TypeError):
                damaged += 1
    elapsed = records[-1]["frame_monotonic"] - records[0]["frame_monotonic"] if len(records) > 1 else 0
    latency = {}
    for name in {key for row in records for key in row if key.endswith("_ms")}:
        values = [row[name] for row in records if isinstance(row.get(name), (int, float)) and row[name] >= 0]
        if values:
            latency[name] = {"p50": _percentile(values, .5), "p95": _percentile(values, .95)}
    report = {"frames": len(records), "fps": (len(records) - 1) / elapsed if elapsed > 0 else 0,
              "observations": sum(row.get("observation_count", 0) for row in records),
              "damaged_timing_lines": damaged, "latency_ms": latency,
              "disk_available_bytes": shutil.disk_usage(Path(timings_path).parent).free}
    if event_db is not None:
        connection = sqlite3.connect(Path(event_db).resolve().as_uri() + "?mode=ro", uri=True)
        states, kinds, reasons = Counter(), Counter(), Counter()
        invalid = 0
        try:
            for state, raw in connection.execute("SELECT state,payload_json FROM events"):
                states[state] += 1
                try:
                    payload = json.loads(raw)
                    kinds[payload.get("event_kind", "detection")] += 1
                    if payload.get("review_reason"):
                        reasons[payload["review_reason"]] += 1
                except (ValueError, AttributeError, TypeError):
                    invalid += 1
        finally:
            connection.close()
        report["events"] = {"scope": "entire supplied database", "states": dict(states),
                            "delivered": states["delivered"], "event_kinds": dict(kinds),
                            "review_reasons": dict(reasons), "damaged_payloads": invalid}
    return report

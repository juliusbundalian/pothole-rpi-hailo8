import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


def test_runtime_times_frames_without_detections(tmp_path):
    from types import SimpleNamespace as NS
    import numpy as np
    from pothole_runtime.app import AppDependencies, run
    from pothole_runtime.config import CameraConfig, ModelConfig, OutputConfig, RuntimeConfig
    calibration = NS(kind='test', dataset='test', count=None, selection_sha256=None)
    model = NS(warnings=[], model_set_id='test', manifest_path=Path('test.json'),
               segmentation_dir=Path('seg'), depth_dir=Path('depth'),
               segmentation_source_sha256=None, depth_source_sha256=None,
               segmentation_hef_sha256='a' * 64, depth_hef_sha256='b' * 64,
               release_status='trial', segmentation_calibration=calibration, depth_calibration=calibration)
    inference = NS(segmentation=NS(masks=np.empty((0, 16, 16)), latency_ms=4.),
                   depth=NS(latency_ms=8.), depth_age_frames=1)
    frame = np.zeros((16, 16, 3), dtype=np.uint8)
    config = RuntimeConfig(CameraConfig('global-shutter', 'picamera2', '0', 16, 16, None),
                           ModelConfig(Path('test'), 640, .25, 2, 3),
                           OutputConfig(tmp_path, False, jsonl=tmp_path / 'run.jsonl'))
    dependencies = AppDependencies(
        model_set_loader=lambda _: model, model_loader=lambda *_: None,
        model_preparer=lambda *_: None, model_closer=lambda _: None,
        hailo_device_factory=lambda: NS(close=lambda: None),
        scheduler_factory=lambda *_: NS(process=lambda *_: inference),
        camera_factory=lambda _: NS(start=lambda: None, close=lambda: None, read=lambda: frame),
        measure_frame=lambda *_: [], annotate_frame=lambda *_: frame,
        provenance_collector=lambda _: {}, max_frames=2,
    )
    assert run(config, dependencies).frames == 2
    rows = [json.loads(line) for line in (tmp_path / 'run.timings.jsonl').read_text().splitlines()]
    assert len(rows) == 2
    assert all(row['observation_count'] == 0 and row['depth_ms'] == 0 for row in rows)
    assert rows[1]['frame_monotonic'] > rows[0]['frame_monotonic']


def test_timings_are_flushed_and_existing_artifacts_are_preserved(tmp_path):
    from pothole_runtime.diagnostics import FrameTimings

    path = tmp_path / "field.timings.jsonl"
    with FrameTimings(path) as writer:
        writer.write({"frame_index": 0, "frame_monotonic": 0.0, "observation_count": 0})
        assert json.loads(path.read_text())["observation_count"] == 0
    with pytest.raises(FileExistsError):
        FrameTimings(path)


def test_audit_uses_intervals_and_skips_damaged_records(tmp_path):
    from pothole_runtime.diagnostics import audit_field_run

    path = tmp_path / "field.timings.jsonl"
    path.write_text('\n'.join([
        json.dumps({"frame_monotonic": 0, "total_processing_ms": 100, "observation_count": 0}),
        'broken', '[]',
        json.dumps({"frame_monotonic": 0.5, "total_processing_ms": 300, "observation_count": 2}),
        '{"frame_monotonic":NaN}',
    ]))
    report = audit_field_run(path)
    assert report["frames"] == 2
    assert report["fps"] == 2.0
    assert report["damaged_timing_lines"] == 3
    assert report["observations"] == 2
    assert report["latency_ms"]["total_processing_ms"]["p50"] == 200
    assert report["latency_ms"]["total_processing_ms"]["p95"] == 290
    assert report["disk_available_bytes"] > 0


def test_empty_audit_and_missing_database_do_not_create_database(tmp_path):
    from pothole_runtime.diagnostics import audit_field_run

    path = tmp_path / "empty.jsonl"
    path.touch()
    assert audit_field_run(path)["fps"] == 0
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        audit_field_run(path, missing)
    assert not missing.exists()


def test_audit_cli_reports_event_counts_without_modifying_database(tmp_path):
    path = tmp_path / "empty.jsonl"
    path.touch()
    database = tmp_path / "events.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE events (state TEXT, payload_json TEXT)")
        connection.executemany("INSERT INTO events VALUES (?,?)", [
            ("delivered", json.dumps({"event_kind": "candidate", "detection_status": "needs_review", "review_reason": "gps_unavailable"})),
            ("ready", json.dumps({"event_kind": "detection", "detection_status": "confirmed"})),
            ("captured", "broken"),
        ])
    before = database.read_bytes()
    result = subprocess.run([sys.executable, "scripts/audit_field_run.py", str(path), "--event-db", str(database)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["events"]["delivered"] == 1
    assert report["events"]["event_kinds"] == {"candidate": 1, "detection": 1}
    assert report["events"]["review_reasons"] == {"gps_unavailable": 1}
    assert report["events"]["damaged_payloads"] == 1
    assert database.read_bytes() == before

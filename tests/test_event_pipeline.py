from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

import numpy as np

from pothole_runtime.event_ledger import EventLedger
from pothole_runtime.event_pipeline import EventPipelineConfig, RoadWatchEventPipeline
from pothole_runtime.gps import FixedTestLocationProvider, GpsFix, GpsFixBuffer
from pothole_runtime.tracking import MultiPotholeTracker


def measurement(index):
    return SimpleNamespace(
        timestamp=datetime(2026, 8, 29, tzinfo=timezone.utc).isoformat(),
        segmentation_confidence=0.9, valid_depth_fraction=0.95, warnings=(),
        quality_status="ok", estimated_surface_area_cm2=120.0 + index,
        estimated_equivalent_diameter_cm=12.4, estimated_robust_depth_cm=4.5,
        estimated_maximum_depth_cm=5.0,
    )


class EventPipelineTests(unittest.TestCase):
    def test_first_sighting_is_durable_before_track_finishes(self):
        mask = np.ones((1, 4, 4), dtype=np.uint8)
        self.pipeline.process_frame(frame_index=0, frame_monotonic=2.0,
            annotated_frame=np.zeros((4, 4, 3)), masks=mask, measurements=[measurement(0)])
        rows = self.ledger._db.execute("SELECT client_event_id,state FROM events").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "captured")
        event = self.ledger.get(rows[0]["client_event_id"])
        self.assertTrue(event.evidence_path.exists())
        audit = self.ledger._db.execute("SELECT detail FROM event_audit WHERE action='sighting'").fetchall()
        self.assertEqual(len(audit), 1)
        import json
        self.assertEqual(json.loads(audit[0]["detail"])["bbox"], [0.0, 0.0, 4.0, 4.0])
        self.assertIsNone(self.ledger.claim_due(999))
        ended = self.pipeline.flush()
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0].payload["event_kind"], "candidate")
        self.assertEqual(ended[0].payload["sighting_count"], 1)

    def test_single_sighting_threshold_is_optional_and_never_invents_measurements(self):
        pipeline = RoadWatchEventPipeline(self.ledger, self.gps,
            EventPipelineConfig("seg", "cal", "depth", single_sighting_confidence=0.85),
            jpeg_encoder=lambda frame: b"jpeg")
        mask = np.ones((1, 4, 4), dtype=np.uint8)
        pipeline.process_frame(frame_index=0, frame_monotonic=2.0,
            annotated_frame=np.zeros((4, 4, 3)), masks=mask, measurements=[measurement(0)])
        self.assertEqual(pipeline.flush()[0].payload["event_kind"], "detection")
        invalid = measurement(0)
        invalid.estimated_robust_depth_cm = None
        pipeline.process_frame(frame_index=1, frame_monotonic=2.1,
            annotated_frame=np.zeros((4, 4, 3)), masks=mask, measurements=[invalid])
        event = pipeline.flush()[0]
        self.assertEqual(event.payload["event_kind"], "candidate")
        self.assertEqual(event.payload["review_reason"], "invalid_measurement")
        self.assertIsNone(event.payload["depth_cm"])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ledger = EventLedger(root / "events.sqlite3", root / "evidence")
        self.gps = GpsFixBuffer()
        self.gps.add(GpsFix(14.6, 121.0, 2.0, quality=1, satellite_count=10, hdop=0.8))
        self.pipeline = RoadWatchEventPipeline(
            self.ledger, self.gps, EventPipelineConfig("seg-v1", "cal-v1", "depth-v1"),
            tracker=MultiPotholeTracker(confirmation_hits=2, max_misses=0),
            jpeg_encoder=lambda frame: b"jpeg",
        )

    def tearDown(self):
        self.ledger.close()
        self.temp.cleanup()

    def test_multiple_potholes_create_independent_ready_events(self):
        masks = np.zeros((2, 20, 40), dtype=np.uint8)
        masks[0, 2:8, 2:8] = 1
        masks[1, 2:9, 25:34] = 1
        frame = np.zeros((20, 40, 3), dtype=np.uint8)
        for index in range(2):
            self.assertEqual(self.pipeline.process_frame(frame_index=index, frame_monotonic=2.0, annotated_frame=frame, masks=masks, measurements=[measurement(0), measurement(1)]), [])
        events = self.pipeline.process_frame(frame_index=2, frame_monotonic=2.1, annotated_frame=frame, masks=np.empty((0, 20, 40)), measurements=[])
        self.assertEqual(len(events), 2)
        self.assertTrue(all(event.state == "ready" for event in events))
        self.assertEqual(len({event.client_event_id for event in events}), 2)
        self.assertEqual(len({event.scene_id for event in events}), 1)
        self.assertTrue(all(event.payload["edge_severity_level"] == "medium" for event in events))
        self.assertEqual(events[0].payload["gps_quality"], "gps")
        self.assertEqual(events[0].payload["measurement_method"], "road-plane-p95-v1")
        self.assertNotIn("pothole_offset_east_m", events[0].payload)

    def test_missing_gps_is_queued_as_candidate_without_invented_location(self):
        pipeline = RoadWatchEventPipeline(
            self.ledger, GpsFixBuffer(), EventPipelineConfig("seg", "cal", "depth"),
            tracker=MultiPotholeTracker(confirmation_hits=1, max_misses=0), jpeg_encoder=lambda frame: b"jpeg",
        )
        mask = np.ones((1, 4, 4), dtype=np.uint8)
        pipeline.process_frame(frame_index=0, frame_monotonic=1.0, annotated_frame=np.zeros((4, 4, 3)), masks=mask, measurements=[measurement(0)])
        event = pipeline.process_frame(frame_index=1, frame_monotonic=2.0, annotated_frame=np.zeros((4, 4, 3)), masks=np.empty((0, 4, 4)), measurements=[])[0]
        self.assertEqual(event.state, "ready")
        self.assertEqual(event.payload["event_kind"], "candidate")
        self.assertIsNone(event.payload["lat"])
        self.assertIsNone(event.payload["lng"])
        self.assertIsNone(self.ledger.claim_due(999, include_candidates=False))

    def test_fixed_test_location_is_upload_ready_without_claiming_satellite_metadata(self):
        pipeline = RoadWatchEventPipeline(
            self.ledger,
            FixedTestLocationProvider(),
            EventPipelineConfig("seg", "cal", "depth"),
            tracker=MultiPotholeTracker(confirmation_hits=1, max_misses=0),
            jpeg_encoder=lambda frame: b"jpeg",
        )
        mask = np.ones((1, 20, 20), dtype=np.uint8)
        frame = np.zeros((20, 20, 3), dtype=np.uint8)
        pipeline.process_frame(
            frame_index=0, frame_monotonic=1.0, annotated_frame=frame,
            masks=mask, measurements=[measurement(0)],
        )

        event = pipeline.process_frame(
            frame_index=1, frame_monotonic=2.0, annotated_frame=frame,
            masks=np.empty((0, 20, 20)), measurements=[],
        )[0]

        self.assertEqual(event.state, "ready")
        self.assertEqual(event.payload["lat"], 14.1007621)
        self.assertEqual(event.payload["lng"], 122.9548663)
        self.assertEqual(event.payload["accuracy_m"], 10.0)
        self.assertEqual(event.payload["gps_quality"], "valid")
        self.assertIsNone(event.payload["satellite_count"])
        self.assertIsNone(event.payload["hdop"])


if __name__ == "__main__":
    unittest.main()

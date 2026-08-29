from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from pothole_runtime.api_contract import (
    PermanentEventError,
    gps_quality_for_nmea,
    multipart_form,
    validate_event_for_upload,
)
from pothole_runtime.event_ledger import EventLedger


class ApiContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ledger = EventLedger(root / "events.sqlite3", root / "evidence")
        self.event_number = 0

    def tearDown(self):
        self.ledger.close()
        self.temp.cleanup()

    def capture_valid_event(self, *, evidence: bytes = b"\xff\xd8\xffjpeg", **overrides):
        self.event_number += 1
        payload = {
            "client_event_id": f"11111111-1111-4111-8111-{self.event_number:012d}",
            "scene_id": "22222222-2222-4222-8222-222222222222",
            "detected_at": datetime(2026, 8, 29, tzinfo=timezone.utc).isoformat(),
            "lat": 14.6,
            "lng": 121.0,
            "accuracy_m": 2.0,
            "model_version": "seg-v1",
            "area_cm2": 120.0,
            "diameter_cm": 12.4,
            "depth_cm": 4.5,
            "segmentation_confidence": 0.9,
            "coordinates_corrected": False,
        }
        payload.update(overrides)
        return self.ledger.capture(payload, evidence)

    def test_nmea_quality_maps_to_api_vocabulary(self):
        self.assertEqual(gps_quality_for_nmea(1), "gps")
        self.assertEqual(gps_quality_for_nmea(2), "dgps")
        self.assertEqual(gps_quality_for_nmea(4), "rtk_fixed")
        self.assertEqual(gps_quality_for_nmea(5), "rtk_float")
        self.assertEqual(gps_quality_for_nmea(6), "valid")

    def test_invalid_nmea_quality_is_permanent(self):
        for quality in (0, -1, 1.0, True):
            with self.subTest(quality=quality):
                with self.assertRaises(PermanentEventError):
                    gps_quality_for_nmea(quality)

    def test_valid_event_builds_canonical_string_form(self):
        event = self.capture_valid_event()
        form = multipart_form(event)
        self.assertEqual(form["client_event_id"], "11111111-1111-4111-8111-000000000001")
        self.assertEqual(form["coordinates_corrected"], "false")
        self.assertEqual(form["evidence_sha256"], event.evidence_sha256)
        validate_event_for_upload(event)

    def test_corrupt_non_jpeg_and_oversized_evidence_fail_permanently(self):
        event = self.capture_valid_event(evidence=b"not-jpeg")
        with self.assertRaisesRegex(PermanentEventError, "JPEG"):
            validate_event_for_upload(event)

        event = self.capture_valid_event()
        event.evidence_path.write_bytes(b"\xff\xd8\xff" + b"x" * 20)
        with self.assertRaisesRegex(PermanentEventError, "size"):
            validate_event_for_upload(event, max_evidence_bytes=10)

    def test_invalid_identifiers_and_naive_timestamp_fail_permanently(self):
        for field, value in (
            ("client_event_id", "not-a-uuid"),
            ("scene_id", "22222222-2222-4222-8222-22222222222A"),
            ("client_event_id", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa".upper()),
            ("detected_at", "2026-08-29T00:00:00"),
        ):
            with self.subTest(field=field, value=value):
                event = self.capture_valid_event(**{field: value})
                with self.assertRaises(PermanentEventError):
                    validate_event_for_upload(event)

    def test_nonfinite_required_numeric_fields_fail_permanently(self):
        for field in ("lat", "lng", "accuracy_m", "area_cm2", "diameter_cm", "depth_cm", "segmentation_confidence"):
            with self.subTest(field=field):
                event = self.capture_valid_event(**{field: "nan"})
                with self.assertRaisesRegex(PermanentEventError, field):
                    validate_event_for_upload(event)

    def test_numeric_domain_boundaries_are_enforced_before_network(self):
        lower_boundary = {
            "lat": -90.0, "lng": -180.0, "accuracy_m": 0.0,
            "area_cm2": 0.000001, "diameter_cm": 0.000001,
            "depth_cm": 0.000001, "segmentation_confidence": 0.0,
            "measurement_confidence": 0.0,
        }
        upper_boundary = {
            "lat": 90.0, "lng": 180.0, "accuracy_m": 0.0,
            "area_cm2": 10_000_000.0, "diameter_cm": 2_000.0,
            "depth_cm": 500.0, "segmentation_confidence": 1.0,
            "measurement_confidence": 1.0,
        }
        validate_event_for_upload(self.capture_valid_event(**lower_boundary))
        validate_event_for_upload(self.capture_valid_event(**upper_boundary))
        invalid = (
            ("lat", -90.000001), ("lat", 90.000001),
            ("lng", -180.000001), ("lng", 180.000001),
            ("accuracy_m", -0.000001),
            ("area_cm2", 0.0), ("area_cm2", 10_000_000.000001),
            ("diameter_cm", 0.0), ("diameter_cm", 2_000.000001),
            ("depth_cm", 0.0), ("depth_cm", 500.000001),
            ("segmentation_confidence", -0.000001), ("segmentation_confidence", 1.000001),
            ("measurement_confidence", -0.000001), ("measurement_confidence", 1.000001),
        )
        for field, value in invalid:
            with self.subTest(field=field, value=value):
                event = self.capture_valid_event(**{field: value})
                with self.assertRaisesRegex(PermanentEventError, field):
                    validate_event_for_upload(event)

    def test_missing_checksum_mismatch_and_missing_evidence_fail_permanently(self):
        event = self.capture_valid_event(model_version=None)
        with self.assertRaisesRegex(PermanentEventError, "model_version"):
            validate_event_for_upload(event)

        event = self.capture_valid_event()
        event.evidence_path.write_bytes(b"\xff\xd8\xffchanged")
        with self.assertRaisesRegex(PermanentEventError, "checksum"):
            validate_event_for_upload(event)

        event = self.capture_valid_event()
        event.evidence_path.unlink()
        with self.assertRaisesRegex(PermanentEventError, "missing or unsafe"):
            validate_event_for_upload(event)


if __name__ == "__main__":
    unittest.main()

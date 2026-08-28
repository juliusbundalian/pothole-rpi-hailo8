import tempfile
from pathlib import Path
import unittest

from pothole_runtime.event_ledger import EventLedger
from pothole_runtime.uploader import RoadWatchUploader


class Response:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


class UploaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ledger = EventLedger(root / "events.sqlite3", root / "evidence")
        self.payload = {
            "client_event_id": "event-1", "scene_id": "scene-1",
            "detected_at": "2026-08-29T00:00:00+00:00", "lat": 14.6,
            "lng": 121.0, "accuracy_m": 3, "model_version": "edge-v1",
            "area_cm2": 100, "diameter_cm": 11.28, "depth_cm": 4.2,
            "segmentation_confidence": 0.9,
        }

    def tearDown(self):
        self.ledger.close()
        self.temp.cleanup()

    def uploader(self, response):
        session = Session(response)
        return RoadWatchUploader(self.ledger, api_url="https://roadwatch.test", device_api_key="secret", session=session, clock=lambda: 100.0, jitter=lambda a, b: a), session

    def test_success_marks_event_delivered_and_sends_checksum(self):
        self.ledger.capture(self.payload, b"jpeg")
        uploader, session = self.uploader(Response(201, {"id": "server-1"}))
        result = uploader.run_once()
        self.assertEqual(result.action, "delivered")
        self.assertEqual(self.ledger.get("event-1").state, "delivered")
        self.assertEqual(len(session.calls[0][1]["data"]["evidence_sha256"]), 64)

    def test_server_failure_retries_but_validation_failure_moves_to_review(self):
        self.ledger.capture(self.payload, b"jpeg")
        uploader, _ = self.uploader(Response(503, {"detail": "down"}))
        self.assertEqual(uploader.run_once().action, "retry")
        self.assertEqual(self.ledger.get("event-1").retry_count, 1)

        second = dict(self.payload, client_event_id="event-2")
        self.ledger.capture(second, b"jpeg2")
        uploader, _ = self.uploader(Response(422, {"detail": "bad measurement"}))
        self.assertEqual(uploader.run_once().action, "review")
        self.assertEqual(self.ledger.get("event-2").state, "review")

    def test_authentication_failure_pauses_future_claims(self):
        self.ledger.capture(self.payload, b"jpeg")
        uploader, session = self.uploader(Response(401, {"detail": "invalid"}))
        self.assertEqual(uploader.run_once().action, "auth_paused")
        self.assertEqual(uploader.run_once().action, "auth_paused")
        self.assertEqual(len(session.calls), 1)


if __name__ == "__main__":
    unittest.main()

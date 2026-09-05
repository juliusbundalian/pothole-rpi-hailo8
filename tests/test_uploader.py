import tempfile
from pathlib import Path
import unittest
import uuid

from pothole_runtime.event_ledger import EventLedger
from pothole_runtime.uploader import RoadWatchUploader


SERVER_ID = "33333333-3333-4333-8333-333333333333"
SCENE_ID = "44444444-4444-4444-8444-444444444444"


class Response:
    def __init__(self, status_code, body, *, headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}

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
    def test_candidate_without_measurements_uploads_only_when_enabled(self):
        event = self.ledger.capture({
            "client_event_id": str(uuid.uuid4()), "scene_id": SCENE_ID,
            "detected_at": "2026-09-01T07:00:00Z", "model_version": "seg-v1",
            "segmentation_confidence": 0.6, "event_kind": "candidate",
            "detection_status": "needs_review", "review_reason": "missing_gps",
            "sighting_count": 1, "lat": None, "lng": None,
            "area_cm2": None, "diameter_cm": None, "depth_cm": None,
        }, b"\xff\xd8\xffjpeg")
        uploader, session = self.uploader(Response(201, {"id": SERVER_ID, "duplicate": False}))
        self.assertEqual(uploader.run_once().action, "idle")
        self.assertEqual(self.ledger.get(event.client_event_id).state, "ready")
        uploader.candidate_upload_enabled = True
        self.assertEqual(uploader.run_once().action, "delivered")
        args, kwargs = session.calls[0]
        self.assertEqual(args[0], "https://roadwatch.test/candidates")
        self.assertNotIn("lat", kwargs["data"])
        self.assertNotIn("event_kind", kwargs["data"])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ledger = EventLedger(root / "events.sqlite3", root / "evidence")
    def capture(self, client_event_id, *, evidence=b"\xff\xd8\xffjpeg"):
        return self.ledger.capture({
            "client_event_id": client_event_id, "scene_id": SCENE_ID,
            "detected_at": "2026-08-29T00:00:00+00:00", "lat": 14.6,
            "lng": 121.0, "accuracy_m": 3, "model_version": "edge-v1",
            "area_cm2": 100, "diameter_cm": 11.28, "depth_cm": 4.2,
            "segmentation_confidence": 0.9,
        }, evidence)

    def tearDown(self):
        self.ledger.close()
        self.temp.cleanup()

    def uploader(self, response, *, jitter=lambda a, b: a):
        session = Session(response)
        return RoadWatchUploader(self.ledger, api_url="https://roadwatch.test", device_api_key="secret", session=session, clock=lambda: 100.0, jitter=jitter), session

    def next_retry_at(self, client_event_id):
        return self.ledger._db.execute(
            "SELECT next_retry_at FROM events WHERE client_event_id=?", (client_event_id,)
        ).fetchone()[0]

    def last_error(self, client_event_id):
        return self.ledger._db.execute(
            "SELECT last_error FROM events WHERE client_event_id=?", (client_event_id,)
        ).fetchone()[0]

    def test_new_and_duplicate_acknowledgements_require_matching_semantics(self):
        self.capture("11111111-1111-4111-8111-111111111111")
        uploader, _ = self.uploader(Response(201, {"id": SERVER_ID, "duplicate": False}))
        self.assertEqual(uploader.run_once().action, "delivered")

        self.capture("22222222-2222-4222-8222-222222222222")
        uploader, _ = self.uploader(Response(200, {"id": SERVER_ID, "duplicate": True}))
        self.assertEqual(uploader.run_once().action, "delivered")

    def test_malformed_or_semantically_wrong_success_retries(self):
        for status, body in [
            (201, {"id": "not-a-uuid", "duplicate": False}),
            (201, {"id": SERVER_ID, "duplicate": True}),
            (200, {"id": SERVER_ID, "duplicate": False}),
        ]:
            with self.subTest(status=status, body=body):
                event_id = str(uuid.uuid4())
                self.capture(event_id)
                uploader, _ = self.uploader(Response(status, body))
                self.assertEqual(uploader.run_once().action, "retry")

    def test_permanently_invalid_evidence_moves_to_review_without_network(self):
        event = self.capture(str(uuid.uuid4()), evidence=b"not-jpeg")
        uploader, session = self.uploader(Response(201, {"id": SERVER_ID, "duplicate": False}))
        self.assertEqual(uploader.run_once().action, "review")
        self.assertEqual(self.ledger.get(event.client_event_id).state, "review")
        self.assertEqual(session.calls, [])

    def test_429_honors_only_bounded_integer_retry_after(self):
        event = self.capture(str(uuid.uuid4()))
        uploader, _ = self.uploader(Response(429, {"detail": "slow down"}, headers={"Retry-After": "120"}))
        self.assertEqual(uploader.run_once().action, "retry")
        self.assertEqual(self.next_retry_at(event.client_event_id), 220.0)

    def test_invalid_retry_after_values_fall_back_to_jittered_exponential_delay(self):
        for value in ("0", "301", "1.5", "Wed, 21 Oct 2015 07:28:00 GMT", None):
            with self.subTest(value=value):
                event = self.capture(str(uuid.uuid4()))
                headers = {} if value is None else {"Retry-After": value}
                uploader, _ = self.uploader(Response(429, {"detail": "slow down"}, headers=headers), jitter=lambda a, b: b)
                self.assertEqual(uploader.run_once().action, "retry")
                self.assertEqual(self.next_retry_at(event.client_event_id), 101.25)

    def test_server_failure_retries(self):
        event = self.capture(str(uuid.uuid4()))
        uploader, _ = self.uploader(Response(503, {"detail": "down"}))
        self.assertEqual(uploader.run_once().action, "retry")
        self.assertEqual(self.ledger.get(event.client_event_id).retry_count, 1)

    def test_validation_failure_response_moves_to_review(self):
        event = self.capture(str(uuid.uuid4()))
        uploader, _ = self.uploader(Response(422, {"detail": "bad measurement"}))
        self.assertEqual(uploader.run_once().action, "review")
        self.assertEqual(self.ledger.get(event.client_event_id).state, "review")

    def test_reflected_device_key_and_credential_text_are_not_public_errors(self):
        for response_detail, expected in (
            ("secret", "HTTP 422: [REDACTED]"),
            ("X-Device-API-Key: attacker-supplied-key", "HTTP 422: request rejected"),
        ):
            with self.subTest(response_detail=response_detail):
                event = self.capture(str(uuid.uuid4()))
                uploader, _ = self.uploader(Response(422, {"detail": response_detail}))

                result = uploader.run_once()

                self.assertEqual(result.detail, expected)
                self.assertEqual(self.last_error(event.client_event_id), expected)
                self.assertNotIn("secret", result.detail)
                self.assertNotIn("attacker-supplied-key", result.detail)

    def test_final_http_error_is_bounded_to_500_characters_in_result_and_ledger(self):
        event = self.capture(str(uuid.uuid4()))
        uploader, _ = self.uploader(Response(422, {"detail": "x" * 1000}))

        result = uploader.run_once()
        stored = self.last_error(event.client_event_id)

        self.assertEqual(result.detail, stored)
        self.assertEqual(len(result.detail), 500)
        self.assertTrue(result.detail.startswith("HTTP 422: "))

    def test_authentication_failure_pauses_future_claims(self):
        self.capture(str(uuid.uuid4()))
        uploader, session = self.uploader(Response(401, {"detail": "invalid"}))
        self.assertEqual(uploader.run_once().action, "auth_paused")
        self.assertEqual(uploader.run_once().action, "auth_paused")
        self.assertEqual(len(session.calls), 1)


if __name__ == "__main__":
    unittest.main()

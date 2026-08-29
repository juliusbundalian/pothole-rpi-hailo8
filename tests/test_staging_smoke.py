import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import UUID, uuid5

from pothole_runtime.connection import ApiConnectionConfig
from pothole_runtime.staging_smoke import SMOKE_NAMESPACE, run_staging_smoke


SERVER_ID = "33333333-3333-4333-8333-333333333333"


class Response:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def config_for(environment):
    return ApiConnectionConfig(
        environment=environment,
        api_url="https://staging-api.roadwatch.example/api/",
        device_api_key="test-device-key",
    )


class StagingSmokeTests(unittest.TestCase):
    def setUp(self):
        fixture_path = Path(__file__).parents[1] / "contracts" / "pi-connection-v1.json"
        self.fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

    def test_smoke_refuses_non_staging_before_fixture_or_network(self):
        for environment in ("development", "production"):
            with self.subTest(environment=environment):
                session = FakeSession([])
                with self.assertRaisesRegex(ValueError, "staging"):
                    run_staging_smoke(config_for(environment), {}, "run-001", session)
                self.assertEqual(session.calls, [])

    def test_smoke_requires_201_then_200_with_same_id_and_identical_requests(self):
        session = FakeSession([
            Response(201, {"id": SERVER_ID, "duplicate": False}),
            Response(200, {"id": SERVER_ID, "duplicate": True}),
        ])
        monotonic_values = iter((10.0, 12.5))
        report = run_staging_smoke(
            config_for("staging"),
            self.fixture,
            "run-001",
            session,
            clock=lambda: next(monotonic_values),
        )

        expected_event = str(uuid5(SMOKE_NAMESPACE, "pi-connection-v1:run-001:event"))
        expected_scene = str(uuid5(SMOKE_NAMESPACE, "pi-connection-v1:run-001:scene"))
        self.assertEqual(report, {
            "ok": True,
            "endpoint_host": "staging-api.roadwatch.example",
            "client_event_id": expected_event,
            "server_detection_id": SERVER_ID,
            "status_codes": [201, 200],
            "elapsed_seconds": 2.5,
        })
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0]["url"], "https://staging-api.roadwatch.example/api/detections")
        self.assertEqual(session.calls[0]["data"], session.calls[1]["data"])
        self.assertEqual(session.calls[0]["data"]["client_event_id"], expected_event)
        self.assertEqual(session.calls[0]["data"]["scene_id"], expected_scene)
        self.assertEqual(session.calls[0]["timeout"], (5.0, 20.0))
        self.assertEqual(session.calls[0]["headers"], {"X-Device-API-Key": "test-device-key"})
        self.assertEqual(session.calls[0]["files"]["image"][0], "staging-smoke.jpg")
        self.assertEqual(session.calls[0]["files"]["image"][2], "image/jpeg")
        self.assertEqual(session.calls[0]["files"]["image"][1], session.calls[1]["files"]["image"][1])
        self.assertNotIn("test-device-key", json.dumps(report))

    def test_smoke_rejects_mismatched_server_ids(self):
        session = FakeSession([
            Response(201, {"id": SERVER_ID, "duplicate": False}),
            Response(200, {"id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "duplicate": True}),
        ])
        with self.assertRaisesRegex(ValueError, "same detection ID"):
            run_staging_smoke(config_for("staging"), self.fixture, "run-001", session)

    def test_smoke_validates_base64_checksum_and_jpeg_before_network(self):
        for changed_fixture, error in (
            ({**self.fixture, "evidence_base64": "%%%"}, "base64"),
            ({**self.fixture, "evidence_base64": base64.b64encode(b"not-jpeg").decode()}, "checksum"),
            ({
                **self.fixture,
                "evidence_base64": base64.b64encode(b"not-jpeg").decode(),
                "form": {
                    **self.fixture["form"],
                    "evidence_sha256": hashlib.sha256(b"not-jpeg").hexdigest(),
                },
            }, "JPEG"),
            ({**self.fixture, "evidence_base64": base64.b64encode(b"\xff\xd8\xffbytes").decode(), "form": {**self.fixture["form"], "evidence_sha256": hashlib.sha256(b"not-the-image").hexdigest()}}, "checksum"),
        ):
            with self.subTest(error=error):
                session = FakeSession([])
                with self.assertRaisesRegex(ValueError, error):
                    run_staging_smoke(config_for("staging"), changed_fixture, "run-001", session)
                self.assertEqual(session.calls, [])

    def test_cli_refuses_unconfirmed_write_without_loading_credentials(self):
        script = Path(__file__).parents[1] / "scripts" / "smoke_api_connection.py"
        environment = {key: value for key, value in os.environ.items() if key != "ROADWATCH_DEVICE_API_KEY"}
        environment["ROADWATCH_ENVIRONMENT"] = "staging"
        environment["ROADWATCH_API_URL"] = "https://staging-api.roadwatch.example"
        result = subprocess.run(
            [sys.executable, str(script), "--run-id", "refusal-check"],
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--confirm-staging-write", result.stderr)
        self.assertNotIn("ROADWATCH_DEVICE_API_KEY", result.stderr)

    def test_cli_help_does_not_require_credentials(self):
        script = Path(__file__).parents[1] / "scripts" / "smoke_api_connection.py"
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("confirm-staging-write", result.stdout)


if __name__ == "__main__":
    unittest.main()

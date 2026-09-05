import unittest
import tempfile
import os
from pathlib import Path
from unittest.mock import patch
from pothole_runtime.event_ledger import EventLedger
from pothole_runtime.headless import HeadlessResources, main

from pothole_runtime.gps import FixedTestLocationProvider, GpsFixBuffer, NeoM8NReader
from pothole_runtime.headless import build_location_resources


class HeadlessLocationTests(unittest.TestCase):
    def test_preview_option_reaches_camera_app_without_being_disabled(self):
        from pothole_runtime.app import build_parser
        self.assertTrue(build_parser().parse_args(["--preview"]).preview)
        with patch("pothole_runtime.headless.HeadlessResources") as factory:
            with patch("pothole_runtime.headless.app.main", return_value=0) as run:
                self.assertEqual(main(["--preview"]), 0)
                args, dependencies = run.call_args.args
                self.assertIn("--preview", args)
                self.assertNotIn("--no-preview", args)
                self.assertIs(dependencies.event_processor, factory.return_value.pipeline)
    def test_startup_keeps_old_delivered_images(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = EventLedger(root / "events.sqlite3", root / "evidence")
            event = ledger.capture({"client_event_id": "old", "scene_id": "s"}, b"jpeg")
            ledger.claim_due(0)
            ledger.mark_delivered("old", "server")
            ledger._db.execute("UPDATE events SET acknowledged_at='2020-01-01T00:00:00+00:00'")
            ledger._db.commit()
            ledger.close()
            with patch.dict(os.environ, {
                "ROADWATCH_ENVIRONMENT": "production", "ROADWATCH_API_URL": "https://example.com",
                "ROADWATCH_DEVICE_API_KEY": "test", "ROADWATCH_STATE_DIR": directory,
                "ROADWATCH_LOCATION_SOURCE": "fixed_test",
                "ROADWATCH_FIXED_LOCATION_CONFIRM": "SAN_LORENZO_RUIZ_TEST_ONLY",
            }):
                resources = HeadlessResources()
                try:
                    self.assertTrue(event.evidence_path.exists())
                    self.assertEqual(resources.ledger.get("old").state, "delivered")
                finally:
                    resources.close()
    def test_fixed_test_mode_requires_exact_safety_confirmation(self):
        for confirmation in (None, "", "yes", "SAN_LORENZO_RUIZ_TEST"):
            with self.subTest(confirmation=confirmation):
                environment = {"ROADWATCH_LOCATION_SOURCE": "fixed_test"}
                if confirmation is not None:
                    environment["ROADWATCH_FIXED_LOCATION_CONFIRM"] = confirmation
                with self.assertRaisesRegex(ValueError, "confirmation"):
                    build_location_resources(environment)

    def test_fixed_test_mode_does_not_open_serial_device(self):
        def forbidden_serial(*_args, **_kwargs):
            raise AssertionError("fixed test mode attempted to open serial GPS")

        provider, reader, stream = build_location_resources(
            {
                "ROADWATCH_LOCATION_SOURCE": "fixed_test",
                "ROADWATCH_FIXED_LOCATION_CONFIRM": "SAN_LORENZO_RUIZ_TEST_ONLY",
            },
            serial_factory=forbidden_serial,
        )

        self.assertIsInstance(provider, FixedTestLocationProvider)
        self.assertIsNone(reader)
        self.assertIsNone(stream)

    def test_default_mode_retains_serial_gps_reader(self):
        class FakeStream:
            def readline(self):
                return b""

        stream = FakeStream()

        def serial_factory(port, baud, *, timeout):
            self.assertEqual((port, baud, timeout), ("/dev/test-gps", 38400, 1.0))
            return stream

        provider, reader, actual_stream = build_location_resources(
            {"ROADWATCH_GPS_PORT": "/dev/test-gps", "ROADWATCH_GPS_BAUD": "38400"},
            serial_factory=serial_factory,
        )

        self.assertIsInstance(provider, GpsFixBuffer)
        self.assertIsInstance(reader, NeoM8NReader)
        self.assertIs(actual_stream, stream)


if __name__ == "__main__":
    unittest.main()

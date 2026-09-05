import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from scripts.preflight_api_connection import _check_state_dir, run_preflight, main


def environment_values(state_dir):
    return {
        "ROADWATCH_ENVIRONMENT": "production",
        "ROADWATCH_API_URL": "https://api.roadwatch.example",
        "ROADWATCH_DEVICE_API_KEY": "example-device-key",
        "ROADWATCH_STATE_DIR": state_dir,
    }


class PreflightApiConnectionTests(unittest.TestCase):
    def test_allow_offline_still_requires_valid_local_configuration(self):
        with mock.patch.dict(os.environ, environment_values(self.temp.name), clear=True):
            with mock.patch("scripts.preflight_api_connection._http_probe", side_effect=TimeoutError):
                with mock.patch("builtins.print"):
                    self.assertEqual(main(["--allow-offline"]), 0)
                    self.assertEqual(main([]), 1)
                    with mock.patch.dict(os.environ, {"ROADWATCH_DEVICE_API_KEY": ""}):
                        self.assertEqual(main(["--allow-offline"]), 1)
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_preflight_is_redacted_and_does_not_send_device_key(self):
        calls = []
        report = run_preflight(
            environment_values(self.temp.name),
            lambda url, timeout: calls.append((url, timeout)) or 200,
        )
        self.assertTrue(report["ok"])
        self.assertEqual(calls, [("https://api.roadwatch.example/", (5.0, 10.0))])
        self.assertEqual(report["endpoint_host"], "api.roadwatch.example")
        self.assertEqual(report["checks"], {
            "configuration": "valid",
            "state": "writable",
            "api": "reachable",
        })
        self.assertEqual(report["http_status"], 200)
        self.assertNotIn("example-device-key", json.dumps(report))

    def test_preflight_reports_bounded_probe_failure(self):
        def fail(url, timeout):
            raise TimeoutError("credential example-device-key must not leak")

        report = run_preflight(environment_values(self.temp.name), fail)
        self.assertFalse(report["ok"])
        self.assertEqual(report["checks"]["api"], "unreachable")
        self.assertNotIn("credential", json.dumps(report))
        self.assertNotIn("example-device-key", json.dumps(report))

    def test_preflight_rejects_invalid_configuration_without_probing(self):
        values = environment_values(self.temp.name)
        values["ROADWATCH_API_URL"] = "https://example-device-key@api.roadwatch.example"
        report = run_preflight(values, lambda url, timeout: self.fail("probe must not run"))
        self.assertFalse(report["ok"])
        self.assertEqual(report["checks"]["configuration"], "invalid")
        self.assertNotIn("example-device-key", json.dumps(report))

    def test_script_help_runs_without_starting_a_preflight(self):
        script = Path(__file__).parents[1] / "scripts" / "preflight_api_connection.py"
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("without authentication", result.stdout)

    def test_state_directory_cleanup_runs_after_post_creation_failure(self):
        real_close = os.close

        def close_then_fail(descriptor):
            real_close(descriptor)
            raise OSError("close failed")

        with mock.patch("scripts.preflight_api_connection.os.close", close_then_fail):
            with mock.patch("scripts.preflight_api_connection.Path.unlink") as unlink:
                self.assertFalse(_check_state_dir(Path(self.temp.name)))

        unlink.assert_called_once()

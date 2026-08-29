import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.preflight_api_connection import run_preflight


def environment_values(state_dir):
    return {
        "ROADWATCH_ENVIRONMENT": "production",
        "ROADWATCH_API_URL": "https://api.roadwatch.example",
        "ROADWATCH_DEVICE_API_KEY": "example-device-key",
        "ROADWATCH_STATE_DIR": state_dir,
    }


class PreflightApiConnectionTests(unittest.TestCase):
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

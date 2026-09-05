import os
import subprocess
import tempfile
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = REPOSITORY_ROOT / "scripts" / "run_production_boot.sh"


class ProductionBootLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.app_dir = self.root / "app"
        self.config_dir = self.root / "config"
        self.app_dir.mkdir()
        self.config_dir.mkdir()
        (self.app_dir / "results").mkdir()
        (self.app_dir / "scripts").mkdir()
        (self.app_dir / ".venv" / "bin").mkdir(parents=True)

        (self.config_dir / "production.env").write_text(
            "ROADWATCH_ENVIRONMENT=production\n"
            "ROADWATCH_API_URL=https://example.invalid\n",
            encoding="utf-8",
        )
        calibration_dir = self.config_dir / "calibration"
        calibration_dir.mkdir()
        (calibration_dir / "synthetic-test-imx296-6mm-mirage-g4-v1.yaml").write_text(
            "calibration_id: synthetic-test-imx296-6mm-mirage-g4-v1\n",
            encoding="utf-8",
        )
        (
            calibration_dir
            / "synthetic-test-imx296-6mm-mirage-g4-v1-camera.yaml"
        ).write_text("camera: 0\n", encoding="utf-8")

        self.call_log = self.root / "calls.log"
        self._write_executable(
            self.app_dir / ".venv" / "bin" / "python",
            "#!/bin/sh\n"
            "printf 'python:%s\\n' \"$*\" >> \"$RW_TEST_CALL_LOG\"\n",
        )
        self._write_executable(
            self.app_dir / "start-headless.sh",
            "#!/bin/sh\n"
            "printf 'headless:%s\\n' \"$*\" >> \"$RW_TEST_CALL_LOG\"\n"
            "printf 'surface:%s\\n' \"$ROADWATCH_SURFACE_TYPE\" >> \"$RW_TEST_CALL_LOG\"\n"
            "printf 'location:%s\\n' \"$ROADWATCH_LOCATION_SOURCE\" >> \"$RW_TEST_CALL_LOG\"\n",
        )

    def _write_executable(self, path, contents):
        path.write_text(contents, encoding="utf-8")
        path.chmod(0o755)

    def _run_launcher(self, *arguments):
        environment = os.environ.copy()
        environment.update(
            {
                "RW_APP_DIR": str(self.app_dir),
                "RW_CONFIG_DIR": str(self.config_dir),
                "RW_TEST_CALL_LOG": str(self.call_log),
            }
        )
        return subprocess.run(
            ["bash", str(LAUNCHER), *arguments],
            check=False,
            capture_output=True,
            env=environment,
            text=True,
        )

    def test_launcher_runs_preflight_then_continuous_headless_capture(self):
        result = self._run_launcher()

        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.call_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(calls[0], "python:scripts/preflight_api_connection.py --allow-offline")
        self.assertIn("--camera global-shutter", calls[1])
        self.assertIn("--max-frames 0", calls[1])
        self.assertIn("--no-preview --no-record", calls[1])
        self.assertRegex(calls[1], r"--jsonl results/[^ ]+-headless\.jsonl")
        self.assertRegex(calls[1], r"--run-manifest results/[^ ]+-manifest\.json")
        self.assertEqual(calls[2], "surface:concrete")
        self.assertEqual(calls[3], "location:fixed_test")

    def test_preview_launcher_passes_preview_to_event_runtime(self):
        result = self._run_launcher("--preview")
        self.assertEqual(result.returncode, 0, result.stderr)
        invocation = self.call_log.read_text().splitlines()[1]
        self.assertIn("--preview", invocation)
        self.assertNotIn("--no-preview", invocation)

    def test_launcher_stops_before_preflight_when_calibration_is_missing(self):
        (
            self.config_dir
            / "calibration"
            / "synthetic-test-imx296-6mm-mirage-g4-v1-camera.yaml"
        ).unlink()

        result = self._run_launcher()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing or unreadable", result.stderr)
        self.assertFalse(self.call_log.exists())


if __name__ == "__main__":
    unittest.main()

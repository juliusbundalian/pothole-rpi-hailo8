from pathlib import Path
import tempfile
import unittest

from scripts.check_clean_release import check_paths


class ReleaseHygieneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, relative_path: str, content: str | bytes) -> Path:
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def test_safe_source_and_example_environment_are_allowed(self):
        paths = [
            self.write("pothole_runtime/example.py", "VALUE = 'safe'\n"),
            self.write(
                "config/roadwatch.env.example",
                "ROADWATCH_DEVICE_API_KEY=rw_replace_with_registered_device_key\n",
            ),
        ]

        self.assertEqual(check_paths(self.root, paths), [])

    def test_realistic_device_credential_is_rejected(self):
        path = self.write(
            "config/accidental.env",
            "ROADWATCH_DEVICE_API_KEY=" + "rw_live_" + "4f9a7c2d1e8b6a3c5d0f\n",
        )

        findings = check_paths(self.root, [path])

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].code, "secret")
        self.assertEqual(findings[0].path, "config/accidental.env")

    def test_local_state_evidence_and_model_binaries_are_rejected(self):
        paths = [
            self.write("roadwatch_state/events.sqlite3", b"SQLite format 3\x00"),
            self.write("roadwatch_state/evidence/event.jpg", b"\xff\xd8\xff"),
            self.write("models/source/model.pt", b"weights"),
            self.write("models/hailo/current/model.hef", b"compiled"),
        ]

        findings = check_paths(self.root, paths)

        self.assertEqual(
            [(finding.code, finding.path) for finding in findings],
            [
                ("generated-artifact", "models/hailo/current/model.hef"),
                ("generated-artifact", "models/source/model.pt"),
                ("local-state", "roadwatch_state/events.sqlite3"),
                ("local-state", "roadwatch_state/evidence/event.jpg"),
            ],
        )

    def test_file_larger_than_release_limit_is_rejected(self):
        path = self.write("docs/oversized.bin", b"x" * 1025)

        findings = check_paths(self.root, [path], max_file_bytes=1024)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].code, "oversized")
        self.assertEqual(findings[0].path, "docs/oversized.bin")

    def test_secret_is_detected_beyond_two_megabytes(self):
        content = b"x" * (2 * 1024 * 1024 + 1)
        content += b"\nTOKEN=" + b"rw_live_" + b"9e4f7a1c6d2b8f0a3c5e\n"
        path = self.write("docs/large-notebook.txt", content)

        findings = check_paths(self.root, [path])

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].code, "secret")

    def test_path_outside_repository_is_rejected_without_reading_it(self):
        outside = Path(self.temp.name).parent / "roadwatch-outside-secret.txt"

        findings = check_paths(self.root, [outside])

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].code, "outside-root")


if __name__ == "__main__":
    unittest.main()

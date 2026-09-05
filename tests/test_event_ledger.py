import tempfile
import threading
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest

from pothole_runtime.event_ledger import EventLedger


class EventLedgerTests(unittest.TestCase):
    def test_first_capture_survives_process_exit_without_cleanup(self):
        root = Path(self.temp.name) / "crash"
        script = """
import os,sys
from pathlib import Path
from pothole_runtime.event_ledger import EventLedger
root=Path(sys.argv[1])
ledger=EventLedger(root/'events.sqlite3',root/'evidence')
ledger.capture({'client_event_id':'crash','scene_id':'s','event_kind':'candidate'},b'persisted',state='captured')
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", script, str(root)], check=True)
        recovered = EventLedger(root / "events.sqlite3", root / "evidence")
        try:
            self.assertEqual(recovered.recover_captured(), 1)
            self.assertEqual(recovered.get("crash").evidence_path.read_bytes(), b"persisted")
            self.assertEqual(recovered.get("crash").state, "ready")
        finally:
            recovered.close()

    def test_captured_evidence_survives_restart_and_is_recovered_for_review(self):
        event = self.ledger.capture({"client_event_id": "early", "scene_id": "scene",
                                     "event_kind": "candidate", "review_reason": "unconfirmed"},
                                    b"first", state="captured")
        self.assertIsNone(self.ledger.claim_due(0))
        self.ledger.close()
        self.ledger = EventLedger(Path(self.temp.name) / "events.sqlite3", Path(self.temp.name) / "evidence")
        self.assertEqual(self.ledger.recover_captured(), 1)
        recovered = self.ledger.get("early")
        self.assertEqual(recovered.state, "ready")
        self.assertEqual(recovered.payload["review_reason"], "interrupted_before_finalization")
        self.assertEqual(event.evidence_path.read_bytes(), b"first")

    def test_better_evidence_replaces_only_captured_bundle_and_freezes_on_queue(self):
        payload = {"client_event_id": "best", "scene_id": "scene", "event_kind": "candidate"}
        first = self.ledger.capture(payload, b"first", state="captured")
        revised = self.ledger.update_captured("best", {**payload, "sighting_count": 2}, b"better")
        self.assertEqual(revised.evidence_path.read_bytes(), b"better")
        self.assertEqual(first.evidence_path.read_bytes(), b"first")
        self.ledger.finalize_capture("best", revised.payload)
        with self.assertRaises(RuntimeError):
            self.ledger.update_captured("best", payload, b"changed")
        self.assertEqual(self.ledger.get("best").evidence_path.read_bytes(), b"better")

    def test_disabled_candidates_do_not_block_legacy_detections(self):
        self.ledger.capture({"client_event_id": "candidate", "scene_id": "s", "event_kind": "candidate"}, b"jpeg")
        self.ledger.capture({"client_event_id": "detection", "scene_id": "s"}, b"jpeg")
        self.assertEqual(self.ledger.claim_due(0, include_candidates=False).client_event_id, "detection")
        self.assertIsNone(self.ledger.claim_due(0, include_candidates=False))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ledger = EventLedger(root / "events.sqlite3", root / "evidence")

    def tearDown(self):
        self.ledger.close()
        self.temp.cleanup()

    def test_capture_is_atomic_and_claim_delivery_is_persistent(self):
        event = self.ledger.capture({"client_event_id": "event-1", "scene_id": "scene-1", "depth_cm": 4.2}, b"jpeg")
        self.assertEqual(event.state, "ready")
        self.assertEqual(event.evidence_path.read_bytes(), b"jpeg")
        claimed = self.ledger.claim_due(0)
        self.assertEqual(claimed.state, "uploading")
        self.ledger.mark_delivered("event-1", "server-1")
        self.assertEqual(self.ledger.get("event-1").state, "delivered")

    def test_retry_and_restart_recovery(self):
        self.ledger.capture({"client_event_id": "event-2", "scene_id": "scene-1"}, b"jpeg")
        self.ledger.claim_due(0)
        self.ledger.schedule_retry("event-2", next_retry_at=10, error="offline")
        self.assertIsNone(self.ledger.claim_due(9))
        retried = self.ledger.claim_due(10)
        self.assertEqual(retried.retry_count, 1)
        self.assertEqual(self.ledger.recover_uploading(), 1)
        self.assertEqual(self.ledger.get("event-2").state, "ready")

    def test_duplicate_identity_does_not_overwrite_evidence(self):
        payload = {"client_event_id": "same", "scene_id": "scene"}
        self.ledger.capture(payload, b"first")
        with self.assertRaises(FileExistsError):
            self.ledger.capture(payload, b"second")
        self.assertEqual(self.ledger.get("same").evidence_path.read_bytes(), b"first")

    def test_capture_and_upload_claim_can_use_different_threads(self):
        self.ledger.capture({"client_event_id": "threaded", "scene_id": "scene"}, b"jpeg")
        claimed = []
        thread = threading.Thread(target=lambda: claimed.append(self.ledger.claim_due(0)))
        thread.start()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(claimed[0].client_event_id, "threaded")

    def test_only_expired_delivered_evidence_is_pruned(self):
        self.ledger.capture({"client_event_id": "delivered", "scene_id": "scene"}, b"old")
        claimed = self.ledger.claim_due(0)
        self.ledger.mark_delivered(claimed.client_event_id, "server")
        self.ledger.capture({"client_event_id": "unsent", "scene_id": "scene"}, b"keep")
        removed = self.ledger.prune_delivered(datetime.now(timezone.utc) + timedelta(seconds=1))
        self.assertEqual(removed, 1)
        with self.assertRaises(KeyError):
            self.ledger.get("delivered")
        self.assertTrue(self.ledger.get("unsent").evidence_path.exists())


if __name__ == "__main__":
    unittest.main()

import unittest

from pothole_runtime.tracking import MultiPotholeTracker, Observation


def observation(box, frame, quality=0.8):
    return Observation(box, 0.9, frame, float(frame), {"depth_cm": 4.0}, f"frame-{frame}", quality)


class TrackingTests(unittest.TestCase):
    def test_motion_prediction_associates_third_box_without_last_box_overlap(self):
        tracker = MultiPotholeTracker()
        for frame, x in enumerate((0, 10, 30)):
            tracker.update([observation((x, 0, x + 20, 20), frame)])
        self.assertEqual(len(tracker.flush()), 1)

    def test_elapsed_timeout_preserves_a_single_candidate(self):
        tracker = MultiPotholeTracker(keep_unconfirmed=True, max_gap_s=0.5)
        tracker.update([observation((0, 0, 20, 20), 0)])
        self.assertEqual(tracker.update([], frame_monotonic=0.4), [])
        ended = tracker.update([], frame_monotonic=0.6)
        self.assertEqual(len(ended), 1)
        self.assertFalse(ended[0].confirmed)
        self.assertEqual(ended[0].hits, 1)

    def test_two_visible_potholes_remain_separate_and_finalize_once(self):
        tracker = MultiPotholeTracker(confirmation_hits=3, max_misses=1)
        for frame in range(3):
            self.assertEqual(tracker.update([
                observation((10 + frame, 10, 30 + frame, 30), frame),
                observation((100 + frame, 10, 125 + frame, 35), frame),
            ]), [])
        self.assertEqual(tracker.update([]), [])
        finalized = tracker.update([])
        self.assertEqual(len(finalized), 2)
        self.assertEqual(len({item.track_id for item in finalized}), 2)
        self.assertEqual(len({item.scene_id for item in finalized}), 1)

    def test_short_lived_false_positive_is_rejected(self):
        tracker = MultiPotholeTracker(confirmation_hits=3, max_misses=0)
        tracker.update([observation((0, 0, 20, 20), 0)])
        self.assertEqual(tracker.update([]), [])

    def test_best_quality_frame_is_retained(self):
        tracker = MultiPotholeTracker(confirmation_hits=2, max_misses=0)
        tracker.update([observation((0, 0, 20, 20), 0, quality=0.5)])
        tracker.update([observation((1, 0, 21, 20), 1, quality=0.95)])
        finalized = tracker.update([])
        self.assertEqual(finalized[0].best.evidence, "frame-1")


if __name__ == "__main__":
    unittest.main()

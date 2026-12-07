"""FIFO and identity checks without Discord or storage."""

import unittest
from pathlib import Path

from bot.queue import MusicQueue, Track


class QueueTests(unittest.TestCase):
    def test_automatic_fifo_unique_track_ids_and_snapshot(self):
        queue = MusicQueue()
        a = Track("a.mp3", Path("/a.mp3"), "A", database_id=7)
        b = Track("nested/a.mp3", Path("/nested/a.mp3"), "A", database_id=8)
        self.assertTrue(queue.add(a))
        self.assertTrue(queue.add(b))
        snapshot = queue.snapshot()
        self.assertFalse(queue.add(Track("a.mp3", Path("/different"), "Duplicate")))
        self.assertEqual(queue.ids(), {"a.mp3", "nested/a.mp3"})
        self.assertEqual(queue.pop(), a)
        self.assertEqual(snapshot, (a, b))
        self.assertEqual(queue.pop(), b)
        self.assertIsNone(queue.pop())

    def test_remove_is_one_based_and_clear_counts(self):
        queue = MusicQueue()
        tracks = [Track(str(i), Path(str(i)), str(i)) for i in range(3)]
        for track in tracks:
            queue.add(track)
        self.assertIsNone(queue.remove(0))
        self.assertIsNone(queue.remove(4))
        self.assertEqual(queue.remove(2), tracks[1])
        self.assertEqual(queue.snapshot(), (tracks[0], tracks[2]))
        self.assertEqual(queue.clear(), 2)
        self.assertEqual(queue.clear(), 0)
        self.assertEqual(len(queue), 0)

    def test_queues_are_independent(self):
        a, b = MusicQueue(), MusicQueue()
        a.add(Track("x", Path("x"), "X"))
        self.assertEqual(len(b), 0)

    def test_manual_fifo_precedes_automatic_fifo(self):
        queue = MusicQueue()
        a = Track("a", Path("a"), "A")
        b = Track("b", Path("b"), "B", source="recommendation")
        m = Track("m", Path("m"), "M", source="manual")
        n = Track("n", Path("n"), "N", source="manual")
        for track in (a, m, b, n):
            self.assertTrue(queue.add(track))
        self.assertEqual(queue.snapshot(), (m, n, a, b))
        self.assertEqual([queue.pop() for _ in range(4)], [m, n, a, b])

    def test_manual_and_automatic_limits_are_independent(self):
        queue = MusicQueue()
        for i in range(25):
            self.assertTrue(queue.add(Track(f"m{i}", Path(str(i)), str(i), source="manual")))
        for i in range(3):
            self.assertTrue(queue.add(Track(f"a{i}", Path(str(i)), str(i))))
        self.assertEqual(len(queue), 28)
        self.assertEqual(queue.manual_count, 25)
        self.assertEqual(queue.automatic_count, 3)
        self.assertFalse(queue.add(Track("m-full", Path("x"), "X", source="manual")))
        self.assertFalse(queue.add(Track("a-full", Path("x"), "X", source="recommendation")))
        queue.remove(1)
        self.assertTrue(queue.add(Track("new-manual", Path("x"), "X", source="manual")))
        self.assertFalse(queue.add(Track("still-auto-full", Path("x"), "X")))

    def test_promotion_preserves_ids_and_recommendation_metadata(self):
        queue = MusicQueue()
        rec = Track("r", Path("r"), "R", 42, "hybrid", 99, source="recommendation")
        manual = Track("m", Path("m"), "M", source="manual")
        queue.add(rec)
        queue.add(manual)
        promoted = queue.promote("r")
        self.assertEqual(promoted.source, "manual")
        self.assertEqual((promoted.database_id, promoted.algorithm, promoted.recommendation_list_id),
                         (42, "hybrid", 99))
        self.assertEqual(queue.snapshot(), (manual, promoted))
        self.assertFalse(queue.add(rec))
        self.assertIsNone(queue.promote("r"))
        self.assertIsNone(queue.promote("missing"))

    def test_full_manual_queue_cannot_lose_automatic_entry_on_promotion(self):
        queue = MusicQueue()
        for i in range(25):
            queue.add(Track(str(i), Path(str(i)), str(i), source="manual"))
        auto = Track("auto", Path("auto"), "Auto")
        queue.add(auto)
        before = queue.snapshot()
        self.assertIsNone(queue.promote("auto"))
        self.assertEqual(queue.snapshot(), before)

    def test_manual_occurrences_repeat_in_fifo_and_remove_only_selected_position(self):
        queue = MusicQueue()
        first = Track("a", Path("a"), "A", source="manual")
        between = Track("b", Path("b"), "B", source="manual")
        repeated = Track("a", Path("a"), "A again", source="manual")
        for track in (first, between, repeated):
            self.assertTrue(queue.add(track))
        snapshot = queue.snapshot()
        self.assertEqual(queue.ids(), {"a", "b"})
        self.assertEqual(queue.manual_count, 3)
        self.assertIs(queue.remove(3), repeated)
        self.assertEqual(queue.snapshot(), (first, between))
        self.assertEqual(snapshot, (first, between, repeated))
        self.assertIs(queue.pop(), first)
        self.assertIs(queue.pop(), between)

    def test_first_manual_add_promotes_automatic_and_later_adds_repeat(self):
        queue = MusicQueue()
        rec = Track("a", Path("a"), "A", 42, "hybrid", 99, source="recommendation")
        manual = Track("a", Path("a"), "A", source="manual")
        other = Track("b", Path("b"), "B", source="manual")
        queue.add(rec)
        queue.add(other)
        self.assertTrue(queue.add(manual))
        promoted = queue.snapshot()[1]
        self.assertEqual((promoted.database_id, promoted.algorithm, promoted.recommendation_list_id),
                         (42, "hybrid", 99))
        self.assertTrue(queue.add(manual))
        self.assertEqual(queue.snapshot(), (other, promoted, manual))
        self.assertEqual(queue.automatic_count, 0)
        self.assertEqual(queue.manual_count, 3)
        self.assertFalse(queue.add(rec))

    def test_manual_repeat_limit_counts_occurrences_and_automatic_exclusion_is_membership(self):
        queue = MusicQueue()
        manual = Track("a", Path("a"), "A", source="manual")
        automatic = Track("a", Path("a"), "A")
        for _ in range(25):
            self.assertTrue(queue.add(manual))
        self.assertEqual(len(queue), 25)
        self.assertEqual(queue.ids(), {"a"})
        self.assertFalse(queue.add(manual))
        self.assertFalse(queue.add(automatic))
        for remaining in range(24, 0, -1):
            queue.remove(1)
            self.assertEqual(queue.manual_count, remaining)
            self.assertFalse(queue.add(automatic))
        queue.remove(1)
        self.assertTrue(queue.add(automatic))

import unittest

from recommender.training import TrainingSnapshot
from tests.test_popularity import catalogue, rating


class TrainingTests(unittest.TestCase):
    def test_shared_eligibility_and_snapshot(self):
        tracks = catalogue(10, 20, 30, 40)
        tracks[-1]["is_available"] = False
        rows = [rating(9, 10, 2), rating(9, 20, 5, 2)]
        snapshot = TrainingSnapshot(tracks, rows)
        rows[0]["score"] = 5
        tracks[-1]["is_available"] = True
        external = {30}
        self.assertEqual(snapshot.eligible(9, 5, external), set())
        self.assertEqual(external, {30})
        self.assertEqual(snapshot.eligible(99, 5, None), {10, 20, 30})
        self.assertEqual(snapshot.ratings[9][10], 2)

import unittest

from recommender.prepare_lastfm import prepare


class LastFmTests(unittest.TestCase):
    def test_profile_tags_are_independent_and_play_thresholds_are_fixed(self):
        listens = [(7, 42, 100), (7, 43, 99), (7, 44, 500)]
        tags = [(7, 42, 1), (8, 42, 2), (9, 42, 3), (10, 42, 3)]
        rows = list(prepare(listens, tags, {1: "private", 2: "pop", 3: "jazz"}, {7}))
        self.assertEqual(rows, [
            (1, 42, 4, "jazz|pop", "", ""),
            (1, 43, 3, "", "", ""),
            (1, 44, 5, "", "", ""),
        ])

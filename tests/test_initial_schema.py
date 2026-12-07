"""Validate the bundled initial SQL asset without implementing a runtime backend."""

import sqlite3
import unittest
from pathlib import Path


class InitialSchemaTests(unittest.TestCase):
    def test_original_schema_parses_and_enables_foreign_keys(self):
        source = Path(__file__).resolve().parents[1] / "database" / "initial_structure.sql"
        with sqlite3.connect(":memory:") as connection:
            connection.executescript(source.read_text())
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
            self.assertTrue({"users", "tracks", "ratings", "listening_sessions", "recommendation_lists",
                             "recommendation_items", "v_experiment_export"} <= names)

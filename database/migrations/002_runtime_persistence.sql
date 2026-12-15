-- Migration 002: runtime persistence for the running bot.
-- Applied by bot/database.py inside one transaction, after initial_structure.sql (version 1).
--
--  * tracks: availability flag, so catalogue entries missing from disk keep their history.
--  * recommendation_lists: real model identifiers (popularity, content_based, collaborative,
--    hybrid, random) instead of the placeholder baseline/tfidf constraint, plus the
--    requested algorithm and fallback reason.
--  * playback_events: idempotent outcome history (finished, skipped, stopped, error).
--  * user_onboarding: onboarding state per internal user.
--  * repository_state: persistent revision counter used by the recommendation provider.
--
-- SQLite cannot alter CHECK constraints, so recommendation_lists/items are rebuilt with
-- rename-and-copy; existing rows are preserved. The dependent view is dropped first.

DROP VIEW IF EXISTS v_experiment_export;

ALTER TABLE tracks ADD COLUMN is_available INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0, 1));

ALTER TABLE recommendation_items RENAME TO recommendation_items_v1;
ALTER TABLE recommendation_lists RENAME TO recommendation_lists_v1;
DROP INDEX IF EXISTS idx_reclists_user;

CREATE TABLE recommendation_lists (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    algorithm           TEXT    NOT NULL CHECK (length(algorithm) > 0),   -- algorithm actually used
    requested_algorithm TEXT,                                             -- what the user asked for
    fallback_reason     TEXT,
    experiment_id       TEXT,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_reclists_user ON recommendation_lists(user_id);

CREATE TABLE recommendation_items (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    list_id  INTEGER NOT NULL REFERENCES recommendation_lists(id) ON DELETE CASCADE,
    track_id INTEGER NOT NULL REFERENCES tracks(id)               ON DELETE CASCADE,
    rank     INTEGER NOT NULL CHECK (rank >= 1),
    UNIQUE (list_id, rank),
    UNIQUE (list_id, track_id)
);

INSERT INTO recommendation_lists (id, user_id, algorithm, requested_algorithm, experiment_id, created_at)
    SELECT id, user_id, algorithm, algorithm, experiment_id, created_at FROM recommendation_lists_v1;
INSERT INTO recommendation_items (id, list_id, track_id, rank)
    SELECT id, list_id, track_id, rank FROM recommendation_items_v1;

DROP TABLE recommendation_items_v1;
DROP TABLE recommendation_lists_v1;

CREATE VIEW v_experiment_export AS
SELECT u.pseudonym_id,
       u.participant_group,
       l.algorithm,
       l.requested_algorithm,
       l.experiment_id,
       l.id          AS list_id,
       i.track_id,
       i.rank        AS position,
       r.score       AS rating,
       l.created_at  AS event_timestamp
FROM recommendation_items i
JOIN recommendation_lists l ON l.id = i.list_id
JOIN users u                ON u.id = l.user_id
LEFT JOIN ratings r         ON r.user_id = l.user_id AND r.track_id = i.track_id;

CREATE TABLE playback_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id         TEXT    NOT NULL UNIQUE,                 -- makes delivery idempotent
    user_id          INTEGER NOT NULL REFERENCES users(id)  ON DELETE CASCADE,
    track_id         INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    list_id          INTEGER REFERENCES recommendation_lists(id) ON DELETE SET NULL,
    status           TEXT    NOT NULL CHECK (status IN ('finished', 'skipped', 'stopped', 'error')),
    listened_seconds REAL    NOT NULL DEFAULT 0 CHECK (listened_seconds >= 0),
    created_at       TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_events_user_track ON playback_events(user_id, track_id);

CREATE TABLE user_onboarding (
    user_id      INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    status       TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed')),
    genres       TEXT,                                        -- space-separated stated preferences
    completed_at TEXT
);

CREATE TABLE repository_state (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    revision INTEGER NOT NULL DEFAULT 0
);
INSERT INTO repository_state (id, revision) VALUES (1, 0);

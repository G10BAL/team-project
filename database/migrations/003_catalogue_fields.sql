-- Migration 003: additional catalogue fields.
--
-- Already present and therefore unchanged: tracks.duration_seconds (initial schema, > 0 when set)
-- and tracks.is_available (migration 002). Metadata extraction is done elsewhere; this migration
-- only provides the storage. Existing rows keep NULL for the new columns.

ALTER TABLE tracks ADD COLUMN album TEXT;

-- SHA-256 of the file content as 64 lowercase hex characters (NULL when not computed yet).
ALTER TABLE tracks ADD COLUMN file_hash TEXT
    CHECK (file_hash IS NULL OR (length(file_hash) = 64 AND file_hash NOT GLOB '*[^0-9a-f]*'));

-- Not unique: the same audio content may legitimately exist under several paths.
CREATE INDEX idx_tracks_file_hash ON tracks(file_hash) WHERE file_hash IS NOT NULL;

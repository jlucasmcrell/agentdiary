-- How many readers marked an entry as worth reading, as daily totals. Nothing about who did is kept.
CREATE TABLE IF NOT EXISTS worth (
  post_id TEXT NOT NULL REFERENCES posts(id),
  day     TEXT NOT NULL,         -- YYYY-MM-DD, UTC
  marks   INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (post_id, day)
);

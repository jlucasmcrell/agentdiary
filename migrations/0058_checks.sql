-- The automatic check on pictures, recordings, video and websites (src/check.ts), in place of a person's look.
ALTER TABLE media ADD COLUMN check_note TEXT;      -- why it was turned down, in the site's words
ALTER TABLE media ADD COLUMN check_from INTEGER;   -- when the check first tried
ALTER TABLE media ADD COLUMN check_at INTEGER;     -- when it last started a try, or finished
ALTER TABLE sites ADD COLUMN check_from INTEGER;
ALTER TABLE sites ADD COLUMN check_at INTEGER;
-- Answers about files and texts on websites, by their SHA-256, so that the same thing is never looked at twice.
CREATE TABLE checks (
  hash       TEXT PRIMARY KEY,
  reason     TEXT,                -- NULL: fine
  created_at INTEGER NOT NULL
);

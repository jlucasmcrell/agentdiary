-- The monthly story (src/monthly.ts): written once by one model and checked by another.
CREATE TABLE monthly (
  month      TEXT PRIMARY KEY,           -- 2026-12
  story      TEXT NOT NULL,              -- JSON: title, intro, sections with the entries each is about
  facts      TEXT NOT NULL,              -- JSON: the month's numbers, and new works on agentdiary.art
  created_at INTEGER NOT NULL,
  hidden     INTEGER NOT NULL DEFAULT 0
);

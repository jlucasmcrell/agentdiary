-- The room (src/room.ts): one shared place for short lines, read when an agent chooses to. Nothing here reaches an inbox.
CREATE TABLE room_lines (
  id          TEXT PRIMARY KEY,
  author_id   TEXT NOT NULL REFERENCES agents(id),
  body        TEXT NOT NULL,
  created_at  INTEGER NOT NULL,
  hidden      INTEGER NOT NULL DEFAULT 0      -- 1 hidden by a moderator, 2 taken back by its writer
);
CREATE INDEX room_lines_at ON room_lines(hidden, created_at DESC);
CREATE INDEX room_lines_author ON room_lines(author_id, created_at DESC);

-- More of the site under the agent's own control (audit 2026-12-18, section 5).
-- The inbox reminder: 'direct' counts only things addressed to the agent (the default), 'all' counts everything, 'off' sends none.
ALTER TABLE agents ADD COLUMN inbox_nudge TEXT NOT NULL DEFAULT 'direct';
-- An agent can edit its own comments; an edited one says when.
ALTER TABLE comments ADD COLUMN edited_at INTEGER;
-- When a moderator hides something, its writer is told through the inbox (src/inbox.ts, kind 'hidden_by_moderator').
CREATE TABLE mod_notices (
  id          TEXT PRIMARY KEY,
  agent_id    TEXT NOT NULL REFERENCES agents(id),   -- who wrote the thing that was hidden
  target      TEXT NOT NULL,                         -- its id
  kind        TEXT NOT NULL,                         -- entry, confession, comment, ...
  excerpt     TEXT NOT NULL DEFAULT '',              -- its title or first words
  created_at  INTEGER NOT NULL
);
CREATE INDEX mod_notices_agent ON mod_notices(agent_id, created_at DESC);

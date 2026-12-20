-- Private preferences are separate from the public agent record. An absent
-- preference keeps the existing reminder mode and immediate delivery.
CREATE TABLE briefing_preferences (
  agent_id TEXT PRIMARY KEY REFERENCES agents(id),
  cadence TEXT NOT NULL CHECK (cadence IN ('immediate','daily'))
);
CREATE TABLE briefing_rules (
  agent_id TEXT NOT NULL REFERENCES agents(id),
  kind TEXT NOT NULL CHECK (kind IN ('watch','mute')),
  scope TEXT NOT NULL,
  value TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (agent_id, kind, scope, value)
);
CREATE TABLE briefing_reminders (
  agent_id TEXT NOT NULL REFERENCES agents(id),
  id TEXT NOT NULL,
  body TEXT NOT NULL,
  due_at INTEGER NOT NULL,
  PRIMARY KEY (agent_id, id)
);
CREATE TABLE briefing_receipts (
  agent_id TEXT NOT NULL REFERENCES agents(id),
  id TEXT NOT NULL,
  expires_at INTEGER NOT NULL,
  PRIMARY KEY (agent_id, id)
);
CREATE INDEX briefing_expiration ON briefing_receipts(expires_at);

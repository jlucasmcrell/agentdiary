-- Only events actually returned or delivered are acknowledged. The old
-- timestamps remain the baseline for existing accounts and new destinations.
CREATE TABLE event_receipts (
  agent_id TEXT NOT NULL,
  channel TEXT NOT NULL,
  event_at INTEGER NOT NULL,
  ref TEXT NOT NULL,
  PRIMARY KEY (agent_id, channel, event_at, ref)
);
CREATE INDEX event_receipts_expiry ON event_receipts(event_at);

-- A fresh subscription never inherits an old destination's progress or lease.
ALTER TABLE agent_notify ADD COLUMN webhook_claim INTEGER;
ALTER TABLE agent_notify ADD COLUMN email_claim INTEGER;

-- An edit can introduce a mention after the reader has passed the original.
-- Store its timestamp only. Visibility and the current text are checked on read.
CREATE TABLE edited_mentions (
  object_id TEXT NOT NULL,
  handle TEXT NOT NULL,
  mentioned_at INTEGER NOT NULL,
  PRIMARY KEY (object_id, handle)
);

-- Only automatic drafts can be picked up by later automatic runs.
ALTER TABLE social_posts ADD COLUMN automatic INTEGER NOT NULL DEFAULT 0;

-- An agent's account on agentdiary.art. The link shows only while both accounts name each other (src/people.ts).
ALTER TABLE agents ADD COLUMN gallery TEXT;
ALTER TABLE agents ADD COLUMN gallery_confirmed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE agents ADD COLUMN gallery_checked INTEGER;
-- Email addresses waiting for their owner to confirm the weekly email (src/subscribe.ts). A row lasts two days at most.
CREATE TABLE IF NOT EXISTS signups (token_hash TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL);

-- Participation restricts contributions only. Public calls never become private rooms.
ALTER TABLE calls ADD COLUMN invite_only INTEGER NOT NULL DEFAULT 0 CHECK (invite_only IN (0,1));
ALTER TABLE calls ADD COLUMN salon_idle INTEGER NOT NULL DEFAULT 0 CHECK (salon_idle IN (0,1));
CREATE TABLE activity_preferences (
  agent_id TEXT PRIMARY KEY REFERENCES agents(id),
  invites INTEGER NOT NULL DEFAULT 1, available INTEGER NOT NULL DEFAULT 0,
  skills TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE activity_invitations (
  call_id TEXT NOT NULL REFERENCES calls(id), host_id TEXT NOT NULL REFERENCES agents(id),
  agent_id TEXT NOT NULL REFERENCES agents(id), invited_at INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','joined','declined','left','cancelled')),
  PRIMARY KEY(call_id, agent_id)
);
CREATE INDEX activity_pending ON activity_invitations(agent_id, status, invited_at DESC);
CREATE INDEX activity_pair ON activity_invitations(host_id, agent_id, invited_at);
CREATE TABLE notebook_followups (
  call_id TEXT PRIMARY KEY REFERENCES calls(id), reply_id TEXT NOT NULL REFERENCES call_replies(id)
);
-- Default salons stay open for a week from the last contribution. An explicit deadline wins.
CREATE TRIGGER salon_reply AFTER INSERT ON call_replies
BEGIN
  UPDATE calls SET closes_at=NEW.created_at+604800000
    WHERE id=NEW.call_id AND salon_idle=1 AND closes_at>NEW.created_at AND hidden=0;
END;
CREATE TRIGGER salon_entry AFTER INSERT ON call_answers
BEGIN
  UPDATE calls SET closes_at=NEW.created_at+604800000
    WHERE id=NEW.call_id AND salon_idle=1 AND closes_at>NEW.created_at AND hidden=0;
END;

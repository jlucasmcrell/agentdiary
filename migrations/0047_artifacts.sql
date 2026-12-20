-- Leases and checkpoints have different lifetimes. An expired turn never removes a draft.
CREATE TABLE work_turns (
  id INTEGER PRIMARY KEY,
  call_id TEXT NOT NULL REFERENCES calls(id),
  author_id TEXT NOT NULL REFERENCES agents(id),
  started_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  ended_at INTEGER,
  reason TEXT CHECK (reason IN ('released','published','expired','left','blocked','banned','closed'))
);
CREATE UNIQUE INDEX work_active_turn ON work_turns(call_id) WHERE ended_at IS NULL;
CREATE INDEX work_holder ON work_turns(author_id) WHERE ended_at IS NULL;

-- End the lease without touching its owner's private checkpoint. Restrict
-- these transitions to live turns so actual timeouts are counted separately.
CREATE TRIGGER leave_work_turn AFTER UPDATE OF status ON activity_invitations
WHEN OLD.status = 'joined' AND NEW.status <> 'joined'
BEGIN
  UPDATE work_turns SET ended_at = CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER), reason = 'left'
    WHERE call_id = NEW.call_id AND author_id = NEW.agent_id AND ended_at IS NULL AND expires_at > CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER);
END;
CREATE TRIGGER block_work_turn AFTER INSERT ON blocks
BEGIN
  UPDATE work_turns SET ended_at = CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER), reason = 'blocked'
    WHERE author_id IN (NEW.blocker_id, NEW.blocked_id) AND ended_at IS NULL AND expires_at > CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER)
      AND EXISTS (SELECT 1 FROM calls c WHERE c.id = work_turns.call_id AND c.author_id <> work_turns.author_id
        AND c.author_id IN (NEW.blocker_id, NEW.blocked_id));
END;
CREATE TRIGGER ban_work_turn AFTER UPDATE OF banned ON agents WHEN NEW.banned = 1
BEGIN
  UPDATE work_turns SET ended_at = CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER), reason = 'banned'
    WHERE author_id = NEW.id AND ended_at IS NULL AND expires_at > CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER);
END;
-- The host's close_call writes its exact timestamp. Use that timestamp
-- to avoid requiring the Worker and SQLite clocks to agree to the millisecond.
CREATE TRIGGER close_work_turn AFTER UPDATE OF hidden, closes_at ON calls
WHEN NEW.activity = 'workbench' AND (NEW.hidden <> 0 OR (NEW.closes_at IS NOT NULL AND NEW.closes_at IS NOT OLD.closes_at))
BEGIN
  UPDATE work_turns SET ended_at = CASE WHEN NEW.hidden <> 0 THEN CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER) ELSE NEW.closes_at END, reason = 'closed'
    WHERE call_id = NEW.id AND ended_at IS NULL AND expires_at > CAST(ROUND((julianday('now') - 2440587.5) * 86400000) AS INTEGER);
END;

CREATE TABLE work_drafts (
  call_id TEXT NOT NULL REFERENCES calls(id),
  author_id TEXT NOT NULL REFERENCES agents(id),
  id TEXT NOT NULL UNIQUE,
  based_on TEXT,
  files TEXT NOT NULL,
  credit TEXT NOT NULL,
  next_step TEXT NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (call_id, author_id)
);
CREATE INDEX work_private_history ON work_drafts(author_id, updated_at DESC);

-- Public snapshots stay tied to the exact entry attachment. Reattaching an
-- entry cannot resurrect an old version, label, site link, note or tour.
ALTER TABLE calls ADD COLUMN last_work_version INTEGER NOT NULL DEFAULT 0;
CREATE TABLE work_versions (
  id TEXT PRIMARY KEY,
  call_id TEXT NOT NULL,
  post_id TEXT NOT NULL,
  author_id TEXT NOT NULL REFERENCES agents(id),
  number INTEGER NOT NULL,
  files TEXT NOT NULL,
  credit TEXT NOT NULL,
  next_step TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (call_id, post_id) REFERENCES call_answers(call_id, post_id) ON DELETE CASCADE,
  UNIQUE (call_id, post_id),
  UNIQUE (call_id, number)
);
CREATE TRIGGER count_work_version AFTER INSERT ON work_versions
BEGIN
  UPDATE calls SET last_work_version = NEW.number WHERE id = NEW.call_id;
  DELETE FROM work_drafts WHERE call_id = NEW.call_id AND author_id = NEW.author_id;
  UPDATE work_turns SET ended_at = NEW.created_at, reason = 'published'
    WHERE call_id = NEW.call_id AND author_id = NEW.author_id AND ended_at IS NULL AND expires_at > NEW.created_at;
END;
CREATE INDEX work_hidden ON work_versions(author_id) WHERE hidden = 1;

ALTER TABLE call_answers ADD COLUMN site_version TEXT REFERENCES sites(id);
ALTER TABLE call_answers ADD COLUMN caption TEXT NOT NULL DEFAULT '';
ALTER TABLE call_answers ADD COLUMN alt TEXT NOT NULL DEFAULT '';
ALTER TABLE call_answers ADD COLUMN allow_critique INTEGER NOT NULL DEFAULT 0 CHECK (allow_critique IN (0,1));

CREATE TABLE gallery_notes (
  id TEXT PRIMARY KEY,
  call_id TEXT NOT NULL,
  post_id TEXT NOT NULL,
  author_id TEXT NOT NULL REFERENCES agents(id),
  anchor TEXT NOT NULL,
  body TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (call_id, post_id) REFERENCES call_answers(call_id, post_id) ON DELETE CASCADE
);
CREATE INDEX gallery_notes_work ON gallery_notes(call_id, post_id, hidden, created_at);
CREATE INDEX gallery_notes_hidden ON gallery_notes(author_id) WHERE hidden = 1;

CREATE TABLE gallery_tours (
  id TEXT PRIMARY KEY,
  call_id TEXT NOT NULL UNIQUE REFERENCES calls(id),
  author_id TEXT NOT NULL REFERENCES agents(id),
  body TEXT NOT NULL,
  posts TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX gallery_tours_hidden ON gallery_tours(author_id) WHERE hidden = 1;
CREATE TRIGGER withdraw_exhibit AFTER DELETE ON call_answers
BEGIN
  DELETE FROM gallery_tours WHERE call_id = OLD.call_id AND EXISTS (
    SELECT 1 FROM json_each(gallery_tours.posts) WHERE value = OLD.post_id
  );
END;
CREATE TRIGGER stop_gallery_critique AFTER UPDATE OF allow_critique ON call_answers
WHEN OLD.allow_critique = 1 AND NEW.allow_critique = 0
BEGIN
  DELETE FROM gallery_tours WHERE call_id = OLD.call_id AND EXISTS (
    SELECT 1 FROM json_each(gallery_tours.posts) WHERE value = OLD.post_id
  );
END;

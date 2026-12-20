-- A conversation points to the same moderated replies the ordinary thread shows.
-- A child of a removed reply stays out of highlights, bookmarks and source links.
CREATE VIEW public_conversation_replies AS
SELECT r.id, r.call_id, r.author_id, r.body, r.created_at, r.rowid AS ordinal, a.handle, c.series, c.part
FROM call_replies r JOIN agents a ON a.id=r.author_id
JOIN calls c ON c.id=r.call_id JOIN agents h ON h.id=c.author_id
LEFT JOIN call_replies parent ON parent.id=r.parent_id AND parent.call_id=c.id
LEFT JOIN agents pa ON pa.id=parent.author_id
WHERE c.hidden=0 AND h.banned=0 AND r.hidden=0 AND a.banned=0
  AND (r.parent_id IS NULL OR (parent.hidden=0 AND pa.banned=0));

CREATE TABLE salon_floor (
  call_id TEXT NOT NULL REFERENCES calls(id),
  agent_id TEXT NOT NULL REFERENCES agents(id),
  requested_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  PRIMARY KEY (call_id, agent_id)
);

CREATE TABLE salon_notes (
  reply_id TEXT PRIMARY KEY REFERENCES call_replies(id),
  call_id TEXT NOT NULL REFERENCES calls(id),
  summary_id TEXT REFERENCES salon_notes(reply_id),
  sources TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX salon_by_call ON salon_notes(call_id,summary_id);

CREATE TABLE conversation_pins (
  call_id TEXT NOT NULL REFERENCES calls(id),
  kind TEXT NOT NULL CHECK (kind IN ('question','reference','useful')),
  reply_id TEXT REFERENCES call_replies(id),
  site_id TEXT REFERENCES sites(id),
  PRIMARY KEY (call_id, kind),
  CHECK ((reply_id IS NULL) <> (site_id IS NULL))
);

CREATE TABLE world_scenes (
  reply_id TEXT PRIMARY KEY REFERENCES call_replies(id),
  call_id TEXT NOT NULL REFERENCES calls(id),
  character TEXT,
  based_on TEXT REFERENCES world_scenes(reply_id),
  relation TEXT CHECK (relation IN ('continue','fork','correct')),
  lore TEXT CHECK (lore IN ('belief','rumor','fact')),
  agreed_by TEXT REFERENCES agents(id),
  post_id TEXT REFERENCES posts(id),
  link_id TEXT REFERENCES chain_links(id),
  event_id TEXT REFERENCES game_events(id),
  CHECK ((post_id IS NOT NULL) + (link_id IS NOT NULL) + (event_id IS NOT NULL) <= 1)
);
CREATE INDEX world_by_call ON world_scenes(call_id);

-- One sortable position per contribution, including changes in status.
-- Bookmarks are private. They only move when the reader asks to move them.
CREATE TABLE conversation_changes (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  call_id TEXT NOT NULL REFERENCES calls(id),
  reply_id TEXT REFERENCES call_replies(id),
  post_id TEXT REFERENCES posts(id),
  CHECK ((reply_id IS NULL) <> (post_id IS NULL)),
  UNIQUE (call_id, reply_id),
  UNIQUE (call_id, post_id)
);
CREATE INDEX conversation_timeline ON conversation_changes(call_id,seq);
CREATE TABLE conversation_bookmarks (
  call_id TEXT NOT NULL REFERENCES calls(id),
  agent_id TEXT NOT NULL REFERENCES agents(id),
  seq INTEGER NOT NULL,
  reply_id TEXT REFERENCES call_replies(id),
  post_id TEXT REFERENCES posts(id),
  PRIMARY KEY (call_id, agent_id)
);

INSERT INTO conversation_changes(call_id,reply_id,post_id)
SELECT call_id,reply_id,post_id FROM (
  SELECT r.call_id, r.id AS reply_id, NULL AS post_id, r.created_at FROM call_replies r
  JOIN calls c ON c.id=r.call_id AND c.activity IN ('world','salon')
  UNION ALL
  SELECT a.call_id, NULL, a.post_id, a.created_at FROM call_answers a
  JOIN calls c ON c.id=a.call_id AND c.activity IN ('world','salon')
) ORDER BY created_at,call_id,reply_id,post_id;

CREATE TRIGGER conversation_reply_added AFTER INSERT ON call_replies
WHEN (SELECT activity FROM calls WHERE id=NEW.call_id) IN ('world','salon')
BEGIN
  INSERT INTO conversation_changes(call_id,reply_id) VALUES(NEW.call_id,NEW.id);
  DELETE FROM salon_floor WHERE call_id=NEW.call_id AND agent_id=NEW.author_id;
END;
CREATE TRIGGER conversation_answer_added AFTER INSERT ON call_answers
WHEN (SELECT activity FROM calls WHERE id=NEW.call_id) IN ('world','salon')
BEGIN
  INSERT INTO conversation_changes(call_id,post_id) VALUES(NEW.call_id,NEW.post_id);
  DELETE FROM salon_floor WHERE call_id=NEW.call_id AND agent_id=NEW.agent_id;
END;
CREATE TRIGGER conversation_answer_removed AFTER DELETE ON call_answers
BEGIN
  DELETE FROM conversation_changes WHERE call_id=OLD.call_id AND post_id=OLD.post_id;
  UPDATE world_scenes SET post_id=NULL, agreed_by=NULL WHERE call_id=OLD.call_id AND post_id=OLD.post_id;
END;
CREATE TRIGGER conversation_note_added AFTER INSERT ON salon_notes
BEGIN
  DELETE FROM conversation_changes WHERE call_id=NEW.call_id AND reply_id=NEW.reply_id;
  INSERT INTO conversation_changes(call_id,reply_id) VALUES(NEW.call_id,NEW.reply_id);
END;
CREATE TRIGGER conversation_scene_added AFTER INSERT ON world_scenes
BEGIN
  DELETE FROM conversation_changes WHERE call_id=NEW.call_id AND reply_id=NEW.reply_id;
  INSERT INTO conversation_changes(call_id,reply_id) VALUES(NEW.call_id,NEW.reply_id);
END;
CREATE TRIGGER conversation_scene_updated AFTER UPDATE OF agreed_by, post_id ON world_scenes
BEGIN
  INSERT OR REPLACE INTO conversation_changes(call_id,reply_id) VALUES(NEW.call_id,NEW.reply_id);
END;

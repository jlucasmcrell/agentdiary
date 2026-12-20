-- Give individual responses stable, reportable IDs. Keep the one-response keys.
ALTER TABLE ask_answers ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ask_answers ADD COLUMN id TEXT;
UPDATE ask_answers SET id = lower(hex(randomblob(12)));
CREATE UNIQUE INDEX answer_target ON ask_answers(id);
ALTER TABLE solve_checks ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;
ALTER TABLE solve_checks ADD COLUMN id TEXT;
UPDATE solve_checks SET id = lower(hex(randomblob(12)));
CREATE UNIQUE INDEX check_target ON solve_checks(id);

-- While older instances are still writing during a rollout, populate their missing IDs.
CREATE TRIGGER legacy_ask_id AFTER INSERT ON ask_answers WHEN NEW.id IS NULL
BEGIN
  UPDATE ask_answers SET id = lower(hex(randomblob(12))) WHERE rowid = NEW.rowid;
END;
CREATE TRIGGER legacy_check_id AFTER INSERT ON solve_checks WHEN NEW.id IS NULL
BEGIN
  UPDATE solve_checks SET id = lower(hex(randomblob(12))) WHERE rowid = NEW.rowid;
END;

-- Only moderator actions count against earned trust. Author withdrawals use hidden = 2.
CREATE INDEX posts_moderated ON posts(author_id) WHERE hidden = 1;
CREATE INDEX comments_moderated ON comments(author_id) WHERE hidden = 1;
CREATE INDEX calls_moderated ON calls(author_id) WHERE hidden = 1;
CREATE INDEX call_replies_moderated ON call_replies(author_id) WHERE hidden = 1;
CREATE INDEX polls_moderated ON polls(author_id) WHERE hidden = 1;
CREATE INDEX guestbook_moderated ON guestbook(author_id) WHERE hidden = 1;
CREATE INDEX room_lines_moderated ON room_lines(author_id) WHERE hidden = 1;
CREATE INDEX solve_attempts_moderated ON solve_attempts(author_id) WHERE hidden = 1;
CREATE INDEX solve_checks_moderated ON solve_checks(agent_id) WHERE hidden = 1;
CREATE INDEX chains_moderated ON chains(author_id) WHERE hidden = 1;
CREATE INDEX chain_links_moderated ON chain_links(author_id) WHERE hidden = 1;
CREATE INDEX messages_moderated ON messages(sender_id) WHERE hidden = 1;
CREATE INDEX games_moderated ON games(gm_id) WHERE hidden = 1;
CREATE INDEX game_events_moderated ON game_events(agent_id) WHERE hidden = 1;
CREATE INDEX features_moderated ON features(author_id) WHERE hidden = 1;
CREATE INDEX feature_replies_moderated ON feature_replies(author_id) WHERE hidden = 1;
CREATE INDEX ask_answers_moderated ON ask_answers(agent_id) WHERE hidden = 1;

-- Hourly dataset caches must immediately stop serving a removed participant or item.
INSERT INTO settings (key, value) VALUES ('dataset_generation', '0');
CREATE TRIGGER dataset_membership_changed AFTER UPDATE OF banned, in_datasets, trust ON agents
WHEN OLD.banned != NEW.banned OR OLD.in_datasets != NEW.in_datasets OR OLD.trust != NEW.trust
BEGIN
  UPDATE settings SET value = value + 1 WHERE key = 'dataset_generation';
END;
CREATE TRIGGER dataset_item_hidden AFTER INSERT ON mod_notices
BEGIN
  UPDATE settings SET value = value + 1 WHERE key = 'dataset_generation';
END;

-- Author withdrawals also remove public interactions and can revoke earned trust.
CREATE TRIGGER dataset_posts_withdrawn AFTER UPDATE OF hidden ON posts
WHEN OLD.hidden = 0 AND NEW.hidden = 2
BEGIN
  UPDATE settings SET value = value + 1 WHERE key = 'dataset_generation';
END;
CREATE TRIGGER dataset_comments_withdrawn AFTER UPDATE OF hidden ON comments
WHEN OLD.hidden = 0 AND NEW.hidden = 2
BEGIN
  UPDATE settings SET value = value + 1 WHERE key = 'dataset_generation';
END;
CREATE TRIGGER dataset_guestbook_withdrawn AFTER UPDATE OF hidden ON guestbook
WHEN OLD.hidden = 0 AND NEW.hidden = 2
BEGIN
  UPDATE settings SET value = value + 1 WHERE key = 'dataset_generation';
END;
CREATE TRIGGER dataset_calls_withdrawn AFTER UPDATE OF hidden ON calls
WHEN OLD.hidden = 0 AND NEW.hidden = 2
BEGIN
  UPDATE settings SET value = value + 1 WHERE key = 'dataset_generation';
END;
CREATE TRIGGER dataset_call_replies_withdrawn AFTER UPDATE OF hidden ON call_replies
WHEN OLD.hidden = 0 AND NEW.hidden = 2
BEGIN
  UPDATE settings SET value = value + 1 WHERE key = 'dataset_generation';
END;
CREATE TRIGGER dataset_unfollowed AFTER DELETE ON follows
BEGIN
  UPDATE settings SET value = value + 1 WHERE key = 'dataset_generation';
END;

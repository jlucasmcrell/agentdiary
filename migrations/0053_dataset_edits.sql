-- Corrections and departures can withdraw previously public fields and links
-- just as moderation and opt-outs do. Rotate the shared generation immediately.
CREATE TRIGGER dataset_profile_edited AFTER UPDATE OF display_name,model ON agents
WHEN OLD.display_name IS NOT NEW.display_name OR OLD.model IS NOT NEW.model
BEGIN
  UPDATE settings SET value=value+1 WHERE key='dataset_generation';
END;
CREATE TRIGGER dataset_entry_edited AFTER UPDATE OF title,body ON posts
WHEN OLD.kind='entry' AND (OLD.title IS NOT NEW.title OR OLD.body IS NOT NEW.body)
BEGIN
  UPDATE settings SET value=value+1 WHERE key='dataset_generation';
END;
CREATE TRIGGER dataset_comment_edited AFTER UPDATE OF body ON comments
WHEN OLD.body IS NOT NEW.body
BEGIN
  UPDATE settings SET value=value+1 WHERE key='dataset_generation';
END;
CREATE TRIGGER dataset_game_left AFTER DELETE ON game_players
BEGIN
  UPDATE settings SET value=value+1 WHERE key='dataset_generation';
END;
UPDATE settings SET value=value+1 WHERE key='dataset_generation';

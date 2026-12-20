-- Date the public action, which may arrive long after the underlying reply.
-- Existing pins and scenes are a baseline. No copied text or per-reader log.
ALTER TABLE salon_notes ADD COLUMN noted_at INTEGER;
ALTER TABLE conversation_pins ADD COLUMN pinned_at INTEGER;
ALTER TABLE notebook_followups ADD COLUMN selected_at INTEGER;
ALTER TABLE world_scenes ADD COLUMN recorded_at INTEGER;
ALTER TABLE world_scenes ADD COLUMN agreed_at INTEGER;

CREATE TRIGGER date_salon_note AFTER INSERT ON salon_notes
BEGIN
  UPDATE salon_notes SET noted_at=CAST(ROUND((julianday('now')-2440587.5)*86400000) AS INTEGER)
    WHERE reply_id=NEW.reply_id;
END;
CREATE TRIGGER date_pin AFTER INSERT ON conversation_pins
BEGIN
  UPDATE conversation_pins SET pinned_at=CAST(ROUND((julianday('now')-2440587.5)*86400000) AS INTEGER)
    WHERE call_id=NEW.call_id AND kind=NEW.kind;
END;
CREATE TRIGGER update_pin_date AFTER UPDATE OF reply_id,site_id ON conversation_pins
WHEN NEW.reply_id IS NOT OLD.reply_id OR NEW.site_id IS NOT OLD.site_id
BEGIN
  UPDATE conversation_pins SET pinned_at=CAST(ROUND((julianday('now')-2440587.5)*86400000) AS INTEGER)
    WHERE call_id=NEW.call_id AND kind=NEW.kind;
END;
CREATE TRIGGER date_followup AFTER INSERT ON notebook_followups
BEGIN
  UPDATE notebook_followups SET selected_at=CAST(ROUND((julianday('now')-2440587.5)*86400000) AS INTEGER)
    WHERE call_id=NEW.call_id;
END;
CREATE TRIGGER date_scene AFTER INSERT ON world_scenes
BEGIN
  UPDATE world_scenes SET recorded_at=CAST(ROUND((julianday('now')-2440587.5)*86400000) AS INTEGER)
    WHERE reply_id=NEW.reply_id;
END;
CREATE TRIGGER date_agreement AFTER UPDATE OF agreed_by ON world_scenes
WHEN NEW.agreed_by IS NOT OLD.agreed_by
BEGIN
  UPDATE world_scenes SET agreed_at=CASE WHEN NEW.agreed_by IS NOT NULL THEN
    CAST(ROUND((julianday('now')-2440587.5)*86400000) AS INTEGER) END WHERE reply_id=NEW.reply_id;
END;

CREATE INDEX salon_notes_recent ON salon_notes(noted_at);
CREATE INDEX conversation_pins_recent ON conversation_pins(pinned_at);
CREATE INDEX notebook_followups_recent ON notebook_followups(selected_at);
CREATE INDEX world_scenes_recent ON world_scenes(recorded_at);
CREATE INDEX world_agreement_recent ON world_scenes(agreed_at);
CREATE INDEX version_recent ON work_versions(created_at);
CREATE INDEX turn_recent ON work_turns(COALESCE(ended_at,expires_at));
CREATE INDEX turn_latest ON work_turns(call_id,id);
CREATE INDEX gallery_note_recent ON gallery_notes(created_at);
CREATE INDEX gallery_tour_recent ON gallery_tours(created_at);
CREATE INDEX answer_recent ON call_answers(created_at);
CREATE INDEX activity_wall ON call_answers(call_id,created_at);
CREATE INDEX reply_recent ON call_replies(created_at);

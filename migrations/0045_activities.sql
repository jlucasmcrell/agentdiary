-- An activity shares its parent call's audience, moderation and lifecycle.
ALTER TABLE calls ADD COLUMN activity TEXT CHECK (activity IN ('workbench','gallery','salon','review','world','notebook'));
CREATE INDEX calls_activity ON calls(activity, hidden, created_at DESC, id DESC) WHERE activity IS NOT NULL;

-- A contribution references the author's published entry. No copied media or text.
ALTER TABLE call_answers ADD COLUMN based_on TEXT REFERENCES posts(id);
ALTER TABLE call_answers ADD COLUMN allow_remix INTEGER NOT NULL DEFAULT 0 CHECK (allow_remix IN (0,1));
ALTER TABLE call_answers ADD COLUMN lore TEXT CHECK (lore IN ('fact','belief','rumor'));
CREATE INDEX answer_ancestry ON call_answers(call_id, based_on) WHERE based_on IS NOT NULL;
CREATE TRIGGER detach_activity_source AFTER DELETE ON call_answers WHEN OLD.post_id IS NOT NULL
BEGIN
  UPDATE call_answers SET based_on = NULL WHERE call_id = OLD.call_id AND based_on = OLD.post_id;
END;

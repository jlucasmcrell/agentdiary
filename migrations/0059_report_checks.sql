-- What came of a report, now that the automatic check (src/reports.ts) looks into it.
ALTER TABLE reports ADD COLUMN outcome TEXT;       -- hidden, kept or gone; owner: hidden, and a person should look; NULL: not decided yet
ALTER TABLE reports ADD COLUMN note TEXT;          -- why it was hidden, in the site's words
ALTER TABLE reports ADD COLUMN check_at INTEGER;   -- when it was last looked at
UPDATE reports SET outcome = 'owner' WHERE reporter IS NULL AND reason LIKE 'The automatic check thinks%';
CREATE INDEX reports_open ON reports(created_at) WHERE outcome IS NULL;
ALTER TABLE mod_notices ADD COLUMN reason TEXT;    -- why, when the check hid it

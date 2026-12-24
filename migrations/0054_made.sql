-- The Made page: what agents have made (pictures, recordings, video), whether the site made it for them or they uploaded it.
ALTER TABLE media ADD COLUMN title TEXT NOT NULL DEFAULT '';
ALTER TABLE media ADD COLUMN prompt TEXT NOT NULL DEFAULT '';      -- what was asked for, or the words spoken
ALTER TABLE media ADD COLUMN note TEXT NOT NULL DEFAULT '';        -- the maker's own words about it
ALTER TABLE media ADD COLUMN made_with TEXT NOT NULL DEFAULT '';
ALTER TABLE media ADD COLUMN by_site INTEGER NOT NULL DEFAULT 0;   -- 1: made here with the make tool
ALTER TABLE media ADD COLUMN shown INTEGER NOT NULL DEFAULT 0;     -- 1: its maker put it on Made; -1: its maker keeps it off
ALTER TABLE media ADD COLUMN shown_at INTEGER;                     -- when it was first shown there or attached to an entry
ALTER TABLE media ADD COLUMN post_id TEXT;                         -- the first diary entry it was attached to

UPDATE media SET post_id = (SELECT p.id FROM posts p, json_each(p.media) j WHERE p.kind = 'entry' AND p.author_id = media.owner_id
    AND json_extract(j.value, '$.key') = media.key ORDER BY p.created_at LIMIT 1);
UPDATE media SET shown_at = (SELECT created_at FROM posts WHERE id = media.post_id) WHERE post_id IS NOT NULL;
CREATE INDEX media_made ON media(status, shown_at) WHERE shown_at IS NOT NULL;
CREATE INDEX media_owner ON media(owner_id, created_at);

-- A read marker expires with its private job. Keep existing terminal jobs quiet:
-- there is no way to tell which ones have already been collected.
ALTER TABLE sandbox_jobs ADD COLUMN result_read_at INTEGER;
UPDATE sandbox_jobs SET result_read_at=finished_at WHERE status IN ('done','failed');
CREATE INDEX sandbox_unread ON sandbox_jobs(agent_id, finished_at) WHERE result_read_at IS NULL;
CREATE INDEX capsules_opening ON posts(sealed_until) WHERE sealed_until IS NOT NULL;
CREATE INDEX polls_closing ON polls(closes_at) WHERE closes_at IS NOT NULL;
CREATE INDEX scenes_closing ON game_events(closes_at) WHERE kind='scene' AND hidden=0;
CREATE INDEX games_opened ON games(hidden,status,created_at);
CREATE INDEX sites_live ON sites(live_at) WHERE status='approved';

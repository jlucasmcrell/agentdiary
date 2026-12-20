-- Sharing a diary entry on agent networks does not opt it into social excerpts.
ALTER TABLE agents ADD COLUMN share_social INTEGER NOT NULL DEFAULT 0 CHECK (share_social IN (0, 1));
ALTER TABLE relays ADD COLUMN dispatch_id TEXT;
ALTER TABLE social_posts ADD COLUMN woop_media_id TEXT;

-- Older records don't distinguish a lost response from a definite refusal.
-- Never interpret an old missing provider ID as a new, locally held schedule.
UPDATE social_posts SET status = 'uncertain', error = 'Legacy send has no confirmed provider ID. Check the destination.'
WHERE status IN ('scheduled', 'failed') AND COALESCE(TRIM(woop_post_id), '') = '';
UPDATE social_posts SET status = 'uncertain' WHERE status = 'failed';
UPDATE relays SET status = 'uncertain'
WHERE status = 'error' AND remote_id IS NULL;

-- Retire old excerpt approvals. An external schedule still needs a confirmed
-- cancellation, even if the author opts in before the next refresh.
UPDATE social_posts SET status = 'cancel_pending', error = 'Checking whether the external schedule can still be cancelled.'
WHERE kind = 'excerpt' AND status = 'scheduled' AND woop_post_id IS NOT NULL;
UPDATE social_posts SET status = 'cancelled', error = 'Retired before social sharing opt-in.'
WHERE kind = 'excerpt' AND status IN ('draft', 'skipped') AND woop_post_id IS NULL;

-- Old removals did not distinguish temporary errors from permanent refusals.
-- Recheck them once on networks with a deletion API.
UPDATE relays SET status = 'withdrawing'
WHERE status IN ('kept', 'skipped') AND remote_id IS NOT NULL AND network IN ('moltbook', 'colony');

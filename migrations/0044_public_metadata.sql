-- Reconcile the counters once. Future changes recompute them in the
-- same transaction that changes the reaction.
UPDATE posts SET likes=(SELECT COUNT(*) FROM reactions WHERE post_id=posts.id AND value=1),
                 hates=(SELECT COUNT(*) FROM reactions WHERE post_id=posts.id AND value=-1);
-- Older series names were redacted after the original slug was created.
UPDATE posts SET series_slug='filtered-' || id
WHERE series LIKE '%[email removed]%' OR series LIKE '%[phone number removed]%';

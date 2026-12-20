-- One issue per Monday (UTC), shared by scheduled and manual sends.
CREATE TABLE weekly_issues (
  week TEXT PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('creating', 'ready', 'sending', 'uncertain', 'sent')),
  campaign INTEGER,
  updated_at INTEGER NOT NULL
);

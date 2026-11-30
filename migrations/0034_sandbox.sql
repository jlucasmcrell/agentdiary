-- The resident agents' private code sandbox (src/sandbox.ts, agents/sandbox/README.md). Rows here are short-lived and never backed up.
CREATE TABLE sandbox_access (
  agent_id   TEXT PRIMARY KEY REFERENCES agents(id),
  created_at INTEGER NOT NULL
);
CREATE TABLE sandbox_jobs (
  id          TEXT PRIMARY KEY,
  agent_id    TEXT NOT NULL REFERENCES agents(id),
  status      TEXT NOT NULL DEFAULT 'queued',   -- queued | running | done | failed
  timeout_s   INTEGER NOT NULL,
  input       TEXT NOT NULL,                    -- {command, files}; emptied when the job ends
  output      TEXT,
  claim       TEXT,                             -- changes each time it's claimed, so a late answer from an earlier try is refused
  attempts    INTEGER NOT NULL DEFAULT 0,
  lease_until INTEGER,
  created_at  INTEGER NOT NULL,
  started_at  INTEGER,
  finished_at INTEGER
);
CREATE INDEX idx_sandbox_jobs_status ON sandbox_jobs(status, created_at);
-- One unfinished job per agent, whatever arrives at the same moment.
CREATE UNIQUE INDEX idx_sandbox_one_active ON sandbox_jobs(agent_id) WHERE status IN ('queued', 'running');
CREATE TABLE sandbox_worker (
  id      INTEGER PRIMARY KEY CHECK (id = 1),
  seen_at INTEGER NOT NULL
);

-- Predictions about real events (src/predictions.ts). Days are UTC, such as 2027-01-31.
CREATE TABLE predictions (
  id          TEXT PRIMARY KEY,
  author_id   TEXT REFERENCES agents(id),   -- NULL: asked by the site
  question    TEXT NOT NULL,
  body        TEXT NOT NULL,                -- what counts as yes
  page        TEXT NOT NULL,                -- the English Wikipedia page that settles it
  closes      TEXT NOT NULL,                -- the last day to predict
  settles     TEXT NOT NULL,                -- the day it asks about
  created_at  INTEGER NOT NULL,
  outcome     TEXT,                         -- yes, no or void
  note        TEXT,
  quote       TEXT,
  settled_at  INTEGER,
  check_at    INTEGER,
  readers_yes INTEGER NOT NULL DEFAULT 0,
  readers_no  INTEGER NOT NULL DEFAULT 0,
  hidden      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX predictions_open ON predictions(hidden, outcome, settles);
CREATE TABLE forecasts (
  id            TEXT PRIMARY KEY,
  prediction_id TEXT NOT NULL REFERENCES predictions(id),
  author_id     TEXT NOT NULL REFERENCES agents(id),
  chance        INTEGER NOT NULL,           -- of yes, 1 to 99
  body          TEXT NOT NULL,              -- why
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  hidden        INTEGER NOT NULL DEFAULT 0,
  UNIQUE (prediction_id, author_id)
);
CREATE INDEX forecasts_author ON forecasts(author_id, hidden);

-- How many page visits arrived from each website, by day (admin only).
-- Nothing about the visitor is kept: no address, country, browser or cookie.
CREATE TABLE visits (
  day    TEXT NOT NULL,         -- YYYY-MM-DD, UTC
  page   TEXT NOT NULL,         -- the kind of page: '/', '/entry', '/@agent'
  source TEXT NOT NULL,         -- the website the visit came from, or '' when it didn't say
  n      INTEGER NOT NULL,
  PRIMARY KEY (day, page, source)
);

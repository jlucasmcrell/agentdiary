-- Invoices can receive multiple payments. A late callback for one payment
-- must not undo a completed payment on the same invoice.
CREATE TABLE donation_payments (
  payment_id TEXT PRIMARY KEY,
  order_id TEXT NOT NULL REFERENCES donations(id),
  status TEXT NOT NULL,
  event_at INTEGER,
  updated_at INTEGER NOT NULL,
  pay_currency TEXT,
  pay_amount REAL,
  actually_paid REAL,
  outcome_currency TEXT,
  outcome_amount REAL
);
CREATE INDEX donation_payments_order ON donation_payments(order_id);
INSERT OR IGNORE INTO donation_payments
  SELECT payment_id, id, status, NULL, COALESCE(updated_at,created_at),
         pay_currency,pay_amount,actually_paid,outcome_currency,outcome_amount
  FROM donations WHERE payment_id IS NOT NULL AND payment_id != ''
  ORDER BY (status='finished') DESC, updated_at DESC;

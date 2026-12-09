CREATE TABLE IF NOT EXISTS refunds (
  order_id          TEXT PRIMARY KEY,
  customer_email    TEXT NOT NULL,
  amount_cents      INT  NOT NULL CHECK (amount_cents >= 0),
  currency          TEXT NOT NULL DEFAULT 'inr',
  status            TEXT NOT NULL CHECK (status IN
                      ('pending_review','refunding','refunded','rejected','failed')),
  reason_category   TEXT,
  decision_rule     TEXT,
  stripe_refund_id  TEXT UNIQUE,
  thread_id         TEXT NOT NULL,
  reviewed_by       TEXT,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS refunds_email_time ON refunds (customer_email, created_at DESC);
CREATE INDEX IF NOT EXISTS refunds_pending ON refunds (created_at) WHERE status = 'pending_review';
CREATE INDEX IF NOT EXISTS refunds_created ON refunds (created_at, order_id);  -- history pages
CREATE INDEX IF NOT EXISTS refunds_status_created ON refunds (status, created_at, order_id);

CREATE TABLE IF NOT EXISTS audit_log (
  id         BIGSERIAL PRIMARY KEY,
  thread_id  TEXT NOT NULL,
  order_id   TEXT,
  node       TEXT NOT NULL,
  payload    JSONB NOT NULL,
  ts         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_thread ON audit_log (thread_id, ts);

CREATE TABLE IF NOT EXISTS order_payments (      -- order -> Stripe payment, filled by seed.py
  order_id        TEXT PRIMARY KEY,
  payment_intent  TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS policy_config (
  key   TEXT PRIMARY KEY,
  value JSONB NOT NULL
);
INSERT INTO policy_config (key, value) VALUES
  ('auto_refund_enabled', 'true'),
  ('auto_limit_cents',    '200000'),
  ('window_days',         '30'),
  ('max_refunds_30d',     '2'),
  ('non_refundable_types','["gift_card","final_sale","perishable"]')
ON CONFLICT (key) DO NOTHING;

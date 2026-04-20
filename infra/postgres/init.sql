-- Runs table: one row per agent execution
CREATE TABLE IF NOT EXISTS runs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticket_key      TEXT NOT NULL,
    ticket_url      TEXT,
    ticket_summary  TEXT,
    status          TEXT NOT NULL DEFAULT 'pending',
    -- pending | planning | coding | testing | opening_mr | reviewing | succeeded | failed
    attempt         INT NOT NULL DEFAULT 1,
    run_cost_usd    NUMERIC(8, 4),
    total_tokens    INT,
    branch_name     TEXT,
    mr_url          TEXT,
    mr_iid          INT,
    plan_summary    TEXT,
    error_type      TEXT,   -- transient | deterministic | budget_exceeded
    last_error      TEXT,
    metadata        JSONB NOT NULL DEFAULT '{}',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_runs_ticket_key  ON runs (ticket_key);
CREATE INDEX IF NOT EXISTS idx_runs_status      ON runs (status);
CREATE INDEX IF NOT EXISTS idx_runs_created_at  ON runs (created_at DESC);

-- Model call log: one row per LLM API call for cost tracking
CREATE TABLE IF NOT EXISTS model_calls (
    id              BIGSERIAL PRIMARY KEY,
    run_id          UUID REFERENCES runs(id) ON DELETE CASCADE,
    role            TEXT NOT NULL,  -- planner | coder | reviewer
    model           TEXT NOT NULL,
    input_tokens    INT,
    output_tokens   INT,
    cost_usd        NUMERIC(8, 6),
    duration_ms     INT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_model_calls_run_id ON model_calls (run_id);

-- Run events: structured log per run (used by admin UI + notifications)
CREATE TABLE IF NOT EXISTS run_events (
    id              BIGSERIAL PRIMARY KEY,
    run_id          UUID REFERENCES runs(id) ON DELETE CASCADE,
    event_type      TEXT NOT NULL,
    payload         JSONB NOT NULL DEFAULT '{}',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_run_events_run_id ON run_events (run_id);

-- Auto-update updated_at
CREATE OR REPLACE FUNCTION update_updated_at()
RETURNS TRIGGER AS $$
BEGIN NEW.updated_at = now(); RETURN NEW; END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER runs_updated_at
BEFORE UPDATE ON runs
FOR EACH ROW EXECUTE FUNCTION update_updated_at();

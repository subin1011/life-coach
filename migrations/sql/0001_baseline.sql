-- FROZEN snapshot of the 0001 baseline. Never edit: applied migrations are immutable.
-- The current target schema lives in db/schema.sql.
-- Mirrors lifecoach.models. Every row is scoped by user_id (multi-tenant from day one).
-- Not applied by the local CLI, which uses JsonFileRepository under LIFECOACH_DATA_DIR.

CREATE TABLE users (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email       TEXT UNIQUE NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Built-in domains have user_id NULL; users may add their own (custom domains).
CREATE TABLE domains (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id        UUID REFERENCES users(id) ON DELETE CASCADE,
    key            TEXT NOT NULL,
    name           TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    metrics        JSONB NOT NULL DEFAULT '[]',
    review_prompts JSONB NOT NULL DEFAULT '[]',
    UNIQUE (user_id, key)
);

CREATE TABLE goals (
    id           TEXT PRIMARY KEY,
    user_id      UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    domain_key   TEXT NOT NULL,
    title        TEXT NOT NULL,
    unit         TEXT NOT NULL,
    start_value  DOUBLE PRECISION NOT NULL,
    target_value DOUBLE PRECISION NOT NULL,
    start_date   DATE NOT NULL,
    deadline     DATE NOT NULL,
    why          TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'done', 'paused'))
);
CREATE INDEX goals_user_idx ON goals (user_id, status);

CREATE TABLE check_ins (
    id       BIGSERIAL PRIMARY KEY,
    user_id  UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    goal_id  TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
    on_date  DATE NOT NULL,
    value    DOUBLE PRECISION NOT NULL,
    note     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX check_ins_goal_idx ON check_ins (goal_id, on_date);

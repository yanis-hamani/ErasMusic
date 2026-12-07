CREATE TABLE IF NOT EXISTS load_test_runs (
    id UUID PRIMARY KEY,
    status TEXT NOT NULL CHECK (
        status IN (
            'pending',
            'running',
            'stopping',
            'completed',
            'stopped',
            'failed',
            'interrupted'
        )
    ),
    requested_events INTEGER NOT NULL CHECK (
        requested_events BETWEEN 1 AND 1000000
    ),
    produced_events INTEGER NOT NULL DEFAULT 0 CHECK (produced_events >= 0),
    events_per_second DOUBLE PRECISION NOT NULL CHECK (
        events_per_second > 0 AND events_per_second <= 50000
    ),
    virtual_users INTEGER NOT NULL CHECK (
        virtual_users BETWEEN 1 AND 10000
    ),
    click_probability DOUBLE PRECISION NOT NULL CHECK (
        click_probability BETWEEN 0 AND 1
    ),
    conversion_probability DOUBLE PRECISION NOT NULL CHECK (
        conversion_probability BETWEEN 0 AND 1
    ),
    duplicate_probability DOUBLE PRECISION NOT NULL CHECK (
        duplicate_probability BETWEEN 0 AND 1
    ),
    malformed_probability DOUBLE PRECISION NOT NULL CHECK (
        malformed_probability BETWEEN 0 AND 1
    ),
    seed BIGINT NOT NULL,
    event_counts JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMP WITH TIME ZONE,
    finished_at TIMESTAMP WITH TIME ZONE,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_load_test_runs_created_at
    ON load_test_runs (created_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_load_test_runs_single_active
    ON load_test_runs ((TRUE))
    WHERE status IN ('pending', 'running', 'stopping');

CREATE TABLE interaction_events (
    event_id UUID PRIMARY KEY,
    event_type TEXT NOT NULL CHECK (
        event_type IN (
            'recommendation_impression',
            'recommendation_clicked',
            'friend_request_sent',
            'group_joined'
        )
    ),
    occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
    persisted_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    load_test_id UUID,
    session_id UUID NOT NULL,
    user_id VARCHAR(50) NOT NULL,
    recommendation_id UUID NOT NULL,
    target_type TEXT NOT NULL CHECK (target_type IN ('user', 'group')),
    target_id VARCHAR(50) NOT NULL,
    recommendation_type TEXT NOT NULL,
    reason_id TEXT NOT NULL,
    position SMALLINT NOT NULL CHECK (position > 0),
    CHECK (
        (event_type = 'friend_request_sent' AND target_type = 'user')
        OR (event_type = 'group_joined' AND target_type = 'group')
        OR event_type IN (
            'recommendation_impression',
            'recommendation_clicked'
        )
    )
);

CREATE INDEX idx_interaction_events_occurred_at
    ON interaction_events (occurred_at DESC);

CREATE INDEX idx_interaction_events_type_occurred_at
    ON interaction_events (event_type, occurred_at DESC);

CREATE INDEX idx_interaction_events_load_test
    ON interaction_events (load_test_id, occurred_at DESC)
    WHERE load_test_id IS NOT NULL;

CREATE INDEX idx_interaction_events_session
    ON interaction_events (session_id, occurred_at);

CREATE INDEX idx_interaction_events_recommendation
    ON interaction_events (recommendation_id, event_type);

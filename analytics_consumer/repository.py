from collections.abc import Sequence

import asyncpg

from analytics_consumer.config import ConsumerConfig
from analytics_consumer.models import InteractionEvent

INSERT_EVENTS_QUERY = """
WITH incoming AS (
    SELECT *
    FROM unnest(
        $1::uuid[],
        $2::text[],
        $3::timestamptz[],
        $4::uuid[],
        $5::uuid[],
        $6::varchar[],
        $7::uuid[],
        $8::text[],
        $9::varchar[],
        $10::text[],
        $11::text[],
        $12::smallint[]
    ) AS event(
        event_id,
        event_type,
        occurred_at,
        load_test_id,
        session_id,
        user_id,
        recommendation_id,
        target_type,
        target_id,
        recommendation_type,
        reason_id,
        position
    )
), inserted AS (
    INSERT INTO interaction_events (
        event_id,
        event_type,
        occurred_at,
        load_test_id,
        session_id,
        user_id,
        recommendation_id,
        target_type,
        target_id,
        recommendation_type,
        reason_id,
        position
    )
    SELECT
        event_id,
        event_type,
        occurred_at,
        load_test_id,
        session_id,
        user_id,
        recommendation_id,
        target_type,
        target_id,
        recommendation_type,
        reason_id,
        position
    FROM incoming
    ON CONFLICT (event_id) DO NOTHING
    RETURNING event_id
)
SELECT count(*)::integer FROM inserted
"""


class AnalyticsRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def create(cls, config: ConsumerConfig) -> "AnalyticsRepository":
        pool = await asyncpg.create_pool(
            host=config.postgres_host,
            port=config.postgres_port,
            user=config.postgres_user,
            password=config.postgres_password,
            database=config.postgres_database,
            min_size=1,
            max_size=5,
            command_timeout=30,
        )
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def insert_events(self, events: Sequence[InteractionEvent]) -> int:
        if not events:
            return 0

        async with self._pool.acquire() as connection, connection.transaction():
            inserted = await connection.fetchval(
                INSERT_EVENTS_QUERY,
                [event.event_id for event in events],
                [event.event_type.value for event in events],
                [event.occurred_at_datetime for event in events],
                [event.load_test_id for event in events],
                [event.session_id for event in events],
                [event.user_id for event in events],
                [event.recommendation_id for event in events],
                [event.target_type.value for event in events],
                [event.target_id for event in events],
                [event.recommendation_type for event in events],
                [event.reason_id for event in events],
                [event.position for event in events],
            )
        return int(inserted)

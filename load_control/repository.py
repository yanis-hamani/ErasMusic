import json
from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

import asyncpg

from load_control.config import LoadControlConfig
from load_control.models import LoadTestCreate, LoadTestRun, LoadTestStatus

RUN_SELECT = """
SELECT
    run.*,
    (
        SELECT count(*)::integer
        FROM interaction_events AS event
        WHERE event.load_test_id = run.id
    ) AS stored_events,
    extract(
        epoch FROM (
            COALESCE(run.finished_at, CURRENT_TIMESTAMP)
            - COALESCE(run.started_at, run.created_at)
        )
    )::double precision AS elapsed_seconds
FROM load_test_runs AS run
"""


class LoadTestRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def create(cls, config: LoadControlConfig) -> "LoadTestRepository":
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

    async def recover_interrupted(self) -> None:
        await self._pool.execute(
            """
            UPDATE load_test_runs
            SET status = 'interrupted',
                finished_at = CURRENT_TIMESTAMP,
                error = 'Load-control service restarted during execution'
            WHERE status IN ('pending', 'running', 'stopping')
            """
        )

    async def has_active(self) -> bool:
        return bool(
            await self._pool.fetchval(
                """
                SELECT EXISTS (
                    SELECT 1 FROM load_test_runs
                    WHERE status IN ('pending', 'running', 'stopping')
                )
                """
            )
        )

    async def create_run(self, run_id: UUID, request: LoadTestCreate) -> LoadTestRun:
        await self._pool.execute(
            """
            INSERT INTO load_test_runs (
                id,
                status,
                requested_events,
                events_per_second,
                virtual_users,
                click_probability,
                conversion_probability,
                duplicate_probability,
                malformed_probability,
                seed
            )
            VALUES ($1, 'pending', $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            run_id,
            request.events,
            request.events_per_second,
            request.virtual_users,
            request.click_probability,
            request.conversion_probability,
            request.duplicate_probability,
            request.malformed_probability,
            request.seed,
        )
        return await self.get_run(run_id)

    async def mark_running(self, run_id: UUID) -> None:
        await self._pool.execute(
            """
            UPDATE load_test_runs
            SET status = 'running', started_at = CURRENT_TIMESTAMP
            WHERE id = $1 AND status = 'pending'
            """,
            run_id,
        )

    async def update_progress(
        self, run_id: UUID, produced_events: int, event_counts: dict[str, int]
    ) -> None:
        await self._pool.execute(
            """
            UPDATE load_test_runs
            SET produced_events = $2, event_counts = $3::jsonb
            WHERE id = $1
            """,
            run_id,
            produced_events,
            json.dumps(event_counts),
        )

    async def mark_stopping(self, run_id: UUID) -> None:
        await self._pool.execute(
            """
            UPDATE load_test_runs
            SET status = 'stopping'
            WHERE id = $1 AND status IN ('pending', 'running')
            """,
            run_id,
        )

    async def finish(
        self,
        run_id: UUID,
        status: LoadTestStatus,
        produced_events: int,
        event_counts: dict[str, int],
        error: str | None = None,
    ) -> None:
        await self._pool.execute(
            """
            UPDATE load_test_runs
            SET status = $2,
                produced_events = $3,
                event_counts = $4::jsonb,
                finished_at = CURRENT_TIMESTAMP,
                error = $5
            WHERE id = $1
            """,
            run_id,
            status.value,
            produced_events,
            json.dumps(event_counts),
            error,
        )

    async def get_run(self, run_id: UUID) -> LoadTestRun:
        row = await self._pool.fetchrow(f"{RUN_SELECT} WHERE run.id = $1", run_id)
        if row is None:
            raise KeyError(run_id)
        return self._to_model(row)

    async def list_runs(self, limit: int = 20) -> list[LoadTestRun]:
        rows = await self._pool.fetch(
            f"{RUN_SELECT} ORDER BY run.created_at DESC LIMIT $1", limit
        )
        return [self._to_model(row) for row in rows]

    @staticmethod
    def _to_model(row: asyncpg.Record) -> LoadTestRun:
        values = dict(row)
        event_counts = values["event_counts"]
        if isinstance(event_counts, str):
            event_counts = json.loads(event_counts)
        elapsed_seconds = max(0.0, float(values["elapsed_seconds"] or 0))
        produced_events = int(values["produced_events"])
        values["event_counts"] = event_counts
        values["elapsed_seconds"] = elapsed_seconds
        values["actual_events_per_second"] = (
            produced_events / elapsed_seconds if elapsed_seconds > 0 else 0.0
        )
        return LoadTestRun.model_validate(values)


class LoadTestRepositoryProtocol(Protocol):
    async def recover_interrupted(self) -> None: ...
    async def has_active(self) -> bool: ...
    async def create_run(
        self, run_id: UUID, request: LoadTestCreate
    ) -> LoadTestRun: ...
    async def mark_running(self, run_id: UUID) -> None: ...
    async def update_progress(
        self, run_id: UUID, produced_events: int, event_counts: dict[str, int]
    ) -> None: ...
    async def mark_stopping(self, run_id: UUID) -> None: ...
    async def finish(
        self,
        run_id: UUID,
        status: LoadTestStatus,
        produced_events: int,
        event_counts: dict[str, int],
        error: str | None = None,
    ) -> None: ...
    async def get_run(self, run_id: UUID) -> LoadTestRun: ...
    async def list_runs(self, limit: int = 20) -> Sequence[LoadTestRun]: ...

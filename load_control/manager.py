import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from time import monotonic
from uuid import UUID, uuid4

from analytics_producer.config import ProducerConfig
from analytics_producer.runtime import (
    ProductionProgress,
    ProductionResult,
    produce_events,
)
from load_control.config import LoadControlConfig
from load_control.models import (
    ACTIVE_STATUSES,
    LoadTestCreate,
    LoadTestRun,
    LoadTestStatus,
)
from load_control.repository import LoadTestRepositoryProtocol


class ActiveLoadTestError(RuntimeError):
    pass


class LoadTestNotFoundError(RuntimeError):
    pass


class LoadTestNotRunningError(RuntimeError):
    pass


ProductionRunner = Callable[..., Awaitable[ProductionResult]]


class LoadTestManager:
    def __init__(
        self,
        repository: LoadTestRepositoryProtocol,
        config: LoadControlConfig,
        production_runner: ProductionRunner = produce_events,
    ) -> None:
        self._repository = repository
        self._config = config
        self._production_runner = production_runner
        self._lock = asyncio.Lock()
        self._active_id: UUID | None = None
        self._active_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    async def startup(self) -> None:
        await self._repository.recover_interrupted()

    async def shutdown(self) -> None:
        task = self._active_task
        if task is None or task.done():
            return
        if self._stop_event is not None:
            self._stop_event.set()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=30)
        except TimeoutError:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def start(self, request: LoadTestCreate) -> LoadTestRun:
        async with self._lock:
            if self._active_task is not None and not self._active_task.done():
                raise ActiveLoadTestError("A load test is already active")
            if await self._repository.has_active():
                raise ActiveLoadTestError("A load test is already active")

            run_id = uuid4()
            run = await self._repository.create_run(run_id, request)
            self._active_id = run_id
            self._stop_event = asyncio.Event()
            self._active_task = asyncio.create_task(
                self._run(run_id, request, self._stop_event)
            )
            return run

    async def stop(self, run_id: UUID) -> LoadTestRun:
        try:
            run = await self._repository.get_run(run_id)
        except KeyError as error:
            raise LoadTestNotFoundError(str(run_id)) from error

        if run.status not in ACTIVE_STATUSES:
            raise LoadTestNotRunningError("The load test is no longer running")
        stop_event = self._stop_event
        if run_id != self._active_id or stop_event is None:
            raise LoadTestNotRunningError("The load test is not active in this service")

        await self._repository.mark_stopping(run_id)
        stop_event.set()
        return await self._repository.get_run(run_id)

    async def get(self, run_id: UUID) -> LoadTestRun:
        try:
            return await self._repository.get_run(run_id)
        except KeyError as error:
            raise LoadTestNotFoundError(str(run_id)) from error

    async def list(self, limit: int = 20) -> list[LoadTestRun]:
        return list(await self._repository.list_runs(limit))

    async def _run(
        self, run_id: UUID, request: LoadTestCreate, stop_event: asyncio.Event
    ) -> None:
        produced_events = 0
        event_counts: dict[str, int] = {}
        last_persisted_at = 0.0

        async def persist_progress(progress: ProductionProgress) -> None:
            nonlocal produced_events, event_counts, last_persisted_at
            produced_events = progress.acknowledged_events
            event_counts = progress.event_counts
            current_time = monotonic()
            if current_time - last_persisted_at >= 0.5:
                await self._repository.update_progress(
                    run_id, produced_events, event_counts
                )
                last_persisted_at = current_time

        try:
            await self._repository.mark_running(run_id)
            producer_config = ProducerConfig(
                kafka_bootstrap_servers=self._config.kafka_bootstrap_servers,
                topic=self._config.kafka_topic,
                events=request.events,
                events_per_second=request.events_per_second,
                virtual_users=request.virtual_users,
                click_probability=request.click_probability,
                conversion_probability=request.conversion_probability,
                duplicate_probability=request.duplicate_probability,
                malformed_probability=request.malformed_probability,
                seed=request.seed,
            )
            result = await self._production_runner(
                producer_config,
                load_test_id=run_id,
                stop_event=stop_event,
                progress_callback=persist_progress,
            )
            produced_events = result.acknowledged_events
            event_counts = result.event_counts
            final_status = (
                LoadTestStatus.STOPPED
                if result.stopped or stop_event.is_set()
                else LoadTestStatus.COMPLETED
            )
            await self._repository.finish(
                run_id,
                final_status,
                produced_events,
                event_counts,
            )
        except asyncio.CancelledError:
            await self._repository.finish(
                run_id,
                LoadTestStatus.INTERRUPTED,
                produced_events,
                event_counts,
                "Load-control task was cancelled",
            )
            raise
        except Exception as error:  # noqa: BLE001 - job failures are persisted
            await self._repository.finish(
                run_id,
                LoadTestStatus.FAILED,
                produced_events,
                event_counts,
                f"{type(error).__name__}: {error}",
            )
        finally:
            async with self._lock:
                if self._active_id == run_id:
                    self._active_id = None
                    self._active_task = None
                    self._stop_event = None

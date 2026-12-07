import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from analytics_producer.config import ProducerConfig
from analytics_producer.generator import FaultInjectingMessageGenerator

if TYPE_CHECKING:
    from aiokafka import AIOKafkaProducer


@dataclass(frozen=True)
class ProductionProgress:
    acknowledged_events: int
    event_counts: dict[str, int]
    elapsed_seconds: float


@dataclass(frozen=True)
class ProductionResult:
    load_test_id: UUID
    acknowledged_events: int
    event_counts: dict[str, int]
    elapsed_seconds: float
    stopped: bool


ProgressCallback = Callable[[ProductionProgress], Awaitable[None]]


async def _send_message(
    producer: "AIOKafkaProducer", topic: str, key: bytes, value: bytes, category: str
) -> str:
    await producer.send_and_wait(topic, key=key, value=value)
    return category


async def produce_events(
    config: ProducerConfig,
    *,
    load_test_id: UUID | None = None,
    stop_event: asyncio.Event | None = None,
    progress_callback: ProgressCallback | None = None,
) -> ProductionResult:
    from aiokafka import AIOKafkaProducer

    actual_load_test_id = load_test_id or uuid4()
    generator = FaultInjectingMessageGenerator(config, actual_load_test_id)
    producer = AIOKafkaProducer(
        bootstrap_servers=config.kafka_bootstrap_servers,
        client_id="erasmusic-analytics-producer",
        enable_idempotence=True,
        acks="all",
    )
    stop_event = stop_event or asyncio.Event()
    counts: Counter[str] = Counter()
    pending: set[asyncio.Task[str]] = set()
    acknowledged = 0
    started_at = monotonic()
    stopped = False

    async def record_completed(tasks: set[asyncio.Task[str]]) -> None:
        nonlocal acknowledged
        if not tasks:
            return
        results = await asyncio.gather(*tasks, return_exceptions=True)
        first_error: BaseException | None = None
        for result in results:
            if isinstance(result, BaseException):
                first_error = first_error or result
                continue
            counts[result] += 1
            acknowledged += 1
        if progress_callback is not None:
            await progress_callback(
                ProductionProgress(
                    acknowledged_events=acknowledged,
                    event_counts=dict(counts),
                    elapsed_seconds=monotonic() - started_at,
                )
            )
        if first_error is not None:
            raise first_error

    await producer.start()
    try:
        for index, message in enumerate(generator.generate()):
            if stop_event.is_set():
                stopped = True
                break

            scheduled_at = started_at + index / config.events_per_second
            delay = scheduled_at - monotonic()
            if delay > 0:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                except TimeoutError:
                    pass
                else:
                    stopped = True
                    break

            pending.add(
                asyncio.create_task(
                    _send_message(
                        producer,
                        config.topic,
                        message.key,
                        message.value,
                        message.category,
                    )
                )
            )

            completed = {task for task in pending if task.done()}
            pending.difference_update(completed)
            await record_completed(completed)

            if len(pending) >= 500:
                completed, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                await record_completed(completed)

        if pending:
            completed, pending = await asyncio.wait(pending)
            await record_completed(completed)
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await producer.stop()

    return ProductionResult(
        load_test_id=actual_load_test_id,
        acknowledged_events=acknowledged,
        event_counts=dict(sorted(counts.items())),
        elapsed_seconds=monotonic() - started_at,
        stopped=stopped,
    )

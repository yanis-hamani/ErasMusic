import base64
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from pydantic import ValidationError

from analytics_consumer.models import InteractionEvent


class SourceRecord(Protocol):
    topic: str
    partition: int
    offset: int
    timestamp: int | None
    key: bytes | None
    value: bytes


class EventRepository(Protocol):
    async def insert_events(self, events: Sequence[InteractionEvent]) -> int: ...


class DeadLetterPublisher(Protocol):
    async def publish(self, record: SourceRecord, error: Exception) -> None: ...


@dataclass(frozen=True)
class SourcePartition:
    topic: str
    partition: int


class OffsetCommitter(Protocol):
    async def commit(self, next_offsets: dict[SourcePartition, int]) -> None: ...


@dataclass(frozen=True)
class BatchResult:
    received: int
    valid: int
    inserted: int
    duplicates: int
    dead_lettered: int
    next_offsets: dict[SourcePartition, int]


def build_dead_letter_envelope(
    record: SourceRecord, error: Exception
) -> dict[str, object]:
    try:
        original_payload: str | None = record.value.decode("utf-8")
        payload_base64: str | None = None
    except UnicodeDecodeError:
        original_payload = None
        payload_base64 = base64.b64encode(record.value).decode("ascii")

    source_timestamp = None
    if record.timestamp is not None:
        source_timestamp = datetime.fromtimestamp(
            record.timestamp / 1000, tz=UTC
        ).isoformat()

    return {
        "failedAt": datetime.now(UTC).isoformat(),
        "errorType": type(error).__name__,
        "error": str(error),
        "source": {
            "topic": record.topic,
            "partition": record.partition,
            "offset": record.offset,
            "timestamp": source_timestamp,
            "keyBase64": (
                base64.b64encode(record.key).decode("ascii")
                if record.key is not None
                else None
            ),
        },
        "originalPayload": original_payload,
        "payloadBase64": payload_base64,
    }


class BatchProcessor:
    def __init__(
        self,
        repository: EventRepository,
        dead_letter_publisher: DeadLetterPublisher,
    ) -> None:
        self._repository = repository
        self._dead_letter_publisher = dead_letter_publisher

    async def process(self, records: Sequence[SourceRecord]) -> BatchResult:
        valid_events: list[InteractionEvent] = []
        dead_lettered = 0
        next_offsets: dict[SourcePartition, int] = {}

        for record in records:
            source_partition = SourcePartition(record.topic, record.partition)
            next_offsets[source_partition] = max(
                next_offsets.get(source_partition, 0), record.offset + 1
            )

            try:
                event = InteractionEvent.model_validate_json(record.value)
            except (ValidationError, ValueError) as error:
                await self._dead_letter_publisher.publish(record, error)
                dead_lettered += 1
            else:
                valid_events.append(event)

        inserted = await self._repository.insert_events(valid_events)
        valid = len(valid_events)
        return BatchResult(
            received=len(records),
            valid=valid,
            inserted=inserted,
            duplicates=valid - inserted,
            dead_lettered=dead_lettered,
            next_offsets=next_offsets,
        )


class BatchRunner:
    def __init__(
        self,
        processor: BatchProcessor,
        offset_committer: OffsetCommitter,
    ) -> None:
        self._processor = processor
        self._offset_committer = offset_committer

    async def run(self, records: Sequence[SourceRecord]) -> BatchResult:
        result = await self._processor.process(records)
        await self._offset_committer.commit(result.next_offsets)
        return result

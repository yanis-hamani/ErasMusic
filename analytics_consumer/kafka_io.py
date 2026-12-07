import json
import logging

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, ConsumerRebalanceListener
from aiokafka.structs import TopicPartition

from analytics_consumer.processor import (
    SourcePartition,
    SourceRecord,
    build_dead_letter_envelope,
)
from analytics_consumer.structured_logging import log_event


class KafkaDeadLetterPublisher:
    def __init__(self, producer: AIOKafkaProducer, topic: str) -> None:
        self._producer = producer
        self._topic = topic

    async def publish(self, record: SourceRecord, error: Exception) -> None:
        envelope = build_dead_letter_envelope(record, error)
        key = f"{record.topic}:{record.partition}:{record.offset}".encode()
        value = json.dumps(envelope, default=str, separators=(",", ":")).encode("utf-8")
        await self._producer.send_and_wait(self._topic, value=value, key=key)


class KafkaOffsetCommitter:
    def __init__(self, consumer: AIOKafkaConsumer) -> None:
        self._consumer = consumer

    async def commit(self, next_offsets: dict[SourcePartition, int]) -> None:
        offsets = {
            TopicPartition(source.topic, source.partition): offset
            for source, offset in next_offsets.items()
        }
        if offsets:
            await self._consumer.commit(offsets)


class LoggingRebalanceListener(ConsumerRebalanceListener):
    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    async def on_partitions_revoked(self, revoked: set[TopicPartition]) -> None:
        log_event(
            self._logger,
            "partitions_revoked",
            partitions=sorted(
                f"{partition.topic}:{partition.partition}" for partition in revoked
            ),
        )

    async def on_partitions_assigned(self, assigned: set[TopicPartition]) -> None:
        log_event(
            self._logger,
            "partitions_assigned",
            partitions=sorted(
                f"{partition.topic}:{partition.partition}" for partition in assigned
            ),
        )

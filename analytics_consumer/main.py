import asyncio
import logging
import signal
from time import monotonic

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

from analytics_consumer.config import ConsumerConfig
from analytics_consumer.kafka_io import (
    KafkaDeadLetterPublisher,
    KafkaOffsetCommitter,
    LoggingRebalanceListener,
)
from analytics_consumer.processor import BatchProcessor, BatchRunner
from analytics_consumer.repository import AnalyticsRepository
from analytics_consumer.structured_logging import configure_logging, log_event


async def run_consumer() -> None:
    logger = configure_logging()
    config = ConsumerConfig.from_env()
    stop_requested = asyncio.Event()
    loop = asyncio.get_running_loop()

    for signal_name in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signal_name, stop_requested.set)

    repository: AnalyticsRepository | None = None
    consumer: AIOKafkaConsumer | None = None
    producer: AIOKafkaProducer | None = None

    try:
        repository = await AnalyticsRepository.create(config)
        consumer = AIOKafkaConsumer(
            bootstrap_servers=config.kafka_bootstrap_servers,
            group_id=config.consumer_group_id,
            client_id=config.client_id,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            max_poll_records=config.batch_size,
        )
        consumer.subscribe(
            topics=[config.source_topic],
            listener=LoggingRebalanceListener(logger),
        )
        producer = AIOKafkaProducer(
            bootstrap_servers=config.kafka_bootstrap_servers,
            client_id=f"{config.client_id}-dlq",
            enable_idempotence=True,
            acks="all",
        )

        await producer.start()
        await consumer.start()

        runner = BatchRunner(
            BatchProcessor(
                repository,
                KafkaDeadLetterPublisher(producer, config.dead_letter_topic),
            ),
            KafkaOffsetCommitter(consumer),
        )
        log_event(
            logger,
            "consumer_started",
            clientId=config.client_id,
            consumerGroup=config.consumer_group_id,
            sourceTopic=config.source_topic,
            deadLetterTopic=config.dead_letter_topic,
            batchSize=config.batch_size,
            batchTimeoutMs=config.batch_timeout_ms,
        )

        while not stop_requested.is_set():
            records_by_partition = await consumer.getmany(
                timeout_ms=config.batch_timeout_ms,
                max_records=config.batch_size,
            )
            records = [
                record
                for partition_records in records_by_partition.values()
                for record in partition_records
            ]
            if not records:
                continue

            started_at = monotonic()
            result = await runner.run(records)
            log_event(
                logger,
                "batch_processed",
                received=result.received,
                valid=result.valid,
                inserted=result.inserted,
                duplicates=result.duplicates,
                deadLettered=result.dead_lettered,
                partitions=len(result.next_offsets),
                durationMs=round((monotonic() - started_at) * 1000, 2),
            )

        log_event(logger, "shutdown_requested")
    except Exception as error:
        log_event(
            logger,
            "consumer_failed",
            level=logging.ERROR,
            errorType=type(error).__name__,
            error=str(error),
        )
        raise
    finally:
        if consumer is not None:
            await consumer.stop()
        if producer is not None:
            await producer.stop()
        if repository is not None:
            await repository.close()
        log_event(logger, "consumer_stopped")


def main() -> None:
    asyncio.run(run_consumer())


if __name__ == "__main__":
    main()

import base64
import json
import unittest
from dataclasses import dataclass
from uuid import uuid4

from pydantic import ValidationError

from analytics_consumer.models import EventType, InteractionEvent, TargetType
from analytics_consumer.processor import (
    BatchProcessor,
    BatchRunner,
    SourcePartition,
    build_dead_letter_envelope,
)


def valid_payload(**overrides):
    payload = {
        "eventId": str(uuid4()),
        "eventType": "recommendation_clicked",
        "occurredAt": "2026-11-25T14:30:04Z",
        "loadTestId": str(uuid4()),
        "sessionId": str(uuid4()),
        "userId": "usr_10",
        "recommendationId": str(uuid4()),
        "targetType": "group",
        "targetId": "group_42",
        "recommendationType": "groups_by_genres",
        "reasonId": "genre_rock",
        "position": 3,
    }
    payload.update(overrides)
    return payload


@dataclass
class FakeRecord:
    value: bytes
    topic: str = "user-interactions.v1"
    partition: int = 0
    offset: int = 0
    timestamp: int | None = 1_795_617_004_000
    key: bytes | None = None


class FakeRepository:
    def __init__(self, inserted=None, error=None):
        self.inserted = inserted
        self.error = error
        self.events = []

    async def insert_events(self, events):
        if self.error is not None:
            raise self.error
        self.events.extend(events)
        return len(events) if self.inserted is None else self.inserted


class FakeDeadLetterPublisher:
    def __init__(self, error=None):
        self.error = error
        self.published = []

    async def publish(self, record, error):
        if self.error is not None:
            raise self.error
        self.published.append((record, error))


class FakeOffsetCommitter:
    def __init__(self):
        self.commits = []

    async def commit(self, next_offsets):
        self.commits.append(next_offsets)


class InteractionEventTests(unittest.TestCase):
    def test_valid_event_uses_camel_case_contract(self):
        event = InteractionEvent.model_validate(valid_payload())

        self.assertEqual(event.event_type, EventType.RECOMMENDATION_CLICKED)
        self.assertEqual(event.target_type, TargetType.GROUP)
        self.assertIsNotNone(event.occurred_at.utcoffset())

    def test_naive_timestamp_is_rejected(self):
        with self.assertRaises(ValidationError):
            InteractionEvent.model_validate(
                valid_payload(occurredAt="2026-11-25T14:30:04")
            )

    def test_conversion_target_must_match_event(self):
        with self.assertRaisesRegex(ValidationError, "must target a user"):
            InteractionEvent.model_validate(
                valid_payload(eventType="friend_request_sent", targetType="group")
            )

        with self.assertRaisesRegex(ValidationError, "must target a group"):
            InteractionEvent.model_validate(
                valid_payload(eventType="group_joined", targetType="user")
            )

    def test_unknown_fields_are_rejected(self):
        with self.assertRaises(ValidationError):
            InteractionEvent.model_validate(valid_payload(unexpected="value"))


class BatchProcessorTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_reports_duplicates_and_highest_partition_offset(self):
        payload = json.dumps(valid_payload()).encode()
        records = [
            FakeRecord(value=payload, partition=2, offset=3),
            FakeRecord(value=payload, partition=2, offset=4),
        ]
        repository = FakeRepository(inserted=1)
        publisher = FakeDeadLetterPublisher()

        result = await BatchProcessor(repository, publisher).process(records)

        self.assertEqual(result.received, 2)
        self.assertEqual(result.valid, 2)
        self.assertEqual(result.inserted, 1)
        self.assertEqual(result.duplicates, 1)
        self.assertEqual(result.dead_lettered, 0)
        self.assertEqual(
            result.next_offsets,
            {SourcePartition("user-interactions.v1", 2): 5},
        )

    async def test_success_commits_highest_offsets_across_partitions(self):
        committer = FakeOffsetCommitter()
        runner = BatchRunner(
            BatchProcessor(FakeRepository(), FakeDeadLetterPublisher()), committer
        )
        payloads = [json.dumps(valid_payload()).encode() for _ in range(3)]

        await runner.run(
            [
                FakeRecord(value=payloads[0], partition=0, offset=7),
                FakeRecord(value=payloads[1], partition=1, offset=2),
                FakeRecord(value=payloads[2], partition=0, offset=8),
            ]
        )

        self.assertEqual(
            committer.commits,
            [
                {
                    SourcePartition("user-interactions.v1", 0): 9,
                    SourcePartition("user-interactions.v1", 1): 3,
                }
            ],
        )

    async def test_invalid_json_is_published_to_dead_letter_topic(self):
        repository = FakeRepository()
        publisher = FakeDeadLetterPublisher()
        record = FakeRecord(value=b'{"invalid":')

        result = await BatchProcessor(repository, publisher).process([record])

        self.assertEqual(result.valid, 0)
        self.assertEqual(result.dead_lettered, 1)
        self.assertEqual(repository.events, [])
        self.assertEqual(publisher.published[0][0], record)

    async def test_database_failure_prevents_offset_commit(self):
        repository = FakeRepository(error=RuntimeError("database unavailable"))
        committer = FakeOffsetCommitter()
        runner = BatchRunner(
            BatchProcessor(repository, FakeDeadLetterPublisher()), committer
        )

        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            await runner.run([FakeRecord(value=json.dumps(valid_payload()).encode())])

        self.assertEqual(committer.commits, [])

    async def test_dead_letter_failure_prevents_offset_commit(self):
        committer = FakeOffsetCommitter()
        runner = BatchRunner(
            BatchProcessor(
                FakeRepository(),
                FakeDeadLetterPublisher(error=RuntimeError("Kafka unavailable")),
            ),
            committer,
        )

        with self.assertRaisesRegex(RuntimeError, "Kafka unavailable"):
            await runner.run([FakeRecord(value=b"not-json")])

        self.assertEqual(committer.commits, [])

    def test_dead_letter_envelope_uses_base64_for_invalid_utf8(self):
        record = FakeRecord(value=b"\xff\xfe", key=b"key")

        envelope = build_dead_letter_envelope(record, ValueError("invalid"))

        self.assertIsNone(envelope["originalPayload"])
        self.assertEqual(
            envelope["payloadBase64"], base64.b64encode(record.value).decode()
        )
        self.assertEqual(
            envelope["source"]["keyBase64"], base64.b64encode(b"key").decode()
        )

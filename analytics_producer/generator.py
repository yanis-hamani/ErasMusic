import json
import random
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from analytics_producer.config import ProducerConfig

RECOMMENDATION_TYPES = (
    ("friends_by_artists", "user", "artist"),
    ("friends_by_songs", "user", "song"),
    ("friends_by_friends", "user", "friend"),
    ("groups_by_artists", "group", "artist"),
    ("groups_by_genres", "group", "genre"),
    ("groups_by_friends", "group", "friend"),
)


@dataclass(frozen=True)
class GeneratedEvent:
    session_id: UUID
    payload: dict[str, object]


class RecommendationEventGenerator:
    def __init__(
        self, config: ProducerConfig, load_test_id: UUID | None = None
    ) -> None:
        self._config = config
        self._random = random.Random(config.seed)
        self.load_test_id = load_test_id or uuid4()
        self._users = [
            f"sim_user_{index + 1:04d}" for index in range(config.virtual_users)
        ]
        self._sessions = {user_id: uuid4() for user_id in self._users}

    def generate(self) -> Iterator[GeneratedEvent]:
        produced = 0
        target_sequence = 0

        while produced < self._config.events:
            user_id = self._random.choice(self._users)
            session_id = self._sessions[user_id]
            recommendation_id = uuid4()
            recommendation_type, target_type, reason_type = self._random.choice(
                RECOMMENDATION_TYPES
            )
            target_sequence += 1
            target_id = f"sim_{target_type}_{target_sequence:06d}"
            reason_id = f"sim_{reason_type}_{self._random.randint(1, 100):04d}"
            position = self._random.randint(1, 20)

            event_types = ["recommendation_impression"]
            if self._random.random() < self._config.click_probability:
                event_types.append("recommendation_clicked")
                if self._random.random() < self._config.conversion_probability:
                    event_types.append(
                        "friend_request_sent"
                        if target_type == "user"
                        else "group_joined"
                    )

            for event_type in event_types:
                if produced >= self._config.events:
                    return
                produced += 1
                yield GeneratedEvent(
                    session_id=session_id,
                    payload={
                        "eventId": str(uuid4()),
                        "eventType": event_type,
                        "occurredAt": datetime.now(UTC).isoformat(),
                        "loadTestId": str(self.load_test_id),
                        "sessionId": str(session_id),
                        "userId": user_id,
                        "recommendationId": str(recommendation_id),
                        "targetType": target_type,
                        "targetId": target_id,
                        "recommendationType": recommendation_type,
                        "reasonId": reason_id,
                        "position": position,
                    },
                )


@dataclass(frozen=True)
class GeneratedMessage:
    key: bytes
    value: bytes
    category: str


class FaultInjectingMessageGenerator:
    def __init__(
        self, config: ProducerConfig, load_test_id: UUID | None = None
    ) -> None:
        self._config = config
        self._events = RecommendationEventGenerator(config, load_test_id)
        fault_seed = None if config.seed is None else config.seed + 1
        self._random = random.Random(fault_seed)

    @property
    def load_test_id(self) -> UUID:
        return self._events.load_test_id

    def generate(self) -> Iterator[GeneratedMessage]:
        previous_valid: GeneratedMessage | None = None

        for generated_event in self._events.generate():
            key = str(generated_event.session_id).encode()
            serialized = json.dumps(
                generated_event.payload, separators=(",", ":")
            ).encode()

            if self._random.random() < self._config.malformed_probability:
                yield GeneratedMessage(
                    key=key,
                    value=serialized[:-1],
                    category="malformed",
                )
                continue

            if (
                previous_valid is not None
                and self._random.random() < self._config.duplicate_probability
            ):
                yield GeneratedMessage(
                    key=previous_valid.key,
                    value=previous_valid.value,
                    category="duplicate",
                )
                continue

            message = GeneratedMessage(
                key=key,
                value=serialized,
                category=str(generated_event.payload["eventType"]),
            )
            previous_valid = message
            yield message

import os
import socket
from dataclasses import dataclass


def _positive_int(name: str, default: int) -> int:
    raw_value = os.getenv(name, str(default))
    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return value


@dataclass(frozen=True)
class ConsumerConfig:
    kafka_bootstrap_servers: str
    source_topic: str
    dead_letter_topic: str
    consumer_group_id: str
    client_id: str
    batch_size: int
    batch_timeout_ms: int
    postgres_host: str
    postgres_port: int
    postgres_user: str
    postgres_password: str
    postgres_database: str

    @classmethod
    def from_env(cls) -> "ConsumerConfig":
        return cls(
            kafka_bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:19092"),
            source_topic=os.getenv("KAFKA_INTERACTION_TOPIC", "user-interactions.v1"),
            dead_letter_topic=os.getenv(
                "KAFKA_INTERACTION_DLQ_TOPIC", "user-interactions.dlq"
            ),
            consumer_group_id=os.getenv(
                "KAFKA_CONSUMER_GROUP_ID", "erasmusic-analytics"
            ),
            client_id=f"erasmusic-analytics-{socket.gethostname()}",
            batch_size=_positive_int("ANALYTICS_CONSUMER_BATCH_SIZE", 500),
            batch_timeout_ms=_positive_int("ANALYTICS_CONSUMER_BATCH_TIMEOUT_MS", 1000),
            postgres_host=os.getenv("ANALYTICS_POSTGRES_HOST", "analytics-postgres"),
            postgres_port=_positive_int("ANALYTICS_POSTGRES_PORT", 5432),
            postgres_user=os.getenv("ANALYTICS_POSTGRES_USER", "analytics_user"),
            postgres_password=os.getenv(
                "ANALYTICS_POSTGRES_PASSWORD", "erasmusic_analytics_dev"
            ),
            postgres_database=os.getenv("ANALYTICS_POSTGRES_DB", "erasmusic_analytics"),
        )

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class LoadControlConfig:
    kafka_bootstrap_servers: str
    kafka_topic: str
    postgres_host: str
    postgres_port: int
    postgres_user: str
    postgres_password: str
    postgres_database: str

    @classmethod
    def from_env(cls) -> "LoadControlConfig":
        return cls(
            kafka_bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:19092"),
            kafka_topic=os.getenv("KAFKA_INTERACTION_TOPIC", "user-interactions.v1"),
            postgres_host=os.getenv("ANALYTICS_POSTGRES_HOST", "analytics-postgres"),
            postgres_port=int(os.getenv("ANALYTICS_POSTGRES_PORT", "5432")),
            postgres_user=os.getenv("ANALYTICS_POSTGRES_USER", "analytics_user"),
            postgres_password=os.getenv(
                "ANALYTICS_POSTGRES_PASSWORD", "erasmusic_analytics_dev"
            ),
            postgres_database=os.getenv("ANALYTICS_POSTGRES_DB", "erasmusic_analytics"),
        )

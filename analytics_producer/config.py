import argparse
import os
from dataclasses import dataclass


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def probability(value: str) -> float:
    parsed = float(value)
    if not 0 <= parsed <= 1:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return parsed


@dataclass(frozen=True)
class ProducerConfig:
    kafka_bootstrap_servers: str
    topic: str
    events: int
    events_per_second: float
    virtual_users: int
    click_probability: float
    conversion_probability: float
    duplicate_probability: float
    malformed_probability: float
    seed: int | None


def parse_args(arguments: list[str] | None = None) -> ProducerConfig:
    parser = argparse.ArgumentParser(
        description="Generate correlated ErasMusic recommendation events"
    )
    parser.add_argument("--events", type=positive_int, default=100)
    parser.add_argument("--events-per-second", type=positive_float, default=20.0)
    parser.add_argument("--virtual-users", type=positive_int, default=10)
    parser.add_argument("--click-probability", type=probability, default=0.25)
    parser.add_argument("--conversion-probability", type=probability, default=0.10)
    parser.add_argument("--duplicate-probability", type=probability, default=0.0)
    parser.add_argument("--malformed-probability", type=probability, default=0.0)
    parser.add_argument("--seed", type=int, default=42)
    parsed = parser.parse_args(arguments)

    return ProducerConfig(
        kafka_bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:19092"),
        topic=os.getenv("KAFKA_INTERACTION_TOPIC", "user-interactions.v1"),
        events=parsed.events,
        events_per_second=parsed.events_per_second,
        virtual_users=parsed.virtual_users,
        click_probability=parsed.click_probability,
        conversion_probability=parsed.conversion_probability,
        duplicate_probability=parsed.duplicate_probability,
        malformed_probability=parsed.malformed_probability,
        seed=parsed.seed,
    )

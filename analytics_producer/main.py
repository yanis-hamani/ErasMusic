import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

from analytics_producer.config import parse_args
from analytics_producer.runtime import produce_events


def print_status(event: str, **fields: object) -> None:
    print(
        json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "event": event,
                **fields,
            },
            separators=(",", ":"),
        ),
        flush=True,
    )


async def run() -> None:
    config = parse_args()
    load_test_id = uuid4()
    print_status(
        "load_test_started",
        loadTestId=str(load_test_id),
        requestedEvents=config.events,
        eventsPerSecond=config.events_per_second,
        virtualUsers=config.virtual_users,
        clickProbability=config.click_probability,
        conversionProbability=config.conversion_probability,
        duplicateProbability=config.duplicate_probability,
        malformedProbability=config.malformed_probability,
        seed=config.seed,
    )

    result = await produce_events(config, load_test_id=load_test_id)
    print_status(
        "load_test_completed",
        loadTestId=str(result.load_test_id),
        producedEvents=result.acknowledged_events,
        eventCounts=result.event_counts,
        durationSeconds=round(result.elapsed_seconds, 3),
    )


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()

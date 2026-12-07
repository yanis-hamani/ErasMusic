import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "--profile", "analytics"]


def run_compose(*arguments, input_text=None, check=True):
    return subprocess.run(
        [*COMPOSE, *arguments],
        cwd=ROOT,
        input=input_text,
        text=True,
        capture_output=True,
        check=check,
    )


def produce(payload):
    run_compose(
        "exec",
        "-T",
        "kafka",
        "/opt/kafka/bin/kafka-console-producer.sh",
        "--bootstrap-server",
        "kafka:19092",
        "--topic",
        "user-interactions.v1",
        input_text=f"{payload}\n",
    )


def stored_count(event_id):
    query = f"SELECT count(*) FROM interaction_events WHERE event_id = '{event_id}'"
    result = run_compose(
        "exec",
        "-T",
        "analytics-postgres",
        "sh",
        "-c",
        f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "{query}"',
    )
    return int(result.stdout.strip())


def dlq_contains(marker):
    result = run_compose(
        "exec",
        "-T",
        "kafka",
        "/opt/kafka/bin/kafka-console-consumer.sh",
        "--bootstrap-server",
        "kafka:19092",
        "--topic",
        "user-interactions.dlq",
        "--from-beginning",
        "--timeout-ms",
        "3000",
        check=False,
    )
    return marker in result.stdout


def main():
    event_id = uuid4()
    marker = str(uuid4())
    payload = {
        "eventId": str(event_id),
        "eventType": "recommendation_clicked",
        "occurredAt": datetime.now(UTC).isoformat(),
        "loadTestId": str(uuid4()),
        "sessionId": str(uuid4()),
        "userId": "smoke_user",
        "recommendationId": str(uuid4()),
        "targetType": "group",
        "targetId": "smoke_group",
        "recommendationType": "groups_by_genres",
        "reasonId": "genre_smoke",
        "position": 1,
    }
    serialized = json.dumps(payload, separators=(",", ":"))

    produce(serialized)
    produce(serialized)
    produce(f'{{"smokeMarker":"{marker}"')

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if stored_count(event_id) == 1:
            break
        time.sleep(1)
    else:
        print(
            "Smoke test failed: valid event was not stored exactly once",
            file=sys.stderr,
        )
        return 1

    if not dlq_contains(marker):
        print(
            "Smoke test failed: malformed event was not found in the DLQ",
            file=sys.stderr,
        )
        return 1

    print("Analytics consumer smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

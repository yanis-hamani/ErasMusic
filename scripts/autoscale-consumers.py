#!/usr/bin/env python3

import argparse
import json
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCALE_SCRIPT = ROOT / "scripts/scale-consumers.sh"
KAFKA_LAG_COMMAND = (
    "docker",
    "compose",
    "--profile",
    "analytics",
    "exec",
    "-T",
    "kafka",
    "/opt/kafka/bin/kafka-consumer-groups.sh",
    "--bootstrap-server",
    "kafka:19092",
    "--describe",
    "--group",
    "erasmusic-analytics",
)
CONSUMER_COUNT_COMMAND = (
    "docker",
    "compose",
    "--profile",
    "analytics",
    "ps",
    "--status",
    "running",
    "-q",
    "analytics-consumer",
)

CommandRunner = Callable[[Sequence[str]], str]


@dataclass(frozen=True)
class AutoscalerConfig:
    minimum_consumers: int = 1
    maximum_consumers: int = 8
    scale_up_lag: int = 5_000
    scale_down_lag: int = 500
    scale_down_window_seconds: float = 60.0
    cooldown_seconds: float = 30.0
    poll_interval_seconds: float = 10.0


@dataclass
class AutoscalerState:
    low_lag_since: float | None = None
    last_scaled_at: float | None = None


def log_event(event: str, **fields: object) -> None:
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


def run_command(command: Sequence[str]) -> str:
    result = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def parse_total_lag(output: str) -> int:
    lag_index: int | None = None
    total_lag = 0

    for line in output.splitlines():
        columns = line.split()
        if not columns:
            continue
        if "LAG" in columns and "GROUP" in columns:
            lag_index = columns.index("LAG")
            continue
        if lag_index is None:
            continue
        if len(columns) <= lag_index:
            continue

        lag = columns[lag_index]
        if not lag.isdigit():
            raise ValueError(f"Kafka returned a non-numeric lag value: {lag}")
        total_lag += int(lag)

    if lag_index is None:
        raise ValueError("Kafka consumer-group output did not contain a LAG column")
    return total_lag


def count_running_consumers(output: str) -> int:
    return sum(1 for line in output.splitlines() if line.strip())


class ConsumerAutoscaler:
    def __init__(
        self,
        config: AutoscalerConfig,
        command_runner: CommandRunner = run_command,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.state = AutoscalerState()
        self._command_runner = command_runner
        self._clock = clock

    def desired_consumers(
        self, total_lag: int, current_consumers: int, now: float
    ) -> int:
        config = self.config

        if current_consumers < config.minimum_consumers:
            self.state.low_lag_since = None
            return config.minimum_consumers
        if current_consumers > config.maximum_consumers:
            self.state.low_lag_since = None
            return config.maximum_consumers

        cooling_down = (
            self.state.last_scaled_at is not None
            and now - self.state.last_scaled_at < config.cooldown_seconds
        )

        if total_lag > config.scale_up_lag:
            self.state.low_lag_since = None
            if cooling_down:
                return current_consumers
            return min(config.maximum_consumers, current_consumers + 1)

        if total_lag < config.scale_down_lag:
            if self.state.low_lag_since is None:
                self.state.low_lag_since = now
            low_lag_duration = now - self.state.low_lag_since
            if (
                not cooling_down
                and low_lag_duration >= config.scale_down_window_seconds
            ):
                return max(config.minimum_consumers, current_consumers - 1)
            return current_consumers

        self.state.low_lag_since = None
        return current_consumers

    def tick(self) -> None:
        total_lag = parse_total_lag(self._command_runner(KAFKA_LAG_COMMAND))
        current_consumers = count_running_consumers(
            self._command_runner(CONSUMER_COUNT_COMMAND)
        )
        now = self._clock()
        desired_consumers = self.desired_consumers(total_lag, current_consumers, now)
        scaled = desired_consumers != current_consumers

        if scaled:
            scale_command = [str(SCALE_SCRIPT)]
            if current_consumers:
                # The analytics stack is already running; skip restarting kafka-init.
                scale_command.append("--no-deps")
            scale_command.append(str(desired_consumers))
            output = self._command_runner(scale_command)
            if output:
                print(output, end="" if output.endswith("\n") else "\n")
            self.state.last_scaled_at = now
            if desired_consumers < current_consumers:
                self.state.low_lag_since = now

        low_lag_seconds = (
            0.0
            if self.state.low_lag_since is None
            else max(0.0, now - self.state.low_lag_since)
        )
        cooldown_remaining = (
            0.0
            if self.state.last_scaled_at is None
            else max(
                0.0,
                self.config.cooldown_seconds - (now - self.state.last_scaled_at),
            )
        )
        log_event(
            "autoscaler_observation",
            totalLag=total_lag,
            currentConsumers=current_consumers,
            desiredConsumers=desired_consumers,
            scaled=scaled,
            lowLagSeconds=round(low_lag_seconds, 1),
            cooldownRemainingSeconds=round(cooldown_remaining, 1),
        )


def error_message(error: Exception) -> str:
    if isinstance(error, subprocess.CalledProcessError):
        detail = (error.stderr or error.stdout or str(error)).strip()
        return detail or str(error)
    return str(error)


def run(once: bool = False) -> int:
    config = AutoscalerConfig()
    autoscaler = ConsumerAutoscaler(config)
    stop_requested = threading.Event()

    def request_stop(_signum: int, _frame: object) -> None:
        stop_requested.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    log_event(
        "autoscaler_started",
        consumerGroup="erasmusic-analytics",
        pollIntervalSeconds=config.poll_interval_seconds,
        minimumConsumers=config.minimum_consumers,
        maximumConsumers=config.maximum_consumers,
        scaleUpLag=config.scale_up_lag,
        scaleDownLag=config.scale_down_lag,
        scaleDownWindowSeconds=config.scale_down_window_seconds,
        cooldownSeconds=config.cooldown_seconds,
    )

    while not stop_requested.is_set():
        try:
            autoscaler.tick()
        except (OSError, subprocess.CalledProcessError, ValueError) as error:
            autoscaler.state.low_lag_since = None
            log_event(
                "autoscaler_check_failed",
                errorType=type(error).__name__,
                error=error_message(error),
            )
            if once:
                return 1

        if once:
            break
        stop_requested.wait(config.poll_interval_seconds)

    log_event("autoscaler_stopped")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Scale ErasMusic analytics consumers from Kafka group lag"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="perform one observation and exit",
    )
    arguments = parser.parse_args()
    raise SystemExit(run(once=arguments.once))


if __name__ == "__main__":
    main()

import importlib.util
import os
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/autoscale-consumers.py"
SPEC = importlib.util.spec_from_file_location("autoscale_consumers", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Unable to load autoscale-consumers.py")
autoscaler_module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = autoscaler_module
SPEC.loader.exec_module(autoscaler_module)


AutoscalerConfig = autoscaler_module.AutoscalerConfig
ConsumerAutoscaler = autoscaler_module.ConsumerAutoscaler
CONSUMER_COUNT_COMMAND = autoscaler_module.CONSUMER_COUNT_COMMAND
KAFKA_LAG_COMMAND = autoscaler_module.KAFKA_LAG_COMMAND
SCALE_SCRIPT = autoscaler_module.SCALE_SCRIPT
count_running_consumers = autoscaler_module.count_running_consumers
parse_total_lag = autoscaler_module.parse_total_lag


LAG_OUTPUT = """
GROUP               TOPIC                PARTITION  CURRENT-OFFSET  LOG-END-OFFSET  LAG  CONSUMER-ID
erasmusic-analytics user-interactions.v1 0          100             150             50   consumer-a
erasmusic-analytics user-interactions.v1 1          200             325             125  consumer-b
"""


class LagParsingTests(unittest.TestCase):
    def test_total_lag_is_summed_across_partitions(self):
        self.assertEqual(parse_total_lag(LAG_OUTPUT), 175)

    def test_missing_or_non_numeric_lag_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "LAG column"):
            parse_total_lag("Consumer group does not exist")
        with self.assertRaisesRegex(ValueError, "non-numeric"):
            parse_total_lag(LAG_OUTPUT.replace("125", "-", 1))

    def test_running_consumers_are_counted_from_compose_ids(self):
        self.assertEqual(count_running_consumers("id-one\nid-two\n\n"), 2)


class AutoscalingPolicyTests(unittest.TestCase):
    def setUp(self):
        self.autoscaler = ConsumerAutoscaler(AutoscalerConfig())

    def test_high_lag_adds_one_consumer_up_to_eight(self):
        self.assertEqual(self.autoscaler.desired_consumers(5_001, 3, 100), 4)
        self.assertEqual(self.autoscaler.desired_consumers(5_001, 8, 100), 8)

    def test_cooldown_blocks_scale_up_until_thirty_seconds(self):
        self.autoscaler.state.last_scaled_at = 100

        self.assertEqual(self.autoscaler.desired_consumers(9_000, 3, 129), 3)
        self.assertEqual(self.autoscaler.desired_consumers(9_000, 3, 130), 4)

    def test_low_lag_must_remain_low_for_sixty_seconds(self):
        self.assertEqual(self.autoscaler.desired_consumers(100, 4, 100), 4)
        self.assertEqual(self.autoscaler.desired_consumers(100, 4, 159), 4)
        self.assertEqual(self.autoscaler.desired_consumers(100, 4, 160), 3)

    def test_intermediate_lag_resets_scale_down_window(self):
        self.autoscaler.desired_consumers(100, 4, 100)
        self.autoscaler.desired_consumers(1_000, 4, 150)

        self.assertEqual(self.autoscaler.desired_consumers(100, 4, 160), 4)
        self.assertEqual(self.autoscaler.state.low_lag_since, 160)

    def test_consumer_count_is_always_clamped(self):
        self.assertEqual(self.autoscaler.desired_consumers(0, 0, 100), 1)
        self.assertEqual(self.autoscaler.desired_consumers(0, 9, 100), 8)
        self.assertEqual(self.autoscaler.desired_consumers(0, 1, 200), 1)


class AutoscalerTickTests(unittest.TestCase):
    def test_tick_reads_lag_and_count_then_delegates_scaling(self):
        cases = (
            ("consumer-one\nconsumer-two\n", ("--no-deps", "3")),
            ("", ("1",)),
        )
        for running_consumers, scale_arguments in cases:
            with self.subTest(running_consumers=running_consumers):
                calls = []
                scale_command = (str(SCALE_SCRIPT), *scale_arguments)
                responses = {
                    KAFKA_LAG_COMMAND: LAG_OUTPUT.replace("50", "3000").replace("125", "3000"),
                    CONSUMER_COUNT_COMMAND: running_consumers,
                    scale_command: "scaled\n",
                }

                def command_runner(command):
                    calls.append(tuple(command))
                    return responses[tuple(command)]

                autoscaler = ConsumerAutoscaler(
                    AutoscalerConfig(), command_runner=command_runner, clock=lambda: 100
                )
                with redirect_stdout(StringIO()):
                    autoscaler.tick()

                self.assertEqual(
                    calls, [KAFKA_LAG_COMMAND, CONSUMER_COUNT_COMMAND, scale_command]
                )
                self.assertEqual(autoscaler.state.last_scaled_at, 100)

    def test_script_is_executable(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))

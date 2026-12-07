import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from analytics_consumer.models import InteractionEvent
from analytics_producer.config import ProducerConfig, parse_args
from analytics_producer.generator import (
    FaultInjectingMessageGenerator,
    RecommendationEventGenerator,
)

ROOT = Path(__file__).resolve().parents[1]


def producer_config(**overrides):
    values = {
        "kafka_bootstrap_servers": "kafka:19092",
        "topic": "user-interactions.v1",
        "events": 100,
        "events_per_second": 20.0,
        "virtual_users": 10,
        "click_probability": 0.25,
        "conversion_probability": 0.10,
        "duplicate_probability": 0.0,
        "malformed_probability": 0.0,
        "seed": 42,
    }
    values.update(overrides)
    return ProducerConfig(**values)


class ProducerConfigTests(unittest.TestCase):
    def test_default_command_generates_one_hundred_events(self):
        with patch.dict("os.environ", {}, clear=True):
            config = parse_args([])

        self.assertEqual(config.events, 100)
        self.assertEqual(config.events_per_second, 20.0)
        self.assertEqual(config.virtual_users, 10)
        self.assertEqual(config.click_probability, 0.25)
        self.assertEqual(config.conversion_probability, 0.10)
        self.assertEqual(config.duplicate_probability, 0.0)
        self.assertEqual(config.malformed_probability, 0.0)
        self.assertEqual(config.seed, 42)

    def test_cli_controls_are_parsed(self):
        config = parse_args(
            [
                "--events",
                "250",
                "--events-per-second",
                "50",
                "--virtual-users",
                "25",
                "--click-probability",
                "0.5",
                "--conversion-probability",
                "0.2",
                "--duplicate-probability",
                "0.1",
                "--malformed-probability",
                "0.05",
                "--seed",
                "7",
            ]
        )

        self.assertEqual(config.events, 250)
        self.assertEqual(config.events_per_second, 50.0)
        self.assertEqual(config.virtual_users, 25)
        self.assertEqual(config.click_probability, 0.5)
        self.assertEqual(config.conversion_probability, 0.2)
        self.assertEqual(config.duplicate_probability, 0.1)
        self.assertEqual(config.malformed_probability, 0.05)
        self.assertEqual(config.seed, 7)

    def test_invalid_counts_rates_and_probabilities_are_rejected(self):
        invalid_arguments = [
            ["--events", "0"],
            ["--events-per-second", "0"],
            ["--virtual-users", "0"],
            ["--click-probability", "1.1"],
            ["--conversion-probability", "-0.1"],
            ["--duplicate-probability", "1.1"],
            ["--malformed-probability", "-0.1"],
        ]

        for arguments in invalid_arguments:
            with (
                self.subTest(arguments=arguments),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                parse_args(arguments)


class RecommendationEventGeneratorTests(unittest.TestCase):
    def test_generator_returns_exact_requested_count_and_valid_events(self):
        generated = list(
            RecommendationEventGenerator(producer_config(events=237)).generate()
        )

        self.assertEqual(len(generated), 237)
        parsed = [InteractionEvent.model_validate(event.payload) for event in generated]
        self.assertEqual(len({event.event_id for event in parsed}), 237)
        self.assertEqual(len({event.load_test_id for event in parsed}), 1)

    def test_clicks_and_conversions_follow_their_funnel_stages(self):
        generated = RecommendationEventGenerator(
            producer_config(
                events=300,
                click_probability=1.0,
                conversion_probability=1.0,
            )
        ).generate()
        seen_stages = {}

        for generated_event in generated:
            payload = generated_event.payload
            recommendation_id = payload["recommendationId"]
            event_type = payload["eventType"]
            stages = seen_stages.setdefault(recommendation_id, [])

            if event_type == "recommendation_clicked":
                self.assertIn("recommendation_impression", stages)
            elif event_type in {"friend_request_sent", "group_joined"}:
                self.assertIn("recommendation_clicked", stages)
                expected_conversion = (
                    "friend_request_sent"
                    if payload["targetType"] == "user"
                    else "group_joined"
                )
                self.assertEqual(event_type, expected_conversion)

            stages.append(event_type)

    def test_related_events_reuse_session_and_recommendation_context(self):
        generated = list(
            RecommendationEventGenerator(
                producer_config(
                    events=90,
                    click_probability=1.0,
                    conversion_probability=1.0,
                )
            ).generate()
        )
        by_recommendation = {}
        context_fields = {
            "loadTestId",
            "sessionId",
            "userId",
            "recommendationId",
            "targetType",
            "targetId",
            "recommendationType",
            "reasonId",
            "position",
        }

        for event in generated:
            payload = event.payload
            context = {field: payload[field] for field in context_fields}
            previous = by_recommendation.setdefault(
                payload["recommendationId"], context
            )
            self.assertEqual(context, previous)

    def test_fault_injection_is_deterministic_and_keeps_exact_count(self):
        config = producer_config(
            events=200,
            duplicate_probability=0.25,
            malformed_probability=0.20,
        )
        first = list(FaultInjectingMessageGenerator(config).generate())
        second = list(FaultInjectingMessageGenerator(config).generate())

        self.assertEqual(len(first), 200)
        self.assertEqual(
            [message.category for message in first],
            [message.category for message in second],
        )
        self.assertIn("duplicate", {message.category for message in first})
        self.assertIn("malformed", {message.category for message in first})

        malformed = next(
            message for message in first if message.category == "malformed"
        )
        with self.assertRaises(json.JSONDecodeError):
            json.loads(malformed.value)


class GrafanaDashboardTests(unittest.TestCase):
    def test_dashboard_is_valid_json_and_preconfigured_for_the_demo(self):
        dashboard_path = ROOT / "grafana/dashboards/erasmusic-analytics.json"
        dashboard = json.loads(dashboard_path.read_text())

        self.assertEqual(dashboard["title"], "ErasMusic Analytics")
        self.assertEqual(dashboard["uid"], "erasmusic-analytics")
        self.assertFalse(dashboard["editable"])
        self.assertEqual(dashboard["refresh"], "5s")
        self.assertEqual(dashboard["time"], {"from": "now-15m", "to": "now"})
        self.assertEqual(len(dashboard["panels"]), 8)
        self.assertEqual(dashboard["templating"]["list"][0]["name"], "load_test_id")

        serialized = json.dumps(dashboard)
        self.assertIn("erasmusic-analytics-postgres", serialized)
        self.assertIn("$__timeFilter", serialized)

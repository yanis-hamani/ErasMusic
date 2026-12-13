import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/scale-consumers.sh"
COMPOSE_FILE = ROOT / "docker-compose.yml"


class ScaleConsumersScriptTests(unittest.TestCase):
    def run_script(self, *arguments: str):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary_path = Path(temporary_directory)
            docker_log = temporary_path / "docker.log"
            fake_docker = temporary_path / "docker"
            fake_docker.write_text(
                "#!/usr/bin/env bash\n"
                'echo "$*" >> "$DOCKER_LOG"\n'
                'if [[ "$*" == "compose ps --status running analytics-consumer" ]]; then\n'
                '  echo "erasmusic-analytics-consumer-1 running"\n'
                "fi\n"
            )
            fake_docker.chmod(0o755)
            environment = {
                **os.environ,
                "DOCKER_LOG": str(docker_log),
                "PATH": f"{temporary_path}:{os.environ['PATH']}",
            }
            result = subprocess.run(
                ["bash", str(SCRIPT), *arguments],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            invocations = (
                docker_log.read_text().splitlines() if docker_log.exists() else []
            )
            return result, invocations

    def test_valid_count_scales_and_lists_running_consumers(self):
        result, invocations = self.run_script("4")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            invocations,
            [
                "compose up -d --scale analytics-consumer=4 analytics-consumer",
                "compose ps --status running analytics-consumer",
            ],
        )
        self.assertIn("Active analytics consumers", result.stdout)
        self.assertIn("erasmusic-analytics-consumer-1 running", result.stdout)

    def test_no_deps_scales_without_starting_dependencies(self):
        result, invocations = self.run_script("--no-deps", "4")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            invocations,
            [
                "compose up -d --no-deps --scale analytics-consumer=4 analytics-consumer",
                "compose ps --status running analytics-consumer",
            ],
        )

    def test_invalid_counts_are_rejected_without_calling_docker(self):
        for arguments in (
            (),
            ("four",),
            ("0",),
            ("9",),
            ("18446744073709551617",),
            ("2", "3"),
            ("--no-deps",),
        ):
            with self.subTest(arguments=arguments):
                result, invocations = self.run_script(*arguments)

                self.assertEqual(result.returncode, 2)
                self.assertEqual(invocations, [])

    def test_script_is_executable(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))


class AnalyticsConsumerComposeTests(unittest.TestCase):
    def test_consumer_service_is_safe_to_scale(self):
        compose = COMPOSE_FILE.read_text()
        service = compose.split("  analytics-consumer:\n", 1)[1].split(
            "\n  analytics-producer:", 1
        )[0]

        self.assertIn(
            'KAFKA_CONSUMER_GROUP_ID: "${KAFKA_CONSUMER_GROUP_ID:-erasmusic-analytics}"',
            service,
        )
        self.assertIn("\n    scale: 8\n", service)
        self.assertNotIn("container_name:", service)
        self.assertNotIn("\n    ports:", service)

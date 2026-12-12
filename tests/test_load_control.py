import asyncio
import unittest
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient

from analytics_producer.runtime import ProductionProgress, ProductionResult
from load_control.config import LoadControlConfig
from load_control.main import create_app
from load_control.manager import ActiveLoadTestError, LoadTestManager
from load_control.models import LoadTestCreate, LoadTestRun, LoadTestStatus

ROOT = Path(__file__).resolve().parents[1]


class FakeLoadTestRepository:
    def __init__(self):
        self.runs = {}
        self.recovered = False

    async def close(self):
        pass

    async def recover_interrupted(self):
        self.recovered = True
        for run_id, run in list(self.runs.items()):
            if run.status in {
                LoadTestStatus.PENDING,
                LoadTestStatus.RUNNING,
                LoadTestStatus.STOPPING,
            }:
                self.runs[run_id] = run.model_copy(
                    update={
                        "status": LoadTestStatus.INTERRUPTED,
                        "finished_at": datetime.now(UTC),
                    }
                )

    async def has_active(self):
        return any(
            run.status
            in {
                LoadTestStatus.PENDING,
                LoadTestStatus.RUNNING,
                LoadTestStatus.STOPPING,
            }
            for run in self.runs.values()
        )

    async def create_run(self, run_id, request):
        now = datetime.now(UTC)
        run = LoadTestRun(
            id=run_id,
            status=LoadTestStatus.PENDING,
            requested_events=request.events,
            produced_events=0,
            stored_events=0,
            events_per_second=request.events_per_second,
            actual_events_per_second=0,
            virtual_users=request.virtual_users,
            click_probability=request.click_probability,
            conversion_probability=request.conversion_probability,
            duplicate_probability=request.duplicate_probability,
            malformed_probability=request.malformed_probability,
            seed=request.seed,
            event_counts={},
            created_at=now,
            started_at=None,
            finished_at=None,
            elapsed_seconds=0,
            error=None,
        )
        self.runs[run_id] = run
        return run

    async def mark_running(self, run_id):
        if self.runs[run_id].status == LoadTestStatus.PENDING:
            self.runs[run_id] = self.runs[run_id].model_copy(
                update={
                    "status": LoadTestStatus.RUNNING,
                    "started_at": datetime.now(UTC),
                }
            )

    async def update_progress(self, run_id, produced_events, event_counts):
        self.runs[run_id] = self.runs[run_id].model_copy(
            update={
                "produced_events": produced_events,
                "stored_events": max(
                    0,
                    produced_events
                    - event_counts.get("duplicate", 0)
                    - event_counts.get("malformed", 0),
                ),
                "event_counts": event_counts,
            }
        )

    async def mark_stopping(self, run_id):
        self.runs[run_id] = self.runs[run_id].model_copy(
            update={"status": LoadTestStatus.STOPPING}
        )

    async def finish(self, run_id, status, produced_events, event_counts, error=None):
        self.runs[run_id] = self.runs[run_id].model_copy(
            update={
                "status": status,
                "produced_events": produced_events,
                "stored_events": max(
                    0,
                    produced_events
                    - event_counts.get("duplicate", 0)
                    - event_counts.get("malformed", 0),
                ),
                "event_counts": event_counts,
                "finished_at": datetime.now(UTC),
                "elapsed_seconds": 1,
                "actual_events_per_second": produced_events,
                "error": error,
            }
        )

    async def get_run(self, run_id):
        if run_id not in self.runs:
            raise KeyError(run_id)
        return self.runs[run_id]

    async def list_runs(self, limit=20):
        return list(reversed(list(self.runs.values())))[:limit]


CONFIG = LoadControlConfig(
    kafka_bootstrap_servers="kafka:19092",
    kafka_topic="user-interactions.v1",
    postgres_host="analytics-postgres",
    postgres_port=5432,
    postgres_user="analytics_user",
    postgres_password="password",
    postgres_database="analytics",
)


async def completed_runner(config, **kwargs):
    callback = kwargs["progress_callback"]
    await callback(
        ProductionProgress(
            acknowledged_events=config.events,
            event_counts={"recommendation_impression": config.events},
            elapsed_seconds=1,
        )
    )
    return ProductionResult(
        load_test_id=kwargs["load_test_id"],
        acknowledged_events=config.events,
        event_counts={"recommendation_impression": config.events},
        elapsed_seconds=1,
        stopped=False,
    )


async def stoppable_runner(config, **kwargs):
    stop_event = kwargs["stop_event"]
    await stop_event.wait()
    return ProductionResult(
        load_test_id=kwargs["load_test_id"],
        acknowledged_events=3,
        event_counts={"recommendation_impression": 3},
        elapsed_seconds=1,
        stopped=True,
    )


class LoadTestManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_run_persists_progress_and_final_status(self):
        repository = FakeLoadTestRepository()
        manager = LoadTestManager(repository, CONFIG, completed_runner)
        await manager.startup()

        run = await manager.start(LoadTestCreate(events=25))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        completed = await manager.get(run.id)

        self.assertTrue(repository.recovered)
        self.assertEqual(completed.status, LoadTestStatus.COMPLETED)
        self.assertEqual(completed.produced_events, 25)

    async def test_only_one_run_can_be_active_and_stop_drains(self):
        repository = FakeLoadTestRepository()
        manager = LoadTestManager(repository, CONFIG, stoppable_runner)
        await manager.startup()
        run = await manager.start(LoadTestCreate(events=100))
        await asyncio.sleep(0)

        with self.assertRaises(ActiveLoadTestError):
            await manager.start(LoadTestCreate(events=100))

        stopping = await manager.stop(run.id)
        self.assertEqual(stopping.status, LoadTestStatus.STOPPING)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        stopped = await manager.get(run.id)
        self.assertEqual(stopped.status, LoadTestStatus.STOPPED)
        self.assertEqual(stopped.produced_events, 3)

    async def test_immediate_stop_does_not_revert_to_running(self):
        repository = FakeLoadTestRepository()
        manager = LoadTestManager(repository, CONFIG, stoppable_runner)
        await manager.startup()

        run = await manager.start(LoadTestCreate(events=100))
        stopping = await manager.stop(run.id)
        self.assertEqual(stopping.status, LoadTestStatus.STOPPING)

        await asyncio.sleep(0)
        await asyncio.sleep(0)
        stopped = await manager.get(run.id)
        self.assertEqual(stopped.status, LoadTestStatus.STOPPED)


class LoadControlApiTests(unittest.TestCase):
    def test_frontend_validation_conflict_and_stop_routes(self):
        repository = FakeLoadTestRepository()

        async def repository_factory(config):
            return repository

        application = create_app(repository_factory, stoppable_runner)
        with TestClient(application) as client:
            frontend = client.get("/")
            self.assertEqual(frontend.status_code, 200)
            self.assertIn("ErasMusic Load Lab", frontend.text)

            invalid = client.post("/api/load-tests", json={"events": 0})
            self.assertEqual(invalid.status_code, 422)

            created = client.post("/api/load-tests", json={"events": 100})
            self.assertEqual(created.status_code, 202)
            run_id = UUID(created.json()["id"])

            conflict = client.post("/api/load-tests", json={"events": 100})
            self.assertEqual(conflict.status_code, 409)

            stopped = client.post(f"/api/load-tests/{run_id}/stop")
            self.assertEqual(stopped.status_code, 200)
            self.assertEqual(stopped.json()["status"], "stopping")

    def test_migration_and_static_assets_are_present(self):
        migration = ROOT / "scripts/analytics-migrations/1-load-test-runs.sql"
        self.assertIn(
            "CREATE TABLE IF NOT EXISTS load_test_runs", migration.read_text()
        )
        app_javascript = (ROOT / "load_control/static/app.js").read_text()
        self.assertIn("run.startedAt || run.createdAt", app_javascript)
        self.assertIn("finishedAt + 60_000", app_javascript)
        self.assertIn("grafanaUrl(run)", app_javascript)
        self.assertNotIn("grafanaUrl(run.id)", app_javascript)
        self.assertTrue((ROOT / "load_control/static/styles.css").is_file())

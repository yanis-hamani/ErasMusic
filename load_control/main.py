from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.staticfiles import StaticFiles

from analytics_producer.runtime import produce_events
from load_control.config import LoadControlConfig
from load_control.manager import (
    ActiveLoadTestError,
    LoadTestManager,
    LoadTestNotFoundError,
    LoadTestNotRunningError,
    ProductionRunner,
)
from load_control.models import LoadTestCreate, LoadTestList, LoadTestRun
from load_control.repository import LoadTestRepository

RepositoryFactory = Callable[[LoadControlConfig], Awaitable[LoadTestRepository]]
STATIC_DIRECTORY = Path(__file__).parent / "static"


def create_app(
    repository_factory: RepositoryFactory = LoadTestRepository.create,
    production_runner: ProductionRunner = produce_events,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = LoadControlConfig.from_env()
        repository = await repository_factory(config)
        manager = LoadTestManager(repository, config, production_runner)
        await manager.startup()
        app.state.repository = repository
        app.state.manager = manager
        yield
        await manager.shutdown()
        await repository.close()

    application = FastAPI(
        title="ErasMusic Load Control",
        version="1.0.0",
        lifespan=lifespan,
    )

    def manager(request: Request) -> LoadTestManager:
        return request.app.state.manager

    @application.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "healthy"}

    @application.post(
        "/api/load-tests",
        response_model=LoadTestRun,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def start_load_test(payload: LoadTestCreate, request: Request) -> LoadTestRun:
        try:
            return await manager(request).start(payload)
        except ActiveLoadTestError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @application.get("/api/load-tests", response_model=LoadTestList)
    async def list_load_tests(
        request: Request, limit: int = Query(default=20, ge=1, le=100)
    ) -> LoadTestList:
        return LoadTestList(runs=await manager(request).list(limit))

    @application.get("/api/load-tests/{run_id}", response_model=LoadTestRun)
    async def get_load_test(run_id: UUID, request: Request) -> LoadTestRun:
        try:
            return await manager(request).get(run_id)
        except LoadTestNotFoundError as error:
            raise HTTPException(
                status_code=404, detail="Load test not found"
            ) from error

    @application.post("/api/load-tests/{run_id}/stop", response_model=LoadTestRun)
    async def stop_load_test(run_id: UUID, request: Request) -> LoadTestRun:
        try:
            return await manager(request).stop(run_id)
        except LoadTestNotFoundError as error:
            raise HTTPException(
                status_code=404, detail="Load test not found"
            ) from error
        except LoadTestNotRunningError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    application.mount(
        "/",
        StaticFiles(directory=STATIC_DIRECTORY, html=True),
        name="frontend",
    )
    return application


app = create_app()

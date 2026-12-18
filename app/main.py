from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import router
from app.budget import BudgetService
from app.config import load_config
from app.logging_setup import setup_logging
from app.observability import instrument_app, metrics_payload, setup_tracing
from app.providers.registry import build_registry
from app.rate_limit import TeamRateLimiter
from app.settings import get_settings
from app.stores import build_backend

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_level)
    setup_tracing(settings)
    config = load_config(settings.config_path)
    backend = build_backend(settings.redis_url)
    registry = build_registry(settings)
    app.state.settings = settings
    app.state.config = config
    app.state.backend = backend
    app.state.registry = registry
    app.state.rate_limiter = TeamRateLimiter(backend)
    app.state.budgets = BudgetService(backend)
    try:
        yield
    finally:
        await registry.aclose()
        await backend.close()


def create_app() -> FastAPI:
    app = FastAPI(
        title="RateBudget",
        description="LLM gateway with per-team budgets, Redis rate limits, and provider failover.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(router)

    @app.get("/metrics")
    async def metrics() -> Response:
        payload, content_type = metrics_payload()
        return Response(content=payload, media_type=content_type)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

    instrument_app(app)
    return app


app = create_app()

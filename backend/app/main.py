"""FastAPI application entrypoint for operator web surfaces."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.background_jobs import get_default_background_job_runner
from app.web.routes import build_control_panel_router


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Own long-lived app resources."""
    get_default_background_job_runner()
    try:
        yield
    finally:
        get_default_background_job_runner().shutdown(wait=False)


def create_app() -> FastAPI:
    """Create the FastAPI application."""
    app = FastAPI(
        title="Pickleball Simulation Control Panel",
        lifespan=_lifespan,
    )
    app.include_router(build_control_panel_router())
    app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")), name="static")
    return app


app = create_app()

"""HTTP entry point for ReconcileX."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.config import get_settings
from app.database import SessionLocal
from app.provider_poller import ProviderSyncPoller
from app.schemas import ProviderPollingHealthResponse
from app.routers import auth, dashboard, exports, providers, runs, workspaces

settings = get_settings()


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Start at most one sync poller for this application process."""
    poller = None
    application.state.provider_sync_poller = None
    if settings.provider_sync_interval_seconds > 0:
        poller = ProviderSyncPoller(SessionLocal, settings.provider_sync_interval_seconds)
        application.state.provider_sync_poller = poller
        poller.start()
    try:
        yield
    finally:
        if poller is not None:
            poller.stop()
        application.state.provider_sync_poller = None


class HealthResponse(BaseModel):
    """Public health response for local orchestration and monitoring."""

    status: str


app = FastAPI(
    title="ReconcileX API",
    version="0.1.0",
    description="REST API for transaction reconciliation workspaces.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(providers.router, prefix="/api/v1")
app.include_router(runs.router, prefix="/api/v1")
app.include_router(dashboard.router, prefix="/api/v1")
app.include_router(exports.router, prefix="/api/v1")
app.include_router(workspaces.router, prefix="/api/v1")


@app.get("/api/v1/health", response_model=HealthResponse, tags=["system"])
async def health_check() -> HealthResponse:
    """Report whether the HTTP service is running."""
    return HealthResponse(status="ok")


@app.get(
    "/api/v1/health/providers",
    response_model=ProviderPollingHealthResponse,
    tags=["system"],
)
async def provider_polling_health(request: Request) -> ProviderPollingHealthResponse:
    """Expose aggregate worker health without provider identifiers or credentials."""
    poller = getattr(request.app.state, "provider_sync_poller", None)
    if poller is None:
        return ProviderPollingHealthResponse(
            enabled=False,
            running=False,
            interval_seconds=0,
            cycles_started=0,
            cycles_completed=0,
            provider_attempts=0,
            successful_syncs=0,
            failed_syncs=0,
            cycle_errors=0,
            last_cycle_started_at=None,
            last_cycle_finished_at=None,
        )
    return ProviderPollingHealthResponse(**poller.snapshot())


"""HTTP entry point for ReconcileX."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.config import get_settings
from app.database import SessionLocal
from app.provider_poller import ProviderSyncPoller
from app.routers import auth, dashboard, exports, providers, runs, workspaces

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Start at most one sync poller for this application process."""
    poller = None
    if settings.provider_sync_interval_seconds > 0:
        poller = ProviderSyncPoller(SessionLocal, settings.provider_sync_interval_seconds)
        poller.start()
    try:
        yield
    finally:
        if poller is not None:
            poller.stop()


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


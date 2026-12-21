"""Single in-process worker for periodic provider synchronization."""

from __future__ import annotations

from collections.abc import Callable
from threading import Event, Thread

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ProviderConnection
from app.provider_sync import sync_provider

SessionFactory = Callable[[], Session]


class ProviderSyncPoller:
    """Poll active provider connections serially and retry on the next interval."""

    def __init__(self, session_factory: SessionFactory, interval_seconds: int) -> None:
        if interval_seconds < 1:
            raise ValueError("Polling interval must be at least one second.")
        self.session_factory = session_factory
        self.interval_seconds = interval_seconds
        self._stop = Event()
        self._thread: Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = Thread(target=self._run, name="provider-sync-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1, self.interval_seconds + 1))
            self._thread = None

    def run_once(self) -> int:
        """Synchronize each active connection once; failed connections retry next pass."""
        session = self.session_factory()
        completed = 0
        try:
            providers = session.scalars(
                select(ProviderConnection)
                .where(ProviderConnection.is_active.is_(True))
                .order_by(ProviderConnection.created_at, ProviderConnection.id)
            ).all()
            for provider in providers:
                try:
                    sync_provider(session, provider)
                    session.commit()
                    completed += 1
                except Exception:
                    session.rollback()
        finally:
            session.close()
        return completed

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            try:
                self.run_once()
            except Exception:
                # Keep the worker alive so transient database failures retry next cycle.
                continue


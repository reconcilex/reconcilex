"""Single in-process worker for periodic provider synchronization."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from threading import Event, Lock, Thread

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ProviderConnection
from app.models import SyncStatus
from app.observability import log_event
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
        self._metrics_lock = Lock()
        self._metrics = {
            "cycles_started": 0,
            "cycles_completed": 0,
            "provider_attempts": 0,
            "successful_syncs": 0,
            "failed_syncs": 0,
            "cycle_errors": 0,
            "last_cycle_started_at": None,
            "last_cycle_finished_at": None,
        }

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
        cycle_started = datetime.now(timezone.utc)
        with self._metrics_lock:
            self._metrics["cycles_started"] += 1
            self._metrics["last_cycle_started_at"] = cycle_started.isoformat()
        session: Session | None = None
        completed = 0
        attempted = 0
        failed = 0
        cycle_error = False
        try:
            session = self.session_factory()
            providers = session.scalars(
                select(ProviderConnection)
                .where(ProviderConnection.is_active.is_(True))
                .order_by(ProviderConnection.created_at, ProviderConnection.id)
            ).all()
            for provider in providers:
                attempted += 1
                try:
                    result = sync_provider(session, provider)
                    session.commit()
                    completed += 1
                    if result.status is SyncStatus.SUCCEEDED:
                        with self._metrics_lock:
                            self._metrics["successful_syncs"] += 1
                    else:
                        failed += 1
                        with self._metrics_lock:
                            self._metrics["failed_syncs"] += 1
                except Exception:
                    session.rollback()
                    failed += 1
                    with self._metrics_lock:
                        self._metrics["failed_syncs"] += 1
        except Exception:
            cycle_error = True
            raise
        finally:
            if session is not None:
                session.close()
            cycle_finished = datetime.now(timezone.utc)
            with self._metrics_lock:
                self._metrics["cycles_completed"] += 1
                self._metrics["provider_attempts"] += attempted
                self._metrics["cycle_errors"] += int(cycle_error)
                self._metrics["last_cycle_finished_at"] = cycle_finished.isoformat()
            log_event(
                "provider_sync.poll_cycle_finished" if not cycle_error else "provider_sync.poll_cycle_failed",
                provider_attempts=attempted,
                failed_syncs=failed,
                duration_ms=int((cycle_finished - cycle_started).total_seconds() * 1000),
            )
        return completed

    def snapshot(self) -> dict[str, object]:
        """Return process-level polling metrics without provider or credential data."""
        with self._metrics_lock:
            metrics = dict(self._metrics)
        metrics.update({
            "enabled": True,
            "running": bool(self._thread and self._thread.is_alive()),
            "interval_seconds": self.interval_seconds,
        })
        return metrics

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            try:
                self.run_once()
            except Exception:
                # Keep the worker alive so transient database failures retry next cycle.
                continue


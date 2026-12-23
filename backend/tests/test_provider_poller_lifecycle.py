"""Application lifecycle coverage for the provider polling worker."""

import asyncio
from types import SimpleNamespace

from app import main


def test_app_lifespan_starts_and_stops_provider_poller(monkeypatch) -> None:
    calls: list[str] = []

    class FakePoller:
        def __init__(self, session_factory, interval_seconds: int) -> None:
            assert session_factory is main.SessionLocal
            assert interval_seconds == 42

        def start(self) -> None:
            calls.append("start")

        def stop(self) -> None:
            calls.append("stop")

    monkeypatch.setattr(main, "settings", SimpleNamespace(provider_sync_interval_seconds=42))
    monkeypatch.setattr(main, "ProviderSyncPoller", FakePoller)

    async def exercise_lifespan() -> None:
        async with main.app.router.lifespan_context(main.app):
            assert calls == ["start"]

    asyncio.run(exercise_lifespan())

    assert calls == ["start", "stop"]


def test_app_lifespan_does_not_start_disabled_poller(monkeypatch) -> None:
    monkeypatch.setattr(main, "settings", SimpleNamespace(provider_sync_interval_seconds=0))

    class UnexpectedPoller:
        def __init__(self, *_args, **_kwargs) -> None:
            raise AssertionError("Disabled polling must not create a worker.")

    monkeypatch.setattr(main, "ProviderSyncPoller", UnexpectedPoller)

    async def exercise_lifespan() -> None:
        async with main.app.router.lifespan_context(main.app):
            pass

    asyncio.run(exercise_lifespan())

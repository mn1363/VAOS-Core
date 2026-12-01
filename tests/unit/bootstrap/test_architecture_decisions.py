from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from src.bootstrap.architecture_decisions import (
    ArchitectureDecisionOutboxWorker,
    build_architecture_decision_outbox_runtime,
    build_architecture_decision_outbox_runtime_from_config,
)


class _Processor:
    def __init__(self) -> None:
        self.calls = 0
        self.called = asyncio.Event()
        self.release = asyncio.Event()

    async def process_once(self) -> None:
        self.calls += 1
        self.called.set()
        await self.release.wait()


@pytest.mark.asyncio
async def test_worker_starts_once_and_stops_after_current_cycle() -> None:
    processor = _Processor()
    worker = ArchitectureDecisionOutboxWorker(processor, poll_interval_seconds=60)

    await worker.start()
    await asyncio.wait_for(processor.called.wait(), timeout=1)
    await worker.start()
    assert processor.calls == 1

    processor.release.set()
    await worker.stop()
    assert processor.calls == 1


@pytest.mark.asyncio
async def test_worker_can_restart_after_stop() -> None:
    processor = _Processor()
    worker = ArchitectureDecisionOutboxWorker(processor, poll_interval_seconds=60)

    await worker.start()
    await asyncio.wait_for(processor.called.wait(), timeout=1)
    processor.release.set()
    await worker.stop()

    processor.called.clear()
    processor.release.clear()
    await worker.start()
    await asyncio.wait_for(processor.called.wait(), timeout=1)
    assert processor.calls == 2
    processor.release.set()
    await worker.stop()


def test_worker_rejects_non_positive_poll_interval() -> None:
    with pytest.raises(ValueError, match="poll_interval_seconds must be positive"):
        ArchitectureDecisionOutboxWorker(_Processor(), poll_interval_seconds=0)


def test_runtime_factory_registers_outbox_worker() -> None:
    class _Store:
        async def claim_due(self, **kwargs):
            return []

        async def mark_processed(self, *args, **kwargs):
            return None

        async def mark_failed(self, *args, **kwargs):
            return None

        async def counts(self):
            return {}

    class _Projector:
        async def project_accepted(self, *args, **kwargs):
            return None

        async def project_revocation(self, *args, **kwargs):
            return None

        async def project_replacement(self, *args, **kwargs):
            return None

    runtime = build_architecture_decision_outbox_runtime(
        _Store(), _Projector(), poll_interval_seconds=60
    )
    assert len(runtime.services) == 1
    assert isinstance(runtime.services[0], ArchitectureDecisionOutboxWorker)


@pytest.mark.asyncio
async def test_config_factory_connects_sqlite_outbox_runtime_and_resource(
    tmp_path: Path,
) -> None:
    from src.core.config import AppConfig

    config = AppConfig(
        raw={
            "storage": {
                "backend": "sqlite",
                "sqlite": {"path": str(tmp_path / "runtime.db")},
            }
        }
    )

    runtime, resource = await build_architecture_decision_outbox_runtime_from_config(config)

    assert len(runtime.services) == 1
    assert isinstance(runtime.services[0], ArchitectureDecisionOutboxWorker)
    assert resource is not None
    await runtime.start()
    await asyncio.sleep(0.02)
    await runtime.stop()
    await resource.aclose()


@pytest.mark.asyncio
async def test_config_factory_skips_worker_for_filesystem_backend() -> None:
    from src.core.config import AppConfig

    runtime, resource = await build_architecture_decision_outbox_runtime_from_config(
        AppConfig(raw={"storage": {"backend": "filesystem"}})
    )

    assert runtime.services == ()
    assert resource is None

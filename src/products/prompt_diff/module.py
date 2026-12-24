"""Connects the parts of prompt diff and hands them to the service."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import build_router
from .application.comparisons import RUN_JOB, Comparisons
from .application.running import PRODUCT, Running
from .infrastructure.patterns import ChildProcessPatterns
from .infrastructure.store import PostgresComparisonUnits

EXAMPLE = Path(__file__).parent / "data" / "example.json"


def load_example() -> dict[str, Any]:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def create(services: Services) -> ProductModule:
    units = PostgresComparisonUnits(services.database)
    running = Running(units, services.model, ChildProcessPatterns())

    async def run(job: Job) -> None:
        await running.run(*_target(job), job.payload["step"])

    async def run_failed(job: Job) -> None:
        await running.give_up(*_target(job), job.payload["step"])

    return ProductModule(
        slug=PRODUCT,
        name="Prompt diff",
        summary="Run an old and a new prompt over the same cases and see what the change broke.",
        router=build_router(Comparisons(units), load_example()),
        jobs={RUN_JOB: run},
        failed_jobs={RUN_JOB: run_failed},
    )


def _target(job: Job) -> tuple[UUID, UUID]:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id, UUID(job.payload["comparison_id"])

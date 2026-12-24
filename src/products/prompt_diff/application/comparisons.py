"""Starting, reading and deleting comparisons."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import UUID

from foundation.domain.errors import Conflict, LimitReached, NotFound
from foundation.domain.plans import PLANS
from products.prompt_diff.domain.comparisons import Comparison, ComparisonInfo, Inputs, StoredSample
from products.prompt_diff.domain.intake import Request, prepare
from products.prompt_diff.domain.prompts import Case
from products.prompt_diff.domain.report import to_markdown

from .ports import ComparisonUnits

RUN_JOB = "prompt_diff.run"
STORAGE_ITEM = 50_000  # Characters that count as one item of a plan's storage.
MAX_SHOWN = 40
NOT_FOUND = "There is no such comparison."


@dataclass(frozen=True)
class CaseDetail:
    case: Case
    samples: list[StoredSample]


class Comparisons:
    def __init__(self, units: ComparisonUnits):
        self._units = units

    async def start(self, org_id: UUID, request: Request, actor: str) -> Comparison:
        draft = await asyncio.to_thread(prepare, request)
        async with self._units(org_id) as unit:
            await unit.store.lock_storage()
            limit = PLANS[await unit.store.plan()].storage_items * STORAGE_ITEM
            if await unit.store.characters() + draft.characters > limit:
                raise LimitReached(f"Your plan keeps {limit // 1_000_000} MB of comparisons. Delete some or upgrade.")
            comparison_id = await unit.store.add(draft, actor)
            await unit.jobs.add(RUN_JOB, {"comparison_id": str(comparison_id), "step": 1}, org_id)
        return await self.get(org_id, comparison_id)

    async def get(self, org_id: UUID, comparison_id: UUID) -> Comparison:
        async with self._units(org_id) as unit:
            comparison = await unit.store.get(comparison_id)
        if comparison is None:
            raise NotFound(NOT_FOUND)
        return comparison

    async def inputs(self, org_id: UUID, comparison_id: UUID) -> Inputs:
        async with self._units(org_id) as unit:
            inputs = await unit.store.inputs(comparison_id)
        if inputs is None:
            raise NotFound(NOT_FOUND)
        return inputs

    async def page(self, org_id: UUID, before: UUID | None, limit: int) -> list[ComparisonInfo]:
        async with self._units(org_id) as unit:
            return await unit.store.page(before, limit)

    async def case(self, org_id: UUID, comparison_id: UUID, position: int) -> CaseDetail:
        """A case with its first outputs, to see what really changed."""
        cases = (await self.inputs(org_id, comparison_id)).parsed_cases()
        if position >= len(cases):
            raise NotFound("There is no such case.")
        async with self._units(org_id) as unit:
            return CaseDetail(cases[position], await unit.store.samples(comparison_id, position, MAX_SHOWN))

    async def report(self, org_id: UUID, comparison_id: UUID) -> str:
        comparison = await self.get(org_id, comparison_id)
        if comparison.result is None:
            raise Conflict("This comparison has no result yet.")
        return to_markdown(comparison.name, comparison.result)

    async def delete(self, org_id: UUID, comparison_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete(comparison_id):
                raise NotFound(NOT_FOUND)

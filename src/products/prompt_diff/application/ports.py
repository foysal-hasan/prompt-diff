"""What the product needs from outside. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.prompt_diff.domain.assertions import Verdict
from products.prompt_diff.domain.comparisons import Comparison, ComparisonInfo, Draft, Inputs, StoredSample


class Patterns(Protocol):
    async def search(self, pairs: Collection[tuple[str, str]]) -> dict[tuple[str, str], bool | None]:
        """Whether each pattern is found in its text. None when the search took too long."""


class ComparisonStore(Protocol):
    async def plan(self) -> str: ...
    async def lock_storage(self) -> None: ...
    async def characters(self) -> int:
        """The size of all saved comparisons."""

    async def add(self, draft: Draft, actor: str) -> UUID: ...
    async def get(self, comparison_id: UUID) -> Comparison | None: ...
    async def inputs(self, comparison_id: UUID) -> Inputs | None: ...
    async def page(self, before: UUID | None, limit: int) -> list[ComparisonInfo]: ...
    async def delete(self, comparison_id: UUID) -> bool: ...

    async def next_step(self, comparison_id: UUID, step: int) -> bool:
        """Only if `step` is the current one, so a repeated job cannot start a second row of jobs."""

    async def finish(
        self, comparison_id: UUID, step: int, result: Mapping[str, Any], counts: Mapping[str, int]
    ) -> bool:
        """Only if this step is still the current one."""

    async def fail(self, comparison_id: UUID, step: int, error: str) -> bool:
        """Only if this step is still the current one."""

    async def waiting_samples(self, comparison_id: UUID, limit: int) -> list[StoredSample]: ...
    async def samples(
        self, comparison_id: UUID, case: int | None = None, limit: int = 10_000
    ) -> list[StoredSample]: ...
    async def save_output(self, sample_id: UUID, output: str) -> bool: ...
    async def save_verdicts(self, sample_id: UUID, verdicts: Sequence[Verdict]) -> None: ...
    async def finish_sample(self, sample_id: UUID, problem: str | None = None) -> None:
        """A problem is the reason for a missing output, or for missing verdicts when there is an output."""

    async def finish_all_samples(self, comparison_id: UUID, problem: str) -> None: ...


class ComparisonUnit(Protocol):
    @property
    def store(self) -> ComparisonStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class ComparisonUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[ComparisonUnit]: ...

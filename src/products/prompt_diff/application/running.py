"""The background work of a comparison: a few AI calls per job, then one job that scores everything.
Every output and verdict is saved as soon as it arrives, so a job that stops never pays for a call twice."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from foundation.application.ports import LanguageModel
from foundation.domain.errors import LimitReached, Unavailable
from foundation.domain.redaction import SHAPES, redact
from products.prompt_diff.domain.assertions import JUDGE_INSTRUCTIONS, PATTERNS, Verdict, judge_prompt
from products.prompt_diff.domain.compare import STATUSES, Sample, compare
from products.prompt_diff.domain.comparisons import Comparison, Inputs, Kind, Status, StoredSample, Which
from products.prompt_diff.domain.prompts import Case, Prompt, text_diff

from .comparisons import RUN_JOB
from .ports import ComparisonUnits, Patterns

PRODUCT = "prompt-diff"
SAMPLES_AT_ONCE = 8
CALLS_AT_ONCE = 4


class Answer(BaseModel):
    output: str = Field(description="Your complete answer, exactly as you would send it")


@dataclass(frozen=True)
class _Work:
    org_id: UUID
    plan: str
    comparison: Comparison
    cases: Sequence[Case]
    prompts: Mapping[Which, Prompt] | None


class Running:
    def __init__(self, units: ComparisonUnits, model: LanguageModel, patterns: Patterns):
        self._units, self._model, self._patterns = units, model, patterns

    async def run(self, org_id: UUID, comparison_id: UUID, step: int) -> None:
        async with self._units(org_id) as unit:
            comparison, inputs = await unit.store.get(comparison_id), await unit.store.inputs(comparison_id)
            if comparison is None or inputs is None or not _is_current(comparison, step):
                return
            plan = await unit.store.plan()
            waiting = await unit.store.waiting_samples(comparison_id, SAMPLES_AT_ONCE)
        if not waiting:
            await self._score(org_id, comparison, inputs)
            return
        work = _Work(org_id, plan, comparison, inputs.parsed_cases(), inputs.prompts())
        try:
            await self._fill_all(work, waiting)
        except LimitReached as e:  # The other calls would be refused too.
            async with self._units(org_id) as unit:
                await unit.store.finish_all_samples(comparison_id, e.message)
        async with self._units(org_id) as unit:
            if await unit.store.next_step(comparison_id, step):
                await unit.jobs.add(RUN_JOB, {"comparison_id": str(comparison_id), "step": step + 1}, org_id)

    async def give_up(self, org_id: UUID, comparison_id: UUID, step: int) -> None:
        async with self._units(org_id) as unit:
            await unit.store.fail(comparison_id, step, "The app failed while working on this comparison.")

    async def _fill_all(self, work: _Work, waiting: Sequence[StoredSample]) -> None:
        free = asyncio.Semaphore(CALLS_AT_ONCE)

        async def fill(stored: StoredSample) -> None:
            async with free:
                await self._fill(work, stored)

        # Calls that are under way finish and are saved, because they are paid for.
        results = await asyncio.gather(*(fill(s) for s in waiting), return_exceptions=True)
        errors = [r for r in results if isinstance(r, BaseException)]
        for error in sorted(errors, key=lambda e: isinstance(e, LimitReached)):
            raise error

    async def _fill(self, work: _Work, stored: StoredSample) -> None:
        problem = None
        try:
            output = stored.sample.output
            if output is None:
                output = await self._generate(work, stored)
            if work.comparison.judge:
                await self._judge(work, stored, output)
        except Unavailable as e:
            problem = e.message
        async with self._units(work.org_id) as unit:
            await unit.store.finish_sample(stored.id, problem)

    async def _generate(self, work: _Work, stored: StoredSample) -> str:
        if work.prompts is None:
            raise ValueError("a generated comparison needs prompts")
        system, user = work.prompts[stored.side].render(work.cases[stored.case])
        answer = await self._ask(work, system, user, Answer)
        output = redact(answer.output.replace("\0", "\ufffd"), SHAPES)[0]
        async with self._units(work.org_id) as unit:
            await unit.store.save_output(stored.id, output)
        return output

    async def _judge(self, work: _Work, stored: StoredSample, output: str) -> None:
        verdicts = list(stored.sample.verdicts)
        for check in work.cases[stored.case].judges[len(verdicts) :]:
            verdicts.append(await self._ask(work, JUDGE_INSTRUCTIONS, judge_prompt(check, output), Verdict))
            async with self._units(work.org_id) as unit:
                await unit.store.save_verdicts(stored.id, verdicts)

    async def _ask[T: BaseModel](self, work: _Work, system: str, prompt: str, schema: type[T]) -> T:
        return await self._model.structured(
            org_id=work.org_id, plan=work.plan, product=PRODUCT, system=system, prompt=prompt, schema=schema
        )

    async def _score(self, org_id: UUID, comparison: Comparison, inputs: Inputs) -> None:
        async with self._units(org_id) as unit:
            samples = await unit.store.samples(comparison.id)
        if comparison.kind is Kind.GENERATED and all(s.sample.output is None for s in samples):
            error = samples[0].sample.error or "The AI gave no output."
            async with self._units(org_id) as unit:
                await unit.store.fail(comparison.id, comparison.step, error)
            return
        cases = inputs.parsed_cases()
        found = await self._patterns.search(_pattern_pairs(cases, samples))
        result, counts = await asyncio.to_thread(_compare_all, comparison.kind, inputs, cases, samples, found)
        async with self._units(org_id) as unit:
            await unit.store.finish(comparison.id, comparison.step, result, counts)


def _is_current(comparison: Comparison, step: int) -> bool:
    return comparison.status is Status.WORKING and comparison.step == step


def _pattern_pairs(cases: Sequence[Case], samples: Sequence[StoredSample]) -> list[tuple[str, str]]:
    pairs = {
        (check["value"], s.sample.output): None
        for s in samples if s.sample.output is not None
        for check in cases[s.case].assertions if check["type"] in PATTERNS
    }
    return list(pairs)


def _compare_all(
    kind: Kind, inputs: Inputs, cases: Sequence[Case], samples: Sequence[StoredSample],
    found: Mapping[tuple[str, str], bool | None],
) -> tuple[dict[str, Any], dict[str, int]]:
    outputs: dict[Which, dict[str, list[Sample]]] = {side: {} for side in Which}
    for s in samples:
        outputs[s.side].setdefault(cases[s.case].id, []).append(s.sample)
    prompts = inputs.prompts()
    report = compare(
        [] if kind is Kind.TEXT else cases, outputs[Which.OLD], outputs[Which.NEW], lambda p, text: found[p, text]
    )
    text = text_diff(prompts[Which.OLD], prompts[Which.NEW], cases) if prompts else None
    return asdict(report) | {"text": text}, {status: report.count(status) for status in STATUSES}

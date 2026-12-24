"""Comparisons in Postgres. Row-level security limits every query to one organization, and every query names it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.prompt_diff.domain.assertions import Verdict
from products.prompt_diff.domain.compare import Sample
from products.prompt_diff.domain.comparisons import (
    Comparison,
    ComparisonInfo,
    Draft,
    Inputs,
    Kind,
    Status,
    StoredSample,
    Which,
)

INFO = """c.id, c.name, c.kind, c.status, jsonb_array_length(c.cases) AS cases, c.regressed, c.fixed, c.undecided,
    c.created_by, c.created_at"""
SAMPLE = "id, side, case_number, number, output, error, verdicts, judge_error"


class PostgresComparisons(OrganizationStore):
    async def lock_storage(self) -> None:
        await self._one("SELECT pg_advisory_xact_lock(hashtextextended('prompt_diff:' || %(org)s::text, 0))")

    async def characters(self) -> int:
        row = await self._one(
            "SELECT coalesce(sum(characters), 0)::bigint AS n FROM prompt_diff_comparisons WHERE org_id = %(org)s"
        )
        return row["n"] if row else 0

    async def add(self, draft: Draft, actor: str) -> UUID:
        inputs = draft.inputs
        row = await self._one(
            """INSERT INTO prompt_diff_comparisons (org_id, name, kind, judge, old_prompt, new_prompt,
                 default_assertions, cases, characters, redacted, created_by)
               VALUES (%(org)s, %(name)s, %(kind)s, %(judge)s, %(old)s, %(new)s, %(defaults)s, %(cases)s,
                 %(characters)s, %(redacted)s, %(actor)s) RETURNING id""",
            name=draft.name, kind=draft.kind.value, judge=draft.judge, old=inputs.old_prompt, new=inputs.new_prompt,
            defaults=Jsonb(list(inputs.default_assertions)), cases=Jsonb(list(inputs.cases)),
            characters=draft.characters, redacted=draft.redacted, actor=actor,
        )
        assert row is not None  # noqa: S101
        cases = inputs.parsed_cases()
        await self._changed(
            """INSERT INTO prompt_diff_samples (org_id, comparison_id, side, case_number, number, output, error, done)
               SELECT %(org)s, %(id)s, * FROM unnest(%(sides)s::text[], %(cases)s::int[], %(numbers)s::int[],
                 %(outputs)s::text[], %(errors)s::text[], %(done)s::boolean[])""",
            id=row["id"], sides=[s.side.value for s in draft.samples], cases=[s.case for s in draft.samples],
            numbers=[s.number for s in draft.samples], outputs=[s.output for s in draft.samples],
            errors=[s.error for s in draft.samples],
            done=[
                s.error is not None or (s.output is not None and not (draft.judge and cases[s.case].judges))
                for s in draft.samples
            ],
        )
        return row["id"]

    async def get(self, comparison_id: UUID) -> Comparison | None:
        row = await self._one(
            f"""SELECT {INFO}, c.judge, c.step, c.redacted, c.error, c.result, s.samples, s.done
                FROM prompt_diff_comparisons c, LATERAL (
                  SELECT count(*) AS samples, count(*) FILTER (WHERE done) AS done FROM prompt_diff_samples
                  WHERE org_id = %(org)s AND comparison_id = c.id) s
                WHERE c.org_id = %(org)s AND c.id = %(id)s""",  # noqa: S608
            id=comparison_id,
        )
        return Comparison(**_typed(row)) if row else None

    async def inputs(self, comparison_id: UUID) -> Inputs | None:
        row = await self._one(
            """SELECT old_prompt, new_prompt, default_assertions, cases FROM prompt_diff_comparisons
               WHERE org_id = %(org)s AND id = %(id)s""",
            id=comparison_id,
        )
        return Inputs(**row) if row else None

    async def page(self, before: UUID | None, limit: int) -> list[ComparisonInfo]:
        older = " AND c.id < %(before)s" if before else ""
        rows = await self._all(
            f"""SELECT {INFO} FROM prompt_diff_comparisons c WHERE c.org_id = %(org)s{older}
                ORDER BY c.id DESC LIMIT %(limit)s""",  # noqa: S608
            before=before, limit=limit,
        )
        return [ComparisonInfo(**_typed(r)) for r in rows]

    async def delete(self, comparison_id: UUID) -> bool:
        return await self._changed(
            "DELETE FROM prompt_diff_comparisons WHERE org_id = %(org)s AND id = %(id)s", id=comparison_id
        )

    async def next_step(self, comparison_id: UUID, step: int) -> bool:
        return await self._changed(
            """UPDATE prompt_diff_comparisons SET step = step + 1
               WHERE org_id = %(org)s AND id = %(id)s AND step = %(step)s AND status = 'working'""",
            id=comparison_id, step=step,
        )

    async def finish(
        self, comparison_id: UUID, step: int, result: Mapping[str, Any], counts: Mapping[str, int]
    ) -> bool:
        return await self._changed(
            """UPDATE prompt_diff_comparisons SET status = 'ready', result = %(result)s, regressed = %(regressed)s,
               fixed = %(fixed)s, undecided = %(undecided)s
               WHERE org_id = %(org)s AND id = %(id)s AND step = %(step)s AND status = 'working'""",
            id=comparison_id, step=step, result=Jsonb(dict(result)), regressed=counts["regressed"],
            fixed=counts["fixed"], undecided=counts["undecided"],
        )

    async def fail(self, comparison_id: UUID, step: int, error: str) -> bool:
        return await self._changed(
            """UPDATE prompt_diff_comparisons SET status = 'failed', error = %(error)s
               WHERE org_id = %(org)s AND id = %(id)s AND step = %(step)s AND status = 'working'""",
            id=comparison_id, step=step, error=error,
        )

    # Samples

    async def waiting_samples(self, comparison_id: UUID, limit: int) -> list[StoredSample]:
        rows = await self._all(
            f"""SELECT {SAMPLE} FROM prompt_diff_samples WHERE org_id = %(org)s AND comparison_id = %(id)s
                AND NOT done ORDER BY id LIMIT %(limit)s""",  # noqa: S608
            id=comparison_id, limit=limit,
        )
        return [_sample(r) for r in rows]

    async def samples(self, comparison_id: UUID, case: int | None = None, limit: int = 10_000) -> list[StoredSample]:
        only = " AND case_number = %(case)s" if case is not None else ""
        rows = await self._all(
            f"""SELECT {SAMPLE} FROM prompt_diff_samples WHERE org_id = %(org)s AND comparison_id = %(id)s{only}
                ORDER BY number, side DESC, case_number LIMIT %(limit)s""",  # noqa: S608
            id=comparison_id, case=case, limit=limit,
        )
        return [_sample(r) for r in rows]

    async def save_output(self, sample_id: UUID, output: str) -> bool:
        return await self._changed(
            """UPDATE prompt_diff_samples SET output = %(output)s
               WHERE org_id = %(org)s AND id = %(id)s AND output IS NULL AND NOT done""",
            id=sample_id, output=output,
        )

    async def save_verdicts(self, sample_id: UUID, verdicts: Sequence[Verdict]) -> None:
        await self._changed(
            """UPDATE prompt_diff_samples SET verdicts = %(verdicts)s
               WHERE org_id = %(org)s AND id = %(id)s AND NOT done""",
            id=sample_id, verdicts=Jsonb([v.model_dump() for v in verdicts]),
        )

    async def finish_sample(self, sample_id: UUID, problem: str | None = None) -> None:
        await self._finish_samples("id = %(id)s", sample_id, problem)

    async def finish_all_samples(self, comparison_id: UUID, problem: str) -> None:
        await self._finish_samples("comparison_id = %(id)s", comparison_id, problem)

    async def _finish_samples(self, which: str, key: UUID, problem: str | None) -> None:
        await self._changed(
            f"""UPDATE prompt_diff_samples SET done = true,
                error = CASE WHEN output IS NULL THEN %(problem)s ELSE error END,
                judge_error = CASE WHEN output IS NOT NULL THEN %(problem)s END
                WHERE org_id = %(org)s AND {which} AND NOT done""",  # noqa: S608
            id=key, problem=problem,
        )


def _typed(row: Row) -> Row:
    return row | {"kind": Kind(row["kind"]), "status": Status(row["status"])}


def _sample(row: Row) -> StoredSample:
    verdicts = [Verdict.model_validate(v) for v in row["verdicts"]]
    sample = Sample(row["output"], row["error"], verdicts, row["judge_error"])
    return StoredSample(row["id"], Which(row["side"]), row["case_number"], row["number"], sample)


@dataclass(frozen=True)
class ComparisonSession:
    store: PostgresComparisons
    jobs: PostgresJobs


class PostgresComparisonUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[ComparisonSession]:
        async with self._database.transaction(org_id) as connection:
            yield ComparisonSession(PostgresComparisons(connection, org_id), PostgresJobs(connection))

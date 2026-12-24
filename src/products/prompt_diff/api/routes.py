"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Query
from fastapi.responses import PlainTextResponse

from foundation.api.dependencies import PrincipalDep
from products.prompt_diff.application.comparisons import Comparisons

from .schemas import MAX_CASES, CaseDetailOut, ComparisonIn, ComparisonInfoOut, ComparisonOut, InputsOut

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="Return comparisons older than this id")]


def build_router(comparisons: Comparisons, example: dict[str, Any]) -> APIRouter:
    router = APIRouter(tags=["Prompt diff"])

    @router.post("/comparisons", status_code=202)
    async def start(body: ComparisonIn, who: PrincipalDep) -> ComparisonOut:
        """Runs in the background. Read the comparison until its status is no longer `working`. In a build, fail
        when `regressed` or `undecided` is above 0: an undecided case was not compared. At most 200 AI calls each,
        for outputs and `judge` assertions together."""
        return ComparisonOut.model_validate(await comparisons.start(who.org_id, body.request(), who.actor))

    @router.get("/comparisons")
    async def list_comparisons(
        who: PrincipalDep, before: Before = None, limit: Limit = 50
    ) -> list[ComparisonInfoOut]:
        """The newest first. Continue with `before` and the last id."""
        return [ComparisonInfoOut.model_validate(c) for c in await comparisons.page(who.org_id, before, limit)]

    @router.get("/comparisons/{comparison_id}")
    async def get_comparison(comparison_id: UUID, who: PrincipalDep) -> ComparisonOut:
        """The status and, when it is `ready`, what changed for each case and in the prompt texts."""
        return ComparisonOut.model_validate(await comparisons.get(who.org_id, comparison_id))

    @router.get("/comparisons/{comparison_id}/inputs")
    async def get_inputs(comparison_id: UUID, who: PrincipalDep) -> InputsOut:
        """The prompts and cases, to start the next comparison from."""
        return InputsOut.model_validate(await comparisons.inputs(who.org_id, comparison_id))

    @router.get("/comparisons/{comparison_id}/cases/{position}")
    async def get_case(
        comparison_id: UUID, position: Annotated[int, Path(ge=0, lt=MAX_CASES)], who: PrincipalDep
    ) -> CaseDetailOut:
        """The variables and outputs of one case. Positions start at 0 and follow the order of `cases`."""
        return CaseDetailOut.of(await comparisons.case(who.org_id, comparison_id, position))

    @router.get("/comparisons/{comparison_id}/report.md", response_class=PlainTextResponse)
    async def get_report(comparison_id: UUID, who: PrincipalDep) -> PlainTextResponse:
        """Markdown for a pull request comment."""
        return PlainTextResponse(
            await comparisons.report(who.org_id, comparison_id), media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="prompt-diff.md"'},
        )

    @router.delete("/comparisons/{comparison_id}", status_code=204)
    async def delete_comparison(comparison_id: UUID, who: PrincipalDep) -> None:
        """Deletes the prompts, the cases, the outputs and the result."""
        await comparisons.delete(who.org_id, comparison_id)

    @router.get("/example")
    async def get_example(_: PrincipalDep) -> dict[str, Any]:
        """Prompts, cases and outputs that were made up for an invented shop, to try the product with."""
        return example

    return router

"""Checks and cleans a new comparison. Real keys are removed from every text before it is saved."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from foundation.domain.errors import InvalidInput
from foundation.domain.redaction import SHAPES, redact

from .assertions import PATTERNS
from .comparisons import Draft, Inputs, Kind, NewSample, Which

MAX_CALLS = 200
MAX_DEPTH = 20


@dataclass(frozen=True)
class Request:
    name: str
    kind: Kind
    judge: bool
    repeat: int
    old_prompt: str | None
    new_prompt: str | None
    default_assertions: Sequence[Mapping[str, Any]]
    cases: Sequence[Mapping[str, Any]]
    old_outputs: Sequence[Mapping[str, Any]]
    new_outputs: Sequence[Mapping[str, Any]]


class _Cleaner:
    """Only secrets that are known by their form: `password: ...` is an ordinary phrase in a prompt."""

    def __init__(self) -> None:
        self.redacted = 0

    def clean(self, value: Any, depth: int = 0) -> Any:
        if depth > MAX_DEPTH:
            raise InvalidInput("A value is nested too deeply.")
        if isinstance(value, str):
            text, found = redact(value.replace("\0", "\ufffd").encode("utf-8", "replace").decode(), SHAPES)
            self.redacted += found
            return text
        if isinstance(value, float) and not math.isfinite(value):
            raise InvalidInput("Infinity and NaN are not allowed.")
        if isinstance(value, dict):
            return {self.clean(k, depth): self.clean(v, depth + 1) for k, v in value.items()}
        if isinstance(value, list):
            return [self.clean(v, depth + 1) for v in value]
        return value


def prepare(request: Request) -> Draft:
    if request.kind is not Kind.RECORDED and None in (request.old_prompt, request.new_prompt):
        raise InvalidInput("Give both the old and the new prompt.")
    if request.kind is not Kind.TEXT and not request.cases:
        raise InvalidInput("Add at least one case.")
    _refuse_keys_in_patterns(request)
    cleaner = _Cleaner()
    inputs = Inputs(
        cleaner.clean(request.old_prompt), cleaner.clean(request.new_prompt),
        cleaner.clean(list(request.default_assertions)), cleaner.clean(list(request.cases)),
    )
    cases, prompts = inputs.parsed_cases(), inputs.prompts()
    samples: list[NewSample] = []
    if request.kind is Kind.GENERATED and prompts:
        for prompt in prompts.values():
            for case in cases:
                prompt.render(case)  # Fail before money is spent.
        samples = [
            NewSample(side, case, number)
            for number in range(request.repeat) for case in range(len(cases)) for side in Which
        ]
    elif request.kind is Kind.RECORDED:
        positions = {case.id: i for i, case in enumerate(cases)}
        samples = [
            *_recorded(Which.OLD, cleaner.clean(list(request.old_outputs)), positions),
            *_recorded(Which.NEW, cleaner.clean(list(request.new_outputs)), positions),
        ]
    for case in cases:
        if request.kind is not Kind.TEXT and not case.assertions:
            raise InvalidInput(f"Case “{case.id}” has no assertions, so it can never fail.")
    judge = request.judge or request.kind is Kind.GENERATED
    calls = sum(
        (request.kind is Kind.GENERATED) + (len(cases[s.case].judges) if judge and s.error is None else 0)
        for s in samples
    )
    if calls > MAX_CALLS:
        raise InvalidInput(f"This needs {calls:,} AI calls; the limit is {MAX_CALLS}. Use fewer cases or samples.")
    size = len(json.dumps(vars(inputs), ensure_ascii=False)) + sum(len(s.output or "") for s in samples)
    name = cleaner.clean(request.name.strip()) or "Untitled comparison"
    return Draft(name, request.kind, judge, inputs, samples, size, cleaner.redacted)


def _refuse_keys_in_patterns(request: Request) -> None:
    """Removing a key from a pattern would change what it matches."""
    checks = [*request.default_assertions, *(a for case in request.cases for a in case.get("assertions", []))]
    for check in checks:
        if check.get("type") in PATTERNS and redact(str(check.get("value")), SHAPES)[1]:
            raise InvalidInput("A regex contains what looks like a real key. Write a general pattern instead.")


def _recorded(side: Which, rows: Sequence[Mapping[str, Any]], positions: Mapping[str, int]) -> list[NewSample]:
    counts: dict[int, int] = {}
    samples = []
    for row in rows:
        case = positions.get(row["case"])
        if case is None:
            raise InvalidInput(f"The {side} outputs name the case “{row['case']}”, which is not in the list of cases.")
        counts[case] = number = counts.get(case, -1) + 1
        samples.append(NewSample(side, case, number, row.get("output"), row.get("error")))
    return samples

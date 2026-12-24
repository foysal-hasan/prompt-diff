"""A comparison of two prompts over the same cases. Its inputs never change after it was started."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from .compare import Sample
from .prompts import Case, Prompt, parse_cases, parse_prompt


class Kind(StrEnum):
    TEXT = "text"  # Only the prompts are compared.
    RECORDED = "recorded"  # The customer brings outputs.
    GENERATED = "generated"  # The AI runs both prompts.


class Status(StrEnum):
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


class Which(StrEnum):
    OLD = "old"
    NEW = "new"


@dataclass(frozen=True)
class NewSample:
    side: Which
    case: int  # Position in the list of cases.
    number: int
    output: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class Inputs:
    old_prompt: str | None
    new_prompt: str | None
    default_assertions: Sequence[Mapping[str, Any]]
    cases: Sequence[Mapping[str, Any]]

    def parsed_cases(self) -> list[Case]:
        return parse_cases(self.cases, self.default_assertions)

    def prompts(self) -> dict[Which, Prompt] | None:
        if self.old_prompt is None or self.new_prompt is None:
            return None
        return {
            Which.OLD: parse_prompt(self.old_prompt, "old prompt"),
            Which.NEW: parse_prompt(self.new_prompt, "new prompt"),
        }


@dataclass(frozen=True)
class Draft:
    """A checked comparison that is not saved yet."""

    name: str
    kind: Kind
    judge: bool
    inputs: Inputs
    samples: Sequence[NewSample]
    characters: int
    redacted: int


@dataclass(frozen=True)
class ComparisonInfo:
    id: UUID
    name: str
    kind: Kind
    status: Status
    cases: int
    regressed: int
    fixed: int
    undecided: int
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Comparison(ComparisonInfo):
    judge: bool
    step: int
    redacted: int
    samples: int
    done: int
    error: str | None
    result: Mapping[str, Any] | None


@dataclass(frozen=True)
class StoredSample:
    id: UUID
    side: Which
    case: int
    number: int
    sample: Sample

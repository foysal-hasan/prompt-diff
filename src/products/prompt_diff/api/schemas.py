"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from products.prompt_diff.application.comparisons import CaseDetail
from products.prompt_diff.domain.comparisons import Kind, Status, StoredSample, Which
from products.prompt_diff.domain.intake import Request

MAX_PROMPT = 50_000
MAX_TEXT = 100_000
MAX_CASES = 500
MAX_SAMPLES = 2000  # On each side.
MAX_SHOWN = 20_000
STRICT = ConfigDict(extra="forbid")  # A misspelled `assertions` would check nothing, and pass.

Name = Annotated[str, Field(min_length=1, max_length=200)]
Assertions = Annotated[list[dict[str, Any]], Field(max_length=30)]
PromptText = Annotated[str, Field(
    min_length=1, max_length=MAX_PROMPT,
    description="A line `=== user ===` splits the system and user parts. `{{name}}` is filled in from the case",
)]


class CaseIn(BaseModel):
    model_config = STRICT
    id: Name
    vars: dict[Name, Annotated[str, Field(max_length=MAX_TEXT)] | int | float | bool] = Field(
        default={}, max_length=50
    )
    input: str | None = Field(default=None, max_length=MAX_TEXT, description="Short for a variable named `input`")
    assertions: Assertions = Field(default=[], examples=[[{"type": "json_valid"}, {"type": "max_words", "value": 40}]])


class SampleIn(BaseModel):
    model_config = STRICT
    case: Name
    output: str | None = Field(default=None, max_length=MAX_TEXT)
    error: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def one_of_them(self) -> Self:
        if (self.output is None) == (self.error is None):
            raise ValueError("give either output or error")
        return self


class ComparisonIn(BaseModel):
    model_config = STRICT
    name: str = Field(default="", max_length=200)
    kind: Kind = Field(description="text: only prompts. recorded: your outputs. generated: the AI runs both prompts")
    old_prompt: PromptText | None = None
    new_prompt: PromptText | None = None
    default_assertions: Assertions = Field(default=[], description="Checked for every case")
    cases: list[CaseIn] = Field(default=[], max_length=MAX_CASES)
    old_outputs: list[SampleIn] = Field(default=[], max_length=MAX_SAMPLES)
    new_outputs: list[SampleIn] = Field(default=[], max_length=MAX_SAMPLES)
    judge: bool = Field(default=False, description="Let the AI decide `judge` assertions of recorded outputs")
    repeat: int = Field(default=1, ge=1, le=20, description="Samples per case and prompt, to find unreliable behaviour")

    def request(self) -> Request:
        return Request(
            self.name, self.kind, self.judge, self.repeat, self.old_prompt, self.new_prompt, self.default_assertions,
            [c.model_dump(exclude_none=True) | {"assertions": c.assertions} for c in self.cases],
            [s.model_dump(exclude_none=True) for s in self.old_outputs],
            [s.model_dump(exclude_none=True) for s in self.new_outputs],
        )


class CheckOut(BaseModel):
    label: str
    status: Literal["pass", "fail", "undecided"]
    detail: str


class SideOut(BaseModel):
    passed: int
    failed: int
    undecided: int
    failures: list[CheckOut]
    notes: list[str]


class CaseOut(BaseModel):
    id: str
    status: Literal["regressed", "less_reliable", "fixed", "more_reliable", "same_pass", "same_fail", "undecided"]
    old: SideOut
    new: SideOut
    new_failures: list[CheckOut] = Field(description="Assertions that failed after the change and not before")


class TextOut(BaseModel):
    diff: list[str]
    removed_rules: list[str] = Field(description="Lines with words such as `never` that are changed or gone")
    missing_variables: dict[str, list[str]]


class ResultOut(BaseModel):
    cases: list[CaseOut]
    p_value: float | None = Field(description="Exact McNemar test of regressed against fixed cases")
    text: TextOut | None


class ComparisonInfoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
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


class ComparisonOut(ComparisonInfoOut):
    redacted: int = Field(description="Likely keys that were removed before saving")
    samples: int
    done: int = Field(description="Samples that need no more AI calls")
    error: str | None
    result: ResultOut | None


class InputsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    old_prompt: str | None
    new_prompt: str | None
    default_assertions: list[dict[str, Any]]
    cases: list[dict[str, Any]]


class OutputOut(BaseModel):
    side: Which
    number: int
    output: str | None = Field(description="The first 20,000 characters")
    error: str | None

    @classmethod
    def of(cls, stored: StoredSample) -> OutputOut:
        sample, output = stored.sample, stored.sample.output
        return cls(side=stored.side, number=stored.number, output=output and output[:MAX_SHOWN], error=sample.error)


class CaseDetailOut(BaseModel):
    id: str
    vars: dict[str, Any]
    outputs: list[OutputOut] = Field(description="The first 20 samples of each side")

    @classmethod
    def of(cls, detail: CaseDetail) -> CaseDetailOut:
        outputs = [OutputOut.of(s) for s in detail.samples]
        return cls(id=detail.case.id, vars=dict(detail.case.variables), outputs=outputs)

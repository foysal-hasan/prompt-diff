"""Score the samples of each case and classify what changed."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import comb

from .assertions import Matcher, Output, Result, Verdict, check_output, judge_result
from .prompts import Case

STATUSES = ("regressed", "less_reliable", "undecided", "fixed", "more_reliable", "same_fail", "same_pass")
MAX_NOTES = 10
NOT_JUDGED = "needs the AI judge, which was not switched on"


@dataclass(frozen=True)
class Sample:
    """One output, or the reason there is none. `verdicts` answers the case's judge assertions in order."""

    output: str | None
    error: str | None = None
    verdicts: Sequence[Verdict] = ()
    judge_error: str | None = None


@dataclass
class Side:
    passed: int = 0
    failed: int = 0
    undecided: int = 0
    failures: list[Result] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def rate(self) -> float | None:
        decided = self.passed + self.failed
        return self.passed / decided if decided else None


@dataclass(frozen=True)
class CaseDiff:
    id: str
    status: str
    old: Side
    new: Side
    new_failures: list[Result]


@dataclass(frozen=True)
class Report:
    cases: list[CaseDiff]
    p_value: float | None

    def count(self, status: str) -> int:
        return sum(c.status == status for c in self.cases)


def compare(
    cases: Sequence[Case], old: Mapping[str, Sequence[Sample]], new: Mapping[str, Sequence[Sample]], matches: Matcher
) -> Report:
    diffs = []
    for case in cases:
        before, after = score(old.get(case.id, ()), case, matches), score(new.get(case.id, ()), case, matches)
        known = {r.label for r in before.failures}
        fresh = [r for r in after.failures if r.label not in known]
        diffs.append(CaseDiff(case.id, classify(before, after), before, after, fresh))
    changes = [d.status for d in diffs]
    return Report(diffs, mcnemar(changes.count("regressed"), changes.count("fixed")))


def score(samples: Sequence[Sample], case: Case, matches: Matcher) -> Side:
    side = Side()
    failures: dict[str, Result] = {}
    notes: dict[str, None] = {} if samples else {"no output recorded": None}
    for sample in samples:
        if sample.output is None:
            side.undecided += 1
            notes.setdefault((sample.error or "no output")[:300])
            continue
        results = _check(sample, sample.output, case, matches)
        failed = [r for r in results if r.status == "fail"]
        unknown = [r for r in results if r.status == "undecided"]
        for r in unknown:
            notes.setdefault(f"{r.label}: {r.detail}")
        for r in failed:
            failures.setdefault(r.label, r)
        # A definite failure decides the sample even when another assertion is undecided.
        side.failed += bool(failed)
        side.undecided += bool(unknown) and not failed
        side.passed += not failed and not unknown
    side.failures, side.notes = list(failures.values()), list(notes)[:MAX_NOTES]
    return side


def _check(sample: Sample, text: str, case: Case, matches: Matcher) -> list[Result]:
    output, verdicts = Output(text), iter(sample.verdicts)
    return [
        judge_result(check, next(verdicts, None), text, sample.judge_error or NOT_JUDGED)
        if check["type"] == "judge" else check_output(check, output, matches)
        for check in case.assertions
    ]


def classify(old: Side, new: Side) -> str:
    a, b = old.rate, new.rate
    if a is None or b is None or old.undecided or new.undecided:
        return "undecided"
    if a > 0.5 >= b:
        return "regressed"
    if b > 0.5 >= a:
        return "fixed"
    if a != b:
        return "less_reliable" if b < a else "more_reliable"
    return "same_pass" if b > 0.5 else "same_fail"


def mcnemar(regressed: int, fixed: int) -> float | None:
    """Exact two-sided p-value for `regressed` against `fixed` cases being a coin toss."""
    n = regressed + fixed
    if not n:
        return None
    return min(1.0, 2 * sum(comb(n, k) for k in range(min(regressed, fixed) + 1)) / 2**n)

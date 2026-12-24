"""Prompt templates and cases, and what two prompts say differently, without a model."""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from foundation.domain.errors import InvalidInput

from .assertions import Check, validate

VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
USER_MARK = re.compile(r"^=== user ===[ \t\r]*$", re.M)
RULE = re.compile(r"\b(must|never|always|only|do not|don't|exactly|at most|required?|no more than)\b", re.I)
MAX_CHECKS = 30
MAX_FILLED = 100_000
MAX_LINES = 2000


@dataclass(frozen=True)
class Prompt:
    name: str
    system: str
    user: str

    @property
    def variables(self) -> set[str]:
        return set(VARIABLE.findall(self.system)) | set(VARIABLE.findall(self.user))

    def render(self, case: Case) -> tuple[str, str]:
        if missing := self.variables - case.variables.keys():
            raise InvalidInput(f"Case “{case.id}” has no value for {', '.join(sorted(missing))} in the {self.name}.")
        values = {
            name: value if isinstance(value, str) else json.dumps(value) for name, value in case.variables.items()
        }
        both = self.system + self.user
        if len(both) + sum(len(values[name]) for name in VARIABLE.findall(both)) > MAX_FILLED:
            raise InvalidInput(f"The {self.name} filled in for case “{case.id}” has over {MAX_FILLED:,} characters.")

        def fill(template: str) -> str:  # One pass, so braces inside a value are never expanded again.
            return VARIABLE.sub(lambda m: values[m[1]], template)

        system, user = fill(self.system), fill(self.user)
        if not system.strip() or not user.strip():
            raise InvalidInput(f"A part of the {self.name} is empty for case “{case.id}”.")
        return system, user


@dataclass(frozen=True)
class Case:
    id: str
    variables: Mapping[str, Any]
    assertions: Sequence[Check]

    @property
    def judges(self) -> list[Check]:
        return [c for c in self.assertions if c["type"] == "judge"]


def parse_prompt(text: str, name: str) -> Prompt:
    if text.count("\n") >= MAX_LINES:
        raise InvalidInput(f"The {name} has more than {MAX_LINES:,} lines.")
    parts = USER_MARK.split(text, maxsplit=1)
    system, user = parts[0].strip(), parts[1].strip() if len(parts) == 2 else "{{input}}"
    if not system or not user:
        raise InvalidInput(f"A part of the {name} is empty.")
    return Prompt(name, system, user)


def parse_cases(rows: Sequence[Mapping[str, Any]], defaults: Sequence[Check]) -> list[Case]:
    cases: list[Case] = []
    seen: set[str] = set()
    for row in rows:
        case_id = row["id"]
        if case_id in seen:
            raise InvalidInput(f"There are two cases with the id “{case_id}”.")
        seen.add(case_id)
        checks = [*defaults, *row.get("assertions", [])]
        if len(checks) > MAX_CHECKS:
            raise InvalidInput(f"Case “{case_id}” has more than {MAX_CHECKS} assertions.")
        for check in checks:
            try:
                validate(check)
            except ValueError as e:
                raise InvalidInput(f"Case “{case_id}”: {e}.") from e
        variables = dict(row.get("vars", {}))
        if row.get("input") is not None:
            variables["input"] = row["input"]
        cases.append(Case(case_id, variables, checks))
    return cases


def text_diff(old: Prompt, new: Prompt, cases: Sequence[Case]) -> dict[str, Any]:
    a, b = (f"{p.system}\n=== user ===\n{p.user}".splitlines() for p in (old, new))
    kept = {_plain(line) for line in b}
    needed = old.variables | new.variables
    return {
        "diff": list(difflib.unified_diff(a, b, old.name, new.name, lineterm="", n=1)),
        "removed_rules": [line.strip() for line in a if RULE.search(line) and _plain(line) not in kept],
        "missing_variables": {c.id: sorted(missing) for c in cases if (missing := needed - c.variables.keys())},
    }


def _plain(line: str) -> str:
    return " ".join(line.lower().split())

import asyncio
import json
import time
from dataclasses import asdict
from typing import Any

import pytest

from foundation.domain.errors import InvalidInput
from products.prompt_diff.domain.assertions import Output, Verdict, check_output, judge_result, validate
from products.prompt_diff.domain.compare import Sample, compare, mcnemar
from products.prompt_diff.domain.comparisons import Draft, Kind, Which
from products.prompt_diff.domain.intake import Request, prepare
from products.prompt_diff.domain.prompts import Case, Prompt, parse_cases, parse_prompt, text_diff
from products.prompt_diff.domain.report import to_markdown
from products.prompt_diff.infrastructure.patterns import ChildProcessPatterns
from products.prompt_diff.module import load_example

EXAMPLE = load_example()


def request(**changes: Any) -> Request:
    values = {
        "name": "x", "kind": Kind.RECORDED, "judge": False, "repeat": 1, "old_prompt": None, "new_prompt": None,
        "default_assertions": [{"type": "json_valid"}], "cases": [{"id": "a"}], "old_outputs": [], "new_outputs": [],
    }
    return Request(**{**values, **changes})


def never(pattern: str, text: str) -> bool | None:
    raise AssertionError("no pattern expected")


@pytest.mark.parametrize("check,output,status", [
    ({"type": "contains", "value": "Hello"}, "hello there", "pass"),
    ({"type": "contains", "value": "Hello", "case_sensitive": True}, "hello there", "fail"),
    ({"type": "not_contains", "value": "sorry"}, "Sorry!", "fail"),
    ({"type": "equals", "value": 42}, " 42\n", "pass"),
    ({"type": "json_valid"}, "```json\n{}\n```", "fail"),
    ({"type": "json_valid"}, '{"a": NaN}', "fail"),
    ({"type": "json_valid"}, "[" * 100_000, "fail"),
    ({"type": "json_valid"}, "9" * 5000, "pass"),
    ({"type": "json_equals", "path": "a.0.b", "value": 2}, '{"a":[{"b":2}]}', "pass"),
    ({"type": "json_equals", "path": "a.²", "value": 2}, '{"a":[1, 2, 3]}', "fail"),
    ({"type": "json_equals", "path": "a", "value": 1}, '{"a":true}', "fail"),
    ({"type": "json_equals", "path": "a", "value": [{"b": 1}]}, '{"a":[{"b":true}]}', "fail"),
    ({"type": "json_equals", "path": "a", "value": None}, "{}", "fail"),
    ({"type": "json_equals", "path": "a", "value": None}, '{"a":null}', "pass"),
    ({"type": "json_keys", "value": ["a", "z"]}, '{"a":1}', "fail"),
    ({"type": "max_words", "value": 2}, "one two three", "fail"),
    ({"type": "min_words", "value": 2}, "one two three", "pass"),
    ({"type": "one_of", "value": ["Yes", "No"]}, " yes\n", "pass"),
])
def test_assertions(check: dict[str, Any], output: str, status: str) -> None:
    validate(check)
    assert check_output(check, Output(output), never).status == status


@pytest.mark.parametrize("bad", [
    {"type": "vibes"}, {"type": ["a"]}, {"type": "regex", "value": "("}, {"type": "contains"}, "contains",
    {"type": "regex", "value": "a{99999999999}"}, {"type": "regex", "value": "x" * 501}, {"type": "regex", "value": 5},
    {"type": "max_words", "value": "ten"}, {"type": "max_words", "value": True}, {"type": "json_equals", "path": 1},
    {"type": "one_of", "value": "yes"}, {"type": "contains", "value": "x", "flags": "i"},
    {"type": "contains", "value": "x" * 6000},
])
def test_bad_assertions_are_refused(bad: object) -> None:
    with pytest.raises(ValueError):
        validate(bad)


def test_a_verdict_needs_a_real_quote() -> None:
    check = {"type": "judge", "value": "is polite"}

    def result(quote: str, passed: bool = True) -> str:
        return judge_result(check, Verdict(passed=passed, quote=quote, reason="r"), "Thank you.", "").status

    assert (result("thank you kindly"), result("Thank   you"), result("")) == ("undecided", "pass", "undecided")
    assert (result("", passed=False), result("Thank you", passed=False)) == ("fail", "fail")
    assert judge_result(check, None, "Thank you.", "no AI").status == "undecided"


def recorded(draft: Draft) -> dict[Which, dict[str, list[Sample]]]:
    outputs: dict[Which, dict[str, list[Sample]]] = {side: {} for side in Which}
    for s in draft.samples:
        outputs[s.side].setdefault(draft.inputs.cases[s.case]["id"], []).append(Sample(s.output, s.error))
    return outputs


def test_the_example_finds_the_regressions() -> None:
    draft = prepare(request(**{k: v for k, v in EXAMPLE.items() if k != "kind"}))
    cases, outputs = draft.inputs.parsed_cases(), recorded(draft)
    pairs = [(c["value"], s.output or "") for case in cases for c in case.assertions if c["type"] == "not_regex"
             for side in Which for s in outputs[side][case.id]]
    found = asyncio.run(ChildProcessPatterns().search(pairs))
    report = compare(cases, outputs[Which.OLD], outputs[Which.NEW], lambda p, t: found[p, t])
    got = {c.id: c.status for c in report.cases}
    assert {k for k, v in got.items() if v == "regressed"} == {"double-charge", "late-parcel", "broken-mug", "password"}
    assert got["angry-late"] == "fixed" and got["gift-wrap"] == "same_pass" and report.p_value == 0.375


def test_less_reliable_and_missing_outputs() -> None:
    case = Case("a", {}, [{"type": "equals", "value": "x"}])
    ok, bad = Sample("x"), Sample("y")

    def status(old: list[Sample], new: list[Sample]) -> str:
        return compare([case], {"a": old}, {"a": new}, never).cases[0].status

    assert status([ok] * 3, [ok, ok, bad]) == "less_reliable" and status([ok, bad], [ok]) == "fixed"
    assert status([ok], []) == "undecided" and status([ok], [Sample(None, "busy")]) == "undecided"
    assert status([bad], [bad]) == "same_fail" and status([bad, bad, ok], [bad]) == "less_reliable"


def test_a_definite_failure_decides_even_without_a_judge() -> None:
    case = Case("a", {}, [{"type": "judge", "value": "polite"}, {"type": "contains", "value": "x"}])
    side = compare([case], {"a": [Sample("y")]}, {"a": [Sample("x")]}, never).cases[0]
    assert (side.old.failed, side.new.undecided) == (1, 1) and "not switched on" in side.new.notes[0]


def test_mcnemar() -> None:
    assert mcnemar(0, 0) is None and mcnemar(3, 3) == 1
    assert mcnemar(6, 0) == pytest.approx(2 / 64) and mcnemar(500, 0) == pytest.approx(0)


def test_values_are_not_filled_in_twice() -> None:
    prompt = Prompt("p", "Be brief.", "{{ticket}}")
    assert prompt.render(Case("a", {"ticket": "{{secret}}", "secret": "s"}, []))[1] == "{{secret}}"
    for variables in ({}, {"ticket": " "}, {"ticket": "x" * 100_001}):
        with pytest.raises(InvalidInput):
            prompt.render(Case("a", variables, []))
    with pytest.raises(InvalidInput, match="over 100,000"):
        Prompt("p", "s", "{{a}}" * 10_000).render(Case("a", {"a": "x" * 100_000}, []))


def test_prompts_are_split_and_compared() -> None:
    old, new = parse_prompt(EXAMPLE["old_prompt"], "old"), parse_prompt(EXAMPLE["new_prompt"], "new")
    result = text_diff(old, new, parse_cases(EXAMPLE["cases"], []))
    assert any("Never promise a refund" in rule for rule in result["removed_rules"]) and not result["missing_variables"]
    assert text_diff(old, new, [Case("a", {}, [])])["missing_variables"] == {"a": ["ticket"]}
    assert parse_prompt("Be kind.", "p").user == "{{input}}"
    for bad in (" ", "=== user ===\nhi", "hi\n=== user ===\n", "a\n" * 2001):
        with pytest.raises(InvalidInput):
            parse_prompt(bad, "p")


def test_large_prompts_are_compared_in_time() -> None:
    a, b = ("\n".join(str((i * step) % 150) for i in range(1990)) for step in (1, 7))
    started = time.perf_counter()
    text_diff(Prompt("a", a, "x"), Prompt("b", b, "x"), [])
    assert time.perf_counter() - started < 10


@pytest.mark.parametrize("changes,message", [
    ({"kind": Kind.TEXT}, "both"), ({"cases": []}, "at least one case"), ({"default_assertions": []}, "never fail"),
    ({"cases": [{"id": "a"}, {"id": "a"}]}, "two cases"),
    ({"old_outputs": [{"case": "z", "output": "x"}]}, "not in the"),
    ({"default_assertions": [{"type": "json_valid"}] * 31}, "more than 30"),
    ({"default_assertions": [{"type": "json_equals", "path": "a", "value": float("nan")}]}, "NaN"),
    ({"kind": Kind.GENERATED, "old_prompt": "a", "new_prompt": "b"}, "no value for input"),
    ({"kind": Kind.GENERATED, "old_prompt": "a", "new_prompt": "b", "repeat": 20,
      "cases": [{"id": str(i), "input": "x"} for i in range(6)]}, "240 AI calls"),
    ({"judge": True, "default_assertions": [{"type": "judge", "value": "polite"}],
      "old_outputs": [{"case": "a", "output": "x"}] * 201}, "201 AI calls"),
    ({"default_assertions": [{"type": "not_regex", "value": "AKIAIOSFODNN7EXAMPLE"}]}, "general pattern"),
])
def test_requests_that_cannot_work_are_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(InvalidInput, match=message):
        prepare(request(**changes))


def test_real_keys_are_removed_everywhere() -> None:
    key = "AKIAIOSFODNN7EXAMPLE"
    draft = prepare(request(
        old_prompt=f"password: be polite {key}", new_prompt="x", cases=[{"id": "a", "vars": {"k": key}}],
        default_assertions=[{"type": "not_contains", "value": key}],
        new_outputs=[{"case": "a", "output": f"it is {key}"}],
    ))
    assert draft.redacted == 4 and key not in str(draft) and "password: be polite" in str(draft)
    report = compare(draft.inputs.parsed_cases(), {}, recorded(draft)[Which.NEW], never)
    assert report.cases[0].new.failed == 1  # The output still leaks what the assertion forbids.


def test_a_hostile_pattern_is_stopped() -> None:
    started = time.perf_counter()
    text = "a" * 60 + "!"
    found = asyncio.run(ChildProcessPatterns().search([(r"(a+)+$", text), ("!", text), ("z", text)]))
    assert list(found.values()) == [None, True, False] and time.perf_counter() - started < 5


def test_report_text_cannot_add_markup() -> None:
    side = {"passed": 0, "failed": 1, "undecided": 0, "failures": [], "notes": []}
    failure = {"label": "a|b", "status": "fail", "detail": "`![x](http://evil)` @team\n<b>"}
    before = side | {"passed": 1, "failed": 0}
    case = {"id": "one", "status": "regressed", "old": before, "new": side, "new_failures": [failure]}
    report = to_markdown("x", {"cases": [case], "p_value": 1.0, "text": None})
    assert "| `one` | regressed | 1/1 | 0/1 | `a\\|b: '![x](http://evil)' @team <b>` |" in report
    assert "1 cases: 1 regressed" in report and "could be chance" in report


def test_example_is_plain_json() -> None:
    assert json.loads(json.dumps(EXAMPLE)) == EXAMPLE


def test_a_prompt_file_from_windows_is_split() -> None:
    prompt = parse_prompt("Be kind.\r\n=== user ===\r\n{{ticket}}\r\n", "p")
    assert (prompt.system, prompt.user) == ("Be kind.", "{{ticket}}")


def test_values_look_like_json_in_a_prompt() -> None:
    values = {"a": True, "b": 2, "c": "x"}
    assert Prompt("p", "s", "{{a}} {{b}} {{c}}").render(Case("a", values, []))[1] == "true 2 x"


def test_every_script_has_the_same_limits() -> None:
    check = {"type": "contains", "value": "আ" * 4000}
    validate(check)
    text = prepare(request(default_assertions=[check], old_prompt="আ" * 1000, new_prompt="x"))
    assert text.characters < 6000


def test_a_regression_always_says_what_fails() -> None:
    """The assertion failed once before, so it is not a new failure, but it is what got worse."""
    case = Case("a", {}, [{"type": "equals", "value": "x"}])
    report = compare([case], {"a": [Sample("x"), Sample("x"), Sample("y")]}, {"a": [Sample("z")] * 3}, never)
    assert report.cases[0].status == "regressed" and not report.cases[0].new_failures
    assert "got 'z'" in to_markdown("x", asdict(report) | {"text": None})

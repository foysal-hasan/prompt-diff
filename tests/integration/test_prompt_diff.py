import asyncio
from typing import Any

import httpx
import pytest

from foundation.domain.errors import LimitReached, Unavailable
from foundation.domain.plans import PLANS
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from products.prompt_diff.application import comparisons
from tests.conftest import World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/prompt-diff"
RUN = {
    "kind": "generated", "old_prompt": "Reply in JSON only.", "new_prompt": "Be warm.",
    "default_assertions": [{"type": "json_valid"}], "cases": [{"id": "hours", "input": "When are you open?"}],
}
TABLES = ("prompt_diff_comparisons", "prompt_diff_samples")


def recorded(old: str, new: str, *checks: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "kind": "recorded", "cases": [{"id": "a", "assertions": list(checks)}],
        "old_outputs": [{"case": "a", "output": old}], "new_outputs": [{"case": "a", "output": new}], **more,
    }


JUDGED = recorded("Thank you", "Thank you", {"type": "judge", "value": "polite"}, judge=True)
SIMPLE = recorded("yes", "no", {"type": "equals", "value": "yes"})


async def compare(world: World, client: httpx.AsyncClient, body: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(f"{BASE}/comparisons", json=body)
    assert response.status_code == 202 and response.json()["status"] == "working", response.text
    await world.work()
    return (await client.get(f"{BASE}/comparisons/{response.json()['id']}")).json()


async def test_the_example_from_start_to_report(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    done = await compare(world, client, (await client.get(f"{BASE}/example")).json())
    assert (done["status"], done["cases"], done["regressed"], done["fixed"]) == ("ready", 8, 4, 1)
    assert any("Never promise" in rule for rule in done["result"]["text"]["removed_rules"])
    url = f"{BASE}/comparisons/{done['id']}"
    report = await client.get(f"{url}/report.md")
    assert "`late-parcel` | regressed | 2/2 | 0/2" in report.text and "p = 0.375" in report.text
    position = [c["id"] for c in done["result"]["cases"]].index("late-parcel")
    case = (await client.get(f"{url}/cases/{position}")).json()
    assert case["id"] == "late-parcel" and [o["side"] for o in case["outputs"]] == ["old", "new", "old", "new"]
    assert case["outputs"][1]["output"].startswith("Sure, happy to help!")
    assert (await client.get(f"{url}/cases/8")).status_code == 404
    inputs = (await client.get(f"{url}/inputs")).json()
    assert len(inputs["cases"]) == 8 and inputs["old_prompt"].startswith("You triage")
    assert (await client.get(f"{BASE}/comparisons")).json()[0]["regressed"] == 4
    assert (await client.delete(url)).status_code == 204 and (await client.get(url)).status_code == 404


async def test_the_ai_runs_both_prompts(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    world.model.answers = [{"output": '{"open": 9}'}, {"output": "Sure! We open at 9."}]
    done = await compare(world, client, RUN)
    assert (done["regressed"], done["samples"], done["done"]) == (1, 2, 2)
    assert world.model.prompts == ["When are you open?"] * 2
    failure = done["result"]["cases"][0]["new_failures"][0]
    assert failure["label"] == "json_valid" and "not JSON" in failure["detail"]


async def test_many_samples_take_several_jobs(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    world.model.answers = [{"output": "{}"}] * 20
    started = (await client.post(f"{BASE}/comparisons", json=RUN | {"repeat": 10})).json()
    url = f"{BASE}/comparisons/{started['id']}"
    assert await world.worker.run_one()
    working = (await client.get(url)).json()
    assert (working["status"], working["done"], working["samples"]) == ("working", 8, 20)
    assert (await client.get(f"{url}/report.md")).status_code == 409
    await world.work()
    done = (await client.get(url)).json()
    assert done["status"] == "ready" and done["result"]["cases"][0]["old"]["passed"] == 10


async def test_the_judge_must_quote_the_output(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    good, invented = ({"passed": True, "quote": q, "reason": "r"} for q in ("Thank you", "kind regards"))
    world.model.answers = [good, invented]
    case = (await compare(world, client, JUDGED))["result"]["cases"][0]
    assert case["status"] == "undecided" and case["old"]["passed"] + case["new"]["passed"] == 1
    assert "not in the output" in (case["old"]["notes"] + case["new"]["notes"])[0]
    world.model.prompts.clear()
    unjudged = await compare(world, client, JUDGED | {"judge": False})
    assert unjudged["undecided"] == 1 and world.model.prompts == []


async def test_without_ai_recorded_outputs_still_work_and_say_why(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    failed = await compare(world, client, RUN)
    assert failed["status"] == "failed" and "not switched on" in failed["error"] and failed["result"] is None
    judged = await compare(world, client, JUDGED)
    assert judged["status"] == "ready" and "not switched on" in judged["result"]["cases"][0]["old"]["notes"][0]
    assert (await compare(world, client, SIMPLE))["regressed"] == 1
    world.model.answers = [{"output": "{}"}, Unavailable("The AI service is busy.")]
    partly = await compare(world, client, RUN)
    assert partly["status"] == "ready" and partly["undecided"] == 1
    world.model.prompts.clear()
    world.model.answers = [LimitReached("Your AI budget is used up.")] * 4
    assert "budget" in (await compare(world, client, RUN | {"repeat": 10}))["error"]
    assert len(world.model.prompts) <= 8


async def test_only_the_texts(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    body = {"kind": "text", "old_prompt": "Never swear.\nBe kind.", "new_prompt": "Be kind.", "cases": [{"id": "a"}]}
    text = (await compare(world, client, body))["result"]
    assert text["cases"] == [] and text["text"]["removed_rules"] == ["Never swear."]
    assert text["text"]["missing_variables"] == {"a": ["input"]}


async def test_a_hostile_pattern_does_not_stop_the_others(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    text = "a" * 60 + "!"
    slow = recorded(text, text, {"type": "regex", "value": "(a+)+$"}, {"type": "contains", "value": "z"})
    case = (await compare(world, client, slow))["result"]["cases"][0]
    assert case["status"] == "same_fail" and "took too long" in case["new"]["notes"][0]


async def test_bad_input(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    bad: list[dict[str, Any]] = [
        {}, {"kind": "recorded"}, recorded("a", "b"), recorded("a", "b", {"type": "nope"}), RUN | {"repeat": 21},
        RUN | {"old_prompt": ""}, RUN | {"cases": [{"id": "a"}]}, RUN | {"cases": [{"id": str(i)} for i in range(501)]},
        SIMPLE | {"old_outputs": [{"case": "a"}]}, SIMPLE | {"old_outputs": [{"case": "b", "output": "x"}]},
    ]
    for body in bad:
        response = await client.post(f"{BASE}/comparisons", json=body)
        assert response.status_code == 422, str(body)[:80]
    odd = b'{"kind":"recorded","cases":[{"id":"a","assertions":[{"type":"json_equals","path":"a","value":%s}]}]}'
    for value in (b"NaN", b"[" * 100 + b"]" * 100, b"1e999"):
        assert (await client.post(f"{BASE}/comparisons", content=odd % value)).status_code == 422
    nul = await compare(world, client, recorded("a\x00", "a", {"type": "contains", "value": "a"}))
    assert nul["result"]["cases"][0]["status"] == "same_pass"


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, bob = await world.sign_up("ann@example.com"), await world.sign_up("bob@example.com")
    url = f"{BASE}/comparisons/{(await compare(world, ann, SIMPLE))['id']}"
    attempts = [
        bob.get(url), bob.get(f"{url}/inputs"), bob.get(f"{url}/cases/0"), bob.get(f"{url}/report.md"), bob.delete(url),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    assert (await bob.get(f"{BASE}/comparisons")).json() == []


async def test_the_database_itself_separates_customers(world: World) -> None:
    await compare(world, await world.sign_up("sam@example.com"), SIMPLE)
    async with world.services.database.transaction() as db:
        for table in TABLES:
            assert (await (await db.execute(f"SELECT count(*) AS n FROM {table}")).fetchone())["n"] == 0
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        for table in TABLES:
            assert (await (await db.execute(f"SELECT count(*) AS n FROM {table}")).fetchone())["n"] > 0


async def test_paging_and_plan_limit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    monkeypatch.setitem(PLANS, "free", PLANS["free"].__class__(**{**vars(PLANS["free"]), "storage_items": 3}))
    size = len('{"old_prompt": null, "new_prompt": null, "default_assertions": [], "cases": []}') + 100
    monkeypatch.setattr(comparisons, "STORAGE_ITEM", size)
    answers = await asyncio.gather(*(client.post(f"{BASE}/comparisons", json=SIMPLE) for _ in range(5)))
    codes = sorted(r.status_code for r in answers)
    assert codes[0] == 202 and codes[-1] == 402 and codes.count(202) == 3
    first = (await client.get(f"{BASE}/comparisons?limit=2")).json()
    rest = (await client.get(f"{BASE}/comparisons?limit=2&before={first[-1]['id']}")).json()
    assert len({r["id"] for r in first + rest}) == 3 and len(rest) == 1


async def test_a_retried_job_pays_for_each_call_once(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = f"{BASE}/comparisons/{(await client.post(f'{BASE}/comparisons', json=RUN)).json()['id']}"
    world.model.answers = [{"output": "{}"}, RuntimeError("bug"), {"output": "no"}]
    assert await world.worker.run_one()
    async with world.services.database.transaction() as db:
        await db.execute("UPDATE jobs SET run_at = now()")
    await world.work()
    assert (await client.get(url)).json()["status"] == "ready" and len(world.model.prompts) == 3
    world.model.answers = [RuntimeError("bug")] * 2 * MAX_ATTEMPTS
    failing = (await client.post(f"{BASE}/comparisons", json=RUN)).json()["id"]
    for _ in range(MAX_ATTEMPTS):
        assert await world.worker.run_one()
        async with world.services.database.transaction() as db:
            await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")
    after = (await client.get(f"{BASE}/comparisons/{failing}")).json()
    assert after["status"] == "failed" and "app failed" in after["error"]


async def test_a_repeated_step_does_not_start_a_second_row_of_jobs(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    world.model.answers = [{"output": "{}"}] * 20
    await client.post(f"{BASE}/comparisons", json=RUN | {"repeat": 10})
    async with world.services.database.transaction() as db:
        await db.execute("INSERT INTO jobs (kind, payload, org_id) SELECT kind, payload, org_id FROM jobs")
    await world.work()
    assert len(world.model.prompts) == 20


async def test_a_misspelled_field_is_refused(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    for body in (
        SIMPLE | {"default_assertion": [{"type": "json_valid"}]},
        SIMPLE | {"cases": [{"id": "a", "assertion": [{"type": "json_valid"}]}]},
        SIMPLE | {"old_outputs": [{"case": "a", "output": "yes", "eror": "x"}]},
    ):
        assert (await client.post(f"{BASE}/comparisons", json=body)).status_code == 422

# Prompt diff

Run an old and a new prompt over the same cases and see what the change broke.

![Which cases a prompt change broke, and why](docs/images/main.png)

## What it does

You changed a prompt. Prompt diff shows which answers got worse, which got better, and which rules you lost
on the way. It is for people who run a prompt in a product and have a list of cases that must keep working.

There are three ways to compare:

- **Run both prompts with the AI.** The service runs the old and the new prompt over your cases, up to 20 times each.
- **Outputs you recorded.** Bring outputs of any model as JSON lines. This needs no AI.
- **Only the prompt texts.** See changed lines, lost rules and variables without a value.

Each case has assertions: a text that must or must not appear, a pattern, a list of allowed answers, a word
limit, valid JSON, certain JSON keys or values, or a criterion that the AI judges.

A case ends up as regressed, less reliable, fixed, more reliable, still failing, still passing or undecided. Open it to
read the outputs next to each other. A comparison can be downloaded as Markdown for a pull request, and used as the
start of the next one.

![One case, with the outputs of both prompts](docs/images/case.png)

## How it works

```
prompts, cases, outputs
        │  check the input, remove keys that are known by their form
        ▼
     Postgres ──► worker: AI calls (only if asked), each output saved as it arrives
        │
        ▼
 assertions on every output ──► pass, fail or undecided for each sample
        │
        ▼
 share of passing samples, before and after ──► status of the case ──► report
```

A line `=== user ===` splits a prompt into its system and user parts. `{{name}}` is filled in from the case, once,
so braces inside a value are never expanded.

- **Regressed**: more than half of the samples passed before, and now half or fewer do. **Fixed** is the reverse.
- **Less reliable** and **more reliable**: the share changed, but did not cross one half.
- **Undecided**: an output is missing, or an assertion could not be decided.

The report also gives an exact McNemar test of regressed against fixed cases. It says whether the overall shift
could be chance.

## Where AI is used, and how it is checked

- **Running prompts.** The model receives your prompt and the variables of one case.
- **`judge` assertions.** The model gets one criterion and one output, and must copy the words that decide it.
  Code checks that the quote is in the output. A quote that is not there, or a pass without a quote, makes the
  result undecided. It never counts as a pass.

All other assertions, the prompt text comparison and the statistics are plain code. Without an Anthropic key,
recorded outputs and prompt texts work fully, and `judge` assertions are undecided.

## How good it is

The bundled example is an invented shop with 8 cases, 2 samples each. The change in it was written to break four
cases and to fix one. The comparison finds exactly these:

```sh
uv run pytest -q tests/unit/test_prompt_diff.py -k example
```

This shows that the comparison is right for known outputs. It does not show how well the AI judge decides. Live
model output has not been tried: neither running prompts nor `judge` has been measured with the real model.

## Try it with the API

```sh
curl http://127.0.0.1:8000/api/v1/prompt-diff/comparisons \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"name": "Shorter greeting", "kind": "recorded",
       "cases": [{"id": "opening-hours", "assertions": [{"type": "contains", "value": "9"}, {"type": "max_words", "value": 12}]}],
       "old_outputs": [{"case": "opening-hours", "output": "We open at 9."}],
       "new_outputs": [{"case": "opening-hours", "output": "Good question! We open early every day."}]}'
```

```json
{"id": "01a2a698-5f9e-782a-b80a-5dbe465b93be", "status": "working", "cases": 1, "samples": 2, "result": null, ...}
```

```sh
curl http://127.0.0.1:8000/api/v1/prompt-diff/comparisons/$ID -H "Authorization: Bearer $KEY"
```

```json
{"status": "ready", "regressed": 1, "fixed": 0, "undecided": 0,
 "result": {"cases": [{"id": "opening-hours", "status": "regressed",
   "new_failures": [{"label": "contains \"9\"", "status": "fail", "detail": "text not found"}], ...}], "p_value": 1.0}, ...}
```

```sh
curl http://127.0.0.1:8000/api/v1/prompt-diff/comparisons/$ID/report.md -H "Authorization: Bearer $KEY"
```

```
| Case | Change | Before | After | Failures after |
|---|---|---|---|---|
| `opening-hours` | regressed | 1/1 | 0/1 | `contains "9": text not found` |
```

In a build, fail when `regressed` or `undecided` is above 0. A misspelled field is refused, because a case whose
assertions are ignored would always pass.

## Limits

- 500 cases, 30 assertions for each case, 2,000 recorded outputs on each side, 200 AI calls for each comparison.
  A prompt has up to 50,000 characters and 2,000 lines. A request has up to 5 MB.
- One sample for each prompt is weak evidence. An unchanged prompt that passes 9 times out of 10 looks regressed in
  9% of such comparisons, by chance alone. Use more samples for cases that matter.
- Prompts run on the one model that the operator set, and the answer is requested inside a JSON field. A prompt can
  behave differently in your own product, for example with code fences. Record your own outputs if that matters.
- The list of lost rules looks for English words such as `never`, `must` and `at most`. Prompts in other languages
  still get the line comparison, but no such list.
- `min_words` and `max_words` count parts between spaces. They do not work for Chinese, Japanese or Thai.
- A pattern that takes longer than half a second on an output is stopped, and the case is undecided.
- The page shows the first 20 samples of each side and the first 20,000 characters of an output.

## Data and privacy

Prompts, cases, outputs, verdicts and results are stored until someone deletes the comparison. Everyone in the
organization can see and delete them. The email address of the person who added a comparison is kept with it.
Deleting removes all of it at once. Daily backups keep a copy for 14 more days.

Keys and tokens that are known by their form are replaced before anything is saved, and the page says how many. A
password in plain words is not recognized.

Anthropic receives the prompts and variables when you run prompts with the AI, and the outputs and criteria when the
AI judges. Comparing recorded outputs without the judge, or only texts, sends nothing.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/prompt_diff/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.

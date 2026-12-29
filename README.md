# Pi harness evaluation MVP

This evaluates the real Pi CLI on one trusted Harbor coding task. Harbor's deterministic verifier owns the correctness reward. The Pi adapter exports a sanitized ATIF v1.7 trajectory; Pydantic Evals reports correctness, agent health, runtime and measured usage separately. A local fixture demonstrates the report without Docker or credentials.

## Fast harness iteration (Windows PowerShell)

Use this checkout next to `../harness`. From the repository root run `uv sync --locked` once. With the project virtual environment on PATH, the only commands are:

```powershell
eval run all
eval run runs
eval run runs --repeat 3
eval compare
eval compare 001 002
eval compare 001
eval history
```

In a fresh PowerShell terminal use `$env:Path = "$PWD\.venv\Scripts;$env:Path"` or prefix the commands with `uv run` (for example `uv run eval history`). No PowerShell activation script is required. `runs` is the current task name. Each invocation of run gets a single sequential ID, including a suite. Comparisons use the last two IDs, the two supplied IDs in order, or the supplied ID followed by the latest. Positive deltas mean the second run used more. --repeat stores every trial under one ID and compares means of completed trials, along with pass counts and the cost range. Differences inside that range are noise. History timestamps are UTC.

Live runs require Docker running Linux containers and either a ChatGPT subscription (`--codex`, see below) or OPENAI_API_KEY. Running a task sends prompts and selected code to OpenAI and incurs API usage. Only evaluate trusted tasks and harnesses. Without `--codex`, the generated agent can execute commands with the API key in its environment and has internet access. No global Pi sessions, subscription login or config are mounted. Set EVAL_TIMEOUT to override the 1800 second agent limit per task.

Each run freezes working copies of .pi/{agents,skills,prompts,extensions}, .pi/settings.json, .pi/models.json and scripts/setup.mjs, including untracked resources. Keep secrets out of these folders. See jobs/eval/<id>/harness and run.json. A suite shares one snapshot. The task image is built on the first cache miss from the task environment and eval_runtime alone. Later edits to the harness never enter the build context. Pi 1.12.0 and the locked npm dependencies (pi-subagents 0.91.0 and pi-btw 0.11.1) are preinstalled. Update eval_runtime/package.json and its lock together when changing npm dependencies.

The CLI directly uses Docker with the existing Harbor task layout. Each task needs an environment/Dockerfile based on the runs template with a node user, Pi, Python and starter in /app, instruction.md, task.toml and tests/test.sh writing a binary reward to /logs/verifier/reward.txt. A trial installs the snapshot in a fresh container, invokes /go, and checks the resulting /app in a separate network-disabled verifier. Pass requires Pi completion and reward 1. A failed trial keeps the end of the verifier output as `verifier` in the run JSON. The lower-level Harbor/ATIF adapter below is separate.

Metrics come from assistant messages in trial-local parent and child logs. A parent usage summary is used only when its child session is absent. In that case tool and request counts are lower bounds. Cost is Pi's estimate. Duration covers the agent, excluding build and verification. Raw session text is discarded with the container, except in `--codex` runs.

## Isolated evaluation with a ChatGPT subscription

```powershell
uv run eval login                              # once, opens the browser
uv run python tests/codex_smoke.py             # free check, no model calls
uv run eval run returns --repeat 3 --codex
```

This runs the real Pi and harness snapshot in Docker, as `eval run` does, but on your ChatGPT plan's Codex limits instead of an API key.

- The login stays on the host in `~/.codex-harness/auth.json`, separate from your normal Codex and Pi logins so token refreshes don't clash. Treat that file like a password. Set HARNESS_CODEX_HOME to move it. A file made with `codex login` in that folder works too.
- The trial container has no internet, DNS or route to the host. Its only exit is a relay container that forwards to a proxy on the host's loopback interface. The proxy accepts only Codex model requests carrying a per-run placeholder token, and adds the real login.
- Prompts, code and tool output are still sent to OpenAI. A task cannot download packages, so install dependencies in its Dockerfile.
- The harness keeps its `openai/<model>` assignments. The trial maps them to the pinned Pi's Codex catalog and uses server-sent events. A role model missing from that catalog stops the trial before any request.
- `upstream` in run.json counts responses by HTTP status, measured on the host. A usage limit or rejected login ends the series. Cost stays Pi's API-price estimate, not a charge.
- Transcripts are kept in `jobs/eval/<id>/sessions/<task>/<trial>` because they hold no credential. Review them before sharing.
- Do one `--codex` run at a time per login. Compare runs of the same mode: `eval compare` warns when modes differ.

Isolation was checked with Docker Desktop on Windows. The proxy listens on 127.0.0.1, which containers on a native Linux Docker engine cannot reach. The Harbor/ATIF adapter below still needs an API key and runs Pi without the harness.

## Credential-free host verification

Use Python 3.13 and uv 0.12.10 from the repository root. Provision `.venv` once using the public PyPI sources pinned in `uv.lock`; that step can use the network:

```sh
uv sync --locked --no-python-downloads
```

The rest of this section uses installed dependencies, not a model endpoint:

```sh
uv sync --offline --locked --no-python-downloads
uv run --offline --locked python -m pytest -q
uv run --offline --locked atif validate tests/fixtures/good-trial/agent/trajectory.json
uv run --offline --locked python -m pi_eval report tests/fixtures/good-trial
uv run --offline --locked python -m pi_eval report tests/fixtures/good-trial --test-judge
```

The tests convert Pi JSONL against Harbor 0.32.0's actual trajectory models and test the task-side privacy filter as a separate subprocess. They also load the adapter through Harbor's factory, validate the installed Harbor task layout, and run the deterministic verifier locally. No fake executor result establishes Docker or provider integration.

To see the task's pass/fail behavior independently of Harbor:

```sh
uv run --offline --locked python -B tasks/runs/tests/verify.py tasks/runs/solution/runs.py
# exits 0: all deterministic cases pass
uv run --offline --locked python -B tasks/runs/tests/verify.py tasks/runs/environment/runs.py
# deliberately exits 1: the starter does not merge adjacent equal values
```

## Docker and Harbor (credential-free)

These require Docker with Linux containers and Docker Compose. Building with a cold cache provisions the public Node base image, Debian packages and exact Pi npm version (`@earendil-works/pi-coding-agent@1.12.0`, with a frozen `package-lock.json`). Docker packaging and the trial below have not been executed on the Windows host without Docker.

```sh
docker build -t pi-eval-runs:1.12.0 tasks/runs/environment
docker run --rm --network none --entrypoint pi pi-eval-runs:1.12.0 --version
uv run --offline --locked python -m pi_eval.harbor_cli run --path tasks/runs --agent oracle --env docker --jobs-dir jobs --job-name runs-oracle
```

The `pi_eval.harbor_cli` entry point runs the installed Harbor CLI with telemetry, implicit dotenv loading and LiteLLM catalog network lookups disabled. The expected version is `1.12.0`. Harbor builds the task from its own Docker context for this job; the first two commands are an independent image smoke test. Expect `1` in `jobs/runs-oracle/<trial>/verifier/reward.txt` and `verifier_result.rewards.reward` in that trial's `result.json`. Optionally run the same trial with `--agent nop --job-name runs-nop` instead and check for reward `0`. The oracle and verifier live outside the image context and are supplied by Harbor when needed. Neither trial invokes a model or proves the Pi adapter's live-provider integration.

## Manual opt-in Pi trial (may incur provider charges)

Do not run this path unless explicitly authorized for a paid trial. Export **only** the selected provider's credential by name in the Harbor process environment (e.g. `OPENAI_API_KEY` for OpenAI, or `ANTHROPIC_API_KEY` for Anthropic) using your ordinary secret injection mechanism. Do not put a value in a command, Harbor `--agent-env`, a `.env` file or task config. The example uses a public model ID, not a credential. The trial sends its instruction and subsequent Pi-visible task/tool context to that provider.

```sh
uv run --offline --locked python -m pi_eval.harbor_cli run --path tasks/runs --agent pi_eval.agent:PiAgent --model openai/gpt-4.1-mini --agent-kwarg allow_paid=true --env docker --jobs-dir jobs --job-name runs-pi
```

Use the exact `openai/<id>` or `anthropic/<id>`: the adapter rejects a resolved provider/model that differs from the request, including fuzzy aliases. The default version must match Pi inside the task; for a deliberate version change, update `package.json`, regenerate the npm lock against the public registry, rebuild, and pass `--agent-kwarg pi_version=<installed-version>`. The adapter gives Pi a temporary home and config, disables persistent sessions and local extensions/skills/MCP/context/prompt/theme discovery, and only forwards the selected provider credential for the Pi command. No host Pi profile or Docker socket is mounted in the task. This is an evaluation of a trusted task, not a sandbox for adversarial prompts: Pi and its tools can see the credential, and visible text/tool arguments and outputs are retained. Don't use tasks with secrets. Exact forwarded credential echoes are redacted; transformed or encoded values are not detected.

Inside the task, the adapter discards Pi stderr and projects JSONL to known fields before Harbor can see or stream it. Streaming/retry snapshots, provider metadata, private thinking, and signatures are not exported. Look in `jobs/runs-pi/<trial>/` for `result.json`, `verifier/reward.txt` (when the verifier ran), `agent/pi-run.json` (safe status, detected version, model and exit code), and `agent/trajectory.json` (when evidence is representable). Completion requires a successful final assistant message with the expected model identity, tool results before the next message or settlement, a settled run, and a zero Pi exit. An earlier `agent_end` does not establish successful completion. Errors, aborts, truncation, and malformed events remain distinguishable from a completed run. Valid prefixes can be exported for incomplete or failed runs; malformed streams do not fabricate an ATIF artifact.

## Report contract

```sh
uv run --offline --locked python -m pi_eval report "jobs/runs-pi/<trial>"
```

The CLI writes one versioned JSON report to stdout. A report can describe a failed trial without itself exiting nonzero. The numeric `reward` comes only from Harbor's `verifier_result.rewards.reward`: zero is a measured failure; unavailable or malformed values are `null`. `reward_status=excluded` marks an observed reward that Harbor declares invalid for aggregation; a non-boolean `reward_valid` is malformed. `trial_status`, `agent_status`, and `trajectory_status` show distinct execution and artifact conditions. Invalid timing, contradictory Pi exit status, or invalid ATIF usage is reported separately and does not erase an otherwise valid verifier reward. Missing duration, counters and token fields are `null`, not zero. Pi usage totals include reported assistant, tool-result, and compaction usage; they aren't imputations for unmeasured turns. Tool-result usage is attributed to its calling step. Compaction contributes only to the final metrics, never to conversation text or step count. A valid ATIF prefix can have lower totals than a completed run.

`--test-judge` uses Pydantic AI's local `TestModel`. Its typed output is a demonstration, not an assessment of correctness. The Python API accepts a separately opted-in live `Judge(model=..., allow_live=True)` configured by the caller; there is no live judge command. Only scalar operational status, duration and token/tool counts go to the judge, not prompts, paths, model IDs, trajectory text or reward. A failed judge is marked separately and cannot supply or replace the Harbor reward.

## Local interactive evaluation with ChatGPT

From Windows PowerShell use `uv run python -m pi_eval.local returns` for the SQLite order service or `uv run python -m pi_eval.local runs` for the original smoke test. Pi uses your local login and tools in a fresh temporary Git repository. This is a trusted local task, not an OS sandbox. Submit the prefilled prompt and use /quit after completion to trigger network-disabled Docker verification.

The returns task states only the outcome, so the harness chooses its own stages. Its verifier also checks CLI errors for a wrong argument count, an unopenable database and a locked one. Runs up to 007 used an older prompt that named the stages and a verifier without those checks, so do not compare them with later runs. The task includes a warehouse reconciliation defect. A repair is observed only if QA or review reports FAIL and another implementation pass follows. First-pass success is valid. The final verifier checks the candidate independently. Inspect tasks.returns.stages in the run JSON for ordered role outcomes, model and effort. These are worker-reported outcomes, not proof of the actions taken. The next run compares with the most recent evaluation of the same task.

The bookings task is a Node service on an append-only file. It reuses the kinds of mistakes seen in earlier runs in a setting where remembered fixes do not apply: a shared helper that keeps its lock after a failure, a shared overlap check with a hidden defect, half-finished writes, checks made before taking the lock, replayed requests and errors raised outside the new code. `tests/test_bookings.py` breaks the reference solution once per mistake and requires the verifier to notice.

Add `--repeat 3` to run several trials under one ID. Each opens its own Pi session, and an unfinished trial stops the series. Every stage records its repair cycle, tokens, requests, tool calls and cost, and `repairs` counts implementation passes that followed a failed check.

Local runs keep raw Pi transcripts in `jobs/eval/<id>/sessions/<trial>`. `jobs/` is ignored by Git, but the transcripts contain prompts, code and command output, so review them before sharing. Docker runs still discard theirs because the API key is present in that environment. Interactive workers come from your global Pi install, so run the harness setup before evaluating changed roles.

Add `--headless` to run without the UI. It uses the same login but loads the snapshot's roles from the disposable project, so the global install can stay older. The supervisor bridge setting still comes from the global install.

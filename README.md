# Pi harness evaluation MVP

This evaluates the real Pi CLI on one trusted Harbor coding task. Harbor's deterministic verifier owns the correctness reward. The Pi adapter exports a sanitized ATIF v1.7 trajectory; Pydantic Evals reports correctness, agent health, runtime and measured usage separately. A local fixture demonstrates the report without Docker or credentials.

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

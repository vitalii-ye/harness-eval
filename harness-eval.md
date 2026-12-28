# Pi harness evaluation MVP

Status: delivered and verified offline; Docker and live-provider checks deferred. Two repair cycles. Independent final QA and static review passed on the current tree (mission `0ad87812-7618-4ffc-b5c7-9860cae214b9`). Design and TDD from mission `2a25e9e7-3515-4267-a757-9ec9b0c6505b` were carried forward.

## Scope and contract

- Evaluate the actual Pi CLI, initially matching the installed `@earendil-works/pi-coding-agent` 1.12.0. Use a clean baseline configuration, record the tested version and selected model, and distinguish it from the current user's private Pi profile. Support changing the model/version explicitly where reasonable.
- Harbor orchestrates one or more small, trusted, deterministic coding tasks in Docker. A Harbor Pi adapter invokes Pi in the task workspace and produces native ATIF; Harbor verifier reward is the source of truth for task correctness.
- Preserve useful auditable measurement artifacts (ATIF, Harbor results, a machine-readable evaluation report). Measure task correctness, runtime, and available tool/usage counters; treat missing measurement data distinctly from zero. Classify unsuccessful agent/infrastructure and invalid/unavailable artifacts visibly, rather than presenting them as success.
- Use Pydantic Evals for deterministic evaluation/reporting of runs and Pydantic AI for optional schema-validated model judging; the optional judge does not alter Harbor reward. Default replay/test flow needs no credentials. Make live model use and data sent to a judge explicit and opt-in.
- Provide Docker build/run instructions, reproducible dependencies where practical, and a fixture-based host workflow to validate conversion/scoring without Docker or API keys. Use trusted example tasks only; do not copy private host credentials/config, expose Docker to task containers, or start a paid trial automatically.

## Non-goals

No hosted web service, deployment, automatic uploads, public dataset fetching, TUI/extension parity guarantees, broad benchmark claims, or adversarial/exploit tasks.

## Acceptance

- [x] Runnable documented host workflow tests Pi JSONL conversion (completed messages, tool call/result linkage, usage, failure/partial output, private-reasoning omission in exported ATIF) using the installed Harbor ATIF schema or official validator. No external model credentials required.
- [x] Included Harbor task has a deterministic verifier and a discoverable real Pi adapter. Host oracle passes and starter fails; README documents Docker commands and artifacts.
- [x] Docker packaging and runner instructions with locked Pi installation, named credential forwarding, and no host Pi profile/Docker socket mount in task containers. Actual Docker execution tracked separately.
- [ ] On a Docker-enabled machine, verify container builds and Harbor trial execution; any paid live model run requires explicit credentials and opt-in. Track these as deferred independently of offline acceptance.
- [x] Offline Pydantic Evals report covers task reward and operational/trajectory measurements; optional Pydantic AI judge has typed results and a credential-free test. Malformed/missing inputs have documented, tested behavior.
- [x] `workflow.yaml` maps verification to affected files; independent QA and static review match the delivered tree.

## Known environment constraints

Host Python 3.13.11, uv, Node 22 and Pi 1.12.0 are available. `docker version` returned `docker: command not found`; WSL listed no distributions. No live trial or hosted deployment authorized by this plan. No prior files or Git history existed; initialized an empty repository.

## Delivery evidence

- Discovery: original report from workflow `f9ea804f-5e47-4772-a98d-40090d553a8c`, explorer `88dabcd7-5e5e-48f7-91aa-4fe743cdf8ea`, reused without new delegation.
- Architecture `114c6706-8f59-406a-a0cd-503ce7e662f6`: use a custom Harbor `BaseAgent` with allowlisted conversion and isolated Pi config, real Harbor ATIF models, authoritative verifier reward, deterministic Pydantic Evals, and optional typed Pydantic AI. The included task will implement integer run-length encoding and have separate starter, oracle, and verifier. Harbor 0.32.0's existing Pi adapter can emit reasoning text, so the default adapter is not the privacy boundary.
- TDD `2da20a3b-0d6d-4a92-971c-9de0762c70fe`: four test modules and four fixture files under `tests/`; `python -B -m unittest discover -s tests -v` ran 15 tests, expected red (exit 1 with missing implementation/task files). Parent confirmed Python syntax and fixture parsing (exit 0). Neither check establishes behavioral correctness.
- First implementation attempt `7f542c35-c9cd-4602-b917-4008e696e366` stopped without production edits: the uv cache lacked dependencies, and the synchronous supervisor could not clarify public package provisioning. This historical blocker was resolved before the next implementation attempt.
- Sigma `db056134-6982-4034-9585-b459c281fb13` implemented the adapter and privacy filter, real Harbor ATIF conversion, deterministic Pydantic Evals/reporting, optional TestModel judge, local coding task, Docker packaging, and lockfiles. Provisioning was limited to ordinary public pinned dependencies in the project environment; no model provider was contacted.
- QA `7080df57-c3dd-46bd-ae62-e04625097834` passed the registered replay commands but found four defects: malformed/late events, contradictory report artifacts, unverified model identity, and stale version state. Repair `16f3cd40-d15b-4f4d-8ef2-691e3b34de37` addressed all four with regression tests.
- The workflow timed out at 30 minutes during read-only QA `741775c6-482c-4984-9a6e-9e71ef427737`; it could not be resumed in place. Replacement QA `4eae087e-c7bb-4993-ba91-cb12d90c1ec0` and parent executed all seven safe `workflow.yaml` commands (exit 0); 31 tests and 40 subtests passed, official ATIF validator accepted the fixture, Harbor discovers the adapter, fixture reward stayed 1.0 with or without the TestModel judge. QA ran the host verifier: oracle exit 0, starter exit 1 as expected. Repaired product tree (31 files) SHA-256: `2f9b5ddeaaea69bec340dbb0016ecaf8f72ba1364d4e259ee90a3cdc2f92b293`.
- Initial static review `d7d27169-3f7f-4999-8db2-6644eb202e5b` timed out. Revived review `34d1df9e-6b9c-4c85-aa49-f3300d5f767e` found undercounting of Pi tool-result and compaction usage. Delegated repair `e0e0010a-35a0-48bb-af9b-d739da6ba424` could not start due to subscription quota. On user's continuation, the parent applied the scoped cycle-two repair after reproducing five failing subtests. Tool usage is attributed to the calling step; numeric compaction usage contributes only to final metrics, with an ATIF note and no private summary. Regression coverage checks projection, duplicate snapshots, malformed numbers and missing versus zero.
- Final QA `52d81fbb-cfcf-45a8-a055-1146d927ff59` resolved `offline-validation`: all seven safe workflow commands exited 0, full suite 34 tests/46 subtests; targeted suite 20 tests/24 subtests. Parent ran official ATIF validation on regenerated tool/compaction data and confirmed replay totals of 57 input, 7 output and reported cost 0.375 with verifier reward unchanged at 1.0. Final static review `a358bf49-684f-4cf6-91f7-ca6325c7fc50` passed. Parent confirmed unchanged product tree (31 files) SHA-256 `b50fa1f6d7d88bb025aeeb33078d2d02e7768ae3879390c9380b5ca96e00e029` after QA and review.

- Handoff recheck: product hash and native Pi session matched the recorded delivery. Offline pytest passed again (34 tests and 46 subtests), and the official ATIF validator accepted the fixture again. Docker lookup still exited 1. See the latest `handoff` entry in the audit trail.

## Outstanding checks and next step

Only environment-dependent checks remain. Preserve working changes and rerun the relevant verification on a Docker-enabled host; do not replay completed implementation.
- `docker-build`: deferred because Docker is unavailable. On a Docker-enabled host, run `docker build -t pi-eval-runs:1.12.0 tasks/runs/environment` and `docker run --rm --network none --entrypoint pi pi-eval-runs:1.12.0 --version`; expect `1.12.0`.
- `harbor-trial`: deferred on this host. Run `uv run --offline --locked python -m pi_eval.harbor_cli run --path tasks/runs --agent oracle --env docker --jobs-dir jobs --job-name runs-oracle` on a Docker-enabled host and check `verifier/reward.txt` and trial `result.json` for reward 1.
- `harbor-pi-live`: deferred pending Docker, explicit paid authorization, and the named provider credential. Use the manual opt-in command in `README.md`; verify `agent/pi-run.json`, `agent/trajectory.json`, and independent verifier reward.

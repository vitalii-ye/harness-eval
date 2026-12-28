"""Harbor adapter and conversion from completed Pi events to ATIF v1.7."""

import asyncio
import re
import shlex
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from typing import Literal, Self

from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.options import AgentOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from pi_eval.wire import InvalidEvent, filter_stream, project

PI_VERSION = "1.12.0"
CREDENTIALS = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?"
_MODEL = r"[A-Za-z0-9][A-Za-z0-9._/-]*"
RunStatus = Literal["completed", "failed", "aborted", "incomplete", "malformed"]


@dataclass(frozen=True)
class Conversion:
    status: RunStatus
    trajectory: Trajectory | None = None
    diagnostics: tuple[str, ...] = ()


class RunState(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    status: RunStatus
    pi_version: str | None
    model: str
    returncode: int | None
    diagnostics: list[str]

    @model_validator(mode="after")
    def completion_requires_successful_execution(self) -> Self:
        if self.status == "completed" and (
            self.returncode != 0 or not re.fullmatch(_VERSION, self.pi_version or "") or self.diagnostics
        ):
            raise ValueError("Completed Pi state requires a detected version, zero exit and no errors.")
        return self


def _timestamp(ms):
    try:
        return datetime.fromtimestamp(ms / 1000, UTC).isoformat() if ms is not None else None
    except (ValueError, OSError, OverflowError):
        raise InvalidEvent from None


def _text(message):
    return "\n".join(block["text"] for block in message["content"] if block["type"] == "text")


def _metrics(usage):
    metrics = {}
    if "input" in usage:
        metrics["prompt_tokens"] = usage["input"] + usage.get("cacheRead", 0) + usage.get("cacheWrite", 0)
    for src, dst in (("output", "completion_tokens"), ("cacheRead", "cached_tokens")):
        if src in usage:
            metrics[dst] = usage[src]
    if "cost" in usage:
        metrics["cost_usd"] = float(usage["cost"]["total"])
    return metrics


def convert(lines: Iterable[str], *, pi_version: str, model: str, returncode: int) -> Conversion:
    provider, _, model_id = model.partition("/")
    session = None
    steps = []
    tool_calls = {}
    pending = set()
    totals = defaultdict(list)
    last_message = None
    last_stop = None
    settled = False
    aborted = False
    compaction_measured = False

    def record_usage(usage, step=None):
        metrics = _metrics(usage)
        if metrics and step is not None:
            existing = step.setdefault("metrics", {})
            for field, number in metrics.items():
                existing[field] = existing.get(field, 0) + number
        for field, number in metrics.items():
            totals[f"total_{field}"].append(number)
        return bool(metrics)

    try:
        for line in lines:
            if not line.strip():
                continue
            event = project(line)
            if event is None:
                continue
            kind = event["type"]
            if kind == "session":
                if session is not None:
                    raise InvalidEvent
                session = event["id"]
                continue
            if session is None or settled:
                raise InvalidEvent
            if kind == "agent_start":
                last_message = last_stop = None
                continue
            if kind == "agent_settled":
                settled, aborted = True, event["aborted"]
                continue
            if kind == "compaction_end":
                # Compaction contributes measured usage, not a conversation step.
                compaction_measured |= record_usage(event["result"]["usage"])
                continue

            message = event["message"]
            # Some event sources repeat a finished snapshot. Never count streaming updates.
            if "timestamp" in message and message == last_message:
                continue
            last_message = message
            role = message["role"]
            if role == "toolResult":
                call_id = message["toolCallId"]
                # Parallel results may be reordered within a batch, but may not
                # arrive after a new conversation step has already used that batch.
                if call_id not in pending or tool_calls[call_id] is not steps[-1]:
                    raise InvalidEvent
                pending.remove(call_id)
                step = tool_calls[call_id]
                step["observation"]["results"].append({"source_call_id": call_id, "content": _text(message)})
                record_usage(message.get("usage", {}), step)
                continue
            step = {"step_id": len(steps) + 1, "source": "agent" if role == "assistant" else "user",
                    "message": _text(message), "timestamp": _timestamp(message.get("timestamp"))}
            if role == "assistant":
                if "model" in message and (message["provider"], message["model"]) != (provider, model_id):
                    return Conversion("malformed", diagnostics=("pi_model_mismatch",))
                last_stop = message["stopReason"]
                record_usage(message["usage"], step)
                for block in message["content"]:
                    if block["type"] != "toolCall":
                        continue
                    call_id = block["id"]
                    if call_id in tool_calls:
                        raise InvalidEvent
                    tool_calls[call_id] = step
                    pending.add(call_id)
                    step.setdefault("tool_calls", []).append({"tool_call_id": call_id,
                        "function_name": block["name"], "arguments": block["arguments"]})
                    step.setdefault("observation", {"results": []})
            else:
                last_stop = None
            steps.append(step)

        for step in steps:
            if not step.get("observation", {}).get("results"):
                step.pop("observation", None)
        final_metrics = {k: sum(v) for k, v in totals.items()}
        if not isfinite(final_metrics.get("total_cost_usd", 0)):
            raise InvalidEvent
        trajectory = Trajectory.model_validate({
            "schema_version": "ATIF-v1.7", "session_id": session,
            "agent": {"name": "pi", "version": pi_version, "model_name": model}, "steps": steps,
            "notes": "Final metrics include Pi compaction usage not represented as a step."
                     if compaction_measured else None,
            "final_metrics": {"total_steps": len(steps), **final_metrics},
        }) if steps else None
    except (InvalidEvent, ValidationError):
        return Conversion("malformed", diagnostics=("invalid_pi_events",))

    if aborted or last_stop == "aborted":
        return Conversion("aborted", trajectory, ("pi_aborted",))
    if returncode != 0:
        return Conversion("failed", trajectory, ("pi_nonzero_exit",))
    if last_stop in {"error", "length"}:
        return Conversion("failed", trajectory, ("pi_unsuccessful_stop",))
    if not settled or last_stop != "stop" or last_message["role"] != "assistant" or pending:
        return Conversion("incomplete", trajectory, ("pi_unfinished",))
    return Conversion("completed", trajectory)


class PiOptions(AgentOptions):
    allow_paid: bool = False
    pi_version: str = PI_VERSION


class PiAgent(BaseAgent):
    capabilities = AgentCapabilities(atif=True)
    options_model = PiOptions

    def __init__(self, *args, extra_env=None, **kwargs):
        if extra_env:
            raise ValueError("Pi does not accept Harbor agent-env; export the selected provider variable.")
        super().__init__(*args, **kwargs)
        assert isinstance(self.options, PiOptions)
        provider, _, model_id = (self.model_name or "").partition("/")
        if provider not in CREDENTIALS or not re.fullmatch(_MODEL, model_id):
            raise ValueError("Specify a supported Pi model as openai/<id> or anthropic/<id>.")
        if not re.fullmatch(_VERSION, self.options.pi_version):
            raise ValueError("Specify the expected installed Pi semantic version.")
        self.provider, self.model_id = provider, model_id
        self.pi_version = None

    @staticmethod
    def _parse_model_name_for_connection(model_name, *, skip_model_parsing=False):
        # Pi resolves its own provider/model IDs; no LiteLLM registry at runtime.
        provider, _, model_id = model_name.partition("/")
        return (provider, model_id) if model_id else (None, model_name)

    @staticmethod
    def name() -> str:
        return "pi-eval"

    def version(self) -> str | None:
        return self.pi_version

    def _write(self, conversion, returncode=None):
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        trajectory_file = self.logs_dir / "trajectory.json"
        if conversion.trajectory is not None:
            trajectory_file.write_text(conversion.trajectory.model_dump_json(exclude_none=True), encoding="utf-8")
        else:
            trajectory_file.unlink(missing_ok=True)
        state = RunState(status=conversion.status, pi_version=self.pi_version,
                         model=self.model_name, returncode=returncode, diagnostics=list(conversion.diagnostics))
        (self.logs_dir / "pi-run.json").write_text(state.model_dump_json(), encoding="utf-8")

    def _require_opt_in(self):
        if not self.options.allow_paid:
            self._write(Conversion("failed", diagnostics=("paid_opt_in_required",)))
            raise PermissionError("Pi provider execution requires explicit paid opt-in.")

    @classmethod
    def preflight(cls, kwargs=None, env=None):
        if env:
            raise ValueError("Pi does not accept Harbor agent-env; export the selected provider variable.")
        if not cls.parse_options(kwargs, env).allow_paid:
            raise PermissionError("Pi provider execution requires explicit paid opt-in.")

    @classmethod
    def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None):
        provider, _, model_id = (kwargs.get("model_name") or "").partition("/")
        if provider not in CREDENTIALS or not re.fullmatch(_MODEL, model_id):
            raise ValueError("Specify a supported Pi model as openai/<id> or anthropic/<id>.")
        if not env.get(CREDENTIALS[provider]):
            raise ValueError(f"Export {CREDENTIALS[provider]} for the selected Pi provider.")

    async def setup(self, environment: BaseEnvironment) -> None:
        self.pi_version = None
        self._require_opt_in()
        try:
            result = await environment.exec(
                _isolated('version=$(PI_OFFLINE=1 pi --version 2>/dev/null) || exit; '
                          r'[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ ]] '
                          '&& printf "%s\\n" "$version"'), cwd="/app",
            )
        except Exception:
            result = None
        version = ((result.stdout or "").strip()
                   if result is not None and result.return_code == 0 else "")
        if re.fullmatch(_VERSION, version):
            self.pi_version = version
        if self.pi_version != self.options.pi_version:
            self._write(Conversion("failed", diagnostics=("pi_version_check_failed",)))
            raise RuntimeError("Pi version check failed in the task environment.")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        self._require_opt_in()
        if self.pi_version != self.options.pi_version:
            raise RuntimeError("Pi setup must succeed before execution.")
        key = CREDENTIALS[self.provider]
        credential = self._get_env(key)
        env = {key: credential} if credential else {}
        prompt = "\n" + instruction if instruction.startswith("@") else instruction
        args = shlex.join(["pi", "--mode", "json", "--no-session", "--no-extensions", "--no-mcp",
                           "--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files",
                           "--provider", self.provider, "--model", self.model_id, "--", prompt])
        # Harbor streams every exec stdout line into trial logs. Project in the task,
        # before it reaches Harbor; never let raw Pi stderr enter the merged stream.
        source = Path(__file__).with_name("wire.py").read_text(encoding="utf-8")
        filter_cmd = shlex.join(["python3", "-c", source, key])
        command = _isolated(f"{args} 2>/dev/null | {filter_cmd} 2>/dev/null; "
                            'statuses=("${PIPESTATUS[@]}"); '
                            'if (( statuses[1] != 0 )); then printf \'%s\\n\' \'{"type":"invalid"}\'; fi; '
                            'exit "${statuses[0]}"', key=key)
        failure = None
        try:
            result = await environment.exec(command, cwd="/app", env=env)
        except asyncio.CancelledError:
            self._write(Conversion("incomplete", diagnostics=("pi_execution_cancelled",)))
            raise asyncio.CancelledError from None
        except Exception:
            failure = Conversion("failed", diagnostics=("pi_execution_unavailable",))
        if failure is not None:
            self._write(failure)
            raise RuntimeError("Pi execution unavailable in the task environment.")

        # Defense in depth for transports and fixtures: reproject without retaining raw output.
        conversion = convert(filter_stream((result.stdout or "").splitlines(), secret=credential or ""),
                             pi_version=self.pi_version, model=self.model_name, returncode=result.return_code)
        self._write(conversion, result.return_code)
        if conversion.trajectory is not None:
            metrics = conversion.trajectory.final_metrics
            context.n_input_tokens = metrics.total_prompt_tokens
            context.n_cache_tokens = metrics.total_cached_tokens
            context.n_output_tokens = metrics.total_completion_tokens
            context.cost_usd = metrics.total_cost_usd
        context.metadata = {**(context.metadata or {}), "pi_status": conversion.status}
        if conversion.status != "completed":
            raise RuntimeError(f"Pi run did not complete ({conversion.status}).")


def _isolated(body: str, *, key: str | None = None) -> str:
    # This outer shell receives only the chosen credential through exec's env.
    # Inner shell and children get a clean env, temp home and temporary Pi config.
    forwarded = f' {key}="${{{key}-}}"' if key else ""
    return ('root=$(mktemp -d) || exit; trap \'rm -rf -- "$root"\' EXIT; '
            'env -i PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 '
            'HOME="$root" PI_CODING_AGENT_DIR="$root/agent" TMPDIR="$root" '
            f'PI_SKIP_VERSION_CHECK=1{forwarded} bash --noprofile --norc -o pipefail -c {shlex.quote(body)}')

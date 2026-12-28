"""Deterministic Pydantic Evals reporting plus an optional typed Pydantic AI judge."""

import json
from datetime import datetime
from math import isfinite
from pathlib import Path
from typing import Literal

from harbor.models.trajectories.trajectory import Trajectory
from harbor.models.trial.result import TimingInfo
from harbor.models.verifier.result import VerifierResult
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluatorContext

from pi_eval.agent import RunState, RunStatus

ArtifactStatus = Literal["valid", "invalid", "missing"]


class Judgment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["healthy", "concerns", "insufficient_evidence"]
    rationale: str


class Judge:
    def __init__(self, *, model, allow_live: bool = False):
        if not isinstance(model, TestModel) and allow_live is not True:
            raise PermissionError("A live judge requires separate explicit opt-in.")
        self.agent = Agent(model, output_type=Judgment, instructions=(
            "Assess operational health using only the supplied scalar summary. "
            "Do not infer correctness or supply a task reward."
        ))

    def assess(self, report: "RunReport") -> Judgment:
        summary = report.model_dump_json(include={
            "trial_status", "agent_status", "trajectory_status", "duration_seconds", "tool_calls",
            "input_tokens", "output_tokens",
        })
        return self.agent.run_sync(summary).output


class RunReport(BaseModel):
    schema_version: Literal[1] = 1
    result_status: ArtifactStatus
    reward_status: Literal["measured", "missing", "invalid", "excluded"]
    reward: float | None = None
    trial_status: Literal["finished", "exception", "unknown"]
    agent_status: RunStatus | Literal["invalid", "missing"]
    trajectory_status: ArtifactStatus
    pi_version: str | None = None
    model: str | None = None
    duration_seconds: float | None = None
    agent_duration_seconds: float | None = None
    tool_calls: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    cost_usd: float | None = None
    judge_status: Literal["not_requested", "completed", "failed"] = "not_requested"
    judge: Judgment | None = None


def _load(path, model):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "invalid"
    try:
        if model is None:
            result = json.loads(data)
            version = result.get("schema_version", 1) if isinstance(result, dict) else None
            if type(version) is not int or version != 1:
                return None, "invalid"
        else:
            result = model.model_validate_json(data, strict=True)
        return result, "valid"
    except (ValueError, RecursionError):
        return None, "invalid"


def _timing(raw) -> tuple[TimingInfo | None, float | None]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        return None, None
    try:
        timestamps = {field: datetime.fromisoformat(raw[field])
                      for field in ("started_at", "finished_at") if raw.get(field) is not None}
        if any(value.tzinfo is None for value in timestamps.values()):
            return None, None
        timing = TimingInfo.model_validate(timestamps, strict=True)
        if timing.started_at is not None and timing.finished_at is not None:
            seconds = (timing.finished_at - timing.started_at).total_seconds()
            return (timing, seconds) if seconds >= 0 else (None, None)
        return timing, None
    except (ValueError, TypeError, OverflowError):
        return None, None


def _reward(raw, result_status):
    if "reward_valid" in raw and type(raw["reward_valid"]) is not bool:
        return None, "invalid"
    verifier = raw.get("verifier_result")
    if verifier is None:
        return None, "invalid" if result_status == "invalid" else "missing"
    if not isinstance(verifier, dict):
        return None, "invalid"
    rewards = verifier.get("rewards")
    if rewards is None:
        return None, "missing"
    if not isinstance(rewards, dict):
        return None, "invalid"
    if "reward" not in rewards:
        return None, "missing"
    value = rewards["reward"]
    try:
        if type(value) not in (int, float) or not isfinite(value):
            return None, "invalid"
        measured = VerifierResult.model_validate({"rewards": {"reward": value}}).rewards["reward"]
    except (ValidationError, OverflowError):
        return None, "invalid"
    return measured, "excluded" if raw.get("reward_valid") is False else "measured"


def _valid_measurements(metrics, *, prefix=""):
    if metrics is None:
        return True
    tokens = [getattr(metrics, prefix + field) for field in ("prompt_tokens", "completion_tokens", "cached_tokens")]
    cost = getattr(metrics, prefix + "cost_usd")
    return all(value is None or value >= 0 for value in tokens) and (cost is None or (isfinite(cost) and cost >= 0))


def _inspect(trial: Path) -> RunReport:
    raw, result_status = _load(trial / "result.json", None)
    raw = raw or {}
    reward, reward_status = _reward(raw, result_status)
    timing, duration = _timing(raw)
    agent_timing, agent_duration = _timing(raw.get("agent_execution"))
    exception = raw.get("exception_info")
    if timing is None or agent_timing is None or reward_status == "invalid" or (
        exception is not None and not isinstance(exception, dict)
    ):
        result_status = "invalid"
    state, agent_status = _load(trial / "agent" / "pi-run.json", RunState)
    trajectory, trajectory_status = _load(trial / "agent" / "trajectory.json", Trajectory)
    if trajectory is not None and (
        trajectory.schema_version != "ATIF-v1.7"
        or not _valid_measurements(trajectory.final_metrics, prefix="total_")
        or not all(_valid_measurements(step.metrics) for step in trajectory.steps)
    ):
        trajectory, trajectory_status = None, "invalid"
    metrics = trajectory.final_metrics if trajectory is not None else None
    return RunReport(
        result_status=result_status, reward=reward, reward_status=reward_status,
        trial_status=("exception" if isinstance(exception, dict) else
                      "finished" if exception is None and timing is not None and timing.finished_at is not None
                      else "unknown"),
        agent_status=state.status if state is not None else agent_status,
        trajectory_status=trajectory_status,
        pi_version=state.pi_version if state is not None else None,
        model=state.model if state is not None else None,
        duration_seconds=duration, agent_duration_seconds=agent_duration,
        tool_calls=sum(len(step.tool_calls or ()) for step in trajectory.steps) if trajectory is not None else None,
        input_tokens=metrics.total_prompt_tokens if metrics is not None else None,
        output_tokens=metrics.total_completion_tokens if metrics is not None else None,
        cached_tokens=metrics.total_cached_tokens if metrics is not None else None,
        cost_usd=metrics.total_cost_usd if metrics is not None else None,
    )


def verifier_reward(ctx: EvaluatorContext) -> dict[str, float | str]:
    report = ctx.output
    scores: dict[str, float | str] = {"reward_status": report.reward_status}
    if report.reward is not None:
        scores["reward"] = report.reward
    return scores


def operational_measurements(ctx: EvaluatorContext) -> dict[str, str | int | float]:
    fields = {"trial_status", "agent_status", "trajectory_status", "duration_seconds", "agent_duration_seconds",
              "tool_calls", "input_tokens", "output_tokens", "cached_tokens", "cost_usd"}
    return ctx.output.model_dump(include=fields, exclude_none=True)


def evaluate_trial(trial_dir: Path, *, judge: Judge | None = None) -> RunReport:
    dataset = Dataset(name="pi-harness-trial", cases=[Case(name="trial", inputs=Path(trial_dir))],
                      evaluators=[verifier_reward, operational_measurements])
    evaluated = dataset.evaluate_sync(_inspect, progress=False)
    if evaluated.failures or not evaluated.cases or evaluated.cases[0].evaluator_failures:
        raise RuntimeError("Deterministic trial evaluation failed.")
    case = evaluated.cases[0]
    values = {k: result.value for group in (case.scores, case.labels) for k, result in group.items()}
    report = RunReport.model_validate({**case.output.model_dump(), **values})
    if judge is not None:
        try:
            report.judge = judge.assess(report)
        except Exception:
            report.judge_status = "failed"
        else:
            report.judge_status = "completed"
    return report

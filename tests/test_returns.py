import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pi_eval import evaluate, local
from pi_eval.usage import collect


TASK = Path(__file__).resolve().parents[1] / "tasks/returns"


def test_returns_contract(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(TASK / "environment/project", app)

    def verify():
        return subprocess.run([sys.executable, "-I", "-B", str(TASK / "tests/verify.py"), str(app)],
                              timeout=30, capture_output=True)

    assert verify().returncode != 0
    for path in (TASK / "solution").glob("*.py"):
        shutil.copyfile(path, app / path.name)
    result = verify()
    assert result.returncode == 0, result.stderr
    orders = app / "orders.py"
    solved = orders.read_text()
    for handled in ("raise SystemExit(fail(\"invalid_arguments\"))", "except sqlite3.Error"):
        broken = {"raise": "super().error(message)", "except": "except ZeroDivisionError"}[handled.split()[0]]
        assert handled in solved
        orders.write_text(solved.replace(handled, broken))
        assert verify().returncode != 0, handled
    orders.write_text(solved)
    storage = app / "storage.py"
    storage.write_text(storage.read_text().replace("COALESCE(SUM(units),0)", "units"))
    assert verify().returncode != 0


def test_returns_prompt_leaves_the_workflow_to_the_harness():
    text = (TASK / "instruction.md").read_text().lower()
    assert not [word for word in ("architect", "tdd", "qa", "review") if word in text.replace(".", " ").split()]


def test_repair_trace(tmp_path):
    sequence = [("architect", "READY"), ("sigma", "READY"), ("qa-gen", "FAIL"),
                ("sigma", "READY"), ("qa-gen", "PASS"), ("review", "PASS")]
    for i, (role, outcome) in enumerate(sequence):
        run = f"00000000-0000-0000-0000-{i:012d}"
        artifact = tmp_path / "subagent-artifacts" / f"{run}_{role}_transcript.jsonl"
        artifact.parent.mkdir(exist_ok=True)
        artifact.touch()
        child = tmp_path / run / "run-0/session.jsonl"
        child.parent.mkdir(parents=True)
        rows = [{"type": "session", "timestamp": f"2026-12-01T01:01:0{i}Z"},
                {"type": "thinking_level_change", "thinkingLevel": "high"},
                {"message": {"role": "assistant", "model": "test", "stopReason": "stop",
                             "content": [{"type": "text", "text": outcome + "\nprivate evidence"}]}}]
        child.write_text("\n".join(map(json.dumps, rows)))
    data = collect(tmp_path)
    assert [(s["agent"], s["outcome"]) for s in data["stages"]] == sequence
    assert "private evidence" not in json.dumps(data)
    assert data["repairs"] == 1
    assert [s["cycle"] for s in data["stages"]] == [0, 0, 0, 1, 1, 1]


def test_stage_usage(tmp_path):
    for i, role in enumerate(["sigma", "sigma"]):
        run = f"00000000-0000-0000-0000-{i:012d}"
        artifact = tmp_path / "subagent-artifacts" / f"{run}_{role}_transcript.jsonl"
        artifact.parent.mkdir(exist_ok=True)
        artifact.touch()
        child = tmp_path / run / "run-0/session.jsonl"
        child.parent.mkdir(parents=True)
        child.write_text(json.dumps({"message": {"role": "assistant", "stopReason": "stop",
            "usage": {"input": 10 + i, "output": 2, "cost": {"total": 0.5}},
            "content": [{"type": "toolCall"}, {"type": "text", "text": "READY"}]}}))
    data = collect(tmp_path)
    assert sorted(s["input"] for s in data["stages"]) == [10, 11]
    assert all((s["output"], s["tools"], s["requests"], s["cost"]) == (2, 1, 1, 0.5) for s in data["stages"])
    assert data["agents"]["sigma"]["input"] == 21
    assert data["repairs"] == 0


def test_local_repeats_keep_transcripts(tmp_path, monkeypatch, capsys):
    source = tmp_path / "harness"
    (source / ".pi").mkdir(parents=True)
    monkeypatch.setattr(evaluate, "JOBS", tmp_path / "jobs")
    monkeypatch.setattr(local, "SOURCE", source)
    monkeypatch.setattr(local, "snapshot", lambda *a: {})
    monkeypatch.setattr(local, "image_for", lambda _: "image")
    monkeypatch.setattr(local.shutil, "which", lambda _: "pi.cmd")
    home = tmp_path / "home"
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(home))
    real = subprocess.run

    def setup(args, **kwargs):
        if args[0] != "node":
            return real(args, **kwargs)
        config = Path(kwargs["env"]["PI_CODING_AGENT_DIR"])
        (config / "agents").mkdir(parents=True)
        (config / "agents/sigma.md").write_text("snapshot role")
        (config / "settings.json").write_text(json.dumps(dict(
            defaultProvider="openai", defaultModel="m", defaultThinkingLevel="high")))

    calls = []
    (home / "agents").mkdir(parents=True)
    (home / "agents/sigma.md").write_text("snapshot role")

    def pi(command, cwd, **options):
        calls.append(command)
        row = {"timestamp": "2026-12-01T01:01:00Z", "message": {"role": "assistant",
               "stopReason": "stop" if len(calls) != 4 else "aborted", "content": [],
               "usage": {"input": 10 * len(calls), "output": 1, "cost": {"total": len(calls)}}}}
        Path(command[command.index("--session-dir") + 1], "parent.jsonl").write_text(json.dumps(row))
        return 0

    monkeypatch.setattr(local.subprocess, "run", setup)
    monkeypatch.setattr(local.subprocess, "call", pi)
    monkeypatch.setattr(local, "check_project", lambda *a: int(len(calls) != 2))
    local.main(["returns", "--repeat", "2"])
    task = evaluate.history()[0]["tasks"]["returns"]
    assert (task["status"], task["passed"], len(task["trials"])) == ("fail", 1, 2)
    assert task["agents"]["orchestrator"]["input"] == 15
    assert (tmp_path / "jobs/001/sessions/2/parent.jsonl").is_file()
    local.main(["returns", "--repeat", "3"])
    run = evaluate.history()[1]
    assert run["status"] == "incomplete" and len(run["tasks"]["returns"]["trials"]) == 2
    assert run["tasks"]["returns"]["agents"]["orchestrator"]["input"] == 30
    output = capsys.readouterr().out
    assert "passed 1/2" in output and "cost 1.0000-2.0000" in output and "001 -> 002" in output
    (home / "agents/sigma.md").write_text("older role")

    def headless(command, cwd, **options):
        assert (cwd / ".pi/agents/sigma.md").read_text() == "snapshot role"
        assert not real(["git", "status", "--porcelain"], cwd=cwd, capture_output=True).stdout
        assert command[0] == "node" and "--approve" in command and command[-1].startswith("/go ")
        assert "-e" not in command and options["stdin"] == subprocess.DEVNULL
        return pi(command, cwd)

    monkeypatch.setattr(local.subprocess, "call", headless)
    local.main(["returns", "--headless"])
    assert evaluate.history()[2]["status"] == "pass"
    monkeypatch.setattr(local.subprocess, "call", pi)
    with pytest.raises(RuntimeError, match="differs from snapshot"):
        local.main(["returns"])


def test_provider_error_is_not_a_failure(tmp_path):
    def row(reason):
        return json.dumps({"message": {"role": "assistant", "stopReason": reason, "content": []}})
    child = tmp_path / "run/run-0/session.jsonl"
    child.parent.mkdir(parents=True)
    child.write_text(row("error") + "\n" + row("stop"))
    assert not collect(tmp_path)["provider_error"]
    child.write_text(row("stop") + "\n" + row("error"))
    assert collect(tmp_path)["provider_error"]
    completed = {"status": "pass", "agents": {"sigma": {"input": 10}}}
    result = evaluate.aggregate([completed, {"status": "incomplete", "agents": {"sigma": {"input": 2}}}])
    assert result["agents"]["sigma"]["input"] == 10

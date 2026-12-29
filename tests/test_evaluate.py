import json
import subprocess
from pathlib import Path


from pi_eval import evaluate as cli, sandbox, usage


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(data, encoding="utf-8")


def test_iteration(tmp_path, monkeypatch, capsys):
    src = tmp_path / "harness"
    root = tmp_path / "eval"
    monkeypatch.setattr(cli, "ROOT", root)
    monkeypatch.setattr(cli, "JOBS", root / "jobs")
    monkeypatch.setattr(cli, "SOURCE", src)
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(cli, "docker", lambda *a, **kw: subprocess.CompletedProcess([], 0))
    for name in ("runs", "feature"):
        write(root / "tasks" / name / "task.toml", "config")
    for f in (".pi/settings.json", ".pi/models.json", "scripts/setup.mjs"):
        write(src / f, "{}")
    write(src / ".pi/auth.json", "secret")
    skill = Path(".pi/skills/go/SKILL.md")
    write(src / skill, "first")
    seen = []

    def fake(task, bundle):
        assert not (bundle / ".pi/auth.json").exists()
        seen.append((bundle / skill).read_text())
        write(src / skill, "second")
        return {"status": "pass", "agents": {"sigma": {"input": 10 * len(seen)}}, "seconds": 4}

    monkeypatch.setattr(cli, "trial", fake)
    assert cli.main(["run", "unknown"]) == 2
    assert cli.main(["run", "all"]) == 0
    write(src / ".pi/agents/new.md", "untracked")
    assert cli.main(["run", "runs"]) == 0
    assert cli.main(["run", "runs"]) == 0
    assert seen == ["first", "first", "second", "second"]
    a, b, c = cli.history()
    assert a["hash"] != b["hash"] == c["hash"]
    assert cli.main(["history"]) == 0
    assert "003" in capsys.readouterr().out
    for ids, pair in [([], "002 -> 003"), (["001"], "001 -> 003"), (["001", "002"], "001 -> 002")]:
        assert cli.main(["compare", *ids]) == 0
        output = capsys.readouterr().out
        assert pair in output and "sigma" in output
        if ids:
            assert "feature only in 001" in output
            assert ".pi/agents/new.md" in output and skill.as_posix() in output
    assert cli.main(["compare", "999"]) == 2
    assert cli.main(["run", "runs", "--repeat", "2"]) == 0
    task = cli.history()[-1]["tasks"]["runs"]
    assert task["passed"] == 2 and task["agents"]["sigma"]["input"] == 55
    assert "passed 2/2" in capsys.readouterr().out


def test_image_cache(tmp_path, monkeypatch):
    images = set()
    builds = []

    def fake(*args, **kwargs):
        if args[0] == "build":
            builds.append(args)
            images.add(args[-2])
        return subprocess.CompletedProcess([], int(args[-1] not in images))

    monkeypatch.setattr(sandbox, "docker", fake)
    write(tmp_path / "environment/Dockerfile", "task")
    image = sandbox.image_for(tmp_path)
    write(tmp_path / ".pi/models.json", "different")
    assert image == sandbox.image_for(tmp_path)
    assert len(builds) == 2
    write(tmp_path / "environment/Dockerfile", "changed")
    assert image != sandbox.image_for(tmp_path)


def test_counters(tmp_path):
    root = tmp_path / "workspace"
    def event(tokens):
        return json.dumps({"type": "message", "message": {"role": "assistant", "stopReason": "stop",
            "usage": {"input": tokens, "output": 1, "cost": {"total": 0.2}},
            "content": [{"type": "toolCall", "arguments": {"secret": "private"}}]}})
    def summary(name):
        return json.dumps({"type": "usage", "kind": "subagent", "note": name, "usage": {"input": 11}})
    write(root / "parent.jsonl", "\n".join([event(22), summary("sigma abc"), summary("review xyz")]))
    write(root / "parent/abc/run-0/session.jsonl", event(10))
    write(root / "subagent-artifacts/abc_sigma_transcript.jsonl", event(10))
    data = usage.collect(tmp_path)
    assert data["finished"] and data["summary_only"] == 1
    assert data["agents"]["sigma"]["input"] == 10
    assert data["agents"]["review"]["input"] == 11
    assert data["agents"]["orchestrator"]["tools"] == 1
    assert "private" not in json.dumps(data)


def test_failure_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "JOBS", tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setattr(cli.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(cli, "docker", lambda *a, **kw: subprocess.CompletedProcess([], 0))
    def fail(*a):
        raise subprocess.TimeoutExpired("private", 5)
    monkeypatch.setattr(cli, "trial", fail)
    monkeypatch.setattr(cli, "snapshot", lambda *args: {})
    assert cli.main(["run", "runs"]) == 1
    assert cli.history()[0]["tasks"]["runs"]["error"] == "Timeout"

def test_container_protocol(tmp_path, monkeypatch):
    calls = []
    reward = b"1"
    write(tmp_path / "instruction.md", "implement task")
    monkeypatch.setattr(sandbox, "image_for", lambda _: "cached")
    def fake(*args, **kwargs):
        calls.append(args)
        data = b""
        if args[0] == "run":
            data = b"verifier" if "--network=none" in args else b"agent"
        elif "rpc" in args:
            data = b'{"data":{"commands":[{"name":"go"},{"name":"skill:go"},{"name":"subagents"}]}}'
        elif "python3" in args:
            data = b'{"finished":true,"agents":{}}'
        elif "cat" in args:
            data = reward
        elif "/tests/test.sh" in args:
            data = b"Traceback\nAssertionError: \x1b[31mlocked database"
        return subprocess.CompletedProcess([], 0, stdout=data)
    monkeypatch.setattr(sandbox, "docker", fake)
    result = sandbox.trial(tmp_path, tmp_path / "snapshot")
    assert result["status"] == "pass" and "verifier" not in result
    assert any("/go implement task" in call and "OPENAI_API_KEY" in call for call in calls)
    assert any("verifier:/tests" in call for call in calls)
    assert not any("agent:/tests" in call for call in calls)
    assert [call[-1] for call in calls if call[0]=="rm"] == ["verifier", "agent"]
    reward = b"0"
    result = sandbox.trial(tmp_path, tmp_path / "snapshot")
    assert result["status"] == "fail"
    assert result["verifier"] == "Traceback\nAssertionError: [31mlocked database"

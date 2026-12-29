"""Interactive Windows evaluation of trusted tasks using local Pi OAuth."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .evaluate import (ROOT, SOURCE, aggregate, allocate, compare, history, metrics, repeat_count,
                       save, snapshot, stage_table, summary)
from .sandbox import container, docker, fingerprint, hashes, image_for, verify
from .usage import collect


def check_solution(image, task, candidate, result):
    if candidate.is_symlink() or not candidate.is_file():
        return 0
    with container(image, "--network=none") as cid:
        docker("cp", str(candidate), cid + ":/app/runs.py")
        return verify(image, cid, task / "tests", result)


def check_project(image, task, app, result):
    # Export project sources only. Never transfer the local Pi home or session files.
    with tempfile.TemporaryDirectory() as tmp, container(image, "--network=none") as cid:
        files = Path(tmp) / "project"
        files.mkdir()
        for path in app.rglob("*.py"):
            rel = path.relative_to(app)
            if any(part.startswith(".") for part in rel.parts) or path.is_symlink():
                continue
            if not path.resolve().is_relative_to(app.resolve()):
                raise ValueError("Project path outside workspace")
            dest = files / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        docker("exec", cid, "sh", "-c", "find /app -mindepth 1 -delete")
        docker("cp", str(files) + "/.", cid + ":/app")
        docker("exec", "-u", "root", cid, "chmod", "-R", "a+rX", "/app")
        return verify(image, cid, task / "tests", result)


def instructions(path):
    # The installed workflow overrides the profile model for each worker.
    return re.sub(r"^model: .*\n", "", path.read_text(encoding="utf8"), count=1, flags=re.M)


def active_seconds(sessions):
    start = end = None
    for path in sorted(sessions.glob("*.jsonl")):
        for line in path.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            role = row.get("message", {}).get("role")
            if role == "user" and start is None:
                start = datetime.fromisoformat(row["timestamp"])
            if role == "assistant":
                end = datetime.fromisoformat(row["timestamp"])
    return round((end-start).total_seconds(), 2) if start and end else None


def keep_sessions(sessions, dest):
    # Best effort: a copy failure must not lose the metrics of a paid run.
    try:
        shutil.copytree(sessions, dest)
        print("Transcripts:", dest)
    except OSError as exc:
        print("Warning: could not keep all transcripts:", exc, file=sys.stderr)


def run_trial(pi, task, image, bundle, transcripts, label, headless=False):
    name = task.name
    with tempfile.TemporaryDirectory(prefix="pi-eval-") as temp:
        root = Path(temp)
        config, app, sessions = root / "config", root / "app", root / "sessions"
        app.mkdir()
        sessions.mkdir()
        subprocess.run(["node", str(bundle / "scripts/setup.mjs"), "--apply"], check=True,
                       env={**os.environ, "PI_CODING_AGENT_DIR": str(config)})
        # Reuse local authentication and installed extensions. Never duplicate auth.json.
        home = Path(os.getenv("PI_CODING_AGENT_DIR", Path.home() / ".pi/agent"))
        # Headless runs load snapshot roles from the project instead of the global install.
        for profile in [] if headless else (config / "agents").glob("*.md"):
            installed = home / "agents" / profile.name
            if not installed.is_file() or instructions(profile) != instructions(installed):
                raise RuntimeError(f"Local role differs from snapshot: {profile.name}. "
                                   "Install the harness with scripts/setup.mjs --apply first.")
        settings = json.loads((config / "settings.json").read_text(encoding="utf8"))
        candidate = app / "runs.py"
        project = task / "environment/project"
        if project.is_dir():
            shutil.copytree(project, app, dirs_exist_ok=True)
        else:
            shutil.copyfile(task / "environment/runs.py", candidate)
        for args in [["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=eval", "-c", "user.email=eval@localhost", "commit", "-qm", "baseline"]]:
            subprocess.run(["git", *args], cwd=app, check=True)
        if headless:
            shutil.copytree(config / "agents", app / ".pi/agents")
            with (app / ".git/info/exclude").open("a", encoding="utf8") as stream:
                stream.write("\n.pi/\n")
        prompt = "/go " + (task / "instruction.md").read_text(encoding="utf8").replace("/app/runs.py", "runs.py").strip()
        draft = root / "draft.ts"
        draft.write_text('export default function(pi) { pi.on("session_start", async (_,ctx) => {'
                         'if(ctx.hasUI) { ctx.ui.setEditorText(' + json.dumps(prompt) + ');'
                         'ctx.ui.notify("Eval ' + label + ' - Enter to start. Exit with /quit after completion for Docker verification.", "info"); } }); }',
                         encoding="utf8")
        command = [pi, "--session-dir", str(sessions), "--provider", settings["defaultProvider"],
                   "--model", settings["defaultModel"], "--thinking", settings["defaultThinkingLevel"],
                   "--no-skills", "--skill", str(config / "skills"), "--no-prompt-templates",
                   "--prompt-template", str(config / "prompts"), "-e", str(draft)]
        options = {}
        if headless:
            # Call the CLI through node because cmd.exe truncates multi-line prompts.
            cli = Path(pi).parent / "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
            # --approve trusts only this disposable project and only for this process.
            command = ["node", str(cli), *command[1:-2], "--approve", "--print", "--mode", "json", "--", prompt]
            options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        print(f"Local evaluation {label} in {app}", flush=True)
        start = time.monotonic()
        try:
            code = subprocess.call(command, cwd=app, **options)
        finally:
            keep_sessions(sessions, transcripts)
        result = collect(sessions)
        result.update(seconds=active_seconds(sessions), terminal_seconds=round(time.monotonic()-start, 2),
                      image=image, mode="local-headless" if headless else "local-interactive")
        if result["finished"] and code == 0 and not result["provider_error"]:
            try:
                result["reward"] = (check_project(image, task, app, result) if project.is_dir()
                                    else check_solution(image, task, candidate, result))
                result["status"] = "pass" if result["reward"] else "fail"
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
                result.update(status="error", error="Verification: " + str(exc))
        else:
            result["status"] = "incomplete"
            if result["provider_error"]:
                result["error"] = "The provider ended the last worker, for example at a usage limit"
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m pi_eval.local")
    parser.add_argument("task", nargs="?", default="runs", choices=["runs", "returns"])
    parser.add_argument("--repeat", type=repeat_count, default=1)
    parser.add_argument("--headless", action="store_true",
                        help="run without the Pi UI, using snapshot roles instead of the global install")
    options = parser.parse_args(argv)
    name = options.task
    mode = "local-headless" if options.headless else "local-interactive"
    task = ROOT / "tasks" / name
    image = image_for(task)
    pi = shutil.which("pi.cmd")
    if not pi:
        raise RuntimeError("pi.cmd is missing")
    folder = allocate()
    bundle = folder / "harness"
    files = snapshot(SOURCE, bundle)
    run = dict(id=folder.name, time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               name=name, mode=mode, files=files, hash=fingerprint(files),
               tasks={}, status="running")
    save(folder, run)
    trials = []
    task_hash = fingerprint(hashes(task))
    try:
        for number in range(1, options.repeat + 1):
            label = f"{folder.name} trial {number}/{options.repeat}"
            trials.append(run_trial(pi, task, image, bundle, folder / "sessions" / str(number), label, options.headless))
            run["tasks"][name] = {**aggregate(trials), "task_hash": task_hash, "requested": options.repeat}
            save(folder, run)
            if trials[-1]["status"] not in ("pass", "fail"):
                print("Stopping:", trials[-1].get("error", "trial incomplete"))
                break
        result = run["tasks"][name]
        run["status"] = result["status"]
        print("Local", name, summary(result))
        stage_table(result)
        if "agents" in result:
            metrics({}, result["agents"])
    finally:
        if run["status"] == "running":
            run["status"] = "interrupted"
        save(folder, run)
    previous = [record for record in history() if record["id"] != folder.name
                and name in record["tasks"] and record["status"] != "running"]
    if previous:
        compare([previous[-1]["id"], folder.name])


if __name__ == "__main__":
    main()

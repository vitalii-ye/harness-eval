"""Interactive Windows evaluation of the trusted runs task using local Pi OAuth."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .evaluate import ROOT, SOURCE, allocate, compare, metrics, save, snapshot
from .sandbox import container, docker, fingerprint, hashes, image_for, verify
from .usage import collect


def check_solution(image, task, candidate):
    if candidate.is_symlink() or not candidate.is_file():
        return 0
    with container(image, "--network=none") as cid:
        docker("cp", str(candidate), cid + ":/app/runs.py")
        return verify(image, cid, task / "tests")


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


def main():
    task = ROOT / "tasks/runs"
    image = image_for(task)
    pi = shutil.which("pi.cmd")
    if not pi:
        raise RuntimeError("pi.cmd is missing")
    folder = allocate()
    bundle = folder / "harness"
    files = snapshot(SOURCE, bundle)
    run = dict(id=folder.name, time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               name="runs", mode="local-interactive", files=files, hash=fingerprint(files),
               tasks={}, status="running")
    save(folder, run)
    try:
        with tempfile.TemporaryDirectory(prefix="pi-eval-") as temp:
            root = Path(temp)
            config, app, sessions = root / "config", root / "app", root / "sessions"
            app.mkdir()
            sessions.mkdir()
            subprocess.run(["node", str(bundle / "scripts/setup.mjs"), "--apply"], check=True,
                           env={**os.environ, "PI_CODING_AGENT_DIR": str(config)})
            # Reuse local authentication and installed extensions. Never duplicate auth.json.
            home = Path(os.getenv("PI_CODING_AGENT_DIR", Path.home() / ".pi/agent"))
            for profile in (config / "agents").glob("*.md"):
                if instructions(profile) != instructions(home / "agents" / profile.name):
                    raise RuntimeError("Local role differs from snapshot: " + profile.name)
            settings = json.loads((config / "settings.json").read_text(encoding="utf8"))
            candidate = app / "runs.py"
            shutil.copyfile(task / "environment/runs.py", candidate)
            for args in [["init", "-q"], ["add", "runs.py"],
                         ["-c", "user.name=eval", "-c", "user.email=eval@localhost", "commit", "-qm", "baseline"]]:
                subprocess.run(["git", *args], cwd=app, check=True)
            prompt = "/go " + (task / "instruction.md").read_text(encoding="utf8").replace("/app/runs.py", "runs.py").strip()
            draft = root / "draft.ts"
            draft.write_text('export default function(pi) { pi.on("session_start", async (_,ctx) => {'
                             'if(ctx.hasUI) { ctx.ui.setEditorText(' + json.dumps(prompt) + ');'
                             'ctx.ui.notify("Eval ' + folder.name + ' - Enter to start. Exit with /quit after completion for Docker verification.", "info"); } }); }',
                             encoding="utf8")
            command = [pi, "--session-dir", str(sessions), "--provider", settings["defaultProvider"],
                       "--model", settings["defaultModel"], "--thinking", settings["defaultThinkingLevel"],
                       "--no-skills", "--skill", str(config / "skills"), "--no-prompt-templates",
                       "--prompt-template", str(config / "prompts"), "-e", str(draft)]
            print(f"Local evaluation {folder.name} in {app}", flush=True)
            start = time.monotonic()
            code = subprocess.call(command, cwd=app)
            result = collect(sessions)
            result.update(seconds=active_seconds(sessions), terminal_seconds=round(time.monotonic()-start, 2), task_hash=fingerprint(hashes(task)),
                          image=image, mode="local-interactive")
            run["tasks"]["runs"] = result
            if result["finished"] and code == 0:
                result["reward"] = check_solution(image, task, candidate)
                result["status"] = "pass" if result["reward"] else "fail"
            else:
                result["status"] = "incomplete"
            run["status"] = result["status"]
            print("Local runs:", result["status"])
            metrics({}, result["agents"])
    finally:
        if run["status"] == "running":
            run["status"] = "interrupted"
        save(folder, run)
    baseline = folder.parent / "001/run.json"
    if baseline.exists() and folder.name != "001":
        print("Run 001 recorded terminal time including idle. Compare token counts and reward, not elapsed seconds.")
        compare(["001", folder.name])


if __name__ == "__main__":
    main()

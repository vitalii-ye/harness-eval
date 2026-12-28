"""Run and compare snapshots of the sibling harness checkout."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .sandbox import docker, fingerprint, hashes, trial
from .usage import FIELDS

ROOT = Path(__file__).resolve().parents[1]
JOBS = ROOT / "jobs" / "eval"
SOURCE = ROOT.parent / "harness"


def snapshot(source, dest):
    # Capture working files, including untracked resources, without copying the user Pi home.
    (dest / ".pi").mkdir(parents=True)
    for name in ("settings.json", "models.json"):
        shutil.copyfile(source / ".pi" / name, dest / ".pi" / name)
    for name in ("agents", "prompts", "skills", "extensions"):
        folder = source / ".pi" / name
        if folder.exists():
            shutil.copytree(folder, dest / ".pi" / name,
                            ignore=shutil.ignore_patterns(".env*", "node_modules", ".git", "auth.json"))
    (dest / "scripts").mkdir()
    shutil.copyfile(source / "scripts/setup.mjs", dest / "scripts/setup.mjs")
    return hashes(dest)


def history():
    paths = sorted(JOBS.glob("*/run.json"), key=lambda p: int(p.parent.name))
    return [json.loads(path.read_text(encoding="utf-8")) for path in paths]


def allocate():
    JOBS.mkdir(parents=True, exist_ok=True)
    n = max((int(d.name) for d in JOBS.iterdir() if d.name.isdecimal()), default=0) + 1
    while True:
        folder = JOBS / f"{n:03d}"
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            n += 1


def save(folder, run):
    tmp = folder / "run.tmp"
    tmp.write_text(json.dumps(run, indent=2), encoding="utf-8")
    tmp.replace(folder / "run.json")


def metrics(before, after):
    print(f"{'agent':16}" + "".join(f"{key:>12}" for key in FIELDS))
    totals = dict.fromkeys(FIELDS, 0)
    for name in sorted(before.keys() | after.keys()) + ["Total"]:
        values = []
        for field in FIELDS:
            value = after.get(name, {}).get(field, 0) - before.get(name, {}).get(field, 0)
            if name == "Total":
                value = totals[field]
            else:
                totals[field] += value
            values.append(f"{value:>12,.4f}" if field == "cost" else f"{value:>12,}")
        print(f"{name:16}" + "".join(values))


def run_tasks(selection):
    tasks = {p.name: p for p in sorted((ROOT / "tasks").iterdir()) if (p / "task.toml").is_file()}
    selected = list(tasks) if selection == "all" else [selection]
    if not selected or any(n not in tasks for n in selected):
        raise ValueError("Available tests: " + ", ".join(tasks))
    if not shutil.which("docker") or docker("info", check=False).returncode:
        raise RuntimeError("Start Docker with Linux containers before running tests.")
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("Set OPENAI_API_KEY for live evaluation.")
    folder = allocate()
    bundle = folder / "harness"
    files = snapshot(SOURCE, bundle)
    run = dict(id=folder.name, time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               name=selection, files=files, hash=fingerprint(files), tasks={}, status="running")
    save(folder, run)
    print(f"Run {folder.name}  {selection}  harness {run['hash'][:12]}", flush=True)
    try:
        for name in selected:
            print(f"Running {name}", flush=True)
            task = tasks[name]
            try:
                result = trial(task, bundle)
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
                reason = "Timeout" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
                result = {"status": "error", "error": reason}
            result["task_hash"] = fingerprint(hashes(task))
            run["tasks"][name] = result
            save(folder, run)
            print(result["status"], result.get("error", ""), result.get("seconds", "-"), "s")
            if "agents" in result:
                metrics({}, result["agents"])
        run["status"] = "pass" if all(t["status"] == "pass" for t in run["tasks"].values()) else "failed"
    finally:
        if run["status"] == "running":
            run["status"] = "interrupted"
        save(folder, run)
    return int(run["status"] != "pass")


def compare(ids):
    records = history()
    by_id = {r["id"]: r for r in records}
    if len(ids) > 2 or any(not i.isdecimal() for i in ids):
        raise ValueError("Expected zero, one or two numeric run IDs")
    if not records or (not ids and len(records) < 2):
        raise ValueError("Need two runs to compare")
    try:
        a = by_id[ids[0].zfill(3)] if ids else records[-2]
        b = by_id[ids[1].zfill(3)] if len(ids) == 2 else records[-1]
    except KeyError as err:
        raise ValueError(f"Unknown run {err.args[0]}") from None
    print(f"{a['id']} -> {b['id']}   agent metrics are deltas (right minus left)")
    changed = [f for f in sorted(a["files"].keys() | b["files"].keys())
               if a["files"].get(f) != b["files"].get(f)]
    print("Harness changes:", ", ".join(changed) or "none")
    for name in sorted(a["tasks"].keys() | b["tasks"].keys()):
        x, y = a["tasks"].get(name), b["tasks"].get(name)
        if not x or not y:
            print(name, "only in", (a if x else b)["id"])
            continue
        print(name, x["status"], "->", y["status"], "seconds", x.get("seconds"), "->", y.get("seconds"))
        if x["task_hash"] != y["task_hash"] or x.get("image") != y.get("image"):
            print("Warning: task or runtime changed")
        if "agents" in x and "agents" in y:
            metrics(x["agents"], y["agents"])
        else:
            print("Incomplete metrics")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="eval")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run").add_argument("test")
    commands.add_parser("compare").add_argument("ids", nargs="*")
    commands.add_parser("history")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return run_tasks(args.test)
        if args.command == "compare":
            compare(args.ids)
        else:
            for r in history():
                print(r["id"], r["time"], r["name"], r["status"], r["hash"][:12])
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as err:
        print(err, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

"""Run and compare snapshots of the sibling harness checkout."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from contextlib import nullcontext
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


def aggregate(trials):
    # One trial keeps its original shape. Repeats report means so runs stay comparable.
    if len(trials) == 1:
        return trials[0]
    states = [t["status"] for t in trials]
    passed = states.count("pass")
    status = "pass" if passed == len(trials) else "fail" if set(states) <= {"pass", "fail"} else "incomplete"
    result = {"status": status, "passed": passed, "trials": trials}
    # Interrupted trials would understate usage, so only completed ones enter the means.
    done = [t for t in trials if t["status"] in ("pass", "fail") and "agents" in t]
    if done:
        names = sorted({name for t in done for name in t["agents"]})
        result["agents"] = {name: {field: round(sum(t["agents"].get(name, {}).get(field, 0) for t in done) / len(done),
                                                6 if field == "cost" else 1)
                                   for field in FIELDS} for name in names}
        seconds = [t["seconds"] for t in done if t.get("seconds") is not None]
        result["seconds"] = round(sum(seconds) / len(seconds), 2) if seconds else None
        result["repairs"] = round(sum(t.get("repairs", 0) for t in done) / len(done), 2)
        result["image"] = done[0].get("image")
    return result


def summary(result):
    trials = result.get("trials", [result])
    costs = [sum(a.get("cost", 0) for a in t["agents"].values()) for t in trials
             if "agents" in t and t["status"] in ("pass", "fail")]
    spread = f"cost {min(costs):.4f}-{max(costs):.4f} over {len(costs)} completed" if costs else "no completed trials"
    passed = sum(t["status"] == "pass" for t in trials)
    return f"passed {passed}/{len(trials)}, repairs {result.get('repairs', 'unknown')}, {spread}"


def stage_table(result):
    for number, item in enumerate(result.get("trials", [result]), 1):
        if not item.get("stages"):
            continue
        print(f"Trial {number} stages")
        print(f"{'cycle':>5}  {'agent':12}{'outcome':13}" + "".join(f"{key:>12}" for key in FIELDS))
        for s in item["stages"]:
            print(f"{s.get('cycle', 0):>5}  {s['agent']:12}{s['outcome']:13}"
                  + "".join(f"{s.get(k, 0):>12,.4f}" if k == "cost" else f"{s.get(k, 0):>12,}" for k in FIELDS))


def repeat_count(value):
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("repeat must be at least 1")
    return count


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
            if field != "cost" and isinstance(value, float):
                value = round(value, 1)
            values.append(f"{value:>12,.4f}" if field == "cost" else f"{value:>12,}")
        print(f"{name:16}" + "".join(values))


def run_tasks(selection, repeat=1, codex=False):
    tasks = {p.name: p for p in sorted((ROOT / "tasks").iterdir()) if (p / "task.toml").is_file()}
    selected = list(tasks) if selection == "all" else [selection]
    if not selected or any(n not in tasks for n in selected):
        raise ValueError("Available tests: " + ", ".join(tasks))
    if not shutil.which("docker") or docker("info", check=False).returncode:
        raise RuntimeError("Start Docker with Linux containers before running tests.")
    if codex:
        from .codex import Proxy  # Only this mode needs the login and server libraries.
        route = Proxy()
    elif not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("Set OPENAI_API_KEY, or use --codex for a ChatGPT subscription.")
    else:
        route = nullcontext()
    with route as proxy:
        return run_selected(selection, [tasks[name] for name in selected], repeat, proxy)


def run_selected(selection, tasks, repeat, proxy):
    folder = allocate()
    bundle = folder / "harness"
    files = snapshot(SOURCE, bundle)
    run = dict(id=folder.name, time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               name=selection, mode="docker-codex" if proxy else "docker-api", files=files, hash=fingerprint(files), tasks={}, status="running")
    save(folder, run)
    print(f"Run {folder.name}  {selection}  harness {run['hash'][:12]}", flush=True)
    stopped = False
    try:
        for task in tasks:
            name = task.name
            task_hash = fingerprint(hashes(task))
            trials = []
            for number in range(1, repeat + 1):
                print(f"Running {name} {number}/{repeat}", flush=True)
                try:
                    item = trial(task, bundle, proxy, folder / "sessions" / name / str(number)) if proxy else trial(task, bundle)
                except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    reason = "Timeout" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
                    item = {"status": "error", "error": reason}
                trials.append(item)
                result = {**aggregate(trials), "task_hash": task_hash}
                run["tasks"][name] = result
                save(folder, run)
                print(item["status"], item.get("error", ""), item.get("seconds", "-"), "s")
                if item.get("verifier"):
                    print("Verifier:", item["verifier"].splitlines()[-1][:300])
                limited = item.get("provider_error") or item.get("upstream", {}).get("429")
                if proxy and (proxy.error or item["status"] == "incomplete" and limited):
                    # Later trials would fail the same way.
                    print("Stopping:", item.get("error", "the subscription is unavailable"))
                    stopped = True
                    break
            print(name, summary(result))
            stage_table(result)
            if "agents" in result:
                metrics({}, result["agents"])
            if stopped:
                break
        run["status"] = "pass" if not stopped and all(t["status"] == "pass" for t in run["tasks"].values()) else "failed"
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
    if a.get("mode") != b.get("mode"):
        print("Warning: run modes differ:", a.get("mode", "docker-api"), "->", b.get("mode", "docker-api"))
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
        print(f"  {a['id']}: {summary(x)}")
        print(f"  {b['id']}: {summary(y)}")
        if "agents" in x and "agents" in y:
            metrics(x["agents"], y["agents"])
        else:
            print("Incomplete metrics")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="eval")
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run")
    runner.add_argument("test")
    runner.add_argument("--repeat", type=repeat_count, default=1)
    runner.add_argument("--codex", action="store_true",
                        help="use a ChatGPT subscription; the login stays on the host and the container has no internet")
    commands.add_parser("login", help="sign in with ChatGPT for --codex runs")
    commands.add_parser("compare").add_argument("ids", nargs="*")
    commands.add_parser("history")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return run_tasks(args.test, args.repeat, args.codex)
        if args.command == "login":
            from .codex import login
            login()
        elif args.command == "compare":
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

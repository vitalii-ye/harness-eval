"""Build only on a runtime/task cache miss. Trial files never enter a build context."""
import hashlib
import io
import json
import os
import subprocess
import tarfile
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[1] / "eval_runtime"
AGENT = "/home/node/agent"


def hashes(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def docker(*args, timeout=120, check=True, data=None):
    result = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"Docker {args[0]} failed (exit {result.returncode})")
    return result


def image_for(task):
    env = task / "environment"
    tag = "pi-eval:" + fingerprint([hashes(env), hashes(RUNTIME)])[:24]
    if docker("image", "inspect", tag, check=False).returncode:
        base = tag + "-base"
        docker("build", "-t", base, str(env), timeout=900)
        docker("build", "--build-arg", "BASE=" + base, "-t", tag, str(RUNTIME), timeout=900)
    return tag


@contextmanager
def container(image, *opts):
    cid = docker("run", "-d", "--init", "--cpus=1", "--memory=2g", "--pids-limit=256",
                 *opts, "--entrypoint", "sleep", image, "infinity").stdout.decode().strip()
    try:
        yield cid
    finally:
        docker("rm", "-f", cid, check=False)


def verify(image, cid, tests, result):
    """Return the reward. When it is 0, keep the end of the verifier output in result["verifier"]."""
    # Move the candidate as a tar stream, never extract agent-controlled files on the host.
    with container(image, "--network=none") as clean:
        docker("exec", clean, "sh", "-c", "find /app -mindepth 1 -delete")
        archive = docker("cp", cid + ":/app/.", "-").stdout
        docker("cp", "-", clean + ":/app", data=archive)
        docker("cp", str(tests), clean + ":/tests")
        docker("exec", "-u", "root", clean, "sh", "-c",
               "mkdir -p /logs/verifier; chown node /logs/verifier; chmod -R a+rX /tests")
        run = docker("exec", clean, "sh", "/tests/test.sh", timeout=30)
        value = docker("exec", clean, "cat", "/logs/verifier/reward.txt").stdout.strip()
        if value not in (b"0", b"1"):
            raise RuntimeError("Invalid verifier reward")
        if value == b"0":
            # Candidate code can influence this text, so drop terminal control characters.
            text = ((run.stdout or b"") + (run.stderr or b"")).decode(errors="replace").strip()[-2000:]
            result["verifier"] = "".join(c for c in text if c.isprintable() or c == "\n")
        return int(value)


def keep_transcripts(cid, dest):
    # Session files come from the container, so extract only regular JSONL files inside dest.
    data = docker("cp", cid + ":" + AGENT + "/sessions/.", "-").stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(dest, [m for m in archive if m.isfile() and m.name.endswith(".jsonl")], filter="data")


def trial(task, snapshot, proxy=None, transcripts=None):
    """Run one trial with OPENAI_API_KEY, or on a ChatGPT subscription through a started codex.Proxy."""
    image = image_for(task)
    prompt = (task / "instruction.md").read_text(encoding="utf-8").strip()
    with (proxy.network(image) if proxy else nullcontext()) as network, \
            container(image, *(["--network", network] if network else [])) as cid:
        docker("cp", str(snapshot), cid + ":/opt/harness")
        docker("exec", "-u", "root", cid, "chmod", "-R", "a+rX", "/opt/harness")
        docker("exec", cid, "node", "/opt/harness/scripts/setup.mjs", "--apply")
        if (snapshot / ".pi/extensions").is_dir():
            docker("exec", cid, "cp", "-R", "/opt/harness/.pi/extensions", AGENT + "/")
        if proxy:
            proxy.configure(cid)
        # Only the model process gets the selected credential. No global Pi home is mounted.
        env = ["-e", "PI_OFFLINE=1"] if proxy else ["-e", "OPENAI_API_KEY"]
        # Fail before any API request if the command template or agent extension is missing.
        listing = docker("exec", "-i", *(env if proxy else []), cid, "pi", "--mode", "rpc", "--no-session",
                         data=b'{"type":"get_commands"}\n', timeout=45)
        commands = {item["name"] for line in listing.stdout.splitlines() if line.startswith(b"{")
                    for item in json.loads(line).get("data", {}).get("commands", [])}
        if not {"go", "skill:go", "subagents"}.issubset(commands):
            raise RuntimeError("Pi did not load the go template, skill and subagent extension")
        before = dict(proxy.statuses) if proxy else {}
        start = time.monotonic()
        try:
            process = docker("exec", *env, cid, "pi", "--print", "--mode", "json",
                             "--", "/go " + prompt, timeout=int(os.getenv("EVAL_TIMEOUT", "1800")), check=False)
        finally:
            # With a placeholder token the transcripts hold no credential, so they are safe to keep.
            if proxy and transcripts:
                try:
                    keep_transcripts(cid, transcripts)
                except (RuntimeError, OSError, tarfile.TarError, subprocess.TimeoutExpired) as exc:
                    print("Warning: could not keep all transcripts:", exc)
        elapsed = round(time.monotonic() - start, 2)
        usage = json.loads(docker("exec", "-i", cid, "python3", "-", AGENT + "/sessions",
                                  data=Path(__file__).with_name("usage.py").read_bytes()).stdout)
        details = {}
        reward = verify(image, cid, task / "tests", details)
        ok = process.returncode == 0 and usage["finished"] and not usage.get("provider_error")
        result = {**usage, **details, "seconds": elapsed, "image": image, "reward": reward,
                  "status": ("pass" if reward else "fail") if ok else "incomplete"}
        if proxy:
            # Counted on the host, so this is independent of what Pi reports.
            result["upstream"] = {k: n - before.get(k, 0) for k, n in proxy.statuses.items() if n > before.get(k, 0)}
            if not ok and proxy.error:
                result["error"] = proxy.error
            elif not ok and result["upstream"].get("429"):
                result["error"] = "ChatGPT usage or rate limit reached"
        return result

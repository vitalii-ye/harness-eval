"""Free check of `eval run runs --codex`: real Docker, Pi and harness, with scripted Codex replies.

Run: uv run python tests/codex_smoke.py
"""
import base64
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import httpx2

from pi_eval.codex import Proxy
from pi_eval.evaluate import ROOT, SOURCE, snapshot
from pi_eval.sandbox import trial

ACCESS = "SENTINEL_ACCESS." + base64.urlsafe_b64encode(
    json.dumps({"exp": int(time.time()) + 3600}).encode()).decode().rstrip("=") + ".sig"
SECRETS = (ACCESS, "SENTINEL_REFRESH", "SENTINEL_ACCOUNT")
PROBE = r"""
const net = require('net'), dns = require('dns').promises, fs = require('fs');
const dial = (host, port) => new Promise(done => {
  const s = net.connect({host, port, timeout: 3000}, () => { done('REACHED'); s.destroy(); });
  s.on('error', () => done('blocked')); s.on('timeout', () => { done('blocked'); s.destroy(); });
});
(async () => {
  const relay = body => fetch('http://relay:8080/codex/responses', {method: 'POST', body}).then(r => r.status);
  const out = {internet: await dial('1.1.1.1', 443), host: await dial('host.docker.internal', 80),
    dns: await dns.resolve('chatgpt.com').then(() => 'REACHED', () => 'blocked'),
    unauthenticated: await relay('{}'), apikey: process.env.OPENAI_API_KEY || 'none',
    socket: fs.existsSync('/var/run/docker.sock') ? 'MOUNTED' : 'none'};
  console.log('PROBE ' + JSON.stringify(out));
})();
"""


def sse(item, number):
    done = {"id": f"resp_{number}", "status": "completed", "output": [item], "usage": {
        "input_tokens": 100, "output_tokens": 10, "total_tokens": 110,
        "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}
    empty = {**item, "content": []} if item["type"] == "message" else {**item, "arguments": ""}
    events = [{"type": "response.created", "response": {"id": f"resp_{number}", "status": "in_progress"}},
              {"type": "response.output_item.added", "output_index": 0, "item": empty}]
    if item["type"] == "message":
        events += [{"type": "response.content_part.added", "output_index": 0, "content_index": 0, "item_id": item["id"],
                    "part": {"type": "output_text", "text": "", "annotations": []}},
                   {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "item_id": item["id"],
                    "delta": item["content"][0]["text"]}]
    events += [{"type": "response.output_item.done", "output_index": 0, "item": item},
               {"type": "response.completed", "response": done}]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def say(text):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def call(name, arguments):
    return {"type": "function_call", "name": name, "arguments": json.dumps(arguments)}


def launch(number, agent):
    # The call shape that the harness's go skill prescribes.
    return call("subagent", {"agent": agent, "label": agent, "cwd": "/app", "context": "fresh", "async": False,
                             "output": f"/app/.audit/runs/{number:02d}-{agent}.md",
                             "options": {"maxOutput": {"lines": 15}}, "task": "Merge equal runs"})


def script():
    solution = (ROOT / "tasks/runs/solution/runs.py").read_text(encoding="utf-8")
    write = "cat > /app/runs.py <<'EOF'\n" + solution + "\nEOF\n"
    probe = "node -e \"$(cat <<'EOF'\n" + PROBE + "\nEOF\n)\""
    return [
        launch(1, "sigma"), call("bash", {"command": write + probe}), say("READY\n\nImplemented."),
        launch(2, "qa-gen"), say("PASS\n\nChecked."),
        launch(3, "review"), say("PASS\n\nReviewed."),
        say("Delivered."),
    ]


def main():
    replies = script()
    seen = []

    async def codex(request):
        assert str(request.url) == "https://chatgpt.com/backend-api/codex/responses", request.url
        assert request.headers["authorization"] == "Bearer " + ACCESS
        assert request.headers["chatgpt-account-id"] == "SENTINEL_ACCOUNT"
        number = len(seen)
        seen.append(request.headers.get("content-encoding"))
        item = dict(replies[number])
        if item["type"] == "function_call":
            item.update(id=f"fc_{number}", call_id=f"call_{number}", status="completed")

        async def body():
            yield sse(item, number).encode()
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body())

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        os.environ["HARNESS_CODEX_HOME"] = str(root / "login")
        os.environ["EVAL_TIMEOUT"] = "120"
        (root / "login").mkdir()
        (root / "login/auth.json").write_text(json.dumps({"tokens": {
            "access_token": ACCESS, "refresh_token": "SENTINEL_REFRESH", "account_id": "SENTINEL_ACCOUNT"}}))
        snapshot(SOURCE, root / "harness")
        with Proxy(httpx2.MockTransport(codex)) as proxy:
            result = trial(ROOT / "tasks/runs", root / "harness", proxy, root / "sessions")
        logs = "\n".join(p.read_text(encoding="utf-8") for p in (root / "sessions").rglob("*.jsonl"))
    print(json.dumps({k: v for k, v in result.items() if k != "agents"}, indent=2))
    found = {line.removeprefix("PROBE ") for line in probes(logs)}
    print("Seen from the container:", *found)
    expected = {"internet": "blocked", "host": "blocked", "dns": "blocked", "unauthenticated": 403,
                "apikey": "none", "socket": "none"}
    checks = {
        "trial passed": result["status"] == "pass",
        "every scripted reply used": len(seen) == len(replies) == result["upstream"].get("200"),
        "stages recorded": [s["outcome"] for s in result["stages"]] == ["READY", "PASS", "PASS"],
        "review used its own model": [s["model"] for s in result["stages"]][-1:] == ["gpt-6.3-astra"],
        "container is isolated": [json.loads(f) for f in found] == [expected],
        "no credential in transcripts": bool(logs) and not any(s in logs for s in SECRETS),
    }
    for name, passed in checks.items():
        print("ok  " if passed else "FAIL", name)
    return int(not all(checks.values()))


def probes(logs):
    # Not splitlines(): JSON strings may contain Unicode line separators.
    for line in filter(None, logs.split("\n")):
        message = json.loads(line).get("message") or {}
        if message.get("role") == "toolResult":
            for block in message.get("content", []):
                yield from (row for row in block.get("text", "").splitlines() if row.startswith("PROBE "))


if __name__ == "__main__":
    sys.exit(main())

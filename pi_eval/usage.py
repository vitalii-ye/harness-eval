"""Extract counters inside a disposable trial. Never export raw messages."""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

FIELDS = ("input", "output", "cacheRead", "cacheWrite", "requests", "tools", "cost")


def collect(root):
    agents = defaultdict(lambda: dict.fromkeys(FIELDS, 0))
    labels = {}
    summaries = {}
    children = []
    finished = False
    stages = []

    def add(agent, usage, tools=0, calls=1, stage=None):
        for counts in [agents[agent]] + ([stage] if stage is not None else []):
            tally(counts, usage, tools, calls)

    def tally(counts, usage, tools, calls):
        for field in FIELDS[:4]:
            counts[field] += usage.get(field, 0)
        counts["cost"] += usage.get("cost", {}).get("total", 0)
        counts["requests"] += calls
        counts["tools"] += tools

    def messages(path, stage=None):
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if stage is not None:
                    if row.get("type") == "thinking_level_change":
                        stage["thinking"] = row.get("thinkingLevel")
                    if row.get("type") == "session":
                        stage["started"] = row.get("timestamp", "")
                if row.get("type") == "usage" and row.get("kind") == "subagent":
                    parts = row.get("note", "").split()
                    if len(parts) >= 2:
                        labels[parts[1]] = parts[0]
                        summaries[parts[1]] = row["usage"]
                msg = row.get("message", {})
                if msg.get("role") == "assistant":
                    yield msg

    def count(agent, msg, stage=None):
        usage = msg.get("usage") or {}
        tools = sum(isinstance(c, dict) and c.get("type") == "toolCall" for c in msg.get("content", []))
        add(agent, usage, tools, int(bool(usage.get("totalTokens") or usage.get("output"))), stage)

    for path in root.rglob("*.jsonl"):
        if "subagent-artifacts" in path.parts:
            match = re.fullmatch(r"([0-9a-f-]{36})_([\w-]+?)(?:_\d+)?_transcript\.jsonl", path.name)
            if match:
                labels.setdefault(match[1], match[2])
        elif path.name == "session.jsonl":
            children.append(path)
        elif path.parent == root or path.parent.parent == root:
            for msg in messages(path):
                count("orchestrator", msg)
                finished = msg.get("stopReason") == "stop"

    seen = set()
    for path in children:
        run = path.parent.parent.name
        seen.add(run)
        stage = dict(agent=labels.get(run, "unknown"), started="", model=None,
                     thinking=None, outcome="UNKNOWN", cycle=0, provider_error=False,
                     **dict.fromkeys(FIELDS, 0))
        for msg in messages(path, stage):
            count(stage["agent"], msg, stage)
            stage["model"] = msg.get("model")
            # Only an error on the last response ended the stage. Earlier ones were retried.
            stage["provider_error"] = msg.get("stopReason") == "error"
            if msg.get("stopReason") == "stop":
                text = "".join(c.get("text", "") for c in msg.get("content", [])
                               if isinstance(c, dict) and c.get("type") == "text")
                status = re.match(r"^\s*(READY|PASS|FAIL|BLOCKED|DEFERRED|NEEDS_INPUT)\b", text)
                if status:
                    stage["outcome"] = status[1]
        stages.append(stage)
    # Pi also posts rollups to the parent. Only use those for missing transcripts.
    for run in summaries.keys() - seen:
        add(labels[run], summaries[run], calls=0)
    # A repair cycle starts when implementation follows a failed check.
    stages.sort(key=lambda s: s["started"])
    cycle = 0
    failed = False
    for stage in stages:
        if stage["agent"] == "sigma" and failed:
            cycle += 1
            failed = False
        failed = failed or stage["outcome"] == "FAIL"
        stage["cycle"] = cycle
    return {"stages": stages, "repairs": cycle,
            "provider_error": any(s["provider_error"] for s in stages[-1:]), "agents": dict(agents), "finished": finished,
            "summary_only": len(summaries.keys() - seen)}


if __name__ == "__main__":
    print(json.dumps(collect(Path(sys.argv[1]))))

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

    def add(agent, usage, tools=0, calls=1):
        counts = agents[agent]
        for field in FIELDS[:4]:
            counts[field] += usage.get(field, 0)
        counts["cost"] += usage.get("cost", {}).get("total", 0)
        counts["requests"] += calls
        counts["tools"] += tools

    def messages(path):
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if row.get("type") == "usage" and row.get("kind") == "subagent":
                    parts = row.get("note", "").split()
                    if len(parts) >= 2:
                        labels[parts[1]] = parts[0]
                        summaries[parts[1]] = row["usage"]
                msg = row.get("message", {})
                if msg.get("role") == "assistant":
                    yield msg

    def count(agent, msg):
        usage = msg.get("usage") or {}
        tools = sum(isinstance(c, dict) and c.get("type") == "toolCall" for c in msg.get("content", []))
        add(agent, usage, tools, int(bool(usage.get("totalTokens") or usage.get("output"))))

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
        for msg in messages(path):
            count(labels.get(run, "unknown"), msg)
    # Pi also posts rollups to the parent. Only use those for missing transcripts.
    for run in summaries.keys() - seen:
        add(labels[run], summaries[run], calls=0)
    return {"agents": dict(agents), "finished": finished,
            "summary_only": len(summaries.keys() - seen)}


if __name__ == "__main__":
    print(json.dumps(collect(Path(sys.argv[1]))))

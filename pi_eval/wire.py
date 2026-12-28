"""Stdlib-only Pi JSONL projection, also executed on the task side of Harbor exec."""

import json
import math
import os
import sys


_STOP_REASONS = {"stop", "toolUse", "length", "error", "aborted"}
_PRIVATE_KEYS = {
    "thinking", "thinkingsignature", "thoughtsignature", "textsignature", "signature",
    "reasoning", "reasoningcontent", "providermetadata", "errormessage",
}


class InvalidEvent(ValueError):
    pass


def _object(value):
    if not isinstance(value, dict):
        raise InvalidEvent
    return value


def _identifier(value):
    if not isinstance(value, str) or not value:
        raise InvalidEvent
    return value


def _args(value):
    if isinstance(value, dict):
        return {key: _args(item) for key, item in value.items()
                if key.lower().replace("_", "").replace("-", "") not in _PRIVATE_KEYS}
    if isinstance(value, list):
        return [_args(item) for item in value]
    if type(value) is float and not math.isfinite(value):
        raise InvalidEvent
    return value


def _content(blocks, *, role):
    if isinstance(blocks, str) and role in ("user", "system", "custom"):
        return [{"type": "text", "text": blocks}]
    if not isinstance(blocks, list):
        raise InvalidEvent
    result = []
    for block in blocks:
        block = _object(block)
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            result.append({"type": "text", "text": block["text"]})
        elif kind == "toolCall" and role == "assistant":
            result.append({"type": "toolCall", "id": _identifier(block.get("id")),
                           "name": _identifier(block.get("name")),
                           "arguments": _args(_object(block.get("arguments")))})
        elif kind == "thinking" and role == "assistant" and isinstance(block.get("thinking"), str):
            continue  # Private reasoning is not projected.
        elif kind == "image" and role in ("user", "toolResult", "custom"):
            _identifier(block.get("data"))
            _identifier(block.get("mimeType"))
        else:
            raise InvalidEvent
    return result


def _usage(raw):
    raw = _object(raw)
    result = {}
    for field in ("input", "output", "cacheRead", "cacheWrite"):
        if field in raw:
            value = raw[field]
            if type(value) is not int or value < 0:
                raise InvalidEvent
            result[field] = value
    if "cost" in raw:
        cost = _object(raw["cost"])
        if "total" in cost:
            total = cost["total"]
            if type(total) not in (float, int) or not math.isfinite(total) or total < 0:
                raise InvalidEvent
            result["cost"] = {"total": total}
    return result


def project(line):
    """Parse one line; never propagate input text in an exception."""
    try:
        event = _object(json.loads(line))
        kind = event.get("type")
        if not isinstance(kind, str) or kind == "invalid":
            raise InvalidEvent
        if kind == "session":
            return {"type": kind, "id": _identifier(event.get("id"))}
        if kind == "agent_start":
            return {"type": kind}
        if kind == "agent_settled":
            aborted = event.get("aborted", False)
            if type(aborted) is not bool:
                raise InvalidEvent
            return {"type": kind, "aborted": aborted}
        if kind == "compaction_end":
            raw_result = event.get("result")
            if raw_result is None:
                return None
            usage = _usage(_object(raw_result).get("usage", {}))
            # Preserve the wire shape for a second projection, but never the
            # summary, diagnostic text, or other compaction metadata.
            return {"type": kind, "result": {"usage": usage}} if usage else None
        if kind != "message_end":
            return None

        raw = _object(event.get("message"))
        role = raw.get("role")
        if "timestamp" in raw and (type(raw["timestamp"]) is not int or raw["timestamp"] < 0):
            raise InvalidEvent
        # Recognized context-only roles are not exported by this adapter.
        if role in ("bashExecution", "branchSummary", "compactionSummary"):
            field = "output" if role == "bashExecution" else "summary"
            if not isinstance(raw.get(field), str):
                raise InvalidEvent
            return None
        if role not in ("user", "assistant", "toolResult", "system", "custom"):
            raise InvalidEvent
        content = _content(raw.get("content"), role=role)
        if role in ("system", "custom"):
            return None
        message = {"role": role, "content": content}
        if "timestamp" in raw:
            message["timestamp"] = raw["timestamp"]
        if role == "assistant":
            reason = raw.get("stopReason")
            if not isinstance(reason, str) or reason not in _STOP_REASONS:
                raise InvalidEvent
            unsuccessful = reason in ("error", "aborted")
            if not unsuccessful or "provider" in raw or "model" in raw:
                message["provider"] = _identifier(raw.get("provider"))
                message["model"] = _identifier(raw.get("model"))
            message["stopReason"] = reason
            message["usage"] = _usage(raw.get("usage", {}))
            if unsuccessful:
                message["content"] = []
            elif reason == "toolUse" and not any(block["type"] == "toolCall" for block in content):
                raise InvalidEvent
        elif role == "toolResult":
            message["toolCallId"] = _identifier(raw.get("toolCallId"))
            if "usage" in raw:
                message["usage"] = _usage(raw["usage"])
        return {"type": kind, "message": message}
    except (ValueError, RecursionError, OverflowError):
        raise InvalidEvent("invalid_pi_event") from None


def _redact(obj, secret):
    if isinstance(obj, str):
        return obj.replace(secret, "[redacted]")
    if isinstance(obj, list):
        return [_redact(item, secret) for item in obj]
    if isinstance(obj, dict):
        return {_redact(key, secret): _redact(value, secret) for key, value in obj.items()}
    return obj


def filter_stream(lines, *, secret=""):
    for line in lines:
        if not line.strip():
            continue
        try:
            event = project(line)
            if event is not None:
                if secret:
                    event = _redact(event, secret)
                yield json.dumps(event, separators=(",", ":"), allow_nan=False)
        except (InvalidEvent, RecursionError, ValueError):
            yield '{"type":"invalid"}'


if __name__ == "__main__":
    for safe_line in filter_stream(sys.stdin, secret=os.environ.get(sys.argv[1], "")):
        print(safe_line)

"""Decode Claude Code stream-json events for live updates and historical backfill."""

import json
import math


def object_value(value):
    return value if isinstance(value, dict) else {}


def nonempty_string(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def finite_amount(value):
    return value if type(value) in (int, float) and 0 <= value < math.inf else None


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def decode_event(line):
    try:
        return object_value(json.loads(line, parse_constant=reject_constant))
    except (UnicodeError, ValueError):
        return {}


def compact(value, limit=160):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    text = " ".join(value.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


RAW_TOKEN_FIELDS = (
    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens",
)


def token_counts(usage):
    return {key: usage[key] for key in RAW_TOKEN_FIELDS
            if type(usage.get(key)) is int and usage[key] >= 0}


def normalize_claude_usage(counts):
    if not counts:
        return None
    cached = counts.get("cache_read_input_tokens", 0) + counts.get("cache_creation_input_tokens", 0)
    input_tokens = counts.get("input_tokens", 0)
    output_tokens = counts.get("output_tokens", 0)
    return {"input_tokens": input_tokens, "cached_input_tokens": cached,
            "output_tokens": output_tokens, "total_tokens": input_tokens + cached + output_tokens}


def result_failed(result):
    subtype = nonempty_string(result.get("subtype")) or ""
    return result.get("is_error") is True or subtype.startswith("error")


class ClaudeStream:
    def __init__(self):
        self.session_id = None
        self.model = None
        self.effort = None
        self.assistant_usage = {}
        self.assistant_totals = dict.fromkeys(RAW_TOKEN_FIELDS, 0)
        self.result_usage = {}
        self.result = {}

    @property
    def usage(self):
        if self.result_usage:
            return normalize_claude_usage(self.result_usage)
        return normalize_claude_usage(self.assistant_totals) if self.assistant_usage else None

    @property
    def cost_usd(self):
        return finite_amount(self.result.get("total_cost_usd"))

    @property
    def failed(self):
        return result_failed(self.result)

    def observe(self, event):
        kind = event.get("type")
        if kind not in ("system", "assistant", "result"):
            return
        message = object_value(event.get("message"))
        if not event.get("parent_tool_use_id"):
            self.observe_settings(event, message)
        if kind == "assistant":
            counts = token_counts(object_value(message.get("usage")))
            if counts:
                message_id = nonempty_string(message.get("id")) or nonempty_string(event.get("uuid")) or object()
                previous = self.assistant_usage.setdefault(message_id, {})
                for key, count in counts.items():
                    self.assistant_totals[key] += count - previous.get(key, 0)
                previous.update(counts)
        elif kind == "result":
            self.result = event
            self.result_usage = token_counts(object_value(event.get("usage")))
            if not self.model:
                models = object_value(event.get("modelUsage"))
                self.model = next((key for key in models if nonempty_string(key)), None)

    def observe_settings(self, event, message):
        # Claude identifies subagent messages by parent_tool_use_id. Activity and
        # usage still count, while the effective model belongs to the main session.
        self.session_id = nonempty_string(event.get("session_id")) or self.session_id
        model = nonempty_string(message.get("model")) or nonempty_string(event.get("model"))
        if model and model != "<synthetic>":
            self.model = model
        for source in (message, event):
            for key in ("reasoning_effort", "reasoningEffort", "effortLevel", "effort"):
                value = nonempty_string(source.get(key))
                if value:
                    self.effort = value
                    break


def activities(event):
    """Yield text-only monitor entries from message content blocks."""
    kind = event.get("type")
    if kind == "system" and event.get("subtype") == "init":
        yield "session", "Claude session started", compact(event.get("model") or "", 1000)
    elif kind in ("assistant", "user"):
        blocks = object_value(event.get("message")).get("content")
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if kind == "assistant" and block_type == "text" and isinstance(block.get("text"), str):
                yield "message", "Assistant", block["text"][:4000]
            elif kind == "assistant" and block_type == "tool_use":
                name = compact(block.get("name") or "Tool", 80)
                arguments = object_value(block.get("input"))
                if isinstance(arguments.get("command"), str):
                    yield "command", name, arguments["command"][:4000]
                else:
                    detail = arguments.get("file_path") or arguments.get("path") or arguments.get("pattern")
                    yield "tool", name, compact(detail or arguments, 1000) if arguments else ""
            elif kind == "user" and block_type == "tool_result":
                error = block.get("is_error") is True
                yield ("error" if error else "tool_result",
                       "Tool failed" if error else "Tool finished", compact(block.get("content") or "", 1000))
    elif kind == "result":
        failed = result_failed(event)
        yield ("error" if failed else "report",
               "Claude reported an error" if failed else "Claude returned a result",
               compact(event.get("result") or event.get("errors") or "", 1000))

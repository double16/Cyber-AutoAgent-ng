"""Add OpenInference attributes at the shared export boundary."""

import json
from copy import copy

from opentelemetry.sdk.trace import Event
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.trace import Status

from modules.utils.redaction import redact, redact_text

KINDS = {"chat": "LLM", "invoke_agent": "AGENT", "execute_tool": "TOOL",
         "execute_event_loop_cycle": "CHAIN"}


def enrich_span(span, *, phoenix=False):
    """Copy a span without changing its recorded evidence or identity."""
    result = copy(span)
    attributes = dict(span.attributes or {})
    kind = attributes.get("openinference.span.kind") or KINDS.get(attributes.get("gen_ai.operation.name"))
    if kind:
        attributes.setdefault("openinference.span.kind", kind)
    model = attributes.get("gen_ai.response.model") or attributes.get("gen_ai.request.model")
    if model:
        attributes.setdefault("llm.model_name", model)
    if kind == "LLM":
        for destination, sources in {
            "prompt": ("input_tokens", "prompt_tokens"),
            "completion": ("output_tokens", "completion_tokens"),
            "total": ("total_tokens",),
            "prompt_details.cache_read": ("cache_read_input_tokens", "cache_read.input_tokens"),
            "prompt_details.cache_write": ("cache_write_input_tokens", "cache_creation.input_tokens"),
            "completion_details.reasoning": ("reasoning_tokens",),
        }.items():
            for source in sources:
                value = attributes.get(f"gen_ai.usage.{source}")
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    attributes.setdefault(f"llm.token_count.{destination}", value)
                    break
        prompt = attributes.get("llm.token_count.prompt")
        completion = attributes.get("llm.token_count.completion")
        if isinstance(prompt, int) and isinstance(completion, int):
            attributes.setdefault("llm.token_count.total", prompt + completion)
    elif phoenix:
        # Phoenix translates GenAI usage too; container totals must not become charges.
        attributes = {k: v for k, v in attributes.items()
                      if not k.startswith(("gen_ai.usage.", "llm.token_count."))}
    messages = {"input": [], "output": []}
    for event in getattr(span, "events", ()) or ():
        payload = event.attributes or {}
        if event.name == "gen_ai.client.inference.operation.details":
            for direction in messages:
                value = payload.get(f"gen_ai.{direction}.messages")
                if isinstance(value, str):
                    attributes.setdefault(f"gen_ai.{direction}.messages", value)
        elif event.name in ("gen_ai.system.message", "gen_ai.user.message",
                            "gen_ai.assistant.message", "gen_ai.tool.message", "gen_ai.choice"):
            direction = "output" if event.name == "gen_ai.choice" else "input"
            value = payload.get("message", payload.get("content"))
            if value is not None:
                messages[direction].append({"role": payload.get("role", event.name.split(".")[1]),
                                            "content": value})
    for direction in ("input", "output"):
        if messages[direction]:
            attributes.setdefault(f"gen_ai.{direction}.messages", json.dumps(messages[direction]))
        value = attributes.get(f"gen_ai.{direction}.messages")
        if isinstance(value, str):
            attributes.setdefault(f"{direction}.value", value)
            attributes.setdefault(f"{direction}.mime_type", "application/json")
            try:
                decoded = json.loads(value)
            except (ValueError, TypeError):
                decoded = None
            if isinstance(decoded, list):
                for index, message in enumerate(decoded):
                    if isinstance(message, dict):
                        prefix = f"llm.{direction}_messages.{index}.message"
                        role = message.get("role")
                        if isinstance(role, str):
                            attributes.setdefault(f"{prefix}.role", role)
                        content = message.get("content", message.get("parts"))
                        if content is not None:
                            attributes.setdefault(f"{prefix}.content", content if isinstance(content, str)
                                                  else json.dumps(content))
    for source, target in (("gen_ai.tool.name", "tool.name"),
                           ("gen_ai.tool.call.arguments", "tool.parameters")):
        if source in attributes:
            attributes.setdefault(target, attributes[source])
    result._attributes = {key: redact(value) for key, value in attributes.items()}
    result._events = tuple(Event(
        name=redact_text(event.name),
        attributes={key: redact(value) for key, value in (event.attributes or {}).items()},
        timestamp=getattr(event, "timestamp", None),
    ) for event in getattr(span, "events", ()) or ())
    if getattr(span, "name", None):
        result._name = redact_text(span.name)
    status = getattr(span, "status", None)
    if status is not None and status.description is not None:
        result._status = Status(status.status_code, redact_text(status.description))
    return result


class OpenInferenceExporter(SpanExporter):
    """Preserve exporter lifecycle while translating independent span copies."""

    def __init__(self, exporter, *, phoenix=False):
        self.exporter = exporter
        self.phoenix = phoenix

    def export(self, spans):
        return self.exporter.export(tuple(enrich_span(span, phoenix=self.phoenix) for span in spans))

    def shutdown(self):
        return self.exporter.shutdown()

    def force_flush(self, timeout_millis=30000):
        return self.exporter.force_flush(timeout_millis)

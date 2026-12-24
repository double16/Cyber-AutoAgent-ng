"""Native provider output inside the Strands lifecycle, after bounded investigation."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import AsyncGenerator, Callable
from copy import deepcopy
from typing import Any

from pydantic import BaseModel, ValidationError
from strands.models.model import Model
from strands.tools.registry import ToolRegistry
from strands.types.exceptions import MaxTokensReachedException

from modules.agents.structured_outputs import StructuredOutputUnavailableError
from modules.config.models.generation_budget import is_summary_generation
from modules.config.models.structured_output import StructuredOutputValidationError

logger = logging.getLogger(__name__)
_UNSUPPORTED_NATIVE: set[tuple[str, str, str]] = set()

INVESTIGATION_GUIDANCE = (
    "\n\n## Investigation handoff\n"
    "This pass gathers evidence for a separate structured final decision. Use only the supplied "
    "investigation tools as needed, then end your turn with concise evidence notes. Do not call an "
    "output-schema tool or serialize the final decision here. The controller will supply the output "
    "schema to a tool-free finalization call. Existing task scope and evidence limits still apply."
)
FINALIZATION_GUIDANCE = (
    "\n\n## Structured finalization\n"
    "Investigation is closed. Use the supplied task, evidence, controller observations, and correction "
    "feedback to return the final decision matching the response schema. No investigation or "
    "publication tools are available in this pass. Complete or correct assessments using already supplied "
    "inspected content and receipts; this requires no new inspection. Request publication changes only "
    "for defects in the publication, not defects in your review. Do not invent missing evidence."
)



class StructuredReviewPrompt(str):
    """Explicit investigation inputs separate from the final decision contract."""

    def __new__(cls, finalization: str, investigation: str, *, decision_contract: str | None = None):
        value = super().__new__(cls, finalization)
        value.investigation = investigation
        value.decision_contract = decision_contract if decision_contract is not None else finalization
        return value


def native_unavailable(error: BaseException) -> bool:
    """Recognize explicit transport unavailability without confusing it with invalid model data."""
    if isinstance(error, (NotImplementedError, StructuredOutputUnavailableError)):
        return True
    message = str(error).lower()
    if any(marker in message for marker in (
        "invalid schema", "schema keyword", "schema property", "unsupported schema", "schema type",
        "additionalproperties", "maxitems", "minitems", "anyof", "oneof", "$ref",
    )):
        return False
    return (
        any(word in message for word in ("not supported", "unsupported", "not implemented"))
        and any(word in message for word in ("response_format", "json_schema", "structured output", "format"))
        and not any(word in message for word in ("context", "token", "authentication", "credential"))
    )


class StructuredPayload(dict):
    """Canonical output plus controller-only evidence for subsequent consistency correction."""

    def __init__(self, data: dict[str, Any], messages: list[dict[str, Any]]) -> None:
        super().__init__(data)
        self.finalization_messages = deepcopy(messages)


class NativeFinalizer(Model):
    """Bridge validated provider results into SDK events; never expose investigation tools."""

    def __init__(
        self, model: Model, output_model: type[BaseModel],
        record_failed_metadata: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.model = model
        self.record_failed_metadata = record_failed_metadata
        self.output_model = output_model
        self.schema_id = hashlib.sha256(json.dumps(output_model.model_json_schema(), sort_keys=True).encode()).hexdigest()
        provider = getattr(model, "_cyber_provider", "")
        config = model.get_config()
        endpoint = str(getattr(model, "host", "")) or str(
            getattr(model, "client_args", {}).get("api_base", "")
        )
        self.capability_key = (provider, endpoint, str(config.get("model_id", "")))
        self.native = (getattr(model, "_cyber_native_structured_output", False)
                       and self.capability_key not in _UNSUPPORTED_NATIVE)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.model, name)

    def get_config(self) -> Any:
        return self.model.get_config()

    def update_config(self, **model_config: Any) -> None:
        self.model.update_config(**model_config)

    async def structured_output(self, *args: Any, **kwargs: Any) -> AsyncGenerator:
        async for event in self.model.structured_output(*args, **kwargs):
            yield event

    async def stream(
        self, messages, tool_specs=None, system_prompt=None, tool_choice=None, **kwargs,
    ) -> AsyncGenerator:
        # The SDK creates exactly one output tool for this finalization. Its Python-validated
        # arguments are constructed locally after native decoding, never generated as tool syntax.
        specs = [spec for spec in tool_specs or [] if spec["name"] == self.output_model.__name__]
        if not specs and is_summary_generation():
            async for event in self.model.stream(messages, system_prompt=system_prompt, **kwargs):
                yield event
            return
        if len(specs) != 1:
            raise ValueError("Native finalization requires exactly its declared output schema")
        if self.native:
            try:
                output = None
                metadata = []
                async for event in self.model.structured_output(
                    self.output_model, messages, system_prompt=system_prompt,
                ):
                    if "output" in event:
                        try:
                            output = self.output_model.model_validate(event["output"])
                        except ValidationError as error:
                            raise StructuredOutputValidationError(
                                error, json.dumps(event["output"], ensure_ascii=False),
                            ) from None
                    elif "metadata" in event:
                        metadata.append(event)
                if output is None:
                    raise ValueError("Native structured generation returned no output")
            except Exception as error:
                # The SDK never consumes buffered metadata when this iterator raises.
                # Account before propagation (or transport fallback), while hooks are active.
                if self.record_failed_metadata is not None:
                    for event in metadata:
                        self.record_failed_metadata(event["metadata"])
                if not native_unavailable(error):
                    logger.info("Structured finalization mode=native schema=%s outcome=%s",
                                self.schema_id, type(error).__name__)
                    raise
                self.native = False
                _UNSUPPORTED_NATIVE.add(self.capability_key)
                logger.info("Structured finalization mode=tool schema=%s fallback=native_unsupported",
                            self.schema_id)
            else:
                logger.info("Structured finalization mode=native schema=%s outcome=validated", self.schema_id)
                yield {"messageStart": {"role": "assistant"}}
                yield {"contentBlockStart": {"start": {"toolUse": {
                    "toolUseId": uuid.uuid4().hex, "name": specs[0]["name"],
                }}, "contentBlockIndex": 0}}
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": output.model_dump_json()}},
                                             "contentBlockIndex": 0}}
                yield {"contentBlockStop": {"contentBlockIndex": 0}}
                yield {"messageStop": {"stopReason": "tool_use"}}
                for event in metadata:
                    yield event
                return
        logger.info("Structured finalization mode=tool schema=%s", self.schema_id)
        async for event in self.model.stream(
            messages, tool_specs=specs, system_prompt=system_prompt, tool_choice=tool_choice, **kwargs,
        ):
            yield event


def invoke_structured(
    agent: Any, prompt: str, output_model: type[BaseModel], *, investigate: bool = False,
    invocation_kwargs: dict[str, Any] | None = None,
    before_finalize: Callable[[], None] | None = None,
    finalization_context: str = "",
    investigation_system_prompt: str | None = None,
    investigation_prompt: str | None = None,
) -> Any:
    """Retain SDK lifecycle while selecting native output for the final decision only."""
    kwargs = dict(invocation_kwargs or {})
    complete_prompt = prompt + ("\n" + finalization_context if finalization_context else "")
    model = getattr(agent, "model", None)
    if not isinstance(model, Model):
        # Compatibility for injected runners and SDK-compatible external agents.
        return agent(complete_prompt, structured_output_model=output_model, **kwargs)
    if investigate:
        original_system = agent.system_prompt
        investigation_system = original_system if investigation_system_prompt is None else investigation_system_prompt
        agent.system_prompt = str(investigation_system or "") + INVESTIGATION_GUIDANCE
        try:
            result = agent(investigation_prompt if investigation_prompt is not None else prompt, **kwargs)
        finally:
            agent.system_prompt = original_system
        if getattr(result, "stop_reason", None) in {
            "limit_turns", "interrupt", "checkpoint", "cancelled", "guardrail_intervened", "content_filtered",
        }:
            raise RuntimeError("Investigation stopped before structured finalization")
    if before_finalize is not None:
        before_finalize()
    final_prompt = ((complete_prompt if investigation_prompt is not None else finalization_context)
                    + FINALIZATION_GUIDANCE) if investigate else complete_prompt
    def record_failed_metadata(metadata: dict[str, Any]) -> None:
        if metadata.get("usage"):
            agent.event_loop_metrics.update_usage(metadata["usage"])
        if metadata.get("metrics"):
            agent.event_loop_metrics.update_metrics(metadata["metrics"])

    adapter = NativeFinalizer(model, output_model, record_failed_metadata)
    registry = agent.tool_registry
    agent.tool_registry = ToolRegistry()
    agent.model = adapter
    previous_native = getattr(model, "_cyber_native_schema", False)
    model._cyber_native_schema = True
    finalization_start = len(agent.messages)
    try:
        return agent(final_prompt, structured_output_model=output_model, **kwargs)
    except (ValidationError, ValueError, MaxTokensReachedException) as error:
        # Let the existing caller own correction counts. Carry evidence forward so its
        # next bounded attempt can close investigation instead of replaying tool calls.
        retained = deepcopy(agent.messages)
        if isinstance(error, MaxTokensReachedException):
            retained = retained[:finalization_start] + [
                message for message in retained[finalization_start:] if message.get("role") != "assistant"
            ]
        error.native_finalization_messages = retained
        error.native_finalization_context = finalization_context
        raise
    finally:
        model._cyber_native_schema = previous_native
        agent.model = model
        agent.tool_registry = registry


def retained_finalization_prompt(
    original_prompt: str, error: BaseException, *, prompt_review: bool = False,
) -> str | None:
    """Render exact retained investigation for an existing caller-owned correction cycle."""
    messages = getattr(error, "native_finalization_messages", None)
    if messages is None:
        return None
    guidance = (
        "\n## Prompt review finalization\nReturn the complete five-check checklist JSON. "
        "Use the supplied draft, authoritative requirements and valid correction feedback. "
        "Do not repeat settled reasoning or produce a replacement draft."
        if prompt_review else FINALIZATION_GUIDANCE
    )
    heading = "\n## Retained structured context" if prompt_review else "\n## Retained structured investigation"
    sections = [original_prompt, guidance, heading]
    deferred_context = getattr(error, "native_finalization_context", "")
    if deferred_context:
        sections.append("\n## Retained finalization context\n" + deferred_context)
    for message in messages:
        content = message.get("content", [])
        if message.get("role") == "user":
            # Strands represents tool results as user messages, not a separate tool role.
            content = [block for block in content if "toolResult" in block]
        if content and (message.get("role") in {"assistant", "tool", "user"}):
            sections.append(f"\n{message['role']}: {json.dumps(content, ensure_ascii=False)}")
    return "\n".join(sections)

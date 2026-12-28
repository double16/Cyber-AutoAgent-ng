"""Ollama model provider. Copied from strands.models.ollama.

- Docs: https://ollama.com/
"""

import inspect
import json
import logging
import re
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, TypeVar, Unpack, cast, override

import ollama
from ollama import ChatResponse
from pydantic import BaseModel
from strands.models._validation import (
    _has_location_source,
    validate_config_keys,
    warn_on_tool_choice_not_supported,
)
from strands.models.model import Model
from strands.types.content import ContentBlock, Messages
from strands.types.exceptions import ContextWindowOverflowException
from strands.types.streaming import StopReason, StreamEvent
from strands.types.tools import ToolChoice, ToolSpec
from typing_extensions import TypedDict

from modules.config.models.provider_capture import ProviderResponseCapture
from modules.config.models.structured_output import validate_structured_json

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


async def _close_async_resource(resource: Any) -> None:
    """Close an async or sync Ollama resource when it exposes a close method."""

    if resource is None:
        return

    close = getattr(resource, "aclose", None) or getattr(resource, "close", None)
    if close is None:
        return

    result = close()
    if inspect.isawaitable(result):
        await result


class OllamaModel(Model):
    """Ollama model provider implementation.

    The implementation handles Ollama-specific features such as:

    - Local model invocation
    - Streaming responses
    - Tool/function calling
    """

    OVERFLOW_MESSAGES = {
        "the prompt is longer than the context length",
        "the input length exceeds the context length",
        "exceeds the available context",
        "exceeded max context length",
    }

    class OllamaConfig(TypedDict, total=False):
        """Configuration parameters for Ollama models.

        Attributes:
            additional_args: Any additional arguments to include in the request.
            keep_alive: Controls how long the model will stay loaded into memory following the request (default: "5m").
            max_tokens: Maximum number of tokens to generate in the response.
            model_id: Ollama model ID (e.g., "llama3", "mistral", "phi3").
            options: Additional model parameters (e.g., top_k).
            stop_sequences: List of sequences that will stop generation when encountered.
            temperature: Controls randomness in generation (higher = more random).
            top_p: Controls diversity via nucleus sampling (alternative to temperature).
            stream: True for streaming responses.
        """

        additional_args: dict[str, Any] | None
        context_window_limit: int | None
        keep_alive: str | None
        max_tokens: int | None
        model_id: str
        options: dict[str, Any] | None
        stop_sequences: list[str] | None
        temperature: float | None
        top_p: float | None
        top_k: int | None
        stream: bool | None

    def __init__(
            self,
            host: str | None,
            *,
            ollama_client_args: dict[str, Any] | None = None,
            **model_config: Unpack[OllamaConfig],
    ) -> None:
        """Initialize provider instance.

        Args:
            host: The address of the Ollama server hosting the model.
            ollama_client_args: Additional arguments for the Ollama client.
            **model_config: Configuration options for the Ollama model.
        """
        self.capture_directory: Path | None = None
        self.capture_role = "unknown"
        self.host = host
        self.client_args = dict(ollama_client_args or {})
        self.client_args.setdefault("trust_env", False)
        validate_config_keys(model_config, self.OllamaConfig)
        self.config = OllamaModel.OllamaConfig(**model_config)

        logger.info("config=<%s> | initializing", self.config)

    @override
    def update_config(self, **model_config: Unpack[OllamaConfig]) -> None:  # type: ignore
        """Update the Ollama Model configuration with the provided arguments.

        Args:
            **model_config: Configuration overrides.
        """
        validate_config_keys(model_config, self.OllamaConfig)
        self.config.update(model_config)

    @override
    def get_config(self) -> OllamaConfig:
        """Get the Ollama model configuration.

        Returns:
            The Ollama model configuration.
        """
        return self.config

    def _format_request_message_contents(self, role: str, content: ContentBlock) -> list[dict[str, Any]]:
        """Format Ollama compatible message contents.

        Ollama doesn't support an array of contents, so we must flatten everything into separate message blocks.

        Args:
            role: E.g., user.
            content: Content block to format.

        Returns:
            Ollama formatted message contents.

        Raises:
            TypeError: If the content block type cannot be converted to an Ollama-compatible format.
        """
        if "text" in content:
            return [{"role": role, "content": content["text"]}]

        if "reasoningContent" in content:
            # Prior thinking is diagnostic data, not input to the next Ollama turn.
            return []

        if "image" in content:
            return [{"role": role, "images": [content["image"]["source"]["bytes"]]}]

        if "toolUse" in content:
            tool_use = content["toolUse"]
            tool_name = tool_use.get("name") or tool_use["toolUseId"]
            return [
                {
                    "role": role,
                    "tool_calls": [
                        {
                            "function": {
                                "name": tool_name,
                                "arguments": tool_use["input"],
                            }
                        }
                    ],
                }
            ]

        if "toolResult" in content:
            return [
                formatted_tool_result_content
                for tool_result_content in content["toolResult"]["content"]
                for formatted_tool_result_content in self._format_request_message_contents(
                    "tool",
                    (
                        {"text": json.dumps(tool_result_content["json"], ensure_ascii=False)}
                        if "json" in tool_result_content
                        else cast(ContentBlock, tool_result_content)
                    ),
                )
            ]

        raise TypeError(f"content_type=<{next(iter(content))}> | unsupported type")

    def _format_request_messages(self, messages: Messages, system_prompt: str | None = None) -> list[dict[str, Any]]:
        """Format an Ollama compatible messages array.

        Args:
            messages: List of message objects to be processed by the model.
            system_prompt: System prompt to provide context to the model.

        Returns:
            An Ollama compatible messages array.
        """
        system_message = [{"role": "system", "content": system_prompt}] if system_prompt else []

        formatted_messages = []
        for message in messages:
            for content in message["content"]:
                # Check for location sources and skip with warning
                if _has_location_source(content):
                    logger.warning("Location sources are not supported by Ollama | skipping content block")
                    continue
                formatted_messages.extend(self._format_request_message_contents(message["role"], content))

        return system_message + formatted_messages

    def format_request(
            self, messages: Messages, tool_specs: list[ToolSpec] | None = None, system_prompt: str | None = None
    ) -> dict[str, Any]:
        """Format an Ollama chat streaming request.

        Args:
            messages: List of message objects to be processed by the model.
            tool_specs: List of tool specifications to make available to the model.
            system_prompt: System prompt to provide context to the model.

        Returns:
            An Ollama chat streaming request.

        Raises:
            TypeError: If a message contains a content block type that cannot be converted to an Ollama-compatible
                format.
        """
        return {
            "messages": self._format_request_messages(messages, system_prompt),
            "model": self.config["model_id"],
            "options": {
                **(self.config.get("options") or {}),
                **{
                    key: value
                    for key, value in [
                        ("num_predict", self.config.get("max_tokens")),
                        ("temperature", self.config.get("temperature")),
                        ("top_p", self.config.get("top_p")),
                        ("top_k", self.config.get("top_k")),
                        ("stop", self.config.get("stop_sequences")),
                    ]
                    if value is not None
                },
            },
            "stream": self.config.get("stream", True),
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": tool_spec["name"],
                        "description": tool_spec["description"],
                        "parameters": tool_spec["inputSchema"]["json"],
                    },
                }
                for tool_spec in tool_specs or []
            ],
            **({"keep_alive": self.config["keep_alive"]} if self.config.get("keep_alive") else {}),
            **(
                self.config["additional_args"]
                if "additional_args" in self.config and self.config["additional_args"] is not None
                else {}
            ),
        }

    def format_chunk(self, event: dict[str, Any]) -> StreamEvent:
        """Format the Ollama response events into standardized message chunks.

        Args:
            event: A response event from the Ollama model.

        Returns:
            The formatted chunk.

        Raises:
            RuntimeError: If chunk_type is not recognized.
                This error should never be encountered as we control chunk_type in the stream method.
        """
        match event["chunk_type"]:
            case "message_start":
                return {"messageStart": {"role": "assistant"}}

            case "content_start":
                if event["data_type"] in ("text", "reasoning_text"):
                    return {"contentBlockStart": {"start": {}}}

                tool_name = event["data"].function.name
                tool_use_id = f"tooluse_{uuid.uuid4().hex[:24]}"
                return {"contentBlockStart": {"start": {"toolUse": {"name": tool_name, "toolUseId": tool_use_id}}}}

            case "content_delta":
                match event["data_type"]:
                    case "tool":
                        tool_arguments = event["data"].function.arguments
                        return {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(tool_arguments)}}}}

                    case "reasoning_text":
                        return {"contentBlockDelta": {"delta": {"reasoningContent": {"text": event["data"]}}}}

                    case _:
                        return {"contentBlockDelta": {"delta": {"text": event["data"]}}}

            case "content_stop":
                return {"contentBlockStop": {}}

            case "message_stop":
                reason: StopReason
                if event["data"] == "tool_use":
                    reason = "tool_use"
                elif event["data"] == "length":
                    reason = "max_tokens"
                else:
                    reason = "end_turn"

                return {"messageStop": {"stopReason": reason}}

            case "metadata":
                prompt_eval_count = event["data"].prompt_eval_count
                eval_count = event["data"].eval_count
                total_duration = event["data"].total_duration
                if prompt_eval_count is None or eval_count is None or total_duration is None:
                    return {}
                try:
                    return {
                        "metadata": {
                            "usage": {
                                "inputTokens": int(prompt_eval_count),
                                "outputTokens": int(eval_count),
                                "totalTokens": int(eval_count) + int(prompt_eval_count),
                            },
                            "metrics": {
                                "latencyMs": int(total_duration / 1e6),
                            },
                        },
                    }
                except (ValueError, TypeError):
                    return {}

            case _:
                raise RuntimeError(f"chunk_type=<{event['chunk_type']} | unknown type")

    @staticmethod
    def _fallback_think_param(
            current_request: dict[str, Any], model_id: str, exc: Exception, registry: Any
    ) -> tuple[bool, Any | None]:
        """Progressively retry a rejected ``think`` value without omitting it."""
        if "think" not in current_request or current_request["think"] is False:
            return False, None

        previous_value = current_request["think"]
        if isinstance(previous_value, str):
            from modules.config.models.agent_profiles import ReasoningLevel

            fallback_value = ReasoningLevel.from_value(previous_value).to_bool()
        else:
            fallback_value = False

        current_request["think"] = fallback_value
        logger.warning(
            "Ollama rejected think=%r for %s (%s). Retrying with think=%r",
            previous_value,
            model_id,
            exc,
            fallback_value,
        )
        return True, fallback_value

    @classmethod
    def _raise_context_overflow(cls, error: ollama.ResponseError) -> None:
        """Normalize recognized provider input-capacity failures for every response path."""

        message = str(error).lower()
        if any(marker in message for marker in cls.OVERFLOW_MESSAGES) or re.search(
            r"input length\s*\([\d,]+\s+tokens?\)\s+exceeds the model.s maximum context length",
            message,
        ):
            raise ContextWindowOverflowException(str(error)) from error

    async def _chat_with_fallback(self, client: ollama.AsyncClient, request: dict[str, Any],
                                  capture: ProviderResponseCapture | None = None) -> Any:
        """Execute chat request with progressive parameter stripping upon provider errors."""
        from modules.config.models.agent_profiles import get_agent_settings_registry
        registry = get_agent_settings_registry()
        model_id = str(request.get("model", self.config.get("model_id", "")))

        current_request = dict(request)
        current_options = dict(current_request.get("options") or {})
        pending_think_fallback: Any | None = None

        while True:
            try:
                if capture is not None:
                    capture.request(current_request)
                response = await client.chat(**current_request)
                if pending_think_fallback is not None:
                    registry.record_parameter_fallback(
                        "ollama",
                        model_id,
                        "think",
                        pending_think_fallback,
                        "Ollama think compatibility fallback accepted",
                    )
                return response
            except Exception as exc:
                if isinstance(exc, ollama.ResponseError):
                    self._raise_context_overflow(exc)
                if isinstance(exc, RecursionError):
                    logger.error(
                        "Ollama request failed for %s with RecursionError; no parameter fallback will be attempted",
                        model_id,
                    )
                    raise
                err_msg = str(exc).lower()

                if "think" in err_msg or "reasoning" in err_msg:
                    think_fallback_applied, fallback_value = self._fallback_think_param(
                        current_request, model_id, exc, registry
                    )
                    if think_fallback_applied:
                        pending_think_fallback = fallback_value
                        continue

                # Fallback for options: top_k -> temperature -> top_p.
                if "top_k" in current_options and (
                    "top_k" in err_msg or "option" in err_msg or "unsupported" in err_msg or "invalid" in err_msg or "unknown" in err_msg
                ):
                    current_options.pop("top_k", None)
                    current_request["options"] = current_options
                    logger.warning("Ollama rejected top_k for %s (%s). Omitting top_k", model_id, exc)
                    registry.record_parameter_fallback("ollama", model_id, "top_k", None, "Ollama top_k rejected")
                    continue

                if "temperature" in current_options and (
                    "temperature" in err_msg or "option" in err_msg or "unsupported" in err_msg or "invalid" in err_msg or "unknown" in err_msg
                ):
                    current_options.pop("temperature", None)
                    current_request["options"] = current_options
                    logger.warning("Ollama rejected temperature for %s (%s). Omitting temperature", model_id, exc)
                    registry.record_parameter_fallback("ollama", model_id, "temperature", None, "Ollama temperature rejected")
                    continue

                if "top_p" in current_options and (
                    "top_p" in err_msg or "option" in err_msg or "unsupported" in err_msg or "invalid" in err_msg or "unknown" in err_msg
                ):
                    current_options.pop("top_p", None)
                    current_request["options"] = current_options
                    logger.warning("Ollama rejected top_p for %s (%s). Omitting top_p", model_id, exc)
                    registry.record_parameter_fallback("ollama", model_id, "top_p", None, "Ollama top_p rejected")
                    continue

                raise

    @override
    async def stream(
            self,
            messages: Messages,
            tool_specs: list[ToolSpec] | None = None,
            system_prompt: str | None = None,
            *,
            tool_choice: ToolChoice | None = None,
            **kwargs: Any,
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream conversation with the Ollama model.

        Args:
            messages: List of message objects to be processed by the model.
            tool_specs: List of tool specifications to make available to the model.
            system_prompt: System prompt to provide context to the model.
            tool_choice: Selection strategy for tool invocation. **Note: This parameter is accepted for
                interface consistency but is currently ignored for this model provider.**
            **kwargs: Additional keyword arguments for future extensibility.

        Yields:
            Formatted message chunks from the model.
        """
        warn_on_tool_choice_not_supported(tool_choice)

        logger.debug("formatting request")
        request = self.format_request(messages, tool_specs, system_prompt)
        logger.debug("request=<%s>", request)

        logger.debug("invoking model")
        tool_requested = [False]  # holder pattern

        client = ollama.AsyncClient(self.host, **self.client_args)
        response = None
        capture = ProviderResponseCapture(self.capture_directory, self.capture_role, self.config["model_id"])
        success = False
        try:
            response = await self._chat_with_fallback(client, request, capture)

            logger.debug("got response from model")
            if isinstance(response, ChatResponse):
                capture.response(response)
            yield self.format_chunk({"chunk_type": "message_start"})
            yield self.format_chunk({"chunk_type": "content_start", "data_type": "text"})

            def produce_chunks(event: ChatResponse) -> list[StreamEvent]:
                chunks = []

                for tool_call in event.message.tool_calls or []:
                    chunks.append(self.format_chunk({"chunk_type": "content_start", "data_type": "tool", "data": tool_call}))
                    chunks.append(self.format_chunk({"chunk_type": "content_delta", "data_type": "tool", "data": tool_call}))
                    chunks.append(self.format_chunk({"chunk_type": "content_stop", "data_type": "tool", "data": tool_call}))
                    tool_requested[0] = True

                chunks.append(self.format_chunk(
                    {"chunk_type": "content_delta", "data_type": "text", "data": event.message.content}))
                if event.message.thinking:
                    chunks.append(self.format_chunk(
                        {"chunk_type": "content_delta", "data_type": "reasoning_text", "data": event.message.thinking}))

                return chunks

            last_event = None
            if hasattr(response, "__aiter__"):
                async for event in response:
                    capture.response(event)
                    last_event = event
                    for se in produce_chunks(event):
                        yield se
            elif isinstance(response, ChatResponse):
                last_event = response
                for se in produce_chunks(response):
                    yield se
            else:
                raise ValueError(f"Invalid response type: {type(response)}")

            yield self.format_chunk({"chunk_type": "content_stop", "data_type": "text"})

            if last_event is not None:
                if last_event.done_reason in {"length", "max_tokens"}:
                    capture.finish(True)
                yield self.format_chunk(
                    {"chunk_type": "message_stop", "data": "tool_use" if tool_requested[0] else last_event.done_reason}
                )
                yield self.format_chunk({"chunk_type": "metadata", "data": last_event})
            else:
                yield self.format_chunk(
                    {"chunk_type": "message_stop", "data": "end_turn"}
                )

            success = True
            logger.debug("finished streaming response from model")
        except ollama.ResponseError as error:
            self._raise_context_overflow(error)
            raise
        finally:
            capture.finish(success)
            try:
                await _close_async_resource(response)
            finally:
                await _close_async_resource(client)

    @override
    async def structured_output(
            self, output_model: type[T], prompt: Messages, system_prompt: str | None = None, **kwargs: Any
    ) -> AsyncGenerator[dict[str, T | Any], None]:
        """Get structured output from the model.

        Args:
            output_model: The output model to use for the agent.
            prompt: The prompt messages to use for the agent.
            system_prompt: System prompt to provide context to the model.
            **kwargs: Additional keyword arguments for future extensibility.

        Yields:
            Model events with the last being the structured output.
        """
        formatted_request = self.format_request(messages=prompt, system_prompt=system_prompt)
        formatted_request["format"] = output_model.model_json_schema()
        formatted_request["stream"] = False

        client = ollama.AsyncClient(self.host, **self.client_args)
        response = None
        capture = ProviderResponseCapture(self.capture_directory, self.capture_role, self.config["model_id"])
        success = False
        try:
            response = await self._chat_with_fallback(client, formatted_request, capture)

            capture.response(response)
            if getattr(response, "done_reason", None) == "length":
                from strands.types.exceptions import MaxTokensReachedException

                from modules.handlers.max_token_recovery import attach_native_output_failure

                error = MaxTokensReachedException("Native structured generation reached its output limit")
                attach_native_output_failure(error, {"role": "assistant", "content": [
                    {"text": response.message.content or ""},
                    {"reasoningContent": {"reasoningText": {"text": response.message.thinking or ""}}},
                ]}, {"outputTokens": response.eval_count, "inputTokens": response.prompt_eval_count})
                raise error
            if all(getattr(response, key, None) is not None
                   for key in ("prompt_eval_count", "eval_count", "total_duration")):
                yield self.format_chunk({"chunk_type": "metadata", "data": response})
            content = response.message.content.strip()
            # Some Ollama-compatible chat parsers expose the terminal control token as text.
            # Strip only the observed terminal marker; arbitrary prose remains invalid JSON.
            if content.endswith("<|eot|>"):
                content = content.removesuffix("<|eot|>").rstrip()
                logger.info("Normalized trailing chat terminator on native structured response")
            validated = validate_structured_json(output_model, content)
            success = True
            yield {"output": validated}
        finally:
            capture.finish(success)
            try:
                await _close_async_resource(response)
            finally:
                await _close_async_resource(client)

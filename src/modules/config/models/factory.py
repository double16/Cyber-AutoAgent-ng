#!/usr/bin/env python3
"""
Model creation factory for all providers.

This module contains all model instantiation logic for Bedrock, Ollama, and LiteLLM.
Model creation is a configuration concern because it involves reading configuration,
applying provider-specific settings, and managing credentials.
"""
from __future__ import annotations

import contextlib
import dataclasses
import logging
import os
import sys
from functools import lru_cache
from math import floor
from typing import TYPE_CHECKING, Any

import ollama
from google.genai.types import HttpOptions, HttpRetryOptions
from strands.models import Model

from modules.config.models.agent_profiles import LLMRoleType
from modules.config.models.capabilities import (
    get_capabilities,
    get_model_input_limit,
    get_provider_default_limit,
)
from modules.config.models.invocation import invocation_output_tokens, invocation_reasoning
from modules.config.providers import get_ollama_host, split_litellm_model_id
from modules.config.providers.ollama_config import get_ollama_timeout
from modules.config.system import EnvironmentReader
from modules.config.system.logger import get_logger
from modules.handlers.utils import print_status

logger = get_logger("Config.ModelFactory")

if TYPE_CHECKING:
    from strands.models import BedrockModel
    from strands.models.gemini import GeminiModel
    from strands.models.litellm import LiteLLMModel

    from modules.config.models.ollama import OllamaModel

PROMPT_TOKEN_FALLBACK_LIMIT = 0
with contextlib.suppress(ValueError):
    PROMPT_TOKEN_FALLBACK_LIMIT = int(os.getenv("CYBER_CONTEXT_LIMIT", "0"))


def _get_config_manager():
    """Lazy import to avoid circular dependency."""
    from modules.config.manager import get_config_manager
    return get_config_manager()


# === Helper Functions ===


def _get_prompt_limit_from_model(model_id: str | None) -> int | None:
    """Get INPUT token limit (context window) from LiteLLM registry.

    Tries multiple forms of the model ID to find the limit in LiteLLM's database.

    Args:
        model_id: Model identifier

    Returns:
        INPUT token limit or None if not found
    """
    if not model_id:
        return None
    try:
        import litellm

        _prefix, remainder, _remainder_variant = split_litellm_model_id(model_id)
        candidates: list[str] = []
        # Common forms to try with LiteLLM's registry
        if remainder:
            candidates.append(remainder)  # e.g. openrouter/polaris-alpha
            # Also try last segment, e.g. polaris-alpha
            if "/" in remainder:
                candidates.append(remainder.split("/", 1)[-1])
        # Always include the full id as a last resort (e.g. openrouter/openrouter/polaris-alpha)
        candidates.append(model_id)

        for cand in candidates:
            limit: int | None = None
            try:
                # Try get_context_window first (most accurate if available)
                get_cw = getattr(litellm, "get_context_window", None)
                if callable(get_cw):
                    cw = get_cw(cand)
                    if isinstance(cw, (int, float)) and int(cw) > 0:
                        limit = int(cw)
                # Check model_cost registry for max_input_tokens (INPUT limit, not output)
                # This must come BEFORE get_max_tokens because get_max_tokens returns OUTPUT limits
                if not limit:
                    model_cost = getattr(litellm, "model_cost", None)
                    if isinstance(model_cost, dict) and cand in model_cost:
                        info = model_cost.get(cand) or {}
                        # Prioritize max_input_tokens (correct input limit)
                        input_limit = info.get("max_input_tokens")
                        if (
                            isinstance(input_limit, (int, float))
                            and int(input_limit) > 0
                        ):
                            limit = int(input_limit)
                            logger.debug(
                                "Using max_input_tokens=%d for '%s' (not max_tokens which is output limit)",
                                limit,
                                cand,
                            )
                        # Context capacity is separate from the maximum completion length.
                        elif not limit:
                            for key in ("context_window",):
                                v = info.get(key)
                                if isinstance(v, (int, float)) and int(v) > 0:
                                    limit = int(v)
                                    break
                if isinstance(limit, int) and limit > 0:
                    logger.info(
                        "Resolved prompt limit %d via LiteLLM for model '%s' (candidate '%s')",
                        limit,
                        model_id,
                        cand,
                    )
                    return limit
            except Exception:
                # Try next candidate
                continue
    except Exception:
        logger.debug(
            "Unable to resolve prompt token limit for %s", model_id, exc_info=True
        )
    return None


# TODO: include input tokens in LLMConfig
@lru_cache
def _resolve_prompt_token_limit(
    provider: str, model_id: str | None
) -> int | None:
    """
    Resolve INPUT token limit (context window capacity) for the model.

    Priority order:
    1. CYBER_PROMPT_LIMIT_FORCE - Explicit override
    2. Static model registry - Known models with verified limits
    3. LiteLLM max_input_tokens - Auto-detection from registry
    4. CYBER_CONTEXT_LIMIT - Explicit context limit (fallback)
    5. Provider defaults - Conservative last resort

    Args:
        provider: Provider name ("bedrock", "ollama", "litellm", "gemini")
        model_id: Model identifier

    Returns:
        INPUT limit (for conversation history), NOT output limit (for generation)
    """
    # Priority 1: Explicit override
    try:
        forced = os.getenv("CYBER_PROMPT_LIMIT_FORCE")
        if forced is not None:
            fv = int(forced)
            if fv > 0:
                logger.info(
                    "Using CYBER_PROMPT_LIMIT_FORCE=%d for model %s", fv, model_id
                )
                return fv
    except Exception:
        pass

    prompt_token_clamp = PROMPT_TOKEN_FALLBACK_LIMIT if PROMPT_TOKEN_FALLBACK_LIMIT > 0 else sys.maxsize

    # Priority 2: Ollama metadata
    if provider == "ollama" and model_id:
        env_reader = EnvironmentReader()

        num_ctx = env_reader.get_int("OLLAMA_CONTEXT_LENGTH", 0)
        if num_ctx >= 2048:
            return min(num_ctx, prompt_token_clamp)

        ollama_client = ollama.Client(
            host=get_ollama_host(env_reader),
            timeout=get_ollama_timeout(env_reader),
            trust_env=False,
        )

        try:
            # check if num_ctx is defined in the model
            show_response = ollama_client.show(model=model_id)
            if show_response.parameters:
                ollama_parameters = {}
                for line in show_response.parameters.splitlines(keepends=False):
                    k, v = line.split(sep=None, maxsplit=1)
                    ollama_parameters[k] = v
                if "num_ctx" in ollama_parameters:
                    return min(int(ollama_parameters["num_ctx"]), prompt_token_clamp)

            # ensure model is loaded, then inspect running process info
            ollama_client.generate(
                model=model_id,
                prompt=" ",
                options={"num_predict": 1},
            )
            for m in ollama_client.ps().models:
                if m.model == model_id:
                    return min(m.context_length, prompt_token_clamp)

        except Exception:
            logger.warning(
                f"OllamaError: Error getting model info for {model_id}."
            )

    # Priority 3: Static model registry (known models with verified limits)
    limit = get_model_input_limit(model_id) if model_id else None
    if limit:
        logger.info(
            "Using static registry input limit=%d for model %s", limit, model_id
        )
        return min(limit, prompt_token_clamp)

    # Priority 4: LiteLLM automatic detection (check max_input_tokens)
    if provider == "litellm" and model_id:
        limit = _get_prompt_limit_from_model(model_id)
        if limit:
            logger.info(
                "Using LiteLLM detected input limit=%d for model %s", limit, model_id
            )
            return min(limit, prompt_token_clamp)

    # Priority 5: CYBER_CONTEXT_LIMIT (explicit context limit config)
    if PROMPT_TOKEN_FALLBACK_LIMIT > 0:
        logger.info(
            "Using CYBER_CONTEXT_LIMIT=%d as fallback for model %s",
            PROMPT_TOKEN_FALLBACK_LIMIT,
            model_id,
        )
        return PROMPT_TOKEN_FALLBACK_LIMIT

    # Priority 6: Provider-specific conservative defaults
    provider_default = get_provider_default_limit(provider)
    if provider_default:
        logger.warning(
            "Using conservative provider default limit=%d for %s (model %s). "
            "Consider setting CYBER_CONTEXT_LIMIT for accurate limit.",
            provider_default,
            provider,
            model_id,
        )
        return min(provider_default, prompt_token_clamp)

    # No limit could be determined - warn and return None
    logger.warning(
        "Could not resolve input token limit for provider=%s model=%s. "
        "Set CYBER_CONTEXT_LIMIT or CYBER_PROMPT_LIMIT_FORCE to specify limit.",
        provider,
        model_id,
    )
    return None


def require_prompt_token_limit(provider: str, model_id: str | None) -> int:
    """Return the resolved context window or fail before constructing an unbounded agent."""

    limit = _resolve_prompt_token_limit(provider, model_id)
    if not isinstance(limit, int) or limit <= 0:
        raise ValueError(
            f"Unable to determine context window for provider={provider} model={model_id}. "
            "Configure CYBER_CONTEXT_LIMIT or CYBER_PROMPT_LIMIT_FORCE."
        )
    return limit


def apply_model_context_window(model: Model, provider: str, model_id: str) -> int:
    """Apply the already resolved context window to the provider model and Strands."""

    limit = require_prompt_token_limit(provider, model_id)
    update: dict[str, Any] = {"context_window_limit": limit}
    if provider == "ollama":
        config = model.get_config()
        options = dict(config.get("options") or {}) if isinstance(config, dict) else {}
        options["num_ctx"] = limit
        update["options"] = options
    model.update_config(**update)
    logger.info(
        "Applied resolved context window=%d to provider=%s model=%s",
        limit,
        provider,
        model_id,
    )
    return limit


def _parse_context_window_fallbacks() -> list[dict[str, list[str]]] | None:
    """Parse context window fallbacks from environment or configuration.

    Returns:
        List of fallback mappings or None if not configured
    """

    def _parse_spec(spec: str) -> list[dict[str, list[str]]] | None:
        fallbacks: list[dict[str, list[str]]] = []
        for clause in spec.split(";"):
            clause = clause.strip()
            if not clause or ":" not in clause:
                continue
            model, targets = clause.split(":", 1)
            target_list = [
                target.strip() for target in targets.split(",") if target.strip()
            ]
            model_name = model.strip()
            if not model_name or not target_list:
                continue
            fallbacks.append({model_name: target_list})
        return fallbacks or None

    env_spec = os.getenv("CYBER_CONTEXT_WINDOW_FALLBACKS", "").strip()
    if env_spec:
        parsed = _parse_spec(env_spec)
        if parsed:
            return parsed
    try:
        config_manager = _get_config_manager()
        config_fallbacks = (
            config_manager.get_context_window_fallbacks("litellm") or []
        )
        if config_fallbacks:
            copied: list[dict[str, list[str]]] = []
            for mapping in config_fallbacks:
                for model_name, targets in mapping.items():
                    copied.append({model_name: list(targets)})
            return copied or None
    except Exception:
        logger.debug("No configured context_window_fallbacks available", exc_info=True)
    return None


def _apply_context_window_fallbacks(client_args: dict[str, Any]) -> None:
    """Attach context window fallbacks to LiteLLM if configured.

    Args:
        client_args: Client arguments dictionary (modified in-place)
    """
    fallbacks = _parse_context_window_fallbacks()
    if not fallbacks:
        return
    client_args.setdefault("context_window_fallbacks", fallbacks)
    try:
        import litellm

        litellm.context_window_fallbacks = fallbacks
    except Exception:
        logger.debug(
            "Unable to apply context_window_fallbacks to LiteLLM", exc_info=True
        )


def _handle_model_creation_error(provider: str, error: Exception) -> None:
    """Provide helpful error messages based on provider type.

    Args:
        provider: Provider name ("bedrock", "ollama", "litellm")
        error: Exception that occurred
    """
    error_messages = {
        "ollama": [
            "Ensure Ollama is installed: https://ollama.ai",
            "Start Ollama: ollama serve",
            "Pull required models (see config.py file)",
            "Set OLLAMA_HOST=http://<IP>:11434, OLLAMA_CONTEXT_LENGTH=32768",
        ],
        "bedrock": [
            "Check AWS credentials and region settings",
            "Verify AWS_ACCESS_KEY_ID or AWS_BEARER_TOKEN_BEDROCK",
            "Ensure Bedrock access is enabled in your AWS account",
        ],
        "gemini": [
            "Verify GEMINI_API_KEY or GOOGLE_API_KEY",
        ],
        "litellm": [
            "Check environment variables for your model provider",
            "For Bedrock: AWS_ACCESS_KEY_ID (bearer tokens not supported)",
            "For OpenAI: OPENAI_API_KEY",
            "For Anthropic: ANTHROPIC_API_KEY",
            "For OpenRouter: OPENROUTER_API_KEY",
        ],
    }

    print_status(f"{provider.title()} model creation failed: {error}", "ERROR")
    if provider in error_messages:
        print_status("Troubleshooting steps:", "WARNING")
        for i, step in enumerate(error_messages[provider], 1):
            print_status(f"    {i}. {step}", "INFO")


# === Model Creation Functions ===

@dataclasses.dataclass(frozen=True)
class _CreateModelParameters:
    llm_temp: float | None
    llm_max: int
    profile_max_tokens: int
    role: LLMRoleType
    output_ceiling: int | None = None
    top_k: int | None = None
    top_p: float | None = None
    reasoning_level: Any = None


def _get_parameters_by_role(
    provider: str,
    model_id: str,
    role: LLMRoleType | str | None,
    config: dict[str, Any],
) -> _CreateModelParameters:
    from modules.config.models.agent_profiles import (
        ReasoningLevel,
        get_agent_settings_registry,
        normalize_agent_type,
    )

    registry = get_agent_settings_registry()
    canonical_role = normalize_agent_type(role)
    agent_settings = registry.get_settings(canonical_role, provider, model_id)

    llm_temp = agent_settings.temperature
    llm_max = invocation_output_tokens(canonical_role) or agent_settings.max_tokens
    top_k = agent_settings.top_k
    top_p = agent_settings.top_p
    reasoning_level = invocation_reasoning(canonical_role) or agent_settings.reasoning_level
    out_role = canonical_role

    # Role profiles are the normal output-token policy.  Generic provider
    # defaults must not silently lower every profile (for example Ollama's old
    # 6144 default lowered all 8192-token executor profiles).  Only an explicit
    # configuration override is a global ceiling.
    configured_ceiling = config.get("max_tokens_ceiling")
    if isinstance(configured_ceiling, int) and configured_ceiling > 0:
        llm_max = min(llm_max, configured_ceiling)

    return _CreateModelParameters(
        llm_temp=llm_temp,
        llm_max=llm_max,
        profile_max_tokens=agent_settings.max_tokens,
        role=out_role,
        output_ceiling=configured_ceiling if isinstance(configured_ceiling, int) and configured_ceiling > 0 else None,
        top_k=top_k,
        top_p=top_p,
        reasoning_level=ReasoningLevel.from_value(reasoning_level),
    )


def create_bedrock_model(
    model_id: str,
    region_name: str,
    provider: str = "bedrock",
    role: LLMRoleType | str | None = None,
    **kwargs,
) -> BedrockModel:
    """Create AWS Bedrock model instance using centralized configuration.

    Args:
        model_id: Bedrock model identifier
        region_name: AWS region
        provider: Provider name (default: "bedrock")
        role: the LLM role (default: None, detect)
        **kwargs: Additional arguments (e.g., effort, additional_request_fields)

    Returns:
        Configured BedrockModel instance

    Raises:
        Exception: If model creation fails
    """
    from botocore.config import Config as BotocoreConfig
    from strands.models import BedrockModel

    # Get centralized configuration
    config_manager = _get_config_manager()

    # Configure boto3 client with robust retry and timeout settings
    # This prevents ReadTimeoutError during long-running operations
    boto_config = BotocoreConfig(
        region_name=region_name,
        retries={"max_attempts": 10, "mode": "adaptive"},
        read_timeout=1200,  # 20 minutes
        connect_timeout=1200,  # 20 minutes
        max_pool_connections=100,
        proxies={},
    )

    # Handle beta features (effort, etc.) passed via kwargs
    additional_fields = kwargs.get("additional_request_fields", {})
    effort = kwargs.get("effort")

    if effort:
        additional_fields.setdefault("anthropic_beta", [])
        if "effort-2025-11-24" not in additional_fields["anthropic_beta"]:
            additional_fields["anthropic_beta"].append("effort-2025-11-24")
        additional_fields.setdefault("output_config", {})
        additional_fields["output_config"]["effort"] = effort

    capabilities = get_capabilities(provider, model_id)
    sdk_config = config_manager.get_sdk_config(provider)

    # Thinking-capable models need their provider request shape, but the role profile
    # remains the source of its temperature, output limit, and reasoning level.
    if config_manager.is_thinking_model(provider, model_id):
        # Use thinking model configuration
        config = config_manager.get_thinking_model_config(model_id, region_name)

        # Merge with config's additional_request_fields if present
        if "additional_request_fields" in config:
            for k, v in config["additional_request_fields"].items():
                if k == "anthropic_beta" and "anthropic_beta" in additional_fields:
                    additional_fields[k] = list(set(additional_fields[k] + v))
                elif k not in additional_fields:
                    additional_fields[k] = v

        create_parameters = _get_parameters_by_role(provider, model_id, role, config)
        from modules.config.models.agent_profiles import (
            ReasoningLevel,
            translate_reasoning_to_provider,
        )

        translated = translate_reasoning_to_provider(
            provider,
            model_id,
            create_parameters.reasoning_level,
            create_parameters.llm_max,
        )
        if create_parameters.reasoning_level == ReasoningLevel.NONE:
            additional_fields.pop("thinking", None)
        elif "budget_tokens" in translated:
            additional_fields["thinking"] = {
                "type": "enabled",
                "budget_tokens": translated["budget_tokens"],
            }
        logger.info(
            "Model build: thinking, role=%s provider=%s model=%s max_tokens=%s effort=%s",
            create_parameters.role.value,
            provider,
            config.get("model_id"),
            create_parameters.llm_max,
            effort or "none",
        )

        bedrock_model_config: dict[str, Any] = {
            "model_id": config["model_id"],
            "region_name": config["region_name"],
            "temperature": (
                create_parameters.llm_temp
                if capabilities.supports_temperature and create_parameters.llm_temp is not None
                else None
            ),
            "max_tokens": create_parameters.llm_max,
            "additional_request_fields": additional_fields if additional_fields else None,
            "boto_client_config": boto_config,
            "streaming": sdk_config.enable_streaming,
        }
        if create_parameters.top_p is not None:
            bedrock_model_config["top_p"] = create_parameters.top_p

        model = BedrockModel(**bedrock_model_config)
        model._output_tokens = create_parameters.llm_max
        model._cyber_output_ceiling = create_parameters.output_ceiling
        model._cyber_llm_role = create_parameters.role.value
        model._cyber_provider = provider

        return model

    # Standard model configuration
    config = config_manager.get_standard_model_config(model_id, region_name, provider)

    # Merge with config's additional_request_fields if present
    if "additional_request_fields" in config:
        for k, v in config["additional_request_fields"].items():
            if k == "anthropic_beta" and "anthropic_beta" in additional_fields:
                additional_fields[k] = list(set(additional_fields[k] + v))
            elif k not in additional_fields:
                additional_fields[k] = v

    create_parameters = _get_parameters_by_role(provider, model_id, role, config)
    llm_temp = create_parameters.llm_temp
    llm_max = create_parameters.llm_max
    top_p = create_parameters.top_p
    reasoning_level = create_parameters.reasoning_level
    role = create_parameters.role

    from modules.config.models.agent_profiles import (
        ReasoningLevel,
        translate_reasoning_to_provider,
    )
    translated = translate_reasoning_to_provider(provider, model_id, reasoning_level, llm_max)
    effort = kwargs.get("effort") or translated.get("effort")

    if effort and reasoning_level != ReasoningLevel.NONE:
        additional_fields.setdefault("anthropic_beta", [])
        if "effort-2025-11-24" not in additional_fields["anthropic_beta"]:
            additional_fields["anthropic_beta"].append("effort-2025-11-24")
        additional_fields.setdefault("output_config", {})
        additional_fields["output_config"]["effort"] = effort

    logger.info(
        "Model build: role=%s provider=%s model=%s max_tokens=%s effort=%s",
        role,
        provider,
        config.get("model_id"),
        llm_max,
        effort or "none",
    )

    bedrock_model_config = {
        "model_id": config["model_id"],
        "region_name": config["region_name"],
        "temperature": llm_temp if (capabilities.supports_temperature and llm_temp is not None) else None,
        "max_tokens": llm_max,
        "additional_request_fields": additional_fields if additional_fields else None,
        "boto_client_config": boto_config,
        "streaming": sdk_config.enable_streaming,
    }
    if top_p is not None:
        bedrock_model_config["top_p"] = top_p

    model = BedrockModel(**bedrock_model_config)
    model._output_tokens = llm_max
    model._cyber_output_ceiling = create_parameters.output_ceiling
    model._cyber_llm_role = role.value
    model._cyber_provider = provider

    return model


def create_ollama_model(
    model_id: str,
    provider: str = "ollama",
    role: LLMRoleType | str | None = None,
) -> OllamaModel:
    """Create Ollama model instance using centralized configuration.

    Args:
        model_id: Ollama model identifier
        provider: Provider name (default: "ollama")
        role: the LLM role (default: None, detect)

    Returns:
        Configured OllamaModel instance

    Raises:
        Exception: If model creation fails
    """
    from modules.agents.patches import patch_ollama_model_json_toolcalls
    from modules.config.models import get_capabilities
    from modules.config.models.ollama import OllamaModel

    # patch_ollama_model_token_usage()

    # The AgentRepairHook will detect and patch. For models we know need the patch, do it before model use.
    if "qwen2.5" in model_id or "llama3" in model_id:
        patch_ollama_model_json_toolcalls()

    # Get centralized configuration
    config_manager = _get_config_manager()
    config = config_manager.get_local_model_config(model_id, provider)
    capabilities = get_capabilities(provider, model_id)
    sdk_config = config_manager.get_sdk_config(provider)

    create_parameters = _get_parameters_by_role(provider, model_id, role, config)
    llm_temp = create_parameters.llm_temp
    llm_max = create_parameters.llm_max
    top_k = create_parameters.top_k
    top_p = create_parameters.top_p
    reasoning_level = create_parameters.reasoning_level
    role = create_parameters.role

    logger.info(
        "Model build: role=%s provider=ollama model=%s profile_max_tokens=%s explicit_ceiling=%s max_tokens=%s",
        role,
        config.get("model_id"),
        create_parameters.profile_max_tokens,
        config.get("max_tokens_ceiling"),
        llm_max,
    )

    options = dict(config.get("options", {}))
    if top_k is not None and "top_k" not in options:
        options["top_k"] = top_k
    if top_p is not None and "top_p" not in options:
        options["top_p"] = top_p

    additional_args = {}
    from modules.config.models.agent_profiles import (
        ReasoningLevel,
        get_agent_settings_registry,
    )
    if reasoning_level == ReasoningLevel.NONE:
        additional_args["think"] = False
    else:
        if capabilities.pass_reasoning_effort:
            additional_args["think"] = reasoning_level.value
        elif capabilities.supports_reasoning:
            additional_args["think"] = reasoning_level.to_bool()

    learned_fallbacks = get_agent_settings_registry().get_learned_fallbacks("ollama", config["model_id"])
    if "think" in learned_fallbacks and "think" in additional_args:
        additional_args["think"] = learned_fallbacks["think"]

    model = OllamaModel(
        host=config["host"],
        model_id=config["model_id"],
        temperature=llm_temp if (capabilities.supports_temperature and llm_temp is not None) else None,
        max_tokens=llm_max,
        ollama_client_args={
            "timeout": config["timeout"],
            "trust_env": False,
        },
        keep_alive=config.get("keep_alive"),
        additional_args=additional_args,
        options=options,
        stream=sdk_config.enable_streaming,
    )
    model._output_tokens = llm_max
    model._cyber_output_ceiling = create_parameters.output_ceiling
    model._cyber_llm_role = role.value
    model._cyber_provider = provider
    return model


def create_litellm_model(
    model_id: str,
    region_name: str,
    provider: str = "litellm",
    role: LLMRoleType | str | None = None,
) -> LiteLLMModel:
    """Create LiteLLM model instance for universal provider access.

    Args:
        model_id: LiteLLM model identifier (e.g., "bedrock/...", "openai/...")
        region_name: AWS region (for Bedrock/SageMaker models)
        provider: Provider name (default: "litellm")
        role: the LLM role (default: None, detect)

    Returns:
        Configured LiteLLMModel instance

    Raises:
        Exception: If model creation fails
    """
    from strands.models.litellm import LiteLLMModel

    config_manager = _get_config_manager()
    config = config_manager.get_standard_model_config(model_id, region_name, provider)
    capabilities = get_capabilities(provider, model_id)
    sdk_config = config_manager.get_sdk_config(provider)

    # Prepare client args based on model prefix
    client_args: dict[str, Any] = {}
    from modules.config.connections import connection_args

    client_args.update(connection_args(config_manager.env, "LLM"))

    # Configure AWS Bedrock models via LiteLLM
    if model_id.startswith(("bedrock/", "sagemaker/")):
        client_args["aws_region_name"] = region_name
        aws_profile = config_manager.getenv("AWS_PROFILE") or config_manager.getenv(
            "AWS_DEFAULT_PROFILE"
        )
        if aws_profile:
            client_args["aws_profile_name"] = aws_profile
        role_arn = config_manager.getenv("AWS_ROLE_ARN")
        if role_arn:
            client_args["aws_role_name"] = role_arn
        session_name = config_manager.getenv("AWS_ROLE_SESSION_NAME")
        if session_name:
            client_args["aws_session_name"] = session_name
        sts_endpoint = config_manager.getenv("AWS_STS_ENDPOINT")
        if sts_endpoint:
            client_args["aws_sts_endpoint"] = sts_endpoint
        external_id = config_manager.getenv("AWS_EXTERNAL_ID")
        if external_id:
            client_args["aws_external_id"] = external_id

    if model_id.startswith("sagemaker/"):
        sagemaker_base_url = config_manager.getenv("SAGEMAKER_BASE_URL")
        if sagemaker_base_url:
            client_args["sagemaker_base_url"] = sagemaker_base_url

    create_parameters = _get_parameters_by_role(provider, model_id, role, config)
    llm_temp = create_parameters.llm_temp
    llm_max = create_parameters.llm_max
    top_k = create_parameters.top_k
    top_p = create_parameters.top_p
    reasoning_level = create_parameters.reasoning_level
    role = create_parameters.role

    # LiteLLM best-effort output clamp (no new envs, best-effort only)
    model_cap = None
    try:
        import litellm  # type: ignore

        base = config.get("model_id") or model_id
        if isinstance(base, str) and "/" in base:
            base = base.split("/", 1)[1]
        model_cap = litellm.get_max_tokens(base)  # may return None for unknown models
        if (
                isinstance(model_cap, (int, float))
                and 0 < int(model_cap) < llm_max
        ):
            logger.info(
                "LiteLLM cap: reducing max_tokens from %s to %s for model=%s",
                llm_max,
                int(model_cap),
                config.get("model_id"),
            )
            llm_max = int(model_cap)
    except Exception:
        pass

    # Observability: one-liner
    with contextlib.suppress(Exception):
        logger.info(
            "Model build: role=%s provider=litellm model=%s max_tokens=%s",
            role,
            config.get("model_id"),
            llm_max,
        )

    params: dict[str, Any] = {
        "max_tokens": llm_max,
    }
    if capabilities.supports_temperature and llm_temp is not None:
        params["temperature"] = llm_temp

    if top_p is not None:
        params["top_p"] = top_p
    elif "top_p" in config:
        params["top_p"] = config["top_p"]

    if top_k is not None:
        params["top_k"] = top_k

    # Add request timeout and retries for robustness (env-overridable)
    timeout_secs = config_manager.getenv_int("LITELLM_TIMEOUT", 600)
    num_retries = config_manager.getenv_int("LITELLM_NUM_RETRIES", 3)
    if timeout_secs > 0:
        client_args["timeout"] = timeout_secs
    if num_retries >= 0:
        client_args["num_retries"] = num_retries
        client_args["max_retries"] = num_retries

    # Reasoning parameters for reasoning-capable models
    # https://docs.litellm.ai/docs/reasoning_content
    try:
        from modules.config.models.agent_profiles import ReasoningLevel
        if reasoning_level != ReasoningLevel.NONE:
            reasoning_effort = config_manager.getenv("REASONING_EFFORT") or reasoning_level.value
            if reasoning_effort and capabilities.pass_reasoning_effort:
                client_args["reasoning_effort"] = reasoning_effort
            supported_params = litellm.get_supported_openai_params(model=model_id) or []
            if capabilities.supports_reasoning and "thinking" in supported_params:
                client_args["thinking"] = {"type": "enabled", "budget_tokens": floor(llm_max * 0.80)}
    except Exception:
        # If capability resolution fails, do not attach the param
        pass

    logger.info(
        "Reasoning request: role=%s provider=litellm requested=%s effort=%s thinking=%s "
        "control_status=%s generation_allowance=%s",
        role, reasoning_level.value, (client_args.get("reasoning_effort")
                                     if client_args.get("reasoning_effort") in {"none", "minimal", "low", "medium",
                                                                               "high", "xhigh", "max"}
                                     else "omitted_or_unrecognized"),
        "enabled" if "thinking" in client_args else "omitted",
        "sent" if "reasoning_effort" in client_args or "thinking" in client_args else "not_sent",
        llm_max,
    )

    # Reasoning text verbosity for Azure Responses API models (default: medium)
    reasoning_verbosity = config_manager.getenv("REASONING_VERBOSITY", "medium")
    if reasoning_verbosity and "azure/responses/" in config["model_id"]:
        params["text"] = {
            "format": {"type": "text"},
            "verbosity": reasoning_verbosity,
        }
        logger.info(
            "Set reasoning text verbosity=%s for model %s",
            reasoning_verbosity,
            config["model_id"],
        )

    max_completion_tokens = config_manager.getenv_int("MAX_COMPLETION_TOKENS", 0)
    if max_completion_tokens > 0:
        params["max_completion_tokens"] = max_completion_tokens

    _apply_context_window_fallbacks(client_args)

    model = LiteLLMModel(
        client_args=client_args,
        model_id=config["model_id"],
        params=params,
        stream=sdk_config.enable_streaming,
    )
    model._output_tokens = llm_max
    output_caps = [create_parameters.output_ceiling, model_cap, max_completion_tokens]
    output_caps = [int(value) for value in output_caps if isinstance(value, (int, float)) and value > 0]
    model._cyber_output_ceiling = min(output_caps) if output_caps else None
    model._cyber_llm_role = role.value
    model._cyber_provider = provider
    return model


def create_gemini_model(
    model_id: str,
    region_name: str,
    provider: str = "gemini",
    role: LLMRoleType | str | None = None,
) -> GeminiModel:
    """Create the native Gemini model instance using Google's genai SDK.

    This avoids LiteLLM's transformation layer and uses Google's native SDK directly,
    which better handles tool calling and turn ordering for agentic workflows.

    Args:
        model_id: Gemini model identifier (e.g., "gemini/gemini-3-pro-preview")
        region_name: Unused for Gemini (kept for interface compatibility)
        provider: Provider name (should be "gemini")
        role: the LLM role (default: None, detect)

    Returns:
        Configured GeminiModel instance

    Raises:
        Exception: If model creation fails or GEMINI_API_KEY not set
    """
    from strands.models.gemini import GeminiModel

    config_manager = _get_config_manager()
    config = config_manager.get_standard_model_config(model_id, region_name, provider)
    capabilities = get_capabilities(provider, model_id)

    # Strip gemini/ prefix if present
    clean_model_id = model_id.replace("gemini/", "")

    # Get API key from environment
    api_key = config_manager.getenv("GEMINI_API_KEY") or config_manager.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise ValueError(
            "GEMINI_API_KEY environment variable must be set for native Gemini provider. "
            "Get your API key from https://ai.google.dev/"
        )

    # Prepare client args
    client_args: dict[str, Any] = {
        "api_key": api_key,
    }

    # Build params dict
    create_parameters = _get_parameters_by_role(provider, model_id, role, config)
    llm_temp = create_parameters.llm_temp
    llm_max = create_parameters.llm_max
    top_k = create_parameters.top_k
    top_p = create_parameters.top_p
    reasoning_level = create_parameters.reasoning_level

    params: dict[str, Any] = {}
    if capabilities.supports_temperature and llm_temp is not None:
        params["temperature"] = llm_temp
    if top_p is not None:
        params["top_p"] = top_p
    if top_k is not None:
        params["top_k"] = top_k
    params["max_output_tokens"] = llm_max

    from modules.config.models.agent_profiles import translate_reasoning_to_provider
    gemini_thinking = translate_reasoning_to_provider("gemini", clean_model_id, reasoning_level, llm_max)
    if "thinking_budget" in gemini_thinking:
        params["thinking_config"] = {"thinking_budget": gemini_thinking["thinking_budget"]}

    logger.info(
        "Creating native GeminiModel: model=%s, temperature=%s, max_tokens=%s",
        clean_model_id,
        llm_temp,
        llm_max,
    )

    client_args["http_options"] = HttpOptions(
        client_args={"trust_env": False},
        async_client_args={"trust_env": False},
        retry_options=HttpRetryOptions(
            attempts=10,
            exp_base=4.0,
        ),
    )

    model = GeminiModel(
        client_args=client_args,
        model_id=clean_model_id,
        params=params,
    )
    model._output_tokens = llm_max
    model._cyber_output_ceiling = create_parameters.output_ceiling
    model._cyber_llm_role = create_parameters.role.value
    model._cyber_provider = provider
    return model


def create_strands_model(
        provider: str | None = None,
        model_id: str | None = None,
        role: LLMRoleType | str | None = None,
) -> Model:
    """ Create model based on provider type """
    agent_logger = logging.getLogger("CyberAutoAgent")

    config_manager = _get_config_manager()
    if not provider:
        provider = config_manager.get_provider()
    if not model_id:
        model_id = config_manager.get_llm_config(provider).model_id

    try:
        if provider == "ollama":
            agent_logger.debug("Configuring OllamaModel")
            model = create_ollama_model(model_id, provider, role)
            print_status(f"Ollama model initialized: {model_id}", "SUCCESS")
        elif provider == "bedrock":
            agent_logger.debug("Configuring BedrockModel")
            # Check for effort configuration (Opus 4.5 feature)
            effort = os.getenv("BEDROCK_EFFORT")
            model = create_bedrock_model(
                model_id, config_manager.get_default_region(), provider, role, effort=effort
            )
            print_status(f"Bedrock model initialized: {model_id}", "SUCCESS")
        elif provider == "litellm":
            agent_logger.debug("Configuring LiteLLMModel")
            model = create_litellm_model(
                model_id, config_manager.get_default_region(), provider, role
            )
            print_status(f"LiteLLM model initialized: {model_id}", "SUCCESS")
        elif provider == "gemini":
            agent_logger.debug("Configuring native GeminiModel")
            model = create_gemini_model(
                model_id, config_manager.get_default_region(), provider, role
            )
            print_status(f"Native Gemini model initialized: {model_id}", "SUCCESS")
        else:
            raise ValueError(f"Unsupported provider: {provider}")

        apply_model_context_window(model, provider, model_id)
        from modules.config.models.capabilities import get_model_output_limit
        from modules.config.models.generation_budget import attach_generation_budget

        ceilings = [get_model_output_limit(model_id, include_environment=False),
                    getattr(model, "_cyber_output_ceiling", None)]
        for name in ("MAX_TOKENS", "MAX_COMPLETION_TOKENS"):
            with contextlib.suppress(ValueError):
                ceilings.append(int(os.getenv(name, "0")))
        positive_ceilings = [value for value in ceilings if isinstance(value, int) and value > 0]
        model = attach_generation_budget(model, provider, model_id, min(positive_ceilings) if positive_ceilings else None)
        from modules.config.models.capabilities import wrap_model_with_fallback
        model = wrap_model_with_fallback(model, provider, model_id)
        return model

    except Exception as e:
        _handle_model_creation_error(provider, e)
        # Re-raise to satisfy tests expecting exception propagation after logging
        raise


def get_model_id_from_agent(agent) -> str:
    model_id = ""
    model = getattr(agent, "model", None)
    if model is not None:
        model_id = get_model_id_from_model(model)
    return model_id


def get_model_id_from_model(model) -> str:
    model_id = ""
    for attr_name in ["model_id", "model"]:
        if hasattr(model, "config"):
            config = getattr(model, "config", None)
            if isinstance(config, dict):
                model_id = config.get(attr_name, "")
            elif config is not None:
                # config might be an object with attributes
                model_id = getattr(config, attr_name, "")
        if not model_id and hasattr(model, attr_name):
            model_id = getattr(model, attr_name, "")
        if model_id:
            break
    if not model_id:
        logger.warning(f"Could not get model from {model.__class__.__name__}")
    return model_id


def get_provider_from_agent(agent) -> str:
    provider = ""
    model = getattr(agent, "model", None)
    if model is not None:
        provider = get_provider_from_model(model)
    return provider


def get_provider_from_model(model) -> str | None:
    clazz = model.__class__.__name__.lower()
    if "ollama" in clazz:
        return "ollama"
    elif "litellm" in clazz:
        return "litellm"
    elif "bedrock" in clazz:
        return "bedrock"
    elif "gemini" in clazz:
        return "gemini"
    return None


def get_model_timeout(model: Model | None = None, default_timeout: int | None = None) -> int | None:
    from modules.config.models.ollama import OllamaModel

    if model is None:
        return default_timeout

    model_timeout = default_timeout
    if isinstance(model, OllamaModel):
        ollama_model = model
        if "timeout" in ollama_model.client_args:
            model_timeout = float(ollama_model.client_args["timeout"])

    return model_timeout if model_timeout else default_timeout


def configure_model_rate_limits(provider: str | None = None):
    config_manager = _get_config_manager()
    if not provider:
        provider = config_manager.get_provider()

    rate_limit_config = config_manager.get_rate_limit_config(provider)
    if rate_limit_config is None:
        return

    # inline imports for unit testing

    # limiter must be per-provider
    from modules.rate_limit.rate_limit import (
        ThreadSafeRateLimiter,
        patch_langchain_chat_class_generate,
        patch_model_provider_class,
    )

    if provider == "ollama":
        from langchain_ollama import ChatOllama

        from modules.config.models.ollama import OllamaModel
        limiter = ThreadSafeRateLimiter(rate_limit_config)
        patch_model_provider_class(OllamaModel, limiter)
        patch_langchain_chat_class_generate(ChatOllama, limiter)
    elif provider == "bedrock":
        from langchain_aws import ChatBedrock
        from strands.models import BedrockModel
        limiter = ThreadSafeRateLimiter(rate_limit_config)
        patch_model_provider_class(BedrockModel, limiter)
        patch_langchain_chat_class_generate(ChatBedrock, limiter)
    elif provider == "litellm":
        from langchain_litellm import ChatLiteLLM
        from strands.models.litellm import LiteLLMModel
        limiter = ThreadSafeRateLimiter(rate_limit_config)
        patch_model_provider_class(LiteLLMModel, limiter)
        patch_langchain_chat_class_generate(ChatLiteLLM, limiter)
    elif provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI
        from strands.models.gemini import GeminiModel
        limiter = ThreadSafeRateLimiter(rate_limit_config)
        patch_model_provider_class(GeminiModel, limiter)
        patch_langchain_chat_class_generate(ChatGoogleGenerativeAI, limiter)
    else:
        raise ValueError(f"Unsupported provider: {provider}")

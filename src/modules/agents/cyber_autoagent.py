#!/usr/bin/env python3
"""Agent creation and management for Cyber-AutoAgent."""
import contextlib
import fnmatch
import importlib.util
import json
import logging
import os
import sys
import warnings
from dataclasses import dataclass, field
from datetime import datetime
from math import ceil
from pathlib import Path
from typing import Any

from strands import Agent
from strands.hooks import HookProvider
from strands.tools.executors import ConcurrentToolExecutor, SequentialToolExecutor
from strands.vended_tools import file_editor as strands_editor
from strands.vended_tools import sleep

from modules import __version__, prompts
from modules.agents.factory import (
    AgentFactoryConfig,
    create_agent_with_stateful_retry,
    init_agent_factory,
    model_uses_server_side_state,
)
from modules.agents.fail_fast_tool_executor import FailFastSequentialToolExecutor
from modules.agents.patches import ToolUseIdHook
from modules.config import (
    AgentConfig,
    configure_sdk_logging,
    get_config_manager,
)
from modules.config.models.capabilities import (
    allows_reasoning_content_replay,
    get_capabilities,
)
from modules.config.models.factory import (
    create_strands_model,
    require_prompt_token_limit,
)
from modules.config.system.environment import resolve_seclists_root
from modules.config.system.logger import get_logger
from modules.handlers.agent_repair_hook import AgentRepairHook
from modules.handlers.conversation_budget import (
    PRESERVE_FIRST_DEFAULT,
    PRESERVE_LAST_DEFAULT,
    LargeToolResultMapper,
    MappingConversationManager,
    PromptBudgetHook,
    _ensure_prompt_within_budget,
    register_conversation_manager,
)
from modules.handlers.credential_usage import CredentialUsageHook
from modules.handlers.preview_copy import PreviewCopyGuard
from modules.handlers.react import AgentEventHandler
from modules.handlers.terminal_tool import TerminalToolHook
from modules.handlers.tool_recovery import (
    EvaluatorArtifactReadLimitHook,
    TaskFailureRecoveryHook,
    ToolOutcomeRecordingHook,
)
from modules.handlers.tool_repeat_guard import (
    DEFAULT_TOOL_REPEAT_MAX_CYCLE_LENGTH,
    DEFAULT_TOOL_REPEAT_THRESHOLD,
    ToolRepeatGuardHook,
    normalize_tool_repeat_max_cycle_length,
    normalize_tool_repeat_threshold,
)
from modules.handlers.tool_router import ToolRouterHook
from modules.handlers.utils import (
    get_tool_name,
    print_status,
    sanitize_target_name,
    tool_append_description,
)
from modules.tools.advanced_payload_coordinator import advanced_payload_coordinator
from modules.tools.api_manifest_discovery import api_manifest_inventory, mapping_fetch_artifact
from modules.tools.artifact import create_artifact_reader, create_artifact_searcher, resolve_tool_result_max_chars
from modules.tools.artifact_references import ArtifactReferenceInputNormalizationHook
from modules.tools.auth_chain_analyzer import auth_chain_analyzer
from modules.tools.authentication import (
    authenticated_http_request,
    capture_browser_authenticated_context,
    establish_credential_authenticated_context,
    record_authentication_flow,
)
from modules.tools.browser import (
    browser_evaluate_js,
    browser_get_cookies,
    browser_get_page_html,
    browser_goto_url,
    browser_observe_page,
    browser_perform_action,
    browser_set_headers,
    browser_take_screenshot,
    initialize_browser,
)
from modules.tools.browser_inventory import inventory_from_browser_observations
from modules.tools.channels import (
    channel_close,
    channel_create_forward,
    channel_create_reverse,
    channel_poll,
    channel_send,
    channel_status,
)
from modules.tools.client_bundle_inventory import client_bundle_inventory
from modules.tools.credentials import (
    begin_email_mfa_retrieval,
    checkout_credential,
    complete_credential_rotation,
    exchange_oauth2_client_credentials,
    fail_credential_rotation,
    generate_mfa_code,
    generate_password,
    generate_registration_email,
    generate_registration_profile,
    mark_credential_status,
    plan_access_control_comparisons,
    plan_authenticated_coverage,
    prepare_api_key_authentication,
    prepare_login_form_authentication,
    query_credentials,
    request_mfa_code,
    retrieve_email_mfa_code,
    rotate_credential,
    set_task_auth_context,
    stage_credential_rotation,
    store_credential,
)
from modules.tools.editor import create_absolute_path_editor
from modules.tools.http_request import http_request
from modules.tools.idor_specialist import idor_specialist
from modules.tools.inventory_item import create_inventory_item_reader
from modules.tools.mapping_authentication import authenticated_mapping_tool
from modules.tools.mapping_material import invoke_authenticated_tool, prepare_mapping_authentication
from modules.tools.mcp import (
    discover_mcp_tools,
)
from modules.tools.memory import (
    create_tasks,
    get_memory_client,
    initialize_memory_system,
    memory_list,
    memory_retrieve,
    record_finding_validation,
    record_objective_validation,
    resolve_operation_targets,
    set_memory_event_emitter,
    store_finding,
    store_knowledge,
    store_objective_candidate,
    store_observation,
)
from modules.tools.oast import (
    oast_clear_http_responses,
    oast_endpoints,
    oast_health,
    oast_poll,
    oast_register_http_response,
)
from modules.tools.python_repl import python_repl
from modules.tools.recon_inventory_manifest import recon_output_to_inventory_manifest
from modules.tools.shell import shell
from modules.tools.specialized_recon_orchestrator import specialized_recon_orchestrator
from modules.tools.swarm import swarm
from modules.tools.tool_catalog import (
    get_shell_command_alternatives,
    remove_shell_command,
    tool_catalog_wrapper,
)
from modules.tools.web_search import web_search

warnings.filterwarnings("ignore", category=DeprecationWarning)

logger = get_logger("Agents.CyberAutoAgent")


_SECLISTS_CONSUMER_TOOLS = {"dirb", "feroxbuster", "ffuf", "gobuster", "hydra", "ncrack", "wfuzz", "wpscan"}
_FAIL_FAST_TOOL_ROLES = {"task_evaluator", "plan_critic", "task_prompt_critic"}

# Backward compatibility: expose get_system_prompt from modules.prompts for legacy imports/tests
get_system_prompt = prompts.get_system_prompt


@dataclass
class AgentRuntimeResources:
    """Shared operation resources reused by agents created within one work loop."""

    config: AgentConfig
    operation_id: str
    server_config: Any
    config_manager: Any
    callback_handler: AgentEventHandler
    tools_list: list[Any]
    tool_executor: ConcurrentToolExecutor
    system_prompt_payload: Any
    system_prompt: str
    hooks: list[HookProvider]
    conversation_manager: MappingConversationManager
    sdk_context_manager: str | None
    trace_attributes: dict[str, Any]
    prompt_token_limit: int
    core_tools_list: list[Any] = field(default_factory=list)
    optional_tools_list: list[Any] = field(default_factory=list)
    quarantined_shell_commands: set[str] = field(default_factory=set)
    structured_output_fallbacks: dict[str, str] = field(default_factory=dict)
    termination_policy: str = ""
    provider_capture_directory: Path | None = None
    technique_service: Any = None
    target_monitor: Any = None
    subagent_hooks: list[HookProvider] = field(default_factory=list)


def _tool_names(tools: list[Any]) -> set[str]:
    return {get_tool_name(tool) for tool in tools}


def _create_tool_repeat_guard(config_manager: Any, agent_logger: logging.Logger) -> ToolRepeatGuardHook | None:
    """Build the configured repeat guard, or return None when disabled."""

    repeat_threshold = normalize_tool_repeat_threshold(
        config_manager.getenv_int(
            "CYBER_TOOL_REPEAT_THRESHOLD",
            DEFAULT_TOOL_REPEAT_THRESHOLD,
        )
    )
    if repeat_threshold == 0:
        agent_logger.info("Repeated tool-call guard disabled")
        return None

    repeat_max_cycle_length = normalize_tool_repeat_max_cycle_length(
        config_manager.getenv_int(
            "CYBER_TOOL_REPEAT_MAX_CYCLE_LENGTH",
            DEFAULT_TOOL_REPEAT_MAX_CYCLE_LENGTH,
        )
    )
    agent_logger.info(
        "Repeated tool-call guard threshold: %d; maximum cycle length: %d",
        repeat_threshold,
        repeat_max_cycle_length,
    )
    return ToolRepeatGuardHook(repeat_threshold, repeat_max_cycle_length)


def build_role_tools(
    runtime: AgentRuntimeResources,
    *,
    selected_optional_tool_names: list[str] | None = None,
    include_create_tasks: bool = False,
) -> list[Any]:
    """Build a restricted tool list for a short-lived workflow agent."""

    selected_optional_tool_names = selected_optional_tool_names or []
    selected_optional_names = set(selected_optional_tool_names)
    tools = []
    core_tools = runtime.core_tools_list or runtime.tools_list
    for tool_item in core_tools:
        tool_name = get_tool_name(tool_item)
        if tool_name == "create_tasks" and not include_create_tasks:
            continue
        tools.append(tool_item)

    for tool_item in runtime.optional_tools_list:
        if get_tool_name(tool_item) in selected_optional_names:
            tools.append(tool_item)

    return tools


def create_agent_runtime_resources(
    target: str,
    objective: str,
    config: AgentConfig | None = None,
) -> AgentRuntimeResources:
    """Initialize shared operation resources used by one or more agents."""

    # Enable comprehensive SDK logging for debugging
    configure_sdk_logging(enable_debug=True)

    # Use provided config or create default
    if config is None:
        config = AgentConfig(target=target, objective=objective)
    else:
        config.target = target
        config.objective = objective

    agent_logger = logging.getLogger("CyberAutoAgent")
    agent_logger.debug(
        "Creating agent for target: %s, objective: %s, provider: %s",
        config.target,
        config.objective,
        config.provider,
    )

    # Get configuration from ConfigManager
    config_manager = get_config_manager()
    config_manager.validate_requirements(config.provider)

    # Prepare overrides if user specified a model
    overrides = {}
    if config.model_id:
        # Override both LLM and memory LLM with the user-specified model
        overrides["model_id"] = config.model_id

    server_config = config_manager.get_server_config(config.provider, **overrides)

    # Get centralized region configuration
    if config.region_name is None:
        config.region_name = config_manager.get_default_region()

    # Use provided model_id or default
    if config.model_id is None:
        config.model_id = server_config.llm.model_id

    # Resolve CTF mode once: explicit config wins, then CYBER_CTF (the CLI
    # uses a store_true flag, so there is no explicit-false override).
    from modules.modes.ctf.config import FlagConfig, resolve_ctf_mode

    _getenv = getattr(config_manager, "getenv", None)
    config.ctf_mode = bool(getattr(config, "ctf_mode", False)) or resolve_ctf_mode(
        None, getenv=_getenv if callable(_getenv) else None,
    )
    validated_flag = FlagConfig(
        ctf_mode=config.ctf_mode,
        flag_format=config.flag_format,
        flag_length=config.flag_length,
    )
    config.flag_format = validated_flag.flag_format
    config.flag_length = validated_flag.flag_length

    # Use provided operation_id or generate new one
    operation_id = f"OP_{datetime.now().strftime('%Y%m%d_%H%M%S')}" if not config.op_id else config.op_id

    # Keep environment and memory context aligned before any continuation reads occur.
    os.environ["CYBER_OPERATION_ID"] = operation_id

    # Configure memory system using centralized configuration
    operation_targets = resolve_operation_targets(config.target, config.objective)
    memory_config = config_manager.get_qdrant_memory_config(config.provider)
    memory_config["target_values"] = [target.value for target in operation_targets]
    memory_config["memory_mode"] = config.memory_mode
    has_existing_memories = False

    # Initialize memory system
    target_name = sanitize_target_name(config.target)

    # Ensure unified output directories (root + artifacts + tools) exist before any tools run
    paths: dict[str, str] = {}
    provider_capture_directory = None
    try:
        paths = config_manager.ensure_operation_output_dirs(
            config.provider, target_name, operation_id, module=config.module
        )
        print_status(
            f"Output directories ready: {paths.get('artifacts', '')}", "SUCCESS"
        )
    except Exception:
        # Non-fatal: proceed even if directory creation logs an error
        logger.debug("Failed to pre-create operation directories", exc_info=True)

    try:
        if paths:
            root_path = paths.get("root")
            artifacts_path = paths.get("artifacts")
            tools_path = paths.get("tools")
            if isinstance(root_path, str) and root_path:
                os.environ["CYBER_OPERATION_ROOT"] = root_path
                provider_capture_directory = Path(root_path) / "diagnostics" / "provider_responses"
            if isinstance(artifacts_path, str) and artifacts_path:
                os.environ["CYBER_ARTIFACTS_DIR"] = artifacts_path
            if isinstance(tools_path, str) and tools_path:
                os.environ["CYBER_TOOLS_DIR"] = tools_path
            if operation_id:
                os.environ["CYBER_OPERATION_ID"] = operation_id
            if target_name:
                os.environ["CYBER_TARGET_NAME"] = target_name

    except Exception:
        logger.debug("Unable to set overlay environment context", exc_info=True)

    # Create agent with telemetry for token tracking
    prompt_token_limit = require_prompt_token_limit(
        config.provider, config.model_id
    )
    logger.info("Prompt token limit (input tokens): %d", prompt_token_limit)

    # Allow configurable truncation and externalization of large tool outputs via env var
    max_result_chars = resolve_tool_result_max_chars(
        prompt_token_limit,
        os.getenv("CYBER_TOOL_MAX_RESULT_CHARS"),
    )

    computed_artifact_threshold = max_result_chars if max_result_chars < 4000 else max(ceil(max_result_chars / 3), 2000)
    try:
        artifact_threshold = int(
            os.getenv("CYBER_TOOL_RESULT_ARTIFACT_THRESHOLD", str(computed_artifact_threshold))
        )
    except Exception:
        artifact_threshold = computed_artifact_threshold

    if artifact_threshold > max_result_chars:
        logger.warning("Artifact threshold %d > max tool result chars %d, tool result with size in [%d, %d] will be lost",
                       artifact_threshold, max_result_chars, max_result_chars, artifact_threshold)
    else:
        logger.info("Artifact threshold %d, max tool result chars %d", artifact_threshold, max_result_chars)

    # we're setting these globals because at the moment, these variables are used by other code
    global TOOL_COMPRESS_THRESHOLD, TOOL_COMPRESS_TRUNCATE
    # never compress output less than artifact_threshold, or we'll lose information
    TOOL_COMPRESS_THRESHOLD = min(10000, max(ceil(artifact_threshold*1.1), ceil(max_result_chars*0.5)))
    TOOL_COMPRESS_TRUNCATE = min(8000, max(artifact_threshold, ceil(max_result_chars*0.4)))

    initialize_browser(
        provider=config.provider,
        model=os.getenv("CYBER_AGENT_BROWSER_MODEL") or config.model_id,
        artifacts_dir=os.getenv("CYBER_ARTIFACTS_DIR"),
    )
    initialize_memory_system(
        {**memory_config, "prompt_token_limit": prompt_token_limit},
        operation_id,
        target_name,
        has_existing_memories,
        logical_target=config.target,
    )
    print_status(f"Memory system initialized for operation: {operation_id}", "SUCCESS")

    memory_client = get_memory_client(silent=True)

    # Get memory overview for system prompt enhancement and UI display
    try:
        memory_overview = memory_client.get_memory_overview()
        has_existing_memories = bool(memory_overview.get("has_memories"))
    except Exception as e:
        memory_overview = None
        agent_logger.debug("Could not get memory overview for system prompt: %s", str(e))

    tool_count = 0

    # Load module-specific tools and prepare for injection
    loaded_module_tools = []

    try:
        module_loader = prompts.get_module_loader()
        module_tool_paths, module_tool_allowlist = module_loader.discover_module_tools(config.module)

        if module_tool_paths:
            # Dynamically load each tool module
            for tool_path in module_tool_paths:
                try:
                    # Load the module
                    module_name = f"operation_plugin_tool_{Path(tool_path).stem}"
                    spec = importlib.util.spec_from_file_location(
                        module_name, tool_path
                    )
                    if spec and spec.loader:
                        tool_module = importlib.util.module_from_spec(spec)
                        sys.modules[module_name] = tool_module
                        spec.loader.exec_module(tool_module)

                        # Find all @tool decorated functions
                        for attr_name in dir(tool_module):
                            attr = getattr(tool_module, attr_name)
                            if callable(attr) and hasattr(attr, "__wrapped__"):
                                # Check if this is a @tool decorated function
                                loaded_module_tools.append(attr)
                                agent_logger.debug("Found module tool: %s", attr_name)

                except Exception as e:
                    agent_logger.warning(
                        "Failed to load tool from %s: %s", tool_path, e
                    )

            tool_names = (
                [tool.__name__ for tool in loaded_module_tools]
                if loaded_module_tools
                else []
            )

            if tool_names:
                print_status(
                    f"Loaded {len(tool_names)} module-specific tools for '{config.module}': {', '.join(tool_names)}",
                    "SUCCESS",
                )
            else:
                # Fallback to just showing discovered tools
                tool_names = [Path(tool_path).stem for tool_path in module_tool_paths]
                print_status(
                    f"Discovered {len(module_tool_paths)} module-specific tools for '{config.module}' "
                    "(unavailable: import failed)",
                    "INFO",
                )
            # Log module and tool discovery explicitly for validation
            with contextlib.suppress(Exception):
                agent_logger.info(
                    "CYBERAUTOAGENT: module='%s', tools_discovered=%d, tools='%s'",
                    config.module,
                    len(tool_names),
                    ", ".join(tool_names),
                )

            # Create specific tool examples for system prompt
            tool_examples = []
            if loaded_module_tools:
                # Tools are pre-loaded
                for tool_name in tool_names:
                    tool_examples.append(
                        f"{tool_name}(...)"
                    )

            tool_count += len(tool_names)
        else:
            print_status(
                f"No module-specific tools found for '{config.module}'", "INFO"
            )
    except Exception as e:
        logger.warning("Error discovering module tools for '%s': %s", config.module, e)

    # Load MCP tools and prepare for injection
    mcp_tools = discover_mcp_tools(config)

    # Build additional environment context
    full_tools_context = ""
    available_tool_names = set(config.available_tools or [])
    seclists_root = (
        resolve_seclists_root() if available_tool_names.intersection(_SECLISTS_CONSUMER_TOOLS) else None
    )
    if config.bug_bounty_headers:
        marker_headers = "\n".join(
            f"- {name}: {value}" for name, value in sorted(config.bug_bounty_headers.items())
        )
        marker_context = f"""
## BUG BOUNTY TRAFFIC MARKERS

For all tools that make HTTP requests, include these bug bounty traffic HTTP headers:
{marker_headers}

"""
        full_tools_context = f"{full_tools_context}\n\n{marker_context}" if full_tools_context else marker_context

    if config.bug_bounty_headers:
        try:
            import asyncio

            asyncio.run(browser_set_headers(config.bug_bounty_headers))
            agent_logger.info(
                "Applied %d bug bounty marker header(s) to the browser context",
                len(config.bug_bounty_headers),
            )
        except Exception as e:
            agent_logger.warning("Unable to pre-apply bug bounty browser headers: %s", e)

    http_request_instructions = """
- Purpose: Deterministic HTTP(S) requests for web page and API testing (including GraphQL/REST)
- Validation: Save request/response transcript + negative/control case as artifacts, grep/sed to extract relevant data, store only file path in findings
- Interoperability: May be selected or used alongside `curl`; overlapping HTTP clients are permitted
- Managed endpoint keys are observations unless abuse/sensitive exposure demonstrated with artifacts
"""
    tool_append_description(http_request, http_request_instructions)

    python_repl_instructions = """
- Usage: Rapid PoC prototyping and batch tests. Each call starts a fresh interpreter.
- Persist intermediate results in files; variables and imports do not carry over between calls.
- Timeout: Defaults to 120 seconds; choose a positive timeout suitable for the task.
- File writes: Use absolute paths in the OPERATION ARTIFACTS DIRECTORY.
- Results: Store outputs as artifacts with descriptive names.
"""
    tool_append_description(python_repl, python_repl_instructions)

    # Always use original tools - event emission is handled by callback
    # The following are builtin_tools that can be selected by the module
    builtin_tools_list = [
        http_request,
        browser_set_headers,
        browser_goto_url,
        browser_get_page_html,
        browser_take_screenshot,
        browser_perform_action,
        browser_observe_page,
        inventory_from_browser_observations,
        browser_evaluate_js,
        browser_get_cookies,
        channel_create_forward,
        channel_create_reverse,
        channel_send,
        channel_poll,
        channel_status,
        channel_close,
        oast_health,
        oast_endpoints,
        oast_poll,
        oast_register_http_response,
        oast_clear_http_responses,
        specialized_recon_orchestrator,
        advanced_payload_coordinator,
        auth_chain_analyzer,
        idor_specialist,
        client_bundle_inventory,
        api_manifest_inventory,
        mapping_fetch_artifact,
        authenticated_mapping_tool,
        prepare_mapping_authentication,
        invoke_authenticated_tool,
    ]

    web_search_instructions = """
**Purpose**
  - target-specific public intel and OSINT; save query and result artifacts and cite them as research context.
  - use get_technique for reusable methodology, CVE verification, and tool guidance when available.
  - NOT for: Do not run published proof-of-concepts; use them only to understand conditions and design an authorized test.
"""
    selected_web_search = web_search
    tool_append_description(selected_web_search, web_search_instructions)
    builtin_tools_list.append(selected_web_search)

    from modules.techniques.bootstrap import operation_techniques

    technique_service = operation_techniques(memory_client, config, selected_web_search, synchronize=False)


    logger.info(f"Built-in tools available for allow listing by module: {[get_tool_name(tool) for tool in builtin_tools_list]}")

    ctf_tools: list[Any] = []
    if config.ctf_mode:
        from modules.modes.ctf.tools.flag_candidates import discover_flag_candidates

        ctf_tools = [discover_flag_candidates]

    # Core tools are available to workflow workers unless a role narrows them further.
    # Plan/task mutation remains owned by Python workflow code; create_tasks is included only for roles that need it.
    editor = create_absolute_path_editor(strands_editor)
    core_tools_list = [
        swarm,
        shell,
        editor,
        store_observation,
        store_knowledge,
        technique_service.tool(),
        store_finding,
        record_finding_validation,
        store_objective_candidate,
        record_objective_validation,
        *(ctf_tools if config.ctf_mode else []),
        memory_retrieve,
        memory_list,
        create_artifact_reader(prompt_token_limit, max_output_chars=max_result_chars),
        create_artifact_searcher(max_output_chars=max_result_chars),
        create_inventory_item_reader(max_output_chars=max_result_chars),
        create_tasks,
        sleep,
        python_repl,
    ]

    optional_tools_list = [
        recon_output_to_inventory_manifest,
        authenticated_http_request, capture_browser_authenticated_context, establish_credential_authenticated_context,
        record_authentication_flow,
        store_credential, query_credentials, checkout_credential, exchange_oauth2_client_credentials,
        set_task_auth_context, mark_credential_status, plan_access_control_comparisons,
        plan_authenticated_coverage, prepare_api_key_authentication, prepare_login_form_authentication,
        generate_password, generate_registration_email, generate_registration_profile, generate_mfa_code,
        begin_email_mfa_retrieval, request_mfa_code,
        retrieve_email_mfa_code, stage_credential_rotation, complete_credential_rotation,
        fail_credential_rotation, rotate_credential,
    ]

    if "module_tool_allowlist" in locals() and module_tool_allowlist is not None:
        for builtin_tool in builtin_tools_list:
            tool_name = get_tool_name(builtin_tool)
            if any(fnmatch.fnmatch(tool_name, tool_allowed) for tool_allowed in module_tool_allowlist):
                optional_tools_list.append(builtin_tool)
    else:
        optional_tools_list.extend(builtin_tools_list)

    tools_list = list(core_tools_list)
    tool_count += len(tools_list)
    # The tools below have already been counted. We cannot use `tool_count = len(tools_list)` because there may be unloaded tools

    # Inject module-specific tools if available
    if "loaded_module_tools" in locals() and loaded_module_tools:
        optional_tools_list.extend(loaded_module_tools)
        tools_list.extend(loaded_module_tools)
        agent_logger.info(
            "Injected %d module tools into agent", len(loaded_module_tools)
        )

    # Inject MCP tools if available
    if "mcp_tools" in locals() and mcp_tools:
        optional_tools_list.extend(mcp_tools)
        tools_list.extend(mcp_tools)
        agent_logger.info(
            "Injected %d MCP tools into agent", len(mcp_tools)
        )

    # Capability-based warning if tool calls are unsupported for this model
    try:
        caps = get_capabilities(config.provider, config.model_id or "")
        if not caps.supports_tools and tools_list:
            agent_logger.warning(
                "Model %s does not support tool calls; tools will be ignored.",
                config.model_id,
            )
            tool_count = 0
    except Exception:
        pass


    # Load module-specific execution prompt
    module_execution_prompt = None
    module_termination_policy = ""
    try:
        module_loader = prompts.get_module_loader()
        operation_root_path = paths.get("root") if paths else None
        module_execution_prompt = module_loader.load_module_execution_prompt(
            config.module, operation_root=operation_root_path
        )
        module_termination_policy = module_loader.load_module_termination_policy(
            config.module
        )
        if config.ctf_mode:
            from modules.modes.ctf.config import FlagConfig

            ctf_flag_config = FlagConfig(
                ctf_mode=True, flag_format=config.flag_format, flag_length=config.flag_length,
            )
            overlay_execution = module_loader.load_ctf_execution_prompt(ctf_flag_config)
            if overlay_execution:
                module_execution_prompt = (
                    f"{module_execution_prompt.strip()}\n\n{overlay_execution}" if module_execution_prompt
                    else overlay_execution
                )
            overlay_policy = module_loader.load_ctf_overlay_prompt("termination_policy")
            if overlay_policy:
                module_termination_policy = (
                    f"{module_termination_policy.strip()}\n\n{overlay_policy}" if module_termination_policy
                    else overlay_policy
                )
        if module_execution_prompt:
            print_status(
                f"Loaded module-specific execution prompt for '{config.module}'",
                "SUCCESS",
            )
        else:
            print_status(
                f"No module-specific execution prompt found for '{config.module}' - using default",
                "INFO",
            )
        # Emit explicit config log for module and execution prompt source
        exec_src = (
            getattr(module_loader, "last_loaded_execution_prompt_source", None)
            or "default (none found)"
        )
        termination_src = (
            getattr(module_loader, "last_loaded_termination_policy_source", None)
            or "default (none found)"
        )
        agent_logger.info(
            "CYBERAUTOAGENT: module='%s', execution_prompt_source='%s', termination_policy_source='%s'",
            config.module,
            exec_src,
            termination_src,
        )
    except Exception as e:
        logger.warning(
            "Error loading module execution prompt for '%s': %s", config.module, e
        )

    plan_snapshot = None
    try:
        plan_snapshot = memory_client.get_active_plan(operation_id=operation_id)
    except Exception as e:
        logger.debug("Plan snapshot not available: %s", e)

    # Build system prompt using centralized prompt factory (memory-aware)
    system_prompt = prompts.get_system_prompt(
        target=config.target,
        objective=config.objective,
        operation_id=operation_id,
        budget=config.budget,
        provider=config.provider,
        has_existing_memories=has_existing_memories,
        memory_overview=memory_overview,
        tools_context=full_tools_context if full_tools_context else None,
        seclists_root=seclists_root,
        output_config={
            "base_dir": server_config.output.base_dir,
            "target_name": target_name,
            "operation_path": paths.get("root"),
            "artifacts_path": paths.get("artifacts"),
            "tools_path": paths.get("tools"),
        },
        plan_snapshot=plan_snapshot,
    )

    # If a module-specific execution prompt exists, append it to the system prompt
    if module_execution_prompt:
        system_prompt = (
            system_prompt
            + "\n\n## MODULE EXECUTION GUIDANCE\n"
            + module_execution_prompt.strip()
        )

    # Build SystemContentBlock[] to enable provider-side prompt caching where supported
    system_prompt_payload: Any
    try:
        from strands.types.content import SystemContentBlock

        # Bedrock with Anthropic models: use cachePoint (SDK converts to cache_control)
        if config.provider == "bedrock" and "anthropic.claude" in config.model_id:
            logger.info("Enabling prompt caching for Bedrock Anthropic model: %s", config.model_id)
            system_prompt_payload = [
                SystemContentBlock(text=system_prompt),
                SystemContentBlock(cachePoint={"type": "default"})
            ]
        # LiteLLM with Gemini: explicit caching support
        elif config.provider == "litellm" and "gemini" in config.model_id:
            logger.info("Enabling prompt caching for Gemini model: %s", config.model_id)
            system_prompt_payload = [
                SystemContentBlock(text=system_prompt),
                SystemContentBlock(cachePoint={"type": "default"})
            ]
        # Other providers: automatic caching (Azure, OpenAI, Grok) or no caching (Moonshot)
        # Both cases work with plain text - no special handling needed
        else:
            logger.debug("Using plain text system prompt for provider: %s, model: %s", config.provider, config.model_id)
            system_prompt_payload = system_prompt
    except Exception as e:
        # Fallback to plain text if SystemContentBlock not available
        logger.warning("Failed to create SystemContentBlock, falling back to plain text: %s", e)
        system_prompt_payload = system_prompt

    if logger.isEnabledFor(logging.DEBUG):
        logger.debug("system_prompt_payload %s", json.dumps(system_prompt_payload))

    # It works in both CLI and React modes
    from modules.handlers.react.agent_event_handler import AgentEventHandler

    # Set up output interception to prevent duplicate output
    # This must be done before creating the handler to ensure all stdout is captured
    if os.environ.get("CYBER_UI_MODE", "cli").lower() == "react":
        from modules.handlers.output_interceptor import setup_output_interception

        setup_output_interception()

    callback_handler = AgentEventHandler(
        operation_id=operation_id,
        provider_id=config.provider,
        model_id=config.model_id,
        specialist_model_id=server_config.swarm.llm.model_id,
        agent_name=f"Cyber-AutoAgent {config.op_id or operation_id}",
        agent_type="operation_controller",
        init_context={
            "objective": config.objective,
            "target": config.target,
            "module": config.module,
            "operation_mode": config.operation_mode,
            "provider": config.provider,
            "model": config.model_id,
            "region": config.region_name,
            "tools_available": tool_count,
            "memory": {
                "mode": config.memory_mode,
                "path": None if config_manager.getenv("QDRANT_URL") else os.path.join(server_config.output.base_dir, "qdrant"),
                "has_existing": has_existing_memories,
                "reused": has_existing_memories,
                "backend": "qdrant_service" if config_manager.getenv("QDRANT_URL") else "qdrant_local",
                **(
                    memory_overview
                    if memory_overview and isinstance(memory_overview, dict)
                    else {}
                ),
            },
            "budget": config.budget.to_ui_dict(),
            "observability": config_manager.getenv_bool("ENABLE_OBSERVABILITY", False),
            "ui_mode": config_manager.getenv("CYBER_UI_MODE", "cli").lower(),
        },
    )
    from modules.tools import browser as browser_tools

    browser_tools.set_browser_usage_callback(callback_handler.record_external_model_usage)
    set_memory_event_emitter(callback_handler.emit_ui_event)
    technique_service.events.callback = callback_handler.emit_ui_event
    technique_service.events.private_values = technique_service.private_values
    with technique_service.events.scope(operation_id=operation_id):
        technique_service.synchronize_module(prompts.get_module_loader(), config.module)
        if config.ctf_mode:
            technique_service.synchronize_ctf_overlay()

    sdk_context_manager = (config_manager.getenv("CYBER_SDK_CONTEXT_MANAGER", "false") or "false").strip().lower()
    if sdk_context_manager in {"", "0", "false", "none", "off", "disabled"}:
        sdk_context_manager = None
    elif sdk_context_manager not in {"auto", "agentic"}:
        agent_logger.warning(
            "Unsupported CYBER_SDK_CONTEXT_MANAGER=%r; using 'auto'",
            sdk_context_manager,
        )
        sdk_context_manager = "auto"

    # Create hooks for SDK lifecycle events (tool invocations, etc.)
    # These work alongside the callback handler to capture all events
    from modules.handlers.react.hooks import ReactHooks

    # Use the same emitter as the callback handler for consistency
    react_hooks = ReactHooks(
        emitter=callback_handler.emitter,
        operation_id=operation_id,
        agent_config=config,
        emit_tool_lifecycle=False,
    )

    tool_call_repair_hook = AgentRepairHook()

    artifact_reference_input_normalization_hook = ArtifactReferenceInputNormalizationHook()

    tool_repeat_guard_hook = _create_tool_repeat_guard(config_manager, agent_logger)

    prompt_budget_hook = PromptBudgetHook(_ensure_prompt_within_budget)

    credential_usage_hook = CredentialUsageHook()

    tool_router_hook = ToolRouterHook(
        max_result_chars=max_result_chars,
        artifacts_dir=paths.get("artifacts"),
        artifact_threshold=artifact_threshold,
    ) if sdk_context_manager is None else None
    preview_copy_guard = (
        PreviewCopyGuard(Path(paths["artifacts"]) if paths.get("artifacts") else None)
        if tool_router_hook is None else None
    )

    # hooks to include in agents, order is important
    hooks: list[HookProvider] = list(
        filter(
            bool,
            [
                tool_call_repair_hook,
                artifact_reference_input_normalization_hook,
                tool_repeat_guard_hook,
                tool_router_hook,
                preview_copy_guard,
                react_hooks,
                credential_usage_hook,
                prompt_budget_hook,
            ],
        )
    )
    subagent_hooks: list[HookProvider] = list(
        filter(
            bool,
            [
                tool_call_repair_hook,
                artifact_reference_input_normalization_hook,
                tool_repeat_guard_hook,
                tool_router_hook,
                preview_copy_guard,
                react_hooks,
                credential_usage_hook,
                prompt_budget_hook,
            ],
        )
    )

    # Update conversation window size and limits from SDK config
    try:
        if config_manager.getenv("CYBER_CONVERSATION_WINDOW"):
            window_size = max(10, config_manager.getenv_int("CYBER_CONVERSATION_WINDOW", 100))
        else:
            # base on prompt token limit
            if prompt_token_limit >= 400_000:
                window_size = 300
            elif prompt_token_limit >= 128_000:
                window_size = 200
            else:
                conversation_window = getattr(server_config.sdk, "conversation_window_size", None)
                window_size = (
                    int(conversation_window) if conversation_window is not None else 80
                )
    except (TypeError, ValueError):
        window_size = 80

    preserve_recent_messages=PRESERVE_LAST_DEFAULT
    preserve_first_messages=PRESERVE_FIRST_DEFAULT
    if not config_manager.getenv("CYBER_CONVERSATION_PRESERVE_LAST") and prompt_token_limit <= 49_152:
        preserve_recent_messages = 2

    # Create and register conversation manager for all agents.
    # Use environment variables for preservation to enable effective pruning
    # Keep preserve_last low (5) to allow pruning: first (1) + last (5) = 6 preserved out of 120 window
    conversation_manager = MappingConversationManager(
        window_size=window_size,
        summary_ratio=0.3,
        preserve_recent_messages=preserve_recent_messages,
        preserve_first_messages=preserve_first_messages,
        tool_result_mapper=LargeToolResultMapper(
            # computed previously
            max_tool_chars=TOOL_COMPRESS_THRESHOLD,
            truncate_at=TOOL_COMPRESS_TRUNCATE
        ) if sdk_context_manager is None else None,
    )
    register_conversation_manager(conversation_manager)
    agent_logger.info(
        "Conversation manager created: window=%d, preserve_first=%d, preserve_last=%d, sdk_context_manager=%s",
        window_size,
        PRESERVE_FIRST_DEFAULT,
        PRESERVE_LAST_DEFAULT,
        sdk_context_manager or "disabled",
    )

    # Initialize concurrent tool executor for parallel execution
    tool_executor = ConcurrentToolExecutor()

    # Register toolUseId hook for patching toolUseId, must be last
    tool_use_id_hook = ToolUseIdHook()
    hooks.append(tool_use_id_hook)
    subagent_hooks.append(tool_use_id_hook)

    agent_logger.info(
        "HOOK REGISTRATION: will register %d hooks total (%d shared with sub-agents)",
        len(hooks), len(subagent_hooks)
    )

    trace_attributes = {
        # Core identification - session_id is the key for Langfuse trace naming
        "langfuse.session.id": operation_id,
        "langfuse.user.id": f"cyber-agent-{config.target}",
        # Human-readable name that Langfuse will pick up
        "name": f"Security Assessment - {config.target} - {operation_id}",
        # Tags for filtering and categorization
        "langfuse.tags": [
            "Cyber-AutoAgent",
            config.provider.upper(),
            operation_id,
        ],
        "langfuse.environment": config_manager.getenv(
            "DEPLOYMENT_ENV", "production"
        ),
        "langfuse.agent.type": "operation_controller",
        "langfuse.capabilities.swarm": True,
        # Standard OTEL attributes
        "session.id": operation_id,
        "user.id": f"cyber-agent-{config.target}",
        # Agent identification
        "agent.name": "Cyber-AutoAgent",
        "agent.version": __version__,
        "gen_ai.agent.name": "Cyber-AutoAgent",
        "gen_ai.system": "Cyber-AutoAgent",
        # Operation metadata
        "operation.id": operation_id,
        "operation.type": "security_assessment",
        "operation.start_time": datetime.now().isoformat(),
        "operation.budget.max_duration_minutes": config.budget.max_duration_minutes,
        "operation.budget.max_tokens": config.budget.max_tokens,
        "operation.budget.max_cost": config.budget.max_cost,
        # Target and objective
        "target.host": config.target,
        "objective.description": config.objective,
        # Model configuration
        "model.provider": config.provider,
        "model.id": config.model_id,
        "model.region": config.region_name
        if config.provider in ["bedrock", "litellm"]
        else "local",
        "gen_ai.request.model": config.model_id,
        # Memory configuration
        "memory.enabled": True,
        "memory.path": config_manager.getenv("QDRANT_URL") or os.path.join(server_config.output.base_dir, "qdrant"),
    }

    def create_subagent_callback_handler(
            name: str,
            agent_type: str,
            model_id: str | None = None,
            provider_id: str | None = None,
    ) -> AgentEventHandler:
        return AgentEventHandler(
            operation_id=operation_id,
            provider_id=provider_id or config.provider,
            model_id=model_id or server_config.swarm.llm.model_id,
            specialist_model_id=server_config.swarm.llm.model_id,
            emitter=callback_handler.emitter,
            init_context={"ui_mode": config_manager.getenv("CYBER_UI_MODE", "cli").lower()},
            coordinator=callback_handler.coordinator,
            agent_name=name,
            agent_type=agent_type,
            parent_agent_run_id=callback_handler.agent_run_id,
            emit_operation_init=False,
            start_metrics_thread=False,
        )

    # apply wrapper to provide agent_factory to any tool that has a parameter named such
    agent_factory_config = AgentFactoryConfig(
        hooks=subagent_hooks,
        callback_handler = callback_handler,
        callback_handler_factory=create_subagent_callback_handler,
        conversation_manager = conversation_manager,
        context_manager = sdk_context_manager,
        base_trace_attributes = trace_attributes,
    )
    init_agent_factory(agent_factory_config)
    technique_service.runner.callback_factory = create_subagent_callback_handler
    technique_service.runner.hooks = subagent_hooks

    # Register these in case something gets missed, strands will default to our config
    os.environ["STRANDS_PROVIDER"] = config.provider
    os.environ["STRANDS_MODEL_ID"] = config.model_id
    os.environ["STRANDS_MAX_TOKENS"] = str(server_config.llm.max_tokens)
    os.environ["STRANDS_TEMPERATURE"] = str(server_config.llm.temperature)
    os.environ["STRANDS_NON_INTERACTIVE"] = "true"
    os.environ["STRANDS_HTTP_ALLOW_INSECURE_SSL"] = "true"

    return AgentRuntimeResources(
        technique_service=technique_service,
        config=config,
        operation_id=operation_id,
        server_config=server_config,
        config_manager=config_manager,
        callback_handler=callback_handler,
        tools_list=tools_list,
        core_tools_list=core_tools_list,
        optional_tools_list=optional_tools_list,
        tool_executor=tool_executor,
        system_prompt_payload=system_prompt_payload,
        system_prompt=system_prompt,
        hooks=hooks,
        subagent_hooks=subagent_hooks,
        conversation_manager=conversation_manager,
        sdk_context_manager=sdk_context_manager,
        trace_attributes=trace_attributes,
        prompt_token_limit=prompt_token_limit,
        termination_policy=module_termination_policy.strip(),
        provider_capture_directory=provider_capture_directory,
    )


def create_agent(
    target: str,
    objective: str,
    config: AgentConfig | None = None,
    runtime_resources: AgentRuntimeResources | None = None,
    *,
    system_prompt: Any | None = None,
    tools: list[Any] | None = None,
    name: str | None = None,
    agent_type: str | None = None,
    include_tool_catalog: bool = True,
) -> Agent:
    """Create autonomous agent from shared runtime resources."""
    runtime = runtime_resources or create_agent_runtime_resources(target, objective, config)
    config = runtime.config
    resolved_system_prompt = system_prompt if system_prompt is not None else runtime.system_prompt_payload
    if isinstance(resolved_system_prompt, str):
        resolved_system_prompt = prompts.get_role_system_prompt(resolved_system_prompt, agent_type)

    agent_logger = logging.getLogger("CyberAutoAgent")
    agent_logger.debug("Creating autonomous agent")

    model = create_strands_model(config.provider, config.model_id, agent_type or "task_executor")
    from modules.config.models.ollama import OllamaModel

    if isinstance(model, OllamaModel):
        model.capture_directory = runtime.provider_capture_directory
        model.capture_role = agent_type or "task_executor"

    trace_attributes = dict(runtime.trace_attributes)
    if agent_type:
        trace_attributes.update({
            "langfuse.agent.type": agent_type,
            "agent.role": agent_type,
            "agent.name": name or "Cyber-AutoAgent",
            "gen_ai.agent.name": name or "Cyber-AutoAgent",
        })

    if system_prompt:
        trace_attributes.update({
            "system_prompt": resolved_system_prompt,
        })

    callback_handler = runtime.callback_handler
    if agent_type and isinstance(runtime.callback_handler, AgentEventHandler):
        try:
            specialist_model_id = runtime.server_config.swarm.llm.model_id
        except Exception:
            specialist_model_id = config.model_id
        try:
            ui_mode = runtime.config_manager.getenv("CYBER_UI_MODE", "cli").lower()
        except Exception:
            ui_mode = os.getenv("CYBER_UI_MODE", "cli").lower()
        callback_handler = AgentEventHandler(
            operation_id=runtime.operation_id,
            provider_id=config.provider,
            model_id=config.model_id,
            specialist_model_id=specialist_model_id,
            emitter=runtime.callback_handler.emitter,
            init_context={"ui_mode": ui_mode},
            coordinator=runtime.callback_handler.coordinator,
            agent_name=name or f"Cyber-AutoAgent {agent_type}",
            agent_type=agent_type,
            parent_agent_run_id=runtime.callback_handler.agent_run_id,
            emit_operation_init=False,
            start_metrics_thread=False,
        )
    if getattr(callback_handler, "agent_run_id", None):
        trace_attributes["cyber.agent.run_id"] = str(callback_handler.agent_run_id)

    agent_hooks = list(runtime.hooks) if runtime.hooks else []
    timing_budgets = set()
    for candidate in tools or []:
        timing_hook = getattr(candidate, "_interactive_timing_hook", None)
        if timing_hook is not None and id(timing_hook.budget) not in timing_budgets:
            agent_hooks.append(timing_hook)
            timing_budgets.add(id(timing_hook.budget))
    failure_recovery_hook = None
    evaluator_artifact_read_limit_hook = None
    if agent_type in {
        "task_evaluator", "authentication_agent",
        "authentication_flow_critic", "registration_flow_critic",
    }:
        evaluator_artifact_read_limit_hook = EvaluatorArtifactReadLimitHook(tools or [])
        agent_hooks.append(evaluator_artifact_read_limit_hook)
    if agent_type == "task_executor" and isinstance(callback_handler, AgentEventHandler):
        max_policy_violations = runtime.config_manager.getenv_int(
            "CYBER_TOOL_RECOVERY_MAX_POLICY_VIOLATIONS",
            2,
        )
        max_corrections = runtime.config_manager.getenv_int(
            "CYBER_TOOL_RECOVERY_MAX_CORRECTIONS",
            2,
        )
        if config.available_tools is None:
            config.available_tools = []

        def quarantine_shell_command(executable: str) -> list[str]:
            alternatives = get_shell_command_alternatives(executable, config.available_tools)
            remove_shell_command(config.available_tools, executable)
            agent_logger.warning(
                "Quarantined unavailable shell executable '%s'; alternatives=%s",
                executable,
                ",".join(alternatives),
            )
            return alternatives

        failure_recovery_hook = TaskFailureRecoveryHook(
            callback_handler.tool_outcome_journal,
            max_policy_violations=max_policy_violations,
            max_corrections=max_corrections,
            quarantine_callback=quarantine_shell_command,
            quarantined_executables=runtime.quarantined_shell_commands,
            efficiency_callback=callback_handler.record_efficiency_event,
        )
        agent_hooks.append(failure_recovery_hook)
    outcome_recording_hook = None
    if isinstance(callback_handler, AgentEventHandler):
        outcome_recording_hook = ToolOutcomeRecordingHook(
            callback_handler.tool_outcome_journal,
            recovery_role=failure_recovery_hook.recovery_role_for if failure_recovery_hook is not None else None,
        )
        # Capture original results before recovery or presentation hooks can rewrite them.
        agent_hooks.insert(0, outcome_recording_hook)
    monitor = getattr(runtime, "target_monitor", None)
    if monitor is not None:
        from modules.utils.target_monitor import TargetAvailabilityHook

        agent_hooks.append(TargetAvailabilityHook(monitor))
    terminal_tool_hook = TerminalToolHook(agent_type)
    # Cleanup callbacks run in reverse: recovery and safety stops must settle before checkpoints.
    agent_hooks.insert(0, terminal_tool_hook)

    tool_executor = runtime.tool_executor
    if agent_type in {
        "task_executor", "authentication_agent",
        "authentication_flow_critic", "registration_flow_critic",
    }:
        tool_executor = SequentialToolExecutor()
    elif agent_type in _FAIL_FAST_TOOL_ROLES:
        tool_executor = FailFastSequentialToolExecutor()

    agent_kwargs = {
        "model": model,
        "name": name or f"Cyber-AutoAgent {config.op_id or runtime.operation_id}",
        "tools": tools if tools is not None else build_role_tools(runtime),
        "tool_executor": tool_executor,
        "system_prompt": resolved_system_prompt,
        "callback_handler": callback_handler,
        "hooks": agent_hooks or None,
        "load_tools_from_directory": False,
        "trace_attributes": trace_attributes,
    }
    from modules.techniques.triggers import TechniqueObservationHook

    for selected_tool in agent_kwargs["tools"]:
        technique_context = getattr(selected_tool, "_cyber_technique_context", None)
        if technique_context is not None:
            agent_kwargs["hooks"] = [*(agent_kwargs["hooks"] or []), TechniqueObservationHook(technique_context)]
            from modules.techniques.delivery import automatic_delivery_hooks

            agent_kwargs["hooks"].extend(automatic_delivery_hooks(technique_context, agent_type))
    if model_uses_server_side_state(model):
        agent_logger.info(
            "Skipping local conversation manager for stateful model '%s'; "
            "conversation state is managed server-side.",
            config.model_id,
        )
    else:
        # Use proactive sliding + summarization fallback for stateless models.
        agent_kwargs["conversation_manager"] = runtime.conversation_manager
        if runtime.sdk_context_manager:
            # Let Strands add its context offloader/plugin support while our
            # project-specific conversation manager remains authoritative.
            agent_kwargs["context_manager"] = runtime.sdk_context_manager

    # Create agent (telemetry is handled globally by Strands SDK)
    agent = create_agent_with_stateful_retry(agent_kwargs, config.model_id, Agent)
    context_reduction_states = [
        state
        for tool in agent_kwargs["tools"]
        if isinstance((state := getattr(tool, "_cyber_context_reduction_state", None)), dict)
    ]
    if context_reduction_states:
        agent._cyber_context_reduction_states = context_reduction_states
    # Allow reasoning deltas only when the provider/model supports them
    try:
        caps = get_capabilities(config.provider, config.model_id or "")
        agent._allow_reasoning_content = allows_reasoning_content_replay(config.provider, config.model_id or "", caps)
    except Exception:
        agent._allow_reasoning_content = False
    if runtime.prompt_token_limit:
        agent._prompt_token_limit = runtime.prompt_token_limit
    try:
        agent._cyber_agent_name = agent_kwargs["name"]
        agent._cyber_agent_type = agent_type or getattr(callback_handler, "agent_type", "agent")
        agent._cyber_callback_handler = callback_handler
        agent._cyber_terminal_tool_hook = terminal_tool_hook
        if outcome_recording_hook is not None:
            agent._cyber_tool_outcome_recording_hook = outcome_recording_hook
        if failure_recovery_hook is not None:
            agent._cyber_failure_recovery_hook = failure_recovery_hook
        if evaluator_artifact_read_limit_hook is not None:
            agent._cyber_evaluator_artifact_read_limit_hook = evaluator_artifact_read_limit_hook
        if getattr(callback_handler, "agent_run_id", None):
            agent._cyber_agent_run_id = callback_handler.agent_run_id
        if getattr(callback_handler, "parent_agent_run_id", None):
            agent._cyber_parent_agent_run_id = callback_handler.parent_agent_run_id
    except Exception:
        pass
    if include_tool_catalog and agent_kwargs["tools"]:
        agent.tool_registry.register_tool(tool_catalog_wrapper(agent, config.available_tools))

    agent_logger.debug("Agent initialized successfully")
    return agent

#!/usr/bin/env python3
"""
Cyber-AutoAgent - Autonomous Cybersecurity Assessment Tool
=========================================================

An autonomous cybersecurity agent powered by Strands framework.
Conducts authorized penetration testing with intelligent tool selection and
evidence collection capabilities.

EXPERIMENTAL SOFTWARE - USE ONLY IN AUTHORIZED, SAFE, SANDBOXED ENVIRONMENTS

For educational and authorized security testing purposes only.
Ensure you have explicit permission before testing any targets.

Author: Patrick Double
Original Author: Aaron Brown
License: MIT
"""

import argparse
import asyncio
import atexit
import base64
import importlib
import inspect
import json
import logging
import os
import re
import signal
import sys
import threading
import time
import traceback
import warnings
from collections import Counter
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import litellm
import opentelemetry.trace as trace_api
import requests
from botocore.exceptions import (
    ConnectTimeoutError as BotoConnectTimeoutError,
)
from botocore.exceptions import (
    EndpointConnectionError as BotoEndpointConnectionError,
)
from botocore.exceptions import (
    ReadTimeoutError as BotoReadTimeoutError,
)
from dotenv import load_dotenv
from opentelemetry import propagate
from opentelemetry.baggage.propagation import W3CBaggagePropagator
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagators.composite import CompositePropagator
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider as SDKTracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import ReadTimeout as RequestsReadTimeout
from strands.telemetry.config import StrandsTelemetry, get_otel_resource
from strands.types.exceptions import MaxTokensReachedException

from modules.agents.cyber_autoagent import (
    AgentConfig,
    _ensure_prompt_within_budget,
    create_agent,
    create_agent_runtime_resources,
)
from modules.agents.multi_agent_workflow import (
    MultiAgentWorkflowController,
    WorkflowInvariantError,
    normalize_work_selection,
)
from modules.agents.run_policy import AgentRunPolicy
from modules.agents.workflow_executor import workflow_executor_session as production_executor_session
from modules.config.manager import get_config_manager
from modules.config.models.factory import (  # noqa: F401
    configure_model_rate_limits,
    get_model_timeout,
)
from modules.config.system.environment import (
    auto_setup,
    clean_operation_memory,
    setup_logging,
)
from modules.config.types import (
    DEFAULT_MAX_DURATION,
    BudgetConfig,
    get_default_base_dir,
)
from modules.handlers.base import BudgetLimitReached, is_docker
from modules.handlers.events import EventEmitter, get_emitter
from modules.handlers.max_token_recovery import (
    build_task_executor_max_token_prompt,
    classify_and_discard_max_token_output,
    is_repeated_max_token_pattern,
    reset_agent_conversation_for_recovery,
)
from modules.handlers.react import AgentEventHandler
from modules.handlers.terminal_tool import (
    POLICY_TERMINAL_STATE_KEY,
    TERMINAL_TOOL_COMPLETED_STATE_KEY,
    TERMINAL_TOOL_REJECTED_STATE_KEY,
)
from modules.handlers.tool_repeat_guard import REPEATED_TOOL_LOOP_STATE_KEY
from modules.handlers.utils import (
    Colors,
    dumpstacks,
    get_output_path,
    get_terminal_width,
    print_banner,
    print_section,
    print_status,
    sanitize_target_name,
    update_latest_output_pointer,
)
from modules.modes.ctf.config import (
    parse_flag_format_env,
    parse_flag_length_env,
    resolve_ctf_mode,
    validate_flag_format,
    validate_flag_length,
)
from modules.tools import browser, channel_close_all
from modules.tools.credentials import (
    extract_config_credentials,
    extract_objective_credentials,
    resolve_credential_target_for_operation,
    store_user_credential,
)
from modules.tools.memory import (
    OperationTarget,
    create_application_store,
    current_workflow_tasks,
    get_application_database_path,
    get_memory_client,
    require_existing_operation,
    resolve_operation_targets,
)
from modules.tools.oast import close_oast_providers
from modules.tools.tool_catalog import get_shell_command_help_context
from modules.utils.openinference import OpenInferenceExporter
from modules.utils.proxy import (
    configure_langfuse_proxy_bypass,
    configure_phoenix_proxy_bypass,
    configure_proxy_ca_certificates,
    ensure_proxy_variables,
)
from modules.utils.sdk_error_sanitization import sanitize_sdk_error
from modules.utils.target_monitor import TargetAvailabilityHook, TargetMonitor, TargetUnavailableError
from modules.utils.target_validation import (
    TargetValidationResult,
    TargetValidator,
    validate_operation_targets,
)
from modules.utils.telemetry import flush_traces

load_dotenv()

warnings.filterwarnings("ignore", category=DeprecationWarning)


# Backward-compatibility: provide a placeholder symbol so tests can patch it
# The real value is set later during runtime execution.
def get_initial_prompt():
    """Placeholder function; patched in tests and set at runtime."""
    return ""


def _recovery_guidance_with_failed_command_help(recovery_hook: Any, available_tools: list[str]) -> str:
    if not recovery_hook or not recovery_hook.unresolved:
        return ""
    return recovery_hook.recovery_guidance(
        get_shell_command_help_context(
            recovery_hook.failed_executable,
            available_tools,
        )
    )


# Default project name stamped onto the shared trace resource as
# openinference.project.name for every enabled backend (Langfuse and Phoenix).
DEFAULT_PHOENIX_PROJECT = "cyber-autoagent"

# Matches conservative project names: letters, digits, dashes, underscores, dots.
_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def is_langfuse_available() -> bool:
    """Return whether the configured Langfuse health endpoint is reachable."""

    try:
        if is_docker():
            langfuse_host = os.getenv("LANGFUSE_HOST", "http://langfuse-web:3000")
        else:
            langfuse_host = os.getenv("LANGFUSE_HOST", "http://localhost:3000")
        configure_langfuse_proxy_bypass(langfuse_host=langfuse_host)
        response = requests.get(f"{langfuse_host}/api/public/health", timeout=2)
        return response.status_code == 200
    except Exception:
        return False


def get_phoenix_host() -> str:
    """
    Resolve the Phoenix host, honoring PHOENIX_HOST or PHOENIX_COLLECTOR_ENDPOINT.

    Falls back to the Docker service name inside Docker, otherwise localhost.
    For the collector endpoint alias, any trailing /v1/traces path is stripped.
    """
    explicit = os.getenv("PHOENIX_HOST", "").strip()
    if explicit:
        return explicit.rstrip("/")
    collector = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip().rstrip("/")
    if collector:
        if collector.endswith("/v1/traces"):
            collector = collector[: -len("/v1/traces")]
        return collector
    if is_docker():
        return "http://phoenix:6006"
    return "http://localhost:6006"


def get_phoenix_project_name(logger: Any | None = None) -> str:
    """Resolve the Phoenix/trace project name, falling back to the default on invalid input."""
    project_name = os.getenv("PHOENIX_PROJECT_NAME", "").strip()
    if not project_name:
        return DEFAULT_PHOENIX_PROJECT
    if _PROJECT_NAME_RE.match(project_name):
        return project_name
    if logger:
        logger.warning(
            "Invalid PHOENIX_PROJECT_NAME %r; falling back to %s", project_name, DEFAULT_PHOENIX_PROJECT
        )
    return DEFAULT_PHOENIX_PROJECT


def get_shared_project_name(logger: Any | None = None) -> str:
    """
    Resolve the openinference.project.name value for the shared tracer resource.

    An explicit, valid value provided via OTEL_RESOURCE_ATTRIBUTES wins so direct
    OTel configuration is never silently overwritten; otherwise the value comes
    from PHOENIX_PROJECT_NAME (see get_phoenix_project_name).
    """
    current = os.getenv("OTEL_RESOURCE_ATTRIBUTES", "")
    match = re.search(r"(?:^|,)\s*openinference\.project\.name\s*=\s*(?P<value>[^,]+)", current)
    if match:
        value = match.group("value").strip().strip("\"").strip("'")
        if _PROJECT_NAME_RE.match(value):
            return value
        if logger:
            logger.warning(
                "Invalid openinference.project.name in OTEL_RESOURCE_ATTRIBUTES %r; using PHOENIX_PROJECT_NAME",
                value,
            )
        return get_phoenix_project_name(logger)
    return get_phoenix_project_name(logger)


def build_shared_tracer_provider(logger: Any | None = None):
    """
    Build the shared tracer provider carrying openinference.project.name.

    Also sets the global tracer provider and W3C propagators (mirroring
    StrandsTelemetry._initialize_tracer) because the caller passes the provider
    into StrandsTelemetry, which then skips its own initialization.
    """
    project_name = get_shared_project_name(logger)
    resource = get_otel_resource().merge(Resource({"openinference.project.name": project_name}))
    provider = SDKTracerProvider(resource=resource)
    trace_api.set_tracer_provider(provider)
    propagate.set_global_textmap(
        CompositePropagator([W3CBaggagePropagator(), TraceContextTextMapPropagator()])
    )
    if logger:
        logger.debug("Shared tracer resource carries openinference.project.name=%s", project_name)
    return provider


def is_phoenix_available(logger: Any | None = None) -> bool:
    """Return whether the configured Phoenix server is reachable.

    When a logger is provided, logs the resolved host health endpoint and the
    response code (or exception) when the health check does not return HTTP 200.
    """

    phoenix_host = get_phoenix_host()
    health_url = f"{phoenix_host}/healthz"
    try:
        configure_phoenix_proxy_bypass(phoenix_host=phoenix_host)
        response = requests.get(health_url, timeout=2)
        if response.status_code != 200:
            if logger:
                logger.warning("Phoenix health check returned HTTP %s for %s", response.status_code, health_url)
            return False
        return True
    except Exception as error:
        if logger:
            logger.warning("Phoenix health check failed for %s: %s", health_url, error)
        return False


def setup_langfuse_exporter(telemetry):
    """Attach the shared compatibility adapter to Langfuse's OTLP exporter."""
    telemetry.tracer_provider.add_span_processor(
        BatchSpanProcessor(OpenInferenceExporter(OTLPSpanExporter()))
    )


def setup_phoenix_exporter(telemetry, logger: Any | None = None):
    """
    Create a Phoenix OTLP exporter on the shared tracer provider.

    The project name is stamped as an openinference.project.name resource
    attribute on the shared provider (set up in setup_telemetry) rather than a
    request header. Phoenix omits aggregate container usage to avoid double counting.
    """
    host = get_phoenix_host()
    configure_phoenix_proxy_bypass(phoenix_host=host, logger=logger)
    endpoint = f"{host.rstrip('/')}/v1/traces"
    headers: dict[str, str] = {}
    api_key = os.getenv("PHOENIX_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    exporter = OTLPSpanExporter(endpoint=endpoint, headers=headers)
    telemetry.tracer_provider.add_span_processor(BatchSpanProcessor(OpenInferenceExporter(exporter, phoenix=True)))

    if logger:
        logger.info("Phoenix exporter configured at %s", endpoint)

    return telemetry


def detect_deployment_mode():
    """
    Detect deployment mode for appropriate observability defaults.

    Returns:
        str: 'cli' (Python CLI), 'container' (single container), or 'compose' (full stack)
    """

    if is_docker():
        if is_langfuse_available():
            return "compose"  # Full Docker Compose stack
        else:
            return "container"  # Single container mode
    else:
        if is_langfuse_available():
            return "compose"  # Local development with Langfuse
        else:
            return "cli"  # Pure Python CLI mode


def run_target_preflight(
    *,
    logical_target: str,
    objective: str,
    operation_id: str,
    logger: Any,
    emitter: EventEmitter | None = None,
    validator: TargetValidator | None = None,
    targets: list[OperationTarget] | None = None,
) -> tuple[list[OperationTarget], list[TargetValidationResult]]:
    """Resolve or validate, emit, and log one preflight result per target."""

    targets = list(targets) if targets is not None else resolve_operation_targets(logical_target, objective)
    results = validate_operation_targets(targets, validator=validator)
    event_emitter = emitter or get_emitter(operation_id=operation_id)
    for result in results:
        event_emitter.emit(result.to_event(operation_id))
        log = logger.error if result.status == "fail" else logger.info
        log(
            "Target preflight %s: %s (%s) checks=%s%s",
            result.status,
            result.target,
            result.target_type,
            ",".join(result.checks) or "none",
            f" reason={result.reason}" if result.reason else "",
        )
    return targets, results


def _is_continuation_objective_placeholder(objective: str, module: str) -> bool:
    """Identify objectives synthesized by the TUI when no objective was supplied."""

    normalized = " ".join(str(objective or "").split()).casefold()
    module_name = " ".join(str(module or "").replace("_", " ").split()).casefold()
    return normalized in {
        "",
        f"perform {module_name} assessment",
        f"comprehensive {module_name} security assessment",
    }


def resolve_objective_from_environment(objective: str) -> str:
    """Resolve the explicit CLI environment sentinel before classifying an objective."""

    if " ".join(str(objective or "").split()).casefold() != "via environment":
        return objective

    environment_objective = os.environ.get("CYBER_OBJECTIVE", "").strip()
    if not environment_objective:
        raise ValueError("--objective 'via environment' requires a non-empty CYBER_OBJECTIVE")
    return environment_objective


def restore_continuation_state(
    *,
    output_dir: str,
    logical_target: str,
    operation_id: str,
    incoming_objective: str,
    module: str,
    continuation_requested: bool,
    logger: Any,
) -> tuple[str, list[OperationTarget] | None]:
    """Restore the persisted objective and executable target registry for continuation."""

    if not continuation_requested:
        return incoming_objective, None

    db_path = get_application_database_path({"output_dir": output_dir})
    if not os.path.isfile(db_path):
        logger.warning(
            "Continuation state unavailable for %s: application database does not exist; "
            "falling back to current objective and target resolution",
            operation_id,
        )
        return incoming_objective, None

    try:
        store = create_application_store(db_path, logical_target=logical_target, read_only=True)
        plan = store.get_plan(operation_id)
    except FileNotFoundError:
        logger.warning(
            "Continuation state unavailable for %s: persisted operation database is unavailable; "
            "falling back to current objective and target resolution",
            operation_id,
        )
        return incoming_objective, None
    except ValueError as error:
        raise RuntimeError(f"Persisted continuation plan is invalid: {error}") from error
    except Exception as error:
        logger.warning(
            "Unable to read persisted continuation state for %s (%s); "
            "falling back to current objective and target resolution",
            operation_id,
            error,
        )
        return incoming_objective, None

    if plan is None:
        logger.warning(
            "No persisted plan found for continuation %s; falling back to current objective "
            "and target resolution",
            operation_id,
        )
        return incoming_objective, None

    objective = incoming_objective
    if _is_continuation_objective_placeholder(incoming_objective, module):
        objective = plan.objective
        logger.info("Restored objective from persisted operation plan for %s", operation_id)
    else:
        logger.info("Using explicitly supplied continuation objective for %s", operation_id)

    if not plan.targets:
        logger.warning(
            "Persisted continuation plan %s has no executable targets; falling back to target resolution",
            operation_id,
        )
        return objective, None

    restored_targets = list(plan.targets)
    logger.info(
        "Restored %d executable target(s) from persisted operation plan for %s",
        len(restored_targets),
        operation_id,
    )
    return objective, restored_targets


def rerun_operation_evaluation(
    *,
    output_dir: str,
    logical_target: str,
    operation_id: str,
    emitter: EventEmitter,
    logger: Any,
) -> bool:
    """Re-evaluate one persisted operation without executing or reporting."""
    from modules.evaluation.manager import (
        EvaluationManager,
        TraceType,
        build_goal_contract_facts,
        public_score_averages,
    )

    store = create_application_store(
        get_application_database_path({"output_dir": output_dir}),
        logical_target=logical_target,
        read_only=True,
    )
    plan = store.get_plan(operation_id)
    tasks = store.get_tasks(operation_id)
    acceptance_results_by_task = {
        task.task_uid: store.get_acceptance_results(operation_id, task.task_uid)
        for task in tasks
    }
    objective = str(getattr(plan, "objective", "") or "").strip()
    report_path = os.path.join(
        get_output_path(sanitize_target_name(logical_target), operation_id, "", output_dir),
        "security_assessment_report.md",
    )
    manager = EvaluationManager(
        operation_id=operation_id,
        emitter=emitter,
        report_path=report_path,
        operation_objective=objective or None,
        finding_records=store.list_findings(operation_id),
        operation_facts=build_goal_contract_facts(plan, tasks, acceptance_results_by_task),
    )
    manager.register_trace(
        trace_id=operation_id,
        trace_type=TraceType.MAIN_AGENT,
        name=f"Security Assessment - {operation_id}",
        session_id=operation_id,
    )
    results = asyncio.run(manager.evaluate_all_traces())
    scores = {
        str(name): float(value)
        for result_scores in results.values()
        if isinstance(result_scores, dict)
        for name, value in result_scores.items()
        if isinstance(value, (int, float))
    }
    failed_metrics = dict(manager.last_failed_metrics)
    skipped_metrics = sorted(manager.last_skipped_metrics)
    scope_errors = dict(getattr(manager, "last_scope_errors", {}))
    averages = public_score_averages(scores)
    if failed_metrics or scope_errors:
        status = "partial_failure" if scores else "failed"
    elif scores:
        status = "completed"
    else:
        status = "no_results"
    emitter.emit(
        {
            "type": "evaluation_complete",
            "operation_id": operation_id,
            "success": status == "completed",
            "status": status,
            "traces_evaluated": len(results),
            "metrics_evaluated": len(scores),
            "metrics_failed": len(failed_metrics),
            "metrics_skipped": len(skipped_metrics),
            "scope_errors": scope_errors,
            "scores": scores,
            "average_score": averages["operation_average_score"],
            "report_average_score": averages["report_average_score"],
            "failed_metrics": failed_metrics,
            "skipped_metrics": skipped_metrics,
        }
    )
    logger.info(
        "Evaluation replay for %s completed with status=%s scores=%d failures=%d scope_errors=%d",
        operation_id,
        status,
        len(scores),
        len(failed_metrics),
        len(scope_errors),
    )
    return status == "completed"


def reset_continuation_failed_work(
    *,
    output_dir: str,
    logical_target: str,
    operation_id: str,
    logger: Any,
) -> tuple[int, int]:
    """Reset persisted failures so the selected operation can retry them."""

    store = create_application_store(
        get_application_database_path({"output_dir": output_dir}),
        logical_target=logical_target,
    )
    _plan, task_count, phase_count = store.reset_failed_work(operation_id)
    if not task_count and not phase_count:
        logger.info("No failed work to reset for continuation %s", operation_id)
        return 0, 0
    logger.info(
        "Reset failed work for continuation %s: tasks=%s phases=%s",
        operation_id,
        task_count,
        phase_count,
    )
    return task_count, phase_count


def parse_continuation_phase_selector(selector: str, available_phase_ids: list[int]) -> tuple[int, ...]:
    """Parse comma-separated phase IDs and inclusive/open-ended numeric ranges."""

    text = str(selector or "").strip()
    if not text:
        raise ValueError("Phase selector is required")
    available = {int(phase_id) for phase_id in available_phase_ids}
    if not available:
        raise ValueError("Operation plan has no phases")

    selected: set[int] = set()
    for part in text.split(","):
        token = part.strip()
        match = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*)?)?", token)
        if not match:
            raise ValueError(f"Invalid phase selector segment: {token or '<empty>'}")
        start = int(match.group(1))
        end_text = match.group(2)
        if "-" not in token:
            selected.add(start)
            continue
        end = int(end_text) if end_text else max(available)
        if end < start:
            raise ValueError(f"Invalid descending phase range: {token}")
        selected.update(range(start, end + 1))

    unknown = sorted(selected - available)
    if unknown:
        raise ValueError(f"Unknown plan phase IDs: {unknown}")
    return tuple(sorted(selected))


def reset_continuation_phases(
    *,
    output_dir: str,
    logical_target: str,
    operation_id: str,
    phase_selector: str,
    logger: Any,
) -> tuple[int, tuple[int, ...]]:
    """Archive selected phase work and reopen it for fresh work."""

    store = create_application_store(
        get_application_database_path({"output_dir": output_dir}),
        logical_target=logical_target,
    )
    plan = store.get_plan(operation_id)
    if plan is None:
        raise ValueError(f"Unknown operation plan: {operation_id}")
    phase_ids = parse_continuation_phase_selector(phase_selector, [phase.id for phase in plan.phases])
    _reset_plan, task_count, selected_phase_ids = store.reset_phases_for_replan(operation_id, phase_ids)
    logger.info(
        "Reset phases for continuation %s: phases=%s tasks=%s",
        operation_id,
        list(selected_phase_ids),
        task_count,
    )
    return task_count, selected_phase_ids


def _langfuse_default_observability(deployment_mode):
    """Default Langfuse observability flag for the deployment mode."""
    if deployment_mode == "compose":
        return "true"
    return "false"


def setup_telemetry(logger):
    """
    Setup telemetry system with separated concerns:
    1. Local telemetry (always enabled) - for token counting, cost tracking, metrics
    2. Remote observability (independently toggleable per backend) - Langfuse and Phoenix

    Local telemetry provides essential metrics for UI display regardless of deployment mode.
    Remote observability is opt-in per backend; both backends share one tracer provider
    stamped with a common openinference.project.name resource attribute. Each backend
    gets its own exporter on the shared provider, so a trace is mirrored to both when
    both are enabled.
    """
    deployment_mode = detect_deployment_mode()

    # Always initialize Strands telemetry for local metrics (token counting, cost tracking)
    # This sets up the global tracer provider that the Agent will use
    provider = build_shared_tracer_provider(logger)
    telemetry = StrandsTelemetry(tracer_provider=provider)
    telemetry.resource = provider.resource
    logger.info("Strands telemetry initialized - token counting enabled")

    # React UI mode: the application is the source of truth; otherwise fall back to
    # deployment-aware defaults (Langfuse in compose, Phoenix opt-in everywhere).
    ui_mode = os.getenv("CYBER_UI_MODE", "").lower()
    if ui_mode == "react":
        langfuse_enabled = (
            os.getenv("ENABLE_OBSERVABILITY", "false").lower() == "true"
        )
        phoenix_enabled = os.getenv("ENABLE_PHOENIX", "false").lower() == "true"
        logger.info(
            "React UI mode: Langfuse %s, Phoenix %s by application",
            "enabled" if langfuse_enabled else "disabled",
            "enabled" if phoenix_enabled else "disabled",
        )
    else:
        if deployment_mode == "compose":
            logger.info(
                "Detected full-stack deployment mode - Langfuse observability enabled by default"
            )
        else:
            logger.info(
                "Detected %s deployment mode - Langfuse observability disabled by default",
                deployment_mode,
            )
            logger.info(
                "To enable observability, set ENABLE_OBSERVABILITY=true and ensure Langfuse is running"
            )
        langfuse_enabled = (
            os.getenv("ENABLE_OBSERVABILITY", _langfuse_default_observability(deployment_mode)).lower()
            == "true"
        )
        phoenix_enabled = os.getenv("ENABLE_PHOENIX", "false").lower() == "true"
        logger.info(
            "Non-UI/CLI mode: Langfuse %s, Phoenix %s (fallback defaults)",
            "enabled" if langfuse_enabled else "disabled",
            "enabled" if phoenix_enabled else "disabled",
        )

    if langfuse_enabled:
        logger.info("Remote observability enabled - configuring Langfuse export")
        if not is_langfuse_available():
            logger.warning(
                "Langfuse is unavailable; continuing with local telemetry only"
            )
        else:
            try:
                setup_langfuse_connection(logger, deployment_mode)
                setup_langfuse_exporter(telemetry)
            except Exception as error:
                logger.warning(
                    "Unable to configure OTLP exporter; continuing with local telemetry only: %s",
                    error,
                )
            else:
                logger.info(
                    "OTLP exporter configured - traces will be exported to Langfuse"
                )
    else:
        logger.info("Langfuse observability disabled - metrics available locally only")
        logger.debug("Token counting and cost tracking enabled via local telemetry")

    if phoenix_enabled:
        phoenix_host = get_phoenix_host()
        logger.info("Phoenix observability enabled - exporting traces to host %s", phoenix_host)
        if not is_phoenix_available(logger=logger):
            logger.warning(
                "Phoenix is unavailable; continuing with local telemetry only"
            )
        else:
            try:
                setup_phoenix_exporter(telemetry, logger)
            except Exception as error:
                logger.warning(
                    "Unable to configure Phoenix exporter; continuing with local telemetry only: %s",
                    error,
                )
            else:
                logger.info(
                    "Phoenix exporter configured - traces will be exported to Phoenix"
                )
    else:
        logger.debug("Phoenix observability disabled - metrics available locally only")

    return telemetry


def setup_langfuse_connection(logger, deployment_mode):
    """Setup Langfuse connection parameters for remote observability."""

    # Use langfuse-web:3000 when in Docker, localhost:3000 otherwise
    default_host = (
        "http://langfuse-web:3000" if is_docker() else "http://localhost:3000"
    )
    host = os.getenv("LANGFUSE_HOST", default_host)
    configure_langfuse_proxy_bypass(langfuse_host=host, logger=logger)
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "cyber-public")
    secret_key = os.getenv("LANGFUSE_SECRET_KEY", "cyber-secret")

    # Create auth token for Langfuse
    auth_token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()

    # Set OpenTelemetry environment variables that Strands SDK will use
    os.environ["OTEL_SERVICE_NAME"] = "cyber-autoagent"
    os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = f"{host}/api/public/otel"
    os.environ["OTEL_EXPORTER_OTLP_HEADERS"] = (
        f"Authorization=Basic {auth_token},x-langfuse-ingestion-version=4"
    )

    logger.info("Langfuse connection configured at %s", host)
    logger.info("OTLP endpoint: %s", os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"])
    logger.info("View traces at %s (login: admin@cyber-autoagent.com/changeme)", host)


# Global flag for interrupt handling
interrupted = False


def signal_handler(signum, frame):  # pylint: disable=unused-argument
    """Handle interrupt signals gracefully"""
    global interrupted
    interrupted = True

    # Determine signal type for appropriate message
    if signum == signal.SIGINT:
        signal_name = "SIGINT (Ctrl+C)"
    elif signum == signal.SIGTSTP:
        signal_name = "SIGTSTP (Ctrl+Z)"
    elif signum == signal.SIGTERM:
        signal_name = "SIGTERM (ESC Kill Switch)"
    else:
        signal_name = f"Signal {signum}"

    print(f"\n\033[93m[!] {signal_name} received. Stopping agent gracefully...\033[0m")

    # For swarm operations, we need to be more forceful
    # Check if we're in a swarm operation by looking at the call stack
    stack = traceback.extract_stack()
    in_swarm = any(
        "swarm" in str(frame_info.filename).lower()
        or "swarm" in str(frame_info.name).lower()
        for frame_info in stack
    )

    if in_swarm:
        print(
            "\033[91m[!] Swarm operation detected - forcing immediate termination\033[0m"
        )

        # Force exit after a short delay to allow cleanup
        def force_exit():
            time.sleep(2)
            print("\033[91m[!] Force terminating swarm operation\033[0m")
            os._exit(1)

        threading.Thread(target=force_exit, daemon=True).start()

    # Raise KeyboardInterrupt to interrupt current operation
    raise KeyboardInterrupt("User interrupted operation")


@dataclass
class AgentRunResult:
    """Terminal state from one agent run loop."""

    reason: str
    message: str = ""
    details: dict[str, Any] | None = None


RECOVERABLE_AGENT_ERRORS = (
    RequestsReadTimeout,
    RequestsConnectionError,
    BotoReadTimeoutError,
    BotoEndpointConnectionError,
    BotoConnectTimeoutError,
    litellm.RateLimitError,
    litellm.ServiceUnavailableError,
)


def is_recoverable_agent_error(error: Exception) -> bool:
    """Return True when the agent can be retried after a provider/network interruption."""
    error_str = str(error).lower()
    return isinstance(error, RECOVERABLE_AGENT_ERRORS) or any(
        marker in error_str
        for marker in [
            "read timed out",
            "readtimeouterror",
            "network connection",
            "ratelimiterror",
            "serviceunavailableerror",
        ]
    )


def process_agent_metrics(callback_handler: Any, result: Any) -> None:
    """Forward Strands result usage metrics to the operation callback handler."""
    if not callback_handler or not hasattr(result, "metrics") or not result.metrics:
        return
    if not hasattr(result.metrics, "accumulated_usage") or not result.metrics.accumulated_usage:
        return

    class MetricsObject:
        def __init__(self, accumulated_usage):
            self.accumulated_usage = accumulated_usage

    callback_handler.process_metrics(MetricsObject(result.metrics.accumulated_usage))


def extract_last_assistant_text(messages: Any) -> str:
    """Return text from the most recent assistant message without tool calls."""

    try:
        reversed_messages = reversed(list(messages or []))
    except TypeError:
        return ""
    for message in reversed_messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        content = message.get("content", []) or []
        if not isinstance(content, list):
            continue
        has_tool_use = any(isinstance(block, dict) and ("toolUse" in block or "tool_use" in block) for block in content)
        if has_tool_use:
            continue
        parts = [block.get("text", "") for block in content if isinstance(block, dict) and isinstance(block.get("text"), str)]
        text = "\n".join(part for part in parts if part).strip()
        if text:
            return text
    return ""


def _tool_count_deltas(callback_handler: Any, baseline: dict[str, int] | None = None) -> dict[str, int]:
    """Return non-negative tool-call counts observed after a run-pass baseline."""

    tool_counts = getattr(callback_handler, "tool_counts", {}) or {}
    baseline = baseline or {}
    return {
        name: max(0, int(count or 0) - int(baseline.get(name, 0) or 0))
        for name, count in tool_counts.items()
    }


def _required_tools_satisfied(
    callback_handler: Any,
    run_policy: AgentRunPolicy,
    baseline: dict[str, int] | None = None,
) -> bool:
    """Return true when this run pass has observed enough required tool calls."""

    tool_counts = _tool_count_deltas(callback_handler, baseline)
    tool_total_count = sum(
        count
        for name, count in tool_counts.items()
        if name not in run_policy.ignored_terminal_tool_names
    )
    if tool_total_count < run_policy.min_tool_calls:
        return False
    matches = (int(tool_counts.get(name, 0) or 0) > 0 for name in run_policy.required_tool_names)
    return any(matches) if run_policy.required_tool_match == "any" else all(matches)


def _successful_required_tools_satisfied(
    callback_handler: Any,
    run_policy: AgentRunPolicy,
    baseline: int,
    completion_baseline: set[tuple[str, str]] | None = None,
) -> bool:
    """Return true when every required tool has a successful controller-observed outcome."""

    if not run_policy.required_tool_names:
        return False
    completions = getattr(callback_handler, "successful_tool_completions", set()) or set()
    successful = {name for name, _tool_use_id in completions - (completion_baseline or set())}
    journal = getattr(callback_handler, "tool_outcome_journal", None)
    if journal is not None and hasattr(journal, "since"):
        successful.update(outcome.tool_name for outcome in journal.since(baseline) if outcome.success)
    if run_policy.required_tool_match == "any":
        return bool(run_policy.required_tool_names & successful)
    return run_policy.required_tool_names.issubset(successful)


def _run_policy_allows_terminal_text(
    callback_handler: Any,
    run_policy: AgentRunPolicy,
    actionless_attempt_count: int,
    baseline: dict[str, int] | None = None,
) -> bool:
    """Return true when an actionless turn is a valid final response under policy."""

    if not run_policy.terminal_after_required_tools:
        return False
    if run_policy.require_successful_required_tools:
        return False
    required_tools_satisfied = _required_tools_satisfied(callback_handler, run_policy, baseline)
    if not required_tools_satisfied:
        return False
    if not run_policy.allow_text_final_after_tools:
        return True
    return actionless_attempt_count > run_policy.max_actionless_after_tools


def _invoke_agent_with_turn_limit(agent: Any, message: str | None, max_model_turns: int) -> Any:
    """Pass the SDK turn bound while remaining compatible with simple callable test doubles."""

    try:
        parameters = inspect.signature(agent).parameters.values()
        supports_limits = any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters) or any(
            parameter.name == "limits" for parameter in parameters
        )
    except (TypeError, ValueError):
        supports_limits = True
    if supports_limits:
        return agent(message, limits={"turns": max_model_turns})
    return agent(message)


def run_agent_until_terminal_state(
    *,
    agent: Any,
    callback_handler: Any,
    current_message: str | None,
    initial_prompt: str,
    budget_cfg: BudgetConfig,
    operation_start: float,
    max_duration: int | None,
    logger: Any,
    recoverable_retries: int = 2,
    run_policy: AgentRunPolicy | None = None,
) -> AgentRunResult:
    """Run one agent until it reaches a normal terminal state or raises a fatal failure."""
    run_policy = run_policy or AgentRunPolicy()
    initial_reasoning_retry = 2
    actionless_attempt_count = 0
    agent_call_count = 0
    recoverable_attempt_count = 0
    agent_callback_handler = getattr(agent, "_cyber_callback_handler", None) or callback_handler
    run_tool_count_baseline = dict(getattr(agent_callback_handler, "tool_counts", {}) or {})
    outcome_journal = getattr(agent_callback_handler, "tool_outcome_journal", None)
    outcome_baseline = outcome_journal.snapshot() if outcome_journal is not None else 0
    completion_baseline = set(getattr(agent_callback_handler, "successful_tool_completions", set()) or set())
    terminal_hook = getattr(agent, "_cyber_terminal_tool_hook", None)
    if terminal_hook is not None:
        terminal_hook.configure(run_policy)

    while not interrupted:
        if agent_call_count >= run_policy.max_agent_calls:
            termination_reason = f"Stopped after {agent_call_count} agent calls without reaching the role contract"
            print_status(termination_reason, "WARNING")
            if agent_callback_handler:
                agent_callback_handler.emit_termination("stalled", termination_reason)
            return AgentRunResult("stalled", termination_reason)
        last_tool_call_count = sum(agent_callback_handler.tool_counts.values(), start=0)
        try:
            print_status(
                f"Agent processing: {(current_message or '[resume]')[:100]}",
                "THINKING",
            )
            logger.debug("Agent processing: %s", current_message)

            try:
                iter(getattr(agent, "messages", []))
            except TypeError:
                agent.messages = []
            _ensure_prompt_within_budget(agent)

            agent_call_count += 1
            result = _invoke_agent_with_turn_limit(agent, current_message, run_policy.max_model_turns)
            recoverable_attempt_count = 0

            logger.debug("Agent result: %r", result)
            process_agent_metrics(agent_callback_handler, result)

            recovery_state = getattr(result, "state", {})
            exhaustion = recovery_state.get("tool_recovery_exhausted") if isinstance(recovery_state, dict) else None
            if isinstance(exhaustion, dict):
                return AgentRunResult(
                    "tool_recovery_exhausted", "Tool recovery exhausted; controller disposition required",
                    details=dict(exhaustion),
                )

            result_state = getattr(result, "state", {})
            policy_terminal = result_state.get(POLICY_TERMINAL_STATE_KEY) if isinstance(result_state, dict) else None
            terminal_reason = (
                policy_terminal.get("reason") if isinstance(policy_terminal, dict)
                else run_policy.terminal_check() if run_policy.terminal_check is not None else None
            )
            if terminal_reason:
                return AgentRunResult(
                    terminal_reason,
                    run_policy.terminal_message if terminal_reason == run_policy.terminal_reason else terminal_reason,
                    details=policy_terminal if isinstance(policy_terminal, dict) else None,
                )
            terminal_tool_completed = (
                result_state.get(TERMINAL_TOOL_COMPLETED_STATE_KEY)
                if isinstance(result_state, dict)
                else None
            )
            if run_policy.require_successful_required_tools and isinstance(terminal_tool_completed, dict):
                completed_tool = str(terminal_tool_completed.get("tool_name", ""))
                if completed_tool in run_policy.required_tool_names:
                    return AgentRunResult(run_policy.terminal_reason, run_policy.terminal_message)
            if (
                run_policy.require_successful_required_tools
                and run_policy.terminal_after_required_tools
                and run_policy.terminal_check is None
                and _successful_required_tools_satisfied(
                    agent_callback_handler, run_policy, outcome_baseline, completion_baseline
                )
            ):
                return AgentRunResult(run_policy.terminal_reason, run_policy.terminal_message)
            stop_reason = str(getattr(result, "stop_reason", "") or "")
            if stop_reason.startswith("limit_"):
                termination_reason = f"Agent stopped at its configured SDK limit: {stop_reason}"
                print_status(termination_reason, "WARNING")
                if agent_callback_handler:
                    agent_callback_handler.emit_termination("stalled", termination_reason)
                return AgentRunResult("stalled", termination_reason)
            terminal_tool_rejected = (
                result_state.get(TERMINAL_TOOL_REJECTED_STATE_KEY)
                if isinstance(result_state, dict)
                else None
            )
            if isinstance(terminal_tool_rejected, dict):
                return AgentRunResult(
                    "required_tool_rejected",
                    str(terminal_tool_rejected.get("error") or "Required tool call was rejected"),
                )
            repeated_tool_loop = (
                result_state.get(REPEATED_TOOL_LOOP_STATE_KEY)
                if isinstance(result_state, dict)
                else None
            )
            if isinstance(repeated_tool_loop, dict):
                tool_name = str(repeated_tool_loop.get("tool_name", "unknown"))
                repeat_count = int(repeated_tool_loop.get("repeat_count", 0) or 0)
                cycle_length = int(repeated_tool_loop.get("cycle_length", 1) or 1)
                result_reused = repeated_tool_loop.get("result_reused", True) is not False
                if cycle_length > 1:
                    raw_tool_names = repeated_tool_loop.get("tool_names", [])
                    tool_names = list(dict.fromkeys(
                        str(item) for item in raw_tool_names if str(item).strip()
                    )) if isinstance(raw_tool_names, list) else []
                    tool_summary = f" involving {', '.join(tool_names)}" if tool_names else ""
                    reuse_summary = (
                        "matching completed results were reused"
                        if result_reused
                        else "no reusable completed result was available"
                    )
                    message = (
                        f"Stopped agent after {repeat_count} repetitions of a {cycle_length}-call tool cycle"
                        f"{tool_summary}; {reuse_summary}."
                    )
                else:
                    reuse_summary = (
                        "the latest completed result was reused"
                        if result_reused
                        else "no reusable completed result was available"
                    )
                    message = (
                        f"Stopped agent after {repeat_count} consecutive identical calls to {tool_name}; "
                        f"{reuse_summary}."
                    )
                logger.warning(message)
                return AgentRunResult(
                    "repeated_tool_loop",
                    message,
                    details=dict(repeated_tool_loop),
                )

            tool_total_count = sum(agent_callback_handler.tool_counts.values())
            if tool_total_count > last_tool_call_count:
                actionless_attempt_count = 0
            else:
                actionless_attempt_count += 1
                logger.debug(
                    "Agent returned without new tool calls, actionless_count=%d, tool_total_count=%d",
                    actionless_attempt_count,
                    tool_total_count,
                )

            run_tool_deltas = _tool_count_deltas(agent_callback_handler, run_tool_count_baseline)
            run_tool_total = sum(
                count
                for name, count in run_tool_deltas.items()
                if name not in run_policy.ignored_terminal_tool_names
            )
            if run_policy.max_tool_calls and run_tool_total >= run_policy.max_tool_calls:
                return AgentRunResult(
                    "tool_limit_exhausted", "Tool-call limit exhausted before completion",
                    details={"tool_calls": run_tool_total, "limit": run_policy.max_tool_calls},
                )

            if _run_policy_allows_terminal_text(
                agent_callback_handler,
                run_policy,
                actionless_attempt_count,
                run_tool_count_baseline,
            ):
                return AgentRunResult(run_policy.terminal_reason, run_policy.terminal_message)

            if agent_callback_handler and agent_callback_handler.should_stop():
                if agent_callback_handler.has_reached_limit():
                    print_status("Budget limit reached - terminating", "SUCCESS")
                    raise BudgetLimitReached("Budget limit reached")
                return AgentRunResult("callback_stop", "Callback requested stop")

            if actionless_attempt_count >= run_policy.max_actionless_calls:
                termination_reason = f"No actions taken after {actionless_attempt_count} attempts"
                if run_policy.required_tool_names or run_policy.min_tool_calls > 0:
                    print_status(termination_reason, "WARNING")
                    if agent_callback_handler:
                        agent_callback_handler.emit_termination("stalled", termination_reason)
                    return AgentRunResult(
                        "stalled",
                        termination_reason,
                        details={"tool_call_counts": dict(run_tool_deltas)},
                    )
                print_status("No actions taken - completing", "SUCCESS")
                return AgentRunResult("no_actions", termination_reason)

            if sum(run_tool_deltas.values()) == 0:
                if initial_reasoning_retry <= 0:
                    print_status("No actions taken - completing", "SUCCESS")
                    return AgentRunResult("no_actions", "No actions taken")
                initial_reasoning_retry -= 1

            elapsed = time.time() - operation_start
            if max_duration is not None and elapsed >= float(max_duration) * 60.0:
                logger.info("Duration budget reached (elapsed=%ss)", int(elapsed))
                raise BudgetLimitReached("Duration budget reached")

            current_message = None

            if actionless_attempt_count > 0:
                current_message = ""
                if actionless_attempt_count == 1:
                    logger.warning(
                        "Attempting to redirect model to emit valid tool calls because no tool calls were detected "
                        "in last execution loop."
                    )

                    while len(agent.messages) > 3:
                        tool_block_count = 0
                        for block in agent.messages[-1].get("content", []):
                            if not isinstance(block, dict):
                                continue
                            if "toolUse" in block or "toolResult" in block:
                                tool_block_count += 1
                        if tool_block_count == 0:
                            agent.messages.pop()
                        else:
                            break

                    required_tools = (" or " if run_policy.required_tool_match == "any" else ", ").join(
                        sorted(run_policy.required_tool_names)
                    )
                    if run_policy.actionless_mode == "task_progress":
                        completion_instruction = (
                            f"Treat the required completion tool(s) ({required_tools}) as completion conditions, not "
                            "necessarily the next action. Use them only after their prerequisite work and evidence "
                            "are complete."
                            if required_tools
                            else "Follow the controller's recovery guidance and stay within the assigned task."
                        )
                        current_message += (
                            "**MANDATORY ACTION**: Continue the assigned task under its run policy. "
                            "Call the next registered tool needed to satisfy an unmet acceptance criterion and "
                            f"create durable evidence. {completion_instruction} "
                            "Do not respond with analysis or a plan."
                        )
                    elif required_tools and not run_policy.allow_text_final_after_tools:
                        current_message += (
                            "**MANDATORY ACTION**: A text-only response cannot complete this role. "
                            f"Call {required_tools} now using its registered schema. "
                            "Do not call any tool that is not registered for this role."
                        )
                    else:
                        current_message += (
                            "**MANDATORY ACTION**: Call an available tool now to make concrete progress. "
                            "Do not respond with analysis or a plan."
                        )
                else:
                    logger.warning(
                        "Attempting to redirect model again because no tool calls were detected in last execution loop."
                    )
                    if run_policy.actionless_mode == "task_progress":
                        required_tools = (" or " if run_policy.required_tool_match == "any" else ", ").join(
                            sorted(run_policy.required_tool_names)
                        )
                        completion_instruction = (
                            f"Use the required completion tool(s) ({required_tools}) only when their prerequisites "
                            "are complete."
                            if required_tools
                            else "Follow the controller's recovery guidance and stay within the assigned task."
                        )
                        current_message += (
                            "**MANDATORY ACTION**: Resume the same assigned task and call the next registered tool "
                            "that addresses its unmet acceptance criteria. Preserve completed work and durable "
                            f"evidence. {completion_instruction} Do not provide more analysis."
                        )
                    elif not run_policy.allow_text_final_after_tools:
                        required_tools = (" or " if run_policy.required_tool_match == "any" else ", ").join(
                            sorted(run_policy.required_tool_names)
                        ) or "an available tool"
                        current_message += (
                            "**MANDATORY ACTION**: A text-only response cannot complete this role. "
                            f"Call {required_tools} now using its registered schema. Do not provide more analysis."
                        )
                    else:
                        current_message += (
                            "**MANDATORY ACTION**: Continue only the assigned workflow role and make progress now. "
                            "Call an available tool if tool progress is required; otherwise provide the final answer "
                            "for this role."
                        )

        except StopIteration as error:
            logger.debug("Agent cycle completed: %s", str(error))
            if agent_callback_handler and agent_callback_handler.has_reached_limit():
                print_status("Step limit reached", "SUCCESS")
                raise BudgetLimitReached("Step limit reached")

        except Exception as error:
            error_str = str(error).lower()
            if isinstance(error, MaxTokensReachedException) or "maxtokensreached" in error_str or "max_tokens" in error_str:
                raise
            if isinstance(error, BudgetLimitReached) or "budget limit" in error_str:
                raise BudgetLimitReached(str(error))
            if is_recoverable_agent_error(error):
                recoverable_attempt_count += 1
                logger.debug("Recoverable provider/network exception", exc_info=error)
                if recoverable_attempt_count <= recoverable_retries:
                    print_status(
                        f"Network/provider timeout - retrying ({recoverable_attempt_count}/{recoverable_retries})",
                        "WARNING",
                    )
                    time.sleep(min(2 ** recoverable_attempt_count, 10))
                    continue

                print_status("Network/provider timeout - generating final report", "WARNING")
                if agent_callback_handler:
                    agent_callback_handler.emit_termination(
                        "network_timeout",
                        "Provider/network timeout detected. Switching to final report.",
                    )
                return AgentRunResult("network_timeout", "Provider/network timeout detected")
            raise

    return AgentRunResult("interrupted", "")


def run_workflow_agent_with_max_token_recovery(
    *,
    agent: Any,
    prompt: str,
    run_policy: AgentRunPolicy | None,
    callback_handler: Any,
    initial_prompt: str,
    budget_cfg: BudgetConfig,
    operation_start: float,
    max_duration: int | None,
    logger: Any,
) -> AgentRunResult:
    """Run a workflow role with one safe, controller-directed executor recovery."""

    current_prompt = prompt
    current_run_policy = run_policy
    max_token_recovery_attempts = 0
    pending_reasoning_repair: tuple[str, str, str] | None = None
    recovery_tokens: int | None = None

    while True:
        try:
            from modules.config.models.invocation import model_output_budget

            role = str(getattr(agent, "_cyber_agent_type", "task_executor"))
            scope = model_output_budget(role, recovery_tokens) if recovery_tokens is not None else nullcontext()
            with scope:
                result = run_agent_until_terminal_state(
                    agent=agent,
                    callback_handler=callback_handler,
                    current_message=current_prompt,
                    initial_prompt=initial_prompt,
                    budget_cfg=budget_cfg,
                    operation_start=operation_start,
                    max_duration=max_duration,
                    logger=logger,
                    run_policy=current_run_policy,
                )
            # If we had a pending reasoning repair and recovery succeeded, lock in the permanent promotion
            if pending_reasoning_repair:
                rep_role, rep_level, rep_reason = pending_reasoning_repair
                from modules.config.models.agent_profiles import (
                    get_agent_settings_registry,
                )
                get_agent_settings_registry().apply_reasoning_repair(rep_role, rep_level, rep_reason, permanent=True)
                pending_reasoning_repair = None

            return result
        except MaxTokensReachedException as error:
            sanitize_sdk_error(error)
            from modules.config.models.agent_profiles import (
                ReasoningLevel,
                get_agent_settings_registry,
                mutate_agent_model_max_tokens,
                mutate_agent_model_reasoning,
            )
            registry = get_agent_settings_registry()
            role = str(getattr(agent, "_cyber_agent_type", "task_executor"))
            current_settings = registry.get_settings(role)
            classification, removed = classify_and_discard_max_token_output(
                agent, active_reasoning_level=current_settings.reasoning_level.value
            )
            error.max_token_classification = classification
            repeated_pattern = is_repeated_max_token_pattern(agent, classification)
            output_limit = getattr(getattr(agent, "model", None), "_output_tokens", None)
            can_retry = max_token_recovery_attempts < 1 and not repeated_pattern
            logger.warning(
                "MAX_TOKEN_RECOVERY role=%s classification=%s repetition_ratio=%.3f "
                "discarded_tokens=%s partial_removed=%s output_limit=%s attempt=%s "
                "repeated_pattern=%s action=%s",
                role,
                classification.kind,
                classification.repetition_ratio,
                classification.discarded_tokens,
                removed,
                output_limit,
                max_token_recovery_attempts + 1,
                repeated_pattern,
                "retry" if can_retry else "propagate",
            )
            agent_callback = getattr(agent, "_cyber_callback_handler", None) or callback_handler
            if not getattr(error, "_max_token_efficiency_recorded", False):
                record_max_token_exhaustion = getattr(agent_callback, "record_max_token_exhaustion", None)
                if callable(record_max_token_exhaustion):
                    record_max_token_exhaustion(
                        role=role,
                        classification=classification.kind,
                        exhaustion_ordinal=max_token_recovery_attempts + 1,
                        agent=agent,
                    )
                else:
                    record_efficiency_event = getattr(agent_callback, "record_efficiency_event", None)
                    if callable(record_efficiency_event):
                        record_efficiency_event("max_token_exhaustion", agent=agent)
                error._max_token_efficiency_recorded = True
            if not can_retry:
                raise

            # Apply runtime parameter adaptation for retry
            if classification.kind == "reasoning_loop":
                # 1. Reasoning loop repair: retry with reasoning level NONE
                mutate_agent_model_reasoning(agent, ReasoningLevel.NONE)
                registry.apply_reasoning_repair(role, ReasoningLevel.NONE, "reasoning loop retry", permanent=False)
                pending_reasoning_repair = (role, ReasoningLevel.NONE.value, "reasoning loop recovery success")
            elif current_settings.reasoning_level != ReasoningLevel.NONE or classification.is_reasoning_induced:
                # 2. Reasoning-induced max tokens: step down reasoning level to LOW or NONE
                target_level = (
                    ReasoningLevel.LOW
                    if current_settings.reasoning_level
                    in (ReasoningLevel.HIGH, ReasoningLevel.XHIGH, ReasoningLevel.MAX, ReasoningLevel.MEDIUM)
                    else ReasoningLevel.NONE
                )
                mutate_agent_model_reasoning(agent, target_level)
                registry.apply_reasoning_repair(role, target_level, "reasoning max token retry", permanent=False)
                pending_reasoning_repair = (role, target_level.value, "reasoning max token reduction success")
            else:
                # 3. Non-reasoning max token exhaustion: bounded token increase (+2048)
                recovery_tokens = int(getattr(agent.model, "_cyber_preferred_output_tokens", output_limit) or 4096) + 2048
                if not isinstance(getattr(agent.model, "_cyber_preferred_output_tokens", None), int):
                    mutate_agent_model_max_tokens(agent, boost_amount=2048)

            reset_agent_conversation_for_recovery(agent)
            if run_policy is not None:
                current_run_policy = replace(
                    run_policy,
                    max_agent_calls=1,
                    max_model_turns=1,
                    max_tool_calls=1,
                    max_actionless_calls=1,
                    actionless_mode="required_tool",
                )

            journal = getattr(agent_callback, "tool_outcome_journal", None)
            journal_entries = journal.entries() if journal is not None else []
            completed_tools = [outcome.tool_name for outcome in journal_entries if outcome.success]
            completed_outcomes = [
                f"{outcome.tool_name}: {outcome.output_summary[:1000]}"
                for outcome in journal_entries
                if outcome.success
            ][-8:]
            latest_outcome = ""
            if journal_entries:
                latest = journal_entries[-1]
                latest_outcome = f"{latest.tool_name}: {latest.output_summary[:1000]}"
            current_prompt = build_task_executor_max_token_prompt(
                classification,
                completed_tools=completed_tools,
                required_tools=set(run_policy.required_tool_names) if run_policy else set(),
                completed_outcomes=completed_outcomes,
                task_objective=run_policy.recovery_objective if run_policy else "",
                latest_tool_outcome=latest_outcome,
                next_required_action=run_policy.recovery_next_action if run_policy else "",
            )
            max_token_recovery_attempts += 1


def finalize_report_and_evaluation(
    *,
    agent: Any | None,
    callback_handler: Any,
    target: str,
    objective: str,
    module: str,
    logger: Any,
) -> None:
    """Generate final report and evaluation artifacts once."""
    if not callback_handler:
        logger.warning("No callback_handler available for evaluation trigger")
        return
    if getattr(callback_handler, "target_unavailable", False) is True:
        return
    completion_status: dict[str, Any] | None = None
    evaluation_status = "not_run"
    try:
        try:
            plan = get_memory_client(silent=True).get_active_plan()
        except Exception as error:
            logger.warning("Unable to determine workflow completion before report generation: %s", error)
            plan = None
        completion_status = _build_report_completion_status(plan, callback_handler)
        coverage = _workflow_coverage_summary(plan)
        completion_status["workflow_coverage_summary"] = coverage
        termination_emitter = getattr(callback_handler, "emit_operation_terminated", None)
        if callable(termination_emitter):
            termination_emitter(completion_status, coverage)
        else:
            legacy_snapshot = getattr(callback_handler, "emit_model_usage_snapshot", None)
            if callable(legacy_snapshot):
                try:
                    legacy_snapshot()
                except Exception as error:
                    logger.warning("Unable to persist model usage before report generation: %s", error)
        callback_handler.ensure_report_generated(
            agent,
            target,
            objective,
            module,
            completion_status=completion_status,
        )
        logger.info("Triggering evaluation on completion")
        callback_handler.trigger_evaluation_on_completion()
        evaluation_status = "attempted"
    except Exception as error:
        logger.warning("Error in final report/evaluation: %s", error)
    finally:
        try:
            if completion_status is None:
                plan = get_memory_client(silent=True).get_active_plan()
                completion_status = _build_report_completion_status(plan, callback_handler)
                coverage = _workflow_coverage_summary(plan)
                completion_status["workflow_coverage_summary"] = coverage
                termination_emitter = getattr(callback_handler, "emit_operation_terminated", None)
                if callable(termination_emitter):
                    termination_emitter(completion_status, coverage)
                else:
                    legacy_snapshot = getattr(callback_handler, "emit_model_usage_snapshot", None)
                    if callable(legacy_snapshot):
                        try:
                            legacy_snapshot()
                        except Exception as snapshot_error:
                            logger.warning("Unable to persist model usage before report generation: %s", snapshot_error)
            finalization_emitter = getattr(callback_handler, "emit_operation_finalized", None)
            if callable(finalization_emitter):
                finalization_emitter(
                    report_status=getattr(callback_handler, "_report_status", "failed"),
                    evaluation_status=evaluation_status,
                )
            elif (
                completion_status.get("workflow_complete")
                and completion_status.get("termination_reason") == "complete"
            ):
                callback_handler.emit_assessment_complete()
        except Exception as error:
            logger.warning("Unable to emit operation finalization: %s", error)


def _workflow_coverage_summary(plan: Any) -> list[dict[str, Any]]:
    """Build the authoritative terminal coverage view from durable workflow state."""
    if plan is None:
        return []
    phases = getattr(plan, "phases", [])
    if not isinstance(phases, (list, tuple)):
        return []
    try:
        state = get_memory_client(silent=True)
    except Exception:
        return []
    rows = []
    for phase in phases:
        try:
            all_tasks = state.list_tasks(phase=phase.id)
        except Exception:
            all_tasks = []
        archived_replanned_task_count = sum(
            1 for task in all_tasks if str(task.status) == "replanned"
        )
        tasks = current_workflow_tasks(all_tasks)
        counts = Counter(str(task.status) for task in tasks)
        rows.append(
            {
                "phase_id": phase.id,
                "title": phase.title,
                "terminal_status": phase.terminal_status or "unevaluated",
                "task_count": len(tasks),
                "task_status_counts": dict(sorted(counts.items())),
                "archived_replanned_task_count": archived_replanned_task_count,
            }
        )
    return rows


def _build_report_completion_status(plan: Any, callback_handler: Any) -> dict[str, Any]:
    """Describe whether the final report is based on a completed workflow."""
    coordinator = getattr(callback_handler, "coordinator", None)
    termination_source = coordinator or callback_handler
    termination_reason = getattr(termination_source, "termination_reason", None)
    termination_message = getattr(termination_source, "termination_message", None)
    workflow_complete = bool(plan and getattr(plan, "assessment_complete", False))
    assessment_complete = workflow_complete and termination_reason == "complete"
    if assessment_complete:
        incomplete_reason = None
    elif not workflow_complete and termination_reason:
        incomplete_reason = (
            f"Workflow ended with termination_reason={termination_reason!r} before assessment_complete=true."
        )
    elif not workflow_complete:
        incomplete_reason = "Workflow ended before assessment_complete=true."
    else:
        incomplete_reason = (
            f"Workflow reached assessment_complete=true but termination_reason={termination_reason!r}."
        )
    health_snapshot = None
    health_provider = getattr(callback_handler, "operation_health_snapshot", None)
    if callable(health_provider):
        try:
            health_snapshot = health_provider()
        except Exception:
            logging.getLogger(__name__).debug(
                "Unable to include operation health in report completion status",
                exc_info=True,
            )
    return {
        "assessment_complete": assessment_complete,
        "workflow_complete": workflow_complete,
        "termination_reason": termination_reason,
        "termination_message": termination_message,
        "incomplete_reason": incomplete_reason,
        "unresolved_task_count": (
            health_snapshot.get("unresolved_task_count") if isinstance(health_snapshot, dict) else None
        ),
        "incomplete_phase_ids": (
            health_snapshot.get("incomplete_phase_ids") if isinstance(health_snapshot, dict) else []
        ),
    }


def close_log_outputs() -> None:
    """Close intercepted log streams when present."""
    if hasattr(sys.stdout, "close") and hasattr(sys.stdout, "log"):
        with suppress(Exception):
            sys.stdout.close()
    if hasattr(sys.stderr, "close") and hasattr(sys.stderr, "log"):
        with suppress(Exception):
            sys.stderr.close()


def cleanup_operation_resources(
    *,
    agent: Any | None,
    callback_handler: Any,
    args: Any,
    operation_id: str,
    operation_start: float,
    telemetry: Any,
    logger: Any,
    operation_targets: list[OperationTarget] | None = None,
) -> None:
    """Close operation resources and persist final report/evaluation state."""
    browser.close_browser()

    loop = asyncio.new_event_loop()
    loop.run_until_complete(channel_close_all())
    loop.run_until_complete(close_oast_providers())
    loop.close()

    if interrupted:
        ui_mode = os.environ.get("CYBER_UI_MODE", "cli").lower()
        if ui_mode == "react":
            close_log_outputs()
            return
        print_status("Exiting immediately due to interrupt", "WARNING")
        close_log_outputs()
        os._exit(1)

    should_finalize = callback_handler is not None and getattr(callback_handler, "target_unavailable", False) is not True

    if should_finalize:
        finalize_report_and_evaluation(
            agent=agent,
            callback_handler=callback_handler,
            target=args.target,
            objective=args.objective,
            module=args.module,
            logger=logger,
        )

    if agent is not None:
        agent.cleanup()

    should_cleanup = not args.keep_memory and getattr(callback_handler, "target_unavailable", False) is not True

    if should_cleanup:
        try:
            target_values = [
                target.value
                for target in (
                    operation_targets
                    if operation_targets is not None
                    else resolve_operation_targets(args.target, args.objective)
                )
            ]
            logger.debug("Cleaning memory for exact target values: %s", target_values)
            clean_operation_memory(operation_id, target_values)
            logger.info("Memory cleaned up for operation %s", operation_id)
        except Exception as cleanup_error:
            logger.warning("Error cleaning up memory: %s", cleanup_error)
    else:
        logger.debug("Skipping cleanup - memory will be preserved")

    end_time = time.time()
    total_time = end_time - operation_start
    logger.info("Operation %s ended after %.2fs", operation_id, total_time)

    flush_traces(telemetry=telemetry)
    close_log_outputs()


def main():
    """Main execution function"""
    global interrupted

    previous_output_dir = os.environ.get("CYBER_AGENT_OUTPUT_DIR")
    previous_memory_read_only = os.environ.get("CYBER_MEMORY_READ_ONLY")
    previous_logical_target = os.environ.get("CYBER_LOGICAL_TARGET")

    def restore_memory_environment() -> None:
        if previous_output_dir is None:
            os.environ.pop("CYBER_AGENT_OUTPUT_DIR", None)
        else:
            os.environ["CYBER_AGENT_OUTPUT_DIR"] = previous_output_dir
        if previous_memory_read_only is None:
            os.environ.pop("CYBER_MEMORY_READ_ONLY", None)
        else:
            os.environ["CYBER_MEMORY_READ_ONLY"] = previous_memory_read_only
        if previous_logical_target is None:
            os.environ.pop("CYBER_LOGICAL_TARGET", None)
        else:
            os.environ["CYBER_LOGICAL_TARGET"] = previous_logical_target

    # Set up signal handlers for Ctrl+C, Ctrl+Z, and SIGTERM (ESC in UI)
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTSTP, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGUSR1, dumpstacks)

    # Suppress extra debugging from LiteLLM that is printed to stderr
    litellm.suppress_debug_info = True
    #litellm._turn_on_debug()

    # Check for service mode before normal argument parsing to avoid validation issues
    is_service_mode = "--service-mode" in sys.argv

    # Parse command line arguments first to get the confirmations flag
    parser = argparse.ArgumentParser(
        description="Cyber-AutoAgent - Autonomous Cybersecurity Assessment Tool",
        epilog="⚠️ Use only on authorized targets in safe environments ⚠️",
    )
    parser.add_argument(
        "--module",
        type=str,
        default="web",
        help="Security operational plugin to use (e.g., web, web_recon, code_security)",
    )
    parser.add_argument(
        "--ctf",
        action="store_true",
        help="Enable CTF mode (flag capture objective; orthogonal to --module)",
    )
    parser.add_argument(
        "--flag-format",
        dest="flag_format",
        type=str,
        default=None,
        help="Python regular expression a flag must fully match in CTF mode",
    )
    parser.add_argument(
        "--flag-length",
        dest="flag_length",
        type=int,
        default=None,
        help="Exact flag length in characters in CTF mode",
    )
    parser.add_argument(
        "--objective",
        type=str,
        required=not is_service_mode,
        help="Security assessment objective (required unless in service mode)",
    )
    parser.add_argument(
        "--target",
        type=str,
        required=not is_service_mode,
        help="Target system/network to assess (ensure you have permission!)",
    )
    parser.add_argument(
        "--service-mode",
        action="store_true",
        help="Run in service mode for containerized deployments (keeps container alive)",
    )
    # Unified budget flags
    parser.add_argument(
        "--max-duration",
        dest="max_duration",
        type=int,
        default=DEFAULT_MAX_DURATION,
        help="Maximum duration in minutes for the operation",
    )
    parser.add_argument(
        "--max-tokens",
        dest="max_tokens",
        type=int,
        default=None,
        help="Maximum total tokens (input+output+cache) budget",
    )
    parser.add_argument(
        "--max-cost",
        dest="max_cost",
        type=float,
        default=None,
        help="Maximum total cost budget (in provider currency, e.g., USD)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose output with detailed debug logging",
    )
    parser.add_argument(
        "--model",
        type=str,
        help="Model ID to use (defaults configured in defaults.py)",
    )
    parser.add_argument(
        "--region",
        type=str,
        default="us-east-1",
        help="AWS region for Bedrock (default: from AWS_REGION or us-east-1)",
    )
    parser.add_argument(
        "--provider",
        type=str,
        choices=["bedrock", "ollama", "litellm", "gemini"],
        default=os.getenv("CYBER_AGENT_PROVIDER", "bedrock"),
        help="Model provider: 'bedrock' for AWS Bedrock, 'ollama' for local models, 'litellm' for universal access (default: from CYBER_AGENT_PROVIDER or bedrock)",
    )
    parser.add_argument(
        "--confirmations",
        action="store_true",
        help="Enable tool confirmation prompts (default: disabled)",
    )
    parser.add_argument(
        "--memory-mode",
        type=str,
        choices=["shared", "operation"],
        default=os.getenv("CYBER_MEMORY_MODE", "operation"),
        help="Memory query scope: 'operation' isolates the current run; 'shared' includes prior runs for the target",
    )
    parser.add_argument(
        "--keep-memory",
        action="store_true",
        default=True,
        help="Keep memory data after operation completes (default: true)",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        help="Base directory for output artifacts (default: ./outputs)",
    )
    parser.add_argument(
        "--operation-id",
        type=str,
        help="Use a caller-assigned operation ID for an authorized maintenance operation",
    )
    parser.add_argument(
        "--credential-rotation-request",
        type=str,
        help="Opaque claimed credential rotation request ID for a constrained maintenance operation",
    )
    parser.add_argument(
        "--continue",
        dest="cont",
        nargs="?",
        type=str,
        const=True,
        help="Continue last operation or the passed operation",
    )
    parser.add_argument(
        "--reset-failed",
        action="store_true",
        help="Implies --continue; reset partial-failure and blocked tasks and phases before resuming",
    )
    parser.add_argument(
        "--reset-phases",
        type=str,
        help="Implies --continue; archive selected phase tasks and create fresh work (for example: 3,5- or 2-4)",
    )
    parser.add_argument(
        "--report",
        nargs="?",
        type=str,
        const=True,
        help="Generate report (without execution) of the last operation or the passed operation",
    )
    parser.add_argument(
        "--evaluate",
        nargs="?",
        type=str,
        const=True,
        help="Re-run Ragas evaluation without execution or report generation for the last operation or the passed operation",
    )
    parser.add_argument(
        "--eval-rubric",
        action="store_true",
        help="Enable rubric-based evaluation in addition to Ragas metrics",
    )
    parser.add_argument(
        "--mcp-enabled",
        action="store_true",
        help="Enable MCP servers",
    )
    parser.add_argument(
        "--mcp-conns",
        type=str,
        help="Configure MCP servers, requires --mcp-enabled to be applied",
    )
    parser.add_argument(
        "--bug-bounty-header",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help=(
            "Add an HTTP header to mark authorized bug bounty traffic. "
            "May be supplied multiple times, e.g. "
            "--bug-bounty-header X-HackerOne-Research=username "
            "--bug-bounty-header User-Agent=username@wearehackerone.com"
        ),
    )
    parser.add_argument(
        "--heap-monitor",
        action="store_true",
        help="Monitor the heap for usage and trigger dumps when threshold exceeded",
    )
    parser.add_argument(
        "--work-selection",
        dest="work_selection",
        type=str,
        choices=["auto", "coverage", "impact"],
        default=None,
        help=(
            "Next-task selection direction: 'auto' uses coverage until remaining budget "
            "drops below 30 percent, then impact (default); 'coverage' works phases in ascending "
            "order and 'impact' in descending order. Overrides CYBER_WORK_SELECTION"
        ),
    )

    args = parser.parse_args()
    if (args.reset_failed or args.reset_phases) and not args.cont:
        args.cont = True
    if args.credential_rotation_request and not args.operation_id:
        parser.error("--credential-rotation-request requires --operation-id")
    if args.reset_failed and bool(args.report):
        parser.error("--reset-failed cannot be used with --report")
    if args.reset_failed and bool(args.evaluate):
        parser.error("--reset-failed cannot be used with --evaluate")
    if args.reset_phases and bool(args.report):
        parser.error("--reset-phases cannot be used with --report")
    if args.reset_phases and bool(args.evaluate):
        parser.error("--reset-phases cannot be used with --evaluate")
    if args.reset_phases and args.reset_failed:
        parser.error("--reset-phases cannot be used with --reset-failed")
    if args.report and args.evaluate:
        parser.error("--report cannot be used with --evaluate")
    if args.cont and args.evaluate:
        parser.error("--continue cannot be used with --evaluate")
    if args.memory_mode not in {"shared", "operation"}:
        parser.error("CYBER_MEMORY_MODE must be one of: shared, operation")
    if args.work_selection is not None:
        os.environ["CYBER_WORK_SELECTION"] = args.work_selection
    elif os.environ.get("CYBER_WORK_SELECTION", "").strip():
        try:
            normalize_work_selection(
                os.environ["CYBER_WORK_SELECTION"], source="CYBER_WORK_SELECTION",
            )
        except ValueError as error:
            parser.error(str(error))
    if str(args.module or "").strip().lower() == "ctf":
        parser.error("--module ctf is no longer available; use --ctf with a module such as --module web")
    try:
        resolved_flag_format = validate_flag_format(args.flag_format)
        resolved_flag_length = validate_flag_length(args.flag_length)
        env_flag_format = parse_flag_format_env(os.environ.get("CYBER_FLAG_FORMAT"))
        env_flag_length = parse_flag_length_env(os.environ.get("CYBER_FLAG_LENGTH"))
    except ValueError as error:
        parser.error(str(error))
    if args.flag_format is None and env_flag_format is not None:
        resolved_flag_format = env_flag_format
    if args.flag_length is None and env_flag_length is not None:
        resolved_flag_length = env_flag_length
    # Empty/whitespace env values (e.g. Docker Compose `${VAR:-}` forwarding
    # when unset) count as unset. resolved_flag_format/resolved_flag_length
    # already fold in only non-empty CYBER_FLAG_* values, so they cover the
    # flag variables; CYBER_CTF needs the non-empty check here.
    ctf_explicit = (
        bool(args.ctf)
        or bool(os.environ.get("CYBER_CTF", "").strip())
        or resolved_flag_format is not None
        or resolved_flag_length is not None
    )
    args.ctf_mode = bool(args.ctf) or resolve_ctf_mode(None)
    args.flag_format = resolved_flag_format
    args.flag_length = resolved_flag_length
    args._ctf_explicit = ctf_explicit

    if args.heap_monitor or os.getenv("CYBER_HEAP_MONITOR", "").lower() == "true":
        # side effect is the heap monitor starts when imported
        importlib.import_module("src.modules.utils.heap_monitor")

    bug_bounty_headers = {}
    if not args.bug_bounty_header:
        env_headers = os.getenv("CYBER_BUG_BOUNTY_HEADERS")
        if env_headers:
            try:
                parsed_headers = json.loads(env_headers)
            except json.JSONDecodeError as exc:
                parser.error(f"CYBER_BUG_BOUNTY_HEADERS must be valid JSON: {exc}")
            if not isinstance(parsed_headers, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in parsed_headers.items()
            ):
                parser.error("CYBER_BUG_BOUNTY_HEADERS must be a JSON object with string keys and values")
            bug_bounty_headers.update(parsed_headers)

    for header in args.bug_bounty_header:
        if "=" not in header:
            parser.error("--bug-bounty-header must use NAME=VALUE")
        name, value = header.split("=", 1)
        name = name.strip()
        if not name:
            parser.error("--bug-bounty-header name cannot be empty")
        bug_bounty_headers[name] = value

    if args.bug_bounty_header:
        os.environ["CYBER_BUG_BOUNTY_HEADERS"] = json.dumps(bug_bounty_headers)

    if args.cont or args.report or args.evaluate:
        args.memory_mode = "operation"

    ensure_workspace_marker_files()

    # React UI passes the `via environment` sentinel to avoid shell escaping issues.
    # Resolve it before continuation logic classifies generated placeholder objectives.
    env_objective = os.environ.get("CYBER_OBJECTIVE")
    try:
        args.objective = resolve_objective_from_environment(args.objective)
    except ValueError as error:
        parser.error(str(error))

    # Preserve the existing React environment override for callers that do not use the sentinel.
    if env_objective and os.environ.get("CYBER_UI_MODE") == "react":
        args.objective = env_objective

    # Remove common credential forms before the objective reaches logs, plans, or a model. Drafts remain only in
    # process memory until the application database is initialized for this operation below.
    args.objective, objective_credential_drafts = extract_objective_credentials(args.objective)
    try:
        configured_credential_drafts = extract_config_credentials(os.environ.get("CYBER_ASSESSMENT_CREDENTIALS"))
    except ValueError as error:
        parser.error(str(error))

    # Persist provider/model selections to environment for downstream configuration
    if args.provider:
        os.environ["CYBER_AGENT_PROVIDER"] = args.provider
    if args.model:
        os.environ["CYBER_AGENT_LLM_MODEL"] = args.model

    # Handle service mode
    if args.service_mode:
        # If full parameters are provided (common when the app execs into the service
        # container with explicit args/env), auto-run a one-shot assessment instead of idling.
        has_params = bool(args.target and args.objective)
        ui_mode_env = os.environ.get("CYBER_UI_MODE", "").lower()
        auto_run = has_params and ui_mode_env == "react"

        if auto_run:
            print(
                "Service mode detected with parameters - running one-shot assessment."
            )
            # Fall through to normal execution path below
        else:
            print("Starting Cyber-AutoAgent in service mode...")
            print("Container will stay alive and wait for external requests.")

            # Keep the container alive
            try:
                while True:
                    ensure_workspace_marker_files()
                    time.sleep(30)  # Check every 30 seconds
                    # Health check endpoint implementation pending
            except KeyboardInterrupt:
                print("Service mode interrupted. Shutting down...")
                return
            except Exception as e:
                print(f"Service mode error: {e}")
                return

    if not args.confirmations:
        os.environ["BYPASS_TOOL_CONSENT"] = "true"
    else:
        # Remove the variable if confirmations are enabled
        os.environ.pop("BYPASS_TOOL_CONSENT", None)

    os.environ["DEV"] = "true"

    if "OLLAMA_HOST" in os.environ and not os.environ.get("OLLAMA_API_BASE", ""):
        # Set OLLAMA_API_BASE for LiteLLM
        os.environ["OLLAMA_API_BASE"] = os.environ["OLLAMA_HOST"]

    # Provide a safer default for shell command timeouts unless user overrides
    if not os.environ.get("SHELL_DEFAULT_TIMEOUT"):
        # Many external tools (e.g., nmap, curl to slow hosts) can exceed low defaults
        # Use a safer default to reduce spurious timeouts while keeping responsiveness
        os.environ["SHELL_DEFAULT_TIMEOUT"] = "600"

    # Get centralized region configuration if not provided
    if args.region is None:
        config_manager = get_config_manager()
        args.region = config_manager.get_default_region()

    os.environ["AWS_REGION"] = args.region

    # Get configuration from ConfigManager with CLI overrides
    config_manager = get_config_manager()
    config_overrides = {}
    if args.output_dir:
        config_overrides["output_dir"] = args.output_dir
    if args.model:
        config_overrides["model_id"] = args.model
    # MCP overrides
    if args.mcp_enabled:
        config_overrides["mcp_enabled"] = True
    if args.mcp_conns:
        config_overrides["mcp_conns"] = args.mcp_conns

    # Toggle rubric evaluation via CLI flag
    if args.eval_rubric:
        os.environ["EVAL_RUBRIC_ENABLED"] = "true"

    # Operation ID
    target_sanitized = sanitize_target_name(args.target)
    operation_id = None
    if args.operation_id:
        operation_id = args.operation_id
    elif isinstance(args.cont, str) and args.cont:
        operation_id = args.cont
    elif isinstance(args.report, str) and args.report:
        operation_id = args.report
    elif isinstance(args.evaluate, str) and args.evaluate:
        operation_id = args.evaluate
    elif (
        (isinstance(args.cont, bool) and args.cont)
        or (isinstance(args.report, bool) and args.report)
        or (isinstance(args.evaluate, bool) and args.evaluate)
    ):
        # get the last operation
        base_dir = os.path.abspath(
            args.output_dir
            or os.getenv("CYBER_AGENT_OUTPUT_DIR")
            or get_default_base_dir()
        )
        previous_operations = list(filter(
            lambda d: d.is_dir() and d.name.startswith("OP_"),
            os.scandir(os.path.join(base_dir, target_sanitized))))
        previous_operations.sort(key=lambda e: e.name, reverse=True)
        if previous_operations:
            operation_id = previous_operations[0].name

    if operation_id is None:
        operation_id = f"OP_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

    config_overrides["operation_id"] = operation_id
    config_overrides["target_name"] = args.target

    # Expose operation ID to tools via environment for consistent evidence tagging
    os.environ["CYBER_OPERATION_ID"] = operation_id
    os.environ["CYBER_LOGICAL_TARGET"] = args.target
    if args.credential_rotation_request:
        os.environ["CYBER_CREDENTIAL_ROTATION_REQUEST"] = args.credential_rotation_request

    server_config = config_manager.get_server_config(args.provider, **config_overrides)

    # Keep memory and plan storage aligned with the output path selected by the CLI.
    os.environ["CYBER_AGENT_OUTPUT_DIR"] = server_config.output.base_dir
    if args.report or args.evaluate:
        os.environ["CYBER_MEMORY_READ_ONLY"] = "true"
    else:
        os.environ.pop("CYBER_MEMORY_READ_ONLY", None)

    os.environ["CYBER_MEMORY_MODE"] = args.memory_mode
    os.environ["CYBER_AGENT_EMBEDDING_MODEL"] = server_config.embedding.model_id

    mcp_config = config_manager.get_mcp_config(args.provider, **config_overrides)
    if mcp_config.enabled:
        mcp_connections = list(filter(lambda c: '*' in c.plugins or args.module in c.plugins, mcp_config.connections))
    else:
        mcp_connections = []

    # Initialize logger using unified output system
    log_path = get_output_path(
        sanitize_target_name(args.target),
        operation_id,
        "",
        server_config.output.base_dir,
    )
    log_file = os.path.join(log_path, "cyber_operations.log")

    ensure_proxy_variables()

    # Enable verbose logging in React mode to capture debug information
    ui_mode = os.environ.get("CYBER_UI_MODE", "cli").lower()
    verbose_mode = bool(
        args.verbose
        or ui_mode == "react"
        or os.environ.get("CYBER_DEBUG", "").lower() == "true"
    )
    logger = setup_logging(log_file=log_file, verbose=verbose_mode)
    configure_proxy_ca_certificates(logger=logger)

    if getattr(args, "_ctf_explicit", False):
        try:
            ctf_store = create_application_store(
                get_application_database_path({"output_dir": server_config.output.base_dir}),
                logical_target=args.target,
            )
            if args.cont or args.report or args.evaluate:
                # Continuation: fields the caller did not supply (no CLI
                # flag and no CYBER_FLAG_* env value) inherit the persisted
                # configuration instead of erasing it with None.
                persisted = ctf_store.get_operation_ctf_config(operation_id)
                if isinstance(persisted, dict):
                    # args.flag_format/args.flag_length are already None when
                    # neither a CLI flag nor a non-empty env value supplied
                    # them; the non-empty env checks keep present-but-empty
                    # (Docker Compose `${VAR:-}`) values from blocking inheritance.
                    if args.flag_format is None and not os.environ.get("CYBER_FLAG_FORMAT", "").strip():
                        args.flag_format = persisted.get("flag_format")
                    if args.flag_length is None and not os.environ.get("CYBER_FLAG_LENGTH", "").strip():
                        args.flag_length = persisted.get("flag_length")
                    if (
                        not args.ctf
                        and not os.environ.get("CYBER_CTF", "").strip()
                        and persisted.get("ctf_mode")
                    ):
                        args.ctf_mode = True
            ctf_store.set_operation_ctf_config(
                operation_id,
                ctf_mode=bool(args.ctf_mode),
                flag_format=args.flag_format,
                flag_length=args.flag_length,
            )
        except Exception as error:
            logger.warning("Unable to persist CTF configuration for operation %s: %s", operation_id, error)
    elif args.cont or args.report or args.evaluate:
        # Continuation: inherit persisted CTF mode so tools/prompts stay consistent.
        try:
            ctf_store = create_application_store(
                get_application_database_path({"output_dir": server_config.output.base_dir}),
                logical_target=args.target,
            )
            persisted = ctf_store.get_operation_ctf_config(operation_id)
            if isinstance(persisted, dict) and persisted.get("ctf_mode"):
                args.ctf_mode = True
                args.flag_format = persisted.get("flag_format")
                args.flag_length = persisted.get("flag_length")
        except Exception:
            pass


    continuation_requested = bool(args.cont) and not bool(args.report)
    if continuation_requested:
        args.objective, restored_targets = restore_continuation_state(
            output_dir=server_config.output.base_dir,
            logical_target=args.target,
            operation_id=operation_id,
            incoming_objective=args.objective,
            module=args.module,
            continuation_requested=True,
            logger=logger,
        )
    else:
        restored_targets = None

    if args.report or args.evaluate:
        try:
            require_existing_operation(
                output_dir=server_config.output.base_dir,
                logical_target=args.target,
                operation_id=operation_id,
            )
        except FileNotFoundError as error:
            mode = "Evaluation-only" if args.evaluate else "Report-only"
            logger.error("%s operation data is unavailable: %s", mode, error)
            print_status(f"{mode} operation data is unavailable: {error}", "ERROR")
            restore_memory_environment()
            raise SystemExit(2) from error

    if args.evaluate:
        success = rerun_operation_evaluation(
            output_dir=server_config.output.base_dir,
            logical_target=args.target,
            operation_id=operation_id,
            emitter=get_emitter(operation_id=operation_id),
            logger=logger,
        )
        restore_memory_environment()
        if not success:
            raise SystemExit(1)
        return

    operation_targets: list[OperationTarget] = []
    if not bool(args.report):
        operation_targets, preflight_results = run_target_preflight(
            logical_target=args.target,
            objective=args.objective,
            operation_id=operation_id,
            logger=logger,
            targets=restored_targets,
        )
        try:
            preflight_store = create_application_store(
                get_application_database_path(
                    {
                        "output_dir": server_config.output.base_dir,
                    }
                ),
                logical_target=args.target,
            )
            preflight_store.store_preflight_results(
                operation_id,
                [result.to_record() for result in preflight_results],
            )
        except Exception:
            restore_memory_environment()
            raise
        failed_preflight = [result for result in preflight_results if result.status == "fail"]
        if failed_preflight:
            failure_summary = "; ".join(
                f"{result.target}: {result.reason}" for result in failed_preflight
            )
            print_status(f"Target preflight failed: {failure_summary}", "ERROR")
            restore_memory_environment()
            raise SystemExit(2)

    if args.reset_failed:
        task_count, phase_count = reset_continuation_failed_work(
            output_dir=server_config.output.base_dir,
            logical_target=args.target,
            operation_id=operation_id,
            logger=logger,
        )
        print_status(
            (
                f"Reset {task_count} failed task(s) across {phase_count} phase(s) for continuation"
                if task_count or phase_count
                else "No failed work required reset for continuation"
            ),
            "SUCCESS",
        )
    elif args.reset_phases:
        task_count, selected_phase_ids = reset_continuation_phases(
            output_dir=server_config.output.base_dir,
            logical_target=args.target,
            operation_id=operation_id,
            phase_selector=args.reset_phases,
            logger=logger,
        )
        print_status(
            f"Reset phase(s) {', '.join(str(phase_id) for phase_id in selected_phase_ids)} "
            f"and archived {task_count} task(s) for fresh work",
            "SUCCESS",
        )

    latest_pointer = update_latest_output_pointer(
        target_sanitized,
        operation_id,
        server_config.output.base_dir,
    )
    if latest_pointer.success:
        logger.info(
            "Latest output pointer updated: %s (%s)",
            latest_pointer.pointer_path,
            latest_pointer.mode,
        )
    else:
        logger.warning(
            "Latest output pointer not updated: %s",
            latest_pointer.message,
        )

    # Setup telemetry (always enabled for token counting) and observability (deployment-aware)
    telemetry = setup_telemetry(logger)

    # Configure SDK logging based on verbose mode
    from modules.config.system.logger import configure_sdk_logging
    configure_sdk_logging(enable_debug=verbose_mode)

    # Suppress benign OpenTelemetry context cleanup errors that occur during normal operation
    # These happen when async generators are terminated and don't affect functionality
    import logging as stdlib_logging

    otel_logger = stdlib_logging.getLogger("opentelemetry.context")
    otel_logger.setLevel(stdlib_logging.CRITICAL)

    # Register cleanup function to properly close log files
    def cleanup_logging():
        """Ensure log files are properly closed on exit"""
        try:
            # Write session end marker before closing (skip in React mode)
            if os.environ.get("CYBER_UI_MODE", "cli").lower() != "react":
                width = get_terminal_width()
                print("\n" + "=" * width)
                print(
                    f"CYBER-AUTOAGENT SESSION ENDED: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                )
                print("=" * width + "\n")
        except Exception:
            pass

        if hasattr(sys.stdout, "close") and callable(sys.stdout.close):
            with suppress(Exception):
                sys.stdout.close()
        if hasattr(sys.stderr, "close") and callable(sys.stderr.close):
            with suppress(Exception):
                sys.stderr.close()

    atexit.register(cleanup_logging)

    # Configure rate limiting
    configure_model_rate_limits(provider=config_manager.get_provider())

    if os.environ.get("CYBERAGENT_NO_BANNER", "").lower() not in ("1", "true", "yes"):
        print_banner()

        # Safety warning (only show with banner)
        print_section(
            "⚠️  SAFETY WARNING",
            f"""
{Colors.RED}{Colors.BOLD}EXPERIMENTAL SOFTWARE - AUTHORIZED USE ONLY{Colors.RESET}

• This tool is for {Colors.BOLD}authorized security testing only{Colors.RESET}
• Use only in {Colors.BOLD}safe, sandboxed environments{Colors.RESET}
• Ensure you have {Colors.BOLD}explicit written permission{Colors.RESET} for target testing
• Users are {Colors.BOLD}fully responsible{Colors.RESET} for compliance with applicable laws
• Misuse may result in {Colors.BOLD}legal consequences{Colors.RESET}

{Colors.GREEN}✓{Colors.RESET} I understand and accept these terms before proceeding.
""",
            Colors.RED,
            "⚠️",
        )

    # Auto-setup and environment discovery
    available_tools = auto_setup()

    logger.info("Operation %s initiated", operation_id)
    logger.info("Objective: %s", args.objective)
    logger.info("Target: %s", args.target)
    logger.info(
        "Budget: duration=%sm, tokens=%s, cost=%s",
        str(args.max_duration) if args.max_duration is not None else "unset",
        str(args.max_tokens) if args.max_tokens is not None else "unset",
        str(args.max_cost) if args.max_cost is not None else "unset",
    )
    logger.info("Provider: %s", args.provider)
    logger.info("Model: %s", server_config.llm.model_id)
    logger.info("Temperature: %s", server_config.llm.temperature)
    # FIXME: set server_config.llm.max_tokens earlier, this isn't the real max tokens
    logger.info("Max tokens: %d", server_config.llm.max_tokens)
    if server_config.llm.top_p is not None:
        logger.info("Top P: %s", server_config.llm.top_p)

    # Log extended parameters from environment (model-agnostic)
    thinking_budget = os.getenv("THINKING_BUDGET")
    reasoning_effort = os.getenv("REASONING_EFFORT")
    max_completion = os.getenv("MAX_COMPLETION_TOKENS")

    if thinking_budget:
        logger.info("Thinking budget: %s", thinking_budget)
    if reasoning_effort:
        logger.info("Reasoning effort: %s", reasoning_effort)
    if max_completion:
        logger.info("Max completion tokens: %s", max_completion)

    # Display operation details with unified output information
    output_base_path = get_output_path(
        target_sanitized, operation_id, "", server_config.output.base_dir
    )
    # Keep relative tool paths inside the operation workspace.
    os.makedirs(output_base_path, exist_ok=True, mode=0o775)
    os.chdir(output_base_path)

    # Prepare path display based on environment
    if is_docker():
        output_path_display = f"{output_base_path}\n{Colors.BOLD}Host Path:{Colors.RESET}     {output_base_path.replace('/app/outputs', './outputs')}"
    else:
        output_path_display = output_base_path

    if os.environ.get("CYBER_UI_MODE", "cli").lower() != "react":
        print_section(
            "MISSION PARAMETERS",
            f"""
{Colors.BOLD}Operation ID:{Colors.RESET} {Colors.CYAN}{operation_id}{Colors.RESET}
{Colors.BOLD}Objective:{Colors.RESET}    {Colors.YELLOW}{args.objective}{Colors.RESET}
{Colors.BOLD}Target:{Colors.RESET}       {Colors.RED}{args.target}{Colors.RESET} (sanitized: {target_sanitized})
{Colors.BOLD}Budget:{Colors.RESET}        duration={args.max_duration}m, tokens={args.max_tokens or '—'}, cost={args.max_cost or '—'}
{Colors.BOLD}Environment:{Colors.RESET} {len(available_tools)} existing cyber tools available
{Colors.BOLD}MCP:{Colors.RESET}          {len(mcp_connections)} server(s) available
{Colors.BOLD}Output Path:{Colors.RESET}  {output_path_display}
""",
            Colors.CYAN,
            "🎯",
        )

    # Initialize timing
    operation_start = time.time()
    callback_handler: AgentEventHandler | None = None
    agent = None

    print(f"\n{Colors.DIM}{'─' * 80}{Colors.RESET}\n")

    try:
        # Initial user message to start the agent
        initial_prompt = f"Conduct security assessment of {args.target} for: {args.objective}"

        # Expose at module level for tests patching cyberautoagent.get_initial_prompt
        globals()["get_initial_prompt"] = lambda: initial_prompt

        print_status("Cyber-AutoAgent online and starting", "SUCCESS")

        budget_cfg = BudgetConfig(
            max_duration_minutes=int(args.max_duration) if args.max_duration is not None else 0,
            max_tokens=int(args.max_tokens) if args.max_tokens is not None else None,
            max_cost=float(args.max_cost) if args.max_cost is not None else None,
        )

        # Create agent
        logger.info(
            "Creating agent with budget: duration=%sm, tokens=%s, cost=%s",
            budget_cfg.max_duration_minutes,
            budget_cfg.max_tokens if budget_cfg.max_tokens is not None else "—",
            budget_cfg.max_cost if budget_cfg.max_cost is not None else "—",
        )
        config = AgentConfig(
            target=args.target,
            objective=args.objective,
            budget=budget_cfg,
            available_tools=available_tools,
            op_id=operation_id,
            model_id=args.model,
            region_name=args.region,
            provider=args.provider,
            memory_mode=args.memory_mode,
            operation_mode=(
                "report_only"
                if args.report
                else "continuation_reset_failed"
                if args.reset_failed
                else "continuation_reset_phases"
                if args.reset_phases
                else "continuation"
                if args.cont
                else "execution"
            ),
            module=args.module,
            ctf_mode=bool(getattr(args, "ctf_mode", False)),
            flag_format=getattr(args, "flag_format", None),
            flag_length=getattr(args, "flag_length", None),
            bug_bounty_headers=bug_bounty_headers,
            mcp_connections=mcp_connections,
        )
        runtime_resources = create_agent_runtime_resources(
            target=args.target,
            objective=args.objective,
            config=config,
        )
        callback_handler = runtime_resources.callback_handler
        resolved_credential_target = operation_targets[0].value if len(operation_targets) == 1 else None
        for draft in [*objective_credential_drafts, *configured_credential_drafts]:
            try:
                credential_type = str(draft["credential_type"])
                credential_target = draft.get("target") or resolved_credential_target
                credential_target = resolve_credential_target_for_operation(
                    credential_type,
                    credential_target,
                    operation_targets,
                )
                store_user_credential(
                    operation_id=operation_id,
                    credential_type=credential_type,
                    target=credential_target,
                    role=draft.get("role"),
                    values=dict(draft["values"]),
                    operation_scope=draft.get("operation_scope"),
                    account_label=draft.get("account_label"),
                    tenant_label=draft.get("tenant_label"),
                )
            except (TypeError, ValueError) as error:
                logger.warning("Could not store a credential configuration draft: %s", error)

        if not bool(args.report):
            def run_workflow_agent(
                agent: Any,
                prompt: str,
                run_policy: AgentRunPolicy | None,
            ) -> tuple[AgentRunResult, str]:
                """Run one workflow pass while preserving its structured terminal result."""

                try:
                    message_start = len(agent.messages)
                except (AttributeError, TypeError):
                    message_start = 0
                result = run_workflow_agent_with_max_token_recovery(
                    agent=agent,
                    prompt=prompt,
                    run_policy=run_policy,
                    callback_handler=callback_handler,
                    initial_prompt=initial_prompt,
                    budget_cfg=budget_cfg,
                    operation_start=operation_start,
                    max_duration=args.max_duration,
                    logger=logger,
                )
                try:
                    current_pass_messages = list(agent.messages)[message_start:]
                except (AttributeError, TypeError):
                    current_pass_messages = []
                assistant_text = extract_last_assistant_text(current_pass_messages)
                if assistant_text:
                    return result, assistant_text
                if run_policy and result.reason == run_policy.terminal_reason:
                    return result, ""
                return result, result.message or result.reason

            def workflow_work_runner(
                role: str,
                prompt: str,
                tools: list[Any],
                system_prompt: str,
                run_policy: AgentRunPolicy | None = None,
            ) -> str | AgentRunResult:
                agent = create_agent(
                    target=args.target,
                    objective=args.objective,
                    config=config,
                    runtime_resources=runtime_resources,
                    system_prompt=system_prompt,
                    tools=tools,
                    name=f"Cyber-AutoAgent {operation_id} {role}",
                    agent_type=role,
                    include_tool_catalog=role != "task_creator",
                )
                try:
                    run_result, worker_text = run_workflow_agent(agent, prompt, run_policy)
                    return run_result if role == "authentication_agent" else worker_text
                finally:
                    try:
                        agent.cleanup()
                    except Exception as error:
                        logger.warning("Unable to clean up role agent %s: %s", role, error)

            @contextmanager
            def workflow_executor_session(role: str, tools: list[Any], system_prompt: str):
                with production_executor_session(
                    runtime=runtime_resources, role=role, tools=tools, system_prompt=system_prompt,
                    config=config, target=args.target, objective=args.objective, operation_id=operation_id,
                    create_agent=create_agent, invoke=run_workflow_agent,
                    recovery_guidance=lambda hook: _recovery_guidance_with_failed_command_help(
                        hook, config.available_tools or [],
                    ), logger=logger,
                ) as runner:
                    yield runner

            workflow = MultiAgentWorkflowController(
                runtime=runtime_resources,
                budget=budget_cfg,
                work_runner=workflow_work_runner,
                executor_session_factory=workflow_executor_session,
                operation_targets=operation_targets,
                work_selection=args.work_selection,
                ctf_mode=bool(getattr(args, "ctf_mode", False)),
                flag_format=getattr(args, "flag_format", None),
                flag_length=getattr(args, "flag_length", None),
            )

            try:
                interrupted_tasks = set()

                def target_suspect():
                    interrupted_tasks.update(
                        task.task_uid for task in workflow.state.list_tasks(status=["active"])
                    )

                def target_failed():
                    callback_handler.target_unavailable = True
                    target_suspect()

                monitor = TargetMonitor(
                    operation_targets,
                    interval=float(os.environ.get("CYBER_TARGET_CHECK_INTERVAL_SECONDS", "") or "60"),
                    on_failure=target_failed,
                    on_suspect=target_suspect,
                    on_recovered=interrupted_tasks.clear,
                    emit=lambda event: get_emitter(operation_id=operation_id).emit(event),
                )
                runtime_resources.target_monitor = monitor
                runtime_resources.subagent_hooks.append(TargetAvailabilityHook(monitor))
                monitor.start()
                try:
                    workflow.run()
                    monitor.checkpoint()
                finally:
                    try:
                        if monitor.failure is None and not interrupted:
                            monitor.check()
                    except TargetUnavailableError:
                        pass  # Persist invalidated tasks below before propagating terminal failure.
                    finally:
                        monitor.close()
                    if monitor.failure is not None:
                        interrupted_tasks.update(
                            task.task_uid for task in workflow.state.list_tasks(status=["active"])
                        )
                        workflow.state.client.invalidate_target_outage_tasks(
                            sorted(interrupted_tasks), str(monitor.failure)
                        )
                        raise monitor.failure
            except asyncio.CancelledError:
                if callback_handler and not callback_handler.termination_reason:
                    callback_handler.emit_termination(
                        "cancelled", "Operation execution was cancelled; the cancellation source is unknown.",
                    )
                raise
            except BudgetLimitReached:
                print_status("Budget limit reached", "SUCCESS")
                logger.debug("Budget limit reached - terminating gracefully")
                if callback_handler and not callback_handler.termination_emitted:
                    callback_handler.emit_termination(
                        "budget_limit",
                        "Operation budget limit reached. Switching to final report.",
                    )
            except MaxTokensReachedException as error:
                sanitize_sdk_error(error)
                print_status("Token limit reached - generating final report", "WARNING")
                logger.debug("Termination exception", exc_info=error)
                try:
                    if callback_handler:
                        callback_handler.emit_termination(
                            "max_tokens",
                            "Model token limit reached. Switching to final report.",
                        )
                except Exception as max_tokens_finish_error:
                    logger.error("Failed to complete for token limit error", exc_info=max_tokens_finish_error)
            except TargetUnavailableError as error:
                print_status(str(error), "ERROR")
                if callback_handler:
                    callback_handler.emit_termination("error", str(error))
                raise
            except WorkflowInvariantError as error:
                logger.exception("Workflow invariant error occurred", exc_info=error)
                termination_reason = sanitize_sdk_error(error)
                print_status(f"Agent error: {termination_reason}", "ERROR")
                if callback_handler:
                    callback_handler.emit_termination("error", termination_reason)
                raise
            except Exception as error:
                logger.exception("Unexpected agent error occurred", exc_info=error)
                termination_reason = sanitize_sdk_error(error)
                print_status(f"Agent error: {termination_reason}", "ERROR")
                if callback_handler:
                    callback_handler.emit_termination("error", termination_reason)
                raise
        execution_time = time.time() - operation_start
        logger.info("Operation completed in %.2f seconds", execution_time)

        # Display operation results (suppressed in React mode where handler emits UI events)
        if os.environ.get("CYBER_UI_MODE", "cli").lower() != "react":
            print(f"\n{'=' * 80}")
            print(f"{Colors.BOLD}OPERATION SUMMARY{Colors.RESET}")
            print(f"{'=' * 80}")

        # Generate operation summary
        if callback_handler:
            summary = callback_handler.get_summary()
            elapsed_time = time.time() - operation_start
            minutes = int(elapsed_time // 60)
            seconds = int(elapsed_time % 60)

            # Display summary in terminal mode only
            if os.environ.get("CYBER_UI_MODE", "cli").lower() != "react":
                print(
                    f"{Colors.BOLD}Operation ID:{Colors.RESET}      {operation_id}"
                )

                # Determine status based on completion
                if callback_handler.termination_reason == "complete":
                    status_text = f"{Colors.GREEN}Objective Achieved{Colors.RESET}"
                elif callback_handler.has_reached_limit():
                    status_text = f"{Colors.YELLOW}Step Limit Reached{Colors.RESET}"
                elif callback_handler.termination_reason == "user_abort":
                    status_text = f"{Colors.YELLOW}Operation Cancelled{Colors.RESET}"
                elif callback_handler.termination_reason == "stalled":
                    status_text = f"{Colors.RED}Operation Stalled{Colors.RESET}"
                elif callback_handler.termination_reason == "max_tokens":
                    status_text = f"{Colors.RED}Model Token Limit Reached{Colors.RESET}"
                elif callback_handler.termination_reason == "network_timeout":
                    status_text = f"{Colors.RED}Network Timeout / Rate Limit Reached{Colors.RESET}"
                elif callback_handler.termination_reason == "error":
                    status_text = f"{Colors.RED}Agent Error Occurred{Colors.RESET}"
                elif args.report:
                    status_text = f"{Colors.BLUE}Regenerate Report{Colors.RESET}"
                else:
                    status_text = f"{Colors.GREEN}Operation Completed{Colors.RESET}"

                print(f"{Colors.BOLD}Status:{Colors.RESET}            {status_text}")
                print(
                    f"{Colors.BOLD}Duration:{Colors.RESET}          {minutes}m {seconds}s"
                )

                print(f"\n{Colors.BOLD}Execution Metrics:{Colors.RESET}")
                print(f"  • Duration: {summary.get('duration', 'unknown')}")
                print(f"  • Tools Created: {summary['tools_created']}")
                print(f"  • Evidence Collected: {summary['evidence_collected']} items")
                print(f"  • Memory Operations: {summary['memory_operations']} total")

                if summary["capability_expansion"]:
                    print(f"\n{Colors.BOLD}Capabilities Created:{Colors.RESET}")
                    for tool in summary["capability_expansion"]:
                        print(f"  • {Colors.GREEN}{tool}{Colors.RESET}")

            # Show where evidence and memories are stored
            # Determine memory location based on backend and unified output structure
            memory_location = os.getenv("QDRANT_URL") or f"{get_default_base_dir()}/qdrant"

            # Use unified output paths for evidence storage
            evidence_location = get_output_path(
                sanitize_target_name(args.target),
                operation_id,
                "",  # No subdirectory - show the operation root
                server_config.output.base_dir,
            )

            # Display output paths in terminal mode
            if os.environ.get("CYBER_UI_MODE", "cli").lower() != "react":
                if is_docker():
                    # Docker environment: show both container and host paths
                    host_evidence_location = evidence_location.replace(
                        "/app/outputs", "./outputs"
                    )
                    host_memory_location = memory_location.replace(
                        "./outputs", "./outputs"
                    )
                    print(
                        f"\n{Colors.BOLD}Outputs stored in:{Colors.RESET}"
                        f"\n  {Colors.DIM}Container:{Colors.RESET} {evidence_location}"
                        f"\n  {Colors.GREEN}Host:{Colors.RESET} {host_evidence_location}"
                    )
                    print(
                        f"{Colors.BOLD}Memory stored in:{Colors.RESET}"
                        f"\n  {Colors.DIM}Container:{Colors.RESET} {memory_location}"
                        f"\n  {Colors.GREEN}Host:{Colors.RESET} {host_memory_location}"
                    )
                else:
                    # Local environment: show direct paths
                    print(
                        f"\n{Colors.BOLD}Outputs stored in:{Colors.RESET} {evidence_location}"
                    )
                    print(
                        f"{Colors.BOLD}Memory stored in:{Colors.RESET} {memory_location}"
                    )
                print(f"{'=' * 80}")

    except KeyboardInterrupt:
        ui_mode = os.environ.get("CYBER_UI_MODE", "cli").lower()
        if ui_mode == "react":
            # Emit a structured termination event so the UI shows a clear end-of-operation
            try:
                if callback_handler:
                    callback_handler.emit_termination(
                        "user_abort", "Operation cancelled by user"
                    )
            except Exception:
                pass
        else:
            print_status("\nOperation cancelled by user", "WARNING")

        # Exit gracefully to allow event flushing and frontend to handle "stopped" state
        # Use 130 (SIGINT) to indicate an intentional interrupt
        sys.exit(130)

    except Exception as e:
        logger.exception("Operation failed")
        termination_reason = str(e)
        print_status(f"\nOperation failed: {termination_reason}", "ERROR")
        try:
            if callback_handler and not isinstance(e, (WorkflowInvariantError, TargetUnavailableError)):
                callback_handler.emit_termination("error", termination_reason)
        except Exception:
            pass
        sys.exit(1)

    finally:
        cleanup_operation_resources(
            agent=agent if "agent" in locals() else None,
            callback_handler=callback_handler,
            args=args,
            operation_id=operation_id,
            operation_start=operation_start,
            telemetry=telemetry,
            logger=logger,
            operation_targets=operation_targets,
        )
        restore_memory_environment()


def ensure_workspace_marker_files():
    for p in [Path("/"), Path("/tmp"), Path("/var/tmp"), Path("/app/outputs")]:
        if p.is_dir() and os.access(p, os.W_OK):
            for f in [p / "THIS IS THE WORKSPACE.txt", p / "THIS IS _NOT_ THE TARGET.txt"]:
                with suppress(Exception):
                    f.write_text("This is the operation workspace, NOT the target.")


if __name__ == "__main__":
    main()

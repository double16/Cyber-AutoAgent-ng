"""Trusted runtime adapters for authenticated browser and external mapping tools."""

import inspect
import json
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

import requests
from strands import tool
from strands.types.tools import ToolContext

from modules.utils.redaction import redact


@dataclass(frozen=True)
class MappingAuthenticationAdapter:
    """Trusted code owns secret injection, invocation, redaction, and target restrictions.

    External runners receive a restricted JSON material_file, never secret command arguments.
    Browser runners receive only credential_id and must independently prove their browser session.
    Neither runner may follow redirects or send credentials outside the supplied URL's target scope.
    """

    kind: Literal["external", "browser"]
    run: Callable
    validate_browser: Callable | None = None
    validate_inputs: Callable | None = None


_ADAPTERS: dict[str, MappingAuthenticationAdapter] = {}


def register_mapping_authentication_adapter(name: str, adapter: MappingAuthenticationAdapter) -> None:
    """Register a runner behind authenticated_mapping_tool, not a native tool permission.

    Adapter names live in a separate namespace from shell commands and agent tools.
    The wrapper owns credential authorization; directly exposed native credential consumers
    must register their own access requirement separately.
    """
    if not name.strip() or adapter.kind not in {"external", "browser"} or not callable(adapter.run):
        raise ValueError("A named, typed mapping adapter is required")
    if adapter.kind == "browser" and not callable(adapter.validate_browser):
        raise ValueError("Browser mapping requires independent session validation")
    if name in _ADAPTERS and _ADAPTERS[name] != adapter:
        raise ValueError("A registered mapping adapter cannot change during an operation")
    _ADAPTERS[name] = adapter


def _request_material(credential_id: str, url: str) -> dict:
    """Resolve task-authorized material for exactly one target URL inside the adapter boundary."""
    from modules.tools import authentication as auth

    _, record, credential_id = auth._active_record(credential_id, access_mode="context")
    target = str(record["target"]).rstrip("/")
    if not auth._credential_target_url_contains(target, url, label="mapping URL"):
        raise ValueError("Mapping URL is outside the credential target boundary")
    context = auth._CONTEXTS.get(auth._context_key(auth._operation_id(), target, credential_id))
    if context is None or not auth._validate(context) or not auth._prove_authenticated_context(context):
        raise ValueError(auth.AUTH_CONTEXT_REFRESH_REQUIRED_ERROR)
    if auth._expiring_authentication_material(context, time.time(), expired_only=False):
        raise ValueError(f"{auth.AUTH_CONTEXT_REFRESH_REQUIRED_ERROR}; authentication material is expiring")
    owned_params = {name.lower() for name in context.params}
    if any(name.lower() in owned_params for name, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True)):
        raise ValueError("Mapping URL cannot override authentication query parameters")
    prepared = context.session.prepare_request(
        requests.Request("GET", url, headers=context.headers, params=context.params)
    )
    if not context.headers and not context.params and not prepared.headers.get("Cookie"):
        raise ValueError("Selected authentication context does not apply to the mapping URL")
    return {"url": prepared.url, "target": target, "headers": dict(prepared.headers)}


@tool(context="tool_context")
async def authenticated_mapping_tool(
    tool_name: str, url: str, credential_id: str, inputs: dict | None = None,
    tool_context: ToolContext | None = None,
) -> dict:
    """Invoke a registered mapping adapter using one opaque authenticated identity.

    Built-ins: katana, feroxbuster, gospider. All accept depth, duration, output_file, and seed.
    Katana also accepts max_items; Feroxbuster requires a local wordlist file.
    Feroxbuster and Gospider require origin-wide credentials and a local proxy listener.
    Their upstream proxy, when configured, must be an unauthenticated HTTP proxy.
    Query-based authentication is unsupported by all built-in crawlers.
    Unknown/incompatible adapters return coverage gaps without launching or anonymous fallback.
    Inputs are non-authentication tool options; target and authentication fields cannot be overridden.
    """
    from modules.tools.authenticated_crawl import BUILTIN_CRAWLERS

    if tool_name in BUILTIN_CRAWLERS and tool_name not in _ADAPTERS:
        from modules.tools.authenticated_crawl import run_adapter

        register_mapping_authentication_adapter(
            tool_name, MappingAuthenticationAdapter(
                "external", partial(run_adapter, tool_name=tool_name), validate_inputs=lambda value: value
            )
        )
    adapter = _ADAPTERS.get(tool_name)
    if adapter is None:
        return {"status": "coverage_gap", "reason": "tool_authentication_unsupported", "tool": tool_name,
                "next_step": "Adapter unavailable. Inspect exact CLI help or MCP schema. Shell commands run via shell "
                             "using prepare_mapping_authentication files; native/MCP tools use "
                             "invoke_authenticated_tool."}
    options = inputs or {}
    if {key.lower() for key in options} & {
        "url",
        "target",
        "headers",
        "cookies",
        "params",
        "credential_id",
        "material_file",
        "token",
        "password",
        "authorization",
    }:
        raise ValueError("Mapping inputs cannot override target or authentication")
    if options:
        if adapter.validate_inputs is None:
            raise ValueError("Mapping adapter does not declare input options")
        options = adapter.validate_inputs(options)
        if not isinstance(options, dict):
            raise ValueError("Mapping adapter input validation must return an object")
    try:
        material = _request_material(credential_id, url)
        if adapter.kind == "browser":
            validated = adapter.validate_browser(credential_id=credential_id, url=url)
            if inspect.isawaitable(validated):
                validated = await validated
            if validated is not True:
                return {"status": "coverage_gap", "reason": "browser_context_unvalidated", "tool": tool_name}
            result = adapter.run(credential_id=credential_id, url=url, inputs=options)
            if inspect.isawaitable(result):
                result = await result
        else:
            with tempfile.TemporaryDirectory(prefix="mapping-auth-") as directory:
                path = os.path.join(directory, "request.json")
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "w") as stream:
                    json.dump(material, stream)
                if tool_name in BUILTIN_CRAWLERS and tool_context is not None:
                    from modules.tools.authenticated_crawl import crawl

                    journal = getattr(tool_context.agent.callback_handler, "tool_outcome_journal", None)
                    from modules.tools import authentication as auth

                    task, _record, selected_id = auth._active_record(credential_id, access_mode="context")
                    result = crawl(material, url, options, journal=journal, tool_name=tool_name, authentication={
                        "operation_id": auth._operation_id(), "task_uid": task.task_uid,
                        "credential_id": selected_id, "target": url,
                    })
                else:
                    result = adapter.run(material_file=path, url=url, inputs=options)
                if inspect.isawaitable(result):
                    result = await result
        return {"status": "completed", "tool": tool_name, "credential_id": credential_id, "result": redact(result)}
    except Exception as error:
        return {
            "status": "coverage_gap",
            "reason": "authenticated_mapping_failed",
            "tool": tool_name,
            "credential_id": credential_id,
            "error_type": type(error).__name__,
        }

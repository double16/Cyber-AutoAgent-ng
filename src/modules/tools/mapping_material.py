"""Task-local authentication handoff for runtime-selected discovery tools."""

import copy
import json
import os
import tempfile
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

import requests
from jsonschema import validate
from strands import tool
from strands.types.tools import ToolContext

from modules.utils.redaction import redact, redact_text, register_runtime_secret
from modules.utils.task_resources import current_task_resources


@dataclass
class _Material:
    owner: tuple[str, str]
    credential_id: str
    url: str
    directory: tempfile.TemporaryDirectory
    values: dict


_invoking: ContextVar[bool] = ContextVar("mapping_material_invoking", default=False)


def _entries() -> dict[str, _Material] | None:
    resources = current_task_resources()
    return resources.values.setdefault("mapping_authentication", {}) if resources is not None else None


def invalidate_mapping_material(credential_id: str, url: str | None = None) -> None:
    """Remove existing handoffs when a context is refreshed."""
    entries = _entries()
    if entries is not None:
        for reference, entry in list(entries.items()):
            if entry.credential_id == credential_id and (url is None or entry.url == url):
                entry.directory.cleanup()
                del entries[reference]


def _authorized(credential_id: str, url: str) -> tuple[tuple[str, str], str, dict]:
    from modules.tools import authentication as auth
    from modules.tools.mapping_authentication import _request_material

    task, record, credential_id = auth._active_record(credential_id, access_mode="context")
    material = _request_material(credential_id, url)
    material["target"] = str(record["target"])
    context = auth._CONTEXTS[auth._context_key(auth._operation_id(), material["target"].rstrip("/"), credential_id)]
    header_values = (*context.session.headers.values(), *context.headers.values(), *context.params.values())
    expirations = [expiry for value in header_values for expiry in auth._jwt_expirations(str(value))]
    for cookie in context.session.cookies:
        if auth._cookie_applies_to_url(cookie, url):
            expirations.extend(auth._jwt_expirations(cookie.value))
            if cookie.expires is not None:
                expirations.append(cookie.expires)
    material["expires_at"] = min(expirations, default=None)
    material["cookie"] = next(
        (value for name, value in material["headers"].items() if name.lower() == "cookie"), ""
    )
    cookies = SimpleCookie()
    cookies.load(material["cookie"])
    material["cookies"] = {name: cookie.value for name, cookie in cookies.items()}
    material["header_lines"] = [f"{name}: {value}" for name, value in material["headers"].items()]
    material["params"] = dict(context.params)
    # Register individual values as well as composites to redact tools that echo only part of a header.
    defaults = requests.utils.default_headers()
    for name, value in material["headers"].items():
        if defaults.get(name) == value and name not in context.headers:
            continue
        register_runtime_secret(value)
        if name.lower() in {"authorization", "proxy-authorization"} and " " in value:
            register_runtime_secret(value.split(" ", 1)[1])
    for value in material["params"].values():
        register_runtime_secret(value)
        register_runtime_secret(quote(str(value), safe=""))
        register_runtime_secret(quote_plus(str(value), safe=""))
    for value in material["cookies"].values():
        register_runtime_secret(value)
    for pair in material["cookie"].split(";"):
        if "=" in pair:
            register_runtime_secret(pair.split("=", 1)[1].strip())
    return (auth._operation_id(), task.task_uid), credential_id, material


@tool
def prepare_mapping_authentication(url: str, credential_id: str) -> dict:
    """Export task-authorized HTTP authentication for runtime discovery tools.

    Returns private local files and a material_ref, never secret values. Files: request_json,
    headers (one header per line), cookie (Cookie header value). Read/configure files in a local
    script for shell tools, or use invoke_authenticated_tool for remote MCP argument binding.
    Configure tool scope/redirects to the permitted target; files do not authenticate a browser.
    On AUTH_CONTEXT_REFRESH_REQUIRED, request controller refresh, then prepare new files if ready.
    For controller dispatch proof, pass a prepared headers/request_json file directly as a tool option.
    Preparation alone proves neither execution nor coverage. Never publish these files as evidence.
    """
    entries = _entries()
    if entries is None:
        raise ValueError("Authentication material requires a task execution scope")
    owner, credential_id, values = _authorized(credential_id, url)
    invalidate_mapping_material(credential_id, url)
    resources = current_task_resources()
    directory = tempfile.TemporaryDirectory(prefix="mapping-auth-")
    resources.cleanup.callback(directory.cleanup)
    os.chmod(directory.name, 0o700)
    files = {}
    try:
        for name, content in {
            "request_json": json.dumps(values),
            "headers": "\n".join(values["header_lines"]) + "\n",
            "cookie": values["cookie"],
        }.items():
            path = Path(directory.name) / name
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                stream.write(content)
            files[name] = str(path)
    except BaseException:
        directory.cleanup()
        raise
    reference = uuid.uuid4().hex
    entries[reference] = _Material(owner, credential_id, url, directory, values)
    from modules.operation_plugins.web.crawl_identity import prepared_invocation_context

    providers = resources.values.setdefault("invocation_context_providers", {})
    providers["mapping_authentication"] = prepared_invocation_context
    return {
        "material_ref": reference, "files": files, "permitted_target": values["target"],
        "credential_id": credential_id, "expires_at": values["expires_at"],
        "lifetime": "task_exit_or_context_refresh; revalidated_before_invocation",
        "fields": {"url": "string", "headers": "object", "header_lines": "array", "cookie": "string",
                   "params": "object", "cookies": "object"},
        "header_names": list(values["headers"]), "cookie_names": list(values["cookies"]),
        "query_parameter_names": list(values["params"]),
    }


def _resolve(reference: str) -> _Material:
    entries = _entries() or {}
    if reference not in entries:
        raise ValueError("Unknown or expired authentication material reference")
    entry = entries[reference]
    try:
        owner, credential_id, values = _authorized(entry.credential_id, entry.url)
        if owner != entry.owner or credential_id != entry.credential_id or values != entry.values:
            raise ValueError("Authentication material no longer matches its task/context")
    except BaseException:
        entry.directory.cleanup()
        del entries[reference]
        raise
    return entry


def _pointer_parts(pointer: str) -> list[str]:
    if not pointer.startswith("/") or "~" in pointer.replace("~0", "").replace("~1", ""):
        raise ValueError("Bindings require non-root JSON pointers")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def _key(container: Any, part: str) -> str | int:
    if isinstance(container, list):
        if not part.isdecimal() or (len(part) > 1 and part.startswith("0")):
            raise ValueError("Invalid binding array index")
        return int(part)
    if not isinstance(container, dict):
        raise ValueError("Binding traverses a scalar")
    return part


def _bound_inputs(inputs: dict, bindings: dict[str, str], values: dict) -> dict:
    if not bindings:
        raise ValueError("At least one authentication binding is required")
    result = copy.deepcopy(inputs)
    destinations = [_pointer_parts(pointer) for pointer in bindings]
    for index, parts in enumerate(destinations):
        if any(parts[:len(other)] == other for other in destinations[:index]) or any(
            other[:len(parts)] == parts for other in destinations[:index]
        ):
            raise ValueError("Overlapping authentication bindings")
    for destination, source in bindings.items():
        value = values
        source_parts = _pointer_parts(source)
        if source_parts[0] not in {"url", "headers", "header_lines", "cookie", "cookies", "params"}:
            raise ValueError("Unknown authentication material field")
        for part in source_parts:
            value = value[_key(value, part)]
        current = result
        parts = _pointer_parts(destination)
        for part in parts[:-1]:
            current = current[_key(current, part)]
        key = _key(current, parts[-1])
        current[key]  # Require an explicit placeholder; never silently add an unintended input.
        current[key] = copy.deepcopy(value)
    return result


@tool(context="tool_context")
async def invoke_authenticated_tool(
    tool_name: str, inputs: dict, material_ref: str, bindings: dict[str, str], tool_context: ToolContext,
) -> dict:
    """Invoke an available tool with file-backed HTTP authentication resolved just before dispatch.

    bindings maps destination JSON pointers in inputs to source pointers in prepared material.
    Example: inputs={"url":null,"headers":null},
    bindings={"/url":"/url","/headers":"/headers"}.
    Supported fields: url, headers, header_lines, cookie, cookies, params. Include placeholders at destinations.
    Choose scope/redirect options from the tool's schema/help; never send auth outside permitted_target.
    Remote MCP tools receive values, not local paths. No per-tool authentication adapter is required.
    Successful invocation is not proof of authenticated coverage or authorization behavior.
    """
    if _invoking.get() or tool_name in {"invoke_authenticated_tool", "prepare_mapping_authentication"}:
        raise ValueError("Recursive authenticated invocation is not supported")
    entry = _resolve(material_ref)
    selected = tool_context.agent.tool_registry.registry.get(tool_name)
    if selected is None:
        raise ValueError(
            "Requested native/MCP tool is not available in this agent. If this is a shell program, "
            "inspect its CLI help and run it through shell using prepared private header/cookie files."
        )
    token = _invoking.set(True)
    dispatched = False
    result = None
    outcome = "failed"
    try:
        resolved = _bound_inputs(inputs, bindings, entry.values)
        validate(resolved, selected.tool_spec["inputSchema"]["json"])
        use = {"name": tool_name, "input": resolved, "toolUseId": uuid.uuid4().hex}
        dispatched = True
        async for event in selected.stream(use, {**tool_context.invocation_state, "agent": tool_context.agent}):
            if "tool_result" in event:
                result = event["tool_result"]
        if result is None:
            raise ValueError("Tool did not return a final result")
        outcome = "succeeded" if result.get("status") == "success" else "failed"
        return {"status": result.get("status", "error"), "content": redact(result.get("content", [])),
                "credential_id": entry.credential_id, "invoked_tool": tool_name}
    except Exception as error:
        # Schema errors and external tool exceptions may contain the resolved values.
        return {"status": "error", "content": [{
            "text": f"Authenticated invocation failed ({type(error).__name__}): {redact_text(error)}",
        }]}
    finally:
        _invoking.reset(token)
        if dispatched:
            from modules.operation_plugins.web.crawl_identity import material_sources_complete
            from modules.tools import authentication as auth

            journal = getattr(getattr(tool_context.agent, "callback_handler", None), "tool_outcome_journal", None)
            if journal is not None:
                # Record the actual tool, inputs and artifacts in the sensitive controller journal.
                # The model-facing wrapper result cannot manufacture this correlation.
                serialized = (json.dumps(result, default=str) if result is not None
                              else "Invocation failed before returning a result")
                journal.append(
                    tool_use_id=use["toolUseId"], tool_name=tool_name, success=outcome == "succeeded",
                    correctable=False, tool_input=resolved,
                    output=serialized,
                    invocation_context={"authentication": [{
                        "operation_id": entry.owner[0], "task_uid": entry.owner[1],
                        "credential_id": entry.credential_id, "target": entry.values["target"],
                        "input": redact(resolved),
                    }]} if material_sources_complete(entry.values, set(bindings.values())) else None,
                )
            auth._get_database_store().record_credential_usage(
                entry.owner[0], entry.credential_id, task_uid=entry.owner[1], outcome=outcome,
            )

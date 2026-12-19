"""Controller provenance for authenticated discovery; never infer identity from result prose."""

import json
import shlex
from dataclasses import replace
from pathlib import Path

from modules.tools.shell_provenance import literal_shell_commands, shell_execution_provenance


def identity_context(owner, credential_id, target, tool_input):
    """Describe material dispatched by trusted code without retaining secret values."""
    from modules.utils.redaction import redact

    return {"operation_id": owner[0], "task_uid": owner[1], "credential_id": credential_id,
            "target": target, "input": redact(tool_input)}


def prepared_invocation_context(tool_name: str, inputs: dict) -> dict:
    """Capture live material handoff before invocation, while files and context still exist."""
    from modules.tools.authentication import _credential_target_url_contains
    from modules.tools.mapping_material import _entries, _resolve

    contexts = []
    if tool_name == "specialized_recon_orchestrator" and inputs.get("material_ref"):
        entry = _resolve(inputs["material_ref"])
        url = inputs.get("target", "")
        if _credential_target_url_contains(entry.values["target"], url, label="crawl target"):
            contexts.append(identity_context(entry.owner, entry.credential_id, entry.values["target"], {"target": url}))
    if tool_name == "shell":
        source = str(inputs.get("command", ""))
        from modules.tools.shell_provenance import attributable_process_status

        if not attributable_process_status(source):
            return {"authentication": []}
        # Only an unconditional literal leading directory change is safe to carry forward.
        prefix, separator, remainder = source.partition("&&")
        leading = literal_shell_commands(prefix)
        directory = None
        if separator and len(leading) == 1 and len(leading[0]) == 2 and leading[0][0] == "cd":
            candidate = Path(leading[0][1])
            if candidate.is_absolute() and "cd" not in {a[0] for a in literal_shell_commands(remainder)}:
                directory = candidate
        for argv in literal_shell_commands(source):
            if directory is not None:
                args = list(argv)
                for index in range(1, len(args)):
                    if args[index - 1] in {"-o", "--output", "--output-file"}:
                        args[index] = str(directory / args[index])
                argv = tuple(args)
            command = shlex.join(argv)
            urls = shell_execution_provenance(command).urls
            for reference, entry in list((_entries() or {}).items()):
                expected = {"headers": "\n".join(entry.values["header_lines"]) + "\n",
                            "cookie": entry.values["cookie"], "request_json": json.dumps(entry.values)}
                dispatched = False
                for name, content in expected.items():
                    path = str(Path(entry.directory.name) / name)
                    for index, arg in enumerate(argv[1:], 1):
                        # A file must be passed to this command, not merely mentioned in output or prose.
                        if (arg in {path, "@" + path} and index > 1 and argv[index - 1].startswith("-")) or (
                            "=" in arg and arg.split("=", 1)[1] in {path, "@" + path}
                            and arg.startswith("-")
                        ):
                            sources = {"request_json": {"/headers", "/params"}, "headers": {"/headers"},
                                       "cookie": {"/cookie"}}[name]
                            complete = material_sources_complete(entry.values, sources)
                            dispatched |= complete and Path(path).read_text() == content
                if not dispatched or not urls:
                    continue
                entry = _resolve(reference)
                if all(_credential_target_url_contains(entry.values["target"], url, label="crawl URL") for url in urls):
                    contexts.append(identity_context(entry.owner, entry.credential_id, entry.values["target"],
                                                     {"command": command, "url": urls[0]}))
    return {"authentication": contexts}


def identity_bound_candidates(task, candidates, operation_id):
    """Retain artifacts while binding scope to controller-recorded identity dispatch."""
    required = set(task.auth_context.get("credential_ids", []))
    accepted = []
    for outcome, capabilities in candidates:
        for context in (outcome.invocation_context or {}).get("authentication", []):
            if (context.get("operation_id") != operation_id or context.get("task_uid") != task.task_uid
                    or context.get("credential_id") not in required):
                continue
            accepted.append((replace(outcome, structured_input=context["input"],
                                     input_summary=json.dumps(context["input"])), capabilities))
    return accepted


def authenticated_crawl_candidates(task, candidates, operation_id, capabilities_for):
    """Require task-owned identity dispatch on the same invocation that performed the crawl."""
    accepted = []
    for outcome, _capabilities in identity_bound_candidates(task, candidates, operation_id):
        bound = replace(outcome, output_summary="", raw_output_summary="")
        bound_capabilities = capabilities_for(bound)
        if "crawl" in bound_capabilities or (not bound_capabilities and bound.tool_name != "shell"):
            accepted.append((outcome, bound_capabilities))
    return accepted


def material_sources_complete(values: dict, sources: set[str]) -> bool:
    """Check that bindings cover authentication-bearing fields, including cookie-only contexts."""
    import requests

    defaults = requests.utils.default_headers()
    required_headers = {name for name, value in values["headers"].items() if defaults.get(name) != value}
    covered_headers = set()
    if sources & {"/headers", "/header_lines"}:
        covered_headers = required_headers
    else:
        for name in required_headers:
            pointer = name.replace("~", "~0").replace("/", "~1")
            if f"/headers/{pointer}" in sources or (
                name.lower() == "cookie" and sources & {"/cookie", "/cookies"}
            ):
                covered_headers.add(name)
    params = set(values["params"])
    covered_params = params if sources & {"/params", "/url"} else {
        name for name in params if "/params/" + name.replace("~", "~0").replace("/", "~1") in sources
    }
    return bool(required_headers or params) and required_headers <= covered_headers and params <= covered_params

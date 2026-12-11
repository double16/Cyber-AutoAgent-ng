"""Web-owned request selection for controller read-only coverage."""

import re
from urllib.parse import unquote

from modules.tools.http_request_usages import request_structure_errors, resolve_request


def baseline_prompt_scope(context: dict) -> str | None:
    """Render only explicitly assigned anonymous baseline work."""
    contract = context.get("phase_task_contract", {})
    if contract.get("module") != "web" or contract.get("workstream") != "unauthenticated_baseline":
        return None
    if context.get("http_execution_kind") == "navigation":
        return (
            "Capture GET accessibility of the assigned frozen navigation surfaces and retain durable responses. "
            "SPA shells establish accessibility only, not application operation success or authorization enforcement."
        )
    return (
        "Capture the assigned frozen unauthenticated request usages and retain durable response evidence. "
        "Resolve inputs only from scoped sources. Record unavailable inputs and contract conflicts as coverage gaps. "
        "Authentication and account comparisons belong to separate workstreams."
    )


def request_contract_diagnostics(usage: dict) -> list[dict]:
    """Identify contradictory declarations without repairing authoritative source data."""
    errors = request_structure_errors(usage)
    if errors:
        return [{"reason": "invalid_request_contract", "field_error": error} for error in errors]
    placeholders = set(re.findall(r"\{([^{}]+)\}", unquote(usage.get("url", ""))))
    declared = {p["name"] for p in usage.get("parameters", []) if p.get("location") == "path"}
    return [
        {"reason": "undeclared_path_placeholder", "input_name": name}
        for name in sorted(placeholders - declared)
    ]


def controller_usage_input(attributes: dict) -> tuple[str, list[str]] | None:
    """Return a fully resolved headerless/bodyless request, or require executor resolution."""
    usage = attributes.get("request_usage")
    if usage is None and attributes.get("http_subject_kind") == "discovery_candidate":
        raise ValueError("Discovery candidate requires source-backed usage resolution")
    if usage is None:
        if attributes.get("interaction", {}).get("inputs"):
            raise ValueError("Legacy request inputs require source-backed usage resolution")
        return None
    if request_contract_diagnostics(usage):
        raise ValueError("Inconsistent request contract: undeclared path placeholder")
    url, headers, body = resolve_request(usage)
    if headers or body is not None:
        raise ValueError("Request headers/body require an execution adapter")
    return url, [usage["method"]]


def repaired_usage_items(original: dict, repaired: dict, item_ids: tuple[str, ...]) -> dict[str, str]:
    """Correlate only unambiguous source-backed usages in a repaired inventory."""
    originals = {item["id"]: item for item in original["items"]}
    mapping = {}
    for item_id in item_ids:
        old = originals.get(item_id, {})
        group = old.get("attributes", {}).get("endpoint_group")
        matches = [item for item in repaired["items"]
                   if item.get("target_id") == old.get("target_id")
                   and (item["id"] == item_id or (group and item.get("attributes", {}).get("endpoint_group") == group))
                   and item.get("attributes", {}).get("request_usage")
                   and item.get("attributes", {}).get("usage_evidence")
                   and not request_contract_diagnostics(item["attributes"]["request_usage"])]
        if len(matches) != 1:
            return {}
        mapping[item_id] = matches[0]["id"]
    return mapping if len(set(mapping.values())) == len(mapping) else {}

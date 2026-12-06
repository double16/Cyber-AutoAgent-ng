"""Source-backed HTTP usages, isolated from endpoint-wide compatibility summaries."""

import hashlib
import json
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

DYNAMIC = "__CLIENT_DYNAMIC__"


def symbolic(expression: str) -> dict:
    """Preserve an unresolved expression without inventing a replay value."""
    return {"state": "symbolic", "expression": expression}


def literal(value) -> dict:
    """Preserve a known value, including explicitly empty values."""
    return {"state": "literal", "value": value}


def request_usage(method: str, url: str, *, headers=None, body=None, parameters=None) -> dict:
    """Create a deterministic request identity; provenance does not affect identity."""
    parsed = urlsplit(url)
    query = (
        parameters
        if parameters is not None
        else [
            {"name": name, "location": "query", "value": symbolic(value) if DYNAMIC in value else literal(value)}
            for name, value in parse_qsl(parsed.query, keep_blank_values=True)
        ]
    )
    value = {
        "method": method.upper(),
        "url": urlunsplit(parsed._replace(query="", fragment="")),
        "parameters": query,
        "headers": headers or [],
        "body": body or {"state": "absent"},
    }
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return {"id": "usage-" + hashlib.sha256(encoded.encode()).hexdigest()[:20], **value}


def resolve_request(usage: dict) -> tuple[str, dict, str | None]:
    """Render only fully resolved requests. Unknown values must never become empty inputs."""
    url = usage["url"]
    if DYNAMIC in url or "{" in url or "}" in url:
        raise ValueError("Request path requires resolution")
    query, headers = [], {}
    for entry in [*usage.get("parameters", []), *usage.get("headers", [])]:
        value = entry.get("value", {})
        if value.get("state") != "literal":
            raise ValueError(f"Request input requires resolution: {entry['name']}")
        if entry.get("location") == "query":
            query.append((entry["name"], value["value"]))
        elif entry.get("location") == "header":
            headers[entry["name"]] = str(value["value"])
        else:
            raise ValueError(f"Request input requires adapter: {entry.get('location')}")
    body = usage.get("body", {"state": "absent"})
    if body["state"] not in {"absent", "literal"}:
        raise ValueError("Request body requires resolution")
    return url + ("?" + urlencode(query, doseq=True) if query else ""), headers, body.get("value")


def attach_usage(manifest: dict, usage: dict, *, target: str, target_id: str, evidence: dict) -> None:
    """Store one endpoint item per usage, retaining its path grouping and all provenance."""
    from modules.tools.recon_inventory_manifest import _in_scope

    absolute = urljoin(target.rstrip("/") + "/", usage["url"])
    if not _in_scope(absolute.replace("{", "%7B").replace("}", "%7D"), target):
        manifest.setdefault("unassessed_gaps", []).append({"reason": "out_of_scope_usage", "value": absolute})
        return
    usage = request_usage(
        usage["method"], absolute, parameters=usage["parameters"], headers=usage["headers"], body=usage["body"]
    )
    identity = usage["id"]
    existing = next(
        (
            item
            for item in manifest["items"]
            if item.get("attributes", {}).get("semantic_key") == identity and item.get("target_id") == target_id
        ),
        None,
    )
    if existing is None:
        inputs = [
            {"name": entry["name"], "location": entry["location"]}
            for entry in [*usage["parameters"], *usage["headers"]]
        ]
        body = usage["body"]
        fields = body.get("fields")
        if isinstance(fields, dict):
            inputs.extend({"name": name, "location": "body"} for name in fields)
        elif isinstance(fields, list):
            inputs.extend({"name": entry["name"], "location": "body"} for entry in fields)
        elif body.get("state") != "absent":
            inputs.append({"name": "body", "location": "body", "type": "opaque"})
        existing = {
            "id": f"endpoint-{target_id}-{identity}",
            "kind": "endpoint",
            "target_id": target_id,
            "value": absolute.replace("{", "%7B").replace("}", "%7D"),
            "attributes": {
                "semantic_key": identity,
                "endpoint_group": absolute.split("?", 1)[0],
                "request_usage": usage,
                "usage_evidence": [],
                "interaction": {
                    "interface": "http",
                    "operations": [usage["method"]],
                    "operation_provenance": "inferred",
                    "inputs": inputs,
                    "success_signals": [],
                    "failure_signals": [],
                    "evidence_refs": [],
                },
            },
        }
        manifest["items"].append(existing)
    attributes = existing["attributes"]
    if evidence not in attributes["usage_evidence"]:
        attributes["usage_evidence"].append(evidence)
    reference = evidence.get("source_artifact")
    if reference and reference not in attributes["interaction"]["evidence_refs"]:
        attributes["interaction"]["evidence_refs"].append(reference)
    if evidence.get("kind") == "observed":
        attributes["interaction"]["operation_provenance"] = "observed"
    if "extraction" in manifest:
        manifest["extraction"]["added_count"] = len(manifest["items"])

"""Preserve observed HTTP request combinations from HAR and explicit request captures."""

import json

from modules.tools.http_request_usages import attach_usage, literal, request_usage, symbolic


def http_capture_inventory(text: str, *, target: str, target_id: str, source_ref: str) -> dict:
    """Network observation establishes execution, never operation success or authorization."""
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("HTTP capture must be an object")
    entries = value.get("log", {}).get("entries") if isinstance(value.get("log"), dict) else None
    if entries is None:
        entries = value.get("entries", [value] if isinstance(value.get("request"), dict) else [])
    if not isinstance(entries, list):
        raise ValueError("HTTP capture entries must be a list")
    manifest = {"schema_version": 1, "items": [], "unassessed_gaps": []}
    for index, entry in enumerate(entries[:2000]):
        request = entry.get("request", {}) if isinstance(entry, dict) else {}
        if not request.get("method") or not request.get("url"):
            manifest["unassessed_gaps"].append({"reason": "incomplete_http_capture", "entry": index})
            continue
        headers = []
        request_headers = request.get("headers", [])
        if isinstance(request_headers, dict):
            request_headers = [{"name": name, "value": value} for name, value in request_headers.items()]
        for header in request_headers:
            name = header["name"]
            secret = name.lower() in {"authorization", "cookie", "proxy-authorization"}
            headers.append(
                {
                    "name": name,
                    "location": "header",
                    "value": symbolic("controller_authentication") if secret else literal(header["value"]),
                }
            )
        post = request.get("postData")
        body = literal(request["body"]) if request.get("body") is not None else {"state": "absent"}
        if isinstance(post, dict):
            if "text" in post:
                body = literal(post["text"])
            else:
                body = {"state": "structured", "fields": post.get("params", [])}
            body["media_type"] = post.get("mimeType")
        usage = request_usage(request["method"], request["url"], headers=headers, body=body)
        attach_usage(
            manifest,
            usage,
            target=target,
            target_id=target_id,
            evidence={
                "kind": "observed",
                "source_artifact": source_ref,
                "entry": index,
                "discovery_context": entry.get(
                    "discovery_context",
                    value.get("discovery_context", value.get("authentication_context", {"mode": "unknown"})),
                ),
                "response_status": entry.get("response", {}).get(
                    "status", entry.get("response", {}).get("status_code")
                ),
            },
        )
    if len(entries) > 2000:
        manifest["unassessed_gaps"].append({"reason": "http_capture_limit", "remaining": len(entries) - 2000})
    return manifest

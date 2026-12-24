"""Preserve observed HTTP request combinations from HAR and explicit request captures."""

import json

from modules.tools.http_request_usages import (
    attach_usage,
    is_sensitive_parameter_name,
    literal,
    mask_sensitive_body_text,
    mask_sensitive_json,
    mask_sensitive_parameters,
    mask_sensitive_post_params,
    request_usage,
    symbolic,
)

_SENSITIVE_HEADER_NAMES = frozenset(
    {
        "authorization",
        "cookie",
        "proxy-authorization",
        "set-cookie",
        "x-api-key",
        "api-key",
        "x-auth-token",
        "x-access-token",
        "x-session-token",
    }
)


def _response_status(entry: dict) -> int | None:
    """Return a real HTTP response status, or ``None`` for missing/invalid statuses."""

    if not isinstance(entry, dict):
        return None
    response = entry.get("response")
    if not isinstance(response, dict):
        return None
    status = response.get("status", response.get("status_code"))
    if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
        return None
    return status


def http_capture_inventory(
    text: str,
    *,
    target: str,
    target_id: str,
    source_ref: str,
    discovery_context: dict | None = None,
    subject_ref: str = "",
) -> dict:
    """Network observation establishes execution, never operation success or authorization.

    Only a real response status (100-599) counts as ``observed`` provenance;
    missing, zero, or out-of-range statuses retain the request shape as
    inferred provenance and record a gap. A bound ``discovery_context``
    overrides any per-entry or top-level context, so a session-bound caller
    never falls back to ``{"mode": "unknown"}``.
    """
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
            if not isinstance(header, dict) or "name" not in header:
                continue
            name = header["name"]
            secret = name.lower() in _SENSITIVE_HEADER_NAMES or is_sensitive_parameter_name(str(name))
            headers.append(
                {
                    "name": name,
                    "location": "header",
                    "value": symbolic("controller_authentication") if secret else literal(header.get("value")),
                }
            )
        post = request.get("postData")
        body = {"state": "absent"}
        if request.get("body") is not None:
            body_text = request["body"]
            if isinstance(body_text, str):
                body = literal(
                    mask_sensitive_body_text(body_text, str(post.get("mimeType", "")) if isinstance(post, dict) else "")
                )
            elif isinstance(body_text, (dict, list)):
                body = literal(mask_sensitive_json(body_text))
            else:
                body = literal(body_text)
        if isinstance(post, dict):
            if "text" in post:
                body = literal(mask_sensitive_body_text(str(post["text"]), str(post.get("mimeType", ""))))
            else:
                body = {"state": "structured", "fields": mask_sensitive_post_params(post.get("params", []))}
            body["media_type"] = post.get("mimeType")
        usage = request_usage(request["method"], request["url"], headers=headers, body=body)
        mask_sensitive_parameters(usage["parameters"])
        status = _response_status(entry)
        if status is None:
            manifest["unassessed_gaps"].append(
                {"reason": "unobserved_response_status", "entry": index, "source_artifact": source_ref}
            )
        evidence_context = (
            discovery_context
            if isinstance(discovery_context, dict)
            else entry.get(
                "discovery_context",
                value.get("discovery_context", value.get("authentication_context", {"mode": "unknown"})),
            )
        )
        evidence = {
            "kind": "observed" if status is not None else "unobserved_http_capture",
            "source_artifact": source_ref,
            "entry": index,
            "discovery_context": evidence_context,
        }
        if subject_ref:
            evidence["subject_ref"] = subject_ref
        if status is not None:
            evidence["response_status"] = status
        attach_usage(
            manifest,
            usage,
            target=target,
            target_id=target_id,
            evidence=evidence,
        )
    if len(entries) > 2000:
        manifest["unassessed_gaps"].append({"reason": "http_capture_limit", "remaining": len(entries) - 2000})
    return manifest

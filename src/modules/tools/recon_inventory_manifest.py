#!/usr/bin/env python3
"""Deterministic conversion of common web recon output into inventory manifests."""

import csv
import hashlib
import io
import json
import os
import re
import tempfile
from collections import Counter
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlparse, urlunparse

from strands import tool

from modules.tools.api_contract_inventory import api_document_records, contract_inventory
from modules.tools.artifact_lineage import (
    INVENTORY_CONVERSION,
    file_digest,
    lineage_to_payload,
    make_lineage_link,
)
from modules.tools.inventory_provenance import merge_operation_provenance, set_operation_provenance

SUPPORTED_RECON_FORMATS = (
    "katana",
    "feroxbuster",
    "ffuf",
    "gobuster",
    "dirsearch",
    "httpx",
    "gospider",
    "url_list",
    "specialized_recon",
    "auth_chain",
    "client_bundle_inventory",
    "openapi",
    "html",
    "http_capture",
    "technology_inventory",
    "inventory_manifest",
)
RECON_FORMAT_ALIASES = {
    "ferox": "feroxbuster",
    "ffuf_csv": "ffuf",
    "ffuf_json": "ffuf",
    "gospider_text": "gospider",
    "httpx_jsonl": "httpx",
    "katana_jsonl": "katana",
    "specialized_recon_orchestrator": "specialized_recon",
    "auth_chain_analyzer": "auth_chain",
    "technology_research": "technology_inventory",
    "technology_clues": "technology_inventory",
    "inventory": "inventory_manifest",
    "manifest": "inventory_manifest",
    "swagger": "openapi",
}
URL_PATTERN = re.compile(r"https?://[^\s\]\[<>{}\"']+")
STATUS_PATTERN = re.compile(r"(?:status(?:_code)?[=: ]+|\bStatus:\s*)(\d{3})", re.IGNORECASE)
_UNSAFE_URL_SYNTAX = re.compile(r"[\x00-\x20\"'\\`{}]")
_INVALID_PERCENT_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def resolve_inventory_target(target: str, target_id: str = "target-1") -> tuple[str, str]:
    """Resolve the active task's registered target value and logical target ID when available."""

    try:
        from modules.tools.memory import (
            _get_active_plan,
            resolve_bound_executable_target,
        )

        resolved = resolve_bound_executable_target(target)
        plan = _get_active_plan()
        matches = [item for item in plan.targets if item.value.rstrip("/") == resolved.rstrip("/")]
        if len(matches) == 1:
            return resolved, matches[0].target_id
        return resolved, target_id
    except Exception:
        return target, target_id


def _canonical_url(value: str) -> str:
    raw_value = str(value or "").strip().rstrip(".,;")
    if not raw_value or _UNSAFE_URL_SYNTAX.search(raw_value) or _INVALID_PERCENT_ESCAPE.search(raw_value):
        return ""
    parsed = urlparse(raw_value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    host = parsed.hostname.lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError:
        return ""
    default_port = 80 if parsed.scheme.lower() == "http" else 443
    formatted_host = f"[{host}]" if ":" in host else host
    netloc = formatted_host if port in {None, default_port} else f"{formatted_host}:{port}"
    path = parsed.path or "/"
    return urlunparse((parsed.scheme.lower(), netloc, path, "", parsed.query, ""))


def _service_boundary(value: str) -> tuple[str, str, int]:
    parsed = urlparse(_canonical_url(value))
    default_port = 80 if parsed.scheme == "http" else 443
    return parsed.scheme, parsed.hostname or "", parsed.port or default_port


def _in_scope(value: str, target: str) -> bool:
    if not target:
        return True
    canonical_target = _canonical_url(target)
    if not canonical_target:
        return True
    return _service_boundary(value) == _service_boundary(canonical_target)


def _stable_id(kind: str, target_id: str, value: str) -> str:
    digest = hashlib.sha256(f"{target_id}\0{kind}\0{value}".encode()).hexdigest()[:16]
    return f"{kind}-{digest}"


def _record(
    url: str,
    *,
    method: str | None = None,
    status: Any = None,
    content_type: Any = None,
    technologies: Any = None,
    response_length: Any = None,
    words: Any = None,
    lines: Any = None,
    version_strings: Any = None,
    research_notes: Any = None,
) -> dict[str, Any]:
    record = {
        "url": url,
        "method": str(method or "GET").upper(),
        "operation_provenance": "observed" if method else "inferred",
        "status": int(status) if str(status or "").isdigit() else None,
        "technologies": technologies if isinstance(technologies, list) else [],
    }
    if str(content_type or "").strip():
        record["content_type"] = str(content_type).split(";", 1)[0].strip().lower()
    for key, value in (("response_length", response_length), ("words", words), ("lines", lines)):
        if str(value or "").isdigit():
            record[key] = int(value)
    for key, value in (("version_strings", version_strings), ("research_notes", research_notes)):
        if isinstance(value, list):
            record[key] = [str(item).strip() for item in value if str(item).strip()]
    return record


def _json_values(text: str) -> list[Any]:
    stripped = text.strip()
    if not stripped:
        return []
    try:
        payload = json.loads(stripped)
        return payload if isinstance(payload, list) else [payload]
    except json.JSONDecodeError:
        values = []
        for line in text.splitlines():
            try:
                values.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return values


def _urls_from_text(text: str) -> list[dict[str, Any]]:
    records = []
    for line in text.splitlines():
        status_match = STATUS_PATTERN.search(line)
        status = status_match.group(1) if status_match else None
        records.extend(_record(match.group(0), status=status) for match in URL_PATTERN.finditer(line))
    return records


def _parse_katana(text: str) -> list[dict[str, Any]]:
    records = []
    for value in _json_values(text):
        if not isinstance(value, dict):
            continue
        request = value.get("request") if isinstance(value.get("request"), dict) else {}
        response = value.get("response") if isinstance(value.get("response"), dict) else {}
        response_headers = response.get("headers") if isinstance(response.get("headers"), dict) else {}
        url = request.get("endpoint") or request.get("url") or value.get("url")
        if url:
            content_type = response.get("content_type") or response.get("content-type")
            content_type = content_type or response_headers.get("content-type") or response_headers.get("Content-Type")
            records.append(_record(
                url,
                method=request.get("method"),
                status=response.get("status_code"),
                content_type=content_type,
            ))
    return records or _urls_from_text(text)


def _parse_feroxbuster(text: str) -> list[dict[str, Any]]:
    records = []
    for value in _json_values(text):
        values = value.get("results", []) if isinstance(value, dict) and isinstance(value.get("results"), list) else [value]
        for item in values:
            if isinstance(item, dict) and (item.get("url") or item.get("target")):
                records.append(
                    _record(
                        item.get("url") or item.get("target"),
                        method=item.get("method"),
                        status=item.get("status") or item.get("status_code"),
                    )
                )
    return records or _urls_from_text(text)


def _parse_ffuf(text: str) -> list[dict[str, Any]]:
    values = _json_values(text)
    records = []
    for value in values:
        if not isinstance(value, dict):
            continue
        for item in value.get("results", []) if isinstance(value.get("results"), list) else [value]:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not url and isinstance(item.get("input"), dict):
                url = item["input"].get("FUZZ")
            if url and str(url).startswith(("http://", "https://")):
                records.append(
                    _record(
                        url,
                        status=item.get("status"),
                        method=item.get("method"),
                        response_length=item.get("length"),
                        words=item.get("words"),
                        lines=item.get("lines"),
                    )
                )
    if records:
        return records
    try:
        for row in csv.DictReader(io.StringIO(text)):
            if row.get("url"):
                records.append(_record(row["url"], status=row.get("status"), method=row.get("method")))
    except csv.Error:
        pass
    return records or _urls_from_text(text)


def _mark_ffuf_wildcard_records(records: list[dict[str, Any]]) -> None:
    """Mark high-confidence wildcard responses without discarding auditability.

    ffuf often reports every wordlist entry as a 200 when an SPA serves the same
    fallback page. A response signature that dominates the result set is useful
    evidence of that condition, but it is not evidence that every URL is a route.
    """

    signatures = [
        (record.get("status"), record.get("response_length"), record.get("words"), record.get("lines"))
        for record in records
        if record.get("status") is not None and record.get("response_length") is not None
    ]
    counts = Counter(signatures)
    total = len(records)
    for record in records:
        signature = (
            record.get("status"),
            record.get("response_length"),
            record.get("words"),
            record.get("lines"),
        )
        if counts[signature] >= 3 and counts[signature] / max(total, 1) >= 0.8:
            record["wildcard_suspected"] = True


def _parse_httpx(text: str) -> list[dict[str, Any]]:
    records = []
    for value in _json_values(text):
        if isinstance(value, dict) and (value.get("url") or value.get("input")):
            url = value.get("url") or value.get("input")
            if not str(url).startswith(("http://", "https://")):
                scheme = value.get("scheme") or "https"
                url = f"{scheme}://{url}"
            records.append(
                _record(
                    url,
                    status=value.get("status_code"),
                    content_type=value.get("content_type") or value.get("content-type"),
                    technologies=value.get("tech") or value.get("technologies"),
                )
            )
    return records or _urls_from_text(text)


def _parse_gobuster(text: str) -> list[dict[str, Any]]:
    records = _urls_from_text(text)
    for line in text.splitlines():
        match = re.match(r"\s*(/[^\s]*)", line)
        if not match:
            continue
        status_match = STATUS_PATTERN.search(line)
        records.append(_record(match.group(1), status=status_match.group(1) if status_match else None))
    return records


def _parse_url_list(text: str) -> list[dict[str, Any]]:
    """Treat every non-empty line as one auditable URL candidate."""

    return [_record(line.strip()) for line in io.StringIO(text) if line.strip()]


def _parse_specialized_recon(text: str) -> list[dict[str, Any]]:
    """Normalize specialized_recon_orchestrator's recon_result_v1 output."""

    values = _json_values(text)
    if len(values) != 1 or not isinstance(values[0], dict):
        return []
    payload = values[0]
    metadata = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    if metadata.get("format") != "recon_result_v1":
        return []
    technologies = payload.get("technologies") if isinstance(payload.get("technologies"), list) else []
    records = [_record(url, technologies=technologies) for url in payload.get("live_hosts", []) if isinstance(url, str)]
    records.extend(_record(url, technologies=technologies) for url in payload.get("endpoints", []) if isinstance(url, str))
    return records


def _parse_auth_chain(text: str) -> list[dict[str, Any]]:
    """Normalize auth_chain_analyzer's structured JSON output."""

    values = _json_values(text)
    if len(values) != 1 or not isinstance(values[0], dict):
        return []
    payload = values[0]
    if not isinstance(payload.get("auth_endpoints"), list) or "flow_analysis" not in payload:
        return []
    records = []
    for endpoint in payload["auth_endpoints"]:
        if not isinstance(endpoint, dict):
            continue
        url = endpoint.get("full_url") or endpoint.get("url")
        if url:
            records.append(_record(url, method=endpoint.get("method"), status=endpoint.get("status")))
    return records


def classify_client_route(path: str) -> str:
    """Distinguish concrete web paths from patterns, templates, and syntax fragments."""

    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        return "fragment"
    if "${" in path or re.search(r"(?:^|/):[A-Za-z_]", path):
        return "template"
    if "*" in path.split("?", 1)[0]:
        return "pattern"
    if any(character in path for character in "<>\\\n\r\t") or path.split("?", 1)[0] in {"/$", "/$^"}:
        return "fragment"
    return "concrete"


def _parse_client_bundle_inventory(text: str) -> list[dict[str, Any]]:
    """Normalize the client_bundle_inventory extraction artifact."""

    values = _json_values(text)
    if len(values) != 1 or not isinstance(values[0], dict):
        return []
    payload = values[0]
    if payload.get("schema_version") != "client_bundle_inventory_v2":
        return []
    target = _canonical_url(str(payload.get("target") or ""))
    api_paths = payload.get("api_paths")
    spa_routes = payload.get("spa_routes")
    if (
        not target
        or not isinstance(api_paths, list)
        or not isinstance(spa_routes, list)
    ):
        return []

    records = [_record(target)]
    for path in spa_routes:
        if classify_client_route(path) != "concrete":
            continue
        records.append(_record(urljoin(target.rstrip("/") + "/", path.lstrip("/"))))
    return records


def load_inventory_target_bindings(reference: str) -> dict[str, str | None]:
    """Read declared analysis scope, not every resource mentioned in an inventory."""

    from modules.tools.memory import _artifact_path_from_ref, _load_inventory_manifest

    with open(_artifact_path_from_ref(reference), encoding="utf-8") as stream:
        text = stream.read(16_000_001)
    if len(text) > 16_000_000:
        raise ValueError("Inventory scope exceeds inspection limit")
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("Not an inventory scope artifact")
    if payload.get("schema_version") == "client_bundle_inventory_v2":
        target_id = payload.get("target_id")
        if not isinstance(target_id, str) or not target_id or not _parse_client_bundle_inventory(text):
            raise ValueError("Invalid client extraction scope")
        return {target_id: _canonical_url(payload["target"])}
    _load_inventory_manifest(reference, persist_normalization=False)
    target_ids = [item["target_id"] for item in payload["items"]]
    if any(not isinstance(target_id, str) or not target_id for target_id in target_ids):
        raise ValueError("Invalid inventory target binding")
    return dict.fromkeys(target_ids)


def attach_client_bundle_evidence(
    manifest: dict[str, Any], payload: dict[str, Any], *, target: str | None = None, target_id: str | None = None
) -> None:
    """Merge client declarations and provenance without asserting successful execution."""

    from modules.tools.client_request_extraction import attach_request_operations

    attach_request_operations(manifest, payload, target=target, target_id=target_id)
    # Route declarations are navigation surfaces, not application request contracts.
    route_urls = {urljoin(payload.get("target", ""), route) for route in payload.get("spa_routes", [])}
    for item in manifest["items"]:
        attributes = item.get("attributes", {})
        if attributes.get("request_usage"):
            continue
        if item.get("kind") == "endpoint" and item.get("value") in route_urls:
            item.setdefault("attributes", {})["http_subject_kind"] = "navigation"
        elif item.get("kind") == "parameter":
            item.setdefault("attributes", {})["http_subject_kind"] = "discovery_candidate"
    reference = payload.get("analysis_artifact")
    if not isinstance(reference, str) or not reference.startswith("artifact:"):
        return
    for item in manifest["items"]:
        attributes = item.setdefault("attributes", {})
        references = attributes.setdefault("source_artifact_refs", [])
        if reference not in references:
            references.append(reference)
        attributes["implementation_refs"] = [reference]


_REGISTRATION_ROUTE_TOKENS = ("register", "signup", "sign-up", "create-account")
_AUTHENTICATION_ROUTE_TOKENS = ("login", "signin", "sign-in", "auth", "oauth", "oidc", "sso")


def client_bundle_workflows(
    payload: dict[str, Any],
    *,
    source_ref: str = "",
) -> list[dict[str, Any]]:
    """Return structured SPA workflow items from a validated bundle extraction payload.

    Route classification is deliberately limited to deterministic route tokens. A
    registration classification authorizes credential provisioning; authentication
    classifications are retained as inventory context only.
    """

    target = _canonical_url(str(payload.get("target") or ""))
    routes = payload.get("spa_routes")
    if not target or not isinstance(routes, list):
        return []

    workflows = []
    for route in routes:
        if classify_client_route(route) != "concrete":
            continue
        normalized_route = route.split("?", 1)[0].casefold()
        url = urljoin(target.rstrip("/") + "/", route.lstrip("/"))
        route_attributes = {
            "source": "client_bundle_inventory",
            "url": url,
            "evidence_refs": [source_ref] if source_ref else [],
        }
        if any(token in normalized_route for token in _REGISTRATION_ROUTE_TOKENS):
            workflows.append(
                {
                    "value": f"Self-registration route: {url}",
                    "attributes": {
                        "client_route": {**route_attributes, "classification": "registration"},
                        "registration": {
                            "enabled": True,
                            "target": target.rstrip("/"),
                            "url": url,
                            "roles": ["user"],
                            "evidence_refs": [source_ref] if source_ref else [],
                        },
                    },
                }
            )
        elif any(token in normalized_route for token in _AUTHENTICATION_ROUTE_TOKENS):
            workflows.append(
                {
                    "value": f"Authentication route: {url}",
                    "attributes": {
                        "client_route": {**route_attributes, "classification": "authentication"},
                    },
                }
            )
    return workflows


def _parse_technology_inventory(text: str) -> list[dict[str, Any]]:
    """Convert legacy per-entrypoint technology research into canonical recon records."""

    values = _json_values(text)
    if len(values) != 1 or not isinstance(values[0], dict):
        return []
    payload = values[0]
    entries = payload.get("entrypoints", payload.get("items"))
    if not isinstance(entries, list):
        return []
    records = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("url"):
            continue
        records.append(
            _record(
                str(entry["url"]),
                method=entry.get("method"),
                status=entry.get("response_status", entry.get("status")),
                content_type=entry.get("content_type") or entry.get("mime_type"),
                technologies=entry.get("technology_clues", entry.get("technologies")),
                version_strings=entry.get("version_strings"),
                research_notes=entry.get("research_notes"),
            )
        )
    return records


def _is_complete_http_url(value: str) -> bool:
    """Return whether one stripped line contains only a parseable HTTP(S) URL."""

    candidate = str(value or "").strip()
    if not candidate or any(character.isspace() for character in candidate):
        return False
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    try:
        parsed.port
    except ValueError:
        return False
    return True



PARSERS = {
    "openapi": api_document_records,
    "katana": _parse_katana,
    "feroxbuster": _parse_feroxbuster,
    "ffuf": _parse_ffuf,
    "gobuster": _parse_gobuster,
    "dirsearch": _urls_from_text,
    "httpx": _parse_httpx,
    "gospider": _urls_from_text,
    "url_list": _parse_url_list,
    "specialized_recon": _parse_specialized_recon,
    "auth_chain": _parse_auth_chain,
    "client_bundle_inventory": _parse_client_bundle_inventory,
    "technology_inventory": _parse_technology_inventory,
}


def _infer_format(text: str) -> str:
    from modules.tools.api_contract_inventory import parse_api_document

    if re.match(r"\s*(?:<!doctype\s+html\b|<(?:html|form|a)\b)", text, re.IGNORECASE):
        return "html"
    try:
        parse_api_document(text)
    except ValueError:
        pass
    else:
        return "openapi"
    values = _json_values(text)
    if len(values) == 1 and isinstance(values[0], dict):
        value = values[0]
        if isinstance(value.get("log"), dict) and isinstance(value["log"].get("entries"), list):
            return "http_capture"
        if isinstance(value.get("request"), dict) and value["request"].get("url") and "authentication_context" in value:
            return "http_capture"
    if (
        len(values) == 1
        and isinstance(values[0], dict)
        and "items" in values[0]
        and "unassessed_gaps" in values[0]
    ):
        return "inventory_manifest"
    if (
        len(values) == 1
        and isinstance(values[0], dict)
        and values[0].get("schema_version") == "client_bundle_inventory_v2"
    ):
        return "client_bundle_inventory"
    if (
        len(values) == 1
        and isinstance(values[0], dict)
        and isinstance(values[0].get("entrypoints", values[0].get("items")), list)
        and any(
            isinstance(item, dict)
            and item.get("url")
            and ("technology_clues" in item or "version_strings" in item or "research_notes" in item)
            for item in values[0].get("entrypoints", values[0].get("items"))
        )
    ):
        return "technology_inventory"
    if '"format": "recon_result_v1"' in text or '"format":"recon_result_v1"' in text:
        return "specialized_recon"
    if '"auth_endpoints"' in text and '"flow_analysis"' in text:
        return "auth_chain"
    if '"request"' in text and '"endpoint"' in text:
        return "katana"
    if '"results"' in text and ('"FUZZ"' in text or '"ffufhash"' in text):
        return "ffuf"
    if '"status_code"' in text and ('"tech"' in text or '"input"' in text):
        return "httpx"
    if '"type":"response"' in text.replace(" ", "") or '"wildcard"' in text:
        return "feroxbuster"
    url_sample = []
    for line in io.StringIO(text):
        candidate = line.strip()
        if not candidate:
            continue
        url_sample.append(candidate)
        if len(url_sample) == 5:
            break
    if url_sample and all(_is_complete_http_url(candidate) for candidate in url_sample):
        return "url_list"
    raise ValueError(f"Unable to infer recon source format; choose one of: {', '.join(SUPPORTED_RECON_FORMATS)}")


def _structured_inventory_fields(
    text: str,
    source_format: str,
    *,
    source_ref: str = "",
) -> tuple[list[dict[str, Any]], list[str], list[Any]]:
    """Return workflow, technology, and parameter supplements for native structured outputs."""

    values = _json_values(text)
    payload = values[0] if len(values) == 1 and isinstance(values[0], dict) else {}
    if source_format == "specialized_recon":
        return (
            [],
            list(payload.get("technologies") or []) if isinstance(payload.get("technologies"), list) else [],
            list(payload.get("parameters") or []) if isinstance(payload.get("parameters"), list) else [],
        )
    if source_format == "client_bundle_inventory":
        return client_bundle_workflows(payload, source_ref=source_ref), [], []
    if source_format != "auth_chain":
        return [], [], []
    workflows = []
    for mechanism in payload.get("auth_mechanisms", []) if isinstance(payload.get("auth_mechanisms"), list) else []:
        if isinstance(mechanism, dict):
            workflows.append({"description": mechanism.get("type") or mechanism.get("mechanism"), "attributes": mechanism})
    flow = payload.get("flow_analysis") if isinstance(payload.get("flow_analysis"), dict) else {}
    for step in flow.get("authentication_steps", []) if isinstance(flow.get("authentication_steps"), list) else []:
        workflows.append({"description": str(step), "attributes": {"source": "authentication_steps"}})
    for flow in payload.get("authentication_flows", []) if isinstance(payload.get("authentication_flows"), list) else []:
        if not isinstance(flow, dict) or not str(flow.get("login_url") or "").strip():
            continue
        workflows.append(
            {
                "description": f"Authentication flow: {flow['login_url']}",
                "attributes": {"authentication_flow_hint": dict(flow)},
            }
        )
    return workflows, [], []


def records_to_inventory_manifest(
    records: Iterable[dict[str, Any]],
    *,
    target_id: str,
    target: str = "",
    source_ref: str = "",
    workflows: Iterable[dict[str, Any]] | None = None,
    technologies: Iterable[str] | None = None,
    parameters: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Build a canonical manifest dictionary from normalized recon records."""

    items: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    seen = set()
    candidate_count = 0
    for record in records:
        candidate_count += 1
        url = _canonical_url(str(record.get("url") or ""))
        if not url:
            gaps.append({"reason": "unparseable_url", "value": str(record.get("url") or "")[:500]})
            continue
        if not _in_scope(url, target):
            gaps.append({"reason": "out_of_scope", "value": url})
            continue
        if record.get("wildcard_suspected"):
            gaps.append({"reason": "wildcard_response", "value": url})
            continue
        parsed_url = urlparse(url)
        endpoint_identity = urlunparse(
            (parsed_url.scheme, parsed_url.netloc, parsed_url.path, parsed_url.params, "", "")
        )
        endpoint_key = ("endpoint", endpoint_identity)
        endpoint_id = _stable_id("endpoint", target_id, endpoint_identity)
        service_value = f"{parsed_url.scheme}://{parsed_url.netloc}"
        service_key = ("service", service_value)
        if service_key not in seen:
            items.append(
                {
                    "id": _stable_id("service", target_id, service_value),
                    "target_id": target_id,
                    "kind": "service",
                    "value": service_value,
                    "attributes": {
                        "interaction": {
                            "interface": "http",
                            "operations": [str(record.get("method") or "GET").upper()],
                "operation_provenance": record.get("operation_provenance", "inferred"),
                            "inputs": [],
                            "success_signals": [],
                            "failure_signals": [],
                            "evidence_refs": ([source_ref] if source_ref else []),
                        }
                    },
                }
            )
            seen.add(service_key)
        if endpoint_key not in seen:
            interaction = {
                "interface": "http",
                "operations": [str(record.get("method") or "GET").upper()],
                "operation_provenance": record.get("operation_provenance", "inferred"),
                "inputs": [],
                "success_signals": ([f"HTTP {record['status']}"] if record.get("status") else []),
                "failure_signals": [],
                "evidence_refs": ([source_ref] if source_ref else []),
            }
            endpoint_attributes: dict[str, Any] = {"interaction": interaction}
            if record.get("content_type"):
                endpoint_attributes["response"] = {
                    "content_type": str(record["content_type"]).split(";", 1)[0].strip().lower(),
                    "status": record.get("status"),
                }
            technology_attributes = {
                "clues": [str(value).strip() for value in record.get("technologies") or [] if str(value).strip()],
                "version_strings": [
                    str(value).strip() for value in record.get("version_strings") or [] if str(value).strip()
                ],
                "research_notes": [
                    str(value).strip() for value in record.get("research_notes") or [] if str(value).strip()
                ],
            }
            if any(technology_attributes.values()):
                endpoint_attributes["technology"] = technology_attributes
            items.append(
                {
                    "id": endpoint_id,
                    "target_id": target_id,
                    "kind": "endpoint",
                    "value": url,
                    "attributes": endpoint_attributes,
                }
            )
            seen.add(endpoint_key)
        for name, _value in parse_qsl(urlparse(url).query, keep_blank_values=True):
            parameter_key = ("parameter", endpoint_id, name)
            if parameter_key in seen:
                continue
            items.append(
                {
                    "id": _stable_id("parameter", target_id, f"{endpoint_id}:{name}"),
                    "target_id": target_id,
                    "kind": "parameter",
                    "value": name,
                    "attributes": {
                        "endpoint_id": endpoint_id,
                        "interaction": {
                            "interface": "http",
                            "operations": [str(record.get("method") or "GET").upper()],
                "operation_provenance": record.get("operation_provenance", "inferred"),
                            "inputs": [{"name": name, "location": "query"}],
                            "success_signals": [],
                            "failure_signals": [],
                            "evidence_refs": ([source_ref] if source_ref else []),
                        },
                    },
                }
            )
            seen.add(parameter_key)
        for technology in record.get("technologies") or []:
            technology = str(technology).strip()
            key = ("technology", technology.lower())
            if technology and key not in seen:
                items.append(
                    {
                        "id": _stable_id("technology", target_id, technology.lower()),
                        "target_id": target_id,
                        "kind": "technology",
                        "value": technology,
                        "attributes": {
                            "evidence_refs": ([source_ref] if source_ref else []),
                            "version_strings": list(record.get("version_strings") or []),
                            "research_notes": list(record.get("research_notes") or []),
                            "entrypoints": [url],
                        },
                    }
                )
                seen.add(key)
    for parameter in parameters or []:
        name = str(
            parameter.get("name") or parameter.get("parameter") or parameter.get("value") or ""
            if isinstance(parameter, dict)
            else parameter
        ).strip()
        key = ("parameter", "", name)
        if not name or key in seen:
            continue
        items.append(
            {
                "id": _stable_id("parameter", target_id, name),
                "target_id": target_id,
                "kind": "parameter",
                "value": name,
                "attributes": {
                    "interaction": {
                        "interface": "http",
                        "operations": ["GET"],
                        "operation_provenance": "inferred",
                        "inputs": [{"name": name, "location": "unknown"}],
                        "success_signals": [],
                        "failure_signals": [],
                        "evidence_refs": ([source_ref] if source_ref else []),
                    }
                },
            }
        )
        seen.add(key)
    for technology in technologies or []:
        value = str(technology).strip()
        key = ("technology", value.lower())
        if value and key not in seen:
            items.append(
                {
                    "id": _stable_id("technology", target_id, value.lower()),
                    "target_id": target_id,
                    "kind": "technology",
                    "value": value,
                    "attributes": {"evidence_refs": ([source_ref] if source_ref else [])},
                }
            )
            seen.add(key)
    for workflow in workflows or []:
        value = str(workflow.get("value") or workflow.get("description") or workflow.get("name") or "").strip()
        if not value:
            continue
        key = ("workflow", value)
        if key in seen:
            continue
        items.append(
            {
                "id": _stable_id("workflow", target_id, value),
                "target_id": target_id,
                "kind": "workflow",
                "value": value,
                "attributes": dict(workflow.get("attributes") or {}),
            }
        )
        seen.add(key)
    return {
        "schema_version": 1,
        "items": items,
        "unassessed_gaps": gaps,
        "extraction": {
            "source_artifact_count": 1 if source_ref else 0,
            "candidate_count": candidate_count,
            "added_count": len(items),
        },
    }


def write_inventory_manifest(path: str, manifest: dict[str, Any]) -> dict[str, Any]:
    """Atomically write and validate one inventory manifest."""

    absolute_path = _inventory_manifest_output_path(path)
    from modules.tools.memory import (
        _load_inventory_manifest,
        canonical_artifact_reference,
    )

    directory = os.path.dirname(absolute_path)
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".inventory-manifest-", suffix=".json", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(manifest, output, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        temporary_reference = canonical_artifact_reference(temporary)
        validated, digest = _load_inventory_manifest(temporary_reference)
        os.replace(temporary, absolute_path)
        # The persisted destination, not the staging file, is the authoritative
        # artifact. Re-open it before advertising a durable receipt.
        reference = canonical_artifact_reference(absolute_path)
        validated, digest = _load_inventory_manifest(reference)
        directory_descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

    return {
        "path": absolute_path,
        "artifact_ref": reference,
        "item_count": len(validated["items"]),
        "validation_status": "valid",
        "validation_scope": "inventory_schema",
        "sha256": digest,
    }


def _conversion_lineage(source_artifact: str, source_ref: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    """Record one explicit conversion link for a written inventory manifest."""

    try:
        from modules.tools.artifact import resolve_operation_artifact_path

        input_digest = file_digest(resolve_operation_artifact_path(source_artifact))
    except (OSError, TypeError, ValueError):
        input_digest = None
    link = make_lineage_link(
        input_ref=source_ref,
        output_ref=str(result.get("artifact_ref") or ""),
        producer_role=INVENTORY_CONVERSION,
        input_digest=input_digest,
        output_digest=result.get("sha256"),
    )
    return lineage_to_payload([link]) if link is not None else []


def _inventory_manifest_output_path(path: str) -> str:
    """Resolve one manifest output path inside the current operation root."""

    if not path:
        raise ValueError("inventory manifest output path is required")
    from modules.tools.memory import _operation_output_root

    operation_root = os.path.realpath(_operation_output_root())
    candidate_path = path if os.path.isabs(path) else os.path.join(operation_root, path)
    absolute_path = os.path.realpath(candidate_path)
    if os.path.commonpath((absolute_path, operation_root)) != operation_root:
        raise ValueError(f"Inventory manifest output must remain inside the operation output root: {operation_root}")
    return absolute_path


def _canonicalize_inventory_manifest_source(
    manifest: dict[str, Any],
    *,
    target_id: str,
) -> dict[str, Any]:
    """Normalize a compatible inventory fragment without changing its source artifact.

    Earlier mapping agents sometimes placed a single resolved target ID at the
    document level. That is unambiguous only when it is the target requested by
    the controller, so expand it to missing item-level target IDs at this
    boundary. Every source must otherwise already have canonical item identity
    fields before consolidation; merging arbitrary ``items`` JSON is unsafe.
    """

    from modules.tools.memory import INVENTORY_MANIFEST_ITEM_KINDS, _normalize_inventory_interaction

    normalized = json.loads(json.dumps(manifest))
    schema_version = normalized.get("schema_version")
    if schema_version not in {None, 1}:
        raise ValueError("inventory_manifest source schema_version must be 1")
    items = normalized.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("inventory_manifest source items must be a non-empty list")
    gaps = normalized.get("unassessed_gaps")
    if not isinstance(gaps, list):
        raise ValueError("inventory_manifest source unassessed_gaps must be a list")
    document_target_id = str(normalized.get("target_id") or "").strip()
    if document_target_id and document_target_id != target_id:
        raise ValueError("inventory_manifest source target_id does not match the resolved synthesis target")

    item_ids = set()
    allowed_kinds = set(INVENTORY_MANIFEST_ITEM_KINDS)
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"inventory_manifest source item {index} must be an object")
        if not str(item.get("target_id") or "").strip() and document_target_id:
            item["target_id"] = document_target_id
        item_id = str(item.get("id") or "").strip()
        item_target_id = str(item.get("target_id") or "").strip()
        kind = str(item.get("kind") or "").strip()
        value = str(item.get("value") or "").strip()
        if not item_id or not item_target_id or kind not in allowed_kinds or not value:
            raise ValueError(
                f"inventory_manifest source item {index} requires id, target_id, supported kind, and value"
            )
        if item_target_id != target_id:
            raise ValueError(f"inventory_manifest source item {index} target_id does not match the resolved target")
        if item_id in item_ids:
            raise ValueError("inventory_manifest source item ids must be unique")
        item_ids.add(item_id)
        if kind == "endpoint":
            parsed_value = urlparse(value)
            if parsed_value.scheme not in {"http", "https"} or not parsed_value.netloc:
                raise ValueError(
                    f"inventory_manifest source item {item_id} at $.items[{index}].value "
                    "requires an absolute HTTP(S) URL"
                )
        if "attributes" in item and not isinstance(item["attributes"], dict):
            raise ValueError(f"inventory_manifest source item {item_id} attributes must be an object")
        attributes = item.setdefault("attributes", {})
        _normalize_inventory_interaction(item_id, attributes)
        interaction = attributes.get("interaction", {})
        if isinstance(interaction, dict) and interaction.get("interface") == "http":
            from modules.operation_plugins.web.comparison import inventory_comparison_contract

            inventory_comparison_contract([item], [item_id])
    normalized["schema_version"] = 1
    excluded_ids = set()
    retained = []
    candidates = normalized.setdefault("route_candidates", [])
    if not isinstance(candidates, list):
        raise ValueError("inventory_manifest route_candidates must be a list")
    for item in items:
        attributes = item["attributes"]
        client_route = attributes.get("client_route")
        registration = attributes.get("registration")
        route = client_route.get("url") if isinstance(client_route, dict) else None
        if not route and isinstance(registration, dict):
            route = registration.get("url")
        if item["kind"] == "endpoint":
            route = item["value"]
        parsed = urlparse(str(route or ""))
        classification = classify_client_route(parsed.path) if parsed.scheme in {"http", "https"} else "concrete"
        if classification != "concrete":
            excluded_ids.add(item["id"])
            if classification != "fragment":
                candidates.append({"value": route, "classification": classification})
        else:
            retained.append(item)
    normalized["items"] = [
        item for item in retained if item["attributes"].get("endpoint_id") not in excluded_ids
    ]
    return normalized


def _read_inventory_source(
    source_artifact: str,
    *,
    source_format: str = "auto",
    target_id: str = "target-1",
    target: str = "",
) -> tuple[str, str, dict[str, Any]]:
    """Read one supported artifact into a validated in-memory inventory manifest."""

    from modules.tools.artifact import resolve_operation_artifact_path
    from modules.tools.memory import canonical_artifact_reference

    source_path = resolve_operation_artifact_path(source_artifact)
    source_ref = canonical_artifact_reference(source_path)
    with open(source_path, encoding="utf-8", errors="replace") as source:
        text = source.read()
    normalized_format = str(source_format or "auto").strip().lower().replace("-", "_")
    normalized_format = RECON_FORMAT_ALIASES.get(normalized_format, normalized_format)
    if normalized_format == "auto":
        normalized_format = _infer_format(text)
    if normalized_format not in {*PARSERS, "inventory_manifest", "html", "http_capture"}:
        raise ValueError(f"source_format must be auto or one of: {', '.join(SUPPORTED_RECON_FORMATS)}")
    bound_target, resolved_target_id = resolve_inventory_target(target or target_id, target_id)
    if normalized_format == "inventory_manifest":
        try:
            manifest = json.loads(text)
        except json.JSONDecodeError as error:
            raise ValueError("inventory_manifest source must be a JSON object") from error
        if not isinstance(manifest, dict):
            raise ValueError("inventory_manifest source must be a JSON object")
        return source_ref, normalized_format, _canonicalize_inventory_manifest_source(
            manifest,
            target_id=resolved_target_id,
        )

    if normalized_format == "http_capture":
        from modules.tools.http_capture_inventory import http_capture_inventory

        manifest = http_capture_inventory(
            text, target=bound_target, target_id=resolved_target_id, source_ref=source_ref,
        )
        if not manifest.get("items"):
            raise ValueError(
                f"http_capture source produced no in-scope inventory items: {source_artifact} ({source_ref})"
            )
        return source_ref, normalized_format, manifest
    if normalized_format == "html":
        from modules.tools.html_request_inventory import html_inventory

        manifest = html_inventory(
            text, page_url=bound_target, target=bound_target, target_id=resolved_target_id, source_ref=source_ref,
        )
        if not manifest.get("items"):
            raise ValueError(
                f"html source produced no in-scope inventory items: {source_artifact} ({source_ref})"
            )
        return source_ref, normalized_format, manifest
    if normalized_format == "openapi":
        try:
            return source_ref, normalized_format, contract_inventory(
                text, document_url=bound_target.rstrip("/") + "/", target=bound_target,
                target_id=resolved_target_id, source_ref=source_ref,
            )
        except (TypeError, AttributeError, KeyError) as error:
            raise ValueError("Malformed API operation declarations") from error
    records = PARSERS[normalized_format](text)
    if normalized_format == "ffuf":
        _mark_ffuf_wildcard_records(records)
    if not records:
        message = f"No inventory candidates were parsed from {normalized_format} output"
        try:
            detected_format = _infer_format(text)
        except ValueError:
            pass
        else:
            if detected_format != normalized_format:
                message += (
                    f"; detected source format {detected_format}. "
                    f'Retry with source_format="{detected_format}" or source_format="auto"'
                )
        raise ValueError(message)
    if _canonical_url(bound_target):
        for record in records:
            if str(record.get("url") or "").startswith("/"):
                record["url"] = urljoin(bound_target.rstrip("/") + "/", str(record["url"]).lstrip("/"))
    workflows, technologies, parameters = _structured_inventory_fields(
        text,
        normalized_format,
        source_ref=source_ref,
    )
    manifest = records_to_inventory_manifest(
        records,
        target_id=resolved_target_id,
        target=bound_target,
        source_ref=source_ref,
        workflows=workflows,
        technologies=technologies,
        parameters=parameters,
    )
    if normalized_format == "client_bundle_inventory":
        payload = _json_values(text)[0]
        attach_client_bundle_evidence(manifest, payload, target=bound_target, target_id=resolved_target_id)
        manifest["route_candidates"] = [*payload.get("route_candidates", []), *[
            {"value": route, "classification": classify_client_route(route)}
            for route in [*payload["api_paths"], *payload["spa_routes"]]
            if classify_client_route(route) in {"pattern", "template"}
        ]]
        for candidate in payload.get("route_candidates", []):
            if candidate not in manifest["route_candidates"]:
                manifest["route_candidates"].append(candidate)
    if not manifest["items"]:
        raise ValueError("Recon output produced no in-scope inventory items")
    return source_ref, normalized_format, manifest


def _inventory_item_identity(item: dict[str, Any]) -> str:
    """Return the stable semantic identity used while combining inventories."""

    kind = str(item.get("kind") or "")
    value = item.get("value")
    if kind == "technology":
        # Technology IDs are created from a lower-cased value. Keep consolidation
        # aligned with that identity so sources that spell a technology differently
        # do not survive as separate items with the same deterministic ID.
        value = str(value or "").casefold()
    identity = {"target_id": item.get("target_id"), "kind": kind, "value": value,
                "semantic_key": item.get("attributes", {}).get("semantic_key")}
    if kind == "parameter":
        attributes = item.get("attributes", {})
        identity["endpoint_id"] = attributes.get("endpoint_id")
        inputs = attributes.get("interaction", {}).get("inputs", [])
        identity["locations"] = sorted({entry["location"] for entry in inputs
                                        if entry.get("name") == value and entry.get("location")})
        # Unbound legacy parameters must not collapse across unrelated source records.
        if not identity["endpoint_id"]:
            identity["unbound_id"] = item.get("id")
    return json.dumps(
        identity,
        sort_keys=True,
        separators=(",", ":"),
    )


def _merge_inventory_value(existing: Any, incoming: Any) -> Any:
    """Combine complementary attributes while retaining the first deterministic value on conflict."""

    if existing == incoming:
        return existing
    if isinstance(existing, dict) and isinstance(incoming, dict):
        merged = json.loads(json.dumps(existing))
        for key, value in incoming.items():
            if key == "http_comparison":
                if merged.get("http_comparison_conflict"):
                    continue
                if key in merged and merged[key] != value:
                    merged.pop(key)
                    merged["http_comparison_conflict"] = True
                    continue
            merged[key] = _merge_inventory_value(merged[key], value) if key in merged else value
        return merged
    if isinstance(existing, list) and isinstance(incoming, list):
        return [*existing, *(value for value in incoming if value not in existing)]
    return existing


def _merge_inventory_manifests(sources: Iterable[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """Merge source manifests without losing source references or duplicate suppression."""

    items_by_identity: dict[str, dict[str, Any]] = {}
    gaps: list[Any] = []
    source_count = 0
    candidate_count = 0
    route_candidates = []
    mapping_coverage = []
    for source_ref, manifest in sources:
        source_count += 1
        for candidate in manifest.get("route_candidates", []):
            if candidate not in route_candidates:
                route_candidates.append(candidate)
        for coverage in manifest.get("mapping_coverage", []):
            if coverage not in mapping_coverage:
                mapping_coverage.append(coverage)
        for gap in manifest.get("unassessed_gaps", []):
            if gap not in gaps:
                gaps.append(gap)
        for raw_item in manifest.get("items", []):
            if not isinstance(raw_item, dict):
                continue
            candidate_count += 1
            item = json.loads(json.dumps(raw_item))
            attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
            item["attributes"] = attributes
            provenance = attributes.setdefault("source_artifact_refs", [])
            if source_ref not in provenance:
                provenance.append(source_ref)
            identity = _inventory_item_identity(item)
            if identity not in items_by_identity:
                items_by_identity[identity] = item
                continue
            existing = items_by_identity[identity]
            existing_attrs = existing.get("attributes") if isinstance(existing.get("attributes"), dict) else {}
            existing["attributes"] = _merge_inventory_value(existing_attrs, attributes)
            if isinstance(existing_attrs.get("interaction"), dict) and isinstance(attributes.get("interaction"), dict):
                set_operation_provenance(
                    existing["attributes"]["interaction"],
                    merge_operation_provenance(existing_attrs["interaction"], attributes["interaction"]),
                )
    items = [items_by_identity[identity] for identity in sorted(items_by_identity)]
    if not items:
        raise ValueError("No valid in-scope inventory items were available for consolidation")
    return {
        "schema_version": 1,
        "items": items,
        "unassessed_gaps": gaps,
        "route_candidates": route_candidates,
        "mapping_coverage": mapping_coverage,
        "extraction": {
            "source_artifact_count": source_count,
            "candidate_count": candidate_count,
            "added_count": len(items),
        },
    }


class InventorySynthesisError(ValueError):
    """Carry source diagnostics when no usable inventory remains."""

    def __init__(self, rejected_sources: list[dict[str, Any]]):
        self.rejected_sources = rejected_sources
        super().__init__("No valid in-scope inventory items from sources: " + json.dumps(rejected_sources))


def _validate_consolidation_source(manifest: dict[str, Any]) -> dict[str, Any]:
    """Apply the canonical loader to a private staging artifact before merging."""

    from modules.tools.memory import _load_inventory_manifest, _operation_output_root, canonical_artifact_reference

    descriptor, path = tempfile.mkstemp(prefix=".inventory-source-", suffix=".json", dir=_operation_output_root())
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(manifest, output)
        validated, _digest = _load_inventory_manifest(canonical_artifact_reference(path), persist_normalization=False)
        return validated
    finally:
        os.unlink(path)


def consolidate_recon_artifacts(
    source_artifacts: Iterable[str],
    output_file: str,
    *,
    target_id: str = "target-1",
    target: str = "",
    mapping_coverage: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create one validated inventory manifest from supported operation artifacts.

    This controller-facing entry point intentionally is not decorated as a tool.
    Unsupported artifacts are reported and skipped so one unrelated evidence file
    cannot discard valid recon output from another mapping workstream.
    """

    processed = []
    processed_details = []
    skipped = []
    for artifact in dict.fromkeys(str(value) for value in source_artifacts if str(value).strip()):
        try:
            source_ref, _source_format, manifest = _read_inventory_source(
                artifact,
                target_id=target_id,
                target=target,
            )
            # Merge complementary records before the canonical loader deduplicates endpoints.
            manifest = _validate_consolidation_source(_merge_inventory_manifests([(source_ref, manifest)]))
        except (OSError, TypeError, ValueError) as error:
            from modules.tools.artifact import resolve_operation_artifact_path

            code = "unsupported_recon_source"
            digest = "unavailable"
            try:
                with open(resolve_operation_artifact_path(artifact), "rb") as source:
                    raw_source = source.read()
                digest = hashlib.sha256(raw_source).hexdigest()
                _infer_format(raw_source.decode("utf-8", errors="replace"))
                code = "rejected_inventory_source"
            except (OSError, TypeError, ValueError):
                pass
            skipped.append({"source_artifact": artifact, "source_sha256": digest,
                            "reason": str(error), "code": code})
            continue
        processed.append((source_ref, manifest))
        processed_details.append({"source_artifact": source_ref, "source_format": _source_format})
    if not processed:
        raise InventorySynthesisError(skipped)
    manifest = _merge_inventory_manifests(processed)
    if not manifest.get("items"):
        raise InventorySynthesisError(skipped)
    manifest["unassessed_gaps"].extend(
        dict(entry) for entry in skipped if entry["code"] == "rejected_inventory_source"
    )
    if mapping_coverage is not None:
        mapping_coverage = json.loads(json.dumps(mapping_coverage))
        accepted_refs = {reference for reference, _manifest in processed}
        rejected_refs = {entry["source_artifact"] for entry in skipped}
        for coverage in mapping_coverage:
            provider_refs = set(coverage.get("source_artifact_refs", []))
            if provider_refs & rejected_refs and not provider_refs & accepted_refs:
                coverage["complete"] = False
                coverage["rejected_sources"] = [entry for entry in skipped
                                                if entry["source_artifact"] in provider_refs]
        manifest["mapping_coverage"] = mapping_coverage
        manifest["unassessed_gaps"].extend(
            f"Mapping workstream {coverage['workstream']} is incomplete: "
            + ("; ".join(str(task.get("reason") or task["status"]) for task in coverage["tasks"])
               or "no terminal provider evidence")
            for coverage in mapping_coverage if not coverage["complete"]
        )
    result = write_inventory_manifest(output_file, manifest)
    result.update(
        {
            "source_artifacts": [reference for reference, _manifest in processed],
            "processed_artifacts": processed_details,
            "skipped_artifacts": skipped,
            "artifact_lineage": [
                entry
                for detail in processed_details
                for entry in _conversion_lineage(
                    detail["source_artifact"], detail["source_artifact"], result
                )
            ],
        }
    )
    return result


@tool(
    inputSchema={
        "json": {
            "type": "object",
            "properties": {
                "source_artifact": {
                    "type": "string",
                    "description": (
                        "Canonical artifact reference, safe absolute path, or relative current-operation path "
                        "containing supported recon output or an inventory manifest. Relative paths resolve from "
                        "artifacts/ first, then from the operation output directory."
                    ),
                },
                "output_file": {
                    "type": "string",
                    "description": "Path for the additional validated version-1 inventory manifest.",
                },
                "source_format": {
                    "type": "string",
                    "enum": ["auto", *SUPPORTED_RECON_FORMATS],
                    "description": "Canonical recon or inventory-manifest format. Defaults to auto detection.",
                },
                "target_id": {
                    "type": "string",
                    "description": "Logical operation target ID. Defaults to target-1.",
                },
                "target": {
                    "type": "string",
                    "description": "Optional logical target ID or registered target value used for scope filtering.",
                },
            },
            "required": ["source_artifact", "output_file"],
        }
    }
)
def recon_output_to_inventory_manifest(
    source_artifact: str,
    output_file: str,
    source_format: str = "auto",
    target_id: str = "target-1",
    target: str = "",
) -> str:
    """Convert recon output or validate-copy an inventory manifest.

    Validation covers inventory schema only, not assigned task coverage or semantic evidence support.
    """

    source_ref, normalized_format, manifest = _read_inventory_source(
        source_artifact,
        source_format=source_format,
        target_id=target_id,
        target=target,
    )
    if not manifest.get("items"):
        raise ValueError(
            f"{normalized_format} source produced no in-scope inventory items: {source_artifact} ({source_ref})"
        )
    if normalized_format == "inventory_manifest":
        output_path = _inventory_manifest_output_path(output_file)
        from modules.tools.artifact import resolve_operation_artifact_path

        if output_path == os.path.realpath(resolve_operation_artifact_path(source_artifact)):
            raise ValueError("inventory manifest output_file must differ from source_artifact")
        result = write_inventory_manifest(output_file, manifest)
        result.update(
            {
                "source_artifact": source_ref,
                "source_format": normalized_format,
                "artifact_lineage": _conversion_lineage(source_artifact, source_ref, result),
            }
        )
        return json.dumps(result, sort_keys=True)
    result = write_inventory_manifest(output_file, manifest)
    result.update(
        {
            "source_artifact": source_ref,
            "source_format": normalized_format,
            "artifact_lineage": _conversion_lineage(source_artifact, source_ref, result),
        }
    )
    return json.dumps(result, sort_keys=True)

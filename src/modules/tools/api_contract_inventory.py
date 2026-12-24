"""Authoritative OpenAPI/Swagger request declarations with bounded reference resolution."""

from datetime import date, datetime
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

import yaml

from modules.tools.http_request_usages import attach_usage, request_usage, symbolic

_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
_MAX_DOCUMENT_BYTES = 4_000_000


def parse_schema_document(text: str) -> dict:
    """Accept supported API contracts, never an HTML/SPA response or arbitrary YAML."""
    if len(text.encode()) > _MAX_DOCUMENT_BYTES:
        raise ValueError("API document exceeds size limit")
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError("Malformed API document") from error
    if not isinstance(document, dict):
        raise ValueError("Schema document must be an object")

    # Reject recursive YAML aliases before serialization or reference traversal.
    visited_nodes = 0

    def check(value, ancestors=frozenset(), depth=0):
        nonlocal visited_nodes
        visited_nodes += 1
        if visited_nodes > 50_000:
            raise ValueError("Schema document exceeds traversal limit")
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if not isinstance(value, (dict, list)):
            return value
        if depth > 64 or id(value) in ancestors:
            raise ValueError("Recursive or excessively nested schema document")
        if isinstance(value, dict):
            return {key: check(child, ancestors | {id(value)}, depth + 1) for key, child in value.items()}
        return [check(child, ancestors | {id(value)}, depth + 1) for child in value]

    return check(document)


def parse_api_document(text: str) -> dict:
    """Validate a supported API root contract."""
    document = parse_schema_document(text)
    if not isinstance(document.get("paths"), dict):
        raise ValueError("API document must declare paths")
    if document.get("swagger") != "2.0" and not str(document.get("openapi", "")).startswith("3."):
        raise ValueError("Unsupported API document version")
    return document


def contract_inventory(
    text: str,
    *,
    document_url: str,
    target: str,
    target_id: str,
    source_ref: str,
    discovery_context: dict | None = None,
    documents: dict | None = None,
) -> dict:
    """Convert contract operations to usages; unresolved schemas remain explicit gaps."""
    root = parse_api_document(text)
    cache = {document_url: root, **(documents or {})}
    gaps = []
    manifest = {"schema_version": 1, "items": [], "unassessed_gaps": gaps}
    context = discovery_context or {"mode": "unknown"}
    traversed = 0

    def resolve(value, base=document_url, seen=frozenset(), depth=0):
        nonlocal traversed
        traversed += 1
        if depth > 32 or traversed > 20_000:
            gaps.append({"reason": "api_reference_limit", "document": base})
            return {"unresolved": True}
        if isinstance(value, list):
            return [resolve(entry, base, seen, depth + 1) for entry in value]
        if not isinstance(value, dict):
            return value
        if "$ref" not in value:
            return {key: resolve(entry, base, seen, depth + 1) for key, entry in value.items()}
        reference = urljoin(base, str(value["$ref"]))
        address, fragment = urldefrag(reference)
        if reference in seen or address not in cache:
            gaps.append(
                {
                    "reason": "unresolved_api_reference",
                    "reference": reference,
                    "detail": "cycle" if reference in seen else "document_unavailable",
                }
            )
            return {"$ref": reference, "unresolved": True}
        current = cache[address]
        try:
            if fragment:
                if not fragment.startswith("/"):
                    raise KeyError(fragment)
                for token in fragment[1:].split("/"):
                    token = unquote(token).replace("~1", "/").replace("~0", "~")
                    current = current[int(token)] if isinstance(current, list) else current[token]
        except (KeyError, IndexError, ValueError, TypeError):
            gaps.append({"reason": "unresolved_api_reference", "reference": reference, "detail": "missing_pointer"})
            return {"$ref": reference, "unresolved": True}
        result = resolve(current, address, seen | {reference}, depth + 1)
        return result

    for path, raw_path_item in root["paths"].items():
        if not isinstance(path, str) or not path.startswith("/") or not isinstance(raw_path_item, dict):
            continue
        item = resolve(raw_path_item)
        for method, operation in item.items():
            if method not in _METHODS or not isinstance(operation, dict):
                continue
            servers = operation.get("servers", item.get("servers", root.get("servers", [])))
            if root.get("swagger") == "2.0":
                parsed = urlsplit(document_url)
                servers = [
                    {"url": f"{scheme}://{root.get('host', parsed.netloc)}{root.get('basePath', '')}"}
                    for scheme in operation.get("schemes", root.get("schemes", [parsed.scheme]))
                ]
            if not servers:
                servers = [{"url": "/"}]
            params = {}
            for parameter in [*item.get("parameters", []), *operation.get("parameters", [])]:
                if isinstance(parameter, dict) and "name" in parameter and "in" in parameter:
                    params[(parameter["in"], parameter["name"])] = parameter
            entries, headers, body_params = [], [], []
            for (location, name), parameter in params.items():
                entry = {
                    "name": name,
                    "location": location,
                    "required": bool(parameter.get("required")),
                    "schema": parameter.get("schema", parameter),
                    "value": symbolic(name),
                }
                if location == "header":
                    headers.append(entry)
                elif location in {"body", "formData"}:
                    body_params.append(entry)
                else:
                    entries.append(entry)
            request_body = operation.get("requestBody", {})
            alternatives = list(request_body.get("content", {}).items())
            if body_params:
                alternatives = [
                    (media, {"parameters": body_params})
                    for media in operation.get("consumes", root.get("consumes", ["application/json"]))
                ]
            for server in servers:
                server_url = str(server.get("url", "/"))
                for name, variable in server.get("variables", {}).items():
                    if "default" in variable:
                        server_url = server_url.replace("{" + name + "}", str(variable["default"]))
                url = urljoin(document_url, server_url).rstrip("/") + path
                for media_type, schema in alternatives or [(None, None)]:
                    body = (
                        {
                            "state": "schema",
                            "media_type": media_type,
                            "schema": schema,
                            "required": bool(request_body.get("required") or any(p["required"] for p in body_params)),
                        }
                        if media_type
                        else {"state": "absent"}
                    )
                    usage = request_usage(method, url, parameters=entries, headers=headers, body=body)
                    before = len(manifest["items"])
                    attach_usage(
                        manifest,
                        usage,
                        target=target,
                        target_id=target_id,
                        evidence={
                            "kind": "api_contract",
                            "source_artifact": source_ref,
                            "document_url": document_url,
                            "operation_pointer": f"/paths/{path.replace('~', '~0').replace('/', '~1')}/{method}",
                            "discovery_context": context,
                        },
                    )
                    if len(manifest["items"]) > before:
                        attributes = manifest["items"][-1]["attributes"]
                        attributes["api_contract"] = {
                            "authoritative": True,
                            "security": operation.get("security", root.get("security", [])),
                            "security_schemes": root.get("components", {}).get(
                                "securitySchemes", root.get("securityDefinitions", {})
                            ),
                        }
    return manifest


def api_document_records(text: str) -> list[dict]:
    """Validate an API source before the converter's normal scoped manifest path."""
    parse_api_document(text)
    return [{"url": "https://api-document.invalid/"}]


def external_references(document: dict) -> list[str]:
    """Return external reference addresses without traversing unbounded aliases."""
    found, seen, pending = set(), set(), [document]
    while pending and len(seen) < 20_000:
        value = pending.pop()
        if isinstance(value, (dict, list)):
            if id(value) in seen:
                continue
            seen.add(id(value))
            if isinstance(value, dict):
                reference = value.get("$ref")
                if isinstance(reference, str) and not reference.startswith("#"):
                    found.add(reference.split("#", 1)[0])
                pending.extend(value.values())
            else:
                pending.extend(value)
    return sorted(found)

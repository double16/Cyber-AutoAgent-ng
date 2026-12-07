"""Web-owned matching of frozen request usages to actual execution inputs."""

import json
from urllib.parse import parse_qsl, urlsplit

import jsonschema
from referencing import Registry
from referencing.exceptions import Unresolvable

from modules.tools.http_request_usages import request_usage


def normalized_usage(usage: dict, base: str) -> dict:
    """Canonicalize source URLs without changing declared input values or schemas."""
    from urllib.parse import urljoin

    value = request_usage(
        usage["method"],
        urljoin(base, usage["url"]),
        parameters=usage.get("parameters"),
        headers=usage.get("headers"),
        body=usage.get("body"),
    )
    value.pop("id")
    parsed = urlsplit(value["url"])
    port = parsed.port
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != (443 if parsed.scheme == "https" else 80):
        host += f":{port}"
    value["url"] = parsed._replace(netloc=host, path=parsed.path or "/").geturl()
    value["headers"] = [{**entry, "name": entry["name"].lower()} for entry in value["headers"]]
    for field in ("parameters", "headers"):
        value[field] = sorted(value[field], key=lambda entry: json.dumps(entry, sort_keys=True))
    return value


def declaration_matches(assigned: dict, declaration: dict, base: str) -> bool:
    """A declaration for another method/body is related context, never the assigned usage."""
    candidate = declaration.get("request_usage")
    if not isinstance(candidate, dict):
        return False
    try:
        return normalized_usage(assigned, base) == normalized_usage(candidate, base)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def request_bindings(usage: dict, request: dict) -> dict | None:
    """Return concrete bindings only for a complete execution of the frozen usage.

    Response status is deliberately irrelevant here: this establishes execution, not support.
    """
    try:
        actual = urlsplit(request["url"])
        expected = urlsplit(usage["url"])
        if request["method"].upper() != usage["method"] or (
            actual.scheme.lower(),
            actual.hostname,
            actual.port or (443 if actual.scheme == "https" else 80),
        ) != (expected.scheme.lower(), expected.hostname, expected.port or (443 if expected.scheme == "https" else 80)):
            return None
        bindings = {}
        actual_parts, expected_parts = (actual.path or "/").split("/"), (expected.path or "/").split("/")
        if len(actual_parts) != len(expected_parts):
            return None
        for index, (wanted, found) in enumerate(zip(expected_parts, actual_parts, strict=True)):
            if wanted == found and "__CLIENT_DYNAMIC__" not in found and not found.startswith("{"):
                continue
            if wanted == "__CLIENT_DYNAMIC__" or (wanted.startswith("{") and wanted.endswith("}")):
                if not found or found == wanted:
                    return None
                bindings[f"path:{index}"] = found
            else:
                return None
        pairs = parse_qsl(actual.query, keep_blank_values=True)
        query = dict(pairs)
        if len(query) != len(pairs):
            return None  # Ambiguous repeated inputs need an explicit array-aware adapter.
        headers = {key.lower(): value for key, value in (request.get("headers") or {}).items()}
        for entry in [*usage.get("parameters", []), *usage.get("headers", [])]:
            location, name = entry.get("location", "query"), entry["name"]
            if location == "path":
                continue
            if location not in {"header", "query"}:
                return None
            values = headers if location == "header" else query
            key = name.lower() if location == "header" else name
            if key not in values:
                if entry.get("required", True):
                    return None
                continue
            declared = entry.get("value", {})
            value = values[key]
            if declared.get("state") == "literal" and str(declared["value"]) != str(value):
                return None
            if declared.get("state") != "literal" and (not value or "__CLIENT_DYNAMIC__" in str(value)):
                return None
            bindings[f"{location}:{name}"] = value
        body = usage.get("body", {"state": "absent"})
        actual_body = request.get("body")
        if body["state"] == "absent":
            if actual_body is not None:
                return None
        elif body["state"] == "literal":
            if actual_body != body["value"]:
                return None
        elif actual_body is None:
            if body.get("required", True):
                return None
        else:
            media = body.get("media_type")
            if media and headers.get("content-type", "").split(";", 1)[0].strip().lower() != media.lower():
                return None
            if body["state"] == "schema":
                schema = body.get("schema", {})
                schema = schema.get("schema", schema)
                # Unsupported encodings remain gaps; do not pretend opaque bytes validate a schema.
                if not media or not media.endswith(("/json", "+json")):
                    return None
                try:
                    value = json.loads(actual_body)
                    jsonschema.validate(value, schema, registry=Registry())
                except (jsonschema.ValidationError, jsonschema.SchemaError, Unresolvable, ValueError, TypeError):
                    return None
            bindings["body"] = actual_body
        return bindings
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def unsuccessful_operation_evidence(references: list[str], read_document) -> bool:
    """Identify claims of intended success backed only by captured unsuccessful requests.

    Unknown formats or independent policy evidence require semantic review and do not match.
    This check does not infer a vulnerability, denial, or success from a status code.
    """
    responses = []
    for reference in references:
        try:
            document = read_document(reference)
        except (OSError, ValueError, TypeError):
            return False
        if not isinstance(document, dict):
            return False
        if isinstance(document.get("response"), dict) and isinstance(document.get("request"), dict):
            responses.append(document["response"])
        elif "responses" in document:
            authenticated = document["responses"]
            anonymous = document.get("unauthenticated_responses", [])
            if not isinstance(authenticated, list) or not isinstance(anonymous, list):
                return False
            responses.extend(authenticated)
            responses.extend(anonymous)
        elif "body" in document and ("status" in document or "status_code" in document):
            responses.append(document)
        else:
            return False
    return bool(responses) and all(
        isinstance(response, dict)
        and isinstance(response.get("status_code", response.get("status")), int)
        and 400 <= response.get("status_code", response.get("status")) <= 599
        for response in responses
    )


def read_capture_document(reference: str):
    """Read a current-operation artifact through the standard resolver."""
    from modules.tools.artifact import resolve_operation_artifact_path

    with open(resolve_operation_artifact_path(reference), encoding="utf-8") as stream:
        return json.load(stream)

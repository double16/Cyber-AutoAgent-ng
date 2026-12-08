"""Web-owned matching of frozen request usages to actual execution inputs."""

import json
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

import jsonschema
from referencing import Registry
from referencing.exceptions import Unresolvable

from modules.operation_plugins.web.request_usage import request_contract_diagnostics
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
    for collection in ("parameters", "headers"):
        value[collection] = sorted(value[collection], key=lambda entry: json.dumps(entry, sort_keys=True))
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
    if request_contract_diagnostics(usage):
        return None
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


def missing_request_inputs(usage: dict, request: dict) -> list[str]:
    """Report execution mismatch fields without exposing input values or inferring support."""
    if request_bindings(usage, request) is not None:
        return []
    fields = []
    if request.get("method", "").upper() != usage.get("method"):
        fields.append("method")
    actual = urlsplit(request.get("url", ""))
    expected = urlsplit(usage.get("url", ""))
    if (actual.scheme, actual.netloc, actual.path) != (expected.scheme, expected.netloc, expected.path):
        fields.append("url")
    query = dict(parse_qsl(urlsplit(request.get("url", "")).query, keep_blank_values=True))
    headers = {name.lower(): value for name, value in (request.get("headers") or {}).items()}
    for entry in [*usage.get("parameters", []), *usage.get("headers", [])]:
        location, name = entry.get("location", "query"), entry["name"]
        values = headers if location == "header" else query
        if location in {"query", "header"} and entry.get("required", True):
            if (name.lower() if location == "header" else name) not in values:
                fields.append(f"{location}:{name}")
            elif entry.get("value", {}).get("state") == "literal":
                value = values[name.lower() if location == "header" else name]
                if str(value) != str(entry["value"]["value"]):
                    fields.append(f"{location}:{name}")
    body = usage.get("body", {})
    if body.get("state", "absent") != "absent" and body.get("required", True) and request.get("body") is None:
        fields.append("body")
    return fields or ["input_shape_or_value"]


@dataclass
class ComparisonEvidenceReview:
    """Recognized responses and non-response evidence remain independent."""

    responses: list[dict] = field(default_factory=list)
    contextual_refs: list[str] = field(default_factory=list)
    unreadable_refs: list[str] = field(default_factory=list)
    unsupported_refs: list[str] = field(default_factory=list)

    @property
    def only_unsuccessful_responses(self) -> bool:
        return bool(self.responses) and all(
            isinstance(response.get("status_code", response.get("status")), int)
            and 400 <= response.get("status_code", response.get("status")) <= 599
            for response in self.responses
        )


def review_comparison_evidence(references: list[str], read_document) -> ComparisonEvidenceReview:
    """Aggregate every citation without treating unknown documents as policy proof."""
    review = ComparisonEvidenceReview()
    for reference in dict.fromkeys(references):
        try:
            document = read_document(reference)
        except OSError:
            review.unreadable_refs.append(reference)
            continue
        except (ValueError, TypeError):
            review.contextual_refs.append(reference)
            continue
        if not isinstance(document, dict):
            review.unsupported_refs.append(reference)
            continue
        if isinstance(document.get("response"), dict) and isinstance(document.get("request"), dict):
            responses = [document["response"]]
        elif "responses" in document:
            authenticated = document["responses"]
            anonymous = document.get("unauthenticated_responses", [])
            if not isinstance(authenticated, list) or not isinstance(anonymous, list):
                review.unsupported_refs.append(reference)
                continue
            responses = [*authenticated, *anonymous]
        elif "body" in document and ("status" in document or "status_code" in document):
            responses = [document]
        else:
            review.contextual_refs.append(reference)
            continue
        for response in responses:
            if (isinstance(response, dict)
                    and type(response.get("status_code", response.get("status"))) is int
                    and 100 <= response.get("status_code", response.get("status")) <= 599):
                review.responses.append(response)
            else:
                review.unsupported_refs.append(reference)
    return review


def unsuccessful_operation_evidence(references: list[str], read_document) -> bool:
    """Compatibility wrapper: additional context cannot erase known unsuccessful responses."""
    return review_comparison_evidence(references, read_document).only_unsuccessful_responses


def read_capture_document(reference: str):
    """Read a current-operation artifact through the standard resolver."""
    from modules.tools.artifact import resolve_operation_artifact_path

    with open(resolve_operation_artifact_path(reference), encoding="utf-8") as stream:
        return json.load(stream)

"""Web-owned matching of frozen request usages to actual execution inputs."""

import email
import json
import string
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

import jsonschema
from referencing import Registry
from referencing.exceptions import Unresolvable

from modules.operation_plugins.web.request_usage import request_contract_diagnostics
from modules.tools.http_request_usages import request_usage


def _field_rows(fields):
    """Normalize declared structured fields without losing repeated names."""
    if isinstance(fields, dict):
        return [dict(value, name=name) if isinstance(value, dict) else {"name": name, "value": value}
                for name, value in fields.items()]
    if isinstance(fields, list) and all(isinstance(row, dict) for row in fields):
        return fields
    return None


def _state_value(value):
    if isinstance(value, dict):
        state = value.get("state")
        if state == "literal":
            return True, value.get("value", "")
        if state in {None, "symbolic", "dynamic"}:
            resolved = value.get("resolved_value", value.get("value"))
            if resolved is not None and not (isinstance(resolved, str) and "__CLIENT_DYNAMIC__" in resolved):
                return True, resolved
            return False, None
        return False, None
    return (value is not None, value)


def _structured_body_matches(body, actual_body, headers):
    """Match declared URL-encoded or multipart fields against captured wire data."""
    encoding = str(body.get("encoding", body.get("media_type", ""))).lower()
    aliases = {"application/x-www-form-urlencoded": "urlencoded", "urlencoded": "urlencoded",
               "form": "urlencoded", "multipart/form-data": "multipart", "multipart": "multipart",
               "application/json": "json", "json": "json"}
    kind = aliases.get(encoding)
    if kind is None:
        return False
    content_type = headers.get("content-type", "")
    if kind == "json":
        if headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return False
        try:
            decoded = json.loads(actual_body)
        except (ValueError, TypeError):
            return False
        if not isinstance(decoded, dict):
            return False
        observed = [(key, value) for key, raw_value in decoded.items()
                    for value in (raw_value if isinstance(raw_value, list) else [raw_value])]
    elif kind == "urlencoded":
        if content_type.split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
            return False
        if not isinstance(actual_body, str):
            return False
        observed = parse_qsl(actual_body, keep_blank_values=True)
    else:
        header = email.message_from_string(f"Content-Type: {content_type}\n\n", policy=email.policy.default)
        boundary = header.get_boundary()
        boundary_characters = string.ascii_letters + string.digits + "'()+_,-./:=? "
        if (header.get_content_type().lower() != "multipart/form-data" or not boundary
                or len(boundary) > 70 or any(char in boundary for char in "\r\n")
                or boundary.endswith(" ") or not set(boundary) <= set(boundary_characters)
                or not isinstance(actual_body, (str, bytes))):
            return False
        raw = actual_body.encode() if isinstance(actual_body, str) else actual_body
        envelope = (f"Content-Type: multipart/form-data; boundary={boundary}\r\nMIME-Version: 1.0\r\n\r\n".encode() + raw)
        message = email.message_from_bytes(envelope, policy=email.policy.default)
        if not message.is_multipart() or message.defects:
            return False
        observed = []
        for part in message.iter_parts():
            disposition = part.get_content_disposition()
            name = part.get_param("name", header="content-disposition")
            if disposition != "form-data" or not name or part.defects:
                return False
            payload = part.get_payload(decode=True)
            observed.append({"name": name, "value": payload, "filename": part.get_filename(),
                             "content_type": part.get_content_type()})
    declared = _field_rows(body.get("fields"))
    if declared is None:
        return False
    occurrences = {}
    for declared_field in declared:
        name = declared_field.get("name")
        if not isinstance(name, str) or not name or "__CLIENT_DYNAMIC__" in name or "{" in name:
            return False
        matches = [row for row in observed if (row[0] if isinstance(row, tuple) else row["name"]) == name]
        required = declared_field.get("required", True)
        repeated = declared_field.get("repeated", declared_field.get("multiple", False))
        if required and not matches:
            return False
        count = sum(row.get("name") == name for row in declared)
        if count > 1:
            index = occurrences.get(name, 0)
            occurrences[name] = index + 1
            if len(matches) > count:
                return False
            matches = matches[index:index + 1]
            if required and not matches:
                return False
        elif not repeated and len(matches) > 1:
            return False
        if not matches and not required:
            continue
        declaration = declared_field.get("value", declared_field.get("content"))
        expected, expected_value = _state_value(declaration)
        if isinstance(declaration, dict) and declaration.get("state") == "symbolic" and not expected:
            for row in matches:
                value = row[1] if isinstance(row, tuple) else row["value"]
                if not value or value == b"__CLIENT_DYNAMIC__" or value == "__CLIENT_DYNAMIC__":
                    return False
        filename = declared_field.get("filename")
        part_kind = declared_field.get("part_type")
        part_type = declared_field.get("content_type", declared_field.get("media_type"))
        if part_type is None and part_kind != "file":
            part_type = part_kind
        if filename is not None and (not matches or any(row.get("filename") != filename for row in matches)):
            return False
        if part_kind == "file" and (not matches or any(not row.get("filename") for row in matches)):
            return False
        if part_type is not None and (
            not matches or any(row.get("content_type", "").lower() != str(part_type).lower() for row in matches)
        ):
            return False
        if expected:
            for row in matches:
                value = row[1] if isinstance(row, tuple) else row["value"]
                if isinstance(value, bytes):
                    value = value.decode(errors="replace")
                if kind == "json":
                    if type(value) is not type(expected_value) or value != expected_value:
                        return False
                elif str(value) != str(expected_value):
                    return False
    return True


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


def _schema_body_error(body: dict, actual_body, headers: dict) -> str | None:
    """Validate supported wire encodings without including sensitive values in errors."""
    media = str(body.get("media_type") or "").lower()
    if not media or (media != "text/plain" and not media.endswith(("/json", "+json"))):
        return "body:unsupported_encoding"
    if headers.get("content-type", "").split(";", 1)[0].strip().lower() != media:
        return "body:content_type"
    try:
        value = actual_body if media == "text/plain" else json.loads(actual_body)
    except (ValueError, TypeError):
        return "body:json_decode"
    schema = body.get("schema", {})
    schema = schema.get("schema", schema)
    try:
        jsonschema.validate(value, schema, registry=Registry())
    except (jsonschema.ValidationError, jsonschema.SchemaError, Unresolvable, ValueError, TypeError):
        return "body:schema_validation"
    return None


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
            content_type = headers.get("content-type", "")
            structured_encoding = str(body.get("encoding", media or "")).lower()
            if media and media.lower() not in {"urlencoded", "form", "multipart"} and content_type.split(";", 1)[0].strip().lower() != media.lower():
                return None
            if body["state"] == "schema":
                if _schema_body_error(body, actual_body, headers):
                    return None
            elif body.get("fields") is not None or structured_encoding in {
                "urlencoded", "form", "application/x-www-form-urlencoded", "multipart", "multipart/form-data",
                "json", "application/json"
            }:
                if not _structured_body_matches(body, actual_body, headers):
                    return None
            elif body["state"] == "structured" or (media and content_type.split(";", 1)[0].strip().lower() != media.lower()):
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
    if body.get("state", "absent") == "absent" and request.get("body") not in (None, ""):
        fields.append("body:unexpected")
    elif body.get("state") == "literal" and request.get("body") != body.get("value"):
        fields.append("body:literal_value")
    elif body.get("state", "absent") != "absent" and body.get("required", True) and request.get("body") is None:
        fields.append("body")
    elif request.get("body") is not None and body.get("state") == "structured":
        encoding = str(body.get("encoding", body.get("media_type", ""))).lower()
        supported = {"json", "application/json", "urlencoded", "form", "application/x-www-form-urlencoded",
                     "multipart", "multipart/form-data"}
        if encoding not in supported:
            fields.append("body:unsupported_encoding")
        elif encoding in {"multipart", "multipart/form-data"} and "boundary=" not in headers.get("content-type", "").lower():
            fields.append("body:multipart_boundary")
        elif body.get("fields") is not None:
            fields.append("body:structured_fields")
        else:
            fields.append("body:structured_capture")
    elif request.get("body") is not None and body.get("state") == "schema":
        fields.append(_schema_body_error(body, request["body"], headers) or "body:schema_validation")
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

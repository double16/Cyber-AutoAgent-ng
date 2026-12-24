"""Source-backed HTTP usages, isolated from endpoint-wide compatibility summaries."""

import hashlib
import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

DYNAMIC = "__CLIENT_DYNAMIC__"
MASKED_SENSITIVE = "[masked]"
_SENSITIVE_NAME_WORDS = frozenset({
    "password", "passwd", "pwd", "passphrase", "secret", "token", "credential", "credentials",
    "auth", "authorization", "apikey", "accesskey", "privatekey", "session", "cookie", "csrf",
    "xsrf", "signature", "bearer", "clientsecret", "api", "otp", "pin", "mfa", "ssn",
    "cvv", "cvc", "iban", "creditcard", "socialsecurity",
})
_SENSITIVE_NAME_PAIRS = frozenset({
    frozenset({"api", "key"}), frozenset({"access", "key"}), frozenset({"private", "key"}),
    frozenset({"client", "secret"}), frozenset({"auth", "token"}), frozenset({"session", "id"}),
    frozenset({"credit", "card"}), frozenset({"social", "security"}), frozenset({"mfa", "code"}),
    frozenset({"security", "code"}), frozenset({"payment", "card"}),
})
# Concatenated names (``sessionid``, ``user_pin`` already split, ``creditcard``)
# are recognized only when a sensitive stem is joined to a known prefix or
# suffix, or a trailing digit/plural marker. Bare substring matches would
# mask benign names such as ``position`` or ``spins``.
_SENSITIVE_STEMS = frozenset({
    "password", "passwd", "pwd", "passphrase", "secret", "token", "credential", "credentials",
    "auth", "authorization", "session", "cookie", "csrf", "xsrf", "signature", "bearer", "otp", "pin",
    "mfa", "ssn", "cvv", "cvc", "iban", "credit", "card", "security", "socialsecurity",
    "apikey", "accesskey", "privatekey", "clientsecret",
})
_COMPOUND_PREFIXES = frozenset({
    "user", "access", "client", "private", "api", "session", "auth", "x", "csrf", "xsrf",
    "mfa", "one", "time", "credit", "social", "payment", "card", "driver", "passport",
    "secret", "security", "customer", "account", "employee", "personal", "government",
    "national",
})
_COMPOUND_SUFFIXES = frozenset({
    "id", "ids", "key", "token", "secret", "code", "number", "num", "no", "name", "hash",
    "value", "data", "field", "holder", "credentials", "credential", "auth", "session",
    "cookie", "pin", "otp", "mfa", "ssn", "card", "security", "password", "passwd", "pwd",
    "passphrase", "signature", "bearer", "csrf", "xsrf", "apikey", "accesskey",
    "privatekey", "clientsecret", "iban", "cvv", "cvc", "socialsecurity", "s",
})


def _name_words(name: str) -> set[str]:
    """Split a parameter name on separators and camel-case boundaries."""

    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name or ""))
    return {word for word in re.split(r"[^a-z0-9]+", spaced.lower()) if word}


def _is_compound_sensitive_word(word: str) -> bool:
    """Return whether a single word joins a sensitive stem to a known affix."""

    if len(word) < 2:
        return False
    for stem in _SENSITIVE_STEMS:
        if stem == word:
            continue
        if word.startswith(stem):
            remainder = word[len(stem):]
        elif word.endswith(stem):
            remainder = word[: -len(stem)]
            if remainder not in _COMPOUND_PREFIXES:
                continue
            return True
        else:
            continue
        if remainder.isdigit() or remainder in _COMPOUND_SUFFIXES:
            return True
    return False


def is_sensitive_parameter_name(name: str) -> bool:
    """Return whether a header/query/body/form name conventionally carries a secret."""

    if not isinstance(name, str) or not name.strip():
        return False
    words = _name_words(name)
    if words & (_SENSITIVE_NAME_WORDS - {"api"}):
        return True
    if any(pair <= words for pair in _SENSITIVE_NAME_PAIRS):
        return True
    return any(_is_compound_sensitive_word(word) for word in words)


def masked_sensitive_value() -> dict:
    """Return the symbolic value retained for a sensitive field in place of its secret."""

    return symbolic("masked_sensitive")


def mask_sensitive_parameters(parameters: list) -> None:
    """Mask literal values of sensitive parameters in place; symbolic values are kept."""

    for entry in parameters or []:
        if isinstance(entry, dict) and is_sensitive_parameter_name(str(entry.get("name") or "")):
            value = entry.get("value")
            if isinstance(value, dict) and value.get("state") == "literal":
                entry["value"] = masked_sensitive_value()


def _mask_sensitive_json(value):
    if isinstance(value, dict):
        return {
            key: MASKED_SENSITIVE if is_sensitive_parameter_name(str(key)) else _mask_sensitive_json(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_mask_sensitive_json(item) for item in value]
    return value


def mask_sensitive_json(value):
    """Return a deep copy of structured data with sensitive values masked."""

    return _mask_sensitive_json(value)


def mask_sensitive_body_text(text: str, media_type: str = "") -> str:
    """Mask secret values in JSON or form-encoded opaque bodies without retaining them.

    Non-structured bodies are returned unchanged: their shape carries no field
    names to distinguish secrets from ordinary payload text.
    """

    if not isinstance(text, str) or not text.strip():
        return text
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, (dict, list)):
        masked = _mask_sensitive_json(parsed)
        return text if masked == parsed else json.dumps(masked, sort_keys=True)
    if "application/x-www-form-urlencoded" in str(media_type or "").lower() or "=" in text:
        pairs = parse_qsl(text, keep_blank_values=True)
        if pairs and all(name for name, _value in pairs):
            masked_pairs = [
                (name, MASKED_SENSITIVE if is_sensitive_parameter_name(name) else value)
                for name, value in pairs
            ]
            return text if masked_pairs == pairs else urlencode(masked_pairs)
    return text


def mask_sensitive_post_params(params: list) -> list:
    """Return postData params with sensitive literal values replaced by a marker."""

    masked = []
    for entry in params or []:
        if not isinstance(entry, dict):
            masked.append(entry)
            continue
        copied = dict(entry)
        if is_sensitive_parameter_name(str(copied.get("name") or "")) and "value" in copied:
            copied["value"] = MASKED_SENSITIVE
        masked.append(copied)
    return masked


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


def request_structure_errors(usage) -> list[str]:
    """Validate canonical containers before consumers inspect nested request fields."""
    if not isinstance(usage, dict):
        return ["request_usage must be an object"]
    errors = []
    for field in ("method", "url"):
        if not isinstance(usage.get(field), str) or not usage[field].strip():
            errors.append(f"{field} must be a non-empty string")
    if "query" in usage:
        errors.append("query is unsupported; use parameters entries with location=query")
    for field, default in (("parameters", []), ("headers", []), ("body", {"state": "absent"})):
        container = usage.get(field, default)
        if field == "body":
            entries = [(field, container)]
        elif not isinstance(container, list):
            errors.append(f"{field} must be a list of objects with name, location and value")
            continue
        else:
            entries = []
            for index, entry in enumerate(container):
                path = f"{field}[{index}]"
                if not isinstance(entry, dict):
                    errors.append(f"{path} must be an object")
                    continue
                for key in ("name", "location"):
                    candidate = entry.get(key, "query" if key == "location" else None)
                    if not isinstance(candidate, str) or not candidate.strip():
                        errors.append(f"{path}.{key} must be a non-empty string")
                # Legacy declaration-only entries carry constraints without a known value.
                if "value" in entry:
                    entries.append((f"{path}.value", entry["value"]))
        for path, value in entries:
            allowed = {"literal", "symbolic", "absent", "schema", "structured"} if field == "body" else {
                "literal", "symbolic",
            }
            if (not isinstance(value, dict) or not isinstance(value.get("state"), str)
                    or value["state"] not in allowed):
                errors.append(f"{path} must be an object with state in {', '.join(sorted(allowed))}")
            elif value["state"] == "literal" and "value" not in value:
                errors.append(f"{path}.value is required for literal state")
            elif value["state"] == "symbolic" and "expression" in value and not isinstance(value["expression"], str):
                errors.append(f"{path}.expression is required for symbolic state")
            elif value["state"] == "schema" and not isinstance(value.get("schema"), dict):
                errors.append(f"{path}.schema must be an object")
            elif value["state"] == "structured" and not isinstance(value.get("fields"), (dict, list)):
                errors.append(f"{path}.fields must be an object or list")
    return errors


def resolve_request(usage: dict) -> tuple[str, dict, str | None]:
    """Render only fully resolved requests. Unknown values must never become empty inputs."""
    errors = request_structure_errors(usage)
    if errors:
        raise ValueError("Invalid request contract: " + "; ".join(errors))
    url = usage["url"]
    if DYNAMIC in url or "{" in url or "}" in url:
        raise ValueError("Request path requires resolution")
    query, headers = [], {}
    for entry in [*usage.get("parameters", []), *usage.get("headers", [])]:
        value = entry.get("value", {})
        if value.get("state") != "literal":
            raise ValueError(f"Request input requires resolution: {entry['name']}")
        if entry.get("location", "query") == "query":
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

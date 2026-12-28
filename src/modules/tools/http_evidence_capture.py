"""Durable, request-local comparison evidence independent of UI output buffering."""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

from modules.utils.redaction import SENSITIVE_KEY_PATTERN, redact


def raw_request_authentication_mode(url: str, headers: dict) -> str:
    """Raw exchanges cannot establish a credential identity from supplied secrets."""
    parsed = urlsplit(url)
    names = [*headers, *(name for name, _value in parse_qsl(parsed.query))]
    if parsed.username is not None or any(SENSITIVE_KEY_PATTERN.search(name) for name in names):
        return "unknown"
    return "anonymous"


def capture_http_exchange(
    root: str,
    *,
    task_uid: str,
    credential_id: str,
    method: str,
    url: str,
    headers: dict,
    body: str | None,
    response: dict,
    authentication_mode: str = "authenticated",
    tool_use_id: str = "",
) -> str:
    """Persist one exchange atomically. Authentication values are never included in request headers."""
    if authentication_mode not in {"authenticated", "anonymous", "unknown"}:
        raise ValueError("Invalid capture authentication mode")
    if (authentication_mode == "authenticated") != bool(credential_id):
        raise ValueError("Authenticated captures require a credential ID; other modes forbid one")
    directory = Path(root) / "artifacts" / "http_captures"
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{uuid4().hex}.json"
    request = {"method": method.upper(), "url": url, "headers": headers, "body": body}
    payload = redact(
        {
            "task_uid": task_uid,
            "tool_use_id": tool_use_id,
            "authentication_context": {"mode": authentication_mode, "credential_id": credential_id},
            "request": request,
            "response": response,
            "request_fingerprint": hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest(),
            "response_body_sha256": hashlib.sha256(str(response.get("body", "")).encode()).hexdigest(),
        }
    )
    descriptor, temporary = tempfile.mkstemp(prefix=".capture-", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / name)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return f"artifact:artifacts/http_captures/{name}"

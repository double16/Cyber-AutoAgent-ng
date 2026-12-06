"""Durable, request-local comparison evidence independent of UI output buffering."""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from uuid import uuid4

from modules.utils.redaction import redact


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
) -> str:
    """Persist one exchange atomically. Authentication values are never included in request headers."""
    directory = Path(root) / "artifacts" / "http_captures"
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{uuid4().hex}.json"
    request = {"method": method.upper(), "url": url, "headers": headers, "body": body}
    payload = redact(
        {
            "task_uid": task_uid,
            "authentication_context": {"mode": "authenticated", "credential_id": credential_id},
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

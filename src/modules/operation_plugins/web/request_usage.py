"""Web-owned request selection for controller read-only coverage."""

from modules.tools.http_request_usages import resolve_request


def controller_usage_input(attributes: dict) -> tuple[str, list[str]] | None:
    """Return a fully resolved headerless/bodyless request, or require executor resolution."""
    usage = attributes.get("request_usage")
    if usage is None:
        if attributes.get("interaction", {}).get("inputs"):
            raise ValueError("Legacy request inputs require source-backed usage resolution")
        return None
    url, headers, body = resolve_request(usage)
    if headers or body is not None:
        raise ValueError("Request headers/body require an execution adapter")
    return url, [usage["method"]]

"""Independent, request-local model connection settings."""

from urllib.parse import urlsplit


def connection_args(reader, component: str) -> dict[str, str]:
    """Read optional LiteLLM transport arguments without mutating global state."""
    args = {}
    for name in ("api_base", "api_key"):
        value = reader.get(f"CYBER_AGENT_{component}_{name.upper()}")
        if value:
            args[name] = value
    if "api_base" in args:
        validate_api_base(args["api_base"], component)
    return args


def validate_api_base(value: str, component: str) -> None:
    """Reject malformed endpoints without including credentials in error messages."""
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme in {"http", "https"} and parsed.hostname and parsed.port != 0
                 and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{component} API base must be an HTTP(S) URL without credentials, query or fragment")

"""Structured CTF flag configuration for an operation.

Flag constraints are configuration, never objective prose. They are set with
``--ctf`` / ``--flag-format`` / ``--flag-length`` (or ``CYBER_CTF``) and are
persisted on the operation so prompt rendering, flag discovery, and objective
validation all read the same values.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

BRACED_FLAG_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z0-9_-]{0,31}\{[^{}\r\n]{1,512}\}")
HEX_FLAG_PATTERN = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{128}|[0-9A-Fa-f]{64})(?![0-9A-Fa-f])")
GENERAL_FLAG_PATTERNS = (BRACED_FLAG_PATTERN, HEX_FLAG_PATTERN)
MAX_FLAG_LENGTH = 10000
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def parse_bool_env(value: Any, *, default: bool = False) -> bool:
    """Parse a boolean environment-style value, rejecting nothing but treating non-truthy as false."""

    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in _TRUE_VALUES


def resolve_ctf_mode(
    explicit: bool | None = None,
    *,
    environ: Mapping[str, Any] | None = None,
    getenv: Any = None,
) -> bool:
    """Resolve CTF mode: an explicit flag wins, then ``CYBER_CTF``."""

    if isinstance(explicit, bool):
        return explicit
    if callable(getenv):
        try:
            raw = getenv("CYBER_CTF", "")
        except TypeError:
            raw = ""
        if parse_bool_env(raw):
            return True
    source = environ if environ is not None else os.environ
    return parse_bool_env(source.get("CYBER_CTF"))


def validate_flag_length(value: Any, *, source: str = "--flag-length") -> int | None:
    """Validate an exact flag length, returning ``None`` when unset."""

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{source} must be a positive integer; got {value!r}")
    if not 1 <= value <= MAX_FLAG_LENGTH:
        raise ValueError(f"{source} must be between 1 and {MAX_FLAG_LENGTH}; got {value}")
    return value


def parse_flag_length_env(raw: Any, *, source: str = "CYBER_FLAG_LENGTH") -> int | None:
    """Parse an optional integer flag length from an environment value."""

    if raw is None or not str(raw).strip():
        return None
    try:
        parsed = int(str(raw).strip())
    except ValueError as error:
        raise ValueError(f"{source} must be a positive integer; got {raw!r}") from error
    return validate_flag_length(parsed, source=source)


def validate_flag_format(value: Any, *, source: str = "--flag-format") -> str | None:
    """Validate a flag-format regular expression, returning ``None`` when unset."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{source} must be a regular-expression string; got {type(value).__name__}")
    pattern = value.strip()
    if not pattern:
        return None
    try:
        re.compile(pattern)
    except re.error as error:
        raise ValueError(f"{source} is not a valid regular expression: {error}") from error
    return pattern


def parse_flag_format_env(raw: Any, *, source: str = "CYBER_FLAG_FORMAT") -> str | None:
    """Parse an optional flag-format regular expression from an environment value."""

    return validate_flag_format(raw, source=source)


@dataclass(frozen=True)
class FlagConfig:
    """Validated, persisted flag configuration for one operation."""

    ctf_mode: bool = False
    flag_format: str | None = None
    flag_length: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ctf_mode", bool(self.ctf_mode))
        object.__setattr__(self, "flag_format", validate_flag_format(self.flag_format))
        object.__setattr__(self, "flag_length", validate_flag_length(self.flag_length))

    def to_constraints(self) -> dict[str, Any]:
        """Return the structured constraint record stored with a candidate."""

        constraints: dict[str, Any] = {}
        if self.flag_format is not None:
            constraints["flag_format"] = self.flag_format
        if self.flag_length is not None:
            constraints["exact_length"] = self.flag_length
        return constraints

    def compiled_pattern(self) -> re.Pattern[str] | None:
        """Return the compiled configured pattern, or ``None`` when unset."""

        if self.flag_format is None:
            return None
        return re.compile(self.flag_format)


def flag_config_from_mapping(mapping: Mapping[str, Any] | None) -> FlagConfig:
    """Build a validated :class:`FlagConfig` from a persisted or config mapping."""

    if not isinstance(mapping, Mapping):
        return FlagConfig()
    raw_length = mapping.get("flag_length")
    if isinstance(raw_length, str) and raw_length.strip():
        raw_length = parse_flag_length_env(raw_length)
    return FlagConfig(
        ctf_mode=parse_bool_env(mapping.get("ctf_mode")),
        flag_format=parse_flag_format_env(mapping.get("flag_format")),
        flag_length=raw_length,
    )


def flag_config_from_env(environ: Mapping[str, Any] | None = None) -> FlagConfig:
    """Build a :class:`FlagConfig` from ``CYBER_CTF`` / flag environment values."""

    source = environ if environ is not None else os.environ
    return FlagConfig(
        ctf_mode=parse_bool_env(source.get("CYBER_CTF")),
        flag_format=parse_flag_format_env(source.get("CYBER_FLAG_FORMAT")),
        flag_length=parse_flag_length_env(source.get("CYBER_FLAG_LENGTH")),
    )


def flag_constraint_failures(candidate_value: str, constraints: Mapping[str, Any] | None) -> list[str]:
    """Return deterministic failures for a candidate against structured constraints."""

    failures: list[str] = []
    if not isinstance(constraints, Mapping):
        return failures
    exact_length = constraints.get("exact_length")
    if isinstance(exact_length, int) and not isinstance(exact_length, bool):
        if len(candidate_value) != exact_length:
            failures.append(
                f"candidate length {len(candidate_value)} does not equal required length {exact_length}"
            )
    pattern_text = str(constraints.get("flag_format") or "").strip()
    if pattern_text:
        try:
            pattern = re.compile(pattern_text)
        except re.error:
            failures.append("configured flag_format is not a valid regular expression")
        else:
            if pattern.fullmatch(candidate_value) is None:
                failures.append("candidate does not match required flag_format")
    return failures


def flag_config_block(config: FlagConfig | None) -> str:
    """Render structured flag constraints for prompts, without any flag value."""

    config = config or FlagConfig()
    lines = ["<flag_config>", "- Flag values are secrets: never invent, guess, or hardcode a flag."]
    if config.flag_format is not None:
        lines.append(f"- Configured flag format (regular expression, full match required): `{config.flag_format}`")
    if config.flag_length is not None:
        lines.append(f"- Configured exact flag length: {config.flag_length} characters.")
    if config.flag_format is None and config.flag_length is None:
        lines.append(
            "- No configured flag format or length: discovery uses braced flags with any "
            "prefix (for example `PREFIX{...}`) plus standalone 64- or 128-character hexadecimal values."
        )
    lines.append(
        "- When a format or length is configured it is authoritative; the objective text does "
        "not override it. A candidate violating it is rejected even when the underlying capability is valid."
    )
    lines.append("</flag_config>")
    return "\n".join(lines)

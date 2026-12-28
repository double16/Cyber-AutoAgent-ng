"""Deterministic, artifact-backed flag candidate discovery for CTF mode."""

import json
from pathlib import Path
from typing import Any

from strands import tool

from modules.modes.ctf.config import GENERAL_FLAG_PATTERNS, FlagConfig
from modules.tools import memory as memory_tools

_MAX_ARTIFACT_BYTES = 1_000_000
_MAX_CANDIDATES = 20


def _artifact_matches(
    artifact_ref: str,
    flag_config: FlagConfig | None = None,
) -> list[dict[str, Any]]:
    """Return bounded, deduplicated flag-shaped matches without exposing them to the tool response.

    With a configured ``flag_format`` only that pattern is searched (``search`` semantics);
    without one the general braced and 64/128-character hexadecimal patterns apply. A
    configured exact length filters matches before they are registered.
    """

    config = flag_config if flag_config is not None else memory_tools._resolve_flag_config()
    artifact_path = Path(memory_tools._artifact_path_from_ref(artifact_ref))
    with artifact_path.open(encoding="utf-8", errors="replace") as artifact_file:
        text = artifact_file.read(_MAX_ARTIFACT_BYTES)
    patterns: list[tuple[str, Any]] = []
    compiled = config.compiled_pattern()
    if compiled is not None:
        patterns = [("configured", compiled)]
    else:
        patterns = [(name, pattern) for name, pattern in (("braced", GENERAL_FLAG_PATTERNS[0]), ("hex", GENERAL_FLAG_PATTERNS[1]))]
    matches: list[dict[str, Any]] = []
    seen = set()
    for match_type, pattern in patterns:
        for match in pattern.finditer(text):
            value = match.group(0)
            if value in seen:
                continue
            if config.flag_length is not None and len(value) != config.flag_length:
                continue
            seen.add(value)
            matches.append(
                {
                    "value": value,
                    "match_type": match_type,
                    "line": text.count("\n", 0, match.start()) + 1,
                }
            )
    return matches


@tool(
    inputSchema={
        "json": {
            "type": "object",
            "properties": {
                "evidence_artifacts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Operation artifact references to scan for flag-shaped values.",
                },
                "max_candidates": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_CANDIDATES,
                    "description": "Maximum candidates to register, from 1 through 20. Defaults to 10.",
                },
            },
            "required": ["evidence_artifacts"],
        }
    }
)
def discover_flag_candidates(evidence_artifacts: list[str], max_candidates: int = 10) -> str:
    """Scan CTF artifacts for flag shapes and register opaque, artifact-backed validation candidates."""

    if (
        isinstance(max_candidates, bool)
        or not isinstance(max_candidates, int)
        or not 1 <= max_candidates <= _MAX_CANDIDATES
    ):
        raise ValueError("max_candidates must be an integer from 1 through 20")
    artifacts = memory_tools._validated_artifact_paths(
        evidence_artifacts,
        require_one=True,
        allow_delimited_strings=True,
    )
    flag_config = memory_tools._resolve_flag_config()
    discovered: list[dict[str, Any]] = []
    seen_values = set()
    for artifact_ref in artifacts:
        for match in _artifact_matches(artifact_ref, flag_config):
            if match["value"] in seen_values:
                continue
            seen_values.add(match["value"])
            try:
                candidate = json.loads(
                    memory_tools.store_objective_candidate(
                        "flag",
                        match["value"],
                        f"Deterministically extracted a {match['match_type']} flag-shaped value from artifact line "
                        f"{match['line']}.",
                        ["Inspect the cited artifact and independently reproduce the extraction."],
                        [artifact_ref],
                    )
                )
            except ValueError:
                # A candidate violating structured constraints is not registered.
                continue
            discovered.append(
                {
                    "candidate_ref": candidate["candidate_ref"],
                    "candidate_uid": candidate["candidate_uid"],
                    "verification_task_ref": candidate["verification_task_ref"],
                    "verification_task_uid": candidate["verification_task_uid"],
                    "status": candidate["status"],
                    "match_type": match["match_type"],
                    "evidence_artifact": artifact_ref,
                    "artifact_line": match["line"],
                }
            )
            if len(discovered) >= max_candidates:
                return json.dumps({"candidate_count": len(discovered), "candidates": discovered}, sort_keys=True)
    return json.dumps({"candidate_count": len(discovered), "candidates": discovered}, sort_keys=True)

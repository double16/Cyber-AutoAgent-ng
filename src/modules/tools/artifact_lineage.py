"""Structured, producer-recorded artifact lineage for controller tool outcomes.

Lineage is never inferred from shared filenames, matching URLs, artifact
existence, or text that merely mentions an artifact. Only a producer that
actually performed a capture, acquisition, analysis, or conversion records
an explicit link, and only the controller parses it into ``ToolOutcome``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

LINEAGE_MARKER = "__CYBER_ARTIFACT_LINEAGE__"
LINEAGE_KEY = "artifact_lineage"

BROWSER_CAPTURE = "browser_capture"
AUTHENTICATED_ACQUISITION = "authenticated_acquisition"
API_ACQUISITION = "api_acquisition"
BUNDLE_ANALYSIS = "bundle_analysis"
INVENTORY_CONVERSION = "inventory_conversion"

PRODUCER_ROLES = frozenset(
    {BROWSER_CAPTURE, AUTHENTICATED_ACQUISITION, API_ACQUISITION, BUNDLE_ANALYSIS, INVENTORY_CONVERSION}
)

_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


@dataclass(frozen=True)
class ArtifactLineageLink:
    """One explicit producer link from an input artifact (or subject) to an output artifact."""

    output_ref: str
    producer_role: str
    input_ref: str = ""
    input_digest: str | None = None
    output_digest: str | None = None
    subject: str = ""


def _valid_digest(value: Any) -> str | None:
    return value.lower() if isinstance(value, str) and _HEX64.match(value) else None


def make_lineage_link(
    *,
    output_ref: str,
    producer_role: str,
    input_ref: str = "",
    input_digest: str | None = None,
    output_digest: str | None = None,
    subject: str = "",
) -> ArtifactLineageLink | None:
    """Build a link, returning ``None`` when the producer record is incomplete."""

    if not output_ref or not producer_role or producer_role not in PRODUCER_ROLES:
        return None
    if input_ref and input_ref == output_ref:
        return None
    return ArtifactLineageLink(
        output_ref=output_ref,
        producer_role=producer_role,
        input_ref=input_ref,
        input_digest=_valid_digest(input_digest),
        output_digest=_valid_digest(output_digest),
        subject=subject,
    )


def lineage_to_payload(links: Iterable[ArtifactLineageLink]) -> list[dict[str, Any]]:
    """Serialize links for embedding in a producer's JSON tool result."""

    payload = []
    for link in links:
        entry: dict[str, Any] = {"input_ref": link.input_ref, "output_ref": link.output_ref,
                                 "producer_role": link.producer_role, "subject": link.subject}
        if link.input_digest:
            entry["input_digest"] = link.input_digest
        if link.output_digest:
            entry["output_digest"] = link.output_digest
        payload.append(entry)
    return payload


def parse_artifact_lineage(value: Any) -> tuple[ArtifactLineageLink, ...]:
    """Strictly parse one structured lineage payload; malformed entries are dropped."""

    if isinstance(value, ArtifactLineageLink):
        return (value,) if value.producer_role in PRODUCER_ROLES and value.output_ref else ()
    if isinstance(value, dict):
        value = value.get(LINEAGE_KEY)
    if not isinstance(value, (list, tuple)):
        return ()
    links = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        link = make_lineage_link(
            output_ref=str(entry.get("output_ref") or ""),
            producer_role=str(entry.get("producer_role") or ""),
            input_ref=str(entry.get("input_ref") or ""),
            input_digest=entry.get("input_digest"),
            output_digest=entry.get("output_digest"),
            subject=str(entry.get("subject") or ""),
        )
        if link is not None and link not in links:
            links.append(link)
    return tuple(links)


def normalize_artifact_lineage(value: Any) -> tuple[ArtifactLineageLink, ...]:
    """Normalize producer-supplied links given as objects or payload dicts."""

    if not value:
        return ()
    if isinstance(value, (list, tuple)) and value and all(isinstance(item, ArtifactLineageLink) for item in value):
        return tuple(dict.fromkeys(value))
    return parse_artifact_lineage(value)


def extract_artifact_lineage(*values: Any) -> tuple[ArtifactLineageLink, ...]:
    """Extract lineage only from a structured JSON key or lineage marker lines.

    Bare artifact references, filenames, and URLs in ordinary text are not
    lineage evidence and are deliberately ignored here.
    """

    links: list[ArtifactLineageLink] = []
    for value in values:
        parsed = None
        if isinstance(value, dict):
            parsed = parse_artifact_lineage(value.get(LINEAGE_KEY))
        elif isinstance(value, str):
            try:
                parsed = parse_artifact_lineage(json.loads(value))
            except (TypeError, ValueError):
                parsed = ()
            for line in value.splitlines():
                if line.startswith(LINEAGE_MARKER):
                    try:
                        parsed = (*parsed, *parse_artifact_lineage(json.loads(line[len(LINEAGE_MARKER):])))
                    except (TypeError, ValueError):
                        continue
        for link in parsed or ():
            if link not in links:
                links.append(link)
    return tuple(links)


def artifact_lineage_marker(links: Iterable[ArtifactLineageLink]) -> str:
    """Return one marker line carrying structured lineage for text-only tools."""

    payload = lineage_to_payload(links)
    return LINEAGE_MARKER + json.dumps(payload, sort_keys=True) if payload else ""


def strip_lineage_markers(text: str) -> str:
    """Remove controller-only lineage marker lines from agent-visible text."""

    return "\n".join(line for line in text.splitlines() if not line.startswith(LINEAGE_MARKER))


def file_digest(path: str) -> str | None:
    """Return the SHA-256 of one file, or ``None`` when it cannot be read."""

    try:
        with open(path, "rb") as stream:
            return hashlib.sha256(stream.read()).hexdigest()
    except (OSError, TypeError, ValueError):
        return None


def json_artifact_digest(payload: dict[str, Any]) -> str:
    """Digest of the exact bytes written by the JSON artifact writers in this package."""

    return hashlib.sha256((json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")).hexdigest()

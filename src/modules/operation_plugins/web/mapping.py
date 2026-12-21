"""Capture-backed mapping facts, independent of authorization conclusions."""

import hashlib
from dataclasses import asdict, dataclass, field
from itertools import combinations
from typing import Any

from modules.operation_plugins.web.inventory_assignment import execution_usage
from modules.operation_plugins.web.usage_evidence import request_bindings


def classify_mapping_response(status: int, body: str, headers: dict[str, Any] | None = None) -> str:
    """Classify an observed mapping response without inferring authorization policy.

    Only protocol-level outcomes are classified. A denial is an observation tied
    to a verified execution identity; it is never treated as proof that access
    control is correct.
    """

    if status in {401, 403}:
        return "explicit_denial"
    if status == 429:
        return "rate_limited"
    if 500 <= status <= 599:
        return "server_error"
    if 200 <= status <= 399:
        return "accessible_response"
    return "application_response"


@dataclass(frozen=True)
class MappingObservation:
    item_id: str
    identity: str
    method: str
    status: int
    content_type: str
    body_sha256: str
    body_complete: bool
    evidence_ref: str
    response_classification: str


@dataclass
class MappingAssessment:
    """Execution completeness is separate from policy knowledge and task acceptance."""

    task_uid: str
    assigned_item_ids: list[str]
    assigned_identities: list[str]
    execution_complete: bool = False
    observations: list[MappingObservation] = field(default_factory=list)
    differences: list[dict[str, Any]] = field(default_factory=list)
    coverage_gaps: list[str] = field(default_factory=list)
    authorization: str = "unassessed"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def assess_mapping(task, items: list[dict], identities: list[str], captures: list[tuple[str, dict]]) -> MappingAssessment:
    """Match current-task captures to frozen usages; never infer policy from responses."""
    assigned = list(task.acceptance.basis.item_ids)
    result = MappingAssessment(task.task_uid, assigned, sorted(set(identities)))
    usages = {item["id"]: execution_usage(
        item, navigation=task.recovery_context.get("http_execution_kind") == "navigation",
    ) for item in items if item["id"] in assigned}
    seen = set()
    for reference, capture in captures:
        if capture.get("task_uid") != task.task_uid:
            continue
        request, response = capture.get("request"), capture.get("response")
        context = capture.get("authentication_context", {})
        identity = context.get("credential_id") or ("anonymous" if context.get("mode") == "anonymous" else None)
        if identity not in identities or not isinstance(request, dict) or not isinstance(response, dict):
            continue
        status = response.get("status_code", response.get("status"))
        if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
            continue
        body = response.get("body")
        if not isinstance(body, str):
            continue
        for item_id, usage in usages.items():
            if usage is None or request_bindings(usage, request) is None:
                continue
            key = item_id, identity, reference
            if key in seen:
                continue
            seen.add(key)
            headers = {str(k).lower(): str(v) for k, v in response.get("headers", {}).items()}
            result.observations.append(MappingObservation(
                item_id, identity, request["method"].upper(), status, headers.get("content-type", ""),
                hashlib.sha256(body.encode()).hexdigest(), response.get("body_complete", True) is True, reference,
                classify_mapping_response(status, body, headers),
            ))
    for item_id in assigned:
        for identity in result.assigned_identities:
            if not any(row.item_id == item_id and row.identity == identity for row in result.observations):
                result.coverage_gaps.append(f"{item_id}: missing matching response for {identity}")
    if not identities:
        result.coverage_gaps.append("No assigned identity context is available")
    requirement = task.recovery_context.get("authentication_requirement", {})
    comparison = requirement.get("comparison", "none")
    if comparison in {"account", "role", "tenant"} and len(set(identities) - {"anonymous"}) < 2:
        result.coverage_gaps.append("Comparison requires at least two selected authenticated identities")
    if requirement.get("roles") and not set(identities) - {"anonymous"}:
        result.coverage_gaps.append("Required authenticated role context is unavailable")
    for left, right in combinations(result.observations, 2):
        if left.item_id == right.item_id and left.identity != right.identity:
            result.differences.append({
                "item_id": left.item_id, "left_identity": left.identity, "right_identity": right.identity,
                "status_equal": left.status == right.status,
                "content_type_equal": left.content_type == right.content_type,
                "body_equal": (left.body_sha256 == right.body_sha256
                               if left.body_complete and right.body_complete else None),
                "evidence_refs": [left.evidence_ref, right.evidence_ref],
            })
    result.execution_complete = bool(assigned) and not result.coverage_gaps
    return result

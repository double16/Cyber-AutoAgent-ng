"""Structured declarations of unexecuted mapping coverage, never execution proof."""


def assigned_identities(task) -> set[str]:
    """Return only controller-bound identities, with anonymous for baseline assignments."""
    identities = set(task.auth_context.get("credential_ids", []))
    setup = task.recovery_context.get("authentication_setup", {})
    identities.update(setup.get("credential_ids", []))
    roles = task.recovery_context.get("authentication_requirement", {}).get("roles", [])
    return identities or {f"role:{role}" for role in roles} or {"anonymous"}


def validate_execution_gaps(task, gaps: list[dict[str, str]]) -> list[dict[str, str]]:
    """Reject declarations outside the frozen mapping assignment."""
    if task.recovery_context.get("phase_task_contract", {}).get("task_role") != "mapping":
        raise ValueError("Execution gaps are only supported for mapping assignments")
    requirements = {req.id: req for criterion in task.acceptance.criteria for req in criterion.execution_requirements}
    fields = {"requirement_id", "item_id", "identity", "reason", "explanation", "evidence_ref"}
    result = []
    for gap in gaps:
        if not isinstance(gap, dict) or set(gap) != fields:
            raise ValueError("Execution gap requires exactly the advertised fields")
        if any(not isinstance(value, str) or not value.strip() for value in gap.values()):
            raise ValueError("Execution gap fields must be nonempty strings")
        requirement = requirements.get(gap["requirement_id"])
        if requirement is None or gap["item_id"] not in (requirement.item_ids or (requirement.subject_ref,)):
            raise ValueError("Execution gap must identify a frozen requirement and item")
        if gap["identity"] not in assigned_identities(task):
            raise ValueError("Execution gap identity is not assigned")
        if gap["reason"] not in {"unsafe_to_execute", "identity_unavailable", "limit_exhausted"}:
            raise ValueError("Unknown execution gap reason")
        if gap not in result:
            result.append(dict(gap))
    return result


def withheld_execution_reason(task) -> str:
    """Suppress repair only when declarations cover every outstanding requirement pair."""
    gaps = task.recovery_context.get("execution_gaps", [])
    if not gaps:
        return ""
    gaps = validate_execution_gaps(task, gaps)
    receipts = task.recovery_context.get("execution_evidence_receipts", {})
    outstanding = {
        (req.id, item, identity)
        for criterion in task.acceptance.criteria for req in criterion.execution_requirements
        if not receipts.get(req.id)
        for item in (req.item_ids or (req.subject_ref,)) for identity in assigned_identities(task)
    }
    covered = {(gap["requirement_id"], gap["item_id"], gap["identity"]) for gap in gaps}
    if not outstanding or not outstanding.issubset(covered):
        return ""
    return "Mapping execution incomplete: " + "; ".join(
        f"{gap['item_id']} ({gap['identity']}): {gap['reason']}: {gap['explanation']}" for gap in gaps
    )

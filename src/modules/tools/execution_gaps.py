"""Structured declarations of unexecuted mapping coverage, never execution proof."""

# Recovery-context bookkeeping only: never an agent-submittable gap field.
FROZEN_EXECUTION_GAP_IDENTITIES_KEY = "frozen_execution_gap_identities"


def assigned_identities(task) -> set[str]:
    """Return only controller-bound identities, with anonymous for baseline assignments."""
    identities = set(task.auth_context.get("credential_ids", []))
    setup = task.recovery_context.get("authentication_setup", {})
    identities.update(setup.get("credential_ids", []))
    roles = task.recovery_context.get("authentication_requirement", {}).get("roles", [])
    return identities or {f"role:{role}" for role in roles} or {"anonymous"}


def frozen_execution_gap_identities(task) -> set[str] | None:
    """Return the stored frozen identity snapshot, or ``None`` for legacy gaps.

    A missing, empty, or malformed snapshot falls back to the current
    assignment, so gaps recorded before freezing was introduced keep their
    previous behaviour (including the defensive withheld reason).
    """
    stored = (task.recovery_context or {}).get(FROZEN_EXECUTION_GAP_IDENTITIES_KEY)
    if not isinstance(stored, (list, tuple)) or not stored:
        return None
    if not all(isinstance(identity, str) and identity.strip() for identity in stored):
        return None
    return set(stored)


def execution_gap_identity_snapshot(task) -> list[str]:
    """Return the frozen snapshot to store when gaps are recorded.

    Unions the previously frozen identities with the currently assigned
    identities so recording under a narrowed assignment never invalidates
    gaps recorded under an earlier assignment.
    """
    return sorted(assigned_identities(task) | (frozen_execution_gap_identities(task) or set()))


def _is_gap_assignment(task) -> bool:
    """Return whether a task is a mapping or interactive-discovery assignment."""

    context = task.recovery_context or {}
    return (
        context.get("phase_task_contract", {}).get("task_role") == "mapping"
        or isinstance(context.get("interactive_discovery"), dict)
    )


def validate_execution_gaps(
    task, gaps: list[dict[str, str]],
    allowed_identities: set[str] | list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, str]]:
    """Reject declarations outside the frozen mapping assignment.

    Error messages name the required gap fields, the frozen requirement
    and item IDs, and the assigned identities (the ``allowed`` set used by
    the identity check) so a rejected submission can be corrected without
    guessing: ``item_id`` must be one of the requirement's frozen
    ``item_ids``, or its exact ``subject_ref`` when no item IDs were frozen.

    New submissions leave ``allowed_identities`` unset and are checked
    against the currently assigned identities. Persisted-gap re-validation
    passes a frozen snapshot so a later assignment narrowing cannot
    invalidate a gap that was valid when recorded.
    """

    if not _is_gap_assignment(task):
        raise ValueError(
            "Execution gaps are only supported for mapping assignments and "
            "interactive-discovery tasks; each gap requires exactly the fields "
            "requirement_id, item_id, identity, reason, explanation, and evidence_ref"
        )
    requirements = {req.id: req for criterion in task.acceptance.criteria for req in criterion.execution_requirements}
    allowed = assigned_identities(task) if allowed_identities is None else set(allowed_identities)
    fields = {"requirement_id", "item_id", "identity", "reason", "explanation", "evidence_ref"}
    result = []
    for gap in gaps:
        if not isinstance(gap, dict):
            raise ValueError(
                "Execution gap must be an object with exactly the fields "
                "requirement_id, item_id, identity, reason, explanation, and evidence_ref"
            )
        if set(gap) != fields:
            missing = sorted(fields - set(gap))
            extra = sorted(set(gap) - fields)
            raise ValueError(
                "Execution gap requires exactly the fields requirement_id, item_id, identity, "
                f"reason, explanation, and evidence_ref; missing: {', '.join(missing) or 'none'}; "
                f"extra: {', '.join(extra) or 'none'}"
            )
        if any(not isinstance(value, str) or not value.strip() for value in gap.values()):
            raise ValueError("Execution gap fields must be nonempty strings")
        requirement = requirements.get(gap["requirement_id"])
        allowed_items = tuple(requirement.item_ids or (requirement.subject_ref,)) if requirement else ()
        if requirement is None or gap["item_id"] not in allowed_items:
            raise ValueError(
                "Execution gap must identify a frozen requirement and item: requirement_id must be one of "
                f"{sorted(requirements)} and item_id must be one of the frozen item IDs for that "
                f"requirement (its subject_ref when no item IDs are frozen); supplied "
                f"requirement_id={gap['requirement_id']!r}, item_id={gap['item_id']!r}; frozen items for "
                f"requirement_id={gap['requirement_id']!r} are {list(allowed_items)}; each gap "
                "requires exactly the fields requirement_id, item_id, identity, reason, "
                "explanation, and evidence_ref"
            )
        if gap["identity"] not in allowed:
            raise ValueError(
                "Execution gap identity is not assigned: identity must be one of the assigned "
                f"identities {sorted(allowed)}; supplied identity={gap['identity']!r}"
            )
        if gap["reason"] not in {"unsafe_to_execute", "identity_unavailable", "limit_exhausted"}:
            raise ValueError("Unknown execution gap reason")
        if gap not in result:
            result.append(dict(gap))
    return result


def _offending_stored_gap(task, stored_gaps, allowed_identities=None):
    """Return the first stored gap that fails individual re-validation, if identifiable."""
    if not isinstance(stored_gaps, (list, tuple)):
        return stored_gaps
    for gap in stored_gaps:
        try:
            validate_execution_gaps(task, [gap], allowed_identities=allowed_identities)
        except ValueError:
            return gap
    return stored_gaps


def withheld_execution_reason(task) -> str:
    """Suppress repair only when declarations cover every outstanding requirement pair."""
    stored_gaps = task.recovery_context.get("execution_gaps", [])
    if not stored_gaps:
        return ""
    # Persisted gaps are judged against the identities frozen at record time
    # when a snapshot exists; legacy gaps fall back to the current assignment.
    allowed = frozen_execution_gap_identities(task)
    effective_identities = allowed if allowed is not None else assigned_identities(task)
    try:
        gaps = validate_execution_gaps(task, stored_gaps, allowed_identities=effective_identities)
    except ValueError as error:
        # Persisted gaps were validated when recorded; auth assignments may
        # have narrowed since then. A stale stored gap must fail this task
        # only, not terminate the operation, and must not be dropped.
        return (
            "Mapping execution incomplete: persisted execution gap could not be re-validated: "
            f"{error}; offending execution gap: "
            f"{_offending_stored_gap(task, stored_gaps, allowed_identities=effective_identities)!r}; "
            f"currently assigned identities: {sorted(assigned_identities(task))}; "
            "stored execution gaps were preserved."
        )
    receipts = task.recovery_context.get("execution_evidence_receipts", {})
    outstanding = {
        (req.id, item, identity)
        for criterion in task.acceptance.criteria for req in criterion.execution_requirements
        if not receipts.get(req.id)
        for item in (req.item_ids or (req.subject_ref,)) for identity in effective_identities
    }
    covered = {(gap["requirement_id"], gap["item_id"], gap["identity"]) for gap in gaps}
    if not outstanding or not outstanding.issubset(covered):
        return ""
    return "Mapping execution incomplete: " + "; ".join(
        f"{gap['item_id']} ({gap['identity']}): {gap['reason']}: {gap['explanation']}" for gap in gaps
    )

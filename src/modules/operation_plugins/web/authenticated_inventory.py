"""Role-specific supplemental discovery tasks; existing coverage snapshots remain immutable."""

import hashlib

from modules.tools.memory import (
    AcceptanceBasis,
    AcceptanceContract,
    AcceptanceCriterion,
    DiscoveryProcedure,
    EvidenceRequirement,
    Task,
)


def supplemental_mapping_tasks(
    source: Task, credentials: tuple[dict, ...], ready_ids: tuple[str, ...], existing: list[Task], module: str
) -> list[Task]:
    """Schedule one discovery context per role/service; retry gaps with newly validated credentials."""
    if source.recovery_context.get("supplemental_inventory"):
        return []
    covered = {
        tuple(task.recovery_context["supplemental_inventory"][key] for key in ("target", "role"))
        for task in existing
        if task.recovery_context.get("supplemental_inventory") and task.status in {"pending", "active", "done"}
    }
    known_ids = {task.task_uid for task in existing}
    tasks = []
    for credential in credentials:
        credential_id = str(credential["credential_id"])
        if credential_id not in ready_ids:
            continue
        target, role = str(credential["target"]), str(credential.get("role") or "user")
        if (target, role) in covered:
            continue
        key = hashlib.sha256(f"{target}|{role}|{credential_id}".encode()).hexdigest()[:20]
        uid = f"authenticated-inventory:{key}"
        if uid in known_ids:
            continue
        tasks.append(
            Task(
                task_uid=uid,
                title=f"Map API and client usages as {role}",
                objective=(
                    f"Map authorized target {target} as role {role} using the bound validated context. "
                    "Acquire API manifests, HTML and JavaScript, including newly exposed/lazy assets. "
                    "Preserve complete request usages and context provenance in a supplemental inventory "
                    "manifest. Do not submit forms or execute write operations during mapping. "
                    "Record missing browser/tool authentication and unresolved surfaces as coverage gaps."
                ),
                phase=source.phase,
                status="pending",
                target_scope="subset",
                target_ids=list(source.target_ids),
                auth_context={"mode": "authenticated", "credential_ids": [credential_id]},
                acceptance=AcceptanceContract(
                    mode="outcome",
                    basis=AcceptanceBasis(
                        kind="procedure",
                        description="Authenticated supplemental request-usage mapping",
                        source_refs=(f"target:{target}",),
                        procedure=DiscoveryProcedure(
                            methods=("request", "analyze"),
                            limits={"max_items": 500},
                            stop_condition="first_limit_reached",
                            gap_policy="record_unassessed",
                            output_kind="inventory_manifest",
                        ),
                    ),
                    criteria=(
                        AcceptanceCriterion(
                            id="authenticated-inventory",
                            description=(
                                "Publish source-backed request usages and evidence-backed discovery/context gaps."
                            ),
                            evidence_requirements=(EvidenceRequirement(kind="inventory_manifest"),),
                        ),
                    ),
                ),
                recovery_context={
                    "supplemental_inventory": {"target": target, "role": role},
                    "authentication_requirement": {"roles": [role], "comparison": "none"},
                    "phase_task_contract": {"module": module, "task_role": "mapping", "workstream": "client_side_api"},
                },
            )
        )
        covered.add((target, role))
    return tasks

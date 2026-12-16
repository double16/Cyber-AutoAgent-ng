"""Role-specific supplemental discovery tasks; existing coverage snapshots remain immutable."""

import hashlib

from modules.tools.memory import (
    AcceptanceBasis,
    AcceptanceContract,
    AcceptanceCriterion,
    DiscoveryProcedure,
    EvidenceRequirement,
    ExecutionRequirement,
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
                title=f"Crawl and map API and client usages as {role}",
                objective=(
                    f"Map authorized target {target} as role {role} using the bound validated context. "
                    "Perform a bounded authenticated crawl of in-scope navigation and linked resources; "
                    "inspect role-specific pages, client routes and newly exposed/lazy assets. "
                    "Acquire API manifests and inspect captured HTML and JavaScript. "
                    "Use an authentication-capable crawler, browser or runtime tool; retain evidence of "
                    "the selected identity's use, crawl seeds, limits, visited URLs and discovered paths. "
                    "Never silently fall back to anonymous crawling. "
                    "Preserve complete request usages and context provenance in a supplemental inventory "
                    "manifest. Do not submit forms or execute write operations during mapping. "
                    "Record missing browser/tool authentication and unresolved surfaces as coverage gaps. "
                    "Unavailable authenticated crawling leaves the crawl criterion incomplete; an inventory "
                    "publication or replay of known requests alone does not satisfy it."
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
                            methods=("crawl", "request", "analyze"),
                            limits={"max_items": 500},
                            stop_condition="first_limit_reached",
                            gap_policy="record_unassessed",
                            output_kind="inventory_manifest",
                        ),
                    ),
                    criteria=(
                        AcceptanceCriterion(
                            id="authenticated-crawl",
                            description=(
                                "Complete a bounded crawl of the authorized target using the selected "
                                "authenticated role context. Retain identity-use evidence, seeds, limits, "
                                "visited URLs and discovered paths. Anonymous crawling or replay alone "
                                "does not satisfy this criterion; unavailable authenticated crawling "
                                "remains incomplete coverage."
                            ),
                            evidence_requirements=(EvidenceRequirement(kind="durable_evidence"),),
                            execution_requirements=(ExecutionRequirement(
                                id="authenticated-crawl-execution",
                                description="Execute bounded authenticated crawling of the authorized target.",
                                subject_ref=f"target:{target}",
                                capabilities=("crawl",),
                            ),),
                        ),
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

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
    source: Task, credentials: tuple[dict, ...], ready_ids: tuple[str, ...], existing: list[Task], module: str, targets: tuple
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
        from modules.tools.authentication import _credential_target_url_contains

        matches = [item for item in targets if item.target_id in source.target_ids
                   and _credential_target_url_contains(item.value, target, label="credential target")]
        if len(matches) != 1:
            raise ValueError(f"Supplemental mapping target is unresolved or ambiguous: {target}")
        target_id = matches[0].target_id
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
                    "Run crawlers as standalone commands, without pipelines or trailing commands that mask "
                    "their exit status; inspect output in a separate tool call. Prefer structured "
                    "request/response output (Katana: -jsonl), retaining termination outcome and "
                    "available request methods, status codes and capture references. Distinguish "
                    "discovered URLs from requests actually executed; a successful root request "
                    "does not prove authenticated execution of every discovered endpoint. "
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
                target_ids=[target_id],
                auth_context={"mode": "authenticated", "credential_ids": [credential_id]},
                acceptance=AcceptanceContract(
                    mode="outcome",
                    basis=AcceptanceBasis(
                        kind="procedure",
                        description="Authenticated supplemental request-usage mapping",
                        source_refs=(f"target:{target_id}",),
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
                                "remains incomplete coverage. Publish source-backed request usages and "
                                "evidence-backed discovery/context gaps in a validated inventory manifest. "
                                "Crawling without inventory publication does not complete this criterion."
                            ),
                            evidence_requirements=(
                                EvidenceRequirement(kind="durable_evidence"),
                                EvidenceRequirement(kind="inventory_manifest"),
                            ),
                            execution_requirements=(ExecutionRequirement(
                                id="authenticated-crawl-execution",
                                description="Execute bounded authenticated crawling of the authorized target.",
                                subject_ref=f"target:{target_id}",
                                capabilities=("crawl",),
                            ),),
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


def interactive_mapping_tasks(source: Task, extraction: dict, reference: str, existing: list[Task]) -> list[Task]:
    """Assign evidence-backed client routes independently of HTTP crawl completion."""
    from urllib.parse import urljoin

    from modules.tools.authentication import _credential_target_url_contains

    context = source.recovery_context.get("supplemental_inventory", {})
    if not context:
        return []
    target, role = context["target"], context["role"]
    known = {task.task_uid for task in existing}
    tasks = []
    if extraction.get("schema_version") == "client_bundle_inventory_v2":
        routes = extraction.get("spa_routes", [])
    elif extraction.get("schema_version") == 1:
        routes = [item.get("value") for item in extraction.get("items", [])
                  if item.get("target_id") in source.target_ids
                  and item.get("kind") in {"endpoint", "workflow"}
                  and item.get("attributes", {}).get("interactive_discovery", {}).get("required") is True
                  and item.get("attributes", {}).get("interactive_discovery", {}).get("evidence_refs")]
    else:
        return []
    if not isinstance(routes, list):
        return []
    for route in sorted({route for route in routes if isinstance(route, str)}):
        if not route.startswith(("/", "http://", "https://")) or any(c in route for c in "{}*?"):
            continue
        if ":" in route and not route.startswith(("http://", "https://")):
            continue
        url = urljoin(target.rstrip("/") + "/", route)
        if not _credential_target_url_contains(target, url, label="interactive discovery route"):
            continue
        key = hashlib.sha256(f"{target}|{role}|{url}".encode()).hexdigest()[:24]
        uid = f"interactive-inventory:{key}"
        if uid in known:
            continue
        tasks.append(Task(
            task_uid=uid, title=f"Explore authenticated client surface as {role}",
            objective=(
                f"Explore {url} using the assigned {role} identity in an authenticated browser. "
                "Follow read-only in-scope navigation and inspect lazy assets and captured requests. "
                "Use depth 2 and at most 500 surfaces. Allow 120 seconds plus measured tool/model "
                "latency, with a hard 10-minute elapsed ceiling. "
                "Do not submit forms, execute write operations or perform authorization comparisons. "
                "Publish discovered request usages and provenance in an inventory manifest. "
                "Distinguish discovered routes from executed requests. Missing browser authentication "
                "or unexercised assigned coverage remains incomplete, with explicit evidence-backed gaps. "
                "If the verified identity receives an explicit denial (401 or 403) and no accessible controls "
                "remain, publish the denial on an inventory item for this URL as structured "
                "attributes.interactive_denial with status, the bound credential identity, "
                "accessible_controls_remaining=false, and a captured-denial evidence_ref, and record acceptance "
                "as a satisfied observation. Prose alone does not complete the surface."
            ), phase=source.phase, status="pending", target_scope=source.target_scope,
            target_ids=list(source.target_ids), auth_context=dict(source.auth_context), evidence=[reference],
            acceptance=AcceptanceContract(
                mode="outcome", basis=AcceptanceBasis(
                    kind="procedure", description="Evidence-backed authenticated interactive discovery",
                    source_refs=tuple(f"target:{target_id}" for target_id in source.target_ids),
                    procedure=DiscoveryProcedure(
                        methods=("browser", "analyze"),
                        limits={"max_depth": 2, "max_items": 500, "max_duration_minutes": 2,
                                "max_elapsed_duration_minutes": 10},
                        stop_condition="first_limit_reached", gap_policy="record_unassessed",
                        output_kind="inventory_manifest",
                    ),
                ), criteria=(AcceptanceCriterion(
                    id="interactive-discovery", description=(
                        f"Exercise assigned client surface {url} with the selected authenticated browser identity. "
                        "Publish request usages and lazy-asset discoveries with provenance. HTTP crawling alone "
                        "does not satisfy interactive coverage. If the verified identity receives an explicit "
                        "denial and no accessible controls remain on the assigned surface, record the denial as "
                        "an assessed mapping observation; it does not prove authorization correctness. Missing "
                        "identity or unexercised assigned controls remains incomplete coverage. Publish such a "
                        "denial as structured attributes.interactive_denial on an inventory item for this URL "
                        "(status 401 or 403, bound credential identity, accessible_controls_remaining=false, "
                        "captured-denial evidence_ref cited in acceptance) and accept it as a satisfied "
                        "observation; Python re-verifies identity, execution and exhaustion, and prose alone "
                        "does not complete the surface."
                    ), evidence_requirements=(EvidenceRequirement(kind="durable_evidence"),
                                              EvidenceRequirement(kind="inventory_manifest")),
                    execution_requirements=(ExecutionRequirement(
                        id="interactive-discovery-execution", description="Navigate the assigned authenticated UI",
                        subject_ref=url, capabilities=("request",),
                    ),),
                ),),
            ), recovery_context={
                "interactive_discovery": {"url": url, "source_ref": reference},
                "supplemental_inventory": dict(context),
                "authentication_requirement": {"roles": [role], "comparison": "none"},
                "phase_task_contract": dict(source.recovery_context.get("phase_task_contract", {})),
            },
        ))
        known.add(uid)
    return tasks

"""Choose scoped work from declared HTTP subjects before tasks are persisted."""

import hashlib
import json
from dataclasses import replace
from enum import StrEnum

from modules.handlers.utils import sanitize_toon_value
from modules.operation_plugins.web.request_usage import request_contract_diagnostics
from modules.tools.http_request_usages import request_usage, resolve_request
from modules.tools.memory import (
    AcceptanceBasis,
    AcceptanceContract,
    AcceptanceCriterion,
    DiscoveryProcedure,
    EvidenceRequirement,
    current_workflow_tasks,
)


class ResolutionPurpose(StrEnum):
    """Distinguish declaration mapping from concrete input resolution."""

    REQUEST_CONTRACT = "request_contract"
    REQUEST_INPUTS = "request_inputs"


def needs_resolution(item: dict) -> bool:
    """A valid declaration need not be ready for application execution."""
    classification = classify_subject(item)
    return classification["kind"] == "discovery_candidate" or classification["reason"] == "input_resolution_required"


def classify_subject(item: dict) -> dict:
    """Classify declarations without inferring request formats or server behavior."""
    attributes = item.get("attributes", {})
    for reference_field in ("input_binding_evidence", "implementation_refs"):
        references = attributes.get(reference_field, [])
        if not isinstance(references, list) or not all(
            isinstance(reference, str) and reference.startswith(("artifact:", "artifact_id:"))
            for reference in references
        ):
            return {"kind": "discovery_candidate", "reason": "invalid_evidence_metadata"}
    usage = attributes.get("request_usage")
    if usage:
        if request_contract_diagnostics(usage):
            return {"kind": "discovery_candidate", "reason": "inconsistent_request_contract"}
        try:
            resolve_request(usage)
        except ValueError:
            return {"kind": "request_usage", "reason": "input_resolution_required"}
        return {"kind": "request_usage", "reason": "declared_request_combination"}
    if attributes.get("http_subject_kind") == "navigation" and item.get("kind") == "endpoint":
        return {"kind": "navigation", "reason": "declared_navigation_surface"}
    return {"kind": "discovery_candidate", "reason": "missing_request_contract"}


def execution_usage(item: dict, *, navigation: bool = False) -> dict | None:
    """Navigation GETs are explicit accessibility work, never application operations."""
    if classify_subject(item)["reason"] == "invalid_evidence_metadata":
        return None
    usage = item.get("attributes", {}).get("request_usage")
    if usage:
        return usage
    if navigation and classify_subject(item)["kind"] == "navigation":
        return request_usage("GET", item["value"])
    return None


def assignment_guidance(context: dict) -> str:
    """Render subject diagnostics once without repeating full inventory records."""
    rows = context.get("inventory_assignment", [])
    if not rows:
        return ""
    fields = ("item_id", "kind", "reason")
    return (f"inventory_subjects[{len(rows)}]{{{','.join(fields)}}}:\n"
            + "\n".join("  " + ",".join(sanitize_toon_value(row[field]) for field in fields) for row in rows))


def subject_key(item: dict, items: dict) -> str:
    """Snapshot republishing alone does not create a new source investigation subject."""
    attributes = item.get("attributes", {})
    owner = items.get(attributes.get("endpoint_id"), {})
    identity = [item.get("target_id"), item.get("kind"), item.get("value"), owner.get("value"),
                sorted(attributes.get("implementation_refs", []), key=lambda value: json.dumps(value, sort_keys=True))]
    if attributes.get("request_usage"):
        identity.extend([attributes["request_usage"], attributes.get("usage_evidence", []),
                         sorted(attributes.get("input_binding_evidence", []), key=lambda value: json.dumps(value, sort_keys=True))])
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()



def equivalent_inventory_ids(current: dict, previous: dict) -> dict[str, set[str]]:
    """Match unchanged declarations across snapshots without changing frozen records."""
    def key(item):
        attributes = item.get("attributes", {})
        usage = dict(attributes.get("request_usage") or {})
        usage.pop("id", None)
        # Exact declarations only: evidence availability cannot establish semantic equivalence.
        return json.dumps([item.get("target_id"), item.get("kind"), item.get("value"), usage,
                           attributes.get("http_subject_kind"), attributes.get("interaction")], sort_keys=True)

    by_key = {}
    for item in current["items"]:
        by_key.setdefault(key(item), set()).add(item["id"])
    return {item["id"]: by_key.get(key(item), set()) for item in previous["items"]}

def discovery_subject_state(key: str, tasks: list, phase: int) -> str:
    """Classify assignment and completion from controller-owned discovery task state."""
    related = [task for task in current_workflow_tasks(tasks) if task.phase == phase
               and task.recovery_context.get("inventory_resolution")
               and any(row.get("subject_key") == key
                       for row in task.recovery_context.get("inventory_assignment", []))]
    if any(task.status == "done" and task.recovery_context.get("inventory_completion", {}).get("subject_outcomes")
           for task in related):
        return "completed_investigation"
    if any(task.status in {"pending", "active"} for task in related):
        return "active_assignment"
    if any(task.recovery_context.get("inventory_completion", {}).get("unresolved_gaps") for task in related):
        return "exhausted_recovery"
    if any(task.status == "done" for task in related):
        return "retryable_failure"
    if any(task.status in {"partial_failure", "blocked", "superseded", "replanned"} for task in related):
        return "retryable_failure"
    return "unassigned"


def investigated_discovery_ids(manifest: dict, tasks: list, phase: int) -> set[str]:
    """Return subjects with completed, validated mapping output, following replacements."""
    items = {item["id"]: item for item in manifest["items"]}
    return {identifier for identifier, item in items.items()
            if needs_resolution(item)
            and discovery_subject_state(subject_key(item, items), tasks, phase) == "completed_investigation"}


def assign_inventory_tasks(tasks: list, existing: list, load_manifest) -> list:
    """Transform new web coverage templates before identity expansion and persistence.

    Frozen source snapshots are never changed. Discovery-only subjects produce an artifact
    mapping task once per snapshot/subject set, independent of authentication comparison fan-out.
    """
    archived_ids = {task.task_uid for task in existing if task.status == "replanned"}

    def fresh_uid(base):
        candidate = base
        generation = 0
        while candidate in archived_ids:
            generation += 1
            candidate = f"{base}:reset:{generation}"
        return candidate

    existing = current_workflow_tasks(existing)
    result = []
    known = {task.task_uid for task in existing}
    for task in tasks:
        context = task.recovery_context
        contract = context.get("phase_task_contract", {})
        workstream = contract.get("workstream")
        if (contract.get("module") != "web" or task.acceptance.basis.kind != "snapshot"
                or workstream not in {"unauthenticated_baseline", "authenticated_credential_coverage",
                                      "authorization_comparison"}):
            result.append(task)
            continue
        reference = next(ref for ref in task.acceptance.basis.source_refs if ref.startswith("artifact:"))
        manifest, digest = load_manifest(reference)
        if digest != task.acceptance.basis.snapshot_hash:
            raise ValueError("Inventory assignment snapshot changed")
        items = {item["id"]: item for item in manifest["items"]}
        rows = []
        for item_id in task.acceptance.basis.item_ids:
            item = items[item_id]
            rows.append({"item_id": item_id, **classify_subject(item),
                         "subject_key": subject_key(item, items), "target_id": item.get("target_id"),
                         "source_request_usage": item.get("attributes", {}).get("request_usage"),
                         "resolution_purpose": str(ResolutionPurpose.REQUEST_INPUTS if
                             classify_subject(item)["reason"] == "input_resolution_required" else
                             ResolutionPurpose.REQUEST_CONTRACT)})
        runnable = [row["item_id"] for row in rows if (
            row["kind"] == "request_usage" and row["reason"] != "input_resolution_required"
        ) or (row["kind"] == "navigation" and workstream != "authorization_comparison")]
        candidates = [row["item_id"] for row in rows if row["item_id"] not in runnable
                      and discovery_subject_state(row["subject_key"], [*existing, *result], task.phase)
                      not in {"completed_investigation", "active_assignment", "exhausted_recovery"}]
        partitions = {
            "navigation": [item for item in runnable if classify_subject(items[item])["kind"] == "navigation"],
            "request_usage": [item for item in runnable if classify_subject(items[item])["kind"] == "request_usage"],
        }
        for partition, partition_items in partitions.items():
            if not partition_items:
                continue
            navigation_only = partition == "navigation"
            description = (
                "Capture accessibility of the assigned navigation surfaces with GET and retain responses. "
                "SPA shells and errors establish accessibility observations only, not application operation "
                "success or authorization enforcement."
            ) if navigation_only else task.objective
            criteria = tuple(replace(criterion, description=description if navigation_only else criterion.description,
                                     execution_requirements=tuple(
                                         replace(requirement, item_ids=tuple(
                                             item for item in requirement.item_ids if item in partition_items
                                         )) for requirement in criterion.execution_requirements
                                         if set(requirement.item_ids) & set(partition_items)
                                     )) for criterion in task.acceptance.criteria)
            identity = [task.phase, digest, partition, sorted(partition_items), workstream,
                        task.target_scope, sorted(task.target_ids), context.get("authentication_requirement"),
                        task.auth_context]
            partition_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
            task_uid = fresh_uid(f"http-{partition}:{partition_key}")
            equivalent = any(
                prior.phase == task.phase and prior.acceptance.basis.snapshot_hash == digest
                and set(prior.acceptance.basis.item_ids) == set(partition_items)
                and prior.target_scope == task.target_scope and set(prior.target_ids) == set(task.target_ids)
                and prior.recovery_context.get("phase_task_contract", {}).get("workstream") == workstream
                and prior.recovery_context.get("http_execution_kind") == partition
                and prior.recovery_context.get("authentication_requirement") == context.get("authentication_requirement")
                and prior.auth_context == task.auth_context for prior in existing
            )
            if task_uid in known or equivalent:
                continue
            known.add(task_uid)
            result.append(replace(task, task_uid=task_uid, objective=description, acceptance=replace(
                task.acceptance, manifest_hash="", frozen_at="", criteria=criteria,
                basis=replace(task.acceptance.basis, item_ids=tuple(partition_items)),
            ), recovery_context={**context, "inventory_assignment": [
                                     row for row in rows if row["item_id"] in partition_items
                                 ],
                                 "http_execution_kind": "navigation" if navigation_only else "request_usage"}))
        if not candidates:
            continue
        key = hashlib.sha256(json.dumps([task.phase, digest, sorted(candidates),
                                           sorted(row["subject_key"] for row in rows if row["item_id"] in candidates)]).encode()).hexdigest()[:24]
        uid = fresh_uid(f"inventory-resolution:{key}")
        matching = [item for item in existing if item.task_uid == uid]
        if matching and any(item.status in {"pending", "active"} or (
            item.status == "done" and item.recovery_context.get("inventory_completion", {}).get("subject_outcomes")
        ) for item in matching):
            continue
        lineage = list(matching)
        seen = {item.task_uid for item in lineage}
        while True:
            children = [item for item in existing if item.task_uid not in seen and (
                item.replacement_of in seen or item.recovery_context.get("inventory_retry_of") in seen
                or item.recovery_context.get("inventory_retry_root") == uid)]
            if not children:
                break
            lineage.extend(children)
            seen.update(item.task_uid for item in children)
        retry_count = max((item.recovery_context.get("inventory_retry_attempt", 0)
                           for item in lineage), default=0)
        replacement_of = max(lineage, key=lambda item: item.recovery_context.get(
            "inventory_retry_attempt", 0)).task_uid if lineage else None
        if matching:
            if retry_count >= 2:
                continue
            uid = f"{uid}:retry:{retry_count + 1}"
        if uid in known:
            continue
        known.add(uid)
        result.append(replace(
            task, task_uid=uid, replacement_of=replacement_of,
            title="Resolve discovered HTTP request contracts", auth_context={},
            evidence=[reference],
            objective=(
                "Inspect scoped source artifacts for assigned discovery subjects " + ", ".join(candidates)
                + ". Preserve SPA routes and parameter declarations. Publish separately evidenced application "
                "request usages in an inventory manifest, or retain explicit unresolved gaps. "
                "For request_inputs assignments, resolve concrete inputs from frozen sources and "
                "current-operation prerequisite artifacts before execution. Preserve original declarations "
                "and publish new usages with input_binding_evidence containing canonical artifact references "
                "supporting the chosen values. Schema examples are candidates, never established credentials "
                "or owned resources. Do not place authentication secrets in usages; authentication remains "
                "controller-managed. If suitable inputs are unavailable, publish an evidence-backed gap. "
                "A gap completes resolution only; execution and authorization remain unassessed. "
                "Resolved usage attributes must include source_subject_ids linking assigned item IDs. "
                "Unresolved gaps must include exact item_id, target_id, and a non-empty reason. Do not guess "
                "methods, inputs or bodies, execute application requests, or test authorization."
            ),
            acceptance=AcceptanceContract(mode="outcome", basis=AcceptanceBasis(
                kind="procedure", description="Resolve discovered request contracts from scoped sources",
                source_refs=tuple(f"target:{target_id}" for target_id in task.target_ids),
                procedure=DiscoveryProcedure(methods=("analyze",), limits={"max_items": len(candidates)},
                                             stop_condition="first_limit_reached", gap_policy="record_unassessed",
                                             output_kind="inventory_manifest"),
            ), criteria=(AcceptanceCriterion(
                id="resolve-request-contracts", description=(
                    "Publish a source-backed inventory manifest retaining each assigned discovery and its "
                    "resolved usages or explicit coverage gaps. No authorization conclusion is required."
                ), evidence_requirements=(EvidenceRequirement(kind="inventory_manifest"),),
            ),)),
            recovery_context={
                "phase_task_contract": {**contract, "workstream": "request_contract_mapping",
                                        "execution_owner": "executor", "task_role": "mapping"},
                "coverage_family": "request_contract_mapping", "inventory_resolution": True,
                "inventory_retry_of": uid.split(":retry:")[0] if replacement_of else None,
                "inventory_retry_root": uid.split(":retry:")[0],
                "inventory_retry_attempt": retry_count + 1 if replacement_of else 0,
                "inventory_assignment_source": {"reference": reference, "sha256": digest},
                "inventory_assignment": [row for row in rows if row["item_id"] in candidates],
                "authentication_requirement": {"comparison": "none", "roles": []},
            },
        ))
    return result


def discovery_review(manifest: dict, assignments: list) -> dict:
    """Describe structural presence without deciding whether source evidence supports a claim."""
    outcomes, errors, subjects = [], [], []
    items = [item for item in manifest.get("items", []) if isinstance(item, dict)]
    gaps = [gap for gap in manifest.get("unassessed_gaps", []) if isinstance(gap, dict)]
    for row in assignments:
        identifier, target = row.get("item_id"), row.get("target_id")
        retained = [item for item in items if item.get("id") == identifier and item.get("target_id") == target]
        linked_gaps = [gap for gap in gaps if gap.get("item_id") == identifier]
        valid_gaps = [gap for gap in linked_gaps if gap.get("target_id") == target
                      and isinstance(gap.get("reason"), str) and gap["reason"].strip()]
        resolved = []
        input_errors = []
        purpose = ResolutionPurpose(row.get("resolution_purpose", "request_contract"))
        for item in items:
            attributes = item.get("attributes", {})
            links = attributes.get("source_subject_ids", [])
            if item.get("target_id") == target and isinstance(links, list) and identifier in links:
                if classify_subject(item)["reason"] == "invalid_evidence_metadata" and not valid_gaps:
                    input_errors.append({"item_id": identifier, "target_id": target,
                                         "code": "missing_binding_evidence", "field": "attributes.evidence",
                                         "reason": "Evidence metadata requires canonical artifact-reference strings"})
                    continue
                diagnostics = request_contract_diagnostics(attributes["request_usage"]) if (
                    "request_usage" in attributes) else []
                if diagnostics and not valid_gaps:
                    errors.append({"item_id": identifier, "target_id": target,
                                   "code": "invalid_request_contract", "field": "attributes.request_usage",
                                   "reason": f"Invalid linked request {item['id']}: {diagnostics}"})
                    continue

            if (item.get("target_id") == target and isinstance(links, list) and identifier in links
                    and classify_subject(item)["kind"] == "request_usage" and attributes.get("usage_evidence")):
                if purpose == ResolutionPurpose.REQUEST_INPUTS:
                    if classify_subject(item)["reason"] != "declared_request_combination":
                        input_errors.append({"item_id": identifier, "target_id": target,
                            "code": "unresolved_request_inputs", "field": "attributes.request_usage",
                            "reason": "Inputs remain unresolved: a resolved usage must both resolve to "
                                      "non-empty literal inputs and preserve the frozen method and symbolic "
                                      "inputs; symbolic, empty, or omitted inputs fail one of those checks. "
                                      "Publish supported concrete bindings or an explicit gap"})
                        continue
                    from modules.operation_plugins.web.usage_evidence import request_bindings

                    usage = attributes["request_usage"]
                    url, headers, body = resolve_request(usage)
                    if request_bindings(row["source_request_usage"], {
                        "method": usage["method"], "url": url, "headers": headers, "body": body,
                    }) is None:
                        input_errors.append({"item_id": identifier, "target_id": target,
                            "code": "request_contract_mismatch", "field": "attributes.request_usage",
                            "reason": "Resolved request does not preserve the frozen method and inputs: "
                                      "literal inputs must be non-empty and match the frozen symbolic "
                                      "contract. Publish supported concrete bindings or an explicit gap"})
                        continue
                    binding_refs = attributes.get("input_binding_evidence")
                    if not isinstance(binding_refs, list) or not binding_refs or not all(
                        isinstance(ref, str) and ref.startswith(("artifact:", "artifact_id:")) for ref in binding_refs
                    ):
                        input_errors.append({"item_id": identifier, "target_id": target,
                            "code": "missing_binding_evidence", "field": "attributes.input_binding_evidence",
                            "expected_type": "non-empty list of artifact-reference strings",
                            "actual_type": type(binding_refs).__name__,
                            "invalid_entries": [index for index, ref in enumerate(binding_refs)
                                                if not isinstance(ref, str) or not ref.startswith(
                                                    ("artifact:", "artifact_id:"))]
                                               if isinstance(binding_refs, list) else [],
                            "reason": ("Expected a non-empty list of artifact-reference strings, for example "
                                       '["artifact:artifacts/capture.json"]. Structured objects are invalid.')})
                        continue
                resolved.append(item)
        subjects.append({"item_id": identifier, "target_id": target, "retained": bool(retained),
                         "resolution_status_present": any("resolution_status" in item.get("attributes", {})
                                                          for item in retained),
                         "gap_present": bool(linked_gaps), "valid_gap": bool(valid_gaps)})
        if not resolved and not valid_gaps:
            if input_errors:
                errors.extend(input_errors)
                continue
            linked = [item for item in items if item.get("target_id") == target
                      and isinstance(item.get("attributes", {}).get("source_subject_ids"), list)
                      and identifier in item["attributes"]["source_subject_ids"]]
            field = ("attributes.source_subject_ids" if not linked else
                     "attributes.request_usage" if not any(item.get("attributes", {}).get("request_usage")
                                                          for item in linked) else "attributes.usage_evidence")
            code = {"attributes.source_subject_ids": "missing_subject_linkage",
                    "attributes.request_usage": "missing_request_usage",
                    "attributes.usage_evidence": "missing_usage_evidence"}[field]
            errors.append({"item_id": identifier, "target_id": target, "code": code, "field": field,
                           "reason": f"Missing or invalid {field} for this subject and target. "
                                     "Require a source-linked usable request usage with structured usage_evidence "
                                     "or an explicit gap with exact item_id, target_id and non-empty reason"})
            if linked_gaps:
                errors.append({"item_id": identifier, "target_id": target,
                               "code": "invalid_coverage_gap", "field": "unassessed_gaps",
                               "reason": "Gap must match the assigned target_id and contain a non-empty reason"})

        else:
            outcomes.append({"item_id": identifier, "target_id": target,
                             "subject_key": row.get("subject_key"),
                             "outcome": "resolved" if resolved else "unresolved",
                             "usage_item_ids": [item["id"] for item in resolved]})
    return {"validated": bool(assignments) and not errors, "subject_outcomes": outcomes,
            "subjects": subjects, "errors": errors}


def discovery_outcomes(manifest: dict, assignments: list) -> list[dict] | None:
    """Keep the completion API compatible with persisted task callers."""
    review = discovery_review(manifest, assignments)
    return review["subject_outcomes"] if review["validated"] else None


def discovery_exhaustion(task) -> dict | None:
    """Retain explicit gaps once the final bounded attempt cannot complete."""
    if task.recovery_context.get("inventory_retry_attempt", 0) < 2:
        return None
    return {"validated": False, "unresolved_gaps": [
        {"item_id": row.get("item_id"), "target_id": row.get("target_id"),
         "reason": "bounded_discovery_recovery_exhausted"}
        for row in task.recovery_context.get("inventory_assignment", [])]}

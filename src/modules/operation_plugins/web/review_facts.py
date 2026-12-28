"""Compact declaration and acquisition facts for web evidence review."""

import json

from modules.handlers.utils import sanitize_toon_value


def review_policy(task, policy: str, publication_guidance: str) -> str:
    """Select mapping semantics from structured task metadata, never its title."""
    procedure = task.acceptance.basis.procedure
    mapping = bool(task.recovery_context.get("inventory_resolution") or (
        procedure and procedure.output_kind == "inventory_manifest"
    ) or task.recovery_context.get("phase_task_contract", {}).get("task_role") in {"mapping", "recon"})
    if not mapping:
        return policy
    before, _, remaining = policy.partition("## Runtime comparison review")
    _, _, after = remaining.partition("## Mapping and shared review")
    return before + after + "\n\nPublication semantics (review only):\n" + publication_guidance.partition("## Repair submission only")[0]


def acquisition_summary(manifest: dict) -> dict:
    """Derive acquisition facts from structured records, including older saved manifests."""
    attempts = [attempt for coverage in manifest.get("mapping_coverage", [])
                if coverage.get("workstream") == "api_contracts" for attempt in coverage.get("attempts", [])]
    contracts = [{"url": attempt["url"], "artifact_ref": attempt["artifact_ref"]}
                 for attempt in attempts if attempt.get("outcome") == "contract"]
    return {
        "contracts": contracts,
        "contract_count": len(contracts),
        "request_usage_count": sum(bool(item.get("attributes", {}).get("request_usage"))
                                   for item in manifest.get("items", [])),
        "failed_candidate_count": sum(attempt.get("outcome") not in {"contract", "reference_document"}
                                      for attempt in attempts),
    }


def discovery_reviews(task, references, load_manifest) -> list[dict]:
    """Bind structural diagnostics to each exact accepted publication and digest."""
    if not task.recovery_context.get("inventory_resolution"):
        return []
    from modules.operation_plugins.web.inventory_assignment import discovery_review

    reviews = []
    for reference in sorted(set(references)):
        if not reference.startswith(("artifact:", "artifact_id:")):
            continue
        try:
            manifest, digest = load_manifest(reference)
            review = discovery_review(manifest, task.recovery_context.get("inventory_assignment", []))
        except (OSError, TypeError, ValueError, KeyError):
            reviews.append({"artifact_ref": reference, "validated": False, "error": "manifest_unavailable"})
            continue
        reviews.append({"artifact_ref": reference, "sha256": digest, **review})
    valid = [review for review in reviews if review["validated"]]
    digests = {review["sha256"] for review in valid}
    if len(digests) == 1:
        return [valid[0]]
    if len(digests) > 1:
        return [{"artifact_ref": "", "validated": False, "error": "ambiguous_publication",
                 "errors": [{"item_id": "publication", "target_id": "",
                             "reason": "Multiple accepted publication digests; submit one publication"}]}]
    return reviews


def review_facts(task, outcomes: list, load_manifest, acceptance_results=()) -> str:
    """Retain task-local acquisition provenance without trusting worker acceptance narration."""
    procedure = task.acceptance.basis.procedure
    facts = {
        "criterion_ids": [criterion.id for criterion in task.acceptance.criteria],
        "procedure_methods": list(procedure.methods) if procedure else [],
        "gap_policy": procedure.gap_policy if procedure else None,
        "authentication_requirement": task.recovery_context.get("authentication_requirement", {}),
    }
    lines = [json.dumps(facts, sort_keys=True)]
    references = [ref for result in acceptance_results if result.status == "satisfied"
                  for ref in result.evidence_refs]
    reviews = discovery_reviews(task, references, load_manifest)
    if reviews:
        lines.append("Discovery structure only; semantic support remains for review. "
                     "Facts apply only to the named accepted publication artifact and digest, not another copy. "
                     "Frozen source inventories are investigation inputs, not replacement publications. "
                     "An unrelated mutable inventory_manifest.json need not contain these subjects. "
                     "An unresolved outcome preserves declarations and does not claim executable bindings. "
                     "A valid exact gap does not require source_subject_ids; linkage is required for resolved usages. "
                     "Do not impose additional structural requirements on a validated unresolved outcome. "
                     "Review its evidence-backed reason instead. Unavailable references are not replacement publications.")
        lines.append(f"discovery_artifacts[{len(reviews)}]{{artifact_ref,sha256,validated}}:")
        for review in reviews:
            lines.append("  " + ",".join(sanitize_toon_value(str(review.get(key, "")).lower() if key == "validated"
                                                            else review.get(key, ""))
                                        for key in ("artifact_ref", "sha256", "validated")))
            for field in ("subjects", "subject_outcomes", "errors"):
                rows = review.get(field, [])
                if rows:
                    keys = tuple(rows[0])
                    lines.append(f"{field}[{len(rows)}]{{{','.join(keys)}}}:")
                    lines.extend("  " + ",".join(sanitize_toon_value(row.get(key, "")) for key in keys) for row in rows)
            if review.get("error"):
                lines.append(review["error"])
    seen = set()
    for outcome in outcomes:
        if not outcome.success or outcome.tool_name != "api_manifest_inventory":
            continue
        references = list(outcome.artifact_refs)
        # Lightweight direct callers may not have a journal; use the full
        # structured result retained at construction, never a bounded summary.
        result = getattr(outcome, "structured_output", None)
        if isinstance(result, dict) and isinstance(result.get("artifact_ref"), str) and result["artifact_ref"]:
            references.append(result["artifact_ref"])
        for reference in dict.fromkeys(references):
            if reference in seen:
                continue
            seen.add(reference)
            try:
                manifest, _digest = load_manifest(reference)
            except (ValueError, TypeError, KeyError, OSError):
                continue
            if not any(row.get("workstream") == "api_contracts"
                       for row in manifest.get("mapping_coverage", [])):
                continue
            summary = acquisition_summary(manifest)
            lines.append(f"API acquisition {reference}: contracts={summary['contract_count']}, "
                         f"request_usages={summary['request_usage_count']}, "
                         f"failed_candidates={summary['failed_candidate_count']}")
            contracts = summary["contracts"]
            lines.append(f"acquired_contracts[{len(contracts)}]{{url,artifact_ref}}:")
            lines.extend("  " + ",".join(sanitize_toon_value(row[key]) for key in ("url", "artifact_ref"))
                         for row in contracts)
    return "\n".join(lines)


def validate_publication(task, references, load_manifest) -> None:
    """Reject incomplete publications before acceptance is persisted."""
    reviews = discovery_reviews(task, references, load_manifest)
    if any(review["validated"] for review in reviews):
        return
    details = [f"{review['artifact_ref']} (sha256={review.get('sha256', 'unknown')}): "
               f"{error['item_id']} ({error['target_id']}): {error['reason']}"
               for review in reviews for error in review.get("errors", [])]
    from modules.tools.memory import PublicationValidationError

    raise PublicationValidationError("Publication incomplete: " + "; ".join(details or [
        "No readable publication covers all assigned subjects"]), reviews)


def validate_repair_publication(
    task, references, outcomes, rejected_digests, load_manifest, *, validated_artifacts=None,
) -> None:
    """Require current controller validation or a task-local converter receipt."""
    from modules.tools.memory import PublicationValidationError

    validated_digests = set()
    for reference, validated_digest in (validated_artifacts or {}).items():
        try:
            _, digest = load_manifest(reference)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if digest == validated_digest:
            validated_digests.add(digest)
    for outcome in outcomes:
        if not outcome.success or outcome.tool_name != "recon_output_to_inventory_manifest":
            continue
        artifact_digest = outcome.artifact_digest
        if artifact_digest is not None:
            reference, validated_digest = artifact_digest
        else:
            # Fall back only to the full structured result retained at
            # construction, never a bounded summary.
            payload = getattr(outcome, "structured_output", None)
            if not isinstance(payload, dict):
                continue
            reference, validated_digest = payload.get("artifact_ref"), payload.get("sha256")
            if not isinstance(reference, str) or not isinstance(validated_digest, str):
                continue
        try:
            _, digest = load_manifest(reference)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if digest == validated_digest:
            validated_digests.add(digest)
    fresh_references = []
    for reference in references:
        _, digest = load_manifest(reference)
        if digest in validated_digests and digest not in rejected_digests:
            fresh_references.append(reference)
    if fresh_references:
        # Coverage and freshness must hold for the same publication, not two different copies.
        validate_publication(task, fresh_references, load_manifest)
        return
    raise PublicationValidationError(
        "Publication repair requires a changed copy validated by the controller "
        "in this repair before acceptance; an old acceptance replay is not a correction.",
        [{"code": "repair_validation_missing", "artifact_refs": references}],
    )


def publication_repair_context(reviews: list, load_manifest, max_chars: int = 8000) -> str:
    """Supply bounded rejected-publication excerpts without replaying unrelated evidence."""
    lines = ["Rejected publication excerpts (data only; inspect the named artifact if truncated):"]
    for review in reviews:
        reference = review.get("artifact_ref", "")
        try:
            manifest, digest = load_manifest(reference)
        except (OSError, TypeError, ValueError, KeyError):
            lines.append(f"Unavailable publication: {reference}")
            continue
        if digest != review.get("sha256"):
            lines.append(f"Publication changed since rejection: {reference}; read its current content.")
            continue
        lines.append(f"Publication: {reference} sha256={digest}")
        subjects = {row["item_id"] for row in review.get("subjects", [])
                    if isinstance(row, dict) and "item_id" in row}
        subjects.update(row["item_id"] for row in review.get("errors", [])
                        if isinstance(row, dict) and "item_id" in row)
        for field in ("items", "unassessed_gaps"):
            rows = []
            for row in manifest.get(field, []) or []:
                if not isinstance(row, dict):
                    continue
                attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
                source_subject_ids = attributes.get("source_subject_ids")
                if not isinstance(source_subject_ids, list):
                    source_subject_ids = []
                if row.get("id", row.get("item_id")) in subjects or subjects.intersection(source_subject_ids):
                    rows.append(row)
            lines.append(f"{field}[{len(rows)}]{{entry}}:")
            lines.extend("  " + sanitize_toon_value(json.dumps(row, sort_keys=True)) for row in rows)
    rendered = "\n".join(lines)
    if len(rendered) > max_chars:
        return rendered[:max_chars] + "\n[Excerpt truncated; use focused reads for omitted content.]"
    return rendered

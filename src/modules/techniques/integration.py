"""Small workflow adapters; technique guidance never supplies execution receipts."""

import hashlib
import json
import logging
from pathlib import Path

from modules.techniques.context import methodology_context
from modules.techniques.triggers import RecommendationContext, phase_contexts, signal_adapters

logger = logging.getLogger(__name__)

# Credential-establishing and flow-recording tools whose tasks are handled by
# controller-owned credential flows rather than technique guidance.
_TECHNIQUE_EXCLUDED_CREDENTIAL_TOOL_NAMES = frozenset({
    "establish_credential_authenticated_context",
    "capture_browser_authenticated_context",
    "record_authentication_flow",
})


def techniques_excluded_for_task(task) -> bool:
    """Whether structured task metadata excludes technique guidance.

    Uses controller-owned metadata only, never task title or objective prose:
    true for credential-provisioning tasks, or when credential tool selection
    grants an establish, capture, or record tool. Tasks without
    ``recovery_context`` are treated as ordinary tasks.
    """

    context = getattr(task, "recovery_context", None) or {}
    if isinstance(context, dict):
        conditional = context.get("conditional_phase", {})
        if isinstance(conditional, dict) and conditional.get("kind") == "credential_provisioning":
            return True
    from modules.tools.optional_tool_selection import credential_optional_tool_names

    return bool(set(credential_optional_tool_names(task)) & _TECHNIQUE_EXCLUDED_CREDENTIAL_TOOL_NAMES)


def bind_task_techniques(runtime, plan, task, tools):
    if techniques_excluded_for_task(task):
        return tools
    service = getattr(runtime, "technique_service", None)
    if service is None:
        return tools
    from modules.handlers.utils import get_tool_name
    from modules.prompts.factory import get_module_loader
    from modules.tools.memory import _operation_output_root

    phase = next(phase for phase in plan.phases if phase.id == task.phase)
    from modules.operation_plugins.planning_contracts import load_phase_metadata_contracts

    contexts = phase_contexts(phase, task)
    contract = load_phase_metadata_contracts(runtime.config.module).get(phase.id)
    if not contexts and contract is not None:
        contexts = list(contract.technique_contexts)
    key = hashlib.sha256(
        f"{runtime.operation_id}:{task.task_uid}:{task.acceptance.basis.snapshot_hash}".encode()
    ).hexdigest()
    context = RecommendationContext(
        service,
        contexts,
        signal_adapters(get_module_loader(), runtime.config.module),
        Path(_operation_output_root()) / "techniques" / "recommendations" / f"{key}.json",
    )
    context.defer_matching = True
    context.event_context = {"operation_id": runtime.operation_id, "task_uid": task.task_uid}
    context.lookup.purpose = task.objective
    context.lookup.capabilities = [get_tool_name(item) for item in tools]
    context.lookup.constraints = list(getattr(plan, "constraints", []))
    for item in tools:
        origin = getattr(item, "_cyber_technique_observation_origin",
                         context.tool_origins.get(get_tool_name(item), "unknown"))
        if origin not in {"source", "analysis", "guidance", "unknown"}:
            raise ValueError("Unknown technique observation origin")
        context.tool_origins[get_tool_name(item)] = origin
    context.lookup.subjects = [{"id": item.target_id, "target_id": item.target_id,
                                "kind": item.type, "value": item.value}
                               for item in getattr(plan, "targets", [])
                               if not getattr(task, "target_ids", []) or item.target_id in task.target_ids]
    context.seed(task)
    selected = service.tool(runtime.operation_id, task.task_uid, methodology_context(context.lookup))
    selected._cyber_technique_context = context
    return [item for item in tools if get_tool_name(item) != "get_technique"] + [selected]


def current_publication_context(task, operation_id):
    """Resolve the controller-bound deliverable without falling back to historical output."""
    from modules.tools.hypotheses import hypothesis_binding, load_hypothesis_set

    if not hasattr(task, "recovery_context"):
        return {"status": "not_bound"}
    try:
        binding = hypothesis_binding(task)
        if not binding:
            return {"status": "not_bound"}
        publication = load_hypothesis_set(binding["artifact_ref"], task, operation_id, require_complete=False)
        return {
            "status": "available", "artifact_ref": binding["artifact_ref"],
            "sha256": binding["sha256"], "value": publication.model_dump(mode="json"),
            "publication_ordinal": len(task.recovery_context["hypothesis_publications"]),
            "history_policy": "Earlier publications are superseded history, not the current result.",
        }
    except (OSError, ValueError) as error:
        return {"status": "unavailable", "reason": type(error).__name__}


def evaluate_task_techniques(runtime, task, reason, outcomes, *, plan=None) -> None:
    if techniques_excluded_for_task(task):
        return
    service = getattr(runtime, "technique_service", None)
    if service is None:
        return
    try:
        from modules.tools.artifact import (
            create_bounded_artifact_reader,
            create_bounded_artifact_searcher,
            resolve_operation_artifact_path,
        )

        references = set(task.evidence)
        for outcome in outcomes or []:
            references.update(outcome.artifact_refs)
        available, unavailable = [], []
        for reference in sorted(references):
            if not reference.startswith(("artifact:", "artifact_id:")):
                continue
            try:
                resolve_operation_artifact_path(reference)
                available.append(reference)
            except (OSError, ValueError):
                unavailable.append(reference)
        def tools_factory():
            return (
                [
                    create_bounded_artifact_reader(
                        max_reads=4,
                        context_window_tokens=runtime.prompt_token_limit,
                        allowed_artifact_refs=available,
                        max_reads_per_artifact=2,
                        max_lines_per_read=200,
                        max_output_chars=8000,
                    ),
                    create_bounded_artifact_searcher(
                        max_searches=4, allowed_artifact_refs=available,
                        max_searches_per_artifact=2, max_output_chars=8000,
                    )
                ]
                if available
                else []
            )
        acceptance = getattr(task, "acceptance", None)
        dump_contract = getattr(acceptance, "to_dict", None)
        task_contract = dump_contract() if callable(dump_contract) else None
        context = json.dumps(
            {
                "current_publication": current_publication_context(task, runtime.operation_id),
                "available_evidence_refs": available,
                "unavailable_evidence_refs": unavailable,
                "objective": task.objective,
                "task_contract": {
                    "provenance": "frozen_task_acceptance" if task_contract is not None else "unavailable",
                    "value": task_contract,
                },
                "reason_provenance": "controller_task_evaluation",
                "status": task.status,
                "reason": reason,
                "outcomes": [
                    {"tool": outcome.tool_name, "success": outcome.success, "output": outcome.output_summary,
                     "sequence": getattr(outcome, "sequence", index),
                     "sequence_provenance": "recorded" if hasattr(outcome, "sequence") else "list_order",
                     "recovery_role": getattr(outcome, "recovery_role", "unknown")}
                    for index, outcome in enumerate(outcomes or [], 1)
                ],
            }, indent=2,
        )
        from modules.techniques.feedback_activity import select_feedback_activity

        phase = next((p for p in plan.phases if p.id == task.phase), None) if plan is not None else None
        service.evaluate(runtime.operation_id, task.task_uid, context,
                         task_context=select_feedback_activity(task, phase), tools_factory=tools_factory)
    except Exception:
        # Preserve pending receipts for continuation; never fabricate neutral feedback on a model failure.
        service.events.emit(
            "technique_warning",
            operation_id=runtime.operation_id,
            task_uid=task.task_uid,
            stage="evaluation_or_export",
            diagnostic="Feedback or debug export remains pending",
            retry_pending=True,
        )
        logger.warning("Technique feedback or debug export remains pending for task %s", task.task_uid)


def reconcile_task_techniques(runtime, tasks, *, plan=None) -> None:
    """Retry unevaluated receipts on continuation without counting duplicate uses."""
    if getattr(runtime, "technique_service", None) is None:
        return
    for task in tasks:
        if task.status in {"done", "partial_failure", "blocked", "superseded"}:
            evaluate_task_techniques(runtime, task, task.status_reason or "Task closed", [], plan=plan)


def recommendation_prompt(prompt: str, tools: list) -> str:
    """Replay recommendations only when the actual continuation permits technique lookup."""
    if "## Technique lookup recommendations\n" in prompt:
        return prompt
    for selected in tools:
        context = getattr(selected, "_cyber_technique_context", None)
        if context is not None:
            return prompt + context.render()
    return prompt

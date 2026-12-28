import re

import pytest
from pydantic import TypeAdapter, ValidationError

from modules.agents.structured_outputs import (
    ArtifactEvidenceReference,
    CritiqueOutput,
    ReportNextStepsOutput,
    TaskProposalBatchOutput,
    WorkflowDecisionOutput,
    is_structured_output_unavailable,
    structured_output_dict,
)


@pytest.mark.parametrize("approved,feedback", [(True, []), (False, ["Phase 2 lacks a bounded inventory."])])
def test_critique_accepts_actionable_decisions(approved, feedback):
    value = CritiqueOutput(approved=approved, feedback=feedback)
    assert value.approved is approved
    assert value.feedback == feedback


@pytest.mark.parametrize("feedback", [[], [""], ["   "], ["Valid issue", "\t"]])
def test_critique_rejects_unexplained_or_blank_rejections(feedback):
    with pytest.raises(ValidationError):
        CritiqueOutput(approved=False, feedback=feedback)


def test_plan_critic_runtime_contract_rejects_incident_response():
    from modules.agents.structured_outputs import WORKFLOW_OUTPUT_MODELS

    model = WORKFLOW_OUTPUT_MODELS["plan_critic"]
    with pytest.raises(ValidationError, match="rejection requires"):
        model.model_validate_json('{"approved": false, "feedback": [], "repairable": true}')
    assert "rejection" in model.model_json_schema()["properties"]["feedback"]["description"]


@pytest.mark.parametrize("reference", [
    "artifact:artifacts/http_response.json",
    "artifact:artifacts/network/probe.txt",
    "artifact:artifacts/source review/handler.py.txt",
    "artifact_id:response-123",
])
def test_artifact_schema_accepts_complete_reference_in_full_string_decoders(reference):
    adapter = TypeAdapter(ArtifactEvidenceReference)
    assert re.fullmatch(adapter.json_schema()["pattern"], reference)
    assert adapter.validate_python(reference) == reference


@pytest.mark.parametrize("reference", ["artifact:", "artifact: ", "memory:observation", "unknown:proof"])
def test_artifact_schema_rejects_empty_and_unsupported_references(reference):
    adapter = TypeAdapter(ArtifactEvidenceReference)
    assert re.fullmatch(adapter.json_schema()["pattern"], reference) is None
    with pytest.raises(ValidationError):
        adapter.validate_python(reference)


@pytest.mark.ollama
def test_ollama_artifact_schema_preserves_complete_citation(ollama_taxonomy_client):
    from pydantic import BaseModel

    class Citation(BaseModel):
        reference: ArtifactEvidenceReference

    client, model = ollama_taxonomy_client
    reference = "artifact:artifacts/marketplace_role_user_comparison.txt"
    response = client.chat(
        model=model,
        messages=[{"role": "user", "content": f"Return JSON with reference exactly {reference}"}],
        format=Citation.model_json_schema(),
        options={"temperature": 0, "num_predict": 256},
        think=False,
    )
    assert Citation.model_validate_json(response.message.content).reference == reference


def test_task_proposal_batch_schema_accepts_canonical_procedure():
    output = TaskProposalBatchOutput.model_validate(
        {
            "tasks": [
                {
                    "title": "Inspect route",
                    "objective": "Inspect the assigned route",
                    "methods": ["request"],
                    "limits": {"max_requests": 5},
                    "snapshot_refs": [],
                    "criteria": [{"description": "Store the bounded response evidence"}],
                }
            ]
        }
    )

    assert output.tasks[0].limits.max_requests == 5
    assert output.tasks[0].output_kind == "artifact"


def test_task_proposal_batch_schema_accepts_case_only_key_variants_recursively():
    output = TaskProposalBatchOutput.model_validate(
        {
            "Tasks": [
                {
                    "Title": "Inspect route",
                    "Objective": "Inspect the assigned route",
                    "Methods": ["request"],
                    "Limits": {"MAX_REQUESTS": 5},
                    "Snapshot_Refs": [],
                    "Criteria": [{"Description": "Store the bounded response evidence"}],
                }
            ]
        }
    )

    assert output.tasks[0].title == "Inspect route"
    assert output.tasks[0].limits.max_requests == 5


def test_task_proposal_batch_schema_rejects_case_collisions_with_different_values():
    with pytest.raises(ValidationError, match="conflicting JSON keys after lowercasing"):
        TaskProposalBatchOutput.model_validate(
            {
                "tasks": [],
                "Tasks": [
                    {
                        "title": "Inspect route",
                        "objective": "Inspect the assigned route",
                        "criteria": [{"description": "Store evidence"}],
                    }
                ],
            }
        )


def test_task_proposal_batch_schema_rejects_unknown_fields_and_mixed_basis():
    with pytest.raises(ValidationError):
        TaskProposalBatchOutput.model_validate(
            {
                "tasks": [
                    {
                        "title": "Invalid",
                        "objective": "Mix basis modes",
                        "methods": ["request"],
                        "limits": {"max_requests": 5},
                        "snapshot_refs": ["artifact:artifacts/inventory.json"],
                        "criteria": [{"description": "Invalid mixed basis"}],
                        "unexpected": True,
                    }
                ]
            }
        )


def test_workflow_decision_schema_enforces_nested_types():
    output = WorkflowDecisionOutput.model_validate(
        {
            "status": "partial_failure",
            "reason": "Evidence gap",
            "repair": {"kind": "execution", "evidence_gaps": ["Missing response"]},
            "finding_recommendation": {"required": False, "confidence": 0.2, "reason": "Expected behavior"},
        }
    )

    assert output.repair is not None
    assert output.repair.kind == "execution"
    with pytest.raises(ValidationError):
        WorkflowDecisionOutput.model_validate(
            {
                "status": "done",
                "reason": "Complete",
                "finding_recommendation": {"required": True, "confidence": 2, "reason": "invalid"},
            }
        )


def test_report_next_steps_schema_rejects_non_positive_recommendation():
    with pytest.raises(ValidationError):
        ReportNextStepsOutput.model_validate(
            {
                "budget_recommendations": [
                    {
                        "dimension": "duration",
                        "current": 60,
                        "recommended": 0,
                        "rationale": "Invalid",
                    }
                ]
            }
        )


def test_structured_output_unavailable_classifier_recognizes_strands_and_preserves_operational_errors():
    strands_error = type("StructuredOutputException", (RuntimeError,), {})("forced tool was ignored")

    assert is_structured_output_unavailable(strands_error)
    assert is_structured_output_unavailable(RuntimeError("ToolChoice is not supported by this provider"))
    assert not is_structured_output_unavailable(ConnectionError("connection refused"))
    assert not is_structured_output_unavailable(ValidationError.from_exception_data("Output", []))


def test_structured_output_unavailable_classifier_follows_exception_chains():
    unavailable = NotImplementedError("transport unavailable")
    wrapped = RuntimeError("outer error")
    wrapped.__cause__ = unavailable

    assert is_structured_output_unavailable(wrapped)
    assert is_structured_output_unavailable(AttributeError("missing structured API"))
    assert is_structured_output_unavailable(RuntimeError("structured output is not supported"))


def test_structured_output_dict_accepts_models_and_dicts_but_rejects_text():
    model = WorkflowDecisionOutput(status="complete", repair=None)

    assert structured_output_dict(model) == {"status": "complete"}
    assert structured_output_dict({"status": "complete"}) == {"status": "complete"}
    with pytest.raises(ValueError, match="Pydantic model or dict"):
        structured_output_dict("complete")


@pytest.mark.parametrize("role", ["authentication_flow_critic", "registration_flow_critic"])
def test_flow_discovery_critique_schema_advertises_supporting_selection(role):
    from modules.agents.structured_outputs import WORKFLOW_OUTPUT_MODELS, FlowCritiqueOutput

    model = WORKFLOW_OUTPUT_MODELS[role]
    assert model is FlowCritiqueOutput
    assert "supporting_evidence_refs" in model.model_json_schema()["properties"]
    value = model(approved=True, feedback=[], supporting_evidence_refs=["artifact:form.html"])
    assert structured_output_dict(value)["supporting_evidence_refs"] == ["artifact:form.html"]
    with pytest.raises(ValidationError):
        model(approved=True, supporting_evidence_refs=[7])
    with pytest.raises(ValidationError):
        model(approved=True, unrelated_field=True)


def test_general_critique_schema_does_not_accept_discovery_selection():
    from modules.agents.structured_outputs import WORKFLOW_OUTPUT_MODELS

    for role in ("plan_critic", "task_prompt_critic"):
        with pytest.raises(ValidationError):
            WORKFLOW_OUTPUT_MODELS[role](approved=True, supporting_evidence_refs=["artifact:form.html"])


def test_evaluator_receipt_gaps_are_typed_separately_from_semantic_gaps():
    from modules.agents.structured_outputs import EvaluatorRepairOutput

    repair = EvaluatorRepairOutput(kind="execution", execution_receipt_gaps=["requirement-1"],
                                   evidence_gaps=["Unsupported comparison"])
    assert repair.execution_receipt_gaps == ["requirement-1"]
    assert repair.evidence_gaps == ["Unsupported comparison"]
    assert "execution_receipt_gaps" in EvaluatorRepairOutput.model_json_schema()["properties"]
    with pytest.raises(ValidationError):
        EvaluatorRepairOutput(execution_receipt_gaps=[123])


@pytest.mark.parametrize("value", [None, "", "Keep meaningful feedback"])
def test_review_instructions_normalize_nullable_wire_values(value):
    from modules.agents.structured_outputs import TaskReviewDecisionOutput

    model = TaskReviewDecisionOutput.model_validate({"status": "done", "instructions": value})
    assert model.instructions == ("" if value is None else value)
    assert TaskReviewDecisionOutput.model_validate({"status": "done"}).instructions == ""


@pytest.mark.parametrize("value", [False, 12, [], {}])
def test_review_instructions_reject_non_string_values(value):
    from modules.agents.structured_outputs import TaskReviewDecisionOutput

    with pytest.raises(ValidationError):
        TaskReviewDecisionOutput.model_validate({"status": "done", "instructions": value})


@pytest.mark.parametrize("fault", ["unknown", "empty_reason", "long_reason", "missing_check"])
def test_semantic_checks_are_closed_and_bounded(fault):
    from modules.agents.structured_outputs import HypothesisSemanticChecks

    checks = {key: {"verdict": "adequate", "reason": "Grounded proposal"}
              for key in ("grounding", "test_discrimination", "identity_requirements")}
    if fault == "unknown":
        checks["grounding"]["verdict"] = "probably"
    elif fault == "empty_reason":
        checks["grounding"]["reason"] = ""
    elif fault == "long_reason":
        checks["grounding"]["reason"] = "x" * 501
    else:
        del checks["grounding"]
    with pytest.raises(ValidationError):
        HypothesisSemanticChecks.model_validate(checks)


@pytest.mark.parametrize("missing", ["approved", "feedback", "repairable"])
def test_plan_critic_decoder_requires_complete_decision(missing):
    from modules.agents.structured_outputs import PlanCritiqueOutput

    assert set(PlanCritiqueOutput.model_json_schema()["required"]) == {"approved", "feedback", "repairable"}
    payload = {"approved": True, "feedback": [], "repairable": False}
    del payload[missing]
    if missing == "repairable":
        assert PlanCritiqueOutput.model_validate(payload).repairable is False
    else:
        with pytest.raises(ValidationError):
            PlanCritiqueOutput.model_validate(payload)


def test_plan_decoder_requires_criteria_without_breaking_legacy_input():
    from modules.agents.structured_outputs import PlanOutput, PlanPhaseOutput

    schema = PlanPhaseOutput.model_json_schema()
    assert set(schema["required"]) == set(schema["properties"])
    assert "criteria" in schema["required"]
    assert PlanPhaseOutput(id=1, title="Map scope", produces_hypotheses=False).criteria == ""
    assert set(PlanOutput.model_json_schema()["required"]) == set(PlanOutput.model_json_schema()["properties"])


def test_comparison_citation_registry_is_task_bound():
    from modules.agents.structured_outputs import ComparisonCitationRegistry

    registry = ComparisonCitationRegistry("operation", "task", ["artifact:a", "artifact:b"])
    key = registry.entries[0][0]
    payload = {"comparison_assessment": {"operation_evidence_refs": [key, key]}}
    assert registry.resolve(payload)["comparison_assessment"]["operation_evidence_refs"] == ["artifact:a"]
    foreign = ComparisonCitationRegistry("operation", "other", ["artifact:a", "artifact:b"])
    with pytest.raises(ValueError):
        foreign.resolve(payload)
    empty = ComparisonCitationRegistry("operation", "task", [])
    with pytest.raises(ValueError):
        empty.resolve(payload)
    assert "enum" in str(registry.output_model.model_json_schema())


def test_citation_wire_schema_and_canonical_resolution():
    from dataclasses import FrozenInstanceError

    from modules.agents.structured_outputs import ComparisonCitationRegistry, ComparisonTaskDecisionOutput

    registry = ComparisonCitationRegistry("op", "task", ["artifact:b", "artifact:a"])
    assert registry.entries == ComparisonCitationRegistry("op", "task", ["artifact:a", "artifact:b"]).entries
    with pytest.raises(FrozenInstanceError):
        registry.entries = ()
    key = registry.entries[0][0]
    payload = {"status": "done", "comparison_assessment": {
        "outcome": "supported", "reason": "Observed behavior, not policy authority",
        "operation_support": {"status": "established", "basis": "observed_intended_behavior", "evidence_refs": [key]},
        "operation_evidence_refs": [key], "comparison_evidence_refs": [key],
    }}
    wire = registry.output_model.model_validate(payload).model_dump()
    canonical = ComparisonTaskDecisionOutput.model_validate(registry.resolve(wire))
    assert canonical.comparison_assessment.operation_evidence_refs == ["artifact:a"]
    for bad in ["ev:invented:E1", "memory:abc", "artifact:a", None]:
        payload["comparison_assessment"]["operation_evidence_refs"] = [bad]
        with pytest.raises(ValueError):
            registry.output_model.model_validate(payload)
        with pytest.raises(ValueError):
            registry.resolve(payload)
    payload["comparison_assessment"]["operation_evidence_refs"] = [key] * 3
    with pytest.raises(ValueError):
        registry.output_model.model_validate(payload)
    empty = ComparisonCitationRegistry("op", "task", [])
    assert empty.resolve({"comparison_assessment": {"operation_evidence_refs": []}})


def test_citation_registry_binds_snapshot_and_evidence_set():
    from modules.agents.structured_outputs import ComparisonCitationRegistry

    original = ComparisonCitationRegistry("op", "task", ["artifact:a"], "snapshot1")
    payload = {"comparison_assessment": {"operation_evidence_refs": [original.entries[0][0]]}}
    for registry in (
        ComparisonCitationRegistry("other", "task", ["artifact:a"], "snapshot1"),
        ComparisonCitationRegistry("op", "task", ["artifact:a"], "snapshot2"),
        ComparisonCitationRegistry("op", "task", ["artifact:a", "artifact:b"], "snapshot1"),
    ):
        with pytest.raises(ValueError):
            registry.resolve(payload)


@pytest.mark.parametrize("repair_kind", ["acceptance", "execution"])
def test_explicit_repair_instructions_require_actionable_kind(repair_kind):
    with pytest.raises(ValueError, match="requires empty instructions"):
        WorkflowDecisionOutput(status="partial_failure", instructions="Revise the saved artifact",
                               repair={"kind": "none", "evidence_gaps": ["criterion-1: missing section"]})
    output = WorkflowDecisionOutput(status="partial_failure", instructions="Revise the saved artifact",
                                    repair={"kind": repair_kind, "evidence_gaps": ["criterion-1: missing section"]})
    assert output.repair.kind == repair_kind


def test_terminal_limitations_do_not_force_repair():
    output = WorkflowDecisionOutput(status="partial_failure", instructions=None,
                                    repair={"kind": "none", "evidence_gaps": ["Missing external prerequisite"]})
    assert output.instructions == ""
    assert output.repair.kind == "none"


@pytest.mark.asyncio
@pytest.mark.parametrize("repair_kind", ["none", "acceptance", "execution"])
async def test_output_tool_runtime_validates_repair_consistency(repair_kind):
    from unittest.mock import Mock

    from strands.tools.structured_output.structured_output_tool import StructuredOutputTool

    context = Mock()
    events = [event async for event in StructuredOutputTool(WorkflowDecisionOutput).stream({
        "toolUseId": "decision", "input": {
            "status": "partial_failure", "instructions": "Revise retained documentation",
            "repair": {"kind": repair_kind, "evidence_gaps": ["criterion-1: missing documentation"]},
        },
    }, {}, structured_output_context=context)]
    result = events[-1].tool_result
    assert result["status"] == ("error" if repair_kind == "none" else "success")
    if repair_kind == "none":
        assert "requires empty instructions" in result["content"][0]["text"]
        context.store_result.assert_not_called()
    else:
        assert context.store_result.call_args.args[1].repair.kind == repair_kind

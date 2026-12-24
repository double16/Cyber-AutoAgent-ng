"""Typed contracts for model-authored structured output."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    WithJsonSchema,
    create_model,
    model_validator,
)

from modules.tools.artifact_references import require_artifact_reference
from modules.tools.memory import TaskProposal
from modules.utils.json_repair import normalize_json_key_case


class StructuredOutputUnavailableError(RuntimeError):
    """The active provider/model cannot complete the requested structured-output protocol."""


def is_structured_output_unavailable(error: BaseException) -> bool:
    """Return whether an error warrants the validated JSON compatibility path.

    This intentionally excludes malformed model data and operational failures.  Those retain their
    existing retry or propagation behavior; only an unavailable structured-output transport falls
    back to prompted JSON.
    """

    pending: list[BaseException | None] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, (StructuredOutputUnavailableError, NotImplementedError, AttributeError)):
            return True
        if current.__class__.__name__ == "StructuredOutputException":
            return True
        message = str(current).lower()
        if "toolchoice" in message and "not supported" in message:
            return True
        if "structured output" in message and "not supported" in message:
            return True
        pending.extend((current.__cause__, current.__context__))
    return False


class StrictStructuredOutput(BaseModel):
    """Closed schema used at model output boundaries."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _normalize_model_authored_key_case(cls, value: Any) -> Any:
        """Accept case-only key variants while retaining the canonical closed schema."""

        return normalize_json_key_case(value).value


class PlanPhaseOutput(StrictStructuredOutput):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra=lambda schema: schema.update(required=list(schema["properties"])),
    )

    id: int
    title: str
    produces_hypotheses: bool
    status: str = "pending"
    criteria: str = ""
    requires_finding_candidates: bool = False
    task_creation_mode: Literal[
        "standard",
        "snapshot_dependent",
        "hypothesis_dependent",
        "finding_dependent",
        "finding_validation",
    ] = "standard"
    controller_owned_phase_kind: str = ""
    provided_workstreams: list[str] = Field(default_factory=list)
    technique_contexts: list[str] = Field(default_factory=list)


class PlanOutput(StrictStructuredOutput):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra=lambda schema: schema.update(required=list(schema["properties"])),
    )

    objective: str
    constraints: list[str] = Field(default_factory=list)
    current_phase: int = 1
    phases: list[PlanPhaseOutput] = Field(min_length=1)


class CritiqueOutput(StrictStructuredOutput):
    approved: StrictBool = Field(description="Approve when no material issue remains; rejection requires feedback.")
    feedback: list[str] = Field(
        default_factory=list,
        description="For rejection, provide at least one non-empty, actionable material issue. Empty on approval.",
    )
    repairable: bool | None = None

    @model_validator(mode="after")
    def validate_rejection_feedback(self) -> CritiqueOutput:
        if any(not item.strip() for item in self.feedback):
            raise ValueError("Critic feedback must contain non-empty strings")
        if not self.approved and not self.feedback:
            raise ValueError("Critic rejection requires at least one actionable feedback item")
        return self


class PlanCritiqueOutput(CritiqueOutput):
    """Plan review requires an explicit decision and correction payload."""

    feedback: list[str] = Field(description="Actionable rejection reasons; empty only on approval.")
    repairable: StrictBool = False

    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"required": ["approved", "feedback", "repairable"]},
    )


class TaskPromptIssueOutput(StrictStructuredOutput):
    category: Literal["scope", "objective", "evidence", "execution_policy", "tool_availability"]
    message: str = Field(min_length=1, max_length=500)
    tool_names: list[str] = Field(default_factory=list)


class TaskPromptCritiqueOutput(StrictStructuredOutput):
    issues: list[TaskPromptIssueOutput] = Field(max_length=5)
    repairable: bool = True


class TaskPromptChecklistIssueOutput(TaskPromptIssueOutput):
    requirement_ref: str = Field(min_length=1)
    draft_excerpt: str = Field(max_length=300)


class TaskPromptCheckOutput(StrictStructuredOutput):
    status: Literal["pass", "fail"]
    issue: TaskPromptChecklistIssueOutput | None

    @model_validator(mode="after")
    def validate_status(self) -> TaskPromptCheckOutput:
        if (self.status == "fail") != (self.issue is not None):
            raise ValueError("Failed checks require an issue; passing checks require issue=null")
        return self


class TaskPromptChecklistOutput(StrictStructuredOutput):
    task_coverage: TaskPromptCheckOutput
    scope: TaskPromptCheckOutput
    execution_policy: TaskPromptCheckOutput
    evidence: TaskPromptCheckOutput
    capability_fit: TaskPromptCheckOutput
    repairable: bool = True


class FlowCritiqueOutput(CritiqueOutput):
    supporting_evidence_refs: list[str] = Field(default_factory=list)


class TaskPromptOutput(StrictStructuredOutput):
    prompt: str
    memory_ids: list[str] | None = None
    tools: list[str] = Field(default_factory=list)
    shell_commands: list[str] = Field(default_factory=list)


class TaskPhaseDecisionOutput(StrictStructuredOutput):
    task_uid: str
    preserve_requested_phase: bool
    reason: str


class TaskPhaseClassificationOutput(StrictStructuredOutput):
    decisions: list[TaskPhaseDecisionOutput]


class EvaluatorRepairOutput(StrictStructuredOutput):
    kind: Literal["none", "acceptance", "execution"] = "none"
    evidence_gaps: list[str] = Field(default_factory=list)
    execution_receipt_gaps: list[str] = Field(default_factory=list)


class FindingRecommendationOutput(StrictStructuredOutput):
    required: StrictBool
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: str = ""


ArtifactEvidenceReference = Annotated[str, BeforeValidator(require_artifact_reference), Field(
    pattern=r"^artifact(?:_id)?:\s*\S.*$",
    description="Current-task artifact: or artifact_id: reference only; memory: and other kinds are unsupported.",
), WithJsonSchema({
    # Constrained decoders consume the whole regex; a prefix-only pattern truncates paths.
    "type": "string", "pattern": r"^artifact(?:_id)?:\s*\S.*$",
    "description": "Current-task artifact: or artifact_id: reference only.",
})]


class OperationSupportOutput(StrictStructuredOutput):
    status: Literal["established", "unestablished"]
    basis: Literal["observed_intended_behavior", "established_access_policy", "availability_only", "unestablished"]
    evidence_refs: list[ArtifactEvidenceReference] = Field(default_factory=list)
    policy_evidence_refs: list[ArtifactEvidenceReference] = Field(default_factory=list)


class ComparisonAssessmentOutput(StrictStructuredOutput):
    """Semantic support for an intended operation and its identity comparison."""

    outcome: Literal["supported", "inconclusive"]
    operation_support: OperationSupportOutput
    operation_evidence_refs: list[ArtifactEvidenceReference] = Field(default_factory=list)
    comparison_evidence_refs: list[ArtifactEvidenceReference] = Field(default_factory=list)
    reason: str = Field(min_length=1)


class TaskReviewDecisionOutput(StrictStructuredOutput):
    status: str
    reason: str = ""
    instructions: str | None = ""
    repair: EvaluatorRepairOutput | None = None

    @model_validator(mode="after")
    def normalize_instructions(self) -> TaskReviewDecisionOutput:
        if self.instructions is None:
            self.instructions = ""
        return self


class WorkflowDecisionOutput(TaskReviewDecisionOutput):
    @model_validator(mode="after")
    def validate_repair_instructions(self) -> WorkflowDecisionOutput:
        if self.repair is not None and self.repair.kind == "none" and self.instructions.strip():
            raise ValueError("repair.kind=none requires empty instructions; select acceptance or execution repair")
        return self

    comparison_assessment: ComparisonAssessmentOutput | None = None
    finding_recommendation: FindingRecommendationOutput | None = None


class ComparisonTaskDecisionOutput(WorkflowDecisionOutput):
    comparison_assessment: ComparisonAssessmentOutput


class HypothesisSemanticCheck(StrictStructuredOutput):
    verdict: Literal["adequate", "revise"]
    reason: str = Field(min_length=1, max_length=500)


class HypothesisIdentityCheck(StrictStructuredOutput):
    verdict: Literal["adequate", "revise", "not_applicable"]
    reason: str = Field(min_length=1, max_length=500)


class HypothesisSemanticChecks(StrictStructuredOutput):
    grounding: HypothesisSemanticCheck
    test_discrimination: HypothesisSemanticCheck
    identity_requirements: HypothesisIdentityCheck


class HypothesisRecordReview(StrictStructuredOutput):
    semantic_checks: HypothesisSemanticChecks | None = None
    hypothesis_id: str
    decision: Literal["retain", "revise", "withdraw"]
    reason: str = Field(min_length=1)


class HypothesisBehaviorAssessment(StrictStructuredOutput):
    input_candidate_ids: list[str] = Field(default_factory=list)
    observed_behavior: str = Field(min_length=1)
    inspection_refs: list[ArtifactEvidenceReference] = Field(min_length=1)
    supports_conditional_test: bool
    reasoning: str = Field(min_length=1)


class NoHypothesisBasis(StrictStructuredOutput):
    kind: Literal["inspected_evidence", "metadata_only", "necessary_evidence_unreviewed"]
    inspection_refs: list[ArtifactEvidenceReference] = Field(default_factory=list)
    behavior_assessments: list[HypothesisBehaviorAssessment] | None = Field(
        default=None, description="Only inside an empty subject's no_hypothesis_basis; assess observed behavior.",
    )
    no_relevant_behavior_reason: str | None = Field(default=None, min_length=1)


class HypothesisSubjectReview(StrictStructuredOutput):
    item_id: str
    decision: Literal["retain", "revise", "withdraw"]
    reason: str = Field(min_length=1)
    hypotheses: list[HypothesisRecordReview]
    no_hypothesis_basis: NoHypothesisBasis | None = Field(
        default=None, description="Only for subjects with no hypotheses; nest behavior assessments here.",
    )


class HypothesisPrerequisiteGap(StrictStructuredOutput):
    criterion_id: str
    missing_input: str = Field(min_length=1)
    item_ids: list[str] = Field(min_length=1)
    source_refs: list[ArtifactEvidenceReference] = Field(min_length=1)


class HypothesisTaskDecisionOutput(TaskReviewDecisionOutput):
    publication_sha256: str
    subject_reviews: list[HypothesisSubjectReview]
    prerequisite_gaps: list[HypothesisPrerequisiteGap] = Field(default_factory=list)
    unresolved_criterion_ids: list[str] = Field(default_factory=list)


class HypothesisCheckpointDecisionOutput(TaskReviewDecisionOutput):
    prerequisite_gaps: list[HypothesisPrerequisiteGap]


class TaxonomyMappingOutput(StrictStructuredOutput):
    id: str
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    evidence: list[str]


class TaxonomyAnnotationOutput(StrictStructuredOutput):
    cwe: list[TaxonomyMappingOutput] = Field(default_factory=list)
    mitre_attack: list[TaxonomyMappingOutput] = Field(default_factory=list)


class AttackEnrichmentOutput(StrictStructuredOutput):
    mitre_attack: list[TaxonomyMappingOutput] = Field(default_factory=list)


class TaskProposalBatchOutput(StrictStructuredOutput):
    tasks: list[TaskProposal] = Field(min_length=1)


class ReportCritiqueOutput(StrictStructuredOutput):
    approved: bool
    feedback: list[str] = Field(default_factory=list, max_length=5)


class BudgetRecommendationOutput(StrictStructuredOutput):
    dimension: str
    current: float
    recommended: float = Field(gt=0)
    rationale: str


class ReportNextStepsOutput(StrictStructuredOutput):
    coverage_gaps: list[str] = Field(default_factory=list)
    recommended_next_steps: list[str] = Field(default_factory=list)
    completion_criteria: list[str] = Field(default_factory=list)
    budget_recommendations: list[BudgetRecommendationOutput]
    agent_improvements: list[str] = Field(default_factory=list)
    tooling_improvements: list[str] = Field(default_factory=list)
    manual_investigations: list[str] = Field(default_factory=list)


class EvaluationPolicyOutput(StrictStructuredOutput):
    caps: dict[str, float] = Field(default_factory=dict)
    disable: list[str] = Field(default_factory=list)


class RubricJudgeOutput(StrictStructuredOutput):
    scores: dict[str, float] = Field(default_factory=dict)
    overall: float | None = None
    rationale: str = ""
    insufficient_evidence: bool = False


class TopicsOutput(StrictStructuredOutput):
    topics: list[str] = Field(min_length=1, max_length=12)


WORKFLOW_OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "task_creator": TaskProposalBatchOutput,
    "plan_creator": PlanOutput,
    "plan_critic": PlanCritiqueOutput,
    "authentication_flow_critic": FlowCritiqueOutput,
    "registration_flow_critic": FlowCritiqueOutput,
    "task_prompt_builder": TaskPromptOutput,
    "task_prompt_critic": TaskPromptChecklistOutput,
    "task_phase_classifier": TaskPhaseClassificationOutput,
    "task_evaluator": WorkflowDecisionOutput,
    "phase_evaluator": WorkflowDecisionOutput,
    "taxonomy_annotator": TaxonomyAnnotationOutput,
    "attack_enricher": AttackEnrichmentOutput,
}


def structured_output_dict(value: Any) -> dict[str, Any]:
    """Normalize a structured result without reparsing model text."""

    if isinstance(value, TaskPromptChecklistOutput):
        # Null issues are required pass decisions, not optional metadata.
        return value.model_dump()
    if isinstance(value, BaseModel):
        return value.model_dump(exclude_none=True, exclude_unset=True)
    if isinstance(value, dict):
        return value
    raise ValueError(f"structured output must be a Pydantic model or dict, received {type(value).__name__}")


@dataclass(frozen=True, init=False)
class ComparisonCitationRegistry:
    """Immutable task-bound model aliases; membership never establishes semantic support."""

    entries: tuple[tuple[str, str], ...]
    output_model: Any

    def __init__(self, operation_id: str, task_uid: str, references: list[str], snapshot_id: str = "") -> None:
        refs = sorted(set(references))
        digest = hashlib.sha256(json.dumps([operation_id, task_uid, snapshot_id, refs]).encode()).hexdigest()[:16]
        object.__setattr__(self, "entries", tuple(
            (f"ev:{digest}:E{index}", ref) for index, ref in enumerate(refs, 1)
        ))
        ids = tuple(key for key, _ in self.entries)
        citation_list = list[Literal[ids]] if ids else list[str]
        def field():
            return Field(default_factory=list, max_length=len(ids))
        support = create_model(
            "BoundOperationSupport", __base__=OperationSupportOutput,
            evidence_refs=(citation_list, field()), policy_evidence_refs=(citation_list, field()),
        )
        assessment = create_model(
            "BoundComparisonAssessment", __base__=ComparisonAssessmentOutput,
            operation_support=(support, ...), operation_evidence_refs=(citation_list, field()),
            comparison_evidence_refs=(citation_list, field()),
        )
        object.__setattr__(self, "output_model", create_model(
            "BoundComparisonDecision", __base__=ComparisonTaskDecisionOutput,
            comparison_assessment=(assessment, ...),
        ))

    def resolve(self, payload: dict) -> dict:
        result = json.loads(json.dumps(payload))
        assessment = result.get("comparison_assessment") or {}
        mapping = dict(self.entries)
        for record, fields in (
            (assessment, ("operation_evidence_refs", "comparison_evidence_refs")),
            (assessment.get("operation_support") or {}, ("evidence_refs", "policy_evidence_refs")),
        ):
            for name in fields:
                values = record.get(name, [])
                if (not isinstance(values, list) or len(values) > len(mapping)
                        or any(not isinstance(value, str) or value not in mapping for value in values)):
                    raise ValueError("Unknown, stale, foreign, or excessive comparison citation IDs "
                                     f"in {name}; eligible IDs: {sorted(mapping)}")
                record[name] = list(dict.fromkeys(mapping[value] for value in values))
        return result

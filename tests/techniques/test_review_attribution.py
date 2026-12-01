"""Request clarification and evidence attribution regressions."""

import pytest

from modules.techniques.alignment import PreservationReview
from modules.techniques.feedback import ContributionFeedback, IndependentFeedbackReview, resolve_feedback


@pytest.mark.parametrize("prohibited", [False, True])
def test_clarification_does_not_block_preservation(prohibited):
    review = PreservationReview(
        reason="Preserved", subject_preserved=True, mechanisms_preserved=True,
        deliverables_preserved=True, additions=["New obligation"] if prohibited else [],
        omissions=[], allowed_clarifications=["Baseline comparison"], references=["original_request"],
    )
    assert review.approved is not prohibited


@pytest.mark.parametrize("attribution", [None, "worker_deviation", "unresolved", "guidance"])
def test_negative_feedback_requires_guidance_attribution(attribution):
    feedback = ContributionFeedback(
        methodological_purpose="Compare boundaries", observed_use="Recorded comparison",
        helpful_contribution=False, contribution="", misleading_or_harmful=True,
        harmful_effect="Incorrect instruction", reason="Evidence", negative_attribution=attribution,
        evidence_mappings=[{"guidance_references": ["guidance:1"],
                            "result_references": ["result:1"], "explanation": "Instruction followed"}],
    )
    references = {"guidance:1": "Instruction", "result:1": "Observed behavior"}
    if attribution == "guidance":
        assert resolve_feedback(feedback, references)
    else:
        with pytest.raises(ValueError, match="attribution"):
            resolve_feedback(feedback, references)


@pytest.mark.parametrize("subject", ["HTTP boundary", "TCP reachability", "Filesystem ownership"])
@pytest.mark.parametrize("harmful", [False, True])
def test_feedback_roles_preserve_contribution_and_attribute_effects(scripted_service, subject, harmful):
    import json

    from modules.techniques.feedback import evaluate_feedback
    from modules.techniques.roles import structured_system_prompt

    service = scripted_service.service
    original = service.runner
    calls = []

    def run(role, prompt, tools):
        result = json.loads(original(role, prompt, tools))
        if role == "technique_evaluator":
            result.update(
                negative_attribution="guidance" if harmful else "worker_deviation",
                misleading_or_harmful=harmful, harmful_effect="Incorrect instruction followed" if harmful else "",
                worker_deviations=[] if harmful else ["Worker ignored correct restriction"],
            )
        if role in {"technique_evaluator", "technique_feedback_reviewer"}:
            assembled = structured_system_prompt(
                ContributionFeedback if role == "technique_evaluator" else IndependentFeedbackReview,
            ) + str(prompt)
            assert "worker_deviations" in assembled and "negative_attribution" in assembled
            assert "do not lower" in assembled
            calls.append(role)
        return json.dumps(result)

    service.runner = run
    result = evaluate_feedback(service, {"revision_id": "frozen", "use_context": json.dumps({
        "delivered_documents": ["Compare controls; preserve explicit scope"],
    })}, subject + ": useful comparison with recorded actor behavior", [])
    assert result.score == (-1 if harmful else 1)
    assert result.helpful_contribution
    assert calls == ["technique_evaluator", "technique_feedback_reviewer"]


@pytest.mark.parametrize("recover_prose", [False, True])
def test_missing_attribution_exhausts_repair_without_committing(scripted_service, recover_prose):
    import json

    state = scripted_service
    state.selection = state.publish()
    state.service.tool("op", "task")(request="Method")
    state.score = -1
    original = state.service.runner
    calls = []

    def run(role, prompt, tools):
        result = json.loads(original(role, prompt, tools))
        if role == "technique_evaluator":
            calls.append(prompt)
            result.pop("negative_attribution")
            if recover_prose:
                mapping = result.pop("evidence_mappings")[0]
                result["reason"] += " " + " ".join(
                    mapping["guidance_references"] + mapping["result_references"],
                )
        return json.dumps(result)

    state.service.runner = run
    with pytest.raises(ValueError, match="remains pending"):
        state.service.evaluate("op", "task", "Observed behavior")
    assert len(calls) == 2
    assert state.service.repository.pending_uses("op", "task")
    assert not state.service.repository.scored_uses("op", "task")


def test_legacy_feedback_stays_readable_but_unresolved_new_feedback_is_pending():
    from modules.techniques.feedback import validate_attribution

    legacy = ContributionFeedback(
        methodological_purpose="Method", observed_use="Observed",
        helpful_contribution=False, contribution="", misleading_or_harmful=True,
        harmful_effect="Historical effect", reason="Historical record",
    )
    assert legacy.score == -1
    unresolved = legacy.model_copy(update={"misleading_or_harmful": False, "harmful_effect": "",
                                           "negative_attribution": "unresolved"})
    with pytest.raises(ValueError, match="Unresolved feedback attribution"):
        validate_attribution(unresolved)


@pytest.mark.parametrize("subject", ["HTTP boundary", "TCP reachability", "Filesystem ownership"])
@pytest.mark.parametrize("entrypoint", ["manual", "automatic"])
def test_compatible_clarification_survives_real_selection(scripted_service, subject, entrypoint):
    import json

    from modules.techniques.context import MethodologyContext
    from modules.techniques.roles import structured_system_prompt

    state = scripted_service
    state.selection = state.publish()
    original = state.service.runner
    reviews = []

    def run(role, prompt, tools):
        result = json.loads(original(role, prompt, tools))
        if role == "technique_request_reviewer":
            assembled = structured_system_prompt(PreservationReview) + str(prompt)
            assert "allowed_clarifications, never additions" in assembled
            assert "Unrelated mandatory deliverables" in assembled
            result["allowed_clarifications"] = ["Baseline and evidence requirements"]
            reviews.append(prompt)
        return json.dumps(result)

    state.service.runner = run
    if entrypoint == "automatic":
        selected = state.service.select_existing(subject, MethodologyContext())
        assert selected is not None and selected[0] == state.selection
    else:
        output = state.service.tool("op", "task")(request=subject)
        assert state.selection in output
        assert state.service.repository.pending_uses("op", "task")
    assert len(reviews) == 1


@pytest.mark.parametrize("restriction", [None, "Use owner-provided fixtures only"])
def test_authorship_and_advice_share_probe_defaults_and_explicit_restrictions(scripted_service, restriction):
    import json

    from modules.techniques.context import MethodologyContext

    state = scripted_service
    original = state.service.runner
    calls = []
    attempts = 0

    def run(role, prompt, tools):
        nonlocal attempts
        if role in {"technique_author", "technique_critic"}:
            assembled = str(prompt)
            assert "system-file probes" in assembled
            assert "unless explicit restrictions prohibit them" in assembled
            if restriction:
                assert restriction in assembled
            calls.append(role)
        if role == "technique_author":
            attempts += 1
            if attempts == 1:
                return "invalid JSON"
        if role == "technique_critic":
            return json.dumps({"summary": "Clarify controls", "recommendations": ["Clarify allowed-resource control"]})
        return original(role, prompt, tools)

    state.service.runner = run
    context = MethodologyContext(
        phase_contexts=["hypothesis_generation"], methodology_constraints=[restriction] if restriction else [],
    )
    revision, _ = state.service.get("File-read boundary methodology", context)
    assert state.service.repository.get(revision)["active"]
    assert calls == ["technique_author", "technique_author", "technique_critic", "technique_author"]

"""Cross-field consistency of new usefulness decisions."""

import pytest
from pydantic import ValidationError

from modules.techniques.feedback import ContributionFeedback


@pytest.mark.parametrize("helpful,harmful", [(True, False), (False, True), (True, True)])
@pytest.mark.parametrize("basis", [None, "not_used", "contribution_unestablished"])
def test_non_neutral_basis(helpful, harmful, basis):
    values = dict(
        neutral_basis=basis, methodological_purpose="Compare access boundaries",
        observed_use="Applied the comparison", helpful_contribution=helpful,
        contribution="Selected a control" if helpful else "", misleading_or_harmful=harmful,
        harmful_effect="Misclassified the control" if harmful else "", reason="Observed comparison",
    )
    if basis is not None:
        with pytest.raises(ValidationError, match="neutral_basis=null"):
            ContributionFeedback(**values)
    else:
        assert ContributionFeedback(**values).score == (-1 if harmful else 1)


def test_independent_review_withholds_evaluator_decision(scripted_service, monkeypatch):
    from modules.techniques.feedback import evaluate_feedback
    from modules.techniques.roles import DeferredReviewPrompt

    service = scripted_service.service
    original = service._json
    captured = []

    def inspect(role, prompt, schema, tools=None):
        if role == "technique_feedback_reviewer":
            assert isinstance(prompt, DeferredReviewPrompt)
            assert "Evaluator decision for comparison" not in prompt.investigation
            assert "Evaluator decision for comparison" in prompt.comparison
            assert "evidence_references" in prompt.investigation
            assert "evidence_references" not in prompt.comparison
            captured.append(prompt)
        return original(role, prompt, schema, tools)

    monkeypatch.setattr(service, "_json", inspect)
    result = evaluate_feedback(service, {"revision_id": "frozen", "use_context":
        '{"delivered_documents": ["Specific comparison guidance"]}'},
        "A recorded control comparison after delivery", [])
    assert result.score == 1
    assert len(captured) == 1


@pytest.mark.parametrize("kind", ["http", "network", "filesystem"])
def test_both_feedback_roles_receive_current_result_before_history(scripted_service, monkeypatch, kind):
    import json

    from modules.techniques.feedback import evaluate_feedback
    from modules.techniques.roles import structured_system_prompt

    service = scripted_service.service
    original = service._json
    calls = []
    context = json.dumps({
        "current_publication": {"status": "available", "sha256": "current-digest", "value": {
            "kind": kind, "declared_identity": "authorized comparator",
            "future_steps": "Compare permitted access with the same denied action",
        }},
        "outcomes": [{"version": "superseded", "output": "Earlier assumption was corrected"}],
    }, indent=2)

    def inspect(role, prompt, schema, tools=None):
        assembled = structured_system_prompt(schema) + "\n" + str(prompt)
        calls.append((role, assembled))
        assert assembled.index("current-digest") < assembled.index("Earlier assumption")
        assert schema.model_json_schema()["required"]
        return original(role, prompt, schema, tools)

    monkeypatch.setattr(service, "_json", inspect)
    result = evaluate_feedback(service, {"revision_id": "frozen", "use_context": json.dumps({
        "delivered_documents": ["Compare an allowed action with the same policy-denied action"],
    })}, context, [])
    assert result.score == 1
    assert {role for role, _ in calls} == {"technique_evaluator", "technique_feedback_reviewer"}
    for _, assembled in calls:
        assert "current-digest" in assembled and kind in assembled


@pytest.mark.parametrize("repair", [False, True])
def test_feedback_roles_have_fresh_tools_without_refreshing_correction(scripted_service, monkeypatch, repair):
    from modules.techniques.feedback import evaluate_feedback

    service = scripted_service.service
    original = service._json
    created = []
    received = []

    def factory():
        tools = [object()]
        created.append(tools)
        return tools

    def inspect(role, prompt, schema, tools=None):
        received.append(tools)
        if repair and len(received) == 1:
            raise ValueError("Correct the decision")
        return original(role, prompt, schema, tools)

    monkeypatch.setattr(service, "_json", inspect)
    evaluate_feedback(service, {"revision_id": "frozen", "use_context":
        '{"delivered_documents": ["Specific comparison guidance"]}'},
        "A recorded control comparison after delivery", [], tools_factory=factory)
    assert len(created) == (1 if repair else 2)
    if repair:
        assert received[1:] == [[], []]
    else:
        assert received[0] is not received[1]


@pytest.mark.parametrize("subject", ["https://example.test/", "tcp://example.test:80", "/workspace/source.py"])
def test_independent_feedback_can_search_and_read_same_evidence(scripted_service, monkeypatch, tmp_path, subject):
    from modules.techniques.feedback import evaluate_feedback
    from modules.tools import artifact

    evidence = tmp_path / "evidence.txt"
    evidence.write_text(f"{subject}\nneedle\nother\nneedle\n")
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    service = scripted_service.service
    original = service._json
    roles = []

    def factory():
        return [artifact.create_bounded_artifact_reader(
            max_reads=4, context_window_tokens=48000, allowed_artifact_refs=["artifact:evidence.txt"],
            max_reads_per_artifact=2, max_lines_per_read=200, max_output_chars=8000,
        ), artifact.create_bounded_artifact_searcher(
            max_searches=4, allowed_artifact_refs=["artifact:evidence.txt"],
            max_searches_per_artifact=2, max_output_chars=8000,
        )]

    def inspect(role, prompt, schema, tools=None):
        import ast

        reader, searcher = tools
        first = ast.literal_eval(searcher(path="artifact:evidence.txt", search_pattern="needle", max_matches=1))
        second = ast.literal_eval(searcher(path="artifact:evidence.txt", search_pattern="needle",
                                         max_matches=1, match_offset=first["next_match_offset"]))
        assert first["matches"][0]["line"] == 2
        assert second["matches"][0]["line"] == 4
        with pytest.raises(RuntimeError, match="LIMIT_REACHED"):
            searcher(path="artifact:evidence.txt", search_pattern="other")
        assert "needle" in reader(path="artifact:evidence.txt", start_line=1, max_lines=4)
        with pytest.raises(RuntimeError, match="OVERLAP"):
            reader(path="artifact:evidence.txt", start_line=1, max_lines=4)
        with pytest.raises(RuntimeError, match="POLICY_VIOLATION"):
            searcher(path="artifact:missing.txt", search_pattern="needle")
        roles.append(role)
        return original(role, prompt, schema, tools)

    monkeypatch.setattr(service, "_json", inspect)
    evaluate_feedback(service, {"revision_id": "frozen", "use_context":
        '{"delivered_documents": ["Specific comparison guidance"]}'},
        "A recorded control comparison after delivery", [], tools_factory=factory)
    assert roles == ["technique_evaluator", "technique_feedback_reviewer"]

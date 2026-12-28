import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from modules.techniques.debug import TechniqueExports
from modules.techniques.integration import (
    bind_task_techniques,
    evaluate_task_techniques,
    reconcile_task_techniques,
    techniques_excluded_for_task,
)


def test_produced_copy_is_immediate_and_evaluated_copy_includes_use_sentiment(scripted_service, tmp_path):
    state = scripted_service
    state.service.exports = TechniqueExports(str(tmp_path / "operation"))
    tool = state.service.tool("operation", "first-task")
    rendered = tool(request="JWT handling")
    revision = state.service.repository.revisions()[0]["revision_id"]
    directory = tmp_path / "operation" / "techniques"
    produced = directory / f"{revision}.produced.md"
    assert state.service.store.document(revision).body in produced.read_text()
    assert state.service.store.document(revision).body in rendered
    assert "source_coverage:" in produced.read_text()
    assert "source_coverage:" not in rendered
    assert not list(directory.glob("*.evaluated-*.md"))
    assert not (tmp_path / "operation" / "artifacts").exists()
    state.score = -1
    state.service.evaluate("operation", "first-task", "Guidance did not address the observed behavior")
    evaluated = list(directory.glob("*.evaluated-*.md"))
    assert len(evaluated) == 1
    metadata = yaml.safe_load(evaluated[0].read_text().split("---")[1])
    assert metadata["use_evaluation"]["score"] == -1
    assert metadata["use_evaluation"]["task_uid"] == "first-task"
    assert metadata["use_evaluation"]["reason"]
    assert metadata["sentiment_count"] == 1
    state.selection = revision
    state.service.tool("operation", "second-task")(request="JWT handling")
    assert len(list(directory.glob("*.evaluated-*.md"))) == 1
    state.service.evaluate("operation", "second-task", "A second use")
    assert len(list(directory.glob("*.evaluated-*.md"))) == 2
    assert state.service.store.document(revision).body in produced.read_text()
    assert state.service.store.document(revision).body in rendered
    assert "source_coverage:" in produced.read_text()
    assert "source_coverage:" not in rendered
    original = evaluated[0].read_text()
    state.service.evaluate("operation", "first-task", "Continuation")
    assert evaluated[0].read_text() == original


def test_reused_module_technique_only_exports_after_evaluation_and_retries_failed_export(
    scripted_service, tmp_path, monkeypatch
):
    state = scripted_service
    revision = state.publish()
    state.selection = revision
    state.service.exports = TechniqueExports(str(tmp_path))
    state.service.tool("op", "task")(request="JWT")
    assert not list((tmp_path / "techniques").glob("*.md"))
    assert list((tmp_path / "techniques" / "selection_cache").glob("*.json"))
    write = state.service.exports.write
    monkeypatch.setattr(state.service.exports, "write", Mock(side_effect=OSError("disk unavailable")))
    with pytest.raises(OSError):
        state.service.evaluate("op", "task", "Evidence of useful guidance")
    assert not state.service.repository.pending_uses("op", "task")
    monkeypatch.setattr(state.service.exports, "write", write)
    state.service.evaluate("op", "task", "Retry export without repeating evaluation")
    assert len(list((tmp_path / "techniques").glob("*.evaluated-*.md"))) == 1
    assert [role for role, _, _ in state.calls].count("technique_evaluator") == 1


def test_debug_export_validates_filename_and_cleans_failed_temporary_write(tmp_path, monkeypatch):
    exporter = TechniqueExports(str(tmp_path))
    with pytest.raises(ValueError):
        exporter.write("../../outside", "guidance")
    original = Path.replace
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("disk")))
    with pytest.raises(OSError):
        exporter.write("00000000-0000-0000-0000-000000000001", "guidance")
    assert list(exporter.directory.iterdir()) == []
    monkeypatch.setattr(Path, "replace", original)
    assert exporter.write("00000000-0000-0000-0000-000000000001", "guidance").read_text() == "guidance"


def test_worker_binding_retains_scoped_tool_and_recommendations(scripted_service, tmp_path, monkeypatch):
    state = scripted_service
    revision = state.publish()
    state.selection = revision
    runtime = SimpleNamespace(technique_service=state.service, config=SimpleNamespace(module="web"), operation_id="op")
    phase = SimpleNamespace(id=1, technique_contexts=(), produces_hypotheses=True)
    task = SimpleNamespace(
        task_uid="task",
        kind="standard",
        phase=1,
        evidence=[],
        objective="Review",
        status="done",
        status_reason="Completed",
        acceptance=SimpleNamespace(basis=SimpleNamespace(snapshot_hash="digest", source_refs=[], item_ids=[])),
    )
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    tools = bind_task_techniques(runtime, SimpleNamespace(phases=[phase]), task, [state.service.tool()])
    assert len(tools) == 1
    assert tools[0]._cyber_technique_context.contexts == ["hypothesis_generation"]
    tools[0](request="JWT")
    assert len(state.service.repository.pending_uses("op", "task")) == 1
    evaluate_task_techniques(runtime, task, "Useful results", [])
    assert not state.service.repository.pending_uses("op", "task")
    assert bind_task_techniques(SimpleNamespace(), None, None, tools) is tools
    evaluate_task_techniques(SimpleNamespace(), task, "No service", [])
    reconcile_task_techniques(SimpleNamespace(), [])


def test_pending_feedback_survives_failed_evaluator_and_reconciles_on_continuation(
    scripted_service, monkeypatch, caplog
):
    state = scripted_service
    revision = state.publish()
    state.service.repository.use("op", "task", revision)
    runtime = SimpleNamespace(technique_service=state.service, operation_id="op")
    task = SimpleNamespace(
        task_uid="task", status="done", status_reason="Evidence reviewed", objective="Review", evidence=[]
    )
    evaluate = state.service.evaluate
    monkeypatch.setattr(state.service, "evaluate", Mock(side_effect=RuntimeError("model unavailable")))
    evaluate_task_techniques(
        runtime,
        task,
        "Results",
        [SimpleNamespace(tool_name="reader", success=True, output_summary="Fact", artifact_refs=())],
    )
    assert "remains pending" in caplog.text
    assert len(state.service.repository.pending_uses("op", "task")) == 1
    monkeypatch.setattr(state.service, "evaluate", evaluate)
    reconcile_task_techniques(runtime, [task, SimpleNamespace(status="pending")])
    assert not state.service.repository.pending_uses("op", "task")


def test_private_identifiers_cannot_enter_requests_and_feedback_is_redacted(scripted_service):
    state = scripted_service
    state.service.private_values = ("assigned.invalid",)
    with pytest.raises(ValueError, match="operation-specific"):
        state.service.get("Inspect JWT on assigned.invalid")
    revision = state.publish()
    state.service.repository.use("op", "task", revision)
    original = state.service.runner
    state.service.runner = lambda role, prompt, tools: json.dumps({
        "neutral_basis": "contribution_unestablished",
        "methodological_purpose": "Review", "observed_use": "", "helpful_contribution": False,
        "contribution": "", "misleading_or_harmful": False, "harmful_effect": "",
        "reason": "assigned.invalid was unavailable"}) if role == "technique_evaluator" else original(role, prompt, tools)
    state.service.evaluate("op", "task", "Context")
    assert "assigned.invalid" not in state.service.store.render(revision)


def test_evaluator_can_read_only_task_evidence_and_continuation_replays_recommendations(
    scripted_service, tmp_path, monkeypatch
):
    from modules.techniques.feedback import ContributionFeedback, IndependentFeedbackReview
    from modules.techniques.integration import recommendation_prompt

    state = scripted_service
    revision = state.publish()
    state.service.repository.use("op", "task", revision)
    evidence = tmp_path / "evidence.txt"
    evidence.write_text("Controlled comparison excluded the suspected weakness")
    monkeypatch.setattr("modules.tools.artifact.resolve_operation_artifact_path", lambda ref: str(evidence))
    runtime = SimpleNamespace(technique_service=state.service, operation_id="op", prompt_token_limit=48_000)
    task = SimpleNamespace(task_uid="task", objective="Compare", status="done", evidence=["artifact:evidence.txt"])
    original = state.service._json
    seen_tools = []

    def evaluate(role, prompt, schema, tools=None):
        assert schema in {ContributionFeedback, IndependentFeedbackReview}
        assert "artifact:evidence.txt" in prompt
        seen_tools.extend(tools)
        return original(role, prompt, schema, tools)

    monkeypatch.setattr(state.service, "_json", evaluate)
    evaluate_task_techniques(runtime, task, "Comparison evidence available", [])
    assert len(seen_tools) == 4
    assert seen_tools[0] is not seen_tools[2]
    assert {tool.tool_spec["name"] for tool in seen_tools} == {"read_artifact", "search_artifact"}
    selected = SimpleNamespace(
        _cyber_technique_context=SimpleNamespace(
            render=lambda: "\n## Technique lookup recommendations\nConsider JWT guidance",
        )
    )
    prompt = recommendation_prompt("Continue", [selected])
    assert "JWT guidance" in prompt
    assert recommendation_prompt(prompt, [selected]) == prompt
    assert recommendation_prompt("Publish only", []) == "Publish only"


def test_researched_technique_lifecycle_exports_and_regeneration(scripted_service, tmp_path):
    import asyncio

    from modules.techniques.research import WebResearch

    state = scripted_service

    async def search(**kwargs):
        return [{"url": "https://vendor.example/advisory", "title": "Advisory"}]

    original_runner = state.service.runner

    def runner(role, prompt, tools):
        if role == "technique_researcher":
            asyncio.run(tools[0](query="Generic JWT guidance"))
            tools[1](url="https://vendor.example/advisory")
            return "Research complete"
        return original_runner(role, prompt, tools)

    state.service.runner = runner
    state.service.research = WebResearch(
        runner, search, fetch=lambda url: {"url": url, "text": "Primary source", "retrieved_at": "2026-10-26"}
    )
    state.service.exports = TechniqueExports(str(tmp_path / "operation"))
    state.service.tool("operation", "first")(request="JWT handling")
    revision = state.service.repository.revisions()[0]["revision_id"]
    directory = tmp_path / "operation" / "techniques"
    assert (directory / f"{revision}.produced.md").exists()
    state.selection = revision
    state.score = -1
    for task in ["first", "second", "third"]:
        if task != "first":
            state.service.tool("operation", task)(request="JWT handling")
        state.service.evaluate("operation", task, "Guidance was not applicable")
    assert len(list(directory.glob("*.evaluated-*.md"))) == 3
    assert not state.service.repository.revisions()[0]["active"]
    state.selection = None

    def rebuilding_runner(role, prompt, tools):
        if role == "technique_judge" and "inactive technique address" in prompt:
            return json.dumps({"selected_id": revision, "reason": "Same method"})
        output = runner(role, prompt, tools)
        if role == "technique_author":
            payload = json.loads(output)
            payload["body"] += "\nRecheck applicability before interpreting token validation controls.\n"
            output = json.dumps(payload)
        return output

    state.service.runner = rebuilding_runner
    state.service.tool("operation", "regenerated")(request="JWT handling")
    assert any("negative" in prompt.lower() for role, prompt, _ in state.calls if role == "technique_author")
    assert any(row["active"] for row in state.service.repository.revisions())


def test_rejected_diagnostics_are_isolated_atomic_and_cleanup_on_failure(tmp_path, monkeypatch):
    exporter = TechniqueExports(str(tmp_path))
    first = "00000000-0000-0000-0000-000000000001"
    second = "00000000-0000-0000-0000-000000000002"
    one = exporter.write_rejected(first, "one", attempt=1, stage="author_json", reason="Invalid JSON")
    two = exporter.write_rejected(second, "two", attempt=1, stage="critique", reason="Missing controls")
    assert one != two
    assert json.loads(one.read_text())["response"] == "one"
    assert json.loads(two.read_text())["response"] == "two"
    with pytest.raises(ValueError):
        exporter.write_rejected("../../escape", "", attempt=1, stage="schema", reason="bad")
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("disk unavailable")))
    with pytest.raises(OSError):
        exporter.write_rejected(first, "failed", attempt=2, stage="schema", reason="bad")
    assert list(one.parent.iterdir()) == [one]


def test_diagnostic_export_failure_does_not_block_repair(scripted_service, tmp_path, monkeypatch):
    state = scripted_service
    state.service.exports = TechniqueExports(str(tmp_path))
    monkeypatch.setattr(state.service.exports, "write_rejected", Mock(side_effect=OSError("disk unavailable")))
    runner = state.service.runner
    attempts = []
    events = []
    state.service.events.callback = events.append

    def run(role, prompt, tools):
        if role == "technique_author":
            attempts.append(prompt)
            if len(attempts) < 3:
                return "invalid"
        return runner(role, prompt, tools)

    state.service.runner = run
    state.service.get("JWT")
    assert len(state.service.repository.revisions()) == 1
    assert len([event for event in events if event["type"] == "technique_warning"]) == 1
    assert events[-1]["type"] == "technique_resolved"
    assert not any("disk unavailable" in str(event) for event in events)


def test_task_results_reach_only_post_task_usefulness_evaluation(scripted_service):
    state = scripted_service
    state.service.tool("operation", "task")(request="JWT handling")
    assert all("PRIVATE_TASK_OBJECTIVE" not in prompt for _, prompt, _ in state.calls)
    task = SimpleNamespace(
        task_uid="task", evidence=[], objective="PRIVATE_TASK_OBJECTIVE", status="done",
    )
    runtime = SimpleNamespace(
        technique_service=state.service, operation_id="operation", prompt_token_limit=8000,
    )
    evaluate_task_techniques(runtime, task, "Completed execution", [])
    evaluated = [prompt for role, prompt, _ in state.calls if role == "technique_evaluator"]
    assert len(evaluated) == 1 and "PRIVATE_TASK_OBJECTIVE" in evaluated[0]
    assert not state.service.repository.pending_uses("operation", "task")


@pytest.mark.parametrize("approved", [True, False])
@pytest.mark.parametrize("subject", ["HTTP controls", "TCP mapping", "filesystem review"])
def test_purpose_mismatch_receives_independent_review(scripted_service, approved, subject):
    import json

    state = scripted_service
    state.service.tool("op", "task")(request="JWT handling")
    original = state.service.runner
    calls = []

    def run(role, prompt, tools):
        calls.append((role, prompt))
        if role == "technique_evaluator":
            data = json.loads(original(role, prompt, tools))
            data["purpose_mismatch"] = True
            return json.dumps(data)
        if role == "technique_feedback_reviewer":
            data = json.loads(original(role, prompt, tools))
            if not approved:
                reference = next(iter(data["assessment"]["evidence_mappings"][0]["result_references"]))
                data["material_errors"] = [{"evaluator_field": "purpose_mismatch",
                                            "references": [reference],
                                            "explanation": "Unrelated purpose not established"}]
            return json.dumps(data)
        return original(role, prompt, tools)

    state.service.runner = run
    if approved:
        state.service.evaluate("op", "task", subject)
        assert not state.service.repository.pending_uses("op", "task")
    else:
        with pytest.raises(ValueError, match="remains pending"):
            state.service.evaluate("op", "task", subject)
        assert state.service.repository.pending_uses("op", "task")
    reviews = [prompt for role, prompt in calls if role == "technique_feedback_reviewer"]
    assert len(reviews) == (1 if approved else 2)
    assert subject in reviews[0] and "Applying generic guidance to a concrete" in reviews[0]


def test_feedback_and_independent_review_preserve_complete_serialized_results(scripted_service):
    import json

    state = scripted_service
    state.service.tool("op", "task")(request="JWT handling")
    original = state.service.runner
    calls = []
    value = {"nested": [{"code": 'print("λ,;")\n  next()', "flags": [True, None]}],
             "padding": "x" * 25_000, "tail": "Final decisive observation λ,;"}
    context = json.dumps(value, ensure_ascii=False)

    def run(role, prompt, tools):
        calls.append((role, prompt))
        if role == "technique_evaluator":
            result = json.loads(original(role, prompt, tools))
            result["purpose_mismatch"] = True
            return json.dumps(result)
        if role == "technique_feedback_reviewer":
            return original(role, prompt, tools)
        return original(role, prompt, tools)

    state.service.runner = run
    state.service.evaluate("op", "task", context)
    for role in ["technique_evaluator", "technique_feedback_reviewer"]:
        prompt = next(prompt for selected, prompt in calls if selected == role)
        payload = json.loads(prompt.split('{"evidence_references":', 1)[1].split("\n", 1)[0][:-1])
        result = "\n".join(value for key, value in payload.items() if key.startswith("result:"))
        assert result == context
        assert json.loads(result) == value
    assert not state.service.repository.pending_uses("op", "task")


def test_review_subject_export_is_exact_private_and_idempotent(tmp_path, monkeypatch):
    import hashlib
    import json
    import uuid
    from pathlib import Path

    exporter = TechniqueExports(str(tmp_path))
    activity = str(uuid.uuid4())
    document = "Full document λ\n" * 10000
    args = (activity, document, [{"id": "method"}], [{"text": "Retained source"}], [], {"criteria": []})
    destination = exporter.write_review_subject(*args)
    payload = json.loads(destination.read_text())
    assert payload["document"] == document
    assert payload["document_sha256"] == hashlib.sha256(document.encode()).hexdigest()
    assert destination.stat().st_mode & 0o777 == 0o600
    assert exporter.write_review_subject(*args) == destination
    with pytest.raises(ValueError):
        exporter.write_review_subject("../escape", *args[1:])
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("Disk failure")))
    with pytest.raises(OSError, match="Disk failure"):
        exporter.write_review_subject(activity, "Changed", *args[2:])
    assert not list(destination.parent.glob("*.tmp"))


@pytest.mark.parametrize("kind,value", [
    ("web", "https://assigned.invalid"), ("network", "192.0.2.2"), ("filesystem", "/workspace/source"),
])
def test_target_subject_fallback_has_valid_assigned_identity(scripted_service, tmp_path, monkeypatch, kind, value):
    runtime = SimpleNamespace(technique_service=scripted_service.service,
                              config=SimpleNamespace(module="web"), operation_id="op")
    phase = SimpleNamespace(id=1, technique_contexts=(), produces_hypotheses=True)
    task = SimpleNamespace(task_uid="task", kind="standard", phase=1, target_ids=["assigned"], evidence=[],
                           objective="Review", acceptance=SimpleNamespace(basis=SimpleNamespace(
                               snapshot_hash="", source_refs=[], item_ids=[],
                           )))
    targets = [SimpleNamespace(target_id="assigned", type=kind, value=value),
               SimpleNamespace(target_id="decoy", type=kind, value="unassigned")]
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    tools = bind_task_techniques(runtime, SimpleNamespace(phases=[phase], targets=targets), task, [])
    context = tools[0]._cyber_technique_context
    assert context.lookup.subjects == [{"id": "assigned", "target_id": "assigned", "kind": kind, "value": value}]


@pytest.mark.parametrize("recorded", [False, True])
def test_feedback_context_includes_task_baseline_and_observed_order(recorded):
    from unittest.mock import Mock

    from modules.tools.memory import AcceptanceBasis, AcceptanceContract, AcceptanceCriterion, EvidenceRequirement

    acceptance = AcceptanceContract(
        mode="coverage", basis=AcceptanceBasis(kind="snapshot", description="Frozen subject",
                                               source_refs=("artifact:inventory.json",)),
        criteria=(AcceptanceCriterion(id="method", description="Record prerequisites and future checks",
                                      evidence_requirements=(EvidenceRequirement(kind="hypothesis_set"),)),),
    )
    service = SimpleNamespace(evaluate=Mock())
    runtime = SimpleNamespace(technique_service=service, operation_id="op")
    task = SimpleNamespace(task_uid="task", objective="Compare ownership", status="done", evidence=[],
                           acceptance=acceptance)
    outcome = SimpleNamespace(tool_name="reader", success=True, output_summary="Observed ownership", artifact_refs=())
    if recorded:
        outcome.sequence = 7
        outcome.recovery_role = "diagnostic"
    evaluate_task_techniques(runtime, task, "Task evaluated", [outcome])
    context = json.loads(service.evaluate.call_args.args[2])
    assert context["task_contract"] == {
        "provenance": "frozen_task_acceptance", "value": acceptance.to_dict(),
    }
    assert context["reason_provenance"] == "controller_task_evaluation"
    assert context["outcomes"][0]["sequence"] == (7 if recorded else 1)
    assert context["outcomes"][0]["sequence_provenance"] == ("recorded" if recorded else "list_order")
    assert context["outcomes"][0]["recovery_role"] == ("diagnostic" if recorded else "unknown")


@pytest.mark.parametrize("failure", [None, ValueError("digest mismatch"), OSError("missing")])
def test_current_feedback_publication_uses_bound_version(monkeypatch, failure):
    from modules.techniques.integration import current_publication_context

    binding = {"artifact_ref": "artifact:current.json", "sha256": "current"}
    monkeypatch.setattr("modules.tools.hypotheses.hypothesis_binding", lambda task: binding)
    loader = Mock(return_value=SimpleNamespace(model_dump=lambda **kwargs: {"subjects": []}))
    if failure:
        loader.side_effect = failure
    monkeypatch.setattr("modules.tools.hypotheses.load_hypothesis_set", loader)
    result = current_publication_context(
        SimpleNamespace(recovery_context={"hypothesis_publications": [binding]}), "operation",
    )
    loader.assert_called_once_with(
        "artifact:current.json", loader.call_args.args[1], "operation", require_complete=False,
    )
    assert result["status"] == ("unavailable" if failure else "available")
    assert ("value" in result) is (failure is None)


def test_current_feedback_publication_absent(monkeypatch):
    from modules.techniques.integration import current_publication_context

    monkeypatch.setattr("modules.tools.hypotheses.hypothesis_binding", lambda task: {})
    assert current_publication_context(SimpleNamespace(recovery_context={}), "operation") == {"status": "not_bound"}


def test_current_publication_missing_task_context():
    from modules.techniques.integration import current_publication_context

    assert current_publication_context(object(), "op") == {"status": "not_bound"}


@pytest.mark.parametrize("corrupt", [False, True])
def test_feedback_uses_real_current_publication_on_continuation(tmp_path, monkeypatch, corrupt):
    from modules.techniques.integration import current_publication_context
    from tests.test_hypotheses import hypothesis, producer, publish

    task = producer.__wrapped__(tmp_path, monkeypatch)
    first, writer = publish(task, tmp_path)
    second = json.loads(writer(subjects=[{
        "item_id": "subject", "disposition": "hypotheses_supplied",
        "hypotheses": [hypothesis("Corrected input")],
    }], mode="replace"))
    if corrupt:
        from modules.tools.artifact import resolve_operation_artifact_path

        Path(resolve_operation_artifact_path(second["artifact_ref"])).write_text("corrupt")
    result = current_publication_context(task, "OP_TEST")
    assert result["status"] == ("unavailable" if corrupt else "available")
    assert first["artifact_ref"] not in json.dumps(result)
    if not corrupt:
        assert result["publication_ordinal"] == 2
        assert result["sha256"] == second["sha256"]
        assert "Corrected input" in json.dumps(result["value"])


def test_feedback_rejects_malformed_publication_history():
    from modules.techniques.integration import current_publication_context

    task = SimpleNamespace(recovery_context={"hypothesis_publications": "invalid"})
    assert current_publication_context(task, "op") == {"status": "unavailable", "reason": "ValueError"}


def test_feedback_preserves_valid_partial_publication(tmp_path, monkeypatch):
    from dataclasses import replace

    from modules.techniques.integration import current_publication_context
    from tests.test_hypotheses import producer, publish

    task = producer.__wrapped__(tmp_path, monkeypatch)
    task = replace(task, acceptance=replace(task.acceptance, manifest_hash="", basis=replace(
        task.acceptance.basis, item_ids=("subject", "unpublished"),
    )))
    publish(task, tmp_path)
    result = current_publication_context(task, "OP_TEST")
    assert result["status"] == "available"
    assert [row["item_id"] for row in result["value"]["subjects"]] == ["subject"]


def test_techniques_excluded_for_credential_provisioning_task():
    task = SimpleNamespace(
        kind="standard",
        recovery_context={"conditional_phase": {"kind": "credential_provisioning"}},
    )
    assert techniques_excluded_for_task(task) is True


@pytest.mark.parametrize("tool_name", [
    "establish_credential_authenticated_context",
    "capture_browser_authenticated_context",
    "record_authentication_flow",
])
def test_techniques_excluded_for_granted_establish_record_capture_tools(tool_name):
    task = SimpleNamespace(
        kind="standard",
        recovery_context={"controller_credential_access": {"mode": "checkout", "tools": [tool_name]}},
    )
    assert techniques_excluded_for_task(task) is True


@pytest.mark.parametrize("task", [
    # Missing recovery_context entirely.
    SimpleNamespace(kind="standard"),
    SimpleNamespace(kind="standard", recovery_context={}),
    SimpleNamespace(kind="standard", recovery_context=None),
    SimpleNamespace(kind="standard", recovery_context={"conditional_phase": {"kind": "other"}}),
    SimpleNamespace(kind="standard", recovery_context={"conditional_phase": "credential_provisioning"}),
    # authenticated_http_request only, via authenticated context or workstream.
    SimpleNamespace(kind="standard", auth_context={"mode": "authenticated"}, recovery_context={}),
    SimpleNamespace(
        kind="standard",
        recovery_context={"phase_task_contract": {"workstream": "authorization_comparison"}},
    ),
    SimpleNamespace(kind="credential_rotation", recovery_context={}),
    # Prose naming credential tools must not exclude a task.
    SimpleNamespace(
        kind="standard",
        title="Establish credential_authenticated_context and record_authentication_flow",
        objective="Credential provisioning: establish_credential_authenticated_context",
    ),
])
def test_techniques_not_excluded_for_standard_tasks(task):
    assert techniques_excluded_for_task(task) is False


@pytest.mark.parametrize("recovery_context", [
    {"conditional_phase": {"kind": "credential_provisioning"}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["establish_credential_authenticated_context"]}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["capture_browser_authenticated_context"]}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["record_authentication_flow"]}},
])
def test_bind_task_techniques_returns_tools_unchanged_for_excluded_tasks(recovery_context):
    class ExplodingServiceRuntime:
        operation_id = "op"

        @property
        def technique_service(self):
            raise AssertionError("excluded tasks must not trigger service lookup")

    task = SimpleNamespace(task_uid="task", kind="standard", recovery_context=recovery_context)
    tools = [SimpleNamespace()]
    # plan=None would fail phase resolution; no context may be seeded or bound.
    assert bind_task_techniques(ExplodingServiceRuntime(), None, task, tools) is tools
    assert all(not hasattr(tool, "_cyber_technique_context") for tool in tools)


@pytest.mark.parametrize("recovery_context", [
    {"conditional_phase": {"kind": "credential_provisioning"}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["establish_credential_authenticated_context"]}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["capture_browser_authenticated_context"]}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["record_authentication_flow"]}},
])
def test_evaluate_and_reconcile_skip_excluded_tasks(recovery_context):
    class ExplodingServiceRuntime:
        operation_id = "op"

        @property
        def technique_service(self):
            raise AssertionError("excluded tasks must not trigger service lookup")

    task = SimpleNamespace(
        task_uid="task", kind="standard", status="done", status_reason="Completed",
        objective="Review", evidence=[], recovery_context=recovery_context,
    )
    evaluate_task_techniques(ExplodingServiceRuntime(), task, "Completed", [])
    service = Mock()
    runtime = SimpleNamespace(technique_service=service, operation_id="op", prompt_token_limit=8000)
    evaluate_task_techniques(runtime, task, "Completed", [])
    reconcile_task_techniques(runtime, [task])
    service.evaluate.assert_not_called()
    service.events.emit.assert_not_called()


@pytest.mark.parametrize("task_kwargs", [
    {"kind": "standard", "recovery_context": {}},
    {
        "kind": "standard",
        "recovery_context": {
            "controller_credential_access": {"mode": "context", "tools": ["authenticated_http_request"]},
        },
    },
    {"kind": "standard", "auth_context": {"mode": "authenticated"}, "recovery_context": {}},
    {"kind": "credential_rotation", "recovery_context": {}},
])
def test_bind_task_techniques_binds_non_excluded_tasks(scripted_service, tmp_path, monkeypatch, task_kwargs):
    state = scripted_service
    runtime = SimpleNamespace(technique_service=state.service, config=SimpleNamespace(module="web"), operation_id="op")
    phase = SimpleNamespace(id=1, technique_contexts=(), produces_hypotheses=True)
    task = SimpleNamespace(
        task_uid="task",
        phase=1,
        evidence=[],
        objective="Review",
        status="done",
        status_reason="Completed",
        acceptance=SimpleNamespace(basis=SimpleNamespace(snapshot_hash="digest", source_refs=[], item_ids=[])),
        **task_kwargs,
    )
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    input_tool = state.service.tool()
    tools = bind_task_techniques(runtime, SimpleNamespace(phases=[phase]), task, [input_tool])
    assert techniques_excluded_for_task(task) is False
    assert len(tools) == 1
    assert tools[0] is not input_tool
    assert hasattr(tools[0], "_cyber_technique_context")


@pytest.mark.parametrize("recovery_context", [
    {"conditional_phase": {"kind": "credential_provisioning"}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["establish_credential_authenticated_context"]}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["capture_browser_authenticated_context"]}},
    {"controller_credential_access": {"mode": "checkout", "tools": ["record_authentication_flow"]}},
])
def test_excluded_tasks_do_not_bind_or_evaluate_with_live_service(scripted_service, monkeypatch, recovery_context):
    state = scripted_service
    revision = state.publish()
    state.service.repository.use("op", "task", revision)
    assert len(state.service.repository.pending_uses("op", "task")) == 1
    runtime = SimpleNamespace(technique_service=state.service, operation_id="op", prompt_token_limit=8000)
    task = SimpleNamespace(
        task_uid="task", kind="standard", status="done", status_reason="Completed",
        objective="Review", evidence=[], recovery_context=recovery_context,
    )
    input_tools = [state.service.tool()]
    monkeypatch.setattr(
        state.service, "tool", Mock(side_effect=AssertionError("excluded tasks must not create a technique tool")),
    )
    assert bind_task_techniques(runtime, None, task, input_tools) is input_tools
    assert not hasattr(input_tools[0], "_cyber_technique_context")
    monkeypatch.setattr(state.service, "evaluate", Mock())
    evaluate_task_techniques(runtime, task, "Completed", [])
    reconcile_task_techniques(runtime, [task])
    state.service.evaluate.assert_not_called()
    assert len(state.service.repository.pending_uses("op", "task")) == 1

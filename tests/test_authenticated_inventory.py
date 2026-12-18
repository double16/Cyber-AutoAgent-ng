"""Incremental mapping follows validated role contexts and preserves completed discovery."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from modules.operation_plugins.web.authenticated_inventory import supplemental_mapping_tasks as _tasks


def supplemental_mapping_tasks(*args):
    return _tasks(*args, targets=(SimpleNamespace(target_id="target-1", value="https://target.test"),))



def source(**context):
    return SimpleNamespace(phase=3, target_ids=["target-1"], recovery_context=context)


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_supplemental_discovery_requires_authenticated_crawl_and_separate_publication(module):
    task = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], module,
    )[0]
    assert task.acceptance.basis.procedure.methods == ("crawl", "request", "analyze")
    assert task.acceptance.basis.procedure.limits == {"max_items": 500}
    (crawl,) = task.acceptance.criteria
    assert crawl.id == "authenticated-crawl"
    assert crawl.execution_requirements[0].capabilities == ("crawl",)
    assert crawl.execution_requirements[0].subject_ref == "target:target-1"
    assert "Anonymous crawling or replay alone" in crawl.description
    assert "remains incomplete coverage" in crawl.description
    assert {r.kind for r in crawl.evidence_requirements} == {"durable_evidence", "inventory_manifest"}
    assert task.auth_context["mode"] == "authenticated"
    assert task.auth_context["credential_ids"] == ["A"]
    assert task.recovery_context["authentication_requirement"] == {"roles": ["user"], "comparison": "none"}
    assert "Do not submit forms or execute write operations" in task.objective

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    published = replace(task, evidence=["artifact:supplemental_inventory.json"])
    controller.state = SimpleNamespace(list_tasks=lambda: [published])
    state = controller._controller_execution_state(published)
    assert state["status"] == "incomplete"
    assert state["unresolved_requirement_ids"] == ["authenticated-crawl-execution"]
    executed = replace(published, recovery_context={
        **published.recovery_context,
        "execution_evidence_receipts": {"authenticated-crawl-execution": ["artifact:authenticated_crawl.json"]},
    })
    controller.state = SimpleNamespace(list_tasks=lambda: [executed])
    assert controller._controller_execution_state(executed)["status"] == "satisfied"


def test_new_role_context_creates_frozen_procedure_task_and_deduplicates_accounts():
    credentials = (
        {"credential_id": "A", "target": "https://target.test", "role": "user"},
        {"credential_id": "B", "target": "https://target.test", "role": "user"},
        {"credential_id": "C", "target": "https://target.test", "role": "admin"},
    )
    tasks = supplemental_mapping_tasks(source(), credentials, ("A", "B", "C"), [], "web")
    assert len(tasks) == 2
    assert all(t.acceptance.basis.procedure.output_kind == "inventory_manifest" for t in tasks)
    assert {tuple(t.auth_context["credential_ids"]) for t in tasks} == {("A",), ("C",)}
    assert supplemental_mapping_tasks(source(), credentials, ("A", "B", "C"), tasks, "web") == []
    assert supplemental_mapping_tasks(source(supplemental_inventory=True), credentials, ("A",), [], "web") == []
    assert supplemental_mapping_tasks(source(), credentials, (), [], "web") == []


def test_failed_mapping_can_retry_new_credential_without_erasing_old_gap():
    old = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test"},), ("A",), [], "web"
    )[0]
    old = replace(old, status="partial_failure")
    credentials = ({"credential_id": "B", "target": "https://target.test"},)
    fresh = supplemental_mapping_tasks(source(), credentials, ("B",), [old], "web")
    assert len(fresh) == 1
    assert fresh[0].task_uid != old.task_uid
    assert old.status == "partial_failure"
    assert (
        supplemental_mapping_tasks(
            source(), ({"credential_id": "A", "target": "https://target.test"},), ("A",), [old], "web"
        )
        == []
    )


@pytest.mark.parametrize("registered", [True, False])
def test_authentication_setup_records_role_gap_and_schedules_new_context(monkeypatch, registered):
    from modules.agents.multi_agent_workflow import (
        AuthenticationSetupResult,
        MultiAgentWorkflowController,
    )

    original = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "admin"},), ("A",), [], "web"
    )[0]
    original = replace(original, recovery_context={"authentication_requirement": {"roles": ["admin"]}})
    stored, patched = [], []
    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller._authentication_setup_results = {}
    controller.state = SimpleNamespace(
        patch_task=lambda *args, **kwargs: patched.append(kwargs),
        get_plan=lambda: SimpleNamespace(targets=(
            [SimpleNamespace(target_id="target-1", value="https://target.test")] if registered else []
        )),
        list_tasks=lambda: stored,
        store_task=lambda task: stored.append(task),
    )
    monkeypatch.setattr(controller, "_emit_workflow_event", lambda *_: None)
    monkeypatch.setattr(controller, "_log_workflow", lambda *_: None)
    controller._record_authentication_setup(original, AuthenticationSetupResult("unavailable", reason="no_credentials"))
    assert patched[-1]["recovery_context_updates"]["authentication_coverage_gap"]["roles"] == ["admin"]
    assert stored == []
    setup = SimpleNamespace(
        credentials=({"credential_id": "A", "target": "https://target.test", "role": "admin"},),
        targets=("https://target.test",),
        comparison="none",
    )
    controller._record_authentication_setup(original, AuthenticationSetupResult("established", ("A",)), setup)
    gap = patched[-1]["recovery_context_updates"]["authentication_coverage_gap"]
    assert (gap is None) == registered
    if not registered:
        assert "unresolved or ambiguous" in gap["reason"]
    assert len(stored) == int(registered)
    controller._record_authentication_setup(original, AuthenticationSetupResult("reused", ("A",)), setup)
    assert len(stored) == int(registered)


@pytest.mark.parametrize("targets", [(), (
    SimpleNamespace(target_id="target-1", value="https://target.test"),
    SimpleNamespace(target_id="target-1", value="https://target.test/"),
)])
def test_supplemental_target_resolution_rejects_missing_and_ambiguous(targets):
    with pytest.raises(ValueError, match="unresolved or ambiguous"):
        _tasks(source(), ({"credential_id": "A", "target": "https://target.test"},),
               ("A",), [], "web", targets)


@pytest.mark.parametrize("module", ("web", "web_recon"))
@pytest.mark.parametrize("url,expected", [("https://target.test/", True), ("https://other.test/", False)])
def test_generated_crawl_contract_matches_only_assigned_target(module, url, expected):
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    task = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], module,
    )[0]
    journal = ToolOutcomeJournal()
    journal.append(tool_use_id="crawl", tool_name="shell", success=True, correctable=False,
                   tool_input={"command": f"katana -u {url}"}, output="crawl completed")
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    requirement = task.acceptance.criteria[0].execution_requirements[0]
    assert MultiAgentWorkflowController._outcome_matches_execution_subject(
        plan, task, requirement.subject_ref, journal.entries()[0],
    ) is expected


@pytest.mark.parametrize("credential_target", ["https://target.test", "https://TARGET.test:443/", "https://target.test/app"])
def test_supplemental_target_resolution_uses_assigned_target_only(credential_target):
    targets = (
        SimpleNamespace(target_id="target-1", value="https://unrelated.test"),
        SimpleNamespace(target_id="target-2", value="https://target.test/"),
    )
    task = _tasks(
        SimpleNamespace(phase=3, target_ids=["target-1", "target-2"], recovery_context={}),
        ({"credential_id": "A", "target": credential_target},), ("A",), [], "web", targets,
    )[0]
    assert task.target_ids == ["target-2"]
    assert task.acceptance.basis.source_refs == ("target:target-2",)
    assert task.acceptance.criteria[0].execution_requirements[0].subject_ref == "target:target-2"


def test_supplemental_target_resolution_rejects_unassigned_target():
    with pytest.raises(ValueError, match="unresolved or ambiguous"):
        _tasks(source(), ({"credential_id": "A", "target": "https://target.test"},), ("A",), [], "web",
               (SimpleNamespace(target_id="target-2", value="https://target.test"),))

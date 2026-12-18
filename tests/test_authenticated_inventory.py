"""Incremental mapping follows validated role contexts and preserves completed discovery."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from modules.operation_plugins.web.authenticated_inventory import supplemental_mapping_tasks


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
    assert crawl.execution_requirements[0].subject_ref == "target:https://target.test"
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


def test_authentication_setup_records_role_gap_and_schedules_new_context(monkeypatch):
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
    assert patched[-1]["recovery_context_updates"]["authentication_coverage_gap"] is None
    assert len(stored) == 1
    controller._record_authentication_setup(original, AuthenticationSetupResult("reused", ("A",)), setup)
    assert len(stored) == 1

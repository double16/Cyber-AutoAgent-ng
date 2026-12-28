"""Task creation must fail closed when the acceptance store is unavailable.

The authentication role catalog and inventory batch discovery both read
``list_task_acceptance_results``. A store error after runtime recovery has
been exhausted must propagate instead of falling back to an empty catalog
(and, at the submitter boundary, instead of being retried as a model
validation failure). A repaired store must still supply the catalog.
"""

import json
import sqlite3
from types import SimpleNamespace

import pytest

from modules.agents import multi_agent_workflow as workflow_mod
from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
from modules.config.types import BudgetConfig
from modules.tools.memory import (
    AcceptanceResult,
    OperationPlan,
    OperationTarget,
    PlanPhase,
)
from tests.test_multi_agent_workflow import (
    FakeState,
    Task,
    _acceptance,
    _plan,
    _runtime,
    _structured_task_payload,
)
from tests.workflow.test_task_creation_recovery import controller_for


def _fail_acceptance_results(state, error=None):
    def failing(_task_uid):
        raise error or sqlite3.OperationalError("database is locked")

    return failing


def _inventory_producer():
    return Task(
        task_uid="inventory",
        title="Inventory",
        objective="Produce inventory",
        acceptance=_acceptance("inventory"),
        evidence=["artifact:artifacts/inventory.json"],
        phase=1,
        status="done",
    )


def _catalog_controller(monkeypatch, plan, tasks):
    controller = MultiAgentWorkflowController(
        runtime=_runtime(),
        budget=BudgetConfig(max_duration_minutes=60),
        state_store=FakeState(plan, tasks),
        text_runner=lambda *_args: "{}",
    )
    monkeypatch.setattr(
        workflow_mod, "_get_database_store",
        lambda: SimpleNamespace(list_credentials=lambda *_args, **_kwargs: []),
    )
    monkeypatch.setattr(controller, "_credential_registration_flows", lambda *_args: [])
    return controller


def test_authentication_role_catalog_propagates_acceptance_store_failure(monkeypatch):
    controller = _catalog_controller(monkeypatch, _plan(), [_inventory_producer()])
    monkeypatch.setattr(controller.state, "list_task_acceptance_results", _fail_acceptance_results(controller.state))

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        controller._authentication_role_catalog(_plan())


def test_expand_authentication_comparisons_propagates_acceptance_store_failure(monkeypatch):
    controller = _catalog_controller(monkeypatch, _plan(), [_inventory_producer()])
    monkeypatch.setattr(controller.state, "list_task_acceptance_results", _fail_acceptance_results(controller.state))
    monkeypatch.setattr(
        controller, "_phase_task_contract",
        lambda _phase: SimpleNamespace(authentication_matrix_workstreams={"mapping": ["none"]}),
    )

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        controller._expand_authentication_comparisons(
            _plan(), _plan().phases[0], [Task("t", "T", "T", phase=1, status="pending")], [],
        )


def test_authentication_role_catalog_returns_roles_when_acceptance_results_available(monkeypatch):
    plan = OperationPlan(
        objective="assess", current_phase=1, total_phases=1,
        phases=[PlanPhase(id=1, title="Inventory", status="active")],
        targets=[OperationTarget("target-1", "https://target.test", "network")],
    )
    producer = _inventory_producer()
    controller = _catalog_controller(monkeypatch, plan, [producer])
    controller.state.acceptance_results[producer.task_uid] = [AcceptanceResult(
        criterion_id="inventory", status="satisfied", disposition="observation",
        summary="Published inventory", evidence_refs=["artifact:roles.json"],
    )]
    monkeypatch.setattr(workflow_mod, "_load_inventory_manifest", lambda *_args: ({"items": [
        {"target_id": "target-1", "attributes": {"role_declarations": [
            {"role": "admin", "evidence_refs": ["artifact:contract.json"]},
        ]}},
    ]}, "digest"))

    assert controller._authentication_role_catalog(plan) == {
        "https://target.test": {"admin": ["artifact:contract.json"]},
    }


def _batches_plan():
    return OperationPlan(
        objective="assess", current_phase=2, total_phases=2,
        phases=[
            PlanPhase(id=1, title="Inventory", status="done"),
            PlanPhase(id=2, title="Assess", status="active"),
        ],
    )


def test_task_creation_batches_propagates_acceptance_store_failure(monkeypatch):
    controller = MultiAgentWorkflowController(
        runtime=_runtime(), budget=BudgetConfig(max_duration_minutes=60),
        state_store=FakeState(_batches_plan(), [_inventory_producer()]),
        text_runner=lambda *_args: "{}",
    )
    monkeypatch.setattr(controller.state, "list_task_acceptance_results", _fail_acceptance_results(controller.state))

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        controller._task_creation_batches(_batches_plan(), _batches_plan().phases[1], "system")


def test_task_creation_batches_succeeds_when_acceptance_results_available(monkeypatch):
    monkeypatch.setattr(workflow_mod, "_publish_inventory_snapshot", lambda ref, _manifest: ref)

    def canonical_artifact(reference):
        if not reference.startswith("artifact:"):
            raise ValueError("not an artifact")
        return reference

    monkeypatch.setattr(workflow_mod, "canonical_artifact_reference", canonical_artifact)
    monkeypatch.setattr(workflow_mod, "_load_inventory_manifest", lambda _reference: ({"items": []}, "hash"))
    monkeypatch.setattr(
        workflow_mod, "_coverage_route_groups",
        lambda *_args, **_kwargs: [("target-1", "endpoint", "https://target.test/route", ("endpoint-1",))],
    )
    controller = MultiAgentWorkflowController(
        runtime=_runtime(), budget=BudgetConfig(max_duration_minutes=60),
        state_store=FakeState(_batches_plan(), [_inventory_producer()]),
        text_runner=lambda *_args: "{}",
    )

    batches = controller._task_creation_batches(_batches_plan(), _batches_plan().phases[1], "system")

    assert [batch.item_ids for batch in batches] == [{"endpoint-1"}]


def _failing_submitter(monkeypatch, controller, error):
    def bind(_phase, _batch, repair_guard=None):
        def submit(_tasks):
            raise error

        return submit

    monkeypatch.setattr(controller, "_task_creator_submitter", bind)


@pytest.mark.parametrize("error", [
    sqlite3.OperationalError("database is locked"),
    sqlite3.DatabaseError("disk I/O error"),
    OSError("acceptance store unavailable"),
])
def test_create_tasks_propagates_store_failure_from_submitter_without_retry(monkeypatch, error):
    controller, plan, prompts, submissions, _events = controller_for(
        monkeypatch, [json.dumps(_structured_task_payload())], corrections=2,
    )
    _failing_submitter(monkeypatch, controller, error)

    with pytest.raises(type(error), match=str(error)):
        controller._create_tasks(plan, plan.phases[0])

    # Fail-closed on the first attempt: no model repair retries, no tasks persisted.
    assert len(prompts) == 1
    assert submissions == []
    assert not any(task.task_uid == "new" for task in controller.state.tasks)


def test_create_tasks_still_retries_plain_submitter_value_error(monkeypatch):
    controller, plan, prompts, submissions, _events = controller_for(
        monkeypatch, [json.dumps(_structured_task_payload())], corrections=0,
    )
    _failing_submitter(monkeypatch, controller, ValueError("invalid proposal"))

    outcome = controller._create_tasks(plan, plan.phases[0])

    assert outcome.created_count == 0
    assert outcome.attempts == 1
    assert len(prompts) == 1
    assert submissions == []

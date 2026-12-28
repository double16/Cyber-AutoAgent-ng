import os
import sqlite3
from contextlib import closing

import pytest

from modules.tools.memory import (
    EVALUATOR_PRIORITY,
    EVALUATOR_TASK_KIND,
    AcceptanceResult,
    CoverageResult,
    OperationPlan,
    OperationTarget,
    PlanPhase,
    SQLiteApplicationStore,
    Task,
)
from tests.helpers.acceptance import make_acceptance


def test_sqlite_plan_store_init(tmp_path):
    db_path = str(tmp_path / "test.db")
    SQLiteApplicationStore(db_path, "target")
    assert os.path.exists(db_path)

    # Check if tables were created
    with closing(sqlite3.connect(db_path)) as conn, conn:
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='plans'")
        assert cursor.fetchone() is not None
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'")
        assert cursor.fetchone() is not None
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='task_acceptance_memory_publications'"
        )
        assert cursor.fetchone() is not None


def test_plan_phase_finding_candidate_dependency_round_trips():
    phase = PlanPhase.from_obj(
        {
            "id": 2,
            "title": "Candidate correlation",
            "criteria": "Analyze persisted candidates",
            "produces_hypotheses": False,
            "requires_finding_candidates": True,
        }
    )

    assert phase.requires_finding_candidates is True
    assert PlanPhase.from_obj(phase.to_dict()).requires_finding_candidates is True
    assert PlanPhase.from_obj({
        "id": 1, "title": "Recon", "produces_hypotheses": False
    }).requires_finding_candidates is False
    with pytest.raises(ValueError, match="requires_finding_candidates"):
        PlanPhase.from_obj({
            "id": 1, "title": "Recon", "produces_hypotheses": False,
            "requires_finding_candidates": "yes",
        })


def test_sqlite_plan_store_persists_immutable_preflight_results(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    initial = {
        "target_id": "target-1",
        "target": "service.example",
        "target_type": "network",
        "status": "pass",
        "checks": ["resolve", "tcp_connect"],
        "resolved_addresses": ["8.8.8.8"],
        "has_global_address": True,
        "has_private_or_reserved_address": False,
        "route_reachable": False,
    }
    changed = {**initial, "resolved_addresses": ["127.0.0.1"], "has_global_address": False}

    store.store_preflight_results("op-1", [initial])
    store.store_preflight_results("op-1", [changed])

    assert store.list_preflight_results("op-1")[0]["resolved_addresses"] == ["8.8.8.8"]
    assert store.list_preflight_results("other-operation") == []


def test_sqlite_plan_store_tracks_acceptance_memory_publication(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    store.store_task(
        "op-1",
        Task(
            task_uid="task-1",
            title="Task",
            objective="Test publication tracking",
            acceptance=make_acceptance("task-1"),
            phase=1,
            status="pending",
        ),
    )

    assert store.has_acceptance_memory_publication("op-1", "task-1", "publication-1") is False

    store.mark_acceptance_memory_published("op-1", "task-1", "publication-1")

    assert store.has_acceptance_memory_publication("op-1", "task-1", "publication-1") is True
    assert store.has_acceptance_memory_publication("op-1", "task-1", "publication-2") is False

    store.mark_acceptance_memory_published("op-1", "task-1", "publication-2")

    assert store.has_acceptance_memory_publication("op-1", "task-1", "publication-2") is True


def test_sqlite_task_patch_preserves_execution_receipts_while_adding_artifacts(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    task = Task(
        task_uid="task-1",
        title="Crawl target",
        objective="Collect routes",
        acceptance=make_acceptance("task-1"),
        phase=1,
        status="active",
        recovery_context={
            "execution_evidence_receipts": {"req-1": ["artifact:artifacts/recon.json"]},
            "pending_controller_acceptance": {"status": "satisfied"},
        },
    )
    store.store_task("op-1", task)

    patched = store.patch_task(
        "op-1",
        task.task_uid,
        evidence_additions=["artifact:artifacts/recon.json", "artifact:artifacts/root.txt"],
        recovery_context_removals=["pending_controller_acceptance"],
        status="done",
        status_reason="acceptance reconciled",
    )

    assert patched.status == "done"
    assert patched.evidence == ["artifact:artifacts/recon.json", "artifact:artifacts/root.txt"]
    assert patched.recovery_context == {
        "execution_evidence_receipts": {"req-1": ["artifact:artifacts/recon.json"]}
    }
    reloaded = store.get_tasks("op-1")[0]
    assert reloaded.evidence == patched.evidence
    assert reloaded.recovery_context == patched.recovery_context


def test_sqlite_task_priority_round_trips_for_evaluator_and_non_default_tasks(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    evaluator = Task(
        task_uid="evaluator-1",
        title="Evaluate phase",
        objective="Controller phase evaluation",
        acceptance=make_acceptance("phase-evaluation"),
        phase=1,
        status="pending",
        kind=EVALUATOR_TASK_KIND,
        priority=EVALUATOR_PRIORITY,
    )
    urgent = Task(
        task_uid="urgent-1",
        title="Urgent",
        objective="Run urgent work",
        acceptance=make_acceptance("urgent-1"),
        phase=1,
        status="pending",
        priority=42,
    )
    store.store_task("op-1", evaluator)
    store.store_task("op-1", urgent)

    reloaded = {task.task_uid: task for task in store.get_tasks("op-1")}
    assert reloaded["evaluator-1"].kind == EVALUATOR_TASK_KIND
    assert reloaded["evaluator-1"].priority == EVALUATOR_PRIORITY
    assert reloaded["urgent-1"].priority == 42

    # Re-storing a reloaded task must not reset its priority, and patching
    # must return (and retain) the persisted priority.
    store.store_task("op-1", reloaded["evaluator-1"])
    patched = store.patch_task("op-1", "evaluator-1", status="done", status_reason="evaluated")
    assert patched.priority == EVALUATOR_PRIORITY
    assert patched.kind == EVALUATOR_TASK_KIND
    assert {task.task_uid: task for task in store.get_tasks("op-1")}["evaluator-1"].priority == EVALUATOR_PRIORITY
    assert {task.task_uid: task for task in store.get_tasks("op-1")}["urgent-1"].priority == 42


def test_sqlite_task_patch_rejects_unknown_task(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")

    with pytest.raises(ValueError, match="Unknown task_uid"):
        store.patch_task("op-1", "missing", status="done")


def test_sqlite_task_evidence_replacement_preserves_execution_receipts(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    task = Task(
        task_uid="task-1",
        title="Accept crawl",
        objective="Persist accepted evidence",
        acceptance=make_acceptance("task-1"),
        phase=1,
        status="active",
        evidence=["artifact:artifacts/provisional.txt"],
        recovery_context={"execution_evidence_receipts": {"crawl": ["artifact:artifacts/recon.json"]}},
    )
    store.store_task("op-1", task)

    patched = store.patch_task(
        "op-1",
        task.task_uid,
        evidence_replacement=["artifact:artifacts/accepted.txt"],
    )

    assert patched.evidence == ["artifact:artifacts/accepted.txt"]
    assert patched.recovery_context == task.recovery_context


def test_sqlite_plan_patch_changes_only_requested_phase_progress(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    plan = OperationPlan(
        objective="Assess target",
        total_phases=2,
        phases=[
            PlanPhase(id=1, title="Recon",),
            PlanPhase(id=2, title="Validate",),
        ],
        constraints=["No destructive actions"],
    )
    store.store_plan("op-1", plan)

    patched = store.patch_plan(
        "op-1",
        terminal_status_updates={1: "done", 2: None},
        assessment_complete=False,
    )

    assert patched.constraints == ["No destructive actions"]
    assert [phase.terminal_status for phase in patched.phases] == ["done", None]


def test_sqlite_plan_store_plan_operations(tmp_path):
    db_path = str(tmp_path / "test.db")
    store = SQLiteApplicationStore(db_path, "target")
    operation_id = "test-op"

    phases = [
        PlanPhase(id=1, title="Phase 1", criteria="Criteria 1"),
        PlanPhase(id=2, title="Phase 2", criteria="Criteria 2")
    ]
    plan = OperationPlan(
        objective="Test Objective",
        total_phases=2,
        phases=phases,
        constraints=["Use non-destructive checks", "Store artifact evidence"],
        assessment_complete=False
    )

    # Store plan
    store.store_plan(operation_id, plan)

    # Retrieve plan
    retrieved_plan = store.get_plan(operation_id)
    assert retrieved_plan is not None
    assert retrieved_plan.objective == plan.objective
    assert retrieved_plan.total_phases == plan.total_phases
    assert retrieved_plan.constraints == plan.constraints
    assert len(retrieved_plan.phases) == 2
    assert retrieved_plan.phases[0].title == "Phase 1"
    assert retrieved_plan.created_at is not None
    assert retrieved_plan.updated_at is not None

    # Update plan
    updated_phases = [
        PlanPhase(id=1, title="Phase 1", terminal_status="done", criteria="Criteria 1"),
        PlanPhase(id=2, title="Phase 2", criteria="Criteria 2")
    ]
    updated_plan = OperationPlan(
        objective="Updated Objective",
        total_phases=2,
        phases=updated_phases,
        assessment_complete=True,
        created_at=retrieved_plan.created_at
    )
    store.store_plan(operation_id, updated_plan)

    retrieved_updated = store.get_plan(operation_id)
    assert retrieved_updated.objective == "Updated Objective"
    assert [phase.terminal_status for phase in retrieved_updated.phases] == ["done", None]
    assert retrieved_updated.assessment_complete is True
    assert retrieved_updated.created_at == retrieved_plan.created_at
    assert retrieved_updated.updated_at > retrieved_plan.updated_at


def test_sqlite_plan_store_round_trips_operation_targets(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "targets.db"), "target")
    plan = OperationPlan(
        objective="Assess the service",
        total_phases=1,
        phases=[PlanPhase(id=1, title="Recon", criteria="Map the service")],
        targets=[OperationTarget("target-1", "https://service.example:8443", "network")],
    )

    store.store_plan("op-1", plan)
    restored = store.get_plan("op-1")

    assert restored is not None
    assert restored.targets == plan.targets


def test_sqlite_plan_store_task_operations(tmp_path):
    db_path = str(tmp_path / "test.db")
    store = SQLiteApplicationStore(db_path, "target")
    operation_id = "test-op"

    task = Task(
        task_uid="task-1",
        title="Task 1",
        objective="Objective 1",
        acceptance=make_acceptance("task-1"),
        phase=1,
        status="pending",
        kind="finding_validation",
        reference_id="finding-1",
    )

    # Store task
    store.store_task(operation_id, task)

    # Retrieve tasks
    tasks = store.get_tasks(operation_id)
    assert len(tasks) == 1
    assert tasks[0].task_uid == "task-1"
    assert tasks[0].title == "Task 1"
    assert tasks[0].created_at is not None
    assert tasks[0].updated_at is not None
    assert tasks[0].kind == "finding_validation"
    assert tasks[0].reference_id == "finding-1"

    # Update task
    updated_task = Task(
        task_uid="task-1",
        title="Task 1 Updated",
        objective="Objective 1",
        acceptance=task.acceptance,
        phase=1,
        status="active",
        created_at=tasks[0].created_at
    )
    store.store_task(operation_id, updated_task)

    updated_tasks = store.get_tasks(operation_id)
    assert len(updated_tasks) == 1
    assert updated_tasks[0].title == "Task 1 Updated"
    assert updated_tasks[0].status == "active"
    assert updated_tasks[0].created_at == tasks[0].created_at
    assert updated_tasks[0].updated_at > tasks[0].updated_at


def test_sqlite_plan_store_round_trips_task_replacement_lineage(tmp_path):
    db_path = str(tmp_path / "test.db")
    operation_id = "test-op"
    store = SQLiteApplicationStore(db_path, "target")
    parent = Task(
        task_uid="parent",
        title="Original task",
        objective="Complete the assigned security check",
        acceptance=make_acceptance("criterion-1"),
        phase=1,
        status="partial_failure",
    )
    replacement = Task(
        task_uid="replacement",
        title="Replacement task",
        objective="Complete the unresolved security check",
        acceptance=make_acceptance("criterion-1"),
        phase=1,
        status="done",
        replacement_of="parent",
        supersedes_criteria=["criterion-1"],
        recovery_context={
            "parent_task_uid": "parent",
            "original_objective": "Complete the assigned security check",
        },
    )

    store.store_task(operation_id, parent)
    store.store_task(operation_id, replacement)

    reloaded = {task.task_uid: task for task in SQLiteApplicationStore(db_path, "target").get_tasks(operation_id)}
    assert reloaded["replacement"].replacement_of == "parent"
    assert reloaded["replacement"].supersedes_criteria == ["criterion-1"]
    assert reloaded["replacement"].recovery_context == replacement.recovery_context


def test_sqlite_finding_ledger_operations(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    store.store_finding_candidate("op", "finding-1", "fingerprint", {"claim": "claim"}, "task-1")
    store.link_finding_source_task("op", "finding-1", "source-task")
    store.link_finding_source_task("op", "finding-1", "source-task")

    record = store.get_finding_by_fingerprint("op", "fingerprint")
    assert record["finding_uid"] == "finding-1"
    assert record["candidate_data"] == {
        "claim": "claim",
        "source_task_uids": ["source-task"],
        "source_task_receipts": [
            {
                "task_uid": "source-task",
                "finding_uid": "finding-1",
                "status": "persisted",
                "evidence_refs": ["finding:finding-1"],
            }
        ],
    }

    store.store_finding_validation("op", "finding-1", {"outcome": "confirmed"})
    store.resolve_finding("op", "finding-1", "verified")

    resolved = store.get_finding("op", "finding-1")
    assert resolved["validation_data"] == {"outcome": "confirmed"}
    assert resolved["resolution"] == "verified"
    assert store.list_findings("op") == [resolved]
    assert store.list_findings("other-operation") == []


def test_sqlite_finding_verification_task_rebinding_is_compare_and_set(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    store.store_finding_candidate("op", "finding-1", "fingerprint", {"claim": "claim"}, "task-1")

    assert store.rebind_finding_verification_task("op", "finding-1", "task-1", "task-2") is True
    assert store.get_finding("op", "finding-1")["verification_task_uid"] == "task-2"
    assert store.rebind_finding_verification_task("op", "finding-1", "task-1", "task-3") is False

    store.store_finding_validation("op", "finding-1", {"outcome": "confirmed"})
    assert store.rebind_finding_verification_task("op", "finding-1", "task-2", "task-3") is False


def test_sqlite_finding_evidence_receipts_are_operation_and_task_scoped(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "receipt.db"), "target")
    store.store_finding_evidence_receipt(
        "op", "receipt-1", "task-1", "artifact:artifacts/result.txt", "decisive marker", "a" * 64
    )

    assert store.get_finding_evidence_receipts("op", ["receipt-1"]) == [{
        "receipt_uid": "receipt-1",
        "source_task_uid": "task-1",
        "artifact_ref": "artifact:artifacts/result.txt",
        "marker": "decisive marker",
        "artifact_fingerprint": "a" * 64,
    }]
    assert store.get_finding_evidence_receipts("other-operation", ["receipt-1"]) == []


def test_sqlite_objective_validation_ledger_operations(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "objective.db"), "target")
    candidate = {"objective_type": "flag", "candidate_value": "FLAG{abc}"}
    store.store_objective_candidate("op", "candidate-1", "fingerprint", candidate, "task-1")

    assert store.get_objective_candidate_by_fingerprint("op", "fingerprint")["candidate_uid"] == "candidate-1"
    store.store_objective_validation("op", "candidate-1", {"outcome": "confirmed", "confidence": 90})
    store.resolve_objective_candidate("op", "candidate-1", "objective_verified")

    resolved = store.get_objective_candidate("op", "candidate-1")
    assert resolved["validation_data"] == {"outcome": "confirmed", "confidence": 90}
    assert resolved["resolution"] == "objective_verified"
    assert store.list_objective_candidates("op") == [resolved]
    assert store.list_objective_candidates("other-operation") == []
    assert store.get_objective_candidate("op", "missing") is None


def test_sqlite_finding_ledger_persists_one_taxonomy_annotation(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    store.store_finding_candidate("op", "finding-1", "fingerprint", {"claim": "claim"}, "task-1")
    annotation = {
        "status": "completed",
        "annotated_at": "2026-07-28T00:00:00+00:00",
        "taxonomy": {"cwe": [{"id": "CWE-79"}], "mitre_attack": [], "provenance": {"version": "test"}},
    }

    assert store.update_finding_taxonomy_annotation("op", "finding-1", annotation) is True
    assert store.update_finding_taxonomy_annotation("op", "finding-1", annotation) is False

    candidate = store.get_finding("op", "finding-1")["candidate_data"]
    assert candidate["taxonomy_annotation"] == annotation
    assert candidate["taxonomy"]["cwe"][0]["id"] == "CWE-79"


def test_sqlite_finding_ledger_merges_final_attack_enrichment_without_changing_cwe(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    store.store_finding_candidate(
        "op",
        "finding-1",
        "fingerprint",
        {
            "claim": "claim",
            "taxonomy": {
                "cwe": [{"id": "CWE-78", "confidence": 0.95}],
                "mitre_attack": [
                    {"id": "T1190", "confidence": 0.80, "evidence": ["artifact:initial.txt"]}
                ],
            },
        },
        "task-1",
    )
    enrichment = {
        "status": "completed",
        "taxonomy": {
            "cwe": [],
            "mitre_attack": [
                {"id": "T1190", "confidence": 0.92, "evidence": ["artifact:final.txt"]},
                {"id": "T1059.004", "confidence": 0.96, "evidence": ["artifact:shell.txt"]},
            ],
            "provenance": {"version": "test"},
        },
    }

    assert store.update_finding_attack_enrichment("op", "finding-1", enrichment) is True
    assert store.update_finding_attack_enrichment("op", "finding-1", enrichment) is False

    candidate = store.get_finding("op", "finding-1")["candidate_data"]
    assert candidate["taxonomy"]["cwe"] == [{"id": "CWE-78", "confidence": 0.95}]
    assert [item["id"] for item in candidate["taxonomy"]["mitre_attack"]] == ["T1059.004", "T1190"]
    assert candidate["taxonomy"]["mitre_attack"][1]["confidence"] == 0.92
    assert candidate["final_attack_enrichment"] == enrichment


def test_sqlite_finding_ledger_allows_failed_attack_enrichment_retry(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "test.db"), "target")
    store.store_finding_candidate("op", "finding-1", "fingerprint", {"claim": "claim"}, "task-1")

    assert store.update_finding_attack_enrichment("op", "finding-1", {"status": "failed"}) is True
    assert store.update_finding_attack_enrichment(
        "op",
        "finding-1",
        {"status": "completed", "taxonomy": {"cwe": [], "mitre_attack": [], "provenance": {}}},
    ) is True

    candidate = store.get_finding("op", "finding-1")["candidate_data"]
    assert candidate["final_attack_enrichment"]["status"] == "completed"


def test_sqlite_plan_store_multiple_tasks(tmp_path):
    db_path = str(tmp_path / "test.db")
    store = SQLiteApplicationStore(db_path, "target")
    operation_id = "test-op"

    for i in range(3):
        task = Task(
            task_uid=f"task-{i}",
            title=f"Task {i}",
            objective=f"Objective {i}",
            acceptance=make_acceptance(f"task-{i}"),
            phase=1,
            status="pending"
        )
        store.store_task(operation_id, task)

    tasks = store.get_tasks(operation_id)
    assert len(tasks) == 3
    uids = {task.task_uid for task in tasks}
    assert uids == {"task-0", "task-1", "task-2"}


def test_sqlite_plan_store_persists_acceptance_results_and_freezes_active_contract(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "acceptance.db"), "target")
    task = Task(
        task_uid="task-acceptance",
        title="Map endpoints",
        objective="Map endpoint manifest",
        acceptance=make_acceptance("endpoint:/login.php"),
        phase=1,
        status="active",
    )
    store.store_task("operation", task)
    store.store_acceptance_results(
        "operation",
        task.task_uid,
        [
            AcceptanceResult(
                criterion_id="endpoint:/login.php",
                status="assessed_negative",
                disposition="no_vulnerability",
                summary="No additional parameters were accepted",
                evidence_refs=["artifact:login-negative.txt"],
                coverage=[
                    CoverageResult(
                        item_id="login-id",
                        status="assessed_negative",
                        evidence_refs=["artifact:login-negative.txt"],
                    )
                ],
            )
        ],
    )

    persisted = store.get_acceptance_results("operation", task.task_uid)[0]
    assert persisted.status == "assessed_negative"
    assert persisted.coverage[0].item_id == "login-id"

    changed = Task(
        task_uid=task.task_uid,
        title=task.title,
        objective=task.objective,
        acceptance=make_acceptance("endpoint:/other.php"),
        phase=1,
        status="active",
    )
    with pytest.raises(ValueError, match="immutable"):
        store.store_task("operation", changed)

    pending = Task(
        task_uid="pending-contract",
        title="Pending task",
        objective="Keep its original contract",
        acceptance=make_acceptance("original"),
        phase=1,
        status="pending",
    )
    store.store_task("operation", pending)
    changed_pending = Task(
        task_uid=pending.task_uid,
        title=pending.title,
        objective=pending.objective,
        acceptance=make_acceptance("replacement"),
        phase=1,
        status="pending",
    )
    with pytest.raises(ValueError, match="immutable"):
        store.store_task("operation", changed_pending)


def test_sqlite_plan_store_get_nonexistent(tmp_path):
    db_path = str(tmp_path / "test.db")
    store = SQLiteApplicationStore(db_path, "target")
    assert store.get_plan("nonexistent") is None
    assert store.get_tasks("nonexistent") == []


def test_sqlite_application_store_scopes_same_operation_to_exact_logical_target(tmp_path):
    db_path = str(tmp_path / "cyber_autoagent.db")
    first = SQLiteApplicationStore(db_path, "https://example.com/first")
    second = SQLiteApplicationStore(db_path, "https://example.com/second")
    operation_id = "OP_SAME"
    first.store_plan(
        operation_id,
        OperationPlan(
            objective="First target",
            total_phases=1,
            phases=[PlanPhase(id=1, title="First",)],
        ),
    )
    second.store_plan(
        operation_id,
        OperationPlan(
            objective="Second target",
            total_phases=1,
            phases=[PlanPhase(id=1, title="Second",)],
        ),
    )

    assert first.get_plan(operation_id).objective == "First target"
    assert second.get_plan(operation_id).objective == "Second target"
    assert first.has_operation(operation_id) is True
    assert SQLiteApplicationStore(db_path, "https://example.com/missing").has_operation(operation_id) is False


def _model_metric_row(**overrides):
    row = {
        "provider": "litellm",
        "model": "test-model",
        "context_window_tokens": 48_000,
        "input_tokens": 120,
        "output_tokens": 30,
        "cache_read_tokens": 20,
        "cache_write_tokens": 5,
        "total_tokens": 150,
        "cost": 0.123,
        "inference_time_ms": 456.0,
        "model_calls": 3,
        "correction_loops": 1,
        "correction_categories": {"max_token_exhaustion": 1},
        "efficiency": 75.0,
    }
    return {**row, **overrides}


def test_sqlite_application_store_appends_timestamped_model_metric_captures(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "cyber_autoagent.db"), "https://example.com")
    operation_id = "OP_CONTINUED"
    store.append_operation_model_metrics(
        operation_id,
        "2026-08-06T12:00:00.000001+00:00",
        [_model_metric_row()],
    )
    store.append_operation_model_metrics(
        operation_id,
        "2026-08-06T12:10:00.000001+00:00",
        [_model_metric_row(input_tokens=200, output_tokens=50, total_tokens=250)],
    )

    rows = store.list_operation_model_metrics(operation_id)
    assert [row["captured_at"] for row in rows] == [
        "2026-08-06T12:00:00.000001+00:00",
        "2026-08-06T12:10:00.000001+00:00",
    ]
    assert [row["total_tokens"] for row in rows] == [150, 250]
    assert rows[0]["correction_categories"] == {"max_token_exhaustion": 1}


def test_sqlite_application_store_model_metrics_are_target_scoped_and_validated(tmp_path):
    db_path = str(tmp_path / "cyber_autoagent.db")
    first = SQLiteApplicationStore(db_path, "https://example.com/one")
    second = SQLiteApplicationStore(db_path, "https://example.com/two")
    first.append_operation_model_metrics("OP_1", "2026-08-06T12:00:00.000001+00:00", [_model_metric_row()])

    assert second.list_operation_model_metrics("OP_1") == []
    with pytest.raises(ValueError, match="total_tokens"):
        second.append_operation_model_metrics(
            "OP_1",
            "2026-08-06T12:00:00.000001+00:00",
            [_model_metric_row(total_tokens=1)],
        )
    with pytest.raises(ValueError, match="correction_categories"):
        second.append_operation_model_metrics(
            "OP_1",
            "2026-08-06T12:00:00.000001+00:00",
            [_model_metric_row(correction_categories={"max_token_exhaustion": 2})],
        )


@pytest.mark.parametrize("field", ["evidence", "supersedes_criteria", "target_ids", "recovery_context", "auth_context"])
@pytest.mark.parametrize("raw", [None, "", " \n"])
def test_task_optional_json_defaults_are_consistent_for_reads_and_patches(tmp_path, field, raw):
    store = SQLiteApplicationStore(str(tmp_path / "optional.db"), "target")
    task = Task(task_uid="task", title="Task", objective="Check scope", phase=1, status="pending",
                acceptance=make_acceptance())
    store.store_task("operation", task)
    with closing(store._connect()) as connection, connection:
        connection.execute(f"UPDATE tasks SET {field}=?", (raw,))
    loaded = store.get_tasks("operation")[0]
    assert getattr(loaded, field) == ({} if field.endswith("context") else [])
    patched = store.patch_task("operation", "task", status="active")
    assert getattr(patched, field) == getattr(loaded, field)


@pytest.mark.parametrize("field,raw", [
    ("evidence", "secret-value{"), ("evidence", '{}'), ("evidence", '[1]'),
    ("acceptance_contract", '{}'), ("recovery_context", '[]'), ("auth_context", '[]'),
    ("supersedes_criteria", 'null'), ("target_ids", '{}'),
])
def test_task_invalid_json_has_scoped_diagnostic_and_no_retry(tmp_path, monkeypatch, field, raw):
    from modules.storage.workflow_json import StoredWorkflowDataError

    store = SQLiteApplicationStore(str(tmp_path / "bad.db"), "target")
    store.store_task("operation", Task(task_uid="task", title="Task", objective="Check scope", phase=1,
                                       status="pending", acceptance=make_acceptance()))
    with closing(store._connect()) as connection, connection:
        connection.execute(f"UPDATE tasks SET {field}=?", (raw,))
    monkeypatch.setattr(store, "_recover_runtime_database", lambda _error: pytest.fail("JSON must not trigger recovery"))
    with pytest.raises(StoredWorkflowDataError) as caught:
        store.get_tasks("operation")
    assert caught.value.field == field
    assert caught.value.record_id == "task"
    assert "secret-value" not in str(caught.value)


def test_task_invalid_scalar_has_typed_diagnostic(tmp_path):
    from modules.storage.workflow_json import StoredWorkflowDataError

    store = SQLiteApplicationStore(str(tmp_path / "bad-scalar.db"), "target")
    store.store_task("operation", Task(task_uid="task", title="Task", objective="Check scope", phase=1,
                                       status="pending", acceptance=make_acceptance()))
    with closing(store._connect()) as connection, connection:
        connection.execute("UPDATE tasks SET phase=0")
    with pytest.raises(StoredWorkflowDataError, match="field=record"):
        store.get_tasks("operation")


@pytest.mark.parametrize("raw", ['secret-value{', '{}', '[]'])
def test_invalid_plan_is_present_and_damaged(tmp_path, raw):
    from modules.storage.workflow_json import StoredWorkflowDataError

    store = SQLiteApplicationStore(str(tmp_path / "bad-plan.db"), "target")
    with closing(store._connect()) as connection, connection:
        connection.execute(
            "INSERT INTO operations (logical_target, operation_id, created_at) VALUES ('target', 'operation', 'now')"
        )
        connection.execute("INSERT INTO plans (logical_target, operation_id, plan_data) VALUES (?, ?, ?)",
                           ("target", "operation", raw))
    with pytest.raises(StoredWorkflowDataError, match="field=plan_data"):
        store.get_plan("operation")
    assert store.get_plan("missing") is None
    with pytest.raises(StoredWorkflowDataError):
        store._validate_workflow_records(store.db_path)


@pytest.mark.parametrize("field,value", [
    ("objective", 123),
    ("assessment_complete", "false"), ("total_phases", 2), ("total_phases", True), ("phases", {}),
])
def test_stored_plan_rejects_coercions_that_can_change_workflow_control(field, value):
    import json

    from modules.storage.workflow_json import StoredWorkflowDataError

    plan = OperationPlan(objective="Check scope", total_phases=1,
                         phases=[PlanPhase(id=1, title="Inspect",)]).to_dict()
    plan[field] = value
    with pytest.raises(StoredWorkflowDataError, match="field=plan_data"):
        SQLiteApplicationStore._decode_plan(json.dumps(plan), "operation")


def test_patching_damaged_acceptance_is_rejected_before_committing(tmp_path):
    from modules.storage.workflow_json import StoredWorkflowDataError

    store = SQLiteApplicationStore(str(tmp_path / "bad-patch.db"), "target")
    store.store_task("operation", Task(task_uid="task", title="Task", objective="Check scope", phase=1,
                                       status="pending", acceptance=make_acceptance()))
    with closing(store._connect()) as connection, connection:
        connection.execute("UPDATE tasks SET acceptance_contract='broken'")
    with pytest.raises(StoredWorkflowDataError, match="field=acceptance_contract"):
        store.patch_task("operation", "task", status="done")
    with closing(store._connect()) as connection:
        assert connection.execute("SELECT status FROM tasks").fetchone()[0] == "pending"


@pytest.mark.parametrize("field,value", [("title", ""), ("phase", "invalid-number")])
def test_patching_invalid_task_scalar_rolls_back_with_scoped_error(tmp_path, field, value):
    from modules.storage.workflow_json import StoredWorkflowDataError

    store = SQLiteApplicationStore(str(tmp_path / "bad-scalar-patch.db"), "target")
    store.store_task("operation", Task(task_uid="task", title="Task", objective="Check scope", phase=1,
                                       status="pending", acceptance=make_acceptance()))
    with closing(store._connect()) as connection, connection:
        connection.execute(f"UPDATE tasks SET {field}=?", (value,))
    with pytest.raises(StoredWorkflowDataError, match="field=record"):
        store.patch_task("operation", "task", status="done")
    with closing(store._connect()) as connection:
        assert connection.execute("SELECT status FROM tasks").fetchone()[0] == "pending"

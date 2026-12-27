import hashlib
import json
import os
import sqlite3
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError
from strands.hooks.events import BeforeToolCallEvent

import modules.tools as tools_module
from modules.handlers.utils import get_tool_spec
from modules.operation_plugins.planning_contracts import PhaseTaskContract
from modules.tools import memory as mod
from modules.tools.artifact_references import ArtifactReferenceInputNormalizationHook
from tests.helpers import memory_tasks
from tests.helpers.acceptance import acceptance_dict, make_acceptance, task_proposal


@pytest.mark.parametrize(
    ("adapter_type", "alias", "canonical"),
    [
        (mod.NormalizedAcceptanceResultStatus, "Completed", "satisfied"),
        (mod.NormalizedAcceptanceDisposition, "no-finding", "no_vulnerability"),
        (mod.NormalizedFindingValidationOutcome, "not verified", "not_confirmed"),
        (mod.NormalizedEvidenceStrategy, "negative-control", "differential"),
        (mod.NormalizedTaskStatus, "in progress", "active"),
        (mod.NormalizedTaskStatus, "replaced", "superseded"),
        (mod.NormalizedPlanStatus, "N-A", "not_applicable"),
    ],
)
def test_shared_semantic_enum_normalization(adapter_type, alias, canonical):
    assert TypeAdapter(adapter_type).validate_python(alias) == canonical


@pytest.mark.parametrize(
    "adapter_type",
    [
        mod.NormalizedAcceptanceResultStatus,
        mod.NormalizedAcceptanceDisposition,
        mod.NormalizedFindingValidationOutcome,
        mod.NormalizedEvidenceStrategy,
        mod.NormalizedTaskStatus,
        mod.NormalizedPlanStatus,
    ],
)
def test_shared_semantic_enum_normalization_keeps_unknown_values_invalid(adapter_type):
    with pytest.raises(ValidationError):
        TypeAdapter(adapter_type).validate_python("invented-state")


def test_sqlite_store_resets_failed_work_without_discarding_task_context(tmp_path):
    store = mod.SQLiteApplicationStore(str(tmp_path / "cyber_autoagent.db"), "logical-target")
    operation_id = "OP_RESET"
    plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=3,
        total_phases=3,
        phases=[
            mod.PlanPhase(id=1, title="Recon", status="done"),
            mod.PlanPhase(id=2, title="Validate", status="partial_failure"),
            mod.PlanPhase(id=3, title="Close", status="blocked"),
        ],
        assessment_complete=True,
    )
    store.store_plan(operation_id, plan)
    failed_task = mod.Task(
        task_uid="failed",
        title="Retry validation",
        objective="Validate the assigned target",
        acceptance=make_acceptance("retry"),
        phase=2,
        status="partial_failure",
        status_reason="Response timed out",
        evidence=["artifact:retry.json"],
        recovery_context={"guidance": "Use the retained artifact."},
    )
    blocked_task = mod.Task(
        task_uid="blocked",
        title="Blocked validation",
        objective="Await credentials",
        acceptance=make_acceptance("blocked"),
        phase=3,
        status="blocked",
        status_reason="Credentials unavailable",
    )
    reasonless_failed_task = mod.Task(
        task_uid="reasonless-failed",
        title="Retry mapping",
        objective="Retry the assigned mapping task",
        acceptance=make_acceptance("reasonless-retry"),
        phase=3,
        status="partial_failure",
    )
    store.store_task(operation_id, failed_task)
    store.store_task(operation_id, blocked_task)
    store.store_task(operation_id, reasonless_failed_task)

    reset_plan, task_count, phase_count = store.reset_failed_work(operation_id)

    assert (task_count, phase_count) == (3, 2)
    assert reset_plan.current_phase == 2
    assert reset_plan.assessment_complete is False
    assert [phase.status for phase in reset_plan.phases] == ["done", "active", "pending"]
    tasks = {task.task_uid: task for task in store.get_tasks(operation_id)}
    assert tasks["failed"].status == "pending"
    assert "Prior reason: Response timed out" in tasks["failed"].status_reason
    assert tasks["failed"].evidence == ["artifact:retry.json"]
    assert tasks["failed"].recovery_context == {"guidance": "Use the retained artifact."}
    assert tasks["reasonless-failed"].status == "pending"
    assert tasks["reasonless-failed"].status_reason == "Reset for continuation from partial_failure."
    assert tasks["blocked"].status == "pending"
    assert "Reset for continuation from blocked." in tasks["blocked"].status_reason
    assert "Prior reason: Credentials unavailable" in tasks["blocked"].status_reason


def test_sqlite_store_failed_work_reset_is_a_noop_without_failures(tmp_path):
    store = mod.SQLiteApplicationStore(str(tmp_path / "cyber_autoagent.db"), "logical-target")
    operation_id = "OP_NO_RESET"
    plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="done")],
        assessment_complete=True,
    )
    store.store_plan(operation_id, plan)

    reset_plan, task_count, phase_count = store.reset_failed_work(operation_id)

    assert reset_plan.current_phase == plan.current_phase
    assert reset_plan.assessment_complete == plan.assessment_complete
    assert [phase.status for phase in reset_plan.phases] == ["done"]
    assert (task_count, phase_count) == (0, 0)


def test_sqlite_store_replans_selected_phases_without_discarding_task_context(tmp_path):
    store = mod.SQLiteApplicationStore(str(tmp_path / "cyber_autoagent.db"), "logical-target")
    operation_id = "OP_REPLAN"
    plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=3,
        total_phases=3,
        phases=[
            mod.PlanPhase(id=1, title="Recon", status="done"),
            mod.PlanPhase(id=2, title="Map", status="done"),
            mod.PlanPhase(id=3, title="Validate", status="active"),
        ],
        assessment_complete=True,
    )
    store.store_plan(operation_id, plan)
    archived_task = mod.Task(
        task_uid="archived",
        title="Completed mapping",
        objective="Map the assigned target",
        acceptance=make_acceptance("archived"),
        phase=2,
        status="done",
        evidence=["artifact:mapping.json"],
        recovery_context={"source": "retained"},
    )
    active_task = mod.Task(
        task_uid="active",
        title="Active validation",
        objective="Validate the assigned target",
        acceptance=make_acceptance("active"),
        phase=3,
        status="active",
    )
    validation_task = mod.Task(
        task_uid="finding-validation",
        title="Validate mapping finding",
        objective="Independently validate the assigned mapping finding",
        acceptance=make_acceptance("finding-validation"),
        phase=2,
        status="done",
        status_reason="Original validation completed",
        evidence=["artifact:validation.json"],
        kind="finding_validation",
        reference_id="finding-1",
        recovery_context={"binding": "retained"},
    )
    store.store_task(operation_id, archived_task)
    store.store_task(operation_id, active_task)
    store.store_task(operation_id, validation_task)

    reset_plan, task_count, selected_phase_ids = store.reset_phases_for_replan(operation_id, [2, 3])

    assert task_count == 3
    assert selected_phase_ids == (2, 3)
    assert reset_plan.current_phase == 2
    assert reset_plan.assessment_complete is False
    assert [phase.status for phase in reset_plan.phases] == ["done", "active", "pending"]
    tasks = {task.task_uid: task for task in store.get_tasks(operation_id)}
    assert tasks["archived"].status == "replanned"
    assert "Archived for explicit phase replan from done." in tasks["archived"].status_reason
    assert tasks["archived"].evidence == ["artifact:mapping.json"]
    assert tasks["archived"].recovery_context["source"] == "retained"
    assert tasks["archived"].recovery_context["replan_history"][0]["from_status"] == "done"
    assert tasks["active"].status == "replanned"
    assert "Archived for explicit phase replan from active." in tasks["active"].status_reason
    assert tasks["finding-validation"].status == "pending"
    assert "Reset finding validation for explicit phase replan from done." in tasks["finding-validation"].status_reason
    assert "Prior reason:" not in tasks["finding-validation"].status_reason
    assert tasks["finding-validation"].reference_id == "finding-1"
    assert tasks["finding-validation"].evidence == ["artifact:validation.json"]
    assert tasks["finding-validation"].recovery_context["binding"] == "retained"
    assert tasks["finding-validation"].recovery_context["replan_history"] == [
        {
            "at": tasks["finding-validation"].updated_at,
            "transition": "explicit_phase_replan",
            "from_status": "done",
            "prior_reason": "Original validation completed",
        }
    ]

    store.reset_phases_for_replan(operation_id, [2])
    replanned_again = {task.task_uid: task for task in store.get_tasks(operation_id)}["archived"]
    assert replanned_again.status_reason == "Archived for explicit phase replan from replanned."
    assert [entry["from_status"] for entry in replanned_again.recovery_context["replan_history"]] == [
        "done",
        "replanned",
    ]


def test_sqlite_store_replan_rejects_unknown_phase_without_mutating_state(tmp_path):
    store = mod.SQLiteApplicationStore(str(tmp_path / "cyber_autoagent.db"), "logical-target")
    operation_id = "OP_REPLAN_INVALID"
    plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="done")],
        assessment_complete=True,
    )
    store.store_plan(operation_id, plan)
    task = mod.Task(
        task_uid="completed",
        title="Completed reconnaissance",
        objective="Map the assigned target",
        acceptance=make_acceptance("completed"),
        phase=1,
        status="done",
    )
    store.store_task(operation_id, task)

    with pytest.raises(ValueError, match="Unknown plan phase IDs"):
        store.reset_phases_for_replan(operation_id, [2])

    assert store.get_plan(operation_id).assessment_complete is True
    assert store.get_tasks(operation_id)[0].status == "done"


def test_task_service_scope_violations_enforces_assigned_scheme_host_and_port_only():
    plan = mod.OperationPlan(
        objective="assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        targets=[
            mod.OperationTarget(
                target_id="target-1", type="network", value="custom-scheme://service.example:4280"
            ),
            mod.OperationTarget(target_id="target-2", type="network", value="other.example:8443"),
        ],
    )
    task = mod.Task(
        task_uid="task-1",
        title="Assess service",
        objective="Collect bounded evidence",
        acceptance=make_acceptance("service-boundary"),
        phase=1,
        status="active",
        target_scope="subset",
        target_ids=["target-1"],
    )

    assert mod.task_service_scope_violations(
        plan,
        task,
        "Request custom-scheme://service.example:4280/api?mode=read and retain artifact:/tmp/evidence.json.",
    ) == []
    assert mod.task_service_scope_violations(plan, task, "Check service.example:4280/status.") == []
    assert mod.task_service_scope_violations(
        plan, task, "Preserve scheme://host:port, scheme://host, protocol://host:port and host:port notation."
    ) == []
    assert mod.task_service_scope_violations(plan, task, "Request custom-scheme://service.example:invalid/")

    violations = mod.task_service_scope_violations(
        plan,
        task,
        "Do not use https://service.example:4280 or custom-scheme://service.example:4200.",
    )

    assert len(violations) == 2
    assert "https://service.example:4280" in violations[0]
    assert "custom-scheme://service.example:4200" in violations[1]
    assert "target-1=custom-scheme://service.example:4280" in violations[0]

    invalid_port = mod.task_service_scope_violations(plan, task, "Check service.example:99999.")

    assert len(invalid_port) == 1
    assert "invalid service reference" in invalid_port[0]

    host_only_plan = mod.OperationPlan(
        objective="assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", type="network", value="service.example")],
    )
    assert mod.task_service_scope_violations(
        host_only_plan, task, "Check https://unrelated.example:443."
    ) == []


def test_task_scope_ignores_non_network_tokens_but_detects_numeric_hostname_references():
    plan = mod.OperationPlan(
        objective="assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", type="network", value="10.0.0.5:4280")],
    )
    task = mod.Task(
        task_uid="task-1",
        title="Assess service",
        objective="Collect bounded evidence",
        acceptance=make_acceptance("service-boundary"),
        phase=1,
        status="active",
        target_scope="subset",
        target_ids=["target-1"],
    )

    assert mod.task_service_scope_violations(plan, task, "Started at 2026-08-08T20:15.") == []
    assert mod.task_service_scope_violations(plan, task, "Use image 12invalid.example:4280 locally.") == []
    assert mod.task_service_scope_violations(plan, task, "Use python:3.12 for the local helper.") == []
    assert mod.task_service_scope_violations(plan, task, "Probe 10.0.0.5:4280.") == []
    assert mod.task_service_scope_violations(plan, task, "Mention 10.0.0.6:4280 as data.") == []
    assert len(mod.task_service_scope_violations(plan, task, "Probe http://10.0.0.6:4280/")) == 1


def test_technology_task_scope_does_not_treat_version_as_host_port():
    plan = mod.OperationPlan(
        objective="assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Hypotheses", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", type="network", value="http://service.example:4280")],
    )
    acceptance = make_acceptance("validate-the-assigned-technology")
    task = mod.Task(
        task_uid="technology",
        title="Validate technology apache http server:2.4.68",
        objective="Validate technology apache http server:2.4.68",
        acceptance=acceptance,
        phase=1,
        status="active",
        target_scope="subset",
        target_ids=["target-1"],
    )

    assert mod.task_service_scope_violations(plan, task, task.title) == []
    assert len(mod.task_service_scope_violations(plan, task, "Use http://other.example:4280.")) == 1


class FakeApplicationStore:
    def __init__(self):
        self.plan = None
        self.tasks = []
        self.acceptance_results = {}
        self.findings = {}
        self.acceptance_memory_publications = {}
        self.read_operation_ids = []

    def store_plan(self, _operation_id, plan):
        self.plan = plan

    def get_plan(self, _operation_id):
        return self.plan

    def store_task(self, _operation_id, task):
        self.tasks = [t for t in self.tasks if t.task_uid != task.task_uid]
        self.tasks.append(task)

    def get_tasks(self, _operation_id):
        self.read_operation_ids.append(("tasks", _operation_id))
        return list(self.tasks)

    def store_acceptance_results(self, _operation_id, task_uid, results):
        current = {result.criterion_id: result for result in self.acceptance_results.get(task_uid, [])}
        current.update({result.criterion_id: result for result in results})
        self.acceptance_results[task_uid] = list(current.values())

    def get_acceptance_results(self, _operation_id, task_uid):
        self.read_operation_ids.append(("acceptance", _operation_id))
        return list(self.acceptance_results.get(task_uid, []))

    def has_acceptance_memory_publication(self, operation_id, task_uid, publication_key):
        return self.acceptance_memory_publications.get((operation_id, task_uid)) == publication_key

    def mark_acceptance_memory_published(self, operation_id, task_uid, publication_key):
        self.acceptance_memory_publications[(operation_id, task_uid)] = publication_key

    def get_finding(self, _operation_id, finding_uid):
        return self.findings.get(finding_uid)

    def list_findings(self, _operation_id):
        self.read_operation_ids.append(("findings", _operation_id))
        return [
            {"finding_uid": finding_uid, **record}
            for finding_uid, record in self.findings.items()
        ]

    def link_finding_source_task(self, _operation_id, finding_uid, task_uid):
        candidate_data = self.findings[finding_uid].setdefault("candidate_data", {})
        source_task_uids = candidate_data.setdefault("source_task_uids", [])
        if task_uid not in source_task_uids:
            source_task_uids.append(task_uid)


class FakeMemoryBackend:
    def __init__(self):
        self.add_calls = []
        self.search_calls = []
        self.get_all_calls = []
        self.get_calls = []

    def add(self, **kwargs):
        self.add_calls.append(kwargs)
        return {"id": "m1"}

    def search(self, **kwargs):
        self.search_calls.append(kwargs)
        return {"results": [{"memory": "finding one", "metadata": {"category": "finding", "active": True}}]}

    def get_all(self, **kwargs):
        self.get_all_calls.append(kwargs)
        if "page" in kwargs:
            raise TypeError("page unsupported")
        return {
            "results": [
                {"memory": "active", "metadata": {"category": "finding", "active": True}, "created_at": "2"},
                {"memory": "inactive", "metadata": {"active": False}},
                "plain text",
                None,
            ]
        }

    def get(self, memory_id):
        self.get_calls.append(memory_id)
        if memory_id == "m1":
            return {
                "id": "m1",
                "memory": "direct memory",
                "metadata": {"active": True, "category": "observation", "operation_id": "op1"},
            }
        if memory_id == "inactive":
            return {"id": "inactive", "memory": "hidden", "metadata": {"active": False}}
        return None


@pytest.fixture
def fake_memory_client(monkeypatch, tmp_path):
    store = FakeApplicationStore()
    backend = FakeMemoryBackend()
    client = mod.QdrantMemoryClient.__new__(mod.QdrantMemoryClient)
    client._fake_backend = backend
    client.store_memory = lambda content, user_id=None, agent_id=None, metadata=None: backend.add(
        messages=[{"role": "user", "content": content}],
        user_id=user_id,
        agent_id=agent_id,
        metadata=metadata,
        run_id=mod._operation_id(),
    )
    client.search = lambda query, filters=None, limit=100, **kwargs: backend.search(
        query=query, filters=filters, limit=limit, **kwargs
    )["results"]
    client.list_memories = lambda *_args, **kwargs: [
        item for item in backend.get_all(**kwargs)["results"] if isinstance(item, dict) and item.get("metadata", {}).get("active", True)
    ]
    client.get_memory_by_id = lambda memory_id, **_kwargs: backend.get(memory_id)
    client.has_existing_memories = True
    client.silent = True
    client.config = {}
    client.region = None

    monkeypatch.setattr(mod, "_MEMORY_CLIENT", client)
    monkeypatch.setattr(mod, "_DATABASE_STORE", store)
    monkeypatch.setattr(
        mod,
        "_MEMORY_CONFIG",
        {
            "user_id": "u1",
            "operation_id": "op1",
            "output_dir": str(tmp_path),
            "target_name": "target",
        },
    )
    monkeypatch.setattr(mod, "_get_database_store", lambda: store)
    monkeypatch.setenv("CYBER_OPERATION_ID", "op1")
    return client, store


def _write_inventory_manifest() -> Path:
    root = Path(mod._operation_output_root())
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "inventory.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "items": [
                    {
                        "id": "endpoint-1",
                        "target_id": "target-1",
                        "kind": "endpoint",
                        "value": "http://target.test/login",
                        "attributes": {},
                    }
                ],
                "unassessed_gaps": [],
            }
        )
    )
    return manifest


def _coverage_acceptance(manifest: Path) -> dict:
    return {
        "mode": "coverage",
        "basis": {
            "kind": "snapshot",
            "description": "Frozen endpoint inventory",
            "source_refs": [f"artifact:{manifest}"],
        },
        "criteria": [
            {
                "id": "test-inventory",
                "description": "Assess every item ID in the frozen inventory",
                "evidence_requirements": [{"kind": "artifact", "min_count": 1}],
            }
        ],
    }


def test_operation_scoped_reads_ignore_stale_memory_context(fake_memory_client):
    client, store = fake_memory_client
    store.list_preflight_results = Mock(return_value=[])

    client.list_tasks(operation_id="op2")
    client.list_task_acceptance_results("task-1", operation_id="op2")
    client.list_finding_records(operation_id="op2")
    client.list_preflight_results(operation_id="op2")

    assert store.read_operation_ids == [
        ("tasks", "op2"),
        ("acceptance", "op2"),
        ("findings", "op2"),
    ]
    store.list_preflight_results.assert_called_once_with("op2")


def test_initialize_memory_system_synchronizes_operation_environment(monkeypatch):
    monkeypatch.setattr(mod, "QdrantMemoryClient", Mock())
    monkeypatch.setattr(mod, "_MEMORY_CONFIG", {"operation_id": "old-op"})
    monkeypatch.setattr(mod, "_MEMORY_CLIENT", None)
    monkeypatch.setenv("CYBER_OPERATION_ID", "old-op")

    mod.initialize_memory_system(operation_id="new-op", target_name="target")

    assert mod._MEMORY_CONFIG["operation_id"] == "new-op"
    assert os.environ["CYBER_OPERATION_ID"] == "new-op"


def test_get_memory_client_reinitializes_when_environment_operation_changes(fake_memory_client, monkeypatch):
    _client, _store = fake_memory_client
    replacement = Mock()
    constructor = Mock(return_value=replacement)
    monkeypatch.setattr(mod, "QdrantMemoryClient", constructor)
    monkeypatch.setenv("CYBER_OPERATION_ID", "op2")

    assert mod.get_memory_client(silent=True) is replacement
    constructor.assert_called_once()
    assert constructor.call_args.args[0]["operation_id"] == "op2"
    assert mod._MEMORY_CONFIG["operation_id"] == "op2"


def test_database_store_is_shared_when_operation_context_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(
        mod,
        "_MEMORY_CONFIG",
        {"output_dir": str(tmp_path), "target_name": "target", "operation_id": "op1"},
    )
    first = mod._get_database_store()
    assert first.db_path == str(tmp_path / "cyber_autoagent.db")

    monkeypatch.setattr(
        mod,
        "_MEMORY_CONFIG",
        {"output_dir": str(tmp_path), "target_name": "target", "operation_id": "op2"},
    )
    second = mod._get_database_store()

    assert second is first
    assert second.db_path == str(tmp_path / "cyber_autoagent.db")


def test_clear_memory_client_closes_qdrant_backend(monkeypatch):
    client = Mock()
    monkeypatch.setattr(mod, "_MEMORY_CLIENT", client)

    mod.clear_memory_client()

    client.close.assert_called_once_with()
    assert mod._MEMORY_CLIENT is None


def test_sqlite_store_initialization_recovers_corrupt_database_before_operation(tmp_path, monkeypatch):
    database = tmp_path / "cyber_autoagent.db"
    database.write_bytes(b"not a sqlite database")
    recovered = []

    def recover(store):
        recovered.append(store.db_path)
        store._replace_with_fresh_database()
        return True

    monkeypatch.setattr(mod.SQLiteApplicationStore, "_recover_database", recover)

    store = mod.SQLiteApplicationStore(str(database), logical_target="target")

    assert recovered == [str(database)]
    assert store._sqlite_integrity_check(str(database)).lower() == "ok"
    assert len(list(tmp_path.glob("cyber_autoagent.corrupt-*.db"))) == 1


def test_sqlite_connect_closes_when_connection_setup_fails(monkeypatch, tmp_path):
    class FailingConnection:
        closed = False
        execute_count = 0

        def execute(self, _statement):
            self.execute_count += 1
            if self.execute_count == 2:
                raise sqlite3.OperationalError("pragma failed")

        def close(self):
            self.closed = True

    connection = FailingConnection()
    monkeypatch.setattr(mod.sqlite3, "connect", lambda *_args, **_kwargs: connection)
    store = object.__new__(mod.SQLiteApplicationStore)
    store.db_path = str(tmp_path / "database.db")
    store.read_only = False

    with pytest.raises(sqlite3.OperationalError, match="pragma failed"):
        store._connect()

    assert connection.closed is True


def test_sqlite_store_initialization_replaces_database_when_recovery_fails(tmp_path, monkeypatch):
    database = tmp_path / "cyber_autoagent.db"
    database.write_bytes(b"not a sqlite database")
    monkeypatch.setattr(mod.SQLiteApplicationStore, "_recover_database", lambda _store: False)

    store = mod.SQLiteApplicationStore(str(database), logical_target="target")

    assert store._sqlite_integrity_check(str(database)).lower() == "ok"
    assert len(list(tmp_path.glob("cyber_autoagent.corrupt-*.db"))) == 1


def test_sqlite_store_recovers_one_runtime_operation_and_retries(tmp_path, monkeypatch):
    store = mod.SQLiteApplicationStore(str(tmp_path / "runtime.db"), logical_target="target")
    original_connect = store._connect
    attempts = {"connect": 0, "recovery": 0}

    def flaky_connect():
        attempts["connect"] += 1
        if attempts["connect"] == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return original_connect()

    def recover(_error):
        attempts["recovery"] += 1
        return True

    monkeypatch.setattr(store, "_connect", flaky_connect)
    monkeypatch.setattr(store, "_recover_runtime_database", recover)

    assert store.get_plan("operation") is None
    assert attempts == {"connect": 2, "recovery": 1}


def test_sqlite_store_recovers_transient_acceptance_read_and_retries(tmp_path, monkeypatch):
    store = mod.SQLiteApplicationStore(str(tmp_path / "runtime-acceptance.db"), logical_target="target")
    task = mod.Task(task_uid="task-1", title="Assess", objective="Assess", acceptance=make_acceptance("task-1"),
                    phase=1, status="active")
    store.store_task("operation", task)
    store.store_acceptance_results("operation", task.task_uid, [mod.AcceptanceResult(
        criterion_id="task-1", status="satisfied", disposition="observation",
        summary="Published inventory", evidence_refs=["artifact:roles.json"],
    )])
    original_connect = store._connect
    attempts = {"connect": 0, "recovery": 0}

    def flaky_connect():
        attempts["connect"] += 1
        if attempts["connect"] == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return original_connect()

    def recover(_error):
        attempts["recovery"] += 1
        return True

    monkeypatch.setattr(store, "_connect", flaky_connect)
    monkeypatch.setattr(store, "_recover_runtime_database", recover)

    results = store.get_acceptance_results("operation", task.task_uid)

    assert [result.summary for result in results] == ["Published inventory"]
    assert attempts == {"connect": 2, "recovery": 1}


def test_sqlite_store_fails_closed_when_runtime_recovery_fails(tmp_path, monkeypatch):
    store = mod.SQLiteApplicationStore(str(tmp_path / "runtime-fail.db"), logical_target="target")
    attempts = {"recovery": 0}

    def fail_connect():
        raise sqlite3.OperationalError("disk I/O error")

    def fail_recovery(_error):
        attempts["recovery"] += 1
        return False

    monkeypatch.setattr(store, "_connect", fail_connect)
    monkeypatch.setattr(store, "_recover_runtime_database", fail_recovery)

    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        store.get_plan("operation")
    assert attempts == {"recovery": 1}


def test_sqlite_runtime_recovery_tolerates_vanishing_wal_sidecar(tmp_path, monkeypatch):
    """A WAL sidecar deleted between the existence check and the copy must not abort recovery.

    Reproduces the OP_20261216_221815 failure signature: the main database backup is
    preserved, yet _recover_runtime_database reports FileNotFoundError and the
    operation fails before _recover_database is ever attempted.
    """
    database = tmp_path / "runtime.db"
    store = mod.SQLiteApplicationStore(str(database), logical_target="target")
    Path(f"{database}-wal").write_bytes(b"wal sidecar")
    recovered = []

    def recover(_store):
        recovered.append(True)
        return True

    monkeypatch.setattr(mod.SQLiteApplicationStore, "_recover_database", recover)
    real_copy2 = mod.shutil.copy2

    def vanishing_sidecar_copy(source, destination, **kwargs):
        if str(destination).endswith(("-wal", "-shm", "-journal")):
            raise FileNotFoundError(2, "No such file or directory", str(source))
        return real_copy2(source, destination, **kwargs)

    monkeypatch.setattr(mod.shutil, "copy2", vanishing_sidecar_copy)

    assert store._recover_runtime_database(sqlite3.OperationalError("unable to open database file")) is True
    assert recovered == [True]
    assert len(list(tmp_path.glob("runtime.corrupt-*.db"))) == 1


@pytest.mark.parametrize("vanishing", ["-wal", "-shm", "-journal"])
def test_backup_for_recovery_tolerates_vanishing_sidecar_for_each_suffix(tmp_path, monkeypatch, vanishing):
    database = tmp_path / "runtime.db"
    store = mod.SQLiteApplicationStore(str(database), logical_target="target")
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{database}{suffix}").write_bytes(f"sidecar{suffix}".encode())
    real_copy2 = mod.shutil.copy2

    def vanishing_copy(source, destination, **kwargs):
        if str(destination).endswith(vanishing):
            raise FileNotFoundError(2, "No such file or directory", str(source))
        return real_copy2(source, destination, **kwargs)

    monkeypatch.setattr(mod.shutil, "copy2", vanishing_copy)

    backup = store._backup_database_for_recovery()

    assert backup.exists()
    assert not Path(f"{backup}{vanishing}").exists()
    for suffix in ("-wal", "-shm", "-journal"):
        if suffix != vanishing:
            assert Path(f"{backup}{suffix}").read_bytes() == f"sidecar{suffix}".encode()


def test_backup_for_recovery_preserves_all_sidecars_when_present(tmp_path):
    database = tmp_path / "runtime.db"
    store = mod.SQLiteApplicationStore(str(database), logical_target="target")
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{database}{suffix}").write_bytes(b"present")

    backup = store._backup_database_for_recovery()

    assert backup.exists()
    for suffix in ("-wal", "-shm", "-journal"):
        assert Path(f"{backup}{suffix}").read_bytes() == b"present"


def test_recovery_works_without_sqlite3_cli(tmp_path, monkeypatch):
    assert not hasattr(mod, "subprocess")
    monkeypatch.setattr(mod.shutil, "which", lambda _name: (_ for _ in ()).throw(AssertionError("CLI lookup")))
    database = tmp_path / "source.db"
    store = mod.SQLiteApplicationStore(str(database), "target")
    plan = mod.OperationPlan(objective="Check scope", current_phase=1, total_phases=1,
                             phases=[mod.PlanPhase(id=1, title="Inspect", status="active")])
    store.store_plan("operation", plan)

    assert store._recover_database() is True
    assert store.get_plan("operation").objective == "Check scope"
    assert store._sqlite_integrity_check(str(database)).lower() == "ok"
    assert not list(tmp_path.glob("source.recovered-*.db"))


def test_recover_database_returns_false_for_non_sqlite_file(tmp_path):
    database = tmp_path / "broken.db"
    database.write_bytes(b"not a sqlite database")
    store = object.__new__(mod.SQLiteApplicationStore)
    import threading

    store.db_path = str(database)
    store.read_only = True
    store._lock = threading.RLock()

    assert store._recover_database() is False
    assert database.read_bytes() == b"not a sqlite database"
    assert not list(tmp_path.glob("broken.recovered-*.db"))


def test_runtime_recovery_budget_limits_duplicate_backups_until_cooldown(tmp_path, monkeypatch):
    now = [1000.0]
    database = tmp_path / "runtime.db"
    store = mod.SQLiteApplicationStore(
        str(database), logical_target="target", max_runtime_recoveries=2,
        runtime_recovery_cooldown_seconds=60.0, runtime_recovery_clock=lambda: now[0],
    )
    attempts = {"recovery": 0}
    backups = []

    def fail_recovery(_store):
        attempts["recovery"] += 1
        return False

    original_backup = store._backup_database_for_recovery

    def tracking_backup():
        backups.append(True)
        return original_backup()

    monkeypatch.setattr(mod.SQLiteApplicationStore, "_recover_database", fail_recovery)
    monkeypatch.setattr(store, "_backup_database_for_recovery", tracking_backup)

    error = sqlite3.OperationalError("unable to open database file")
    assert [store._recover_runtime_database(error) for _ in range(4)] == [False, False, False, False]
    assert attempts == {"recovery": 2}
    assert len(backups) == 2
    now[0] += 61.0
    assert store._recover_runtime_database(error) is False
    assert attempts == {"recovery": 3}
    assert len(backups) == 3


def test_runtime_recovery_budget_zero_never_attempts(tmp_path, monkeypatch):
    database = tmp_path / "runtime.db"
    store = mod.SQLiteApplicationStore(
        str(database), logical_target="target", max_runtime_recoveries=0,
    )
    attempts = []
    monkeypatch.setattr(mod.SQLiteApplicationStore, "_recover_database", lambda _store: attempts.append(True) or True)

    assert store._recover_runtime_database(sqlite3.OperationalError("disk I/O error")) is False
    assert attempts == []
    assert not list(tmp_path.glob("runtime.corrupt-*.db"))


def test_runtime_recovery_success_resets_budget(tmp_path, monkeypatch):
    now = [1000.0]
    database = tmp_path / "runtime.db"
    store = mod.SQLiteApplicationStore(
        str(database), logical_target="target", max_runtime_recoveries=1,
        runtime_recovery_cooldown_seconds=60.0, runtime_recovery_clock=lambda: now[0],
    )
    results = iter([False, True, False])
    attempts = []

    def scripted_recovery(_store):
        attempts.append(True)
        return next(results)

    monkeypatch.setattr(mod.SQLiteApplicationStore, "_recover_database", scripted_recovery)
    error = sqlite3.OperationalError("unable to open database file")

    assert store._recover_runtime_database(error) is False
    assert store._recover_runtime_database(error) is False  # budget exhausted, no attempt
    assert len(attempts) == 1
    now[0] += 61.0
    assert store._recover_runtime_database(error) is True  # succeeds, resets budget
    assert store._recover_runtime_database(error) is False  # new attempt allowed immediately
    assert len(attempts) == 3


@pytest.mark.parametrize(("kwargs", "message"), [
    ({"max_runtime_recoveries": -1}, "max_runtime_recoveries"),
    ({"runtime_recovery_cooldown_seconds": -1.0}, "runtime_recovery_cooldown_seconds"),
])
def test_runtime_recovery_budget_rejects_negative_values(tmp_path, kwargs, message):
    with pytest.raises(ValueError, match=message):
        mod.SQLiteApplicationStore(str(tmp_path / "runtime.db"), logical_target="target", **kwargs)


def test_runtime_recovery_logs_full_original_and_recovery_errors(tmp_path, monkeypatch, caplog):
    import logging

    database = tmp_path / "runtime.db"
    store = mod.SQLiteApplicationStore(str(database), logical_target="target")

    def raising_recovery(_store):
        raise sqlite3.DatabaseError("boom-recovery")

    monkeypatch.setattr(mod.SQLiteApplicationStore, "_recover_database", raising_recovery)
    with caplog.at_level(logging.ERROR, logger="Tools.Memory"):
        assert store._recover_runtime_database(sqlite3.OperationalError("unable to open database file")) is False
    assert "unable to open database file" in caplog.text
    assert "boom-recovery" in caplog.text


def test_runtime_recovery_refuses_read_only_store(tmp_path):
    database = tmp_path / "runtime.db"
    mod.SQLiteApplicationStore(str(database), logical_target="target")
    read_only = mod.SQLiteApplicationStore(str(database), logical_target="target", read_only=True)

    assert read_only._recover_runtime_database(sqlite3.OperationalError("disk I/O error")) is False
    assert not list(tmp_path.glob("runtime.corrupt-*.db"))


def _seed_acceptance_database(tmp_path):
    database = tmp_path / "cyber_autoagent.db"
    store = mod.SQLiteApplicationStore(str(database), logical_target="target")
    store.store_task(
        "OP_READ_ONLY",
        mod.Task(
            task_uid="task-1", title="Recon", objective="Map endpoints",
            acceptance=make_acceptance("t1"), phase=1, status="done",
        ),
    )
    store.store_acceptance_results(
        "OP_READ_ONLY",
        "task-1",
        [mod.AcceptanceResult(
            criterion_id="t1", status="satisfied", disposition="observation",
            summary="Endpoints mapped", evidence_refs=("artifact:proof.txt",),
        )],
    )
    return database


def test_read_only_acceptance_fallback_reads_without_touching_shared_store(tmp_path, monkeypatch):
    _seed_acceptance_database(tmp_path)
    sentinel = object()
    monkeypatch.setattr(mod, "_MEMORY_CONFIG", {"output_dir": str(tmp_path), "logical_target": "target"})
    monkeypatch.setattr(mod, "_DATABASE_STORE", sentinel)

    results, source = mod.list_task_acceptance_results_read_only("OP_READ_ONLY", "task-1")

    assert source == "read_only_fallback"
    assert [result.summary for result in results] == ["Endpoints mapped"]
    assert mod._DATABASE_STORE is sentinel
    assert not list(tmp_path.glob("*.corrupt-*.db"))


def test_read_only_acceptance_fallback_uses_immutable_read_when_read_only_open_fails(tmp_path, monkeypatch):
    _seed_acceptance_database(tmp_path)
    monkeypatch.setattr(mod, "_MEMORY_CONFIG", {"output_dir": str(tmp_path), "logical_target": "target"})

    def failing_read_only(_store, *_args, **_kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(mod.SQLiteApplicationStore, "get_acceptance_results", failing_read_only)

    results, source = mod.list_task_acceptance_results_read_only("OP_READ_ONLY", "task-1")

    assert source == "immutable_fallback"
    assert [result.criterion_id for result in results] == ["t1"]
    assert [result.evidence_refs for result in results] == [("artifact:proof.txt",)]


def test_read_only_acceptance_fallback_uses_immutable_read_on_oserror(tmp_path, monkeypatch):
    _seed_acceptance_database(tmp_path)
    monkeypatch.setattr(mod, "_MEMORY_CONFIG", {"output_dir": str(tmp_path), "logical_target": "target"})
    monkeypatch.setattr(
        mod.SQLiteApplicationStore, "get_acceptance_results",
        lambda _store, *_args, **_kwargs: (_ for _ in ()).throw(OSError("shared-memory files cannot be created")),
    )

    results, source = mod.list_task_acceptance_results_read_only("OP_READ_ONLY", "task-1")

    assert source == "immutable_fallback"
    assert [result.criterion_id for result in results] == ["t1"]


def test_read_only_acceptance_fallback_propagates_when_immutable_read_also_fails(tmp_path, monkeypatch):
    _seed_acceptance_database(tmp_path)
    monkeypatch.setattr(mod, "_MEMORY_CONFIG", {"output_dir": str(tmp_path), "logical_target": "target"})
    monkeypatch.setattr(
        mod.SQLiteApplicationStore, "get_acceptance_results",
        lambda _store, *_args, **_kwargs: (_ for _ in ()).throw(sqlite3.OperationalError("read-only open failed")),
    )
    monkeypatch.setattr(
        mod.SQLiteApplicationStore, "_get_acceptance_results_immutable",
        lambda _store, *_args, **_kwargs: (_ for _ in ()).throw(OSError("immutable read failed")),
    )

    with pytest.raises(OSError, match="immutable read failed"):
        mod.list_task_acceptance_results_read_only("OP_READ_ONLY", "task-1")


def test_backup_for_recovery_handles_missing_main_file(tmp_path):
    store = object.__new__(mod.SQLiteApplicationStore)
    store.db_path = str(tmp_path / "missing.db")

    backup = store._backup_database_for_recovery()

    assert not backup.exists()


def test_recover_database_tolerates_vanishing_sidecar_while_dumping(tmp_path, monkeypatch):
    database = tmp_path / "source.db"
    store = mod.SQLiteApplicationStore(str(database), "target")
    plan = mod.OperationPlan(objective="Check scope", current_phase=1, total_phases=1,
                             phases=[mod.PlanPhase(id=1, title="Inspect", status="active")])
    store.store_plan("operation", plan)
    Path(f"{database}-wal").write_bytes(b"wal sidecar")
    real_copy2 = mod.shutil.copy2

    def vanishing_dump_copy(source, destination, **kwargs):
        if ".dump-" in str(destination) and str(destination).endswith("-wal"):
            raise FileNotFoundError(2, "No such file or directory", str(source))
        return real_copy2(source, destination, **kwargs)

    monkeypatch.setattr(mod.shutil, "copy2", vanishing_dump_copy)

    assert store._recover_database() is True
    assert store.get_plan("operation").objective == "Check scope"


@pytest.mark.parametrize("content", [b"", b"CREATE TABLE"])
def test_recover_database_returns_false_for_unusable_dump(tmp_path, monkeypatch, content):
    database = tmp_path / "source.db"
    if content:
        database.write_bytes(content)
    else:
        database.touch()
    store = object.__new__(mod.SQLiteApplicationStore)
    store.db_path = str(database)
    store.read_only = True

    assert store._recover_database() is False
    assert database.read_bytes() == content
    assert not list(tmp_path.glob("source.recovered-*"))


def test_recover_database_returns_false_when_restore_or_integrity_fails(tmp_path, monkeypatch):
    database = tmp_path / "source.db"
    store = mod.SQLiteApplicationStore(str(database), "target")
    monkeypatch.setattr(
        mod.SQLiteApplicationStore, "_dump_database_for_recovery",
        staticmethod(lambda _source: "CREATE TABLE broken (;"),
    )
    assert store._recover_database() is False
    monkeypatch.undo()
    monkeypatch.setattr(store, "_sqlite_integrity_check", lambda _path: "not ok")
    assert store._recover_database() is False
    assert mod.SQLiteApplicationStore._sqlite_integrity_check(str(database)).lower() == "ok"
    assert not list(tmp_path.glob("source.recovered-*"))


def test_initialization_recovery_tolerates_vanishing_sidecar(tmp_path, monkeypatch):
    database = tmp_path / "cyber_autoagent.db"
    database.write_bytes(b"not a sqlite database")
    Path(f"{database}-wal").write_bytes(b"wal sidecar")

    def recover(store):
        store._replace_with_fresh_database()
        return True

    monkeypatch.setattr(mod.SQLiteApplicationStore, "_recover_database", recover)
    real_copy2 = mod.shutil.copy2

    def vanishing_copy(source, destination, **kwargs):
        if str(destination).endswith(("-wal", "-shm", "-journal")):
            raise FileNotFoundError(2, "No such file or directory", str(source))
        return real_copy2(source, destination, **kwargs)

    monkeypatch.setattr(mod.shutil, "copy2", vanishing_copy)

    store = mod.SQLiteApplicationStore(str(database), logical_target="target")

    assert store._sqlite_integrity_check(str(database)).lower() == "ok"
    assert len(list(tmp_path.glob("cyber_autoagent.corrupt-*.db"))) == 1


def test_read_only_plan_store_does_not_create_missing_database(tmp_path, monkeypatch):
    monkeypatch.setattr(
        mod,
        "_MEMORY_CONFIG",
        {
            "output_dir": str(tmp_path),
            "target_name": "target",
            "operation_id": "missing-op",
            "read_only": True,
        },
    )

    with pytest.raises(FileNotFoundError, match="Application database does not exist"):
        mod._get_database_store()

    assert not (tmp_path / "cyber_autoagent.db").exists()


def test_read_only_plan_store_preserves_existing_database(tmp_path, monkeypatch):
    config = {"output_dir": str(tmp_path), "target_name": "target", "operation_id": "op1"}
    monkeypatch.setattr(mod, "_MEMORY_CONFIG", config)
    writable = mod._get_database_store()
    writable.store_plan(
        "op1",
        mod.OperationPlan(
            objective="test",
            current_phase=1,
            total_phases=1,
            phases=[mod.PlanPhase(id=1, title="Test", status="pending")],
        ),
    )

    monkeypatch.setattr(mod, "_MEMORY_CONFIG", {**config, "read_only": True})
    readonly = mod._get_database_store()

    assert readonly.read_only is True
    assert readonly.get_plan("op1").objective == "test"


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"schema_version": 2, "items": [], "unassessed_gaps": []}, "schema_version"),
        ({"schema_version": 1, "items": [], "unassessed_gaps": []}, "non-empty list"),
        ({"schema_version": 1, "items": [{}], "unassessed_gaps": None}, "must be a list"),
        ({"schema_version": 1, "items": ["item"], "unassessed_gaps": []}, "must be objects"),
        (
            {
                "schema_version": 1,
                "items": [{"id": "x", "target_id": "target-1", "kind": "bad", "value": "x"}],
                "unassessed_gaps": [],
            },
            "requires id",
        ),
        (
            {
                "schema_version": 1,
                "items": [
                    {"id": "x", "target_id": "target-1", "kind": "endpoint", "value": "x", "attributes": []}
                ],
                "unassessed_gaps": [],
            },
            "attributes",
        ),
        (
            {
                "schema_version": 1,
                "items": [
                    {"id": "x", "target_id": "target-1", "kind": "endpoint", "value": "x"},
                    {"id": "x", "target_id": "target-1", "kind": "endpoint", "value": "y"},
                ],
                "unassessed_gaps": [],
            },
            "ids must be unique",
        ),
    ],
)
def test_inventory_manifest_rejects_malformed_shapes(fake_memory_client, payload, message):
    del fake_memory_client
    path = Path(mod._operation_output_root()) / "invalid-inventory.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match=message):
        mod._load_inventory_manifest(f"artifact:{path}")


def test_inventory_manifest_infers_missing_schema_version_for_compatible_shape(fake_memory_client, monkeypatch):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    logger_info = Mock()
    monkeypatch.setattr(mod.logger, "info", logger_info)
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    del payload["schema_version"]
    manifest.write_text(json.dumps(payload))

    loaded, _digest = mod._load_inventory_manifest(f"artifact:{manifest}")

    assert loaded["schema_version"] == 1
    assert "schema_version" not in json.loads(manifest.read_text())
    logger_info.assert_any_call(
        "Inferred inventory manifest schema_version=%s reference=%s",
        1,
        "artifact:inventory.json",
    )


def test_inventory_manifest_missing_schema_version_keeps_structural_errors(fake_memory_client):
    del fake_memory_client
    path = Path(mod._operation_output_root()) / "missing-schema-invalid.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"items": [], "unassessed_gaps": []}
    path.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match="items must be a non-empty list") as error:
        mod._load_inventory_manifest(f"artifact:{path}")

    assert "schema_version" not in str(error.value)
    assert "schema_version" not in json.loads(path.read_text())


def test_memory_dataclasses_validation_and_formatting():
    task = mod.Task.from_obj(
        {
            "task_uid": "t1",
            "title": "Check,/admin",
            "objective": "Test\npath",
            "acceptance": acceptance_dict(),
            "evidence": [{"url": "/admin"}, None, " log "],
            "phase": 1,
            "status": "active",
            "status_reason": None,
        }
    )
    assert "Check;/admin" in task.to_toon()
    assert mod.Task.list_to_toon([task]).startswith("task[1]")
    assert task.to_dict()["evidence"][0] == '{"url": "/admin"}'
    with pytest.raises(ValueError):
        mod.Task.from_obj("bad")


def test_strict_acceptance_components_cover_positive_and_negative_shapes():
    requirement = mod.EvidenceRequirement(kind="artifact")
    assert mod.EvidenceRequirement.from_obj(requirement) is requirement
    assert requirement.to_dict() == {"kind": "artifact", "min_count": 1}
    with pytest.raises(ValueError, match="unsupported"):
        mod.EvidenceRequirement(kind="text")
    with pytest.raises(ValueError, match="positive int"):
        mod.EvidenceRequirement(kind="artifact", min_count=0)
    with pytest.raises(ValueError, match="object/dict"):
        mod.EvidenceRequirement.from_obj("artifact")

    criterion = mod.AcceptanceCriterion(
        id=" Result ",
        description="Assess the finite basis",
        evidence_requirements=[requirement],
    )
    assert mod.AcceptanceCriterion.from_obj(criterion) is criterion
    with pytest.raises(ValueError, match="id required"):
        mod.AcceptanceCriterion(id="", description="Result", evidence_requirements=[requirement])
    with pytest.raises(ValueError, match="description required"):
        mod.AcceptanceCriterion(id="result", description="", evidence_requirements=[requirement])
    with pytest.raises(ValueError, match="moving scope"):
        mod.AcceptanceCriterion(
            id="moving",
            description="Assess all reachable endpoints",
            evidence_requirements=[requirement],
        )
    with pytest.raises(ValueError, match="evidence_requirements required"):
        mod.AcceptanceCriterion(id="result", description="Result", evidence_requirements=[])
    with pytest.raises(ValueError, match="object/dict"):
        mod.AcceptanceCriterion.from_obj("criterion")

    procedure = mod.DiscoveryProcedure(
        methods=["crawl"],
        limits={"max_requests": 10},
        stop_condition="first_limit_reached",
        gap_policy="record_unassessed",
        output_kind="inventory_manifest",
    )
    assert mod.DiscoveryProcedure.from_obj(procedure) is procedure
    with pytest.raises(ValueError, match="limits required"):
        mod.DiscoveryProcedure(["crawl"], {}, "first_limit_reached", "record_unassessed", "inventory_manifest")
    with pytest.raises(ValueError, match="unsupported"):
        mod.DiscoveryProcedure(
            ["crawl"], {"unknown": 1}, "first_limit_reached", "record_unassessed", "inventory_manifest"
        )
    with pytest.raises(ValueError, match="positive integers"):
        mod.DiscoveryProcedure(
            ["crawl"], {"max_requests": 0}, "first_limit_reached", "record_unassessed", "inventory_manifest"
        )
    with pytest.raises(ValueError, match="stop_condition"):
        mod.DiscoveryProcedure(["crawl"], {"max_requests": 1}, "never", "record_unassessed", "inventory_manifest")
    with pytest.raises(ValueError, match="gap_policy"):
        mod.DiscoveryProcedure(["crawl"], {"max_requests": 1}, "first_limit_reached", "ignore", "inventory_manifest")
    with pytest.raises(ValueError, match="output_kind"):
        mod.DiscoveryProcedure(["crawl"], {"max_requests": 1}, "first_limit_reached", "record_unassessed", "other")
    with pytest.raises(ValueError, match="object/dict"):
        mod.DiscoveryProcedure.from_obj("procedure")

    with pytest.raises(ValueError, match="description required"):
        mod.AcceptanceBasis(kind="snapshot", description="", source_refs=["memory:m1"])
    with pytest.raises(ValueError, match="kind"):
        mod.AcceptanceBasis(kind="moving", description="Basis", source_refs=["memory:m1"])
    with pytest.raises(ValueError, match="requires procedure"):
        mod.AcceptanceBasis(kind="procedure", description="Basis", source_refs=["target:target-1"])
    with pytest.raises(ValueError, match="only target"):
        mod.AcceptanceBasis(
            kind="procedure",
            description="Basis",
            source_refs=["memory:m1"],
            procedure=procedure,
        )
    with pytest.raises(ValueError, match="must not contain"):
        mod.AcceptanceBasis(
            kind="snapshot",
            description="Basis",
            source_refs=["memory:m1"],
            procedure=procedure,
        )
    with pytest.raises(ValueError, match="object/dict"):
        mod.AcceptanceBasis.from_obj("basis")

    coverage = mod.CoverageResult(
        item_id="item",
        status="satisfied",
        evidence_refs=["artifact:evidence.txt"],
    )
    assert mod.CoverageResult.from_obj(coverage) is coverage
    with pytest.raises(ValueError, match="item_id required"):
        mod.CoverageResult(item_id="", status="satisfied", evidence_refs=["artifact:evidence.txt"])
    with pytest.raises(ValueError, match="terminal"):
        mod.CoverageResult(item_id="item", status="pending", evidence_refs=["artifact:evidence.txt"])
    with pytest.raises(ValueError, match="object/dict"):
        mod.CoverageResult.from_obj("coverage")
    with pytest.raises(ValueError, match="must be unique"):
        mod.AcceptanceResult(
            criterion_id="result",
            status="satisfied",
            disposition="observation",
            summary="Done",
            evidence_refs=["artifact:evidence.txt"],
            coverage=[coverage, coverage],
        )

    with pytest.raises(ValueError, match="must be a list"):
        mod._normalize_non_empty_strings("value", "field")
    with pytest.raises(ValueError, match="non-empty"):
        mod._normalize_non_empty_strings([""], "field")
    assert mod._normalize_non_empty_strings(["one", "one"], "field") == ("one",)


def test_proposal_acceptance_error_identifies_the_rejected_criterion():
    plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
    )
    proposal = TypeAdapter(mod.TaskProposal).validate_python({
        "title": "Unbounded inventory",
        "objective": "Run bounded discovery",
        "methods": ["crawl"],
        "limits": {"max_requests": 10},
        "criteria": [{"description": "Assess all reachable endpoints"}],
    })

    with pytest.raises(mod.TaskProposalValidationError) as error:
        mod._proposal_acceptance_contract(proposal, plan, proposal_index=2)

    assert error.value.diagnostic == {
        "proposal_index": 2,
        "criterion_index": 0,
        "criterion_id": "criterion-1",
        "criterion_description": "Assess all reachable endpoints",
        "source": "model_proposal",
    }
    assert "proposal_index=2" in str(error.value)


def test_task_proposal_repair_guard_releases_only_controller_rejected_proposal():
    baseline = [
        TypeAdapter(mod.TaskProposal).validate_python(task_proposal("Keep", "Bounded work", "keep")),
        TypeAdapter(mod.TaskProposal).validate_python(task_proposal("Repair", "Bounded work", "repair")),
    ]
    guard = mod.TaskProposalRepairGuard()
    guard.capture(baseline)
    guard.mark_rejected(mod.TaskProposalValidationError("criterion rejected", proposal_index=1))
    submitted = guard.restore([
        TypeAdapter(mod.TaskProposal).validate_python(task_proposal("Changed", "Bounded work", "changed")),
        TypeAdapter(mod.TaskProposal).validate_python(task_proposal("Corrected", "Bounded work", "corrected")),
    ])

    assert [proposal.title for proposal in submitted] == ["Keep", "Corrected"]
    assert "Corrected" in guard.last_submitted_signature


def test_procedure_output_kind_enforces_matching_evidence_requirements():
    def contract(output_kind, requirements):
        return mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(
                kind="procedure",
                description="Bounded output procedure",
                source_refs=["target:target-1"],
                procedure={
                    "methods": ["inspect"],
                    "limits": {"max_items": 1},
                    "stop_condition": "first_limit_reached",
                    "gap_policy": "record_unassessed",
                    "output_kind": output_kind,
                },
            ),
            criteria=[
                mod.AcceptanceCriterion(
                    id="output",
                    description="Store the bounded procedure output",
                    evidence_requirements=requirements,
                )
            ],
        )

    artifact_contract = contract("artifact", [mod.EvidenceRequirement(kind="artifact")])
    assert artifact_contract.basis.procedure.output_kind == "artifact"
    with pytest.raises(ValueError, match="must not require inventory_manifest"):
        contract("artifact", [mod.EvidenceRequirement(kind="inventory_manifest")])
    with pytest.raises(ValueError, match="requires inventory_manifest evidence"):
        contract("inventory_manifest", [mod.EvidenceRequirement(kind="artifact")])
    with pytest.raises(ValueError, match="requires artifact evidence"):
        contract("artifact", [mod.EvidenceRequirement(kind="observation")])


def test_acceptance_contract_normalizes_and_hashes_finite_manifest():
    contract = mod.AcceptanceContract.from_obj(
        {
            "mode": "coverage",
            "basis": {
                "kind": "snapshot",
                "description": "Endpoint inventory",
                "source_refs": ["artifact:artifacts/inventory.json"],
            },
            "criteria": [
                {
                    "id": " Endpoint:/Login.php ",
                    "description": "Map login parameters",
                    "evidence_requirements": [{"kind": "artifact", "min_count": 1}],
                },
                {
                    "id": "endpoint:/security.php",
                    "description": "Map security parameters",
                    "evidence_requirements": [{"kind": "observation", "min_count": 1}],
                },
            ],
        }
    )

    assert [criterion.id for criterion in contract.criteria] == [
        "endpoint:/login.php",
        "endpoint:/security.php",
    ]
    assert len(contract.manifest_hash) == 64
    assert contract.to_dict()["frozen_at"]
    assert contract.basis.description == "Endpoint inventory"
    assert contract.basis.source_refs == ("artifact:artifacts/inventory.json",)
    with pytest.raises(AttributeError):
        contract.criteria.append(
            mod.AcceptanceCriterion(
                id="later",
                description="Moving scope",
                evidence_requirements=[mod.EvidenceRequirement(kind="memory")],
            )
        )

    with pytest.raises(ValueError, match="unique"):
        mod.AcceptanceContract.from_obj(
            {
                "mode": "coverage",
                "basis": {
                    "kind": "snapshot",
                    "description": "Inventory",
                    "source_refs": ["artifact:inventory.json"],
                },
                "criteria": [
                    {
                        "id": "same",
                        "description": "One",
                        "evidence_requirements": [{"kind": "artifact"}],
                    },
                    {
                        "id": "same",
                        "description": "Two",
                        "evidence_requirements": [{"kind": "artifact"}],
                    },
                ],
            }
        )


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (None, "object/dict"),
        (
            {
                "mode": "invalid",
                "basis": {
                    "kind": "snapshot",
                    "description": "Inventory",
                    "source_refs": ["memory:inventory"],
                },
                "criteria": [{"id": "criterion", "description": "Check it", "evidence_requirements": [{"kind": "memory"}]}],
            },
            "mode",
        ),
        ({"mode": "outcome", "basis": "inventory"}, "basis must"),
        (
            {
                "mode": "outcome",
                "basis": {"kind": "snapshot", "description": "Inventory", "source_refs": []},
                "criteria": [{"id": "criterion", "description": "Check it", "evidence_requirements": [{"kind": "memory"}]}],
            },
            "source_refs required",
        ),
        (
            {
                "mode": "outcome",
                "basis": {"kind": "snapshot", "description": "Inventory", "source_refs": ["memory:inventory"]},
                "criteria": [],
            },
            "criteria required",
        ),
        (
            {
                "mode": "outcome",
                "basis": {"kind": "snapshot", "description": "Inventory", "source_refs": ["endpoints"]},
                "criteria": [{"id": "criterion", "description": "Check it", "evidence_requirements": [{"kind": "memory"}]}],
            },
            "must use",
        ),
    ],
)
def test_acceptance_contract_rejects_unbounded_or_malformed_manifests(payload, message):
    with pytest.raises(ValueError, match=message):
        mod.AcceptanceContract.from_obj(payload)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"criterion_id": "", "status": "satisfied", "summary": "Result", "evidence_refs": ["memory:x"]},
        {"criterion_id": "criterion", "status": "unknown", "summary": "Result", "evidence_refs": ["memory:x"]},
        {"criterion_id": "criterion", "status": "satisfied", "summary": "", "evidence_refs": ["memory:x"]},
        {"criterion_id": "criterion", "status": "satisfied", "summary": "Result", "evidence_refs": []},
    ],
)
def test_acceptance_result_rejects_non_terminal_or_evidenceless_results(payload):
    with pytest.raises(ValueError):
        mod.AcceptanceResult.from_obj(payload)


def test_task_proposal_accepts_concise_procedure_shape():
    proposal = mod.TaskProposal.model_validate(task_proposal("Check", "Check target"))

    assert proposal.inferred_basis_kind == "procedure"
    assert proposal.limits.max_items == 1
    assert proposal.target_ids == []


@pytest.mark.parametrize("description", ["Check target", "Different target"])
def test_task_proposal_objective_takes_precedence_over_description(description):
    payload = task_proposal("Check", "Check target")
    payload["description"] = description

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.objective == "Check target"


def test_task_proposal_description_alias_becomes_objective():
    payload = task_proposal("Check", "Check target")
    payload["description"] = payload.pop("objective")

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.objective == "Check target"


def test_task_proposal_defaults_basis_description_to_objective():
    payload = task_proposal("Check", "Check target")
    payload.pop("basis_description")

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.effective_basis_description == "Check target"


def test_create_tasks_rejects_accidental_multi_route_http_proposal_atomically(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Testing", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    proposal = task_proposal(
        "NoSQL injection assessment",
        "Test POST /api/auth/login and GET /api/products/:id for NoSQL injection.",
        "Record NoSQL injection results for both routes.",
        target_ids=["target-1"],
    )

    with pytest.raises(ValueError, match="multiple distinct endpoint routes: /api/auth/login, /api/products/:id"):
        mod._create_tasks_from_proposals([proposal], prompt_token_limit=48_000)

    assert store.tasks == []


def test_create_tasks_accepts_single_http_route_method_and_query_variants(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Testing", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    proposal = task_proposal(
        "Login injection assessment",
        "Test POST /api/auth/login?mode=baseline and GET http://target.test/api/auth/login/.",
        "Record evidence for the login endpoint.",
        target_ids=["target-1"],
    )

    result = mod._create_tasks_from_proposals([proposal], prompt_token_limit=48_000)

    assert json.loads(result)["created_count"] == 1
    assert len(store.tasks) == 1


def test_create_tasks_accepts_batch_of_separate_http_route_proposals(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Testing", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test:3001", type="network")],
    )
    proposals = [
        task_proposal(
            "Request login endpoint",
            "Request endpoint /login on http://target.test:3001",
            "Capture /login evidence",
            target_ids=["target-1"],
        ),
        task_proposal(
            "Request root endpoint",
            "Request endpoint / on http://target.test:3001",
            "Capture / evidence",
            target_ids=["target-1"],
        ),
        task_proposal(
            "Request JavaScript endpoint",
            "Request endpoint /static/app.js on http://target.test:3001",
            "Capture /static/app.js evidence",
            target_ids=["target-1"],
        ),
    ]

    result = mod._create_tasks_from_proposals(proposals, prompt_token_limit=48_000)

    assert json.loads(result)["created_count"] == 3
    assert len(store.tasks) == 3


def test_http_route_atomicity_treats_registered_base_url_as_scope_not_route(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Testing", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test:3001", type="network")],
    )
    proposal = task_proposal(
        "Request login endpoint",
        "Request endpoint /login on http://target.test:3001",
        "Capture /login evidence",
        target_ids=["target-1"],
    )

    result = mod._create_tasks_from_proposals([proposal], prompt_token_limit=48_000)

    assert json.loads(result)["created_count"] == 1
    assert len(store.tasks) == 1


def test_create_tasks_accepts_declared_multi_route_workflow(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Testing", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    proposal = task_proposal(
        "Authenticated purchase workflow assessment",
        "Test POST /api/auth/login followed by POST /api/orders as one authenticated workflow.",
        "Record the ordered workflow outcome.",
        target_ids=["target-1"],
    )

    result = mod._create_tasks_from_proposals([proposal], prompt_token_limit=48_000)

    assert json.loads(result)["created_count"] == 1
    assert len(store.tasks) == 1


def test_create_tasks_does_not_apply_http_route_atomicity_to_filesystem_targets(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess source",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Testing", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="/repo", type="filesystem")],
    )
    proposal = task_proposal(
        "Source analysis",
        "Inspect /repo/app.py and /repo/config.py for unsafe input handling.",
        "Store source-analysis evidence.",
        target_ids=["target-1"],
    )

    result = mod._create_tasks_from_proposals([proposal], prompt_token_limit=48_000)

    assert json.loads(result)["created_count"] == 1
    assert len(store.tasks) == 1


@pytest.mark.parametrize("reference", ["shell:curl https://target.test", "tooluse_123", "https://target.test"])
def test_canonical_evidence_reference_rejects_non_durable_references(reference):
    with pytest.raises(ValueError, match="Acceptance evidence references must use"):
        mod._canonical_evidence_reference(reference)


def test_bare_artifact_references_prefer_artifacts_and_canonicalize(fake_memory_client):
    _client, _store = fake_memory_client
    operation_root = Path(mod._operation_output_root())
    artifacts_file = operation_root / "artifacts" / "response.txt"
    root_file = operation_root / "response.txt"
    artifacts_file.parent.mkdir(parents=True, exist_ok=True)
    artifacts_file.write_text("artifact directory", encoding="utf-8")
    root_file.write_text("operation root", encoding="utf-8")

    assert mod._artifact_path_from_ref("response.txt") == str(artifacts_file)
    assert mod.canonical_artifact_reference("response.txt") == "artifact:artifacts/response.txt"
    assert mod._canonical_evidence_reference("response.txt") == "artifact:artifacts/response.txt"
    assert mod._artifact_path_from_ref("artifact:response.txt") == str(root_file)


def test_bare_artifact_reference_falls_back_to_operation_root_and_rejects_escape(fake_memory_client):
    _client, _store = fake_memory_client
    operation_root = Path(mod._operation_output_root())
    root_file = operation_root / "root-only.txt"
    operation_root.mkdir(parents=True, exist_ok=True)
    root_file.write_text("operation root", encoding="utf-8")

    assert mod.canonical_artifact_reference("root-only.txt") == "artifact:root-only.txt"
    with pytest.raises(ValueError, match="outside the current operation output"):
        mod.canonical_artifact_reference("../outside.txt")


def test_task_proposal_defaults_procedure_output_to_artifact():
    payload = task_proposal("Check", "Check target")
    payload.pop("output_kind")
    proposal = mod.TaskProposal.model_validate(payload)
    plan = mod.OperationPlan(
        objective="Assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Check", status="active")],
    )

    contract = mod._proposal_acceptance_contract(proposal, plan)

    assert contract.basis.procedure.output_kind == "artifact"
    assert contract.criteria[0].evidence_requirements[0].kind == "artifact"


@pytest.mark.parametrize(
    ("field_name", "message"),
    [
        ("title", "title required"),
        ("objective", "objective required"),
        ("basis_description", "basis_description must be non-empty"),
    ],
)
def test_task_proposal_rejects_whitespace_required_fields(field_name, message):
    payload = task_proposal("Check", "Check target")
    payload[field_name] = "   "

    with pytest.raises(ValueError, match=message):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_rejects_model_supplied_criterion_id():
    payload = task_proposal("Check", "Check target")
    payload["criteria"][0]["id"] = "model-owned-id"

    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_compiler_generates_short_task_scoped_criterion_id():
    payload = task_proposal("Check", "Check target", "Store résumé & route inventory!")
    proposal = mod.TaskProposal.model_validate(payload)
    plan = mod.OperationPlan(
        objective="Assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Check", status="active")],
    )

    contract = mod._proposal_acceptance_contract(proposal, plan)

    assert [criterion.id for criterion in contract.criteria] == ["criterion-1"]


def test_task_proposal_criterion_id_is_independent_of_description_characters():
    payload = task_proposal("Check", "Check target", "測試")
    proposal = mod.TaskProposal.model_validate(payload)
    plan = mod.OperationPlan(
        objective="Assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Check", status="active")],
    )

    contract = mod._proposal_acceptance_contract(proposal, plan)

    assert contract.criteria[0].id == "criterion-1"


def test_task_proposal_criterion_ids_are_short_ordinals_for_multiple_criteria():
    criteria = [
        mod.TaskProposalCriterion(description="A deliberately long criterion description " * 8),
        mod.TaskProposalCriterion(description="測試"),
        mod.TaskProposalCriterion(description="Punctuation! does not affect the identifier."),
    ]

    assert mod._task_proposal_criterion_ids(criteria) == ["criterion-1", "criterion-2", "criterion-3"]


def test_task_proposal_rejects_multiple_criteria():
    payload = task_proposal("Check", "Check target")
    payload["criteria"].append({"description": "Second result"})

    with pytest.raises(ValueError, match="at most 1 item"):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_criterion_ids_are_scoped_to_each_task():
    plan = mod.OperationPlan(
        objective="Assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Check", status="active")],
    )
    first = mod.TaskProposal.model_validate(task_proposal("First", "First task", "Store result"))
    second = mod.TaskProposal.model_validate(task_proposal("Second", "Second task", "Store result"))

    first_contract = mod._proposal_acceptance_contract(first, plan)
    second_contract = mod._proposal_acceptance_contract(second, plan)

    assert first_contract.criteria[0].id == "criterion-1"
    assert second_contract.criteria[0].id == "criterion-1"


def test_task_proposal_empty_limits_use_bounded_defaults():
    payload = task_proposal("Check", "Check target")
    payload["limits"] = {}

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.limits.max_requests == 50
    assert proposal.limits.max_duration_minutes == 10


def test_task_proposal_defaults_omitted_limits():
    payload = task_proposal("Check", "Check target")
    payload.pop("limits")

    proposal = mod.TaskProposal.model_validate(payload)
    assert proposal.limits.max_requests == 50
    assert proposal.limits.max_duration_minutes == 10


def test_task_proposal_explicit_limits_override_defaults():
    payload = task_proposal("Check", "Check target")
    payload["limits"] = {"max_requests": 7}

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.limits.max_requests == 7
    assert proposal.limits.max_duration_minutes is None


@pytest.mark.parametrize("limits", [{"description": "bounded"}, {"max_requests": 5, "unknown_bound": 10}])
def test_task_proposal_ignored_description_does_not_weaken_limit_validation(limits):
    payload = task_proposal("Check", "Check target")
    payload["limits"] = limits

    with pytest.raises(ValueError):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_max_attempts_alias_normalizes_to_max_requests():
    payload = task_proposal("Check", "Check target")
    payload["limits"] = {"max_attempts": 7}

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.limits.max_requests == 7
    assert "max_attempts" not in proposal.limits.model_dump()


def test_task_proposal_max_attempts_alias_rejects_conflicting_request_limit():
    payload = task_proposal("Check", "Check target")
    payload["limits"] = {"max_attempts": 7, "max_requests": 8}

    with pytest.raises(ValueError, match="conflicts"):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_scalar_positive_limit_normalizes_to_max_requests():
    payload = task_proposal("Check", "Check target")
    payload["limits"] = 7

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.limits.max_requests == 7
    assert proposal.limits.max_duration_minutes is None


def test_create_tasks_tool_accepts_scalar_positive_limits(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Check", status="active")],
    )
    proposal = task_proposal("Check", "Check target")
    proposal["limits"] = 7

    result = json.loads(mod.build_create_tasks_tool()(tasks=[proposal]))

    assert result["created_count"] == 1
    assert store.tasks[0].acceptance.basis.procedure.limits["max_requests"] == 7


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "7"])
def test_task_proposal_rejects_invalid_scalar_limit_values(value):
    payload = task_proposal("Check", "Check target")
    payload["limits"] = value

    with pytest.raises(ValueError):
        mod.TaskProposal.model_validate(payload)


def test_snapshot_task_proposal_discards_scalar_limits():
    payload = task_proposal("Review", "Review stored evidence", evidence_kind="memory")
    payload.update({"methods": [], "limits": 7, "snapshot_refs": ["memory:m1"]})

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.limits.model_dump(exclude_none=True) == {}


def test_snapshot_task_proposal_discards_default_limits():
    payload = task_proposal("Review", "Review stored evidence", evidence_kind="memory")
    payload.update({"methods": [], "snapshot_refs": ["memory:m1"]})
    payload.pop("limits")

    proposal = mod.TaskProposal.model_validate(payload)
    assert proposal.limits.max_requests is None
    assert proposal.limits.max_duration_minutes is None


@pytest.mark.parametrize("field_name", ["methods", "snapshot_refs"])
def test_task_proposal_defaults_omitted_basis_arrays(field_name):
    payload = task_proposal("Check", "Check target")
    if field_name == "methods":
        payload["snapshot_refs"] = ["memory:m1"]
    payload.pop(field_name)

    proposal = mod.TaskProposal.model_validate(payload)
    assert proposal.methods == [] if field_name == "methods" else proposal.methods == ["test-fixture"]
    assert proposal.snapshot_refs == ["memory:m1"] if field_name == "methods" else proposal.snapshot_refs == []


def test_task_proposal_list_reports_all_missing_fields_compactly():
    proposals = [
        {"title": "First", "objective": "Assess first", "criteria": [{"description": "Store first"}]},
        {
            "title": "Second",
            "objective": "Assess second",
            "limits": {},
            "criteria": [{"description": "Store second"}],
        },
    ]

    with pytest.raises(ValueError) as raised:
        mod._create_tasks_from_proposals(proposals, prompt_token_limit=48_000)

    message = str(raised.value)
    assert "procedure methods or snapshot_refs" in message
    assert "errors.pydantic.dev" not in message
    assert "input_value" not in message


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"methods": []}, "requires procedure methods"),
        ({"limits": None}, "valid dictionary or instance"),
        ({"snapshot_refs": ["memory:m1"]}, "must not mix"),
        ({"coverage": True}, "Extra inputs are not permitted"),
    ],
)
def test_task_proposal_rejects_invalid_procedure_combinations(updates, message):
    payload = task_proposal("Check", "Check target")
    payload.update(updates)

    with pytest.raises(ValueError, match=message):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_rejects_snapshot_procedure_fields():
    payload = task_proposal("Check", "Check target")
    payload.update({"snapshot_refs": ["memory:m1"]})

    with pytest.raises(ValueError, match="must not mix"):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_rejects_removed_basis_kind():
    payload = task_proposal("Check", "Check target")
    payload["basis_kind"] = "procedure"

    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        mod.TaskProposal.model_validate(payload)


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"snapshot_refs": []}, "requires procedure methods or snapshot_refs"),
        ({"methods": ["inspect"]}, "must not mix"),
    ],
)
def test_task_proposal_rejects_invalid_snapshot_combinations(updates, message):
    payload = task_proposal("Check", "Check target")
    payload.update({"methods": [], "limits": {}, "snapshot_refs": ["memory:m1"]})
    payload.update(updates)

    with pytest.raises(ValueError, match=message):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_compiler_builds_snapshot_outcome_contract():
    payload = task_proposal("Review", "Review stored evidence", evidence_kind="memory")
    payload.update({"methods": [], "limits": {"max_items": 7}, "snapshot_refs": ["memory:m1"], "output_kind": "artifact"})
    proposal = mod.TaskProposal.model_validate(payload)
    plan = mod.OperationPlan(
        objective="Assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Review", status="active")],
    )

    contract = mod._proposal_acceptance_contract(proposal, plan)

    assert contract.mode == "outcome"
    assert contract.basis.kind == "snapshot"
    assert contract.basis.source_refs == ("memory:m1",)
    assert contract.basis.procedure is None
    assert mod._normalize_task_proposal(proposal).limits is None


def test_task_proposal_normalizes_inapplicable_snapshot_fields():
    payload = task_proposal("Review", "Review stored evidence", evidence_kind="memory")
    payload.pop("limits")
    payload.update({
        "methods": [],
        "limit": {"max_items": 7},
        "snapshot_refs": ["memory:m1"],
        "output_kind": "inventory_manifest",
    })

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.limits.model_dump(exclude_none=True) == {}
    assert proposal.output_kind == "artifact"


def test_task_proposal_normalizes_common_structural_and_output_aliases():
    payload = task_proposal("Assess", "Assess the assigned route")
    payload["method"] = payload.pop("methods")
    payload["limit"] = payload.pop("limits")
    payload["criterion"] = payload.pop("criteria")
    payload["target_id"] = payload.pop("target_ids")
    payload["output_kind"] = "vulnerability_report"

    proposal = mod.TaskProposal.model_validate(payload)

    assert proposal.methods == ["test-fixture"]
    assert proposal.limits.max_items == 1
    assert proposal.criteria[0].description == "test-outcome"
    assert proposal.target_ids == []
    assert proposal.output_kind == "artifact"


@pytest.mark.parametrize("output_kind", ["report", "evidence", "vulnerability_report"])
def test_task_proposal_rejects_unknown_output_kind_alias(output_kind):
    payload = task_proposal("Assess", "Assess the assigned route")
    payload["output_kind"] = output_kind
    assert mod.TaskProposal.model_validate(payload).output_kind == "artifact"


def test_task_proposal_keeps_unknown_output_kind_invalid():
    payload = task_proposal("Assess", "Assess the assigned route")
    payload["output_kind"] = "finding_report_bundle"

    with pytest.raises(ValueError, match="Input should be 'artifact' or 'inventory_manifest'"):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_rejects_inventory_wide_procedure_without_snapshot():
    payload = task_proposal(
        "SQL injection testing",
        "Test all endpoints and parameters from the initial endpoint inventory for SQL injection",
        evidence_kind="artifact",
    )

    with pytest.raises(ValueError, match="use canonical snapshot_refs"):
        mod.TaskProposal.model_validate(payload)


def test_task_proposal_rejects_model_supplied_evidence_contract():
    payload = task_proposal("Check", "Check target")
    payload["criteria"][0]["evidence"] = [{"kind": "memory"}]

    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        mod.TaskProposal.model_validate(payload)


def test_resolve_operation_targets_prefers_objective_literals_over_logical_target():
    targets = mod.resolve_operation_targets(
        "dvwa",
        "Assess http://dvwa.local/login.php and 192.168.56.0/24",
    )

    assert [target.value for target in targets] == ["http://dvwa.local/login.php", "192.168.56.0/24"]
    assert [target.type for target in targets] == ["network", "network_range"]
    assert all(target.source == "objective" for target in targets)


def test_resolve_operation_targets_excludes_remote_path_hints_and_prose_from_ctf_objective():
    objective = (
        "Find and report the flag on the target services exposed at: host.docker.internal:32770. "
        "Potential files on the target that contain the flag (retrieve contents via exploit): /FLAG.txt."
    )

    targets = mod.resolve_operation_targets("ctf", objective)

    assert [(target.value, target.type) for target in targets] == [
        ("host.docker.internal:32770", "network"),
    ]


def test_resolve_operation_targets_accepts_contextual_fqdn_objective_target():
    targets = mod.resolve_operation_targets("assessment", "Assess demo.local for the authorized exercise.")

    assert [(target.value, target.type) for target in targets] == [("demo.local", "network")]


def test_resolve_operation_targets_falls_back_to_logical_bare_target():
    targets = mod.resolve_operation_targets("easypicking.htb", "Security assessment")

    assert len(targets) == 1
    assert targets[0].value == "easypicking.htb"
    assert targets[0].source == "logical_target_fallback"


def test_resolve_operation_targets_keeps_missing_path_as_filesystem(tmp_path):
    missing = tmp_path / "missing-target"

    targets = mod.resolve_operation_targets(str(missing), "Security assessment")

    assert len(targets) == 1
    assert targets[0].value == str(missing)
    assert targets[0].type == "filesystem"


def test_resolve_operation_targets_preserves_explicit_ip_service_boundary():
    targets = mod.resolve_operation_targets("assessment", "Assess 192.0.2.10:8443")

    assert [target.value for target in targets] == ["192.0.2.10:8443"]
    assert [target.type for target in targets] == ["network"]


def test_resolve_operation_targets_extracts_ipv6_host_and_network():
    targets = mod.resolve_operation_targets("assessment", "Assess 2001:db8::10 and 2001:db8:1::/64")

    assert [target.value for target in targets] == ["2001:db8::10", "2001:db8:1::/64"]
    assert [target.type for target in targets] == ["network", "network_range"]


def test_create_tasks_tool_schema_is_flat_and_controller_owned():
    tool_spec = get_tool_spec(mod.create_tasks)
    task_schema = tool_spec["inputSchema"]["json"]["$defs"]["TaskProposal"]
    criterion_schema = tool_spec["inputSchema"]["json"]["$defs"]["TaskProposalCriterion"]

    assert task_schema["required"] == ["title", "objective", "criteria"]
    assert set(task_schema["properties"]) == {
        "authentication_requirement",
        "title",
        "objective",
        "basis_description",
        "methods",
        "limits",
        "snapshot_refs",
        "finding_refs",
        "output_kind",
        "criteria",
        "target_ids",
        "replacement_of",
        "supersedes_criteria",
        "workstream",
        "task_role",
        "depends_on_workstreams",
        "inapplicability_reason",
    }
    schema_text = json.dumps(task_schema["properties"])
    for removed in ("acceptance", "phase", "status", "target_scope", "gap_policy", "stop_condition", "basis_kind"):
        assert removed not in schema_text
    assert criterion_schema["required"] == ["description"]
    assert set(criterion_schema["properties"]) == {"description"}
    assert task_schema["examples"][0]["methods"] == []
    assert task_schema["examples"][0]["limits"] == {}
    assert task_schema["examples"][1]["limits"]["max_requests"] == 500


def test_inventory_manifest_filters_out_of_scope_items_before_validation(fake_memory_client, monkeypatch):
    _client, store = fake_memory_client
    logger_info = Mock()
    monkeypatch.setattr(mod.logger, "info", logger_info)
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test:8080",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test:8080", type="network")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    del payload["schema_version"]
    payload["items"] = [
        {
            "id": "filesystem-route",
            "target_id": "target-1",
            "kind": "endpoint",
            "value": "http://target.test:8080/var/www/html/index.php",
        },
        {
            "id": "filesystem-route",
            "target_id": "target-1",
            "kind": "endpoint",
            "value": "http://target.test:9090/login.php",
            "attributes": [],
        },
        {
            "id": "external-parameter",
            "target_id": "target-1",
            "kind": "parameter",
            "value": "https://outside.test/search?q=test",
        },
    ]
    manifest.write_text(json.dumps(payload))

    loaded, digest = mod._load_inventory_manifest(f"artifact:{manifest}")

    assert [item["value"] for item in loaded["items"]] == [
        "http://target.test:8080/var/www/html/index.php"
    ]
    persisted = json.loads(manifest.read_text())
    assert persisted == payload
    assert loaded["schema_version"] == 1
    canonical = json.dumps(loaded, sort_keys=True, separators=(",", ":"))
    assert digest == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    logger_info.assert_any_call(
        "Removed out-of-scope inventory items reference=%s removed_count=%d",
        "artifact:inventory.json",
        2,
    )
    logger_info.assert_any_call(
        "Inferred inventory manifest schema_version=%s reference=%s",
        1,
        "artifact:inventory.json",
    )


def test_inventory_manifest_rejects_when_scope_filter_removes_every_item(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test:8080",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test:8080", type="network")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"] = [{
        "id": "external",
        "target_id": "target-1",
        "kind": "endpoint",
        "value": "https://outside.test/login",
    }]
    manifest.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match="items must be a non-empty list"):
        mod._load_inventory_manifest(f"artifact:{manifest}")

    assert json.loads(manifest.read_text())["items"] == payload["items"]


@pytest.mark.parametrize(
    ("item", "message"),
    [
        (
            {"id": "malformed", "target_id": "target-1", "kind": "endpoint", "value": "/relative"},
            "absolute HTTP",
        ),
        (
            {"id": "unknown", "target_id": "target-2", "kind": "endpoint", "value": "https://outside.test"},
            "unknown target IDs",
        ),
    ],
)
def test_inventory_manifest_does_not_filter_ambiguous_invalid_items(fake_memory_client, item, message):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"] = [item]
    manifest.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match=message):
        mod._load_inventory_manifest(f"artifact:{manifest}")

    assert json.loads(manifest.read_text())["items"] == [item]


def test_inventory_manifest_normalizes_protocol_neutral_interaction_and_raw_target_id(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Inspect /workspace/application",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="/workspace/application", type="filesystem")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"] = [{
        "id": "repository-1",
        "target_id": "/workspace/application",
        "kind": "service",
        "value": "/workspace/application",
        "attributes": {
            "interaction": {
                "interface": " filesystem ",
                "operations": ["read", "read", "trace-data-flow"],
                "inputs": [{"name": " path ", "location": " argument "}],
                "success_signals": ["source located"],
                "failure_signals": ["path absent"],
            }
        },
    }]
    manifest.write_text(json.dumps(payload))

    loaded, _digest = mod._load_inventory_manifest(f"artifact:{manifest}")

    item = loaded["items"][0]
    assert item["target_id"] == "target-1"
    assert item["attributes"]["interaction"] == {
        "interface": "filesystem",
        "operations": ["read", "trace-data-flow"],
        "inputs": [{"name": "path", "location": "argument"}],
        "success_signals": ["source located"],
        "failure_signals": ["path absent"],
    }


@pytest.mark.parametrize(
    ("interaction", "message"),
    [
        ({"operations": ["read"], "transport": "local"}, "unsupported fields"),
        ({"inputs": [{"location": "argument"}]}, "requires a name"),
    ],
)
def test_inventory_manifest_rejects_invalid_interaction_metadata(fake_memory_client, interaction, message):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"][0]["attributes"] = {"interaction": interaction}
    manifest.write_text(json.dumps(payload))

    with pytest.raises(ValueError, match=message):
        mod._load_inventory_manifest(f"artifact:{manifest}")


def test_deterministic_inventory_candidates_preserve_html_form_operation(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    artifact_dir = Path(mod._operation_output_root()) / "artifacts"
    artifact_dir.mkdir(parents=True)
    form = artifact_dir / "ping.html"
    form.write_text(
        '<form action="/ping" method="post"><input name="host" type="text"><button>Ping</button></form>'
    )

    candidates, source_count = mod._deterministic_inventory_candidates()

    ping = next(item for item in candidates if item["value"] == "http://target.test/ping")
    assert source_count == 1
    assert ping["attributes"]["interaction"]["operations"] == ["POST"]
    assert ping["attributes"]["interaction"]["inputs"] == [
        {"name": "host", "location": "body", "type": "text"}
    ]


def test_create_tasks_generated_schema_accepts_proposal_and_rejects_legacy_contract():
    schema = get_tool_spec(mod.create_tasks)["inputSchema"]["json"]
    validator = Draft202012Validator(schema)
    task = task_proposal(
        "Generate bounded surface inventory",
        "Run the phase-one discovery procedure against the exact assigned target.",
        "surface-inventory",
        target_ids=["target-1"],
    )

    validator.validate({"tasks": [task]})

    legacy_task = dict(task)
    legacy_task["acceptance"] = acceptance_dict()
    errors = list(validator.iter_errors({"tasks": [legacy_task]}))

    assert any(error.validator == "additionalProperties" for error in errors)

    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        mod.TaskProposal.model_validate({**task, "phase": 1})


def test_create_tasks_tool_description_contains_exact_required_shape():
    tool_spec = get_tool_spec(mod.create_tasks)
    description = tool_spec["description"]
    normalized_description = " ".join(description.split())

    assert '"output_kind": "inventory_manifest"' in normalized_description
    assert '"criteria": [{"description": "Store the finite inventory"}]' in normalized_description
    assert '"snapshot_refs": ["artifact:artifacts/inventory.json"]' in normalized_description
    assert "Python infers the basis kind" in description
    assert "route-scoped coverage tasks" in normalized_description


def test_create_tasks_rejects_task_without_required_title():
    with pytest.raises(ValueError, match="title"):
        mod.create_tasks([{"objective": "Enumerate reachable endpoints"}])


def test_create_tasks_rejects_empty_proposal_list():
    with pytest.raises(ValueError, match="must have at least one task"):
        mod.create_tasks([])


def test_create_tasks_preserves_explicit_replacement_lineage(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Testing", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    parent = mod.Task(
        task_uid="parent-task",
        title="Combined test",
        objective="Test two related behaviors",
        acceptance=mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(
                kind="procedure",
                description="bounded",
                source_refs=["target:target-1"],
                procedure={
                    "methods": ["test"],
                    "limits": {"max_items": 1},
                    "stop_condition": "first_limit_reached",
                    "gap_policy": "record_unassessed",
                    "output_kind": "inventory_manifest",
                },
            ),
            criteria=[mod.AcceptanceCriterion(
                id="criterion-1",
                description="Resolve the combined test",
                evidence_requirements=[mod.EvidenceRequirement(kind="inventory_manifest")],
            )],
        ),
        phase=1,
        status="partial_failure",
        recovery_context={"authentication_requirement": {"comparison": "account", "roles": ["member"]}},
    )
    store.tasks.append(parent)

    result = mod.create_tasks([{
        "title": "Cookie follow-up",
        "objective": "Resolve the cookie portion of the failed combined test",
        "methods": ["test"],
        "criteria": [{"description": "Record evidence for the parent intent"}],
        "target_ids": ["target-1"],
        "replacement_of": "parent-task",
        "supersedes_criteria": ["criterion-1"],
    }])

    assert json.loads(result)["created_count"] == 1
    replacement = next(task for task in store.tasks if task.task_uid != "parent-task")
    assert replacement.replacement_of == "parent-task"
    assert replacement.supersedes_criteria == ["criterion-1"]

    with pytest.raises(ValueError, match=r"allowed criterion IDs: criterion-1"):
        mod.create_tasks([{
            "title": "Invalid replacement",
            "objective": "Attempt to resolve the failed combined test",
            "methods": ["test"],
            "criteria": [{"description": "Record evidence for the parent intent"}],
            "target_ids": ["target-1"],
            "replacement_of": "parent-task",
            "supersedes_criteria": ["unknown-criterion"],
        }])


    assert replacement.recovery_context["authentication_requirement"] == parent.recovery_context["authentication_requirement"]


def test_create_tasks_rejects_unknown_replacement_parent(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Testing", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )

    with pytest.raises(ValueError, match="unknown task"):
        mod.create_tasks([{
            "title": "Replacement",
            "objective": "Resolve missing work",
            "criteria": [{"description": "Record evidence"}],
            "methods": ["test"],
            "replacement_of": "missing-parent",
            "supersedes_criteria": ["criterion-1"],
        }])


@pytest.mark.parametrize("description", [None, "", "bounded"])
def test_create_tasks_compiles_bounded_procedure_proposal(fake_memory_client, description):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )

    proposal = task_proposal(
        "Generate bounded surface inventory",
        "Run the bounded phase-one discovery procedure against the assigned target.",
        "surface-inventory",
        target_ids=["target-1"],
    )
    expected_limits = dict(proposal["limits"])
    proposal["limits"]["description"] = description
    result = mod.create_tasks([proposal])

    assert json.loads(result) == {"complete": True, "created_count": 1, "duplicate_count": 0}
    task = store.tasks[0]
    assert task.acceptance.basis.source_refs == ("target:target-1", "plan:phase-1")
    assert task.acceptance.basis.procedure.stop_condition == "first_limit_reached"
    assert task.acceptance.basis.procedure.gap_policy == "record_unassessed"
    assert task.acceptance.basis.procedure.limits == expected_limits
    assert task.target_scope == "subset"
    assert task.phase == 1
    assert task.status == "pending"


@pytest.mark.parametrize(
    "objective",
    [
        "Enumerate ports 80, 443, and 8080-8090 on the assigned service",
        "Run nmap -sV -p 80 against the assigned service",
        "Run nmap -p- against the assigned service",
        "Run an all-port scan against the assigned service",
        "Run nmap with HTTP title headers (-p) against the assigned service",
    ],
)
def test_create_tasks_rejects_ports_outside_explicit_service_target(fake_memory_client, objective):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess host.docker.internal:32769",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[
            mod.OperationTarget(
                target_id="target-1",
                value="host.docker.internal:32769",
                type="network",
            )
        ],
    )

    with pytest.raises(ValueError, match="explicit service target|exact port selector|allowed ports"):
        mod.create_tasks(
            [
                task_proposal(
                    "Probe assigned service",
                    objective,
                    "invalid-service-scope",
                    target_ids=["target-1"],
                )
            ]
        )

    assert store.tasks == []


def test_create_tasks_accepts_exact_explicit_service_port_and_unrelated_limits(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess host.docker.internal:32769",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[
            mod.OperationTarget(
                target_id="target-1",
                value="host.docker.internal:32769",
                type="network",
            )
        ],
    )

    result = mod.create_tasks(
        [
            task_proposal(
                "Probe assigned service",
                "Run nmap -sV -p 32769 against host.docker.internal and collect at most 50 requests",
                "valid-service-scope",
                target_ids=["target-1"],
            )
        ]
    )

    assert json.loads(result)["created_count"] == 1
    assert len(store.tasks) == 1


@pytest.mark.parametrize("field", ["criteria", "basis_description"])
def test_create_tasks_checks_all_scope_text_fields_for_explicit_service_ports(fake_memory_client, field):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess host.docker.internal:32769",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="host.docker.internal:32769", type="network")],
    )
    payload = task_proposal(
        "Probe assigned service",
        "Probe only the assigned service port 32769",
        "Inspect the assigned service",
        target_ids=["target-1"],
    )
    if field == "criteria":
        payload["criteria"] = [{"description": "Inspect port 80 instead"}]
    else:
        payload["basis_description"] = "Bounded procedure for port 80"

    with pytest.raises(ValueError, match="allowed ports"):
        mod.create_tasks([payload])
    assert store.tasks == []


def test_create_tasks_allows_multiple_selected_exact_service_ports(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess two services",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[
            mod.OperationTarget(target_id="target-1", value="first.test:32769", type="network"),
            mod.OperationTarget(target_id="target-2", value="second.test:32770", type="network"),
        ],
    )

    result = mod.create_tasks(
        [
            task_proposal(
                "Probe selected services",
                "Probe ports 32769 and 32770 on the selected services",
                "selected-service-scope",
                target_ids=["target-1", "target-2"],
            )
        ]
    )

    assert json.loads(result)["created_count"] == 1


def test_create_tasks_keeps_bare_host_target_behavior(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="target.test", type="network")],
    )

    result = mod.create_tasks(
        [
            task_proposal(
                "Enumerate selected host ports",
                "Probe ports 80 and 443 on the selected bare host",
                "bare-host-scope",
                target_ids=["target-1"],
            )
        ]
    )

    assert json.loads(result)["created_count"] == 1


def test_create_tasks_uses_exact_contract_deduplication_and_allows_failed_retry(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    proposal = task_proposal("Inspect target", "Inspect the assigned target", "Store exact result")

    first = json.loads(mod.create_tasks([proposal]))
    store.tasks[0] = replace(store.tasks[0], status="done")
    duplicate = json.loads(mod.create_tasks([proposal]))
    store.tasks[0] = replace(store.tasks[0], status="partial_failure")
    retry = json.loads(mod.create_tasks([proposal]))

    assert first["created_count"] == 1
    assert duplicate == {"complete": True, "created_count": 0, "duplicate_count": 1}
    assert retry["created_count"] == 1


def test_create_tasks_does_not_guess_semantic_duplicates(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
    )
    first = task_proposal(
        "Inspect authenticated admin route",
        "Inspect the authenticated admin route for access behavior",
        "Store access behavior alpha",
    )
    second = task_proposal(
        "Inspect authenticated admin route",
        "Inspect the authenticated admin route for access behaviors",
        "Store access behavior beta",
    )

    result = json.loads(mod.create_tasks([first, second]))

    assert result == {"complete": True, "created_count": 2, "duplicate_count": 0}
    assert len(store.tasks) == 2


def test_create_tasks_accepts_mixed_procedure_and_snapshot_proposals(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    snapshot = {
        "title": "Assess frozen route",
        "objective": "Assess the frozen route",
        "methods": [],
        "limits": {"max_items": 20},
        "snapshot_refs": [f"artifact:{manifest}"],
        "output_kind": "inventory_manifest",
        "criteria": [{"description": "Store route result"}],
        "target_ids": ["target-1"],
    }
    procedure = task_proposal(
        "Inspect headers",
        "Inspect a bounded set of response headers",
        "Store header result",
        target_ids=["target-1"],
    )

    result = json.loads(mod.create_tasks([snapshot, procedure]))

    assert result == {"complete": True, "created_count": 2, "duplicate_count": 0}
    assert {task.acceptance.mode for task in store.tasks} == {"coverage", "outcome"}


def test_create_tasks_infers_all_targets_and_compiles_single_criterion(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess two targets",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[
            mod.OperationTarget(target_id="target-1", value="http://one.test", type="network"),
            mod.OperationTarget(target_id="target-2", value="http://two.test", type="network"),
        ],
    )
    proposal = task_proposal("Map targets", "Map both assigned targets", "inventory")
    mod.create_tasks([proposal])

    task = store.tasks[0]
    assert task.target_scope == "all"
    assert task.target_ids == []
    assert task.acceptance.basis.source_refs == ("target:target-1", "target:target-2", "plan:phase-1")
    assert [criterion.id for criterion in task.acceptance.criteria] == ["criterion-1"]


def test_create_tasks_accepts_inventory_and_workflow_artifact_procedures(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Mapping", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )

    def task(title, evidence_kind, artifact_name):
        proposal = task_proposal(
            title,
            f"Produce {artifact_name} for http://target.test",
            artifact_name,
            evidence_kind=evidence_kind,
            target_ids=["target-1"],
        )
        proposal["methods"] = ["inspect"]
        proposal["limits"] = {"max_requests": 10}
        return proposal

    result = mod.create_tasks(
        [
            task("Discovery Inventory", "inventory_manifest", "discovery_inventory.json"),
            task("Workflow Mapping", "artifact", "workflow_map.json"),
        ]
    )

    assert json.loads(result)["created_count"] == 2
    output_kinds = {stored.title: stored.acceptance.basis.procedure.output_kind for stored in store.tasks}
    assert output_kinds == {"Discovery Inventory": "inventory_manifest", "Workflow Mapping": "artifact"}


def test_create_tasks_freezes_valid_coverage_manifest(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
    )
    manifest = _write_inventory_manifest()

    result = mod.create_tasks(
        [
            {
                "title": "Test frozen inventory",
                "objective": "Assess the finite inventory",
                "basis_description": "Frozen endpoint inventory",
                "methods": [],
                "limits": {},
                "snapshot_refs": [f"artifact:{manifest}"],
                "criteria": [
                    {"description": "Assess every item ID in the frozen inventory"}
                ],
            }
        ]
    )

    assert json.loads(result)["created_count"] == 1
    assert len(store.tasks[0].acceptance.basis.snapshot_hash) == 64
    assert store.tasks[0].acceptance.basis.item_ids == ("endpoint-1",)
    assert store.tasks[0].acceptance.criteria[0].evidence_requirements[0].kind == "durable_evidence"


def test_create_tasks_groups_endpoint_parameter_and_trailing_slash_variants(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "route-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [
            {
                "id": "login-route",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": "HTTP://TARGET.TEST/login/",
            },
            {
                "id": "login-username",
                "target_id": "target-1",
                "kind": "parameter",
                "value": "http://target.test/login?username=test",
            },
            {
                "id": "login-csrf",
                "target_id": "target-1",
                "kind": "parameter",
                "value": "csrf_token",
                "attributes": {"endpoint_id": "login-route"},
            },
            {
                "id": "security-route",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": "http://target.test/security",
            },
            {
                "id": "login-workflow",
                "target_id": "target-1",
                "kind": "workflow",
                "value": "login then logout",
            },
        ],
        "unassessed_gaps": [],
    }))

    mod.create_tasks([{
        "title": "Assess inventory",
        "objective": "Assess the frozen inventory",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Record the assigned result"}],
    }])

    assert [task.acceptance.basis.item_ids for task in store.tasks] == [
        ("login-route", "login-username", "login-csrf"),
        ("security-route",),
        ("login-workflow",),
    ]
    assert store.tasks[0].title == "Assess endpoint http://target.test/login [target-1]"
    assert store.tasks[1].title == "Assess endpoint http://target.test/security [target-1]"
    assert "login then logout" in store.tasks[2].title
    assert [task.acceptance.criteria[0].id for task in store.tasks] == [
        "assess-the-assigned-endpoint",
        "assess-the-assigned-endpoint",
        "assess-the-assigned-workflow",
    ]
    assert all(task.objective.startswith("Assess the frozen inventory") for task in store.tasks)
    assert all(task.target_scope == "subset" and task.target_ids == ["target-1"] for task in store.tasks)


def test_normalized_route_preserves_service_scheme_and_drops_query():
    http_route = mod._normalized_route("http://TARGET.test/login/?username=test")
    https_route = mod._normalized_route("https://target.test/login")

    assert http_route == ("http://target.test/login", "http://target.test/login")
    assert https_route == ("https://target.test/login", "https://target.test/login")


@pytest.mark.parametrize(
    ("group_kind", "criterion_id"),
    [
        ("endpoint", "assess-the-assigned-endpoint"),
        ("workflow", "assess-the-assigned-workflow"),
        ("service", "assess-the-assigned-service"),
        ("technology", "validate-the-assigned-technology"),
        ("source_file", "inspect-the-assigned-resource"),
    ],
)
def test_coverage_acceptance_criterion_matches_compiled_work_kind(group_kind, criterion_id):
    criterion = mod._coverage_acceptance_criterion(group_kind, "Map authentication boundaries")

    assert criterion.id == criterion_id
    assert "Map authentication boundaries" in criterion.description
    assert criterion.evidence_requirements[0].kind == "durable_evidence"


def test_route_scoped_phase_objective_removes_inventory_wide_wording():
    scoped = mod._route_scoped_phase_objective(
        "Map authentication and authorization boundaries across the baseline inventory."
    )

    assert scoped == "Map authentication and authorization boundaries"
    assert "inventory" not in scoped.lower()


def test_route_scoped_phase_objective_removes_dangling_inventory_scope_preposition():
    scoped = mod._route_scoped_phase_objective(
        "Map all endpoints across the baseline inventory for authorization boundaries."
    )

    assert scoped == "Map authorization boundaries"


def test_route_scoped_phase_objective_removes_key_workflows():
    scoped = mod._route_scoped_phase_objective(
        "Generate testable hypotheses across key workflows in the inventory."
    )

    assert scoped == "Generate testable hypotheses in the inventory"
    assert "key workflows" not in scoped.lower()

    criterion = mod._phase_specific_coverage_criterion(
        "endpoint",
        "Document route hypotheses",
        "Attack Hypothesis Generation",
        "Generate testable hypotheses across key workflows in the inventory.",
        "http://target.test/login",
        ["endpoint-1"],
    )

    assert "key workflows" not in criterion.description.lower()


def test_phase_specific_coverage_criterion_binds_route_and_frozen_items():
    criterion = mod._phase_specific_coverage_criterion(
        "endpoint",
        "Map route authentication behavior",
        "Authentication and Authorization Mapping",
        "Map authentication and authorization boundaries across the baseline inventory.",
        "http://target.test/login",
        ["endpoint-1", "parameter-1"],
    )

    assert "Authentication and Authorization Mapping" in criterion.description
    assert "assigned route http://target.test/login" in criterion.description
    assert "endpoint-1, parameter-1" in criterion.description
    assert "Map authentication and authorization boundaries" in criterion.description
    assert "baseline inventory" not in criterion.description.lower()
    assert "this assigned route only" in criterion.description


def test_acceptance_evidence_error_advertises_canonical_reference_syntax():
    with pytest.raises(ValueError) as exc_info:
        mod._canonical_evidence_reference("https://target.test/login")

    message = str(exc_info.value)
    assert "artifact:artifacts/<file>" in message
    assert "artifact_id:<id>" in message
    assert "memory:<id>" in message
    assert "finding:<id>" in message
    assert "Raw URLs" in message


def test_inventory_url_normalization_preserves_boundary_and_repeated_route_segments():
    value = mod._canonical_inventory_url(
        "http://host.docker.internal:4280/vulnerabilities/sqli/vulnerabilities/sqli/?id=1&&",
        "http://host.docker.internal:4280",
    )

    assert value == (
        "http://host.docker.internal:4280/vulnerabilities/sqli/vulnerabilities/sqli/?id=1"
    )


def test_inventory_url_normalization_removes_serialized_quote_artifacts():
    assert mod._canonical_inventory_url(
        r'\"http://host.docker.internal:4280/\"instructions.php\"\"',
        "http://host.docker.internal:4280",
    ) == "http://host.docker.internal:4280/instructions.php"
    assert mod._canonical_inventory_url(
        r'http://host.docker.internal:4280/\".\"',
        "http://host.docker.internal:4280",
    ) == "http://host.docker.internal:4280/"


@pytest.mark.parametrize("prefix", ["charset=utf-8", "charset=UTF-8"])
def test_inventory_url_normalization_removes_leading_charset_contamination(prefix):
    assert mod._canonical_inventory_url(
        f"{prefix} http://host.docker.internal:4280/api/config",
        "http://host.docker.internal:4280",
    ) == "http://host.docker.internal:4280/api/config"


def test_inventory_url_normalization_rejects_non_charset_prefix_contamination():
    with pytest.raises(ValueError, match="absolute HTTP"):
        mod._canonical_inventory_url(
            "content-type: application/json http://host.docker.internal:4280/api/config",
            "http://host.docker.internal:4280",
        )


def test_inventory_manifest_persists_normalized_charset_url(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"][0]["value"] = "charset=UTF-8 http://target.test/login"
    manifest.write_text(json.dumps(payload))

    loaded, _digest = mod._load_inventory_manifest(f"artifact:{manifest}")

    assert loaded["items"][0]["value"] == "http://target.test/login"
    assert json.loads(manifest.read_text()) == payload


def test_inventory_manifest_deduplicates_normalized_endpoints(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"].append({
        "id": "endpoint-duplicate",
        "target_id": "target-1",
        "kind": "endpoint",
        "value": r'http://target.test/\"login\"',
        "attributes": {},
    })
    manifest.write_text(json.dumps(payload))

    loaded, _digest = mod._load_inventory_manifest(f"artifact:{manifest}")

    assert [item["id"] for item in loaded["items"] if item["kind"] == "endpoint"] == ["endpoint-1"]
    persisted = json.loads(manifest.read_text())
    assert persisted == payload


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("http://host.docker.internal:4220/login", "registered target"),
        ("/relative/path", "absolute HTTP"),
        ("file:///etc/passwd", "absolute HTTP"),
    ],
)
def test_inventory_url_normalization_rejects_wrong_boundary_and_malformed_routes(value, message):
    with pytest.raises(ValueError, match=message):
        mod._canonical_inventory_url(value, "http://host.docker.internal:4280")


def test_inventory_url_normalization_accepts_target_bound_filesystem_looking_route():
    assert mod._canonical_inventory_url(
        "http://host.docker.internal:4280/etc/passwd",
        "http://host.docker.internal:4280",
    ) == "http://host.docker.internal:4280/etc/passwd"


def test_bound_executable_target_corrects_model_copied_port(monkeypatch):
    plan = mod.OperationPlan(
        objective="Test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assess", status="active")],
        targets=[mod.OperationTarget(
            target_id="target-1",
            value="http://host.docker.internal:4280",
            type="network",
        )],
    )
    task = mod.Task(
        task_uid="task-1",
        title="Assess",
        objective="Assess target",
        acceptance=make_acceptance(),
        phase=1,
        status="active",
        target_scope="subset",
        target_ids=["target-1"],
    )
    store = Mock()
    store.get_tasks.return_value = [task]
    monkeypatch.setattr(mod, "_get_active_plan", lambda: plan)
    monkeypatch.setattr(mod, "_get_database_store", lambda: store)
    monkeypatch.setattr(mod, "_operation_id", lambda: "operation")

    assert (
        mod.resolve_bound_executable_target("http://host.docker.internal:4220")
        == "http://host.docker.internal:4280"
    )


def test_coverage_route_grouping_does_not_expand_with_context_window():
    manifest = {
        "items": [
            {
                "id": f"endpoint-{index}",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": f"http://target.test/{index}",
            }
            for index in range(20)
        ]
    }

    at_48k = mod._coverage_route_groups(manifest, prompt_token_limit=48_000)
    at_200k = mod._coverage_route_groups(manifest, prompt_token_limit=200_000)

    assert at_48k == at_200k
    assert len(at_48k) == 20


def test_coverage_route_grouping_keeps_orphan_parameters_as_inventory_only():
    manifest = {
        "items": [
            {
                "id": "endpoint-1",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": "https://target.test/search",
            },
            {
                "id": "parameter-1",
                "target_id": "target-1",
                "kind": "parameter",
                "value": "query",
                "attributes": {"endpoint_id": "endpoint-1"},
            },
            {
                "id": "parameter-2",
                "target_id": "target-1",
                "kind": "parameter",
                "value": "orphaned_parameter",
            },
            {
                "id": "parameter-3",
                "target_id": "target-1",
                "kind": "parameter",
                "value": "https://target.test/looks-like-a-route",
            },
        ]
    }

    groups = mod._coverage_route_groups(manifest, prompt_token_limit=48_000)

    assert groups == [
        (
            "target-1",
            "endpoint",
            "https://target.test/search",
            ["endpoint-1", "parameter-1"],
        )
    ]


def test_create_tasks_binds_canonical_manifest_per_route_independent_of_context(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "large-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [
            {
                "id": f"endpoint-{index}",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": f"http://target.test/{index}",
                "attributes": {},
            }
            for index in range(25)
        ],
        "unassessed_gaps": [],
    }))
    producer = mod.Task(
        task_uid="inventory-task",
        title="Inventory",
        objective="Produce inventory",
        acceptance=make_acceptance("produce-inventory"),
        evidence=[str(manifest)],
        phase=1,
        status="done",
    )
    store.store_task("op1", producer)

    result = mod.build_create_tasks_tool(prompt_token_limit=48_000)(tasks=[{
        "title": "Assess inventory",
        "objective": "Assess every frozen inventory item",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Record a terminal disposition for every assigned item"}],
    }])

    assert json.loads(result)["created_count"] == 25
    route_tasks = [task for task in store.tasks if task.task_uid != "inventory-task"]
    assert all(len(task.acceptance.basis.item_ids) == 1 for task in route_tasks)
    assert route_tasks[0].title == "Assess endpoint http://target.test/0 [target-1]"
    assert route_tasks[-1].title == "Assess endpoint http://target.test/24 [target-1]"
    canonical_manifest = mod.canonical_artifact_reference(str(manifest))
    assert all(task.acceptance.basis.source_refs == (canonical_manifest,) for task in route_tasks)


@pytest.mark.parametrize("requires_hypotheses", [False, True])
def test_bound_create_tasks_tool_limits_snapshot_fanout_to_assigned_batch(fake_memory_client, requires_hypotheses):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "batched-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [
            {
                "id": f"endpoint-{index}",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": f"http://target.test/{index}",
                "attributes": {},
            }
            for index in range(3)
        ],
        "unassessed_gaps": [],
    }))
    canonical_manifest = mod.canonical_artifact_reference(str(manifest))
    create_tool = mod.build_create_tasks_tool(
        requires_hypotheses=requires_hypotheses,
        prompt_token_limit=48_000,
        coverage_item_ids={"endpoint-0", "endpoint-1"},
        expected_snapshot_ref=canonical_manifest,
        phase_title="Trust Boundary & Workflow Mapping",
        phase_objective=(
            "Map authentication mechanisms and authorization boundaries across key workflows "
            "in the baseline inventory."
        ),
    )

    result = create_tool(tasks=[{
        "title": "Assess inventory batch",
        "objective": "Assess every assigned frozen inventory item",
        "methods": [],
        "limits": {},
        "snapshot_refs": [canonical_manifest],
        "criteria": [{"description": "Record a terminal disposition for every assigned item"}],
        "workstream": "trust_boundary_mapping",
    }])

    assert json.loads(result)["created_count"] == 2
    assert {
        item_id
        for task in store.tasks
        for item_id in task.acceptance.basis.item_ids
    } == {"endpoint-0", "endpoint-1"}
    assert all(task.title.startswith("Trust Boundary & Workflow Mapping: Assess endpoint") for task in store.tasks)
    assert all("Map authentication mechanisms" in task.objective for task in store.tasks)
    assert all("Trust Boundary & Workflow Mapping" in task.acceptance.criteria[0].description for task in store.tasks)
    assert all(
        any(req.kind == "hypothesis_set" for req in task.acceptance.criteria[0].evidence_requirements)
        == requires_hypotheses for task in store.tasks
    )


def test_hypothesis_producer_requires_frozen_snapshot_before_persistence(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target", current_phase=1, total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Hypotheses", status="active", produces_hypotheses=True)],
    )
    proposal = task_proposal("Develop hypotheses", "Develop future tests", "hypotheses")
    with pytest.raises(ValueError, match="require assigned frozen inventory"):
        mod.build_create_tasks_submitter(requires_hypotheses=True)([proposal])
    assert not store.tasks


def test_native_hypothesis_role_repair_still_requires_controller_snapshot_acceptance(fake_memory_client):
    from modules.agents.structured_outputs import TaskProposalBatchOutput
    from modules.config.models.structured_output import StructuredOutputValidationError, validate_structured_json

    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Develop controlled hypotheses", current_phase=4, total_phases=1,
        phases=[mod.PlanPhase(id=4, title="Hypotheses", status="active", produces_hypotheses=True)],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "hypothesis-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [{"id": "endpoint-1", "target_id": "target-1", "kind": "endpoint",
                   "value": "http://target.test/route", "attributes": {}}],
        "unassessed_gaps": [],
    }))
    reference = mod.canonical_artifact_reference(str(manifest))
    payload = {"tasks": [{
        "title": "Generate controlled hypotheses", "objective": "Develop future tests for the assigned frozen unit",
        "task_role": "hypothesis", "snapshot_refs": [reference], "methods": [], "limits": {},
        "workstream": "hypothesis_generation", "criteria": [{"description": "Record hypotheses and controls"}],
    }]}
    with pytest.raises(StructuredOutputValidationError, match="task_role"):
        validate_structured_json(TaskProposalBatchOutput, json.dumps(payload))
    assert not store.tasks

    payload["tasks"][0]["task_role"] = "mapping"
    corrected = validate_structured_json(TaskProposalBatchOutput, json.dumps(payload))
    submit = mod.build_create_tasks_submitter(
        requires_hypotheses=True, coverage_item_ids={"endpoint-1"}, expected_snapshot_ref=reference,
    )
    other_manifest = manifest.with_name("other-inventory.json")
    other_manifest.write_bytes(manifest.read_bytes())
    wrong_reference = corrected.tasks[0].model_copy(
        update={"snapshot_refs": [mod.canonical_artifact_reference(str(other_manifest))]},
    )
    with pytest.raises(ValueError, match="snapshot"):
        submit([wrong_reference])
    assert not store.tasks
    assert json.loads(submit(corrected.tasks))["created_count"] == 1
    task = store.tasks[0]
    assert task.phase == 4
    assert task.acceptance.basis.kind == "snapshot"
    assert task.acceptance.basis.item_ids == ("endpoint-1",)
    assert any(req.kind == "hypothesis_set" for req in task.acceptance.criteria[0].evidence_requirements)


def test_bound_create_tasks_tool_rejects_preflight_batch_before_persisting(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )

    def reject_unavailable_capability(_proposals):
        raise ValueError("task_preflight:execution_capability: no available runtime capability for crawl")

    create_tool = mod.build_create_tasks_tool(
        proposal_preflight_validator=reject_unavailable_capability,
        reject_duplicate_proposals=True,
    )

    with pytest.raises(ValueError, match="task_preflight:execution_capability"):
        create_tool(tasks=[{
            "title": "Crawl target",
            "objective": "Perform bounded crawling",
            "methods": ["crawl"],
            "limits": {"max_requests": 5},
            "criteria": [{"description": "Store bounded crawl evidence"}],
            "target_ids": ["target-1"],
        }])

    assert store.tasks == []


def test_bound_create_tasks_tool_rejects_duplicate_preflight_batch(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    proposal = {
        "title": "Request target",
        "objective": "Perform one bounded request",
        "methods": ["request"],
        "limits": {"max_requests": 1},
        "criteria": [{"description": "Store the response artifact"}],
        "target_ids": ["target-1"],
    }

    mod.build_create_tasks_tool()(tasks=[proposal])

    with pytest.raises(ValueError, match="task_preflight:duplicate_task"):
        mod.build_create_tasks_tool(reject_duplicate_proposals=True)(tasks=[proposal])

    assert len(store.tasks) == 1
    assert all("baseline inventory" not in task.objective.lower() for task in store.tasks)
    assert all("baseline inventory" not in task.acceptance.criteria[0].description.lower() for task in store.tasks)
    assert all("key workflows" not in task.acceptance.criteria[0].description.lower() for task in store.tasks)


def test_bound_create_tasks_tool_fans_out_distinct_snapshot_workstreams_atomically(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "single-proposal-batch.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [
            {
                "id": "endpoint-0",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": "http://target.test/one",
                "attributes": {},
            },
            {
                "id": "endpoint-1",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": "http://target.test/two",
                "attributes": {},
            },
        ],
        "unassessed_gaps": [],
    }))
    canonical_manifest = mod.canonical_artifact_reference(str(manifest))
    proposal = {
        "title": "Assess inventory batch",
        "objective": "Assess every assigned frozen inventory item",
        "methods": [],
        "limits": {},
        "snapshot_refs": [canonical_manifest],
        "criteria": [{"description": "Record a terminal disposition for every assigned item"}],
        "workstream": "unauthenticated_baseline",
    }
    create_tool = mod.build_create_tasks_tool(
        coverage_item_ids={"endpoint-0", "endpoint-1"},
        expected_snapshot_ref=canonical_manifest,
        phase_title="Trust Boundary & Workflow Mapping",
        phase_objective="Map authentication mechanisms, authorization boundaries, and critical workflows",
    )

    generic_proposal = {
        **proposal,
        "objective": "Assess the assigned endpoint",
        "criteria": [{"description": "Assess the assigned endpoint"}],
    }
    with pytest.raises(ValueError, match="generic endpoint assessment"):
        create_tool(tasks=[generic_proposal])

    with pytest.raises(ValueError, match="declare a non-empty workstream"):
        create_tool(tasks=[{key: value for key, value in proposal.items() if key != "workstream"}])

    with pytest.raises(ValueError, match="distinct snapshot proposal workstreams"):
        create_tool(tasks=[proposal, {**proposal, "title": "Duplicate workstream"}])

    authorization = {
        **proposal,
        "title": "Assess authorization controls",
        "objective": "Assess authorization boundaries for every assigned frozen inventory item",
        "criteria": [{"description": "Record authorization-boundary dispositions for every assigned item"}],
        "workstream": "authorization_comparison",
    }

    result = json.loads(create_tool(tasks=[proposal, authorization]))

    assert result == {"complete": True, "created_count": 4, "duplicate_count": 0}
    assert {task.recovery_context["coverage_family"] for task in store.tasks} == {
        "unauthenticated_baseline",
        "authorization_comparison",
    }
    assert {task.acceptance.basis.item_ids for task in store.tasks} == {("endpoint-0",), ("endpoint-1",)}


@pytest.mark.parametrize("required_methods", [(), ("request",)])
def test_bound_create_tasks_tool_resolves_controller_ownership_per_snapshot_group(fake_memory_client, required_methods):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "controller-ownership-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [
            {
                "id": "endpoint-0",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": "http://target.test/",
                "attributes": {"interaction": {"operations": ["GET"]}},
            },
            {
                "id": "technology-bootstrap",
                "target_id": "target-1",
                "kind": "technology",
                "value": "Bootstrap",
                "attributes": {},
            },
        ],
        "unassessed_gaps": [],
    }))
    canonical_manifest = mod.canonical_artifact_reference(str(manifest))
    proposal = {
        "title": "Preserve unauthenticated baseline",
        "objective": "Record a baseline disposition for every assigned frozen inventory item",
        "methods": [],
        "limits": {},
        "snapshot_refs": [canonical_manifest],
        "criteria": [{"description": "Record a terminal disposition for every assigned item"}],
        "workstream": "Unauthenticated Baseline",
    }

    def resolve_owner(_contract, _proposal, inventory, item_ids, _targets):
        items = {item["id"]: item for item in inventory["items"]}
        return "controller" if items[item_ids[0]]["kind"] == "endpoint" else "executor"

    create_tool = mod.build_create_tasks_tool(
        coverage_item_ids={"endpoint-0", "technology-bootstrap"},
        expected_snapshot_ref=canonical_manifest,
        phase_title="Authentication Coverage",
        phase_objective="Preserve unauthenticated baselines",
        phase_task_contract=PhaseTaskContract(
            module="web",
            phase_id=1,
            mode="fanout",
            min_mapping_tasks=1,
            mapping_workstreams=frozenset({"unauthenticated_baseline"}),
            controller_mapping_workstreams=frozenset({"unauthenticated_baseline"}),
            required_methods_by_workstream={"unauthenticated_baseline": required_methods},
        ),
        execution_owner_resolver=resolve_owner,
    )

    result = json.loads(create_tool(tasks=[proposal]))

    assert result == {"complete": True, "created_count": 2, "duplicate_count": 0}
    owners_by_item_id = {
        task.acceptance.basis.item_ids[0]: task.recovery_context["phase_task_contract"]["execution_owner"]
        for task in store.tasks
    }
    assert owners_by_item_id == {"endpoint-0": "controller", "technology-bootstrap": "executor"}
    for task in store.tasks:
        requirements = task.acceptance.criteria[0].execution_requirements
        assert bool(requirements) is bool(required_methods)
        if required_methods:
            assert requirements[0].capabilities == required_methods
            assert requirements[0].item_ids == task.acceptance.basis.item_ids
            assert requirements[0].subject_ref == "target:target-1"
    assert {task.recovery_context["phase_task_contract"]["workstream"] for task in store.tasks} == {
        "unauthenticated_baseline"
    }


def test_bound_create_tasks_tool_rejects_wrong_snapshot_and_split_route(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "atomic-route-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [
            {
                "id": "endpoint-0",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": "http://target.test/login.php",
                "attributes": {},
            },
            {
                "id": "parameter-0",
                "target_id": "target-1",
                "kind": "parameter",
                "value": "username",
                "attributes": {"endpoint_id": "endpoint-0"},
            },
        ],
        "unassessed_gaps": [],
    }))
    canonical_manifest = mod.canonical_artifact_reference(str(manifest))
    proposal = {
        "title": "Assess inventory batch",
        "objective": "Assess every assigned frozen inventory item",
        "methods": [],
        "limits": {},
        "snapshot_refs": [canonical_manifest],
        "criteria": [{"description": "Record a terminal disposition for every assigned item"}],
        "workstream": "route_validation",
    }

    wrong_snapshot_tool = mod.build_create_tasks_tool(
        coverage_item_ids={"endpoint-0", "parameter-0"},
        expected_snapshot_ref="artifact:artifacts/other.json",
    )
    with pytest.raises(ValueError, match="requires snapshot reference"):
        wrong_snapshot_tool(tasks=[proposal])

    split_route_tool = mod.build_create_tasks_tool(
        coverage_item_ids={"endpoint-0"},
        expected_snapshot_ref=canonical_manifest,
    )
    with pytest.raises(ValueError, match="split an atomic inventory route group"):
        split_route_tool(tasks=[proposal])


def test_create_tasks_coverage_retry_excludes_previously_dispositioned_items(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "retry-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [
            {
                "id": f"endpoint-{index}",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": f"http://target.test/{index}",
                "attributes": {},
            }
            for index in range(3)
        ],
        "unassessed_gaps": [],
    }))
    first_payload = {
        "title": "Assess inventory",
        "objective": "Assess every frozen inventory item",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Record every assigned disposition"}],
    }
    mod.create_tasks([first_payload])
    created = list(store.tasks)
    first = replace(created[0], status="partial_failure")
    for task in created:
        store.store_task("op1", replace(task, status="partial_failure"))
    store.acceptance_results[first.task_uid] = [mod.AcceptanceResult(
        criterion_id=first.acceptance.criteria[0].id,
        status="satisfied",
        disposition="observation",
        summary="One item assessed",
        evidence_refs=(f"artifact:{manifest}",),
        coverage=(mod.CoverageResult(
            item_id="endpoint-0",
            status="assessed_negative",
            evidence_refs=(f"artifact:{manifest}",),
        ),),
    )]

    result = mod.create_tasks([first_payload])

    assert json.loads(result)["created_count"] == 2
    assert [task.acceptance.basis.item_ids for task in store.tasks[-2:]] == [
        ("endpoint-1",),
        ("endpoint-2",),
    ]


def test_bound_snapshot_coverage_families_remain_independently_eligible(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess inventory",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = Path(mod._operation_output_root()) / "coverage-family-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [
            {
                "id": f"endpoint-{index}",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": f"http://target.test/{index}",
                "attributes": {},
            }
            for index in range(2)
        ],
        "unassessed_gaps": [],
    }))
    canonical_manifest = mod.canonical_artifact_reference(str(manifest))
    create_tool = mod.build_create_tasks_tool(
        coverage_item_ids={"endpoint-0", "endpoint-1"},
        expected_snapshot_ref=canonical_manifest,
        phase_title="Attack Hypotheses",
        phase_objective="Develop independently testable attack hypotheses for the frozen inventory.",
    )
    xss = {
        "title": "Develop XSS hypotheses",
        "objective": "Develop XSS hypotheses for every assigned frozen inventory item",
        "methods": [],
        "limits": {},
        "snapshot_refs": [canonical_manifest],
        "criteria": [{"description": "Record XSS hypotheses for every assigned item"}],
        "workstream": "xss",
    }
    lfi = {
        **xss,
        "title": "Develop LFI hypotheses",
        "objective": "Develop LFI hypotheses for every assigned frozen inventory item",
        "criteria": [{"description": "Record LFI hypotheses for every assigned item"}],
        "workstream": "lfi",
    }

    assert json.loads(create_tool(tasks=[xss]))["created_count"] == 2
    for task in store.tasks:
        store.acceptance_results[task.task_uid] = [mod.AcceptanceResult(
            criterion_id=task.acceptance.criteria[0].id,
            status="satisfied",
            disposition="observation",
            summary="XSS hypothesis coverage recorded",
            evidence_refs=(canonical_manifest,),
            coverage=tuple(
                mod.CoverageResult(
                    item_id=item_id,
                    status="assessed_negative",
                    evidence_refs=(canonical_manifest,),
                )
                for item_id in task.acceptance.basis.item_ids
            ),
        )]

    later_create_tool = mod.build_create_tasks_tool(
        coverage_item_ids={"endpoint-0", "endpoint-1"},
        expected_snapshot_ref=canonical_manifest,
        phase_title="Attack Hypotheses",
        phase_objective="Develop independently testable attack hypotheses for the frozen inventory.",
    )
    result = json.loads(later_create_tool(tasks=[lfi]))

    assert result == {"complete": True, "created_count": 2, "duplicate_count": 0}
    assert [task.recovery_context["coverage_family"] for task in store.tasks[-2:]] == ["lfi", "lfi"]


def test_create_tasks_rejects_semantic_cross_phase_duplicate(fake_memory_client):
    _client, store = fake_memory_client
    manifest = Path(mod._operation_output_root()) / "cross-phase-inventory.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [{
            "id": "endpoint-login",
            "target_id": "target-1",
            "kind": "endpoint",
            "value": "http://target.test/login",
            "attributes": {},
        }],
        "unassessed_gaps": [],
    }))
    phases = [
        mod.PlanPhase(id=1, title="Mapping", status="active"),
        mod.PlanPhase(id=2, title="Assessment", status="pending"),
    ]
    store.plan = mod.OperationPlan(
        objective="Map and assess inventory",
        current_phase=1,
        total_phases=2,
        phases=phases,
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    payload = {
        "title": "Assess inventory",
        "objective": "Assess every frozen inventory item",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Record every assigned disposition"}],
    }

    assert json.loads(mod.create_tasks([payload]))["created_count"] == 1
    phase_one_task = replace(store.tasks[0], status="done")
    store.store_task("op1", phase_one_task)
    store.acceptance_results[phase_one_task.task_uid] = [mod.AcceptanceResult(
        criterion_id=phase_one_task.acceptance.criteria[0].id,
        status="assessed_negative",
        disposition="no_vulnerability",
        summary="Mapped in phase one",
        evidence_refs=(f"artifact:{manifest}",),
        coverage=(mod.CoverageResult(
            item_id="endpoint-login",
            status="assessed_negative",
            evidence_refs=(f"artifact:{manifest}",),
        ),),
    )]
    store.plan = replace(
        store.plan,
        current_phase=2,
        phases=[
            replace(phases[0], status="done"),
            replace(phases[1], status="active"),
        ],
    )

    result = json.loads(mod.create_tasks([payload]))

    assert result["created_count"] == 0
    assert result["duplicate_count"] == 1
    assert len(store.tasks) == 1


def test_cross_phase_identity_ignores_controller_owned_phase_reference():
    phase_one = make_acceptance()
    phase_two = mod.AcceptanceContract(
        mode=phase_one.mode,
        basis=replace(phase_one.basis, source_refs=["target:target-1", "plan:phase-2"]),
        criteria=phase_one.criteria,
    )

    first = mod._semantic_cross_phase_task_identity(
        "Run bounded discovery",
        "Discover the same surface",
        phase_one,
        "subset",
        ["target-1"],
    )
    second = mod._semantic_cross_phase_task_identity(
        "Run bounded discovery",
        "Discover the same surface",
        phase_two,
        "subset",
        ["target-1"],
    )

    assert first == second


def test_bound_create_tasks_tool_keeps_duplicate_only_call_correctable(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
    )
    duplicate = task_proposal("Existing task", "Inspect target", "existing")
    mod.create_tasks([duplicate])
    create_tool = mod.build_create_tasks_tool()

    assert json.loads(create_tool(tasks=[duplicate]))["created_count"] == 0
    distinct = task_proposal("Distinct task", "Inspect another behavior", "distinct")
    assert json.loads(create_tool(tasks=[distinct]))["created_count"] == 1
    with pytest.raises(ValueError, match="already completed"):
        create_tool(tasks=[distinct])


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("complete", "satisfied"),
        ("completed", "satisfied"),
        ("success", "satisfied"),
        ("successful", "satisfied"),
        ("negative", "assessed_negative"),
        ("no-finding", "assessed_negative"),
        ("no vulnerability", "assessed_negative"),
        ("not_vulnerable", "assessed_negative"),
        ("unreachable", "inaccessible"),
        ("not accessible", "inaccessible"),
        ("out-of-scope", "excluded"),
        ("duplicated", "duplicate"),
    ],
)
def test_acceptance_status_aliases_are_normalized(value, expected):
    assert mod._normalize_acceptance_status_alias(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("assessed_negative", "no_vulnerability"),
        ("negative", "no_vulnerability"),
        ("no finding", "no_vulnerability"),
        ("no-vuln", "no_vulnerability"),
        ("not_vulnerable", "no_vulnerability"),
        ("informational", "observation"),
        ("finding", "finding_candidate"),
        ("candidate", "finding_candidate"),
        ("existing", "existing_finding"),
        ("duplicate finding", "existing_finding"),
    ],
)
def test_acceptance_disposition_aliases_are_normalized(value, expected):
    assert mod._normalize_acceptance_disposition_alias(value) == expected


def test_detect_secret_exposures_returns_only_redaction_safe_fingerprints(fake_memory_client):
    artifact = Path(mod._operation_output_root()) / "artifacts" / "target-config.txt"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    secret = "postgres://user:password@db.example.test:5432/app"
    artifact.write_text(f"HTTP/1.1 200 OK\n\n{{\"database\":\"{secret}\"}}", encoding="utf-8")

    exposures = mod.detect_secret_exposures("artifact:artifacts/target-config.txt")

    assert any(exposure.kind == "connection_string" for exposure in exposures)
    assert secret not in str(exposures)
    assert all(len(exposure.digest) == 64 for exposure in exposures)


def test_detect_secret_exposures_returns_first_match_location_without_value(fake_memory_client):
    artifact = Path(mod._operation_output_root()) / "artifacts" / "located-secret.txt"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    secret = "named-secret-value-123"
    prefix = "password=\""
    artifact.write_text(f"header\n{prefix}{secret}\npassword=\"{secret}\"\n", encoding="utf-8")

    exposures = mod.detect_secret_exposures("artifact:artifacts/located-secret.txt")
    named_secret = next(item for item in exposures if item.kind == "named_secret")

    assert (named_secret.line_number, named_secret.column_start, named_secret.column_end) == (
        2,
        len(prefix) + 1,
        len(prefix) + len(secret) + 1,
    )
    assert secret not in str(named_secret)
    assert len([item for item in exposures if item.kind == "named_secret"]) == 1


def test_detect_secret_exposures_ignores_redacted_and_short_placeholder_values(fake_memory_client):
    artifact = Path(mod._operation_output_root()) / "artifacts" / "redacted-config.txt"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text('api_key="redacted"\npassword=example\ntoken=short', encoding="utf-8")

    assert mod.detect_secret_exposures("artifact:artifacts/redacted-config.txt") == []


def test_secret_exposure_assertion_validates_without_persisting_raw_value(fake_memory_client):
    artifact = Path(mod._operation_output_root()) / "artifacts" / "key-config.txt"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    secret = "AIzaSyD2wIxpYCuNI0Zjt8kChs2hLTS5abVQfRQ"
    artifact.write_text(f'{{"googlemaps":"{secret}"}}', encoding="utf-8")
    exposure = mod.detect_secret_exposures("artifact:artifacts/key-config.txt")[0]

    assertions = mod._validated_evidence_assertions(
        [{
            "artifact": "artifact:artifacts/key-config.txt",
            "type": "secret_exposure",
            "kind": exposure.kind,
            "digest": exposure.digest,
        }],
        ["artifact:artifacts/key-config.txt"],
        require_one=True,
    )

    assert assertions[0]["digest"] == exposure.digest
    assert secret not in str(assertions)


def test_secret_exposure_assertion_validates_source_location_but_excludes_it_from_predicate(fake_memory_client):
    artifacts = Path(mod._operation_output_root()) / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    secret = "AIzaSyD2wIxpYCuNI0Zjt8kChs2hLTS5abVQfRQ"
    original = artifacts / "original-key.txt"
    fresh = artifacts / "fresh-key.txt"
    original.write_text(f"config\napi_key=\"{secret}\"\n", encoding="utf-8")
    fresh.write_text(f"header\n\napi_key=\"{secret}\"\n", encoding="utf-8")
    original_ref = "artifact:artifacts/original-key.txt"
    fresh_ref = "artifact:artifacts/fresh-key.txt"
    exposure = next(item for item in mod.detect_secret_exposures(original_ref) if item.kind == "named_secret")
    fresh_exposure = next(item for item in mod.detect_secret_exposures(fresh_ref) if item.kind == "named_secret")
    assertion = {
        "artifact": original_ref,
        "type": "secret_exposure",
        "kind": exposure.kind,
        "digest": exposure.digest,
        "source_location": {
            "line_number": exposure.line_number,
            "column_start": exposure.column_start,
            "column_end": exposure.column_end,
        },
    }

    normalized = mod._validated_evidence_assertions([assertion], [original_ref], require_one=True)
    fresh_assertion = {
        **assertion,
        "artifact": fresh_ref,
        "source_location": {
            "line_number": fresh_exposure.line_number,
            "column_start": fresh_exposure.column_start,
            "column_end": fresh_exposure.column_end,
        },
    }

    assert normalized[0]["source_location"] == assertion["source_location"]
    assert mod._canonical_assertion_predicate(assertion) == mod._canonical_assertion_predicate(fresh_assertion)
    assert mod._matching_evidence_assertions(
        normalized,
        [fresh_assertion],
        [fresh_ref],
        mod._artifact_fingerprints([fresh_ref]),
    )


def test_secret_exposure_assertion_rejects_a_stale_source_location(fake_memory_client):
    artifact = Path(mod._operation_output_root()) / "artifacts" / "stale-location.txt"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    secret = "AIzaSyD2wIxpYCuNI0Zjt8kChs2hLTS5abVQfRQ"
    artifact.write_text(f"api_key=\"{secret}\"\n", encoding="utf-8")
    reference = "artifact:artifacts/stale-location.txt"
    exposure = next(item for item in mod.detect_secret_exposures(reference) if item.kind == "named_secret")

    with pytest.raises(ValueError, match="was not satisfied"):
        mod._validated_evidence_assertions(
            [{
                "artifact": reference,
                "type": "secret_exposure",
                "kind": exposure.kind,
                "digest": exposure.digest,
                "source_location": {
                    "line_number": 8,
                    "column_start": exposure.column_start,
                    "column_end": exposure.column_end,
                },
            }],
            [reference],
            require_one=True,
        )


def test_bound_acceptance_tool_normalizes_aliases_before_validation(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="alias-acceptance",
        title="Test aliases",
        objective="Record a negative assessment",
        acceptance=make_acceptance("alias-outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    result = mod.build_record_task_acceptance_tool(task.task_uid)(
        status="no-finding",
        disposition="assessed-negative",
        summary="No vulnerability was demonstrated",
        evidence_refs=[f"artifact:{manifest}"],
    )

    assert json.loads(result)["complete"] is True
    recorded = store.get_acceptance_results("op1", task.task_uid)[0]
    assert recorded.status == "assessed_negative"
    assert recorded.disposition == "no_vulnerability"


@pytest.mark.parametrize("target", ["https://target.test", "tcp://target.test:9000", "/workspace/source"])
@pytest.mark.parametrize("reconcile", [True, False])
def test_acceptance_reconciliation_is_protocol_neutral_and_precedes_publication(fake_memory_client, target, reconcile):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task("reconciled", "Assess", "Assess assigned subject", make_acceptance("reconciled"), 1, "active",
                    recovery_context={"subject": target})
    store.store_task("op1", task)
    calls = []

    def reconciler(current, payload):
        calls.append((current.task_uid, current.recovery_context["subject"]))
        assert payload["summary"] == "Actor result"
        return {**payload, "summary": "Controller result"} if reconcile else payload

    result = mod.build_record_task_acceptance_tool(task.task_uid, acceptance_reconciler=reconciler)(
        status="satisfied", disposition="observation", summary="Actor result", evidence_refs=[f"artifact:{manifest}"],
    )
    assert json.loads(result)["complete"] is True
    recorded = store.get_acceptance_results("op1", task.task_uid)[0]
    assert recorded.summary == ("Controller result" if reconcile else "Actor result")
    assert calls == [(task.task_uid, target)]


def test_acceptance_reconciliation_failure_does_not_publish(fake_memory_client):
    _client, store = fake_memory_client
    task = mod.Task("reconcile-failed", "Assess", "Assess", make_acceptance("reconcile-failed"), 1, "active")
    store.store_task("op1", task)

    def reject(_task, _payload):
        raise ValueError("Completion proof unavailable")

    with pytest.raises(ValueError, match="Completion proof unavailable"):
        mod.build_record_task_acceptance_tool(task.task_uid, acceptance_reconciler=reject)(
            status="satisfied", disposition="observation", summary="Actor result", evidence_refs=["artifact:missing"],
        )
    assert store.get_acceptance_results("op1", task.task_uid) == []


def test_acceptance_artifact_is_snapshotted_to_task_owned_storage(fake_memory_client, monkeypatch):
    _client, store = fake_memory_client
    snapshot_logs = []
    monkeypatch.setattr(mod.logger, "info", lambda message, *args: snapshot_logs.append((message, args)))
    artifact = Path(mod._operation_output_root()) / "artifacts" / "shared-result.txt"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("first result")
    task = mod.Task(
        task_uid="owned-artifact",
        title="Record immutable result",
        objective="Record the result",
        acceptance=mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(
                kind="snapshot",
                description="one artifact",
                source_refs=["target:target-1"],
            ),
            criteria=[mod.AcceptanceCriterion(
                id="criterion-1",
                description="Retain one result",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)],
            )],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    mod.build_record_task_acceptance_tool(task.task_uid)(
        status="satisfied",
        disposition="observation",
        summary="Result retained",
        evidence_refs=["artifact:artifacts/shared-result.txt"],
    )

    recorded = store.get_acceptance_results("op1", task.task_uid)[0]
    assert recorded.evidence_refs[0].startswith("artifact:artifacts/task_evidence/")
    assert Path(mod._artifact_path_from_ref(recorded.evidence_refs[0])).read_text() == "first result"
    assert any(
        "operation_root=%s" in message
        and str(mod._operation_output_root()) in str(args)
        and "task_evidence" in str(args[-1])
        for message, args in snapshot_logs
    )
    artifact.write_text("later task replacement")
    assert Path(mod._artifact_path_from_ref(recorded.evidence_refs[0])).read_text() == "first result"


def test_acceptance_rejects_unverifiable_task_evidence_snapshot(fake_memory_client, monkeypatch):
    _client, store = fake_memory_client
    artifact = Path(mod._operation_output_root()) / "artifacts" / "shared-result.txt"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("expected result")
    task = mod.Task(
        task_uid="corrupt-owned-artifact",
        title="Record immutable result",
        objective="Record the result",
        acceptance=mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(
                kind="snapshot",
                description="one artifact",
                source_refs=["target:target-1"],
            ),
            criteria=[mod.AcceptanceCriterion(
                id="criterion-1",
                description="Retain one result",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)],
            )],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    def write_corrupt_snapshot(_source, destination):
        Path(destination).write_text("corrupted result")
        return str(destination)

    monkeypatch.setattr(mod.shutil, "copy2", write_corrupt_snapshot)

    with pytest.raises(mod.TaskEvidenceSnapshotVerificationError, match="digest mismatch"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Result retained",
            evidence_refs=["artifact:artifacts/shared-result.txt"],
        )

    assert store.get_acceptance_results("op1", task.task_uid) == []


def test_acceptance_classifies_missing_source_artifact_for_controller_repair(fake_memory_client):
    _client, store = fake_memory_client
    task = mod.Task(
        task_uid="missing-owned-artifact",
        title="Record immutable result",
        objective="Record the result",
        acceptance=mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(
                kind="snapshot",
                description="one artifact",
                source_refs=["target:target-1"],
            ),
            criteria=[mod.AcceptanceCriterion(
                id="criterion-1",
                description="Retain one result",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)],
            )],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    with pytest.raises(mod.TaskEvidenceSnapshotVerificationError, match="SOURCE_UNAVAILABLE"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Result retained",
            evidence_refs=["artifact:artifacts/missing-result.txt"],
        )

    assert store.get_acceptance_results("op1", task.task_uid) == []


@pytest.mark.parametrize(
    ("failure", "expected_message"),
    [
        ("copy", "unable to copy snapshot"),
        ("not_file", "not a regular file"),
        ("source", "unable to prepare source snapshot"),
        ("read", "unable to read copied snapshot"),
        ("canonical", "copied snapshot is unavailable"),
    ],
)
def test_task_evidence_snapshot_wraps_io_and_canonicalization_failures(tmp_path, monkeypatch, failure, expected_message):
    operation_root = tmp_path / "operation"
    source = operation_root / "artifacts" / "result.txt"
    source.parent.mkdir(parents=True)
    source.write_text("expected result")
    task = SimpleNamespace(task_uid="snapshot-failure")
    monkeypatch.setattr(mod, "_operation_output_root", lambda: str(operation_root))
    monkeypatch.setattr(mod, "_artifact_path_from_ref", lambda _reference: str(source))

    if failure == "copy":
        def fail_copy(_source, _destination):
            raise OSError("copy failed")

        monkeypatch.setattr(mod.shutil, "copy2", fail_copy)
    elif failure == "not_file":
        monkeypatch.setattr(mod.shutil, "copy2", lambda _source, _destination: None)
    elif failure == "read":
        original_read_bytes = Path.read_bytes

        def fail_destination_read(path):
            if "task_evidence" in path.parts:
                raise OSError("read failed")
            return original_read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", fail_destination_read)
    elif failure == "source":
        monkeypatch.setattr(Path, "read_bytes", lambda _path: (_ for _ in ()).throw(OSError("read failed")))
    else:
        monkeypatch.setattr(
            mod,
            "canonical_artifact_reference",
            lambda _reference: (_ for _ in ()).throw(ValueError("snapshot disappeared")),
        )

    with pytest.raises(mod.TaskEvidenceSnapshotVerificationError, match=expected_message):
        mod._snapshot_task_artifact_reference(task, "artifact:artifacts/result.txt")


def test_endpoint_coverage_acceptance_rejects_manifest_as_subject_evidence(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="endpoint-evidence",
        title="Assess inventory endpoint",
        objective="Assess the frozen endpoint",
        acceptance=mod.AcceptanceContract(
            mode="coverage",
            basis=mod.AcceptanceBasis(
                kind="snapshot",
                description="one endpoint",
                source_refs=[f"artifact:{manifest}"],
                item_ids=["endpoint-1"],
            ),
            criteria=[mod.AcceptanceCriterion(
                id="criterion-1",
                description="Assess the selected endpoint",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)],
            )],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    with pytest.raises(ValueError, match="cannot prove a single endpoint assessment"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Assessment complete",
            evidence_refs=[f"artifact:{manifest}"],
        )

    assert store.get_acceptance_results("op1", task.task_uid) == []


@pytest.mark.parametrize(
    ("evidence_requirement", "additional_reference"),
    [
        (mod.EvidenceRequirement(kind="artifact", min_count=1), "artifact:artifacts/endpoint-assessment.txt"),
        (mod.EvidenceRequirement(kind="durable_evidence", min_count=1), "memory:m1"),
    ],
)
def test_endpoint_coverage_acceptance_allows_subject_evidence_alongside_manifest(
    fake_memory_client,
    evidence_requirement,
    additional_reference,
):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    _loaded_manifest, snapshot_hash = mod._load_inventory_manifest(f"artifact:{manifest}")
    if additional_reference.startswith("artifact:"):
        artifact = Path(mod._operation_output_root()) / "artifacts" / "endpoint-assessment.txt"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("Endpoint-specific assessment result", encoding="utf-8")
    task = mod.Task(
        task_uid=f"endpoint-mixed-evidence-{evidence_requirement.kind}",
        title="Assess inventory endpoint",
        objective="Assess the frozen endpoint",
        acceptance=mod.AcceptanceContract(
            mode="coverage",
            basis=mod.AcceptanceBasis(
                kind="snapshot",
                description="one endpoint",
                source_refs=[f"artifact:{manifest}"],
                snapshot_hash=snapshot_hash,
                item_ids=["endpoint-1"],
            ),
            criteria=[mod.AcceptanceCriterion(
                id="criterion-1",
                description="Assess the selected endpoint",
                evidence_requirements=[evidence_requirement],
            )],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    result = json.loads(
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Endpoint assessment complete",
            evidence_refs=[f"artifact:{manifest}", additional_reference],
        )
    )

    assert result["complete"] is True


def test_controller_execution_evidence_is_required_before_acceptance(fake_memory_client):
    _client, store = fake_memory_client
    artifact = _write_inventory_manifest()
    execution_artifact = Path(mod._operation_output_root()) / "artifacts" / "execution-result.txt"
    execution_artifact.parent.mkdir(parents=True, exist_ok=True)
    execution_artifact.write_text("controller-validated execution")
    task = mod.Task(
        task_uid="execution-receipt",
        title="Execute one bounded check",
        objective="Perform the assigned check",
        acceptance=mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(kind="snapshot", description="bounded", source_refs=["target:target-1"]),
            criteria=[mod.AcceptanceCriterion(
                id="criterion-1",
                description="Preserve a terminal result",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)],
                execution_requirements=[mod.ExecutionRequirement(
                    id="criterion-1-execution-1",
                    description="Execute the assigned check against /api/example.",
                    subject_ref="/api/example",
                )],
            )],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    with pytest.raises(ValueError, match="Execution evidence is required before acceptance"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="assessed_negative",
            disposition="no_vulnerability",
            summary="No vulnerability demonstrated",
            evidence_refs=[f"artifact:{artifact}"],
        )

    resolver_calls = []

    def resolve(current_task, criterion):
        resolver_calls.append((current_task.task_uid, criterion.id))
        return {"criterion-1-execution-1": [f"artifact:{execution_artifact}"]}

    result = mod.build_record_task_acceptance_tool(
        task.task_uid,
        execution_evidence_resolver=resolve,
    )(
        status="assessed_negative",
        disposition="no_vulnerability",
        summary="No vulnerability demonstrated",
        evidence_refs=[f"artifact:{artifact}"],
    )
    assert json.loads(result)["complete"] is True
    assert resolver_calls == [(task.task_uid, "criterion-1")]
    recorded = store.get_acceptance_results("op1", task.task_uid)[0]
    assert len(recorded.evidence_refs) == 2
    assert {
        Path(mod._artifact_path_from_ref(reference)).read_text()
        for reference in recorded.evidence_refs
    } == {artifact.read_text(), "controller-validated execution"}


def test_acceptance_payload_is_retained_when_live_execution_proof_is_not_yet_visible(fake_memory_client):
    _client, store = fake_memory_client
    artifact = _write_inventory_manifest()
    task = mod.Task(
        task_uid="pending-controller-proof",
        title="Execute one bounded check",
        objective="Perform the assigned check",
        acceptance=mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(kind="snapshot", description="bounded", source_refs=["target:target-1"]),
            criteria=[mod.AcceptanceCriterion(
                id="criterion-1",
                description="Preserve a terminal result",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)],
                execution_requirements=[mod.ExecutionRequirement(
                    id="criterion-1-execution-1",
                    description="Execute the assigned check",
                    subject_ref="target:target-1",
                )],
            )],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    with pytest.raises(
        ValueError,
        match="Acceptance is incomplete: execution evidence is required before acceptance",
    ):
        mod.build_record_task_acceptance_tool(
            task.task_uid,
            execution_evidence_resolver=lambda _task, _criterion: {},
        )(
            status="assessed_negative",
            disposition="no_vulnerability",
            summary="No vulnerability demonstrated",
            evidence_refs=[f"artifact:{artifact}"],
        )

    persisted = next(item for item in store.get_tasks("op1") if item.task_uid == task.task_uid)
    assert persisted.recovery_context["pending_controller_acceptance"]["evidence_refs"] == [f"artifact:{artifact}"]
    assert persisted.recovery_context["pending_controller_acceptance"]["missing_requirement_ids"] == [
        "criterion-1-execution-1"
    ]
    assert store.get_acceptance_results("op1", task.task_uid) == []


def test_bound_acceptance_tool_runtime_schema_accepts_aliases_before_function_validation(fake_memory_client):
    _client, store = fake_memory_client
    task = mod.Task(
        task_uid="runtime-alias-acceptance",
        title="Runtime aliases",
        objective="Record an assessment",
        acceptance=make_acceptance("runtime-alias-outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid)
    assert mod.ASSESSMENT_OUTCOME_GUIDANCE in acceptance_tool.__doc__

    validated = acceptance_tool._metadata.validate_input({
        "status": "completed",
        "disposition": "assessed-negative",
        "summary": "No vulnerability was demonstrated",
        "evidence_refs": ["artifact:artifacts/result.txt"],
    })

    assert validated["status"] == "completed"
    assert validated["disposition"] == "assessed-negative"
    delimited_input = {
        "status": "satisfied",
        "disposition": "no_vulnerability",
        "summary": "No vulnerability was demonstrated",
        "evidence_refs": "artifact:artifacts/result.txt,artifact:artifacts/control.txt",
    }
    event = BeforeToolCallEvent(
        agent=None,
        selected_tool=acceptance_tool,
        tool_use={"toolUseId": "acceptance-1", "name": "record_task_acceptance", "input": delimited_input},
        invocation_state={},
    )
    ArtifactReferenceInputNormalizationHook()._normalize_tool_input(event)
    delimited = acceptance_tool._metadata.validate_input(event.tool_use["input"])
    assert delimited["evidence_refs"] == ["artifact:artifacts/result.txt", "artifact:artifacts/control.txt"]
    schema = get_tool_spec(acceptance_tool)["inputSchema"]["json"]
    assert schema["properties"]["status"]["enum"] == [
        "satisfied",
        "assessed_negative",
        "inaccessible",
        "excluded",
        "duplicate",
    ]
    assert schema["properties"]["disposition"]["enum"] == [
        "no_vulnerability",
        "observation",
        "finding_candidate",
        "existing_finding",
    ]
    assert schema["properties"]["evidence_refs"]["type"] == "array"


def test_acceptance_alias_normalizers_leave_unknown_values_for_strict_validation():
    assert mod._normalize_acceptance_status_alias("mystery") == "mystery"
    assert mod._normalize_acceptance_disposition_alias("mystery") == "mystery"


def test_acceptance_tool_docstring_lists_assigned_gap_identities(fake_memory_client):
    _client, store = fake_memory_client
    task = mod.Task(
        task_uid="gap-identity-doc",
        title="Interactive discovery",
        objective="Explore the assigned surface",
        acceptance=make_acceptance("gap-identity-outcome"),
        phase=1,
        status="active",
        auth_context={"mode": "authenticated", "credential_ids": ["cred-current"]},
        recovery_context={"interactive_discovery": {"url": "http://target.test/private"}},
    )
    store.store_task("op1", task)
    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid, task)
    assert "assigned identities for execution_gaps: ['cred-current']" in acceptance_tool.__doc__
    assert "Use exactly one of these values" in acceptance_tool.__doc__


def test_acceptance_tool_docstring_omits_gap_identities_for_plain_tasks(fake_memory_client):
    _client, store = fake_memory_client
    task = mod.Task(
        task_uid="plain-acceptance-doc",
        title="Plain assessment",
        objective="Record an assessment",
        acceptance=make_acceptance("plain-outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid, task)
    assert "assigned identities for execution_gaps" not in acceptance_tool.__doc__


def test_bound_acceptance_tool_rejects_unknown_aliases(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="unknown-alias",
        title="Reject aliases",
        objective="Reject unknown aliases",
        acceptance=make_acceptance("unknown-alias"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid)

    with pytest.raises(ValueError, match="status must be one of"):
        acceptance_tool(
            status="mystery",
            disposition="observation",
            summary="Unknown status",
            evidence_refs=[f"artifact:{manifest}"],
        )
    with pytest.raises(ValueError, match="disposition is invalid"):
        acceptance_tool(
            status="satisfied",
            disposition="mystery",
            summary="Unknown disposition",
            evidence_refs=[f"artifact:{manifest}"],
        )


def test_bound_create_tasks_tool_allows_correction_then_only_one_success(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
    )
    create_tool = mod.build_create_tasks_tool()
    with pytest.raises(ValueError, match="title"):
        create_tool(tasks=[{"objective": "Invalid"}])

    result = create_tool(tasks=[task_proposal("Valid inventory task", "Run bounded inventory work", "inventory")])

    assert json.loads(result)["complete"] is True
    assert len(store.tasks) == 1
    with pytest.raises(ValueError, match="already completed"):
        create_tool(
            tasks=[
                {
                    **task_proposal("Duplicate successful call", "Must not be stored", "duplicate"),
                }
            ]
        )
    assert len(store.tasks) == 1


def test_bound_create_tasks_tool_exposes_strict_controller_owned_schema(fake_memory_client):
    del fake_memory_client
    schema = mod.build_create_tasks_tool().tool_spec["inputSchema"]["json"]
    schema_text = json.dumps(schema, sort_keys=True)

    assert '"additionalProperties": false' in schema_text
    assert '"max_requests"' in schema_text
    assert '"max_items"' in schema_text
    assert '"max_tests"' not in schema_text
    task_schema = schema["$defs"]["TaskProposal"]
    assert "limits" not in task_schema["required"]
    assert set(task_schema["properties"]) == {
        "authentication_requirement",
        "title",
        "objective",
        "basis_description",
        "methods",
        "limits",
        "snapshot_refs",
        "finding_refs",
        "output_kind",
        "criteria",
        "target_ids",
        "replacement_of",
        "supersedes_criteria",
        "workstream",
        "task_role",
        "depends_on_workstreams",
        "inapplicability_reason",
    }


def test_bound_create_tasks_tool_reports_rejection_to_observer(fake_memory_client):
    del fake_memory_client
    observed = []
    create_tool = mod.build_create_tasks_tool(
        invocation_observer=lambda tool_input, result, error: observed.append((tool_input, result, error))
    )

    with pytest.raises(ValueError, match="title"):
        create_tool(tasks=[{"objective": "Invalid"}])

    assert observed[0][0] == {"tasks": [{"objective": "Invalid"}]}
    assert observed[0][1] is None
    assert isinstance(observed[0][2], ValueError)


def test_bound_create_tasks_tool_reports_success_to_observer(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
    )
    observed = []
    create_tool = mod.build_create_tasks_tool(
        invocation_observer=lambda tool_input, result, error: observed.append((tool_input, result, error))
    )
    proposal = task_proposal("Inventory", "Run bounded inventory work", "inventory")

    result = create_tool(tasks=[proposal])

    assert json.loads(result)["complete"] is True
    assert observed == [({"tasks": [proposal]}, result, None)]
    assert len(store.tasks) == 1


def test_bound_create_tasks_tool_requires_and_persists_candidate_source_refs(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Impact Demonstration", status="active")],
    )
    proposal = task_proposal("Demonstrate impact", "Demonstrate the assigned finding", "impact")

    result = mod.build_create_tasks_tool(required_finding_refs={"finding:candidate-1"})(tasks=[proposal])

    assert json.loads(result)["created_count"] == 1
    assert store.tasks[-1].evidence == ["finding:candidate-1"]


def test_finding_dependent_tasks_inherit_or_reject_frozen_authentication_bindings(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Impact Demonstration", status="active")],
    )
    binding = {
        "auth_context": {"mode": "authenticated", "credential_ids": ["credential-1"]},
        "validation_auth_context": {
            "mode": "authenticated",
            "credential_ids": ["credential-1"],
            "target_scope": "subset",
            "target_ids": ["app"],
            "source_task_uid": "source-authenticated",
        },
    }
    proposal = task_proposal("Demonstrate impact", "Demonstrate the assigned finding", "impact")
    submit = mod.build_create_tasks_submitter(
        required_finding_refs={"finding:authenticated"},
        finding_auth_bindings={"finding:authenticated": binding},
    )

    result = json.loads(submit([proposal]))
    task = store.tasks[-1]

    assert result["created_count"] == 1
    assert task.auth_context["credential_ids"] == ["credential-1"]
    assert task.target_scope == "subset"
    assert task.target_ids == ["app"]
    assert task.recovery_context["validation_auth_context"] == binding["validation_auth_context"]

    mixed = task_proposal("Compare impacts", "Compare assigned findings", "impact")
    mixed["finding_refs"] = ["finding:authenticated", "finding:unauthenticated"]
    submit = mod.build_create_tasks_submitter(
        required_finding_refs={"finding:authenticated", "finding:unauthenticated"},
        finding_auth_bindings={"finding:authenticated": binding, "finding:unauthenticated": {}},
    )

    with pytest.raises(ValueError, match="mixes incompatible authentication contexts"):
        submit([mixed])

    proposal = task_proposal("Demonstrate impact", "Demonstrate the assigned finding", "impact")
    proposal["finding_refs"] = ["finding:unknown"]
    with pytest.raises(ValueError, match="includes unavailable finding_refs"):
        mod.build_create_tasks_tool(required_finding_refs={"finding:candidate-1"})(tasks=[proposal])

    proposal = task_proposal("Demonstrate unknown finding", "Demonstrate an unknown finding", "impact")
    proposal["finding_refs"] = ["unknown"]
    with pytest.raises(ValueError, match="includes unavailable finding_refs"):
        mod.build_create_tasks_tool(required_finding_refs={"finding:candidate-1"})(tasks=[proposal])

    proposal = task_proposal(
        "Demonstrate assigned finding by bare ID",
        "Demonstrate the assigned finding with a bare identifier",
        "impact",
    )
    proposal["finding_refs"] = ["candidate-1"]
    result = mod.build_create_tasks_tool(required_finding_refs={"finding:candidate-1"})(tasks=[proposal])

    assert json.loads(result)["created_count"] == 1
    assert store.tasks[-1].evidence == ["finding:candidate-1"]

    proposal = task_proposal(
        "Demonstrate assigned finding explicitly",
        "Demonstrate the assigned finding with an explicit reference",
        "impact",
    )
    proposal["finding_refs"] = ["finding:candidate-1"]
    result = mod.build_create_tasks_tool(required_finding_refs={"finding:candidate-1"})(tasks=[proposal])

    assert json.loads(result)["created_count"] == 1
    assert store.tasks[-1].evidence == ["finding:candidate-1"]


def test_task_proposal_limits_remove_nullable_unused_values():
    proposal = task_proposal("Valid inventory task", "Run bounded discovery", "inventory")
    proposal["limits"].update({"max_duration_minutes": None, "max_requests": 500, "max_depth": 3})

    validated = mod.TaskProposal.model_validate(proposal)

    assert validated.limits.model_dump(exclude_none=True) == {
        "max_items": 1,
        "max_requests": 500,
        "max_depth": 3,
    }


def test_create_tasks_rejects_missing_or_incomplete_coverage_basis_atomically(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
    )
    missing = Path(mod._operation_output_root()) / "missing.json"

    with pytest.raises(ValueError, match="Artifact does not exist"):
        mod.create_tasks(
            [
                task_proposal("Valid prerequisite", "Create an inventory", "create-inventory"),
                {
                    "title": "Invalid dependent coverage",
                    "objective": "Consume a missing inventory",
                    "basis_description": "Missing inventory",
                    "methods": [],
                    "limits": {},
                    "snapshot_refs": [f"artifact:{missing}"],
                    "criteria": [
                        {"description": "Assess every item in the missing inventory"}
                    ],
                },
            ]
        )


def test_acceptance_basis_reference_resolution_rejects_invalid_sources(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    def snapshot(*references):
        return mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(
                kind="snapshot",
                description="Existing evidence",
                source_refs=list(references),
            ),
            criteria=[
                mod.AcceptanceCriterion(
                    id="result",
                    description="Review the finite evidence",
                    evidence_requirements=[mod.EvidenceRequirement(kind="memory")],
                )
            ],
        )

    with pytest.raises(ValueError, match="task is missing or not done"):
        mod._freeze_and_validate_acceptance(snapshot("task:missing"), [])
    with pytest.raises(ValueError, match="memory does not exist"):
        mod._freeze_and_validate_acceptance(snapshot("memory:missing"), [])
    with pytest.raises(ValueError, match="finding does not exist"):
        mod._freeze_and_validate_acceptance(snapshot("finding:missing"), [])
    with pytest.raises(ValueError, match="may reference only"):
        mod._freeze_and_validate_acceptance(snapshot("target:target-1"), [])

    done = mod.Task(
        task_uid="done-source",
        title="Done",
        objective="Done",
        acceptance=make_acceptance("done"),
        phase=1,
        status="done",
    )
    assert mod._freeze_and_validate_acceptance(snapshot("task:done-source"), [done]).basis.kind == "snapshot"
    assert mod._freeze_and_validate_acceptance(snapshot("memory:m1"), []).basis.kind == "snapshot"
    store.findings["finding-1"] = {"resolution": "verified"}
    assert mod._freeze_and_validate_acceptance(snapshot("finding:finding-1"), []).basis.kind == "snapshot"

    outside = Path(mod._operation_output_root()).parent / "outside.txt"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("outside")
    with pytest.raises(ValueError, match="outside"):
        mod._artifact_path_from_ref(f"artifact:{outside}")

    assert store.tasks == []

    manifest = _write_inventory_manifest()
    producer = mod.Task(
        task_uid="producer",
        title="Inventory producer",
        objective="Produce inventory",
        acceptance=make_acceptance("produce"),
        evidence=[str(manifest)],
        phase=1,
        status="partial_failure",
    )
    store.store_task("op1", producer)

    with pytest.raises(ValueError, match="task is missing or not done"):
        mod.create_tasks(
            [
                {
                    "title": "Coverage with failed producer",
                    "objective": "Consume inventory",
                    "basis_description": "Frozen inventory",
                    "methods": [],
                    "limits": {},
                    "snapshot_refs": ["task:producer"],
                    "criteria": [
                        {"description": "Assess every frozen inventory item"}
                    ],
                }
            ]
        )


def test_artifact_acceptance_allows_done_producer_with_replanned_duplicate(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    artifact_ref = f"artifact:{manifest}"
    acceptance = mod.AcceptanceContract(
        mode="outcome",
        basis=mod.AcceptanceBasis(
            kind="snapshot",
            description="Existing inventory",
            source_refs=[artifact_ref],
        ),
        criteria=[
            mod.AcceptanceCriterion(
                id="result",
                description="Use the inventory",
                evidence_requirements=[mod.EvidenceRequirement(kind="memory")],
            )
        ],
    )
    done = mod.Task(
        task_uid="done-producer",
        title="Done producer",
        objective="Produce inventory",
        acceptance=make_acceptance("produce-done"),
        evidence=[str(manifest)],
        phase=1,
        status="done",
    )
    replanned = mod.Task(
        task_uid="replanned-consumer",
        title="Replanned consumer",
        objective="Consume inventory",
        acceptance=make_acceptance("consume-replanned"),
        evidence=[str(manifest)],
        phase=2,
        status="replanned",
    )

    frozen = mod._freeze_and_validate_acceptance(acceptance, [done, replanned])

    assert frozen.basis.source_refs == (artifact_ref,)
    assert store.tasks == []


@pytest.mark.parametrize("status", ["pending", "active", "partial_failure", "replanned"])
def test_artifact_reference_does_not_declare_task_dependency(fake_memory_client, status):
    _client, _store = fake_memory_client
    manifest = _write_inventory_manifest()
    artifact_ref = f"artifact:{manifest}"
    acceptance = mod.AcceptanceContract(
        mode="outcome",
        basis=mod.AcceptanceBasis(
            kind="snapshot",
            description="Existing inventory",
            source_refs=[artifact_ref],
        ),
        criteria=[
            mod.AcceptanceCriterion(
                id="result",
                description="Use the inventory",
                evidence_requirements=[mod.EvidenceRequirement(kind="memory")],
            )
        ],
    )
    producer = mod.Task(
        task_uid="partial-producer",
        title="Partial producer",
        objective="Produce inventory",
        acceptance=make_acceptance("produce-partial"),
        evidence=[str(manifest)],
        phase=1,
        status=status,
    )

    before = manifest.read_bytes()
    assert mod._freeze_and_validate_acceptance(acceptance, [producer]).basis.source_refs == (artifact_ref,)
    explicit = mod.AcceptanceContract(mode=acceptance.mode, basis=mod.AcceptanceBasis(
        kind="snapshot", description="Explicit dependency", source_refs=["task:partial-producer"],
    ), criteria=acceptance.criteria)
    with pytest.raises(ValueError, match="task is missing or not done"):
        mod._freeze_and_validate_acceptance(explicit, [producer])
    assert manifest.read_bytes() == before


def test_bound_acceptance_validates_coverage_ledger_and_manifest_hash(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    contract = mod._freeze_and_validate_acceptance(
        mod.AcceptanceContract.from_obj(_coverage_acceptance(manifest)),
        [],
    )
    task = mod.Task(
        task_uid="coverage-task",
        title="Coverage",
        objective="Assess inventory",
        acceptance=contract,
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid)

    result = acceptance_tool(
        status="assessed_negative",
        disposition="no_vulnerability",
        summary="Inventory assessed",
        evidence_refs=[f"artifact:{manifest}"],
    )

    assert json.loads(result)["complete"] is True
    assert store.get_acceptance_results("op1", task.task_uid)[0].coverage[0].item_id == "endpoint-1"
    assert store.get_acceptance_results("op1", task.task_uid)[0].coverage[0].status == "assessed_negative"
    assert store.get_tasks("op1")[0].evidence[0].startswith("artifact:artifacts/task_evidence/")


def test_bound_acceptance_rejects_changed_snapshot_and_wrong_evidence_kind(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    contract = mod._freeze_and_validate_acceptance(
        mod.AcceptanceContract.from_obj(_coverage_acceptance(manifest)),
        [],
    )
    task = mod.Task(
        task_uid="changed-snapshot",
        title="Coverage",
        objective="Assess inventory",
        acceptance=contract,
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "items": [
                    {
                        "id": "endpoint-1",
                        "target_id": "target-1",
                        "kind": "endpoint",
                        "value": "http://target.test/changed",
                        "attributes": {},
                    }
                ],
                "unassessed_gaps": [],
            }
        )
    )

    with pytest.raises(ValueError, match="changed after task creation"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Changed basis",
            evidence_refs=[f"artifact:{manifest}"],
        )

    observation_contract = mod.AcceptanceContract(
        mode="outcome",
        basis=mod.AcceptanceBasis(
            kind="snapshot",
            description="Stored observation",
            source_refs=["memory:m1"],
        ),
        criteria=[
            mod.AcceptanceCriterion(
                id="observation",
                description="Record the observed result",
                evidence_requirements=[mod.EvidenceRequirement(kind="observation")],
            )
        ],
    )
    observation_task = mod.Task(
        task_uid="observation-task",
        title="Observation",
        objective="Record observation",
        acceptance=observation_contract,
        phase=1,
        status="active",
    )
    store.store_task("op1", observation_task)

    with pytest.raises(ValueError, match="requires 1 observation"):
        mod.build_record_task_acceptance_tool(observation_task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Wrong evidence kind",
            evidence_refs=[f"artifact:{manifest}"],
        )


def test_store_observation_reference_satisfies_bound_acceptance(fake_memory_client):
    _client, store = fake_memory_client
    task = mod.Task(
        task_uid="observation-round-trip",
        title="Identify technology",
        objective="Record the identified technology",
        acceptance=mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(
                kind="snapshot",
                description="Stored technology observation",
                source_refs=("memory:m1",),
            ),
            criteria=[
                mod.AcceptanceCriterion(
                    id="technology-identification",
                    description="Record the identified technology",
                    evidence_requirements=[mod.EvidenceRequirement(kind="observation")],
                )
            ],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    observation = json.loads(mod.store_observation("The target identifies as PHP 8"))
    result = json.loads(
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="The response identifies PHP 8",
            evidence_refs=[observation["memory_ref"]],
        )
    )

    assert observation["memory_ref"] == "memory:m1"
    assert result["complete"] is True


def test_store_knowledge_returns_memory_reference_for_acceptance(fake_memory_client):
    _client, store = fake_memory_client
    task = mod.Task(
        task_uid="knowledge-round-trip",
        title="Generate hypotheses",
        objective="Record hypotheses",
        acceptance=mod.AcceptanceContract(
            mode="outcome",
            basis=mod.AcceptanceBasis(
                kind="snapshot",
                description="Stored hypothesis knowledge",
                source_refs=("memory:m1",),
            ),
            criteria=[
                mod.AcceptanceCriterion(
                    id="hypotheses",
                    description="Record hypotheses",
                    evidence_requirements=[mod.EvidenceRequirement(kind="durable_evidence")],
                )
            ],
        ),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    knowledge = json.loads(mod.store_knowledge("Hypotheses recorded"))
    accepted = json.loads(
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Hypotheses recorded",
            evidence_refs=[knowledge["memory_ref"]],
        )
    )

    assert knowledge["stored"] is True
    assert knowledge["created"] is True
    assert knowledge["memory_ref"] == "memory:m1"
    assert accepted["complete"] is True


def test_store_observation_uses_active_task_target_and_rejects_conflicting_location(
    fake_memory_client, monkeypatch
):
    client, store = fake_memory_client
    plan = mod.OperationPlan(
        objective="assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", type="network", value="http://target.test:4280")],
    )
    task = mod.Task(
        task_uid="active-observation",
        title="Observe target",
        objective="Observe target",
        acceptance=make_acceptance("observation"),
        phase=1,
        status="active",
        target_scope="subset",
        target_ids=["target-1"],
    )
    store.store_task("op1", task)
    monkeypatch.setattr(mod, "_get_active_plan", lambda: plan)

    mod.store_observation("Observed response", metadata={"location": "http://target.test:4280/path"})

    assert client._fake_backend.add_calls[-1]["metadata"]["target_id"] == "target-1"
    assert client._fake_backend.add_calls[-1]["metadata"]["target"] == "http://target.test:4280"
    with pytest.raises(ValueError, match="assigned target boundary"):
        mod.store_observation("Wrong target", metadata={"target": "http://other.test:4280"})


def test_evidence_reference_kind_validates_memory_findings_and_prefixes(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()

    assert mod._evidence_reference_kind(f"artifact:{manifest}", "artifact") is True
    assert mod._evidence_reference_kind(f"artifact:{manifest}", "inventory_manifest") is True
    assert mod._evidence_reference_kind(f"artifact:{manifest}", "observation") is False
    assert mod._evidence_reference_kind("memory:m1", "memory") is True
    assert mod._evidence_reference_kind("memory:m1", "observation") is True
    with pytest.raises(
        ValueError,
        match=(
            r"Memory evidence is operation-scoped.*store_observation.*returned memory_ref.*"
            r"artifact:artifacts/<file>"
        ),
    ):
        mod._evidence_reference_kind("memory:missing", "memory")

    store.findings["candidate"] = {"resolution": None}
    store.findings["verified"] = {"resolution": "verified"}
    assert mod._evidence_reference_kind("finding:candidate", "finding_candidate") is True
    assert mod._evidence_reference_kind("finding:candidate", "verified_finding") is False
    assert mod._evidence_reference_kind("finding:verified", "verified_finding") is True
    with pytest.raises(ValueError, match="does not exist"):
        mod._evidence_reference_kind("finding:missing", "finding_candidate")
    with pytest.raises(ValueError, match="must use"):
        mod._evidence_reference_kind("target:target-1", "memory")

    outcome_task = mod.Task(
        task_uid="outcome",
        title="Outcome",
        objective="Outcome",
        acceptance=make_acceptance("outcome"),
        phase=1,
        status="active",
    )
    result = mod.AcceptanceResult(
        criterion_id="outcome",
        status="satisfied",
        disposition="observation",
        summary="Done",
        evidence_refs=[f"artifact:{manifest}"],
        coverage=[
            mod.CoverageResult(
                item_id="endpoint-1",
                status="satisfied",
                evidence_refs=[f"artifact:{manifest}"],
            )
        ],
    )
    with pytest.raises(ValueError, match="only for coverage"):
        mod._validate_acceptance_result_evidence(
            outcome_task,
            outcome_task.acceptance.criteria[0],
            result,
        )


def test_inventory_requirement_ignores_non_manifest_when_valid_manifest_is_also_referenced(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    manifest_payload = json.loads(manifest.read_text())
    manifest_payload["items"].append({
        "id": "external-link",
        "target_id": "target-1",
        "kind": "endpoint",
        "value": "https://outside.test/reference",
        "attributes": {},
    })
    manifest.write_text(json.dumps(manifest_payload))
    workflow_map = Path(mod._operation_output_root()) / "workflow_map.json"
    workflow_map.write_text(json.dumps({"workflows": [{"name": "login"}]}))
    contract = mod.AcceptanceContract(
        mode="outcome",
        basis=mod.AcceptanceBasis(
            kind="procedure",
            description="Produce a bounded inventory with supporting artifacts",
            source_refs=["target:target-1"],
            procedure={
                "methods": ["crawl"],
                "limits": {"max_items": 10},
                "stop_condition": "first_limit_reached",
                "gap_policy": "record_unassessed",
                "output_kind": "inventory_manifest",
            },
        ),
        criteria=[
            mod.AcceptanceCriterion(
                id="inventory",
                description="Store the finite inventory and supporting workflow artifact",
                evidence_requirements=[
                    mod.EvidenceRequirement(kind="inventory_manifest"),
                    mod.EvidenceRequirement(kind="artifact"),
                ],
            )
        ],
    )
    task = mod.Task(
        task_uid="mixed-artifacts",
        title="Mixed artifact evidence",
        objective="Record inventory and workflow artifacts",
        acceptance=contract,
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    result = mod.build_record_task_acceptance_tool(task.task_uid)(
        status="satisfied",
        disposition="observation",
        summary="Inventory and workflow evidence stored",
        evidence_refs=[f"artifact:{workflow_map}", f"artifact:{manifest}"],
    )

    assert json.loads(result)["complete"] is True
    assert [item["id"] for item in json.loads(manifest.read_text())["items"]] == ["endpoint-1", "external-link"]


def test_inventory_requirement_ignores_generic_artifact_without_manifest_candidate(fake_memory_client):
    _client, store = fake_memory_client
    workflow_map = Path(mod._operation_output_root()) / "workflow_map.json"
    workflow_map.parent.mkdir(parents=True, exist_ok=True)
    workflow_map.write_text(json.dumps({"workflows": [{"name": "login"}]}))
    task = mod.Task(
        task_uid="malformed-inventory",
        title="Malformed inventory",
        objective="Reject a workflow map used as inventory",
        acceptance=make_acceptance("inventory"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    with pytest.raises(ValueError, match="received 0.*generic artifact evidence"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Wrong artifact type",
            evidence_refs=[f"artifact:{workflow_map}"],
        )
    with pytest.raises(ValueError, match="received 0.*Required root fields"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="No artifact candidate",
            evidence_refs=["memory:m1"],
        )


def test_inventory_acceptance_allows_target_bound_filesystem_looking_route(fake_memory_client):
    _client, store = fake_memory_client
    root = Path(mod._operation_output_root())
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "inventory_manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "items": [{
            "id": "bad-phpinfo",
            "target_id": "target-1",
            "kind": "endpoint",
            "value": "http://target.test/var/www/html/phpinfo.php",
            "attributes": {},
        }],
        "unassessed_gaps": [],
    }))
    task = mod.Task(
        task_uid="invalid-item-inventory",
        title="Invalid item inventory",
        objective="Store a bounded inventory",
        acceptance=make_acceptance("inventory"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    tool = mod.build_record_task_acceptance_tool(task.task_uid)
    result = json.loads(tool(
        status="satisfied",
        disposition="observation",
        summary="Inventory stored",
        evidence_refs=[str(manifest)],
    ))

    assert result["complete"] is True
    recorded = store.get_acceptance_results("op1", task.task_uid)[0]
    assert recorded.evidence_refs[0].startswith("artifact:artifacts/task_evidence/")


def test_store_plan_does_not_complete_terminal_phases_with_actionable_tasks(fake_memory_client):
    client, store = fake_memory_client
    plan = mod.OperationPlan(
        objective="Assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assess", status="partial_failure")],
    )
    store.store_task("op1", mod.Task(
        task_uid="remaining",
        title="Remaining",
        objective="Assess remaining endpoint",
        acceptance=make_acceptance(),
        phase=1,
        status="pending",
    ))

    result = client.store_plan(plan=plan, operation_id="op1")

    assert plan.assessment_complete is False
    assert "_reminder" not in result


def test_create_tasks_rejects_unknown_target_ids(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        targets=[
            mod.OperationTarget(
                target_id="target-1",
                value="http://target.test",
                type="network",
            )
        ],
    )

    with pytest.raises(ValueError, match="unknown operation target IDs"):
        mod.create_tasks(
            [
                task_proposal(
                    "Check other target",
                    "Check http://other.test",
                    "other-target",
                    target_ids=["target-99"],
                )
            ]
        )

    with pytest.raises(ValueError, match="concrete operation target IDs"):
        mod.create_tasks(
            [task_proposal("Check placeholder", "Check target", "placeholder", target_ids=["target-id"])]
        )


def test_bound_record_task_acceptance_validates_active_frozen_manifest(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="task-1",
        title="Map parameters",
        objective="Map the frozen endpoint inventory",
        acceptance=make_acceptance("endpoint:/login.php"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    acceptance_tool = mod.build_record_task_acceptance_tool("task-1")
    tool_spec = get_tool_spec(acceptance_tool)
    tool_schema = tool_spec["inputSchema"]["json"]
    store.store_task(
        "op1",
        mod.Task(
            task_uid="other-active",
            title="Other active task",
            objective="Do not receive the bound task's results",
            acceptance=make_acceptance("other"),
            phase=1,
            status="active",
        ),
    )

    result = acceptance_tool(
        status="satisfied",
        disposition="observation",
        summary="Login form mapped",
        evidence_refs=[f"artifact:{manifest}"],
    )

    assert json.loads(result) == {
        "complete": True,
        "memory_created": True,
        "memory_published": True,
        "recorded_count": 1,
        "replayed": False,
        "required_count": 1,
    }
    assert len(_client._fake_backend.add_calls) == 1
    published = _client._fake_backend.add_calls[0]
    assert published["messages"][0]["content"].startswith('Task acceptance for "Map parameters".')
    assert "Criterion endpoint:/login.php [satisfied; observation]: Login form mapped" in published["messages"][0]["content"]
    assert "artifact:artifacts/task_evidence/" in published["messages"][0]["content"]
    assert published["metadata"]["category"] == "observation"
    assert published["metadata"]["source"] == "task_acceptance"
    assert published["metadata"]["task_uid"] == "task-1"
    assert store.get_acceptance_results("op1", "task-1")[0].summary == "Login form mapped"
    assert store.get_acceptance_results("op1", "other-active") == []
    assert set(tool_schema["required"]) == {"status", "disposition", "summary", "evidence_refs"}
    assert "task_uid" not in tool_schema["properties"]
    assert '"schema_version": 1' in tool_spec["description"]
    assert "Workflow maps, reports, and arbitrary JSON outputs are artifact evidence" in tool_spec["description"]
    assert "Frozen criterion: endpoint:/login.php" in tool_spec["description"]
    assert "Required evidence: inventory_manifest>=1" in tool_spec["description"]
    assert "Concrete observed result for" in tool_schema["properties"]["summary"]["description"]
    assert "raw commands, URLs, tool IDs" in tool_schema["properties"]["evidence_refs"]["description"]
    replay = acceptance_tool(
        status="satisfied",
        disposition="observation",
        summary="Replay",
        evidence_refs=[f"artifact:{manifest}"],
    )
    replay_payload = json.loads(replay)
    assert replay_payload["replayed"] is True
    assert replay_payload["memory_published"] is True
    assert replay_payload["memory_created"] is False
    assert len(_client._fake_backend.add_calls) == 1

    with pytest.raises(ValueError, match="evidence_refs required"):
        acceptance_tool(
            status="satisfied",
            disposition="observation",
            summary="Other mapped",
            evidence_refs=[],
        )

    with pytest.raises(ValueError, match="task_uid required when binding"):
        mod.build_record_task_acceptance_tool("")
    with pytest.raises(ValueError, match="Unknown task_uid"):
        mod.build_record_task_acceptance_tool("missing")

    pending = mod.Task(
        task_uid="task-pending",
        title="Pending",
        objective="Wait",
        acceptance=make_acceptance("pending"),
        phase=1,
        status="pending",
    )
    store.store_task("op1", pending)
    with pytest.raises(ValueError, match="active task"):
        mod.build_record_task_acceptance_tool("task-pending")(
            status="excluded",
            disposition="no_vulnerability",
            summary="Not active",
            evidence_refs=["memory:pending"],
        )


def test_record_task_acceptance_warns_and_preserves_ledger_when_memory_publication_fails(
    fake_memory_client,
    monkeypatch,
):
    client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="publish-failure",
        title="Map target",
        objective="Map the target surface",
        acceptance=make_acceptance("inventory"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    original_store_memory = client.store_memory
    monkeypatch.setattr(client, "store_memory", Mock(side_effect=RuntimeError("memory backend unavailable")))

    result = mod.build_record_task_acceptance_tool(task.task_uid)(
        status="satisfied",
        disposition="observation",
        summary="Mapped the target surface",
        evidence_refs=[f"artifact:{manifest}"],
    )

    payload = json.loads(result)
    assert payload["complete"] is True
    assert payload["memory_published"] is False
    assert payload["memory_created"] is False
    assert "memory backend unavailable" in payload["memory_warning"]
    assert store.get_acceptance_results("op1", task.task_uid)[0].summary == "Mapped the target surface"
    assert store.acceptance_memory_publications == {}

    monkeypatch.setattr(client, "store_memory", original_store_memory)
    replay = json.loads(
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Ignored immutable replay input",
            evidence_refs=[f"artifact:{manifest}"],
        )
    )

    assert replay["replayed"] is True
    assert replay["memory_published"] is True
    assert replay["memory_created"] is True


def test_task_acceptance_memory_is_bounded_and_preserves_terminal_statuses():
    task = mod.Task(
        task_uid="bounded-memory",
        title="Coverage task",
        objective="Assess the frozen inventory",
        acceptance=make_acceptance("coverage"),
        phase=2,
        status="active",
        target_scope="subset",
        target_ids=["target-1"],
    )
    statuses = list(mod.TERMINAL_ACCEPTANCE_STATUSES)
    results = []
    for index, status in enumerate(statuses):
        coverage = []
        if index == 0:
            coverage = [
                mod.CoverageResult(
                    item_id=f"item-{item_index}",
                    status="assessed_negative" if item_index % 2 else "satisfied",
                    evidence_refs=[f"artifact:/tmp/item-{item_index}.json"],
                )
                for item_index in range(100)
            ]
        results.append(
            mod.AcceptanceResult(
                criterion_id=f"criterion-{index}",
                status=status,
                disposition="observation",
                summary=(f"Concrete {status} result " * 100),
                evidence_refs=[f"artifact:/tmp/evidence-{index}-{ref_index}.json" for ref_index in range(10)],
                coverage=coverage,
            )
        )

    content, metadata, publication_key = mod._task_acceptance_memory_payload(task, results)

    assert len(content) <= mod.TASK_ACCEPTANCE_MEMORY_MAX_CHARS
    assert "Coverage: assessed_negative=50, satisfied=50." in content
    for status in statuses:
        assert f"[{status}; observation]" in content
    assert "item-99" not in content
    assert "Additional evidence references omitted: 30." in content
    assert metadata["source"] == "task_acceptance"
    assert metadata["target_ids"] == "target-1"
    assert metadata["publication_key"] == publication_key


def test_removed_plan_task_tools_are_not_exported_from_tools_module():
    removed = {
        "get_active_task",
        "list_uncompleted_tasks",
        "record_task_acceptance",
        "store_plan",
        "task_done",
    }

    for name in removed:
        assert not hasattr(tools_module, name)
        assert name not in tools_module.__all__
        assert not hasattr(mod, name)

    assert not hasattr(tools_module, "get_plan")
    assert "get_plan" not in tools_module.__all__

    assert hasattr(tools_module, "create_tasks")
    with pytest.raises(ValueError):
        mod.Task(
            task_uid="",
            title="x",
            objective="y",
            acceptance=make_acceptance(),
            phase=1,
            status="pending",
        )

    phase = mod.PlanPhase.from_obj({
        "id": 1, "title": "Recon", "status": "active", "criteria": None, "produces_hypotheses": False
    })
    with pytest.raises(ValueError, match="source_manifest_refs"):
        mod.PlanPhase.from_obj({
            "id": 1, "title": "Recon", "status": "active", "produces_hypotheses": False,
            "source_manifest_refs": ["target:outside"],
        })
    plan = mod.OperationPlan.from_obj(
        {
            "objective": "Assess target",
            "constraints": ["Read-only checks", "Keep evidence in artifacts"],
            "current_phase": 1,
            "phases": [phase.to_dict(), {"id": 2, "title": "Exploit", "status": "pending", "produces_hypotheses": False}],
        }
    )
    assert "plan_overview[1]" in plan.to_toon()
    assert "plan_constraints[2]{constraint}:" in plan.to_toon()
    assert "Read-only checks" in plan.to_toon()
    assert plan.constraints_to_toon() == (
        "plan_constraints[2]{constraint}:\n  Read-only checks\n  Keep evidence in artifacts"
    )
    assert plan.to_dict()["constraints"] == ["Read-only checks", "Keep evidence in artifacts"]
    assert plan.total_phases == 2
    assert mod.OperationPlan.from_obj(plan) is plan
    explicit_plan = mod.OperationPlan.from_obj(
        {
            "objective": "Legacy",
            "current_phase": 1,
            "phases": [{"id": 1, "title": "Recon", "status": "active", "produces_hypotheses": False}],
        }
    )
    assert explicit_plan.constraints == []
    assert "plan_constraints[0]{constraint}:" in explicit_plan.to_toon()
    with pytest.raises(ValueError):
        mod.PlanPhase(id=-1, title="bad", status="pending")
    with pytest.raises(ValueError):
        mod.OperationPlan(objective="x", current_phase=1, total_phases=1, phases=[])
    scalar_plan = mod.OperationPlan.from_obj(
        {
            "objective": "Scalar",
            "constraints": "  read-only  ",
            "current_phase": 1,
            "phases": [{"id": 1, "title": "Recon", "status": "active", "produces_hypotheses": False}],
        }
    )
    assert scalar_plan.constraints == ["read-only"]
    tuple_plan = mod.OperationPlan(
        objective="Tuple",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        constraints=("  first  ", 2),
    )
    assert tuple_plan.constraints == ["first", "2"]
    null_plan = mod.OperationPlan(
        objective="Null",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
        constraints=None,
    )
    assert null_plan.constraints == []
    with pytest.raises(ValueError, match="string, list, tuple, or null"):
        mod.OperationPlan(
            objective="Bad",
            current_phase=1,
            total_phases=1,
            phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
            constraints={"constraint": "read-only"},
        )
    with pytest.raises(ValueError, match="coercible to non-empty strings"):
        mod.OperationPlan(
            objective="Bad",
            current_phase=1,
            total_phases=1,
            phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
            constraints=[""],
        )
    with pytest.raises(ValueError, match="coercible to non-empty strings"):
        mod.OperationPlan(
            objective="Bad nested shape",
            current_phase=1,
            total_phases=1,
            phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
            constraints=[["nested"]],
        )

    class UnstringifiableConstraint:
        def __str__(self):
            raise TypeError("cannot stringify")

    with pytest.raises(ValueError, match="coercible to non-empty strings"):
        mod.OperationPlan(
            objective="Bad conversion",
            current_phase=1,
            total_phases=1,
            phases=[mod.PlanPhase(id=1, title="Recon", status="active")],
            constraints=[UnstringifiableConstraint()],
        )


def test_memory_helpers_and_tool_wrappers(fake_memory_client, monkeypatch, tmp_path):
    client, _store = fake_memory_client
    proof = Path(mod._operation_output_root()) / "proof.txt"
    proof.parent.mkdir(parents=True, exist_ok=True)
    proof.write_text("proof")

    assert mod._normalize_evidence({"a": 1}) == ['{"a": 1}']
    assert mod.sanitize_toon_value("a,b\nc") == "a;b c"
    assert mod.sanitize_toon_value("\ta,  b\r\n c") == "a; b c"
    assert mod._normalize_id("https://x.test/users/123?id=456").count(":id") == 1
    assert "/admin/:id" in mod._extract_sensitive_patterns("see /admin/123 and ./file.txt")
    assert mod._has_valid_proof_pack({"proof_pack": {"artifacts": [str(proof)]}}) is True
    assert memory_tasks.active_task_message(mod, None, current_phase=2).startswith("<active_task")
    assert mod.memory_create_time({"metadata": {"created_at": "1"}}) == "1"
    mod._MEMORY_CONFIG["memory_mode"] = "shared"
    assert mod.memory_is_cross_operation() is True
    mod._MEMORY_CONFIG["memory_mode"] = "operation"

    stored = mod.store_observation(
        "[OBSERVATION] confirmed issue",
        metadata={
            "severity": "HIGH",
            "confidence": "95%",
        },
    )
    assert json.loads(stored) == {
        "stored": True,
        "created": True,
        "memory_ref": "memory:m1",
    }
    metadata = client._fake_backend.add_calls[0]["metadata"]
    assert metadata["category"] == "observation"
    assert metadata["severity"] == "HIGH"

    plan = mod.OperationPlan(
        objective="Assess",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Done", status="done")],
    )
    assert "All phases complete" in memory_tasks.store_plan(mod, plan)
    assert "plan_overview[1]" in mod.get_plan()

    created = mod.create_tasks(
        [
            task_proposal("First", "Do first", "first"),
            task_proposal("Second", "Do second", "second"),
        ]
    )
    assert json.loads(created)["complete"] is True
    assert "task[" in memory_tasks.list_uncompleted_tasks(mod)
    assert "<active_task" in memory_tasks.mark_task_done(mod, "done")

    assert "- active" in mod.memory_list()
    assert "- finding one" in mod.memory_retrieve("finding", {"category": "finding"})


def test_create_tasks_assigns_every_proposal_to_active_phase(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess",
        current_phase=3,
        total_phases=4,
        phases=[
            mod.PlanPhase(id=1, title="One", status="done"),
            mod.PlanPhase(id=2, title="Two", status="done"),
            mod.PlanPhase(id=3, title="Three", status="active"),
            mod.PlanPhase(id=4, title="Four", status="pending"),
        ],
    )

    result = mod.create_tasks(
        [
            task_proposal("First", "First task", "first"),
            task_proposal("Second", "Second task", "second"),
        ]
    )

    assert json.loads(result)["created_count"] == 2
    phases_by_title = {task.title: task.phase for task in store.tasks}
    assert phases_by_title == {"First": 3, "Second": 3}
    assert {task.status for task in store.tasks} == {"pending"}


def test_create_tasks_requires_active_plan(fake_memory_client):
    del fake_memory_client

    with pytest.raises(ValueError, match="no_active_plan"):
        mod.create_tasks([task_proposal("No plan", "Cannot compile without a plan", "no-plan")])


def test_inventory_reconciliation_adds_in_scope_html_routes(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Inventory", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    artifacts_dir = Path(mod._operation_output_root()) / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    (artifacts_dir / "root.artifact.log").write_text(
        '<html><a href="/new-route/?id=1">New</a><a href="https://outside.test/nope">Outside</a></html>'
    )

    original = manifest.read_bytes()
    reconciled, _digest = mod._load_inventory_manifest(f"artifact:{manifest}", reconcile=True)
    assert manifest.read_bytes() == original
    publication = mod._publish_inventory_snapshot(f"artifact:{manifest}", reconciled)
    assert publication != mod.canonical_artifact_reference(f"artifact:{manifest}")
    assert manifest.read_bytes() == original

    added = [item for item in reconciled["items"] if item["id"].startswith("auto-endpoint-")]
    assert [item["value"] for item in added] == ["http://target.test/new-route/?id=1"]
    assert added[0]["attributes"]["query_parameters"] == ["id"]
    assert reconciled["extraction"] == {
        "source_artifact_count": 1,
        "candidate_count": 1,
        "added_count": 1,
    }


def test_artifact_id_resolves_and_canonicalizes_within_operation(fake_memory_client):
    _client, _store = fake_memory_client
    artifacts_dir = Path(mod._operation_output_root()) / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    artifact = artifacts_dir / "response.artifact.log"
    artifact.write_text("evidence")

    assert mod.canonical_artifact_reference(f"artifact_id:{artifact.name}") == (
        "artifact:artifacts/response.artifact.log"
    )
    with pytest.raises(ValueError, match="one artifact filename"):
        mod.canonical_artifact_reference("artifact_id:../response.artifact.log")


def test_inventory_typed_fanout_and_unsupported_kind(fake_memory_client):
    _client, _store = fake_memory_client
    _store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"].append(
        {
            "id": "technology-1",
            "target_id": "target-1",
            "kind": "technology",
            "value": "Example Server 1.0",
            "attributes": {},
        }
    )
    manifest.write_text(json.dumps(payload))

    result = json.loads(mod.create_tasks([{
        "title": "Assess inventory",
        "objective": "Assess the frozen inventory",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Assess the assigned inventory unit"}],
        "target_ids": ["target-1"],
    }]))

    assert result["created_count"] == 2
    titles = [task.title for task in _store.tasks]
    assert any(title.startswith("Assess endpoint ") for title in titles)
    assert "Validate technology Example Server 1.0 [target-1]" in titles

    payload["items"][-1]["kind"] = "other"
    manifest.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="supported kind"):
        mod._load_inventory_manifest(f"artifact:{manifest}")


def test_inventory_snapshot_fanout_deduplicates_staged_routes(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    proposal = {
        "title": "Assess inventory",
        "objective": "Assess the frozen inventory",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Assess the assigned inventory unit"}],
        "target_ids": ["target-1"],
    }

    result = json.loads(mod.create_tasks([proposal, {**proposal, "title": "Review the same inventory"}]))

    assert result == {"complete": True, "created_count": 1, "duplicate_count": 1}
    assert len(store.tasks) == 1


def test_inventory_snapshot_fanout_preserves_distinct_objectives(fake_memory_client, monkeypatch):
    _client, store = fake_memory_client
    logger_info = Mock()
    monkeypatch.setattr(mod.logger, "info", logger_info)
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    common = {
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "target_ids": ["target-1"],
    }
    authentication = {
        **common,
        "title": "Authentication mapping",
        "objective": "Map authentication and session management behavior",
        "criteria": [{"description": "Map authentication entry points and session persistence"}],
    }
    authorization = {
        **common,
        "title": "Authorization mapping",
        "objective": "Map authorization and role boundary behavior",
        "criteria": [{"description": "Map roles and access-control boundaries"}],
    }

    result = json.loads(mod.create_tasks([authentication, authorization]))

    assert result == {"complete": True, "created_count": 2, "duplicate_count": 0}
    assert len(store.tasks) == 2
    assert store.tasks[0].acceptance.basis.item_ids == store.tasks[1].acceptance.basis.item_ids
    assert "authentication and session" in store.tasks[0].objective.lower()
    assert "authorization and role" in store.tasks[1].objective.lower()
    fanout_calls = [call for call in logger_info.call_args_list if "Task proposal fan-out" in call.args[0]]
    assert len(fanout_calls) == 2
    assert fanout_calls[0].args[1:] == (0, "Authentication mapping", authentication["objective"], 1, 1, 0)
    assert fanout_calls[1].args[1:] == (1, "Authorization mapping", authorization["objective"], 1, 1, 0)


def test_inventory_snapshot_fanout_preserves_distinct_acceptance_intent(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    proposal = {
        "title": "Map trust boundaries",
        "objective": "Map the assigned endpoint's trust boundaries",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Record session transition boundaries"}],
        "target_ids": ["target-1"],
    }
    role_intent = {
        **proposal,
        "criteria": [{"description": "Record role-based access boundaries"}],
    }

    result = json.loads(mod.create_tasks([proposal, role_intent]))

    assert result == {"complete": True, "created_count": 2, "duplicate_count": 0}
    descriptions = [task.acceptance.criteria[0].description for task in store.tasks]
    assert any("session transition boundaries" in description for description in descriptions)
    assert any("role-based access boundaries" in description for description in descriptions)


def test_create_tasks_identifies_controller_generated_coverage_criterion_error(fake_memory_client, monkeypatch):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    monkeypatch.setattr(
        mod,
        "_phase_specific_coverage_criterion",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("controller criterion rejected")),
    )
    proposal = {
        "title": "Assess inventory",
        "objective": "Assess the frozen inventory",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Assess the assigned inventory unit"}],
        "target_ids": ["target-1"],
    }

    with pytest.raises(mod.TaskProposalValidationError) as error:
        mod._create_tasks_from_proposals([proposal], prompt_token_limit=48_000)

    assert error.value.diagnostic["proposal_index"] == 0
    assert error.value.diagnostic["source"] == "controller_generated"
    assert error.value.diagnostic["criterion_description"] == "Assess the assigned inventory unit"


def test_exhausted_snapshot_with_gap_creates_inventory_refinement(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["unassessed_gaps"] = ["Check links revealed after authentication"]
    manifest.write_text(json.dumps(payload))
    proposal = {
        "title": "Assess inventory",
        "objective": "Assess the frozen inventory",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Assess the assigned inventory unit"}],
        "target_ids": ["target-1"],
    }
    mod.create_tasks([proposal])
    first_task = store.tasks[0]
    store.acceptance_results[first_task.task_uid] = [mod.AcceptanceResult(
        criterion_id=first_task.acceptance.criteria[0].id,
        status="assessed_negative",
        disposition="no_vulnerability",
        summary="Endpoint assessed",
        evidence_refs=(f"artifact:{manifest}",),
        coverage=(mod.CoverageResult(
            item_id="endpoint-1",
            status="assessed_negative",
            evidence_refs=(f"artifact:{manifest}",),
        ),),
    )]

    result = json.loads(mod.create_tasks([proposal]))

    assert result["snapshot_exhausted"] is True
    assert result["unresolved_gaps"] == ["Check links revealed after authentication"]
    assert store.tasks[-1].title == "Refine exhausted inventory"
    assert store.tasks[-1].acceptance.basis.procedure.output_kind == "inventory_manifest"


@pytest.mark.parametrize("prior_status, expected_created", [("done", 2), ("replanned", 3)])
def test_coverage_expansion_only_uses_current_task_results(fake_memory_client, prior_status, expected_created):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess http://target.test",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    proposal = {
        "title": "Assess inventory",
        "objective": "Assess the frozen inventory",
        "methods": [],
        "limits": {},
        "snapshot_refs": [f"artifact:{manifest}"],
        "criteria": [{"description": "Assess the assigned inventory unit"}],
        "target_ids": ["target-1"],
        "workstream": "unauthenticated_baseline",
    }
    mod.create_tasks([proposal])
    prior_task = store.tasks[0]
    store.acceptance_results[prior_task.task_uid] = [mod.AcceptanceResult(
        criterion_id=prior_task.acceptance.criteria[0].id,
        status="assessed_negative",
        disposition="no_vulnerability",
        summary="Endpoint assessed",
        evidence_refs=(f"artifact:{manifest}",),
        coverage=(mod.CoverageResult(
            item_id="endpoint-1",
            status="assessed_negative",
            evidence_refs=(f"artifact:{manifest}",),
        ),),
    )]
    store.store_task("op1", replace(prior_task, status=prior_status))

    proposals = [
        proposal,
        {
            **proposal,
            "title": "Authenticated credential coverage",
            "objective": "Assess the inventory using eligible authenticated credentials",
            "criteria": [{"description": "Record authenticated coverage for the assigned inventory unit"}],
            "workstream": "authenticated_credential_coverage",
        },
        {
            **proposal,
            "title": "Authorization comparison",
            "objective": "Compare access across eligible accounts and roles",
            "criteria": [{"description": "Record authorization comparisons for the assigned inventory unit"}],
            "workstream": "authorization_comparison",
        },
    ]

    result = json.loads(mod.create_tasks(proposals))

    assert result["created_count"] == expected_created
    assert len(store.tasks) == 1 + expected_created
    if prior_status == "replanned":
        assert {
            task.recovery_context["coverage_family"]
            for task in store.tasks
            if task.status == "pending"
        } == {
            "unauthenticated_baseline",
            "authenticated_credential_coverage",
            "authorization_comparison",
        }


def test_acceptance_disposition_requires_finding_for_confirmed_behavior(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="finding-disposition",
        title="Test behavior",
        objective="Test one behavior",
        acceptance=make_acceptance("outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid)

    with pytest.raises(ValueError, match="require finding_candidate"):
        acceptance_tool(
            status="satisfied",
            disposition="observation",
            summary="Confirmed an exploitable injection vulnerability",
            evidence_refs=[f"artifact:{manifest}"],
        )

    store.findings["candidate-1"] = {
        "candidate_data": {"source_task_uids": [task.task_uid]},
        "resolution": None,
    }
    result = acceptance_tool(
        status="satisfied",
        disposition="finding_candidate",
        summary="Confirmed an exploitable injection vulnerability",
        evidence_refs=[f"artifact:{manifest}"],
    )
    assert json.loads(result)["complete"] is True
    assert store.get_acceptance_results("op1", task.task_uid)[0].evidence_refs[-1] == "finding:candidate-1"


def test_bound_acceptance_tool_lists_current_task_evidence_when_refs_are_missing(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="acceptance-evidence-context",
        title="Evidence context",
        objective="Record a negative result",
        acceptance=make_acceptance("outcome"),
        evidence=[f"artifact:{manifest}"],
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    with pytest.raises(ValueError, match=r"eligible_evidence_refs=.*artifact:inventory\.json"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="no_vulnerability",
            summary="No vulnerability was demonstrated",
            evidence_refs=[],
        )


def test_inventory_acceptance_missing_artifact_has_prerequisite_repair_error(fake_memory_client):
    _client, store = fake_memory_client
    task = mod.Task(
        task_uid="missing-manifest",
        title="Inventory",
        objective="Create inventory",
        acceptance=make_acceptance("outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)

    with pytest.raises(ValueError, match="submitted manifest file does not exist.*Do not retry acceptance"):
        mod.build_record_task_acceptance_tool(task.task_uid)(
            status="satisfied",
            disposition="observation",
            summary="Inventory produced",
            evidence_refs=["artifact:artifacts/missing-inventory.json"],
        )


def test_acceptance_finding_auto_binding_rejects_missing_and_ambiguous_candidates(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="finding-binding",
        title="Test behavior",
        objective="Test one behavior",
        acceptance=make_acceptance("outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid)

    with pytest.raises(
        ValueError,
        match=r"finding created by this task.*Call store_finding first.*finding:<id>.*record_task_acceptance",
    ):
        acceptance_tool(
            status="satisfied",
            disposition="finding_candidate",
            summary="Confirmed an exploitable injection vulnerability",
            evidence_refs=[f"artifact:{manifest}"],
        )

    for finding_uid in ("candidate-1", "candidate-2"):
        store.findings[finding_uid] = {
            "candidate_data": {"source_task_uids": [task.task_uid]},
            "resolution": None,
        }
    with pytest.raises(ValueError, match="ambiguous.*finding:candidate-1.*finding:candidate-2"):
        acceptance_tool(
            status="satisfied",
            disposition="finding_candidate",
            summary="Confirmed an exploitable injection vulnerability",
            evidence_refs=[f"artifact:{manifest}"],
        )


def test_acceptance_finding_binding_accepts_multiple_current_task_candidates(fake_memory_client):
    client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="multiple-finding-binding",
        title="Test related behaviors",
        objective="Test related behaviors and retain all candidates",
        acceptance=make_acceptance("outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    for finding_uid in ("candidate-1", "candidate-2"):
        store.findings[finding_uid] = {
            "candidate_data": {"source_task_uids": [task.task_uid]},
            "resolution": None,
        }

    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid)
    result = json.loads(acceptance_tool(
        status="satisfied",
        disposition="finding_candidate",
        summary="Confirmed two independently reproducible security issues",
        evidence_refs=[f"artifact:{manifest}", "finding:candidate-1", "finding:candidate-2"],
    ))

    assert result["complete"] is True
    recorded = store.get_acceptance_results("op1", task.task_uid)[0]
    assert recorded.evidence_refs[-2:] == ("finding:candidate-1", "finding:candidate-2")
    published = client._fake_backend.add_calls[-1]["messages"][0]["content"]
    assert "finding:candidate-1, finding:candidate-2" in published
    description = get_tool_spec(acceptance_tool)["description"]
    assert "Current task-created finding candidates: finding:candidate-1, finding:candidate-2" in description


def test_acceptance_finding_binding_deduplicates_and_rejects_other_task_candidates(fake_memory_client):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task(
        task_uid="finding-binding-owner",
        title="Test behavior",
        objective="Test one behavior",
        acceptance=make_acceptance("outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", task)
    store.findings["candidate-1"] = {
        "candidate_data": {"source_task_uids": [task.task_uid]},
        "resolution": None,
    }
    store.findings["other-task-candidate"] = {
        "candidate_data": {"source_task_uids": ["other-task"]},
        "resolution": None,
    }
    acceptance_tool = mod.build_record_task_acceptance_tool(task.task_uid)

    result = json.loads(acceptance_tool(
        status="satisfied",
        disposition="finding_candidate",
        summary="Confirmed an exploitable injection vulnerability",
        evidence_refs=[f"artifact:{manifest}", "finding:candidate-1", "finding:candidate-1"],
    ))

    assert result["complete"] is True
    recorded = store.get_acceptance_results("op1", task.task_uid)[0]
    assert recorded.evidence_refs.count("finding:candidate-1") == 1

    other_task = mod.Task(
        task_uid="finding-binding-other-owner",
        title="Test another behavior",
        objective="Test a different behavior",
        acceptance=make_acceptance("outcome"),
        phase=1,
        status="active",
    )
    store.store_task("op1", other_task)
    store.findings["other-task-owned-candidate"] = {
        "candidate_data": {"source_task_uids": [other_task.task_uid]},
        "resolution": None,
    }
    other_acceptance_tool = mod.build_record_task_acceptance_tool(other_task.task_uid)

    with pytest.raises(ValueError, match="not created by this task.*other-task-candidate"):
        other_acceptance_tool(
            status="satisfied",
            disposition="finding_candidate",
            summary="Confirmed an exploitable injection vulnerability",
            evidence_refs=[
                f"artifact:{manifest}",
                "finding:other-task-owned-candidate",
                "finding:other-task-candidate",
            ],
        )

    impact_task = mod.Task(
        task_uid="impact-task",
        title="Demonstrate impact of a verified finding",
        objective="Demonstrate bounded impact",
        acceptance=make_acceptance("impact"),
        phase=2,
        status="active",
        recovery_context={"upstream_finding_refs": ["finding:verified-upstream"]},
    )
    store.store_task("op1", impact_task)
    store.findings["verified-upstream"] = {
        "candidate_data": {"source_task_uids": ["source-task"]},
        "resolution": "verified",
    }
    impact_acceptance_tool = mod.build_record_task_acceptance_tool(impact_task.task_uid)

    with pytest.raises(ValueError, match="requires an explicit declared upstream"):
        impact_acceptance_tool(
            status="satisfied",
            disposition="existing_finding",
            summary="Confirmed impact of the existing finding",
            evidence_refs=[f"artifact:{manifest}"],
        )

    with pytest.raises(ValueError, match="not declared for this task.*other-task-owned-candidate"):
        impact_acceptance_tool(
            status="satisfied",
            disposition="existing_finding",
            summary="Confirmed impact of the existing finding",
            evidence_refs=[f"artifact:{manifest}", "finding:other-task-owned-candidate"],
        )

    result = json.loads(impact_acceptance_tool(
        status="satisfied",
        disposition="existing_finding",
        summary="Confirmed impact of the existing finding",
        evidence_refs=[f"artifact:{manifest}", "finding:verified-upstream"],
    ))

    assert result["complete"] is True


def test_qdrant_memory_client_scope_and_workflow_methods(fake_memory_client, monkeypatch):
    client, store = fake_memory_client
    client.target_values = ["https://target.test"]
    client.memory_mode = "operation"
    client.operation_id = "OP-1"
    scope = mod.QdrantMemoryClient._scope_filter(client, {"category": ["finding", "observation"]})
    assert scope.must[0].key == "target_values"
    assert scope.must[1].key == "operation_id"
    assert scope.must[2].key == "metadata.category"

    prev = mod.OperationPlan(
        objective="Old",
        current_phase=1,
        total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Old", status="done")],
        assessment_complete=True,
    )
    store.plan = prev
    expanded = mod.OperationPlan(
        objective="New",
        current_phase=1,
        total_phases=2,
        phases=[
            mod.PlanPhase(id=1, title="Old", status="done"),
            mod.PlanPhase(id=2, title="New", status="pending"),
        ],
    )
    result = mod.QdrantMemoryClient.store_plan(client, expanded, operation_id="op1")
    assert result["status"] == "success"
    assert "_reminder" in result

    store.tasks = [
        mod.Task(
            task_uid="a", title="A", objective="A", acceptance=make_acceptance("a"),
            phase=1, status="active", created_at="1"
        ),
        mod.Task(
            task_uid="b", title="B", objective="B", acceptance=make_acceptance("b"),
            phase=1, status="pending", created_at="2"
        ),
    ]
    updated, next_active = client.advance_task_in_phase(user_id="u1", phase=1, new_status="done", task_uid="a")
    assert updated.status == "done"
    assert next_active.status == "active"
    active, activated = client.get_or_activate_next_task_in_phase(user_id="u1", phase=1)
    assert active.status == "active"
    assert activated is False
    assert len(client.list_tasks(user_id="u1", phase=1, status=["active", "pending"])) >= 1

    client.list_memories = Mock(return_value=[{"memory": "F" * 120, "metadata": {"category": "finding"}, "created_at": "3"}])
    overview = client.get_memory_overview(user_id="u1")
    assert overview["has_memories"] is True


def test_qdrant_shared_retrieval_filters_results_to_overlapping_target_values():
    class FakeQdrant:
        def __init__(self):
            self.last_scroll_filter = None
            self.last_query_filter = None
            self.points = [
                SimpleNamespace(
                    id="same-target",
                    payload={
                        "memory": "prior operation target context",
                        "target_values": ["https://target.test"],
                        "operation_id": "OP-prior",
                        "active": True,
                    },
                ),
                SimpleNamespace(
                    id="other-target",
                    payload={
                        "memory": "unrelated target context",
                        "target_values": ["https://other.test"],
                        "operation_id": "OP-prior",
                        "active": True,
                    },
                ),
            ]

        def scroll(self, **kwargs):
            self.last_scroll_filter = kwargs["scroll_filter"]
            return self.points, None

        def query_points(self, **kwargs):
            self.last_query_filter = kwargs["query_filter"]
            return SimpleNamespace(points=self.points)

        def retrieve(self, **_kwargs):
            return [self.points[1]]

    client = mod.QdrantMemoryClient.__new__(mod.QdrantMemoryClient)
    client.target_values = ["https://target.test"]
    client.memory_mode = "shared"
    client.operation_id = "OP-current"
    client.collection_name = "test_memories"
    client.qdrant = FakeQdrant()
    client.embeddings = SimpleNamespace(embed_query=lambda _query: [0.1])

    listed = mod.QdrantMemoryClient.list_memories(client)
    searched = mod.QdrantMemoryClient.search(client, "prior context")

    assert [memory["id"] for memory in listed] == ["same-target"]
    assert [memory["id"] for memory in searched] == ["same-target"]
    assert mod.QdrantMemoryClient.get_memory_by_id(client, "other-target") is None
    assert client.qdrant.last_scroll_filter.must[0].key == "target_values"
    assert len(client.qdrant.last_scroll_filter.must) == 1
    assert client.qdrant.last_query_filter.must[0].match.any == ["https://target.test"]


def test_qdrant_memory_rejects_invalid_mode_and_missing_target():
    assert mod.QdrantMemoryClient._memory_mode("shared") == "shared"
    assert mod.QdrantMemoryClient._memory_mode("operation") == "operation"
    with pytest.raises(ValueError, match="operation, shared"):
        mod.QdrantMemoryClient._memory_mode("fresh")
    with pytest.raises(ValueError, match="OperationTarget"):
        mod.QdrantMemoryClient._target_values({})

    client = mod.QdrantMemoryClient.__new__(mod.QdrantMemoryClient)
    client.target_values = []
    client.memory_mode = "shared"
    client.operation_id = "OP-current"
    with pytest.raises(ValueError, match="canonical OperationTarget"):
        mod.QdrantMemoryClient._scope_filter(client)


def test_memory_client_propagates_damaged_plan_instead_of_returning_none(monkeypatch):
    from modules.storage.workflow_json import StoredWorkflowDataError

    error = StoredWorkflowDataError("plans", "OP_TEST", "OP_TEST", "plan_data")
    store = SimpleNamespace(get_plan=Mock(side_effect=error))
    monkeypatch.setattr(mod, "_get_database_store", lambda: store)
    client = object.__new__(mod.QdrantMemoryClient)
    with pytest.raises(StoredWorkflowDataError) as caught:
        client.get_active_plan(operation_id="OP_TEST")
    assert caught.value is error
    store.get_plan.assert_called_once_with("OP_TEST")


@pytest.mark.parametrize("damaged", [False, True])
def test_sqlite_recovery_validates_candidate_before_installing(tmp_path, damaged):
    from modules.storage.workflow_json import StoredWorkflowDataError

    database = tmp_path / "source.db"
    store = mod.SQLiteApplicationStore(str(database), "target")
    plan = mod.OperationPlan(objective="Check scope", current_phase=1, total_phases=1,
                             phases=[mod.PlanPhase(id=1, title="Inspect", status="active")])
    store.store_plan("operation", plan)
    if damaged:
        # Close (checkpoint) so the damaged row lives in the main file, not only
        # in a WAL that the fake sidecar below would overwrite.
        from contextlib import closing

        with closing(sqlite3.connect(database)) as connection:
            connection.execute("UPDATE plans SET plan_data='secret-value{'")
            connection.commit()
    original_bytes = database.read_bytes()
    sidecar = Path(f"{database}-wal")
    sidecar.write_bytes(b"preserved source sidecar")
    if damaged:
        with pytest.raises(StoredWorkflowDataError, match="field=plan_data"):
            store._recover_database()
        assert database.read_bytes() == original_bytes
        assert sidecar.read_bytes() == b"preserved source sidecar"
    else:
        assert store._recover_database() is True
        assert not sidecar.exists()
        assert store.get_plan("operation").objective == "Check scope"
    assert not list(tmp_path.glob("source.recovered-*.db"))
    assert not list(tmp_path.glob("source.dump-*"))


@pytest.mark.parametrize("target_type,target", [("network", "https://target.test"),
                                                ("network", "ssh://target.test"),
                                                ("filesystem", "/repo/project")])
def test_task_proposal_authentication_requirement_survives_compilation(fake_memory_client, target_type, target):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess authorized target", current_phase=1, total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value=target, type=target_type)],
    )
    proposal = task_proposal("Authenticated check", "Inspect assigned target", "auth-check")
    proposal["authentication_requirement"] = {"comparison": "account", "roles": ["member"]}
    Draft202012Validator(mod._TASK_PROPOSAL_INPUT_SCHEMA["json"]).validate({"tasks": [proposal]})
    mod.create_tasks([proposal])
    assert store.tasks[0].recovery_context["authentication_requirement"] == proposal["authentication_requirement"]


@pytest.mark.parametrize("requirement", [{"comparison": "invented"}, {"roles": [""]}, {"count": 2}])
def test_task_proposal_rejects_invalid_authentication_requirements(requirement):
    proposal = task_proposal("Check", "Inspect assigned target", "auth-check")
    proposal["authentication_requirement"] = requirement
    with pytest.raises(ValidationError):
        mod.TaskProposal.model_validate(proposal)


def test_task_proposal_schema_advertises_authentication_requirement():
    schema = mod._TASK_PROPOSAL_INPUT_SCHEMA["json"]["$defs"]["TaskProposal"]["properties"]
    assert schema["authentication_requirement"]["properties"]["comparison"]["enum"] == [
        "none", "account", "role", "tenant",
    ]


@pytest.mark.parametrize("comparison", ["none", "account"])
def test_module_comparison_requirement_is_enforced_before_task_publication(fake_memory_client, comparison):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(objective="Assess target", current_phase=1, total_phases=1,
                                   phases=[mod.PlanPhase(id=1, title="Assessment", status="active")])
    contract = PhaseTaskContract(module="fixture", phase_id=1, mode="fanout", min_mapping_tasks=1,
                                 mapping_workstreams=frozenset({"authorization"}),
                                 authentication_comparison_workstreams=frozenset({"authorization"}))
    proposal = task_proposal("Compare accounts", "Compare authorized identities", "compare")
    proposal.update(workstream="authorization", authentication_requirement={"comparison": comparison})
    submit = mod.build_create_tasks_tool(phase_task_contract=contract)
    if comparison == "none":
        with pytest.raises(ValueError, match="explicit authentication comparison"):
            submit(tasks=[proposal])
        assert store.tasks == []
    else:
        submit(tasks=[proposal])
        assert store.tasks[0].recovery_context["authentication_requirement"]["comparison"] == "account"


def test_snapshot_fanout_retains_distinct_authentication_requirements(fake_memory_client):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess target", current_phase=1, total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Assessment", status="active")],
        targets=[mod.OperationTarget(target_id="target-1", value="http://target.test", type="network")],
    )
    manifest = _write_inventory_manifest()
    common = {"title": "Check assigned identity boundary", "objective": "Check assigned identity boundary",
              "methods": [], "snapshot_refs": [f"artifact:{manifest}"], "target_ids": ["target-1"],
              "criteria": [{"description": "Capture assigned identity boundary evidence"}]}
    requirements = [{"comparison": "none", "roles": ["member"]},
                    {"comparison": "account", "roles": ["member"]}]
    mod.create_tasks([{**common, "authentication_requirement": requirement} for requirement in requirements])
    assert [task.recovery_context["authentication_requirement"] for task in store.tasks] == requirements
    first = store.tasks[0]
    store.tasks[0] = replace(first, status="done")
    reference = f"artifact:{manifest}"
    store.acceptance_results[first.task_uid] = [mod.AcceptanceResult(
        criterion_id=first.acceptance.criteria[0].id, status="assessed_negative", disposition="no_vulnerability",
        summary="Single identity checked", evidence_refs=(reference,),
        coverage=tuple(mod.CoverageResult(item_id=item_id, status="assessed_negative", evidence_refs=(reference,))
                       for item_id in first.acceptance.basis.item_ids),
    )]
    store.tasks = store.tasks[:1]
    result = json.loads(mod.create_tasks([{**common, "authentication_requirement": requirements[1]}]))
    assert result["created_count"] == 1
    assert store.tasks[-1].recovery_context["authentication_requirement"] == requirements[1]


@pytest.mark.parametrize("index", [None, -1, 99, True, "0"])
def test_task_repair_unknown_rejection_unlocks_batch_and_refreshes_signature(index):
    original = mod.TaskProposal.model_validate(task_proposal("Original", "Inspect assigned source", "inspect"))
    guard = mod.TaskProposalRepairGuard()
    guard.capture([original])
    guard.restore([original])
    previous = guard.last_submitted_signature
    error = ValueError("Batch rejected")
    error.diagnostic = {"proposal_index": index}
    guard.mark_rejected(error)
    corrected = [original.model_copy(update={"title": "Corrected"}),
                 original.model_copy(update={"title": "Additional independent work"})]
    assert guard.restore(corrected) == corrected
    assert guard.last_submitted_signature != previous
    guard.capture(corrected)
    assert len(guard.baseline) == 2
    assert guard.valid_indexes == {0, 1}
    guard.mark_rejected(ValueError("Batch constraints rejected"))
    assert not guard.valid_indexes
    assert guard.restore([original.model_dump()]) == [original.model_dump()]
    assert "Original" in guard.last_submitted_signature


def test_task_repair_indexed_rejection_preserves_unaffected_proposal_count():
    proposals = [mod.TaskProposal.model_validate(task_proposal(title, "Inspect assigned input", "inspect"))
                 for title in ["Preserve", "Repair"]]
    guard = mod.TaskProposalRepairGuard()
    guard.capture(proposals)
    guard.mark_rejected(mod.TaskProposalValidationError("Invalid objective", proposal_index=1))
    guard.restore(proposals)
    original_signature = guard.last_submitted_signature
    with pytest.raises(ValueError, match="count and order"):
        guard.restore(proposals[:1])
    assert guard.last_submitted_signature != original_signature
    assert len(json.loads(guard.last_submitted_signature)) == 1
    guard.capture(proposals[:1])
    corrected = [proposals[0].model_copy(update={"title": "Unrelated change"}),
                 proposals[1].model_copy(update={"title": "Corrected"})]
    guard.capture(corrected)
    assert [proposal.title for proposal in guard.restore(corrected)] == ["Preserve", "Corrected"]


@pytest.mark.parametrize("entrypoint", ["submitter", "controller"])
@pytest.mark.parametrize("kind,value", [("endpoint", "https://target.test/input"),
                                        ("service", "tcp://target.test:9000"),
                                        ("workflow", "/workspace/source.py")])
def test_snapshot_workstream_correction_survives_shared_submitter_sqlite(
    fake_memory_client, tmp_path, monkeypatch, kind, value, entrypoint,
):
    _client, _fake_store = fake_memory_client
    monkeypatch.setattr(mod, "_operation_output_root", lambda: str(tmp_path))
    store = mod.SQLiteApplicationStore(str(tmp_path / "repair.db"), "target")
    plan = mod.OperationPlan(
        objective="Assess", current_phase=1, total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Develop hypotheses", status="active")],
        targets=[mod.OperationTarget("target-1", value, "filesystem" if value.startswith("/") else "network")],
    )
    store.store_plan("op1", plan)
    monkeypatch.setattr(mod, "_get_database_store", lambda: store)
    manifest = {"schema_version": mod.INVENTORY_MANIFEST_SCHEMA_VERSION, "unassessed_gaps": [], "items": [{
        "id": "subject", "target_id": "target-1", "kind": kind, "value": value, "attributes": {},
    }]}
    directory = tmp_path / "artifacts"
    directory.mkdir(exist_ok=True)
    (directory / "inventory.json").write_text(json.dumps(manifest))
    proposal = mod.TaskProposal.model_validate({
        "title": "Develop hypotheses", "objective": "Develop safe future tests for the assigned subject",
        "snapshot_refs": ["artifact:artifacts/inventory.json"], "methods": [],
        "criteria": [{"description": "Publish supported future tests or a reasoned no-hypothesis disposition"}],
        "target_ids": ["target-1"],
    })
    if entrypoint == "controller":
        from modules.agents import multi_agent_workflow as workflow
        from modules.config.types import BudgetConfig
        from tests.test_multi_agent_workflow import _runtime

        runtime = _runtime()
        runtime.operation_id = "op1"
        responses = [proposal.model_dump(), proposal.model_copy(update={
            "workstream": "hypothesis_generation",
        }).model_dump()]
        prompts = []

        def generate(_role, prompt, *_args):
            prompts.append(prompt)
            return {"tasks": [responses[len(prompts) - 1]]}

        controller = workflow.MultiAgentWorkflowController(
            runtime=runtime, budget=BudgetConfig(max_duration_minutes=60),
            state_store=workflow.WorkflowStateStore("op1"), structured_runner=generate,
            text_runner=lambda *_args: pytest.fail("Unexpected JSON fallback"),
        )
        batch = workflow.TaskCreationBatch(
            1, 1, "artifact:artifacts/inventory.json", (("target-1", kind, value, ("subject",)),), 0,
        )
        monkeypatch.setattr(controller, "_task_creation_batches", lambda *_args: [batch])
        monkeypatch.setattr(workflow, "_operation_output_root", lambda: str(tmp_path))
        outcome = controller._create_tasks(plan, plan.phases[0])
        assert outcome.created_count == 1 and outcome.attempts == 2
        assert len(store.get_tasks("op1")) == 1
        assert "proposal_index=0" in prompts[1]
        return
    guard = mod.TaskProposalRepairGuard()
    observed = []

    def observe(_input, _result, error):
        if error is not None:
            observed.append(error)
            guard.mark_rejected(error)

    submit = mod.build_create_tasks_submitter(
        coverage_item_ids={"subject"}, expected_snapshot_ref="artifact:artifacts/inventory.json",
        repair_guard=guard, invocation_observer=observe,
    )
    guard.capture([proposal])
    with pytest.raises(mod.TaskProposalValidationError, match="non-empty workstream"):
        submit([proposal])
    rejected_signature = guard.last_submitted_signature
    assert observed[0].diagnostic["proposal_index"] == 0
    assert store.get_tasks("op1") == []
    corrected = proposal.model_copy(update={"workstream": "hypothesis_generation"})
    duplicate_batch = [corrected, corrected.model_copy(update={"title": "Another goal"})]
    guard.capture(duplicate_batch)
    with pytest.raises(ValueError, match="distinct snapshot proposal workstreams"):
        submit(duplicate_batch)
    assert not guard.valid_indexes
    assert store.get_tasks("op1") == []
    guard.capture([corrected])
    assert json.loads(submit([corrected]))["created_count"] == 1
    assert guard.last_submitted_signature != rejected_signature
    persisted = store.get_tasks("op1")
    assert len(persisted) == 1
    assert persisted[0].recovery_context["coverage_family"] == "hypothesis_generation"
    assert persisted[0].acceptance.basis.item_ids == ("subject",)


def test_multiple_missing_workstreams_unlock_entire_batch_without_serial_repairs():
    proposals = [mod.TaskProposal.model_validate({
        "title": title, "objective": "Assess assigned frozen input",
        "snapshot_refs": ["artifact:inventory.json"], "criteria": [{"description": "Record an assessed outcome"}],
    }) for title in ["First", "Second"]]
    guard = mod.TaskProposalRepairGuard()
    guard.capture(proposals)
    submit = mod.build_create_tasks_submitter(
        coverage_item_ids={"subject"}, repair_guard=guard,
        invocation_observer=lambda _input, _result, error: guard.mark_rejected(error) if error else None,
    )
    with pytest.raises(mod.TaskProposalValidationError) as rejected:
        submit(proposals)
    assert rejected.value.diagnostic["proposal_index"] is None
    assert not guard.valid_indexes
    corrected = [proposal.model_copy(update={"workstream": f"goal_{index}"})
                 for index, proposal in enumerate(proposals)]
    assert guard.restore(corrected) == corrected


@pytest.fixture
def hypothesis_generation_controller(fake_memory_client, tmp_path, monkeypatch):
    """Exercise controller batching and compilation against the real workflow database."""
    from modules.agents import multi_agent_workflow as workflow
    from modules.config.types import BudgetConfig
    from tests.test_multi_agent_workflow import _runtime

    store = mod.SQLiteApplicationStore(str(tmp_path / "hypotheses.db"), "target")
    monkeypatch.setattr(mod, "_get_database_store", lambda: store)
    monkeypatch.setattr(mod, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(workflow, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(workflow, "_get_database_store", lambda: store)
    runtime = _runtime()
    runtime.operation_id = "op1"

    def unexpected(*_args, **_kwargs):
        pytest.fail("Hypothesis generation must not invoke a task proposal agent")

    controller = workflow.MultiAgentWorkflowController(
        runtime=runtime, budget=BudgetConfig(max_duration_minutes=60),
        state_store=workflow.WorkflowStateStore("op1"),
        structured_runner=unexpected, text_runner=unexpected,
    )
    events = []
    monkeypatch.setattr(controller, "_emit_workflow_event", events.append)
    monkeypatch.setattr(controller, "_task_creator_prompt", unexpected)

    def initialize(items, targets=None):
        phase = mod.PlanPhase(
            id=2, title="Develop future tests", status="active", produces_hypotheses=True,
            criteria="Derive evidence-grounded future tests from frozen observations",
        )
        plan = mod.OperationPlan(
            objective="Assess assigned subjects", current_phase=2, total_phases=2,
            phases=[mod.PlanPhase(id=1, title="Inventory", status="done"), phase],
            targets=targets or [mod.OperationTarget("target-1", "https://target.test", "network")],
        )
        store.store_plan("op1", plan)
        manifest = tmp_path / "inventory.json"
        manifest.write_text(json.dumps({"schema_version": 1, "items": items, "unassessed_gaps": []}))
        store.store_task("op1", mod.Task(
            task_uid="producer", title="Map subjects", objective="Collect inventory", phase=1, status="done",
            acceptance=make_acceptance(), evidence=["artifact:inventory.json"],
        ))
        return plan, phase, manifest

    return controller, store, initialize, events


def test_hypothesis_generation_assigns_74_routes_and_96_items_without_model(hypothesis_generation_controller):
    controller, store, initialize, events = hypothesis_generation_controller
    items = [{
        "id": f"endpoint-{index}", "target_id": "target-1", "kind": "endpoint",
        "value": f"https://target.test/route/{index}", "attributes": {},
    } for index in range(74)]
    items.extend({
        "id": f"parameter-{index}", "target_id": "target-1", "kind": "parameter", "value": "input",
        "attributes": {"endpoint_id": f"endpoint-{index}"},
    } for index in range(22))
    plan, phase, _manifest = initialize(items)

    outcome = controller._create_tasks(plan, phase)

    tasks = controller.state.list_tasks(phase=2)
    assert outcome.created_count == 74 and outcome.attempts == 0 and outcome.batch_count == 1
    assert len(tasks) == 74
    assert {item for task in tasks for item in task.acceptance.basis.item_ids} == {item["id"] for item in items}
    assert all(task.recovery_context["coverage_family"] == "hypothesis_generation" for task in tasks)
    assert all(task.acceptance.basis.source_refs == ("artifact:inventory.json",) for task in tasks)
    assert all(any(req.kind == "hypothesis_set" for req in task.acceptance.criteria[0].evidence_requirements)
               for task in tasks)
    assert all("no_testable_hypotheses" in task.acceptance.criteria[0].description for task in tasks)
    assert len(tasks[0].acceptance.basis.item_ids) in {1, 2}
    original_ids = {task.task_uid for task in tasks}
    for index, task in enumerate(tasks):
        store.store_task("op1", replace(task, status=["pending", "active", "done"][index % 3]))
    repeated = controller._create_tasks(plan, phase)
    assert repeated.created_count == 0 and repeated.attempts == 0 and repeated.batch_count == 0
    assert {task.task_uid for task in controller.state.list_tasks(phase=2)} == original_ids
    assert events[-1]["creation_kind"] == "hypothesis_generation"
    assert events[-1]["batch_count"] == 0


@pytest.mark.parametrize("kind,value,target_type", [
    ("endpoint", "https://target.test/input", "network"),
    ("service", "tcp://target.test:9000", "network"),
    ("workflow", "/workspace/source.py", "filesystem"),
])
def test_hypothesis_generation_reuses_legacy_assignments_and_new_snapshot(
    hypothesis_generation_controller, kind, value, target_type,
):
    controller, store, initialize, _events = hypothesis_generation_controller
    plan, phase, manifest = initialize([{
        "id": "subject", "target_id": "target-1", "kind": kind, "value": value, "attributes": {},
    }], [mod.OperationTarget("target-1", value, target_type)])
    assert controller._create_tasks(plan, phase).created_count == 1
    task = controller.state.list_tasks(phase=2)[0]
    # Prior model-created work may carry another family and its original acceptance contract.
    store.store_task("op1", replace(task, recovery_context={**task.recovery_context, "coverage_family": "legacy"}))
    assert controller._create_tasks(plan, phase).created_count == 0
    data = json.loads(manifest.read_text())
    data["items"][0]["attributes"]["observation"] = "fresh evidence"
    manifest.write_text(json.dumps(data))
    assert controller._create_tasks(plan, phase).created_count == 1
    assert len({task.acceptance.basis.snapshot_hash for task in controller.state.list_tasks(phase=2)}) == 2


@pytest.mark.parametrize("failure", ["missing", "unreadable", "malformed", "ineligible"])
def test_hypothesis_generation_missing_inventory_fails_without_model(hypothesis_generation_controller, failure):
    controller, store, initialize, _events = hypothesis_generation_controller
    plan, phase, manifest = initialize([{
        "id": "subject", "target_id": "target-1", "kind": "endpoint", "value": "https://target.test/input",
    }])
    if failure == "missing":
        manifest.unlink()
    elif failure == "unreadable":
        manifest.unlink()
        manifest.mkdir()
    elif failure == "malformed":
        manifest.write_text("not-json")
    else:
        producer = controller.state.list_tasks(phase=1)[0]
        store.store_task("op1", replace(producer, status="pending"))
    with pytest.raises(ValueError, match="requires a completed prior inventory manifest"):
        controller._create_tasks(plan, phase)
    assert controller.state.list_tasks(phase=2) == []


def test_hypothesis_generation_validates_all_batches_before_persistence(hypothesis_generation_controller, monkeypatch):
    controller, _store, initialize, _events = hypothesis_generation_controller
    plan, phase, _manifest = initialize([{
        "id": f"subject-{index}", "target_id": "target-1", "kind": "endpoint",
        "value": f"https://target.test/{index}",
    } for index in range(2)])
    batch = controller._task_creation_batches(plan, phase, "")[0]
    first = replace(batch, index=1, total=2, groups=batch.groups[:1])
    second = replace(batch, index=2, total=2, groups=batch.groups[1:], snapshot_ref="artifact:missing.json")
    monkeypatch.setattr(controller, "_task_creation_batches", lambda *_args: [first, second])
    with pytest.raises(ValueError):
        controller._create_tasks(plan, phase)
    assert controller.state.list_tasks(phase=2) == []
    second = replace(second, snapshot_ref=batch.snapshot_ref)
    assert controller._create_tasks(plan, phase).created_count == 2


def test_hypothesis_generation_multiple_targets_batches_and_failed_work(hypothesis_generation_controller):
    controller, store, initialize, events = hypothesis_generation_controller
    items = [{
        "id": f"subject-{index}", "target_id": f"target-{index % 2 + 1}", "kind": "endpoint",
        "value": f"https://target.test/{index}",
    } for index in range(30)]
    plan, phase, _manifest = initialize(items, [
        mod.OperationTarget("target-1", "https://target.test", "network"),
        mod.OperationTarget("target-2", "https://target.test", "network"),
    ])
    # Input size may partition bookkeeping batches but must not reduce coverage.
    controller.runtime.prompt_token_limit = 100
    outcome = controller._create_tasks(plan, phase)
    assert outcome.created_count == 30 and outcome.attempts == 0 and outcome.batch_count > 1
    tasks = controller.state.list_tasks(phase=2)
    by_id = {item["id"]: item for item in items}
    for task in tasks:
        assert task.target_ids == [by_id[task.acceptance.basis.item_ids[0]]["target_id"]]
    failed = tasks[0]
    store.store_task("op1", replace(failed, status="partial_failure"))
    assert controller._create_tasks(plan, phase).created_count == 1
    assert len(controller.state.list_tasks(phase=2)) == 31
    assert events[-1]["created_count"] == 1


@pytest.mark.parametrize("invalid_batch", ["snapshot", "subjects"])
def test_hypothesis_generation_rejects_unbound_batch(hypothesis_generation_controller, invalid_batch):
    from modules.agents.multi_agent_workflow import TaskCreationBatch

    controller, _store, initialize, _events = hypothesis_generation_controller
    _plan, phase, _manifest = initialize([])
    batch = TaskCreationBatch(
        1, 1, None if invalid_batch == "snapshot" else "artifact:inventory.json",
        () if invalid_batch == "subjects" else (("target-1", "endpoint", "https://target.test", ("item",)),), 0,
    )
    with pytest.raises(ValueError, match="requires assigned frozen inventory subjects"):
        controller._create_hypothesis_generation_tasks(phase, [batch])
    assert controller.state.list_tasks(phase=2) == []


def test_hypothesis_generation_uses_pinned_inventory_and_fails_if_unavailable(hypothesis_generation_controller):
    controller, _store, initialize, _events = hypothesis_generation_controller
    plan, phase, manifest = initialize([{
        "id": "subject", "target_id": "target-1", "kind": "endpoint", "value": "https://target.test/input",
    }])
    phase = replace(phase, source_manifest_refs=("artifact:inventory.json",))
    plan = replace(plan, phases=[plan.phases[0], phase])
    controller.state.store_plan(plan)
    assert controller._create_tasks(plan, phase).created_count == 1
    manifest.unlink()
    with pytest.raises(ValueError):
        controller._create_tasks(plan, phase)
    assert len(controller.state.list_tasks(phase=2)) == 1


def test_hypothesis_generation_requires_prior_inventory_phase(hypothesis_generation_controller):
    controller, _store, initialize, _events = hypothesis_generation_controller
    plan, phase, _manifest = initialize([])
    phase = replace(phase, id=1)
    plan = replace(plan, current_phase=1, total_phases=1, phases=[phase])
    controller.state.store_plan(plan)
    with pytest.raises(ValueError, match="requires a completed prior inventory manifest"):
        controller._create_tasks(plan, phase)


@pytest.mark.parametrize("fresh", [
    'password="synthetic-secret-123"',
    '\n\nconst config = {\n password: "synthetic-secret-123"\n};',
    'other=1;password="synthetic-secret-123";token="another-secret-456"',
])
def test_secret_comparison_ignores_transformation_and_locations(fake_memory_client, fresh):
    root = Path(mod._operation_output_root()) / "artifacts"
    root.mkdir(parents=True, exist_ok=True)
    source = root / "source.txt"
    source.write_text('password="synthetic-secret-123"')
    exposure = mod.detect_secret_exposures(str(source))[0]
    candidate = {"evidence_assertions": [
        {"type": "secret_exposure", "kind": exposure.kind, "digest": exposure.digest,
         "artifact": str(source), "source_location": {"line_number": 99}},
    ]}
    target = root / "fresh.txt"
    target.write_text(fresh)
    result = mod._compare_secret_exposure(candidate, str(target))
    assert result["available"] and result["all_predicates_reproduced"]
    assert result["matching_predicates"][0]["source_location"]["line_number"] != 99
    assert "synthetic-secret-123" not in str(result)
    for negative in [exposure.digest, 'password="different-secret-456"', "no credentials"]:
        target.write_text(negative)
        result = mod._compare_secret_exposure(candidate, str(target))
        assert result["available"] and not result["all_predicates_reproduced"]
        assert result["matching_predicates"] == []


def test_secret_comparison_multiple_predicates_and_unavailable(fake_memory_client, monkeypatch):
    artifact = Path(mod._operation_output_root()) / "artifacts" / "multiple.txt"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text('password="synthetic-secret-123"\ntoken="another-secret-456"')
    assertions = [{"type": "secret_exposure", "kind": item.kind, "digest": item.digest}
                  for item in mod.detect_secret_exposures(str(artifact))]
    assert len(assertions) == 2
    candidate = {"verification_packet": {"evidence_assertions": assertions}}
    assert mod._compare_secret_exposure(candidate, str(artifact))["all_predicates_reproduced"]
    artifact.write_text('password="synthetic-secret-123"')
    result = mod._compare_secret_exposure(candidate, str(artifact))
    assert result["available"] and not result["all_predicates_reproduced"]
    assert len(result["matching_predicates"]) == 1
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError()))
    result = mod._compare_secret_exposure(candidate, str(artifact))
    assert result["available"] is False
    assert result["matching_predicates"] == []
    with pytest.raises(ValueError):
        mod._compare_secret_exposure(candidate, "artifact:missing.txt")


def test_outage_invalidates_only_interrupted_tasks_atomically(tmp_path):
    store = mod.SQLiteApplicationStore(str(tmp_path / "outage.db"), "target")
    for uid in ("running", "finished"):
        store.store_task("OP_OUTAGE", mod.Task(
            task_uid=uid, title=uid, objective="Check service", acceptance=make_acceptance("check"),
            phase=1, status="done", evidence=["artifact:result"],
            recovery_context={"pending_controller_acceptance": {"stale": True}},
        ))
    store.invalidate_target_outage_tasks("OP_OUTAGE", ["running"], "Target offline")
    tasks = {task.task_uid: task for task in store.get_tasks("OP_OUTAGE")}
    assert tasks["running"].status == "pending"
    assert tasks["running"].evidence == []
    assert "pending_controller_acceptance" not in tasks["running"].recovery_context
    assert tasks["running"].recovery_context["invalidated_target_outage_results"][0]["evidence"] == ["artifact:result"]
    assert tasks["finished"].status == "done"
    assert tasks["finished"].evidence == ["artifact:result"]
    with pytest.raises(ValueError):
        store.invalidate_target_outage_tasks("OP_OUTAGE", ["finished", "missing"], "offline")
    assert next(task for task in store.get_tasks("OP_OUTAGE") if task.task_uid == "finished").status == "done"


def test_outage_reopens_completed_phase_and_archives_acceptance(tmp_path):
    import sqlite3

    database = tmp_path / "outage-ledger.db"
    store = mod.SQLiteApplicationStore(str(database), "target")
    operation = "OP_OUTAGE"
    store.store_plan(operation, mod.OperationPlan(
        objective="Check target", current_phase=1, total_phases=1, assessment_complete=True,
        phases=[mod.PlanPhase(id=1, title="Check", status="done")],
    ))
    store.store_task(operation, mod.Task(
        task_uid="running", title="Check", objective="Check target", acceptance=make_acceptance("check"),
        phase=1, status="done",
    ))
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO task_acceptance_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("target", operation, "running", "check", "satisfied", "observation", "stale", "[]", "{}", "now"),
        )
    store.invalidate_target_outage_tasks(operation, ["running"], "offline")
    assert store.get_acceptance_results(operation, "running") == []
    plan = store.get_plan(operation)
    assert plan.assessment_complete is False
    assert plan.phases[0].status == "active"
    archive = store.get_tasks(operation)[0].recovery_context["invalidated_target_outage_results"]
    assert archive[0]["acceptance_results"][0][3] == "stale"


def test_outage_fences_late_writes_until_a_new_operation_process(tmp_path):
    database = tmp_path / "fenced.db"
    store = mod.SQLiteApplicationStore(str(database), "target")
    task = mod.Task(task_uid="task", title="Check", objective="Check", acceptance=make_acceptance("check"),
                    phase=1, status="active")
    store.store_task("OP", task)
    store.invalidate_target_outage_tasks("OP", ["task"], "offline")
    with pytest.raises(ValueError, match="late result write rejected"):
        store.patch_task("OP", "task", status="done")
    with pytest.raises(ValueError, match="late result write rejected"):
        store.store_task("OP", task)
    with pytest.raises(ValueError, match="late result write rejected"):
        store.store_acceptance_results("OP", "task", [])
    resumed = mod.SQLiteApplicationStore(str(database), "target")
    resumed.patch_task("OP", "task", status="active")
    assert resumed.get_tasks("OP")[0].status == "active"


@pytest.mark.parametrize("resolution", ["objective_verified", "objective_rejected", None])
def test_outage_clears_objective_results_for_continuation(tmp_path, resolution):
    database = str(tmp_path / "objective-outage.db")
    store = mod.SQLiteApplicationStore(database, "target")
    for uid in ("affected", "unrelated"):
        store.store_task("OP", mod.Task(
            task_uid=uid, title=uid, objective="Check", acceptance=make_acceptance("check"),
            phase=1, status="done",
        ))
        store.store_objective_candidate("OP", uid, uid, {}, uid)
        store.store_objective_validation("OP", uid, {"outcome": "confirmed"})
        if resolution:
            store.resolve_objective_candidate("OP", uid, resolution)
    with pytest.raises(ValueError):
        store.invalidate_target_outage_tasks("OP", ["affected", "missing"], "offline")
    assert store.get_objective_candidate("OP", "affected")["validation_data"] == {"outcome": "confirmed"}
    store.invalidate_target_outage_tasks("OP", ["affected"], "offline")
    resumed = mod.SQLiteApplicationStore(database, "target")
    record = resumed.get_objective_candidate("OP", "affected")
    assert record["resolution"] is None
    assert record["validation_data"] is None
    assert resumed.get_objective_candidate("OP", "unrelated")["validation_data"] == {"outcome": "confirmed"}
    task = next(task for task in resumed.get_tasks("OP") if task.task_uid == "affected")
    assert task.status == "pending"
    archive = task.recovery_context["invalidated_target_outage_results"][0]["objective_validations"]
    assert archive[0][0] == "affected"
    assert archive[0][2] == resolution
    resumed.store_objective_validation("OP", "affected", {"outcome": "rejected"})
    resumed.resolve_objective_candidate("OP", "affected", "objective_rejected")
    assert resumed.get_objective_candidate("OP", "affected")["resolution"] == "objective_rejected"


@pytest.mark.parametrize("reject", [False, True])
def test_publication_validator_runs_before_acceptance_write(fake_memory_client, reject):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task("publication-check", "Assess", "Assess", make_acceptance("publication-check"), 1, "active")
    store.store_task("op1", task)
    calls = []

    def validate(current, references):
        calls.append(current.task_uid)
        assert references
        if reject:
            raise ValueError("Missing attributes.usage_evidence")

    tool = mod.build_record_task_acceptance_tool(task.task_uid, publication_validator=validate)
    if reject:
        with pytest.raises(ValueError, match="usage_evidence"):
            tool(status="satisfied", disposition="observation", summary="Result",
                 evidence_refs=[f"artifact:{manifest}"])
        assert store.get_acceptance_results("op1", task.task_uid) == []
    else:
        assert json.loads(tool(status="satisfied", disposition="observation", summary="Result",
                               evidence_refs=[f"artifact:{manifest}"]))["complete"] is True
    assert calls == [task.task_uid]


def test_inventory_snapshot_publication_preserves_source_and_reuses_digest(fake_memory_client):
    _client, _store = fake_memory_client
    source = _write_inventory_manifest()
    original = source.read_bytes()
    manifest, digest = mod._load_inventory_manifest(f"artifact:{source}")
    manifest["unassessed_gaps"].append("Retained unresolved subject")
    reference = mod._publish_inventory_snapshot(f"artifact:{source}", manifest)
    assert reference != mod.canonical_artifact_reference(f"artifact:{source}")
    assert source.read_bytes() == original
    loaded, updated_digest = mod._load_inventory_manifest(reference)
    assert loaded == manifest
    assert updated_digest != digest
    assert mod._publish_inventory_snapshot(f"artifact:{source}", manifest) == reference
    destination = Path(mod._artifact_path_from_ref(reference))
    destination.write_text("{}")
    with pytest.raises(ValueError, match="collision"):
        mod._publish_inventory_snapshot(f"artifact:{source}", manifest)
    assert source.read_bytes() == original


@pytest.mark.parametrize("persist", [True, False])
def test_inventory_legacy_normalization_never_writes_source(fake_memory_client, persist):
    _client, _store = fake_memory_client
    source = _write_inventory_manifest()
    payload = json.loads(source.read_text())
    payload.pop("schema_version")
    source.write_text(json.dumps(payload))
    original = source.read_bytes()
    first, digest = mod._load_inventory_manifest(f"artifact:{source}", persist_normalization=persist)
    assert first["schema_version"] == 1
    assert mod._load_inventory_manifest(f"artifact:{source}")[1] == digest
    assert source.read_bytes() == original
    reference = mod._publish_inventory_snapshot(f"artifact:{source}", first)
    assert mod._load_inventory_manifest(reference)[1] == digest
    assert source.read_bytes() == original


@pytest.mark.parametrize("indexes", [[0, 2], [], [True], [3], [0, 0], None])
def test_task_repair_shared_scope(indexes):
    proposals = [
        mod.TaskProposal.model_validate(task_proposal(str(index), "Bounded work", "inspect"))
        for index in range(3)
    ]
    guard = mod.TaskProposalRepairGuard()
    guard.capture(proposals)
    error = ValueError("shared constraint")
    error.diagnostic = {"affected_proposal_indexes": indexes}
    guard.mark_rejected(error)
    corrected = [proposal.model_copy(update={"title": "Corrected"}) for proposal in proposals]
    restored = guard.restore(corrected)
    if indexes == [0, 2]:
        assert [proposal.title for proposal in restored] == ["Corrected", "1", "Corrected"]
    else:
        assert restored == corrected


def test_shared_snapshot_rejection_reports_all_affected_before_persistence(fake_memory_client, monkeypatch):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Assess", current_phase=1, total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Coverage", status="active")],
    )
    monkeypatch.setattr(mod, "_resolve_proposal_snapshot_refs", lambda proposal, existing: proposal)
    proposals = [
        mod.TaskProposal.model_validate({
            "title": f"Coverage {index}", "objective": "Inspect frozen subjects",
            "snapshot_refs": ["artifact:artifacts/old.json"], "methods": [],
            "criteria": [{"description": "Record bounded evidence"}],
            "workstream": f"coverage_{index}",
        })
        for index in range(3)
    ]
    guard = mod.TaskProposalRepairGuard()
    guard.capture(proposals)
    before = list(store.get_tasks(mod._operation_id()))
    submit = mod.build_create_tasks_submitter(
        expected_snapshot_ref="artifact:artifacts/new.json", repair_guard=guard,
    )
    with pytest.raises(mod.TaskProposalValidationError) as caught:
        submit(proposals)
    assert caught.value.diagnostic["affected_proposal_indexes"] == [0, 1, 2]
    assert store.get_tasks(mod._operation_id()) == before
    guard.mark_rejected(caught.value)
    corrected = [
        proposal.model_copy(update={"snapshot_refs": ["artifact:artifacts/new.json"]})
        for proposal in proposals
    ]
    assert guard.restore(corrected) == corrected


@pytest.mark.parametrize("subject", ["https://target.test/item", "tcp://target.test:9000", "/workspace/source.py"])
def test_snapshot_dependency_survives_sqlite_consumer_reset(fake_memory_client, tmp_path, monkeypatch, subject):
    _client, _fake = fake_memory_client
    store = mod.SQLiteApplicationStore(str(tmp_path / "dependency.db"), "target")
    plan = mod.OperationPlan(objective="Assess", current_phase=3, total_phases=3,
        phases=[mod.PlanPhase(id=1, title="Map", status="done"),
                mod.PlanPhase(id=2, title="Prepare", status="done"),
                mod.PlanPhase(id=3, title="Assess", status="active")])
    store.store_plan("op1", plan)
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"][0]["value"] = subject
    payload["items"][0]["kind"] = "endpoint" if subject.startswith("https:") else "service"
    manifest.write_text(json.dumps(payload))
    original = manifest.read_bytes()
    acceptance = mod.AcceptanceContract(mode="coverage", basis=mod.AcceptanceBasis(
        kind="snapshot", description="Inventory", source_refs=[f"artifact:{manifest}"],
    ), criteria=[mod.AcceptanceCriterion(id="assess", description="Assess inventory",
        evidence_requirements=[mod.EvidenceRequirement(kind="artifact")])])
    frozen = mod._freeze_and_validate_acceptance(acceptance, [])
    consumer = mod.Task(task_uid="consumer", title="Assess", objective="Assess",
        phase=3, status="done", acceptance=frozen, evidence=list(frozen.basis.source_refs))
    store.store_task("op1", consumer)
    store.reset_phases_for_replan("op1", [3])
    archived = store.get_tasks("op1")
    assert archived[0].status == "replanned"
    replacement = mod._freeze_and_validate_acceptance(frozen, archived)
    assert replacement.basis.snapshot_hash == frozen.basis.snapshot_hash
    assert replacement.basis.source_refs == frozen.basis.source_refs
    assert manifest.read_bytes() == original
    assert store.get_tasks("op1")[0].acceptance == frozen
    monkeypatch.setattr(mod, "_get_database_store", lambda: store)
    monkeypatch.setattr(mod, "_get_active_plan", lambda: store.get_plan("op1"))
    mod.create_tasks([{
        "title": "Replacement assessment", "objective": "Assess frozen inventory",
        "basis_description": "Existing immutable snapshot", "methods": [], "limits": {},
        "snapshot_refs": list(frozen.basis.source_refs),
        "criteria": [{"description": "Assess assigned subjects"}],
    }])
    pending = [task for task in store.get_tasks("op1") if task.status == "pending"]
    assert pending
    assert all(task.phase == 3 for task in pending)


@pytest.mark.parametrize("changed", [False, True])
def test_resolution_acceptance_replay_rejects_changed_publication(fake_memory_client, changed):
    _client, store = fake_memory_client
    manifest = _write_inventory_manifest()
    task = mod.Task("publication-replay", "Map", "Map", make_acceptance("inventory"), 1, "active",
                    recovery_context={"inventory_resolution": True})
    store.store_task("op1", task)
    tool = mod.build_record_task_acceptance_tool(task.task_uid)
    schema = get_tool_spec(tool)["inputSchema"]["json"]
    assert schema["properties"]["publication_ref"]["type"] == "string"
    assert "publication_ref" not in schema["required"]
    validated = tool._metadata.validate_input({"status": "satisfied", "disposition": "observation",
        "summary": "Mapped", "evidence_refs": [f"artifact:{manifest}"],
        "publication_ref": f"artifact:{manifest}"})
    assert validated["publication_ref"] == f"artifact:{manifest}"
    arguments = dict(status="satisfied", disposition="observation", summary="Mapped",
                     evidence_refs=[f"artifact:{manifest}"], publication_ref=f"artifact:{manifest}")
    other = manifest.with_name("other.json")
    other.write_text(manifest.read_text())
    with pytest.raises(ValueError, match="included in evidence_refs"):
        tool(**{**arguments, "evidence_refs": [f"artifact:{other}"]})
    store.store_task("op1", replace(task, recovery_context={}))
    generic_tool = mod.build_record_task_acceptance_tool(task.task_uid)
    generic_schema = get_tool_spec(generic_tool)["inputSchema"]["json"]
    assert "publication_ref" not in generic_schema["properties"]
    with pytest.raises(ValueError, match="only for inventory resolution"):
        tool(**arguments)
    store.store_task("op1", task)
    assert json.loads(tool(**arguments))["complete"]
    if changed:
        from pathlib import Path

        path = Path(manifest)
        path.write_text(path.read_text().replace('"items":', '"revision": 2, "items":'))
        with pytest.raises(mod.PublicationValidationError, match="publication conflict"):
            tool(**arguments)
    else:
        assert json.loads(tool(**arguments))["replayed"]


def test_mapping_execution_gap_runtime_submission(fake_memory_client):
    _client, store = fake_memory_client
    artifact = _write_inventory_manifest()
    task = mod.Task(
        task_uid="mapping-gap", title="Map assigned request", objective="Map",
        acceptance=mod.AcceptanceContract(
            mode="coverage",
            basis=mod.AcceptanceBasis(kind="snapshot", description="frozen", source_refs=["target:target-1"], item_ids=["item"]),
            criteria=[mod.AcceptanceCriterion(
                id="criterion", description="Map",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)], execution_requirements=[mod.ExecutionRequirement(
                    id="execute", description="Execute", subject_ref="target:target-1", item_ids=["item"],
                )],
            )],
        ), phase=3, status="active",
        recovery_context={"phase_task_contract": {"task_role": "mapping"}},
    )
    store.store_task("op1", task)
    tool = mod.build_record_task_acceptance_tool(task.task_uid)
    gap = dict(requirement_id="execute", item_id="item", identity="anonymous", reason="unsafe_to_execute",
               explanation="Cannot bound execution", evidence_ref=f"artifact:{artifact}")
    arguments = dict(status="inaccessible", disposition="observation", summary="Withheld",
                     evidence_refs=[f"artifact:{artifact}"], execution_gaps=[gap])
    assert tool._metadata.validate_input(arguments)["execution_gaps"] == [gap]
    with pytest.raises(ValueError, match="disposition observation"):
        tool(**{**arguments, "disposition": "no_vulnerability"})
    with pytest.raises(ValueError, match="Artifact does not exist"):
        tool(**{**arguments, "execution_gaps": [{**gap, "evidence_ref": "artifact:artifacts/other.json"}]})
    result = json.loads(tool(**arguments))
    assert result["complete"] is False
    assert result["status"] == "partial_failure"
    current = next(item for item in store.get_tasks("op1") if item.task_uid == task.task_uid)
    assert current.recovery_context["execution_gaps"][0]["reason"] == "unsafe_to_execute"
    assert current.recovery_context["execution_gaps"][0]["evidence_ref"] in current.evidence
    assert "task_evidence" in current.recovery_context["execution_gaps"][0]["evidence_ref"]
    assert not current.recovery_context.get("execution_evidence_receipts")
    assert json.loads(tool(**arguments))["complete"] is False
    current = next(item for item in store.get_tasks("op1") if item.task_uid == task.task_uid)
    assert len(current.recovery_context["execution_gaps"]) == 1
    assert store.get_acceptance_results("op1", task.task_uid) == []


def test_mapping_execution_gap_freezes_identities_across_auth_narrowing(fake_memory_client):
    _client, store = fake_memory_client
    artifact = _write_inventory_manifest()
    task = mod.Task(
        task_uid="mapping-gap-frozen", title="Map assigned request", objective="Map",
        acceptance=mod.AcceptanceContract(
            mode="coverage",
            basis=mod.AcceptanceBasis(kind="snapshot", description="frozen", source_refs=["target:target-1"], item_ids=["item"]),
            criteria=[mod.AcceptanceCriterion(
                id="criterion", description="Map",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)], execution_requirements=[mod.ExecutionRequirement(
                    id="execute", description="Execute", subject_ref="target:target-1", item_ids=["item"],
                )],
            )],
        ), phase=3, status="active", auth_context={"credential_ids": ["user"]},
        recovery_context={"phase_task_contract": {"task_role": "mapping"}},
    )
    store.store_task("op1", task)
    tool = mod.build_record_task_acceptance_tool(task.task_uid)
    gap = dict(requirement_id="execute", item_id="item", identity="user", reason="identity_unavailable",
               explanation="Cannot bound execution", evidence_ref=f"artifact:{artifact}")
    arguments = dict(status="inaccessible", disposition="observation", summary="Withheld",
                     evidence_refs=[f"artifact:{artifact}"], execution_gaps=[gap])
    assert json.loads(tool(**arguments))["status"] == "partial_failure"
    current = next(item for item in store.get_tasks("op1") if item.task_uid == task.task_uid)
    assert current.recovery_context["frozen_execution_gap_identities"] == ["user"]
    # Assignment narrows before a second submission under the new credential.
    store.store_task("op1", replace(current, auth_context={"credential_ids": ["other"]}))
    with pytest.raises(ValueError, match="identity is not assigned"):
        tool(**{**arguments, "execution_gaps": [{**gap, "identity": "user"}]})
    second = {**gap, "identity": "other", "explanation": "Second credential also unavailable"}
    result = json.loads(tool(**{**arguments, "execution_gaps": [second]}))
    assert result["status"] == "partial_failure"
    current = next(item for item in store.get_tasks("op1") if item.task_uid == task.task_uid)
    assert {stored["identity"] for stored in current.recovery_context["execution_gaps"]} == {"other", "user"}
    assert current.recovery_context["frozen_execution_gap_identities"] == ["other", "user"]


def test_mapping_execution_gap_legacy_without_frozen_snapshot_rejects_stale_gap_on_resubmission(fake_memory_client):
    _client, store = fake_memory_client
    artifact = _write_inventory_manifest()
    gap = dict(requirement_id="execute", item_id="item", identity="user", reason="identity_unavailable",
               explanation="Cannot bound execution", evidence_ref=f"artifact:{artifact}")
    task = mod.Task(
        task_uid="mapping-gap-legacy", title="Map assigned request", objective="Map",
        acceptance=mod.AcceptanceContract(
            mode="coverage",
            basis=mod.AcceptanceBasis(kind="snapshot", description="frozen", source_refs=["target:target-1"], item_ids=["item"]),
            criteria=[mod.AcceptanceCriterion(
                id="criterion", description="Map",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)], execution_requirements=[mod.ExecutionRequirement(
                    id="execute", description="Execute", subject_ref="target:target-1", item_ids=["item"],
                )],
            )],
        ), phase=3, status="active", auth_context={"credential_ids": ["user"]},
        recovery_context={"phase_task_contract": {"task_role": "mapping"}, "execution_gaps": [gap]},
    )
    store.store_task("op1", task)
    # Legacy persisted gap: recorded before freezing, so no snapshot is stored.
    assert "frozen_execution_gap_identities" not in store.get_tasks("op1")[0].recovery_context
    # Assignment narrows before a second submission under the new credential.
    store.store_task("op1", replace(store.get_tasks("op1")[0], auth_context={"credential_ids": ["other"]}))
    tool = mod.build_record_task_acceptance_tool(task.task_uid)
    second = {**gap, "identity": "other", "explanation": "Second credential also unavailable"}
    arguments = dict(status="inaccessible", disposition="observation", summary="Withheld",
                     evidence_refs=[f"artifact:{artifact}"], execution_gaps=[second])
    # Without a frozen snapshot, previous gaps fall back to the current
    # assignment, so the stale "user" gap is rejected on resubmission.
    with pytest.raises(ValueError, match="identity is not assigned"):
        tool(**arguments)
    current = next(item for item in store.get_tasks("op1") if item.task_uid == task.task_uid)
    assert current.recovery_context["execution_gaps"] == [gap]
    assert "frozen_execution_gap_identities" not in current.recovery_context


def test_mapping_execution_gap_schema_enforces_reason_enum_and_required_fields(fake_memory_client):
    _client, store = fake_memory_client
    artifact = _write_inventory_manifest()
    task = mod.Task(
        task_uid="mapping-gap-schema", title="Map", objective="Map",
        acceptance=mod.AcceptanceContract(
            mode="coverage",
            basis=mod.AcceptanceBasis(kind="snapshot", description="frozen", source_refs=["target:target-1"], item_ids=["item"]),
            criteria=[mod.AcceptanceCriterion(
                id="criterion", description="Map",
                evidence_requirements=[mod.EvidenceRequirement(kind="artifact", min_count=1)], execution_requirements=[mod.ExecutionRequirement(
                    id="execute", description="Execute", subject_ref="target:target-1", item_ids=["item"],
                )],
            )],
        ), phase=3, status="active",
        recovery_context={"phase_task_contract": {"task_role": "mapping"}},
    )
    store.store_task("op1", task)
    tool = mod.build_record_task_acceptance_tool(task.task_uid)
    schema = get_tool_spec(tool)["inputSchema"]["json"]["properties"]["execution_gaps"]
    assert schema["items"]["required"] == ["requirement_id", "item_id", "identity", "reason", "explanation", "evidence_ref"]
    assert schema["items"]["additionalProperties"] is False
    assert schema["items"]["properties"]["reason"]["enum"] == [
        "unsafe_to_execute", "identity_unavailable", "limit_exhausted"]
    gap = dict(requirement_id="execute", item_id="item", identity="anonymous", reason="unsafe_to_execute",
               explanation="Cannot bound execution", evidence_ref=f"artifact:{artifact}")
    arguments = dict(status="inaccessible", disposition="observation", summary="Withheld",
                     evidence_refs=[f"artifact:{artifact}"], execution_gaps=[gap])
    assert tool._metadata.validate_input(arguments)["execution_gaps"] == [gap]
    # Nested gap shape is enforced by validate_execution_gaps at the tool
    # boundary, not by the Strands metadata validator.
    with pytest.raises(ValueError, match="Unknown execution gap reason"):
        tool(**{**arguments, "execution_gaps": [{**gap, "reason": "other"}]})
    with pytest.raises(ValueError, match="missing: item_id"):
        tool(**{**arguments, "execution_gaps": [
            {key: value for key, value in gap.items() if key != "item_id"}]})
    with pytest.raises(ValueError, match="frozen requirement and item"):
        tool(**{**arguments, "execution_gaps": [{**gap, "item_id": "invented"}]})


@pytest.mark.parametrize("target", ["https://target.test", "tcp://target.test:9000", "/workspace/source"])
def test_inventory_role_declarations_preserve_evidence_without_credentials(fake_memory_client, target):
    _client, store = fake_memory_client
    store.plan = mod.OperationPlan(
        objective="Map roles", current_phase=1, total_phases=1,
        phases=[mod.PlanPhase(id=1, title="Mapping", status="active")],
        targets=[mod.OperationTarget("target-1", target, "filesystem" if target.startswith("/") else "network")],
    )
    manifest = _write_inventory_manifest()
    evidence = manifest.parent / "role-contract.txt"
    evidence.write_text("Application contract declares a reviewer role")
    payload = json.loads(manifest.read_text())
    payload["items"] = [{"id": "service", "target_id": "target-1", "kind": "service", "value": target,
                         "attributes": {"role_declarations": [
                             {"role": " reviewer ", "evidence_refs": [f"artifact:{evidence}"]},
                             {"role": "reviewer", "evidence_refs": [f"artifact:{evidence}"]},
                         ]}}]
    manifest.write_text(json.dumps(payload))
    before = manifest.read_bytes()
    loaded, _digest = mod._load_inventory_manifest(f"artifact:{manifest}")
    assert loaded["items"][0]["attributes"]["role_declarations"] == [
        {"role": "reviewer", "evidence_refs": ["artifact:role-contract.txt"]},
    ]
    assert manifest.read_bytes() == before


@pytest.mark.parametrize("declarations", [None, {}, [{"role": "admin", "evidence_refs": []}],
                                          [{"role": "admin", "evidence_refs": ["artifact:missing.json"]}],
                                          [{"role": "admin", "evidence_refs": ["artifact:../foreign.json"]}]])
def test_inventory_role_declarations_reject_invalid_provenance(fake_memory_client, declarations):
    manifest = _write_inventory_manifest()
    payload = json.loads(manifest.read_text())
    payload["items"][0]["attributes"]["role_declarations"] = declarations
    manifest.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="attributes.role_declarations"):
        mod._load_inventory_manifest(f"artifact:{manifest}")


@pytest.mark.parametrize("module", ["web", "web_recon"])
@pytest.mark.parametrize("proof", [False, True])
@pytest.mark.parametrize("publication", [False, True, "missing", "invalid"])
def test_authenticated_discovery_producer_acceptance_contract(fake_memory_client, module, proof, publication):
    from dataclasses import replace
    from types import SimpleNamespace

    from modules.operation_plugins.web.authenticated_inventory import supplemental_mapping_tasks

    _client, store = fake_memory_client
    task = supplemental_mapping_tasks(
        SimpleNamespace(phase=3, target_ids=["target-1"], recovery_context={}),
        ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], module,
        targets=(SimpleNamespace(target_id="target-1", value="https://target.test"),),
    )[0]
    task = replace(task, status="active")
    store.store_task("op1", task)
    loaded = next(t for t in store.get_tasks("op1") if t.task_uid == task.task_uid)
    manifest = _write_inventory_manifest()
    if publication == "missing":
        manifest.unlink()
    elif publication == "invalid":
        manifest.write_text("{}")
    tool = mod.build_record_task_acceptance_tool(
        loaded.task_uid, loaded,
        execution_evidence_resolver=lambda *_: (
            {"authenticated-crawl-execution": [f"artifact:{manifest}"]} if proof else {}
        ),
    )
    arguments = dict(status="satisfied", disposition="observation", summary="Mapped role surface",
                     evidence_refs=[f"artifact:{manifest}"] if publication else [])
    if proof and publication is True:
        assert json.loads(tool(**arguments))["complete"] is True
    else:
        with pytest.raises(ValueError):
            tool(**arguments)


def test_reset_interrupted_tasks_is_operation_scoped_and_preserves_context(tmp_path):
    store = mod.SQLiteApplicationStore(str(tmp_path / "state.db"), "target")
    for operation in ("resume", "other"):
        for uid, status in (("crawl", "active"), ("hypothesis", "active"), ("done", "done")):
            store.store_task(operation, mod.Task(
                task_uid=uid, title=uid, objective=uid, acceptance=make_acceptance(uid),
                phase=1 if uid == "crawl" else 2, status=status, evidence=["artifact:evidence"],
                recovery_context={"attempt": 2},
            ))
    before = {task.task_uid: task for task in store.get_tasks("resume")}
    reset = store.reset_interrupted_tasks("resume")
    assert {item["task_uid"] for item in reset} == {"crawl", "hypothesis"}
    for task in store.get_tasks("resume"):
        assert task.status == ("done" if task.task_uid == "done" else "pending")
        assert task.evidence == before[task.task_uid].evidence
        assert task.acceptance == before[task.task_uid].acceptance
        assert task.recovery_context == before[task.task_uid].recovery_context
    assert sum(task.status == "active" for task in store.get_tasks("other")) == 2
    assert store.reset_interrupted_tasks("resume") == []


def test_reset_interrupted_tasks_rejects_unwritable_operation(tmp_path, monkeypatch):
    store = mod.SQLiteApplicationStore(str(tmp_path / "state.db"), "target")
    store.store_task("resume", mod.Task(
        task_uid="crawl", title="crawl", objective="crawl", acceptance=make_acceptance("crawl"),
        phase=1, status="active",
    ))
    def reject(_operation):
        raise ValueError("read only")
    monkeypatch.setattr(store, "_require_operation_writable", reject)
    with pytest.raises(ValueError, match="read only"):
        store.reset_interrupted_tasks("resume")
    assert store.get_tasks("resume")[0].status == "active"


@pytest.mark.parametrize("ceiling,valid", [(1, False), (2, True), (10, True)])
def test_discovery_procedure_elapsed_ceiling_must_cover_base(ceiling, valid):
    from modules.tools.memory import DiscoveryProcedure

    values = dict(
        methods=("browser",), limits={"max_duration_minutes": 2, "max_elapsed_duration_minutes": ceiling},
        stop_condition="first_limit_reached", gap_policy="record_unassessed", output_kind="inventory_manifest",
    )
    if valid:
        assert DiscoveryProcedure(**values).limits["max_elapsed_duration_minutes"] == ceiling
    else:
        with pytest.raises(ValueError, match="at least the base"):
            DiscoveryProcedure(**values)


def test_rebind_objective_verification_task_requires_unresolved_expected_owner(tmp_path):
    store = mod.SQLiteApplicationStore(str(tmp_path / "objective-rebind.db"), "target")
    store.store_objective_candidate("OP", "objective-1", "objective-1", {}, "owner-1")
    assert store.rebind_objective_verification_task("OP", "objective-1", "owner-1", "replacement-1")
    assert store.get_objective_candidate("OP", "objective-1")["verification_task_uid"] == "replacement-1"
    # Stale expected owner cannot steal ownership back.
    assert not store.rebind_objective_verification_task("OP", "objective-1", "owner-1", "other-1")
    store.store_objective_validation("OP", "objective-1", {"outcome": "confirmed"})
    assert not store.rebind_objective_verification_task("OP", "objective-1", "replacement-1", "other-1")
    store.resolve_objective_candidate("OP", "objective-1", "objective_verified")
    assert not store.rebind_objective_verification_task("OP", "objective-1", "replacement-1", "other-1")

#!/usr/bin/env python3
"""
Tests for report_builder operation_id filtering logic.
- Current implementation FILTERS by operation_id for per-operation reports
- Memories with matching operation_id are included
- Memories with different operation_id are EXCLUDED
- Memories WITHOUT operation_id (untagged) are included for backward compatibility
"""
import hashlib
import os
import re
import sqlite3
from unittest.mock import patch
from uuid import uuid4

import pytest

from modules.handlers.report_generator import build_report_sections
from modules.tools.memory import (
    AcceptanceResult,
    OperationPlan,
    PlanPhase,
    Task,
    clear_memory_client,
)
from tests.helpers.acceptance import make_acceptance


@pytest.fixture(autouse=True)
def memory_client_clear():
    clear_memory_client()


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_builder_full_range_of_evidence(mock_client_cls, tmp_path, monkeypatch):
    op_id = "OP_ALLOFIT"

    output_dir = tmp_path / "outputs"
    os.environ["CYBER_AGENT_OUTPUT_DIR"] = str(output_dir)
    try:
        operation_dir = output_dir / "example.com" / op_id
        operation_dir.mkdir(parents=True, exist_ok=True)

        plan = OperationPlan(
            objective="Perform recon on http://localhost:80",
            total_phases=4,
            phases=[
                PlanPhase(id=1, title="Initial Service Discovery", terminal_status="done", criteria="Identify running services and technologies"),
                PlanPhase(id=2, title="Endpoint Mapping", terminal_status="done", criteria="Map all accessible endpoints and parameters"),
                PlanPhase(id=3, title="Authentication Analysis", terminal_status="done", criteria="Analyze auth mechanisms and session handling"),
                PlanPhase(id=4, title="Vulnerability Identification", terminal_status="done", criteria="Identify potential vulnerabilities without exploitation"),
            ]
        )

        tasks = [
            Task(task_uid=uuid4().hex, title="Task 1", phase=1, objective="Perform Task 1", acceptance=make_acceptance("t1"), status="done"),
            Task(task_uid=uuid4().hex, title="Task 2", phase=2, objective="Perform Task 2", acceptance=make_acceptance("t2"), status="done"),
            Task(task_uid=uuid4().hex, title="Task 3", phase=3, objective="Perform Task 3", acceptance=make_acceptance("t3"), status="done"),
            Task(task_uid=uuid4().hex, title="Task 4", phase=4, objective="Perform Task 4", acceptance=make_acceptance("t4"), status="blocked"),
        ]

        # Mock list_memories to return both tagged and untagged
        mock_client = mock_client_cls.return_value
        mock_client.get_active_plan.return_value = plan
        mock_client.list_tasks.return_value = tasks
        mock_client.list_memories.return_value = [
            {
                "id": "100",
                "memory": "[VULNERABILITY] A [WHERE] /a [IMPACT] /a/impact [EVIDENCE] /a/evidence [STEPS] /a/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "CRITICAL", "confidence": "90",
                             "validation_status": "verified", "negative_control_artifacts": ["/a/control"]},
            },
            {
                "id": "200",
                "memory": "[VULNERABILITY] B [WHERE] /b [IMPACT] /b/impact [EVIDENCE] /b/evidence [STEPS] /b/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "HIGH", "confidence": "40",
                             "validation_status": "hypothesis"},
            },
            {
                "id": "201",
                "memory": "[VULNERABILITY] C [WHERE] /c [IMPACT] /c/impact [EVIDENCE] /c/evidence [STEPS] /c/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "HIGH", "confidence": "90",
                             "validation_status": "verified", "negative_control_artifacts": ["/c/control"]},
            },
            {
                "id": "300",
                "memory": "[VULNERABILITY] D [WHERE] /d [IMPACT] /d/impact [EVIDENCE] /d/evidence [STEPS] /d/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "MEDIUM", "confidence": "90",
                             "validation_status": "verified", "negative_control_artifacts": ["/d/control"]},
            },
            {
                "id": "301",
                "memory": "[VULNERABILITY] E [WHERE] /e [IMPACT] /e/impact [EVIDENCE] /e/evidence [STEPS] /e/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "MEDIUM", "confidence": "80",
                             "validation_status": "verified", "negative_control_artifacts": ["/e/control"]},
            },
            {
                "id": "302",
                "memory": "[VULNERABILITY] F [WHERE] /f [IMPACT] /f/impact [EVIDENCE] /f/evidence [STEPS] /f/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "MEDIUM", "confidence": "30",
                             "validation_status": "hypothesis"},
            },
            {
                "id": "400",
                "memory": "[VULNERABILITY] G [WHERE] /g [IMPACT] /g/impact [EVIDENCE] /g/evidence [STEPS] /g/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "LOW", "confidence": "90",
                             "validation_status": "verified", "negative_control_artifacts": ["/g/control"]},
            },
            {
                "id": "401",
                "memory": "[VULNERABILITY] H [WHERE] /h [IMPACT] /h/impact [EVIDENCE] /h/evidence [STEPS] /h/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "LOW", "confidence": "70",
                             "validation_status": "verified", "negative_control_artifacts": ["/h/control"]},
            },
            {
                "id": "402",
                "memory": "[VULNERABILITY] I [WHERE] /i [IMPACT] /i/impact [EVIDENCE] /i/evidence [STEPS] /i/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "LOW", "confidence": "50",
                             "validation_status": "hypothesis"},
            },
            {
                "id": "403",
                "memory": "[VULNERABILITY] J [WHERE] /j [IMPACT] /j/impact [EVIDENCE] /j/evidence [STEPS] /j/steps",
                "metadata": {"category": "finding", "operation_id": op_id, "severity": "LOW", "confidence": "20",
                             "validation_status": "hypothesis"},
            },
            {
                "id": "500",
                "memory": "[OBSERVATION] K /k",
                "metadata": {"category": "observation", "operation_id": op_id},
            },
            {
                "id": "501",
                "memory": "[OBSERVATION] L /l",
                "metadata": {"category": "observation", "operation_id": op_id},
            },
            {
                "id": "502",
                "memory": "[OBSERVATION] M /m",
                "metadata": {"category": "observation"},
            },
            {
                "id": "503",
                "memory": "[OBSERVATION] N /n",
                "metadata": {"category": "observation"},
            },
            {
                "id": "504",
                "memory": "[OBSERVATION] O /o",
                "metadata": {"category": "observation"},
            },
        ]
        for item in mock_client.list_memories.return_value:
            metadata = item["metadata"]
            if metadata.get("validation_status") != "verified":
                continue
            marker = f"positive-evidence-{item['id']}"
            artifact = operation_dir / f"proof-{item['id']}.txt"
            artifact.write_text(marker, encoding="utf-8")
            reference = f"artifact:proof-{item['id']}.txt"
            assertion = {"artifact": reference, "marker": marker}
            metadata.update(
                {
                    "artifacts": [reference],
                    "candidate_evidence_assertions": [assertion],
                    "evidence_assertions": [assertion],
                    "evidence_artifact_fingerprints": {
                        reference: hashlib.sha256(artifact.read_bytes()).hexdigest()
                    },
                }
            )
        monkeypatch.setattr(
            "modules.handlers.report_generator._artifact_path_from_ref",
            lambda reference: str(operation_dir / str(reference).removeprefix("artifact:")),
        )

        with open(operation_dir / "cyber_operations.log", "w", encoding="utf-8") as f:
            f.write(f'__CYBER_EVENT__{{"type": "metrics_update", "metrics": {{"tokens": 209251, "inputTokens": 208136, "outputTokens": 1115, "totalTokens": 209251, "cacheReadTokens": 0, "cacheWriteTokens": 0, "cost": 0.75, "duration": "20m 0s", "budget": {{ "maxDurationMinutes": 60, "maxTokens": null, "maxCost": null }}, "progress": 0.1, "progressPercent": 10, "memoryOps": 2, "evidence": 1}}, "id": "{op_id}_171", "timestamp": "2026-01-26T21:29:49.060488"}}__CYBER_EVENT_END__\n')
            f.write(f'__CYBER_EVENT__{{"type": "metrics_update", "metrics": {{"tokens": 235860, "inputTokens": 234695, "outputTokens": 1165, "totalTokens": 235860, "cacheReadTokens": 0, "cacheWriteTokens": 0, "cost": 2.10, "duration": "21m 0s", "budget": {{ "maxDurationMinutes": 60, "maxTokens": null, "maxCost": null }}, "progress": 0.15, "progressPercent": 15, "memoryOps": 2, "evidence": 1}}, "id": "{op_id}_185", "timestamp": "2026-01-26T21:30:49.111082"}}__CYBER_EVENT_END__\n')

        with patch("modules.handlers.report_generator.logger.info") as logger_info:
            out = build_report_sections(
                operation_id=op_id,
                target="example.com",
                objective="test",
                module="web",
                tools_used=["shell", "shell", "python_repl", "shell", "python_repl"],
            )

        assert out.get("operation_id") == op_id
        assert out.get("target") == "example.com"
        assert out.get("objective") == "test"
        assert out.get("date")
        assert "steps_executed" not in out
        assert out.get("severity_counts", {}) == {"critical": 1, "high": 1, "medium": 2, "low": 2, "info": 0}
        assert out["finding_count"] == 6
        assert out["observation_count"] == 5
        assert out["validation_failure_count"] == 4
        logger_info.assert_any_call(
            "Report sections built: %d findings, %d observations, %d validation failures "
            "(%d evidence items total; %d critical, %d high)",
            6,
            5,
            4,
            15,
            1,
            1,
        )
        assert out.get("critical_count") == 1
        assert out.get("high_count") == 1
        assert out.get("medium_count") == 2
        assert out.get("low_count") == 2
        assert out.get("info_count") == 0
        assert "Comprehensive web application security assessment" in out.get("overview")
        assert out.get("operation_plan", "{}") == plan.to_dict()

        operation_tasks = out.get("operation_tasks", {})
        assert operation_tasks.get("columns") == (
            "title,objective,acceptance_mode,phase,status,status_reason,kind,reference_id,"
            "replacement_of,target_scope,target_values,acceptance"
        )
        assert len(operation_tasks.get("items", [])) == len(tasks)
        assert all("manifest" not in item for item in operation_tasks["items"])
        assert all("criterion" not in item.lower() for item in operation_tasks["items"])

        evidence_text = out.get("evidence_text")
        assert all(f" /{chr(c)}\n" in evidence_text for c in range(ord('a'), ord('p')))
        assert "#### 11. INFO Observation"

        findings_table = out.get("findings_table")
        assert "CRITICAL | 1 |" in findings_table
        assert "HIGH | 1 |" in findings_table
        assert "MEDIUM | 2 |" in findings_table
        assert "LOW | 2 |" in findings_table
        assert "INFO |" not in findings_table

        summary_table = out.get("summary_table")
        assert summary_table.count("| MEDIUM |") == 2
        assert summary_table.count("| LOW |") == 2
        assert summary_table.count("| INFO |") == 0
        assert "|  |  |  |" not in summary_table

        assert "OWASP Top 10 vulnerabilities" in out.get("analysis")
        assert "Address critical authentication bypasses" in out.get("immediate_recommendations")
        assert "Deploy comprehensive security headers" in out.get("short_term_recommendations")
        assert "Adopt secure Software Development Life Cycle" in out.get("long_term_recommendations")

        raw_evidence = out.get("raw_evidence", [])
        assert len(raw_evidence) == 15
        assert all("id" in e for e in raw_evidence)
        assert all("severity" in e for e in raw_evidence)
        assert len(list(filter(lambda e: e["severity"] == "CRITICAL", raw_evidence))) == 1
        verified = [item for item in raw_evidence if item["category"] == "finding"]
        assert len(list(filter(lambda e: e["severity"] == "HIGH", verified))) == 1
        assert len(list(filter(lambda e: e["severity"] == "MEDIUM", verified))) == 2
        assert len(list(filter(lambda e: e["severity"] == "LOW", verified))) == 2
        assert len(list(filter(lambda e: e["severity"] == "INFO", verified))) == 0

        assert out.get("tools_summary") == "- shell\n- python_repl"
        assert "OWASP Top 10 2021" in out.get("analysis_framework")
        assert out.get("module") == "web"
        assert out.get("evidence_count") == 15
        assert out.get("canonical_findings", {}).keys() == {'CRITICAL', 'HIGH', 'MEDIUM', 'LOW'}

        assert re.search(r".+/.+", out.get("main_model"))
        assert out.get("input_tokens") == 234695
        assert out.get("output_tokens") == 1165
        assert out.get("total_tokens") == 235860
        assert out.get("estimated_cost") == '2.1000'
        assert out.get("total_duration") == "21m 0s"

    finally:
        os.environ.pop("CYBER_AGENT_OUTPUT_DIR")

@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_builder_filters_by_operation_id(mock_client_cls):
    """Report builder should filter evidence by operation_id for per-operation reports."""
    op_id = "OP_123"
    # Mock list_memories to return both tagged and untagged
    mock_client = mock_client_cls.return_value
    mock_client.list_memories.return_value = [
        {
            "id": "1",
            "memory": "[VULNERABILITY] A [WHERE] /a",
            "metadata": {"category": "finding", "operation_id": op_id},
        },
        {
            "id": "2",
            "memory": "[VULNERABILITY] B [WHERE] /b",
            "metadata": {"category": "finding", "operation_id": "OP_OTHER"},
        },
        {
            "id": "3",
            "memory": "[VULNERABILITY] C [WHERE] /c",
            "metadata": {"category": "finding"},
        },
    ]

    out = build_report_sections(
        operation_id=op_id, target="example.com", objective="test", module="custom_module"
    )
    # Evidence from current operation should be included
    assert any(
        "/a" in e.get("content", "") for e in out.get("raw_evidence", []) or []
    ), "Expected matching evidence from current operation"
    # Evidence from OTHER operations should be EXCLUDED (filtered out)
    assert not any(
        "/b" in e.get("content", "") for e in out.get("raw_evidence", []) or []
    ), "Should EXCLUDE evidence from other operations"
    # Untagged evidence (no operation_id) should be included for backward compatibility
    assert any(
        "/c" in e.get("content", "") for e in out.get("raw_evidence", []) or []
    ), "Should include untagged evidence for backward compatibility"

    assert out.get("severity_counts", {}) == {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    assert out["validation_failure_count"] == 2
    assert out.get("module") == "custom_module"


@patch("modules.tools.memory.QdrantMemoryClient")
@patch.dict(os.environ, {"CYBER_MEMORY_MODE": "shared"})
def test_report_builder_cross_operation(mock_client_cls):
    """Shared-mode reports should keep prior and unattributed memories advisory."""
    op_id = "OP_123"
    # Mock list_memories to return both tagged and untagged
    mock_client = mock_client_cls.return_value
    mock_client.list_memories.return_value = [
        {
            "id": "1",
            "memory": "[VULNERABILITY] A [WHERE] /a",
            "metadata": {"category": "finding", "operation_id": op_id},
        },
        {
            "id": "2",
            "memory": "[VULNERABILITY] B [WHERE] /b",
            "metadata": {"category": "finding", "operation_id": "OP_OTHER"},
        },
        {
            "id": "3",
            "memory": "[VULNERABILITY] C [WHERE] /c",
            "metadata": {"category": "finding"},
        },
    ]

    out = build_report_sections(
        operation_id=op_id, target="example.com", objective="test", module="custom_module"
    )
    # Evidence from current operation should be included
    assert any(
        "/a" in e.get("content", "") for e in out.get("raw_evidence", []) or []
    ), "Expected matching evidence from current operation"
    # Evidence from OTHER operations remains retrieval context but is not report evidence.
    assert not any(
        "/b" in e.get("content", "") for e in out.get("raw_evidence", []) or []
    ), "Should exclude advisory evidence from other operations"
    # Untagged evidence cannot be attributed to this operation and is also advisory.
    assert not any(
        "/c" in e.get("content", "") for e in out.get("raw_evidence", []) or []
    ), "Should exclude unattributed advisory evidence"

    assert out.get("severity_counts", {}) == {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    assert out["validation_failure_count"] == 1
    assert out["evidence_integrity_errors"] == [{
        "kind": "cross_operation_advisory_memories_excluded",
        "count": 2,
        "source_operations": ["OP_OTHER", "unknown prior operation"],
    }]


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_builder_includes_untagged_evidence(mock_client_cls):
    op_id = "OP_456"
    mock_client = mock_client_cls.return_value
    mock_client.list_memories.return_value = [
        {
            "id": "10",
            "memory": "[VULNERABILITY] Legacy [WHERE] /legacy",
            "metadata": {"category": "finding"},
        },
    ]

    out = build_report_sections(
        operation_id=op_id, target="example.com", objective="test"
    )
    # Current implementation includes all evidence (no filtering by operation_id)
    assert out.get("raw_evidence"), "Untagged evidence should be included in the report"
    assert any(
        "/legacy" in e.get("content", "") for e in out.get("raw_evidence", []) or []
    ), "Should include untagged evidence"

    assert out.get("severity_counts", {}) == {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    assert out["finding_count"] == 0
    assert out["observation_count"] == 0
    assert out["validation_failure_count"] == 1


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_builder_only_has_info_evidence(mock_client_cls):
    """Report builder should include info evidence."""
    op_id = "OP_789"
    mock_client = mock_client_cls.return_value
    mock_client.list_memories.return_value = [
        {
            "id": "1",
            "memory": "[OBSERVATION] A [WHERE] /a",
            "metadata": {"category": "observation", "operation_id": op_id},
        },
        {
            "id": "2",
            "memory": "[OBSERVATION] B [WHERE] /b",
            "metadata": {"category": "discovery", "operation_id": op_id},
        },
        {
            "id": "3",
            "memory": "[OBSERVATION] C [WHERE] /c",
            "metadata": {"category": "signal", "operation_id": op_id},
        },
    ]

    with patch("modules.handlers.report_generator.logger.info") as logger_info:
        out = build_report_sections(
            operation_id=op_id, target="example.com", objective="test"
        )
    assert len(out.get("raw_evidence")) == 3
    evidence_text = out.get("evidence_text", "")
    assert "/a" in evidence_text, "Expected matching observation from current operation"
    assert "/b" in evidence_text, "Expected matching discovery from current operation"
    assert "/c" in evidence_text, "Expected matching signal from current operation"

    assert out.get("severity_counts", {}) == {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    assert out["finding_count"] == 0
    assert out["observation_count"] == 3
    assert out["validation_failure_count"] == 0
    logger_info.assert_any_call(
        "Report sections built: %d findings, %d observations, %d validation failures "
        "(%d evidence items total; %d critical, %d high)",
        0,
        3,
        0,
        3,
        0,
        0,
    )


@pytest.mark.parametrize("damaged_component", ["plan", "tasks", "both"])
@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_preserves_observations_when_workflow_records_are_damaged(mock_client_cls, damaged_component):
    from modules.handlers.report_generator import _validate_report_consistency
    from modules.storage.workflow_json import StoredWorkflowDataError

    client = mock_client_cls.return_value
    client.list_memories.return_value = [{
        "id": "observation", "memory": "[OBSERVATION] The service responds to HTTP",
        "metadata": {"category": "observation", "operation_id": "OP_STORAGE"},
    }]
    client.get_active_plan.return_value = None
    client.list_tasks.return_value = []
    if damaged_component in {"plan", "both"}:
        client.get_active_plan.side_effect = StoredWorkflowDataError("plans", "OP_STORAGE", "OP_STORAGE", "plan_data")
    if damaged_component in {"tasks", "both"}:
        client.list_tasks.side_effect = StoredWorkflowDataError("tasks", "OP_STORAGE", "task", "evidence")
    sections = build_report_sections("OP_STORAGE", "example.com", "Check scope")
    assert "error" not in sections
    assert sections["observation_count"] == 1
    assert sections["raw_evidence"][0]["id"] == "observation"
    assert len(sections["workflow_storage_errors"]) == (2 if damaged_component == "both" else 1)
    assert "coverage is unavailable or partial" in sections["execution_history"]
    completion = {"assessment_complete": True, "workflow_complete": True}
    errors = _validate_report_consistency(sections, completion)
    assert completion["assessment_complete"] is False
    assert completion["workflow_complete"] is False
    assert "damaged stored records" in completion["incomplete_reason"]
    assert any("Invalid stored workflow data" in error for error in errors)


def test_report_reference_matching_and_omission_share_spaced_parser():
    from modules.handlers.report_generator import (
        _artifact_reference_matches,
        _artifact_references,
        _omit_cross_operation_artifact_references,
    )

    text = 'Proof artifact: /tmp/response.txt, screenshot `artifact: "artifacts/page one.png"`.'
    assert _artifact_references(text) == {"artifact:/tmp/response.txt", "artifact:artifacts/page one.png"}
    matches = _artifact_reference_matches(text)
    assert matches[0] == ("artifact: /tmp/response.txt", "artifact:/tmp/response.txt")
    omitted, count = _omit_cross_operation_artifact_references(text)
    assert count == 2
    assert omitted == "Proof [prior-operation artifact omitted], screenshot [prior-operation artifact omitted]."


def _degraded_report_client(mock_client_cls, tasks):
    client = mock_client_cls.return_value
    client.list_memories.return_value = [{
        "id": "observation", "memory": "[OBSERVATION] The service responds to HTTP",
        "metadata": {"category": "observation", "operation_id": "OP_DEGRADED"},
    }]
    client.get_active_plan.return_value = None
    client.list_tasks.return_value = tasks if isinstance(tasks, list) else [tasks]
    return client


@pytest.mark.parametrize(
    "store_error",
    [sqlite3.OperationalError("unable to open database file"), OSError("acceptance store unavailable")],
)
@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_degrades_and_marks_acceptance_unavailable_when_store_fails(mock_client_cls, monkeypatch, store_error):
    from modules.handlers.report_generator import _validate_report_consistency

    tasks = [
        Task(
            task_uid="task-1", title="Recon", phase=1, objective="Map endpoints",
            acceptance=make_acceptance("t1"), status="done",
        ),
        Task(
            task_uid="task-2", title="Validate", phase=1, objective="Validate endpoints",
            acceptance=make_acceptance("t2"), status="done",
        ),
    ]
    client = _degraded_report_client(mock_client_cls, tasks)
    client.list_task_acceptance_results.side_effect = store_error
    fallback_calls = []

    def failing_fallback(operation_id, task_uid):
        fallback_calls.append((operation_id, task_uid))
        raise type(store_error)("unable to open database file")

    monkeypatch.setattr(
        "modules.handlers.report_generator.list_task_acceptance_results_read_only",
        failing_fallback,
    )

    sections = build_report_sections("OP_DEGRADED", "example.com", "Check scope")

    assert fallback_calls == [("OP_DEGRADED", "task-1"), ("OP_DEGRADED", "task-2")]
    assert len(sections["acceptance_storage_errors"]) == 1  # identical errors are deduplicated
    assert "error" not in sections
    assert sections["observation_count"] == 1
    assert sections["raw_evidence"][0]["id"] == "observation"
    assert sections["acceptance_unavailable"] is True
    assert sections["acceptance_enrichment"] == {
        "available": False,
        "source": "unavailable",
        "error": sections["acceptance_storage_errors"][0],
        "checkpointed_only": False,
    }
    assert type(store_error).__name__ in sections["acceptance_storage_errors"][0]
    assert "Acceptance enrichment unavailable" in sections["execution_history"]
    assert sections["execution_history_rows"]["tasks"][0]["acceptance"] == "unavailable"
    assert sections["execution_history_rows"]["acceptance"][0]["status"] == "unavailable"
    assert sections["operation_tasks"]["items"][0].rsplit(",", 1)[-1] == "unavailable"
    completion = {"assessment_complete": True, "workflow_complete": True}
    errors = _validate_report_consistency(sections, completion)
    assert completion["assessment_complete"] is False
    assert completion["workflow_complete"] is False
    assert any("Acceptance enrichment unavailable" in error for error in errors)


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_uses_read_only_acceptance_fallback(mock_client_cls, monkeypatch):
    task = Task(
        task_uid="task-1", title="Recon", phase=1, objective="Map endpoints",
        acceptance=make_acceptance("t1"), status="done",
    )
    client = _degraded_report_client(mock_client_cls, task)
    client.list_task_acceptance_results.side_effect = sqlite3.OperationalError("unable to open database file")
    fallback_calls = []

    def read_only_fallback(operation_id, task_uid):
        fallback_calls.append((operation_id, task_uid))
        return [AcceptanceResult(
            criterion_id="t1", status="satisfied", disposition="observation",
            summary="Endpoints mapped", evidence_refs=("artifact:proof.txt",),
        )], "read_only_fallback"

    monkeypatch.setattr(
        "modules.handlers.report_generator.list_task_acceptance_results_read_only",
        read_only_fallback,
    )

    sections = build_report_sections("OP_DEGRADED", "example.com", "Check scope")

    assert fallback_calls == [("OP_DEGRADED", "task-1")]
    assert sections["acceptance_unavailable"] is False
    assert sections["acceptance_enrichment"] == {
        "available": True, "source": "read_only_fallback", "error": None, "checkpointed_only": False,
    }
    assert "checkpointed-only" not in sections["execution_history"]
    assert sections["acceptance_storage_errors"] == []
    assert sections["execution_history_rows"]["tasks"][0]["acceptance"] == "1/1"
    assert sections["execution_history_rows"]["acceptance"][0]["status"] == "satisfied"
    assert sections["execution_history_rows"]["acceptance"][0]["summary"] == "Endpoints mapped"
    assert "Acceptance enrichment unavailable" not in sections["execution_history"]


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_non_store_acceptance_error_is_not_masked_as_unavailable(mock_client_cls, monkeypatch):
    task = Task(
        task_uid="task-1", title="Recon", phase=1, objective="Map endpoints",
        acceptance=make_acceptance("t1"), status="done",
    )
    client = _degraded_report_client(mock_client_cls, task)
    client.list_task_acceptance_results.side_effect = ValueError("bad task")
    fallback_calls = []

    monkeypatch.setattr(
        "modules.handlers.report_generator.list_task_acceptance_results_read_only",
        lambda *_args: fallback_calls.append(1) or (_ for _ in ()).throw(AssertionError("fallback called")),
    )

    sections = build_report_sections("OP_DEGRADED", "example.com", "Check scope")

    assert sections == {"error": "bad task", "operation_id": "OP_DEGRADED",
                        "target": "example.com", "objective": "Check scope"}
    assert fallback_calls == []


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_normal_acceptance_path_is_marked_available(mock_client_cls):
    task = Task(
        task_uid="task-1", title="Recon", phase=1, objective="Map endpoints",
        acceptance=make_acceptance("t1"), status="done",
    )
    client = _degraded_report_client(mock_client_cls, task)
    client.list_task_acceptance_results.return_value = []

    sections = build_report_sections("OP_DEGRADED", "example.com", "Check scope")

    assert sections["acceptance_unavailable"] is False
    assert sections["acceptance_enrichment"] == {
        "available": True, "source": "primary", "error": None, "checkpointed_only": False,
    }
    assert sections["acceptance_storage_errors"] == []
    assert sections["evidence_unavailable"] is False
    assert sections["storage_errors"] == []
    assert sections["execution_history_rows"]["tasks"][0]["acceptance"] == "0/1"
    assert sections["execution_history_rows"]["acceptance"][0]["status"] == "not_recorded"


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_marks_immutable_acceptance_fallback_as_checkpointed_only(mock_client_cls, monkeypatch):
    task = Task(
        task_uid="task-1", title="Recon", phase=1, objective="Map endpoints",
        acceptance=make_acceptance("t1"), status="done",
    )
    client = _degraded_report_client(mock_client_cls, task)
    client.list_task_acceptance_results.side_effect = sqlite3.OperationalError("unable to open database file")

    def immutable_fallback(operation_id, task_uid):
        return [AcceptanceResult(
            criterion_id="t1", status="satisfied", disposition="observation",
            summary="Endpoints mapped", evidence_refs=("artifact:proof.txt",),
        )], "immutable_fallback"

    monkeypatch.setattr(
        "modules.handlers.report_generator.list_task_acceptance_results_read_only",
        immutable_fallback,
    )

    sections = build_report_sections("OP_DEGRADED", "example.com", "Check scope")

    assert sections["acceptance_unavailable"] is False
    assert sections["acceptance_enrichment"] == {
        "available": True, "source": "immutable_fallback", "error": None, "checkpointed_only": True,
    }
    assert "checkpointed-only" in sections["execution_history"]
    assert "uncheckpointed WAL" in sections["execution_history"]
    assert sections["execution_history_rows"]["acceptance"][0]["status"] == "satisfied"
    from modules.handlers.report_generator import _validate_report_consistency

    completion = {"assessment_complete": True, "workflow_complete": True}
    errors = _validate_report_consistency(sections, completion)
    assert any("checkpointed-only" in error for error in errors)


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_degrades_non_acceptance_store_reads_without_error_envelope(mock_client_cls):
    client = mock_client_cls.return_value
    client.list_memories.return_value = [{
        "id": "observation", "memory": "[OBSERVATION] The service responds to HTTP",
        "metadata": {"category": "observation", "operation_id": "OP_DEGRADED"},
    }]
    client.list_finding_records.side_effect = sqlite3.OperationalError("finding records unavailable")
    client.get_active_plan.side_effect = sqlite3.OperationalError("plan unavailable")
    client.list_tasks.side_effect = OSError("task store unavailable")
    client.list_credential_usage.side_effect = sqlite3.DatabaseError("credential store unavailable")

    sections = build_report_sections("OP_DEGRADED", "example.com", "Check scope")

    assert "error" not in sections
    assert sections["observation_count"] == 1
    assert sections["workflow_storage_errors"] == ["plan unavailable", "task store unavailable"]
    assert len(sections["storage_errors"]) == 2
    assert any("finding records unavailable" in error for error in sections["storage_errors"])
    assert any("credential store unavailable" in error for error in sections["storage_errors"])
    assert sections["evidence_unavailable"] is False
    # No task records could be loaded, so acceptance status is unknown.
    assert sections["acceptance_unavailable"] is True
    assert sections["acceptance_enrichment"]["source"] == "unavailable"
    assert "Report storage degraded" in sections["execution_history"]


@patch("modules.tools.memory.QdrantMemoryClient")
def test_report_marks_evidence_unavailable_when_memory_read_fails(mock_client_cls):
    client = mock_client_cls.return_value
    client.list_memories.side_effect = OSError("memory unavailable")
    client.get_active_plan.return_value = None
    client.list_tasks.return_value = []
    client.list_finding_records.return_value = []
    client.list_credential_usage.return_value = []

    sections = build_report_sections("OP_DEGRADED", "example.com", "Check scope")

    assert "error" not in sections
    assert sections["evidence_unavailable"] is True
    assert sections["evidence_count"] == 0
    assert "Evidence unavailable" in sections["execution_history"]
    assert "does not mean no verified findings were recorded" in sections["summary_table"]
    from modules.handlers.report_generator import _validate_report_consistency

    completion = {"assessment_complete": True, "workflow_complete": True}
    errors = _validate_report_consistency(sections, completion)
    assert completion["assessment_complete"] is False
    assert any("Evidence unavailable" in error for error in errors)

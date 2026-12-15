"""Structured publication repair persistence, rejection and runtime contracts."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from modules.operation_plugins.web.publication_repair import PublicationRepair
from modules.operation_plugins.web.review_facts import validate_repair_publication
from modules.tools import memory
from tests.test_memory_services import fake_memory_client as fake_memory_client
from tests.test_publication_repair import publication_case as publication_case


def repair_service(publication_case, **kwargs):
    _controller, task, _store, _plan, manifest, _original = publication_case
    recorder = kwargs.pop("recorder", Mock(return_value='{"complete": true}'))
    service = PublicationRepair(task, recorder, memory._load_inventory_manifest, set())
    return service, deepcopy(manifest), recorder


@pytest.mark.parametrize("gap", [False, True])
def test_submission_preserves_candidate_and_records_observation(publication_case, gap):
    service, manifest, recorder = repair_service(publication_case)
    if gap:
        manifest["items"][0]["attributes"].pop("request_usage")
        manifest["unassessed_gaps"] = [{"item_id": "subject", "target_id": "target-1",
                                       "reason": "Retained source does not establish inputs"}]
    result = json.loads(service.build_tool()(**{key: manifest[key] for key in ("items", "unassessed_gaps")},
                                           summary="Source-backed resolution; authorization unassessed"))
    assert result["complete"] and result["semantic_review"] == "pending"
    assert service.schema_valid and service.coverage_valid and service.acceptance_recorded
    assert recorder.call_args.kwargs["disposition"] == "observation"
    assert service.validated_artifacts == {result["artifact_ref"]: result["sha256"]}
    loaded, _ = memory._load_inventory_manifest(result["artifact_ref"])
    assert loaded["items"] == manifest["items"]
    validate_repair_publication(service.task, [result["artifact_ref"]], [], set(), service.load_manifest,
                                validated_artifacts=service.validated_artifacts)


@pytest.mark.parametrize("defect,stage", [
    ("schema", "schema"), ("usage", "coverage"), ("evidence", "schema"),
    ("target", "schema"), ("subject", "coverage"), ("summary", "schema"),
])
def test_submission_diagnostics_and_corrected_retry(publication_case, defect, stage):
    service, manifest, recorder = repair_service(publication_case)
    broken = deepcopy(manifest)
    item = broken["items"][0]
    if defect == "schema":
        item["kind"] = "unknown-kind"
    elif defect == "usage":
        item["attributes"].pop("request_usage")
    elif defect == "evidence":
        item["attributes"]["input_binding_evidence"] = [{"artifact_ref": "artifact:contract.json"}]
        assignment = service.task.recovery_context["inventory_assignment"][0]
        assignment["resolution_purpose"] = "request_inputs"
        assignment["source_request_usage"] = manifest["items"][0]["attributes"]["request_usage"]
    elif defect == "target":
        item["target_id"] = "unassigned"
    elif defect == "subject":
        item["attributes"]["source_subject_ids"] = ["unassigned"]
    with pytest.raises(ValueError) as failure:
        service.submit(broken["items"], [], "" if defect == "summary" else "Retained evidence")
    diagnostic = json.loads(str(failure.value))
    assert diagnostic["stage"] == stage
    assert diagnostic["remaining_submissions"] == 1
    assert diagnostic["submitted_items"] == broken["items"]
    recorder.assert_not_called()
    assert not service.acceptance_recorded
    assert list(publication_case[-1].parent.glob("artifacts/publication_repair_*.json"))
    if defect == "evidence":
        manifest["items"][0]["attributes"]["input_binding_evidence"] = ["artifact:contract.json"]
    assert json.loads(service.submit(manifest["items"], [], "Corrected retained evidence"))["complete"]


def test_two_rejections_exhaust_submission_allowance(publication_case):
    service, manifest, recorder = repair_service(publication_case)
    for _ in range(2):
        with pytest.raises(ValueError):
            service.submit([], [], "Missing subjects")
    with pytest.raises(ValueError, match="submission limit"):
        service.submit(manifest["items"], [], "Too late")
    assert service.attempts == 2
    recorder.assert_not_called()


@pytest.mark.parametrize("response", ['{"complete": false}', "invalid-json"])
def test_acceptance_failure_is_not_completion(publication_case, response):
    service, manifest, _ = repair_service(publication_case, recorder=Mock(return_value=response))
    with pytest.raises(ValueError) as failure:
        service.submit(manifest["items"], [], "Retained evidence")
    assert json.loads(str(failure.value))["stage"] == "acceptance"
    assert not service.acceptance_recorded


def test_rejected_digest_and_mutation_cannot_complete(publication_case):
    service, manifest, recorder = repair_service(publication_case)
    result = json.loads(service.submit(manifest["items"], [], "Retained evidence"))
    service.rejected_digests.add(result["sha256"])
    with pytest.raises(ValueError, match="unchanged"):
        service.submit(manifest["items"], [], "Same bytes")
    recorder.assert_called_once()
    def validate():
        return validate_repair_publication(
            service.task, [result["artifact_ref"]], [], set(), service.load_manifest,
            validated_artifacts=service.validated_artifacts)

    source = publication_case[-1].parent / result["artifact_ref"].removeprefix("artifact:")
    changed = json.loads(source.read_text())
    changed["items"][0]["attributes"]["response_status"] = "different evidence"
    source.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="changed copy validated"):
        validate()
    source.unlink()
    with pytest.raises(ValueError, match="does not exist"):
        validate()


def test_template_is_scoped_and_missing_source_is_explicit(publication_case):
    service, _manifest, _ = repair_service(publication_case)
    assert "subject,target-1" in service.template()
    service.task.recovery_context["inventory_assignment_source"]["reference"] = "artifact:absent.json"
    assert "subject,target-1,[]" in service.template()


@pytest.mark.parametrize("extra", ["item", "gap", "missing_evidence"])
def test_unassigned_content_and_unavailable_evidence_are_rejected(publication_case, extra):
    service, manifest, recorder = repair_service(publication_case)
    if extra == "item":
        unrelated = deepcopy(manifest["items"][0])
        unrelated["id"] = "unrelated"
        unrelated["attributes"]["source_subject_ids"] = ["unrelated"]
        manifest["items"].append(unrelated)
    elif extra == "gap":
        manifest["unassessed_gaps"] = [{"item_id": "unrelated", "target_id": "target-1", "reason": "Unknown"}]
    else:
        manifest["items"][0]["attributes"]["usage_evidence"][0]["source_artifact"] = "artifact:missing.json"
    with pytest.raises(ValueError) as failure:
        service.submit(manifest["items"], manifest["unassessed_gaps"], "Retained declaration")
    payload = json.loads(str(failure.value))
    assert payload["stage"] == "coverage"
    assert payload["diagnostics"][0]["field"] in {"items", "unassessed_gaps", "attributes.evidence"}
    recorder.assert_not_called()


def test_controller_metadata_does_not_override_rejected_digest(publication_case):
    service, manifest, _recorder = repair_service(publication_case)
    result = json.loads(service.submit(manifest["items"], [], "Retained evidence"))
    with pytest.raises(ValueError, match="changed copy validated"):
        validate_repair_publication(service.task, [result["artifact_ref"]], [], {result["sha256"]},
                                    service.load_manifest, validated_artifacts=service.validated_artifacts)


def test_acceptance_publication_exception_retains_candidate_without_completion(publication_case):
    service, manifest, recorder = repair_service(publication_case, recorder=Mock(side_effect=OSError("offline")))
    with pytest.raises(ValueError) as failure:
        service.submit(manifest["items"], [], "Retained evidence")
    assert json.loads(str(failure.value))["stage"] == "acceptance"
    assert service.schema_valid and service.coverage_valid
    assert not service.acceptance_recorded
    assert service.validated_artifacts
    recorder.assert_called_once()


def test_runtime_schema_exposes_only_semantic_submission_fields(publication_case):
    service, _manifest, _recorder = repair_service(publication_case)
    schema = service.build_tool().tool_spec["inputSchema"]["json"]
    assert set(schema["properties"]) == {"items", "unassessed_gaps", "summary"}
    assert set(schema["required"]) == {"items", "unassessed_gaps", "summary"}
    assert schema["properties"]["items"]["type"] == "array"
    assert schema["properties"]["unassessed_gaps"]["type"] == "array"


def test_gap_only_submission_retains_frozen_subject(publication_case):
    service, manifest, recorder = repair_service(publication_case)
    gap = {"item_id": "subject", "target_id": "target-1", "reason": "No concrete binding"}
    result = json.loads(service.submit([], [gap], "Unresolved inputs"))
    loaded, _ = service.load_manifest(result["artifact_ref"])
    assert loaded["items"] == manifest["items"]
    assert loaded["unassessed_gaps"] == [gap]
    recorder.assert_called_once()


def test_gap_only_submission_requires_frozen_entry(publication_case):
    service, _manifest, recorder = repair_service(publication_case)
    with pytest.raises(ValueError, match="exact frozen"):
        service.submit([], [{"item_id": "unknown", "target_id": "target-1", "reason": "Unavailable"}], "Gap")
    recorder.assert_not_called()


def test_submission_collects_independent_nested_errors(publication_case):
    service, manifest, recorder = repair_service(publication_case)
    attributes = manifest["items"][0]["attributes"]
    attributes["input_binding_evidence"] = [{"artifact_ref": "artifact:contract.json"}]
    attributes["request_usage"]["parameters"] = [{"name": "query", "value": {
        "state": "literal", "expression": "retained literal",
    }}]
    with pytest.raises(ValueError) as failure:
        service.submit(manifest["items"], [], "Correction")
    diagnostics = json.loads(str(failure.value))["diagnostics"]
    assert len(diagnostics) == 2
    assert any("input_binding_evidence" in row["field"] for row in diagnostics)
    assert any("parameters" in row["field"] for row in diagnostics)
    recorder.assert_not_called()


def test_nested_runtime_schema_advertises_canonical_values(publication_case):
    service, _manifest, _recorder = repair_service(publication_case)
    schema = service.build_tool().tool_spec["inputSchema"]["json"]
    attributes = schema["properties"]["items"]["items"]["properties"]["attributes"]["properties"]
    assert attributes["input_binding_evidence"]["items"]["type"] == "string"
    value = attributes["request_usage"]["properties"]["parameters"]["items"]["properties"]["value"]
    assert "literal" in value["properties"]["state"]["enum"]
    assert value["allOf"][0]["then"]["required"] == ["value"]


@pytest.mark.parametrize("reference_field", ["input_binding_evidence", "implementation_refs"])
def test_manifest_writer_rejects_mixed_reference_metadata(publication_case, reference_field):
    from modules.tools.recon_inventory_manifest import write_inventory_manifest

    _service, manifest, _recorder = repair_service(publication_case)
    manifest["items"][0]["attributes"][reference_field] = ["artifact:contract.json", {"evidence": "invalid"}]
    with pytest.raises(ValueError, match="list of artifact-reference strings"):
        write_inventory_manifest("artifacts/rejected-metadata.json", manifest)


def test_subject_identity_does_not_crash_on_malformed_historical_metadata():
    from modules.operation_plugins.web.inventory_assignment import subject_key

    item = {"id": "subject", "attributes": {"request_usage": {"method": "GET"},
            "input_binding_evidence": ["artifact:contract.json", {"evidence": "invalid"}]}}
    assert subject_key(item, {}) == subject_key(deepcopy(item), {})

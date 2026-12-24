"""Request identity establishes execution only; semantic support remains separate."""

import json
from copy import deepcopy

import pytest

from modules.operation_plugins.web.usage_evidence import (
    declaration_matches,
    read_capture_document,
    request_bindings,
    unsuccessful_operation_evidence,
)
from modules.tools.http_request_usages import literal, request_usage, symbolic

BASE = "https://target.test"


def test_declarations_require_complete_same_usage():
    usage = request_usage("PUT", BASE + "/file?path=x", body=literal("a"))
    declaration = {"request_usage": request_usage("PUT", "/file?path=x", body=literal("a"))}
    assert declaration_matches(usage, declaration, BASE)
    for key, value in [("method", "GET"), ("body", literal("b")), ("parameters", [])]:
        other = deepcopy(declaration)
        other["request_usage"][key] = value
        assert not declaration_matches(usage, other, BASE)
    assert not declaration_matches(usage, {}, BASE)
    assert not declaration_matches(usage, {"request_usage": {}}, BASE)


def test_bindings_preserve_frozen_usage():
    usage = request_usage("PUT", BASE + "/file?path=__CLIENT_DYNAMIC__", body=symbolic("payload"))
    before = deepcopy(usage)
    request = {"method": "PUT", "url": BASE + "/file?path=owned.txt", "body": "marker"}
    assert request_bindings(usage, request) == {"query:path": "owned.txt", "body": "marker"}
    assert usage == before
    assert request_bindings(usage, {**request, "method": "GET"}) is None
    assert request_bindings(usage, {**request, "body": None}) is None
    assert request_bindings(usage, {**request, "url": BASE + "/file?path=__CLIENT_DYNAMIC__"}) is None


@pytest.mark.parametrize(
    "url", ["https://other.test/file", "https://target.test:444/file", BASE + "/elsewhere", BASE + "/file/more"]
)
def test_request_must_match_origin_and_path(url):
    assert request_bindings(request_usage("GET", BASE + "/file"), {"method": "GET", "url": url}) is None


@pytest.mark.parametrize("placeholder", ["{id}", "__CLIENT_DYNAMIC__"])
def test_dynamic_path_needs_concrete_value(placeholder):
    usage = request_usage("GET", BASE + "/users/" + placeholder)
    if placeholder == "{id}":
        usage["parameters"] = [{"name": "id", "location": "path", "value": symbolic("id")}]
    assert request_bindings(usage, {"method": "GET", "url": BASE + "/users/7"}) == {"path:2": "7"}
    for tail in [placeholder, ""]:
        assert request_bindings(usage, {"method": "GET", "url": BASE + "/users/" + tail}) is None


def test_literal_headers_body_optional_and_missing_inputs():
    usage = request_usage(
        "POST",
        BASE + "/file?q=x",
        headers=[
            {"name": "Accept", "location": "header", "value": literal("text/plain")},
            {"name": "optional", "location": "query", "required": False},
            {"name": "id", "location": "path"},
        ],
        body=literal("{}"),
    )
    request = {"method": "POST", "url": BASE + "/file?q=x", "headers": {"ACCEPT": "text/plain"}, "body": "{}"}
    assert request_bindings(usage, request) == {"query:q": "x", "header:Accept": "text/plain"}
    for modified in [{"headers": {}}, {"body": "[]"}, {"url": BASE + "/file"}, {"url": BASE + "/file?q=y"}]:
        assert request_bindings(usage, {**request, **modified}) is None
    assert request_bindings(request_usage("GET", BASE), {"method": "GET", "url": BASE, "body": ""}) is None
    assert request_bindings(usage, {}) is None
    assert request_bindings(usage, {"url": "https://[invalid", "method": "GET"}) is None


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500, 503])
def test_unsuccessful_responses_do_not_prove_intended_success(status):
    for document in [
        {"request": {}, "response": {"status_code": status}},
        {"responses": [{"status": status}], "unauthenticated_responses": [{"status": status}]},
        {"status": status, "body": "error"},
    ]:
        assert unsuccessful_operation_evidence(["artifact:x"], lambda _: document)


@pytest.mark.parametrize(
    "document",
    [{"status": 200, "body": "ok"}, {"status": "500", "body": "error"}, {"policy": "explicit"}, [], {"responses": []}],
)
def test_success_policy_and_unknown_evidence_require_semantic_review(document):
    assert not unsuccessful_operation_evidence(["artifact:x"], lambda _: document)
    assert not unsuccessful_operation_evidence([], lambda _: document)


def test_unreadable_evidence_remains_availability_failure():
    def read(_):
        raise OSError("missing")

    assert not unsuccessful_operation_evidence(["artifact:x"], read)


def test_read_capture_document_uses_standard_resolver(monkeypatch, tmp_path):
    path = tmp_path / "capture.json"
    path.write_text('{"request":{}}')
    monkeypatch.setattr("modules.tools.artifact.resolve_operation_artifact_path", lambda _: str(path))
    assert read_capture_document("artifact:x") == {"request": {}}


@pytest.mark.parametrize("method,accepted", [("GET", False), ("PUT", True)])
@pytest.mark.parametrize("evidence_refs", [set(), {"artifact:z.json", "artifact:a.json"}])
def test_controller_receipts_require_assigned_request(monkeypatch, method, accepted, evidence_refs):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from modules.agents import multi_agent_workflow as workflow

    controller = object.__new__(workflow.MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller.state = SimpleNamespace(patch_task=Mock())
    usage = request_usage("PUT", BASE + "/file?path=x", body=literal("marker"))
    task = SimpleNamespace(
        task_uid="task", recovery_context={},
        acceptance=SimpleNamespace(
            basis=SimpleNamespace(
                kind="snapshot",
                source_refs=("artifact:inventory.json",),
                item_ids=("endpoint",),
                snapshot_hash="hash",
            )
        ),
    )
    manifest = {"items": [{"id": "endpoint", "attributes": {"request_usage": usage}}]}
    monkeypatch.setattr(workflow, "_load_inventory_manifest", lambda _: (manifest, "hash"))
    controller._execution_input = lambda _: {"method": method, "url": BASE + "/file?path=x", "body": "marker"}
    controller._execution_output_refs = lambda _: evidence_refs
    monkeypatch.setattr("modules.operation_plugins.web.usage_evidence.read_capture_document", lambda _: {})
    candidate = (SimpleNamespace(tool_use_id="tool"), frozenset({"request"}))
    assert controller._usage_execution_candidates(task, [candidate]) == ([candidate] if accepted else [])
    updates = controller.state.patch_task.call_args.kwargs["recovery_context_updates"]
    stored = updates["request_usage_bindings"]
    assert bool(stored) == accepted
    # Exercise the durable state boundary even when the state implementation is mocked.
    assert json.loads(json.dumps(updates)) == updates
    mismatches = updates["execution_coverage_gaps"]["unmatched_requests"]
    assert mismatches == updates["request_usage_mismatches"]
    if not accepted:
        assert mismatches[0]["evidence_refs"] == sorted(evidence_refs)


def test_comparison_assessment_downgrades_unsuccessful_intended_behavior(monkeypatch):
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    monkeypatch.setattr("modules.operation_plugins.web.comparison.reject_inventory_comparison_evidence", lambda _: None)
    monkeypatch.setattr("modules.agents.multi_agent_workflow.canonical_artifact_reference", lambda value: value)
    monkeypatch.setattr(
        "modules.operation_plugins.web.usage_evidence.read_capture_document",
        lambda _: {"request": {}, "response": {"status_code": 500}},
    )
    assessment = {
        "outcome": "supported",
        "reason": "identical errors",
        "operation_support": {
            "status": "established",
            "basis": "observed_intended_behavior",
            "evidence_refs": ["artifact:capture.json"],
        },
        "operation_evidence_refs": ["artifact:capture.json"],
        "comparison_evidence_refs": ["artifact:capture.json"],
    }
    result = MultiAgentWorkflowController._comparison_assessment_from_data(
        {"comparison_assessment": assessment},
        required=True,
        allowed_refs=["artifact:capture.json"],
    )
    assert result["outcome"] == "inconclusive"
    assert result["operation_support"]["status"] == "unestablished"
    assessment["operation_support"]["basis"] = "established_access_policy"
    assessment["operation_support"]["policy_evidence_refs"] = ["artifact:policy.json"]
    monkeypatch.setattr(
        "modules.operation_plugins.web.usage_evidence.read_capture_document",
        lambda _: {"policy": "independent explicit access policy"},
    )
    result = MultiAgentWorkflowController._comparison_assessment_from_data(
        {"comparison_assessment": assessment},
        required=True,
        allowed_refs=["artifact:capture.json", "artifact:policy.json"],
        policy_source_refs=["artifact:policy.json"],
    )
    assert result["outcome"] == "supported"  # Independent policy still requires semantic validation.


def test_mechanical_replay_cannot_complete_comparison_task():
    from types import SimpleNamespace

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = object.__new__(MultiAgentWorkflowController)
    controller._requires_comparison_assessment = lambda *_: True
    phase = SimpleNamespace(id=3)
    assert not controller._replay_missing_observation_acceptance(
        SimpleNamespace(phases=[phase]),
        SimpleNamespace(phase=3),
        [],
    )


def test_schema_body_requires_matching_encoding_and_valid_shape():
    usage = request_usage(
        "POST",
        BASE + "/object",
        body={
            "state": "schema",
            "media_type": "application/json",
            "required": True,
            "schema": {"schema": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}},
        },
    )
    request = {
        "method": "POST",
        "url": BASE + "/object",
        "headers": {"Content-Type": "application/json"},
        "body": '{"name":"example"}',
    }
    assert request_bindings(usage, request) == {"body": request["body"]}
    for body in ["{}", "not-json", '{"name":12}']:
        assert request_bindings(usage, {**request, "body": body}) is None
    assert request_bindings(usage, {**request, "headers": {"Content-Type": "text/plain"}}) is None
    usage["body"]["media_type"] = "multipart/form-data"
    assert request_bindings(usage, {**request, "headers": {"Content-Type": "multipart/form-data"}}) is None
    usage["body"]["required"] = False
    assert request_bindings(usage, {**request, "body": None}) == {}


@pytest.mark.parametrize("encoding,content_type,wire", [
    ("urlencoded", "application/x-www-form-urlencoded", "owner=alice&tag=&tag=two"),
    ("multipart", "multipart/form-data; boundary=BOUND", "--BOUND\r\nContent-Disposition: form-data; name=\"owner\"\r\n\r\nalice\r\n--BOUND\r\nContent-Disposition: form-data; name=\"upload\"; filename=\"a.txt\"\r\nContent-Type: text/plain\r\n\r\nhello\r\n--BOUND--\r\n"),
])
def test_structured_bodies_match_required_values_repetition_and_file_metadata(encoding, content_type, wire):
    fields = [
        {"name": "owner", "value": literal("alice")},
        {"name": "tag", "required": False, "repeated": True},
    ]
    if encoding == "multipart":
        fields.append({"name": "upload", "filename": "a.txt", "part_type": "file", "content_type": "text/plain"})
    usage = request_usage("POST", BASE + "/object", body={
        "state": "structured", "encoding": encoding, "fields": fields,
    })
    request = {"method": "POST", "url": BASE + "/object", "headers": {"Content-Type": content_type}, "body": wire}
    assert request_bindings(usage, request) == {"body": wire}
    wrong = wire.replace("alice", "wrong")
    assert request_bindings(usage, {**request, "body": wrong}) is None
    assert request_bindings(usage, {**request, "headers": {"Content-Type": "text/plain"}}) is None


def test_multipart_rejects_missing_boundary_and_binary_without_bytes():
    usage = request_usage("POST", BASE + "/upload", body={"state": "structured", "encoding": "multipart",
        "fields": [{"name": "file", "part_type": "file", "filename": "x.bin"}]})
    request = {"method": "POST", "url": BASE + "/upload", "headers": {"Content-Type": "multipart/form-data"},
               "body": b"<binary>"}
    assert request_bindings(usage, request) is None


def test_structured_json_fields_do_not_allow_unrelated_fields_to_substitute():
    usage = request_usage("POST", BASE + "/object", body={"state": "structured", "encoding": "json",
        "fields": [{"name": "owner", "value": literal("alice")}]})
    request = {"method": "POST", "url": BASE + "/object", "headers": {"Content-Type": "application/json"},
               "body": '{"unrelated":"wrong"}'}
    assert request_bindings(usage, request) is None


def test_controller_receipt_rejects_unrelated_body_fields(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from modules.agents import multi_agent_workflow as workflow

    usage = request_usage("POST", BASE + "/owner", body={"state": "structured", "encoding": "urlencoded",
        "fields": [{"name": "owner", "value": literal("alice")}]})
    task = SimpleNamespace(task_uid="task", recovery_context={}, acceptance=SimpleNamespace(basis=SimpleNamespace(
        kind="snapshot", source_refs=("artifact:inventory.json",), item_ids=("endpoint",), snapshot_hash="hash")))
    controller = object.__new__(workflow.MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller.state = SimpleNamespace(patch_task=Mock())
    monkeypatch.setattr(workflow, "_load_inventory_manifest", lambda _: ({"items": [
        {"id": "endpoint", "attributes": {"request_usage": usage}}
    ]}, "hash"))
    controller._execution_input = lambda _: {"method": "POST", "url": BASE + "/owner",
        "headers": {"Content-Type": "application/x-www-form-urlencoded"}, "body": "unrelated=wrong"}
    controller._execution_output_refs = lambda _: {"artifact:capture.json"}
    monkeypatch.setattr("modules.operation_plugins.web.usage_evidence.read_capture_document", lambda _: {})
    candidate = (SimpleNamespace(tool_use_id="tool"), frozenset({"request"}))
    assert controller._usage_execution_candidates(task, [candidate]) == []
    gaps = controller.state.patch_task.call_args.kwargs["recovery_context_updates"]["execution_coverage_gaps"]
    assert gaps["unmatched_requests"][0]["missing_inputs"]


def test_ambiguous_queries_unknown_locations_and_remote_schema_stay_gaps():
    assert request_bindings(request_usage("GET", BASE + "/?q=x"), {"method": "GET", "url": BASE + "/?q=x&q=y"}) is None
    usage = request_usage("GET", BASE, parameters=[{"name": "x", "location": "cookie", "value": literal("y")}])
    assert request_bindings(usage, {"method": "GET", "url": BASE + "?x=y"}) is None
    usage = request_usage(
        "POST",
        BASE,
        body={
            "state": "schema",
            "media_type": "application/json",
            "schema": {"$ref": "https://outside.invalid/schema.json"},
        },
    )
    assert (
        request_bindings(
            usage, {"method": "POST", "url": BASE, "headers": {"Content-Type": "application/json"}, "body": "{}"}
        )
        is None
    )


def test_normalization_preserves_authority_and_root_equivalence():
    usage = request_usage("GET", "https://TARGET.test:443")
    assert declaration_matches(usage, {"request_usage": request_usage("GET", "/")}, "https://target.test")
    assert request_bindings(usage, {"method": "GET", "url": "https://target.test/"}) == {}
    usage = request_usage("GET", "https://[::1]:8443/")
    assert declaration_matches(usage, {"request_usage": usage}, "https://[::1]:8443/")


@pytest.mark.parametrize(
    "mode", ["missing", "changed", "legacy", "capture", "other_task", "unknown", "analysis", "other_module"]
)
def test_controller_usage_filter_preserves_provenance_and_legacy_gaps(monkeypatch, mode):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from modules.agents import multi_agent_workflow as workflow

    controller = object.__new__(workflow.MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(
        config=SimpleNamespace(module="code_security" if mode == "other_module" else "web")
    )
    controller.state = SimpleNamespace(patch_task=Mock())
    usage = request_usage("PUT", BASE + "/file?path=x", body=literal("marker"))
    attributes = {"request_usage": usage} if mode != "legacy" else {"interaction": {"inputs": [{"name": "path"}]}}
    task = SimpleNamespace(
        task_uid="task", recovery_context={},
        acceptance=SimpleNamespace(
            basis=SimpleNamespace(
                kind="snapshot",
                source_refs=("artifact:inventory.json",),
                item_ids=("endpoint",),
                snapshot_hash="hash",
            )
        ),
    )

    def load(_):
        if mode == "missing":
            raise OSError("missing")
        return {"items": [{"id": "endpoint", "attributes": attributes}]}, "different" if mode == "changed" else "hash"

    monkeypatch.setattr(workflow, "_load_inventory_manifest", load)
    request = {"method": "PUT", "url": BASE + "/file?path=x", "body": "marker"}
    controller._execution_input = lambda _: {}
    controller._execution_output_refs = lambda _: {"artifact:capture.json"}
    monkeypatch.setattr(
        "modules.operation_plugins.web.usage_evidence.read_capture_document",
        lambda _: {
            "task_uid": "other" if mode == "other_task" else "task",
            "request": request,
        },
    )
    capabilities = frozenset() if mode == "unknown" else frozenset({"analyze" if mode == "analysis" else "request"})
    candidate = (SimpleNamespace(tool_use_id="tool"), capabilities)
    accepted = mode in {"capture", "analysis", "other_module"}
    assert controller._usage_execution_candidates(task, [candidate]) == ([candidate] if accepted else [])


@pytest.mark.parametrize(
    "document",
    [
        {"responses": None},
        {"responses": "invalid"},
        {"responses": [None]},
        {"responses": ["invalid"]},
        {"responses": [], "unauthenticated_responses": None},
    ],
)
def test_malformed_comparison_capture_does_not_crash_semantic_review(document):
    assert not unsuccessful_operation_evidence(["artifact:x"], lambda _: document)


@pytest.mark.parametrize("context", ["summary", "missing", "unsupported", "policy", "empty_response", "bad_status"])
@pytest.mark.parametrize("reverse", [False, True])
def test_context_does_not_erase_unsuccessful_capture(context, reverse):
    from modules.operation_plugins.web.usage_evidence import review_comparison_evidence

    def read(reference):
        if reference == "capture":
            return {"request": {}, "response": {"status_code": 500}}
        if context == "summary":
            raise ValueError("not JSON")
        if context == "missing":
            raise OSError("missing")
        if context in {"empty_response", "bad_status"}:
            return {"request": {}, "response": {} if context == "empty_response" else {"status": "unknown"}}
        return [] if context == "unsupported" else {"policy": "unverified claim"}

    refs = ["capture", context]
    if reverse:
        refs.reverse()
    review = review_comparison_evidence(refs, read)
    assert len(review.responses) == 1
    assert review.only_unsuccessful_responses
    assert len(review.contextual_refs + review.unreadable_refs + review.unsupported_refs) == 1


def test_snapshot_execution_requirements_survive_phase_scoping_and_serialization():
    from modules.tools.memory import ExecutionRequirement, _phase_specific_coverage_criterion

    requirement = ExecutionRequirement("proof", "Execute frozen item", "target:one",
                                       capabilities=("request",), item_ids=("usage",))
    assert ExecutionRequirement.from_obj(requirement.to_dict()) == requirement
    legacy = ExecutionRequirement.from_obj({"id": "legacy", "description": "Read", "subject_ref": "/source"})
    assert legacy.capabilities == legacy.item_ids == ()
    for objective in ["", "Compare assigned identities"]:
        criterion = _phase_specific_coverage_criterion(
            "endpoint", "Inspect assigned endpoint", "Access", objective, "https://target.test", ["usage"],
            execution_requirements=(requirement,),
        )
        assert criterion.execution_requirements == (requirement,)


@pytest.mark.parametrize("field,value", [("capabilities", "request"), ("capabilities", [""]), ("item_ids", [None])])
def test_execution_requirement_rejects_invalid_binding_fields(field, value):
    from modules.tools.memory import ExecutionRequirement

    with pytest.raises(ValueError):
        ExecutionRequirement.from_obj({"id": "proof", "description": "Execute", "subject_ref": "target:one",
                                       field: value})


@pytest.mark.parametrize("identities,expected", [(["owner"], False), (["owner", "other"], True),
                                                (["owner", "owner"], False), (["unknown", "other"], False)])
def test_frozen_usage_requires_each_assigned_identity(monkeypatch, identities, expected):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from modules.agents import multi_agent_workflow as workflow

    controller = object.__new__(workflow.MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller.state = SimpleNamespace(patch_task=Mock())
    task = SimpleNamespace(task_uid="task", auth_context={"credential_ids": ["owner", "other"]},
                           recovery_context={}, acceptance=SimpleNamespace(basis=SimpleNamespace(
                               kind="snapshot", source_refs=["artifact:inventory.json"],
                               item_ids=["file"], snapshot_hash="hash")))
    manifest = {"items": [{"id": "file", "attributes": {"request_usage": request_usage("GET", BASE + "/file")}}]}
    monkeypatch.setattr(workflow, "_load_inventory_manifest", lambda _: (manifest, "hash"))
    controller._execution_input = lambda _: {}
    controller._execution_output_refs = lambda outcome: [outcome.tool_use_id]
    monkeypatch.setattr("modules.operation_plugins.web.usage_evidence.read_capture_document", lambda ref: {
        "task_uid": "task", "request": {"method": "GET", "url": BASE + "/file"},
        "authentication_context": {"credential_id": identities[int(ref)]},
    })
    candidates = [(SimpleNamespace(tool_name="authenticated_http_request", tool_use_id=str(index)), {"request"})
                  for index in range(len(identities))]
    assert bool(controller._usage_execution_candidates(task, candidates, item_ids=("file",))) is expected


@pytest.mark.parametrize("gap,identities,expected", [(False, ["owner", "other"], True),
                                                   (False, ["owner"], False), (True, ["owner", "other"], False)])
def test_controller_capture_receipts_use_request_fields(gap, identities, expected):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.tools.memory import ExecutionRequirement

    controller = object.__new__(MultiAgentWorkflowController)
    controller.state = SimpleNamespace(patch_task=Mock())
    requirement = ExecutionRequirement("proof", "Request assigned item", "target:one",
                                       capabilities=("request",), item_ids=("file",))
    task = SimpleNamespace(task_uid="task", auth_context={"credential_ids": ["owner", "other"]},
                           recovery_context={}, acceptance=SimpleNamespace(criteria=[
                               SimpleNamespace(execution_requirements=[requirement])]))
    manifest = {"items": [{"id": "file", "attributes": {"request_usage": request_usage("GET", BASE + "/file")}}]}
    captures = {"coverage_gaps": ["gap"] if gap else [], "responses": [
        {"method": "GET", "url": BASE + "/file", "credential_id": identity,
         "headers": {"Content-Type": "text/plain"}, "body": "response body", "status": 500}
        for identity in identities]}
    controller._record_controller_request_receipts(task, manifest, captures, "artifact:capture.json")
    if gap:
        controller.state.patch_task.assert_not_called()
    else:
        updates = controller.state.patch_task.call_args.kwargs["recovery_context_updates"]
        receipts = updates["execution_evidence_receipts"]
        assert bool(receipts.get("proof")) is expected


@pytest.mark.parametrize("policy_refs,sources,expected", [([], [], "inconclusive"),
    (["artifact:policy.json"], [], "inconclusive"),
    (["artifact:capture.json"], ["artifact:capture.json"], "inconclusive"),
    (["artifact:policy.json"], ["artifact:policy.json"], "supported")])
def test_access_policy_requires_independent_provenance(monkeypatch, policy_refs, sources, expected):
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    monkeypatch.setattr("modules.operation_plugins.web.comparison.reject_inventory_comparison_evidence", lambda _: None)
    monkeypatch.setattr("modules.agents.multi_agent_workflow.canonical_artifact_reference", lambda value: value)
    result = MultiAgentWorkflowController._comparison_assessment_from_data({"comparison_assessment": {
        "outcome": "supported", "reason": "Policy reviewed against captures",
        "operation_support": {"status": "established", "basis": "established_access_policy",
                              "evidence_refs": ["artifact:capture.json"], "policy_evidence_refs": policy_refs},
        "operation_evidence_refs": ["artifact:capture.json"], "comparison_evidence_refs": ["artifact:capture.json"],
    }}, required=True, allowed_refs=["artifact:capture.json", "artifact:policy.json"], policy_source_refs=sources)
    assert result["outcome"] == expected


@pytest.mark.parametrize("mode", ["capture", "summary", "other_task", "analysis", "failed", "missing"])
def test_policy_source_catalog_is_controller_provenanced(monkeypatch, mode):
    from types import SimpleNamespace

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = object.__new__(MultiAgentWorkflowController)
    controller._outcome_execution_capabilities = lambda _: {"analyze" if mode == "analysis" else "request"}
    controller._execution_output_refs = lambda _: ["artifact:source.json"]

    def read(_):
        if mode == "missing":
            raise OSError("missing")
        return {"task_uid": "other" if mode == "other_task" else "task", "request": {}, "response": {}} if (
            mode != "summary") else {"summary": "Policy says allowed"}

    monkeypatch.setattr("modules.operation_plugins.web.usage_evidence.read_capture_document", read)
    refs = controller._comparison_policy_source_refs(SimpleNamespace(task_uid="task"), [
        SimpleNamespace(success=mode != "failed")])
    assert refs == (["artifact:source.json"] if mode == "capture" else [])


def test_missing_request_inputs_reports_required_inputs_without_values():
    from modules.operation_plugins.web.usage_evidence import missing_request_inputs

    usage = {"method": "GET", "url": "http://example.test",
             "headers": [{"name": "X-Product", "location": "header"}],
             "parameters": [{"name": "optional", "required": False}],
             "body": {"state": "symbolic"}}
    assert missing_request_inputs(usage, {}) == ["method", "url", "header:X-Product", "body"]
    request = {"method": "GET", "url": "http://example.test", "headers": {"x-product": "fixture"}, "body": "x"}
    assert missing_request_inputs(usage, request) == []


@pytest.mark.parametrize("actual_request,expected", [
    ({"method": "POST", "url": "http://example.test"}, ["method", "header:X-Product"]),
    ({"method": "GET", "url": "http://example.test", "headers": {"X-Product": "wrong"}}, ["header:X-Product"]),
    ({"method": "GET", "url": "http://other.test", "headers": {"X-Product": "fixture"}}, ["url"]),
])
def test_request_input_diagnostics_do_not_relax_matching(actual_request, expected):
    from modules.operation_plugins.web.usage_evidence import missing_request_inputs, request_bindings

    usage = {"method": "GET", "url": "http://example.test", "headers": [
        {"location": "header", "name": "X-Product", "value": {"state": "literal", "value": "fixture"}}
    ]}
    assert missing_request_inputs(usage, actual_request) == expected
    assert request_bindings(usage, actual_request) is None


@pytest.mark.parametrize("body,actual,expected", [
    ({"state": "absent"}, "unexpected", ["body:unexpected"]),
    ({"state": "literal", "value": "expected"}, "wrong", ["body:literal_value"]),
    ({"state": "symbolic"}, None, ["body"]),
])
def test_request_body_diagnostics_preserve_uncertain_mismatch(body, actual, expected):
    from modules.operation_plugins.web.usage_evidence import missing_request_inputs

    usage = {"method": "POST", "url": "http://example.test", "body": body}
    assert missing_request_inputs(usage, {"method": "POST", "url": usage["url"], "body": actual}) == expected


def test_optional_and_path_inputs_do_not_become_missing_query_fields():
    from modules.operation_plugins.web.usage_evidence import missing_request_inputs

    usage = {"method": "GET", "url": "http://example.test", "parameters": [
        {"location": "path", "name": "id"}, {"name": "optional", "required": False}
    ]}
    assert missing_request_inputs(usage, {"method": "POST", "url": usage["url"]}) == ["method"]


@pytest.mark.parametrize("capture_task,capture_call", [("other-task", "call"), ("task", "other-call"), ("task", "call")])
def test_request_capture_must_belong_to_task_and_invocation(monkeypatch, capture_task, capture_call):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from modules.agents import multi_agent_workflow as workflow

    controller = object.__new__(workflow.MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller.state = SimpleNamespace(patch_task=Mock())
    usage = request_usage("GET", BASE + "/file")
    task = SimpleNamespace(task_uid="task", auth_context={}, recovery_context={}, acceptance=SimpleNamespace(basis=SimpleNamespace(
        kind="snapshot", source_refs=["artifact:inventory.json"], item_ids=["item"], snapshot_hash="frozen",
    )))
    monkeypatch.setattr(workflow, "_load_inventory_manifest", lambda _: (
        {"items": [{"id": "item", "attributes": {"request_usage": usage}}]}, "frozen",
    ))
    controller._execution_input = lambda _: {"method": "GET", "url": BASE + "/file"}
    controller._execution_output_refs = lambda _: {"artifact:capture.json"}
    monkeypatch.setattr("modules.operation_plugins.web.usage_evidence.read_capture_document", lambda _: {
        "task_uid": capture_task, "tool_use_id": capture_call,
        "request": {"method": "GET", "url": BASE + "/file"},
        "authentication_context": {"mode": "anonymous"},
    })
    candidate = (SimpleNamespace(tool_name="http_request", tool_use_id="call"), frozenset({"request"}))
    sink = {}
    result = controller._usage_execution_candidates(task, [candidate], item_ids=["item"], diagnostic_sink=sink)
    assert bool(result) == (capture_task == "task" and capture_call == "call")
    controller.state.patch_task.assert_not_called()


@pytest.mark.parametrize("failure", ["unreadable", "changed"])
def test_frozen_source_failure_has_controller_diagnostic(monkeypatch, failure):
    from types import SimpleNamespace

    from modules.agents import multi_agent_workflow as workflow

    controller = object.__new__(workflow.MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    task = SimpleNamespace(recovery_context={}, acceptance=SimpleNamespace(basis=SimpleNamespace(
        kind="snapshot", source_refs=["artifact:inventory.json"], snapshot_hash="frozen",
    )))

    def load(_):
        if failure == "unreadable":
            raise OSError("missing")
        return {}, "different"

    monkeypatch.setattr(workflow, "_load_inventory_manifest", load)
    sink = {}
    assert controller._usage_execution_candidates(task, [], diagnostic_sink=sink) == []
    assert sink["source_error"] == ("frozen_source_unavailable" if failure == "unreadable" else "frozen_snapshot_mismatch")


def test_unknown_encoding_and_ordered_repetition():
    from modules.operation_plugins.web.usage_evidence import _structured_body_matches

    assert not _structured_body_matches({"encoding": "unknown", "fields": []}, "anything", {})
    body = {"encoding": "urlencoded", "fields": [{"name": "tag", "value": "a"}, {"name": "tag", "value": "b"}]}
    headers = {"content-type": "application/x-www-form-urlencoded"}
    assert _structured_body_matches(body, "tag=a&tag=b", headers)
    assert not _structured_body_matches(body, "tag=b&tag=a", headers)


def test_json_literals_preserve_types():
    from modules.operation_plugins.web.usage_evidence import _structured_body_matches
    body = {"encoding": "json", "fields": [{"name": "count", "value": {"state": "literal", "value": 1}}]}
    headers = {"content-type": "application/json"}
    assert _structured_body_matches(body, '{"count":1}', headers)
    assert not _structured_body_matches(body, '{"count":"1"}', headers)


@pytest.mark.parametrize("body,valid", [("", True), ("hello", True), (None, False), (12, False)])
def test_plain_text_schema_validates_wire_string(body, valid):
    usage = request_usage("POST", BASE + "/text", body={
        "state": "schema", "media_type": "text/plain", "required": True,
        "schema": {"type": "string"},
    })
    request = {"method": "POST", "url": BASE + "/text", "body": body,
               "headers": {"Content-Type": "text/plain; charset=utf-8"}}
    assert (request_bindings(usage, request) is not None) is valid
    assert request_bindings(usage, {**request, "headers": {"Content-Type": "application/json"}}) is None
    usage["body"]["schema"]["minLength"] = 6
    assert request_bindings(usage, request) is None


@pytest.mark.parametrize("media,body,headers,expected", [
    ("application/json", "not-json", {"Content-Type": "application/json"}, "body:json_decode"),
    ("application/json", "{}", {"Content-Type": "application/json"}, "body:schema_validation"),
    ("application/json", '"ok"', {"Content-Type": "text/plain"}, "body:content_type"),
    ("application/xml", "<x/>", {"Content-Type": "application/xml"}, "body:unsupported_encoding"),
    ("text/plain", "", {"Content-Type": "text/plain"}, "body:schema_validation"),
    (None, "opaque", {}, "body:unsupported_encoding"),
])
def test_schema_mismatch_diagnostics_are_specific_without_values(media, body, headers, expected):
    from modules.operation_plugins.web.usage_evidence import missing_request_inputs

    usage = request_usage("POST", BASE + "/object", body={"state": "schema", "media_type": media,
        "schema": {"type": "string", "minLength": 1}})
    request = {"method": "POST", "url": BASE + "/object", "headers": headers, "body": body}
    assert request_bindings(usage, request) is None
    assert missing_request_inputs(usage, request) == [expected]


@pytest.mark.parametrize("body,actual,field", [
    ({"state": "absent"}, "{}", "body:unexpected"),
    ({"state": "literal", "value": "expected"}, "other", "body:literal_value"),
])
def test_request_body_repair_diagnostics_identify_precise_mismatch(body, actual, field):
    from modules.operation_plugins.web.usage_evidence import missing_request_inputs

    usage = request_usage("GET", BASE + "/read")
    usage["body"] = body
    request = {"url": BASE + "/read", "method": "GET", "body": actual}
    assert request_bindings(usage, request) is None
    assert missing_request_inputs(usage, request) == [field]

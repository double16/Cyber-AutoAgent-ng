"""Mapping response facts do not require authorization conclusions."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from modules.operation_plugins.web.mapping import assess_mapping, classify_mapping_response
from modules.tools.http_request_usages import request_usage


@pytest.fixture
def mapping_case():
    task = SimpleNamespace(task_uid="mapping", acceptance=SimpleNamespace(
        basis=SimpleNamespace(item_ids=["request"])), recovery_context={})
    items = [{"id": "request", "kind": "endpoint", "value": "https://target.test/read", "attributes": {
        "request_usage": request_usage("GET", "https://target.test/read"),
    }}]

    def capture(identity, status=200, body="observed"):
        return {"task_uid": "mapping", "request": {"method": "GET", "url": "https://target.test/read"},
                "response": {"status_code": status, "body": body, "headers": {"Content-Type": "text/plain"}},
                "authentication_context": {"credential_id": identity if identity != "anonymous" else "",
                                           "mode": "anonymous" if identity == "anonymous" else "authenticated"}}
    return task, items, capture


@pytest.mark.parametrize("identities", [["account-a", "account-b"], ["admin", "reader"], ["anonymous", "user"]])
@pytest.mark.parametrize("status", [200, 401, 403, 500])
def test_mapping_accepts_identical_responses_in_all_identity_comparisons(mapping_case, identities, status):
    task, items, capture = mapping_case
    first = capture(identities[0], status)
    captures = [("artifact:left", first), ("artifact:left", first), ("artifact:right", capture(identities[1], status))]
    assessment = assess_mapping(task, items, identities, captures).to_dict()
    assert assessment["execution_complete"]
    assert len(assessment["observations"]) == 2
    assert assessment["differences"][0]["body_equal"] is True
    assert assessment["authorization"] == "unassessed"
    assert assessment["coverage_gaps"] == []


def test_mapping_preserves_differences_and_truncated_body_uncertainty(mapping_case):
    task, items, capture = mapping_case
    other = capture("second", 403, "denied")
    other["response"]["headers"] = {"Content-Type": "application/json"}
    result = assess_mapping(task, items, ["first", "second"], [
        ("artifact:first", capture("first")), ("artifact:second", other),
    ])
    assert result.differences[0]["body_equal"] is False
    assert result.differences[0]["status_equal"] is False
    assert result.differences[0]["content_type_equal"] is False
    other["response"]["body_complete"] = False
    result = assess_mapping(task, items, ["first", "second"], [
        ("artifact:first", capture("first")), ("artifact:second", other),
    ])
    assert result.differences[0]["body_equal"] is None


@pytest.mark.parametrize(("status", "classification"), [
    (200, "accessible_response"),
    (401, "explicit_denial"),
    (403, "explicit_denial"),
    (429, "rate_limited"),
    (500, "server_error"),
])
def test_mapping_response_classification_is_protocol_deterministic(status, classification):
    assert classify_mapping_response(status, "observed") == classification


@pytest.mark.parametrize("change", ["task", "identity", "request", "response", "status", "bool", "body", "shape"])
def test_mapping_requires_current_task_identity_and_matching_request_response(mapping_case, change):
    task, items, capture = mapping_case
    document = capture("user")
    if change == "task":
        document["task_uid"] = "other"
    elif change == "identity":
        document["authentication_context"] = {"mode": "unknown"}
    elif change == "request":
        document["request"]["body"] = "{}"
    elif change == "response":
        document["response"] = None
    elif change == "status":
        document["response"]["status_code"] = 0
    elif change == "bool":
        document["response"]["status_code"] = True
    elif change == "body":
        document["response"]["body"] = None
    else:
        document["request"] = None
    result = assess_mapping(task, items, ["user"], [("artifact:response", document)])
    assert not result.execution_complete
    assert not result.observations
    assert len(result.coverage_gaps) == 1


def test_missing_identity_or_subject_is_incomplete(mapping_case):
    task, items, capture = mapping_case
    assert not assess_mapping(task, items, [], []).execution_complete
    assert not assess_mapping(task, [], ["user"], [("artifact:x", capture("user"))]).execution_complete
    items = deepcopy(items)
    items[0]["attributes"] = {}
    assert not assess_mapping(task, items, ["user"], [("artifact:x", capture("user"))]).execution_complete


@pytest.mark.parametrize("comparison", ["account", "role", "tenant"])
def test_incomplete_identity_selection_cannot_complete_mapping(mapping_case, comparison):
    task, items, capture = mapping_case
    task.recovery_context["authentication_requirement"] = {"comparison": comparison, "roles": ["user"]}
    result = assess_mapping(task, items, ["user"], [("artifact:x", capture("user"))])
    assert not result.execution_complete
    task.recovery_context["authentication_requirement"] = {"comparison": "none", "roles": ["user"]}
    result = assess_mapping(task, items, ["anonymous"], [("artifact:x", capture("anonymous"))])
    assert not result.execution_complete


@pytest.mark.parametrize("field", ["status", "status_code"])
@pytest.mark.parametrize("status", [200, 302, 401, 403, 500])
def test_mapping_supports_current_producer_status_fields(mapping_case, field, status):
    task, items, capture = mapping_case
    document = capture("anonymous", status)
    document["response"] = {field: status, "body": "observed"}
    result = assess_mapping(task, items, ["anonymous"], [("artifact:response", document)])
    assert result.execution_complete
    assert result.observations[0].status == status
    assert result.authorization == "unassessed"


@pytest.mark.parametrize("field", ["status", "status_code"])
@pytest.mark.parametrize("status", [None, True, "200", 99, 600])
def test_mapping_rejects_invalid_status_fields(mapping_case, field, status):
    task, items, capture = mapping_case
    document = capture("anonymous")
    document["response"] = {field: status, "body": "observed"}
    if field == "status_code":
        document["response"]["status"] = 200
    result = assess_mapping(task, items, ["anonymous"], [("artifact:response", document)])
    assert not result.execution_complete
    assert not result.observations


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 302, 403, 500])
async def test_http_request_capture_completes_mapping(mapping_case, monkeypatch, tmp_path, status):
    import json

    import httpx

    from modules.tools import memory
    from modules.tools.http_request import http_request

    task, items, _ = mapping_case
    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        "modules.tools.http_request.httpx.AsyncClient",
        lambda **kwargs: client_type(
            transport=httpx.MockTransport(lambda request: httpx.Response(status, text="observed")), **kwargs,
        ),
    )
    monkeypatch.setattr(memory, "_get_database_store", lambda: object())
    monkeypatch.setattr(memory, "active_credential_task", lambda *_: task)
    monkeypatch.setattr(memory, "_operation_id", lambda: "operation")
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    response = await http_request(
        "GET", "https://target.test/read",
        tool_context=SimpleNamespace(cancel_signal=None, tool_use={"toolUseId": "call"}),
    )
    reference = response["capture_ref"]
    document = json.loads((tmp_path / reference.removeprefix("artifact:")).read_text())
    result = assess_mapping(task, items, ["anonymous"], [(reference, document)])
    assert result.execution_complete
    assert result.coverage_gaps == []
    assert result.observations[0].status == status
    assert result.observations[0].evidence_ref == reference
    assert result.authorization == "unassessed"

"""Mapping response facts do not require authorization conclusions."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from modules.operation_plugins.web.mapping import (
    assess_mapping,
    classify_mapping_response,
    interactive_denial_observation,
    interactive_denial_observations,
)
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


def _denial_manifest(**claim):
    base = {"status": 403, "identity": "A", "accessible_controls_remaining": False,
            "evidence_ref": "artifact:artifacts/denial.json"}
    base.update(claim)
    return {"items": [{"id": "surface", "kind": "endpoint", "value": "https://target.test/account",
                       "attributes": {"interactive_denial": base}}]}


@pytest.mark.parametrize("status", [401, 403])
def test_interactive_denial_observation_accepts_explicit_denial(status):
    claim = interactive_denial_observation(
        _denial_manifest(status=status), assigned_url="https://target.test/account",
        bound_credential_ids=["A"],
    )
    assert claim == {"item_id": "surface", "valid": True, "reason": "", "status": status,
                     "identity": "A", "accessible_controls_remaining": False,
                     "evidence_ref": "artifact:artifacts/denial.json"}


def test_interactive_denial_observation_matches_request_usage_url():
    manifest = {"items": [{"id": "surface", "kind": "endpoint", "value": "https://target.test/other",
                           "attributes": {"request_usage": {"method": "GET", "url": "https://target.test/account"},
                                          "interactive_denial": {"status": 401, "identity": "A",
                                                                 "accessible_controls_remaining": False,
                                                                 "evidence_ref": "artifact:artifacts/denial.json"}}}]}
    claim = interactive_denial_observation(manifest, assigned_url="https://target.test/account",
                                           bound_credential_ids=["A"])
    assert claim is not None and claim["valid"]


@pytest.mark.parametrize("claim,reason", [
    ({"status": 200}, "401 or 403"),
    ({"status": 429}, "401 or 403"),
    ({"status": 500}, "401 or 403"),
    ({"status": True}, "401 or 403"),
    ({"status": "403"}, "401 or 403"),
    ({"identity": "other"}, "not a bound credential"),
    ({"accessible_controls_remaining": "false"}, "must be a boolean"),
    ({"accessible_controls_remaining": None}, "must be a boolean"),
    ({"evidence_ref": "prose denial"}, "artifact reference"),
])
def test_interactive_denial_observation_rejects_invalid_claims(claim, reason):
    result = interactive_denial_observation(_denial_manifest(**claim),
                                            assigned_url="https://target.test/account",
                                            bound_credential_ids=["A"])
    assert result is not None and not result["valid"] and reason in result["reason"]


def test_interactive_denial_observation_retains_remaining_controls_flag():
    result = interactive_denial_observation(_denial_manifest(accessible_controls_remaining=True),
                                            assigned_url="https://target.test/account",
                                            bound_credential_ids=["A"])
    assert result is not None and result["valid"] and result["accessible_controls_remaining"] is True


def test_interactive_denial_observation_skips_malformed_manifest_entries():
    assert interactive_denial_observation(None, assigned_url="https://target.test/account",
                                          bound_credential_ids=["A"]) is None
    assert interactive_denial_observation({"items": ["not-a-dict", {"id": "x"}]},
                                          assigned_url="https://target.test/account",
                                          bound_credential_ids=["A"]) is None


def test_interactive_denial_observation_requires_assigned_surface_and_claim():
    manifest = _denial_manifest()
    assert interactive_denial_observation(manifest, assigned_url="https://target.test/other",
                                          bound_credential_ids=["A"]) is None
    assert interactive_denial_observation(manifest, assigned_url="https://target.test/account",
                                          bound_credential_ids=[]) is not None
    assert not interactive_denial_observation(manifest, assigned_url="https://target.test/account",
                                              bound_credential_ids=[])["valid"]
    manifest["items"][0]["attributes"]["interactive_denial"] = "denied"
    assert not interactive_denial_observation(manifest, assigned_url="https://target.test/account",
                                              bound_credential_ids=["A"])["valid"]
    assert interactive_denial_observation({"items": []}, assigned_url="https://target.test/account",
                                          bound_credential_ids=["A"]) is None


def _denial_claim_manifest(*claims):
    items = []
    for index, claim in enumerate(claims):
        base = {"status": 403, "identity": "A", "accessible_controls_remaining": False,
                "evidence_ref": "artifact:artifacts/denial.json"}
        base.update(claim)
        items.append({"id": f"surface-{index}", "kind": "endpoint", "value": "https://target.test/account",
                      "attributes": {"interactive_denial": base}})
    return {"items": items}


def test_interactive_denial_observations_evaluates_every_claim_in_manifest():
    claims = interactive_denial_observations(
        _denial_claim_manifest({}, {"accessible_controls_remaining": True}),
        assigned_url="https://target.test/account", bound_credential_ids=["A"],
    )
    assert [claim["valid"] for claim in claims] == [True, True]
    assert claims[0]["accessible_controls_remaining"] is False
    assert claims[1]["accessible_controls_remaining"] is True
    # The singular helper still returns the first claim for single-claim callers.
    assert interactive_denial_observation(
        _denial_claim_manifest({}, {"accessible_controls_remaining": True}),
        assigned_url="https://target.test/account", bound_credential_ids=["A"],
    )["item_id"] == "surface-0"


def test_interactive_denial_observations_reports_invalid_then_valid_claims():
    claims = interactive_denial_observations(
        _denial_claim_manifest({"status": 200}, {}),
        assigned_url="https://target.test/account", bound_credential_ids=["A"],
    )
    assert [claim["valid"] for claim in claims] == [False, True]
    assert "401 or 403" in claims[0]["reason"]


def test_interactive_denial_observations_allows_two_valid_claims():
    claims = interactive_denial_observations(
        _denial_claim_manifest({}, {"status": 401}),
        assigned_url="https://target.test/account", bound_credential_ids=["A"],
    )
    assert len(claims) == 2
    assert all(claim["valid"] and not claim["accessible_controls_remaining"] for claim in claims)

"""Controller execution must never degrade a discovered usage into a guessed bare request."""

import pytest

from modules.operation_plugins.web.request_usage import controller_usage_input
from modules.tools.http_request_usages import literal, request_usage


@pytest.mark.parametrize("encoded", [False, True])
def test_conflicting_contract_preserves_source(encoded):
    from copy import deepcopy

    from modules.operation_plugins.web.request_usage import request_contract_diagnostics

    path = "%7Bemail%7D" if encoded else "{email}"
    usage = request_usage("GET", f"https://target.test/users/{path}", parameters=[
        {"name": "email", "location": "query", "value": literal("a@example.test")},
    ])
    original = deepcopy(usage)
    assert request_contract_diagnostics(usage) == [
        {"reason": "undeclared_path_placeholder", "input_name": "email"},
    ]
    with pytest.raises(ValueError, match="Inconsistent"):
        controller_usage_input({"request_usage": usage})
    assert usage == original
    usage["parameters"][0]["location"] = "path"
    assert request_contract_diagnostics(usage) == []


def test_resolved_query_and_legacy_empty_inputs():
    usage = request_usage("GET", "https://target.test/api/file?path=a&type=text%2Fplain")
    assert controller_usage_input({"request_usage": usage}) == (
        "https://target.test/api/file?path=a&type=text%2Fplain",
        ["GET"],
    )
    assert controller_usage_input({}) is None
    with pytest.raises(ValueError, match="Legacy"):
        controller_usage_input({"interaction": {"inputs": [{"name": "path"}]}})
    usage = request_usage("GET", "https://target.test/api/file?path=__CLIENT_DYNAMIC__")
    with pytest.raises(ValueError, match="resolution"):
        controller_usage_input({"request_usage": usage})


def test_baseline_scope_is_typed_and_module_owned():
    from modules.operation_plugins.web.request_usage import baseline_prompt_scope

    assert baseline_prompt_scope({}) is None
    assert baseline_prompt_scope({"phase_task_contract": {
        "module": "network", "workstream": "unauthenticated_baseline",
    }}) is None
    assert baseline_prompt_scope({"phase_task_contract": {
        "module": "web", "workstream": "authorization_comparison",
    }}) is None
    scope = baseline_prompt_scope({"phase_task_contract": {
        "module": "web", "workstream": "unauthenticated_baseline",
    }})
    assert "separate workstreams" in scope
    assert "contract conflicts" in scope


def test_headers_and_bodies_go_to_executor_instead_of_being_dropped():
    for usage in [
        request_usage(
            "GET",
            "https://target.test/x",
            headers=[{"name": "Accept", "location": "header", "value": literal("text/plain")}],
        ),
        request_usage("POST", "https://target.test/x", body=literal("{}")),
    ]:
        with pytest.raises(ValueError, match="adapter"):
            controller_usage_input({"request_usage": usage})


def test_baseline_prompt_view_preserves_frozen_data():
    from copy import deepcopy
    from types import SimpleNamespace

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    context = {"phase_task_contract": {"module": "web", "workstream": "unauthenticated_baseline"}}
    original = {"objective": "Authenticate all roles", "acceptance": {
        "criteria": [{"id": "criterion", "description": "Compare accounts", "execution_requirements": []}],
    }, "recovery_context": context}
    task = SimpleNamespace(recovery_context=context, to_dict=lambda: deepcopy(original))
    rendered = MultiAgentWorkflowController._pre_auth_task_prompt_data(task)
    assert "Authenticate all roles" not in rendered["objective"]
    assert rendered["acceptance"]["criteria"][0]["description"] == rendered["objective"]
    assert original["acceptance"]["criteria"][0]["description"] == "Compare accounts"


def test_controller_group_checks_parameter_requirements():
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    manifest = {"items": [
        {"id": "endpoint", "kind": "endpoint", "value": "https://target.test/", "attributes": {
            "interaction": {"operations": ["GET"]},
        }},
        {"id": "parameter", "kind": "parameter", "attributes": {
            "endpoint_id": "endpoint", "interaction": {"inputs": [{"name": "q", "location": "query"}]},
        }},
    ]}
    assert MultiAgentWorkflowController._controller_baseline_input(manifest, ["endpoint"]) == (
        "https://target.test/", ["GET"],
    )
    with pytest.raises(ValueError, match="Legacy"):
        MultiAgentWorkflowController._controller_baseline_input(manifest, ["endpoint", "parameter"])


def test_repaired_inventory_requires_unique_source_backed_mapping():
    from copy import deepcopy

    from modules.operation_plugins.web.request_usage import repaired_usage_items

    item = {"id": "old", "target_id": "target", "attributes": {"endpoint_group": "group"}}
    original = {"items": [item]}
    new = {"id": "new", "target_id": "target", "attributes": {
        "endpoint_group": "group", "request_usage": request_usage("GET", "https://target.test/users"),
        "usage_evidence": [{"kind": "client_source"}],
    }}
    assert repaired_usage_items(original, {"items": [new]}, ("old",)) == {"old": "new"}
    assert repaired_usage_items(original, {"items": []}, ("old",)) == {}
    assert repaired_usage_items(original, {"items": [new, deepcopy(new)]}, ("old",)) == {}
    new["attributes"]["usage_evidence"] = []
    assert repaired_usage_items(original, {"items": [new]}, ("old",)) == {}


def test_usage_grouping_is_independent_of_endpoint_path():
    from modules.tools.http_request_usages import attach_usage
    from modules.tools.memory import _coverage_route_groups

    manifest = {"items": [], "unassessed_gaps": []}
    for method in ("GET", "PUT"):
        attach_usage(
            manifest,
            request_usage(method, "https://target.test/api/file?path=x"),
            target="https://target.test",
            target_id="target-1",
            evidence={"kind": "client_source"},
        )
    groups = _coverage_route_groups(manifest, prompt_token_limit=48_000)
    assert len(groups) == 2
    assert all(len(group[3]) == 1 for group in groups)


def test_coverage_reuse_maps_unchanged_usages_across_snapshot_revisions(monkeypatch):
    from types import SimpleNamespace

    from modules.tools import memory

    item = {"id": "new", "target_id": "target-1", "kind": "endpoint", "attributes": {"semantic_key": "usage-A"}}
    task = SimpleNamespace(
        phase=3,
        status="done",
        task_uid="old-task",
        recovery_context={"coverage_family": "baseline"},
        acceptance=SimpleNamespace(
            mode="coverage", basis=SimpleNamespace(snapshot_hash="old-hash", source_refs=("artifact:old.json",))
        ),
    )
    result = SimpleNamespace(coverage=[SimpleNamespace(item_id="old")])
    store = SimpleNamespace(list_task_acceptance_results=lambda _: [result])
    monkeypatch.setattr(memory, "_get_database_store", lambda: store)
    monkeypatch.setattr(memory, "_load_inventory_manifest", lambda _: ({"items": [{**item, "id": "old"}]}, "old-hash"))
    assert memory._completed_coverage_item_ids([task], "new-hash", 3, "baseline", {"items": [item]}) == {"new"}
    assert memory._completed_coverage_item_ids([task], "new-hash", 3, "other", {"items": [item]}) == set()
    assert memory._completed_coverage_item_ids([task], "new-hash", 3, "baseline") == set()


def test_typed_discovery_candidate_cannot_be_replayed():
    with pytest.raises(ValueError, match="Discovery candidate"):
        controller_usage_input({"http_subject_kind": "discovery_candidate"})
    assert controller_usage_input({"http_subject_kind": "navigation"}) is None


def test_spa_inventory_preserves_navigation_and_parameter_candidates():
    from modules.tools.recon_inventory_manifest import attach_client_bundle_evidence

    manifest = {"items": [
        {"id": "route", "kind": "endpoint", "value": "https://target.test/marketplace"},
        {"id": "param", "kind": "parameter", "value": "filter"},
    ]}
    attach_client_bundle_evidence(manifest, {
        "target": "https://target.test/", "spa_routes": ["/marketplace"],
        "analysis_artifact": "artifact:artifacts/bundle.json",
    })
    assert len(manifest["items"]) == 2
    assert manifest["items"][0]["attributes"]["http_subject_kind"] == "navigation"
    assert manifest["items"][1]["attributes"]["http_subject_kind"] == "discovery_candidate"


def test_navigation_baseline_prompt_cannot_claim_application_operation():
    from modules.operation_plugins.web.request_usage import baseline_prompt_scope

    scope = baseline_prompt_scope({"phase_task_contract": {
        "module": "web", "workstream": "unauthenticated_baseline",
    }, "http_execution_kind": "navigation"})
    assert "GET accessibility" in scope
    assert "not application operation success" in scope

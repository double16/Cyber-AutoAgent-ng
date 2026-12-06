"""Controller execution must never degrade a discovered usage into a guessed bare request."""

import pytest

from modules.operation_plugins.web.request_usage import controller_usage_input
from modules.tools.http_request_usages import literal, request_usage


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

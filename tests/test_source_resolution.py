"""Module boundaries preserve shared source-resolution guidance."""

import pytest

from modules.operation_plugins.web.source_resolution import source_resolution_policy


@pytest.mark.parametrize("module", ["web", "web_recon", "network", ""])
def test_source_resolution_policy_scope(module):
    policy = source_resolution_policy(module)
    if module in {"web", "web_recon"}:
        assert "rendered anchor, navigation handler, or request call" in policy
        assert "concrete caller argument" in policy
        assert "exact subject/target" in policy
        assert "execution, successful behavior and authorization" in policy
    else:
        assert policy == ""


@pytest.mark.parametrize("scenario", ["anchor", "unused", "ambiguous", "caller", "unresolved", "placeholder"])
def test_source_publication_scenarios_preserve_provenance(scenario):
    """Replay authored resolution outcomes; semantic source judgment remains agent-owned."""
    from types import SimpleNamespace

    from modules.operation_plugins.web.review_facts import review_facts, validate_publication

    sources = {
        "anchor": 'const links=[{url:"/jump?destination=/help"}]; links.map(x => <a href={x.url}/>);',
        "unused": 'const candidate="/jump?destination=/help";',
        "ambiguous": 'navigate(configuration.destination);',
        "caller": 'function jump(x){return get(`/jump?destination=${x}`)}; jump("/help");',
        "unresolved": 'function jump(x){return get(`/jump?destination=${x}`)};',
        "placeholder": 'function jump(x){return get(`/jump?destination=${x}`)};',
    }
    resolved = scenario in {"anchor", "caller"}
    source = sources[scenario]
    subjects = ["endpoint", "parameter"]
    items = [{"id": subject, "target_id": "target-1", "kind": "endpoint", "value": "https://site.test/jump",
              "attributes": {
                  "source_subject_ids": [subject],
                  "usage_evidence": [{"kind": "client_source", "source_artifact": "artifact:client.jsx",
                                      "source_location": {"start_line": 1, "end_line": 1}}],
                  "input_binding_evidence": ["artifact:client.jsx"],
                  "interaction": {"operations": ["GET"], "operation_provenance": "inferred"},
                  "request_usage": {"method": "GET", "url": "https://site.test/jump", "headers": [],
                                    "body": {"state": "absent"}, "parameters": [
                                        {"name": "destination", "location": "query",
                                         "value": {"state": "literal", "value": "/help"}}]},
              }} for subject in subjects] if resolved else []
    publication = {"items": items, "unassessed_gaps": [] if resolved else [
        {"item_id": subject, "target_id": "target-1", "reason": f"Unresolved {scenario}: {source}"}
        for subject in subjects
    ]}
    task = SimpleNamespace(acceptance=SimpleNamespace(basis=SimpleNamespace(procedure=None), criteria=[]),
                           recovery_context={"inventory_resolution": True, "inventory_assignment": [
        {"item_id": subject, "target_id": "target-1"} for subject in subjects
    ]})
    def loader(_):
        return publication, "publication-digest"
    validate_publication(task, ["artifact:publication.json"], loader)
    facts = review_facts(task, [], loader, [SimpleNamespace(
        status="satisfied", evidence_refs=["artifact:publication.json"])])
    assert "publication-digest" in facts
    assert all(item["attributes"]["interaction"]["operation_provenance"] == "inferred" for item in items)
    assert len(publication["items"] or publication["unassessed_gaps"]) == 2
    assert "__CLIENT_DYNAMIC__" not in source

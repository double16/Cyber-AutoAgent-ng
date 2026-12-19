"""Discovery coverage must not turn incomplete declarations into application requests."""

from copy import deepcopy
from dataclasses import replace

import pytest

from modules.operation_plugins.web.inventory_assignment import (
    assign_inventory_tasks,
    assignment_guidance,
    classify_subject,
    execution_usage,
)
from modules.tools.http_request_usages import request_usage
from modules.tools.memory import (
    AcceptanceBasis,
    AcceptanceContract,
    AcceptanceCriterion,
    EvidenceRequirement,
    ExecutionRequirement,
    Task,
)


def subject(identifier, kind="endpoint", **attributes):
    return {"id": identifier, "kind": kind, "value": "https://target.test/marketplace",
            "target_id": "target-1", "attributes": attributes}


def template(items, workstream="unauthenticated_baseline", module="web"):
    return Task(task_uid="template", title="Coverage", objective="Assess assigned application requests",
                phase=3, status="pending", target_scope="subset", target_ids=["target-1"],
                acceptance=AcceptanceContract(mode="coverage", basis=AcceptanceBasis(
                    kind="snapshot", description="Frozen subjects", source_refs=("artifact:artifacts/inventory.json",),
                    snapshot_hash="digest", item_ids=tuple(item["id"] for item in items),
                ), criteria=(AcceptanceCriterion(
                    id="criterion", description="Assess assigned requests", evidence_requirements=(EvidenceRequirement(kind="artifact"),), execution_requirements=tuple(
                        ExecutionRequirement(id=f"execute-{item['id']}", description="Execute frozen subject",
                                             subject_ref="target:target-1", capabilities=("request",),
                                             item_ids=(item["id"],)) for item in items
                    ),
                ),)), recovery_context={"phase_task_contract": {
                    "module": module, "workstream": workstream, "execution_owner": "executor",
                }, "authentication_requirement": {"comparison": "account", "roles": []}})


def loader(items):
    return lambda _: ({"items": items}, "digest")


def test_subject_classification_and_navigation_execution_are_independent():
    route = subject("route", http_subject_kind="navigation")
    assert classify_subject(route)["kind"] == "navigation"
    assert execution_usage(route) is None
    assert execution_usage(route, navigation=True) == request_usage("GET", route["value"])
    assert execution_usage(subject("candidate"), navigation=True) is None
    assert classify_subject(subject("parameter", "parameter"))["reason"] == "missing_request_contract"
    literal = subject("usage", request_usage=request_usage("POST", route["value"]))
    assert classify_subject(literal)["reason"] == "declared_request_combination"
    assert execution_usage(literal) == literal["attributes"]["request_usage"]
    dynamic = subject("dynamic", request_usage=request_usage("GET", route["value"] + "?id=__CLIENT_DYNAMIC__"))
    assert classify_subject(dynamic)["reason"] == "input_resolution_required"
    conflict = subject("conflict", request_usage=request_usage("GET", "https://target.test/{id}"))
    assert classify_subject(conflict)["reason"] == "inconsistent_request_contract"


@pytest.mark.parametrize("workstream", ["unauthenticated_baseline", "authenticated_credential_coverage"])
def test_navigation_keeps_accessibility_and_parameters_get_scoped_mapping(workstream):
    items = [subject("route", http_subject_kind="navigation"),
             subject("parameter", "parameter", endpoint_id="route", http_subject_kind="discovery_candidate")]
    task = template(items, workstream)
    before = deepcopy(task.to_dict())
    navigation, mapping = assign_inventory_tasks([task], [], loader(items))
    assert navigation.acceptance.basis.item_ids == ("route",)
    assert navigation.acceptance.criteria[0].execution_requirements[0].item_ids == ("route",)
    assert len(navigation.acceptance.criteria[0].execution_requirements) == 1
    assert navigation.recovery_context["http_execution_kind"] == "navigation"
    assert "accessibility" in navigation.objective
    assert mapping.acceptance.basis.procedure.methods == ("analyze",)
    assert mapping.acceptance.basis.procedure.output_kind == "inventory_manifest"
    assert mapping.recovery_context["authentication_requirement"]["comparison"] == "none"
    assert mapping.recovery_context["inventory_resolution"] is True
    assert mapping.recovery_context["inventory_assignment"][0]["item_id"] == "parameter"
    assert task.to_dict() == before
    # Repeated workstreams cannot duplicate the same source-resolution task.
    repeated = assign_inventory_tasks([task, task], [], loader(items))
    assert len(repeated) == 2
    assert len({item.task_uid for item in repeated}) == 2
    assert len(assign_inventory_tasks([task], [mapping], loader(items))) == 1


def test_navigation_is_not_admitted_to_authorization_comparisons():
    items = [subject("route", http_subject_kind="navigation")]
    mapped = assign_inventory_tasks([template(items, "authorization_comparison")], [], loader(items))
    assert len(mapped) == 1
    assert mapped[0].recovery_context["phase_task_contract"]["workstream"] == "request_contract_mapping"
    assert mapped[0].acceptance.basis.kind == "procedure"


def test_canonical_usages_keep_their_methods_and_authentication_requirements():
    items = [subject("write", request_usage=request_usage("POST", "https://target.test/api/resource"))]
    task = template(items, "authorization_comparison")
    assigned = assign_inventory_tasks([task], [], loader(items))[0]
    assert assigned.recovery_context["http_execution_kind"] == "request_usage"
    assert assigned.recovery_context["authentication_requirement"] == task.recovery_context["authentication_requirement"]
    assert assigned.acceptance.criteria == task.acceptance.criteria
    assert assigned.objective == task.objective


def test_mixed_navigation_and_api_batch_is_split_before_auth_and_persistence():
    items = [subject("route", http_subject_kind="navigation"),
             subject("write", request_usage=request_usage("POST", "https://target.test/api"))]
    assigned = assign_inventory_tasks([template(items)], [], loader(items))
    assert len(assigned) == 2
    by_kind = {task.recovery_context["http_execution_kind"]: task for task in assigned}
    assert by_kind["navigation"].acceptance.basis.item_ids == ("route",)
    assert by_kind["request_usage"].acceptance.basis.item_ids == ("write",)
    assert by_kind["navigation"].auth_context == by_kind["request_usage"].auth_context == {}
    assert by_kind["navigation"].task_uid != by_kind["request_usage"].task_uid


@pytest.mark.parametrize("status", ["partial_failure", "blocked", "superseded"])
def test_failed_or_superseded_discovery_remains_retryable_with_bounded_identity(status):
    items = [subject("candidate", implementation_refs=["artifact:app.js"])]
    task = template(items)
    original = assign_inventory_tasks([task], [], loader(items))[0]
    failed = replace(original, status=status)
    replacement = assign_inventory_tasks([task], [failed], loader(items))[0]
    assert replacement.task_uid != original.task_uid
    assert replacement.replacement_of == original.task_uid
    assert replacement.recovery_context["inventory_retry_of"] == original.task_uid
    second = assign_inventory_tasks([task], [failed], loader(items))[0]
    second_failed = replace(second, status="blocked")
    exhausted = assign_inventory_tasks([task], [failed, replacement, second_failed], loader(items))
    assert exhausted == []


@pytest.mark.parametrize("manifest,expected", [
    ({"items": [{"id": "candidate"}], "unassessed_gaps": []}, False),
    ({"items": [], "unassessed_gaps": ["candidate unresolved"]}, False),
    ({"items": [], "unassessed_gaps": []}, False),
])
def test_discovery_completion_requires_satisfied_acceptance_and_preserved_subject(monkeypatch, manifest, expected):
    from types import SimpleNamespace

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = object.__new__(MultiAgentWorkflowController)
    controller.state = SimpleNamespace(list_task_acceptance_results=lambda _: [
        SimpleNamespace(status="satisfied", evidence_refs=["artifact:manifest.json"])
    ])
    monkeypatch.setattr(controller, "_load_controller_inventory_manifest", lambda *_: (manifest, "digest"))
    task = SimpleNamespace(task_uid="mapping", recovery_context={"inventory_resolution": True,
        "inventory_assignment": [{"item_id": "candidate"}]})
    result = controller._inventory_discovery_completion(None, task, "done")
    assert bool(result) is expected
    if expected:
        assert result["validated"] is True
    assert controller._inventory_discovery_completion(None, task, "blocked") is None


def test_exhausted_mapping_recovery_retains_explicit_unresolved_gap():
    from types import SimpleNamespace

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = object.__new__(MultiAgentWorkflowController)
    task = SimpleNamespace(recovery_context={"inventory_resolution": True, "inventory_retry_attempt": 2,
        "inventory_assignment": [{"item_id": "candidate"}]})
    assert controller._inventory_discovery_completion(None, task, "blocked") == {
        "validated": False,
        "unresolved_gaps": [{"item_id": "candidate", "target_id": None, "reason": "bounded_discovery_recovery_exhausted"}],
    }


@pytest.mark.parametrize("module,workstream", [("network", "unauthenticated_baseline"), ("web", "other")])
def test_other_modules_and_workstreams_do_not_load_web_inventory(module, workstream):
    task = template([subject("route")], workstream, module)
    assert assign_inventory_tasks([task], [], None) == [task]


def test_changed_snapshot_is_rejected_before_assignment():
    task = template([subject("route")])
    task = replace(task, acceptance=replace(task.acceptance, manifest_hash="", basis=replace(task.acceptance.basis, snapshot_hash="old")))
    with pytest.raises(ValueError, match="snapshot changed"):
        assign_inventory_tasks([task], [], loader([subject("route")]))


def test_assignment_diagnostics_are_compact_and_not_full_inventory_payloads():
    assert assignment_guidance({}) == ""
    context = {"inventory_assignment": [
        {"item_id": "route", "kind": "navigation", "reason": "declared_navigation_surface"},
        {"item_id": "param", "kind": "discovery_candidate", "reason": "missing_request_contract"},
    ]}
    rendered = assignment_guidance(context)
    assert rendered.startswith("inventory_subjects[2]{item_id,kind,reason}:")
    assert "route,navigation,declared_navigation_surface" in rendered
    assert "param,discovery_candidate,missing_request_contract" in rendered


def test_equivalent_snapshot_does_not_repeat_discovery_but_new_usages_remain_eligible():
    from modules.operation_plugins.web.inventory_assignment import (
        discovery_subject_state,
        investigated_discovery_ids,
    )

    items = [subject("candidate", implementation_refs=["artifact:artifacts/app.js"])]
    mapping = assign_inventory_tasks([template(items)], [], loader(items))[0]
    changed_items = deepcopy(items)
    changed_items[0]["id"] = "republished-candidate"
    new_template = template(changed_items)
    assert assign_inventory_tasks([new_template], [mapping], loader(changed_items)) == []
    assert investigated_discovery_ids({"items": changed_items}, [mapping], 3) == set()
    completed = replace(mapping, status="done", recovery_context={**mapping.recovery_context,
                                                                   "inventory_completion": {"validated": True, "subject_outcomes": [{"item_id": "candidate"}]}})
    assert assign_inventory_tasks([new_template], [completed], loader(changed_items)) == []
    assert investigated_discovery_ids({"items": changed_items}, [completed], 3) == {"republished-candidate"}
    key = mapping.recovery_context["inventory_assignment"][0]["subject_key"]
    assert discovery_subject_state(key, [mapping], 3) == "active_assignment"
    assert discovery_subject_state(key, [replace(mapping, status="blocked")], 3) == "retryable_failure"
    exhausted = replace(mapping, status="blocked", recovery_context={**mapping.recovery_context,
        "inventory_completion": {"validated": False, "unresolved_gaps": [{"item_id": "candidate"}]}})
    assert discovery_subject_state(key, [exhausted], 3) == "exhausted_recovery"
    assert discovery_subject_state(key, [completed], 3) == "completed_investigation"
    assert investigated_discovery_ids({"items": changed_items}, [mapping], 4) == set()
    changed_items[0]["attributes"]["request_usage"] = request_usage("GET", "https://target.test/api/actual")
    assert investigated_discovery_ids({"items": changed_items}, [mapping], 3) == set()
    assert len(assign_inventory_tasks([new_template], [mapping], loader(changed_items))) == 1
    changed_items[0]["attributes"] = {"implementation_refs": ["artifact:artifacts/new-role.js"]}
    assert len(assign_inventory_tasks([new_template], [mapping], loader(changed_items))) == 1


def test_workstreams_have_distinct_partition_identities():
    items = [subject("usage", request_usage=request_usage("POST", "https://target.test/marketplace"))]
    assigned = assign_inventory_tasks([template(items), template(items, "authenticated_credential_coverage")], [], loader(items))
    assert len(assigned) == 2
    assert len({task.task_uid for task in assigned}) == 2


def test_completion_adapter_requires_target_and_usable_correlated_usage():
    from modules.operation_plugins.web.inventory_assignment import discovery_outcomes
    rows = [{"item_id": "candidate", "target_id": "target-1"}]
    gap = {"item_id": "candidate", "target_id": "target-1", "reason": "missing source"}
    assert discovery_outcomes({"items": [], "unassessed_gaps": [gap]}, rows)
    assert discovery_outcomes({"items": [], "unassessed_gaps": [{**gap, "target_id": "other"}]}, rows) is None
    item = subject("resolved", source_subject_ids=["candidate"], usage_evidence=[{"source_artifact": "artifact:source"}], request_usage=request_usage("POST", "https://target.test/marketplace"))
    assert discovery_outcomes({"items": [item]}, rows)[0]["outcome"] == "resolved"
    item["attributes"].pop("usage_evidence")
    assert discovery_outcomes({"items": [item]}, rows) is None


def test_sequential_unvalidated_completion_exhausts_two_replacements():
    from modules.operation_plugins.web.inventory_assignment import discovery_exhaustion, discovery_subject_state
    items = [subject("candidate")]
    existing = []
    for attempt in range(3):
        task = assign_inventory_tasks([template(items)], existing, loader(items))[0]
        assert task.recovery_context["inventory_retry_attempt"] == attempt
        if existing:
            assert task.replacement_of == existing[-1].task_uid
        context = dict(task.recovery_context)
        completion = discovery_exhaustion(task)
        if completion:
            context["inventory_completion"] = completion
        existing.append(replace(task, status="done", recovery_context=context))
    assert assign_inventory_tasks([template(items)], existing, loader(items)) == []
    key = task.recovery_context["inventory_assignment"][0]["subject_key"]
    assert discovery_subject_state(key, existing, 3) == "exhausted_recovery"


def test_equivalent_legacy_partition_is_not_duplicated():
    items = [subject("usage", request_usage=request_usage("POST", "https://target.test/marketplace"))]
    original = template(items)
    assigned = assign_inventory_tasks([original], [], loader(items))[0]
    legacy = replace(assigned, task_uid="legacy-identity")
    assert assign_inventory_tasks([original], [legacy], loader(items)) == []


def test_discovery_gap_requires_exact_target_and_reason():
    from modules.operation_plugins.web.inventory_assignment import discovery_outcomes

    assignments = [{"item_id": "subject", "target_id": "target-1"}]
    gap = {"item_id": "subject", "target_id": "target-1", "reason": "Missing binding"}
    assert discovery_outcomes({"unassessed_gaps": [gap]}, assignments)[0]["outcome"] == "unresolved"
    for changes in ({"target_id": None}, {"target_id": "other"}, {"reason": " "}, {"item_id": "other"}):
        assert discovery_outcomes({"unassessed_gaps": [{**gap, **changes}]}, assignments) is None


def test_discovery_review_reports_mixed_outcomes_without_accepting_missing_subject():
    from modules.operation_plugins.web.inventory_assignment import discovery_review

    usage = subject("resolved", source_subject_ids=["source"],
        usage_evidence=[{"source_artifact": "artifact:source"}],
        request_usage=request_usage("GET", "https://target.test/resource"))
    assignments = [{"item_id": name, "target_id": "target-1"} for name in ("source", "gap", "missing")]
    doc = {"items": [usage], "unassessed_gaps": ["legacy gap", {
        "item_id": "gap", "target_id": "target-1", "reason": "Unavailable input"}]}
    review = discovery_review(doc, assignments)
    assert review["validated"] is False
    assert [row["outcome"] for row in review["subject_outcomes"]] == ["resolved", "unresolved"]
    assert [row["item_id"] for row in review["errors"]] == ["missing"]
    usage["attributes"]["source_subject_ids"] = "source"
    assert discovery_review(doc, assignments)["errors"][0]["item_id"] == "source"
    assert discovery_review({}, [])["validated"] is False


def test_malformed_linked_request_returns_repair_diagnostics():
    from modules.operation_plugins.web.inventory_assignment import discovery_review

    usage = request_usage("GET", "https://target.test/resource")
    usage["headers"] = {"accept": "<required>"}
    item = subject("resolved", source_subject_ids=["source"], request_usage=usage,
                   usage_evidence=[{"source_artifact": "artifact:source"}])
    review = discovery_review({"items": [item]}, [{"item_id": "source", "target_id": "target-1"}])
    assert review["validated"] is False
    assert "headers must be a list" in review["errors"][0]["reason"]
    assert classify_subject(item)["kind"] == "discovery_candidate"


def test_contradictory_declaration_with_gap_remains_unresolved():
    from modules.operation_plugins.web.inventory_assignment import discovery_review

    item = subject("source", source_subject_ids=["source"],
                   request_usage=request_usage("GET", "https://target.test/{email}"),
                   usage_evidence=[{"source_artifact": "artifact:source"}])
    assignment = [{"item_id": "source", "target_id": "target-1"}]
    manifest = {"items": [item]}
    assert not discovery_review(manifest, assignment)["validated"]
    manifest["unassessed_gaps"] = [{"item_id": "source", "target_id": "target-1",
                                     "reason": "Undeclared path input in source contract"}]
    review = discovery_review(manifest, assignment)
    assert review["validated"]
    assert review["subject_outcomes"][0]["outcome"] == "unresolved"
    assert classify_subject(item)["kind"] == "discovery_candidate"


@pytest.mark.parametrize("attributes,code,field", [
    ({}, "missing_subject_linkage", "attributes.source_subject_ids"),
    ({"source_subject_ids": "source"}, "missing_subject_linkage", "attributes.source_subject_ids"),
    ({"source_subject_ids": None}, "missing_subject_linkage", "attributes.source_subject_ids"),
    ({"source_subject_ids": ["source"]}, "missing_request_usage", "attributes.request_usage"),
    ({"source_subject_ids": ["source"],
      "request_usage": request_usage("GET", "https://target.test/resource")},
     "missing_usage_evidence", "attributes.usage_evidence"),
])
def test_discovery_diagnostics_name_missing_field(attributes, code, field):
    from modules.operation_plugins.web.inventory_assignment import discovery_review

    item = subject("source", **attributes)
    review = discovery_review({"items": [item]}, [{"item_id": "source", "target_id": "target-1"}])
    assert not review["validated"]
    assert review["errors"][0]["code"] == code
    assert review["errors"][0]["field"] == field
    assert field in review["errors"][0]["reason"]


@pytest.mark.parametrize("workstream", ["unauthenticated_baseline", "authenticated_credential_coverage",
                                       "authorization_comparison"])
@pytest.mark.parametrize("input_kind", ["query", "header", "body", "path"])
def test_unresolved_inputs_get_resolution_before_execution(workstream, input_kind):
    from modules.tools.http_request_usages import symbolic

    kwargs = {}
    url = "https://target.test/resource"
    if input_kind == "body":
        kwargs["body"] = {"state": "schema", "media_type": "application/json", "schema": {"type": "object"}}
    elif input_kind == "path":
        url += "/__CLIENT_DYNAMIC__"
    else:
        kwargs["headers" if input_kind == "header" else "parameters"] = [
            {"location": input_kind, "name": "input", "value": symbolic("source")},
        ]
    items = [subject("usage", request_usage=request_usage("POST", url, **kwargs))]
    original = template(items, workstream)
    before = deepcopy(original.to_dict())
    assigned = assign_inventory_tasks([original], [], loader(items))
    assert len(assigned) == 1
    resolution = assigned[0]
    assert resolution.recovery_context["inventory_resolution"]
    assert resolution.recovery_context["inventory_assignment"][0]["resolution_purpose"] == "request_inputs"
    assert resolution.auth_context == {}
    assert not resolution.acceptance.criteria[0].execution_requirements
    assert "execution and authorization remain unassessed" in resolution.objective
    assert original.to_dict() == before
    assert assign_inventory_tasks([original], [resolution], loader(items)) == []


def test_input_gap_deduplicates_across_workstreams_and_new_evidence_reopens_resolution():
    from modules.operation_plugins.web.inventory_assignment import discovery_outcomes, investigated_discovery_ids

    items = [subject("usage", request_usage=request_usage("GET", "https://target.test/resource?id=__CLIENT_DYNAMIC__"))]
    tasks = [template(items), template(items, "authorization_comparison")]
    assigned = assign_inventory_tasks(tasks, [], loader(items))
    assert len(assigned) == 1
    resolution = assigned[0]
    rows = resolution.recovery_context["inventory_assignment"]
    gap = {"item_id": "usage", "target_id": "target-1", "reason": "No owned fixture in scoped evidence"}
    outcomes = discovery_outcomes({"items": items, "unassessed_gaps": [gap]}, rows)
    assert outcomes[0]["outcome"] == "unresolved"
    done = replace(resolution, status="done", recovery_context={**resolution.recovery_context,
        "inventory_completion": {"validated": True, "subject_outcomes": outcomes}})
    assert assign_inventory_tasks(tasks, [done], loader(items)) == []
    assert investigated_discovery_ids({"items": items}, [done], 3) == {"usage"}
    items[0]["attributes"]["usage_evidence"] = [{"source_artifact": "artifact:new-fixture"}]
    assert len(assign_inventory_tasks(tasks, [done], loader(items))) == 1


@pytest.mark.parametrize("defect", [None, "symbolic", "no_binding_evidence", "invalid_binding_evidence",
                                   "changed_method", "changed_literal", "wrong_target", "unknown_purpose"])
def test_resolved_inputs_require_original_contract_and_binding_provenance(defect):
    from modules.operation_plugins.web.inventory_assignment import discovery_review

    source = subject("source", request_usage=request_usage("GET", "https://target.test/resource?id=__CLIENT_DYNAMIC__",
        headers=[{"location": "header", "name": "Accept", "value": {"state": "literal", "value": "text/plain"}}]))
    resolution = assign_inventory_tasks([template([source])], [], loader([source]))[0]
    rows = resolution.recovery_context["inventory_assignment"]
    usage = request_usage("GET", "https://target.test/resource?id=owned-id",
        headers=[{"location": "header", "name": "Accept", "value": {"state": "literal", "value": "text/plain"}}])
    result = subject("resolved", request_usage=usage, source_subject_ids=["source"],
        usage_evidence=[{"source_artifact": "artifact:source"}], input_binding_evidence=["artifact:owned-fixture"])
    if defect == "symbolic":
        result["attributes"]["request_usage"] = source["attributes"]["request_usage"]
    elif defect == "no_binding_evidence":
        result["attributes"].pop("input_binding_evidence")
    elif defect == "invalid_binding_evidence":
        result["attributes"]["input_binding_evidence"] = ["invented prose"]
    elif defect == "changed_method":
        usage["method"] = "POST"
    elif defect == "changed_literal":
        usage["headers"][0]["value"]["value"] = "application/json"
    elif defect == "wrong_target":
        result["target_id"] = "other"
    elif defect == "unknown_purpose":
        rows[0]["resolution_purpose"] = "guess"
        with pytest.raises(ValueError):
            discovery_review({"items": [result]}, rows)
        return
    review = discovery_review({"items": [source, result]}, rows)
    assert review["validated"] is (defect is None)
    diagnostic = {
        "symbolic": "unresolved_request_inputs", "no_binding_evidence": "missing_binding_evidence",
        "invalid_binding_evidence": "missing_binding_evidence", "changed_method": "request_contract_mismatch",
        "changed_literal": "request_contract_mismatch",
    }.get(defect)
    if diagnostic:
        assert review["errors"][0]["code"] == diagnostic
    if defect is None:
        assert review["subject_outcomes"][0]["usage_item_ids"] == ["resolved"]
        done = replace(resolution, status="done", recovery_context={**resolution.recovery_context,
            "inventory_completion": review})
        executable = assign_inventory_tasks([template([source, result])], [done], loader([source, result]))
        assert len(executable) == 1
        assert executable[0].acceptance.basis.item_ids == ("resolved",)
        assert executable[0].acceptance.criteria[0].execution_requirements


def test_invalid_evidence_metadata_requires_resolution_without_execution():
    from modules.operation_plugins.web.inventory_assignment import classify_subject, execution_usage, needs_resolution

    item = {"kind": "endpoint", "value": "http://example.test/", "attributes": {
        "request_usage": {"method": "GET", "url": "http://example.test/"},
        "input_binding_evidence": ["artifact:source.json", {"evidence": "invalid"}],
    }}
    assert classify_subject(item)["reason"] == "invalid_evidence_metadata"
    assert needs_resolution(item)
    assert execution_usage(item) is None


@pytest.mark.parametrize("completed,gaps", [(False, False), (True, False), (False, True)])
def test_reset_history_does_not_suppress_fresh_resolution(completed, gaps):
    from modules.operation_plugins.web.inventory_assignment import discovery_subject_state

    items = [subject("candidate")]
    original = assign_inventory_tasks([template(items)], [], loader(items))[0]
    archived = replace(original, status="replanned", recovery_context={
        **original.recovery_context, "inventory_retry_attempt": 2,
        "inventory_completion": {
            "subject_outcomes": [{"item_id": "candidate"}] if completed else [],
            "unresolved_gaps": [{"item_id": "candidate"}] if gaps else [],
        },
    })
    key = original.recovery_context["inventory_assignment"][0]["subject_key"]
    assert discovery_subject_state(key, [archived], 3) == "unassigned"
    fresh = assign_inventory_tasks([template(items)], [archived], loader(items))
    assert len(fresh) == 1
    assert fresh[0].task_uid == original.task_uid + ":reset:1"
    assert fresh[0].replacement_of is None


def test_reset_history_does_not_suppress_runnable_partition():
    items = [subject("usage", request_usage=request_usage("GET", "https://target.test/api"))]
    original = assign_inventory_tasks([template(items)], [], loader(items))[0]
    assert assign_inventory_tasks([template(items)], [original], loader(items)) == []
    fresh = assign_inventory_tasks([template(items)], [replace(original, status="replanned")], loader(items))
    assert len(fresh) == 1
    assert fresh[0].task_uid == original.task_uid + ":reset:1"


def test_reset_assignment_ids_preserve_multiple_archives_and_current_deduplication():
    items = [subject("candidate")]
    original = assign_inventory_tasks([template(items)], [], loader(items))[0]
    archive = replace(original, status="replanned")
    first = assign_inventory_tasks([template(items)], [archive], loader(items))[0]
    assert assign_inventory_tasks([template(items)], [archive, first], loader(items)) == []
    second = assign_inventory_tasks(
        [template(items)], [archive, replace(first, status="replanned")], loader(items),
    )[0]
    assert second.task_uid == original.task_uid + ":reset:2"
    assert archive.status == "replanned"


@pytest.mark.parametrize("change", [None, "method", "target", "value"])
def test_equivalent_inventory_ids_preserve_request_identity(change):
    from copy import deepcopy

    from modules.operation_plugins.web.inventory_assignment import equivalent_inventory_ids

    original = {"id": "old", "target_id": "target-1", "kind": "endpoint", "value": "https://site.test/a",
                "attributes": {"request_usage": {"id": "usage-old", "method": "GET", "url": "/a"}}}
    updated = deepcopy(original)
    updated["id"] = "new"
    updated["attributes"]["request_usage"]["id"] = "usage-new"
    if change == "method":
        updated["attributes"]["request_usage"]["method"] = "POST"
    elif change == "target":
        updated["target_id"] = "target-2"
    elif change == "value":
        updated["value"] = "https://site.test/b"
    assert equivalent_inventory_ids({"items": [updated]}, {"items": [original]}) == {
        "old": {"new"} if change is None else set(),
    }


@pytest.mark.parametrize("module,mode,supplemental,uncovered,expected", [
    ("web", "snapshot_dependent", True, True, True),
    ("web_recon", "snapshot_dependent", True, True, True),
    ("web", "snapshot_dependent", True, False, False),
    ("web", "snapshot_dependent", False, True, False),
    ("web", "hypothesis_dependent", True, True, False),
    ("network", "snapshot_dependent", True, True, False),
])
def test_supplemental_mapping_completion_gate(module, mode, supplemental, uncovered, expected):
    from types import SimpleNamespace

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(system_prompt="instructions")
    controller.state = SimpleNamespace(list_tasks=lambda **_: [SimpleNamespace(
        status="done", recovery_context={"supplemental_inventory": {"role": "user"}} if supplemental else {},
    )])
    controller._phase_task_contract = lambda _: SimpleNamespace(module=module, mapping_workstreams=["mapping"])
    controller._remove_tool_guide_from_prompt = lambda value: value
    controller._task_creation_batches = lambda *args: [SimpleNamespace(item_ids={"new"} if uncovered else set())]
    phase = SimpleNamespace(id=3, task_creation_mode=mode)
    assert controller._supplemental_mapping_unassigned(SimpleNamespace(), phase) is expected

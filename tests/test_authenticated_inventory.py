"""Incremental mapping follows validated role contexts and preserves completed discovery."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from modules.operation_plugins.web.authenticated_inventory import supplemental_mapping_tasks as _tasks


def supplemental_mapping_tasks(*args):
    return _tasks(*args, targets=(SimpleNamespace(target_id="target-1", value="https://target.test"),))



def source(**context):
    return SimpleNamespace(phase=3, target_ids=["target-1"], recovery_context=context)


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_supplemental_discovery_requires_authenticated_crawl_and_separate_publication(module):
    task = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], module,
    )[0]
    assert task.acceptance.basis.procedure.methods == ("crawl", "request", "analyze")
    assert task.acceptance.basis.procedure.limits == {"max_items": 500}
    (crawl,) = task.acceptance.criteria
    assert crawl.id == "authenticated-crawl"
    assert crawl.execution_requirements[0].capabilities == ("crawl",)
    assert crawl.execution_requirements[0].subject_ref == "target:target-1"
    assert "Anonymous crawling or replay alone" in crawl.description
    assert "remains incomplete coverage" in crawl.description
    assert {r.kind for r in crawl.evidence_requirements} == {"durable_evidence", "inventory_manifest"}
    assert task.auth_context["mode"] == "authenticated"
    assert task.auth_context["credential_ids"] == ["A"]
    assert task.recovery_context["authentication_requirement"] == {"roles": ["user"], "comparison": "none"}
    assert "Do not submit forms or execute write operations" in task.objective

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    published = replace(task, evidence=["artifact:supplemental_inventory.json"])
    controller.state = SimpleNamespace(list_tasks=lambda: [published])
    state = controller._controller_execution_state(published)
    assert state["status"] == "incomplete"
    assert state["unresolved_requirement_ids"] == ["authenticated-crawl-execution"]
    executed = replace(published, recovery_context={
        **published.recovery_context,
        "execution_evidence_receipts": {"authenticated-crawl-execution": ["artifact:authenticated_crawl.json"]},
    })
    controller.state = SimpleNamespace(list_tasks=lambda: [executed])
    assert controller._controller_execution_state(executed)["status"] == "satisfied"


def test_new_role_context_creates_frozen_procedure_task_and_deduplicates_accounts():
    credentials = (
        {"credential_id": "A", "target": "https://target.test", "role": "user"},
        {"credential_id": "B", "target": "https://target.test", "role": "user"},
        {"credential_id": "C", "target": "https://target.test", "role": "admin"},
    )
    tasks = supplemental_mapping_tasks(source(), credentials, ("A", "B", "C"), [], "web")
    assert len(tasks) == 2
    assert all(t.acceptance.basis.procedure.output_kind == "inventory_manifest" for t in tasks)
    assert {tuple(t.auth_context["credential_ids"]) for t in tasks} == {("A",), ("C",)}
    assert supplemental_mapping_tasks(source(), credentials, ("A", "B", "C"), tasks, "web") == []
    assert supplemental_mapping_tasks(source(supplemental_inventory=True), credentials, ("A",), [], "web") == []
    assert supplemental_mapping_tasks(source(), credentials, (), [], "web") == []


def test_failed_mapping_can_retry_new_credential_without_erasing_old_gap():
    old = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test"},), ("A",), [], "web"
    )[0]
    old = replace(old, status="partial_failure")
    credentials = ({"credential_id": "B", "target": "https://target.test"},)
    fresh = supplemental_mapping_tasks(source(), credentials, ("B",), [old], "web")
    assert len(fresh) == 1
    assert fresh[0].task_uid != old.task_uid
    assert old.status == "partial_failure"
    assert (
        supplemental_mapping_tasks(
            source(), ({"credential_id": "A", "target": "https://target.test"},), ("A",), [old], "web"
        )
        == []
    )


@pytest.mark.parametrize("registered", [True, False])
def test_authentication_setup_records_role_gap_and_schedules_new_context(monkeypatch, registered):
    from modules.agents.multi_agent_workflow import (
        AuthenticationSetupResult,
        MultiAgentWorkflowController,
    )

    original = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "admin"},), ("A",), [], "web"
    )[0]
    original = replace(original, recovery_context={"authentication_requirement": {"roles": ["admin"]}})
    stored, patched = [], []
    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller._authentication_setup_results = {}
    controller.state = SimpleNamespace(
        patch_task=lambda *args, **kwargs: patched.append(kwargs),
        get_plan=lambda: SimpleNamespace(targets=(
            [SimpleNamespace(target_id="target-1", value="https://target.test")] if registered else []
        )),
        list_tasks=lambda: stored,
        store_task=lambda task: stored.append(task),
    )
    monkeypatch.setattr(controller, "_emit_workflow_event", lambda *_: None)
    monkeypatch.setattr(controller, "_log_workflow", lambda *_: None)
    controller._record_authentication_setup(original, AuthenticationSetupResult("unavailable", reason="no_credentials"))
    assert patched[-1]["recovery_context_updates"]["authentication_coverage_gap"]["roles"] == ["admin"]
    assert stored == []
    setup = SimpleNamespace(
        credentials=({"credential_id": "A", "target": "https://target.test", "role": "admin"},),
        targets=("https://target.test",),
        comparison="none",
    )
    controller._record_authentication_setup(original, AuthenticationSetupResult("established", ("A",)), setup)
    gap = patched[-1]["recovery_context_updates"]["authentication_coverage_gap"]
    assert (gap is None) == registered
    if not registered:
        assert "unresolved or ambiguous" in gap["reason"]
    assert len(stored) == int(registered)
    controller._record_authentication_setup(original, AuthenticationSetupResult("reused", ("A",)), setup)
    assert len(stored) == int(registered)


@pytest.mark.parametrize("targets", [(), (
    SimpleNamespace(target_id="target-1", value="https://target.test"),
    SimpleNamespace(target_id="target-1", value="https://target.test/"),
)])
def test_supplemental_target_resolution_rejects_missing_and_ambiguous(targets):
    with pytest.raises(ValueError, match="unresolved or ambiguous"):
        _tasks(source(), ({"credential_id": "A", "target": "https://target.test"},),
               ("A",), [], "web", targets)


@pytest.mark.parametrize("module", ("web", "web_recon"))
@pytest.mark.parametrize("url,expected", [("https://target.test/", True), ("https://other.test/", False)])
def test_generated_crawl_contract_matches_only_assigned_target(module, url, expected):
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    task = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], module,
    )[0]
    journal = ToolOutcomeJournal()
    journal.append(tool_use_id="crawl", tool_name="shell", success=True, correctable=False,
                   tool_input={"command": f"katana -u {url}"}, output="crawl completed")
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    requirement = task.acceptance.criteria[0].execution_requirements[0]
    assert MultiAgentWorkflowController._outcome_matches_execution_subject(
        plan, task, requirement.subject_ref, journal.entries()[0],
    ) is expected


@pytest.mark.parametrize("credential_target", ["https://target.test", "https://TARGET.test:443/", "https://target.test/app"])
def test_supplemental_target_resolution_uses_assigned_target_only(credential_target):
    targets = (
        SimpleNamespace(target_id="target-1", value="https://unrelated.test"),
        SimpleNamespace(target_id="target-2", value="https://target.test/"),
    )
    task = _tasks(
        SimpleNamespace(phase=3, target_ids=["target-1", "target-2"], recovery_context={}),
        ({"credential_id": "A", "target": credential_target},), ("A",), [], "web", targets,
    )[0]
    assert task.target_ids == ["target-2"]
    assert task.acceptance.basis.source_refs == ("target:target-2",)
    assert task.acceptance.criteria[0].execution_requirements[0].subject_ref == "target:target-2"


def test_supplemental_target_resolution_rejects_unassigned_target():
    with pytest.raises(ValueError, match="unresolved or ambiguous"):
        _tasks(source(), ({"credential_id": "A", "target": "https://target.test"},), ("A",), [], "web",
               (SimpleNamespace(target_id="target-2", value="https://target.test"),))


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_discovery_task_instructions_require_attributable_rich_crawl_evidence(module):
    task = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], module,
    )[0]
    assert "standalone commands" in task.objective
    assert "-jsonl" in task.objective
    assert "discovered URLs from requests actually executed" in task.objective
    assert "inspect output in a separate tool call" in task.objective


def _interactive_task(receipted=True, **context):
    from modules.operation_plugins.web.authenticated_inventory import interactive_mapping_tasks

    crawl = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], "web",
    )[0]
    task = interactive_mapping_tasks(
        crawl, {"schema_version": "client_bundle_inventory_v2", "spa_routes": ["/account"]},
        "artifact:artifacts/extraction.json", [],
    )[0]
    recovery = dict(task.recovery_context)
    if receipted:
        recovery["execution_evidence_receipts"] = {
            "interactive-discovery-execution": ["artifact:artifacts/inventory.json"]}
    recovery.update(context)
    return replace(task, recovery_context=recovery)


def _denial_manifest(**claim):
    base = {"status": 403, "identity": "A", "accessible_controls_remaining": False,
            "evidence_ref": "artifact:artifacts/denial.json"}
    base.update(claim)
    return {"items": [{"id": "surface", "kind": "endpoint", "value": "https://target.test/account",
                       "attributes": {"interactive_denial": base}}]}


def _denial_controller(task, monkeypatch, manifest=None, identity_current=True, manifests=None,
                       evidence_resolves=True):
    from types import SimpleNamespace

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller.state = SimpleNamespace(list_tasks=lambda: [task])
    by_ref = manifests or {}

    def load(_plan, reference):
        if reference in by_ref:
            return by_ref[reference], "digest"
        return manifest if manifest is not None else _denial_manifest(), "digest"

    monkeypatch.setattr(controller, "_load_controller_inventory_manifest", load)
    monkeypatch.setattr(controller, "_browser_identity_is_current_for_all_bound",
                        lambda *_a, **_k: identity_current)
    controller._execution_artifact_is_current_operation = lambda reference: evidence_resolves
    return controller


def _denial_acceptance(status="satisfied", disposition="observation", refs=None):
    from types import SimpleNamespace

    return [SimpleNamespace(status=status, disposition=disposition, evidence_refs=refs or [
        "artifact:artifacts/inventory.json", "artifact:artifacts/denial.json"])]


def _multi_claim_manifest(*claims):
    items = []
    for index, claim in enumerate(claims):
        base = {"status": 403, "identity": "A", "accessible_controls_remaining": False,
                "evidence_ref": "artifact:artifacts/denial.json"}
        base.update(claim)
        items.append({"id": f"surface-{index}", "kind": "endpoint", "value": "https://target.test/account",
                      "attributes": {"interactive_denial": base}})
    return {"items": items}


def _real_denial_manifest():
    return {"schema_version": 1, "items": [{
        "id": "surface", "target_id": "target-1", "kind": "endpoint", "value": "https://target.test/account",
        "attributes": {"interactive_denial": {
            "status": 403, "identity": "A", "accessible_controls_remaining": False,
            "evidence_ref": "artifact:artifacts/denial.json"}},
    }], "unassessed_gaps": []}


def _capture_document():
    return {"task_uid": "interactive", "request": {"method": "GET", "url": "https://target.test/account"},
            "response": {"status_code": 403, "body": "denied", "headers": {}, "body_complete": True},
            "authentication_context": {"credential_id": "A", "mode": "authenticated"}}


def _write_artifact(tmp_path, reference, content):
    import json

    path = tmp_path / reference.removeprefix("artifact:")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


def _write_artifact_bytes(tmp_path, reference, payload: bytes):
    path = tmp_path / reference.removeprefix("artifact:")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _real_gate_plan():
    return SimpleNamespace(targets=[
        SimpleNamespace(target_id="target-1", value="https://target.test", type="network"),
    ])


def _real_denial_controller(task, tmp_path, monkeypatch):
    """Controller backed by the real inventory loader against on-disk artifacts."""
    from modules.agents import multi_agent_workflow as workflow
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.tools import memory

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller.state = SimpleNamespace(list_tasks=lambda: [task])

    def no_active_plan():
        raise ValueError("no_active_plan")

    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(workflow, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", no_active_plan)
    monkeypatch.setattr(controller, "_browser_identity_is_current_for_all_bound", lambda *_a, **_k: True)
    return controller


def test_interactive_denial_gate_allows_verified_denial_without_controls(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch)
    assert controller._interactive_denial_gate(None, task, _denial_acceptance()) is None


def test_interactive_denial_gate_blocks_remaining_controls(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch,
                                    manifest=_denial_manifest(accessible_controls_remaining=True))
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "accessible controls" in reason


@pytest.mark.parametrize("identity_current", [False])
def test_interactive_denial_gate_blocks_unverified_identity(monkeypatch, identity_current):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch, identity_current=identity_current)
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "browser identity" in reason


def test_interactive_denial_gate_blocks_unexecuted_request(monkeypatch):
    task = _interactive_task(receipted=False)
    controller = _denial_controller(task, monkeypatch)
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "executed request" in reason


@pytest.mark.parametrize("context", [
    {"interactive_limit_evidence": "artifact:artifacts/interactive-limit.json"},
    {"execution_gaps": [{"requirement_id": "interactive-discovery-execution", "item_id": "x",
                         "identity": "A", "reason": "limit_exhausted", "explanation": "limit",
                         "evidence_ref": "artifact:artifacts/limit.json"}]},
])
def test_interactive_denial_gate_blocks_exploration_exhaustion(monkeypatch, context):
    task = _interactive_task(**context)
    controller = _denial_controller(task, monkeypatch)
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "exhausted" in reason


def test_interactive_denial_gate_blocks_non_observation_disposition(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch)
    reason = controller._interactive_denial_gate(
        None, task, _denial_acceptance(disposition="no_vulnerability"))
    assert reason and "authorization correctness" in reason


def test_interactive_denial_gate_blocks_uncited_denial_evidence(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch)
    reason = controller._interactive_denial_gate(
        None, task, _denial_acceptance(refs=["artifact:artifacts/inventory.json"]))
    assert reason and "not cited" in reason


def test_interactive_denial_gate_blocks_invalid_claim(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch, manifest=_denial_manifest(status=200))
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "structurally invalid" in reason


def test_interactive_denial_gate_ignores_tasks_without_claim_or_discovery(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch, manifest={"items": []})
    assert controller._interactive_denial_gate(None, task, _denial_acceptance()) is None
    plain = replace(task, recovery_context={k: v for k, v in task.recovery_context.items()
                                            if k != "interactive_discovery"})
    assert controller._interactive_denial_gate(None, plain, _denial_acceptance()) is None


@pytest.mark.parametrize("module", ["network"])
def test_interactive_denial_gate_ignores_non_web_modules(monkeypatch, module):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch)
    controller.runtime.config.module = module
    assert controller._interactive_denial_gate(None, task, _denial_acceptance()) is None


def test_interactive_denial_gate_blocks_without_bound_identity(monkeypatch):
    task = _interactive_task()
    task = replace(task, auth_context={"mode": "unauthenticated", "credential_ids": []})
    controller = _denial_controller(task, monkeypatch)
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "bound authenticated identity" in reason


@pytest.mark.parametrize("payload", [
    {"schema_version": 1, "items": "not-a-list", "unassessed_gaps": []},
    "{ not json",
])
def test_interactive_denial_gate_blocks_unloadable_cited_manifest(tmp_path, monkeypatch, payload):
    # Real loader: a schema-invalid or corrupt inventory manifest must still block.
    task = _interactive_task()
    _write_artifact(tmp_path, "artifact:artifacts/inventory.json", payload)
    _write_artifact(tmp_path, "artifact:artifacts/denial.json", _capture_document())
    controller = _real_denial_controller(task, tmp_path, monkeypatch)
    reason = controller._interactive_denial_gate(_real_gate_plan(), task, _denial_acceptance())
    assert reason and "could not be loaded" in reason


def test_interactive_denial_gate_blocks_missing_cited_manifest(tmp_path, monkeypatch):
    task = _interactive_task()
    _write_artifact(tmp_path, "artifact:artifacts/denial.json", _capture_document())
    controller = _real_denial_controller(task, tmp_path, monkeypatch)
    reason = controller._interactive_denial_gate(_real_gate_plan(), task, _denial_acceptance())
    assert reason and "could not be loaded" in reason


def test_interactive_denial_gate_real_loader_skips_capture_and_extraction_refs(tmp_path, monkeypatch):
    # Real loader: the satisfying manifest passes even though the cited
    # capture-document and extraction refs are not inventory manifests.
    task = _interactive_task()
    _write_artifact(tmp_path, "artifact:artifacts/inventory.json", _real_denial_manifest())
    _write_artifact(tmp_path, "artifact:artifacts/denial.json", _capture_document())
    _write_artifact(tmp_path, "artifact:artifacts/extraction.json",
                    {"schema_version": "client_bundle_inventory_v2", "spa_routes": ["/account"]})
    controller = _real_denial_controller(task, tmp_path, monkeypatch)
    refs = ["artifact:artifacts/inventory.json", "artifact:artifacts/denial.json",
            "artifact:artifacts/extraction.json"]
    assert controller._interactive_denial_gate(_real_gate_plan(), task, _denial_acceptance(refs=refs)) is None


def _real_denial_manifest_with_claims(*claims):
    items = []
    for index, claim in enumerate(claims):
        base = {"status": 403, "identity": "A", "accessible_controls_remaining": False,
                "evidence_ref": "artifact:artifacts/denial.json"}
        base.update(claim)
        # No semantic_key: both items share the loader deduplication key
        # (target_id, route, semantic_key), so the validated view keeps only
        # the first item and the second claim is only visible pre-dedup.
        items.append({"id": f"surface-{index}", "target_id": "target-1", "kind": "endpoint",
                      "value": "https://target.test/account",
                      "attributes": {"interactive_denial": base}})
    return {"schema_version": 1, "items": items, "unassessed_gaps": []}


def test_interactive_denial_gate_real_loader_blocks_deduplicated_conflicting_claim(tmp_path, monkeypatch):
    # Real loader (no mock of _load_controller_inventory_manifest): the valid
    # first claim satisfies the validated view, but the conflicting second
    # claim for the same URL must still block via the raw pre-dedup scan.
    task = _interactive_task()
    _write_artifact(tmp_path, "artifact:artifacts/inventory.json",
                    _real_denial_manifest_with_claims({}, {"accessible_controls_remaining": True}))
    _write_artifact(tmp_path, "artifact:artifacts/denial.json", _capture_document())
    controller = _real_denial_controller(task, tmp_path, monkeypatch)
    reason = controller._interactive_denial_gate(_real_gate_plan(), task, _denial_acceptance())
    assert reason and "accessible controls" in reason


def test_interactive_denial_gate_real_loader_allows_two_valid_deduplicated_claims(tmp_path, monkeypatch):
    # Real loader control: two valid satisfying claims for the same URL in
    # one manifest pass the claim scan; all other prerequisites hold as in
    # the existing real-loader tests.
    task = _interactive_task()
    _write_artifact(tmp_path, "artifact:artifacts/inventory.json",
                    _real_denial_manifest_with_claims({}, {"status": 401}))
    _write_artifact(tmp_path, "artifact:artifacts/denial.json", _capture_document())
    controller = _real_denial_controller(task, tmp_path, monkeypatch)
    assert controller._interactive_denial_gate(_real_gate_plan(), task, _denial_acceptance()) is None


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_interactive_denial_gate_real_loader_blocks_deduplicated_conflicting_claim_by_encoding(
        tmp_path, monkeypatch, encoding):
    # Real loader (no mock of _load_controller_inventory_manifest): the validated
    # byte-based loader accepts UTF-8 BOM and UTF-16 manifests, so the raw
    # pre-deduplication scan must parse bytes too or the conflicting second
    # claim is hidden behind the valid first claim.
    import json

    task = _interactive_task()
    manifest = _real_denial_manifest_with_claims({}, {"accessible_controls_remaining": True})
    _write_artifact_bytes(tmp_path, "artifact:artifacts/inventory.json", json.dumps(manifest).encode(encoding))
    _write_artifact(tmp_path, "artifact:artifacts/denial.json", _capture_document())
    controller = _real_denial_controller(task, tmp_path, monkeypatch)
    reason = controller._interactive_denial_gate(_real_gate_plan(), task, _denial_acceptance())
    assert reason and "accessible controls" in reason


def test_interactive_denial_gate_real_loader_allows_two_valid_deduplicated_claims_in_bom_manifest(
        tmp_path, monkeypatch):
    # Control: two valid satisfying claims for the same URL in a UTF-8 BOM
    # manifest pass the claim scan; all other prerequisites hold.
    import json

    task = _interactive_task()
    manifest = _real_denial_manifest_with_claims({}, {"status": 401})
    _write_artifact_bytes(tmp_path, "artifact:artifacts/inventory.json",
                          json.dumps(manifest).encode("utf-8-sig"))
    _write_artifact(tmp_path, "artifact:artifacts/denial.json", _capture_document())
    controller = _real_denial_controller(task, tmp_path, monkeypatch)
    assert controller._interactive_denial_gate(_real_gate_plan(), task, _denial_acceptance()) is None


def test_raw_inventory_manifest_for_denial_scan_returns_none_for_non_manifest_shapes(tmp_path, monkeypatch):
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    _real_denial_controller(_interactive_task(), tmp_path, monkeypatch)
    assert MultiAgentWorkflowController._raw_inventory_manifest_for_denial_scan(
        "artifact:artifacts/missing.json") is None
    _write_artifact(tmp_path, "artifact:artifacts/list.json", [{"id": "surface"}])
    assert MultiAgentWorkflowController._raw_inventory_manifest_for_denial_scan(
        "artifact:artifacts/list.json") is None
    _write_artifact(tmp_path, "artifact:artifacts/bad-items.json",
                    {"schema_version": 1, "items": "not-a-list", "unassessed_gaps": []})
    assert MultiAgentWorkflowController._raw_inventory_manifest_for_denial_scan(
        "artifact:artifacts/bad-items.json") is None
    _write_artifact(tmp_path, "artifact:artifacts/ok.json", _real_denial_manifest())
    raw = MultiAgentWorkflowController._raw_inventory_manifest_for_denial_scan("artifact:artifacts/ok.json")
    assert raw is not None and len(raw["items"]) == 1


def _cited_artifact_blocks(tmp_path, monkeypatch, reference, content):
    from modules.agents import multi_agent_workflow as workflow
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.tools import memory

    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(workflow, "_operation_output_root", lambda: str(tmp_path))
    _write_artifact(tmp_path, reference, content)
    return MultiAgentWorkflowController._cited_artifact_should_block_on_load_failure(reference)


@pytest.mark.parametrize("reference,content", [
    # Corrupt/unparsable JSON with a non-manifest filename.
    ("artifact:artifacts/evidence.json", "{ not json"),
    # String schema_version with malformed items.
    ("artifact:artifacts/evidence.json", {"schema_version": "1", "items": "not-a-list"}),
    # Integer schema_version other than 1 with malformed items.
    ("artifact:artifacts/evidence.json", {"schema_version": 2, "items": "not-a-list"}),
    # items-only shape (unassessed_gaps absent), malformed items.
    ("artifact:artifacts/evidence.json", {"schema_version": 1, "items": "not-a-list"}),
    ("artifact:artifacts/evidence.json", {"items": [{"id": "surface"}]}),
    # unassessed_gaps-only shape (items absent), malformed gaps.
    ("artifact:artifacts/evidence.json", {"schema_version": 1, "unassessed_gaps": "not-a-list"}),
    # Non-dict JSON root, which the loader rejects.
    ("artifact:artifacts/evidence.json", [{"id": "surface"}]),
    ("artifact:artifacts/evidence.json", '"just-a-string"'),
    # Any schema_version other than the extraction marker, on its own.
    ("artifact:artifacts/evidence.json", {"schema_version": "1"}),
])
def test_cited_artifact_blocks_on_load_failure_for_inventory_shaped_content(tmp_path, monkeypatch, reference, content):
    assert _cited_artifact_blocks(tmp_path, monkeypatch, reference, content) is True


def test_cited_artifact_blocks_on_undecodable_json_file(tmp_path, monkeypatch):
    from modules.agents import multi_agent_workflow as workflow
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.tools import memory

    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(workflow, "_operation_output_root", lambda: str(tmp_path))
    path = tmp_path / "artifacts" / "evidence.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe{ not utf-8 json")
    assert MultiAgentWorkflowController._cited_artifact_should_block_on_load_failure(
        "artifact:artifacts/evidence.json") is True


@pytest.mark.parametrize("reference,content", [
    # Plain capture-document JSON: no inventory keys, no schema_version.
    ("artifact:artifacts/denial.json", _capture_document()),
    # Extraction artifact carrying only the client_bundle_inventory_v2 marker.
    ("artifact:artifacts/extraction.json",
     {"schema_version": "client_bundle_inventory_v2", "spa_routes": ["/account"]}),
    # Unparsable HTML/text evidence with a non-JSON extension.
    ("artifact:artifacts/response.html", "<html><body>denied</body></html>"),
    ("artifact:artifacts/notes.txt", "not json"),
    # Empty object carries no inventory signal.
    ("artifact:artifacts/evidence.json", {}),
])
def test_cited_artifact_skips_non_manifest_artifacts_on_load_failure(tmp_path, monkeypatch, reference, content):
    assert _cited_artifact_blocks(tmp_path, monkeypatch, reference, content) is False


def test_interactive_denial_gate_blocks_second_manifest_with_remaining_controls(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(
        task, monkeypatch,
        manifests={"artifact:artifacts/second.json": _denial_manifest(accessible_controls_remaining=True)},
    )
    results = _denial_acceptance() + _denial_acceptance(
        refs=["artifact:artifacts/second.json", "artifact:artifacts/denial.json"])
    reason = controller._interactive_denial_gate(None, task, results)
    assert reason and "accessible controls" in reason


def test_interactive_denial_gate_blocks_second_manifest_with_invalid_claim(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(
        task, monkeypatch,
        manifests={"artifact:artifacts/second.json": _denial_manifest(status=200)},
    )
    results = _denial_acceptance() + _denial_acceptance(
        refs=["artifact:artifacts/second.json", "artifact:artifacts/denial.json"])
    reason = controller._interactive_denial_gate(None, task, results)
    assert reason and "structurally invalid" in reason


def test_interactive_denial_gate_blocks_valid_then_conflicting_claim_in_one_manifest(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(
        task, monkeypatch,
        manifest=_multi_claim_manifest({}, {"accessible_controls_remaining": True}),
    )
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "accessible controls" in reason


def test_interactive_denial_gate_blocks_invalid_then_valid_claim_in_one_manifest(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(
        task, monkeypatch, manifest=_multi_claim_manifest({"status": 200}, {}),
    )
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "structurally invalid" in reason


def test_interactive_denial_gate_allows_two_valid_claims_in_one_manifest(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(
        task, monkeypatch, manifest=_multi_claim_manifest({}, {"status": 401}),
    )
    assert controller._interactive_denial_gate(None, task, _denial_acceptance()) is None


def test_interactive_denial_gate_assessed_negative_before_satisfied_claim_does_not_block(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch)
    results = _denial_acceptance(status="assessed_negative") + _denial_acceptance()
    assert controller._interactive_denial_gate(None, task, results) is None


def test_interactive_denial_gate_blocks_evidence_cited_only_in_non_satisfying_result(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch)
    results = [
        *_denial_acceptance(status="assessed_negative"),
        *_denial_acceptance(refs=["artifact:artifacts/inventory.json"]),
    ]
    reason = controller._interactive_denial_gate(None, task, results)
    assert reason and "not cited" in reason


def test_interactive_denial_gate_blocks_unresolvable_evidence_ref(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch, evidence_resolves=False)
    reason = controller._interactive_denial_gate(None, task, _denial_acceptance())
    assert reason and "current-operation artifact" in reason


def test_interactive_denial_gate_ignores_task_without_claim_and_without_bound_identity(monkeypatch):
    task = _interactive_task()
    task = replace(task, auth_context={"mode": "unauthenticated", "credential_ids": []})
    controller = _denial_controller(task, monkeypatch, manifest={"items": []})
    assert controller._interactive_denial_gate(None, task, _denial_acceptance()) is None


def test_interactive_denial_gate_ignores_unloadable_manifests_for_non_interactive_tasks(monkeypatch):
    task = _interactive_task()
    plain = replace(task, recovery_context={k: v for k, v in task.recovery_context.items()
                                            if k != "interactive_discovery"})
    controller = _denial_controller(plain, monkeypatch)

    def unreadable(*_args, **_kwargs):
        raise ValueError("unavailable")

    monkeypatch.setattr(controller, "_load_controller_inventory_manifest", unreadable)
    assert controller._interactive_denial_gate(None, plain, _denial_acceptance()) is None


def test_interactive_denial_gate_blocks_assessed_negative_status(monkeypatch):
    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch)
    reason = controller._interactive_denial_gate(
        None, task, _denial_acceptance(status="assessed_negative"))
    assert reason and "authorization correctness" in reason


def test_interactive_denial_gate_blocks_evaluation(monkeypatch):
    from types import SimpleNamespace

    task = _interactive_task()
    controller = _denial_controller(task, monkeypatch, identity_current=False)
    monkeypatch.setattr(controller, "_endpoint_evidence_guard", lambda *_: "")
    monkeypatch.setattr(controller, "_retain_mapping_assessment", lambda *_a, **_k: None)
    monkeypatch.setattr(controller, "_controller_execution_gate_status",
                        lambda *_a, **_k: (True, ["interactive-discovery-execution"]))
    monkeypatch.setattr(controller, "_log_workflow", lambda *_: None)
    monkeypatch.setattr(controller, "_task_label", lambda _: "interactive")
    decision = controller._evaluate_task(SimpleNamespace(), SimpleNamespace(), task,
                                         acceptance_results=_denial_acceptance())
    assert decision.status == "partial_failure"
    assert decision.repair_kind == "execution"
    assert "browser identity" in decision.reason


def test_interactive_denial_contract_requires_structured_observation():
    from pathlib import Path

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    task = _interactive_task()
    criterion = task.acceptance.criteria[0].description
    assert "attributes.interactive_denial" in criterion
    assert "accessible_controls_remaining=false" in criterion
    assert "does not prove authorization correctness" in criterion
    assert "interactive_denial" in task.objective
    # The full denial rule is stated by the canonical helper assembled into
    # mapping/interactive role prompts; the static task policies only point
    # at it. Frozen interactive-task objective/criterion text still restates
    # it, and the decision_only second-stage evaluator prompt relies on the
    # preceding investigation prompt's helper.
    guidance = " ".join(MultiAgentWorkflowController._interactive_denial_guidance().split())
    assert "attributes.interactive_denial" in guidance
    assert "accessible_controls_remaining: false" in guidance
    assert "prose alone does not complete" in guidance
    assert "denial does not establish authorization correctness" in guidance
    for module in ("web", "web_recon"):
        policy = Path("src/modules/operation_plugins", module, "task_policy.md").read_text()
        assert "controller-owned" in policy and "interactive-denial guidance" in policy


@pytest.mark.parametrize("module", ["web", "web_recon"])
def test_interactive_discovery_is_separate_and_idempotent(module):
    from modules.operation_plugins.web.authenticated_inventory import interactive_mapping_tasks

    crawl = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], module,
    )[0]
    extraction = {"schema_version": "client_bundle_inventory_v2", "spa_routes": ["/account", "/account", "/x/:id"]}
    tasks = interactive_mapping_tasks(crawl, extraction, "artifact:artifacts/extraction.json", [])
    assert len(tasks) == 1
    task = tasks[0]
    assert task.phase == crawl.phase
    assert task.auth_context == crawl.auth_context
    assert task.acceptance.criteria[0].execution_requirements[0].subject_ref == "https://target.test/account"
    assert task.acceptance.basis.procedure.limits == {
        "max_depth": 2, "max_items": 500, "max_duration_minutes": 5, "max_elapsed_duration_minutes": 30,
    }
    limits = task.acceptance.basis.procedure.limits
    assert limits["max_elapsed_duration_minutes"] >= limits["max_duration_minutes"]
    assert task.acceptance.basis.procedure.stop_condition == "first_limit_reached"
    assert task.acceptance.basis.procedure.gap_policy == "record_unassessed"
    assert "300 seconds plus measured tool/model latency" in task.objective
    assert "hard 30-minute elapsed ceiling" in task.objective
    assert "depth 2" in task.objective and "at most 500 surfaces" in task.objective
    assert interactive_mapping_tasks(crawl, extraction, "artifact:artifacts/extraction.json", tasks) == []
    assert interactive_mapping_tasks(task, extraction, "artifact:artifacts/extraction.json", tasks) == []
    assert not interactive_mapping_tasks(
        crawl, {"spa_routes": ["/account"]}, "artifact:artifacts/extraction.json", [],
    )


@pytest.mark.parametrize("established,tool,expected", [
    (True, "browser_goto_url", True), (False, "browser_goto_url", False),
    (True, "authenticated_http_request", False), (True, "shell", False),
])
def test_interactive_execution_requires_browser_identity_and_navigation(monkeypatch, established, tool, expected):
    from modules.agents.multi_agent_workflow import AuthenticationSetupResult, MultiAgentWorkflowController
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"), operation_id="OP")
    from modules.tools.browser import browser_identity_generation

    controller._authentication_setup_results = {
        "ui": AuthenticationSetupResult("established" if established else "reused", ("A",),
                                        browser_identity_generation=browser_identity_generation(),
                                        authentication_context_generations=(("A", 7),) if established else ()),
    }
    task = SimpleNamespace(task_uid="ui", auth_context={"mode": "authenticated", "credential_ids": ["A"]},
                           recovery_context={"interactive_discovery": {"url": "https://site.test/a"}})
    if established:
        # Give the established case a genuinely current identity: durable
        # authorization for "A" and a recorded HTTP generation matching the
        # live generation for the resolved target (https://site.test).
        monkeypatch.setattr("modules.agents.multi_agent_workflow.authentication_context_generation",
                            lambda *_: 7)
        monkeypatch.setattr("modules.agents.multi_agent_workflow._get_database_store", lambda: SimpleNamespace(
            credential_ids_authorized_by_task=lambda *_: ["A"],
        ))
    journal = ToolOutcomeJournal()
    outcome = journal.append(tool_use_id="visit", tool_name=tool, success=True, correctable=False,
                             tool_input={"url": "https://site.test/a"}, output="page")
    result = controller._usage_execution_candidates(task, [(outcome, frozenset({"request"}))])
    assert bool(result) is expected


def test_controller_reconciles_published_spa_evidence_without_rewriting_crawl(tmp_path, monkeypatch):
    import json

    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    crawl = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], "web",
    )[0]
    extraction = tmp_path / "extraction.json"
    extraction.write_text(json.dumps({"schema_version": "client_bundle_inventory_v2", "spa_routes": ["/profile"]}))
    crawl = replace(crawl, status="done", evidence=["artifact:artifacts/extraction.json"])
    tasks = [crawl]
    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.state = SimpleNamespace(list_tasks=lambda **_: list(tasks), store_task=tasks.append)
    controller._phase_task_contract = lambda _: SimpleNamespace(module="web", mapping_workstreams=["mapping"])
    monkeypatch.setattr("modules.tools.artifact.resolve_operation_artifact_path", lambda _: str(extraction))
    phase = SimpleNamespace(id=3)
    controller._reconcile_interactive_discovery(SimpleNamespace(), phase)
    assert len(tasks) == 2
    assert tasks[0] is crawl and crawl.status == "done"
    assert tasks[1].recovery_context["interactive_discovery"]["url"] == "https://target.test/profile"
    controller._reconcile_interactive_discovery(SimpleNamespace(), phase)
    assert len(tasks) == 2


def test_login_dependent_ui_requires_structured_evidence():
    from modules.operation_plugins.web.authenticated_inventory import interactive_mapping_tasks

    crawl = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], "web",
    )[0]
    declaration = {"required": True, "evidence_refs": ["artifact:artifacts/page.html"]}
    manifest = {"schema_version": 1, "items": [{
        "id": "profile", "target_id": "target-1", "kind": "endpoint", "value": "https://target.test/profile",
        "attributes": {"interactive_discovery": declaration},
    }]}
    assert len(interactive_mapping_tasks(crawl, manifest, "artifact:artifacts/inventory.json", [])) == 1
    declaration["evidence_refs"] = []
    assert interactive_mapping_tasks(crawl, manifest, "artifact:artifacts/inventory.json", []) == []


def test_browser_reset_invalidates_interactive_identity():
    from modules.agents.multi_agent_workflow import AuthenticationSetupResult, MultiAgentWorkflowController
    from modules.tools import browser

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"))
    controller._authentication_setup_results = {"ui": AuthenticationSetupResult(
        "established", ("A",), browser_identity_generation=browser.browser_identity_generation(),
    )}
    browser._invalidate_browser_identity()
    task = SimpleNamespace(task_uid="ui", auth_context={"credential_ids": ["A"]},
                           recovery_context={"interactive_discovery": {"url": "https://site.test/a"}})
    outcome = SimpleNamespace(tool_name="browser_goto_url")
    assert controller._usage_execution_candidates(task, [(outcome, frozenset({"request"}))]) == []


@pytest.mark.parametrize("routes,expected", [
    (["/profile", None, 1], 1), (["//elsewhere.test/profile"], 0),
    (["/profile/:id", "/profile/{id}", "/profile?x=1"], 0), (None, 0),
])
def test_interactive_route_selection_is_concrete_and_scoped(routes, expected):
    from modules.operation_plugins.web.authenticated_inventory import interactive_mapping_tasks

    crawl = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], "web",
    )[0]
    extraction = {"schema_version": "client_bundle_inventory_v2", "spa_routes": routes}
    assert len(interactive_mapping_tasks(crawl, extraction, "artifact:artifacts/extraction.json", [])) == expected


@pytest.mark.parametrize("credential,expected", [("A", True), ("other", False)])
@pytest.mark.parametrize("capabilities", [frozenset(), frozenset({"request"})])
def test_runtime_ui_proof_requires_actual_task_owned_material_dispatch(credential, expected, capabilities):
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module="web"), operation_id="OP")
    controller._authentication_setup_results = {}
    task = SimpleNamespace(task_uid="ui", auth_context={"credential_ids": ["A"]},
                           recovery_context={"interactive_discovery": {"url": "https://site.test/profile"}})
    journal = ToolOutcomeJournal()
    outcome = journal.append(tool_use_id="remote", tool_name="runtime-renderer", success=True, correctable=False,
        tool_input={"url": "https://site.test/profile"}, output={"artifact_ref": "artifact:artifacts/rendered.json"},
        invocation_context={"authentication": [{"operation_id": "OP", "task_uid": "ui",
            "credential_id": credential, "target": "https://site.test",
            "input": {"url": "https://site.test/profile"}}]})
    result = controller._usage_execution_candidates(task, [(outcome, capabilities)])
    assert bool(result) is expected
    if result:
        assert result[0][1] == frozenset({"request"})


@pytest.mark.parametrize("module", ["web", "web_recon"])
def test_interactive_producer_contract_accepts_subject_limit_gap(module):
    from modules.operation_plugins.web.authenticated_inventory import interactive_mapping_tasks
    from modules.tools.execution_gaps import validate_execution_gaps, withheld_execution_reason

    crawl = supplemental_mapping_tasks(
        source(), ({"credential_id": "A", "target": "https://target.test", "role": "user"},),
        ("A",), [], module,
    )[0]
    task = interactive_mapping_tasks(
        crawl, {"schema_version": "client_bundle_inventory_v2", "spa_routes": ["/account"]},
        "artifact:artifacts/extraction.json", [],
    )[0]
    requirement = task.acceptance.criteria[0].execution_requirements[0]
    gap = {
        "requirement_id": requirement.id, "item_id": requirement.subject_ref,
        "identity": "A", "reason": "limit_exhausted",
        "explanation": "Controller elapsed ceiling reached.",
        "evidence_ref": "artifact:artifacts/limit.json",
    }
    assert validate_execution_gaps(task, [gap]) == [gap]
    task.recovery_context["execution_gaps"] = [gap]
    assert "limit_exhausted" in withheld_execution_reason(task)
    gap["item_id"] = "invented"
    with pytest.raises(ValueError, match="frozen requirement"):
        validate_execution_gaps(task, [gap])

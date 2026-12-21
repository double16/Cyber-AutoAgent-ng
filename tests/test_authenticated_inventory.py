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
        "max_depth": 2, "max_items": 500, "max_duration_minutes": 2, "max_elapsed_duration_minutes": 10,
    }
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

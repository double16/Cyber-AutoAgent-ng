"""Publication repair through SDK limits, durable acceptance and replacement reconciliation."""

import json
import time
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from strands import Agent, tool
from strands.models.model import Model
from strands.tools.executors import SequentialToolExecutor

import cyberautoagent
from modules.agents import multi_agent_workflow as workflow
from modules.agents.prompt_context import fit_task_prompt
from modules.agents.workflow_executor import workflow_executor_session
from modules.config.types import BudgetConfig
from modules.handlers.terminal_tool import TerminalToolHook
from modules.handlers.tool_recovery import ToolOutcomeJournal, ToolOutcomeRecordingHook
from modules.tools import artifact, memory
from modules.tools.http_request_usages import attach_usage, literal, request_usage, symbolic
from modules.tools.recon_inventory_manifest import recon_output_to_inventory_manifest
from tests.test_memory_services import fake_memory_client as fake_memory_client
from tests.test_multi_agent_workflow import _plan, _runtime


class ScriptedModel(Model):
    """Emit tool requests while leaving SDK execution, limits and hooks intact."""

    def __init__(self, steps):
        self.steps = iter(steps)
        self.turns = 0

    def update_config(self, **kwargs):
        pass

    def get_config(self):
        return {"model_id": "offline-fixture"}

    async def structured_output(self, *args, **kwargs):
        raise AssertionError("No structured generation is needed")
        yield

    async def stream(self, *args, **kwargs):
        self.turns += 1
        name, arguments = next(self.steps)
        yield {"messageStart": {"role": "assistant"}}
        yield {"contentBlockStart": {"start": {"toolUse": {
            "toolUseId": f"step-{self.turns}", "name": name,
        }}}}
        yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(arguments)}}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use"}}


@pytest.fixture
def publication_case(fake_memory_client, tmp_path, monkeypatch):
    client, _ = fake_memory_client
    store = memory.SQLiteApplicationStore(str(tmp_path / "repair.db"), "target")
    plan = replace(_plan(), targets=[memory.OperationTarget("target-1", "https://target.test", "network")])
    store.store_plan("op1", plan)
    for module in (workflow, memory):
        monkeypatch.setattr(module, "_get_database_store", lambda *args, **kwargs: store)
    for module in (workflow, memory, artifact):
        monkeypatch.setattr(module, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(workflow, "get_memory_client", lambda **kwargs: client)
    monkeypatch.setattr(cyberautoagent, "interrupted", False)
    monkeypatch.setattr(cyberautoagent, "_ensure_prompt_within_budget", lambda agent: None)
    monkeypatch.setattr(cyberautoagent, "print_status", lambda *args, **kwargs: None)
    (tmp_path / "contract.json").write_text('{"paths":{"/item":{"get":{}}}}')
    manifest = {"schema_version": 1, "items": [], "unassessed_gaps": []}
    attach_usage(manifest, request_usage("GET", "https://target.test/item"),
        target="https://target.test", target_id="target-1", evidence={
        "kind": "api_contract", "source_artifact": "artifact:contract.json",
        "source_location": {"pointer": "/paths/~1item/get"},
    })
    item = manifest["items"][0]
    item["attributes"]["source_subject_ids"] = ["subject"]
    item["attributes"]["interaction"]["operation_provenance"] = "observed"
    original = tmp_path / "original.json"
    original.write_text(json.dumps(manifest))
    task = memory.Task(
        task_uid="mapping", title="Resolve source contracts", objective="Publish source-backed usages or gaps",
        phase=1, status="active", target_scope="subset", target_ids=["target-1"],
        acceptance=memory.AcceptanceContract(mode="outcome", basis=memory.AcceptanceBasis(
            kind="procedure", description="Resolve retained declarations", source_refs=["target:target-1"],
            procedure=memory.DiscoveryProcedure(methods=["analyze"], limits={"max_items": 1},
                stop_condition="first_limit_reached", gap_policy="record_unassessed", output_kind="inventory_manifest"),
        ), criteria=[memory.AcceptanceCriterion(id="resolve", description="Publish source-backed usages or gaps",
            evidence_requirements=[memory.EvidenceRequirement(kind="inventory_manifest")])]),
        recovery_context={"inventory_resolution": True, "inventory_assignment": [
            {"item_id": "subject", "target_id": "target-1", "subject_key": "source-key",
             "kind": "discovery_candidate", "reason": "missing_request_contract"}],
            "inventory_assignment_source": {"reference": "artifact:original.json", "sha256": "source"}},
    )
    store.store_task("op1", task)
    runtime = _runtime()
    runtime.operation_id = "op1"
    runtime.config.module = "web"
    controller = workflow.MultiAgentWorkflowController(runtime=runtime, budget=BudgetConfig(max_duration_minutes=60),
        state_store=workflow.WorkflowStateStore("op1"), text_runner=lambda *args: '{"prompt":"publish","tools":[]}')
    monkeypatch.setattr(controller, "_prompt_memory_records", lambda **kwargs: [])
    monkeypatch.setattr("modules.techniques.integration.evaluate_task_techniques", lambda *args, **kwargs: None)
    monkeypatch.setattr("modules.techniques.integration.recommendation_prompt", lambda prompt, tools: prompt)
    monkeypatch.setattr("modules.techniques.delivery.execution_guidance_prompt", lambda runtime, task, prompt, *args: prompt)

    @tool
    def read_artifact(path: str) -> str:
        """Read a retained operation artifact."""
        return (tmp_path / path.removeprefix("artifact:")).read_text()

    @tool
    def editor(path: str, content: str) -> str:
        """Write a new corrected operation artifact."""
        (tmp_path / path).write_text(content)
        return f"artifact:{path}"

    monkeypatch.setattr(controller, "_resolve_task_executor_base_tools", lambda *args: [
        read_artifact, editor, recon_output_to_inventory_manifest,
    ])
    return controller, task, store, plan, manifest, original


@pytest.mark.parametrize("reads", [5, 10, 11])
@pytest.mark.parametrize("submission_mode", ["valid", "corrected", "rejected"])
@pytest.mark.parametrize("semantic_accepts", [True, False, "execution"])
def test_sdk_repair_preserves_original_ledger_and_reconciles_replacement(
    publication_case, reads, semantic_accepts, submission_mode, monkeypatch,
):
    controller, task, store, plan, manifest, original = publication_case
    repair_events = []
    monkeypatch.setattr(controller, "_emit_workflow_event", repair_events.append)
    corrected = json.loads(json.dumps(manifest))
    corrected["items"][0]["attributes"]["interaction"]["operation_provenance"] = "inferred"
    models, policies, prompts = [], [], []
    def acceptance(path):
        return ("record_task_acceptance", {"status": "satisfied", "disposition": "observation",
            "summary": "Source-declared contract; no application execution", "evidence_refs": [f"artifact:{path}"]})

    @contextmanager
    def session(role, tools, system):
        repairing = len(models) > 0
        invalid = json.loads(json.dumps(corrected))
        invalid["items"][0]["attributes"].pop("request_usage")
        submissions = []
        if submission_mode != "valid":
            submissions.append(("submit_publication_repair", {"items": invalid["items"], "unassessed_gaps": [],
                                "summary": "Incomplete retained declaration"}))
        submissions.append(("submit_publication_repair", {
            "items": (invalid if submission_mode == "rejected" else corrected)["items"], "unassessed_gaps": [],
            "summary": "Source-declared contract; no application execution"}))
        steps = ([
            ("read_artifact", {"path": "original.json"}) for _ in range(reads)
        ] + submissions) if repairing else [
            ("recon_output_to_inventory_manifest", {"source_artifact": "original.json",
                "output_file": "validated-original.json", "source_format": "inventory_manifest"}),
            acceptance("validated-original.json"),
        ]
        model = ScriptedModel(steps)
        models.append(model)
        journal = ToolOutcomeJournal()
        hook = TerminalToolHook("task_executor")
        handler = SimpleNamespace(tool_counts={}, tool_outcome_journal=journal, should_stop=lambda: False,
            has_reached_limit=lambda: False, emit_termination=lambda *args: None, process_metrics=lambda metrics: None)
        agent = Agent(model=model, tools=tools, hooks=[ToolOutcomeRecordingHook(journal), hook],
            tool_executor=SequentialToolExecutor(),
            callback_handler=None)
        agent._cyber_callback_handler = handler
        agent._cyber_terminal_tool_hook = hook
        agent.cleanup = lambda: None

        def invoke(current, prompt, policy):
            policies.append(policy)
            prompts.append(prompt)
            result = cyberautoagent.run_agent_until_terminal_state(agent=current, callback_handler=handler,
                current_message=prompt, initial_prompt=prompt, budget_cfg=BudgetConfig(max_duration_minutes=60),
                operation_start=time.time(), max_duration=None, logger=Mock(), run_policy=policy)
            return result, result.message

        with workflow_executor_session(runtime=controller.runtime, role=role, tools=tools, system_prompt=system,
            create_agent=lambda **kwargs: agent, invoke=invoke, recovery_guidance=lambda _: "", logger=Mock()) as run:
            yield run

    controller.executor_session_factory = session

    def evaluate(plan, phase, current, *args, **kwargs):
        records = store.get_acceptance_results("op1", current.task_uid)
        assert records
        loaded, _ = memory._load_inventory_manifest(records[0].evidence_refs[0])
        provenance = loaded["items"][0]["attributes"]["interaction"]["operation_provenance"]
        if current.replacement_of and semantic_accepts is True:
            assert provenance == "inferred"
            return workflow.WorkflowDecision(status="done", reason="Source-declared mapping supported")
        return workflow.WorkflowDecision(status="partial_failure",
            repair_kind="execution" if current.replacement_of and semantic_accepts == "execution" else "acceptance",
            reason="Publication provenance unsupported", instructions="Correct source-only GET provenance")

    monkeypatch.setattr(controller, "_evaluate_task", evaluate)
    controller._run_task(plan, plan.phases[0], task)
    parent_ledger = store.get_acceptance_results("op1", task.task_uid)
    original_bytes = original.read_bytes()
    replacement = next(item for item in store.get_tasks("op1") if item.replacement_of == task.task_uid)
    # Scheduling again is idempotent and must not replace the fresh ledger.
    assert controller._create_publication_replacement_task(task,
        workflow.WorkflowDecision(status="partial_failure", instructions="Retry"), parent_ledger) == replacement
    replacement = controller.state.patch_task(replacement.task_uid, status="active")
    controller._run_task(plan, plan.phases[0], replacement)
    current = {item.task_uid: item for item in store.get_tasks("op1")}
    successful = semantic_accepts is True and submission_mode != "rejected"
    submissions = [event for event in repair_events
                   if event.get("type") == "publication_repair" and event.get("stage") == "submission"]
    assert submissions[-1]["acceptance_complete"] is (submission_mode != "rejected")
    assert submissions[-1]["submission_attempts"] == (1 if submission_mode == "valid" else 2)
    assert current[replacement.task_uid].status == ("done" if successful else "partial_failure")
    assert current[task.task_uid].status == ("superseded" if successful else "partial_failure")
    assert len(current) == 2
    assert store.get_acceptance_results("op1", task.task_uid) == parent_ledger
    assert original.read_bytes() == original_bytes
    assert policies[-1].max_tool_calls == 2
    assert policies[-1].max_model_turns == 20
    assert policies[-1].max_inspection_calls == 10
    assert policies[-1].max_agent_calls == 1
    assert policies[-1].recovery_allowed_tool_names == {
        "read_artifact", "search_artifact", "get_inventory_item", "submit_publication_repair",
    }
    assert models[-1].turns <= 13
    assert "Assigned repair templates" in prompts[-1]
    assert "Correct source-only GET provenance" in prompts[-1]
    assert "Rejected publication excerpts" in prompts[-1]
    child_ledger = store.get_acceptance_results("op1", replacement.task_uid)
    if submission_mode == "rejected":
        assert child_ledger == []
        assert "tool_limit_exhausted" in current[replacement.task_uid].status_reason
        return
    assert child_ledger[0].evidence_refs != parent_ledger[0].evidence_refs
    assert bool(current[replacement.task_uid].recovery_context.get("inventory_completion", {}).get(
        "validated")) is successful


def test_shared_publication_semantics_survive_assembled_roles_and_prompt_fitting(publication_case):
    controller, task, _store, plan, _manifest, _original = publication_case
    names = {"read_artifact", "editor", "recon_output_to_inventory_manifest", "record_task_acceptance"}
    policy = controller._task_policy_guidance(task)
    prompts = {
        "builder": controller._task_prompt_builder_prompt(plan, plan.phases[0], task),
        "critic": controller._task_prompt_critic_prompt(plan, plan.phases[0], task,
            {"prompt": "Resolve source contracts or record gaps", "tools": []}),
        "executor": controller._task_executor_contract(task, names, task_policy=policy),
        "repair": controller._evaluator_synthesis_recovery_prompt(plan, task, [],
            "Correct declared provenance", next_cycle=2) + controller._task_executor_contract(
                task, names, closure_only=True, task_policy=controller._task_policy_guidance(task, closure_only=True)),
        "evaluation": controller._task_evaluator_prompt(plan, plan.phases[0], task),
        "investigation": controller._task_evaluator_prompt(plan, plan.phases[0], task, investigation=True),
    }
    for role, prompt in prompts.items():
        fitted = fit_task_prompt(prompt, "", [], role, 48000, 8192, lambda _: None,
                                 estimate_input=lambda text: len(text) // 4)
        assert "observed provenance requires runtime evidence" in fitted, role
        assert "symbolic values when the schema permits them" in fitted, role
        assert "successful mapping outcomes" in fitted, role
        assert "input_binding_evidence" in fitted, role
        assert (
            "execution and authorization remain unassessed" in fitted
            or "does not establish request execution or authorization coverage" in fitted
        ), role
        if role in {"evaluation", "investigation"}:
            assert "captured successful owner request" not in fitted
            assert "literal-search miss does not contradict a composed client expression" in fitted
        if role == "repair":
            assert "repeat evidence-producing commands" not in fitted
            assert "Producing corrected local artifacts" in fitted


def test_rejected_unrecorded_publication_repairs_within_original_task(publication_case, monkeypatch):
    controller, task, store, plan, manifest, original = publication_case
    incomplete = json.loads(json.dumps(manifest))
    incomplete["items"][0]["attributes"].pop("source_subject_ids")
    original.write_text(json.dumps(incomplete))
    manifest["items"][0]["attributes"]["interaction"]["operation_provenance"] = "inferred"
    original_bytes = original.read_bytes()
    policies = []

    @contextmanager
    def session(role, tools, system):
        journal = ToolOutcomeJournal()
        supplied = {workflow.get_tool_name(item): item for item in tools}

        def invoke(name, arguments):
            try:
                output = supplied[name](**arguments)
            except memory.PublicationValidationError as error:
                journal.append(tool_use_id=str(journal.snapshot()), tool_name=name, success=False, correctable=True,
                    tool_input=arguments, output=str(error))
            else:
                journal.append(tool_use_id=str(journal.snapshot()), tool_name=name, success=True, correctable=False,
                    tool_input=arguments, output=output)

        def run(prompt, policy):
            policies.append(policy)
            if len(policies) > 1:
                assert store.get_acceptance_results("op1", task.task_uid) == []
                invoke("submit_publication_repair", {"items": manifest["items"], "unassessed_gaps": [],
                    "summary": "Retained source contract"})
            else:
                invoke("recon_output_to_inventory_manifest", {
                    "source_artifact": "original.json",
                    "output_file": "validated-original.json",
                    "source_format": "inventory_manifest",
                })
                invoke("record_task_acceptance", {"status": "satisfied", "disposition": "observation",
                    "summary": "Retained source contract", "evidence_refs": [
                        "artifact:validated-original.json"]})
            return workflow.TaskExecutorCycleResult(text="Source-backed publication", outcomes=journal.entries())

        run.live_outcomes = journal.entries
        yield run

    controller.executor_session_factory = session
    monkeypatch.setattr(controller, "_evaluate_task", lambda *args, **kwargs: workflow.WorkflowDecision(
        status="done", reason="Supported source contract"))
    controller._run_task(plan, plan.phases[0], task)
    assert len(store.get_tasks("op1")) == 1
    assert store.get_tasks("op1")[0].status == "done"
    assert len(policies) == 2
    assert policies[1].terminal_reason == "task_publication_repair_done"
    assert policies[1].max_tool_calls == 2
    assert original.read_bytes() == original_bytes
    assert "publication_repair_" in store.get_acceptance_results("op1", task.task_uid)[0].evidence_refs[0]


def test_trap_oscillation_terminates_through_gap_rescue_cycle(publication_case, monkeypatch):
    controller, task, store, plan, manifest, _original = publication_case
    assignment = task.recovery_context["inventory_assignment"][0]
    assignment.update(resolution_purpose="request_inputs", source_request_usage=request_usage(
        "GET", "https://target.test/item",
        parameters=[{"name": "keyword", "location": "query", "value": symbolic("keyword")}]))
    store.store_task("op1", task)

    def trap_item(value):
        item = json.loads(json.dumps(manifest["items"][0]))
        item["attributes"]["request_usage"] = request_usage(
            "GET", "https://target.test/item",
            parameters=[{"name": "keyword", "location": "query", "value": value}])
        item["attributes"]["input_binding_evidence"] = ["artifact:contract.json"]
        item["attributes"]["interaction"]["operation_provenance"] = "inferred"
        return item

    policies = []

    @contextmanager
    def session(role, tools, system):
        journal = ToolOutcomeJournal()
        supplied = {workflow.get_tool_name(item): item for item in tools}

        def invoke(name, arguments):
            try:
                output = supplied[name](**arguments)
            except (memory.PublicationValidationError, ValueError) as error:
                journal.append(tool_use_id=str(journal.snapshot()), tool_name=name, success=False,
                               correctable=True, tool_input=arguments, output=str(error))
            else:
                journal.append(tool_use_id=str(journal.snapshot()), tool_name=name, success=True,
                               correctable=False, tool_input=arguments, output=output)

        def run(prompt, policy):
            policies.append(policy)
            if len(policies) == 3:
                invoke("submit_publication_repair", {
                    "items": [], "unassessed_gaps": [{
                        "item_id": "subject", "target_id": "target-1",
                        "reason": "No evidence-backed literal keyword preserves the frozen symbolic contract",
                    }], "summary": "Unresolved keyword preserved as gap"})
            elif len(policies) == 2:
                invoke("submit_publication_repair", {"items": [trap_item(symbolic("keyword"))],
                                                      "unassessed_gaps": [], "summary": "Symbolic keyword retained"})
                invoke("submit_publication_repair", {"items": [trap_item(literal(""))],
                                                      "unassessed_gaps": [], "summary": "Empty literal"})
            else:
                invoke("recon_output_to_inventory_manifest", {
                    "source_artifact": "original.json",
                    "output_file": "validated-original.json",
                    "source_format": "inventory_manifest",
                })
                invoke("record_task_acceptance", {"status": "satisfied", "disposition": "observation",
                    "summary": "Retained source contract", "evidence_refs": [
                        "artifact:validated-original.json"]})
            return workflow.TaskExecutorCycleResult(text="Publication repair", outcomes=journal.entries())

        run.live_outcomes = journal.entries
        yield run

    controller.executor_session_factory = session
    monkeypatch.setattr(controller, "_evaluate_task", lambda *args, **kwargs: workflow.WorkflowDecision(
        status="done", reason="Gap preserves unresolved input"))
    controller._run_task(plan, plan.phases[0], task)
    current = store.get_tasks("op1")[0]
    assert len(policies) == 3
    assert policies[1].terminal_reason == "task_publication_repair_done"
    assert policies[1].max_tool_calls == 2
    assert policies[2].terminal_reason == "task_publication_repair_done"
    assert policies[2].max_tool_calls == 1
    assert current.status == "done"
    assert "tool_limit_exhausted" not in (current.status_reason or "")
    reference = store.get_acceptance_results("op1", task.task_uid)[0].evidence_refs[0]
    assert "publication_repair_" in reference
    loaded, _ = memory._load_inventory_manifest(reference)
    assert loaded["unassessed_gaps"] == [{
        "item_id": "subject", "target_id": "target-1",
        "reason": "No evidence-backed literal keyword preserves the frozen symbolic contract",
    }]


@pytest.mark.parametrize("resolved", [False, True])
def test_input_resolution_persists_gap_or_concrete_usage_without_execution(
    publication_case, monkeypatch, resolved,
):
    controller, base, store, plan, manifest, original = publication_case
    source = request_usage("GET", "https://target.test/item?id=__CLIENT_DYNAMIC__")
    task = replace(base, task_uid="input-resolution", recovery_context={**base.recovery_context,
        "inventory_assignment": [{"item_id": "subject", "target_id": "target-1", "subject_key": "source-key",
            "kind": "request_usage", "reason": "input_resolution_required", "resolution_purpose": "request_inputs",
            "source_request_usage": source}]})
    store.store_task("op1", task)
    if resolved:
        item = manifest["items"][0]
        item["attributes"]["request_usage"] = request_usage("GET", "https://target.test/item?id=owned-fixture")
        item["attributes"]["input_binding_evidence"] = ["artifact:contract.json"]
        item["attributes"]["interaction"]["operation_provenance"] = "inferred"
    else:
        item = manifest["items"][0]
        item["id"] = "subject"
        item["attributes"]["request_usage"] = source
        item["attributes"]["interaction"]["operation_provenance"] = "inferred"
        manifest["unassessed_gaps"] = [
            {"item_id": "subject", "target_id": "target-1", "reason": "No owned fixture in scoped artifacts"}]
    original_bytes = original.read_bytes()

    @contextmanager
    def session(role, tools, system):
        journal = ToolOutcomeJournal()
        supplied = {workflow.get_tool_name(item): item for item in tools}

        def run(prompt, policy):
            calls = [
                ("editor", {"path": "input-resolution.json", "content": json.dumps(manifest)}),
                ("recon_output_to_inventory_manifest", {"source_artifact": "input-resolution.json",
                    "output_file": "input-resolution-validated.json", "source_format": "inventory_manifest"}),
                ("record_task_acceptance", {"status": "satisfied", "disposition": "observation",
                    "summary": "Scoped input resolution; execution unassessed",
                    "evidence_refs": ["artifact:input-resolution-validated.json"]}),
            ]
            for name, arguments in calls:
                output = supplied[name](**arguments)
                journal.append(tool_use_id=str(journal.snapshot()), tool_name=name, success=True,
                               correctable=False, tool_input=arguments, output=output)
            return workflow.TaskExecutorCycleResult(text="Input resolution only", outcomes=journal.entries())

        run.live_outcomes = journal.entries
        yield run

    controller.executor_session_factory = session
    monkeypatch.setattr(controller, "_evaluate_task", lambda *args, **kwargs: workflow.WorkflowDecision(
        status="done", reason="Resolution output supported; execution unassessed"))
    controller._run_task(plan, plan.phases[0], task)
    current = next(item for item in store.get_tasks("op1") if item.task_uid == task.task_uid)
    assert current.status == "done"
    assert current.recovery_context["inventory_completion"]["validated"]
    assert current.recovery_context["inventory_completion"]["subject_outcomes"][0]["outcome"] == (
        "resolved" if resolved else "unresolved")
    assert not current.acceptance.criteria[0].execution_requirements
    assert store.get_acceptance_results("op1", task.task_uid)[0].status == "satisfied"
    assert original.read_bytes() == original_bytes


@pytest.mark.parametrize("valid", [True, False])
def test_early_replay_uses_publication_validator_and_real_acceptance_store(publication_case, valid):
    from modules.operation_plugins.web.review_facts import validate_publication

    controller, task, store, plan, manifest, original = publication_case
    if not valid:
        manifest["items"][0]["attributes"]["source_subject_ids"] = []
        original.write_text(json.dumps(manifest))
    task = replace(task, evidence=["artifact:original.json"])
    store.store_task("op1", task)
    recorded = controller._replay_missing_observation_acceptance(
        plan, task, [], cycle=1,
        publication_validator=lambda current, refs: validate_publication(
            current, refs, workflow._load_inventory_manifest,
        ),
    )
    assert recorded is valid
    assert bool(controller.state.list_task_acceptance_results(task.task_uid)) is valid

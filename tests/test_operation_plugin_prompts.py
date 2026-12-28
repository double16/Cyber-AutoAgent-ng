import re
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN_ROOT = Path(__file__).parents[1] / "src" / "modules" / "operation_plugins"
MODULES = ("code_security", "context_navigator", "threat_emulation", "web", "web_recon")
PROMPT_SECTIONS = (
    "<operation_intent>",
    "<access_and_scope>",
    "<module_execution_policy>",
    "<evidence_policy>",
    "<prohibited_actions>",
)


def test_web_recon_mapping_guidance_separates_observations_from_verification():
    guidance = (PLUGIN_ROOT / "web_recon" / "task_policy.md").read_text(encoding="utf-8")
    assert "Identical responses, denials, and application errors are valid mapping observations" in guidance
    assert "successful owner baseline or known access policy is not a" in guidance
    assert "keep mapping partially failed" in guidance
    assert "explicitly assigned verification, not routine mapping" in guidance
    assert "Do not infer authorization enforcement or no_vulnerability" in guidance


@pytest.mark.parametrize("module", MODULES)
def test_execution_prompt_has_module_policy_sections_without_workflow_ownership(module):
    prompt = (PLUGIN_ROOT / module / "execution_prompt.md").read_text(encoding="utf-8")

    for section in PROMPT_SECTIONS:
        assert section in prompt
    assert "store_finding" in prompt
    assert "store_observation" in prompt
    assert "Budget >" not in prompt
    assert "If YES: stop" not in prompt
    assert "Phase 1:" not in prompt
    assert "Python owns" not in prompt


@pytest.mark.parametrize("module", MODULES)
def test_termination_policy_is_evidence_based_and_budget_independent(module):
    policy = (PLUGIN_ROOT / module / "termination_policy.md").read_text(encoding="utf-8")
    normalized = " ".join(policy.split())

    assert "Module completion criteria" in policy
    assert "use `done` only" in normalized.lower()
    assert "use `partial_failure`" in normalized.lower()
    assert "use `blocked` only" in normalized.lower()
    assert "budget" in normalized.lower()
    assert "never a completion requirement" in normalized or "do not require arbitrary budget use" in normalized
    assert "95%" not in policy


def test_code_security_access_is_repository_only_and_static():
    prompt = (PLUGIN_ROOT / "code_security" / "execution_prompt.md").read_text(encoding="utf-8")

    assert "target is only the repository or codebase path" in prompt
    assert "Do not run the target application" in prompt
    assert "Do not access network targets" in prompt


@pytest.mark.parametrize("module", ("web", "code_security"))
def test_hypothesis_modules_require_detailed_paths_and_research_context(module):
    prompt = (PLUGIN_ROOT / module / "execution_prompt.md").read_text(encoding="utf-8")
    hypothesis_prompt = (PLUGIN_ROOT / module / "hypothesis_prompt.md").read_text(encoding="utf-8")
    policy = (PLUGIN_ROOT / module / "termination_policy.md").read_text(encoding="utf-8")

    assert "hypothesis work" not in prompt
    assert "detailed" in hypothesis_prompt
    assert "CVEs" in hypothesis_prompt
    assert "required evidence" in policy
    assert "prior hypothesis" in policy


def test_context_navigator_access_is_limited_to_granted_post_access_context():
    prompt = (PLUGIN_ROOT / "context_navigator" / "execution_prompt.md").read_text(encoding="utf-8")

    assert "Use only the post-access channel" in prompt
    assert "Do not pivot to another host" in prompt
    assert "Do not read sensitive data content" in prompt


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_external_modules_explicitly_require_network_only_target_access(module):
    prompt = (PLUGIN_ROOT / module / "execution_prompt.md").read_text(encoding="utf-8")

    assert "network" in prompt
    assert "Local filesystem" in prompt
    assert "operation artifacts and tooling" in prompt


def test_threat_emulation_access_and_cleanup_are_explicit():
    prompt = (PLUGIN_ROOT / "threat_emulation" / "execution_prompt.md").read_text(encoding="utf-8")

    assert "explicitly authorized" in prompt
    assert "available tools, credentials, sessions" in prompt.lower()
    assert "Cleanup is explicit work" in prompt
    assert "never assume end-of-operation cleanup" in prompt


def test_web_recon_preserves_non_exploitation_and_three_endpoint_policy():
    prompt = (PLUGIN_ROOT / "web_recon" / "execution_prompt.md").read_text(encoding="utf-8")
    policy = (PLUGIN_ROOT / "web_recon" / "termination_policy.md").read_text(encoding="utf-8")
    normalized_prompt = " ".join(prompt.split())
    normalized_policy = " ".join(policy.split())

    assert "non-exploitative" in prompt
    assert "Do not weaponize weaknesses" in prompt
    assert "test credentials supplied by the user" in normalized_prompt
    assert "Do not guess credentials" in prompt
    assert "do not create a separate consolidation or reporting phase" in normalized_prompt
    assert "not a request for a separate consolidation" in normalized_policy
    assert "at least three endpoints" in policy


def test_web_modules_define_credential_coverage_phases_with_different_state_change_boundaries():
    web_prompt = (PLUGIN_ROOT / "web" / "execution_prompt.md").read_text(encoding="utf-8")
    web_policy = (PLUGIN_ROOT / "web" / "termination_policy.md").read_text(encoding="utf-8")
    recon_prompt = (PLUGIN_ROOT / "web_recon" / "execution_prompt.md").read_text(encoding="utf-8")
    recon_policy = (PLUGIN_ROOT / "web_recon" / "termination_policy.md").read_text(encoding="utf-8")

    assert "Unauthenticated and Per-Role Mapping" in web_policy
    assert web_policy.index("Unauthenticated and Per-Role Mapping") < web_policy.index(
        "Generate Attack Hypotheses"
    )
    assert "controller establishes authentication and supplies validated opaque credential IDs" in web_prompt
    assert "public sign-up flow may be used" in web_prompt
    assert "Access Context Mapping" in recon_policy
    assert "unauthenticated posture" in recon_policy
    assert "Do not guess credentials or automatically self-register" in recon_prompt
    assert "credential-ID-backed, read-only comparison only when" in recon_prompt
    assert "Use GET requests only" in " ".join(recon_prompt.split())
    assert "do not run account, role or tenant" in recon_policy
    assert "Do not automatically self-register, enumerate identifiers, or alter target state" in recon_policy
    assert "controller-owned inventory-synthesis task" in recon_policy
    assert "documentation use frozen task-local inventory snapshots" in recon_policy
    assert "new validated contexts may publish new snapshots" in recon_policy


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_web_phase_prose_uses_logical_references_without_numbered_dependencies(module):
    policy = (PLUGIN_ROOT / module / "termination_policy.md").read_text(encoding="utf-8")
    assert "not by phase number" in policy
    assert "Keep numeric IDs in structured workflow" in policy
    assert "artifact references remain authoritative for dependencies and evidence" in policy
    assert not re.search(r"\bphases?[\s-]+\d", policy, re.IGNORECASE)


def test_ctf_overlay_access_context_uses_credential_store_without_adding_an_assessment_phase():
    # CTF is now an overlay over the active module, which keeps access-context
    # ownership; the overlay must not add an assessment phase of its own.
    from modules.modes.ctf.prompts import load_ctf_overlay_prompt

    policy = load_ctf_overlay_prompt("termination_policy")
    assert "flag-confirmation phase" in policy
    assert "Authentication Coverage" not in policy


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_web_modules_preserve_explicit_url_scheme_and_port_scope(module):
    prompt = (PLUGIN_ROOT / module / "execution_prompt.md").read_text(encoding="utf-8")
    normalized = " ".join(prompt.split())

    assert "URL with a scheme and explicit port" in normalized
    assert "exact scheme, host, and port boundary" in normalized
    assert "enumerate other ports on the same host" in normalized
    assert "preserve explicit response status evidence" in normalized
    assert "Bare silent requests with no captured status are not sufficient evidence of absence" in normalized
    assert "HTTP" not in normalized


def _evaluator_guidance(module):
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    controller = MultiAgentWorkflowController.__new__(MultiAgentWorkflowController)
    controller.runtime = SimpleNamespace(config=SimpleNamespace(module=module))
    task = SimpleNamespace(
        recovery_context={"interactive_discovery": {"url": "https://target.test/account"}},
        acceptance=SimpleNamespace(basis=SimpleNamespace(
            procedure=SimpleNamespace(output_kind="inventory_manifest", methods=("browser", "analyze")),
        )),
    )
    return controller._task_evaluator_policy_guidance(task)


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_evaluator_policy_requires_structured_interactive_denial(module):
    guidance = " ".join(_evaluator_guidance(module).split())
    assert "attributes.interactive_denial" in guidance
    assert "401 or 403" in guidance
    assert "bound credential" in guidance
    assert "accessible_controls_remaining" in guidance
    assert "evidence_ref" in guidance
    assert "satisfied observation" in guidance
    assert "prose alone does not complete" in guidance.lower() or "prose only" in guidance.lower()
    assert "authorization correctness" in guidance
    assert "Python" in guidance


def test_web_review_policy_points_to_canonical_denial_guidance():
    # The full denial rule lives in one controller helper; the static file
    # only points at it, so assembled evaluator guidance carries the rule.
    policy = (PLUGIN_ROOT / "web" / "review_policy.md").read_text(encoding="utf-8")
    assert "controller-owned" in policy and "interactive-denial guidance" in policy
    assert "prose alone never" in policy
    guidance = " ".join(_evaluator_guidance("web").split())
    assert "attributes.interactive_denial" in guidance
    assert "accessible_controls_remaining" in guidance
    assert "never establishes authorization correctness" in guidance


def test_web_recon_evaluator_falls_back_to_task_policy_with_denial_marker():
    assert not (PLUGIN_ROOT / "web_recon" / "review_policy.md").is_file()
    # web_recon has no review_policy.md; the evaluator falls back to the
    # assembled task policy, which carries the canonical denial guidance.
    assert "attributes.interactive_denial" in _evaluator_guidance("web_recon")


def _assembled_controller(module, recovery_context):
    """Build a real controller/plan/task so tests inspect assembled prompts, not files."""
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.config.types import BudgetConfig
    from modules.tools.memory import (
        AcceptanceBasis,
        AcceptanceContract,
        AcceptanceCriterion,
        EvidenceRequirement,
        ExecutionRequirement,
        OperationTarget,
    )
    from tests.test_multi_agent_workflow import FakeState, Task, _plan, _runtime

    plan = _plan()
    plan.targets = [OperationTarget("target-1", "https://target.test", "network")]
    acceptance = AcceptanceContract(
        mode="outcome",
        basis=AcceptanceBasis(
            kind="procedure", description="Acquire", source_refs=["target:target-1"],
            procedure={"methods": ["browser", "analyze"], "limits": {"max_requests": 5},
                       "stop_condition": "first_limit_reached", "gap_policy": "record_unassessed",
                       "output_kind": "inventory_manifest"},
        ),
        criteria=[AcceptanceCriterion(
            id="criterion-1", description="Exercise the assigned surface",
            evidence_requirements=[EvidenceRequirement(kind="inventory_manifest")],
            execution_requirements=[ExecutionRequirement(
                id="req-1", description="Exercise assigned surface",
                subject_ref="https://target.test/account", capabilities=["request"],
            )],
        )],
    )
    task = Task(
        task_uid="assembled", title="Exercise assigned surface", phase=1, status="active",
        objective="Exercise https://target.test/account as the assigned identity",
        target_ids=["target-1"], target_scope="all", acceptance=acceptance,
        recovery_context=recovery_context,
    )
    runtime = _runtime()
    runtime.config.module = module
    controller = MultiAgentWorkflowController(
        runtime=runtime, budget=BudgetConfig(max_duration_minutes=60),
        state_store=FakeState(plan, [task]),
    )
    return controller, plan, task


REASONS = ("`missing_output`", "`unresolved_lineage`", "`missing_execution`", "`missing_identity`")


def _assert_canonical_lineage_identity(prompt):
    normalized = " ".join(prompt.split())
    assert "Controller-owned lineage, execution receipts, and identity" in normalized
    for reason in REASONS:
        assert reason in normalized
    assert "No receipt tool exists" in normalized
    assert "Never infer lineage from filenames" in normalized
    assert "HTTP-only authentication never establishes browser identity" in normalized
    assert "browser identity is controller-verified per bound credential" in normalized
    assert "contract_inconsistent` and `source_error" in normalized or "contract_inconsistent" in normalized


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_assembled_builder_critic_and_revision_carry_canonical_lineage_identity_rules(module):
    controller, plan, task = _assembled_controller(module, {})
    draft = {"prompt": "Exercise the assigned surface and retain evidence.", "tools": [], "shell_commands": []}
    prompts = {
        "builder": controller._task_prompt_builder_prompt(plan, plan.phases[0], task),
        "critic": controller._task_prompt_critic_prompt(plan, plan.phases[0], task, draft),
        "revision": controller._task_prompt_revision_prompt(
            plan, plan.phases[0], task, draft, ["Clarify the assigned action."]),
    }
    for name, prompt in prompts.items():
        _assert_canonical_lineage_identity(prompt)
        # Receipt-tool mentions are prohibitions only ("No receipt tool exists",
        # "do not call ... a receipt tool"), never an instruction to call one.
        assert "receipt tool (none exists)" in prompt or "No receipt tool exists" in prompt, name
    assert "Do not require the executor to reconstruct lineage" in prompts["builder"]
    assert "Reject drafts that require lineage or provenance reconstruction" in prompts["critic"]
    assert "HTTP authentication alone does not establish browser identity" in prompts["builder"]
    assert "HTTP authentication alone does not establish browser identity" in prompts["critic"]


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_assembled_executor_contract_and_continuation_distinguish_reasons(module):
    controller, plan, task = _assembled_controller(module, {})
    contract = controller._task_executor_contract(
        task, {"http_request", "record_task_acceptance", "read_artifact"}, plan=plan,
        task_policy=controller._task_policy_guidance(task),
    )
    _assert_canonical_lineage_identity(contract)
    continuation = controller._task_executor_critic_guidance(
        plan, task, ["criterion-1"], [], next_cycle=2)
    normalized = " ".join(continuation.split())
    for reason in REASONS:
        assert reason in normalized
    assert "publish only from retained references" in normalized
    assert "execute only the frozen method and subject" in normalized
    assert "exercise only the missing identities named below" in normalized
    assert "Do not reconstruct lineage or call a receipt tool" in normalized


def test_interactive_denial_guidance_only_for_interactive_or_mapping_assemblies():
    controller, plan, interactive = _assembled_controller("web", {
        "interactive_discovery": {"url": "https://target.test/account"},
        "supplemental_inventory": {"target": "https://target.test", "role": "user"},
        "phase_task_contract": {"task_role": "mapping"},
    })
    builder = controller._task_prompt_builder_prompt(plan, plan.phases[0], interactive)
    assert "attributes.interactive_denial" in builder
    assert "accessible_controls_remaining: false" in builder
    assert "Python re-verifies identity" in builder
    assert "prose alone does not complete" in builder
    _plain_controller, _plain_plan, plain = _assembled_controller("web", {})
    plain_builder = _plain_controller._task_prompt_builder_prompt(_plain_plan, _plain_plan.phases[0], plain)
    assert "attributes.interactive_denial" not in plain_builder


def test_closure_only_policy_guidance_carries_canonical_lineage_identity_rules():
    controller, _plan, task = _assembled_controller("web", {})
    _assert_canonical_lineage_identity(controller._task_policy_guidance(task, closure_only=True))


def test_credential_guidance_states_http_does_not_establish_browser_identity():
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

    guidance = MultiAgentWorkflowController._credential_execution_guidance({"authenticated_http_request"})
    assert "HTTP authentication contexts do not establish browser identity" in guidance
    assert "controller verifies browser identity per bound credential" in guidance


def test_assembled_evaluator_prompt_distinguishes_reasons_and_owns_receipts():
    controller, plan, task = _assembled_controller("web", {})
    prompt = controller._task_evaluator_prompt(plan, plan.phases[0], task, acceptance_results=[])
    normalized = " ".join(prompt.split())
    _assert_canonical_lineage_identity(prompt)
    assert "do not ask the executor to produce a receipt" in normalized
    assert "publication-only" in normalized
    assert "`missing_execution` (resolver reasons" in normalized
    assert "blocked and must not be repaired by guessing" in normalized


def test_publication_only_repair_prompt_is_scoped_and_execution_recovery_routes_distinctly():
    from tests.test_multi_agent_workflow import _evidence_repair_task

    controller, plan, task = _evidence_repair_task({
        "pub": {"reason": "unresolved_lineage"},
        "exec": {"reason": "missing_capability", "missing_capabilities": ["request"]},
    })
    prompt = controller._publication_only_repair_prompt(
        plan, task, [{"reference": "artifact:artifacts/source.txt", "source": "tool_outcome"}], next_cycle=2)
    assert "- pub (unresolved_lineage)" in prompt
    assert "- exec (" not in prompt
    assert "read_artifact" in prompt and "search_artifact" in prompt and "get_inventory_item" in prompt
    assert "Do not call record_task_acceptance." in prompt
    assert "run shell or HTTP tools" in prompt

    recovery = controller._execution_prerequisite_recovery_prompt(plan, task, [], next_cycle=2)
    assert "pub (unresolved_lineage)" in recovery and "exec (missing_capability)" in recovery
    assert "controller re-validates the producer chain" in recovery

    blocked_controller, blocked_plan, blocked_task = _evidence_repair_task({
        "pub": {"reason": "contract_inconsistent"},
        "exec": {"reason": "matched"},
    })
    blocked = blocked_controller._execution_prerequisite_recovery_prompt(blocked_plan, blocked_task, [], next_cycle=2)
    assert "pub (contract_inconsistent)" in blocked
    assert "Issue a corrected request" not in blocked
    assert "Leave acceptance incomplete with a precise coverage gap" in blocked
    assert "exercise only missing identities" not in blocked

    output_prompt = blocked_controller._output_prerequisite_recovery_prompt(blocked_plan, blocked_task, [], next_cycle=2)
    assert "Do not call or attempt to describe record_task_acceptance" in output_prompt
    assert "reconstruct lineage" not in output_prompt


def test_evaluator_synthesis_recovery_is_closure_only_without_bookkeeping():
    controller, plan, task = _assembled_controller("web", {})
    prompt = controller._evaluator_synthesis_recovery_prompt(
        plan, task, [{"reference": "artifact:artifacts/retained.txt", "source": "tool_outcome"}],
        "Use retained evidence to correct the terminal content.", next_cycle=2)
    assert "closure repair, not a new investigation" in prompt
    assert "Do not perform discovery" in prompt
    assert "receipt tool" not in prompt.lower()
    assert "reconstruct lineage" not in prompt.lower()


def test_ctf_policy_requires_artifact_backed_flag_without_worker_termination():
    from modules.modes.ctf.config import FlagConfig
    from modules.modes.ctf.prompts import load_ctf_execution_prompt, load_ctf_overlay_prompt

    prompt = load_ctf_execution_prompt(FlagConfig(ctf_mode=True, flag_format=r"ZZ-\d+", flag_length=6))
    policy = load_ctf_overlay_prompt("termination_policy")

    assert "call `discover_flag_candidates` with that artifact" in " ".join(prompt.split())
    assert "do not claim or perform task, phase, or operation termination" in " ".join(prompt.split())
    assert "Confidence below 80%" in prompt
    assert "objective_dependent" in policy
    assert "flag_format" in prompt or "ZZ-" in prompt
    assert "Coverage Closure" not in policy
    assert "coverage tasks" not in prompt


@pytest.mark.parametrize("module", ("web", "web_recon"))
def test_assembled_correction_builder_and_executor_carry_canonical_lineage_identity_rules(module):
    controller, plan, task = _assembled_controller(
        module, {"inventory_source_correction_active": True})
    builder = controller._task_prompt_builder_prompt(plan, plan.phases[0], task)
    executor = controller._task_executor_contract(
        task, {"read_artifact", "editor", "record_task_acceptance"}, plan=plan,
        task_policy=controller._task_policy_guidance(task),
    )
    for prompt in (builder, executor):
        _assert_canonical_lineage_identity(prompt)
        assert prompt.count("## Controller-owned lineage, execution receipts, and identity") == 1
        assert "Artifact correction only" in prompt
        assert "Do not perform target requests" in prompt


def test_continuation_guidance_names_reason_and_missing_identities():
    from tests.test_multi_agent_workflow import _evidence_repair_task

    controller, plan, task = _evidence_repair_task({
        "ident": {"reason": "missing_identity", "missing_identities": ["cred-user", "cred-admin"]},
        "pub": {"reason": "missing_output"},
        "exec": {"reason": "matched"},
    })
    guidance = " ".join(controller._task_executor_critic_guidance(
        plan, task, ["criterion"], [], next_cycle=2).split())
    assert "ident: missing_identity" in guidance
    assert "cred-user" in guidance and "cred-admin" in guidance
    assert "pub: missing_output" in guidance
    assert "exercise only the missing identities named below" in guidance

    # A missing_identity diagnostic without reported identities must not be
    # presented as if identities were named.
    unnamed_controller, unnamed_plan, unnamed_task = _evidence_repair_task({
        "ident": {"reason": "missing_identity"},
        "pub": {"reason": "matched"},
        "exec": {"reason": "matched"},
    })
    unnamed = " ".join(unnamed_controller._task_executor_critic_guidance(
        unnamed_plan, unnamed_task, ["criterion"], [], next_cycle=2).split())
    assert "ident: missing_identity" in unnamed
    assert "no missing identities reported; do not invent identities" in unnamed


def test_assembled_bounded_repair_carries_canonical_lineage_identity_rules_once():
    controller, plan, task = _assembled_controller("web", {})
    prompt = controller._task_prompt_bounded_repair_prompt(
        plan, plan.phases[0], task,
        {"prompt": "Exercise the assigned surface.", "tools": [], "shell_commands": []},
        ["Clarify the assigned action."],
    )
    _assert_canonical_lineage_identity(prompt)
    assert prompt.count("## Controller-owned lineage, execution receipts, and identity") == 1
    assert "Repair this task execution prompt exactly once" in prompt
    assert "## Critic feedback" in prompt


def test_deterministic_fallback_assembled_via_executor_contract_append_carries_canonical_rules():
    # _run_task appends _task_executor_contract(task_policy=_task_policy_guidance(task))
    # to the deterministic fallback spec; assert the assembled prompt, not the
    # isolated fallback spec, which on its own carries no task policy.
    controller, plan, task = _assembled_controller("web", {})
    fallback = controller._deterministic_task_prompt_spec(
        plan, plan.phases[0], task, RuntimeError("prompt build failed"))
    assert "Controller-owned lineage, execution receipts, and identity" not in fallback["prompt"]
    assembled = (
        fallback["prompt"].rstrip() + "\n\n"
        + controller._task_executor_contract(
            task, {"http_request", "read_artifact", "record_task_acceptance"}, plan=plan,
            execution_state=controller._controller_execution_state(task),
            task_policy=controller._task_policy_guidance(task),
        )
        + "\n\n" + controller._tool_selection_policy()
    )
    _assert_canonical_lineage_identity(assembled)
    assert assembled.count("## Controller-owned lineage, execution receipts, and identity") == 1
    assert "prompt build failed" in assembled


def test_evaluator_decision_only_routes_distinct_reasons_without_duplicating_helper():
    controller, plan, task = _assembled_controller("web", {})
    prompt = controller._task_evaluator_prompt(plan, plan.phases[0], task, decision_only=True)
    normalized = " ".join(prompt.split())
    for reason in REASONS:
        assert reason in normalized
    assert "`missing_output` (execution matched, publish only)" in normalized
    assert "`missing_identity` (unavailable identity) requires only the named missing identities" in normalized
    assert "blocked and must not be repaired by guessing" in normalized
    assert "Do not execute or continue the task" in normalized
    assert "Return JSON only" in normalized
    # decision_only is a second-stage prompt appended after the investigation
    # prompt, so it restates reason routing in its decision contract instead
    # of re-appending the full canonical helper.
    assert "## Controller-owned lineage, execution receipts, and identity" not in prompt
    investigation = controller._task_evaluator_prompt(
        plan, plan.phases[0], task, investigation=True)
    _assert_canonical_lineage_identity(investigation)


def test_web_recon_closure_only_policy_guidance_carries_canonical_lineage_identity_rules():
    # web_recon has no repair_policy.md, so closure_only uses the generic
    # retained-evidence fallback, which must still carry the helper.
    controller, _plan, task = _assembled_controller("web_recon", {})
    _assert_canonical_lineage_identity(controller._task_policy_guidance(task, closure_only=True))


def test_publication_only_cycle_receives_only_publication_tools(monkeypatch):
    import json

    from modules.agents import multi_agent_workflow as workflow_mod
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.config.types import BudgetConfig
    from modules.tools.memory import AcceptanceResult
    from tests.test_multi_agent_workflow import (
        FakeState,
        _acceptance_gate_task,
        _runtime,
        retained_work_runner,
    )

    plan, task = _acceptance_gate_task({
        "pub": {"reason": "missing_output", "missing_capabilities": [], "missing_identities": []},
        "exec": {"reason": "matched", "missing_capabilities": [], "missing_identities": []},
    })
    state = FakeState(plan, tasks=[task], acceptance_complete=False)
    state.acceptance_results[task.task_uid] = [AcceptanceResult(
        criterion_id="criterion-1", status="satisfied", disposition="observation",
        summary="Accepted", evidence_refs=("artifact:artifacts/retained.txt",),
    )]
    calls = []

    def text_runner(role, _prompt, _tools, _system_prompt):
        if role == "task_prompt_builder":
            return json.dumps({"prompt": "request endpoint", "tools": [
                "shell", "editor", "read_artifact", "record_task_acceptance", "store_observation",
            ]})
        raise AssertionError(role)

    def work_runner(_role, prompt, tools, _system, _policy):
        calls.append((prompt, {workflow_mod.get_tool_name(tool) for tool in tools}))
        return workflow_mod.TaskExecutorCycleResult(text="cycle", outcomes=[])

    monkeypatch.setattr(MultiAgentWorkflowController, "_refine_worker_flow", lambda *_a, **_k: [])
    controller = MultiAgentWorkflowController(
        runtime=_runtime(env_ints={"CYBER_WORKFLOW_TASK_EXECUTION_CYCLES": 2}),
        budget=BudgetConfig(max_duration_minutes=60), state_store=state, text_runner=text_runner,
        work_runner=work_runner, executor_session_factory=retained_work_runner(work_runner),
    )
    monkeypatch.setattr(controller, "_resolve_controller_execution_evidence", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        controller, "_acceptance_recovery_context",
        lambda *_args, **_kwargs: [{"reference": "artifact:artifacts/retained.txt", "source": "prior_acceptance"}],
    )
    controller._run_task(plan, plan.phases[0], task)
    assert len(calls) == 2
    assert "Publication-Only Evidence Repair" in calls[1][0]
    # Assert the actual tool set handed to the publication-only cycle, not
    # only the prompt text: it must be a subset of the publication-only
    # allow-list and must exclude execution/acceptance tools.
    assert calls[1][1] <= set(workflow_mod._PUBLICATION_ONLY_RECOVERY_TOOL_NAMES)
    assert "shell" not in calls[1][1]
    assert "record_task_acceptance" not in calls[1][1]
    assert "http_request" not in calls[1][1]

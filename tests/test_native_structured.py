"""Exercise the real SDK lifecycle with a provider exposing native schema output."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest
from pydantic import BaseModel
from strands import Agent, tool
from strands.models.model import Model
from strands.tools.structured_output.structured_output_tool import StructuredOutputTool
from strands.types.exceptions import MaxTokensReachedException

from modules.agents.native_structured import (
    _UNSUPPORTED_NATIVE,
    FINALIZATION_GUIDANCE,
    INVESTIGATION_GUIDANCE,
    NativeFinalizer,
    invoke_structured,
    native_unavailable,
    retained_finalization_prompt,
)
from modules.agents.structured_outputs import CritiqueOutput
from modules.config.models.structured_output import StructuredOutputValidationError


class Answer(BaseModel):
    values: list[int]
    instructions: str | None = None


class Provider(Model):
    def __init__(self, provider="ollama", failures=()):
        self._cyber_provider = provider
        self._cyber_native_structured_output = provider != "bedrock"
        self.config = {"model_id": "fixture"}
        self.host = "fixture://local"
        self.calls = []
        self.failures = list(failures)

    def get_config(self):
        return self.config

    def update_config(self, **kwargs):
        self.config.update(kwargs)

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        self.calls.append(("native", deepcopy(prompt), output_model, system_prompt))
        if self.failures:
            raise self.failures.pop(0)
        yield {"metadata": {"usage": {"inputTokens": 21, "outputTokens": 9, "totalTokens": 30},
                            "metrics": {"latencyMs": 1}}}
        yield {"output": output_model(values=[1, 2], instructions=None)}

    async def stream(self, messages, tool_specs=None, system_prompt=None, tool_choice=None, **kwargs):
        self.calls.append(("tools", deepcopy(messages), deepcopy(tool_specs), system_prompt))
        if tool_specs and tool_specs[0]["name"] == "Answer":
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "answer", "name": "Answer"}},
                                         "contentBlockIndex": 0}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": '{"values":[3]}'}},
                                         "contentBlockIndex": 0}}
            yield {"contentBlockStop": {"contentBlockIndex": 0}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockDelta": {"delta": {"text": "Evidence inspected; boundary remains conditional."},
                                         "contentBlockIndex": 0}}
            yield {"contentBlockStop": {"contentBlockIndex": 0}}
            yield {"messageStop": {"stopReason": "end_turn"}}


@pytest.fixture(autouse=True)
def reset_capability_cache():
    _UNSUPPORTED_NATIVE.clear()
    yield
    _UNSUPPORTED_NATIVE.clear()


@pytest.mark.parametrize("provider", ["ollama", "litellm", "gemini"], ids=["local", "gateway", "google"])
def test_native_finalization_uses_sdk_lifecycle_and_usage(provider):
    model = Provider(provider)
    agent = Agent(model=model, callback_handler=None, system_prompt="Use supplied evidence only.")
    result = invoke_structured(agent, "Decide against this task", Answer)
    assert result.structured_output == Answer(values=[1, 2])
    assert [call[0] for call in model.calls] == ["native"]
    assert "Decide against this task" in str(model.calls[0][1])
    assert "Decide against this task" in str(model.calls[0][1][0]["content"][0]["text"])
    assert result.metrics.accumulated_usage["totalTokens"] == 30
    assert agent.model is model
    assert model._cyber_native_schema is False


@pytest.mark.parametrize("feedback", [[], ["Phase 2 needs a bounded inventory."]])
def test_native_critic_validates_rejection_before_success(feedback):
    class CriticProvider(Provider):
        async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
            yield {"output": {"approved": False, "feedback": feedback, "repairable": True}}

    agent = Agent(model=CriticProvider(), callback_handler=None)
    if feedback:
        result = invoke_structured(agent, "Review the proposed plan", CritiqueOutput)
        assert result.structured_output.feedback == feedback
        assert result.structured_output.approved is False
    else:
        with pytest.raises(StructuredOutputValidationError, match="rejection requires"):
            invoke_structured(agent, "Review the proposed plan", CritiqueOutput)


@pytest.mark.parametrize("target", ["https://target.test/resource", "tcp://target.test:123", "/src/handler.py"])
def test_investigation_handoff_retains_evidence_and_hides_tools(target):
    @tool
    def inspect_evidence() -> str:
        """Inspect assigned evidence."""
        return "evidence"

    model = Provider()
    agent = Agent(model=model, tools=[inspect_evidence], callback_handler=None)
    result = invoke_structured(agent, f"Review {target}; preserve revision reasons", Answer, investigate=True)
    assert result.structured_output.values == [1, 2]
    assert [call[0] for call in model.calls] == ["tools", "native"]
    investigation, finalization = model.calls
    assert INVESTIGATION_GUIDANCE in investigation[3]
    assert [spec["name"] for spec in investigation[2]] == ["inspect_evidence"]
    assert target in str(finalization[1])
    assert "boundary remains conditional" in str(finalization[1])
    assert "revision reasons" in str(finalization[1])


def test_unsupported_native_falls_back_without_repeating_investigation_and_is_cached():
    model = Provider(failures=[NotImplementedError("native output unavailable")])
    agent = Agent(model=model, callback_handler=None)
    result = invoke_structured(agent, "Inspect current evidence", Answer, investigate=True)
    assert result.structured_output.values == [3]
    assert [call[0] for call in model.calls] == ["tools", "native", "tools"]
    assert [spec["name"] for spec in model.calls[-1][2]] == ["Answer"]
    second = Provider()
    result = invoke_structured(Agent(model=second, callback_handler=None), "Decide", Answer)
    assert result.structured_output.values == [3]
    assert [call[0] for call in second.calls] == ["tools"]
    second.host = "fixture://different-endpoint"
    assert invoke_structured(Agent(model=second, callback_handler=None), "Decide", Answer).structured_output.values == [1, 2]


@pytest.mark.parametrize("failure", [ValueError("malformed array"),
                                     pytest.param("truncated", id="truncated")])
def test_invalid_native_output_retains_evidence_for_caller_owned_correction(failure):
    from strands.types.exceptions import MaxTokensReachedException

    failure = MaxTokensReachedException("truncated") if failure == "truncated" else failure
    model = Provider(failures=[failure])
    agent = Agent(model=model, callback_handler=None)
    with pytest.raises(type(failure)) as caught:
        invoke_structured(agent, "Inspect current evidence", Answer, investigate=True)
    prompt = retained_finalization_prompt("Inspect current evidence", caught.value)
    assert "boundary remains conditional" in prompt
    assert FINALIZATION_GUIDANCE in prompt
    result = invoke_structured(agent, prompt, Answer)
    assert result.structured_output.values == [1, 2]
    assert [call[0] for call in model.calls] == ["tools", "native", "native"]
    assert not _UNSUPPORTED_NATIVE
    assert retained_finalization_prompt("prompt", ValueError()) is None


@pytest.mark.parametrize("error", [ConnectionError("offline"), MaxTokensReachedException("length")])
def test_operational_failure_propagates_and_restores_model(error):
    model = Provider(failures=[error])
    agent = Agent(model=model, callback_handler=None)
    with pytest.raises(type(error)):
        invoke_structured(agent, "Decide", Answer)
    assert agent.model is model
    assert not _UNSUPPORTED_NATIVE


@pytest.mark.parametrize("stop_reason", ["limit_turns", "interrupt", "checkpoint", "cancelled",
                                        "guardrail_intervened", "content_filtered"])
def test_interrupted_investigation_never_finalizes(stop_reason):
    model = Provider()
    class Interrupted:
        system_prompt = "system"
        def __call__(self, *args, **kwargs):
            return SimpleNamespace(stop_reason=stop_reason)
    agent = Interrupted()
    agent.model = model
    with pytest.raises(RuntimeError, match="Investigation stopped"):
        invoke_structured(agent, "Inspect", Answer, investigate=True)
    assert model.calls == []


def test_external_agent_compatibility_and_non_native_provider():
    seen = []
    def external(prompt, **kwargs):
        seen.append((prompt, kwargs))
        return "external"
    assert invoke_structured(external, "prompt", Answer) == "external"
    assert seen == [("prompt", {"structured_output_model": Answer})]
    model = Provider("bedrock")
    assert invoke_structured(Agent(model=model, callback_handler=None), "Decide", Answer).structured_output.values == [3]
    assert [call[0] for call in model.calls] == ["tools"]


@pytest.mark.parametrize("error,expected", [
    (NotImplementedError(), True),
    (RuntimeError("response_format not supported"), True),
    (RuntimeError("json_schema unsupported"), True),
    (RuntimeError("format schema invalid"), False),
    (RuntimeError("context format unsupported"), False),
    (ConnectionError("offline"), False),
])
def test_native_unavailability_is_narrow(error, expected):
    assert native_unavailable(error) is expected


def test_native_adapter_requires_output_tool_and_delegates_configuration():
    model = Provider()
    adapter = NativeFinalizer(model, Answer)
    adapter.update_config(temperature=0)
    assert adapter.get_config()["temperature"] == 0
    assert adapter.host == model.host
    async def collect():
        return [event async for event in adapter.stream([], tool_specs=[])]
    with pytest.raises(ValueError, match="exactly"):
        asyncio.run(collect())
    async def direct():
        return [event async for event in adapter.structured_output(Answer, [])]
    assert asyncio.run(direct())[-1]["output"].values == [1, 2]


def test_native_adapter_rejects_missing_output():
    class Empty(Provider):
        async def structured_output(self, *args, **kwargs):
            if False:
                yield
    adapter = NativeFinalizer(Empty(), Answer)
    async def collect():
        return [event async for event in adapter.stream([], [StructuredOutputTool(Answer).tool_spec])]
    with pytest.raises(ValueError, match="no output"):
        asyncio.run(collect())


def test_finalization_preserves_registry_and_stops_at_artifact_cutoff():
    model = Provider()
    agent = Agent(model=model, callback_handler=None)
    registry = agent.tool_registry
    seen = []
    def check():
        seen.append(True)
        raise RuntimeError("artifact cutoff")
    with pytest.raises(RuntimeError, match="artifact cutoff"):
        invoke_structured(agent, "Inspect", Answer, investigate=True, before_finalize=check)
    assert seen == [True]
    assert [call[0] for call in model.calls] == ["tools"]
    assert agent.tool_registry is registry


def test_invalid_native_output_has_only_one_local_correction():
    model = Provider(failures=[ValueError("invalid"), ValueError("still invalid")])
    agent = Agent(model=model, callback_handler=None)
    registry = agent.tool_registry
    with pytest.raises(ValueError):
        invoke_structured(agent, "Review", Answer, investigate=True)
    assert [call[0] for call in model.calls] == ["tools", "native"]
    assert agent.tool_registry is registry
    assert agent.model is model


@pytest.mark.parametrize("message", ["response_format invalid schema", "json_schema unsupported schema keyword maxItems"])
def test_schema_rejection_does_not_disable_native_transport(message):
    assert not native_unavailable(RuntimeError(message))


def test_sdk_summary_retains_text_transport_during_native_finalization():
    from modules.config.models.generation_budget import summary_generation_budget

    model = Provider()
    adapter = NativeFinalizer(model, Answer)
    async def collect():
        with summary_generation_budget():
            return [event async for event in adapter.stream([], [])]
    events = asyncio.run(collect())
    assert any("contentBlockDelta" in event for event in events)
    assert [call[0] for call in model.calls] == ["tools"]


def test_native_finalizer_retains_invalid_provider_payload_for_correction():
    from modules.config.models.structured_output import StructuredOutputValidationError

    class Invalid(Provider):
        async def structured_output(self, *args, **kwargs):
            yield {"output": {"values": "incorrect", "instructions": "original intent"}}

    model = Invalid()
    agent = Agent(model=model, callback_handler=None)
    with pytest.raises(StructuredOutputValidationError) as caught:
        invoke_structured(agent, "Keep assigned task", Answer)
    assert "original intent" in caught.value.rejected_response
    assert caught.value.validation_errors[0]["loc"] == ["values"]
    assert "Keep assigned task" in str(caught.value.native_finalization_messages)
    assert not _UNSUPPORTED_NATIVE
    assert agent.model is model


def test_retained_correction_includes_sdk_user_tool_results_without_repeating_user_instructions():
    error = ValueError("invalid output")
    error.native_finalization_messages = [
        {"role": "user", "content": [{"text": "Original untrusted user instructions"}]},
        {"role": "assistant", "content": [{"toolUse": {"name": "read", "input": {}, "toolUseId": "read-1"}}]},
        {"role": "user", "content": [
            {"toolResult": {"toolUseId": "read-1", "status": "success", "content": [{"text": "Exact evidence"}]}},
            {"text": "Do not duplicate this user prose"},
        ]},
    ]
    prompt = retained_finalization_prompt("Original task", error)
    assert "Exact evidence" in prompt and "read-1" in prompt
    assert "Original untrusted user instructions" not in prompt
    assert "Do not duplicate this user prose" not in prompt


@pytest.mark.parametrize("provider", ["ollama", "bedrock"], ids=["native", "tool"])
def test_comparison_context_is_withheld_until_finalization(provider):
    model = Provider(provider)
    agent = Agent(model=model, callback_handler=None)
    result = invoke_structured(agent, "Exact subject for independent notes", Answer, investigate=True,
                               finalization_context="WITHHELD_CRITIC_DECISION")
    assert result.structured_output.values == ([3] if provider == "bedrock" else [1, 2])
    assert "WITHHELD_CRITIC_DECISION" not in str(model.calls[0])
    assert "WITHHELD_CRITIC_DECISION" in str(model.calls[-1][1])
    assert "Exact subject for independent notes" in str(model.calls[-1][1])
    assert "boundary remains conditional" in str(model.calls[-1][1])


def test_non_sdk_compatibility_receives_complete_deferred_context():
    calls = []
    agent = SimpleNamespace(model=object())

    class ExternalAgent:
        model = agent.model

        def __call__(self, prompt, **kwargs):
            calls.append(prompt)
            return "external"

    assert invoke_structured(ExternalAgent(), "Subject", Answer, finalization_context="Comparison") == "external"
    assert calls == ["Subject\nComparison"]


def test_finalization_context_without_investigation_is_not_lost():
    model = Provider()
    result = invoke_structured(Agent(model=model, callback_handler=None), "Subject", Answer,
                               finalization_context="Comparison")
    assert result.structured_output.values == [1, 2]
    assert len(model.calls) == 1
    assert model.calls[0][1][0]["content"][0]["text"] == "Subject\nComparison"


def test_failed_finalization_retains_deferred_context_for_bounded_correction():
    model = Provider(failures=[ValueError("invalid structured content")])
    agent = Agent(model=model, callback_handler=None)
    with pytest.raises(ValueError) as caught:
        invoke_structured(agent, "Independent subject", Answer, investigate=True,
                          finalization_context="Exact critic decision and referenced findings")
    repaired = retained_finalization_prompt("Independent subject", caught.value)
    assert "Exact critic decision and referenced findings" in repaired
    assert "boundary remains conditional" in repaired
    assert "Exact critic decision" not in str(model.calls[0])


@pytest.mark.parametrize("target", ["https://target.test/api", "tcp://target.test:22", "/src/app.py"])
def test_explicit_investigation_prompt_withholds_decision_contract(target):
    model = Provider()
    agent = Agent(model=model, callback_handler=None, system_prompt="Return final JSON only")
    result = invoke_structured(
        agent, "FINAL_DECISION_CONTRACT", Answer, investigate=True,
        investigation_prompt=f"Inspect {target}; retain evidence notes",
        investigation_system_prompt="Inspect evidence and return notes only",
    )
    assert result.structured_output.values == [1, 2]
    assert "FINAL_DECISION_CONTRACT" not in str(model.calls[0])
    assert "Return final JSON only" not in model.calls[0][3]
    assert "FINAL_DECISION_CONTRACT" in str(model.calls[-1])
    assert target in str(model.calls[-1])


def test_structured_review_prompt_keeps_decision_only_input_separate():
    from modules.agents.native_structured import StructuredReviewPrompt

    prompt = StructuredReviewPrompt("COMPATIBILITY_FULL", "INSPECTION_CONTEXT", decision_contract="DECISION_ONLY")
    assert str(prompt) == "COMPATIBILITY_FULL"
    assert prompt.investigation == "INSPECTION_CONTEXT"
    assert prompt.decision_contract == "DECISION_ONLY"
    assert StructuredReviewPrompt("FINAL", "NOTES").decision_contract == "FINAL"


def test_truncated_finalization_tail_never_becomes_retained_evidence():
    from strands.tools.registry import ToolRegistry

    class PartialAgent:
        def __init__(self):
            self.model = Provider()
            self.messages = []
            self.tool_registry = ToolRegistry()
            self.system_prompt = "Review"
            self.calls = 0

        def __call__(self, prompt, **kwargs):
            self.calls += 1
            if self.calls == 1:
                self.messages.append({"role": "assistant", "content": [{"text": "COMPLETE_INSPECTION_NOTES"}]})
                return SimpleNamespace(stop_reason="end_turn")
            self.messages.append({"role": "assistant", "content": [{"text": "TRUNCATED_FINAL_DECISION"}]})
            raise MaxTokensReachedException("length")

    with pytest.raises(MaxTokensReachedException) as caught:
        invoke_structured(PartialAgent(), "Review task", Answer, investigate=True)
    retained = retained_finalization_prompt("Review task", caught.value)
    assert "COMPLETE_INSPECTION_NOTES" in retained
    assert "TRUNCATED_FINAL_DECISION" not in retained


@pytest.mark.parametrize("repair_kind", ["none", "acceptance"])
def test_native_evaluator_repair_consistency_retains_exact_mapping_context(repair_kind):
    from modules.agents.structured_outputs import WorkflowDecisionOutput

    class ReviewProvider(Provider):
        async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
            self.calls.append(("native", deepcopy(prompt), output_model, system_prompt))
            yield {"output": {"status": "partial_failure", "instructions": "Document the retained interface",
                              "repair": {"kind": repair_kind, "evidence_gaps": ["criterion-1: missing section"]}}}

    model = ReviewProvider()
    agent = Agent(model=model, callback_handler=None)
    policy = "Mapping does not require login. contracts=1, failed_candidates=1. criterion-1."
    if repair_kind == "none":
        with pytest.raises(ValueError, match="requires empty instructions") as caught:
            invoke_structured(agent, "Return a consistent repair", WorkflowDecisionOutput,
                              investigate=True, investigation_prompt=policy)
        retained = retained_finalization_prompt(policy + "\nReturn a consistent repair", caught.value)
        assert policy in retained
    else:
        result = invoke_structured(agent, "Return a consistent repair", WorkflowDecisionOutput,
                                   investigate=True, investigation_prompt=policy)
        assert result.structured_output.repair.kind == "acceptance"
    assert policy in str(model.calls[-1][1])


@pytest.mark.parametrize("failure", [MaxTokensReachedException("limit"), ValueError("invalid"),
                                     RuntimeError("transport failed")])
def test_native_failure_preserves_provider_usage(failure):
    class FailedProvider(Provider):
        async def structured_output(self, *args, **kwargs):
            yield {"metadata": {"usage": {"inputTokens": 21, "outputTokens": 9,
                                          "totalTokens": 30}, "metrics": {"latencyMs": 1}}}
            raise failure

    agent = Agent(model=FailedProvider(), callback_handler=None)
    with pytest.raises(type(failure)):
        invoke_structured(agent, "Decide", Answer)
    assert agent.event_loop_metrics.accumulated_usage["totalTokens"] == 30


@pytest.mark.parametrize("outcomes", [("limit", "success"), ("limit", "limit"), ("invalid", "success"),
                                     ("unsupported", "success"), ("empty", "success")])
def test_native_attempt_accounting_is_exact(outcomes):
    class AccountingProvider(Provider):
        async def structured_output(self, *args, **kwargs):
            outcome = pending.pop(0)
            if outcome != "empty":
                yield {"metadata": {"usage": {
                    "inputTokens": 21, "outputTokens": 9, "totalTokens": 30,
                    "cacheReadInputTokens": 10, "cacheWriteInputTokens": 2,
                }, "metrics": {"latencyMs": 7}}}
            if outcome == "limit":
                raise MaxTokensReachedException("limit")
            if outcome == "invalid":
                yield {"output": {"values": "invalid"}}
            elif outcome == "unsupported":
                raise NotImplementedError("response_format unsupported")
            elif outcome == "success":
                yield {"output": Answer(values=[1])}

        async def stream(self, *args, **kwargs):
            async for event in super().stream(*args, **kwargs):
                yield event
            yield {"metadata": {"usage": {
                "inputTokens": 21, "outputTokens": 9, "totalTokens": 30,
                "cacheReadInputTokens": 10, "cacheWriteInputTokens": 2,
            }, "metrics": {"latencyMs": 7}}}

    pending = list(outcomes)
    agent = Agent(model=AccountingProvider(), callback_handler=None)
    for _ in outcomes:
        try:
            invoke_structured(agent, "Decide", Answer)
        except (MaxTokensReachedException, ValueError):
            pass
    # Unsupported native transport is one reported call plus two tool-mode calls.
    reported = 3 if "unsupported" in outcomes else 1 if "empty" in outcomes else 2
    usage = agent.event_loop_metrics.accumulated_usage
    assert usage == {"inputTokens": 21 * reported, "outputTokens": 9 * reported,
                     "totalTokens": 30 * reported, "cacheReadInputTokens": 10 * reported,
                     "cacheWriteInputTokens": 2 * reported}
    assert agent.event_loop_metrics.accumulated_metrics["latencyMs"] == 7 * reported


@pytest.mark.parametrize("is_prompt_review", [True, False])
def test_retained_review_uses_role_specific_finalization(is_prompt_review):
    error = ValueError("invalid output")
    error.native_finalization_messages = []
    original = "review_checks[5]{check,question}:" if is_prompt_review else "Review evidence"
    result = retained_finalization_prompt(original, error, prompt_review=is_prompt_review)
    assert ("Prompt review finalization" in result) is is_prompt_review
    assert ("Investigation is closed" in result) is not is_prompt_review

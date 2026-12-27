"""Interactive exploration bounds cannot prevent evidence publication."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from strands import Agent, tool
from strands.models.litellm import LiteLLMModel
from strands.tools.executors import SequentialToolExecutor

from modules.operation_plugins.web.interactive_limits import InteractiveLimits, bound_interactive_tools


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario,reason",
    [
        ("success", "page"),
        ("count", "surface_limit"),
        ("depth", "depth_limit"),
        ("duration", "duration_exhausted"),
        ("timeout", "duration_exhausted"),
        ("identity", "identity_unverified"),
    ],
)
async def test_sdk_limit_result_formats_for_next_model_call_and_allows_publication(monkeypatch, scenario, reason):
    """Exercise the SDK boundary that previously nested and corrupted the error result."""
    import asyncio

    calls = []

    @tool
    async def browser_goto_url(url: str) -> str:
        """Render a page at the supplied URL."""
        calls.append("browser")
        if scenario == "timeout":
            await asyncio.Future()
        return "page"

    @tool
    def publish_inventory() -> str:
        """Publish evidence after exploration ends."""
        calls.append("publication")
        return "published"

    async def identity():
        if scenario == "identity":
            raise ValueError("interactive_browser_identity_unverified")

    limits = {"count": {"max_items": 0}, "depth": {"max_depth": 0}, "duration": {"max_duration_minutes": 0}}.get(
        scenario, {}
    )
    if scenario == "timeout":
        monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 0.001)
    tools = bound_interactive_tools(
        [browser_goto_url, publish_inventory],
        "https://site.test",
        "https://site.test/",
        limits,
        before_browser=identity,
    )
    agent = Agent(model=Mock(), tools=tools, callback_handler=None)
    uses = [
        {"toolUseId": "visit", "name": "browser_goto_url", "input": {"url": "https://site.test/child"}},
        {"toolUseId": "publish", "name": "publish_inventory", "input": {}},
    ]
    results = []
    _ = [event async for event in SequentialToolExecutor()._execute(agent, uses, results, Mock(), Mock(), {})]
    assert results[0]["toolUseId"] == "visit"
    assert results[0]["status"] == ("success" if scenario == "success" else "error")
    assert reason in results[0]["content"][0]["text"]
    message = results[0]["content"][0]["text"]
    if scenario in {"duration", "timeout"}:
        assert "first admitted exploration call" in message
        assert "time between calls" in message
        assert "may have been cancelled" in message
        assert "do not retry or switch tools" in message
        assert "publish the inventory and acceptance record" in message
        assert "incomplete coverage" in message
        assert "Do not claim full coverage" in message
        assert f"({limits.get('max_duration_minutes', 5):g} minutes)" in message
    else:
        assert "exploration window" not in message
    assert results[1]["status"] == "success"
    assert calls == (["browser", "publication"] if scenario in {"success", "timeout"} else ["publication"])
    messages = [
        {"role": "assistant", "content": [{"toolUse": use} for use in uses]},
        {"role": "user", "content": [{"toolResult": result} for result in results]},
    ]
    formatted = LiteLLMModel.format_request_messages(messages)
    result_messages = [message for message in formatted if message["role"] == "tool"]
    assert len(result_messages) == 2
    assert result_messages[0]["tool_call_id"] == "visit"
    assert reason in str(result_messages[0]["content"])


@pytest.mark.parametrize(
    "limit,expected",
    [
        ({"max_items": 1}, "surface_limit"),
        ({"max_depth": 1}, "depth_limit"),
    ],
)
def test_navigation_limits(limit, expected):
    budget = InteractiveLimits("https://site.test", "https://site.test/", limit)
    budget.admit("browser_goto_url", {"url": "https://site.test/a"})
    with pytest.raises(ValueError, match=expected):
        budget.admit("browser_goto_url", {"url": "https://site.test/b"})


def test_duration_and_origin_are_enforced():
    now = [0]
    budget = InteractiveLimits("https://site.test", "https://site.test/", {}, clock=lambda: now[0])
    budget.admit("browser_observe_page", {})
    with pytest.raises(ValueError, match="outside_target"):
        budget.admit("browser_goto_url", {"url": "https://other.test/"})
    # New default base allowance is 300 seconds (5 minutes).
    now[0] = 299
    budget.admit("browser_observe_page", {})
    now[0] = 300
    with pytest.raises(ValueError, match="duration_exhausted"):
        budget.admit("browser_observe_page", {})


def test_return_to_seed_and_action_depth():
    budget = InteractiveLimits("https://site.test", "https://site.test/", {})
    budget.admit("browser_perform_action", {})
    budget.admit("browser_perform_action", {})
    with pytest.raises(ValueError, match="depth_limit"):
        budget.admit("browser_perform_action", {})
    budget.admit("browser_goto_url", {"url": "https://site.test/"})
    assert budget.current_depth == 0


@pytest.mark.asyncio
async def test_stream_preserves_schema_and_blocks_dispatch_after_limit():
    calls = []

    async def stream(use, state, **kwargs):
        calls.append(use)
        yield {"tool_result": {"status": "success", "content": [{"text": "page"}]}}

    original = SimpleNamespace(tool_name="browser_goto_url", stream=stream)
    publication = SimpleNamespace(tool_name="record_task_acceptance")
    wrapped, unchanged = bound_interactive_tools(
        [original, publication],
        "https://site.test",
        "https://site.test/",
        {"max_items": 1},
    )
    assert unchanged is publication
    use = {"toolUseId": "visit", "input": {"url": "https://site.test/"}}
    first = [event async for event in wrapped.stream(use, {})]
    second = [event async for event in wrapped.stream(use, {})]
    assert first[0]["tool_result"]["status"] == "success"
    assert second[0]["tool_result"]["status"] == "error"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_browser_execution_is_cancelled_at_deadline(monkeypatch):
    import asyncio

    cancelled = []

    async def stream(use, state, **kwargs):
        try:
            await asyncio.Future()
        finally:
            cancelled.append(True)
        yield {}

    original = SimpleNamespace(tool_name="browser_observe_page", stream=stream)
    monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 0.001)
    wrapped = bound_interactive_tools([original], "https://site.test", "https://site.test/", {})[0]
    events = [event async for event in wrapped.stream({"toolUseId": "observe", "input": {}}, {})]
    assert cancelled == [True]
    assert events[0]["tool_result"]["status"] == "error"
    assert "duration_exhausted" in events[0]["tool_result"]["content"][0]["text"]


@pytest.mark.asyncio
async def test_runtime_invocation_is_charged_before_dispatch(monkeypatch):
    calls = []

    async def stream(use, state, **kwargs):
        calls.append(True)
        yield {"tool_result": {"status": "success"}}

    monkeypatch.setattr(
        "modules.tools.mapping_material._resolve",
        lambda _: SimpleNamespace(
            values={"url": "https://site.test/profile"},
        ),
    )
    original = SimpleNamespace(tool_name="invoke_authenticated_tool", stream=stream)
    wrapped = bound_interactive_tools([original], "https://site.test", "https://site.test/profile", {"max_items": 1})[0]
    use = {
        "toolUseId": "remote",
        "input": {"material_ref": "private", "tool_name": "custom-renderer", "bindings": {"/navigation/url": "/url"}},
    }
    first = [event async for event in wrapped.stream(use, {})]
    second = [event async for event in wrapped.stream(use, {})]
    assert first[0]["tool_result"]["status"] == "success"
    assert second[0]["tool_result"]["status"] == "error"
    assert calls == [True]


@pytest.mark.asyncio
async def test_runtime_mcp_browser_requires_authenticated_dispatch():
    from mcp.types import Tool
    from strands.tools.mcp import MCPAgentTool

    from modules.tools.mapping_material import _invoking

    calls = []
    original = MCPAgentTool(Tool(name="custom-renderer", inputSchema={"type": "object"}), SimpleNamespace())

    async def stream(use, state, **kwargs):
        calls.append(True)
        yield {"tool_result": {"status": "success"}}

    original.stream = stream
    wrapped = bound_interactive_tools([original], "https://site.test", "https://site.test/", {})[0]
    use = {"toolUseId": "remote", "input": {}}
    blocked = [event async for event in wrapped.stream(use, {})]
    assert blocked[0]["tool_result"]["status"] == "error"
    assert not calls
    token = _invoking.set(True)
    try:
        allowed = [event async for event in wrapped.stream(use, {})]
    finally:
        _invoking.reset(token)
    assert allowed[0]["tool_result"]["status"] == "success"
    assert calls == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("identity_ready", [True, False])
async def test_browser_identity_is_checked_before_dispatch(identity_ready):
    calls = []

    async def require_identity():
        calls.append("identity")
        if not identity_ready:
            raise ValueError("interactive_browser_identity_unverified")

    async def stream(use, state, **kwargs):
        calls.append("dispatch")
        yield {"tool_result": {"status": "success"}}

    original = SimpleNamespace(tool_name="browser_goto_url", stream=stream)
    wrapped = bound_interactive_tools(
        [original], "https://site.test", "https://site.test/", {}, before_browser=require_identity
    )[0]
    events = [
        event
        async for event in wrapped.stream(
            {
                "toolUseId": "visit",
                "input": {"url": "https://site.test/"},
            },
            {},
        )
    ]
    assert calls == (["identity", "dispatch"] if identity_ready else ["identity"])
    assert events[0]["tool_result"]["status"] == ("success" if identity_ready else "error")


@pytest.mark.asyncio
@pytest.mark.parametrize("identity_ready", [True, False])
async def test_browser_identity_is_checked_before_runtime_dispatch(monkeypatch, identity_ready):
    calls = []

    async def require_identity():
        calls.append("identity")
        if not identity_ready:
            raise ValueError("browser_identity_unverified")

    async def stream(use, state, **kwargs):
        calls.append("dispatch")
        yield {"tool_result": {"status": "success"}}

    monkeypatch.setattr(
        "modules.tools.mapping_material._resolve",
        lambda _: SimpleNamespace(
            values={"url": "https://site.test/profile"},
        ),
    )
    original = SimpleNamespace(tool_name="invoke_authenticated_tool", stream=stream)
    wrapped = bound_interactive_tools(
        [original], "https://site.test", "https://site.test/profile", {}, before_browser=require_identity
    )[0]
    events = [
        event
        async for event in wrapped.stream(
            {
                "toolUseId": "remote",
                "input": {"material_ref": "private", "bindings": {"/navigation/url": "/url"}},
            },
            {},
        )
    ]
    assert calls == (["identity", "dispatch"] if identity_ready else ["identity"])
    assert events[0]["tool_result"]["status"] == ("success" if identity_ready else "error")


@pytest.mark.asyncio
async def test_browser_identity_is_checked_before_remote_dispatch():
    from mcp.types import Tool
    from strands.tools.mcp import MCPAgentTool

    from modules.tools.mapping_material import _invoking

    calls = []

    async def require_identity():
        calls.append("identity")
        raise ValueError("browser_identity_unverified")

    original = MCPAgentTool(Tool(name="custom-renderer", inputSchema={"type": "object"}), SimpleNamespace())

    async def stream(use, state, **kwargs):
        calls.append("dispatch")
        yield {"tool_result": {"status": "success"}}

    original.stream = stream
    wrapped = bound_interactive_tools(
        [original], "https://site.test", "https://site.test/", {}, before_browser=require_identity
    )[0]
    token = _invoking.set(True)
    try:
        events = [event async for event in wrapped.stream({"toolUseId": "remote", "input": {}}, {})]
    finally:
        _invoking.reset(token)
    assert calls == ["identity"]
    assert events[0]["tool_result"]["status"] == "error"


@pytest.mark.asyncio
async def test_runtime_navigation_requires_controller_bound_url():
    calls = []

    async def stream(use, state, **kwargs):
        calls.append(True)
        yield {"tool_result": {"status": "success"}}

    original = SimpleNamespace(tool_name="invoke_authenticated_tool", stream=stream)
    wrapped = bound_interactive_tools([original], "https://site.test", "https://site.test/", {})[0]
    use = {"toolUseId": "remote", "input": {"material_ref": "private", "bindings": {"/headers": "/headers"}}}
    events = [event async for event in wrapped.stream(use, {})]
    assert events[0]["tool_result"]["status"] == "error"
    assert "bound_url" in events[0]["tool_result"]["content"][0]["text"]
    assert not calls


def test_adaptive_timing_credits_union_and_enforces_ceiling():
    now = [0.0]
    budget = InteractiveLimits(
        "https://site.test",
        "https://site.test/",
        {
            "max_duration_minutes": 5,
            "max_elapsed_duration_minutes": 30,
        },
        clock=lambda: now[0],
    )
    assert budget.admit("browser_observe_page", {}) == 1800
    budget.begin_wait()
    now[0] = 30
    budget.begin_wait()
    now[0] = 90
    budget.end_wait()
    now[0] = 100
    budget.end_wait()
    assert budget.credit == 100
    now[0] = 200
    assert budget.admit("browser_observe_page", {}) == 1600
    # Uncredited time reaches the new 300s base allowance at elapsed 400s.
    now[0] = 400
    with pytest.raises(ValueError, match="duration_exhausted"):
        budget.admit("browser_observe_page", {})
    assert budget.exhausted


def test_adaptive_timing_hard_ceiling_and_model_hook():
    from modules.operation_plugins.web.interactive_timing import InteractiveTimingHook

    now = [0.0]
    budget = InteractiveLimits(
        "https://site.test",
        "https://site.test/",
        {
            "max_elapsed_duration_minutes": 10,
        },
        clock=lambda: now[0],
    )
    hook = InteractiveTimingHook(budget)
    registry = Mock()
    hook.register_hooks(registry)
    assert registry.add_callback.call_count == 2
    hook.before(None)
    now[0] = 5
    hook.after(None)
    assert budget.credit == 0
    budget.end_wait()
    assert budget.remaining() == 600
    budget.admit("browser_observe_page", {})
    hook.before(None)
    now[0] = 604
    assert budget.admit("browser_observe_page", {}) == 1
    now[0] = 605
    with pytest.raises(ValueError):
        budget.remaining()
    hook.after(None)
    assert budget.credit == 600


@pytest.mark.asyncio
async def test_browser_observation_inventory_is_binding_only_and_unwrapped():
    """The non-browser inventory tool is neither admitted nor removed after exhaustion."""

    from modules.operation_plugins.web.interactive_limits import exhausted_interactive_cycle

    async def inventory_stream(use, state, **kwargs):
        yield {"tool_result": {"status": "success", "content": [{"text": "converted"}]}}

    async def browser_stream(use, state, **kwargs):
        yield {"tool_result": {"status": "success"}}

    browser = SimpleNamespace(tool_name="browser_goto_url", stream=browser_stream)
    inventory = SimpleNamespace(tool_name="inventory_from_browser_observations", stream=inventory_stream)
    wrapped = bound_interactive_tools(
        [browser, inventory],
        "https://site.test",
        "https://site.test/",
        {"max_duration_minutes": 0},
    )
    # Binding-only tools are left untouched: no admit, deadline, or timing hook.
    assert wrapped[1] is inventory
    assert not hasattr(wrapped[1], "_interactive_timing_hook")
    browser_events = [
        event
        async for event in wrapped[0].stream(
            {"toolUseId": "visit", "input": {"url": "https://site.test/"}},
            {},
        )
    ]
    assert browser_events[0]["tool_result"]["status"] == "error"
    assert "interactive_discovery_duration_exhausted" in browser_events[0]["tool_result"]["content"][0]["text"]
    # The same exhausted budget does not block the inventory tool.
    inventory_events = [
        event
        async for event in wrapped[1].stream(
            {"toolUseId": "convert", "input": {"har_artifacts": []}},
            {},
        )
    ]
    assert inventory_events[0]["tool_result"]["status"] == "success"
    budget = wrapped[0]._interactive_timing_hook.budget
    assert budget.exhausted
    selected, _prompt = exhausted_interactive_cycle([wrapped[0], wrapped[1]], "task")
    assert selected == [wrapped[1]]


def test_exhausted_interactive_cycle_preserves_non_browser_tools():
    from modules.operation_plugins.web.interactive_limits import exhausted_interactive_cycle

    budget = SimpleNamespace(exhausted=False)
    hook = SimpleNamespace(budget=budget)
    browser = SimpleNamespace(tool_name="browser_goto_url", _interactive_timing_hook=hook)
    authenticated = SimpleNamespace(tool_name="invoke_authenticated_tool", _interactive_timing_hook=hook)
    remote = SimpleNamespace(tool_name="custom-renderer", _interactive_timing_hook=hook)
    # A browser-named tool without a hook is still interactive-bound.
    bare_browser = SimpleNamespace(tool_name="browser_observe_page")
    reader = SimpleNamespace(tool_name="read_artifact")
    shell = SimpleNamespace(tool_name="shell")
    http = SimpleNamespace(tool_name="http_request")
    finder = SimpleNamespace(tool_name="store_finding")
    editor = SimpleNamespace(tool_name="editor")
    acceptance = SimpleNamespace(tool_name="record_task_acceptance")
    tools = [browser, reader, shell, authenticated, http, bare_browser, finder, editor, remote, acceptance]
    assert exhausted_interactive_cycle(tools, "task") == (tools, "task")
    budget.exhausted = True
    selected, prompt = exhausted_interactive_cycle(tools, "task")
    assert selected == [reader, shell, http, finder, editor, acceptance]
    assert "Stop browser and" in prompt
    assert "do not retry or switch tools to bypass the limit" in prompt
    assert "non-browser tools available in this cycle" in prompt
    assert "publish the inventory and" in prompt
    assert "record unvisited or unverified surfaces" in prompt
    assert "do not claim unexercised coverage complete" in prompt


@pytest.mark.asyncio
async def test_exhausted_browser_and_authenticated_tools_still_return_duration_exhausted(monkeypatch):
    calls = []

    async def browser_stream(use, state, **kwargs):
        calls.append("browser")
        yield {"tool_result": {"status": "success"}}

    async def authenticated_stream(use, state, **kwargs):
        calls.append("authenticated")
        yield {"tool_result": {"status": "success"}}

    monkeypatch.setattr(
        "modules.tools.mapping_material._resolve",
        lambda _: SimpleNamespace(
            values={"url": "https://site.test/profile"},
        ),
    )
    wrapped = bound_interactive_tools(
        [
            SimpleNamespace(tool_name="browser_goto_url", stream=browser_stream),
            SimpleNamespace(tool_name="invoke_authenticated_tool", stream=authenticated_stream),
            SimpleNamespace(tool_name="shell"),
        ],
        "https://site.test",
        "https://site.test/",
        {"max_duration_minutes": 0},
    )
    browser_events = [
        event
        async for event in wrapped[0].stream(
            {"toolUseId": "visit", "input": {"url": "https://site.test/"}},
            {},
        )
    ]
    authenticated_events = [
        event
        async for event in wrapped[1].stream(
            {
                "toolUseId": "remote",
                "input": {"material_ref": "private", "bindings": {"/navigation/url": "/url"}},
            },
            {},
        )
    ]
    for events in (browser_events, authenticated_events):
        assert events[0]["tool_result"]["status"] == "error"
        assert "interactive_discovery_duration_exhausted" in events[0]["tool_result"]["content"][0]["text"]
    assert calls == []
    # The unwrapped non-browser tool is left untouched for post-ceiling cycles.
    assert wrapped[2].tool_name == "shell"


def test_navigation_graph_siblings_revisits_and_scope():
    budget = InteractiveLimits("https://site.test", "https://site.test/", {})
    budget.observe_navigation(
        {
            "url": budget.seed,
            "links": [
                "https://site.test/market",
                "https://site.test/chat",
                "https://outside.test",
                None,
                "http://[invalid",
            ],
        }
    )
    budget.admit("browser_goto_url", {"url": "https://site.test/market"})
    budget.observe_navigation({"url": "https://site.test/market", "links": ["https://site.test/detail"]})
    budget.admit("browser_goto_url", {"url": "https://site.test/chat"})
    assert budget.current_depth == 1
    budget.observe_navigation({"url": "https://site.test/chat", "links": []})
    budget.admit("browser_goto_url", {"url": "https://site.test/detail"})
    assert budget.current_depth == 2
    with pytest.raises(ValueError, match="depth_limit"):
        budget.admit("browser_perform_action", {})
    budget.observe_navigation(None)
    budget.observe_navigation({"url": 42})
    with pytest.raises(ValueError, match="outside_target"):
        budget.observe_navigation({"url": "https://outside.test/"})
    budget.admit("browser_goto_url", {"url": budget.seed})
    assert budget.current_depth == 0


@pytest.mark.asyncio
async def test_adaptive_timeout_retains_controller_limit_and_allows_publication():
    calls = []

    async def stream(use, state, **kwargs):
        calls.append("unexpected dispatch")
        yield {}

    original = SimpleNamespace(tool_name="browser_goto_url", stream=stream)
    wrapped = bound_interactive_tools(
        [original],
        "https://site.test",
        "https://site.test/",
        {"max_duration_minutes": 0, "max_elapsed_duration_minutes": 10},
        on_limit=lambda: calls.append("controller limit"),
    )[0]
    events = [event async for event in wrapped.stream({"toolUseId": "visit", "input": {}}, {})]
    assert calls == ["controller limit"]
    message = events[0]["tool_result"]["content"][0]["text"]
    assert "latency credit" in message and "600s hard elapsed ceiling" in message


@pytest.mark.asyncio
async def test_structured_navigation_is_observed_before_and_after_dispatch():
    states = iter(
        [
            {"url": "https://site.test/", "links": ["https://site.test/child"]},
            {"url": "https://site.test/child", "links": []},
        ]
    )

    async def snapshot():
        return next(states)

    async def stream(use, state, **kwargs):
        yield {"page": "rendered"}

    original = SimpleNamespace(tool_name="browser_goto_url", stream=stream)
    wrapped = bound_interactive_tools(
        [original],
        "https://site.test",
        "https://site.test/",
        {},
        navigation_state=snapshot,
    )[0]
    events = [
        event
        async for event in wrapped.stream(
            {
                "toolUseId": "visit",
                "input": {"url": "https://site.test/child"},
            },
            {},
        )
    ]
    assert events == [{"page": "rendered"}]
    assert wrapped._interactive_timing_hook.budget.current_depth == 1


@pytest.mark.asyncio
async def test_tool_local_timeout_does_not_exhaust_shared_window():
    async def stream(use, state, **kwargs):
        raise TimeoutError("browser local timeout")
        yield {}

    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_goto_url", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {"max_elapsed_duration_minutes": 10},
    )[0]
    events = [
        event
        async for event in wrapped.stream(
            {
                "toolUseId": "visit",
                "input": {"url": "https://site.test/"},
            },
            {},
        )
    ]
    assert "browser local timeout" in events[0]["tool_result"]["content"][0]["text"]
    assert not wrapped._interactive_timing_hook.budget.exhausted


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", [True, False])
async def test_suspended_stream_does_not_cancel_consumer(monkeypatch, terminal):
    import asyncio

    closed = []

    async def stream(use, state, **kwargs):
        try:
            yield {"tool_result": {"status": "success"}} if terminal else {"progress": True}
            await asyncio.Future()
        finally:
            closed.append(True)

    monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 0.01)
    original = SimpleNamespace(tool_name="browser_observe_page", stream=stream)
    wrapped = bound_interactive_tools([original], "https://site.test", "https://site.test/", {})[0]
    iterator = wrapped.stream({"toolUseId": "visit", "input": {}}, {})
    await anext(iterator)
    await asyncio.sleep(0.03)
    if terminal:
        assert wrapped._interactive_timing_hook.budget.waiters == 0
        assert closed
        with pytest.raises(StopAsyncIteration):
            await anext(iterator)
    else:
        event = await anext(iterator)
        assert event["tool_result"]["status"] == "error"
        assert "duration_exhausted" in event["tool_result"]["content"][0]["text"]
    await iterator.aclose()
    assert closed


@pytest.mark.asyncio
async def test_intermediate_event_cannot_extend_stream_deadline(monkeypatch):
    import asyncio

    closed = []

    async def stream(use, state, **kwargs):
        try:
            yield {"progress": True}
            yield {"tool_result": {"status": "success"}}
        finally:
            closed.append(True)

    monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 0.01)
    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_observe_page", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {},
    )[0]
    iterator = wrapped.stream({"toolUseId": "visit", "input": {}}, {})
    assert await anext(iterator) == {"progress": True}
    await asyncio.sleep(0.03)
    result = await anext(iterator)
    assert result["tool_result"]["status"] == "error"
    assert "duration_exhausted" in result["tool_result"]["content"][0]["text"]
    assert closed
    assert wrapped._interactive_timing_hook.budget.waiters == 0
    await iterator.aclose()


@pytest.mark.asyncio
async def test_external_cancellation_closes_stream_without_exhausting_budget():
    import asyncio

    started = asyncio.Event()
    closed = []

    async def stream(use, state, **kwargs):
        try:
            started.set()
            await asyncio.Future()
            yield {"tool_result": {"status": "success"}}
        finally:
            closed.append(True)

    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_observe_page", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {},
    )[0]

    async def consume():
        return [event async for event in wrapped.stream({"toolUseId": "visit", "input": {}}, {})]

    task = asyncio.create_task(consume())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed
    assert wrapped._interactive_timing_hook.budget.waiters == 0
    assert not wrapped._interactive_timing_hook.budget.exhausted


@pytest.mark.asyncio
async def test_terminal_yield_waits_for_close_final_navigation_and_end_wait():
    closed = []
    navigations = []
    states = iter(
        [
            {"url": "https://site.test/", "links": []},
            {"url": "https://site.test/child", "links": []},
        ]
    )

    async def snapshot():
        navigations.append(len(navigations))
        return next(states)

    async def stream(use, state, **kwargs):
        try:
            yield {"progress": True}
            yield {"tool_result": {"status": "success"}}
        finally:
            closed.append(True)

    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_goto_url", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {},
        navigation_state=snapshot,
    )[0]
    iterator = wrapped.stream({"toolUseId": "visit", "input": {"url": "https://site.test/child"}}, {})
    assert await anext(iterator) == {"progress": True}
    assert not closed and navigations == [0]
    assert wrapped._interactive_timing_hook.budget.waiters == 1
    assert await anext(iterator) == {"tool_result": {"status": "success"}}
    assert closed and navigations == [0, 1]
    assert wrapped._interactive_timing_hook.budget.waiters == 0
    await iterator.aclose()


@pytest.mark.asyncio
async def test_timeout_closes_and_observes_final_navigation_before_error_yield(monkeypatch):
    import asyncio

    closed = []
    navigations = []

    async def snapshot():
        navigations.append(len(navigations))
        return {"url": "https://site.test/", "links": []}

    async def stream(use, state, **kwargs):
        try:
            await asyncio.Future()
            yield {}
        finally:
            closed.append(True)

    monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 0.001)
    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_observe_page", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {},
        navigation_state=snapshot,
    )[0]
    iterator = wrapped.stream({"toolUseId": "observe", "input": {}}, {})
    event = await anext(iterator)
    assert event["tool_result"]["status"] == "error"
    assert "duration_exhausted" in event["tool_result"]["content"][0]["text"]
    assert closed and navigations == [0, 1]
    assert wrapped._interactive_timing_hook.budget.waiters == 0
    assert wrapped._interactive_timing_hook.budget.exhausted
    await iterator.aclose()


@pytest.mark.asyncio
async def test_external_cancellation_closes_and_observes_final_navigation_before_propagating():
    import asyncio

    started = asyncio.Event()
    closed = []
    navigations = []

    async def snapshot():
        navigations.append(len(navigations))
        return {"url": "https://site.test/", "links": []}

    async def stream(use, state, **kwargs):
        try:
            started.set()
            await asyncio.Future()
            yield {"tool_result": {"status": "success"}}
        finally:
            closed.append(True)

    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_observe_page", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {},
        navigation_state=snapshot,
    )[0]

    async def consume():
        return [event async for event in wrapped.stream({"toolUseId": "visit", "input": {}}, {})]

    task = asyncio.create_task(consume())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed and navigations == [0, 1]
    assert wrapped._interactive_timing_hook.budget.waiters == 0
    assert not wrapped._interactive_timing_hook.budget.exhausted


@pytest.mark.asyncio
async def test_final_navigation_error_replaces_terminal_result_after_cleanup():
    closed = []
    states = iter(
        [
            {"url": "https://site.test/", "links": []},
            {"url": "https://outside.test/", "links": []},
        ]
    )

    async def snapshot():
        return next(states)

    async def stream(use, state, **kwargs):
        try:
            yield {"tool_result": {"status": "success"}}
        finally:
            closed.append(True)

    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_goto_url", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {},
        navigation_state=snapshot,
    )[0]
    events = [
        event async for event in wrapped.stream({"toolUseId": "visit", "input": {"url": "https://site.test/"}}, {})
    ]
    assert events[0]["tool_result"]["status"] == "error"
    assert "outside_target" in events[0]["tool_result"]["content"][0]["text"]
    assert closed
    assert wrapped._interactive_timing_hook.budget.waiters == 0


@pytest.mark.asyncio
async def test_final_navigation_error_does_not_mask_deadline_timeout(monkeypatch):
    import asyncio

    closed = []
    states = iter(
        [
            {"url": "https://site.test/", "links": []},
            {"url": "https://outside.test/", "links": []},
        ]
    )

    async def snapshot():
        return next(states)

    async def stream(use, state, **kwargs):
        try:
            await asyncio.Future()
            yield {}
        finally:
            closed.append(True)

    monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 0.001)
    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_observe_page", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {},
        navigation_state=snapshot,
    )[0]
    events = [event async for event in wrapped.stream({"toolUseId": "observe", "input": {}}, {})]
    assert events[0]["tool_result"]["status"] == "error"
    assert "duration_exhausted" in events[0]["tool_result"]["content"][0]["text"]
    assert "outside_target" not in events[0]["tool_result"]["content"][0]["text"]
    assert closed
    assert wrapped._interactive_timing_hook.budget.waiters == 0


def _remote_tool(stream):
    from mcp.types import Tool
    from strands.tools.mcp import MCPAgentTool

    original = MCPAgentTool(Tool(name="custom-renderer", inputSchema={"type": "object"}), SimpleNamespace())
    original.stream = stream
    return original


@pytest.mark.asyncio
async def test_remote_stream_terminal_yield_waits_for_close_and_end_wait():
    from modules.tools.mapping_material import _invoking

    closed = []

    async def stream(use, state, **kwargs):
        try:
            yield {"progress": True}
            yield {"tool_result": {"status": "success"}}
        finally:
            closed.append(True)

    wrapped = bound_interactive_tools([_remote_tool(stream)], "https://site.test", "https://site.test/", {})[0]
    token = _invoking.set(True)
    try:
        iterator = wrapped.stream({"toolUseId": "remote", "input": {}}, {})
        assert await anext(iterator) == {"progress": True}
        assert not closed
        assert wrapped._interactive_timing_hook.budget.waiters == 1
        assert await anext(iterator) == {"tool_result": {"status": "success"}}
    finally:
        _invoking.reset(token)
    assert closed
    assert wrapped._interactive_timing_hook.budget.waiters == 0
    await iterator.aclose()


@pytest.mark.asyncio
async def test_remote_stream_times_out_and_cancels_with_cleanup(monkeypatch):
    import asyncio

    from modules.tools.mapping_material import _invoking

    started = asyncio.Event()
    closed = []

    async def stream(use, state, **kwargs):
        try:
            started.set()
            await asyncio.Future()
            yield {}
        finally:
            closed.append(True)

    monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 0.001)
    wrapped = bound_interactive_tools([_remote_tool(stream)], "https://site.test", "https://site.test/", {})[0]
    token = _invoking.set(True)
    try:
        events = [event async for event in wrapped.stream({"toolUseId": "remote", "input": {}}, {})]
    finally:
        _invoking.reset(token)
    assert events[0]["tool_result"]["status"] == "error"
    assert "duration_exhausted" in events[0]["tool_result"]["content"][0]["text"]
    assert closed
    assert wrapped._interactive_timing_hook.budget.waiters == 0
    assert wrapped._interactive_timing_hook.budget.exhausted


@pytest.mark.asyncio
async def test_stream_close_error_replaces_terminal_result_after_end_wait():
    class FakeIterator:
        def __init__(self):
            self.events = [{"tool_result": {"status": "success"}}]

        async def __anext__(self):
            if not self.events:
                raise StopAsyncIteration
            return self.events.pop(0)

        async def aclose(self):
            raise ValueError("close failed")

    def stream(use, state, **kwargs):
        return FakeIterator()

    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_observe_page", stream=stream)],
        "https://site.test",
        "https://site.test/",
        {},
    )[0]
    events = [event async for event in wrapped.stream({"toolUseId": "visit", "input": {}}, {})]
    assert events[0]["tool_result"]["status"] == "error"
    assert "close failed" in events[0]["tool_result"]["content"][0]["text"]
    assert wrapped._interactive_timing_hook.budget.waiters == 0


@pytest.mark.asyncio
async def test_remote_external_cancellation_propagates_with_cleanup():
    import asyncio

    from modules.tools.mapping_material import _invoking

    started = asyncio.Event()
    closed = []

    async def stream(use, state, **kwargs):
        try:
            started.set()
            await asyncio.Future()
            yield {}
        finally:
            closed.append(True)

    wrapped = bound_interactive_tools([_remote_tool(stream)], "https://site.test", "https://site.test/", {})[0]

    async def consume():
        token = _invoking.set(True)
        try:
            return [event async for event in wrapped.stream({"toolUseId": "remote", "input": {}}, {})]
        finally:
            _invoking.reset(token)

    task = asyncio.create_task(consume())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed
    assert wrapped._interactive_timing_hook.budget.waiters == 0
    assert not wrapped._interactive_timing_hook.budget.exhausted


def test_new_default_limits_are_five_minutes_base_with_hard_following_base():
    budget = InteractiveLimits("https://site.test", "https://site.test/", {})
    assert budget.duration == 300
    assert budget.hard_duration == 300
    assert not budget.adaptive
    base_only = InteractiveLimits("https://site.test", "https://site.test/", {"max_duration_minutes": 5})
    assert base_only.duration == 300
    assert base_only.hard_duration == 300
    assert not base_only.adaptive
    raised = InteractiveLimits(
        "https://site.test", "https://site.test/",
        {"max_depth": 2, "max_items": 500, "max_duration_minutes": 5, "max_elapsed_duration_minutes": 30},
    )
    assert raised.duration == 300
    assert raised.hard_duration == 1800
    assert raised.adaptive
    assert raised.hard_duration >= raised.duration


def test_exhaustion_under_new_values_with_credit_still_hard_ceiling():
    now = [0.0]
    budget = InteractiveLimits(
        "https://site.test", "https://site.test/",
        {"max_duration_minutes": 5, "max_elapsed_duration_minutes": 30},
        clock=lambda: now[0],
    )
    budget.admit("browser_observe_page", {})
    budget.begin_wait()
    now[0] = 1700
    budget.end_wait()
    assert budget.credit == 1700
    # Latency credit covers the wait, so only the hard ceiling binds at 1799s.
    assert budget.admit("browser_observe_page", {}) == 100
    now[0] = 1799
    assert budget.admit("browser_observe_page", {}) == 1
    now[0] = 1800
    with pytest.raises(ValueError, match="duration_exhausted"):
        budget.admit("browser_observe_page", {})
    assert budget.exhausted


@pytest.mark.parametrize(
    "limits,valid",
    [
        ({"max_duration_minutes": 5, "max_elapsed_duration_minutes": 30}, True),
        ({"max_duration_minutes": 5, "max_elapsed_duration_minutes": 5}, True),
        ({"max_duration_minutes": 5, "max_elapsed_duration_minutes": 4}, False),
        ({"max_elapsed_duration_minutes": 30}, True),
        ({"max_elapsed_duration_minutes": 5}, True),
        ({"max_elapsed_duration_minutes": 4}, False),
    ],
)
def test_discovery_procedure_hard_ceiling_must_cover_base(limits, valid):
    from modules.tools.memory import DiscoveryProcedure

    values = dict(
        methods=("browser",), limits=limits,
        stop_condition="first_limit_reached", gap_policy="record_unassessed",
        output_kind="inventory_manifest",
    )
    if valid:
        assert DiscoveryProcedure(**values).limits == limits
    else:
        with pytest.raises(ValueError, match="at least the base"):
            DiscoveryProcedure(**values)


def test_per_tool_deadline_is_capped_at_base_allowance():
    adaptive = InteractiveLimits(
        "https://site.test", "https://site.test/",
        {"max_duration_minutes": 5, "max_elapsed_duration_minutes": 30},
    )
    assert adaptive.per_tool_deadline(1800) == 300
    assert adaptive.per_tool_deadline(301) == 300
    assert adaptive.per_tool_deadline(120) == 120
    assert adaptive.per_tool_deadline(0) == 0
    assert adaptive.per_tool_deadline(-5) == 0
    fixed = InteractiveLimits("https://site.test", "https://site.test/", {"max_duration_minutes": 5})
    assert fixed.per_tool_deadline(300) == 300
    assert fixed.per_tool_deadline(301) == 300


@pytest.mark.asyncio
async def test_per_tool_deadline_cap_times_out_without_exhausting_window(monkeypatch):
    import asyncio

    cancelled = []
    on_limit = []

    async def stream(use, state, **kwargs):
        try:
            await asyncio.Future()
        finally:
            cancelled.append(True)
        yield {}

    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_observe_page", stream=stream)],
        "https://site.test", "https://site.test/",
        {"max_duration_minutes": 5, "max_elapsed_duration_minutes": 30},
        on_limit=lambda: on_limit.append(True),
    )[0]
    budget = wrapped._interactive_timing_hook.budget
    assert budget.duration == 300 and budget.hard_duration == 1800
    # Shrink the base allowance so the cap fires promptly; admission is mocked
    # to return the uncapped hard-elapsed allowance (1800s) for this call.
    budget.duration = 0.01
    monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 1800.0)
    events = [event async for event in wrapped.stream({"toolUseId": "observe", "input": {}}, {})]
    assert cancelled == [True]
    assert events[0]["tool_result"]["status"] == "error"
    text = events[0]["tool_result"]["content"][0]["text"]
    assert "per-tool" in text and "base allowance" in text
    assert "duration_exhausted" not in text
    assert not budget.exhausted
    assert on_limit == []
    assert budget.waiters == 0


@pytest.mark.asyncio
async def test_per_tool_deadline_cap_does_not_block_prompt_tool(monkeypatch):
    async def stream(use, state, **kwargs):
        yield {"tool_result": {"status": "success", "content": [{"text": "page"}]}}

    wrapped = bound_interactive_tools(
        [SimpleNamespace(tool_name="browser_observe_page", stream=stream)],
        "https://site.test", "https://site.test/",
        {"max_duration_minutes": 5, "max_elapsed_duration_minutes": 30},
    )[0]
    budget = wrapped._interactive_timing_hook.budget
    budget.duration = 0.01
    monkeypatch.setattr(InteractiveLimits, "admit", lambda *args: 1800.0)
    events = [event async for event in wrapped.stream({"toolUseId": "observe", "input": {}}, {})]
    assert events[0]["tool_result"]["status"] == "success"
    assert not budget.exhausted

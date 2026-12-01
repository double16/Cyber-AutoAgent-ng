from types import SimpleNamespace
from unittest.mock import AsyncMock

import jsonschema
import pytest
from stagehand import LLMStructuredGenerateParams

from modules.tools.browser_stagehand import GenerateCallback


def request():
    return LLMStructuredGenerateParams.model_validate(
        {
            "messages": [{"role": "user", "content": {"type": "text", "text": "observe"}}],
            "response_format": {
                "type": "json_schema",
                "name": "result",
                "schema": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"}},
                    "required": ["ok"],
                },
            },
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ['{"ok": true}', '```json\n{"ok": true}\n```'])
async def test_ollama_structured_and_repair(monkeypatch, text):
    chat = AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(content=text)))
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient", lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock())
    )
    result = await GenerateCallback("ollama/test")(request())
    assert result.structured_content.model_dump(mode="json") == {"ok": True}
    assert chat.call_args.kwargs["format"]["type"] == "object"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["structured output not supported", "model does not support format"])
async def test_unsupported_retry_cached(monkeypatch, error):
    response = SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))
    chat = AsyncMock(side_effect=[ValueError(error), response, response])
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient", lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock())
    )
    callback = GenerateCallback("ollama/test")
    await callback(request())
    await callback(request())
    assert chat.await_count == 3
    assert chat.call_args.kwargs["format"] is None


@pytest.mark.asyncio
async def test_invalid_schema_rejected(monkeypatch):
    chat = AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(content='{"ok": 4}')))
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient", lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock())
    )
    with pytest.raises(jsonschema.ValidationError):
        await GenerateCallback("ollama/test")(request())


@pytest.mark.asyncio
async def test_unrelated_error_not_retried(monkeypatch):
    chat = AsyncMock(side_effect=ConnectionError("offline"))
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient", lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock())
    )
    with pytest.raises(ConnectionError):
        await GenerateCallback("ollama/test")(request())
    assert chat.await_count == 1


@pytest.mark.asyncio
async def test_litellm_callback(monkeypatch):
    completion = AsyncMock(
        return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))])
    )
    monkeypatch.setattr("modules.tools.browser_stagehand.litellm.acompletion", completion)
    assert (await GenerateCallback("bedrock/test")(request())).structured_content.model_dump(mode="json") == {
        "ok": True
    }
    assert completion.call_args.kwargs["response_format"]["json_schema"]["strict"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("locked", [False, True])
async def test_browser_session_lifecycle(monkeypatch, fail, native, locked, tmp_path):
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    page = SimpleNamespace()
    cdp = SimpleNamespace(send=AsyncMock(return_value={"targetInfo": {"targetId": "target"}}), detach=AsyncMock())
    context = SimpleNamespace(
        storage_state=AsyncMock(),
        new_page=AsyncMock(return_value=page),
        new_cdp_session=AsyncMock(return_value=cdp),
        close=AsyncMock(),
    )
    connection = SimpleNamespace(new_context=AsyncMock(return_value=context))
    playwright = SimpleNamespace(
        chromium=SimpleNamespace(executable_path="chrome", connect_over_cdp=AsyncMock(return_value=connection)),
        stop=AsyncMock(),
    )
    browser = SimpleNamespace(
        cdp_url="ws://localhost",
        context=SimpleNamespace(pages=AsyncMock(return_value=[SimpleNamespace(page_id="target")])),
        close=AsyncMock(),
    )
    stagehand = SimpleNamespace(
        close=AsyncMock(),
        act=AsyncMock(return_value=SimpleNamespace(data={"success": True})),
        observe=AsyncMock(return_value=SimpleNamespace(data=[])),
    )
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.async_playwright",
        lambda: SimpleNamespace(start=AsyncMock(return_value=playwright)),
    )
    lock = tmp_path / "SingletonLock"
    lock.symlink_to("previous-container-1207")
    (tmp_path / "session-state.json").write_text("{}")
    launch = AsyncMock(
        side_effect=[RuntimeError("Chrome exited before its debugging port was ready with code 21"), browser]
        if locked
        else None,
        return_value=browser,
    )
    monkeypatch.setattr("modules.tools.browser_stagehand.local_browser.launch", launch)
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.Stagehand.create",
        AsyncMock(side_effect=RuntimeError("initialization failed") if fail else None, return_value=stagehand),
    )
    if native:
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    session = BrowserSession(
        StagehandConfig(
            modelName="openai/test" if native else "ollama/test",
            localBrowserLaunchOptions={"args": [], "user_data_dir": str(tmp_path)},
        )
    )
    if fail:
        with pytest.raises(RuntimeError):
            await session.init()
    else:
        await session.init()
        assert await page.act("click") == {"success": True}
        assert await page.observe() == []
        await session.close()
    assert launch.await_count == (2 if locked else 1)
    assert lock.is_symlink()
    assert connection.new_context.call_args.kwargs["storage_state"] == str(tmp_path / "session-state.json")
    if locked:
        from pathlib import Path

        assert launch.call_args.kwargs["user_data_dir"] != str(tmp_path)
        assert not Path(launch.call_args.kwargs["user_data_dir"]).exists()
    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()
    playwright.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_system_messages_and_root_request(monkeypatch):
    params = request().model_dump(mode="json", by_alias=True)
    params["system_prompt"] = "browser instructions"
    params["temperature"] = 0.3
    params["stop_sequences"] = ["STOP"]
    chat = AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(content='{"ok": true}')))
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient", lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock())
    )
    await GenerateCallback("ollama/test")(SimpleNamespace(root=LLMStructuredGenerateParams.model_validate(params)))
    assert chat.call_args.kwargs["messages"][1]["content"] == "browser instructions"
    assert chat.call_args.kwargs["options"]["temperature"] == 0.3
    assert chat.call_args.kwargs["options"]["stop"] == ["STOP"]


@pytest.mark.asyncio
async def test_callback_rejects_non_text():
    params = request()
    params.messages[0].content = [{"type": "image", "data": "", "mime_type": "image/png"}]
    with pytest.raises(ValueError, match="text messages"):
        await GenerateCallback("ollama/test")(params)


@pytest.mark.asyncio
async def test_fallback_failure_propagates(monkeypatch):
    chat = AsyncMock(side_effect=[ValueError("format unsupported"), ConnectionError("offline")])
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient", lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock())
    )
    with pytest.raises(ConnectionError):
        await GenerateCallback("ollama/test")(request())
    assert chat.await_count == 2


@pytest.mark.asyncio
async def test_callback_rejects_message_output():
    with pytest.raises(ValueError, match="structured-output request"):
        await GenerateCallback("ollama/test")(SimpleNamespace())


@pytest.mark.parametrize(
    ("model", "variable", "value", "expected"),
    [
        ("ollama/test", "OLLAMA_TIMEOUT", "900", 900),
        ("ollama/test", "OLLAMA_TIMEOUT", "invalid", 120),
        ("openai/test", "LITELLM_TIMEOUT", "750", 750),
        ("openai/test", "LITELLM_TIMEOUT", "0", None),
        ("bedrock/test", "LITELLM_TIMEOUT", "750", 1200),
    ],
)
def test_llm_timeout_configuration(monkeypatch, model, variable, value, expected):
    from modules.tools.browser_stagehand import get_browser_llm_timeout

    monkeypatch.setenv(variable, value)
    assert get_browser_llm_timeout(model) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["act", "observe"])
@pytest.mark.parametrize("inference", [False, True])
async def test_browser_deadline_pauses_for_rpc_inference(monkeypatch, method, inference):
    import asyncio

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    monkeypatch.setenv("BROWSER_DEFAULT_TIMEOUT", "30")
    monkeypatch.setenv("OLLAMA_TIMEOUT", "1")
    session = BrowserSession(StagehandConfig(modelName="ollama/test"))

    async def callback():
        async with session.callback.inference_deadline():
            await asyncio.sleep(0.06)

    async def operation(*args, **kwargs):
        if inference:
            # RPC callbacks run in a different task, without operation context propagation.
            await asyncio.create_task(callback())
        else:
            await asyncio.sleep(0.06)
        return SimpleNamespace(data="result")

    call = AsyncMock(side_effect=operation)
    session.stagehand = SimpleNamespace(**{method: call})
    session.sdk_page = object()
    if inference:
        assert await getattr(session, method)("instruction") == "result"
    else:
        with pytest.raises(TimeoutError):
            await getattr(session, method)("instruction")
    assert "timeout" not in call.call_args.kwargs
    assert session.callback.deadline is None


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["ollama", "openai"])
async def test_inference_timeout_is_enforced(monkeypatch, provider):
    import asyncio

    monkeypatch.setattr("modules.tools.browser_stagehand.get_browser_llm_timeout", lambda model: 0.01)

    async def stalled(**kwargs):
        await asyncio.sleep(1)

    close = AsyncMock()
    if provider == "ollama":
        monkeypatch.setattr(
            "modules.tools.browser_stagehand.ollama.AsyncClient",
            lambda **kw: SimpleNamespace(chat=stalled, close=close),
        )
    else:
        monkeypatch.setattr("modules.tools.browser_stagehand.litellm.acompletion", stalled)
    with pytest.raises(TimeoutError):
        await GenerateCallback(f"{provider}/test")(request())
    if provider == "ollama":
        close.assert_awaited_once()


@pytest.mark.asyncio
async def test_browser_deadline_resumes_with_remaining_time(monkeypatch):
    import asyncio

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    monkeypatch.setenv("BROWSER_DEFAULT_TIMEOUT", "80")
    session = BrowserSession(StagehandConfig(modelName="ollama/test"))

    async def operation(*args, **kwargs):
        await asyncio.sleep(0.05)
        async with session.callback.inference_deadline():
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.05)
        return SimpleNamespace(data="should time out")

    session.stagehand = SimpleNamespace(observe=operation)
    session.sdk_page = object()
    with pytest.raises(TimeoutError):
        await session.observe()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", [None, "profile"])
@pytest.mark.parametrize(
    "message",
    [
        "Chrome exited before its debugging port was ready with code 21",
        "Chrome exited before its debugging port was ready with code 1",
    ],
)
async def test_launch_failure_recovery_is_bounded(monkeypatch, tmp_path, profile, message):
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    playwright = SimpleNamespace(chromium=SimpleNamespace(executable_path="chrome"), stop=AsyncMock())
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.async_playwright",
        lambda: SimpleNamespace(start=AsyncMock(return_value=playwright)),
    )
    launch = AsyncMock(side_effect=RuntimeError(message))
    monkeypatch.setattr("modules.tools.browser_stagehand.local_browser.launch", launch)
    session = BrowserSession(
        StagehandConfig(
            modelName="ollama/test",
            localBrowserLaunchOptions={
                "args": [],
                "user_data_dir": str(tmp_path) if profile else None,
            },
        )
    )
    with pytest.raises(RuntimeError, match=message):
        await session.init()
    assert launch.await_count == (2 if profile and message.endswith("21") else 1)
    if session.temporary_profile:
        from pathlib import Path

        assert not Path(session.temporary_profile.name).exists()
    playwright.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_overlapping_inference_and_cancellation(monkeypatch):
    import asyncio

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    monkeypatch.setenv("BROWSER_DEFAULT_TIMEOUT", "100")
    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def callback():
        try:
            async with session.callback.inference_deadline():
                started.set()
                await asyncio.Event().wait()
        finally:
            cancelled.set()

    tasks = []

    async def operation(*args, **kwargs):
        tasks.extend([asyncio.create_task(callback()), asyncio.create_task(callback())])
        await started.wait()
        await asyncio.Event().wait()

    session.stagehand = SimpleNamespace(observe=operation)
    session.sdk_page = object()
    task = asyncio.create_task(session.observe())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.gather(*tasks, return_exceptions=True)
    assert cancelled.is_set()
    assert session.callback.deadline is None


@pytest.mark.asyncio
async def test_google_callback_key_and_model(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "fixture-key")
    completion = AsyncMock(
        return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))])
    )
    monkeypatch.setattr("modules.tools.browser_stagehand.litellm.acompletion", completion)
    await GenerateCallback("google/test")(request())
    assert completion.call_args.kwargs["model"] == "gemini/test"
    assert completion.call_args.kwargs["api_key"] == "fixture-key"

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
async def test_callback_logs_provider_lifecycle_with_prompt_and_response(monkeypatch, caplog):
    prompt_secret = "PROMPT_DIAGNOSTIC_SENTINEL"
    prompt = f"Fill the form with password={prompt_secret} and account=alice"
    response_secret = "RESPONSE_DIAGNOSTIC_SENTINEL"
    response_text = f'{{"ok": true, "api_key": "{response_secret}"}}'
    payload = request().model_dump(mode="json", by_alias=True)
    payload["messages"][0]["content"]["text"] = prompt
    params = LLMStructuredGenerateParams.model_validate(payload)
    chat = AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(content=response_text)))
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient", lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock())
    )
    callback = GenerateCallback("ollama/test")
    callback.operation = "act"

    with caplog.at_level("INFO", logger="modules.tools.browser_stagehand"):
        await callback(params)

    assert "provider response received" in caplog.text
    assert "request completed" in caplog.text
    assert "operation=act" in caplog.text
    assert "response_chars=" in caplog.text
    assert "account=alice" in caplog.text
    assert "password=[REDACTED]" in caplog.text
    assert prompt_secret not in caplog.text
    assert response_secret not in caplog.text
    assert '"api_key": "[REDACTED]"' in caplog.text


@pytest.mark.asyncio
async def test_callback_logs_provider_error_type_and_message(monkeypatch, caplog):
    chat = AsyncMock(side_effect=TimeoutError("Authorization: Bearer ERROR_DIAGNOSTIC_SENTINEL"))
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient", lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock())
    )

    with caplog.at_level("WARNING", logger="modules.tools.browser_stagehand"):
        with pytest.raises(TimeoutError):
            await GenerateCallback("ollama/test")(request())

    assert "provider request failed" in caplog.text
    assert "exception_type=TimeoutError" in caplog.text
    assert "Authorization: Bearer [REDACTED]" in caplog.text
    assert "ERROR_DIAGNOSTIC_SENTINEL" not in caplog.text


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
@pytest.mark.parametrize("model", ["openai/local-model", "google/test"])
@pytest.mark.parametrize("configured", [False, True])
async def test_callback_uses_chat_connection_without_embedding_settings(monkeypatch, model, configured):
    monkeypatch.delenv("CYBER_AGENT_LLM_API_BASE", raising=False)
    monkeypatch.delenv("CYBER_AGENT_LLM_API_KEY", raising=False)
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_API_BASE", "http://embedding.invalid/v1")
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_API_KEY", "embedding-key")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key")
    if configured:
        monkeypatch.setenv("CYBER_AGENT_LLM_API_BASE", "http://chat.invalid/v1")
        monkeypatch.setenv("CYBER_AGENT_LLM_API_KEY", "chat-key")
    completion = AsyncMock(
        return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))])
    )
    monkeypatch.setattr("modules.tools.browser_stagehand.litellm.acompletion", completion)
    await GenerateCallback(model)(request())
    arguments = completion.call_args.kwargs
    if configured:
        assert arguments["api_base"] == "http://chat.invalid/v1"
        assert arguments["api_key"] == "chat-key"
    else:
        assert "api_base" not in arguments
        assert arguments.get("api_key") == ("google-key" if model.startswith("google/") else None)


@pytest.mark.asyncio
async def test_callback_rejects_invalid_chat_endpoint_before_dispatch(monkeypatch):
    monkeypatch.setenv("CYBER_AGENT_LLM_API_BASE", "file:///invalid")
    completion = AsyncMock()
    monkeypatch.setattr("modules.tools.browser_stagehand.litellm.acompletion", completion)
    with pytest.raises(ValueError, match="LLM API base"):
        await GenerateCallback("openai/local-model")(request())
    completion.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True, "missing_target"])
@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("locked", [False, True])
@pytest.mark.parametrize("mode", ["default", "minimal", "har", "invalid_log"])
async def test_browser_session_lifecycle(monkeypatch, fail, native, locked, tmp_path, mode):
    from unittest.mock import Mock

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    page = SimpleNamespace(set_viewport_size=AsyncMock())
    cdp = SimpleNamespace(send=AsyncMock(return_value={"targetInfo": {"targetId": "target"}}), detach=AsyncMock())
    context = SimpleNamespace(
        storage_state=AsyncMock(),
        set_storage_state=AsyncMock(),
        set_extra_http_headers=AsyncMock(),
        pages=[] if fail == "missing_target" else [page],
        new_page=AsyncMock(return_value=page),
        new_cdp_session=AsyncMock(return_value=cdp),
        close=AsyncMock(), on=Mock(), remove_listener=Mock(),
    )
    connection = SimpleNamespace(new_context=AsyncMock(), contexts=[context])
    playwright = SimpleNamespace(
        chromium=SimpleNamespace(executable_path="chrome", connect_over_cdp=AsyncMock(return_value=connection)),
        stop=AsyncMock(),
    )
    browser = SimpleNamespace(
        cdp_url="ws://localhost",
        context=SimpleNamespace(new_page=AsyncMock(return_value=SimpleNamespace(page_id="target"))),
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
        if locked and mode != "minimal"
        else None,
        return_value=browser,
    )
    monkeypatch.setattr("modules.tools.browser_stagehand.local_browser.launch", launch)
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.Stagehand.create",
        AsyncMock(side_effect=RuntimeError("initialization failed") if fail is True else None, return_value=stagehand),
    )
    if native:
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("BROWSER_STAGEHAND_LOG_LEVEL", "invalid" if mode == "invalid_log" else "warn")
    options = {"args": [], "user_data_dir": str(tmp_path)}
    if mode == "minimal":
        options.pop("user_data_dir")
    if mode == "har":
        options["record_har_path"] = str(tmp_path / "network.har")
        options["downloads_path"] = str(tmp_path / "downloads")
    session = BrowserSession(
        StagehandConfig(
            modelName="openai/test" if native else "ollama/test", selfHeal=False,
            localBrowserLaunchOptions=options,
        )
    )
    if fail or mode == "invalid_log":
        with pytest.raises(ValueError if mode == "invalid_log" else RuntimeError):
            await session.init()
    else:
        await session.init()
        from modules.tools.browser_stagehand import Stagehand

        assert Stagehand.create.call_args.kwargs["self_heal"] is False
        assert launch.call_args.kwargs["downloads_path"] == options.get("downloads_path")
        assert await page.act("click") == {"success": True}
        assert await page.observe() == []
        await session.close()
    assert launch.await_count == (2 if locked and mode != "minimal" else 1)
    assert lock.is_symlink()
    connection.new_context.assert_not_awaited()
    if not fail and mode not in {"minimal", "invalid_log"}:
        context.set_storage_state.assert_awaited_once_with(str(tmp_path / "session-state.json"))
    if locked and mode != "minimal":
        from pathlib import Path

        assert launch.call_args.kwargs["user_data_dir"] != str(tmp_path)
        assert not Path(launch.call_args.kwargs["user_data_dir"]).exists()
    context.close.assert_not_awaited()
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


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "failed", "body_error"])
async def test_shared_context_har_capture(tmp_path, outcome):
    import asyncio
    import json

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.har_path = str(tmp_path / "browser_network.har")
    response = SimpleNamespace(
        status=200, status_text="OK", all_headers=AsyncMock(return_value={"content-type": "text/plain"}),
        body=AsyncMock(side_effect=RuntimeError("unavailable") if outcome == "body_error" else None,
                       return_value=b"response"),
    )
    req = SimpleNamespace(
        method="POST", url="https://example.test/", post_data_buffer=b"request", failure="offline",
        all_headers=AsyncMock(return_value={"content-type": "text/plain"}),
        response=AsyncMock(return_value=None if outcome == "failed" else response),
    )
    session._record_request(req)
    await asyncio.gather(*session.har_tasks)
    entries = json.loads((tmp_path / "browser_network.har").read_text())["log"]["entries"]
    assert len(entries) == 1
    assert entries[0]["request"]["postData"]["text"] == "request"
    if outcome == "success":
        assert entries[0]["response"]["content"]["text"] == "response"
    elif outcome == "failed":
        assert entries[0]["response"]["_failure"] == "offline"
    else:
        assert entries[0]["response"]["_body_capture_status"] == "RuntimeError"


@pytest.mark.asyncio
async def test_shared_context_close_flushes_before_browser_teardown(tmp_path):
    from unittest.mock import Mock

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.context = SimpleNamespace(remove_listener=Mock(), storage_state=AsyncMock())
    session.state_path = str(tmp_path / "state.json")
    session.har_path = str(tmp_path / "network.har")
    session.stagehand = SimpleNamespace(close=AsyncMock())
    session.browser = SimpleNamespace(close=AsyncMock())
    session.playwright = SimpleNamespace(stop=AsyncMock())
    await session.close()
    assert session.context.remove_listener.call_count == 2
    session.context.storage_state.assert_awaited_once_with(path=session.state_path)
    assert (tmp_path / "network.har").is_file()
    session.stagehand.close.assert_awaited_once()
    session.browser.close.assert_awaited_once()
    session.playwright.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_sdk_logs_redacted_before_stderr(caplog, capsys):
    from modules.tools.browser_stagehand import RedactedStagehand

    notification = SimpleNamespace(
        level=SimpleNamespace(value="warn"),
        model_dump=lambda **kwargs: {"api_key": "private-fixture-value", "message": "locator failed"},
    )
    with caplog.at_level("WARNING"):
        await RedactedStagehand._handle_stagehand_notification(
            SimpleNamespace(_create_config=SimpleNamespace(logging=SimpleNamespace(level="warn"))), notification
        )
    assert "private-fixture-value" not in caplog.text
    assert "locator failed" in caplog.text
    assert capsys.readouterr().err == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("matches", [0, 1, 2])
async def test_select_page_requires_unique_target(matches):
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    cdp = SimpleNamespace(
        send=AsyncMock(return_value={"targetInfo": {"targetId": "new"}}), detach=AsyncMock()
    )
    session.context = SimpleNamespace(new_cdp_session=AsyncMock(return_value=cdp))
    pages = [SimpleNamespace(page_id="new") for _ in range(matches)]
    context = SimpleNamespace(pages=AsyncMock(return_value=pages), set_active_page=AsyncMock())
    session.browser = SimpleNamespace(context=context)
    page = SimpleNamespace()
    if matches == 1:
        await session.select_page(page)
        assert session.page is page
        assert session.sdk_page is pages[0]
        context.set_active_page.assert_awaited_once_with(pages[0])
    else:
        with pytest.raises(RuntimeError, match="unique Stagehand"):
            await session.select_page(page)
        context.set_active_page.assert_not_awaited()
    cdp.detach.assert_awaited_once()


@pytest.mark.asyncio
async def test_ollama_usage_metadata(monkeypatch):
    import ollama

    response = ollama.ChatResponse(
        message={"role": "assistant", "content": '{"ok":true}'},
        done=True, done_reason="stop", prompt_eval_count=12, eval_count=4,
    )
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient",
        lambda **kwargs: SimpleNamespace(chat=AsyncMock(return_value=response), close=AsyncMock()),
    )
    result = await GenerateCallback("ollama/test")(request())
    assert result.usage.input_tokens == 12
    assert result.usage.output_tokens == 4
    assert result.usage.total_tokens == 16
    assert result.stop_reason == "stop"


@pytest.mark.asyncio
@pytest.mark.parametrize("level", ["off", "error", "warn", "info", "debug"])
async def test_sdk_log_filter(level, caplog, capsys):
    from modules.tools.browser_stagehand import RedactedStagehand

    client = SimpleNamespace(_create_config=SimpleNamespace(logging=SimpleNamespace(level=level)))
    notification = SimpleNamespace(
        level=SimpleNamespace(value="info"), model_dump=lambda **kwargs: {"message": "diagnostic marker"}
    )
    with caplog.at_level("DEBUG"):
        await RedactedStagehand._handle_stagehand_notification(client, notification)
    assert ("diagnostic marker" in caplog.text) is (level in {"debug", "info"})
    assert not capsys.readouterr().err


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["ollama", "openai", "google"])
@pytest.mark.parametrize("usage", [True, False])
async def test_provider_metadata_optional(monkeypatch, provider, usage):
    import litellm
    import ollama

    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    if provider == "ollama":
        response = ollama.ChatResponse(
            message={"role": "assistant", "content": '{"ok":true}'}, done=True, done_reason="stop",
            **({"prompt_eval_count": 8, "eval_count": 2} if usage else {}),
        )
        monkeypatch.setattr(
            "modules.tools.browser_stagehand.ollama.AsyncClient",
            lambda **kwargs: SimpleNamespace(chat=AsyncMock(return_value=response), close=AsyncMock()),
        )
    else:
        response = litellm.ModelResponse(
            choices=[{"message": {"role": "assistant", "content": '{"ok":true}'}, "finish_reason": "stop"}],
            usage={"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10} if usage else None,
        )
        if not usage:
            response.usage = None
        monkeypatch.setattr("modules.tools.browser_stagehand.litellm.acompletion", AsyncMock(return_value=response))
    result = await GenerateCallback(f"{provider}/test")(request())
    assert result.stop_reason == "stop"
    assert (result.usage is not None) is usage
    if usage:
        assert result.usage.total_tokens == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["storage", "stagehand", "browser", "playwright", "none"])
async def test_close_always_releases_owned_resources(stage, tmp_path):
    import asyncio
    from unittest.mock import Mock

    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    failure = RuntimeError("cleanup failed")
    session.context = SimpleNamespace(
        remove_listener=Mock(), storage_state=AsyncMock(side_effect=failure if stage == "storage" else None)
    )
    session.state_path = str(tmp_path / "state.json")
    session.har_path = str(tmp_path / "network.har")
    session.har_tasks.add(asyncio.create_task(asyncio.sleep(0)))
    session.stagehand = SimpleNamespace(close=AsyncMock(side_effect=failure if stage == "stagehand" else None))
    session.browser = SimpleNamespace(close=AsyncMock(side_effect=failure if stage == "browser" else None))
    session.playwright = SimpleNamespace(stop=AsyncMock(side_effect=failure if stage == "playwright" else None))
    session.temporary_profile = SimpleNamespace(cleanup=Mock())
    if stage == "none":
        await session.close()
    else:
        with pytest.raises(RuntimeError, match="cleanup failed"):
            await session.close()
    session.browser.close.assert_awaited_once()
    session.playwright.stop.assert_awaited_once()
    session.temporary_profile.cleanup.assert_called_once()


@pytest.mark.asyncio
async def test_har_get_without_body_or_output_path():
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    req = SimpleNamespace(
        method="GET", url="https://example.test/", post_data_buffer=None, failure="offline",
        all_headers=AsyncMock(return_value={}), response=AsyncMock(return_value=None),
    )
    await session._capture_request(req)
    assert "postData" not in next(iter(session.har_entries))["request"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc_raises", [True, False])
async def test_inference_timeout_identity_survives_rpc(rpc_raises):
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig, StagehandOperationTimeout

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.sdk_page = object()

    async def operation(*args, **kwargs):
        session.callback.inference_timed_out = True
        if rpc_raises:
            raise RuntimeError("remote callback failed")
        return SimpleNamespace(data={"success": False})

    session.stagehand = SimpleNamespace(act=operation)
    with pytest.raises(StagehandOperationTimeout) as error:
        await session.act("submit")
    assert error.value.source == "inference"
    assert session.callback.deadline is None


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ['{"ok": true}', '{"ok": "invalid"}'])
async def test_provider_usage_recorded_before_validation(monkeypatch, text):
    from unittest.mock import Mock

    import ollama

    response = ollama.ChatResponse(
        message={"role": "assistant", "content": text}, prompt_eval_count=12, eval_count=4,
    )
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient",
        lambda **kw: SimpleNamespace(chat=AsyncMock(return_value=response), close=AsyncMock()),
    )
    sink = Mock()
    callback = GenerateCallback("ollama/test", sink)
    if "invalid" in text:
        with pytest.raises(jsonschema.ValidationError):
            await callback(request())
    else:
        await callback(request())
    sink.assert_called_once()
    assert sink.call_args.args[0]["input_tokens"] == 12
    assert sink.call_args.args[0]["output_tokens"] == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("counts", [{}, {"prompt_eval_count": 8}, {"eval_count": 3}])
async def test_partial_provider_usage_and_broken_accounting_sink(monkeypatch, counts):
    from unittest.mock import Mock

    import ollama

    response = ollama.ChatResponse(message={"role": "assistant", "content": '{"ok": true}'}, **counts)
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient",
        lambda **kw: SimpleNamespace(chat=AsyncMock(return_value=response), close=AsyncMock()),
    )
    sink = Mock()
    await GenerateCallback("ollama/test", sink)(request())
    assert sink.call_args.args[0]["input_tokens"] == counts.get("prompt_eval_count", 0)
    assert sink.call_args.args[0]["output_tokens"] == counts.get("eval_count", 0)
    sink.side_effect = RuntimeError("sensitive accounting error")
    await GenerateCallback("ollama/test", sink)(request())


@pytest.mark.asyncio
async def test_litellm_usage_includes_cache_tokens(monkeypatch):
    from unittest.mock import Mock

    import litellm

    response = litellm.ModelResponse(
        choices=[{"message": {"role": "assistant", "content": '{"ok": true}'}}],
        usage={"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25,
               "prompt_tokens_details": {"cached_tokens": 8}, "cache_creation_input_tokens": 2},
    )
    monkeypatch.setattr(litellm, "acompletion", AsyncMock(return_value=response))
    sink = Mock()
    await GenerateCallback("openai/browser", sink)(request())
    assert sink.call_args.args[0]["cache_read_tokens"] == 8
    assert sink.call_args.args[0]["cache_write_tokens"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("provider failed"), TimeoutError("inference timeout")])
async def test_provider_failure_has_no_estimated_usage(monkeypatch, error):
    from unittest.mock import Mock

    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient",
        lambda **kw: SimpleNamespace(chat=AsyncMock(side_effect=error), close=AsyncMock()),
    )
    sink = Mock()
    with pytest.raises(type(error)):
        await GenerateCallback("ollama/test", sink)(request())
    sink.assert_not_called()


@pytest.mark.asyncio
async def test_usage_for_structured_fallback_and_json_repair(monkeypatch):
    from unittest.mock import Mock

    import ollama

    chat = AsyncMock(side_effect=[
        RuntimeError("structured output format unsupported"),
        ollama.ChatResponse(message={"role": "assistant", "content": '```json\n{"ok": true}\n```'},
                            prompt_eval_count=7, eval_count=3),
    ])
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient",
        lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock()),
    )
    sink = Mock()
    await GenerateCallback("ollama/test", sink)(request())
    assert chat.await_count == 2
    sink.assert_called_once()
    assert sink.call_args.args[0]["input_tokens"] == 7


def test_browser_usage_binding_replaced_and_reset(monkeypatch, tmp_path):
    from unittest.mock import Mock

    from modules.tools import browser
    from modules.tools.browser_stagehand import BrowserSession

    monkeypatch.setattr(browser, "_BROWSER", None)
    browser.set_browser_usage_callback(Mock())
    service = browser.initialize_browser("ollama", "test", str(tmp_path))
    first, second = Mock(), Mock()
    browser.set_browser_usage_callback(first)
    session = BrowserSession(service.stagehand_config)
    session.callback.usage_callback({"input_tokens": 1})
    first.assert_called_once()
    browser.set_browser_usage_callback(second)
    session.callback.usage_callback({"input_tokens": 2})
    second.assert_called_once()
    # A recovered session receives the same operation callback.
    BrowserSession(service.stagehand_config).callback.usage_callback({"input_tokens": 3})
    assert second.call_count == 2
    new_service = browser.initialize_browser("ollama", "test", str(tmp_path))
    assert new_service.stagehand_config.usage_callback is None

def test_redirect_status_policy():
    from modules.tools.browser_stagehand import REDIRECT_STATUSES

    assert {301, 302, 303, 307, 308} == REDIRECT_STATUSES
    assert 304 not in REDIRECT_STATUSES
    assert 200 not in REDIRECT_STATUSES


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 301, 302, 303, 304, 307, 308])
async def test_redirect_capture_skips_body(tmp_path, status):
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.har_path = str(tmp_path / "network.har")
    response = SimpleNamespace(
        status=status, status_text="status",
        all_headers=AsyncMock(return_value={"location": "/next", "set-cookie": "id=test"}),
        body=AsyncMock(return_value=b"body"),
    )
    req = SimpleNamespace(
        method="GET", url="https://example.test/", post_data_buffer=None,
        all_headers=AsyncMock(return_value={}), response=AsyncMock(return_value=response),
    )
    await session._capture_request(req)
    entry = next(iter(session.har_entries))["response"]
    assert entry["status"] == status
    assert entry["redirectURL"] == "/next"
    if status in {301, 302, 303, 307, 308}:
        response.body.assert_not_awaited()
        assert entry["_body_capture_status"] == "redirect"
        assert entry["bodySize"] == -1
        assert "content" not in entry
    else:
        response.body.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["act", "observe"])
@pytest.mark.parametrize("selection", [None, {"elementId": "2-1", "description": "Sign in password=SELECTION_SENTINEL", "method": "click"}])
async def test_action_selection_instructions_and_diagnostics(monkeypatch, operation, selection):
    import json

    chat = AsyncMock(return_value=SimpleNamespace(
        message=SimpleNamespace(content=json.dumps({"action": selection})),
    ))
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient",
        lambda **kw: SimpleNamespace(chat=chat, close=AsyncMock()),
    )
    data = request().model_dump(mode="json", by_alias=True)
    data["response_format"]["schema"] = {"type": "object"}
    params = LLMStructuredGenerateParams.model_validate(data)
    callback = GenerateCallback("ollama/test")
    callback.operation = operation
    await callback(params)
    prompt = str(chat.call_args.kwargs["messages"])
    assert ("Never substitute a similar control" in prompt) is (operation == "act")
    if operation == "act":
        assert callback.action_selections[-1]["selection_null"] is (selection is None)
        assert "arguments" not in callback.action_selections[-1]
        assert "SELECTION_SENTINEL" not in str(callback.action_selections)
    else:
        assert callback.action_selections == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sdk_failure", [False, True])
async def test_null_selection_is_no_actionable_element_and_resets(sdk_failure):
    from modules.tools.browser_stagehand import BrowserSession, StagehandConfig

    session = BrowserSession(StagehandConfig(modelName="ollama/test"))
    session.sdk_page = object()
    session.callback.action_selections = [{"selection_null": False, "request_id": "stale"}]

    async def act(instruction, page):
        assert session.callback.action_selections == []
        session.callback.action_selections.append({"selection_null": True})
        if sdk_failure:
            raise RuntimeError("SDK failed after null selection")
        return SimpleNamespace(data=SimpleNamespace(success=True))

    with pytest.raises(RuntimeError, match="No observe results"):
        await session._operation(act, "Click the absent control")
    assert session.callback.operation == "unknown"
    assert session.callback.deadline is None

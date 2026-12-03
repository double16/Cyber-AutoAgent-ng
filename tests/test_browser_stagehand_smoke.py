"""Opt-in real Chromium checks; inference is controlled and needs no model server."""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock

import ollama
import pytest
from stagehand import LLMStructuredGenerateParams

from modules.handlers.react.agent_event_handler import AgentEventHandler
from modules.tools import browser as mod

pytestmark = pytest.mark.browser


@pytest.fixture
def smoke_page_url():
    """Serve an isolated page with a popup, form control, and attachment."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/download":
                body = b"controlled download"
                self.send_response(200)
                self.send_header("Content-Disposition", 'attachment; filename="smoke.txt"')
            else:
                body = b"""<html><body><input id="name"><button id="popup"
                onclick="window.open('/next')">Open</button><a id="download"
                href="/download">Download</a><h1>Smoke page</h1></body></html>"""
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout_source", ["browser", "inference"])
async def test_stagehand_browser_smoke(monkeypatch, tmp_path, smoke_page_url, timeout_source):
    """Exercise both clients, tool artifacts, tab adoption, and uncertain recovery."""
    for variable in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("BROWSER_DEFAULT_TIMEOUT", "10000")
    monkeypatch.setenv("BROWSER_STAGEHAND_LOG_LEVEL", "warn")
    monkeypatch.setattr(mod, "_BROWSER", None)
    service = mod.initialize_browser("ollama", "smoke-test-unused", str(tmp_path), proxy={})
    action_calls = []
    handler = AgentEventHandler(
        operation_id="OP_SMOKE", provider_id="ollama", model_id="smoke-test-unused",
        emit_operation_init=False, start_metrics_thread=False,
    )
    mod.set_browser_usage_callback(handler.record_external_model_usage)
    response = ollama.ChatResponse(
        message={"role": "assistant", "content": '{"ok": true}'}, prompt_eval_count=12, eval_count=4,
    )
    monkeypatch.setattr(
        "modules.tools.browser_stagehand.ollama.AsyncClient",
        lambda **kwargs: SimpleNamespace(chat=AsyncMock(return_value=response), close=AsyncMock()),
    )
    inference_request = LLMStructuredGenerateParams.model_validate({
        "messages": [{"role": "user", "content": {"type": "text", "text": "controlled smoke"}}],
        "response_format": {"type": "json_schema", "name": "result", "schema": {
            "type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
        }},
    })

    try:
        async with asyncio.timeout(100):
            await service.ensure_init()

            async def setup():
                await service.page.goto(smoke_page_url)
                await service.stagehand.sdk_page.locator("#name").fill("sdk fill")
                assert await service.page.locator("#name").input_value() == "sdk fill"
                monkeypatch.setattr(
                    service.stagehand.stagehand, "observe",
                    AsyncMock(return_value=SimpleNamespace(data=[])),
                )

                async def open_popup(_instruction, **_kwargs):
                    await service.stagehand.callback(inference_request)
                    await service.stagehand.sdk_page.locator("#popup").click()
                    return SimpleNamespace(data=SimpleNamespace(success=True))

                monkeypatch.setattr(service.stagehand.stagehand, "act", open_popup)

            await service.run_in_browser_loop(setup)
            await asyncio.wait_for(mod.browser_perform_action("Click Open"), timeout=30)
            assert handler.coordinator.current_usage().input_tokens == 12
            assert service.page.url.endswith("/next")
            screenshot_result = await mod.browser_take_screenshot()
            screenshots = list(tmp_path.glob("browser_screenshot_*.png"))
            assert len(screenshots) == 1, screenshot_result
            assert screenshots[0].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
            assert "Capture unavailable" not in screenshot_result

            async def download():
                async with service.page.expect_download(timeout=10000) as pending:
                    await service.stagehand.sdk_page.locator("#download").click()
                item = await pending.value
                await item.save_as(tmp_path / "smoke-download.txt")

            await service.run_in_browser_loop(download)
            assert (tmp_path / "smoke-download.txt").read_text() == "controlled download"
            deadline = asyncio.get_running_loop().time() + 3
            while not list(tmp_path.glob("download_*_smoke.txt")) and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.05)
            saved_downloads = list(tmp_path.glob("download_*_smoke.txt"))
            assert len(saved_downloads) == 1
            assert saved_downloads[0].read_text() == "controlled download"

            async def timeout_setup():
                async def interrupted_action(instruction, **_kwargs):
                    action_calls.append(instruction)
                    if timeout_source == "inference":
                        service.stagehand.callback.inference_timed_out = True
                        raise RuntimeError("controlled RPC callback failure")
                    raise TimeoutError("controlled browser timeout")

                monkeypatch.setattr(service.stagehand.stagehand, "act", interrupted_action)

            await service.run_in_browser_loop(timeout_setup)
            with pytest.raises(RuntimeError, match="outcome uncertain.*recovered without replaying"):
                await asyncio.wait_for(mod.browser_perform_action("Click controlled timeout"), timeout=40)
            assert action_calls == ["Click controlled timeout"]
            assert service.page.url.endswith("/next")
            assert not service._crashed

            async def verify_recovered_page():
                await service.stagehand.callback(inference_request)
                await service.stagehand.sdk_page.locator("#name").fill("recovered")
                assert await service.page.locator("#name").input_value() == "recovered"

            await service.run_in_browser_loop(verify_recovered_page)
            assert handler.coordinator.current_usage().input_tokens == 24
            assert handler.coordinator.current_usage().output_tokens == 8
            assert handler.model_usage()[0]["model_calls"] == 2
            assert (tmp_path / "browser_network.har").is_file()
    finally:
        mod.close_browser()
        service._loop_thread.join(timeout=2)
        assert not service._loop_thread.is_alive()

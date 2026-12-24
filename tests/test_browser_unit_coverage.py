import asyncio
import json
import logging
from collections import deque
from contextlib import asynccontextmanager
from types import SimpleNamespace
from types import SimpleNamespace as ActResult
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel

from modules.tools import browser as mod

# Zero timing keeps fake-browser tests off real 1s settles / 0.25s polls;
# production defaults (1.0s settle, 0.25s poll, 10s page-change timeout) are
# asserted separately below.
_FAST_TIMING = {"settle_delay_seconds": 0, "page_change_poll_interval_seconds": 0}


class ForeignActResult:
    def __init__(self, success: bool, message: str, action: str):
        self.success = success
        self.message = message
        self.action = action


def test_format_toon_table_and_headers_and_har_body():
    rows = [{"a": "one,two", "b": "line\nbreak"}, {"a": None, "b": "ok"}]

    assert mod.format_toon_table("items", ["a", "b"], rows) == "items[2]{a,b}:\n  one;two,line break\n  ,ok"
    assert mod.format_toon_table("items", ["a"], []) == ""

    headers = {
        "Content-Type": "text/html",
        "X-Test": "1",
        "Accept": "*/*",
    }
    formatted = mod.format_headers(headers)
    assert "`Content-Type`: `text/html`" in formatted
    assert "`X-Test`: `1`" in formatted
    assert "Accept" not in formatted

    assert mod.form_har_body("text/plain", b"hello") == {
        "mimeType": "text/plain",
        "text": "hello",
        "encoding": "utf-8",
    }
    assert mod.form_har_body("application/octet-stream", b"\xff")["encoding"] == "base64"


def test_extract_domain_handles_public_and_local_domains(monkeypatch):
    values = {
        "https://www.example.co.uk/path": SimpleNamespace(domain="example", suffix="co.uk"),
        "server.orb.local": SimpleNamespace(domain="orb", suffix=""),
    }
    monkeypatch.setattr(mod.tldextract, "extract", lambda value: values[value])

    assert mod.extract_domain("https://www.example.co.uk/path") == "example.co.uk"
    assert mod.extract_domain("server.orb.local") == "orb"


def test_page_change_summary_ignores_script_and_whitespace_but_reports_visible_changes():
    unchanged = mod._page_change_summary(
        "<main>Hello</main><script>loading = true</script>",
        "<main>  Hello </main><script>loading = false</script>",
    )
    changed = mod._page_change_summary("<main>Register</main>", "<main>Welcome</main>")

    assert unchanged["changed"] is False
    assert changed["changed"] is True
    assert changed["before_preview"] == "Register"
    assert changed["after_preview"] == "Welcome"


@pytest.mark.asyncio
async def test_browser_action_waits_for_page_change_and_reports_result(monkeypatch):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakePage:
        url = "https://example.test/register"

        def __init__(self):
            self.content_value = "<main>Register</main>"
            self.wait_timeout = None

        async def content(self):
            return self.content_value

        async def act(self, action):
            assert action == "Click register"
            self.content_value = "<main>Registration complete</main>"
            return ActResult(success=True, message="Action performed", action="click")

        async def wait_for_load_state(self, state, timeout):
            assert state == "networkidle"
            self.wait_timeout = timeout

        async def observe(self, _instruction):
            return [SimpleNamespace(description="registration complete")]

        async def evaluate(self, expression):
            if "querySelectorAll" in expression:
                return []
            if "return state.events" in expression:
                return []
            return None

    class FakeBrowser:
        stagehand = None
        def __init__(self):
            self.page = FakePage()
            self.context = SimpleNamespace(pages=[])
            self.page_domain = "example.test"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return FakeTimeout()

        async def run_in_browser_loop(self, function):
            return await function()

        @asynccontextmanager
        async def interaction_context_capture(self, **_kwargs):
            yield SimpleNamespace(
                requests=[],
                logs=[],
                dialogs=[],
                downloads=[],
                summarize=AsyncMock(return_value="network summary"),
            )

    fake_browser = FakeBrowser()
    monkeypatch.setattr(mod, "get_browser", lambda: fake_browser)

    result = await mod.browser_perform_action("Click register", wait_for_page_change=True, **_FAST_TIMING)

    assert fake_browser.page.wait_timeout == 10_000
    assert '"changed": true' in result
    assert '"timed_out": false' in result
    assert "network summary" in result


def test_normalize_action_result_accepts_protocol_shapes_and_rejects_malformed_results():
    foreign_failure = mod._normalize_action_result(
        ForeignActResult(False, "No observe results found for action Enter SecretValue", "Enter SecretValue")
    )
    mapping_success = mod._normalize_action_result({"success": True, "message": "performed"})
    malformed = mod._normalize_action_result({"success": "true", "message": "Enter SecretValue"})

    assert foreign_failure.recognized is True
    assert foreign_failure.success is False
    assert foreign_failure.failure_reason == "no_actionable_element"
    assert foreign_failure.type_name == "ForeignActResult"
    assert mapping_success.recognized is True
    assert mapping_success.success is True
    assert malformed.recognized is False
    assert malformed.failure_reason == "unexpected_action_result"




@pytest.mark.parametrize(("configured_timeout", "expected_timeout"), [(None, 240_000), ("12_345", 12_345)])
def test_browser_service_uses_default_or_explicit_timeout(monkeypatch, configured_timeout, expected_timeout):
    class FakeStagehand:
        def __init__(self, _config):
            self.llm = None

    if configured_timeout is None:
        monkeypatch.delenv("BROWSER_DEFAULT_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("BROWSER_DEFAULT_TIMEOUT", configured_timeout.replace("_", ""))
    monkeypatch.setattr(mod, "Stagehand", FakeStagehand)
    service = mod.BrowserService("ollama", "fixture-model")
    try:
        assert service.default_timeout == expected_timeout
    finally:
        service._loop.call_soon_threadsafe(service._loop.stop)
        service._loop_thread.join(timeout=2)


@pytest.mark.asyncio
async def test_browser_action_retries_once_when_failed_attempt_has_no_side_effects(monkeypatch, caplog):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakePage:
        url = "https://example.test/register"

        def __init__(self):
            self.actions = []

        async def content(self):
            return "<main>Register</main>"

        async def act(self, action):
            self.actions.append(action)
            if len(self.actions) == 1:
                return ForeignActResult(False, "No observe results found", action)
            return ForeignActResult(True, "Action performed", action)

        async def wait_for_load_state(self, *_args, **_kwargs):
            return None

        async def observe(self, _instruction):
            return []

        async def evaluate(self, expression):
            if "querySelectorAll" in expression:
                return [{
                    "index": 0,
                    "name": "email",
                    "visible": True,
                    "disabled": False,
                    "read_only": False,
                    "value_present": False,
                    "value_length": 0,
                }]
            if "return state.events" in expression:
                return []
            return None

    class FakeBrowser:
        stagehand = None
        def __init__(self):
            self.page = FakePage()
            self.context = SimpleNamespace(pages=[])
            self.page_domain = "example.test"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return FakeTimeout()

        async def run_in_browser_loop(self, function):
            return await function()

        @asynccontextmanager
        async def interaction_context_capture(self, **_kwargs):
            yield SimpleNamespace(
                requests=[], logs=[], dialogs=[], downloads=[], summarize=AsyncMock(return_value="network summary")
            )

    fake_browser = FakeBrowser()
    monkeypatch.setattr(mod, "get_browser", lambda: fake_browser)

    with caplog.at_level(logging.INFO, logger=mod.__name__):
        result = await mod.browser_perform_action("Enter alice@example.test into the Email field", **_FAST_TIMING)

    assert len(fake_browser.page.actions) == 2
    assert "Visible control identifiers: email" in fake_browser.page.actions[1]
    assert '"attempt_count": 2' in caplog.text
    assert "alice@example.test" not in caplog.text
    assert "network summary" in result


@pytest.mark.asyncio
async def test_browser_action_does_not_retry_after_form_event(monkeypatch):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakePage:
        url = "https://example.test/register"

        def __init__(self):
            self.action_count = 0

        async def content(self):
            return "<main>Register</main>"

        async def act(self, _action):
            self.action_count += 1
            return ForeignActResult(False, "No observe results found", "fill")

        async def evaluate(self, expression):
            if "querySelectorAll" in expression:
                return []
            if "return state.events" in expression:
                return [{"type": "input", "tag": "input", "name": "email"}]
            return None

    class FakeBrowser:
        stagehand = None
        def __init__(self):
            self.page = FakePage()
            self.context = SimpleNamespace(pages=[])
            self.page_domain = "example.test"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return FakeTimeout()

        async def run_in_browser_loop(self, function):
            return await function()

        @asynccontextmanager
        async def interaction_context_capture(self, **_kwargs):
            yield SimpleNamespace(requests=[], logs=[], dialogs=[], downloads=[], summarize=AsyncMock())

    fake_browser = FakeBrowser()
    monkeypatch.setattr(mod, "get_browser", lambda: fake_browser)

    with pytest.raises(RuntimeError, match="no_actionable_element"):
        await mod.browser_perform_action("Enter alice@example.test into the Email field", **_FAST_TIMING)

    assert fake_browser.page.action_count == 1


@pytest.mark.asyncio
async def test_browser_action_logs_secret_safe_form_state_change(monkeypatch, caplog):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakePage:
        url = "https://example.test/register"

        def __init__(self):
            self.snapshots = [
                [{"index": 0, "name": "password", "value_present": False, "value_length": 0}],
                [{"index": 0, "name": "password", "value_present": True, "value_length": 18}],
            ]

        async def content(self):
            return "<main>Register</main>"

        async def act(self, _action):
            return ForeignActResult(success=True, message="Action performed", action="fill")

        async def wait_for_load_state(self, *_args, **_kwargs):
            return None

        async def observe(self, _instruction):
            return []

        async def evaluate(self, expression):
            if "querySelectorAll" in expression:
                return self.snapshots.pop(0)
            if "return state.events" in expression:
                return [{"type": "input", "tag": "input", "name": "password"}]
            return None

    class FakeBrowser:
        stagehand = None
        def __init__(self):
            self.page = FakePage()
            self.context = SimpleNamespace(pages=[])
            self.page_domain = "example.test"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return FakeTimeout()

        async def run_in_browser_loop(self, function):
            return await function()

        @asynccontextmanager
        async def interaction_context_capture(self, **_kwargs):
            yield SimpleNamespace(
                requests=[],
                logs=[],
                dialogs=[],
                downloads=[],
                summarize=AsyncMock(return_value="network summary"),
            )

    monkeypatch.setattr(mod, "get_browser", lambda: FakeBrowser())

    with caplog.at_level(logging.INFO, logger=mod.__name__):
        await mod.browser_perform_action("Enter VerySensitiveValue into the Password field", **_FAST_TIMING)

    assert '"changed_control_count": 1' in caplog.text
    assert '"value_changed_control_count": 1' in caplog.text
    assert '"form_event_count": 1' in caplog.text
    assert '"stagehand_success": true' in caplog.text
    assert "VerySensitiveValue" not in caplog.text
    assert "input action" in caplog.text


@pytest.mark.asyncio
async def test_browser_action_warns_when_input_does_not_change_form_state(monkeypatch, caplog):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakePage:
        url = "https://example.test/register"

        async def content(self):
            return "<main>Register</main>"

        async def act(self, _action):
            return {"success": True, "message": "Action performed", "action": "fill"}

        async def wait_for_load_state(self, *_args, **_kwargs):
            return None

        async def observe(self, _instruction):
            return []

        async def evaluate(self, expression):
            if "querySelectorAll" in expression:
                return [{"index": 0, "name": "email", "value_present": False, "value_length": 0}]
            if "return state.events" in expression:
                return []
            return None

    class FakeBrowser:
        stagehand = None
        def __init__(self):
            self.page = FakePage()
            self.context = SimpleNamespace(pages=[])
            self.page_domain = "example.test"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return FakeTimeout()

        async def run_in_browser_loop(self, function):
            return await function()

        @asynccontextmanager
        async def interaction_context_capture(self, **_kwargs):
            yield SimpleNamespace(
                requests=[],
                logs=[],
                dialogs=[],
                downloads=[],
                summarize=AsyncMock(return_value="network summary"),
            )

    monkeypatch.setattr(mod, "get_browser", lambda: FakeBrowser())

    with caplog.at_level(logging.WARNING, logger=mod.__name__):
        result = await mod.browser_perform_action("Enter user@example.test into the Email field", **_FAST_TIMING)

    assert "completed without a form-value change or input/change event" in caplog.text
    assert "user@example.test" not in caplog.text
    assert "network summary" in result


@pytest.mark.asyncio
async def test_browser_action_raises_when_stagehand_reports_failure(monkeypatch, caplog):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakePage:
        url = "https://example.test/register"

        async def content(self):
            return "<main>Register</main>"

        async def act(self, _action):
            return ForeignActResult(
                success=False,
                message="No observe results found for action Enter SecretValue",
                action="Enter SecretValue",
            )

        async def wait_for_load_state(self, *_args, **_kwargs):
            pytest.fail("A negative Stagehand result must stop before page waiting")

        async def observe(self, _instruction):
            pytest.fail("A negative Stagehand result must stop before page observation")

        async def evaluate(self, expression):
            if "querySelectorAll" in expression:
                return [{"index": 0, "name": "password", "value_present": False, "value_length": 0}]
            if "return state.events" in expression:
                return []
            return None

    class FakeBrowser:
        stagehand = None
        def __init__(self):
            self.page = FakePage()
            self.context = SimpleNamespace(pages=[])
            self.page_domain = "example.test"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return FakeTimeout()

        async def run_in_browser_loop(self, function):
            return await function()

        @asynccontextmanager
        async def interaction_context_capture(self, **_kwargs):
            yield SimpleNamespace(
                requests=[],
                logs=[],
                dialogs=[],
                downloads=[],
                summarize=AsyncMock(return_value="network summary"),
            )

    monkeypatch.setattr(mod, "get_browser", lambda: FakeBrowser())

    with caplog.at_level(logging.INFO, logger=mod.__name__), pytest.raises(
            RuntimeError, match="Stagehand browser action failed: no_actionable_element"
    ):
        await mod.browser_perform_action("Enter SecretValue into the Password field", **_FAST_TIMING)

    assert '"stagehand_success": false' in caplog.text
    assert '"stagehand_failure_reason": "no_actionable_element"' in caplog.text
    assert "SecretValue" not in caplog.text


@pytest.mark.asyncio
async def test_browser_action_diagnostics_failure_does_not_fail_action(monkeypatch, caplog):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakePage:
        url = "https://example.test/register"

        async def content(self):
            return "<main>Register</main>"

        async def act(self, _action):
            return {"success": True, "message": "Action performed"}

        async def wait_for_load_state(self, *_args, **_kwargs):
            return None

        async def observe(self, _instruction):
            return []

        async def evaluate(self, _expression):
            raise RuntimeError("diagnostics unavailable")

    class FakeBrowser:
        stagehand = None
        def __init__(self):
            self.page = FakePage()
            self.context = SimpleNamespace(pages=[])
            self.page_domain = "example.test"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return FakeTimeout()

        async def run_in_browser_loop(self, function):
            return await function()

        @asynccontextmanager
        async def interaction_context_capture(self, **_kwargs):
            yield SimpleNamespace(
                requests=[],
                logs=[],
                dialogs=[],
                downloads=[],
                summarize=AsyncMock(return_value="network summary"),
            )

    monkeypatch.setattr(mod, "get_browser", lambda: FakeBrowser())

    with caplog.at_level(logging.WARNING, logger=mod.__name__):
        result = await mod.browser_perform_action("Click register", **_FAST_TIMING)

    assert "form snapshot failed: RuntimeError" in caplog.text
    assert "event capture failed to start: RuntimeError" in caplog.text
    assert "network summary" in result


@pytest.mark.asyncio
async def test_browser_observation_timeout_returns_safe_dom_fallback(monkeypatch):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakePage:
        url = "https://example.test/register"

        async def observe(self, _instruction):
            raise TimeoutError()

        async def evaluate(self, expression):
            if "querySelectorAll" in expression:
                return [{
                    "index": 0,
                    "name": "email",
                    "visible": True,
                    "disabled": False,
                    "read_only": False,
                    "value_present": False,
                    "value_length": 0,
                }]
            return None

    class FakeBrowser:
        stagehand = None
        page = FakePage()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return FakeTimeout()

        async def run_in_browser_loop(self, function):
            return await function()

    monkeypatch.setattr(mod, "get_browser", lambda: FakeBrowser())

    result = await mod.browser_observe_page("registration controls")

    assert result[0].startswith("Degraded browser observation")
    assert result[-1] == "Visible form controls: email"


@pytest.mark.asyncio
async def test_interaction_collector_delegates_summary():
    browser = SimpleNamespace(simplify_metadata_for_llm=AsyncMock(return_value="summary"))
    collector = mod.InteractionCollector(browser)
    collector.requests.append("req")
    collector.downloads.append("file")
    collector.logs.append({"type": "log", "args": []})
    collector.dialogs.append({"type": "alert", "message": "hi"})

    assert await collector.summarize() == "summary"
    browser.simplify_metadata_for_llm.assert_awaited_once()


@pytest.mark.asyncio
async def test_browser_service_metadata_writes_logs_and_formats_sections(tmp_path):
    service = mod.BrowserService.__new__(mod.BrowserService)
    service.artifacts_dir = str(tmp_path)
    service.stagehand = SimpleNamespace(
        context=SimpleNamespace(
            browser=SimpleNamespace(
                browser_type=SimpleNamespace(name="chromium"),
                version="1.0",
            )
        )
    )
    service.simplify_requests_for_llm = AsyncMock(return_value="requests[1]{url}:\n  https://example.com")

    summary = await service.simplify_metadata_for_llm(
        requests=["req"],
        downloads=["/tmp/file.txt"],
        logs=[{"type": "error", "args": ["bad", {"x": 1}]}],
        dialogs=[{"type": "alert", "message": "hello"}],
    )

    assert "console_logs[1]" in summary
    assert "dialogs[1]" in summary
    assert "downloaded_files[1]" in summary
    assert "requests[1]" in summary
    assert list(tmp_path.glob("logs_*.log"))


@pytest.mark.asyncio
async def test_browser_service_metadata_truncates_long_log_and_dialog(tmp_path):
    service = mod.BrowserService.__new__(mod.BrowserService)
    service.artifacts_dir = str(tmp_path)
    summary = await service.simplify_metadata_for_llm(
        requests=[],
        downloads=[],
        logs=[{"type": "debug", "args": ["x" * 300]}],
        dialogs=[{"type": "alert", "message": "y" * 300}],
    )
    assert "..." in summary


@pytest.mark.asyncio
async def test_browser_tool_wrappers_use_fake_browser(monkeypatch, tmp_path):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakeBrowserContext:
        def __init__(self):
            self.headers = None

        async def set_extra_http_headers(self, headers):
            self.headers = headers

        async def cookies(self):
            return [
                {
                    "name": "sid",
                    "value": "abc",
                    "domain": "example.com",
                    "path": "/",
                    "expires": -1,
                    "httpOnly": True,
                    "secure": True,
                    "sameSite": "Lax",
                }
            ]

    class FakePage:
        async def content(self):
            return "<html>ok</html>"

        async def evaluate(self, expression):
            return {"expression": expression}

        async def observe(self, instruction):
            return [SimpleNamespace(description=f"observed {instruction}")]

        async def screenshot(self, *, path, full_page):
            assert full_page is True
            with open(path, "wb") as artifact:
                artifact.write(b"png")

    class FakeBrowser:
        stagehand = None
        def __init__(self):
            self.context = FakeBrowserContext()
            self.page = FakePage()
            self.artifacts_dir = str(tmp_path)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def run_in_browser_loop(self, fn):
            return await fn()

        def timeout(self):
            return FakeTimeout()

    fake_browser = FakeBrowser()
    monkeypatch.setattr(mod, "get_browser", lambda: fake_browser)

    assert (await mod.browser_set_headers()).startswith("No headers provided")
    assert "Applied 1" in await mod.browser_set_headers({"x-test": "1"})
    assert fake_browser.context.headers == {"x-test": "1"}
    assert "HTML content saved" in await mod.browser_get_page_html()
    assert list(tmp_path.glob("browser_page_*.html"))
    assert "Screenshot saved" in await mod.browser_take_screenshot()
    assert list(tmp_path.glob("browser_screenshot_*.png"))
    assert await mod.browser_evaluate_js("() => 1") == {"expression": "() => 1"}
    cookies_csv = await mod.browser_get_cookies()
    assert "sid,abc,example.com" in cookies_csv
    assert await mod.browser_observe_page("links") == ["observed links"]


@pytest.mark.asyncio
async def test_browser_take_screenshot_reports_missing_artifact_without_returning_reference(monkeypatch, tmp_path):
    class FakeTimeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class MissingArtifactPage:
        async def screenshot(self, *, path, full_page):
            return None

    class FakeBrowser:
        stagehand = None
        artifacts_dir = str(tmp_path)
        page = MissingArtifactPage()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def run_in_browser_loop(self, fn):
            return await fn()

        def timeout(self):
            return FakeTimeout()

    monkeypatch.setattr(mod, "get_browser", lambda: FakeBrowser())

    result = await mod.browser_take_screenshot()

    assert result == "Browser screenshot was not captured: no artifact file was produced."
    assert "artifact:" not in result
    assert not list(tmp_path.glob("browser_screenshot_*.png"))


class ElementsModel(BaseModel):
    elements: list[str]


class OtherModel(BaseModel):
    value: str










@pytest.mark.asyncio
@pytest.mark.parametrize("artifacts_enabled", [True, False])
async def test_navigation_preserves_rendered_page_before_next_interaction(monkeypatch, tmp_path, artifacts_enabled):
    events = []

    class Page:
        async def goto(self, url):
            events.append(("goto", url))

        async def content(self):
            events.append("snapshot")
            return '<form><input name="identity 👤"></form>'

        async def observe(self, _instruction):
            events.append("observe")
            return [SimpleNamespace(description="Login controls")]

    class Browser:
        artifacts_dir = str(tmp_path) if artifacts_enabled else None
        page_domain = "example.com"
        page = Page()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        @asynccontextmanager
        async def timeout(self):
            yield

        @asynccontextmanager
        async def interaction_context_capture(self, **_kwargs):
            yield SimpleNamespace(summarize=AsyncMock(return_value="Network observations"))

        async def run_in_browser_loop(self, function):
            return await function()

    monkeypatch.setattr(mod, "get_browser", Browser)
    result = await mod.browser_goto_url("https://example.com/login")
    assert "Login controls" in result and "Network observations" in result
    saved = list(tmp_path.glob("browser_page_*.html"))
    if artifacts_enabled:
        assert events == [("goto", "https://example.com/login"), "snapshot", "observe"]
        assert len(saved) == 1 and str(saved[0]) in result
        assert "identity 👤" in saved[0].read_text()
    else:
        assert events == [("goto", "https://example.com/login"), "observe"]
        assert not saved


@pytest.mark.asyncio
async def test_browser_goto_url_uses_http_fallback_after_non_retriable_navigation_error(monkeypatch, tmp_path):
    class Timeout:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class ApiResponse:
        status = 403
        headers = {"server": "cloudflare", "x-test": "present"}

        async def text(self):
            return "Cloudflare challenge"

    class RequestClient:
        async def get(self, *_args, **_kwargs):
            return ApiResponse()

    class Browser:
        artifacts_dir = str(tmp_path)
        context = SimpleNamespace(request=RequestClient())
        page = SimpleNamespace(goto=AsyncMock(side_effect=RuntimeError("blocked by target")))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def timeout(self):
            return Timeout()

        async def run_in_browser_loop(self, function):
            return await function()

        async def reset(self):
            raise AssertionError("non-retriable failures must use fallback without a reset")

    monkeypatch.setattr(mod, "get_browser", lambda: Browser())

    result = await mod.browser_goto_url("https://example.com/path")

    assert "HTTP fallback executed" in result
    assert "Detected Cloudflare/WAF indicators" in result
    assert len(list(tmp_path.glob("http_fallback_*.txt"))) == 3


@pytest.mark.asyncio
async def test_browser_loop_serializes_and_allows_nested_operations_on_its_own_loop():
    service = mod.BrowserService.__new__(mod.BrowserService)
    service._loop = asyncio.get_running_loop()
    service._op_lock = None
    service._active_ops = 0
    service._active_ops_peak = 0
    service._active_ops_violations = 0

    async def nested():
        return "nested"

    async def outer():
        return await service.run_in_browser_loop(nested)

    assert await service.run_in_browser_loop(outer) == "nested"
    assert service._active_ops_peak == 1
    assert service._active_ops_violations == 0

    service._loop = None
    with pytest.raises(RuntimeError, match="not initialized"):
        await service.run_in_browser_loop(nested)


@pytest.mark.asyncio
async def test_initialize_browser_merges_default_headers_and_get_browser_requires_init(monkeypatch):
    created = {}

    class StubBrowser:
        def __init__(self, provider, model, artifacts_dir, headers, proxy=None):
            created.update(
                provider=provider,
                model=model,
                artifacts_dir=artifacts_dir,
                headers=headers,
                proxy=proxy,
            )

    monkeypatch.setattr(mod, "BrowserService", StubBrowser)
    monkeypatch.setenv("CYBER_BROWSER_DEFAULT_HEADERS", "true")
    browser = mod.initialize_browser("ollama", "model", "/tmp/artifacts", {"User-Agent": "custom"})
    assert browser is mod._BROWSER
    assert created["headers"]["user-agent"] == "custom"
    assert "accept-language" in created["headers"]

    mod._BROWSER = None

    with pytest.raises(ValueError, match="Browser not initialized"):
        async with mod.get_browser():
            pass


@pytest.mark.asyncio
async def test_browser_ensure_init_configures_stagehand_and_registers_events(tmp_path):
    events = []

    class Context:
        def set_default_timeout(self, value):
            events.append(("timeout", value))

        def set_default_navigation_timeout(self, value):
            events.append(("navigation", value))

    class Page:
        def set_default_timeout(self, value):
            events.append(("page_timeout", value))

        def set_default_navigation_timeout(self, value):
            events.append(("page_navigation", value))

        def on(self, name, callback):
            events.append(("on", name, callback))

    stagehand = SimpleNamespace(
        init=AsyncMock(),
        context=Context(),
        page=Page(),
    )
    service = mod.BrowserService.__new__(mod.BrowserService)
    service._initialized = False
    service._bound_page = None
    service._page_listeners = []
    service.stagehand = stagehand
    service.default_timeout = 50.0
    service.artifacts_dir = str(tmp_path)
    service.run_in_browser_loop = lambda function: function()
    service.emit_async = AsyncMock()

    await service.ensure_init()
    await service.ensure_init()

    stagehand.init.assert_awaited_once()
    assert service._initialized is True
    assert [item[1] for item in events if item[0] == "on"] == [
        "crash", "dialog", "download", "request", "request", "response", "requestfailed", "requestfinished", "console"
    ]


@pytest.mark.asyncio
async def test_browser_reset_handles_close_failure_and_uninitialized_state():
    service = mod.BrowserService.__new__(mod.BrowserService)
    service._initialized = True
    service.stagehand = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("close failed")))
    service.run_in_browser_loop = lambda function: function()

    await service.reset()
    assert service._initialized is False
    await service.reset()
    mod._BROWSER = None
    mod.close_browser()


@pytest.mark.asyncio
async def test_reset_authentication_browser_session_clears_state_without_closing_service(monkeypatch):
    class Page:
        url = "https://target.test/account"

        def __init__(self):
            self.evaluations = []
            self.navigations = []

        async def evaluate(self, expression):
            self.evaluations.append(expression)

        async def goto(self, url):
            self.navigations.append(url)

    class Context:
        def __init__(self):
            self.clear_cookies = AsyncMock()
            self.set_extra_http_headers = AsyncMock()

    class Browser:
        def __init__(self):
            self.page = Page()
            self.context = Context()
            self.run_calls = 0
            self.recent_requests = deque()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def run_in_browser_loop(self, function):
            self.run_calls += 1
            return await function()

    browser = Browser()
    monkeypatch.setattr(mod, "get_browser", lambda: browser)

    await mod.reset_authentication_browser_session()

    assert browser.run_calls == 1
    browser.context.clear_cookies.assert_awaited_once()
    browser.context.set_extra_http_headers.assert_awaited_once_with({})
    assert "localStorage.clear" in browser.page.evaluations[0]
    assert browser.page.navigations == ["about:blank"]


@pytest.mark.parametrize("status", [200, 301, 302, 303, 304, 307, 308])
@pytest.mark.parametrize("body_result", ["success", "empty", "timeout", "missing", "protocol", "unexpected"])
@pytest.mark.asyncio
async def test_simplify_requests_for_llm_writes_har_and_network_summary(tmp_path, caplog, body_result, status):
    service = mod.BrowserService.__new__(mod.BrowserService)
    service.artifacts_dir = str(tmp_path)
    service.stagehand = SimpleNamespace(
        context=SimpleNamespace(
            browser=SimpleNamespace(
                browser_type=SimpleNamespace(name="chromium"),
                version="1.2.3",
            )
        )
    )

    class FakeResponse:
        status = 200
        status_text = "Found"

        async def all_headers(self):
            return {
                "content-type": "text/html",
                "location": "https://example.com/next",
                "set-cookie": "sid=abc; Path=/",
                "x-response": "yes",
            }

        async def body(self):
            if body_result == "timeout":
                raise TimeoutError
            if body_result in {"missing", "protocol"}:
                message = "No resource with given identifier found" if body_result == "missing" else "Protocol error"
                raise mod.PlaywrightError(message)
            if body_result == "unexpected":
                raise RuntimeError("unexpected body failure")
            return b"" if body_result == "empty" else b"<html>redirect</html>"

    FakeResponse.status = status

    class FakeRequest:
        method = "POST"
        url = "https://example.com/login?next=%2Fadmin"
        headers = {"content-type": "application/json"}
        post_data_buffer = b'{"user":"a"}'
        timing = {
            "startTime": 1_700_000_000_000,
            "domainLookupStart": 1,
            "domainLookupEnd": 3,
            "connectStart": 3,
            "connectEnd": 5,
            "requestStart": 5,
            "responseStart": 11,
            "responseEnd": 20,
            "secureConnectionStart": 4,
        }

        async def all_headers(self):
            return {
                "content-type": "application/json",
                "cookie": "sid=abc",
                "x-request": "yes",
            }

        async def response(self):
            return FakeResponse()

    class HealthyRequest(FakeRequest):
        async def response(self):
            response = FakeResponse()
            response.status = 200
            response.body = AsyncMock(return_value=b"second response")
            return response

    with caplog.at_level("DEBUG", logger=mod.__name__):
        summary = await service.simplify_requests_for_llm([FakeRequest(), HealthyRequest()])

    assert "network_calls[2]" in summary
    assert "`POST` `https://example.com/login?next=%2Fadmin`" in summary
    assert f"Status Code: `{status}`" in summary
    har_files = list(tmp_path.glob("network_calls_*.har"))
    assert har_files
    har = json.loads(har_files[0].read_text())
    entry = har["log"]["entries"][0]
    assert entry["request"]["queryString"] == [{"name": "next", "value": "/admin"}]
    assert entry["request"]["cookies"][0]["name"] == "sid"
    assert entry["response"]["redirectURL"] == "https://example.com/next"

    expected = "available" if body_result in {"success", "empty"} else (
        "timeout" if body_result == "timeout" else "unavailable"
    )
    if status in {301, 302, 303, 307, 308}:
        expected = "redirect"
    assert entry["response"]["_body_capture_status"] == expected
    assert f"Body Capture: `{expected}`" in summary
    assert 'har-entry-index="0"' in summary and 'har-entry-index="1"' in summary
    assert len(har["log"]["entries"]) == 2
    assert entry["response"]["bodySize"] == (
        len(b"<html>redirect</html>") if expected == "available" and body_result == "success"
        else 0 if expected == "available" else -1
    )
    assert ("content" in entry["response"]) is (expected == "available")
    assert har["log"]["entries"][1]["response"]["_body_capture_status"] == "available"
    assert har["log"]["entries"][1]["response"]["bodySize"] == len(b"second response")
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert bool(errors) is (expected != "redirect" and body_result in {"protocol", "unexpected"})


@pytest.mark.asyncio
async def test_simplify_requests_handles_request_without_response_or_body(tmp_path):
    service = mod.BrowserService.__new__(mod.BrowserService)
    service.artifacts_dir = str(tmp_path)
    service.stagehand = SimpleNamespace(
        context=SimpleNamespace(
            browser=SimpleNamespace(
                browser_type=SimpleNamespace(name="chromium"),
                version="1.0",
            )
        )
    )

    class NoResponseRequest:
        method = "GET"
        url = "https://example.test/path"
        headers = {}
        post_data_buffer = b""
        timing = {
            "startTime": 1_700_000_000_000,
            "domainLookupStart": -1,
            "domainLookupEnd": -1,
            "connectStart": -1,
            "connectEnd": -1,
            "requestStart": -1,
            "responseStart": -1,
            "responseEnd": -1,
            "secureConnectionStart": -1,
        }

        async def all_headers(self):
            return {}

        async def response(self):
            return None

    summary = await service.simplify_requests_for_llm([NoResponseRequest()])
    assert "No Response was received" in summary
    assert "network_calls[1]" in summary


@pytest.mark.asyncio
async def test_simplify_requests_handles_response_timeout(tmp_path):
    service = mod.BrowserService.__new__(mod.BrowserService)
    service.artifacts_dir = str(tmp_path)
    service.stagehand = SimpleNamespace(
        context=SimpleNamespace(
            browser=SimpleNamespace(
                browser_type=SimpleNamespace(name="chromium"),
                version="1.0",
            )
        )
    )

    class TimeoutRequest:
        method = "GET"
        url = "https://example.test/slow"
        headers = {}
        post_data_buffer = None
        timing = {
            "startTime": 1,
            "domainLookupStart": -1,
            "domainLookupEnd": -1,
            "connectStart": -1,
            "connectEnd": -1,
            "requestStart": -1,
            "responseStart": -1,
            "responseEnd": -1,
            "secureConnectionStart": -1,
        }

        async def all_headers(self):
            return {}

        async def response(self):
            raise TimeoutError

    assert "No Response was received" in await service.simplify_requests_for_llm([TimeoutRequest()])


@pytest.mark.asyncio
async def test_interaction_context_capture_filters_and_unhooks(monkeypatch):
    service = mod.BrowserService.__new__(mod.BrowserService)
    service.simplify_metadata_for_llm = AsyncMock(return_value="summary")
    registered = {}
    removed = []
    service.on = lambda name, fn: registered.setdefault(name, fn)
    service.off = lambda name, fn: removed.append((name, fn))

    async def run_in_loop(fn):
        return await fn()

    service.run_in_browser_loop = run_in_loop

    async with service.interaction_context_capture(only_domains=["example.com"]) as collector:
        registered["request"](SimpleNamespace(method="GET", url="https://example.com/a"))
        registered["request"](SimpleNamespace(method="OPTIONS", url="https://example.com/skip"))
        registered["request"](SimpleNamespace(method="GET", url="https://other.test/a"))
        registered["download"]("/tmp/file")
        registered["dialog"](SimpleNamespace(type="alert", message="hi", default_value=""))

        class FakeArg:
            async def json_value(self):
                return {"x": 1}

        await registered["console"](SimpleNamespace(type="log", args=[FakeArg()]))
        assert len(collector.requests) == 1
        assert collector.downloads == ["/tmp/file"]
        assert collector.dialogs[0]["message"] == "hi"
        assert collector.logs[0]["args"] == [{"x": 1}]

    assert len(removed) == 7


@pytest.fixture
def isolated_proxy_env(monkeypatch):
    """Remove ambient proxy variables so proxy resolution uses only test-controlled env."""
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        monkeypatch.delenv(name, raising=False)


def test_resolve_browser_proxy_from_env_vars():
    # Test HTTP_PROXY
    proxy = mod.resolve_browser_proxy(environ={"HTTP_PROXY": "http://192.168.1.100:8080"})
    assert proxy == {"server": "http://192.168.1.100:8080"}

    # Test HTTPS_PROXY
    proxy = mod.resolve_browser_proxy(environ={"HTTPS_PROXY": "http://10.0.0.1:8080"})
    assert proxy == {"server": "http://10.0.0.1:8080"}

    # Test lowercase http_proxy / https_proxy
    proxy = mod.resolve_browser_proxy(environ={"http_proxy": "http://proxy.local:3128"})
    assert proxy == {"server": "http://proxy.local:3128"}

    proxy = mod.resolve_browser_proxy(environ={"https_proxy": "https://proxy.local:8443"})
    assert proxy == {"server": "https://proxy.local:8443"}

    # Test ALL_PROXY / all_proxy
    proxy = mod.resolve_browser_proxy(environ={"ALL_PROXY": "socks5://127.0.0.1:1080"})
    assert proxy == {"server": "socks5://127.0.0.1:1080"}

    # Test NO_PROXY / no_proxy bypass
    proxy = mod.resolve_browser_proxy(
        environ={
            "HTTP_PROXY": "http://127.0.0.1:8080",
            "NO_PROXY": "localhost,127.0.0.1,.internal",
        }
    )
    assert proxy == {
        "server": "http://127.0.0.1:8080",
        "bypass": "localhost,127.0.0.1,.internal",
    }


def test_resolve_browser_proxy_auth_and_schemes(isolated_proxy_env):
    # Proxy with credentials
    proxy = mod.resolve_browser_proxy("http://admin:secret123@127.0.0.1:8080")
    assert proxy == {
        "server": "http://127.0.0.1:8080",
        "username": "admin",
        "password": "secret123",
    }

    # Proxy with URL-encoded special characters in auth
    proxy = mod.resolve_browser_proxy("http://user%40domain:p%40ss%3Aword@proxy:8080")
    assert proxy == {
        "server": "http://proxy:8080",
        "username": "user@domain",
        "password": "p@ss:word",
    }

    # Schemeless proxy string defaults to http
    proxy = mod.resolve_browser_proxy("127.0.0.1:8080")
    assert proxy == {"server": "http://127.0.0.1:8080"}

    # IPv6 address
    proxy = mod.resolve_browser_proxy("http://[::1]:8080")
    assert proxy == {"server": "http://[::1]:8080"}


def test_resolve_browser_proxy_dict_and_empty(isolated_proxy_env):
    # Explicit dict
    proxy_dict = {"server": "http://burp:8080", "username": "u", "password": "p"}
    res = mod.resolve_browser_proxy(proxy_dict)
    assert res == proxy_dict
    assert res is not proxy_dict  # Returns a copy

    # Explicit dict attaches bypass from env if not present
    res = mod.resolve_browser_proxy(
        {"server": "http://burp:8080"},
        environ={"no_proxy": "localhost"},
    )
    assert res == {"server": "http://burp:8080", "bypass": "localhost"}

    # Empty/None returns None when no env set
    assert mod.resolve_browser_proxy(None, environ={}) is None
    assert mod.resolve_browser_proxy("", environ={}) is None
    assert mod.resolve_browser_proxy("   ", environ={}) is None


def test_browser_service_configures_proxy_launch_options(monkeypatch, isolated_proxy_env):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:8080")

    # Mock Stagehand to avoid actual browser/network initialization
    monkeypatch.setattr(mod, "Stagehand", lambda config: SimpleNamespace(llm=None))

    service = mod.BrowserService(
        provider="ollama",
        model="test-model",
        artifacts_dir=None,
    )
    try:
        assert service.proxy == {"server": "http://127.0.0.1:8080"}
        launch_opts = service.stagehand_config.local_browser_launch_options
        assert launch_opts["proxy"] == {"server": "http://127.0.0.1:8080"}
        assert "--ignore-certificate-errors" in launch_opts["args"]
        assert launch_opts["ignoreHTTPSErrors"] is True
    finally:
        if service._loop:
            service._loop.call_soon_threadsafe(service._loop.stop)


def test_browser_service_explicit_proxy_override(monkeypatch, isolated_proxy_env):
    monkeypatch.setenv("HTTP_PROXY", "http://env-proxy:8080")
    monkeypatch.setattr(mod, "Stagehand", lambda config: SimpleNamespace(llm=None))

    service = mod.BrowserService(
        provider="ollama",
        model="test-model",
        artifacts_dir=None,
        proxy="http://explicit-proxy:9090",
    )
    try:
        assert service.proxy == {"server": "http://explicit-proxy:9090"}
        launch_opts = service.stagehand_config.local_browser_launch_options
        assert launch_opts["proxy"] == {"server": "http://explicit-proxy:9090"}
    finally:
        if service._loop:
            service._loop.call_soon_threadsafe(service._loop.stop)


@pytest.mark.parametrize(("instruction", "category"), [
    ("Select a country", "selection"), ("Inspect page", "other"), ("Submit form", "activation"),
])
def test_browser_action_categories(instruction, category):
    assert mod._browser_action_category(instruction) == category


@pytest.mark.parametrize(("message", "reason"), [
    ("Failed to parse JSON", "stagehand_response_parse_error"),
    ("JSON decode error", "stagehand_response_parse_error"),
    ("Failed to perform act", "playwright_action_failed"),
    ("provider unavailable", "stagehand_action_failed"),
])
def test_action_failure_reason_categories(message, reason):
    assert mod._stagehand_action_failure_reason(message) == reason


@pytest.mark.asyncio
async def test_response_receipts_remove_query_and_skip_missing_response():
    requests = [
        SimpleNamespace(response=AsyncMock(return_value=None)),
        SimpleNamespace(response=AsyncMock(return_value=SimpleNamespace(status=200)),
                        method="GET", url="https://example.test/path?token=secret#fragment"),
    ]
    receipts = await mod._interaction_response_receipts(requests)
    assert receipts == [{"method": "GET", "url": "https://example.test/path", "status": 200}]
    mod.set_browser_interaction_receipts(receipts)
    returned = mod.latest_browser_interaction_receipts()
    returned[0]["status"] = 500
    assert mod.latest_browser_interaction_receipts()[0]["status"] == 200


def test_ipv6_proxy_without_explicit_port():
    assert mod.resolve_browser_proxy("http://[::1]", environ={}) == {"server": "http://[::1]"}


def test_bedrock_browser_artifact_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "fixture-token")
    service = mod.BrowserService("bedrock", "fixture", artifacts_dir=str(tmp_path),
                                 extra_http_headers={"X-Fixture": "yes"})
    try:
        assert service.model == "bedrock/fixture"
        options = service.stagehand_config.local_browser_launch_options
        assert options["record_har_path"].endswith("browser_network.har")
        assert options["extra_http_headers"] == {"X-Fixture": "yes"}
    finally:
        service._loop.call_soon_threadsafe(service._loop.stop)
        service._loop_thread.join(timeout=2)


@pytest.mark.asyncio
async def test_form_diagnostics_reject_invalid_snapshot_and_event_data():
    page = SimpleNamespace(evaluate=AsyncMock(return_value={"unexpected": "shape"}))
    assert await mod._safe_form_control_snapshot(page) == []
    assert await mod._stop_form_action_event_capture(page) == []
    page.evaluate = AsyncMock(side_effect=RuntimeError("page closed"))
    assert await mod._start_form_action_event_capture(page) is False
    assert await mod._stop_form_action_event_capture(page) == []


def test_renderer_crash_invalidates_service():
    from modules.tools.browser import _BROWSER_RETRIABLE_ERRORS, BrowserService

    service = object.__new__(BrowserService)
    service._mark_crashed()
    assert service._crashed is True
    assert "Page crashed" in _BROWSER_RETRIABLE_ERRORS
    assert "Target crashed" in _BROWSER_RETRIABLE_ERRORS
    assert "unrelated failure" not in _BROWSER_RETRIABLE_ERRORS


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery_fails", [False, True])
@pytest.mark.parametrize("valid_url", [False, True])
async def test_action_timeout_recovers_without_replay(monkeypatch, recovery_fails, valid_url):
    from contextlib import asynccontextmanager

    from modules.tools import browser as mod

    page = SimpleNamespace(
        url="https://example.test/form" if valid_url else "about:blank",
        act=AsyncMock(side_effect=TimeoutError()),
        goto=AsyncMock(side_effect=RuntimeError("navigation failed") if recovery_fails else None),
    )
    browser = SimpleNamespace(
        page=page, page_domain="example.test", context=SimpleNamespace(pages=[]),
        reset=AsyncMock(), ensure_init=AsyncMock(), _crashed=False,
    )

    @asynccontextmanager
    async def capture(**kwargs):
        yield SimpleNamespace(requests=[])

    @asynccontextmanager
    async def get_browser():
        yield browser

    async def run(function):
        return await function()

    browser.interaction_context_capture = capture
    browser.run_in_browser_loop = run
    monkeypatch.setattr(mod, "get_browser", get_browser)
    monkeypatch.setattr(mod, "_safe_form_control_snapshot", AsyncMock(return_value=[]))
    monkeypatch.setattr(mod, "_start_form_action_event_capture", AsyncMock(return_value=False))
    with pytest.raises(RuntimeError, match="outcome uncertain"):
        await mod.browser_perform_action("Submit form", **_FAST_TIMING)
    page.act.assert_awaited_once()
    browser.reset.assert_awaited_once_with(strict=True)
    if valid_url:
        page.goto.assert_awaited_once_with("https://example.test/form")
    else:
        page.goto.assert_not_awaited()
    assert browser._crashed is (recovery_fails or not valid_url)


@pytest.mark.asyncio
@pytest.mark.parametrize("tabs", [0, 1, 2])
@pytest.mark.parametrize("selection_fails", [False, True])
async def test_action_tab_policy_never_replays_completed_action(monkeypatch, tabs, selection_fails):
    from unittest.mock import Mock

    page = Mock()
    page.url = "https://example.test/start"
    page.wait_for_load_state = AsyncMock()
    page.observe = AsyncMock(return_value=[])
    new_pages = [Mock() for _ in range(tabs)]
    for item in new_pages:
        item.url = "https://example.test/new"
        item.is_closed.return_value = False
        item.wait_for_load_state = AsyncMock()
        item.observe = AsyncMock(return_value=[])
    context = SimpleNamespace(pages=[page])
    browser = SimpleNamespace(
        page=page, context=context, page_domain="example.test", _bind_page=Mock(),
    )

    async def act(instruction):
        context.pages.extend(new_pages)
        return {"success": True}

    async def select(selected):
        if selection_fails:
            raise RuntimeError("target match failed")
        browser.page = selected

    page.act = AsyncMock(side_effect=act)
    browser.stagehand = SimpleNamespace(select_page=AsyncMock(side_effect=select))

    @asynccontextmanager
    async def capture(**kwargs):
        yield SimpleNamespace(
            requests=[], logs=[], dialogs=[], downloads=[], summarize=AsyncMock(return_value="summary")
        )

    @asynccontextmanager
    async def get_browser():
        yield browser

    async def run(function):
        return await function()

    browser.run_in_browser_loop = run
    browser.interaction_context_capture = capture
    monkeypatch.setattr(mod, "get_browser", get_browser)
    monkeypatch.setattr(mod, "_safe_form_control_snapshot", AsyncMock(return_value=[]))
    monkeypatch.setattr(mod, "_start_form_action_event_capture", AsyncMock(return_value=False))
    if tabs == 2 or (tabs == 1 and selection_fails):
        with pytest.raises(RuntimeError, match="Multiple new tabs|target match failed"):
            await mod.browser_perform_action("Click link", **_FAST_TIMING)
    else:
        await mod.browser_perform_action("Click link", **_FAST_TIMING)
    page.act.assert_awaited_once()
    assert browser.page is (new_pages[0] if tabs == 1 and not selection_fails else page)
    assert browser._bind_page.call_count == (1 if tabs == 1 and not selection_fails else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("old_closed", [False, True])
async def test_page_binding_removes_only_owned_listeners(old_closed):
    from unittest.mock import Mock

    service = mod.BrowserService.__new__(mod.BrowserService)
    old = Mock()
    old.is_closed.return_value = old_closed
    callback = Mock()
    service._bound_page = old
    service._page_listeners = [("request", callback)]
    service.stagehand = SimpleNamespace(page=Mock(), context=Mock())
    service.default_timeout = 100
    service._bind_page()
    if old_closed:
        old.remove_listener.assert_not_called()
    else:
        old.remove_listener.assert_called_once_with("request", callback)
    assert service._bound_page is service.page
    first_callbacks = list(service._page_listeners)
    service.page.is_closed.return_value = False
    service._bind_page()
    assert service.page.remove_listener.call_count == len(first_callbacks)
    assert len(service._page_listeners) == len(first_callbacks)


@pytest.mark.asyncio
async def test_strict_reset_propagates_teardown_failure():
    service = mod.BrowserService.__new__(mod.BrowserService)
    service._initialized = True
    service.stagehand = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("close failed")))
    service.run_in_browser_loop = lambda function: function()
    with pytest.raises(RuntimeError, match="close failed"):
        await service.reset(strict=True)
    assert service._initialized is True


@pytest.mark.asyncio
async def test_tab_discovery_ignores_closed_popup_and_observes_delayed_target():
    from unittest.mock import Mock

    original, closed, delayed = Mock(), Mock(), Mock()
    closed.is_closed.return_value = True
    delayed.is_closed.return_value = False
    context = SimpleNamespace(pages=[original, closed])

    async def publish():
        await asyncio.sleep(0)
        context.pages.append(delayed)

    task = asyncio.create_task(publish())
    # A small (not zero) settle is required here: the delayed page is only
    # published by a concurrent task, which needs a real yield to run first.
    assert await mod._new_action_pages(context, {original}, settle_delay_seconds=0.01) == [delayed]
    await task


def test_browser_timing_defaults_are_production_values():
    import inspect

    assert inspect.signature(mod._new_action_pages).parameters["settle_delay_seconds"].default == 1.0
    assert inspect.signature(mod._wait_for_page_change).parameters["timeout_seconds"].default == 10
    assert inspect.signature(mod._wait_for_page_change).parameters["poll_interval_seconds"].default == 0.25
    action = inspect.signature(mod.browser_perform_action)
    assert action.parameters["page_change_timeout_seconds"].default == 10
    assert action.parameters["settle_delay_seconds"].default == 1.0
    assert action.parameters["page_change_poll_interval_seconds"].default == 0.25


@pytest.mark.asyncio
async def test_wait_for_page_change_polls_until_content_changes():
    class FakePage:
        def __init__(self):
            self.calls = 0

        async def content(self):
            self.calls += 1
            return "<main>Before</main>" if self.calls == 1 else "<main>After</main>"

    summary = await mod._wait_for_page_change(
        FakePage(), "<main>Before</main>", timeout_seconds=1, poll_interval_seconds=0
    )
    assert summary["changed"] is True
    assert summary["timed_out"] is False


@pytest.mark.asyncio
async def test_wait_for_page_change_times_out_with_zero_poll_interval():
    class FakePage:
        async def content(self):
            return "<main>Before</main>"

    summary = await mod._wait_for_page_change(
        FakePage(), "<main>Before</main>", timeout_seconds=0.01, poll_interval_seconds=0
    )
    assert summary["changed"] is False
    assert summary["timed_out"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"settle_delay_seconds": -1}, "must be >= 0"),
        ({"page_change_poll_interval_seconds": -0.1}, "must be >= 0"),
        ({"page_change_timeout_seconds": 0}, "between 1 and"),
    ],
)
async def test_browser_perform_action_rejects_invalid_timing(kwargs, match):
    with pytest.raises(ValueError, match=match):
        await mod.browser_perform_action("Click register", **kwargs)


def test_runtime_action_contract_explains_uncertain_recovery_and_tab_policy():
    spec = mod.browser_perform_action.tool_spec
    assert "one atomic action" in spec["description"]
    assert "without replaying the action" in spec["description"]
    assert "multiple new tabs are ambiguous" in spec["description"]
    schema = spec["inputSchema"]["json"]
    assert schema["properties"]["action"]["type"] == "string"
    assert schema["properties"]["wait_for_page_change"]["type"] == "boolean"


@pytest.mark.asyncio
async def test_interactive_navigation_snapshot_uses_structured_page_state(monkeypatch):
    class Browser:
        page = SimpleNamespace(url="https://target.test/ui", evaluate=AsyncMock(return_value=[
            "https://target.test/account",
        ]))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def run_in_browser_loop(self, callback):
            return await callback()

    browser = Browser()
    monkeypatch.setattr(mod, "get_browser", lambda: browser)
    assert await mod.interactive_navigation_state() == {
        "url": "https://target.test/ui", "links": ["https://target.test/account"],
    }

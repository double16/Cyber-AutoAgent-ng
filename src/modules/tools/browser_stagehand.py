"""Stagehand v4 integration with Playwright evidence collection."""

import asyncio
import json
import logging
import os
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from http.cookies import SimpleCookie
from types import SimpleNamespace

import jsonschema
import litellm
import ollama
from playwright.async_api import async_playwright
from stagehand import (
    LLMGenerateInput,
    LLMStructuredGenerateParams,
    LLMStructuredGenerateResult,
    Stagehand,
    local_browser,
)

from modules.config.connections import connection_args
from modules.config.providers.ollama_config import get_ollama_timeout
from modules.config.system.env_reader import EnvironmentReader
from modules.tools.browser_har import BODY_LIMIT, HarEntries
from modules.utils.json_repair import repair_json_text
from modules.utils.redaction import redact, redact_text


def _redacted_diagnostic(value):
    """Redact structured secrets and sensitive text before it reaches the operation log."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return redact_text(value)
    return redact(value)


def get_browser_llm_timeout(model: str) -> float | None:
    """Use the same timeout settings as the configured model providers, in seconds."""
    reader = EnvironmentReader()
    if model.startswith("ollama/"):
        return get_ollama_timeout(reader)
    if model.startswith("bedrock/"):
        return 1200
    timeout = reader.get_int("LITELLM_TIMEOUT", 600)
    return timeout if timeout > 0 else None


class StagehandOperationTimeout(TimeoutError):
    """A Stagehand RPC ended without establishing whether browser work stopped."""

    def __init__(self, source):
        self.source = source
        super().__init__(f"Stagehand {source} timeout; operation outcome is uncertain")


class RedactedStagehand(Stagehand):
    """Intercept v4 log notifications before the SDK writes raw data to stderr."""

    async def _handle_stagehand_notification(self, notification):
        level = notification.level.value
        levels = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING,
                  "error": logging.ERROR, "off": logging.CRITICAL + 1}
        if levels[level] < levels[self._create_config.logging.level]:
            return
        logger = logging.getLogger(__name__)
        logger.log(
            levels[level],
            "Stagehand SDK %s",
            json.dumps(_redacted_diagnostic(notification.model_dump(mode="json")), default=str),
        )


class BrowserDeadline:
    """Count only time outside provider inference, including across RPC callback tasks."""

    def __init__(self, timeout):
        self.timer = asyncio.timeout(timeout)
        self.remaining = timeout
        self.inferences = set()
        self.closed = False

    @asynccontextmanager
    async def inference(self):
        task = asyncio.current_task()
        if not self.inferences:
            self.remaining = max(0, self.timer.when() - asyncio.get_running_loop().time())
            self.timer.reschedule(None)
        self.inferences.add(task)
        try:
            yield
        finally:
            self.inferences.remove(task)
            if not self.inferences and not self.closed and not self.timer.expired():
                self.timer.reschedule(asyncio.get_running_loop().time() + self.remaining)


REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


class GenerateCallback:
    """Adapt existing provider configuration to Stagehand's structured protocol."""

    def __init__(self, model: str, usage_callback=None):
        self.usage_callback = usage_callback
        self.model = model
        self.unsupported = False
        self.deadline = None
        self.operation = "unknown"
        self.request_count = 0
        self.action_selections = []
        self.inference_timed_out = False

    async def __call__(self, params: LLMGenerateInput) -> LLMStructuredGenerateResult:
        self.request_count += 1
        request_id = self.request_count
        started = time.perf_counter()
        provider = "ollama" if self.model.startswith("ollama/") else "litellm"
        logger = logging.getLogger(__name__)
        logger.info(
            "Stagehand LLM request started request_id=%s operation=%s provider=%s model=%s",
            request_id,
            self.operation,
            provider,
            self.model.removeprefix("ollama/"),
        )
        request = params.root if hasattr(params, "root") else params
        if not isinstance(request, LLMStructuredGenerateParams):
            logger.warning(
                "Stagehand LLM request rejected request_id=%s operation=%s reason=invalid_request_type",
                request_id,
                self.operation,
            )
            raise ValueError("Browser callback requires a structured-output request")
        schema = request.response_format.model_dump(mode="json", by_alias=True)["schema"]
        messages = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        for message in request.messages:
            blocks = message.content if isinstance(message.content, list) else [message.content]
            blocks = [block.root for block in blocks]
            if any(block.type != "text" for block in blocks):
                raise ValueError("Browser callback requires text messages")
            messages.append({"role": message.role, "content": "\n".join(block.text for block in blocks)})
        messages.insert(0, {"role": "system", "content": f"Return JSON matching this schema: {json.dumps(schema)}"})
        if self.operation == "act":
            messages.insert(1, {"role": "system", "content": (
                "Preserve distinguishing qualifiers in the requested control. "
                "Never substitute a similar control. If the requested control is absent from the "
                "current accessibility tree, return action: null. Do not navigate or guess."
            )})
        temperature = request.temperature if request.temperature is not None else 0
        logger.info(
            "Stagehand LLM prompt request_id=%s operation=%s provider=%s model=%s messages=%s",
            request_id,
            self.operation,
            provider,
            self.model.removeprefix("ollama/"),
            json.dumps(_redacted_diagnostic(messages), ensure_ascii=False, default=str),
        )

        response_metadata = {}

        async def provider_generate(structured, attempt):
            nonlocal response_metadata
            provider_started = time.perf_counter()
            try:
                if self.model.startswith("ollama/"):
                    client = ollama.AsyncClient(
                        host=os.getenv("OLLAMA_HOST"), timeout=get_browser_llm_timeout(self.model)
                    )
                    try:
                        response = await client.chat(
                            model=self.model.removeprefix("ollama/"),
                            messages=messages,
                            format=schema if structured else None,
                            stream=False,
                            options={
                                "temperature": temperature,
                                **({"stop": request.stop_sequences} if request.stop_sequences else {}),
                            },
                        )
                    finally:
                        await client.close()
                    text = response.message.content
                    response_metadata = {
                        "stop_reason": response.done_reason,
                        **({"usage": {"input_tokens": response.prompt_eval_count or 0,
                                     "output_tokens": response.eval_count or 0,
                                     "total_tokens": (response.prompt_eval_count or 0) + (response.eval_count or 0)}}
                           if response.prompt_eval_count is not None or response.eval_count is not None else {}),
                    } if isinstance(response, ollama.ChatResponse) else {}
                else:
                    connection = connection_args(EnvironmentReader(), "LLM")
                    if self.model.startswith("google/") and os.getenv("GOOGLE_API_KEY"):
                        connection.setdefault("api_key", os.environ["GOOGLE_API_KEY"])
                    kwargs = (
                        {
                            "response_format": {
                                "type": "json_schema",
                                "json_schema": {
                                    "name": request.response_format.name,
                                    "schema": schema,
                                    "strict": True,
                                },
                            }
                        }
                        if structured
                        else {}
                    )
                    response = await litellm.acompletion(
                        model=self.model.replace("google/", "gemini/", 1)
                        if self.model.startswith("google/")
                        else self.model,
                        **connection,
                        timeout=get_browser_llm_timeout(self.model),
                        messages=messages,
                        temperature=temperature,
                        **({"stop": request.stop_sequences} if request.stop_sequences else {}),
                        **kwargs,
                    )
                    text = response.choices[0].message.content
                    response_metadata = {
                        "stop_reason": response.choices[0].finish_reason,
                        **({"usage": {"input_tokens": response.usage.prompt_tokens or 0,
                                     "output_tokens": response.usage.completion_tokens or 0,
                                     "total_tokens": response.usage.total_tokens}}
                           if response.usage else {}),
                    } if isinstance(response, litellm.ModelResponse) else {}
            except Exception as error:
                logger.warning(
                    "Stagehand LLM provider request failed request_id=%s operation=%s provider=%s model=%s "
                    "attempt=%s structured_output=%s duration_ms=%.1f exception_type=%s error=%s",
                    request_id,
                    self.operation,
                    provider,
                    self.model.removeprefix("ollama/"),
                    attempt,
                    structured,
                    (time.perf_counter() - provider_started) * 1000,
                    type(error).__name__,
                    json.dumps(redact_text(str(error)), ensure_ascii=False),
                )
                raise
            logger.info(
                "Stagehand LLM provider response received request_id=%s operation=%s provider=%s model=%s "
                "attempt=%s structured_output=%s duration_ms=%.1f response_chars=%s response=%s",
                request_id,
                self.operation,
                provider,
                self.model.removeprefix("ollama/"),
                attempt,
                structured,
                (time.perf_counter() - provider_started) * 1000,
                len(text) if isinstance(text, str) else -1,
                json.dumps(_redacted_diagnostic(text), ensure_ascii=False, default=str),
            )
            if self.usage_callback is not None:
                usage = response_metadata.get("usage", {})
                try:
                    cache_read = cache_write = 0
                    if isinstance(response, litellm.ModelResponse) and response.usage:
                        raw_usage = response.usage.model_dump()
                        details = raw_usage.get("prompt_tokens_details") or {}
                        cache_read = raw_usage.get("cache_read_input_tokens") or details.get("cached_tokens") or 0
                        cache_write = (raw_usage.get("cache_creation_input_tokens")
                                       or details.get("cache_creation_tokens") or 0)
                    self.usage_callback({
                        "inference_id": str(uuid.uuid4()),
                        "provider": provider,
                        "model": self.model.removeprefix("ollama/"),
                        "input_tokens": usage.get("input_tokens") or 0,
                        "output_tokens": usage.get("output_tokens") or 0,
                        "cache_read_tokens": cache_read,
                        "cache_write_tokens": cache_write,
                        "inference_time_ms": (time.perf_counter() - provider_started) * 1000,
                    })
                except Exception:
                    logger.warning("Stagehand usage accounting failed", exc_info=False)
            return text

        async def generate(structured, attempt):
            async with self.inference_deadline():
                return await provider_generate(structured, attempt)

        try:
            text = await generate(not self.unsupported, 1)
        except Exception as error:
            message = str(error).lower()
            if (
                self.unsupported
                or not any(
                    term in message for term in ("not supported", "unsupported", "unavailable", "does not support")
                )
                or not any(term in message for term in ("structured output", "format", "json_schema"))
            ):
                logger.warning(
                    "Stagehand LLM request failed request_id=%s operation=%s duration_ms=%.1f "
                    "exception_type=%s error=%s",
                    request_id,
                    self.operation,
                    (time.perf_counter() - started) * 1000,
                    type(error).__name__,
                    json.dumps(redact_text(str(error)), ensure_ascii=False),
                )
                raise
            self.unsupported = True
            logger.warning(
                "Stagehand LLM structured output unsupported; retrying request_id=%s operation=%s "
                "provider=%s model=%s reason=%s",
                request_id,
                self.operation,
                provider,
                self.model.removeprefix("ollama/"),
                json.dumps(redact_text(str(error)), ensure_ascii=False),
            )
            text = await generate(False, 2)
        try:
            value = json.loads(text)
            repaired = False
        except json.JSONDecodeError:
            logger.warning(
                "Stagehand LLM response requires JSON repair request_id=%s operation=%s response_chars=%s",
                request_id,
                self.operation,
                len(text) if isinstance(text, str) else -1,
            )
            value = json.loads(repair_json_text(text))
            repaired = True
        try:
            jsonschema.validate(value, schema)
        except jsonschema.ValidationError as error:
            logger.warning(
                "Stagehand LLM response failed schema validation request_id=%s operation=%s "
                "exception_type=%s error=%s response=%s",
                request_id,
                self.operation,
                type(error).__name__,
                json.dumps(redact_text(str(error)), ensure_ascii=False),
                json.dumps(_redacted_diagnostic(value), ensure_ascii=False, default=str),
            )
            raise
        if self.operation == "act":
            selected = value.get("action")
            self.action_selections.append(_redacted_diagnostic({
                "request_id": request_id,
                "selection_null": selected is None,
                **({key: selected.get(key) for key in ("elementId", "description", "method")}
                   if isinstance(selected, dict) else {}),
            }))
        result = LLMStructuredGenerateResult.model_validate(
            {
                "role": "assistant",
                "content": {"type": "text", "text": json.dumps(value)},
                "output_format": "json_schema",
                "structured_content": value,
                **response_metadata,
            }
        )
        logger.info(
            "Stagehand LLM request completed request_id=%s operation=%s provider=%s model=%s "
            "duration_ms=%.1f structured_output=%s json_repaired=%s schema_validated=true response=%s",
            request_id,
            self.operation,
            provider,
            self.model.removeprefix("ollama/"),
            (time.perf_counter() - started) * 1000,
            not self.unsupported,
            repaired,
            json.dumps(_redacted_diagnostic(value), ensure_ascii=False, default=str),
        )
        return result

    @asynccontextmanager
    async def inference_deadline(self):
        timer = asyncio.timeout(get_browser_llm_timeout(self.model))
        try:
            async with timer:
                if self.deadline is None:
                    yield
                else:
                    async with self.deadline.inference():
                        yield
        except TimeoutError:
            if timer.expired():
                self.inference_timed_out = True
            raise


class StagehandConfig(SimpleNamespace):
    """Internal browser configuration retained at the service boundary."""

    def __init__(self, *, selfHeal=True, usage_callback=None, **kwargs):
        super().__init__(selfHeal=selfHeal, usage_callback=usage_callback, **kwargs)

    @property
    def local_browser_launch_options(self):
        return self.localBrowserLaunchOptions


class BrowserSession:
    """Own a v4 browser and attach Playwright to its working page."""

    def __init__(self, config):
        self.config = config
        self.browser = None
        self.playwright = None
        self.context = None
        self.stagehand = None
        self.state_path = None
        self.temporary_profile = None
        self.callback = GenerateCallback(config.modelName, lambda usage: config.usage_callback(usage)
                                         if config.usage_callback is not None else None)
        self.har_tasks = set()
        self.har_entries = None
        self.har_queue = asyncio.Queue(maxsize=128)
        self.har_dropped = 0
        self.har_sequence = 0
        self.har_closing = False
        self.har_path = None

    async def init(self):
        options = self.config.localBrowserLaunchOptions
        self.playwright = await async_playwright().start()
        try:
            launch_options = {
                "headless": True,
                "executable_path": self.playwright.chromium.executable_path,
                "args": options["args"],
                "user_data_dir": options.get("user_data_dir"),
                "downloads_path": options.get("downloads_path"),
                "ignore_https_errors": True,
                **{f"proxy_{key}": value for key, value in options.get("proxy", {}).items()},
            }
            try:
                self.browser = await local_browser.launch(**launch_options)
            except RuntimeError as error:
                if not options.get("user_data_dir") or str(error) != (
                    "Chrome exited before its debugging port was ready with code 21"
                ):
                    raise
                # A foreign-host lock cannot safely be classified as stale. Leave it intact.
                self.temporary_profile = tempfile.TemporaryDirectory(prefix="caa-browser-")
                logging.getLogger(__name__).warning(
                    "Chrome profile is locked; retrying with a temporary profile and saved session state"
                )
                launch_options["user_data_dir"] = self.temporary_profile.name
                self.browser = await local_browser.launch(**launch_options)
            level = os.getenv("BROWSER_STAGEHAND_LOG_LEVEL", "") or "warn"
            if level not in {"off", "error", "warn", "info", "debug"}:
                raise ValueError("Invalid BROWSER_STAGEHAND_LOG_LEVEL")
            self.stagehand = await RedactedStagehand.create(
                browser=self.browser, model=self.callback,
                self_heal=self.config.selfHeal, logging={"level": level},
            )
            self.sdk_page = await self.browser.context.new_page()
            self.connection = await self.playwright.chromium.connect_over_cdp(self.browser.cdp_url)
            matches = []
            for context in self.connection.contexts:
                for page in context.pages:
                    cdp = await context.new_cdp_session(page)
                    try:
                        target = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
                        if target == self.sdk_page.page_id:
                            matches.append((context, page))
                    finally:
                        await cdp.detach()
            if len(matches) != 1:
                raise RuntimeError(f"Expected one Playwright page for Stagehand target; found {len(matches)}")
            self.context, self.page = matches[0]
            profile = options.get("user_data_dir")
            self.state_path = os.path.join(profile, "session-state.json") if profile else None
            if self.state_path and os.path.isfile(self.state_path):
                await self.context.set_storage_state(self.state_path)
            await self.context.set_extra_http_headers(options.get("extra_http_headers") or {})
            await self.page.set_viewport_size({"width": 1280, "height": 720})
            self.har_path = options.get("record_har_path")
            if self.har_path:
                self.context.on("requestfinished", self._record_request)
                self.context.on("requestfailed", self._record_request)
            self.page.act = self.act
            self.page.observe = self.observe
        except BaseException:
            await self.close()
            raise

    async def select_page(self, page):
        """Select the same Chromium target in Stagehand and Playwright."""
        cdp = await self.context.new_cdp_session(page)
        try:
            target = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
        finally:
            await cdp.detach()
        matches = [item for item in await self.browser.context.pages() if item.page_id == target]
        if len(matches) != 1:
            raise RuntimeError("Cannot match new tab to a unique Stagehand target")
        await self.browser.context.set_active_page(matches[0])
        self.sdk_page = matches[0]
        self.page = page
        self.page.act = self.act
        self.page.observe = self.observe

    def _record_request(self, request):
        if self.har_closing or hasattr(request, "_caa_capture_sequence"):
            return
        self.har_sequence += 1
        request._caa_capture_sequence = self.har_sequence
        try:
            self.har_queue.put_nowait(request)
        except asyncio.QueueFull:
            self.har_dropped += 1
            if self.har_dropped == 1:
                logging.getLogger(__name__).warning("HAR capture queue full; captures are being dropped")
            return
        if not self.har_tasks:
            task = asyncio.create_task(self._capture_worker())
            self.har_tasks.add(task)
            task.add_done_callback(self.har_tasks.discard)

    async def _capture_worker(self):
        while not self.har_queue.empty():
            request = self.har_queue.get_nowait()
            try:
                await self._capture_request(request)
            except Exception:
                self.har_dropped += 1
                logging.getLogger(__name__).exception("HAR capture failed")
            finally:
                self.har_queue.task_done()

    async def _capture_request(self, request):
        from modules.tools.browser import form_har_body

        if self.har_entries is None:
            self.har_entries = HarEntries(os.path.dirname(self.har_path) if self.har_path else None)
        entry = {
            "_capture_sequence": getattr(request, "_caa_capture_sequence", 0),
            "startedDateTime": datetime.now(UTC).isoformat(), "time": 0,
            "request": {"method": request.method, "url": request.url, "httpVersion": "HTTP/1.1",
                        "headers": [], "queryString": [], "cookies": [], "headersSize": -1, "bodySize": -1},
            "response": {"status": 0, "statusText": "", "httpVersion": "HTTP/1.1", "headers": [],
                         "cookies": [], "content": {"size": 0, "mimeType": ""}, "redirectURL": "",
                         "headersSize": -1, "bodySize": -1},
            "cache": {}, "timings": {"send": 0, "wait": 0, "receive": 0},
        }
        try:
            async with asyncio.timeout(10):
                headers = await request.all_headers()
                entry["request"]["headers"] = [{"name": key, "value": value} for key, value in headers.items()]
                if request.post_data_buffer is not None and len(request.post_data_buffer) <= BODY_LIMIT:
                    entry["request"]["postData"] = form_har_body(
                        headers.get("content-type", ""), request.post_data_buffer
                    )
                elif request.post_data_buffer is not None:
                    entry["request"]["bodySize"] = len(request.post_data_buffer)
                    entry["request"]["_body_capture_status"] = "size_limit"
                response = await request.response()
                if response:
                    headers = await response.all_headers()
                    entry["response"].update(status=response.status, statusText=response.status_text)
                    entry["response"]["headers"] = [{"name": key, "value": value} for key, value in headers.items()]
                    entry["response"]["redirectURL"] = headers.get("location", "")
                    cookies = SimpleCookie()
                    cookies.load(headers.get("set-cookie", ""))
                    entry["response"]["cookies"] = [
                        {"name": name, "value": cookie.value} for name, cookie in cookies.items()
                    ]
                    if response.status in REDIRECT_STATUSES:
                        entry["response"].pop("content", None)
                        entry["response"]["_body_capture_status"] = "redirect"
                        self.har_entries.append(entry)
                        self._flush_har()
                        return
                    body = await response.body()
                    if len(body) > BODY_LIMIT:
                        entry["response"].pop("content", None)
                        entry["response"]["bodySize"] = len(body)
                        entry["response"]["_body_capture_status"] = "size_limit"
                        self.har_entries.append(entry)
                        self._flush_har()
                        return
                    entry["response"]["content"] = {
                        **form_har_body(headers.get("content-type", ""), body), "size": len(body)
                    }
                else:
                    entry["response"]["_failure"] = request.failure
        except Exception as error:
            entry["response"]["_body_capture_status"] = type(error).__name__
        self.har_entries.append(entry)
        self._flush_har()

    def _flush_har(self):
        if self.har_path:
            if self.har_entries is None:
                self.har_entries = HarEntries(os.path.dirname(self.har_path))
            self.har_entries.publish(self.har_path, self.har_dropped)

    async def act(self, instruction):
        return await self._operation(self.stagehand.act, instruction)

    async def observe(self, instruction=None):
        return await self._operation(self.stagehand.observe, instruction)

    async def _operation(self, operation, instruction):
        timeout = float(os.getenv("BROWSER_DEFAULT_TIMEOUT", "") or "240000") / 1000
        deadline = BrowserDeadline(timeout)
        self.callback.action_selections = []
        self.callback.inference_timed_out = False
        self.callback.deadline = deadline
        self.callback.operation = getattr(operation, "__name__", "stagehand")
        try:
            # Omit the SDK's wall-clock timeout: Python owns the pausable deadline.
            async with deadline.timer:
                result = await operation(instruction, page=self.sdk_page)
                if self.callback.inference_timed_out:
                    raise StagehandOperationTimeout("inference")
                if self.callback.action_selections and self.callback.action_selections[-1]["selection_null"]:
                    raise RuntimeError("No observe results: no matching action element")
                return result.data
        except Exception as error:
            if self.callback.action_selections and self.callback.action_selections[-1]["selection_null"]:
                raise RuntimeError("No observe results: no matching action element") from error
            if self.callback.inference_timed_out or isinstance(error, TimeoutError):
                source = "inference" if self.callback.inference_timed_out else "browser"
                raise StagehandOperationTimeout(source) from error
            raise
        finally:
            self.callback.deadline = None
            self.callback.operation = "unknown"
            deadline.closed = True
            tasks = list(deadline.inferences)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self):
        try:
            if self.context and self.har_path:
                self.context.remove_listener("requestfinished", self._record_request)
                self.context.remove_listener("requestfailed", self._record_request)
            self.har_closing = True
            if self.har_tasks:
                try:
                    async with asyncio.timeout(10):
                        await asyncio.gather(*self.har_tasks, return_exceptions=True)
                except TimeoutError:
                    self.har_dropped += self.har_queue.qsize() + 1
                    while not self.har_queue.empty():
                        self.har_queue.get_nowait()
                        self.har_queue.task_done()
            self._flush_har()
            if self.context:
                if self.state_path:
                    await self.context.storage_state(path=self.state_path)
        finally:
            try:
                try:
                    if self.stagehand:
                        async with asyncio.timeout(5):
                            await self.stagehand.close()
                finally:
                    if self.browser:
                        await self.browser.close()
            finally:
                try:
                    if self.playwright:
                        await self.playwright.stop()
                finally:
                    if self.temporary_profile:
                        self.temporary_profile.cleanup()

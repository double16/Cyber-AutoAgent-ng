"""Stagehand v4 integration with Playwright evidence collection."""

import asyncio
import json
import logging
import os
import tempfile
from contextlib import asynccontextmanager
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

from modules.config.providers.ollama_config import get_ollama_timeout
from modules.config.system.env_reader import EnvironmentReader
from modules.utils.json_repair import repair_json_text


def get_browser_llm_timeout(model: str) -> float | None:
    """Use the same timeout settings as the configured model providers, in seconds."""
    reader = EnvironmentReader()
    if model.startswith("ollama/"):
        return get_ollama_timeout(reader)
    if model.startswith("bedrock/"):
        return 1200
    timeout = reader.get_int("LITELLM_TIMEOUT", 600)
    return timeout if timeout > 0 else None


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


class GenerateCallback:
    """Adapt existing provider configuration to Stagehand's structured protocol."""

    def __init__(self, model: str):
        self.model = model
        self.unsupported = False
        self.deadline = None

    async def __call__(self, params: LLMGenerateInput) -> LLMStructuredGenerateResult:
        request = params.root if hasattr(params, "root") else params
        if not isinstance(request, LLMStructuredGenerateParams):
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
        temperature = request.temperature if request.temperature is not None else 0

        async def provider_generate(structured):
            if self.model.startswith("ollama/"):
                client = ollama.AsyncClient(host=os.getenv("OLLAMA_HOST"), timeout=get_browser_llm_timeout(self.model))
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
                    return response.message.content
                finally:
                    await client.close()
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
                model=self.model.replace("google/", "gemini/", 1) if self.model.startswith("google/") else self.model,
                **(
                    {"api_key": os.environ["GOOGLE_API_KEY"]}
                    if self.model.startswith("google/") and os.getenv("GOOGLE_API_KEY")
                    else {}
                ),
                timeout=get_browser_llm_timeout(self.model),
                messages=messages,
                temperature=temperature,
                **({"stop": request.stop_sequences} if request.stop_sequences else {}),
                **kwargs,
            )
            return response.choices[0].message.content

        async def generate(structured):
            async with self.inference_deadline():
                return await provider_generate(structured)

        try:
            text = await generate(not self.unsupported)
        except Exception as error:
            message = str(error).lower()
            if (
                self.unsupported
                or not any(
                    term in message for term in ("not supported", "unsupported", "unavailable", "does not support")
                )
                or not any(term in message for term in ("structured output", "format", "json_schema"))
            ):
                raise
            self.unsupported = True
            text = await generate(False)
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            value = json.loads(repair_json_text(text))
        jsonschema.validate(value, schema)
        return LLMStructuredGenerateResult.model_validate(
            {
                "role": "assistant",
                "content": {"type": "text", "text": json.dumps(value)},
                "output_format": "json_schema",
                "structured_content": value,
            }
        )

    @asynccontextmanager
    async def inference_deadline(self):
        async with asyncio.timeout(get_browser_llm_timeout(self.model)):
            if self.deadline is None:
                yield
            else:
                async with self.deadline.inference():
                    yield


class StagehandConfig(SimpleNamespace):
    """Internal browser configuration retained at the service boundary."""

    @property
    def local_browser_launch_options(self):
        return self.localBrowserLaunchOptions


class BrowserSession:
    """Own a v4 browser and a Playwright context sharing its CDP connection."""

    def __init__(self, config):
        self.config = config
        self.browser = None
        self.playwright = None
        self.context = None
        self.stagehand = None
        self.state_path = None
        self.temporary_profile = None
        self.callback = GenerateCallback(config.modelName)

    async def init(self):
        options = self.config.localBrowserLaunchOptions
        self.playwright = await async_playwright().start()
        try:
            launch_options = {
                "headless": True,
                "executable_path": self.playwright.chromium.executable_path,
                "args": options["args"],
                "user_data_dir": options.get("user_data_dir"),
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
            self.connection = await self.playwright.chromium.connect_over_cdp(self.browser.cdp_url)
            profile = options.get("user_data_dir")
            self.state_path = os.path.join(profile, "session-state.json") if profile else None
            self.context = await self.connection.new_context(
                storage_state=self.state_path if self.state_path and os.path.isfile(self.state_path) else None,
                ignore_https_errors=True,
                viewport={"width": 1280, "height": 720},
                extra_http_headers=options.get("extra_http_headers"),
                **{key: value for key, value in options.items() if key.startswith("record_har_")},
            )
            self.page = await self.context.new_page()
            self.stagehand = await Stagehand.create(browser=self.browser, model=self.callback, logging={"level": "off"})
            cdp = await self.context.new_cdp_session(self.page)
            target = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
            await cdp.detach()
            pages = await self.browser.context.pages()
            self.sdk_page = next(page for page in pages if page.page_id == target)
            self.page.act = self.act
            self.page.observe = self.observe
        except BaseException:
            await self.close()
            raise

    async def act(self, instruction):
        return await self._operation(self.stagehand.act, instruction)

    async def observe(self, instruction=None):
        return await self._operation(self.stagehand.observe, instruction)

    async def _operation(self, operation, instruction):
        timeout = float(os.getenv("BROWSER_DEFAULT_TIMEOUT", "") or "240000") / 1000
        deadline = BrowserDeadline(timeout)
        self.callback.deadline = deadline
        try:
            # Omit the SDK's wall-clock timeout: Python owns the pausable deadline.
            async with deadline.timer:
                return (await operation(instruction, page=self.sdk_page)).data
        finally:
            self.callback.deadline = None
            deadline.closed = True
            for task in deadline.inferences:
                task.cancel()

    async def close(self):
        try:
            if self.context:
                try:
                    if self.state_path:
                        await self.context.storage_state(path=self.state_path)
                finally:
                    await self.context.close()
        finally:
            try:
                try:
                    if self.stagehand:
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

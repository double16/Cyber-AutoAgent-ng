import asyncio
import base64
import builtins
import contextlib
import contextvars
import csv
import datetime
import functools
import inspect
import json
import logging
import os
import re
import threading
import time
from collections import deque
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse, urlsplit, urlunsplit

from playwright.async_api import (
    BrowserContext,
    ConsoleMessage,
    Dialog,
    Download,
    Page,
    Request,
    Response,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import (
    TimeoutError as PlaywrightTimeoutError,
)
from pymitter import EventEmitter
from six import StringIO
from strands import tool
from tldextract import tldextract

from modules import __version__
from modules.tools.artifact_lineage import (
    BROWSER_CAPTURE,
    artifact_lineage_marker,
    file_digest,
    make_lineage_link,
)
from modules.tools.browser_stagehand import REDIRECT_STATUSES, StagehandConfig
from modules.tools.browser_stagehand import BrowserSession as Stagehand

StagehandPage = Page
StagehandContext = BrowserContext

logger = logging.getLogger(__name__)
_BROWSER_OP_DEPTH = contextvars.ContextVar("browser_op_depth", default=0)
_TOON_PREVIEW_LIMIT = 10
_BROWSER_RETRIABLE_ERRORS = (
    "Execution context was destroyed",
    "Most likely because of a navigation",
    "browser has been closed",
    "Target closed",
    "Page crashed",
    "Target crashed",
)
_PAGE_CHANGE_POLL_INTERVAL_SECONDS = 0.25
_NEW_ACTION_PAGES_SETTLE_SECONDS = 1.0
_MAX_PAGE_CHANGE_TIMEOUT_SECONDS = 60
_FORM_CONTROL_DIAGNOSTIC_LIMIT = 100
_FORM_ACTION_EVENT_CAPTURE_KEY = "__cyber_autoagent_form_action_events__"
_ACTION_RESULT_FIELD_MISSING = object()
_LAST_INTERACTION_RECEIPTS: list[dict[str, Any]] = []
_HAR_SAVED_PATTERN = re.compile(r"\[Full HAR saved to ([^\]]+)\]")


def _browser_capture_marker(path: str, subject: str = "") -> str:
    """Return a controller-only lineage marker for one browser-captured file."""

    if not path or not os.path.isfile(path):
        return ""
    link = make_lineage_link(
        output_ref=f"artifact:{path}",
        producer_role=BROWSER_CAPTURE,
        output_digest=file_digest(path),
        subject=subject,
    )
    return artifact_lineage_marker([link]) if link is not None else ""


def _har_lineage_marker(summary: str) -> str:
    """Return lineage for a HAR file named in a capture summary, if present."""

    match = _HAR_SAVED_PATTERN.search(summary or "")
    return _browser_capture_marker(match.group(1)) if match else ""


class BrowserTabAmbiguity(RuntimeError):
    """An action opened several tabs without a unique next working page."""


_BROWSER_IDENTITY_GENERATION = 0


def browser_identity_generation() -> int:
    """Return an opaque generation invalidated when browser authentication can be lost."""
    return _BROWSER_IDENTITY_GENERATION


def _invalidate_browser_identity() -> None:
    global _BROWSER_IDENTITY_GENERATION
    _BROWSER_IDENTITY_GENERATION += 1


def latest_browser_interaction_receipts() -> list[dict[str, Any]]:
    """Return secret-free response receipts from the most recent browser action."""

    return [dict(receipt) for receipt in _LAST_INTERACTION_RECEIPTS]


def set_browser_interaction_receipts(receipts: list[dict[str, Any]]) -> None:
    """Share secret-free current-action response metadata across browser action implementations."""

    global _LAST_INTERACTION_RECEIPTS
    _LAST_INTERACTION_RECEIPTS = [dict(receipt) for receipt in receipts]


# Narrow, case-insensitive phrases that unambiguously indicate a rejected
# credential. Only the canonical phrase is ever retained; response bodies,
# headers, and secret values are never stored in receipts.
_LOGIN_ERROR_MARKERS = (
    "user not found",
    "no such user",
    "account not found",
    "invalid credentials",
    "invalid password",
)
_LOGIN_ERROR_MARKER_SCAN_LIMIT = 8192


def _login_error_marker_from_text(text: Any) -> str:
    """Return the canonical allowlisted error marker in bounded text, or empty."""

    if not isinstance(text, str):
        return ""
    lowered = text[:_LOGIN_ERROR_MARKER_SCAN_LIMIT].lower()
    for marker in _LOGIN_ERROR_MARKERS:
        if marker in lowered:
            return marker
    return ""


async def _response_error_marker(response: Any) -> str:
    """Extract a secret-free login error marker from a 4xx/5xx response body.

    Playwright response bodies are fetched whole, so scanning is bounded by
    truncating before matching, and only an allowlisted phrase is returned.
    Text/JSON content types are scanned; other declared types and unreadable
    bodies degrade to no marker, preserving status-only receipt behaviour.
    """

    try:
        status = getattr(response, "status", None)
    except Exception:
        return ""
    if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status <= 599:
        return ""
    try:
        headers = getattr(response, "headers", None)
        if inspect.isawaitable(headers):
            headers = await headers
    except Exception:
        headers = None
    if isinstance(headers, Mapping):
        for name, value in headers.items():
            if str(name).lower() != "content-type" or not isinstance(value, str) or not value.strip():
                continue
            content_type = value.split(";", 1)[0].strip().lower()
            if not (
                content_type.startswith("text/")
                or content_type == "application/json"
                or content_type.endswith("+json")
            ):
                return ""
            break
    try:
        body = getattr(response, "text", None)
    except Exception:
        return ""
    if isinstance(body, str):
        return _login_error_marker_from_text(body)
    if not callable(body):
        return ""
    try:
        text = body()
        if inspect.isawaitable(text):
            text = await text
    except Exception:
        return ""
    return _login_error_marker_from_text(text)


async def _interaction_response_receipts(requests: Sequence[Request]) -> list[dict[str, Any]]:
    """Collect same-action response metadata without retaining headers or bodies.

    Error responses may contribute only a bounded, allowlisted ``error_marker``
    derived from the body; callers that know a login URL gate on it there.
    """

    requests = tuple(requests)
    receipts: list[dict[str, Any]] = []
    for request in requests:
        with suppress(asyncio.TimeoutError):
            async with asyncio.timeout(5):
                response = await request.response()
                if response is None:
                    continue
                parsed = urlsplit(request.url)
                receipt: dict[str, Any] = {
                    "method": request.method,
                    "url": urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "")),
                    "status": response.status,
                }
                marker = await _response_error_marker(response)
                if marker:
                    receipt["error_marker"] = marker
                receipts.append(receipt)
    return receipts


_RENDERED_LOGIN_PAGE_SCRIPT = """
limit => {
    const body = document.body;
    const text = body ? (body.innerText || "") : "";
    const loginFormPresent = Array.from(
        document.querySelectorAll('form input[type="password"]')
    ).some(element => {
        const rect = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        return rect.width > 0 && rect.height > 0
            && style.visibility !== "hidden" && style.display !== "none";
    });
    return { text: text.slice(0, limit), login_form_present: loginFormPresent };
}
"""


async def _rendered_login_page_state(page: Any) -> dict[str, Any]:
    """Return secret-free post-action rendered-page state for a possible 200 rejection.

    Only the normalized final URL, whether a visible login form (a form with a
    password input) is present, and an allowlisted canonical marker derived
    from visible page text are retained. Page HTML, field values, and secrets
    are never returned; any probe failure degrades to no annotation.
    """

    try:
        raw_url = getattr(page, "url", "")
        parsed = urlsplit(str(raw_url)) if isinstance(raw_url, str) and raw_url else None
        final_url = (
            urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            if parsed is not None else ""
        )
        result = await page.evaluate(_RENDERED_LOGIN_PAGE_SCRIPT, _LOGIN_ERROR_MARKER_SCAN_LIMIT)
    except Exception:
        return {}
    if not isinstance(result, dict):
        return {}
    state: dict[str, Any] = {
        "final_url": final_url,
        "login_form_present": result.get("login_form_present") is True,
    }
    marker = _login_error_marker_from_text(result.get("text"))
    if marker:
        state["rendered_error_marker"] = marker
    return state


async def _annotate_receipts_with_rendered_page(
    receipts: list[dict[str, Any]], page: Any,
) -> list[dict[str, Any]]:
    """Attach rendered-page state to receipts only when a 200 response occurred.

    Scanning 200 bodies indiscriminately would load whole response bodies;
    the rendered DOM (visible text only) is the cleaner source for the
    re-rendered-login-form case. Non-200 receipt batches keep status/marker
    behaviour unchanged, and probe failures leave receipts untouched.
    """

    if not any(isinstance(receipt.get("status"), int) and not isinstance(receipt.get("status"), bool)
               and receipt["status"] == 200 for receipt in receipts):
        return receipts
    state = await _rendered_login_page_state(page)
    if state:
        for receipt in receipts:
            receipt.update(state)
    return receipts


def _normalized_page_content(content: str) -> str:
    """Return a stable, compact representation for rendered-page comparisons."""

    without_noncontent = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", content)
    without_tags = re.sub(r"(?s)<[^>]+>", " ", without_noncontent)
    return re.sub(r"\s+", " ", without_tags).strip()


def _page_change_summary(before: str, after: str) -> dict[str, Any]:
    """Describe whether a rendered page changed without returning its full contents."""

    normalized_before = _normalized_page_content(before)
    normalized_after = _normalized_page_content(after)
    changed = normalized_before != normalized_after
    return {
        "changed": changed,
        "before_chars": len(normalized_before),
        "after_chars": len(normalized_after),
        "before_preview": normalized_before[:240],
        "after_preview": normalized_after[:240],
    }


def _browser_action_category(action: str) -> str:
    """Classify an action without retaining potentially sensitive action values."""

    normalized_action = action.strip().lower()
    if re.match(r"^(enter|type|fill)\b", normalized_action):
        return "input"
    if re.match(r"^select\b", normalized_action):
        return "selection"
    if re.match(r"^(click|press|submit)\b", normalized_action):
        return "activation"
    return "other"


async def _new_action_pages(
    context, previous_pages, *, settle_delay_seconds: float = _NEW_ACTION_PAGES_SETTLE_SECONDS
):
    """Allow cross-client target notifications to settle before selecting a tab."""
    if settle_delay_seconds > 0:
        await asyncio.sleep(settle_delay_seconds)
    return [
        page for page in context.pages
        if page not in previous_pages and not page.is_closed()
    ]


async def _wait_for_page_change(
    page: Any,
    before_content: str,
    *,
    timeout_seconds: float = 10,
    poll_interval_seconds: float = _PAGE_CHANGE_POLL_INTERVAL_SECONDS,
) -> dict[str, Any]:
    """Poll ``page`` until its rendered content changes or the timeout elapses."""
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        latest_content = await page.content()
        summary = _page_change_summary(before_content, latest_content)
        if summary["changed"]:
            summary["timed_out"] = False
            return summary
        if asyncio.get_running_loop().time() >= deadline:
            summary["timed_out"] = True
            return summary
        if poll_interval_seconds > 0:
            await asyncio.sleep(poll_interval_seconds)


def _stagehand_action_failure_reason(message: str) -> str:
    """Convert a Stagehand failure into a secret-safe diagnostic category."""

    normalized_message = message.strip().lower()
    if "failed to parse json" in normalized_message or "json decode" in normalized_message:
        return "stagehand_response_parse_error"
    if "no observe results" in normalized_message:
        return "no_actionable_element"
    if "failed to perform act" in normalized_message:
        return "playwright_action_failed"
    return "stagehand_action_failed"


def _action_has_observable_side_effects(
    controls: dict[str, Any], events: list[dict[str, Any]], request_count_before: int, request_count_after: int
) -> bool:
    """Return whether retrying an action could duplicate a browser-side effect."""

    return bool(
        controls["value_changed_control_count"]
        or events
        or request_count_after > request_count_before
    )


def _stagehand_retry_instruction(action: str, controls: list[dict[str, Any]]) -> str:
    """Refresh Stagehand with safe current control identifiers without adding another action."""

    identifiers = []
    for control in controls:
        if not control.get("visible") or control.get("disabled") or control.get("read_only"):
            continue
        identifier = control.get("name") or control.get("id") or control.get("aria_label") or control.get("placeholder")
        if identifier:
            identifiers.append(str(identifier))
    control_hint = ", ".join(dict.fromkeys(identifiers[:12])) or "no named visible controls"
    return f"{action}\nUse the current page only. Visible control identifiers: {control_hint}."


@dataclass(frozen=True)
class _NormalizedActionResult:
    """Secret-safe normalized representation of a Stagehand-compatible action result."""

    recognized: bool
    success: bool | None
    failure_reason: str | None
    type_name: str
    module_name: str

    def diagnostic(self) -> dict[str, Any]:
        return {
            "stagehand_result": self.recognized,
            "stagehand_success": self.success,
            "stagehand_failure_reason": self.failure_reason,
            "act_result_type": self.type_name,
            "act_result_module": self.module_name,
        }


def _action_result_field(result: Any, field_name: str) -> Any:
    """Read a Stagehand-compatible result field without requiring class identity."""

    if isinstance(result, Mapping):
        return result.get(field_name, _ACTION_RESULT_FIELD_MISSING)
    try:
        return getattr(result, field_name)
    except (AttributeError, TypeError):
        return _ACTION_RESULT_FIELD_MISSING


def _normalize_action_result(result: Any) -> _NormalizedActionResult:
    """Normalize object or mapping action results while rejecting unknown contracts."""

    result_type = type(result)
    success = _action_result_field(result, "success")
    if type(success) is not bool:
        return _NormalizedActionResult(
            recognized=False,
            success=None,
            failure_reason="unexpected_action_result",
            type_name=result_type.__qualname__,
            module_name=result_type.__module__,
        )

    message = _action_result_field(result, "message")
    return _NormalizedActionResult(
        recognized=True,
        success=success,
        failure_reason=_stagehand_action_failure_reason(message if isinstance(message, str) else "") if not success else None,
        type_name=result_type.__qualname__,
        module_name=result_type.__module__,
    )


def _form_control_change_summary(
        before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> dict[str, Any]:
    """Summarize safe control-state changes without exposing field values."""

    before_by_index = {item["index"]: item for item in before}
    after_by_index = {item["index"]: item for item in after}
    changed_controls: list[dict[str, Any]] = []
    value_changed_controls: list[dict[str, Any]] = []
    for index in sorted(set(before_by_index) | set(after_by_index)):
        before_control = before_by_index.get(index)
        after_control = after_by_index.get(index)
        if before_control != after_control:
            changed_controls.append(
                {
                    "index": index,
                    "before": before_control,
                    "after": after_control,
                }
            )
        if (
                before_control is not None
                and after_control is not None
                and (
                    before_control.get("value_present") != after_control.get("value_present")
                    or before_control.get("value_length") != after_control.get("value_length")
                )
        ):
            value_changed_controls.append(
                {
                    "index": index,
                    "before": before_control,
                    "after": after_control,
                }
            )
    return {
        "before_control_count": len(before),
        "after_control_count": len(after),
        "changed_control_count": len(changed_controls),
        "changed_controls": changed_controls,
        "value_changed_control_count": len(value_changed_controls),
        "value_changed_controls": value_changed_controls,
    }


async def _safe_form_control_snapshot(page: StagehandPage) -> list[dict[str, Any]]:
    """Return a value-redacted snapshot of visible form-control state."""

    try:
        snapshot = await page.evaluate(
            """
            () => Array.from(document.querySelectorAll("input, textarea, select, button"))
                .slice(0, 100)
                .map((element, index) => {
                    const rect = element.getBoundingClientRect();
                    const style = window.getComputedStyle(element);
                    const rawValue = "value" in element ? String(element.value ?? "") : "";
                    return {
                        index,
                        tag: element.tagName.toLowerCase(),
                        type: element.getAttribute("type") || "",
                        name: element.getAttribute("name") || "",
                        id: element.id || "",
                        placeholder: element.getAttribute("placeholder") || "",
                        aria_label: element.getAttribute("aria-label") || "",
                        disabled: Boolean(element.disabled),
                        read_only: Boolean(element.readOnly),
                        required: Boolean(element.required),
                        visible: Boolean(
                            rect.width > 0
                            && rect.height > 0
                            && style.visibility !== "hidden"
                            && style.display !== "none"
                        ),
                        focused: document.activeElement === element,
                        value_present: rawValue.length > 0,
                        value_length: rawValue.length,
                    };
                })
            """
        )
    except Exception as exc:
        logger.warning("browser_perform_action diagnostics: form snapshot failed: %s", type(exc).__name__)
        return []
    if not isinstance(snapshot, list):
        logger.warning("browser_perform_action diagnostics: form snapshot returned an invalid result")
        return []
    return [item for item in snapshot if isinstance(item, dict)][: _FORM_CONTROL_DIAGNOSTIC_LIMIT]


async def _start_form_action_event_capture(page: StagehandPage) -> bool:
    """Capture form events for one action without retaining event values."""

    try:
        await page.evaluate(
            f"""
            () => {{
                const key = {_FORM_ACTION_EVENT_CAPTURE_KEY!r};
                const existing = window[key];
                if (existing) {{
                    for (const [eventType, listener] of existing.listeners) {{
                        document.removeEventListener(eventType, listener, true);
                    }}
                }}
                const events = [];
                const listeners = [];
                for (const eventType of ["input", "change", "focus", "blur", "submit"]) {{
                    const listener = (event) => {{
                        const target = event.target;
                        if (!(target instanceof Element)) return;
                        events.push({{
                            type: eventType,
                            tag: target.tagName.toLowerCase(),
                            name: target.getAttribute("name") || "",
                            id: target.id || "",
                            type_attribute: target.getAttribute("type") || "",
                        }});
                    }};
                    document.addEventListener(eventType, listener, true);
                    listeners.push([eventType, listener]);
                }}
                window[key] = {{events, listeners}};
            }}
            """
        )
        return True
    except Exception as exc:
        logger.warning("browser_perform_action diagnostics: event capture failed to start: %s", type(exc).__name__)
        return False


async def _stop_form_action_event_capture(page: StagehandPage) -> list[dict[str, Any]]:
    """Stop temporary form-event capture and return safe event metadata."""

    try:
        events = await page.evaluate(
            f"""
            () => {{
                const key = {_FORM_ACTION_EVENT_CAPTURE_KEY!r};
                const state = window[key];
                if (!state) return [];
                for (const [eventType, listener] of state.listeners) {{
                    document.removeEventListener(eventType, listener, true);
                }}
                delete window[key];
                return state.events;
            }}
            """
        )
    except Exception as exc:
        logger.warning("browser_perform_action diagnostics: event capture cleanup failed: %s", type(exc).__name__)
        return []
    return [item for item in events if isinstance(item, dict)] if isinstance(events, list) else []


def _sanitize_toon_value(value: Any) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\n", " ").replace("\r", " ").strip()
    return text.replace(",", ";")


def format_toon_table(name: str, columns: list[str], rows: list[dict[str, Any]]) -> str:
    """Render a compact TOON table for LLM-friendly structured summaries."""
    if not rows:
        return ""
    header = ",".join(columns)
    lines = [f"{name}[{len(rows)}]{{{header}}}:"]
    for row in rows:
        values = [_sanitize_toon_value(row.get(column, "")) for column in columns]
        lines.append(f"  {','.join(values)}")
    return "\n".join(lines)


@functools.cache
def extract_domain(url_or_fqdn: str) -> str:
    """
    Extracts the domain from a given URL or fully qualified domain name (FQDN).
    The function uses the `tldextract` library to parse the input and retrieve the primary
    domain and suffix. If no suffix is found, it is assumed to be a local domain,
    and only the domain is returned. Typical use cases include extracting useful
    domain information from URLs or processing local domains.

    Args:
        url_or_fqdn: A string representing a URL or fully qualified domain name from
        which the domain will be extracted.

    Returns:
        A string representing the extracted domain. For example, for input
        "www.example.com", "example.com" is returned. For local domains such as
        "server.local", "server" is returned.
    """
    domain_extract = tldextract.extract(url_or_fqdn)
    if not domain_extract.suffix:
        # Suffix can be empty for local domains such as `something.mine.local` or `server.orb.local`
        return domain_extract.domain

    return f"{domain_extract.domain}.{domain_extract.suffix}"


def resolve_browser_proxy(
    proxy: dict[str, Any] | str | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, str] | None:
    """
    Resolve proxy configuration for browser sessions.

    Accepts an explicit proxy URL string or dict, or detects proxy settings from
    environment variables (HTTP_PROXY, HTTPS_PROXY, http_proxy, https_proxy, ALL_PROXY, all_proxy).
    Also attaches bypass domains from NO_PROXY / no_proxy if set.

    Returns:
        A dict matching Playwright's ProxySettings schema (e.g. {'server': '...', 'bypass': '...'})
        or None if no proxy is configured.
    """
    env = os.environ if environ is None else environ
    if isinstance(proxy, dict):
        res = dict(proxy)
        if "bypass" not in res:
            bypass = env.get("NO_PROXY") or env.get("no_proxy")
            if bypass:
                res["bypass"] = bypass
        return res

    raw: str | None = None
    if isinstance(proxy, str) and proxy.strip():
        raw = proxy.strip()
    else:
        for var in (
            "http_proxy",
            "https_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "all_proxy",
            "ALL_PROXY",
        ):
            val = env.get(var, "").strip()
            if val:
                raw = val
                break

    if not raw:
        return None

    if "://" not in raw:
        raw = f"http://{raw}"

    parsed = urlparse(raw)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"

    scheme = parsed.scheme or "http"
    server = f"{scheme}://{host}"
    if parsed.port:
        server += f":{parsed.port}"

    result: dict[str, str] = {"server": server}
    if parsed.username:
        result["username"] = unquote(parsed.username)
    if parsed.password:
        result["password"] = unquote(parsed.password)

    bypass = env.get("NO_PROXY") or env.get("no_proxy")
    if bypass:
        result["bypass"] = bypass

    return result


class InteractionCollector:
    def __init__(self, browser: "BrowserService"):
        self.browser = browser
        self.requests: deque[Request] = deque(maxlen=128)
        self.downloads: list[str] = []
        self.logs: list[dict[str, Any]] = []
        self.dialogs: list[dict[str, Any]] = []

    def snapshot_requests(self) -> tuple[Request, ...]:
        """Freeze request membership without yielding to browser events."""
        return tuple(self.requests)

    async def summarize(self, requests: Sequence[Request] | None = None) -> str:
        return await self.browser.simplify_metadata_for_llm(
            requests=self.snapshot_requests() if requests is None else tuple(requests),
            downloads=self.downloads,
            dialogs=self.dialogs,
            logs=self.logs
        )


class BrowserService(EventEmitter):
    _initialized = False

    stagehand_config: StagehandConfig
    stagehand: Stagehand
    default_timeout: float
    artifacts_dir: str
    provider: str
    model: str
    proxy: dict[str, str] | None

    def __init__(
            self,
            provider: str,
            model: str,
            artifacts_dir: str | None = None,
            extra_http_headers: dict[str, str] | None = None,
            proxy: dict[str, Any] | str | None = None,
    ):
        super().__init__()
        api_key = None
        # Custom provider callbacks retain LiteLLM-compatible model identifiers.
        if provider == "bedrock":
            model = f"bedrock/{model}"
            if os.getenv("AWS_BEARER_TOKEN_BEDROCK"):
                api_key = os.getenv("AWS_BEARER_TOKEN_BEDROCK")
        elif provider == "ollama":
            model = f"ollama/{model}"

        self.provider = provider
        self.model = model
        self.artifacts_dir = artifacts_dir
        self.proxy = resolve_browser_proxy(proxy)
        launch_options: dict[str, Any] = {
            "headless": True,
            "viewPort": {"width": 1280, "height": 720},
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--disable-smooth-scrolling",
                "--disable-dev-shm-usage",
                "--ignore-certificate-errors",
            ],
            "ignoreHTTPSErrors": True,
        }

        if self.proxy:
            launch_options["proxy"] = self.proxy
            logger.info("Configured browser proxy: %s", self.proxy.get("server"))

        if extra_http_headers:
            launch_options["extra_http_headers"] = extra_http_headers

        if self.artifacts_dir:
            launch_options["args"].extend([
                "--enable-logging",
                f"--log-file={os.path.join(self.artifacts_dir, 'browser-chromium.log')}",
            ])
            launch_options["downloads_path"] = os.path.join(
                self.artifacts_dir, "browser_downloads"
            )
            launch_options["user_data_dir"] = os.path.join(
                self.artifacts_dir, "browser_profile"
            )
            launch_options["record_har_content"] = "embed"
            launch_options["record_har_mode"] = "full"
            launch_options["record_har_path"] = os.path.join(
                self.artifacts_dir, "browser_network.har"
            )
        else:
            logger.warning(
                "No artifacts_dir provided. Browser will not persist network traffic, profile, downloads to artifacts."
            )

        self.default_timeout = float(os.getenv("BROWSER_DEFAULT_TIMEOUT", "") or "240000")
        self.stagehand_config = StagehandConfig(
            env="LOCAL",
            modelName=model,
            modelApiKey=api_key,
            selfHeal=True,
            localBrowserLaunchOptions=launch_options,
            verbose=0,  # errors only. keep output minimal
            use_rich_logging=False,  # ensure ansi does not pollute outputs
        )

        # Dedicated event loop running in its own thread via ThreadPoolExecutor
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready = threading.Event()
        # Serialize Playwright/Stagehand operations; created/used only on the browser loop
        self._op_lock: asyncio.Lock | None = None
        # Debug counters for verifying single-flight execution on the browser loop
        self._active_ops: int = 0
        self._active_ops_peak: int = 0
        self._active_ops_violations: int = 0
        self.recent_requests: deque[Request] = deque(maxlen=128)
        self._bound_page = None
        self._page_listeners = []

        def _loop_runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._loop_ready.set()
            loop.run_forever()
            loop.close()

        self._loop_thread = threading.Thread(target=_loop_runner, name="BrowserService", daemon=True)
        self._loop_thread.start()
        self._loop_ready.wait()

        # Stagehand instance will be used exclusively from the dedicated event loop
        self.stagehand = Stagehand(self.stagehand_config)

    async def run_in_browser_loop(self, coro_factory):
        """Run a coroutine factory on the dedicated browser event loop.

        NOTE: Scheduling on a single event loop does *not* imply single-flight execution.
        Tools may call this concurrently; Playwright/Stagehand page/context operations
        are not safe to run concurrently. We therefore serialize all operations with an
        asyncio.Lock that is created and used only on the browser loop.
        """
        if self._loop is None:
            raise RuntimeError("BrowserService event loop not initialized")

        async def _run_with_depth():
            depth = _BROWSER_OP_DEPTH.get()
            token = _BROWSER_OP_DEPTH.set(depth + 1)
            try:
                if getattr(self, "_crashed", False) and coro_factory.__name__ not in ("_inner_close", "_inner"):
                    raise RuntimeError("Browser renderer crashed; navigate again before interacting. "
                                       "Any interrupted action has an uncertain outcome and was not replayed.")
                logger.debug("[BROWSER] begin coroutine %s", coro_factory.__qualname__)
                return await coro_factory()
            finally:
                logger.debug("[BROWSER] end coroutine %s", coro_factory.__qualname__)
                _BROWSER_OP_DEPTH.reset(token)

        async def _runner():
            # lazily create lock to ensure it's not used in another event loop
            if self._op_lock is None:
                self._op_lock = asyncio.Lock()
            # Log that we're about to wait for the single-flight lock.
            logger.debug(
                "[BROWSER] waiting for op_lock (depth=%d) %s",
                _BROWSER_OP_DEPTH.get(),
                coro_factory.__qualname__,
            )
            async with self._op_lock:
                logger.debug(
                    "[BROWSER] acquired op_lock (depth=%d) %s",
                    _BROWSER_OP_DEPTH.get(),
                    coro_factory.__qualname__,
                )
                # Count *executing* operations (not queued/waiting). Should never exceed 1.
                self._active_ops += 1
                self._active_ops_peak = max(self._active_ops_peak, self._active_ops)
                if self._active_ops > 1:
                    self._active_ops_violations += 1
                    logger.warning(
                        "[BROWSER] concurrent browser ops detected (active=%d, peak=%d, violations=%d)",
                        self._active_ops,
                        self._active_ops_peak,
                        self._active_ops_violations,
                    )
                try:
                    try:
                        return await _run_with_depth()
                    except Exception as error:
                        if any(marker in str(error) for marker in ("Page crashed", "Target crashed")):
                            self._mark_crashed()
                        raise
                finally:
                    logger.debug(
                        "[BROWSER] released op_lock (depth=%d) %s",
                        _BROWSER_OP_DEPTH.get(),
                        coro_factory.__qualname__,
                    )
                    self._active_ops -= 1

        # If we're already on the browser loop, run directly (prevents deadlock)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if running is self._loop:
            # If we're already inside a browser op on this loop, do NOT re-acquire the lock
            # (asyncio.Lock is not re-entrant). Nested calls should run directly.
            if _BROWSER_OP_DEPTH.get() > 0:
                return await _run_with_depth()
            return await _runner()

        cfut = asyncio.run_coroutine_threadsafe(_runner(), self._loop)
        return await asyncio.wrap_future(cfut)

    @asynccontextmanager
    async def timeout(self):
        async with asyncio.timeout((self.default_timeout / 1000) + 5):
            yield

    @property
    def page_domain(self):
        """
        Get the domain of the page from its URL.

        This property extracts the domain and suffix of the URL associated
        with the `page` attribute to construct a full domain in the format
        `domain.suffix`.

        Returns:
            str: The domain of the page extracted from its URL.
        """
        return extract_domain(self.page.url)

    @property
    def page(self) -> Page | StagehandPage:
        """
        A property that retrieves the current page instance.

        This property provides access to the `page` attribute, which represents the
        current page or stagehand page being managed.

        Returns:
            Union[Page, StagehandPage]: The current page or stagehand page instance.
        """
        return self.stagehand.page

    @property
    def context(self) -> BrowserContext | StagehandContext:
        """
        This property retrieves the context associated with the current stagehand instance.

        The context represents the environment or operational settings pertinent to the instance
        and ensures access to the appropriate functionalities or configurations.

        Returns
        -------
        Union[BrowserContext, StagehandContext]
            The context managed by stagehand.
        """
        return self.stagehand.context

    async def ensure_init(self):
        """Lazy init stagehand when needed"""

        async def _inner():
            if self._initialized:
                return

            logger.info("Initializing browser")
            await self.stagehand.init()
            self._initialized = True
            self._bind_page()

        await self.run_in_browser_loop(_inner)

    def _bind_page(self):
        """Attach service listeners to the selected working page."""
        if self._bound_page is not None and not self._bound_page.is_closed():
            for event, listener in self._page_listeners:
                self._bound_page.remove_listener(event, listener)
        self._bound_page = self.page
        self._page_listeners = []

        def bind(event, listener):
            self.page.on(event, listener)
            self._page_listeners.append((event, listener))

        bind("crash", self._mark_crashed)

        self.context.set_default_timeout(self.default_timeout)
        self.context.set_default_navigation_timeout(self.default_timeout)

        self.page.set_default_timeout(self.default_timeout)
        self.page.set_default_navigation_timeout(self.default_timeout)

        async def handle_dialog(dialog: Dialog):
            """Auto accept all dialogs"""

            async def _accept_and_emit():
                await dialog.accept()
                await self.emit_async("dialog", dialog)

            await self.run_in_browser_loop(_accept_and_emit)

        async def handle_download(download: Download):
            """Auto-save downloads to artifacts_dir"""
            download_path = os.path.join(
                self.artifacts_dir,
                f"download_{time.time_ns()}_{download.suggested_filename}",
            )

            async def _save_and_emit():
                await download.save_as(download_path)
                await self.emit_async("download", download_path)

            await self.run_in_browser_loop(_save_and_emit)

        bind("dialog", handle_dialog)
        bind("download", handle_download)

        def remember_request(request: Request) -> None:
            self.recent_requests.append(request)

        bind("request", remember_request)

        for event_name in (
                "request",
                "response",
                "requestfailed",
                "requestfinished",
                "console",
        ):  # type: Any
            bind(
                event_name,
                functools.partial(
                    lambda event, payload: self.emit_async(event, payload),
                    event_name,
                ),
            )

    def _mark_crashed(self, *_):
        """Invalidate the renderer without replaying an interrupted action."""
        _invalidate_browser_identity()
        self._crashed = True
        logger.error("Browser renderer crashed; explicit navigation is required for recovery")

    async def reset(self, *, strict: bool = False):
        """Reset the Stagehand session if the browser context becomes invalid."""

        _invalidate_browser_identity()

        async def _inner_close():
            if self._initialized:
                try:
                    async with asyncio.timeout(10):
                        await self.stagehand.close()
                except Exception as exc:
                    logger.warning("Browser reset encountered error while closing: %s", exc)
                    if strict:
                        raise
                self._initialized = False
                self._bound_page = None
                self._page_listeners = []
                self._crashed = False

        await self.run_in_browser_loop(_inner_close)

    async def simplify_metadata_for_llm(
            self,
            requests: Sequence[Request],
            downloads: list[str],
            logs: list[dict[str, Any]],
            dialogs: list[dict[str, Any]],
    ) -> str:
        """
        Processes logs, dialogs, downloads, and requests to generate summarized metadata formatted
        for use in an LLM. The metadata includes information about console logs, dialogs, downloaded
        files, and requests.

        Parameters:
            requests: A list of Request objects to be summarized.
            downloads: A list of file paths corresponding to downloaded files.
            logs: A list of dictionaries containing log entries, where each dictionary includes information
                  about log type and arguments.
            dialogs: A list of dictionaries representing dialog entries, each containing a type and message.

        Returns:
            str: A string containing summarized metadata formatted for LLM consumption.

        Raises:
            Any exceptions encountered during file writing, JSON serialization, or processing of logs,
            dialogs, downloads, or requests will be propagated.
        """
        metadata = []

        if len(logs) > 0:
            logs_summary = "\n".join(
                f"[{log['type']}] {' '.join(json.dumps(arg) for arg in log['args'])}".strip() for log in logs
            )
            log_file = os.path.join(self.artifacts_dir, f"logs_{time.time_ns()}.log")
            with open(log_file, "w", encoding="utf-8") as f:
                f.write(logs_summary)
            rows = []
            for idx, log in enumerate(logs[:_TOON_PREVIEW_LIMIT], start=1):
                args_preview = (
                        " ".join(json.dumps(arg, ensure_ascii=False) for arg in log["args"])
                        or "-"
                )
                if len(args_preview) > 160:
                    args_preview = args_preview[:157] + "..."
                rows.append(
                    {
                        "#": idx,
                        "type": log["type"],
                        "args": args_preview,
                        "artifact": os.path.basename(log_file),
                    }
                )
            toon_section = format_toon_table(
                "console_logs", ["#", "type", "args", "artifact"], rows
            )
            metadata.append(f"{toon_section}\n[Full console logs saved to {log_file}]")

        if len(dialogs) > 0:
            rows = []
            for idx, dialog in enumerate(dialogs[:_TOON_PREVIEW_LIMIT], start=1):
                message = dialog.get("message", "")
                if len(message) > 160:
                    message = message[:157] + "..."
                rows.append(
                    {"#": idx, "type": dialog.get("type", ""), "message": message}
                )
            toon_section = format_toon_table("dialogs", ["#", "type", "message"], rows)
            metadata.append(toon_section)

        if len(downloads) > 0:
            rows = [
                {"#": idx, "path": download_path}
                for idx, download_path in enumerate(
                    downloads[:_TOON_PREVIEW_LIMIT], start=1
                )
            ]
            toon_section = format_toon_table("downloaded_files", ["#", "path"], rows)
            metadata.append(toon_section)

        if len(requests) > 0:
            requests_summary = await self.simplify_requests_for_llm(requests)
            if requests_summary:
                metadata.append(requests_summary)

        return "\n".join(metadata)

    async def simplify_requests_for_llm(self, requests: Sequence[Request]) -> str:
        """
        Simplifies a list of response objects into a human-readable format suitable
        for large language models (LLMs). The function extracts key details
        from the request and response, including HTTP method, URL, headers,
        request body (if present), status code, and response body size.

        Parameters:
        responses: list[Response]
            A list of Response objects to be simplified.

        Returns:
        list[str]
            A list of simplified string representations for the provided responses.
        """
        requests = tuple(requests)
        if isinstance(self.stagehand, Stagehand) and self.stagehand.har_path:
            session = self.stagehand
            capture_pending = False
            try:
                async with asyncio.timeout(10):
                    await session.har_queue.join()
            except builtins.TimeoutError:
                logger.warning("HAR summary capture still pending")
                capture_pending = True
            from modules.tools.browser_har import HarEntries

            selected = {getattr(request, "_caa_capture_sequence", None) for request in requests}
            destination = os.path.join(self.artifacts_dir, f"network_calls_{time.time_ns()}.har")
            entries = HarEntries(self.artifacts_dir)
            preview = []
            if session.har_entries is not None:
                for entry in session.har_entries:
                    if entry.get("_capture_sequence") in selected:
                        entries.append(entry)
                        if len(preview) < _TOON_PREVIEW_LIMIT:
                            response = entry["response"]
                            preview.append(
                                f"{entry['request']['method']} {entry['request']['url']} "
                                f"status={response['status']} "
                                f"body_status={response.get('_body_capture_status', 'available')}"
                            )
            entries.publish(destination, session.har_dropped)
            if capture_pending:
                preview.append("[Network capture incomplete: pending captures continue in the background.]")
            return "\n".join([*preview, f"[Full HAR saved to {destination}]"])

        network_calls: list[str] = []
        summary_rows: list[dict[str, Any]] = []
        har_entries: list[dict] = []

        har_file_path = os.path.join(
            self.artifacts_dir, f"network_calls_{time.time_ns()}.har"
        )

        har_data = {
            "log": {
                "version": "1.2",
                "creator": {
                    "name": "Cyber-AutoAgent",
                    "version": __version__,
                    "comment": "",
                },
                "browser": {
                    "name": self.context.browser.browser_type.name,
                    "version": self.context.browser.version,
                    "comment": "",
                },
                "entries": har_entries,
            }
        }

        for index, request in enumerate(requests):
            try:
                parsed_url = urlparse(request.url)
                all_request_headers = await request.all_headers()
                pw_timings = request.timing
                timings = {
                    "blocked": 0,
                    "dns": (
                        -1
                        if pw_timings["domainLookupEnd"] == -1
                        else pw_timings["domainLookupEnd"]
                             - pw_timings["domainLookupStart"]
                    ),
                    "connect": (
                        -1
                        if pw_timings["connectEnd"] == -1
                        else pw_timings["connectEnd"] - pw_timings["connectStart"]
                    ),
                    "send": -1,
                    "wait": (
                        -1
                        if pw_timings["responseStart"] == -1
                        else pw_timings["responseStart"] - pw_timings["requestStart"]
                    ),
                    "receive": (
                        -1
                        if pw_timings["responseEnd"] == -1
                        else pw_timings["responseEnd"] - pw_timings["responseStart"]
                    ),
                    "ssl": (
                        -1
                        if pw_timings["secureConnectionStart"] == -1
                        else pw_timings["requestStart"]
                             - pw_timings["secureConnectionStart"]
                    ),
                }

                total_time_taken = sum(
                    [time_value for time_value in timings.values() if time_value > 0], 0
                )
                started_date_time = datetime.datetime.fromtimestamp(
                    request.timing["startTime"] / 1000.0, tz=datetime.UTC
                )
                har_entry: dict[str, Any] = {
                    "timings": timings,
                    "time": total_time_taken,
                    "startedDateTime": started_date_time.isoformat(),
                    "request": {
                        "method": request.method,
                        "url": request.url,
                        "httpVersion": "HTTP/1.1",
                        "headers": [
                            {"name": k, "value": v}
                            for k, v in all_request_headers.items()
                        ],
                        "queryString": [],
                        "cookies": [],
                        "bodySize": -1,
                        "headersSize": -1,
                    },
                }

                har_entries.append(har_entry)

                if parsed_url.query:
                    for name, values in parse_qs(parsed_url.query).items():
                        for value in values:
                            har_entry["request"]["queryString"].append(
                                {"name": name, "value": value}
                            )

                if cookie_header := all_request_headers.get("cookie"):
                    parsed_cookie = SimpleCookie(cookie_header)
                    for name, value in parsed_cookie.items():  # type: tuple[str, Morsel]
                        har_entry["request"]["cookies"].append(
                            {"name": name, "value": value.value}
                        )

                simplified_request = [
                    f"`{request.method}` `{request.url}`",
                ]

                if formatted_request_headers := format_headers(all_request_headers):
                    simplified_request.extend(
                        ["Request Headers:", formatted_request_headers]
                    )

                if request_body := request.post_data_buffer:
                    har_entry["request"]["bodySize"] = len(request_body)
                    post_data = har_entry["request"]["postData"] = form_har_body(
                        request.headers.get("content-type", ""), request_body
                    )
                    if post_data["encoding"] == "utf-8":
                        simplified_request.append(
                            f"Request Body: ```{post_data['text']}```"
                        )
                    else:
                        simplified_request.append("Request Body: Non-UTF8 Binary")

                response: Response | None = None

                with suppress(asyncio.TimeoutError):
                    async with asyncio.timeout(
                            60
                    ):  # Wait for up to 60 seconds for the response object to be available (Status/headers first).
                        response = await request.response()

                if response:
                    all_response_headers = await response.all_headers()
                    har_entry["response"] = har_entry_response = {
                        "status": response.status,
                        "statusText": response.status_text,
                        "httpVersion": "HTTP/1.1",
                        "headers": [
                            {"name": k, "value": v}
                            for k, v in all_response_headers.items()
                        ],
                        "cookies": [],
                        "headersSize": -1,
                        "bodySize": -1,
                    }  # type: dict[str, Any]

                    if location_header := (all_response_headers.get("location")):
                        har_entry_response["redirectURL"] = location_header

                    for header, value in all_response_headers.items():
                        if header.lower() == "set-cookie":
                            parsed_cookie = SimpleCookie(value)
                            for cookie in parsed_cookie.items():  # type: tuple[str, Morsel]
                                har_entry_response["cookies"].append(
                                    {"name": cookie[0], "value": cookie[1].value}
                                )

                    har_entry_response["_body_capture_status"] = "unavailable"
                    try:
                        if response.status in REDIRECT_STATUSES:
                            har_entry_response["_body_capture_status"] = "redirect"
                        else:
                            async with asyncio.timeout(60):
                                content = await response.body()
                            har_entry_response["bodySize"] = len(content)
                            content_type = all_response_headers.get("content-type", "")
                            har_entry_response["content"] = form_har_body(content_type, content)
                            har_entry_response["_body_capture_status"] = "available"
                    except builtins.TimeoutError:
                        har_entry_response["_body_capture_status"] = "timeout"
                    except PlaywrightError as error:
                        if "No resource with given identifier found" in str(error):
                            logger.debug("Browser response body is no longer available")
                        else:
                            logger.exception("Could not retrieve browser response body")
                    except Exception:
                        logger.exception("Could not retrieve browser response body")

                    simplified_response = [
                        f"Status Code: `{response.status}`",
                        f"Body Capture: `{har_entry_response["_body_capture_status"]}`",
                    ]
                    if formatted_response_headers := format_headers(
                            all_response_headers
                    ):
                        simplified_response.extend(
                            ["Response Headers:", formatted_response_headers],
                        )
                else:
                    simplified_response = [
                        "No Response was received",
                    ]

                body_size = -1
                if response:
                    try:
                        body_size = har_entry["response"].get("bodySize", -1)
                    except Exception:
                        body_size = -1

                summary_rows.append(
                    {
                        "#": len(summary_rows) + 1,
                        "method": request.method,
                        "host": parsed_url.hostname or "",
                        "path": parsed_url.path or "/",
                        "status": response.status if response else "n/a",
                        "bytes": body_size,
                        "body_status": har_entry.get("response", {}).get("_body_capture_status", "unavailable"),
                    }
                )

                network_call_stringified = "\n".join(
                    simplified_request + simplified_response
                )
                network_calls.append(
                    f'<network_call har-entry-index="{len(har_entries) - 1}">\n{network_call_stringified}\n</network_call>'
                )
            except Exception:
                logger.exception(
                    f"Error processing network call {index} {request.method} {request.url}"
                )

        if len(har_entries) == 0:
            return ""

        with open(har_file_path, "w", encoding="utf-8") as f:
            json.dump(har_data, f, indent=2, ensure_ascii=False)

        network_preview = network_calls[:_TOON_PREVIEW_LIMIT]
        network_calls_stringified = "\n".join(network_preview)
        if len(network_calls) > _TOON_PREVIEW_LIMIT:
            network_calls_stringified += f"\n...[{len(network_calls) - _TOON_PREVIEW_LIMIT} additional calls truncated]"

        toon_section = format_toon_table(
            "network_calls",
            ["#", "method", "host", "path", "status", "bytes", "body_status"],
            summary_rows[:_TOON_PREVIEW_LIMIT],
        )
        segments = [
            toon_section,
            f"[Full HAR saved to {har_file_path}]",
            f'<network_calls har-file="{har_file_path}">\n{network_calls_stringified}\n</network_calls>',
        ]
        return "\n".join(filter(None, segments))

    @asynccontextmanager
    async def interaction_context_capture(
            self, only_domains: list[str] | None = None
    ):
        """
        An asynchronous context manager for capturing various web interactions including network requests, downloads,
        console messages, and dialog events. Allows optional filtering of network requests based on specified domains.
        The captured data is organized and simplified into a structure that includes requests, downloads, logs, and dialogs.

        Parameters:
            only_domains (Optional[list[str]]): A list of domain filters to capture requests only for specific domains.
            If None, all requests are captured.

        Yields:
            Any: A simplified metadata object containing captured requests, downloads, logs, and dialogs.

        Context Behavior:
            - On context entry, sets up event listeners to capture specified web  interactions.
            - On context exit, removes the event listeners to prevent further interception of events.
        """

        collector = InteractionCollector(self)

        def capture_request(request_or_response: Request | Response):
            """
            Captures an HTTP request or a response's associated request and stores it.

            This function checks the provided input, which can be either an HTTP `Request`
            or a `Response`. If the input is a `Response`, its associated request is captured.
            It ensures that the captured request is added to a maintained list of requests only
            if specific criteria are met, such as the request method being neither `OPTIONS`
            nor already captured, and optionally filtered by domain names.

            Parameters:
                request_or_response: Request | Response
                    The HTTP `Request` object or a `Response` object whose request needs
                    to be captured.
            """
            request: Request = (
                request_or_response.request
                if isinstance(request_or_response, Response)
                else request_or_response
            )
            if request.method == "OPTIONS" or request in collector.requests:
                return

            request_url_hostname: str | None = urlparse(request.url).hostname
            if only_domains:
                for filter_domain in only_domains:
                    if (
                            request_url_hostname is not None
                            and request_url_hostname.endswith(filter_domain)
                    ):
                        collector.requests.append(request)
                        return
            else:
                collector.requests.append(request)

        async def capture_log(msg: ConsoleMessage):
            """
            Asynchronously captures a console log message.

            This function processes a console message, extracts its arguments,
            and converts them into JSON-compatible values. The resulting JSON values
            and the type of the console message are then stored in a log entry.

            Parameters:
                msg (ConsoleMessage): The console message to be captured.
            """
            async def _extract_args() -> list[Any]:
                extracted: list[Any] = []
                for arg in msg.args:
                    extracted.append(await arg.json_value())
                return extracted

            args = await self.run_in_browser_loop(_extract_args)
            collector.logs.append(
                {
                    "type": msg.type,
                    "args": args,
                }
            )

        def capture_download(file_path: str):
            collector.downloads.append(file_path)

        def capture_dialog(dialog: Dialog):
            collector.dialogs.append(
                {
                    "type": dialog.type,
                    "message": dialog.message,
                    "default_value": dialog.default_value,
                }
            )

        self.on("request", capture_request)
        self.on("requestfinished", capture_request)
        self.on("requestfailed", capture_request)
        self.on("response", capture_request)
        self.on("console", capture_log)
        self.on("download", capture_download)
        self.on("dialog", capture_dialog)
        try:
            yield collector
        finally:
            self.off("request", capture_request)
            self.off("requestfinished", capture_request)
            self.off("requestfailed", capture_request)
            self.off("response", capture_request)
            self.off("console", capture_log)
            self.off("download", capture_download)
            self.off("dialog", capture_dialog)


_BROWSER: BrowserService | None = None
# Use threading.Lock instead of asyncio.Lock to avoid "bound to different event loop" errors
# when Strands executes tools concurrently across different thread pool executors.
# See: https://github.com/strands-agents/sdk-python - ConcurrentToolExecutor
_BROWSER_LOCK = threading.Lock()


def initialize_browser(
        provider: str,
        model: str,
        artifacts_dir: str | None = None,
        extra_http_headers: dict[str, str] | None = None,
        proxy: dict[str, Any] | str | None = None,
):
    """Initialize the shared browser instance.

    If CYBER_BROWSER_DEFAULT_HEADERS=true, apply a safe default set of headers
    (desktop User-Agent and Accept-Language). Provided extra_http_headers, if any,
    will override the defaults on a per-key basis.
    """
    logger.info("[BROWSER] initialized")

    # Optional default headers toggleable via env
    if os.getenv("CYBER_BROWSER_DEFAULT_HEADERS", "false").lower() == "true":
        defaults = {
            "user-agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "accept-language": "en-US,en;q=0.9",
        }
        # Merge: caller-provided headers override defaults
        if isinstance(extra_http_headers, dict):
            merged = {
                **defaults,
                **{k.lower(): v for k, v in extra_http_headers.items()},
            }
        else:
            merged = defaults
        extra_http_headers = merged

    global _BROWSER
    _BROWSER = BrowserService(provider, model, artifacts_dir, extra_http_headers, proxy)
    return _BROWSER


def set_browser_usage_callback(callback) -> None:
    """Bind operation accounting without opening a browser or resetting its session."""
    if _BROWSER is not None:
        _BROWSER.stagehand_config.usage_callback = callback


@asynccontextmanager
async def get_browser():
    """
    An asynchronous context manager to access the browser instance.

    This function provides access to a shared browser instance. It ensures the
    browser has been initialized and acquires a lock to guarantee safe usage
    across asynchronous operations. It also ensures the browser initialization
    is complete before yielding the instance.

    Uses threading.Lock instead of asyncio.Lock to prevent "bound to different
    event loop" errors when Strands ConcurrentToolExecutor runs tools across
    different thread pool executors during long-running operations.

    Raises:
        ValueError: If the browser instance has not been initialized.

    Yields:
        The initialized browser instance ready for use.
    """
    if not _BROWSER:
        raise ValueError(
            "Browser not initialized. Please call initialize_browser first."
        )

    with _BROWSER_LOCK:
        await _BROWSER.ensure_init()
    yield _BROWSER


async def reset_authentication_browser_session() -> None:
    """Clear authentication state without destroying the shared browser service."""

    _invalidate_browser_identity()
    set_browser_interaction_receipts([])
    async with get_browser() as browser:
        async def _reset() -> None:
            page_url = str(browser.page.url or "")
            if urlparse(page_url).scheme in {"http", "https"}:
                await browser.page.evaluate(
                    """() => {
                        window.localStorage.clear();
                        window.sessionStorage.clear();
                    }"""
                )
            await browser.context.clear_cookies()
            await browser.context.set_extra_http_headers({})
            browser.recent_requests.clear()
            await browser.page.goto("about:blank")

        await browser.run_in_browser_loop(_reset)


def close_browser():
    """Closes the browser if it has been initialized. If never initialized, this method returns without error."""
    global _BROWSER
    if _BROWSER:
        logger.debug("Closing BrowserService")
        with _BROWSER_LOCK:
            try:
                if _BROWSER._loop is None:
                    raise RuntimeError("BrowserService event loop not initialized")

                async def _close_impl():
                    if _BROWSER._op_lock is None:
                        _BROWSER._op_lock = asyncio.Lock()
                    async with _BROWSER._op_lock:
                        logger.debug(
                            "[BROWSER] close stats: active=%d peak=%d violations=%d",
                            _BROWSER._active_ops,
                            _BROWSER._active_ops_peak,
                            _BROWSER._active_ops_violations,
                        )
                        await _BROWSER.stagehand.close()

                asyncio.run_coroutine_threadsafe(_close_impl(), _BROWSER._loop).result(10)
            except Exception:
                logger.exception("Closing BrowserService")
            logger.debug("Stopping BrowserService event loop")
            _BROWSER._loop.call_soon_threadsafe(_BROWSER._loop.stop)
        logger.debug("BrowserService stopped")
        _BROWSER = None


def format_headers(headers: dict[str, str]) -> str:
    """
    Formats HTTP headers into a string representation including only relevant headers.

    Parameters:
        headers: dict[str, str]
            A dictionary containing HTTP headers as key-value pairs.

    Returns:
        str
            A formatted string containing the filtered and formatted HTTP headers.
    """
    important_headers = [
        "content-type",
        "content-length",
        "date",
        "server",
        "location",
        "authorization",
        "cookie",
        "set-cookie",
    ]

    filtered_headers = [
        f"\t`{k}`: `{v}`"
        for k, v in headers.items()
        if k.lower() in important_headers or k.lower().startswith("x-")
    ]

    if len(filtered_headers) == 0:
        return ""

    return "\n".join(filtered_headers)


def form_har_body(content_type: str, data: bytes):
    """
    Generates a formatted HAR (HTTP Archive) body representation for given content
    type and binary data. Handles encoding of the data as either UTF-8 text or
    Base64, based on its ability to be decoded as UTF-8.

    Parameters:
    content_type: str
        The MIME type of the data.
    data: bytes
        The binary data to be encoded and included in the HAR body.

    Returns:
    dict
        A dictionary containing the HAR body representation with fields 'mimeType',
        'text', and 'encoding'. The 'text' field will hold the data in either
        UTF-8 or Base64 encoding, and the 'encoding' field will specify the
        corresponding encoding method.
    """
    body_repr = {"mimeType": content_type}
    try:
        utf8_decoded_data = data.decode("utf-8")
        body_repr["text"] = utf8_decoded_data
        body_repr["encoding"] = "utf-8"
    except UnicodeDecodeError:
        base64_encoded_data = base64.b64encode(data).decode("utf-8")
        body_repr["text"] = base64_encoded_data
        body_repr["encoding"] = "base64"
    return body_repr


@tool
async def browser_set_headers(headers: dict[str, str] | None = None):
    """
    Set extra headers for subsequent requests made by the shared browser session.

    Use this tool when browser traffic must include specific headers across a
    stateful browser flow.

    Notes:
        - Headers apply to the shared browser context for later browser calls.
        - Browser state persists across calls.
        - Prefer `http_request` if you only need a one-off HTTP request with
          custom headers.
        - Accepts an empty object. If omitted or empty, no changes are applied
          and a helpful message is returned so the agent can call again with a
          non-empty map.

    Parameters:
        headers (dict[str, str]): The headers to be sent with all browser
            requests.
    """
    async with get_browser() as browser:
        if not headers:
            return "No headers provided. Please call browser_set_headers with a non-empty map, e.g. {'user-agent': '...'}"

        async def _impl():
            await browser.context.set_extra_http_headers(headers)

        await browser.run_in_browser_loop(_impl)
        return f"Applied {len(headers)} extra HTTP header(s) to the browser context"


@tool
async def browser_goto_url(url: str):
    """
    Open a URL in the shared browser session.

    Use this tool for pages that require JavaScript execution, DOM rendering,
    login state, cookies, or other browser context to access correctly. Best
    for SPAs, client-side rendered apps, authenticated flows, and browser-
    context testing such as XSS or CSRF verification.

    Do not use this tool for simple API endpoints, static pages, or
    straightforward HTTP requests where `http_request` is sufficient.

    Notes:
        - Browser state persists across calls.
        - Browser tools share a single browser instance and should be treated as
          sequential and stateful.
        - Navigation saves the rendered page before subsequent interactions and returns its artifact reference.
        - Navigation also captures network traffic, console logs, dialogs, and downloads.
        - Large artifacts may be saved to disk; inspect only relevant portions
          with shell tools.
        - If a HAR artifact is returned, extract only needed entries, for
          example with `jq`.

    Args:
        url: URL to open.

    Returns:
        Observations about the rendered page plus captured interaction and
        network metadata.
    """
    logger.info("[BROWSER] entered goto url %s", url)
    async with get_browser() as browser:
        reset_notice: str | None = None

        async def _http_fallback(reason: str) -> str:
            _invalidate_browser_identity()

            async def _impl() -> str:
                parsed = urlparse(url)
                origin = (
                    f"{parsed.scheme}://{parsed.netloc}"
                    if parsed.scheme and parsed.netloc
                    else url
                )
                targets = [url]
                # Try common reconnaissance files
                if parsed.scheme and parsed.netloc:
                    targets += [
                        f"{origin}/robots.txt",
                        f"{origin}/.well-known/security.txt",
                    ]

                rows = []
                artifacts = []
                waf_detected = False
                for idx, t in enumerate(targets, start=1):
                    try:
                        # Provide generic desktop headers to reduce basic bot blocking
                        req_headers = {
                            "user-agent": (
                                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                            ),
                            "accept-language": "en-US,en;q=0.9",
                        }
                        logger.info("[BROWSER] getting response for %s", t)
                        async with browser.timeout():
                            resp = await browser.context.request.get(
                                t, timeout=15000, headers=req_headers
                            )
                        logger.info("[BROWSER] got response for %s", t)
                        status = resp.status
                        # Playwright Python APIResponse exposes headers as a property/dict
                        try:
                            headers = resp.headers  # type: ignore[attr-defined]
                        except Exception:
                            headers = {}
                        # Always attempt to capture a body preview, even on error, for WAF pages
                        logger.info("[BROWSER] getting response text for %s", t)
                        try:
                            text_body = await resp.text()
                        except Exception:
                            text_body = ""
                        logger.info("[BROWSER] got response text for %s", t)
                        # Persist a compact artifact for each fetched resource
                        artifact_path = os.path.join(
                            browser.artifacts_dir,
                            f"http_fallback_{time.time_ns()}_{idx}.txt",
                        )
                        preview = text_body[:2000] if isinstance(text_body, str) else ""
                        with open(artifact_path, "w", encoding="utf-8") as fh:
                            fh.write(
                                "\n".join(
                                    [
                                        f"URL: {t}",
                                        f"Status: {status}",
                                        "Headers:",
                                        format_headers(headers) or "(none)",
                                        "\nBody (first 2000 chars):\n" + preview
                                        if preview
                                        else "\n(No body captured)",
                                    ]
                                )
                            )
                        artifacts.append(artifact_path)
                        # Detect Cloudflare/WAF via headers/body hints
                        try:
                            server_header = str((headers or {}).get("server", "")).lower()
                            cf_ray = (headers or {}).get("cf-ray") or (headers or {}).get(
                                "cf_ray"
                            )
                            if (
                                    "cloudflare" in server_header
                                    or cf_ray
                                    or (
                                    isinstance(text_body, str)
                                    and "cloudflare" in text_body.lower()
                            )
                            ):
                                waf_detected = True
                        except Exception:
                            pass
                        rows.append(
                            {
                                "#": idx,
                                "url": t,
                                "status": status,
                                "bytes": len(text_body)
                                if isinstance(text_body, str)
                                else 0,
                                "artifact": artifact_path,
                            }
                        )
                    except Exception as fetch_exc:
                        rows.append(
                            {
                                "#": idx,
                                "url": t,
                                "status": "error",
                                "bytes": 0,
                                "artifact": str(fetch_exc),
                            }
                        )

                toon = format_toon_table(
                    "http_fallback", ["#", "url", "status", "bytes", "artifact"], rows
                )
                waf_note = " Detected Cloudflare/WAF indicators." if waf_detected else ""
                banner = f"[HTTP fallback executed] Reason: {reason}. Fetched {len(rows)} resource(s).{waf_note}"
                logger.info("[BROWSER] _http_fallback: %s", banner)
                return f"{banner}\n{toon}"

            return await browser.run_in_browser_loop(_impl)

        if getattr(browser, "_crashed", False):
            await browser.reset()
            await browser.ensure_init()

        async def _perform_navigation():
            async def _impl() -> str:
                async with browser.interaction_context_capture(
                        only_domains=[browser.page_domain, extract_domain(url)]
                ) as interaction_context:
                    async with browser.timeout():
                        await browser.page.goto(url)
                    snapshot = await _save_rendered_page(browser, subject=url)

                    observations = "\n".join(
                        obs.description for obs in await browser.page.observe(
                                f"{url} was just opened. "
                                "give all important elements on the page that might be relevant to the next action. "
                                "observe the overall state of the page to understand the purpose of the page."
                            )
                    )
                    summary = await interaction_context.summarize()
                    har_marker = _har_lineage_marker(summary)
                    return f"<observations>\n{observations}\n</observations>\n{snapshot}\n{summary}" + (
                        f"\n{har_marker}" if har_marker else ""
                    )

            return await browser.run_in_browser_loop(_impl)

        for attempt in range(2):
            try:
                payload = await _perform_navigation()
                if reset_notice:
                    payload = f"{reset_notice}\n{payload}"
                logger.info("[BROWSER] returning payload %s", payload)
                return payload
            except PlaywrightTimeoutError:
                # Navigation timed out: perform a light reset once, then fallback
                if attempt == 0:
                    logger.warning(
                        "Browser navigation timeout; resetting browser and retrying once"
                    )
                    await browser.reset()
                    reset_notice = "[Browser reset applied] Navigation timeout; retrying after session reset."
                    continue
                # Fallback to HTTP fetch
                logger.info("[BROWSER] navigation timeout")
                return await _http_fallback("navigation timeout")
            except Exception as exc:
                message = str(exc)
                should_retry = any(
                    token in message for token in _BROWSER_RETRIABLE_ERRORS
                )
                if attempt == 0 and should_retry:
                    logger.warning(
                        "Browser navigation failed (%s); resetting browser and retrying once",
                        exc,
                    )
                    await browser.reset()
                    reset_notice = "[Browser reset applied] Execution context was destroyed; retry succeeded after session reset."
                    continue
                # On non-retriable errors (e.g., WAF/blocked), use HTTP fallback to at least collect headers
                logger.warning(
                    "Browser navigation failed (%s); running fallback",
                    message,
                    exc_info=exc,
                )
                return await _http_fallback(message or "navigation error")
        logger.info("[BROWSER] retry attempts exhausted")
        return await _http_fallback("retry attempts exhausted")


async def _save_rendered_page(browser: BrowserService, subject: str = "") -> str:
    """Save the current DOM before another interaction can replace it."""

    if not browser.artifacts_dir:
        return ""
    async with browser.timeout():
        page_html = await browser.page.content()
    html_artifact_file = os.path.join(browser.artifacts_dir, f"browser_page_{time.time_ns()}.html")
    with open(html_artifact_file, "w", encoding="utf-8") as artifact:
        artifact.write(page_html)
    marker = _browser_capture_marker(html_artifact_file, subject)
    return f"HTML content saved to artifact: {html_artifact_file}" + (f"\n{marker}" if marker else "")


@tool
async def browser_get_page_html() -> str:
    """
    Save the current rendered page HTML to an artifact file.

    Use this tool when you need the fully rendered DOM after JavaScript
    execution, not just the original server response.

    Notes:
        - HTML can be large; prefer inspecting the saved artifact with shell
          tools such as `grep` or `sed` instead of storing large excerpts in
          findings.
        - Store artifact paths and extract only relevant snippets.
        - Prefer `http_request` for simple static response inspection.

    Returns:
        The artifact path containing the current page HTML.
    """
    logger.info("browser_get_page_html")
    async with get_browser() as browser:
        try:
            page_url = str(getattr(browser.page, "url", "") or "")
        except Exception:
            page_url = ""
        subject = page_url if page_url.startswith(("http://", "https://")) else ""
        return await browser.run_in_browser_loop(lambda: _save_rendered_page(browser, subject=subject))


@tool
async def browser_take_screenshot() -> str:
    """Save a full-page PNG screenshot of the current rendered browser page.

    Use this to retain visual evidence of a registration success message,
    validation error, or an unchanged form after submission. A screenshot is
    supporting evidence only; pair it with HTML, network, or credential
    evidence when a server-side outcome must be proven.

    Returns:
        The artifact path containing the full-page PNG screenshot.
    """
    logger.info("browser_take_screenshot")
    async with get_browser() as browser:
        screenshot_artifact_file = os.path.join(
            browser.artifacts_dir, f"browser_screenshot_{time.time_ns()}.png"
        )

        async def _impl():
            async with browser.timeout():
                await browser.page.screenshot(path=screenshot_artifact_file, full_page=True)

        await browser.run_in_browser_loop(_impl)
        if not os.path.isfile(screenshot_artifact_file):
            message = "Browser screenshot was not captured: no artifact file was produced."
            logger.warning("browser_take_screenshot: %s", message)
            return message
        logger.info("browser_take_screenshot: %s", screenshot_artifact_file)
        try:
            subject = str(browser.page.url)
        except Exception:
            subject = ""
        marker = _browser_capture_marker(screenshot_artifact_file, subject)
        return f"Screenshot saved to artifact: {screenshot_artifact_file}" + (f"\n{marker}" if marker else "")


@tool
async def browser_evaluate_js(expression: str):
    """
    Evaluate JavaScript in the current page context.

    Use this tool when data is only available in browser context, such as
    localStorage, sessionStorage, DOM state, runtime variables, or tokens
    exposed to client-side code.

    Notes:
        - Useful for extracting tokens or state to reuse with `http_request`.
        - Prefer `http_request` instead of browser JS when direct HTTP
          interaction is sufficient.
        - Browser state persists across calls.

    Examples:
        - `() => document.location.href`
        - `async () => { response = await fetch(location.href); return response.status; }`
        - `() => JSON.stringify(localStorage)`

    Args:
        expression (str): The javascript expression to evaluate. The expression
            has to be a function that returns a value.

    Returns:
        The result of the javascript expression.
    """
    logger.info("browser_evaluate_js: %s", expression)
    async with get_browser() as browser:
        async def _impl():
            async with browser.timeout():
                return await browser.page.evaluate(expression)

        retval = await browser.run_in_browser_loop(_impl)
        logger.info("browser_evaluate_js: %s = %s", expression, retval)
        return retval


@tool
async def browser_get_cookies():
    """
    Return the active browser cookies for the current shared session.

    Use this tool to extract authenticated session material after login or
    navigation. Cookies returned here can be reused with `http_request` for
    direct API testing.

    Notes:
        - Browser state persists across calls.
        - Prefer this after completing browser-based login or other
          session-establishing flows.

    Returns:
        str: A string in CSV format containing all the browser cookies,
             including attributes such as 'name', 'value', 'domain', 'path',
             'expires', 'httpOnly', 'secure', and 'sameSite'. If no cookies are
             found, a message string indicating this is returned.
    """
    logger.info("browser_get_cookies")
    async with get_browser() as browser:
        async def _impl():
            async with browser.timeout():
                return await browser.context.cookies()

        cookies = await browser.run_in_browser_loop(_impl)
        if len(cookies) == 0:
            logger.info("browser_get_cookies: no cookies")
            return "No cookies found"

        csv_buffer = StringIO()
        writer = csv.DictWriter(
            csv_buffer,
            fieldnames=[
                "name",
                "value",
                "domain",
                "path",
                "expires",
                "httpOnly",
                "secure",
                "sameSite",
            ],
        )
        writer.writeheader()
        for cookie in cookies:
            writer.writerow(dict(cookie))

        logger.info("browser_get_cookies: %s", csv_buffer.getvalue())
        return csv_buffer.getvalue()


@tool
async def browser_perform_action(
    action: str,
    wait_for_page_change: bool = False,
    page_change_timeout_seconds: int = 10,
    *,
    settle_delay_seconds: float = _NEW_ACTION_PAGES_SETTLE_SECONDS,
    page_change_poll_interval_seconds: float = _PAGE_CHANGE_POLL_INTERVAL_SECONDS,
):
    """
    Perform one atomic interaction on the current page in the shared browser
    session.

    Use this tool after browser navigation when the page requires browser-driven
    interaction, such as clicking controls, typing into a field, selecting from
    a menu, or progressing through an authenticated or JavaScript-rendered flow.

    Constraints:
        - Exactly one atomic action per call.
        - Inspect the current page before requesting a control from another page.
        - Execution success does not prove workflow success; verify the resulting state.
        - A timeout leaves the action outcome uncertain. Automatic recovery reopens
          the last URL without replaying the action; inspect state before retrying.
        - One new tab becomes the working page; multiple new tabs are ambiguous.
        - Allowed: one click, one input, one selection, one submit.
        - Not allowed: combined actions in one instruction.
        - Wrong: "Click login then enter password"
        - Correct: separate calls such as "Click login" and then "Enter
          password into the password field"

    Notes:
        - Browser state persists across calls.
        - Treat browser interactions as sequential and stateful.
        - Relevant network traffic, console logs, dialogs, and downloads are
          captured automatically.
        - Set `wait_for_page_change` for form submissions to retain a bounded
          rendered-page comparison after the existing network-idle wait.
        - A negative Stagehand action result is raised as a tool failure; a
          returned result object alone is not evidence that the action ran.
        - Large captured outputs may be saved as artifacts; inspect only the
          relevant portions.

    Examples:
        - Click the sign-in button
        - Enter john.doe into the username field
        - Enter SecretPassword into the password field
        - Click the submit button
        - Select Cars from the dropdown

    Returns:
        Observations of page state after the action plus captured interaction
        metadata. When page-change checking is enabled, includes a compact
        `page_change_result` section; this is evidence, not a success claim.
    """
    if not 1 <= page_change_timeout_seconds <= _MAX_PAGE_CHANGE_TIMEOUT_SECONDS:
        raise ValueError(
            f"page_change_timeout_seconds must be between 1 and {_MAX_PAGE_CHANGE_TIMEOUT_SECONDS}"
        )
    if settle_delay_seconds < 0 or page_change_poll_interval_seconds < 0:
        raise ValueError("settle_delay_seconds and page_change_poll_interval_seconds must be >= 0")
    action_category = _browser_action_category(action)
    logger.info("browser_perform_action: %s action", action_category)
    async with get_browser() as browser:
        async def _impl():
            async with browser.interaction_context_capture(
                only_domains=[browser.page_domain]
            ) as interaction_context:
                before_content = await browser.page.content() if wait_for_page_change else ""
                attempt_diagnostics = []
                action_selections = []
                normalized_action_result: _NormalizedActionResult | None = None
                for attempt_number in range(1, 3):
                    before_controls = await _safe_form_control_snapshot(browser.page)
                    request_count_before = len(interaction_context.requests)
                    event_capture_started = await _start_form_action_event_capture(browser.page)
                    act_result: Any = None
                    action_error: Exception | None = None
                    try:
                        action_instruction = (
                            action
                            if attempt_number == 1
                            else _stagehand_retry_instruction(action, before_controls)
                        )
                        recovery_url = str(browser.page.url)
                        previous_pages = set(browser.context.pages)
                        act_result = await browser.page.act(action_instruction)
                        new_pages = await _new_action_pages(
                            browser.context, previous_pages, settle_delay_seconds=settle_delay_seconds
                        )
                        if len(new_pages) == 1:
                            await browser.stagehand.select_page(new_pages[0])
                            browser._bind_page()
                        elif len(new_pages) > 1:
                            raise BrowserTabAmbiguity(
                                "Multiple new tabs opened; action was not replayed: "
                                + ", ".join(page.url for page in new_pages)
                            )
                    except (PlaywrightTimeoutError, builtins.TimeoutError) as error:
                        # Cancelling the RPC wait does not stop remote execution.
                        browser._crashed = True
                        try:
                            current_url = str(browser.page.url)
                            if urlparse(current_url).scheme in {"http", "https"}:
                                recovery_url = current_url
                        except Exception:
                            pass
                        try:
                            await browser.reset(strict=True)
                            await browser.ensure_init()
                            if urlparse(recovery_url).scheme not in {"http", "https"}:
                                raise RuntimeError("No HTTP(S) recovery URL is available")
                            await browser.page.goto(recovery_url)
                            browser._crashed = False
                        except Exception as recovery_error:
                            browser._crashed = True
                            raise RuntimeError(
                                "Action outcome uncertain after timeout; automatic recovery failed"
                            ) from recovery_error
                        raise RuntimeError(
                            "Action outcome uncertain after timeout; browser recovered without replaying action"
                        ) from error
                    except BrowserTabAmbiguity:
                        raise
                    except Exception as error:
                        if act_result is not None:
                            # A completed action must not be repeated because tab adoption failed.
                            raise
                        action_error = error
                    finally:
                        after_controls = await _safe_form_control_snapshot(browser.page)
                        action_events = (
                            await _stop_form_action_event_capture(browser.page)
                            if event_capture_started
                            else []
                        )
                    if isinstance(browser.stagehand, Stagehand):
                        action_selections.extend(browser.stagehand.callback.action_selections)
                    control_changes = _form_control_change_summary(before_controls, after_controls)
                    normalized_action_result = _normalize_action_result(act_result)
                    if action_error is not None:
                        normalized_action_result = _NormalizedActionResult(
                            recognized=True,
                            success=False,
                            failure_reason=_stagehand_action_failure_reason(str(action_error)),
                            type_name=type(action_error).__qualname__,
                            module_name=type(action_error).__module__,
                        )
                    request_count_after = len(interaction_context.requests)
                    side_effects = _action_has_observable_side_effects(
                        control_changes, action_events, request_count_before, request_count_after
                    )
                    attempt_diagnostics.append({
                        "attempt": attempt_number,
                        "success": normalized_action_result.success,
                        "failure_reason": normalized_action_result.failure_reason,
                        "side_effects": side_effects,
                    })
                    if normalized_action_result.success:
                        break
                    if side_effects or attempt_number == 2:
                        break
                diagnostic = {
                    "action_category": action_category,
                    "url": str(browser.page.url),
                    **normalized_action_result.diagnostic(),
                    "attempt_count": len(attempt_diagnostics),
                    "attempts": attempt_diagnostics,
                    "action_selections": action_selections,

                    "form_controls": control_changes,
                    "form_event_count": len(action_events),
                    "form_events": action_events,
                    "interaction_counts": {
                        "same_origin_requests": len(interaction_context.requests),
                        "console_errors": sum(
                            1 for log in interaction_context.logs if log.get("type") == "error"
                        ),
                        "dialogs": len(interaction_context.dialogs),
                        "downloads": len(interaction_context.downloads),
                    },
                }
                logger.info("browser_perform_action diagnostics: %s", json.dumps(diagnostic, sort_keys=True))
                value_events = [event for event in action_events if event.get("type") in {"input", "change"}]
                if (
                        action_category in {"input", "selection"}
                        and control_changes["value_changed_control_count"] == 0
                        and not value_events
                ):
                    logger.warning(
                        "browser_perform_action diagnostics: %s action completed without a form-value "
                        "change or input/change event",
                        action_category,
                    )
                if normalized_action_result is None or not normalized_action_result.success:
                    failure_reason = (
                        normalized_action_result.failure_reason
                        if normalized_action_result is not None
                        else "unexpected_action_result"
                    )
                    raise RuntimeError(f"Stagehand browser action failed: {failure_reason}")
                page_change = None
                if wait_for_page_change:
                    page_change_task = asyncio.create_task(
                        _wait_for_page_change(
                            browser.page,
                            before_content,
                            timeout_seconds=page_change_timeout_seconds,
                            poll_interval_seconds=page_change_poll_interval_seconds,
                        )
                    )
                    try:
                        await browser.page.wait_for_load_state(
                            "networkidle", timeout=page_change_timeout_seconds * 1000
                        )
                    except PlaywrightTimeoutError:
                        pass
                    page_change = await page_change_task
                else:
                    with contextlib.suppress(PlaywrightTimeoutError):
                        await browser.page.wait_for_load_state("networkidle", timeout=60000)

                # Eagerly returning relevant observations to reduce agent tool calls
                observations = "\n".join(
                    obs.description for obs in await browser.page.observe(
                            f"`{action}` action was just performed. "
                            "give all important elements on the page that might be relevant to the next action."
                            "observe the overall state of the page to understand the purpose of the page."
                        )
                )
                summary = await interaction_context.summarize()
                receipts = await _interaction_response_receipts(interaction_context.requests)
                receipts = await _annotate_receipts_with_rendered_page(receipts, browser.page)
                har_match = re.search(r"\[Full HAR saved to ([^\]]+)\]", summary)
                if har_match:
                    for receipt in receipts:
                        receipt["evidence_ref"] = har_match.group(1)
                return observations, summary, page_change, str(browser.page.url), receipts

        observations, summary, page_change, final_url, receipts = await browser.run_in_browser_loop(_impl)
        set_browser_interaction_receipts(receipts)
        logger.info("browser_perform_action: %s action done", action_category)
        page_change_result = ""
        if page_change is not None:
            page_change_result = (
                "\n<page_change_result>\n"
                f"{json.dumps({'final_url': final_url, **page_change}, sort_keys=True)}\n"
                "</page_change_result>"
            )
        har_marker = _har_lineage_marker(summary)
        return f"<observations>\n{observations}\n</observations>\n{summary}{page_change_result}" + (
            f"\n{har_marker}" if har_marker else ""
        )


@tool
async def browser_observe_page(instruction: str | None = None) -> list[str]:
    """
    Observe the current rendered page and describe relevant elements.

    Use this tool to inspect a JavaScript-rendered page, discover interactive
    elements, forms, links, or identify targets for the next browser action.

    Notes:
        - Best for rendered DOM discovery in SPAs or authenticated browser
          flows.
        - Prefer `http_request` for static content or direct API inspection.
        - Browser state persists across calls.

    Examples:
        - All interactive elements on the page
        - All forms on the page
        - All links on the page
        - All sensitive interactions on the page
        - The links to edit user information

    Args:
        instruction (Optional[str]): An optional instruction or directive to
            filter or specify the observations required from the page.

    Returns:
        List[str]: A list of descriptions derived from the observations recorded
            on the browser page.
    """
    logger.info("browser_observe_page: %s", instruction)
    async with get_browser() as browser:
        async def _impl():
            try:
                observations = await browser.page.observe(instruction)
                return [observation.description for observation in observations]
            except Exception as error:
                if not isinstance(error, (PlaywrightTimeoutError, asyncio.TimeoutError)):
                    raise
                controls = await _safe_form_control_snapshot(browser.page)
                try:
                    current_url = str(browser.page.url)
                except Exception as page_error:
                    raise RuntimeError("browser observation timed out and page state is unavailable") from page_error
                if not controls:
                    raise RuntimeError("browser observation timed out and no safe page-state fallback is available")
                visible_controls = [
                    control for control in controls if control.get("visible") and not control.get("disabled")
                ]
                identifiers = [
                    (
                        str(
                            control.get("name")
                            or control.get("id")
                            or control.get("aria_label")
                            or control.get("placeholder")
                            or control.get("tag")
                        )
                        + (" [required]" if control.get("required") else "")
                    )
                    for control in visible_controls[:12]
                ]
                return [
                    (
                        "Degraded browser observation: Stagehand timed out; this is safe DOM metadata, not a "
                        "semantic page observation."
                    ),
                    f"Current URL: {current_url}",
                    f"Visible form controls: {', '.join(identifiers) or 'none'}",
                ]

        retval = await browser.run_in_browser_loop(_impl)
        logger.info("browser_observe_page: %s", retval)
        return retval



async def interactive_navigation_state() -> dict:
    """Return structured navigation metadata without model inference."""
    async with get_browser() as browser:
        async def snapshot():
            return {
                "url": str(browser.page.url),
                "links": await browser.page.evaluate(
                    "() => Array.from(document.querySelectorAll('a[href]'), a => a.href)"
                ),
            }
        return await browser.run_in_browser_loop(snapshot)

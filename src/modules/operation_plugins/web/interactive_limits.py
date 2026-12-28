"""Controller-enforced bounds shared by interactive discovery tool invocations."""

import asyncio
import copy
import logging
import sys
import time
from collections.abc import Callable

from opentelemetry import trace
from strands.tools.mcp import MCPAgentTool
from strands.types._events import ToolResultEvent

from modules.handlers.utils import get_tool_name
from modules.tools.authentication import _credential_target_url_contains
from modules.utils.redaction import redact_text


class InteractiveLimits:
    """Bound exploration calls while leaving artifact publication and evaluation available."""

    def __init__(self, target: str, seed: str, limits: dict, clock: Callable = time.monotonic):
        self.target = target
        self.seed = seed
        self.max_items = limits.get("max_items", 500)
        self.max_depth = limits.get("max_depth", 2)
        self.duration = limits.get("max_duration_minutes", 5) * 60
        self.clock = clock
        self.hard_duration = limits.get("max_elapsed_duration_minutes", self.duration / 60) * 60
        self.adaptive = "max_elapsed_duration_minutes" in limits
        self.credit = 0.0
        self.waiters = 0
        self.wait_started = None
        self.exhausted = False
        self.started = None
        self.depths = {seed: 0}
        self.current_depth = 0
        self.attempts = 0

    def observe_navigation(self, state):
        """Use structured browser URLs and links; never infer depth from prose."""
        if not state or not isinstance(state.get("url"), str):
            return
        url = state["url"]
        if not _credential_target_url_contains(self.target, url, label="interactive URL"):
            raise ValueError("interactive_discovery_outside_target")
        depth = self.depths.get(url, self.current_depth)
        self.depths[url] = depth
        self.current_depth = depth
        for link in state.get("links", []):
            if not isinstance(link, str):
                continue
            try:
                in_scope = _credential_target_url_contains(self.target, link, label="interactive URL")
            except ValueError:
                continue
            if in_scope:
                self.depths[link] = min(self.depths.get(link, depth + 1), depth + 1)

    def begin_wait(self):
        """Count overlapping tool/model intervals once."""
        if self.waiters == 0:
            self.wait_started = self.clock()
        self.waiters += 1

    def end_wait(self):
        """Close a measured interval, including failed calls."""
        if self.waiters:
            self.waiters -= 1
            if not self.waiters:
                if self.started is not None:
                    self.credit += max(0, self.clock() - max(self.started, self.wait_started))
                self.wait_started = None

    def remaining(self):
        """Return dispatch allowance; inference cannot extend the hard ceiling."""
        if self.started is None:
            return self.hard_duration
        now = self.clock()
        elapsed = now - self.started
        credit = self.credit
        if self.waiters:
            credit += max(0, now - max(self.started, self.wait_started))
        effective = elapsed - (credit if self.adaptive else 0)
        remaining = min(self.duration - effective, self.hard_duration - elapsed)
        if remaining <= 0:
            self.exhausted = True
        logging.getLogger(__name__).info(
            "interactive_timing elapsed=%.3f latency_credit=%.3f remaining=%.3f hard_ceiling=%.3f exhausted=%s",
            elapsed, credit if self.adaptive else 0, remaining, self.hard_duration, self.exhausted,
        )
        trace.get_current_span().set_attributes({
            "interactive.elapsed_seconds": elapsed,
            "interactive.latency_credit_seconds": credit if self.adaptive else 0,
            "interactive.remaining_seconds": max(0, remaining),
            "interactive.hard_ceiling_seconds": self.hard_duration,
            "interactive.exhausted": self.exhausted,
        })
        if self.exhausted:
            raise ValueError("interactive_discovery_duration_exhausted")
        return self.hard_duration - elapsed if self.adaptive else remaining

    def per_tool_deadline(self, allowance: float) -> float:
        """Return the maximum seconds one admitted stream may run.

        The cap is the base allowance (``duration``). In adaptive mode the
        dispatch allowance returned by :meth:`remaining` may be the whole
        remaining hard elapsed ceiling, so an uncapped stream could let one
        hung call consume the entire hard budget. Capping each stream at
        the base allowance bounds any single call while still allowing many
        calls across the task: the wait is latency-credited, and later calls
        are admitted subject to the base allowance (uncredited time) and the
        hard ceiling. Non-adaptive allowances are already bounded by
        ``duration``, so the cap is a no-op there. Returns ``allowance``
        unchanged when it is smaller, and never returns a negative value.
        """
        return max(0.0, min(allowance, self.duration))

    def admit(self, name: str, arguments: dict) -> float:
        """Charge before dispatch; failed attempts cannot bypass exploration limits."""
        now = self.clock()
        if self.started is None:
            self.started = now
        remaining = self.remaining()
        if name in {"browser_goto_url", "browser_perform_action"}:
            if self.attempts >= self.max_items:
                raise ValueError("interactive_discovery_surface_limit")
            url = arguments.get("url")
            if url is not None:
                if not _credential_target_url_contains(self.target, url, label="interactive URL"):
                    raise ValueError("interactive_discovery_outside_target")
                depth = self.depths.get(url, self.current_depth + 1)
            else:
                depth = self.current_depth + 1
            if depth > self.max_depth:
                raise ValueError("interactive_discovery_depth_limit")
            self.attempts += 1
            self.current_depth = depth
            if url is not None:
                self.depths[url] = depth
        return remaining


def bound_interactive_tools(
    tools: list, target: str, seed: str, limits: dict, before_browser=None, on_limit=None, navigation_state=None,
) -> list:
    """Keep original schemas and tool-result envelopes while bounding browser execution."""
    budget = InteractiveLimits(target, seed, limits)
    result = []
    for original in tools:
        name = get_tool_name(original)
        remote = isinstance(original, MCPAgentTool)
        if not name.startswith("browser_") and name != "invoke_authenticated_tool" and not remote:
            result.append(original)
            continue
        wrapped = copy.copy(original)

        def stream_for(tool, tool_name, is_remote):
            async def stream(tool_use, invocation_state, **kwargs):
                timed_out = False
                deadline_capped = False
                try:
                    if budget.exhausted:
                        budget.remaining()
                    if before_browser is not None:
                        await before_browser()
                    arguments = tool_use.get("input", {})
                    charged_name = tool_name
                    if is_remote:
                        from modules.tools.mapping_material import _invoking

                        if not _invoking.get():
                            raise ValueError("interactive_runtime_tool_requires_invoke_authenticated_tool")
                    elif tool_name == "invoke_authenticated_tool":
                        from modules.tools.mapping_material import _resolve

                        if "/url" not in arguments.get("bindings", {}).values():
                            raise ValueError("interactive_runtime_tool_requires_bound_url")
                        entry = _resolve(arguments["material_ref"])
                        arguments = {"url": entry.values["url"]}
                        charged_name = "browser_goto_url"
                    elif not is_remote and navigation_state is not None and tool_name.startswith("browser_"):
                        budget.observe_navigation(await navigation_state())
                    remaining = budget.admit(charged_name, arguments)
                    budget.begin_wait()
                    terminal_event = None
                    iterator = None
                    try:
                        iterator = tool.stream(tool_use, invocation_state, **kwargs)
                        deadline = budget.per_tool_deadline(remaining)
                        deadline_capped = deadline < remaining
                        expires = asyncio.get_running_loop().time() + deadline
                        while True:
                            if asyncio.get_running_loop().time() >= expires:
                                timed_out = True
                                raise TimeoutError("interactive stream deadline expired")
                            try:
                                async with asyncio.timeout_at(expires) as timeout:
                                    event = await anext(iterator)
                            except StopAsyncIteration:
                                break
                            except TimeoutError:
                                timed_out = timeout.expired()
                                raise
                            if isinstance(event, dict) and "tool_result" in event:
                                terminal_event = event
                                break
                            yield event
                    finally:
                        propagating = sys.exc_info()[1] is not None
                        cleanup_error = None
                        if iterator is not None:
                            try:
                                await iterator.aclose()
                            except BaseException as error:
                                cleanup_error = error
                        if not is_remote and navigation_state is not None and tool_name.startswith("browser_"):
                            try:
                                budget.observe_navigation(await navigation_state())
                            except BaseException as error:
                                if cleanup_error is None and not propagating:
                                    cleanup_error = error
                        budget.end_wait()
                        if cleanup_error is not None and not propagating:
                            raise cleanup_error
                    if terminal_event is not None:
                        yield terminal_event
                except (ValueError, TimeoutError) as error:
                    timed_out = timed_out and isinstance(error, TimeoutError)
                    message = redact_text(error) or "interactive_tool_timeout"
                    if timed_out and deadline_capped:
                        # The per-tool cap fired while dispatch allowance
                        # remained: cancel this call only. The wait is
                        # latency-credited in the finally block, the shared
                        # window is not exhausted, and no limit gap is
                        # recorded for a call that may still be retried
                        # through a later admission.
                        message = (
                            "interactive_tool_timeout: This interactive call exceeded the per-tool "
                            f"deadline ({budget.duration:g}s, the base exploration allowance) and was "
                            "cancelled; it does not establish successful exploration. The shared "
                            "exploration window has not ended: continue with interactive calls while "
                            "the base allowance and hard elapsed ceiling allow, or publish existing "
                            "evidence and record incomplete coverage for unvisited surfaces. Do not "
                            "claim full coverage from this timeout."
                        )
                    elif timed_out or message == "interactive_discovery_duration_exhausted":
                        budget.exhausted = True
                        trace.get_current_span().set_attribute("interactive.exhausted", True)
                        if on_limit is not None:
                            on_limit()
                        message = (
                            "interactive_discovery_duration_exhausted: This task's shared interactive "
                            f"exploration window ({budget.duration / 60:g} minutes) has ended. "
                            "The window starts at the first admitted exploration call and includes "
                            "tool execution and time between calls. An in-flight call may have been "
                            "cancelled; it does not establish successful exploration. Further interactive "
                            "calls in this task will be rejected. Stop exploration; do not retry or switch "
                            "tools to bypass the limit. Read existing evidence and publish the inventory "
                            "and acceptance record using the available publication tools. Preserve verified "
                            "discoveries and explicitly record unvisited or unverified surfaces as incomplete "
                            "coverage. Do not claim full coverage or infer that a surface is absent, "
                            "inaccessible, or unsupported from this limit."
                        )
                    if budget.adaptive and budget.exhausted:
                        message = (
                            "interactive_discovery_duration_exhausted: The task exploration allowance "
                            "or hard elapsed ceiling has ended. Stop exploration; do not retry or switch "
                            "tools. Read existing evidence, publish the inventory and acceptance record, "
                            "and retain incomplete coverage. This does not establish absence, denial, "
                            "or unsupported functionality. An in-flight call may have been cancelled."
                        )
                        message += (
                            f" Timing policy: {budget.duration:g}s base allowance, measured tool/model "
                            f"latency credit, {budget.hard_duration:g}s hard elapsed ceiling. "
                            f"Measured credit: {budget.credit:g}s; elapsed: "
                            f"{budget.clock() - budget.started:g}s."
                        )
                    yield ToolResultEvent({
                        "toolUseId": tool_use["toolUseId"], "status": "error",
                        "content": [{"text": message}],
                    })
            return stream

        wrapped.stream = stream_for(original, name, remote)
        from modules.operation_plugins.web.interactive_timing import InteractiveTimingHook

        wrapped._interactive_timing_hook = InteractiveTimingHook(budget)
        wrapped._cyber_prepare_executor_cycle = exhausted_interactive_cycle
        result.append(wrapped)
    return result


def exhausted_interactive_cycle(tools, prompt):
    """Remove only interactive-bound tools once the exploration window is exhausted.

    Every other tool in the cycle's own tool list is preserved, so a post-ceiling
    cycle keeps the tool set and run policy of its cycle type (normal task,
    recovery, or prerequisite cycle). Bound tools -- ``browser_*``,
    ``invoke_authenticated_tool``, and remote tools wrapped by
    ``bound_interactive_tools`` -- are removed from availability; their wrapped
    streams still reject direct calls through ``InteractiveLimits.admit``.
    """
    budgets = [
        hook.budget for candidate in tools
        if (hook := getattr(candidate, "_interactive_timing_hook", None)) is not None
    ]
    if not any(budget.exhausted for budget in budgets):
        return tools, prompt

    def bound(candidate) -> bool:
        if getattr(candidate, "_interactive_timing_hook", None) is not None:
            return True
        name = get_tool_name(candidate)
        return name.startswith("browser_") or name == "invoke_authenticated_tool"

    return [candidate for candidate in tools if not bound(candidate)], (
        prompt + "\n\nInteractive exploration is exhausted. Stop browser and "
        "interactive exploration; do not retry or switch tools to bypass the limit. "
        "Continue with the non-browser tools available in this cycle to collect "
        "remaining data, read retained evidence, and publish the inventory and "
        "acceptance record. Earlier exploration instructions and tool lists are "
        "historical. Use only the tools available in this cycle. The controller "
        "retained limit gaps; explicitly record unvisited or unverified surfaces "
        "and do not claim unexercised coverage complete."
    )


# Backwards-compatible alias for the former allowlist-based helper.
publication_only_cycle = exhausted_interactive_cycle

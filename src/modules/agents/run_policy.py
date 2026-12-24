"""Agent run-loop completion policy."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal

ActionlessMode = Literal["auto", "required_tool", "task_progress"]


@dataclass(frozen=True)
class AgentRunPolicy:
    """Optional completion criteria for an agent managed by the run loop.

    The default policy preserves the generic worker behavior: the run loop keeps
    asking for tool calls until normal callback termination, stall detection, or
    another fatal condition occurs. Roles with a known terminal tool sequence can
    require specific tools and then allow a final text-only response.
    A controller terminal_check returns a stop reason after each tool result, or
    None to continue. Its decision takes precedence over required-tool status.
    """

    min_tool_calls: int = 0
    required_tool_names: frozenset[str] = field(default_factory=frozenset)
    required_tool_match: Literal["all", "any"] = "all"
    terminal_after_required_tools: bool = False
    require_successful_required_tools: bool = False
    allow_text_final_after_tools: bool = True
    max_actionless_after_tools: int = 0
    max_actionless_calls: int = 3
    max_agent_calls: int = 64
    max_model_turns: int = 64
    max_tool_calls: int = 0
    inspection_tool_names: frozenset[str] = field(default_factory=frozenset)
    max_inspection_calls: int = 0
    inspection_classifier: Callable[[dict], bool] | None = None
    stop_after_inspection: bool = False
    actionless_mode: ActionlessMode = "auto"
    ignored_terminal_tool_names: frozenset[str] = field(default_factory=frozenset)
    terminal_reason: str = "agent_completed_required_tools"
    terminal_message: str = "Agent completed required tool calls"
    recovery_objective: str = ""
    recovery_next_action: str = ""
    recovery_allowed_tool_names: frozenset[str] = field(default_factory=frozenset)
    terminal_check: Callable[[], str | None] | None = None
    checkpoint_tool_calls: int = 0
    progress_key: Callable[[], str] | None = None

    def __init__(
        self,
        min_tool_calls: int = 0,
        required_tool_names: Iterable[str] = frozenset(),
        required_tool_match: Literal["all", "any"] = "all",
        terminal_after_required_tools: bool = False,
        require_successful_required_tools: bool = False,
        allow_text_final_after_tools: bool = True,
        max_actionless_after_tools: int = 0,
        max_actionless_calls: int = 3,
        max_agent_calls: int = 64,
        max_model_turns: int = 64,
        max_tool_calls: int = 0,
        inspection_tool_names: Iterable[str] = frozenset(),
        max_inspection_calls: int = 0,
        inspection_classifier: Callable[[dict], bool] | None = None,
        stop_after_inspection: bool = False,
        actionless_mode: ActionlessMode = "auto",
        ignored_terminal_tool_names: Iterable[str] = frozenset(),
        terminal_reason: str = "agent_completed_required_tools",
        terminal_message: str = "Agent completed required tool calls",
        recovery_objective: str = "",
        recovery_next_action: str = "",
        recovery_allowed_tool_names: Iterable[str] = frozenset(),
        terminal_check: Callable[[], str | None] | None = None,
        checkpoint_tool_calls: int = 0,
        progress_key: Callable[[], str] | None = None,
    ):
        object.__setattr__(self, "min_tool_calls", min_tool_calls)
        object.__setattr__(self, "required_tool_names", frozenset(required_tool_names))
        if required_tool_match not in {"all", "any"}:
            raise ValueError("required_tool_match must be all|any")
        object.__setattr__(self, "required_tool_match", required_tool_match)
        object.__setattr__(self, "terminal_after_required_tools", terminal_after_required_tools)
        object.__setattr__(self, "require_successful_required_tools", require_successful_required_tools)
        object.__setattr__(self, "allow_text_final_after_tools", allow_text_final_after_tools)
        object.__setattr__(self, "max_actionless_after_tools", max_actionless_after_tools)
        object.__setattr__(self, "max_actionless_calls", max(1, int(max_actionless_calls)))
        object.__setattr__(self, "max_agent_calls", max(1, int(max_agent_calls)))
        object.__setattr__(self, "max_model_turns", max(1, int(max_model_turns)))
        object.__setattr__(self, "max_tool_calls", max_tool_calls)
        object.__setattr__(self, "inspection_tool_names", frozenset(inspection_tool_names))
        object.__setattr__(self, "max_inspection_calls", max(0, int(max_inspection_calls)))
        object.__setattr__(self, "inspection_classifier", inspection_classifier)
        object.__setattr__(self, "stop_after_inspection", stop_after_inspection)
        if actionless_mode not in {"auto", "required_tool", "task_progress"}:
            raise ValueError("actionless_mode must be auto|required_tool|task_progress")
        object.__setattr__(self, "actionless_mode", actionless_mode)
        object.__setattr__(self, "ignored_terminal_tool_names", frozenset(ignored_terminal_tool_names))
        object.__setattr__(self, "terminal_reason", terminal_reason)
        object.__setattr__(self, "terminal_message", terminal_message)
        object.__setattr__(self, "recovery_objective", str(recovery_objective or ""))
        object.__setattr__(self, "recovery_next_action", str(recovery_next_action or ""))
        object.__setattr__(self, "recovery_allowed_tool_names", frozenset(recovery_allowed_tool_names))
        object.__setattr__(self, "terminal_check", terminal_check)
        object.__setattr__(self, "checkpoint_tool_calls", max(0, int(checkpoint_tool_calls)))
        object.__setattr__(self, "progress_key", progress_key)

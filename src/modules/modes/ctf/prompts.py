"""Load CTF overlay prompts, layered after the active module's prompts."""

from __future__ import annotations

from pathlib import Path

from modules.modes.ctf.config import FlagConfig, flag_config_block

_PROMPT_FILES = {
    "execution": "execution_prompt.md",
    "hypothesis": "hypothesis_prompt.md",
    "termination_policy": "termination_policy.md",
    "report": "report_prompt.md",
    "report_agent_finding_executive": "report_agent_finding_executive_prompt.md",
}

OVERLAY_ROOT = Path(__file__).resolve().parent


def load_ctf_overlay_prompt(kind: str) -> str:
    """Return one overlay prompt file, or an empty string when unknown or missing."""

    filename = _PROMPT_FILES.get(kind)
    if not filename:
        return ""
    path = OVERLAY_ROOT / "prompts" / filename
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def load_ctf_execution_prompt(flag_config: FlagConfig | None = None) -> str:
    """Return the execution overlay with structured flag constraints rendered in."""

    prompt = load_ctf_overlay_prompt("execution")
    if not prompt:
        return ""
    return prompt.replace("{{ flag_config }}", flag_config_block(flag_config))

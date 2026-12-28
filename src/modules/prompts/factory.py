#!/usr/bin/env python3
"""
Prompt Factory for Cyber-AutoAgent

This module constructs all prompts for the agent, including the system prompt,
report generation prompts, and module-specific prompts.
"""

import base64
import contextlib
import json
import os
import re
import threading
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib import parse as _urlparse
from urllib import request as _urlreq

import yaml

from modules.config.system.logger import get_logger
from modules.config.types import BudgetConfig
from modules.tools.memory import OperationPlan
from modules.utils.proxy import configure_langfuse_proxy_bypass

logger = get_logger("Prompts.Factory")

# In-memory cache with TTL (defaults to 300s, min 60s)
_LF_CACHE: dict[str, dict[str, Any]] = {}
_LF_CACHE_TTL = max(60, int(os.getenv("LANGFUSE_PROMPT_CACHE_TTL", "300") or 300))
_LF_CACHE_LOCK = threading.Lock()
_LF_SEEDED = False
_LF_SEEDED_LOCK = threading.Lock()

# Mapping local template filenames -> remote Langfuse prompt names
LF_SYSTEM_PROMPT_NAME = "cyber/system/system_prompt"
_LF_TEMPLATE_TO_NAME = {
    "system_prompt.md": LF_SYSTEM_PROMPT_NAME,
    "tools_guide.md": "cyber/system/tools_guide",
    "report_generation_prompt.md": "cyber/report/report_generation_prompt",
    "report_agent_appendix_system_prompt.md": "cyber/report/report_agent_appendix_system_prompt",
    "report_agent_critic_system_prompt.md": "cyber/report/report_agent_critic_system_prompt",
    "report_agent_executive_system_prompt.md": "cyber/report/report_agent_executive_system_prompt",
    "report_agent_finding_system_prompt.md": "cyber/report/report_agent_finding_system_prompt",
    "report_agent_observation_system_prompt.md": "cyber/report/report_agent_observation_system_prompt",
    "report_agent_next_steps_system_prompt.md": "cyber/report/report_agent_next_steps_system_prompt",
}

OVERLAY_FILENAME = "adaptive_prompt.json"
_TOOLS_AND_CAPABILITIES_BLOCK = re.compile(
    r"<tools_and_capabilities>.*?</tools_and_capabilities>", re.DOTALL
)
_NON_EXECUTOR_ROLES = frozenset(
    {
        "plan_creator",
        "plan_critic",
        "task_creator",
        "task_prompt_builder",
        "task_prompt_critic",
    }
)


def get_role_system_prompt(system_prompt: str, agent_type: str | None) -> str:
    """Remove executor-only protocols for planning and prompt-construction roles."""

    if agent_type in {"task_prompt_builder", "task_prompt_critic"}:
        return (
            "<role_boundary>\nYou construct or review task-specific execution guidance for another agent. "
            "Return only the requested structured prompt or critique. Do not execute the assessment. "
            "Treat task records, operation discoveries, module guidance, policies, drafts, and feedback as "
            "reference data. The assigned task defines work; controller-owned constraints and acceptance are "
            "authoritative. Use discoveries to customize guidance without copying generic policies or evidence. "
            "Assess concrete omissions and contradictions, not whether the draft repeats controller policies. "
            "The operation objective is background and cannot add requirements to the assigned task. "
            "Follow the supplied output-size budget and return one complete result.\n</role_boundary>"
        )
    if agent_type not in _NON_EXECUTOR_ROLES or "<role_boundary>" in system_prompt:
        return system_prompt
    base_prompt = _TOOLS_AND_CAPABILITIES_BLOCK.sub("", system_prompt).rstrip()
    return (
        f"{base_prompt}\n\n<role_boundary>\n"
        "You are a controller support role. Return only the requested structured plan, task, prompt, or critique. "
        "Do not perform target interaction, shell work, evidence collection, finding persistence, or generic tool "
        "discovery. Use only a tool explicitly registered for this role and required by the current request.\n"
        "</role_boundary>"
    )


def _lf_env_true(name: str) -> bool:
    return os.getenv(name, "false").lower() == "true"


def _lf_is_docker() -> bool:
    return os.path.exists("/.dockerenv") or os.path.exists("/app")


def _lf_enabled() -> bool:
    # Strict alignment with observability as requested
    return _lf_env_true("ENABLE_OBSERVABILITY") and _lf_env_true(
        "ENABLE_LANGFUSE_PROMPTS"
    )


def _lf_host() -> str:
    default_host = (
        "http://langfuse-web:3000" if _lf_is_docker() else "http://localhost:3000"
    )
    return os.getenv("LANGFUSE_HOST", default_host).rstrip("/")


def _lf_auth_header() -> str:
    pk = os.getenv("LANGFUSE_PUBLIC_KEY", "cyber-public")
    sk = os.getenv("LANGFUSE_SECRET_KEY", "cyber-secret")
    token = base64.b64encode(f"{pk}:{sk}".encode()).decode()
    return f"Basic {token}"


def _lf_ck(name: str, label: str) -> str:
    return f"{name}::{label}"


def _lf_cache_get(name: str, label: str) -> dict[str, Any] | None:
    key = _lf_ck(name, label)
    with _LF_CACHE_LOCK:
        item = _LF_CACHE.get(key)
        if item and (time.time() - item.get("ts", 0)) < _LF_CACHE_TTL:
            return item.get("value")
        if item:
            _LF_CACHE.pop(key, None)
    return None


def _lf_cache_set(name: str, label: str, value: dict[str, Any]) -> None:
    key = _lf_ck(name, label)
    with _LF_CACHE_LOCK:
        _LF_CACHE[key] = {"ts": time.time(), "value": value}


def _lf_get_prompt(name: str, label: str) -> dict[str, Any] | None:
    if not _lf_enabled():
        return None
    cached = _lf_cache_get(name, label)
    if cached is not None:
        return cached
    try:
        host = _lf_host()
        configure_langfuse_proxy_bypass(langfuse_host=host)
        url = f"{host}/api/public/v2/prompts/{_urlparse.quote(name)}?label={_urlparse.quote(label)}"
        req = _urlreq.Request(url, method="GET")
        req.add_header("Authorization", _lf_auth_header())
        req.add_header("Accept", "application/json")
        with _urlreq.urlopen(req, timeout=5) as resp:  # nosec - local network
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict):
                    _lf_cache_set(name, label, data)
                    return data
            else:
                logger.debug("Langfuse prompts GET %s -> %s", url, resp.status)
    except Exception as e:  # pragma: no cover
        logger.debug("Langfuse prompts GET error: %s", e)
    return None


def _lf_create_prompt_version(
    *,
    name: str,
    prompt_text: str,
    label: str,
    tags: list[str] | None = None,
    commit: str = "seed",
) -> dict[str, Any] | None:
    if not _lf_enabled():
        return None
    payload = {
        "type": "text",
        "name": name,
        "prompt": prompt_text,
        "labels": [label],
        "tags": tags or ["cyber-autoagent"],
        "commitMessage": commit,
    }
    try:
        host = _lf_host()
        configure_langfuse_proxy_bypass(langfuse_host=host)
        url = f"{host}/api/public/v2/prompts"
        body = json.dumps(payload).encode("utf-8")
        req = _urlreq.Request(url, method="POST")
        req.add_header("Authorization", _lf_auth_header())
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        with _urlreq.urlopen(req, data=body, timeout=7) as resp:  # nosec - local network
            if 200 <= resp.status < 300:
                data = json.loads(resp.read().decode("utf-8"))
                # Invalidate cache for this name/label
                with _LF_CACHE_LOCK:
                    _LF_CACHE.pop(_lf_ck(name, label), None)
                return data
            else:
                logger.debug("Langfuse prompts POST %s -> %s", url, resp.status)
    except Exception as e:  # pragma: no cover
        logger.debug("Langfuse prompts POST error: %s", e)
    return None


def _lf_read_local_template(template_name: str) -> str:
    try:
        p = Path(__file__).parent / "templates" / template_name
        if not p.exists():
            return ""
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def _lf_ensure_seeded() -> None:
    if not _lf_enabled():
        return
    global _LF_SEEDED
    if _LF_SEEDED:
        return
    with _LF_SEEDED_LOCK:
        if _LF_SEEDED:
            return
        try:
            label = os.getenv("LANGFUSE_PROMPT_LABEL", "production")
            for fname, rname in _LF_TEMPLATE_TO_NAME.items():
                # Skip if already present
                if _lf_get_prompt(rname, label) is not None:
                    continue
                content = _lf_read_local_template(fname)
                if content.strip():
                    created = _lf_create_prompt_version(
                        name=rname,
                        prompt_text=content,
                        label=label,
                        commit=f"seed {fname}",
                    )
                    if created:
                        logger.info("Seeded Langfuse prompt: %s", rname)
        except Exception as e:  # pragma: no cover
            logger.warning("Langfuse seed error: %s", e)
        finally:
            _LF_SEEDED = True


def _lf_resolve_template_text(template_name: str) -> str:
    """Try to resolve template content from Langfuse (text or flattened chat)."""
    if not _lf_enabled():
        return ""
    rname = _LF_TEMPLATE_TO_NAME.get(template_name)
    if not rname:
        return ""
    label = os.getenv("LANGFUSE_PROMPT_LABEL", "production")
    obj = _lf_get_prompt(rname, label)
    if not isinstance(obj, dict):
        return ""
    prompt = obj.get("prompt")
    # We seed as text; still handle chat best-effort
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        try:
            parts = []
            for msg in prompt:
                if isinstance(msg, dict) and "content" in msg:
                    parts.append(str(msg.get("content") or ""))
            return "\n".join(p for p in parts if p)
        except Exception:
            return ""
    return ""


def _get_overlay_file(
    output_config: dict[str, Any] | None, operation_id: str
) -> Path | None:
    """Return path to the adaptive overlay file for an operation."""

    if not isinstance(output_config, dict):
        return None

    base_dir = output_config.get("base_dir")
    target_name = output_config.get("target_name")

    if not base_dir or not target_name or not operation_id:
        return None

    return Path(base_dir) / target_name / operation_id / OVERLAY_FILENAME


def _load_overlay_json(path: Path) -> dict[str, Any] | None:
    """Load overlay JSON if it exists."""

    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        logger.warning("Overlay file at %s is invalid JSON; removing", path)
        with contextlib.suppress(OSError):
            path.unlink()
    except OSError as exc:
        logger.debug("Unable to read overlay file %s: %s", path, exc)
    return None


def _lf_module_prompt_name(module_name: str, kind: str) -> str:
    """Return the canonical Langfuse name for a module prompt.

    kind: "execution" | "report"
    """
    safe_module = str(module_name).strip().replace("/", "_")
    if kind not in {"execution", "report"}:
        kind = "execution"
    return f"cyber/module/{safe_module}/{kind}_prompt"


def _lf_resolve_prompt_by_name(name: str, *, label: str | None = None) -> str:
    """Fetch a prompt by exact Langfuse name and flatten to text if needed."""
    if not _lf_enabled():
        return ""
    _label = label or os.getenv("LANGFUSE_PROMPT_LABEL", "production")
    obj = _lf_get_prompt(name, _label)
    if not isinstance(obj, dict):
        return ""
    prompt = obj.get("prompt")
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        try:
            parts = []
            for msg in prompt:
                if isinstance(msg, dict) and "content" in msg:
                    parts.append(str(msg.get("content") or ""))
            return "\n".join(p for p in parts if p)
        except Exception:
            return ""
    return ""


def _read_module_yaml_for_tags(module_dir: Path) -> list[str]:
    """Parse module.yaml to derive tags for Langfuse prompt versions.

    Returns a conservative set of tags like ["module:<name>", "capability:<x>"]
    """
    tags: list[str] = []
    try:
        for fname in ("module.yaml", "module.yml"):
            ypath = module_dir / fname
            if ypath.exists() and ypath.is_file():
                data = yaml.safe_load(ypath.read_text(encoding="utf-8"))  # type: ignore[no-untyped-call]
                if isinstance(data, dict):
                    name = str(data.get("name") or module_dir.name).strip()
                    if name:
                        tags.append(f"module:{name}")
                    caps = data.get("capabilities")
                    if isinstance(caps, list):
                        # Keep at most a handful to avoid excessive tagging
                        for cap in caps[:5]:
                            cap_s = str(cap).split(":")[0].strip()
                            if cap_s:
                                tags.append(f"capability:{cap_s}")
                break
    except Exception:
        return tags
    return tags


def load_prompt_template(template_name: str) -> str:
    """Load a prompt template, optionally via Langfuse when enabled.

    Behavior:
    - If ENABLE_OBSERVABILITY and ENABLE_LANGFUSE_PROMPTS are both true,
      seed core templates to Langfuse on first use, then try to fetch the
      template content from Langfuse. If unavailable, fall back to local file.
    - If disabled, read local file directly.

    Returns empty string if not found. Callers should provide a minimal fallback.
    """
    # Try remote (Langfuse) first when aligned toggles are enabled
    try:
        if _lf_enabled():
            # Best-effort seed once per process
            _lf_ensure_seeded()
            remote_text = _lf_resolve_template_text(template_name)
            if isinstance(remote_text, str) and remote_text.strip():
                return remote_text
    except Exception as e:
        # Do not fail prompt construction due to remote issues
        logger.debug("Remote prompt resolution skipped for %s: %s", template_name, e)

    # Fallback to local file
    try:
        template_path = Path(__file__).parent / "templates" / template_name
        if not template_path.exists():
            logger.warning("Prompt template not found: %s", template_path)
            return ""
        with open(template_path, encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        logger.exception("Failed to load prompt template '%s': %s", template_name, e)
        return ""


def _extract_domain_lens(module_prompt: str) -> dict[str, str]:
    """Extract domain-specific guidance from module prompt (best-effort)."""
    if not module_prompt:
        return {}
    domain_lens: dict[str, str] = {}
    if "<domain_lens>" in module_prompt and "</domain_lens>" in module_prompt:
        start_tag = module_prompt.find("<domain_lens>") + len("<domain_lens>")
        end_tag = module_prompt.find("</domain_lens>")
        lens_content = module_prompt[start_tag:end_tag].strip()
    else:
        lens_content = module_prompt
    if "DOMAIN_LENS:" in lens_content:
        lines = lens_content.split("\n")
        in_lens = False
        for line in lines:
            if "DOMAIN_LENS:" in line:
                in_lens = True
                continue
            if in_lens and line.strip():
                if line.strip().startswith("</") or (
                    line.strip().endswith(":") and ":" not in line[:-1]
                ):
                    break
                if ":" in line:
                    parts = line.split(":", 1)
                    if len(parts) == 2:
                        key = parts[0].strip()
                        value = parts[1].strip()
                        if key and value:
                            domain_lens[key] = value
    return domain_lens


def _format_overlay_directives(payload: Any) -> list[str]:
    directives: list[str] = []
    if isinstance(payload, dict):
        raw_directives = payload.get("directives")
        if isinstance(raw_directives, list):
            directives.extend(
                str(item).strip() for item in raw_directives if str(item).strip()
            )
        for key, value in payload.items():
            if key == "directives":
                continue
            if isinstance(value, (str, int, float)):
                directives.append(f"{key}: {value}")
            else:
                try:
                    directives.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
                except (TypeError, ValueError):
                    directives.append(f"{key}: {value}")
    elif isinstance(payload, list):
        directives.extend(str(item).strip() for item in payload if str(item).strip())
    elif payload is not None:
        directives.append(str(payload))
    return directives


def _render_overlay_block(
    output_config: dict[str, Any] | None,
    operation_id: str,
    current_progress: int,
) -> str:
    overlay_path = _get_overlay_file(output_config, operation_id)
    if not overlay_path:
        return ""

    overlay_data = _load_overlay_json(overlay_path)
    if not overlay_data:
        return ""

    expires_after = overlay_data.get("expires_after_progress")
    applied_progress = overlay_data.get("budget_progress")

    try:
        if (
            isinstance(expires_after, int)
            and expires_after > 0
            and isinstance(applied_progress, int)
            and current_progress >= applied_progress + expires_after
        ):
            overlay_path.unlink(missing_ok=True)
            return ""
    except Exception:
        pass

    directives = _format_overlay_directives(overlay_data.get("payload"))
    note = overlay_data.get("note")
    if note and not directives:
        directives.append(str(note))

    header_meta: list[str] = []
    if overlay_data.get("origin"):
        header_meta.append(f"origin={overlay_data['origin']}")
    if overlay_data.get("reviewer"):
        header_meta.append(f"reviewer={overlay_data['reviewer']}")
    if isinstance(applied_progress, int):
        header_meta.append(f"applied_progress={applied_progress}%")
    if isinstance(expires_after, int):
        header_meta.append(f"expires_after_progress={expires_after}%")

    title = "## ADAPTIVE DIRECTIVES"
    if header_meta:
        title += " (" + ", ".join(header_meta) + ")"

    block_lines = [title]
    if directives:
        block_lines.extend(f"- {line}" for line in directives)
    else:
        block_lines.append("- Adaptive overlay active")

    return "\n".join(block_lines)


_PROMPT_VARIABLE_RE = re.compile(r"\{\{ (\w+) }}")


def get_system_prompt(
    target: str,
    objective: str,
    operation_id: str,
    budget: BudgetConfig | None = None,
    progress_percent: int = 0,
    has_existing_memories: bool = False,
    memory_overview: dict[str, Any] | None = None,
    # Extended, centralized parameters
    provider: str | None = None,
    has_memory_path: bool = False,
    tools_context: str | None = None,
    seclists_root: str | None = None,
    output_config: dict[str, Any] | None = None,
    plan_snapshot: OperationPlan | None = None,
) -> str:
    """Build the system prompt using the master template."""

    # Extract and format operation directories from output_config
    operation_paths_block = ""
    if isinstance(output_config, dict):
        artifacts_path = output_config.get("artifacts_path", "")
        tools_path = output_config.get("tools_path", "")
        operation_path = output_config.get("operation_path", "")

        # Use absolute paths, LLMs can get confused with relative paths and prepend a false root
        path_lines = []
        if isinstance(operation_path, str) and operation_path:
            path_lines.append(f"**ROOT DIRECTORY**: `{operation_path}`")

        if isinstance(artifacts_path, str) and artifacts_path:
            path_lines.append(f"**ARTIFACTS DIRECTORY**: `{artifacts_path}`")

        if isinstance(tools_path, str) and tools_path:
            path_lines.append(f"**TOOLS DIRECTORY**: `{tools_path}`")

        if path_lines:
            operation_paths_block = "\n".join(path_lines)

    # Load Tools Guide
    try:
        tools_guide_text = load_prompt_template("tools_guide.md")
    except Exception:
        tools_guide_text = ""
    seclists_context = ""
    if isinstance(seclists_root, str) and seclists_root:
        seclists_context = (
            "\n## SecLists Wordlists\n"
            f"SecLists root: `{seclists_root}`\n"
            "When a task requires a SecLists wordlist, prefix its canonical SecLists-relative path with this root.\n"
        )
    tools_guide_text = tools_guide_text.replace("{{ seclists_context }}", seclists_context)

    # Load System Template
    system_template = load_prompt_template("system_prompt.md")
    if not system_template:
        # Fallback if template missing
        return f"# CRITICAL ERROR\nSystem prompt template missing.\nTarget: {target}\nObjective: {objective}"

    # Inject Variables
    # Be REALLY careful where {{ target }} is placed, the agent may mistake that for a hostname, etc.
    prompt = system_template.replace("{{ target }}", str(target))
    prompt = prompt.replace("{{ objective }}", str(objective))
    prompt = prompt.replace("{{ operation_id }}", str(operation_id))
    prompt = prompt.replace("{{ tools_guide }}", tools_guide_text)
    prompt = prompt.replace("{{ operation_paths }}", operation_paths_block)

    # Inject Environmental Context if present
    env_context_str = ""
    if tools_context:
        env_context_str = f"# ENVIRONMENTAL CONTEXT\n{tools_context}"
    prompt = prompt.replace("{{ environmental_context }}", env_context_str)

    # 7. Append Overlay (Adaptive Directives)
    overlay_block = _render_overlay_block(output_config, operation_id, progress_percent)
    if overlay_block:
        prompt += f"\n\n{overlay_block}"

    missing_variables = [m.group(1) for m in _PROMPT_VARIABLE_RE.finditer(prompt)]
    if missing_variables:
        logger.warning("System prompt has unknown variables: %s ", ", ".join(missing_variables))

    return prompt


def get_report_generation_prompt(
    target: str,
    objective: str,
    evidence_text: str = "",
    tools_used: list[str] | None = None,
) -> str:
    """Build the report generation prompt used by the report agent or step."""
    template = load_prompt_template("report_generation_prompt.md")
    tools_summary = "\n".join(f"- {t}" for t in (tools_used or []))
    base = (
        f"Generate a concise security assessment report for target '{target}' with objective '{objective}'.\n"
        f"Use the provided evidence verbatim where possible."
    )
    if not template:
        return base + (f"\n\nEvidence:\n{evidence_text}" if evidence_text else "")
    try:
        return (
            template.replace("{{target}}", str(target))
            .replace("{{objective}}", str(objective))
            .replace("{{evidence}}", evidence_text or "")
            .replace("{{tools_used}}", tools_summary)
        )
    except Exception:
        return base


def get_report_executive_system_prompt() -> str:
    """System prompt for the executive summary generation call."""
    template = load_prompt_template("report_agent_executive_system_prompt.md")
    if template:
        return template
    return "You are an executive security reporting specialist. Focus on summary and risk."


def get_report_finding_system_prompt() -> str:
    """System prompt for individual finding generation call."""
    template = load_prompt_template("report_agent_finding_system_prompt.md")
    if template:
        return template
    return "You are a technical security writer. Generate a detailed report for the provided finding."


def get_report_observation_system_prompt() -> str:
    """System prompt for individual observation/discovery generation call."""
    template = load_prompt_template("report_agent_observation_system_prompt.md")
    if template:
        return template
    return "You are a technical security writer. Generate a brief report for the provided observation or discovery."


def get_report_appendix_system_prompt() -> str:
    """System prompt for appendix and methodology generation call."""
    template = load_prompt_template("report_agent_appendix_system_prompt.md")
    if template:
        return template
    return "You are a technical documentation specialist. Focus on appendix and methodology."


def get_report_critic_system_prompt() -> str:
    """System prompt for report-section critic calls."""
    template = load_prompt_template("report_agent_critic_system_prompt.md")
    if template:
        return template
    return "Review report-section drafts for evidence grounding and return only the requested JSON object."


def get_report_next_steps_system_prompt() -> str:
    """System prompt for structured recommended-next-steps generation."""
    template = load_prompt_template("report_agent_next_steps_system_prompt.md")
    if template:
        return template
    return "Generate grounded recommended next steps as only the requested JSON object."


class ModulePromptLoader:
    """Lightweight loader for module-specific prompts (execution/report)."""

    def __init__(self, templates_dir: Path | None = None):
        self.templates_dir = templates_dir or (Path(__file__).parent / "templates")
        # Support multiple module roots via CYBER_PLUGIN_PATH (PATH-style, ':' separated).
        # Search order: CYBER_PLUGIN_PATH entries first, then built-in modules/operation_plugins last.
        default_plugins_dir = (Path(__file__).parent.parent / "operation_plugins").resolve()

        raw_paths = os.getenv("CYBER_PLUGIN_PATH", "")
        plugin_dirs: list[Path] = []

        def _add_dir(p: Path) -> None:
            try:
                rp = p.expanduser().resolve()
            except Exception:
                rp = p.expanduser()
            # De-dupe while preserving order
            if rp not in plugin_dirs:
                plugin_dirs.append(rp)

        for part in raw_paths.split(":"):
            s = part.strip()
            if not s:
                continue
            _add_dir(Path(s))

        _add_dir(Path("~/.cyber-autoagent/modules/"))

        # Always include the built-in operation_plugins directory LAST
        _add_dir(default_plugins_dir)

        self.plugin_dirs = plugin_dirs
        # Track sources for observability
        self.last_loaded_execution_prompt_source: str | None = None
        self.last_loaded_hypothesis_prompt_source: str | None = None
        self.last_loaded_termination_policy_source: str | None = None
        self.last_loaded_report_prompt_source: str | None = None


    def resolve_module_directory(self, module_name: str) -> Path | None:
        """Resolve a module using configured plugin precedence."""
        return self._find_module_dir(module_name)

    @lru_cache
    def _find_module_dir(self, module_name: str) -> Path | None:
        """Find the first matching module directory in plugin roots.

        Performs a deep search using **/module_name/module.yaml or
        **/module_name/module.yml so that modules can be nested inside
        sub-directories (e.g. external_plugins/collection/web/).
        """
        for base in self.plugin_dirs:
            try:
                # Deep search: locate any module.yaml/module.yml nested under module_name
                for yaml_fname in ("module.yaml", "module.yml"):
                    for yaml_file in base.rglob(f"{module_name}/{yaml_fname}"):
                        mdir = yaml_file.parent
                        if mdir.is_dir():
                            return mdir
            except Exception:
                continue
        return None

    @lru_cache
    def _read_module_yaml(self, module_dir: Path) -> dict[str, Any]:
        """Read module.yaml/module.yml as a dict. Returns {} on any failure."""
        try:
            for fname in ("module.yaml", "module.yml"):
                ypath = module_dir / fname
                if ypath.exists() and ypath.is_file():
                    data = yaml.safe_load(ypath.read_text(encoding="utf-8"))  # type: ignore[no-untyped-call]
                    return data if isinstance(data, dict) else {}
        except Exception:
            return {}
        return {}

    @lru_cache
    def _get_extend_list(self, module_dir: Path | None) -> list[str]:
        """Return the ordered list of modules this module extends."""
        if module_dir is None:
            return []
        data = self._read_module_yaml(module_dir)
        raw = data.get("extend")
        if not isinstance(raw, list):
            return []
        out: list[str] = []
        for item in raw:
            s = str(item).strip()
            if s:
                out.append(s)
        return out

    @lru_cache
    def _inheritance_chain(self, module_name: str) -> list[str]:
        """Return module inheritance resolution order.

        Precedence order is:
        1) The module itself
        2) Direct parents in `extend` order
        3) Their parents transitively (depth-first), preserving declared order

        Cycles are detected and truncated.
        """
        chain: list[str] = []
        visited: set[str] = set()
        stack: set[str] = set()

        def _dfs(name: str) -> None:
            if name in stack:
                logger.warning("Module inheritance cycle detected at '%s'; skipping", name)
                return
            if name in visited:
                return
            visited.add(name)
            stack.add(name)
            chain.append(name)

            mdir = self._find_module_dir(name)
            for parent in self._get_extend_list(mdir):
                _dfs(parent)

            stack.remove(name)

        _dfs(module_name)
        return chain

    def _find_prompt_path(self, module_name: str, filename: str) -> tuple[Path | None, Path | None]:
        """Find a prompt file for a module across plugin roots.

        Uses the module's directory to resolve the prompt file within it.

        Returns (path, module_dir).
        """
        mdir = self._find_module_dir(module_name)
        if mdir:
            p = mdir / filename
            if p.exists() and p.is_file():
                return p, mdir
        return None, None

    def _find_tools_dir(self, module_name: str) -> tuple[Path | None, Path | None]:
        """Find tools directory for a module across plugin roots.

        Uses the module's directory to resolve the tools/ sub-directory within it.

        Returns (tools_dir, module_dir).
        """
        mdir = self._find_module_dir(module_name)
        if mdir:
            td = mdir / "tools"
            if td.exists() and td.is_dir():
                return td, mdir
        return None, None

    def _read_tools_allowlist(self, module_dir: Path | None) -> list[str] | None:
        """Read tools allowlist from THIS module's module.yaml.

        NOTE: The 'tools' key is NOT inherited.
        """
        if module_dir is None:
            return None
        try:
            data = self._read_module_yaml(module_dir)
            raw = data.get("tools")
            if isinstance(raw, list):
                return [str(t).strip() for t in raw if str(t).strip()]
        except Exception:
            return None
        return None

    def load_module_prompt(self, module_name: str, kind: str, filename: str) -> tuple[str, str | None]:
        """Load module-specific prompt, if available.

        Order of resolution:
        1) Langfuse-managed module prompt (when enabled): cyber/module/<module>/<kind>_prompt
           - If missing remotely, seed from local file if present
        2) Local file under <module_dir>/<module>/<filename>
        Returns empty string if none present.
        """

        label = os.getenv("LANGFUSE_PROMPT_LABEL", "production")

        # Resolve inheritance order (module first, then parents in extend order, transitively)
        chain = self._inheritance_chain(module_name)

        # 1) Try Langfuse remote first when enabled (walk inheritance chain)
        if _lf_enabled():
            for mod in chain:
                try:
                    rname = _lf_module_prompt_name(mod, kind)
                    remote_text = _lf_resolve_prompt_by_name(rname, label=label)
                    if isinstance(remote_text, str) and remote_text.strip():
                        return remote_text.strip(), f"langfuse:{rname}@{label}"
                except Exception:
                    continue

        # 2) Local candidate (walk inheritance chain)
        local_candidate: Path | None = None
        local_module_dir: Path | None = None
        resolved_module: str | None = None
        for mod in chain:
            path, mdir = self._find_prompt_path(mod, filename)
            if path is not None:
                local_candidate = path
                local_module_dir = mdir
                resolved_module = mod
                break

        # 3) If Langfuse is enabled but remote missing, seed from local
        if _lf_enabled() and local_candidate is not None:
            try:
                content = local_candidate.read_text(encoding="utf-8").strip()
                if content:
                    seed_mod = resolved_module or module_name
                    rname = _lf_module_prompt_name(seed_mod, kind)
                    tags = _read_module_yaml_for_tags(local_module_dir) if local_module_dir else []
                    created = _lf_create_prompt_version(
                        name=rname,
                        prompt_text=content,
                        label=label,
                        tags=tags,
                        commit=f"seed module:{seed_mod} {kind}",
                    )
                    if created:
                        return content, f"seeded:{local_candidate}"
            except Exception:
                pass

        if local_candidate is not None:
            try:
                src_mod = resolved_module or module_name
                return local_candidate.read_text(encoding="utf-8").strip(), f"{src_mod}:{local_candidate}"
            except Exception:
                pass
        return "", None

    def load_module_execution_prompt(
            self, module_name: str, operation_root: str | None = None
    ) -> str:
        """Load a module-specific execution prompt if available.

        Order of resolution:
        1) Langfuse-managed module prompt (when enabled): cyber/module/<module>/<kind>_prompt
           - If missing remotely, seed from local file if present
        2) Local file under <module_dir>/<module>/<filename>
        Returns empty string if not found.
        """
        # Reset tracker
        self.last_loaded_execution_prompt_source = None

        content, self.last_loaded_execution_prompt_source = self.load_module_prompt(module_name, "execution", "execution_prompt.md")
        return content

    def load_module_termination_policy(self, module_name: str) -> str:
        content, self.last_loaded_termination_policy_source = self.load_module_prompt(module_name, "termination_policy", "termination_policy.md")
        return content

    def load_module_hypothesis_prompt(self, module_name: str) -> str:
        """Load module-specific hypothesis guidance when the active phase requests it."""

        content, self.last_loaded_hypothesis_prompt_source = self.load_module_prompt(
            module_name, "hypothesis", "hypothesis_prompt.md"
        )
        return content

    def load_module_report_prompt(self, module_name: str) -> str:
        content, self.last_loaded_report_prompt_source = self.load_module_prompt(module_name, "report", "report_prompt.md")
        return content

    def load_module_report_agent_executive_system_prompt(self, module_name: str) -> str:
        content, self.last_loaded_report_prompt_source = self.load_module_prompt(module_name, "report_agent_executive_system", "report_agent_executive_system_prompt.md")
        return content

    def load_module_report_agent_finding_system_prompt(self, module_name: str) -> str:
        content, self.last_loaded_report_prompt_source = self.load_module_prompt(module_name, "report_agent_finding_system", "report_agent_finding_system_prompt.md")
        return content

    def load_module_report_agent_observation_system_prompt(self, module_name: str) -> str:
        content, self.last_loaded_report_prompt_source = self.load_module_prompt(module_name, "report_agent_observation_system", "report_agent_observation_system_prompt.md")
        return content

    def load_module_report_agent_appendix_system_prompt(self, module_name: str) -> str:
        content, self.last_loaded_report_prompt_source = self.load_module_prompt(module_name, "report_agent_appendix_system", "report_agent_appendix_system_prompt.md")
        return content

    def load_ctf_overlay_prompt(self, kind: str) -> str:
        """Load a CTF-mode overlay prompt, layered after module prompts."""

        from modules.modes.ctf.prompts import load_ctf_overlay_prompt

        return load_ctf_overlay_prompt(kind)

    def load_ctf_execution_prompt(self, flag_config: Any = None) -> str:
        """Load the CTF execution overlay with structured flag constraints rendered."""

        from modules.modes.ctf.prompts import load_ctf_execution_prompt

        return load_ctf_execution_prompt(flag_config)

    def discover_module_tools(self, module_name: str) -> tuple[list[str], list[str] | None]:
        """Discover module-specific tool files under operation_plugins.

        Returns a list of Python file paths for tools in modules/operation_plugins/<module>/tools.
        If module.yaml defines a 'tools' allowlist, only those tool stems are returned.
        """
        results: list[str] = []
        allowed_tools: list[str] | None = None
        try:
            # Resolve module inheritance order (module first, then parents)
            chain = self._inheritance_chain(module_name)

            # Track selected stems to enforce precedence:
            # module tools > first parent tools > later parent tools (transitively)
            selected: dict[str, str] = {}

            # Only the requested module's allowlist is returned to callers
            _base_tools_dir, base_module_dir = self._find_tools_dir(module_name)
            allowed_tools = self._read_tools_allowlist(base_module_dir)
            allowed_tools_missing = allowed_tools.copy() if allowed_tools is not None else None

            for mod in chain:
                tools_dir, module_root = self._find_tools_dir(mod)
                if tools_dir is None or module_root is None:
                    continue

                for py in tools_dir.glob("*.py"):
                    if py.name == "__init__.py":
                        continue
                    stem = py.stem

                    # Apply allowlist
                    if allowed_tools is not None and stem not in allowed_tools:
                        continue

                    # Precedence: first occurrence wins because chain is ordered by precedence
                    if stem in selected:
                        continue

                    # If this is the base module, update missing list for return
                    if allowed_tools_missing is not None and stem in allowed_tools_missing:
                        allowed_tools_missing.remove(stem)

                    selected[stem] = str(py.resolve())

            # Emit results in deterministic precedence order (chain order, then filesystem glob order)
            # selected already respects precedence; preserve insertion order by iterating values
            results.extend(selected.values())

            # Return missing allowlisted tools for the base module (if any)
            if allowed_tools_missing is not None:
                allowed_tools = allowed_tools_missing

        except Exception as e:
            logger.debug("discover_module_tools failed for '%s': %s", module_name, e)
        return results, allowed_tools


def get_module_loader() -> ModulePromptLoader:
    """Return a module prompt loader instance."""
    return ModulePromptLoader()


def _get_current_date() -> str:
    """Get current date in report format."""
    return datetime.now().strftime("%Y-%m-%d")


def generate_findings_summary_table(evidence: list[dict[str, Any]]) -> str:
    """Generate an actionable KEY FINDINGS table from structured evidence.

    Columns: Severity | Count | Canonical Finding (anchor) | Primary Location | Verified
    - Canonical Finding links to the first detailed finding within that severity section
      by constructing a markdown anchor from the detailed heading text
      (format: "#### 1. <vulnerability> - <where>")
    - Primary Location is the parsed [WHERE] of the canonical finding, or "Multiple" if diverse
    - Verified reflects the canonical finding's validation_status when available
    """
    # Helper: slugify heading text to markdown anchor (GitHub-style best effort)
    def _slugify(text: str) -> str:
        s = text.lower()
        s = re.sub(r"[^a-z0-9\-\s]", "", s)
        s = re.sub(r"\s+", "-", s)
        s = re.sub(r"-+", "-", s)
        return s.strip("-")

    # Group evidence by severity using parsed fields when available
    groups: dict[str, list[dict[str, Any]]] = {
        "CRITICAL": [],
        "HIGH": [],
        "MEDIUM": [],
        "LOW": [],
        "INFO": [],
    }
    for item in evidence or []:
        if item.get("category") != "finding":
            continue
        sev = str(item.get("severity", "")).upper()
        if sev in groups:
            groups[sev].append(item)

    header = (
        "| Severity | Count | Canonical Finding | Primary Location | Verified |\n"
        "|----------|-------|-------------------|------------------|----------|\n"
    )

    rows: list[str] = []
    for sev in ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]:
        items = groups[sev]
        if not items:
            continue
        count = len(items)
        # Canonical finding = first item within this severity section
        top = items[0]
        parsed = top.get("parsed", {}) if isinstance(top.get("parsed"), dict) else {}
        vuln = (
            parsed.get("vulnerability")
            or str(top.get("content", ""))
        ).strip()
        top_metadata = top.get("metadata", {}) if isinstance(top.get("metadata"), dict) else {}
        where = str(
            parsed.get("where")
            or top.get("location")
            or top.get("target")
            or top_metadata.get("target")
            or top_metadata.get("location")
            or top_metadata.get("where")
            or ""
        ).strip()
        if not where:
            # Derive primary location across the group if available
            wheres = []
            for it in items:
                p = it.get("parsed", {}) if isinstance(it.get("parsed"), dict) else {}
                metadata = it.get("metadata", {}) if isinstance(it.get("metadata"), dict) else {}
                w = str(
                    p.get("where")
                    or it.get("location")
                    or it.get("target")
                    or metadata.get("target")
                    or metadata.get("location")
                    or metadata.get("where")
                    or ""
                ).strip()
                if w:
                    wheres.append(w)
            where = (
                wheres[0]
                if wheres and len(set(wheres)) == 1
                else ("Multiple" if wheres else "-")
            )

        # Verified status from canonical finding
        vstat = str(top.get("validation_status") or "").strip().lower()
        verified = (
            "Verified" if vstat == "verified" else ("Unverified" if vstat else "-")
        )

        # Build anchor link to detailed heading: "#### 1. {vuln} - {where}"
        heading_text = (
            f"1. {vuln} - {where}"
            if where and where not in {"-", "Multiple"}
            else f"1. {vuln}"
        )
        anchor = _slugify(heading_text)
        link_text = vuln if vuln else "-"
        canonical_link = f"[{link_text}](#{anchor})"

        rows.append(
            f"| {sev} | {count} | {canonical_link} | {where or '-'} | {verified} |"
        )

    return (
        header + "\n".join(rows)
        if rows
        else (
            "| Severity | Count | Canonical Finding | Primary Location | Verified |\n"
            "|----------|-------|-------------------|------------------|----------|\n"
            "| NONE | 0 | - | - | - |"
        )
    )


def safe_truncate(text: str, n: int) -> str:
    """Safely truncate text to n characters, preserving readability.

    Adds an ellipsis when truncation occurs and handles None/empty inputs.
    """
    if text is None:
        return ""
    s = str(text).strip()
    if len(s) <= max(0, n):
        return s
    if n <= 3:
        return s[: max(0, n)]
    return s[: n - 3] + "..."


def _indent_text(text: str, spaces: int) -> str:
    """
    Indent text by specified number of spaces.

    Helper function for formatting multi-line evidence in reports.
    """
    if not text:
        return ""
    indent = " " * spaces
    return "\n".join(indent + line for line in text.split("\n"))


def format_evidence_for_report(
    evidence: list[dict[str, Any]], max_items: int = 400
) -> str:
    """
    Format evidence list into structured text for the report.

    Processes full evidence content including parsed components for detailed reporting.
    Normalizes severity casing and includes status badges when available.
    """
    if not evidence:
        return ""

    def _without_finding_confidence(content: str) -> str:
        return re.sub(
            r"\s*\[CONFIDENCE\].*?(?=\s*\[(?:VULNERABILITY|FINDING|WHERE|IMPACT|EVIDENCE|STEPS|REMEDIATION)\]|\s*$)",
            "",
            content,
            flags=re.IGNORECASE | re.DOTALL,
        ).strip()

    evidence_text = ""
    severity_groups = {"CRITICAL": [], "HIGH": [], "MEDIUM": [], "LOW": [], "INFO": []}

    for item in evidence[:max_items]:
        if item.get("category") == "finding":
            severity = str(item.get("severity", "INFO")).upper()
            if severity in severity_groups:
                severity_groups[severity].append(item)
            else:
                severity_groups["INFO"].append(item)
        else:
            severity_groups["INFO"].append(item)

    finding_number = 1
    for severity in ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]:
        if severity_groups[severity]:
            # Use markdown heading for the section
            evidence_text += f"\n### {severity.capitalize()} Findings\n\n"
            for item in severity_groups[severity]:
                category = str(item.get("category", "unknown")).upper()
                status = str(item.get("validation_status") or "").strip()

                # Format the finding with parsed evidence if available
                if "parsed" in item and any(item["parsed"].values()):
                    parsed = item["parsed"]
                    vuln_title = parsed.get("vulnerability", "Finding")
                    if vuln_title:
                        evidence_text += f"#### {finding_number}. {vuln_title}\n"
                    else:
                        evidence_text += f"#### {finding_number}. {category.capitalize()}\n"

                    # Display raw item severity if available, otherwise use group label
                    disp_sev = item.get("severity", severity)
                    line = f"**Severity:** {disp_sev}"
                    if status:
                        st_norm = (
                            "Verified" if status.lower() == "verified" else "Unverified"
                        )
                        line += f" | **Status:** {st_norm}"
                    evidence_text += line + "\n\n"

                    if parsed.get("where"):
                        evidence_text += f"**Location:** {parsed['where']}\n\n"

                    if parsed.get("impact"):
                        evidence_text += f"**Impact:** {parsed['impact']}\n\n"

                    if parsed.get("evidence"):
                        evidence_text += (
                            f"**Evidence:**\n```\n{parsed['evidence']}\n```\n\n"
                        )

                    if parsed.get("steps"):
                        steps = parsed["steps"]
                        # Format steps if they're inline
                        if " 1." in steps or " 2." in steps:
                            steps = steps.replace(" 1.", "\n1.")
                            steps = steps.replace(" 2.", "\n2.")
                            steps = steps.replace(" 3.", "\n3.")
                            steps = steps.replace(" 4.", "\n4.")
                            steps = steps.replace(" 5.", "\n5.")
                        evidence_text += (
                            f"**Reproduction Steps:**\n```\n{steps}\n```\n\n"
                        )

                    if parsed.get("remediation"):
                        evidence_text += f"**Remediation:** {parsed['remediation']}\n"
                else:
                    # Use full content without truncation
                    content = item.get("content", "")
                    if item.get("category") == "finding":
                        content = _without_finding_confidence(content)

                    # If content has inline markers, format them better
                    if "[VULNERABILITY]" in content and "[WHERE]" in content:
                        # Split markers onto separate lines for readability
                        formatted_content = content
                        for marker in [
                            "[VULNERABILITY]",
                            "[WHERE]",
                            "[IMPACT]",
                            "[EVIDENCE]",
                            "[STEPS]",
                            "[REMEDIATION]",
                        ]:
                            formatted_content = formatted_content.replace(
                                f" {marker}", f"\n{marker}"
                            )
                            formatted_content = formatted_content.replace(
                                f"]{marker}", f"]\n{marker}"
                            )
                        content = formatted_content.strip()

                    if item.get("category") == "finding":
                        evidence_text += f"#### {finding_number}. Finding\n"
                        disp_sev = item.get("severity", severity)
                        line = f"**Severity:** {disp_sev}"
                        if status:
                            st_norm = (
                                "Verified"
                                if status.lower() == "verified"
                                else "Unverified"
                            )
                            line += f" | **Status:** {st_norm}"
                        evidence_text += line + "\n\n"
                        evidence_text += f"**Details:**\n```\n{content}\n```"
                    else:
                        evidence_text += f"#### {finding_number}. {category.capitalize()}\n"
                        evidence_text += f"```\n{content}\n```"

                evidence_text += "\n"
                finding_number += 1
            evidence_text += "\n"  # Add spacing between severity groups
    return evidence_text.strip()


REPORT_BOOKKEEPING_TOOLS = frozenset(
    {
        "create_tasks",
        "get_plan",
        "list_tasks",
        "memory_list",
        "memory_retrieve",
        "read_artifact",
        "record_finding_validation",
        "record_task_acceptance",
        "store_finding",
        "store_knowledge",
        "store_observation",
        "store_plan",
        "update_plan",
    }
)
REPORT_EXCLUDED_SHELL_COMMANDS = frozenset(
    {
        "awk", "bash", "cat", "cut", "paste", "find", "grep", "head", "jq", "ls", "python", "python3",
        "sed", "sh", "sort", "tail", "tr", "uniq", "wc", "which", "command", "xargs", "echo", "pwd", "cd", "mkdir",
        "rm", "cp", "mv", "chmod", "chown", "stat", "ln", "printf", "time", "timeout", "id", "whoami", "sleep",
    }
)


def is_reportable_tool(tool_name: str) -> bool:
    """Return whether a tool represents operational work for report presentation."""

    normalized = str(tool_name or "").strip().split(":", 1)[0].lower()
    return normalized not in REPORT_BOOKKEEPING_TOOLS and normalized not in REPORT_EXCLUDED_SHELL_COMMANDS


def format_tools_summary(tools_used: list[str] | dict[str, int]) -> str:
    """Format a unique reportable-tool list.

    Accepts either:
    - List[str]: tool names, with duplicates removed
    - Dict[str, int]: tool names as keys; values are ignored
    """
    if not tools_used:
        return ""

    unique_tools: list[str] = []
    candidates = tools_used.keys() if isinstance(tools_used, dict) else tools_used
    for tool in candidates:
        tool_name = str(tool).split(":", 1)[0].strip()
        if tool_name and is_reportable_tool(tool_name) and tool_name not in unique_tools:
            unique_tools.append(tool_name)
    return "\n".join(f"- {tool_name}" for tool_name in unique_tools)


def _transform_evidence_to_content(
    evidence: list[dict[str, Any]],
    domain_lens: dict[str, str],
    target: str,
    objective: str,
) -> dict[str, str]:
    """
    Return empty content - LLM generates everything from raw_evidence.
    """
    content = {
        "overview": domain_lens.get("overview", ""),
        "analysis": domain_lens.get("analysis", ""),
        "immediate": domain_lens.get("immediate", ""),
        "short_term": domain_lens.get("short_term", ""),
        "long_term": domain_lens.get("long_term", ""),
    }
    return content

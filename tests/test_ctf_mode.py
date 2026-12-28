import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmark_harness"))

from run_xbow_benchmark import braced_flag_format, ctf_agent_args

from modules.modes.ctf.config import (
    FlagConfig,
    flag_config_block,
    flag_config_from_env,
    parse_flag_length_env,
    resolve_ctf_mode,
    validate_flag_format,
    validate_flag_length,
)
from modules.modes.ctf.prompts import load_ctf_execution_prompt, load_ctf_overlay_prompt
from modules.prompts.factory import ModulePromptLoader
from modules.tools.memory import SQLiteApplicationStore


def test_validate_flag_format_and_length():
    assert validate_flag_format(r"ZZ-\d+") == r"ZZ-\d+"
    assert validate_flag_format(None) is None
    assert validate_flag_length(42) == 42
    assert validate_flag_length(None) is None
    with pytest.raises(ValueError, match="--flag-format"):
        validate_flag_format("([invalid")
    with pytest.raises(ValueError, match="--flag-length"):
        validate_flag_length(0)
    with pytest.raises(ValueError, match="--flag-length"):
        validate_flag_length(True)
    with pytest.raises(ValueError, match="CYBER_FLAG_LENGTH"):
        parse_flag_length_env("not-a-number")


def test_resolve_ctf_mode_precedence():
    assert resolve_ctf_mode(True, environ={"CYBER_CTF": "false"}) is True
    assert resolve_ctf_mode(False, environ={"CYBER_CTF": "true"}) is False
    assert resolve_ctf_mode(None, environ={"CYBER_CTF": "yes"}) is True
    assert resolve_ctf_mode(None, environ={}) is False
    # Present-but-empty values (Docker Compose `${VAR:-}` forwarding) are unset.
    assert resolve_ctf_mode(None, environ={"CYBER_CTF": ""}) is False
    assert resolve_ctf_mode(None, environ={"CYBER_CTF": "   "}) is False


def test_flag_config_from_env_and_block():
    config = flag_config_from_env({"CYBER_CTF": "1", "CYBER_FLAG_FORMAT": r"ZZ-\d+", "CYBER_FLAG_LENGTH": "6"})
    assert config == FlagConfig(ctf_mode=True, flag_format=r"ZZ-\d+", flag_length=6)
    assert config.to_constraints() == {"flag_format": r"ZZ-\d+", "exact_length": 6}
    block = flag_config_block(config)
    assert "ZZ-\\d+" in block or r"ZZ-\d+" in block
    assert "exact flag length: 6" in block
    assert "braced" in flag_config_block(FlagConfig())


def test_operation_ctf_config_persistence(tmp_path):
    store = SQLiteApplicationStore(str(tmp_path / "cyber_autoagent.db"), "target")
    assert store.get_operation_ctf_config("OP_1") is None
    store.set_operation_ctf_config("OP_1", ctf_mode=True, flag_format=r"ZZ-\d+", flag_length=6)
    assert store.get_operation_ctf_config("OP_1") == {
        "ctf_mode": True, "flag_format": r"ZZ-\d+", "flag_length": 6,
    }
    store.set_operation_ctf_config("OP_1", ctf_mode=False, flag_format=None, flag_length=None)
    assert store.get_operation_ctf_config("OP_1")["ctf_mode"] is False


def test_overlay_prompts_layer_and_render_flag_config():
    loader = ModulePromptLoader()
    assert loader.load_ctf_overlay_prompt("termination_policy") == load_ctf_overlay_prompt("termination_policy")
    assert loader.load_ctf_overlay_prompt("unknown") == ""
    execution = load_ctf_execution_prompt(FlagConfig(ctf_mode=True, flag_format=r"ZZ-\d+", flag_length=6))
    assert "CTF MODE OVERLAY" in execution
    assert "{{ flag_config }}" not in execution
    assert "discover_flag_candidates" in execution


def test_ctf_overlay_missing_file_and_empty_execution_prompt(monkeypatch):
    import modules.modes.ctf.prompts as prompts_module

    monkeypatch.setattr(prompts_module, "load_ctf_overlay_prompt", lambda kind: "")
    assert prompts_module.load_ctf_execution_prompt(FlagConfig()) == ""

    from pathlib import Path

    with patch.object(Path, "read_text", side_effect=OSError("missing")):
        assert prompts_module.load_ctf_overlay_prompt("execution") == ""


def test_report_status_block_redacts_flag_values():
    from modules.handlers.report_generator import _ctf_flag_status_block

    store = MagicMock()
    store.list_objective_candidates.return_value = [{
        "candidate_uid": "cand-1",
        "resolution": "confirmed",
        "validation_data": {"outcome": "confirmed", "confidence": 95},
        "candidate_data": {"candidate_value": "ZZ-SECRET"},
    }]
    with patch("modules.tools.memory._get_database_store", return_value=store):
        block = _ctf_flag_status_block("OP_1")
    assert "cand-1" in block and "confirmed" in block
    assert "ZZ-SECRET" not in block
    assert "redacted" in block


def test_xbow_runner_ctf_args():
    assert ctf_agent_args("a" * 64) == ["--ctf"]
    assert ctf_agent_args("FLAG{secret}") == ["--ctf", "--flag-format", r"FLAG\{[^{}\r\n]+\}"]
    assert braced_flag_format("no-braces") is None
    assert "FLAG{secret}" not in str(ctf_agent_args("FLAG{secret}"))

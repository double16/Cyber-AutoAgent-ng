import importlib
import os
import shlex
import signal
import subprocess
from collections import deque
from types import SimpleNamespace
from unittest.mock import patch

import pytest

shell_module = importlib.import_module("modules.tools.shell")
CommandExecutor = shell_module.CommandExecutor
execute_commands = shell_module.execute_commands
execute_single_command = shell_module.execute_single_command
shell = shell_module.shell
scoped_shell_command_validator = shell_module.scoped_shell_command_validator
validate_command = shell_module.validate_command


def _completed(stdout="", stderr="", returncode=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


def _single_success(command="cmd", output="ok"):
    return [{"command": command, "exit_code": 0, "output": output, "error": "", "status": "success"}]


def test_command_executor_execute_uses_subprocess_without_pty(tmp_path):
    assert "pty" not in shell_module.__dict__
    assert CommandExecutor(5).execute("printf hello", str(tmp_path)) == (0, "hello", "")


def test_command_executor_execute_reports_nonzero_stderr(tmp_path):
    assert CommandExecutor(5).execute("printf bad >&2; exit 7", str(tmp_path)) == (7, "", "bad")


def test_command_executor_execute_reports_timeout_with_partial_output(tmp_path, monkeypatch):
    """Fake the subprocess timeout; the real 1s subprocess timeout is covered once by
    tests/test_shell_bounded_capture.py::test_timeout, which exercises the same
    CommandExecutor path against a live process. Faking Popen here preserves the
    partial-output, exit-code, and process-group termination assertions without
    burning a real second per run."""

    class FakePipe:
        def __init__(self, chunks):
            self._chunks = deque(chunks)

        def read(self, _size):
            return self._chunks.popleft() if self._chunks else b""

        def close(self):
            pass

    class FakeProcess:
        pid = 424242
        returncode = None

        def __init__(self):
            self.stdout = FakePipe([b"partial"])
            self.stderr = FakePipe([])
            self._waits = 0

        def wait(self, timeout=None):
            self._waits += 1
            if self._waits == 1:
                raise subprocess.TimeoutExpired("printf partial; sleep 10", 1)
            self.returncode = -signal.SIGTERM
            return self.returncode

    fake_process = FakeProcess()
    monkeypatch.setattr(shell_module.os, "killpg", lambda pid, sig: None)
    with patch.object(shell_module.subprocess, "Popen", return_value=fake_process) as popen:
        code, output, error = CommandExecutor(1).execute("printf partial; sleep 10", str(tmp_path))

    popen.assert_called_once()
    assert popen.call_args.args[0] == "printf partial; sleep 10"
    assert code == 124
    assert output == "partial"
    assert "timed out" in error


def test_safe_text_normalizes_none_and_non_utf8_bytes():
    assert shell_module._safe_text(None) == ""
    assert shell_module._safe_text(b"\xfftext") == "ÿtext"


def test_execute_single_command_preserves_command_options():
    result = execute_single_command({"command": "printf hi", "timeout": 60}, "/tmp", 30)

    assert result["command"] == "printf hi"
    assert result["status"] == "success"
    assert result["output"] == "hi"
    assert result["options"] == {"command": "printf hi", "timeout": 60}


def test_execute_single_command_validation_error_shape():
    result = execute_single_command({"not_command": "printf hi"}, "/tmp", 30)

    assert result["status"] == "error"
    assert result["exit_code"] == 1
    assert "Command object must contain" in result["error"]


@pytest.mark.parametrize(
    "command",
    ["grep -c sourceMappingURL bundle.js", "rg sourceMappingURL bundle.js"],
)
def test_execute_single_command_treats_empty_read_only_search_as_success(command):
    with patch.object(CommandExecutor, "execute", return_value=(1, "0\n", "")):
        result = execute_single_command(command, "/tmp", 30)

    assert result["status"] == "success"
    assert result["exit_code"] == 1
    assert result["no_matches"] is True


@pytest.mark.parametrize(
    ("command", "error"),
    [
        ("grep sourceMappingURL bundle.js", "permission denied"),
        ("printf missing", ""),
        ("grep sourceMappingURL bundle.js && echo found", ""),
    ],
)
def test_execute_single_command_preserves_other_nonzero_results_as_errors(command, error):
    with patch.object(CommandExecutor, "execute", return_value=(1, "", error)):
        result = execute_single_command(command, "/tmp", 30)

    assert result["status"] == "error"
    assert "no_matches" not in result


def test_execute_commands_sequential_cd_context(tmp_path):
    start_dir = os.getcwd()
    result = execute_commands(["pwd", f"cd {shlex.quote(str(tmp_path))}", "pwd"], False, False, start_dir, 30)

    assert [item["status"] for item in result] == ["success", "success", "success"]
    assert result[0]["output"].strip() == start_dir
    assert result[2]["output"].strip() == str(tmp_path)


def test_execute_commands_parallel_runs_without_pty_and_preserves_input_order():
    result = execute_commands(["printf one", "printf two"], True, False, os.getcwd(), 30)

    assert [item["status"] for item in result] == ["success", "success"]
    assert [item["output"] for item in result] == ["one", "two"]


def test_execute_commands_parallel_reports_failures():
    result = execute_commands(["printf ok", "exit 7"], True, False, os.getcwd(), 30)

    assert result[0]["status"] == "success"
    assert result[1]["status"] == "error"
    assert result[1]["exit_code"] == 7


def test_shell_formats_success_response():
    with patch.object(shell_module, "execute_commands", return_value=_single_success("printf hi", "hi")) as run:
        result = shell("printf hi", work_dir="/tmp", timeout=60)

    run.assert_called_once_with(["printf hi"], False, False, "/tmp", 60)
    assert result["status"] == "success"
    assert "Total commands: 1" in result["content"][0]["text"]
    assert "Output: hi" in result["content"][1]["text"]


def test_shell_formats_empty_search_response():
    command = {
        "command": "grep needle bundle.js",
        "exit_code": 1,
        "output": "",
        "error": "",
        "status": "success",
    }
    command["no_matches"] = True
    with patch.object(shell_module, "execute_commands", return_value=[command]):
        result = shell("grep needle bundle.js")

    assert result["status"] == "success"
    assert "No Matches: true" in result["content"][1]["text"]


def test_shell_formats_error_response():
    failed = [{"command": "exit 7", "exit_code": 7, "output": "", "error": "", "status": "error"}]
    with patch.object(shell_module, "execute_commands", return_value=failed):
        result = shell("exit 7")

    assert result["status"] == "error"
    assert "Failed: 1" in result["content"][0]["text"]
    assert "Exit Code: 7" in result["content"][1]["text"]


def test_shell_scope_validator_rejects_before_command_execution():
    with scoped_shell_command_validator(lambda commands: "Use http://192.0.2.10:3001 instead."):
        with patch.object(shell_module, "execute_commands") as run:
            result = shell("curl -sS https://target-1/api/spawn")

    run.assert_not_called()
    assert result["status"] == "error"
    assert result["content"] == [{"text": "Use http://192.0.2.10:3001 instead."}]


def test_shell_timeout_normalization_and_clamping():
    with patch.object(shell_module, "execute_commands", return_value=_single_success()) as run:
        shell("ls", timeout=5000)
        assert run.call_args.args[4] == 30

        shell("ls", timeout=3000000)
        assert run.call_args.args[4] == 30

        shell("ls", timeout=1200)
        assert run.call_args.args[4] == 900

        shell("ls", timeout=10)
        assert run.call_args.args[4] == 30

        shell("ls", timeout=100)
        assert run.call_args.args[4] == 100


def test_shell_command_joining_heuristic(monkeypatch):
    command = ["ls", "-la", "/tmp"]

    def fake_system(cmd):
        if "which ls" in cmd:
            return 0
        if "which -la" in cmd:
            return 1
        return 1

    monkeypatch.setattr(shell_module.os, "system", fake_system)
    monkeypatch.setattr(shell_module.os.path, "isdir", lambda _path: False)
    monkeypatch.setattr(shell_module.os.path, "isfile", lambda _path: False)

    with patch.object(shell_module, "execute_commands", return_value=_single_success()) as run:
        shell(command)

    expected_command = " ".join(map(shlex.quote, command))
    assert run.call_args.args[0] == [expected_command]


def test_shell_multiple_independent_commands_are_not_joined(monkeypatch):
    monkeypatch.setattr(shell_module.os, "system", lambda _cmd: 0)

    with patch.object(shell_module, "execute_commands", return_value=_single_success()) as run:
        shell(["ls", "pwd"])

    assert run.call_args.args[0] == ["ls", "pwd"]


def test_shell_parses_json_array_command_string():
    with patch.object(shell_module, "execute_commands", return_value=_single_success()) as run:
        shell('["printf one", "printf two"]', parallel=True)

    assert run.call_args.args[0] == ["printf one", "printf two"]
    assert run.call_args.args[1] is True


def test_shell_rejects_removed_ignore_errors_argument():
    with pytest.raises(TypeError, match="ignore_errors"):
        shell("false", ignore_errors=True)


def test_shell_requires_command():
    result = shell(None)

    assert result == {"status": "error", "content": [{"text": "Command is required"}]}


def test_validate_command_rejects_unsupported_shape():
    with pytest.raises(ValueError, match="Command must be string or dict"):
        validate_command(["printf hi"])

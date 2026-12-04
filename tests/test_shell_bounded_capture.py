"""Real subprocess regression checks for bounded capture."""

import importlib
import shlex
import sys

shell = importlib.import_module("modules.tools.shell")


def test_large_single_line_capture(tmp_path):
    command = f"{shlex.quote(sys.executable)} -c 'import sys; sys.stdout.write(\"x\" * 55000000)'"
    code, output, error = shell.CommandExecutor(30).execute(command, str(tmp_path))
    assert code == 0
    assert not error
    assert len(output) < 34000
    assert "saved_incomplete=True" in output
    assert max(p.stat().st_size for p in (tmp_path / "artifacts").iterdir()) == 16777216


def test_failure_and_both_streams(tmp_path):
    code, output, error = shell.CommandExecutor(5).execute("printf hello; printf bad >&2; exit 7", str(tmp_path))
    assert (code, output, error) == (7, "hello", "bad")


def test_timeout(tmp_path):
    code, output, error = shell.CommandExecutor(1).execute("printf partial; sleep 10", str(tmp_path))
    assert code == 124
    assert output == "partial"
    assert "timed out" in error


def test_capture_artifact_failure_does_not_stop_command(tmp_path, monkeypatch):
    def fail(**kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(shell.tempfile, "NamedTemporaryFile", fail)
    executor = shell.CommandExecutor(5)
    code, output, _error = executor.execute("printf hello", str(tmp_path))
    assert code == 0
    assert "hello" in output
    assert "disk full" in output
    assert executor.capture_metadata["stdout"]["saved_bytes"] == 0


def test_binary_output_and_exact_preview_limit(tmp_path):
    executor = shell.CommandExecutor(5)
    cmd = f"{shlex.quote(sys.executable)} -c 'import sys; sys.stdout.buffer.write(b\"\\xff\" * 32768)'"
    code, output, _ = executor.execute(cmd, str(tmp_path))
    assert code == 0
    assert "\ufffd" in output
    assert not executor.capture_metadata["stdout"]["preview_truncated"]

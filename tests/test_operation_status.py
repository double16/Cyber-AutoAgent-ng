import importlib.util
import json
from pathlib import Path

import pytest

SKILL_DIR = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "test-operation"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SKILL_DIR / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


status = load("operation_status")
launch = load("launch_run")


def event(payload: dict) -> str:
    return "__CYBER_EVENT__" + json.dumps(payload)


def test_parse_event_tolerates_trailing_text():
    assert status.parse_event(event({"type": "task_done"}) + " trailing text") == {"type": "task_done"}
    assert status.parse_event("plain line") is None
    assert status.parse_event("__CYBER_EVENT__{not json") is None


def test_read_new_lines_respects_cursor_and_partial_line(tmp_path):
    log = tmp_path / "cyber_operations.log"
    log.write_bytes(b"one\ntwo\npartial")
    lines, cursor = status.read_new_lines(log, 0)
    assert [text for _n, text in lines] == ["one", "two"]
    assert cursor == 8  # leaves "partial" for the next check
    lines, _ = status.read_new_lines(log, cursor)
    assert lines == []
    log.write_bytes(b"one\ntwo\npartial\nthree\n")
    lines, _ = status.read_new_lines(log, cursor)
    assert [text for _n, text in lines] == ["partial", "three"]


def test_analyze_window_extracts_phase_progress_and_terminal():
    lines = [
        (1, event({"type": "progress_update", "progressPercent": 12, "duration": "1m",
                   "health": {"status": "ok"}, "agent_type": "worker"})),
        (2, event({"type": "workflow_activity", "activity": "task_creation", "status": "completed",
                   "phase_id": 2, "phase_title": "Hypotheses"})),
        (3, event({"type": "task_done"})),
        (4, event({"type": "operation_terminated", "termination_reason": "error",
                   "completion_status": {"assessment_complete": False}})),
    ]
    window = status.analyze_window(lines)
    assert window["phase"]["phase_id"] == 2
    assert window["last_progress"]["progressPercent"] == 12
    assert window["counts"]["task_done"] == 1
    assert window["terminal"]["termination_reason"] == "error"


def test_analyze_window_counts_errors_and_strips_ansi():
    window = status.analyze_window(
        [(1, "\x1b[31m2026 - [X] - ERROR - boom\x1b[0m"), (2, event({"type": "error"}))]
    )
    assert window["counts"]["error"] == 2
    assert status.strip_ansi("\x1b[31mhi\x1b[0m") == "hi"


def test_decide_alerts_terminal_phase_burst_and_quiet():
    terminal = {"terminal": {"type": "operation_terminated", "termination_reason": "error", "line": 9},
                "counts": {"error": 0, "task_started": 0}}
    assert "terminated" in status.decide_alerts(
        terminal, alive=True, quiet_seconds=0, quiet_minutes=30, error_burst=3,
        previous={"byte_offset": 10}, now=1000.0)[0]
    # First-ever check scans the whole log; a prior session's termination is history.
    assert status.decide_alerts(
        terminal, alive=True, quiet_seconds=0, quiet_minutes=30, error_burst=3,
        previous={}, now=1000.0, first_check=True) == []

    phase = {"terminal": None, "phase": {"phase_id": 3, "phase_title": "X", "line": 5},
             "counts": {"error": 0, "task_started": 1}}
    alerts = status.decide_alerts(phase, alive=True, quiet_seconds=0, quiet_minutes=30,
                                  error_burst=3, previous={"last_phase_id": 2}, now=1000.0)
    assert any("Phase changed" in a for a in alerts)

    burst = {"terminal": None, "phase": None, "counts": {"error": 3, "task_started": 1}}
    assert any("Error burst" in a for a in status.decide_alerts(
        burst, alive=True, quiet_seconds=0, quiet_minutes=30, error_burst=3, previous={}, now=1000.0))

    quiet = {"terminal": None, "phase": None, "counts": {"error": 0, "task_started": 0}}
    assert any("Quiet" in a for a in status.decide_alerts(
        quiet, alive=True, quiet_seconds=1800, quiet_minutes=30, error_burst=3, previous={}, now=2000.0))
    # First-ever check scans the whole log: error counts there are history, not a burst.
    assert status.decide_alerts(
        burst, alive=True, quiet_seconds=0, quiet_minutes=30, error_burst=3,
        previous={}, now=1000.0, first_check=True) == []
    # Repeat quiet alert within one interval is suppressed.
    assert status.decide_alerts(
        quiet, alive=True, quiet_seconds=1800, quiet_minutes=30, error_burst=3,
        previous={"last_quiet_alert_at": 900.0}, now=1000.0) == []


def test_build_digest_advances_cursor_and_renders_bounded(tmp_path):
    target_dir = tmp_path / "outputs" / "bc" / "OP_1"
    target_dir.mkdir(parents=True)
    (target_dir / "cyber_operations.log").write_text(
        event({"type": "progress_update", "progressPercent": 5, "duration": "10s",
               "health": {"status": "ok"}, "agent_type": "worker"}) + "\n"
    )
    cursor = tmp_path / "run.state.json.cursor.json"
    digest = status.build_digest(
        repo_root=tmp_path, state={"pid": 999999}, target="bc", operation_id="OP_1",
        cursor_path=cursor, quiet_minutes=30, error_burst=3,
        pid_alive_fn=lambda pid: False, container_running_fn=lambda: True,
        query_db_fn=lambda *_a: {"available": False},
        advance_cursor=True,
    )
    assert digest["process_alive"] is False
    assert digest["alerts"]
    assert json.loads(cursor.read_text())["byte_offset"] > 0
    rendered = status.render_digest(digest)
    assert len(rendered.splitlines()) <= 12


def test_query_db_summary_degrades_when_missing(tmp_path):
    assert status.query_db_summary(tmp_path / "nope.db", "bc", "OP_1") == {"available": False}


def test_build_argv_default_new_operation_omits_continue_flags():
    argv = launch.build_argv(dict(launch.BC_PRESET, mode="new"))
    assert "--continue" not in argv and "--reset-failed" not in argv and "--reset-phases" not in argv
    assert argv[:3] == ["npm", "start", "--"]
    assert "--max-duration" in argv and "3600" in argv


def test_build_argv_modes():
    base = dict(launch.BC_PRESET)
    assert launch.build_argv({**base, "mode": "continue"})[-1:] == ["--continue"]
    assert launch.build_argv({**base, "mode": "continue", "operation_id": "OP_1"})[-2:] == ["--continue", "OP_1"]
    assert launch.build_argv({**base, "mode": "reset-failed"})[-2:] == ["--continue", "--reset-failed"]
    assert launch.build_argv({**base, "mode": "reset-phases", "phase_selector": "3-"})[-3:] == [
        "--continue", "--reset-phases", "3-"]
    assert launch.build_argv({**base, "mode": "report"})[-1] == "--report"
    assert launch.build_argv({**base, "mode": "evaluate", "operation_id": "OP_9"})[-2:] == ["--evaluate", "OP_9"]


def test_build_argv_rejects_bad_combinations():
    base = dict(launch.BC_PRESET)
    with pytest.raises(ValueError):
        launch.build_argv({**base, "mode": "reset-phases", "phase_selector": "5-2"})
    with pytest.raises(ValueError):
        launch.build_argv({**base, "mode": "reset-phases", "phase_selector": "x"})
    with pytest.raises(ValueError):
        launch.build_argv({**base, "mode": "reset-phases"})
    with pytest.raises(ValueError):
        launch.build_argv({**base, "mode": "new", "memory_mode": "global"})
    with pytest.raises(ValueError):
        launch.build_argv({**base, "mode": "new", "mcp_enabled": True, "mcp_conns": "{not json"})


def test_dry_run_never_executes(tmp_path):
    summary = launch.execute_launch(
        dict(launch.BC_PRESET, mode="new"), repo_root=tmp_path,
        runs_dir=tmp_path / "test-runs", dry_run=True,
    )
    assert summary["dry_run"] is True
    assert not (tmp_path / "test-runs").exists()


def test_build_argv_all_option_branches():
    argv = launch.build_argv({
        **launch.BC_PRESET, "mode": "new", "objective": None, "provider": "ollama",
        "model": "qwen3.6:27b", "region": "eu-west-1", "max_tokens": 1000,
        "max_cost": 2.5, "observability": True, "deployment_mode": "single-container",
        "recording": True, "mcp_enabled": True, "mcp_conns": '[{"id": "x"}]',
        "auto_run": False, "debug": False,
    })
    assert "Comprehensive web security assessment" in argv
    assert argv.index("--provider") < argv.index("--model")
    assert "--observability" in argv and "--recording" in argv
    assert "--auto-run" not in argv and "--debug" not in argv
    assert "--mcp-conns" in argv
    with pytest.raises(ValueError):
        launch.build_argv({**launch.BC_PRESET, "mode": "new", "max_duration": None})


def test_react_changed_and_resolve_latest(tmp_path):
    def fake_run(argv, **_kw):
        class Result:
            returncode = 0
            stdout = " M src/modules/interfaces/react/src/index.tsx\n" if argv[1] == "status" else ""
        return Result()
    assert launch.react_changed(tmp_path, run_fn=fake_run) is True
    assert launch.git(tmp_path, "rev-parse", "HEAD", run_fn=fake_run) == ""

    target = tmp_path / "outputs" / "bc"
    target.mkdir(parents=True)
    (target / "OP_1").mkdir()
    (target / "latest").symlink_to("OP_1")
    assert launch.resolve_latest(tmp_path, "bc") == "OP_1"
    assert launch.resolve_latest(tmp_path, "missing") is None


def test_wait_for_new_operation_and_live_detection(tmp_path):
    assert launch.wait_for_new_operation(tmp_path, "bc", set(), timeout=0.01,
                                         poll_interval=0.001, sleep_fn=lambda *_a: None) is None
    def create_once(_seconds):
        (tmp_path / "outputs" / "bc" / "OP_new").mkdir(parents=True, exist_ok=True)
    assert launch.wait_for_new_operation(tmp_path, "bc", set(), timeout=5,
                                         poll_interval=0.001, sleep_fn=create_once) == "OP_new"
    assert launch.is_run_live(run_fn=lambda *_a, **_kw: type("R", (), {"returncode": 0, "stdout": "123\n"})()) is True
    assert launch.is_run_live(run_fn=lambda *_a, **_kw: (_ for _ in ()).throw(OSError())) is False


def test_launch_detached(monkeypatch, tmp_path):
    captured = {}
    class FakeProcess:
        pid = 99
    def fake_popen(argv, **kwargs):
        captured.update(argv=argv, kwargs=kwargs)
        return FakeProcess()
    monkeypatch.setattr(launch.subprocess, "Popen", fake_popen)
    assert launch.launch_detached(["npm", "start"], tmp_path, tmp_path / "run.log") == 99
    assert captured["kwargs"]["start_new_session"] is True


def test_execute_launch_abort_paths(tmp_path):
    def make_run(fail_on=None):
        def fake_run(argv, **_kw):
            class Result:
                returncode = 1 if argv[0] == fail_on else 0
                stdout = ""
            return Result()
        return fake_run
    opts = dict(launch.BC_PRESET, mode="new")
    with pytest.raises(RuntimeError, match="docker compose failed"):
        launch.execute_launch(opts, repo_root=tmp_path, runs_dir=tmp_path / "r",
                              dry_run=False, run_fn=make_run("docker"))
    with pytest.raises(RuntimeError, match="already live"):
        launch.execute_launch(opts, repo_root=tmp_path, runs_dir=tmp_path / "r",
                              dry_run=False,
                              run_fn=lambda *_a, **_kw: type("R", (), {"returncode": 0, "stdout": "7\n"})())
    # React changed + validate failure aborts before launching.
    def validate_fails(argv, **_kw):
        class Result:
            returncode = 1 if argv[:3] == ["npm", "run", "validate"] else 0
            stdout = " M src/modules/interfaces/react/x.ts\n" if argv[1:2] == ["status"] else ""
        return Result()
    with pytest.raises(RuntimeError, match="validate failed"):
        launch.execute_launch(opts, repo_root=tmp_path, runs_dir=tmp_path / "r",
                              dry_run=False, run_fn=validate_fails)


def test_launch_main_dry_run(capsys):
    assert launch.main(["--mode", "reset-phases", "--phase-selector", "2-4"]) == 0
    assert "--reset-phases" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        launch.main(["--mode", "bogus"])


def test_read_new_lines_missing_and_truncated(tmp_path):
    assert status.read_new_lines(tmp_path / "nope.log", 0) == ([], 0)
    log = tmp_path / "x.log"
    log.write_text("a\n")
    assert status.read_new_lines(log, 999) == ([(1, "a")], 2)
    assert status.count_lines_before(log, 0) == 0


def test_pid_and_container_helpers(monkeypatch):
    import os as _os
    assert status.pid_alive(_os.getpid()) is True
    assert status.pid_alive(None) is None
    assert status.pid_alive(999999) is False
    monkeypatch.setattr(status.os, "kill", lambda *_a: (_ for _ in ()).throw(PermissionError()))
    assert status.pid_alive(1) is True
    monkeypatch.setattr(status.subprocess, "run",
                        lambda *_a, **_kw: type("R", (), {"returncode": 0, "stdout": "cyber-autoagent\n"})())
    assert status.container_running() is True
    monkeypatch.setattr(status.subprocess, "run", lambda *_a, **_kw: (_ for _ in ()).throw(OSError()))
    assert status.container_running() is None


def test_query_db_summary_success(tmp_path):
    import sqlite3
    db = tmp_path / "cyber_autoagent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE plans (logical_target TEXT, operation_id TEXT, current_phase INT, total_phases INT, assessment_complete INT)")
    conn.execute("CREATE TABLE tasks (logical_target TEXT, operation_id TEXT, status TEXT)")
    conn.execute("CREATE TABLE finding_records (logical_target TEXT, operation_id TEXT)")
    conn.execute("INSERT INTO plans VALUES ('bc', 'OP_1', 2, 8, 0)")
    conn.execute("INSERT INTO tasks VALUES ('bc', 'OP_1', 'done')")
    conn.execute("INSERT INTO tasks VALUES ('bc', 'OP_1', 'pending')")
    conn.execute("INSERT INTO finding_records VALUES ('bc', 'OP_1')")
    conn.commit()
    conn.close()
    summary = status.query_db_summary(db, "bc", "OP_1")
    assert summary["available"] is True
    assert summary["plan"] == {"total_phases": 8, "assessment_complete": 0}
    assert summary["tasks_by_status"] == {"done": 1, "pending": 1}
    assert summary["finding_records"] == 1


def test_render_digest_terminal_and_phase():
    digest = {
        "operation_id": "OP_1", "target": "bc", "process_alive": True, "container_running": True,
        "log_bytes": 100, "quiet_seconds": 60, "new_lines": 3,
        "window": {"counts": {"task_started": 1, "task_done": 1, "error": 0},
                   "last_progress": {"progressPercent": 10, "duration": "1m", "health": {"status": "ok"}, "agent_type": "w"},
                   "phase": {"phase_id": 1, "total_phases": 4, "phase_title": "Recon", "status": "started", "line": 5},
                   "terminal": {"type": "operation_finalized", "termination_reason": "complete", "line": 9},
                   "significant": []},
        "db": {"available": False}, "alerts": [],
    }
    rendered = status.render_digest(digest)
    assert "Terminal event" in rendered and "Phase: 1/4 Recon" in rendered


def test_status_main(tmp_path, capsys):
    target_dir = tmp_path / "outputs" / "bc" / "OP_1"
    target_dir.mkdir(parents=True)
    (target_dir / "cyber_operations.log").write_text(event({"type": "task_done"}) + "\n")
    assert status.main(["--repo-root", str(tmp_path), "--target", "bc",
                        "--operation-id", "OP_1", "--no-advance-cursor"]) == 0
    assert "Operation: OP_1" in capsys.readouterr().out
    assert status.main(["--state", str(tmp_path / "missing.json")]) == 2


def test_render_digest_reports_incomplete_phases_from_progress_health():
    digest = {
        "operation_id": "OP_1", "target": "bc", "process_alive": True, "container_running": True,
        "log_bytes": 100, "quiet_seconds": 60, "new_lines": 3,
        "window": {"counts": {"task_started": 1, "task_done": 0, "error": 0},
                   "last_progress": {"progressPercent": 1, "duration": "1m",
                                     "health": {"status": "available", "score": 0.65,
                                                "incomplete_phase_ids": [1, 6]},
                                     "agent_type": "worker"},
                   "phase": None, "terminal": None, "significant": []},
        "db": {"available": False}, "alerts": [],
    }
    rendered = status.render_digest(digest)
    assert "incomplete_phases=[1, 6]" in rendered


def test_render_digest_omits_incomplete_phases_when_health_lacks_it():
    digest = {
        "operation_id": "OP_1", "target": "bc", "process_alive": True, "container_running": True,
        "log_bytes": 100, "quiet_seconds": 60, "new_lines": 1,
        "window": {"counts": {"task_started": 0, "task_done": 0, "error": 0},
                   "last_progress": {"progressPercent": 0, "duration": "1m",
                                     "health": {"status": "unavailable"}, "agent_type": "worker"},
                   "phase": None, "terminal": None, "significant": []},
        "db": {"available": False}, "alerts": [],
    }
    assert "incomplete_phases" not in status.render_digest(digest)


def test_render_digest_reports_active_task_phase_from_db():
    digest = {
        "operation_id": "OP_1", "target": "bc", "process_alive": True, "container_running": True,
        "log_bytes": 100, "quiet_seconds": 60, "new_lines": 1,
        "window": {"counts": {"task_started": 0, "task_done": 0, "error": 0},
                   "last_progress": None, "phase": None, "terminal": None, "significant": []},
        "db": {"available": True, "plan": {"total_phases": 8, "assessment_complete": 0},
               "tasks_by_status": {"active": 1, "done": 2}, "finding_records": 3,
               "active_task": {"phase": 1, "task_uid": "abc", "title": "Authentication and workflow mapping"}},
        "alerts": [],
    }
    rendered = status.render_digest(digest)
    assert "active: phase 1 Authentication and workflow mapping" in rendered


def test_render_digest_reports_active_none_when_db_available_without_active_task():
    digest = {
        "operation_id": "OP_1", "target": "bc", "process_alive": True, "container_running": True,
        "log_bytes": 100, "quiet_seconds": 60, "new_lines": 1,
        "window": {"counts": {"task_started": 0, "task_done": 0, "error": 0},
                   "last_progress": None, "phase": None, "terminal": None, "significant": []},
        "db": {"available": True, "plan": {"total_phases": 8, "assessment_complete": 0},
               "tasks_by_status": {"done": 2}, "finding_records": 0},
        "alerts": [],
    }
    assert "active: none" in status.render_digest(digest)


def test_query_db_summary_reports_active_task_phase(tmp_path):
    import sqlite3
    db = tmp_path / "cyber_autoagent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE plans (logical_target TEXT, operation_id TEXT, total_phases INT, assessment_complete INT)")
    conn.execute("CREATE TABLE tasks (logical_target TEXT, operation_id TEXT, phase INT, status TEXT, task_uid TEXT, title TEXT, created_at TEXT)")
    conn.execute("CREATE TABLE finding_records (logical_target TEXT, operation_id TEXT)")
    conn.execute("INSERT INTO plans VALUES ('bc', 'OP_1', 8, 0)")
    conn.execute("INSERT INTO tasks VALUES ('bc', 'OP_1', 3, 'active', 'later', 'Later phase task', '2026-12-28T15:00:00')")
    conn.execute("INSERT INTO tasks VALUES ('bc', 'OP_1', 1, 'active', 'earlier', 'Authentication and workflow mapping', '2026-12-28T14:00:00')")
    conn.execute("INSERT INTO tasks VALUES ('bc', 'OP_1', 1, 'done', 'finished', 'Done task', '2026-12-28T13:00:00')")
    conn.commit()
    conn.close()
    summary = status.query_db_summary(db, "bc", "OP_1")
    assert summary["active_task"] == {"phase": 1, "task_uid": "earlier",
                                      "title": "Authentication and workflow mapping"}
    assert summary["tasks_by_status"] == {"active": 2, "done": 1}


def test_query_db_summary_active_task_degrades_without_phase_column(tmp_path):
    import sqlite3
    db = tmp_path / "cyber_autoagent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE tasks (logical_target TEXT, operation_id TEXT, status TEXT)")
    conn.execute("INSERT INTO tasks VALUES ('bc', 'OP_1', 'active')")
    conn.commit()
    conn.close()
    summary = status.query_db_summary(db, "bc", "OP_1")
    assert summary["available"] is True
    assert "active_task" not in summary


def test_build_digest_renders_active_phase_and_incomplete_phases(tmp_path):
    target_dir = tmp_path / "outputs" / "bc" / "OP_1"
    target_dir.mkdir(parents=True)
    (target_dir / "cyber_operations.log").write_text(
        event({"type": "progress_update", "progressPercent": 1, "duration": "1m",
               "health": {"status": "available", "incomplete_phase_ids": [1, 6]},
               "agent_type": "worker"}) + "\n"
    )
    digest = status.build_digest(
        repo_root=tmp_path, state={"pid": 999999}, target="bc", operation_id="OP_1",
        cursor_path=None, quiet_minutes=30, error_burst=3,
        pid_alive_fn=lambda pid: True, container_running_fn=lambda: True,
        query_db_fn=lambda *_a: {"available": True, "plan": {"total_phases": 8, "assessment_complete": 0},
                                 "tasks_by_status": {"active": 1}, "finding_records": 3,
                                 "active_task": {"phase": 1, "task_uid": "abc", "title": "Auth mapping"}},
        advance_cursor=False,
    )
    rendered = status.render_digest(digest)
    assert "incomplete_phases=[1, 6]" in rendered
    assert "active: phase 1 Auth mapping" in rendered


def test_execute_launch_pins_new_operation_and_writes_state(tmp_path):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        class Result:
            returncode = 0
            stdout = "abc123\n" if argv[0] == "git" and "rev-parse" in argv else ""
        return Result()

    def fake_popen(argv, cwd, log_path):
        (tmp_path / "outputs" / "bc" / "OP_new").mkdir(parents=True, exist_ok=True)
        return 4242

    summary = launch.execute_launch(
        dict(launch.BC_PRESET, mode="new"), repo_root=tmp_path,
        runs_dir=tmp_path / "test-runs", dry_run=False, run_fn=fake_run,
        popen_fn=fake_popen, sleep_fn=lambda *_a: None,
    )
    assert summary["operation_id"] == "OP_new" and summary["pid"] == 4242
    assert [c[0] for c in calls].count("git") >= 1
    state = json.loads(Path(summary["state_file"]).read_text())
    assert state["git_rev"] == "abc123" and state["watcher_expires_at"]

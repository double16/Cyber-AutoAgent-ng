"""Bounded status digest for a running Cyber-AutoAgent operation.

Reads only the new bytes of cyber_operations.log since a persisted cursor,
parses __CYBER_EVENT__ JSON events, and optionally queries the SQLite
database via an online-backup snapshot for phase/task counts. Never dumps
raw log content. Deep investigation belongs to the forensics skill; this
script answers routine "how is it going?" questions only.

Usage:
    python3 operation_status.py --state test-runs/<ts>.state.json
    python3 operation_status.py --target bc --operation-id OP_20261216_221815 --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
EVENT_PREFIX = "__CYBER_EVENT__"
CURRENT_PHASE_RE = re.compile(r"Current phase:\s*(\d+)\s*/\s*(\d+)")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def parse_event(line: str) -> dict | None:
    """Parse a __CYBER_EVENT__ JSON payload; trailing plain text is allowed."""
    if not line.startswith(EVENT_PREFIX):
        return None
    try:
        event, _ = json.JSONDecoder().raw_decode(line[len(EVENT_PREFIX) :])
    except (json.JSONDecodeError, ValueError):
        return None
    return event if isinstance(event, dict) else None


def read_new_lines(log_path: Path, cursor: int) -> tuple[list[tuple[int, str]], int]:
    """Return (line_number, text) pairs after byte offset `cursor`, plus new cursor."""
    if not log_path.is_file():
        return [], cursor
    size = log_path.stat().st_size
    if cursor > size:  # file truncated or rotated
        cursor = 0
    with log_path.open("rb") as handle:
        handle.seek(cursor)
        raw = handle.read()
    text = raw.decode("utf-8", errors="replace")
    parts = text.split("\n")
    # The last fragment may be a partially written line; leave it for next check.
    # Line numbers are placeholders here; build_digest re-numbers from the
    # true offset via count_lines_before().
    complete, trailing = parts[:-1], parts[-1]
    lines: list[tuple[int, str]] = [(offset + 1, strip_ansi(line)) for offset, line in enumerate(complete)]
    new_cursor = size - len(trailing.encode("utf-8", errors="replace")) if trailing else size
    return lines, new_cursor


def count_lines_before(log_path: Path, byte_offset: int) -> int:
    """Number of complete lines in the first `byte_offset` bytes."""
    if byte_offset <= 0:
        return 0
    with log_path.open("rb") as handle:
        return handle.read(byte_offset).count(b"\n")


def is_error_line(line: str, event: dict | None) -> bool:
    if event is not None:
        return event.get("type") == "error"
    return "Traceback" in line or " - ERROR - " in line


def analyze_window(lines: list[tuple[int, str]]) -> dict:
    """Summarize new log lines. Pure function; no I/O."""
    counts = {"task_started": 0, "task_done": 0, "error": 0, "workflow_activity": 0}
    last_progress = None
    phase = None
    terminal = None
    significant: list[tuple[int, str]] = []
    for line_number, line in lines:
        event = parse_event(line)
        if event is not None:
            kind = event.get("type")
            if kind == "progress_update":
                last_progress = {
                    "progressPercent": event.get("progressPercent"),
                    "duration": event.get("duration"),
                    "health": event.get("health"),
                    "agent_type": event.get("agent_type"),
                    "line": line_number,
                }
            elif kind in ("task_started", "task_done"):
                counts[kind] += 1
            elif kind == "workflow_activity":
                counts[kind] += 1
                if event.get("phase_id") is not None:
                    phase = {
                        "phase_id": event.get("phase_id"),
                        "phase_title": event.get("phase_title"),
                        "status": event.get("status"),
                        "line": line_number,
                    }
            elif kind in ("operation_terminated", "operation_finalized"):
                terminal = {
                    "type": kind,
                    "termination_reason": event.get("termination_reason"),
                    "completion_status": event.get("completion_status"),
                    "line": line_number,
                }
            elif kind == "error":
                counts["error"] += 1
            if kind in ("progress_update", "task_done", "operation_terminated", "operation_finalized"):
                significant.append((line_number, line[:240]))
            continue
        if is_error_line(line, None):
            counts["error"] += 1
            significant.append((line_number, line[:240]))
        match = CURRENT_PHASE_RE.search(line)
        if match:
            phase = {
                "phase_id": int(match.group(1)),
                "total_phases": int(match.group(2)),
                "status": None,
                "line": line_number,
            }
    return {
        "counts": counts,
        "last_progress": last_progress,
        "phase": phase,
        "terminal": terminal,
        "significant": significant[-3:],
    }


def pid_alive(pid: int | None) -> bool | None:
    """True/False if the pid is known; None when no pid was recorded."""
    if not pid:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def container_running() -> bool | None:
    try:
        result = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}", "--filter", "name=^cyber-autoagent$"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.returncode == 0 and "cyber-autoagent" in result.stdout.splitlines()


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def query_db_summary(db_path: Path, logical_target: str, operation_id: str) -> dict:
    """Lightweight counts via an online-backup snapshot; never fatal.

    This intentionally reuses only the safety gate (backup + integrity_check)
    from the forensics playbook. Full schema discovery and evidence queries
    stay in the forensics skill.
    """
    unavailable = {"available": False}
    if not db_path.is_file():
        return unavailable
    try:
        tmp = tempfile.TemporaryDirectory(prefix="test-operation-status.")
        snapshot = Path(tmp.name) / "snapshot.db"
        source = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        dest = sqlite3.connect(str(snapshot))
        try:
            source.backup(dest)
        finally:
            dest.close()
            source.close()
        check = sqlite3.connect(str(snapshot))
        try:
            integrity = check.execute("PRAGMA integrity_check;").fetchone()[0]
            if integrity != "ok":
                return unavailable
            summary: dict = {"available": True}
            if table_exists(check, "plans"):
                row = check.execute(
                    "SELECT total_phases, assessment_complete "
                    "FROM plans WHERE logical_target=? AND operation_id=?",
                    (logical_target, operation_id),
                ).fetchone()
                if row:
                    summary["plan"] = {
                        "total_phases": row[0],
                        "assessment_complete": row[1],
                    }
            if table_exists(check, "tasks"):
                rows = check.execute(
                    "SELECT status, COUNT(*) FROM tasks "
                    "WHERE logical_target=? AND operation_id=? GROUP BY status",
                    (logical_target, operation_id),
                ).fetchall()
                summary["tasks_by_status"] = {status: count for status, count in rows}
                # The scheduler has no current-phase pointer; the active task's
                # phase is the only authoritative phase-of-work signal. Guard on
                # column presence so older/minimal schemas degrade gracefully.
                columns = {row[1] for row in check.execute("PRAGMA table_info(tasks)")}
                if "phase" in columns:
                    wanted = ["phase"] + [name for name in ("task_uid", "title") if name in columns]
                    order_by = "phase, created_at" if "created_at" in columns else "phase"
                    active = check.execute(
                        f"SELECT {', '.join(wanted)} FROM tasks "
                        f"WHERE logical_target=? AND operation_id=? AND status='active' "
                        f"ORDER BY {order_by} LIMIT 1",
                        (logical_target, operation_id),
                    ).fetchone()
                    if active:
                        summary["active_task"] = dict(zip(wanted, active))
            if table_exists(check, "finding_records"):
                row = check.execute(
                    "SELECT COUNT(*) FROM finding_records "
                    "WHERE logical_target=? AND operation_id=?",
                    (logical_target, operation_id),
                ).fetchone()
                summary["finding_records"] = row[0] if row else 0
            return summary
        finally:
            check.close()
            tmp.cleanup()
    except (OSError, sqlite3.Error, ValueError):
        return unavailable


def decide_alerts(
    window: dict,
    *,
    alive: bool | None,
    quiet_seconds: float,
    quiet_minutes: int,
    error_burst: int,
    previous: dict,
    now: float,
    first_check: bool = False,
) -> list[str]:
    alerts: list[str] = []
    # On the first check the window is the whole log (continuations reuse the
    # file), so a prior session's termination is history, not news.
    if window.get("terminal") and not first_check:
        terminal = window["terminal"]
        alerts.append(
            f"Operation terminated: type={terminal['type']} "
            f"reason={terminal.get('termination_reason')} (line {terminal['line']})"
        )
        return alerts
    phase = window.get("phase")
    if phase and previous.get("last_phase_id") not in (None, phase.get("phase_id")):
        alerts.append(
            f"Phase changed: {previous['last_phase_id']} -> {phase.get('phase_id')} "
            f"({phase.get('phase_title')}, line {phase['line']})"
        )
    new_errors = window["counts"].get("error", 0)
    # First check scans the whole log: an error count there is history, not a burst.
    if new_errors >= error_burst and not first_check:
        alerts.append(f"Error burst: {new_errors} new error lines in this window")
    if alive is False:
        alerts.append("Recorded npm process is no longer running and no termination marker was seen")
    elif alive and quiet_seconds >= quiet_minutes * 60 and not window["counts"].get("task_started"):
        last_quiet_alert = previous.get("last_quiet_alert_at", 0)
        if now - last_quiet_alert >= quiet_minutes * 60:
            alerts.append(
                f"Quiet for {int(quiet_seconds // 60)} minutes with no new task starts "
                "(quiet does not prove the run is stuck)"
            )
    return alerts


def resolve_latest(repo_root: Path, target: str) -> str | None:
    pointer = repo_root / "outputs" / target / "latest"
    try:
        if pointer.is_symlink():
            name = os.path.basename(os.readlink(pointer))
        elif pointer.is_dir():
            name = pointer.name
        else:
            return None
    except OSError:
        return None
    return name if name.startswith("OP_") else None


def load_cursor(path: Path | None) -> dict:
    if path and path.is_file():
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}
    return {}


def build_digest(
    *,
    repo_root: Path,
    state: dict | None,
    target: str,
    operation_id: str,
    cursor_path: Path | None,
    quiet_minutes: int,
    error_burst: int,
    advance_cursor: bool,
    now: float | None = None,
    pid_alive_fn=pid_alive,
    container_running_fn=container_running,
    query_db_fn=query_db_summary,
) -> dict:
    now = time.time() if now is None else now
    if operation_id:
        operation_dir = repo_root / "outputs" / target / operation_id
    else:
        operation_dir = repo_root / "outputs" / target / "latest"
    log_path = operation_dir / "cyber_operations.log"
    previous = load_cursor(cursor_path)
    cursor = int(previous.get("byte_offset", 0) or 0)
    if log_path.is_file() and cursor > log_path.stat().st_size:
        cursor = 0
    line_offset = count_lines_before(log_path, cursor) if log_path.is_file() else 0
    lines, new_cursor = read_new_lines(log_path, cursor)
    # Re-number from the true line offset (read_new_lines cannot know it).
    lines = [(line_offset + i + 1, text) for i, (_n, text) in enumerate(lines)]
    window = analyze_window(lines)
    mtime = log_path.stat().st_mtime if log_path.is_file() else None
    quiet_seconds = (now - mtime) if mtime else 0.0
    alive = pid_alive_fn(state.get("pid") if state else None)
    container = container_running_fn()
    db = query_db_fn(repo_root / "outputs" / "cyber_autoagent.db", target, operation_id)
    alerts = decide_alerts(
        window,
        alive=alive,
        quiet_seconds=quiet_seconds,
        quiet_minutes=quiet_minutes,
        error_burst=error_burst,
        previous=previous,
        now=now,
        first_check=not previous,
    )
    digest = {
        "target": target,
        "operation_id": operation_id or resolve_latest(repo_root, target) or "unknown",
        "log_path": str(log_path),
        "log_exists": log_path.is_file(),
        "log_bytes": log_path.stat().st_size if log_path.is_file() else 0,
        "quiet_seconds": int(quiet_seconds),
        "process_alive": alive,
        "container_running": container,
        "new_lines": len(lines),
        "window": window,
        "db": db,
        "alerts": alerts,
    }
    if advance_cursor and cursor_path:
        updated = dict(previous)
        updated.update(
            {
                "byte_offset": new_cursor,
                "last_phase_id": window["phase"]["phase_id"] if window.get("phase") else previous.get("last_phase_id"),
                "last_checked_at": now,
            }
        )
        if any("Quiet for" in alert for alert in alerts):
            updated["last_quiet_alert_at"] = now
        cursor_path.parent.mkdir(parents=True, exist_ok=True)
        cursor_path.write_text(json.dumps(updated, indent=2) + "\n")
    return digest


def render_digest(digest: dict) -> str:
    window = digest["window"]
    progress = window.get("last_progress") or {}
    health = progress.get("health") or {}
    lines = [
        f"Operation: {digest['operation_id']} (target={digest['target']})",
        (
            f"Process alive: {digest['process_alive']} | container: {digest['container_running']} | "
            f"log: {digest['log_bytes']} bytes, quiet {digest['quiet_seconds'] // 60}m {digest['quiet_seconds'] % 60}s"
        ),
        (
            f"New lines since cursor: {digest['new_lines']} | tasks started/done: "
            f"{window['counts']['task_started']}/{window['counts']['task_done']} | errors: {window['counts']['error']}"
        ),
    ]
    if progress:
        progress_line = (
            f"Progress: {progress.get('progressPercent')}% duration={progress.get('duration')} "
            f"agent={progress.get('agent_type')} health={health.get('status') or health.get('score') or 'unknown'}"
        )
        # health.incomplete_phase_ids comes from the last progress_update; omit
        # it when the health snapshot does not carry it (e.g. early/unavailable).
        incomplete = health.get("incomplete_phase_ids") if isinstance(health, dict) else None
        if isinstance(incomplete, list):
            progress_line += f" incomplete_phases={incomplete}"
        lines.append(progress_line)
    if window.get("terminal"):
        terminal = window["terminal"]
        lines.append(f"Terminal event: {terminal['type']} reason={terminal.get('termination_reason')} line {terminal['line']}")
    if window.get("phase"):
        phase = window["phase"]
        lines.append(f"Phase: {phase.get('phase_id')}{('/' + str(phase['total_phases'])) if phase.get('total_phases') else ''} "
                     f"{phase.get('phase_title') or ''} ({phase.get('status') or 'seen'}) line {phase['line']}")
    if digest["db"].get("available"):
        plan = digest["db"].get("plan") or {}
        db_line = (
            f"DB: {plan.get('total_phases')} phases "
            f"assessment_complete={plan.get('assessment_complete')} "
            f"tasks={digest['db'].get('tasks_by_status', {})} findings={digest['db'].get('finding_records')}"
        )
        active_task = digest["db"].get("active_task")
        if isinstance(active_task, dict) and active_task.get("phase") is not None:
            db_line += f" active: phase {active_task['phase']}"
            if active_task.get("title"):
                db_line += f" {str(active_task['title'])[:80]}"
        else:
            db_line += " active: none"
        lines.append(db_line)
    else:
        lines.append("DB: unavailable (counts above are from the log window only)")
    for line_number, text in window.get("significant", []):
        lines.append(f"  L{line_number}: {text}")
    if digest["alerts"]:
        lines.append("ALERTS:")
        lines.extend(f"  - {alert}" for alert in digest["alerts"])
    else:
        lines.append("ALERTS: none")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bounded status digest for a Cyber-AutoAgent operation")
    parser.add_argument("--state", type=Path, default=None, help="State file written by launch_run.py")
    parser.add_argument("--target", default="bc")
    parser.add_argument("--operation-id", default=None)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--cursor-file", type=Path, default=None)
    parser.add_argument("--quiet-minutes", type=int, default=30)
    parser.add_argument("--error-burst", type=int, default=3)
    parser.add_argument("--no-advance-cursor", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    state = None
    operation_id = args.operation_id or ""
    if args.state:
        try:
            state = json.loads(args.state.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Cannot read state file {args.state}: {exc}", file=sys.stderr)
            return 2
        operation_id = operation_id or state.get("operation_id", "")
        if not args.cursor_file:
            args.cursor_file = Path(str(args.state) + ".cursor.json")
    digest = build_digest(
        repo_root=args.repo_root,
        state=state,
        target=args.target,
        operation_id=operation_id,
        cursor_path=args.cursor_file,
        quiet_minutes=args.quiet_minutes,
        error_burst=args.error_burst,
        advance_cursor=not args.no_advance_cursor,
    )
    print(json.dumps(digest, indent=2, default=str) if args.json else render_digest(digest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

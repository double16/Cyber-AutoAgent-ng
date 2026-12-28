"""Launch a Cyber-AutoAgent test run via the React `npm start` CLI.

Default (no mode) creates a NEW operation: --continue and --reset-failed
are omitted. Explicit modes map natural-language requests to flags:

    continue        --continue [operation_id]
    reset-failed    --continue --reset-failed
    reset-phases    --continue --reset-phases <selector>   e.g. 3, 2-4, 3-
    report          --report [operation_id]   (one-shot, no watcher)
    evaluate        --evaluate [operation_id] (one-shot, no watcher)

Always run --dry-run first and show the resolved argv before --execute.
--execute runs docker compose --build, `npm run validate` only when React
files changed, then detaches the run and pins its operation directory.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REACT_DIR = Path("src/modules/interfaces/react")
DOCKER_DIR = Path("docker")
PHASE_SELECTOR_RE = re.compile(r"^\d+(?:-\d*)?(?:,\d+(?:-\d*)?)*$")
MODES = ("new", "continue", "reset-failed", "reset-phases", "report", "evaluate")
ONE_SHOT_MODES = ("report", "evaluate")

BC_PRESET = {
    "target": "bc",
    "objective": "Perform a full assessment on http://192.168.253.101:3001.",
    "module": "web",
    "max_duration": 3600,
    "memory_mode": "operation",
    "auto_run": True,
    "auto_approve": True,
    "headless": True,
    "debug": True,
}


def validate_phase_selector(selector: str) -> str:
    selector = (selector or "").strip()
    if not PHASE_SELECTOR_RE.match(selector):
        raise ValueError(
            f"Invalid phase selector {selector!r}; use e.g. 3, 2-4, 3-, or 3,5-"
        )
    for part in selector.split(","):
        if "-" in part:
            start, _, end = part.partition("-")
            if end and int(end) < int(start):
                raise ValueError(f"Invalid phase range {part!r}: end before start")
    return selector


def build_argv(opts: dict) -> list[str]:
    """Resolve options to an argv list (never a shell string)."""
    mode = opts.get("mode", "new")
    if mode not in MODES:
        raise ValueError(f"Unknown mode {mode!r}; expected one of {', '.join(MODES)}")
    if not opts.get("target"):
        raise ValueError("--target is required")
    memory_mode = opts.get("memory_mode", "operation")
    if memory_mode not in {"operation", "shared"}:
        raise ValueError(f"--memory-mode must be 'operation' or 'shared', got {memory_mode!r}")
    max_duration = opts.get("max_duration")
    if mode not in ONE_SHOT_MODES and not max_duration:
        raise ValueError("--max-duration (minutes) is required for assessment runs")

    objective = opts.get("objective") or f"Comprehensive {opts.get('module', 'web')} security assessment"
    argv = ["npm", "start", "--"]
    if opts.get("auto_run"):
        argv.append("--auto-run")
    if opts.get("auto_approve"):
        argv.append("--auto-approve")
    if opts.get("headless"):
        argv.append("--headless")
    if opts.get("debug"):
        argv.append("--debug")
    argv += ["--memory-mode", memory_mode, "--module", opts.get("module", "web")]
    argv += ["--target", opts["target"], "--objective", objective]
    if max_duration:
        argv += ["--max-duration", str(max_duration)]
    if opts.get("max_tokens"):
        argv += ["--max-tokens", str(opts["max_tokens"])]
    if opts.get("max_cost"):
        argv += ["--max-cost", str(opts["max_cost"])]
    if opts.get("provider"):
        argv += ["--provider", opts["provider"]]
    if opts.get("model"):
        argv += ["--model", opts["model"]]
    if opts.get("region"):
        argv += ["--region", opts["region"]]
    if opts.get("observability"):
        argv.append("--observability")
    if opts.get("deployment_mode"):
        argv += ["--deployment-mode", opts["deployment_mode"]]
    if opts.get("mcp_enabled"):
        if not opts.get("mcp_conns"):
            raise ValueError("--mcp-enabled requires --mcp-conns JSON")
        try:
            json.loads(opts["mcp_conns"])
        except json.JSONDecodeError as exc:
            raise ValueError(f"--mcp-conns is not valid JSON: {exc}") from exc
        argv += ["--mcp-enabled", "--mcp-conns", opts["mcp_conns"]]
    if opts.get("recording"):
        argv.append("--recording")

    operation_id = opts.get("operation_id")
    if mode == "continue":
        argv += ["--continue"] + ([operation_id] if operation_id else [])
    elif mode == "reset-failed":
        argv.append("--continue")
        argv.append("--reset-failed")
    elif mode == "reset-phases":
        if not opts.get("phase_selector"):
            raise ValueError("--reset-phases requires a phase selector, e.g. 3-")
        argv += ["--continue", "--reset-phases", validate_phase_selector(opts["phase_selector"])]
    elif mode in ONE_SHOT_MODES:
        argv += [f"--{mode}"] + ([operation_id] if operation_id else [])
    return argv


def git(repo_root: Path, *args: str, run_fn=subprocess.run) -> str:
    result = run_fn(["git", *args], cwd=repo_root, capture_output=True, text=True, timeout=30)
    return result.stdout.strip() if result.returncode == 0 else ""


def react_changed(repo_root: Path, run_fn=subprocess.run) -> bool:
    status = git(repo_root, "status", "--porcelain", "--", str(REACT_DIR), run_fn=run_fn)
    diff = git(repo_root, "diff", "--name-only", "HEAD", "--", str(REACT_DIR), run_fn=run_fn)
    return bool(status or diff)


def operation_dirs(repo_root: Path, target: str) -> set[str]:
    target_dir = repo_root / "outputs" / target
    if not target_dir.is_dir():
        return set()
    return {p.name for p in target_dir.iterdir() if p.is_dir() and p.name.startswith("OP_")}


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


def wait_for_new_operation(repo_root, target, before, timeout, poll_interval, sleep_fn=time.sleep):
    deadline = time.monotonic() + timeout
    while True:
        new = sorted(operation_dirs(repo_root, target) - before)
        if new:
            return new[-1]
        if time.monotonic() >= deadline:
            return None
        sleep_fn(poll_interval)


def run_foreground(argv, cwd, log_path, run_fn=subprocess.run) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as handle:
        result = run_fn(argv, cwd=cwd, stdout=handle, stderr=subprocess.STDOUT, timeout=None)
    return result.returncode


def launch_detached(argv, cwd, log_path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = log_path.open("a")
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=handle,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    handle.close()
    return process.pid


def is_run_live(run_fn=subprocess.run) -> bool:
    try:
        result = run_fn(
            ["pgrep", "-f", r"node.*dist/index\.js"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def execute_launch(opts, *, repo_root, runs_dir, dry_run, force=False, run_fn=subprocess.run,
                   sleep_fn=time.sleep, popen_fn=None):
    """Run the launch pipeline. Returns a JSON-serializable summary dict."""
    argv = build_argv(opts)
    run_id = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    summary = {
        "run_id": run_id,
        "mode": opts.get("mode", "new"),
        "argv": argv,
        "dry_run": dry_run,
        "steps": [],
    }
    if dry_run:
        return summary

    if is_run_live(run_fn) and not force:
        raise RuntimeError(
            "A React/npm run (node dist/index.js) is already live; "
            "refusing to start a second one. Stop it first or pass --force."
        )

    runs_dir.mkdir(parents=True, exist_ok=True)
    compose_log = runs_dir / f"{run_id}-compose.log"
    code = run_foreground(
        ["docker", "compose", "--env-file=../.env", "up", "-d", "--build"],
        cwd=repo_root / DOCKER_DIR,
        log_path=compose_log,
        run_fn=run_fn,
    )
    summary["steps"].append({"step": "compose", "exit_code": code, "log": str(compose_log)})
    if code != 0:
        raise RuntimeError(f"docker compose failed (exit {code}); see {compose_log}")

    changed = react_changed(repo_root, run_fn=run_fn)
    if changed:
        validate_log = runs_dir / f"{run_id}-validate.log"
        code = run_foreground(
            ["npm", "run", "validate"],
            cwd=repo_root / REACT_DIR,
            log_path=validate_log,
            run_fn=run_fn,
        )
        summary["steps"].append({"step": "validate", "exit_code": code, "log": str(validate_log)})
        if code != 0:
            raise RuntimeError(f"npm run validate failed (exit {code}); see {validate_log}")
    else:
        summary["steps"].append({"step": "validate", "skipped": "no React files changed"})

    console_log = runs_dir / f"{run_id}.log"
    before = operation_dirs(repo_root, opts["target"])
    pinned_before = opts.get("operation_id") or (
        resolve_latest(repo_root, opts["target"]) if opts.get("mode") in ("continue", "reset-failed", "reset-phases") else None
    )

    if opts.get("mode") in ONE_SHOT_MODES:
        code = run_foreground(argv, cwd=repo_root / REACT_DIR, log_path=console_log, run_fn=run_fn)
        summary.update(
            {"pid": None, "operation_id": opts.get("operation_id"), "console_log": str(console_log),
             "exit_code": code, "one_shot": True}
        )
        return summary

    popen = popen_fn or launch_detached
    pid = popen(argv, repo_root / REACT_DIR, console_log)
    if opts.get("mode") == "new":
        operation_id = wait_for_new_operation(
            repo_root, opts["target"], before,
            timeout=opts.get("operation_timeout", 180),
            poll_interval=opts.get("poll_interval", 2),
            sleep_fn=sleep_fn,
        )
    else:
        operation_id = pinned_before
    started_at = datetime.datetime.now(datetime.UTC)
    max_duration = int(opts.get("max_duration") or 0)
    watcher_expires = started_at + datetime.timedelta(minutes=max_duration + 120)
    state = {
        "run_id": run_id,
        "started_at": started_at.isoformat(),
        "pid": pid,
        "mode": opts.get("mode", "new"),
        "target": opts["target"],
        "operation_id": operation_id,
        "argv": argv,
        "console_log": str(console_log),
        "compose_log": str(compose_log),
        "git_rev": git(repo_root, "rev-parse", "HEAD", run_fn=run_fn) or "unknown",
        "dirty_files": [line[3:] for line in git(repo_root, "status", "--porcelain", run_fn=run_fn).splitlines() if len(line) > 3],
        "max_duration_minutes": max_duration,
        "watcher_expires_at": watcher_expires.isoformat(),
        "repo_root": str(repo_root),
    }
    state_path = runs_dir / f"{run_id}.state.json"
    state_path.write_text(json.dumps(state, indent=2) + "\n")
    summary.update(
        {
            "pid": pid,
            "operation_id": operation_id,
            "console_log": str(console_log),
            "state_file": str(state_path),
            "watcher_expires_at": watcher_expires.isoformat(),
            "git_rev": state["git_rev"],
        }
    )
    return summary


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Launch a Cyber-AutoAgent test run (dry-run by default)")
    parser.add_argument("--execute", action="store_true", help="Actually run; default is dry-run")
    parser.add_argument("--force", action="store_true", help="Launch even if another run looks live")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--runs-dir", type=Path, default=None)
    parser.add_argument("--mode", choices=MODES, default="new")
    parser.add_argument("--operation-id", default=None)
    parser.add_argument("--phase-selector", default=None)
    parser.add_argument("--target", default=BC_PRESET["target"])
    parser.add_argument("--objective", default=BC_PRESET["objective"])
    parser.add_argument("--module", default=BC_PRESET["module"])
    parser.add_argument("--max-duration", type=int, default=BC_PRESET["max_duration"])
    parser.add_argument("--max-tokens", type=int, default=None)
    parser.add_argument("--max-cost", type=float, default=None)
    parser.add_argument("--provider", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--region", default=None)
    parser.add_argument("--memory-mode", default=BC_PRESET["memory_mode"])
    parser.add_argument("--observability", action="store_true")
    parser.add_argument("--auto-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--auto-approve", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--debug", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--deployment-mode", choices=("local-cli", "single-container", "full-stack"), default=None)
    parser.add_argument("--mcp-enabled", action="store_true")
    parser.add_argument("--mcp-conns", default=None)
    parser.add_argument("--recording", action="store_true")
    parser.add_argument("--operation-timeout", type=float, default=180)
    parser.add_argument("--poll-interval", type=float, default=2)
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    opts = {k: v for k, v in vars(args).items()
            if k not in {"execute", "force", "repo_root", "runs_dir", "operation_timeout", "poll_interval"}}
    opts["operation_timeout"] = args.operation_timeout
    opts["poll_interval"] = args.poll_interval
    runs_dir = args.runs_dir or (args.repo_root / "test-runs")
    try:
        summary = execute_launch(
            opts, repo_root=args.repo_root, runs_dir=runs_dir,
            dry_run=not args.execute, force=args.force,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"launch_run: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

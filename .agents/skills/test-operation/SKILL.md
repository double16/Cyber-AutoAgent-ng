---
name: test-operation
description: "Test changes to Cyber-AutoAgent by rebuilding the single-container stack, optionally validating the React interface, launching a headless auto-run operation, and watching it for hours without flooding context with log output. Use whenever the user says to run, test, launch, or check on a bc / assessment run, or asks 'how is the run going?', 'continue', 'reset-failed', or 'reset phases' — even if they do not name this skill. Do NOT use for deep investigation of a finished or failed operation; delegate that to the forensics skill."
---

# Test Operation

Run the user's standard change-testing workflow end to end, then monitor the
run cheaply for hours. The console output is human-readable but voluminous;
the authoritative record is `outputs/<target>/<operation_id>/cyber_operations.log`
plus the SQLite database. Keep all of that out of context: launch detached,
and answer status questions from the bounded digest produced by
`scripts/operation_status.py`. Never tail, `cat`, or dump raw logs into a
response.

## Defaults (the `bc` preset)

- `docker compose --env-file=../.env up -d --build` from `docker/` (no profiles).
- If React files changed, `npm run validate` from `src/modules/interfaces/react/`.
- Launch, from `src/modules/interfaces/react/`:

  ```bash
  npm start -- --auto-run --auto-approve --headless --debug \
    --memory-mode operation \
    --module web \
    --target bc \
    --objective "Perform a full assessment on http://192.168.253.101:3001." \
    --max-duration 3600
  ```

  By default a run creates a **new** operation: `--continue` and
  `--reset-failed` are omitted. `--max-duration` is in minutes.

## Launch workflow

1. **Dry-run first, always.** Run
   `python3 .agents/skills/test-operation/scripts/launch_run.py --mode <mode> ...`
   (default mode `new`; see flag mapping below). Show the user the resolved
   `argv`, the mode, and whether `npm run validate` will run, then wait for
   their go-ahead before `--execute`. Never launch on the first message.
2. **Execute** with `--execute`. The script refuses if another
   `node dist/index.js` run looks live, runs compose, validates only when
   React files changed, detaches the run (`nohup`-equivalent, its own process
   group), pins the operation directory, and writes
   `test-runs/<run_id>.state.json` (PID, argv, git revision, dirty files,
   operation ID, console-log path, watcher expiry). One-shot `--report` /
   `--evaluate` runs are foreground instead: wait for exit, report exit code
   and bounded tail — no watcher.
3. **Arm the watcher** for assessment runs (not report/evaluate) via
   `tools.automation.create` — see below. Report the state-file path, PID,
   operation ID, and next check time.

### Flag mapping (natural language → argv)

Build argv with the script's options; never hand-construct a shell string.

| Request | Script invocation |
|---|---|
| "run bc" / "test it" | `--mode new` (default preset) |
| "continue" | `--mode continue` |
| "continue OP_20261216_221815" | `--mode continue --operation-id OP_20261216_221815` |
| "reset-failed" / "continue reset-failed" | `--mode reset-failed` |
| "reset phases 3-" / "reset phase 3" / "reset phases 2-4" / "3,5-" | `--mode reset-phases --phase-selector "3-"` |
| "report" / "report OP_…" | `--mode report [--operation-id OP_…]` |
| "evaluate" / "evaluate OP_…" | `--mode evaluate [--operation-id OP_…]` |

Other `npm start` options map directly: `--target`, `--objective`,
`--module`, `--max-duration`, `--max-tokens`, `--max-cost`, `--provider`,
`--model`, `--region`, `--memory-mode operation|shared`, `--observability`,
`--no-auto-run` / `--no-auto-approve` / `--no-headless` / `--no-debug`,
`--deployment-mode`, `--mcp-enabled --mcp-conns '<JSON>'`, `--recording`.
Omit `--deployment-mode` unless the user asks — the saved config governs.

Rules enforced by the script (mirror the Python parser):

- `--reset-failed` and `--reset-phases` are mutually exclusive; neither may
  combine with `--report` or `--evaluate`; `--continue` may not combine with
  `--evaluate`. Reset modes imply continuation.
- Phase selectors: comma list of integers or ranges, e.g. `3`, `2-4`, `3-`,
  `3,5-`; reversed ranges are rejected.
- A continue/reset run **reuses inherited data** collected before the code
  change under test. Say so in the confirmation: inherited evidence does not
  prove the new code behaves that way (see the forensics skill).
- For continue/reset modes the operation is pinned from the explicit ID or
  `outputs/<target>/latest` *before* launch and verified afterwards; for new
  runs the script waits for a new `OP_*` directory.

## Watching a run

### On demand

Run `python3 .agents/skills/test-operation/scripts/operation_status.py --state test-runs/<run_id>.state.json`
and answer from its digest (bounded, cursor-advanced). Without a state file,
use `--target bc --operation-id <id>` (or omit the ID to follow `latest`).

### Proactive watcher (30 minutes)

After an assessment launch, create one automation:

- trigger: `{ type: "every", every: "30 minutes" }`
- action: `{ type: "prompt", prompt: <template below> }`
- `expires`: the state's `watcher_expires_at` (launch time + `--max-duration`
  minutes + 120 minutes buffer), so it self-terminates.
- `timeout`: `"10 minutes"`

Prompt template (fill in the state-file path):

```text
Watcher check for the Cyber-AutoAgent test run recorded in <state-file>.
Run: python3 .agents/skills/test-operation/scripts/operation_status.py --state <state-file>
If the digest shows "ALERTS: none", reply with exactly one terse line
(e.g. "Watcher: <operation_id> progressing, no new signal.") and nothing else.
If there are alerts, report only the alerts and the digest summary lines.
Never dump raw log content. If the run has terminated, also delete this
automation after reporting.
```

This uses a `prompt` action rather than a no-model `code` action because
Code Mode exposes no shell/file tool in its catalog; the digest bound keeps
each check to a few dozen lines. Thresholds: phase change, operation
termination, ≥3 new error lines in one window, process gone without a
termination marker, or 30 minutes quiet while alive (see
`references/signals.md`). "Quiet" is reported as quiet, never as "stuck":
long LLM and tool calls are legitimately silent.

## Stopping a run

Only on an explicit "stop it". Kill the recorded PID's process group
(`kill -TERM -<pid>`), then the in-container Python
(`docker exec cyber-autoagent pkill -f 'python /app/src/cyberautoagent.py'` or
`true` if already gone), verify both are gone, and leave the container up and
all artifacts intact for forensics. Never `docker compose down` implicitly,
and never restart a live run.

## Delegation boundaries

| Question | Owner |
|---|---|
| "How is it going? What phase? Any errors?" | This skill, via `operation_status.py` |
| "Why did this task/phase fail? Is this finding real? What happened in the last continuation?" | `forensics` skill (then `langfuse` / `phoenix` when their health checks pass) |
| Technique use / feedback | `forensics` skill |

Do not reimplement the forensics SQLite backup/integrity protocol, log
location playbooks, or trace routing here. `operation_status.py` only reads
lightweight counts (plan phase, task statuses, finding count) through the
same backup + `PRAGMA integrity_check` gate, and degrades to log-only counts
when the database is unavailable.

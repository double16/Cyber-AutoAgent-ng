# Status signals

`operation_status.py` reads only new bytes of `cyber_operations.log` since a
persisted byte cursor, so each check costs one bounded window. Events are
`__CYBER_EVENT__` lines containing a JSON object (trailing plain text is
possible, so parse with `JSONDecoder.raw_decode`, not a whole-line parse).

## Signals used

| Signal | Source | Meaning |
|---|---|---|
| Liveness | Recorded PID + `docker ps` | Process/container still up. Process gone with no termination marker is an alert. |
| Progress | `progress_update` events | `progressPercent`, `duration`, `agent_type`, `health` — last one wins. Rendered as `incomplete_phases=[...]` from `health.incomplete_phase_ids` when the last snapshot carries it; omitted when absent (e.g. early/unavailable health). |
| Phase | `workflow_activity` events with `phase_id` / `phase_title`; fallback `Current phase: N/M` in plain output | Last seen phase. A change in `phase_id` vs. the cursor state is an alert. This is last-seen activity, not scheduler state: the scheduler has no current-phase pointer. |
| Active task | SQLite snapshot, `tasks` row with `status='active'` | The active task's `phase` (and title) — authoritative work-distribution signal under global task selection. Rendered as `active: phase N <title>` on the DB line; `active: none` when no task is active. |
| Work | `task_started` / `task_done` counts, `workflow_activity` counts | New work in this window only. |
| Errors | `error` events, `Traceback` lines, ` - ERROR - ` plain lines | ≥3 new error lines in one window is an error-burst alert. Individual tool failures are not forensic issues (see forensics skill). |
| Termination | `operation_terminated` / `operation_finalized` events | Always an alert; includes `termination_reason`, `assessment_complete`, and `workflow_coverage_summary`. |
| DB counts | SQLite online-backup snapshot + `PRAGMA integrity_check` gate | `plans.total_phases/assessment_complete`, `tasks` status counts, `finding_records` count, active task. Unavailable → log-only, never fatal. |

## Quiet

Quiet = no new log bytes for the threshold (default 30 minutes) while the
process is alive. It is reported as quiet, never diagnosed as stuck: model
calls and long tools are legitimately silent. Repeat quiet alerts are
suppressed for one threshold interval. Termination and phase alerts take
precedence and are reported immediately.

## What this is not

- Not a substitute for the `forensics` skill: no schema discovery, no
  evidence inspection, no Langfuse/Phoenix trace review, no reasoning about
  *why* something failed.
- Not a log viewer: never print raw log lines beyond the digest's three
  truncated significant lines.
- Structured metadata (SQLite, event fields) is authoritative for phase and
  task state; prose in the log is only a fallback for the phase display.

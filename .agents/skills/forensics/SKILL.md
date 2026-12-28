---
name: forensics
description: Structured guidance and playbooks for reviewing and investigating Cyber-AutoAgent operations. Triggers on "review operation", "investigate operation", "forensics", "what happened in the last run", "operation logs", "observability".
metadata:
  short-description: Operation forensics and log analysis
  compatibility: claude-code, codex-cli, pi-agent, opencode-agent
---

# Forensics Skill

Structured guidance and playbooks for reviewing and investigating Cyber-AutoAgent operations.

This skill provides a standardized approach to analyzing operation logs (`cyber_operations.log`), the
authoritative SQLite workflow database, and Langfuse and/or Phoenix traces (depending on which
backends are enabled) to understand an agent's reasoning, coverage, and reasons for termination.

**Triggers:** review operation, investigate operation, forensics, what happened in the last run, operation logs, observability

## What This Skill Provides

- Playbooks for locating and assessing operation logs.
- A read-only playbook for querying persisted operation data from SQLite.
- Methods for targeted log inspection using line-numbered searches.
- Guidelines for reconciling planned phases with actual execution.
- Integration with the `langfuse` and `phoenix` skills for deep trace analysis when those backends are enabled.

---

## Which observability backends are available?

Do not rely on `ENABLE_OBSERVABILITY` / `ENABLE_PHOENIX` from the shell: container deployments set those
inside the container, not in this shell, so they may not match the running operation. Decide which trace
sources to use from resolved hosts and health-check results instead — a passing health check is the only
reliable signal.

**Step 1: Resolve the host(s).** Read the env var specifying the host when present, otherwise the default:

- Langfuse: `LANGFUSE_HOST`, else ~/.cyber-autoagent/config.json, else `http://localhost:3000`.
- Phoenix: `PHOENIX_HOST`, else `PHOENIX_COLLECTOR_ENDPOINT` with any trailing `/v1/traces` stripped, else
  else ~/.cyber-autoagent/config.json, else `http://localhost:6006`.

(Inside the Docker stack the service name is `http://phoenix:6006` / `http://langfuse-web:3000`; the app
defaults to that when it runs in a container. Use the host reachable from your own shell.)

**Step 2: Probe the health endpoints** (unauthenticated):

```bash
# Langfuse health (HTTP 200 = reachable)
LANGFUSE_ENDPOINT="${LANGFUSE_HOST:-http://localhost:3000}"
curl -fsS -o /dev/null -w "%{http_code}\n" "${LANGFUSE_ENDPOINT}/api/public/health" || echo "Langfuse unreachable"

# Phoenix health (HTTP 200 = reachable)
PHOENIX_ENDPOINT="${PHOENIX_HOST:-${PHOENIX_COLLECTOR_ENDPOINT}}"
PHOENIX_ENDPOINT="${PHOENIX_ENDPOINT%/}"             # strip a trailing slash
PHOENIX_ENDPOINT="${PHOENIX_ENDPOINT%/v1/traces}"    # strip any /v1/traces suffix
PHOENIX_ENDPOINT="${PHOENIX_ENDPOINT:-http://localhost:6006}"
curl -fsS --connect-timeout 15 --max-time 60 -o /dev/null -w "%{http_code}\n" \
  "${PHOENIX_ENDPOINT}/healthz" || echo "Phoenix unreachable"
```

**Step 3: Decide** purely from the health-check results (any non-200 or failed request counts as unreachable):

Allow 60 seconds for Phoenix diagnostic HTTP requests while an operation is running, with a
15-second connection timeout. An immediate connection failure inside a network-restricted sandbox
does not establish that Phoenix is down: retry with permitted local-network access before classifying
the backend as unreachable. Use the same timeout options for the REST queries below.

| Langfuse | Phoenix | Trace sources |
| yes | no | Langfuse only |
| no | yes | Phoenix only |
| yes | yes | Both — trace review in Phoenix; Langfuse remains the evaluation/scoring backend |
| no | no | None — logs + SQLite only |

If a health check fails, treat that backend as unreachable: report the failure, drop it from the trace
sources, and continue with the remaining sources (logs + SQLite). Never block the forensic request on an
unreachable backend.

---

## Playbooks

### Inspect technique use and feedback

Techniques are global guidance, not operation evidence. Inspect source documents in Qdrant and the
operation's `techniques/` debug directory. Produced copies are saved immediately; evaluated-use copies
include their independent sentiment and reason. Lifecycle and use provenance are available read-only:

```sql
SELECT u.operation_id, u.task_uid, u.revision_id, u.score, u.reason, u.use_context,
       r.lineage, r.origin, r.generation_version, r.active, r.inactive_reason, r.score_count, r.score_total,
       r.pending_sync
FROM technique_uses AS u
JOIN technique_revisions AS r ON r.revision_id = u.revision_id
WHERE u.operation_id = :operation_id
ORDER BY u.created_at;
```

A NULL score is pending evaluation, not negative sentiment. An inactive current revision may advertise
triggers for regeneration, but cannot be returned as guidance. Superseded revisions preserve history.
`use_context` records the first delivery's generic purpose, phase contexts, applicability and observation
provenance. New receipts also freeze exact `delivered_documents` in this JSON. Missing snapshots
mean delivery is unknown; later lifecycle rendering must not replace a recorded snapshot or be used
to reconstruct a missing one from task prose.

### "Find the operation log"

Use these commands to locate the `cyber_operations.log` file.

**Scenario: Find the latest operation**
```bash
find outputs -name "cyber_operations.log" -print0 | xargs -0 ls -t | head -n 1
```
*Note: The output path `outputs/{target}/{operation_id}/cyber_operations.log` contains both the logical target and the operation ID.*

**Scenario: Find log by operation ID**
```bash
find outputs -path "*/{operation_id}/cyber_operations.log"
```

---

### "Initial assessment"

Establish the basic metadata and termination reason without reading the whole log.

**Step 1: Read the header (Metadata & Start)**
```bash
head -n 50 <log_path>
```
*Look for: `operation_id`, `start_time`, `budget_limits`.*

**Step 2: Read the tail (Termination & Summary)**
```bash
tail -n 100 <log_path>
```
*Look for: `termination_reason`, `assessment_complete`, `final_metrics`, `workflow_coverage_summary`.*

---

### "Process a continuation"

A continuation resumes an operation using data from a previous operation. The `cyber_operations.log` records
continuation session starts with lines such as:

```text
CYBER-AUTOAGENT SESSION STARTED: 2026-09-23 20:54:17
```

When the user asks to process a continuation:

1. Find every `CYBER-AUTOAGENT SESSION STARTED:` line in the operation log. Each marker starts a session; its
   log section runs up to the next marker or the end of the file.
2. By default, process the latest continuation session. Use the user's specified session if they identify one.
3. Compare multiple continuations only when the user requests a comparison. Cite the relevant timestamps and
   log line numbers when describing changes between sessions.

After code updates, users commonly continue an operation to reuse earlier data, such as the discovered attack
surface or authentication flows. That data may have been collected before the code changes, so do not treat it
as reflecting the updated code unless the continuation produced fresh evidence. When relevant, distinguish
inherited data from observations made during the selected continuation.

---

### "Targeted log inspection"

Locate key events and inspect their reasoning payloads using line numbers.

**Step 1: Search for key event line numbers**
```bash
rg -n -i "phase_transition|task_creation|budget_limit|workflow_coverage_summary|progress_update|assessment_complete" <log_path>
```

**Step 2: Inspect a specific event range**
Once you have a line number (e.g., 1250), read the context (e.g., 20 lines after):
```bash
sed -n '1250,1270p' <log_path>
```
*Preserve exact line numbers when reporting findings.*

### "Inspect browser failures"

For browser navigation or action failures, inspect `artifacts/browser-chromium.log` inside the selected
operation directory, alongside `cyber_operations.log` and relevant LLM traces. This log contains Chromium
process output and may explain browser startup, disconnection, or crash symptoms.

```bash
rg -n -i "error|fatal|crash|signal|disconnect|timeout" <operation_path>/artifacts/browser-chromium.log
```

Read surrounding lines and correlate timestamps with the failed browser call in the operation log.
Distinguish routine Chromium warnings from evidence of a process exit or crash; an action timeout alone
does not establish that Chromium crashed. If the file is missing or empty, report that limitation and
continue with other evidence.

### "Query the operation database"

Use the SQLite database for structured workflow state when it is available. This is an optional source: a
missing `sqlite3` executable, missing database, corrupted database, or failed query must not fail the forensic
request. Report the database as unavailable and continue with the operation log and the trace-review playbooks.

SQLite access has a required order: **check availability → create a consistent snapshot → run the integrity check →
discover the schema → query data**. Create the snapshot with SQLite's online backup API while the operation may be
running; do not copy the database file directly. The API reads a consistent database view and includes committed
WAL changes without modifying the source database. Store the snapshot in a temporary location and use it for every
subsequent database command. The integrity check is a mandatory gate before schema discovery or queries. Run it as
a separate, sequential command; do not run it in parallel with `.tables`, `.schema`, or `SELECT`. Do not inspect the
schema or query rows unless it returns exactly `ok`.

The database is always at `outputs/cyber_autoagent.db`.

**Step 1: Check that the optional database tooling and file are available**

Run from the repository root:

```bash
if ! command -v sqlite3 >/dev/null 2>&1; then
  echo "SKIP: sqlite3 is not installed"
elif [ ! -f outputs/cyber_autoagent.db ]; then
  echo "SKIP: outputs/cyber_autoagent.db does not exist"
else
  echo "SQLite database is available"
fi
```

Do not install packages or create a replacement database as part of forensic review.

**Step 2: Create an online backup snapshot**

Use Python's standard-library `sqlite3.Connection.backup()` API. Create a private temporary directory for the
snapshot. Keep it for the duration of the review and remove it afterward. If Python is unavailable or backup creation fails,
report the database as unavailable and continue with the operation log and the trace-review playbooks. Do not fall back to
copying the live database file.

```bash
snapshot_dir=$(mktemp -d "${TMPDIR:-/tmp}/cyber-autoagent-forensics.XXXXXX") || exit 1
snapshot="$snapshot_dir/snapshot.db"
if ! python3 -c 'import sqlite3, sys; src = sqlite3.connect(sys.argv[1]); dst = sqlite3.connect(sys.argv[2]); src.backup(dst); dst.close(); src.close()' \
  outputs/cyber_autoagent.db "$snapshot"; then
  rm -rf "$snapshot_dir"
  echo "SKIP: SQLite online backup failed"
else
  echo "SQLite snapshot created: $snapshot"
fi
```

Use the printed snapshot path below instead of `outputs/cyber_autoagent.db`. Keep the snapshot available until
all database inspection is complete.

**Step 3: Run the mandatory integrity check on the snapshot**

Run this before any schema discovery or data query, using a normal writable SQLite connection to the snapshot; do
not add `-readonly`. This permits SQLite recovery on the snapshot without touching the live database. The
`PRAGMA integrity_check` statement checks structural consistency and reports whether it is `ok`; the pragma itself
does not repair arbitrary corruption. Keep this command separate and sequential.

```bash
if ! integrity=$(sqlite3 "$snapshot" "PRAGMA integrity_check;"); then
  echo "SKIP: SQLite integrity check failed"
elif [ "$integrity" != "ok" ]; then
  echo "SKIP: SQLite database is corrupted: $integrity"
else
  echo "SQLite integrity check passed"
fi
```

If the command fails or returns anything other than exactly `ok`, stop database inspection. Do not retry with another
connection mode or issue schema/data queries. Report the database lookup failure and continue using other sources.

**Step 4: Discover the schema only after the integrity check passes**

```bash
sqlite3 -readonly \
  -cmd ".tables" \
  -cmd ".schema operations" \
  "$snapshot"
```

The current workflow schema includes `operations`, `plans`, `tasks`, `task_acceptance_results`,
`operation_preflight_results`, `finding_records`, `objective_validation_records`,
`finding_evidence_receipts`, `operation_model_metrics`, `credential_records`,
`credential_target_aliases`, `credential_status_events`, `credential_usage_records`, `mfa_challenges`,
`credential_rotation_requests`, `authentication_flow_records`, and `credential_task_authorizations`. Schema discovery is
authoritative if a database has a different migration level.

**Step 5: Query structured operation data**

Use read-only queries with explicit operation scope. Replace the placeholders with SQL-quoted values:

```bash
sqlite3 -readonly -header -column "$snapshot" \
  "SELECT logical_target, operation_id, ctf_mode, flag_format, flag_length, created_at
     FROM operations
    ORDER BY created_at DESC
    LIMIT 20;"
```

```bash
sqlite3 -readonly -header -column "$snapshot" \
  "SELECT p.logical_target, p.operation_id, p.objective,
          p.total_phases, p.assessment_complete, p.created_at, p.updated_at
     FROM plans AS p
    WHERE p.logical_target = 'TARGET'
      AND p.operation_id = 'OPERATION_ID';

   SELECT phase, status, title, task_uid, kind, priority, target_scope, status_reason,
          created_at, updated_at
     FROM tasks
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY phase, created_at, task_uid;"
```

For acceptance, evidence, findings, preflight, and model-usage details, query only the tables present in the
discovered schema:

```bash
sqlite3 -readonly -header -column "$snapshot" \
  "SELECT task_uid, criterion_id, status, disposition, summary, evidence_refs, updated_at
     FROM task_acceptance_results
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY task_uid, criterion_id;

   SELECT finding_uid, fingerprint, verification_task_uid, resolution, created_at, updated_at
     FROM finding_records
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY created_at, finding_uid;

   SELECT candidate_uid, fingerprint, verification_task_uid, resolution, created_at, updated_at
     FROM objective_validation_records
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY created_at, candidate_uid;

   SELECT receipt_uid, source_task_uid, artifact_ref, marker, artifact_fingerprint, created_at
     FROM finding_evidence_receipts
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY created_at, receipt_uid;

   SELECT target_id, target, target_type, status, reason, resolved_addresses, recorded_at
     FROM operation_preflight_results
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY target_id;

   SELECT captured_at, provider, model, total_tokens, cost, inference_time_ms,
          model_calls, correction_loops, efficiency
     FROM operation_model_metrics
    WHERE logical_target = 'TARGET'
     AND operation_id = 'OPERATION_ID'
    ORDER BY captured_at, provider, model;"
```

For credential and authentication provenance, query metadata and lifecycle records only; never select the
`credential_records.payload` column:

```bash
sqlite3 -readonly -header -column "$snapshot" \
  "SELECT credential_id, target, role, operation_id, credential_type, origin, management_policy,
          status, invalid_at, supersedes_credential_id, created_at, updated_at
     FROM credential_records
    WHERE logical_target = 'TARGET'
      AND (operation_id = 'OPERATION_ID' OR operation_id IS NULL)
    ORDER BY created_at, credential_id;

   SELECT event_id, credential_id, operation_id, status, actor, reason, evidence_refs, created_at
     FROM credential_status_events
    WHERE logical_target = 'TARGET'
      AND (operation_id = 'OPERATION_ID' OR operation_id IS NULL)
    ORDER BY created_at, event_id;

   SELECT usage_id, credential_id, task_uid, authentication_mode, outcome, evidence_refs, created_at
     FROM credential_usage_records
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY created_at, usage_id;

   -- authentication_worker grants worker access; reused_authenticated_context grants validated context access.
   SELECT task_uid, credential_id, authorization_kind, created_at
     FROM credential_task_authorizations
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY task_uid, created_at, credential_id;

   SELECT challenge_id, credential_id, task_uid, method, status, expires_at, metadata, created_at, updated_at
     FROM mfa_challenges
    WHERE logical_target = 'TARGET'
      AND operation_id = 'OPERATION_ID'
    ORDER BY created_at, challenge_id;

   SELECT request_id, credential_id, request_operation_id, maintenance_operation_id, status, reason,
          evidence_refs, claimed_task_uid, failure_reason, staged_credential_id, created_at, updated_at,
          completed_at
     FROM credential_rotation_requests
    WHERE logical_target = 'TARGET'
      AND (request_operation_id = 'OPERATION_ID' OR maintenance_operation_id = 'OPERATION_ID')
    ORDER BY created_at, request_id;

   SELECT flow_id, target, purpose, flow_kind, status, evidence_refs, discovered_operation_id,
          created_at, updated_at, last_validated_at
     FROM authentication_flow_records
    WHERE logical_target = 'TARGET'
      AND discovered_operation_id = 'OPERATION_ID'
    ORDER BY updated_at DESC, flow_id;"
```

Phases (including `terminal_status` and `task_creation_mode`) are stored in the `plans.plan_data` JSON document
for the plan selected above; there is no separate `plan_phases` table and `plans` has no `current_phase` column.

```sql
SELECT logical_target, operation_id, phase_id, last_attempted_fingerprint, exhausted, updated_at
  FROM phase_creation_ledger
 WHERE logical_target = 'TARGET'
   AND operation_id = 'OPERATION_ID'
 ORDER BY phase_id;
```

Use `credential_target_aliases` when checking user-declared target aliases. Treat database rows as structured
workflow records, not as independent proof: readable or successful records establish availability, while
semantic support or contradiction still requires inspection of the cited artifacts and other evidence. In
particular, credential metadata establishes provenance and lifecycle state, not credential validity or finding
support.

Never use `.output`, `.dump` into a file, `INSERT`, `UPDATE`, `DELETE`, `CREATE`, `ALTER`, or other write-capable
SQLite commands during forensic review. If any query returns an error, record the failed database lookup and
continue with logs or the enabled trace sources rather than failing the user's request.

---

### "Reconcile plan and health"

Analyze if the operation achieved its goals vs. just running out of budget.

1.  **Phase Coverage**: Compare `applicable_phase_count` in the log against the initial plan.
2.  **Exhaustiveness**: Check for `not_applicable` phases, omitted inventory items, or `partial_failure`. These are explicit results, not necessarily failures.
3.  **Health vs. Coverage**: Cross-check `workflow_coverage_summary` against final health. A high health score can still have skipped phases.
4.  **Logical vs. Resource Termination**: Compare elapsed duration with `maxDurationMinutes`. Check if `progressPercent` reached 100% due to budget utilization rather than phase completion.

---

### "Trace review (Langfuse / Phoenix)"

Use the backend(s) detected in "Which observability backends are available?". Skip this step entirely
when neither backend is reachable.

#### Langfuse — health check passing

For deep inspection of LLM reasoning and tool calls, use the `langfuse` skill.

**Operation ID as Session ID**: The `operation_id` found in the log path or header is used as the `session_id` in Langfuse.

```bash
# Example: Fetch all traces for this operation
codex mcp call langfuse get_session_details --session_id "{operation_id}"
```
*(Requires the `langfuse` skill to be installed and configured)*

#### Phoenix — health check passing

For deep inspection of Phoenix traces, spans, latency, and sessions, use the `phoenix` skill
(`.agents/skills/phoenix/SKILL.md`). It covers the Phoenix MCP server (primary path, `${PHOENIX_ENDPOINT}/mcp`),
the REST fallback, and the per-playbook workflows:

- Setup/connection details, auth, and troubleshooting: [references/setup.md](../phoenix/references/setup.md).
- Playbooks for this forensics use case: [references/workflows.md](../phoenix/references/workflows.md).
- Exact MCP tool parameters, REST filters, and response shapes: [references/tool-reference.md](../phoenix/references/tool-reference.md).

The operation ID is the session ID: the app stamps `session.id` = the operation ID, so traces for this
operation are fetched with

```bash
# Traces for this operation (project identifier defaults to "cyber-autoagent",
# i.e. PHOENIX_PROJECT_NAME)
curl -fsS \
  -H "Authorization: Bearer ${PHOENIX_API_KEY}" \
  "${PHOENIX_ENDPOINT}/v1/projects/{project_identifier}/traces?session_identifier={operation_id}"
```

(omit the `Authorization` header when the stack runs with auth disabled). Verify the filter against
a live trace; if it returns nothing, the skills' REST fallback applies (`sort=start_time&order=desc`,
inspect by `trace_id` or span attributes such as `name`).

#### Both backends reachable

Trace review is available in Phoenix for span/latency/error inspection. Keep Langfuse as the
evaluation/scoring backend (Ragas scores, prompt review, session exports — untouched). Evidence is never
double-counted across the two; when the backends disagree, say so explicitly rather than merging silently.

#### Neither reachable

Skip trace review entirely and rely on the operation log and the SQLite playbooks.

---

## Rules for Investigation

- **Avoid Log Dumps**: Reasoning payloads are large. Always use `rg` and `sed` for targeted reading.
- **Budget Neutrality**: Do not recommend changing task fan-out due to budget constraints. Budget is a user-controlled parameter.
- **Tool Failures**: Broken or missing tools are handled by the operation; do not flag them as forensic issues.
- **Reporting Overhead**: Do not flag reporting or evaluation time as a budget issue.
- **No-Finish Operations**: An operation may continue even if health suggests it won't finish, as coverage is prioritized. Recommend budget increases in the report instead of complaining.

### Technique investigations

Techniques are reusable guidance, not operation evidence. A recommendation is only a lookup lead;
retrieval does not prove applicability, and citation does not prove contribution. Judge applicability
against the assigned task and phase, then judge usefulness against the delivered guidance and
observed task behavior. A neutral score means contribution was not established; it does not by itself
mean the guidance was harmful. A justified exclusion or refutation can still be useful.

Keep evidence availability separate from semantic support. Readable artifacts, successful tool calls,
HTTP status codes and satisfied acceptance receipts establish availability or execution only. They
do not establish a finding, correctness, semantic approval or technique contribution. Missing target
prerequisites belong in future validation; unsupported methodology claims require an identified
missing premise, contradiction or unjustified generalization. Do not infer absence from a partial
search or incomplete source inspection.

For generated technique bundles, judge each component against its assigned methodology and request.
Partial delivery does not establish complete request coverage; a sibling component's omission is not
automatically a defect in this component. Distinguish source support, user-requested content and
authored procedure quality. Treat a review or tool contract failure as unresolved pipeline status, not
as a semantic rejection. Inspect the current task's phase and provenance when reviewing continuation
feedback; proposed future tests are not evidence that those tests were executed.

### Technique research references

Use the linked research records for detailed event fields, correction schemas, controller lifecycle
and calibration evidence. They document specific revisions and experiments; scripted checks and
model-call completion do not establish semantic acceptance.

- [Technique forensics reference](../../../docs/research/technique/forensics-reference.md) summarizes
  current event fields and points to the detailed contracts and study records.
- [Earlier technique acceptance reports](../../../docs/research/README.md) retain study
  protocols and outcomes. Do not treat them as current operation evidence.

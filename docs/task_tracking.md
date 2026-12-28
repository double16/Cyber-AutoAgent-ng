# Task Tracking and Workflow

The task tracking system implements **phase-aware persistent state** using a local SQLite database. The top-level workflow is now owned by Python code, not by a long-lived orchestrator agent prompt. Short-lived role agents work on narrow objectives, while Python applies plan, phase, and task state transitions.

## Design Philosophy: Python-Owned Workflow

Long operations degrade when a single model conversation owns all orchestration. The current design separates durable workflow control from model reasoning:

- **Python controller**: owns plan creation/recovery, global next-task selection, task activation, phase
  terminal verdicts, budget checks, and task closure.
- **Short-lived agents**: create plans, build prompts, execute task objectives, create new tasks when permitted, and evaluate task/phase outcomes.
- **SQLite application store**: persists target/operation-scoped workflow state across context pruning, model failures,
  continued runs, and append-only per-model metric captures in the shared `outputs/cyber_autoagent.db` database.
- **Qdrant memory**: stores semantic memories such as observations, findings, evidence summaries, and lessons.

This keeps strategic state deterministic while still using agents for security reasoning and prompt tailoring.

## Workflow Roles

The workflow controller creates focused agents as needed:

| Role | Purpose | Can mutate plan/task state? |
|------|---------|-----------------------------|
| `plan_creator` | Create or revise an initial high-level plan | No; returns structured plan data for Python to store |
| `plan_critic` | Approve a proposed plan or return actionable revision feedback | No |
| `task_creator` | Return typed task proposals for the creation-target phase | No; Python validates and persists the payload |
| `task_prompt_builder` | Build a task-specific execution prompt and select applicable memory/tools | No |
| `task_prompt_critic` | Approve a proposed task prompt or return actionable revision feedback | No |
| `task_executor` | Execute one active task objective | Records acceptance results and may create contracted follow-up work |
| `task_evaluator` | Decide whether the active task is `done`, `partial_failure`, or `blocked` | No; returns a structured decision |
| `phase_evaluator` | Decide whether a drained phase should continue or become terminal | No; runs as a fresh priority -1 task per drain and returns a structured decision |

Task and phase evaluators are review-only roles. They receive only `editor` for reading referenced artifacts and
`memory_retrieve` for reviewing existing memories. They do not receive shell or execution tools and must not perform the
task, phase, or operation objective while classifying existing evidence.

Task-prompt memory selection uses canonical memory IDs. When the controller selects memory, it injects the selected
records with their IDs, provenance, and evidence status; large selections are deterministically truncated while keeping
every selected ID visible. When no memory is selected, the task prompt contains no memory-selection or memory-context
section. Semantic memory remains advisory context and cannot independently satisfy task acceptance.

Task executors may create contracted follow-up work with `create_tasks` when their role permits it. Task creators return
schema-validated proposals for controller persistence. Plan reads/writes, task activation, active-task lookup, task
closure, and uncompleted-task listing are applied directly by Python rather than agent-callable tools.

The task creator receives a deterministic controller-owned prompt and a flat `TaskProposal` contract. A proposal
contains its title, objective, required limits object, one concise criterion, and optional procedure, snapshot, and
target fields. For snapshot proposals, Python silently discards `limits` and `output_kind`; procedure methods remain
invalid. Python compiles the full
immutable acceptance contract, assigns pending status and the creation-target phase, and infers target scope from
`target_ids`.
The controller permits a configurable number of corrected structured payloads after an initial rejection and stops the
role when that allowance is exhausted. It never retries after tasks are successfully stored.

Agents do not receive a model-callable stop tool. When a task executor exhausts recovery for `store_finding`, its
controller hook requests the Strands SDK to stop only that active agent invocation after the current tool batch.
The workflow controller then decides the task outcome; operation completion remains a Python workflow decision, and
the controller emits a `termination_reason` event with reason `complete` only when the operation is complete.

The task executor's workflow boundary is controller-owned and shared by every module. Module prompts add distinct access,
safety, domain-execution, and evidence policies without redefining task lifecycle behavior. Module termination policies
are planning inputs as well as phase-evaluation criteria, ensuring that required outcomes shape the durable phase plan.

## State Model

### Plan Phase Status

Plan phases support:

- `active`: the phase currently being worked
- `pending`: future phase not yet active
- `done`: phase objective was achieved
- `partial_failure`: phase made useful progress but could not fully satisfy criteria within constraints
- `blocked`: phase cannot proceed because of a dependency or hard blocker

`done`, `partial_failure`, and `blocked` are terminal phase states. `done` remains the successful completion state.

### Task Status

Tasks support:

- `active`: the task currently being executed
- `pending`: queued work
- `done`: task objective achieved
- `partial_failure`: task made useful progress but did not fully achieve the objective
- `blocked`: task cannot proceed because of a missing dependency, authorization, capability, or prerequisite
- `superseded`: the task was failed or blocked, but explicitly linked replacement tasks resolved its complete
  acceptance intent

Task evaluators decide execution outcomes, but Python stores terminal status and owns supersession reconciliation.
Superseded tasks remain in history with their original evidence and failure reason; they are not erased or silently
converted to `done`.

When a task is split into replacement work, each replacement declares:

- `replacement_of`: the UID of the failed or blocked parent task
- `supersedes_criteria`: the parent acceptance-criterion IDs resolved by that replacement

Python marks the parent `superseded` only when every parent criterion is covered and all linked replacements are
`done` or `superseded`. A replacement that is pending, active, failed, or blocked keeps the parent unresolved. Tasks
without explicit lineage are not treated as replacements based on similar titles or objectives.

For example, one failed combined task can be split into two successful tasks:

```json
[
  {
    "task_uid": "combined-test",
    "status": "superseded",
    "status_reason": "Original task intent resolved by successful replacement tasks",
    "replacement_of": null
  },
  {
    "task_uid": "cookie-test",
    "status": "done",
    "replacement_of": "combined-test",
    "supersedes_criteria": ["criterion-1"]
  },
  {
    "task_uid": "token-test",
    "status": "done",
    "replacement_of": "combined-test",
    "supersedes_criteria": ["criterion-1"]
  }
]
```

## Data Model

### Plan Object

```json
{
  "objective": "Assess the web application",
  "total_phases": 3,
  "assessment_complete": false,
  "phases": [
    {"id": 1, "title": "Reconnaissance", "terminal_status": null, "criteria": "Map reachable attack surface"},
    {"id": 2, "title": "Validation", "terminal_status": null, "criteria": "Validate high-signal hypotheses"},
    {"id": 3, "title": "Reporting Prep", "terminal_status": null, "criteria": "Ensure evidence is complete"}
  ]
}
```

Plans are high-level and do not reference specific tools.

### Task Object

```json
{
  "task_uid": "uuid",
  "title": "Enumerate login flows",
  "objective": "Identify reachable authentication endpoints and store evidence paths.",
  "acceptance": {
    "mode": "coverage",
    "basis": {
      "kind": "snapshot",
      "description": "Authentication endpoints frozen by the prerequisite route inventory task",
      "source_refs": ["artifact:/outputs/example/OP_.../artifacts/route_inventory.json"],
      "snapshot_hash": "controller-populated-sha256"
    },
    "criteria": [
      {
        "id": "authentication-surface",
        "description": "Assess every item ID in the frozen authentication inventory",
        "evidence_requirements": [
          {"kind": "observation", "min_count": 1},
          {"kind": "artifact", "min_count": 1}
        ]
      }
    ]
  },
  "evidence": ["/outputs/example/OP_.../artifacts/recon.txt:42"],
  "phase": 1,
  "status": "pending",
  "status_reason": "Created from initial recon evidence."
}
```

Tasks are concrete units of work. Their acceptance manifest is required and immutable after creation. A `procedure`
basis declares methods, positive numeric limits, a first-limit stopping condition, explicit gap recording, and an
`output_kind`. Use `inventory_manifest` for finite inventories and `artifact` for workflow maps, reports, and other
files. A coverage task consumes a version-1 JSON inventory through a `snapshot` basis. Python hashes that manifest
when the task is created and rejects missing, changed, or incomplete prerequisites.

Inventory manifests use this shape:

```json
{
  "schema_version": 1,
  "items": [
    {
      "id": "login-name-parameter",
      "target_id": "target-1",
      "kind": "parameter",
      "value": "POST /login name",
      "attributes": {}
    }
  ],
  "unassessed_gaps": []
}
```

Inventory item `kind` is one of `endpoint`, `parameter`, `workflow`, `service`, or `technology`. Store item-specific data,
such as discovered parameters, in `attributes`. The executor receives this exact contract whenever a criterion
requires `inventory_manifest`; ordinary JSON outputs must use the generic `artifact` evidence kind.

Use `get_inventory_item` to read one manifest item by its exact `item_id`, or to narrow items by exact `kind`,
`endpoint_id`, `target_id`, or `value`. The tool returns a matching item with its manifest reference and digest, or a
bounded list of IDs when selectors are ambiguous. It reads only current-operation manifests and does not rewrite them.
Task evaluators can use it only with their controller-approved snapshot manifest, and the tool rejects a changed frozen
snapshot.

Web discovery tasks should prefer deterministic manifest production. Pass `--inventory-manifest` (or the additive
`inventory_manifest` tool argument) to `specialized_recon_orchestrator` or `auth_chain_analyzer` while retaining their
normal output. The generally available `recon_output_to_inventory_manifest` tool converts katana, feroxbuster, ffuf,
gobuster, dirsearch, httpx, gospider, client-bundle extraction, and plain URL-list artifacts; the source artifact
remains unchanged. It recognizes the `client_bundle_inventory_v2` extraction artifact and converts its target-scoped
API paths and SPA routes. URL-list auto-detection samples at most the first five non-empty lines before the converter
processes the complete artifact. It also accepts an existing inventory manifest as `source_artifact` and writes a
distinct, validated manifest copy; manifest input bypasses recon parsing and preserves its target IDs and inventory
structure for controller validation.

For a web phase-1 task with the declared `inventory_synthesis` controller contract, Python collects the artifact
evidence from its completed mapping workstreams and consolidates supported recon outputs and existing manifests into
one validated inventory manifest. This deterministic task does not invoke an executor agent; unsupported source
artifacts are reported in controller diagnostics and do not discard valid contributions.

Before an inventory is frozen, Python extracts same-scope navigation and form destinations from current-operation HTML
artifacts and merges unambiguous missing routes. Fan-out then dispatches by kind: endpoints and their parameters share
route tasks, workflows and services receive matching assessment tasks, and technologies receive component-validation
tasks. An exhausted snapshot with explicit `unassessed_gaps` creates one bounded inventory-refinement task.

## Controller Loop

The controller runs this loop:

1. Load the current plan.
2. If no plan exists, run `plan_creator`, then apply the configured critic/revision cycle before storing an approved
   plan. A final critic rejection fails the workflow without persisting the draft.
3. If a plan was previously marked complete at startup, reopen it: only `assessment_complete` is reset, and phase
   `terminal_status` values are kept (display state is derived from tasks, never stored). A completed plan is
   reworked only through the global selector below.
4. Select the next work globally over all non-terminal phases (there is no current or active phase and at most one
   globally active task): the active task if one exists; otherwise the globally best pending task under the
   effective work-selection direction (`coverage` ascending phase, `impact` descending, or `auto`, which switches
   from coverage to impact once remaining budget drops strictly below 30%); otherwise the earliest input-ready,
   non-exhausted creator-eligible phase for task creation; otherwise a drainable phase in work-selection
   direction; otherwise the first open phase in that direction.
5. Run the active task first when one exists.
6. Activate the globally selected pending task, including a pending `phase_evaluator` task created on a drain.
7. With no pending or active work, run task creation for the creator-eligible target phase. Creation is gated on
   input readiness per `task_creation_mode` (snapshot, hypothesis, finding, and objective dependencies defer until
   their inputs exist or prior phases are terminal) and on a per-fingerprint creation ledger, so a repeated
   empty creation does not loop. Missing snapshot prerequisites reject dependent coverage tasks; the repair pass
   creates a bounded inventory task in the creation-target phase first.
8. Once creation for a fingerprint has drained (no new pending work), Python creates a fresh `phase_evaluator`
   task (priority -1, selected last) for that drain and runs it through the normal task path. The evaluator
   returns `continue`, `done`, `partial_failure`, or `blocked`; Python marks the phase terminal when the verdict
   is terminal, and a later drain creates a new evaluator task. Controller-owned phases drain through direct
   classification instead of generic creation or evaluation.
9. With no creator-eligible or drainable phase and inputs still not ready, defer: the loop re-selects globally
   instead of closing a phase prematurely. A persistent no-progress signature raises a workflow invariant error.
11. For each active task:
    - run `task_prompt_builder`, then apply the configured critic/revision cycle
    - validate assigned credentials and establish the opaque authentication context after prompt approval and before
      creating the executor; the controller then appends the validated credential IDs to the executor prompt, while
      an unsuccessful required authentication setup ends the task as a coverage gap
    - create one `task_executor` agent with restricted tools
    - run `task_executor` and require one atomic terminal acceptance submission for every frozen criterion
    - validate typed evidence references and exact coverage of frozen manifest item IDs before persistence
    - if criterion IDs are missing, skip semantic evaluation and return the exact missing IDs to the retained executor
    - once the ledger is structurally complete, publish its concrete summaries as one operation observation and run
      `task_evaluator` as its semantic evidence critic
    - treat the semantic evaluator verdict as terminal because the atomic acceptance ledger is immutable
    - stop the executor event loop immediately after complete acceptance is stored
    - after the configured cycle limit, Python marks the task with the evaluator's final status and reason
    - loop back to global next-task selection
12. When all phases are terminal, Python marks the plan complete and emits the completion `termination_reason` event for UI consumers.

Controller-owned inventory synthesis and web baseline tasks bypass prompt building and executor creation. Their
credential validation and authentication setup run after controller ownership is confirmed and before the controller
executes the task.
Prompt building sees assigned authentication metadata as pending validation and excludes prior setup results and
credential IDs. This ordering preserves more of a short-lived session for execution.

Final report generation receives the workflow completion status before it runs. If the plan has not reached
`assessment_complete=true` or the termination reason is not `complete`, the report is marked as incomplete and states
that findings, observations, validation counts, and target coverage are partial. The progress value itself is reported
unchanged from budget utilization.

Task prompt refinement is controlled by `CYBER_WORKFLOW_TASK_PROMPT_REFINEMENT_ITERATIONS`, which defaults to three
critic reviews. Setting it to `0` uses the initial builder output without critique. After the configured JSON retries,
an unavailable or malformed builder/critic response, or a non-scope prompt defect that survives one bounded repair,
uses a controller-owned deterministic task template. That template selects no model-proposed optional tools or shell
commands and uses only canonical memory references. It emits `task_prompt_fallback` with a stable reason such as
`task_prompt_critic_invalid_json`. A valid critic response that explicitly identifies a hard target-scope violation
remains `partial_failure`; the executor and evaluator are not invoked for that task.

Task execution cycling is controlled by `CYBER_WORKFLOW_TASK_EXECUTION_CYCLES`, which defaults to three normal
executor passes and has a minimum of one. `CYBER_TASK_EVALUATOR_MAX_CORRECTIONS` independently allows one
evaluator-directed evidence repair by default; set it to `0` to finalize actionable evaluator feedback without a
correction pass. `CYBER_TASK_ACCEPTANCE_MAX_CORRECTIONS` separately governs terminal acceptance schema or evidence
repairs.
The legacy instruction-based correction path applies only without an explicit repair object.
`repair.kind: none` does not enter the
legacy instruction-driven correction path merely because explanatory or conditional instructions are present.
Legacy responses without a repair object retain the bounded instruction-based fallback. This does not
turn a rejected classification into `done`; the evaluator's terminal failure remains recorded.
Acceptance evidence is stored as portable `artifact:artifacts/<file>` references, and every result declares whether
it is negative, observational, a new finding candidate, or evidence for an existing finding. The task-executor agent
and conversation are retained when no valid complete acceptance ledger was
recorded. Once the atomic ledger passes structural validation, one short-lived semantic evaluator returns the terminal
`done`, `partial_failure`, or `blocked` verdict; immutable acceptance results are not replayed through another pass.
Python may later reconcile a failed or blocked task to `superseded` when explicitly linked replacement tasks resolve
all of its criteria.

Hypothesis producers are identified by the frozen `hypothesis_set` evidence requirement. Sharing a
hypothesis-producing phase or inventory snapshot does not make a validation task a producer. Missing or invalid
producer output uses a deduplicated repair task: pending repairs are activated, active repairs resume, and terminal
repairs are not rerun. The original producer contract remains unchanged.

For a task scoped to one frozen endpoint, an inventory manifest is supporting scope context only: it cannot close the
task by itself. The acceptance submission may retain that context alongside one or more route-specific artifacts (for
example, the captured response or a task-local hypothesis artifact). Endpoint recovery guidance lists the
route-specific artifacts eligible for submission separately from manifests that remain scope context and do not
contribute to endpoint acceptance.

Finding-validation manifests should normally use `artifact:` references. For compatibility, an existing absolute path
inside the current operation output root is accepted and canonicalized to an `artifact:` reference; paths outside the
operation root and missing files are rejected.

Correctable tool invocation failures receive one bounded recovery turn in the same retained executor conversation.
The executor may inspect or create prerequisites, continue independent work, select another executable, and make a
bounded number of corrected invocations. A correction must change the failed input; an identical failed call is blocked.
When the exact tool-repeat guard stops an executor, Python records the normalized loop signature across retained
executor cycles. The task receives at most one changed-procedure recovery prompt. That prompt prohibits the prior
tool/input cycle and requires a materially different evidence action. If any tool loop recurs, the task is terminally
marked `partial_failure`; Python does not create an equivalent replacement task. A replacement is appropriate only
when a separately planned prerequisite, target state, or method is required, and it must use `replacement_of` and
declare the parent criteria in `supersedes_criteria`.
Validation failures from structured memory and acceptance tools are correctable, but repeated equivalent failures are
counted across retained executor cycles and terminate the task deterministically.
Acceptance corrections identify prerequisites: executors create a finding before a candidate disposition, create
durable evidence before citing it, or repair a malformed version-1 inventory before submitting changed acceptance.
The persisted acceptance ledger is authoritative after each actor and recovery pass. A later complete or idempotently
replayed acceptance supersedes earlier rejected attempts; repeated-rejection termination applies only while frozen
criteria remain missing.
Generic startup and dependency failures quarantine only the failed executable for the current operation. Other
executables and durable operations remain available, but failed output cannot be cited as successful evidence.
Recovery does not consume an actor/critic pass;
if it remains unresolved, Python marks the task `partial_failure` without asking the evaluator to approve it. Evaluators
receive controller-observed tool outcomes and treat them as authoritative over contradictory worker narration.

Output-token truncation uses one controller-selected recovery invocation. If existing canonical references already
satisfy the frozen evidence requirements, only the terminal closure tool is available. Otherwise, exactly one
evidence-producing tool invocation is allowed, and it progresses only when it creates a new artifact, memory, or
finding reference. Successful reads, catalog lookups, and reasoning without new durable state do not count.

Target binding is type-aware. Explicit service authorities must match assigned scheme, host, and effective port;
network hosts may bind through CIDR membership; filesystem locations must remain below their resolved assigned root;
and logical IDs or unambiguous relative locations resolve to their assigned target. Finding persistence may correct a
unique one-edit hostname typo to the registered authority for record consistency, but task execution scope remains an
exact boundary and never receives fuzzy authorization.

Every `store_finding` call requires at least one durable artifact reference and returns canonical `finding_ref` and
`verification_task_ref` values. Python links the finding to the currently active source task and creates one narrow,
controller-owned `finding_validation` task. Before the first planned finding-validation phase, the task is assigned to
that future phase; during or after a finding-validation phase, it remains in the current phase. The linked task must
call
`record_finding_validation`; only an evaluator-approved confirmation is promoted to a verified finding. Failed or
unfinished validations remain visible in the final report under **Findings Requiring Validation**. Explicitly replanned
finding validations receive prior outcomes and evidence as historical context and still collect fresh evidence.
Secret-exposure assertions retain a redaction-safe line and column locator tied to the source artifact fingerprint;
the matched value itself is not copied into workflow metadata. Legacy candidates derive a locator only when the source
artifact still matches its stored fingerprint. Evaluators and report agents can inspect operation artifacts with the
read-only `read_artifact` and `search_artifact` tools.
`search_artifact` scans the full file for literal or regular-expression matches, returns bounded excerpts with line
and column positions, and uses `next_match_offset` to page through additional matches. Its `context_lines` parameter
accepts 0 through 10 surrounding lines on each side of a match (default 2); zero returns only the matching line.
Task-executor tool recovery counts corrected calls by model response, so several calls emitted together consume one
correction attempt. Report and other read-only
agents use `CYBER_WORKFLOW_ARTIFACT_READ_LIMIT` (default four reads per agent invocation). Authentication and provisioning
worker searches instead use `CYBER_WORKFLOW_FLOW_REFINEMENT_SEARCH_LIMIT` (default 16): workers receive
that many searches total, while flow critics receive that many per distinct authorized artifact and a total
scaled by the artifact count. New worker attempts and critic invocations receive fresh counters; repairs within
a worker retain its allowance. Synthesis after exhaustion keeps artifact access closed.
Search output remains bounded; searches with no matches consume allowance. Worker artifact reads
retain their existing pagination limits. A task evaluator may read
only controller-authorized task evidence and frozen acceptance artifacts. It receives up to
`CYBER_TASK_EVALUATOR_ARTIFACT_PAGES_PER_FILE` pages per artifact (default four), with its total derived from the
number of distinct authorized artifacts; each evaluator page is limited to 200 lines and 5% of the resolved input
context window at four UTF-8 bytes per token, clamped from 8 KiB through 64 KiB. When a line read reaches its byte
 limit, `read_artifact` returns the bounded content as a successful partial page with `truncated: true`,
 `next_start_byte`, and a `pagination` object containing the exact `path`, `start_byte`, and `max_bytes` for the next
 non-overlapping byte page. Reaching a page limit directs the evaluator to another authorized artifact; only total
exhaustion or a repeated denied read stops evaluation.

Finding-dependent task creation consumes only verified findings. The controller advertises and validates canonical
`finding:<uid>` references, and normalizes an eligible bare finding UID to that canonical form before persistence.
Unresolved and failed-validation candidates remain unavailable to downstream task creation; controller-owned
finding-validation tasks handle their lifecycle.
Before artifact reads, the controller provides a deterministic digest with each artifact's byte size. Artifacts larger
than the evaluator's page budget remain searchable and can be read through explicit byte pages. Evaluators use
the acceptance summary, controller-observed outcomes, and compact artifacts for routine review.
When a review agent emits several tool calls in one model response, the controller executes them in order and stops
the batch after the first failed call. Remaining calls receive a skipped result and do not consume evaluator evidence
read allowance.
The general reader and searcher accept one file per call. When either receives an in-scope directory, it returns up to
25 immediate eligible file references so the agent can retry with a specific artifact; bounded evaluator searchers
list only files authorized for that evaluator.

Target-owned artifacts are also checked for broad secret-exposure patterns. The detector retains a secret type,
SHA-256 fingerprint, and source line/column location in workflow state; raw values remain solely in the evidence
artifact. A match from a
successful, target-scoped tool outcome creates a validation-required finding candidate. Local context, user input,
and unproven artifacts do not qualify. Independent validation must re-establish exposure without using the secret to
access another system.

Operation-objective candidates use a separate lifecycle. `store_objective_candidate` creates an
`objective_validation` task, and `record_objective_validation` records confirmed, rejected, or inconclusive objective
status with confidence and artifacts. Candidate registration rejects values absent from the cited artifact and values
that violate structured flag constraints (`--flag-format` / `--flag-length`, persisted on the operation). In CTF mode,
`discover_flag_candidates` deterministically scans artifacts for braced flags and standalone 64- or 128-character hexadecimal
flags (or only the configured format when set), then returns opaque candidate references. Objective validation never
changes a vulnerability finding's resolution. For flag objectives, Python enforces configured format and exact-length
constraints and requires at least 80% confidence for confirmation. Reports show these results under **Objective Validation**, outside vulnerability counts.

After creating or durably changing a plan, the controller also emits a standard `output` event containing the
objective and the `terminal_status` (or `unevaluated`) of every phase. These snapshots appear in interactive and headless output.
Unchanged plan reads do not emit an event, and display failures do not interrupt persistence or workflow execution.

## Budget Policy

There are no per-phase budget caps. Budget progress is global: the controller raises `BudgetLimitReached` when the
global budget limit is reached, and in `auto` work-selection mode it switches from coverage to impact once remaining
budget drops strictly below 30%. Phase evaluation may return `continue`, `done`, `partial_failure`, or `blocked`
based on phase evidence and durable task state; no phase is closed or deferred solely because global budget progress
crossed a proportional threshold. Reporting and evaluation reserves cover tokens and cost only, and budget may be
exceeded while required reporting and evaluation completes.

## Tool Policy

Worker agents receive restricted tool lists.

Core tools are always available to appropriate workers:

- shell and execution helpers
- memory retrieval and storage tools
- browser/channel/OAST basics when included in core runtime setup
- `tool_catalog`

Optional tools are selected as needed:

- module-specific tools
- MCP tools
- any other discovered non-core tools

The controller may also make built-in optional tools available from persisted task-contract metadata. These
controller-owned rules inspect only declared procedure output kinds and acceptance evidence requirements; they do not
infer needs from task titles or objectives. For example, a task that produces or requires an `inventory_manifest`
receives the converter plus the available direct producers `specialized_recon_orchestrator` and
`auth_chain_analyzer`. This supplements, rather than replaces, the
prompt-builder's optional-tool selection. Shell-command selection remains separate.

Selection happens in two passes:

1. Python narrows candidates based on objective, phase/task context, available tools, MCP metadata, and memories.
2. A prompt-builder agent sees separate `core_tools` and `optional_tools` TOON catalogs, then selects the final
   applicable optional tools and memory references. Core capabilities are supplied automatically and are not returned
   in the prompt-builder's `tools` selection. If a model nevertheless returns a core tool in either selection field,
   workflow normalization silently removes it because the executor already receives that tool. The controller-bound
   `record_task_acceptance` terminal tool is also supplied automatically and is removed from either selection field.

When shell is available, the prompt-builder also receives a compact `shell_commands` TOON catalog containing installed
command names, bounded descriptions, and capabilities. The builder may select
every tool and command reasonably applicable to the task, including capabilities that overlap across native, optional,
and shell methods. Overlap, apparent redundancy, and selection count are not critic rejection reasons; selection makes
a capability available without requiring its use or excluding another method. Selected commands do not restrict shell
execution or replace runtime `tool_catalog` discovery. The builder should return optional tools in `tools` and
command-line programs in `shell_commands`; workflow validation tolerates either selection list and normalizes
recognized names into their correct runtime categories.

Prompt-builder agents also receive compact task history. Successful tasks become useful context for prioritizing similar paths, while `partial_failure` and `blocked` tasks provide dead-end context so workers can pivot without rewriting module prompts on disk.

`create_tasks` is exposed only to task executors that may create follow-up work. Task creators and other workflow roles
receive no plan/task mutation tool.

## Task Creation

Task creators return typed `TaskProposal` batches and Python submits them through the same controller-owned validation
and persistence service used by the `create_tasks` tool. Task executors retain that tool for contracted discoveries.
There is no separate
active-task fetch tool; active task context is selected by Python and included in the task executor prompt. Agents
submit flat `TaskProposal` objects, and Python compiles each into a controller-frozen acceptance contract containing a
basis, source references, unique criteria, and evidence requirements. The rules are:

- create one task per cohesive actionable deliverable; Python expands inventory snapshots by target and normalized route
- omit phase, status, task evidence, target scope, and the nested acceptance contract
- provide exactly one criterion description; Python generates its ID and evidence requirement in the frozen contract
- provide procedure methods and positive limits, or provide existing snapshot references; snapshot-only limits and
  output kinds are ignored
- use only controller-advertised canonical procedure capabilities in `methods` (for example `request`, `crawl`, or
  `analyze`), never raw tool names such as `shell`; when no such capability or eligible snapshot exists, Python
  blocks task creation before model retries
- omit `target_ids` for all targets or provide exact IDs for a subset
- do not create duplicates; Python also skips proposals with an exact frozen contract match
- do not reduce task coverage based only on likelihood or convenience
- create prerequisite inventory work before dependent coverage tasks
- create a follow-up task for discoveries outside an active task's frozen manifest
- when replacing failed or blocked work, set `replacement_of` to the parent task UID and list the resolved parent
  criterion IDs in `supersedes_criteria`
- use replacement lineage only when the new task resolves the parent's acceptance intent; unrelated follow-up work
  must remain unlinked

Snapshot references use explicit `task:<uid>`, `memory:<id>`, `artifact:<path>`, or `finding:<uid>` namespaces. A
snapshot that resolves to a canonical inventory automatically becomes coverage work. For procedures, Python generates
target and active-phase source references, injects fixed stopping and gap policies, defaults `output_kind` to
`artifact`, and generates readable unique criterion IDs from descriptions.

Inventory-wide or otherwise moving collections must first be frozen as canonical snapshot references. Procedure tasks
may still use narrow, bounded methods alongside snapshot tasks in the same `create_tasks` submission.

Set procedure `output_kind` to `inventory_manifest` only for a canonical versioned inventory. Snapshot work uses
generic durable evidence, so assessed-negative coverage can be supported by an artifact or operation memory without
requiring a vulnerability finding.

Inventory coverage groups endpoint and parameter/query entries with the same target and normalized URL path. Each
route becomes an independently executable task; workflows, services, non-URL entries, and other inventory units remain
isolated tasks. The configured or detected context window is only a safety limit ensuring one route fits its prompt. It
does not increase the number of routes assigned to one executor.

For example, `/login` and its username/password parameter entries share one retained executor, while `/security` is a
separate task. Stateful workflow entries remain individually bounded so browser and cookie state stay focused.

Python decides when any pending task becomes active.

`create_tasks` returns structured JSON containing `complete`, `created_count`, and `duplicate_count`. It does not
activate pending tasks or return active-task XML. Exact task identities and completed snapshot item filtering are
scoped to the creation-target phase: reuse of one inventory in a later phase creates new work for that phase. A duplicate-only
result does not close the retained creator tool, so a bounded correction can still create actionable tasks.

Shell command arrays are fail-fast: sequential arrays stop at the first failed command, while parallel arrays finish
already-started commands and return an error if any command failed. Every command retains its exit code, standard
output, and standard error. The shell tool does not expose an option to mask failures.

## Evaluation

Task and phase closure is evaluator-driven but Python-applied.

```mermaid
flowchart LR
    C[Task acceptance contract] --> E[Retained executor]
    E --> R[record_task_acceptance]
    R --> G{Python completeness gate}
    G -->|missing criteria| E
    G -->|complete| M[Publish operation memory]
    M --> V[Semantic evidence evaluator]
    V --> S[Python stores task status]
```

The executor submits one terminal status for the frozen criterion: `satisfied`, `assessed_negative`, `inaccessible`,
`excluded`, or `duplicate`, plus a concrete summary and evidence references. Python injects the bound task, criterion,
and route coverage IDs, then publishes one
bounded observation per completed task so later prompt builders can select the accepted information without a separate
post-acceptance executor turn. `store_observation` remains available for useful interim facts outside the ledger, and
returns structured JSON with a durable `memory_ref`. When a frozen criterion requires observation evidence, the
executor copies that reference into `record_task_acceptance.evidence_refs`; artifact evidence does not satisfy an
observation requirement. Finding evidence remains separate. Python skips semantic evaluation while criterion IDs are missing and returns the
exact missing IDs to the next executor cycle. The evaluator runs only after structural completeness and decides whether
the referenced evidence actually supports each result; memory is required only by an explicit frozen evidence kind.
Common semantic aliases such as `completed`, `no_finding`, `informational`, and `finding` are normalized to their
canonical status or disposition before validation. Unknown values and invalid or nonexistent evidence references
remain errors.

The controller binds `record_task_acceptance` to the assigned task before creating its retained executor conversation.
The model submits `status`, `summary`, `disposition`, and `evidence_refs`; it cannot select, guess, or replace task,
criterion, or coverage IDs. For `finding_candidate`, Python replaces a supplied placeholder with the sole finding
created by that task. Multiple source-task findings require an unambiguous canonical reference, while
`existing_finding` remains explicit. `create_tasks` remains
limited to new follow-up work and never completes or records acceptance for the assigned task.

Inventory-resolution acceptance may also supply `publication_ref`, selecting one of `evidence_refs` as
the publication. Without it, review selects the single structurally valid publication digest; equivalent
copies are allowed, while different valid digests require an explicit selection. Frozen investigation
inputs are not replacement publications. Review records the selected reference, digest, and per-subject
outcomes in task metadata and an `accepted_publication_bound` event. An exact justified unresolved gap
can complete resolution without claiming request execution or authorization coverage.

Acceptance evidence is immutable. Repeating the same submission is idempotent; a changed publication
requires a fresh publication-repair replacement task and acceptance ledger. Continuations review an
existing resolution publication before starting another worker. Generated artifacts from older code
may require an explicitly requested phase reset when they no longer satisfy the current schema;
historical evidence is not rewritten to satisfy newer validation.

### Acceptance disposition selection

Use the canonical acceptance dispositions as follows. Common semantic synonyms are normalized before strict runtime
validation, but the tool schema advertises only canonical values and unknown values remain invalid.

| Disposition | Use when |
|---|---|
| `finding_candidate` | The current task successfully called `store_finding` and records that new finding. |
| `existing_finding` | The evidence supports an already-recorded finding. |
| `no_vulnerability` | The assigned work produced an assessed-negative result. |
| `observation` | The result is informational and not a security finding. |

Do not use `finding_candidate` solely because a task confirmed a finding created by another task.

`task_evaluator` returns:

```json
{
  "status": "done|partial_failure|blocked",
  "reason": "short evidence-based reason",
  "instructions": "prescriptive next-cycle guidance"
}
```

For an actionable `partial_failure`, the controller uses `instructions` as critic guidance in a bounded retained
task-executor correction cycle. It does not persist instructions as task state or emit them in task completion events.
`done`, `blocked`, and instruction-less `partial_failure` decisions remain terminal.

`phase_evaluator` returns:

```json
{"status": "continue|done|partial_failure|blocked", "reason": "short evidence-based reason"}
```

Invalid statuses are treated as workflow errors.

## Context Management

Short-lived agents reduce dependence on preserving one huge conversation. Each worker prompt is built from:

- base Cyber-AutoAgent system prompt
- module execution guidance
- current plan and selected phase objective
- active task objective, when applicable
- relevant Qdrant memory items
- selected tool names and short descriptions

Task-executor correction cycles start a fresh worker session. Their compact continuation prompt carries the assigned
objective, frozen criterion, latest durable evidence, and required corrective action instead of replaying the prior
tool transcript. Task-creator corrections remain retained within a single creation batch so schema repairs preserve
the rejected proposal intent.

Conversation pruning still protects useful evidence and memory context, but plan/task authority lives in SQLite and Python helpers rather than prompt state.

## UI Events and Telemetry

Tool events still flow through the React event handler. Task activation and task closure are Python workflow decisions rather than model tool calls.

The UI should treat plan/task state as controller-owned state and tool events as supporting evidence.

Every workflow `progress_update` may also include a versioned `health` snapshot. `progressPercent` continues to mean
budget utilization; health measures the current plan, phase, and task state against an optimal successful operation.
Successful work scores highest, active work has a small cost, pending/deferred work has a larger cost, and
`partial_failure` or `blocked` work has the largest cost. A phase marked `done` cannot receive perfect health while it
contains unfinished or failed tasks. Pending future phases do not count as failures.

When the previous phase produced a valid inventory manifest, Python reuses the deterministic task fan-out grouping to
predict the number of tasks expected in the selected phase. Missing fan-out modestly reduces health after that phase
drains. Prediction is telemetry only and never creates tasks or changes workflow state.

Health also estimates whether the remaining assessment coverage fits the remaining budget reported by
`progressPercent`. It compares inventory-weighted unfinished tasks and predicted fan-out with the remaining utilization
budget. Phase 1 has no feasibility penalty; confidence rises by applicable phase position, and a quadratic shortfall
can reduce health by at most 50% in the final phase. This affects health only—`progressPercent` remains unchanged—and
the last assessment health is retained once reporting or evaluation begins.

The event carries diagnostic fields for logs and automation, while terminal interfaces deliberately render only the
rounded score and band, for example `💚 82% GOOD`. The stethoscope distinguishes operation health from progress.
Health bands are `excellent` (90–100%), `good` (75–89%), `degraded`
(50–74%), and `poor` (below 50%). If plan state or health computation is unavailable, the progress event is still
emitted and the interfaces omit the health indicator.

The interactive terminal also retains the latest valid health snapshot in its footer. Completion does not erase that
snapshot; it is cleared when a new operation starts.

## Implementation Components

| Component                    | File                                             | Purpose                                                           |
|------------------------------|--------------------------------------------------|-------------------------------------------------------------------|
| Workflow controller          | `src/modules/agents/multi_agent_workflow.py`     | Python-owned phase/task loop and role-agent coordination          |
| Agent runtime resources      | `src/modules/agents/cyber_autoagent.py`          | Shared memory, handlers, hooks, tool lists, prompt payloads       |
| Plan/task models and storage | `src/modules/tools/memory.py`                    | SQLite persistence and `TaskProposal` compilation                 |
| Base prompt                  | `src/modules/prompts/templates/system_prompt.md` | Methodology, evidence discipline                                  |
| Prompt factory               | `src/modules/prompts/factory.py`                 | Memory guidance and prompt assembly                               |
| CLI entry point              | `src/cyberautoagent.py`                          | Runtime setup, fatal failure handling, report generation, cleanup |

## Summary

The task system now combines durable state with multi-agent execution:

- Python owns state transitions.
- Agents do short, defined work.
- Active tasks run before pending tasks.
- Global budget progress only terminates the run at the global limit and, in `auto` mode, switches work selection
  to impact below 30% remaining budget.
- `create_tasks` remains available for durable work capture.
- Phase terminal states are explicit: `done`, `partial_failure`, and `blocked`. Task terminal states additionally
  include `superseded` for resolved replacement lineage.


### Large tool-result artifact handoff

Successfully externalized text and JSON results return the complete saved artifact reference, artifact ID, and
size without a body preview. Result status, tool-use metadata, and small sibling content blocks remain available.
Agents reuse the saved artifact directly; source data needs saving only when a tool has not already persisted it.
Transformations read the complete saved source and retain its reference. Small results pass through unchanged.
If persistence is unavailable, bounded inline output retains its explicit truncation warning and does not claim
that a complete artifact exists. The shared router applies this behavior to HTTP, network, filesystem, and
runtime-added tools.

Code-owned tools can declare bounded excerpts with `bounded_inline_result(tool)` after the tool decorator.
The router reads this declaration from the SDK's selected tool object, never from tool arguments or results.
Declared results remain inline through the normal maximum character ceiling even when larger than the artifact
threshold. Results exceeding that ceiling retain normal externalization or truncation behavior. Both ordinary
and bounded artifact read/search factories declare this policy; it applies to workers, critics, evaluators,
and recovery readers. No extra character allowance is granted. Serialized response budgets include metadata;
readers fall back to byte pages for oversized lines and preserve UTF-8 boundaries and advancing byte offsets.
An unusable response budget produces an explicit error rather than a stalled empty page.

A shared before-tool guard still blocks string arguments containing an entire exact recorded preview and returns
its complete artifact reference. Reference-only results do not create preview records.
Preview records live in `artifacts/.preview_copies/`, use atomic writes, and survive operation continuations.
The guard reads one record at a time without retaining an in-memory preview collection. Partial excerpts and
rewritten previews are outside this guard's detection scope. Successful acquisition alone does not establish
complete analysis: incomplete processing requires a coverage gap, while zero extracted items or failed optional
formatting alone do not establish failure or workflow unavailability.


### Source acquisition for analysis

Module phase contracts may declare `required_methods_by_workstream`. The web module declares `request` and
`analyze` for `client_side_api`, allowing workers to save missing source data before analysis. Requirements are
merged before acceptance contracts are frozen and checked against runtime capabilities. Other modules default
to no additional methods and may declare their own protocol-appropriate requirements.

Acquiring source data within the declared methods and target scope is discovery preparation, rather than
security-control testing. Workers process complete saved artifacts. Continuations with missing required methods
receive a linked replacement task; the original frozen contract remains unchanged.

### Partial inventory and crawl prompt repair

The web mapping contract enables `allow_partial_synthesis`; other module contracts default to `false`.
After all dependent mapping tasks are terminal, the controller consolidates available evidence into a non-empty
validated inventory even when a workstream failed. The manifest contains `mapping_coverage` entries with each
workstream's completion state, task IDs, statuses, and failure reasons. Incomplete workstreams also appear in
`unassessed_gaps`. Synthesis can succeed while the mapping phase remains incomplete. Later phases consume this
frozen snapshot without treating its gaps as completed work; provisioning can use its registration workflows.

Inventory recovery creates and activates a linked replacement before recording acceptance. The original frozen
contract remains unchanged. Empty or invalid inventories still block dependent work.

Scope-only prompt repairs preserve selected tools, shell commands, and memories. Explanatory notation such as
`scheme://host:port` does not assert an executable target. Concrete addresses remain subject to scope validation.
Tools are selected by relevant capabilities and scoped invocation: `specialized_recon_orchestrator` is appropriate
for bounded crawling even though it offers other reconnaissance capabilities.

Web bundle extraction retains wildcard routes and unresolved templates in `route_candidates` metadata. They do
not become actionable endpoints or workflows; syntax fragments are discarded. The same classification applies
when consolidating saved extraction results and inventory fragments.
## Consistent task policy and recovery

The prompt builder, critic, and executor receive the same controller-owned task policy. Module task policies
distinguish target access from the operation workspace and preserve inventory outputs without authorizing
adjacent investigation. Explicit user restrictions remain authoritative. Web reconnaissance continues to use
supplied test credentials, prohibits automatic registration, and limits verification to authorized read-only work.

Execution proof and terminal acceptance are separate. Validated controller receipts resolve execution requirements
even when acceptance is missing. Acceptance repair uses retained evidence; execution repair permits only unresolved
requirements against frozen subjects. Artifacts alone do not resolve execution proof. Recovery sections require an
explicit controller recovery trigger rather than unrelated planning metadata.

Controller-reported execution diagnostics carry distinct reasons, and prompts route on the reason rather
than collapsing them: `missing_output` and `unresolved_lineage` mean execution matched and only
publication remains (publication-only, tool-restricted to retained-evidence inspection and publication
actions); `missing_execution` (resolver reasons `missing_request_execution`,
`subject_or_request_mismatch`, `missing_capability`, `request_mismatch`) means execute only the frozen
method and subject; `missing_identity` means exercise only the named missing identities, reusing verified
acquisitions. `contract_inconsistent` and `source_error` are blocked and must not be repaired by guessing.
Lineage is producer-recorded structured data on task-local tool outcomes, re-validated by the controller
for subject, identity, schema, and digests; agents never reconstruct lineage, call a receipt tool, or
infer browser identity from HTTP authentication. Browser identity is verified per bound credential from
structured task authorization.


### Worker authentication and registration completion

Browser workers call `capture_browser_authenticated_context` after login; `validation_url` is optional.
Python selects the most recent successful same-target GET containing the required headers, or matching
session cookies for cookie-only authentication, and validates the captured context by replay. If no such
request is available, the error asks for a normal signed-in browser action. Login submissions and visible
signed-in state alone do not validate reusable context. API and other credential workers retain their
existing authentication paths.

The exact runtime validation URL stays in sensitive operation context. Reusable flow descriptors contain
only a query-free validation URL that independently validates, or an empty URL. An empty descriptor URL
therefore does not mean the runtime context is unavailable. Observed control labels retain their original
Unicode text, including spaces, punctuation, and emojis; submitted values are forbidden step properties.

Successful registration credential storage is task-local evidence even when the credential has shared
scope. Functional success and flow mapping approval are separate outcomes: a mapping repair must not
create another account or repeat login. Critics check observed controls and ordered transitions; unknown
field requiredness remains unclassified. A mapping gap records whether the functional action succeeded.

Authentication workers retain exhausted attempts in task recovery metadata by target and credential.
The operation and task scope come from the durable task record. Re-entry and continuation cannot restart
an exhausted identical attempt, but may try another eligible credential. The default remains three
actor/critic cycles. Valid contexts can still be refreshed when required.

Mapping tasks may submit optional `execution_gaps` through `record_task_acceptance`, using
`disposition: observation` and `status: inaccessible`. Entries contain `requirement_id`, `item_id`,
`identity`, `reason` (`unsafe_to_execute` or `identity_unavailable`), `explanation`, and an artifact
`evidence_ref` also present in `evidence_refs`. The artifact is preserved as task-owned evidence.
This records incomplete coverage without creating acceptance receipts. Mapping remains partially failed.
When all outstanding item/identity pairs have gaps, automatic execution repair is suppressed, including
on continuation. Other coverage still requires execution; later controller execution proof takes precedence.
Historical failures are not backfilled or reset automatically.

Gap identities use controller-bound credential IDs, `anonymous` for an anonymous assignment, or
`role:<name>` when the assigned role has no bound credential. A missing authenticated identity must
not be reported as missing anonymous coverage.

The web planning policy names the dedicated mapping phase **Unauthenticated and Per-Role Mapping**.
Its criteria cover anonymous execution and one account per role, including authenticated path discovery.
Authorization comparisons and enforcement conclusions belong to hypothesis-driven testing. This guidance
applies to newly authored or explicitly revised plans; historical phase titles and criteria are not rewritten.

Web and web_recon planning prose refers to prerequisite work by logical purpose, such as the
hypothesis-generation phase or evidence from safe security verification. Numeric phase IDs remain in
structured workflow records; dependencies and evidence use structured metadata, task IDs, and artifact
references. Logical prose references remain meaningful when the controller inserts a provisioning phase.
Web hypothesis generation uses the `hypothesis_generation` technique context. Web_recon access-context
mapping uses `reconnaissance`; its safe security verification phase uses `vulnerability_verification`.

After a role context is validated, web and web_recon schedule supplemental discovery once per target
and role. Its frozen procedure requires bounded authenticated crawling plus request and client/API
analysis. One acceptance criterion requires both crawl execution evidence and a supplemental inventory
publication. Retain identity-use evidence, seeds, limits, visited URLs and discovered paths. Known-request
replay or anonymous crawling alone cannot complete authenticated discovery; unavailable authenticated
crawling leaves coverage incomplete. Subsequent tasks consume the new inventory while existing snapshots
remain frozen. Newly created tasks receive this contract; historical tasks are not rewritten.

Phase evaluation preserves the full phase title and criteria. Explicit phase requirements govern phase
completion; structured assignments govern individual task obligations. A phase requirement absent from
the assigned tasks or their evidence is an unresolved planning gap, not grounds to ignore the requirement
or impose it on unrelated mapping tasks. A title alone does not create additional requirements.

Role discovery is independent of credential availability. Inventory items may include
`attributes.role_declarations: [{"role": "admin", "evidence_refs": ["artifact:artifacts/contract.json"]}]`.
Declarations are scoped by the item's target_id. Completed inventory publications contribute role
provenance to mapping fan-out; unavailable identities remain incomplete coverage. Hypothesis identity
prerequisites need not exist in the catalog and do not add role declarations or authorize registration.

Role declarations are optional and additive to the inventory schema. Repeated declarations of the same
role merge their artifact provenance without changing the source publication. Evidence references must
resolve inside the current operation; available evidence does not independently prove a role or policy.
Producers and reviewers must ground declarations in contracts, client logic, responses, or supplied
specifications. A path name alone is a discovery lead. Credential metadata counts include unavailable
lifecycle states; session readiness is checked at execution. Missing credentials never authorize another
role, anonymous fallback, account creation, or privilege changes.

For example, a declared `reviewer` role with no credentials still receives one mapping assignment.
Authentication failure leaves that task partially failed with its role and reason retained. A hypothesis
may separately require a future `editor` identity; publishing it neither adds `editor` to mapping nor
requires logging in during generation. Full discovery behavior requires newly produced inventory data;
no historical artifact rewrite or automatic operation reset is performed.

Source resolution distinguishes isolated URL candidates from evidence-backed navigation declarations.
Rendered links and caller-derived bindings can establish declared requests without execution proof.
Synthetic placeholders require supported source expressions and explicit gaps when inputs remain unresolved.

Authenticated discovery can invoke Katana through `authenticated_mapping_tool` with `depth`,
`max_items`, `duration`, and `output_file` options. Alternatively, prepare mapping authentication
and pass its `material_ref` to `specialized_recon_orchestrator`. Authenticated calls bypass anonymous
recon caching and use scoped Katana crawling. Query-based authentication remains unsupported by this
crawler and must use another authentication-capable runtime tool.

Feroxbuster and Gospider are also built-in `authenticated_mapping_tool` adapters. Both accept
`depth`, `duration`, `output_file`, and `seed`; Feroxbuster additionally requires `wordlist`, a local
file path. For example, invoke `authenticated_mapping_tool` with `tool_name="feroxbuster"`,
`url="https://app.example/"`, the selected `credential_id`, and
`inputs={"wordlist": "/usr/share/wordlists/common.txt", "depth": 2, "duration": 60}`.
Use `tool_name="gospider"` with `inputs={"depth": 2, "duration": 60}` for linked navigation.
These adapters reject `max_items` because their CLIs do not provide an equivalent item limit.
They require origin-wide credentials: path-scoped credentials remain a coverage gap. Private raw
request files carry authentication; a local origin gate prevents cross-origin requests and redirects,
including HTTPS CONNECT tunnels. The gate requires permission to listen on loopback. Configured
HTTP/HTTPS proxies are forwarded through the gate; authenticated or non-HTTP upstream proxies are
currently unsupported and leave a coverage gap. Neither adapter supports query-based authentication.
Output formats are `feroxbuster` and `gospider_text`, respectively, for inventory conversion.

The authenticated orchestrator uses Katana without anonymous fallback or cached anonymous results.
Its result retains `recon_result_v1`; the original JSONL is stored beside the requested result file
with a `.katana.jsonl` suffix so inventory provenance is not overwritten by result serialization.

Supplemental authenticated mapping binds crawl requirements to registered target IDs.
Unresolved or ambiguous credential targets leave a planning coverage gap. Existing frozen tasks
retain their contracts across code updates; use a fresh operation or explicitly reset mapping
to exercise corrected task generation.

Supplemental authenticated crawl acceptance requires controller-recorded dispatch of the selected
credential's validated material in the same operation and task. Built-in authenticated crawling and
runtime MCP injection record this internally. Shell commands can pass the prepared headers or
request JSON file directly as an option; the controller checks the live context, file contents,
command boundary, and target before dispatch. Header-file handoffs must include all authentication headers; a cookie-only context can use the
cookie file. Query authentication requires the request JSON material for shell handoffs. MCP
bindings must cover every authentication-bearing header and query field; partial bindings cannot
satisfy identity proof. Preparation, filenames in output, anonymous
crawls, and identity use in an unrelated command do not satisfy the requirement. Opaque scripts or
derived configuration without correlatable dispatch remain unproven; no agent receipt tool is needed.
Dispatch proves execution configuration, not that a server enforced authentication or that a finding
is supported. Durable crawl output and validated inventory publication remain required.

Authenticated crawl receipts retain producer artifact references independently of identity-bound
invocation inputs. Native crawl results expose raw crawl and inventory publication references;
continuation recovery uses the same task-local provenance checks as normal execution.

On controller session startup, active tasks in the resumed operation return to pending in one
transaction before task selection or authentication setup. Task contracts, evidence, acceptance
records, and recovery state remain intact. The controller emits `interrupted_tasks_reset` with
task IDs and phase IDs, and rejects activation while a different task remains active.

Authenticated discovery commands must expose the crawler process outcome. A shell pipeline or trailing
successful command can hide failure, so these commands do not establish authenticated crawl receipts.
Run the crawler separately and inspect its durable output afterward. Structured request/response
output is preferred (for Katana, `-jsonl`); distinguish discovered URLs from executed requests and
retain available methods, response status, capture references, limits, and termination outcome.

Before a web mapping phase completes, the controller checks completed supplemental publications for
unassigned inventory subjects and invokes task creation for uncovered groups. If task creation cannot
cover those groups, the phase remains partially failed. Assignment checks can recognize unchanged
request declarations in earlier frozen snapshots; they do not rewrite those snapshots or task records.

Concrete SPA routes in published client-bundle analysis create separate interactive exploration tasks
in the same mapping phase. Validated inventory items can also declare login-dependent UI through
`attributes.interactive_discovery = {"required": true, "evidence_refs": ["artifact:..."]}`.
Assignments deduplicate by target, role and URL, preserving completed HTTP crawl tasks. Interactive
attempts request depth 2, at most 500 surfaces and two minutes; missing identity or unexercised
coverage remains incomplete. The built-in browser path establishes a fresh verified login for the
assigned username/password identity; an HTTP-only context cannot satisfy its execution requirement.

The controller bounds built-in browser exploration before tool dispatch. Navigation and action attempts
share one surface counter; new navigations advance depth from the current surface, while returning to a
known surface restores its recorded depth. Opaque actions conservatively advance depth. The exploration
clock starts at the first admitted browser call. Fixed-duration contracts include subsequent thinking
and tool execution. New contracts credit measured tool/model waits against the base allowance while
enforcing their hard elapsed ceiling; in-flight tools are cancelled at that ceiling.
These are task discovery limits, not reporting/evaluation budget
reserves. Artifact readers, inventory publication and acceptance remain available after the limit.
Limit and identity rejections return typed Strands error results, so the next model call can
process the coverage gap and continue publishing evidence without terminating the operation.
Duration-limit results describe the frozen timing policy and instruct the agent to stop exploration,
read existing evidence, and publish verified discoveries with remaining coverage marked incomplete.
The limit does not establish that a surface is absent, inaccessible, or unsupported.

Runtime MCP interactive tools use `prepare_mapping_authentication` and `invoke_authenticated_tool`
with the actual tool schema's URL and authentication bindings. Direct MCP dispatch is rejected in an
interactive discovery task. The wrapper charges the invocation before forwarding it and bounds its
elapsed execution; configure tool-internal crawl fan-out through that tool's runtime options. The
controller correlates the resulting native tool outcome with task-owned material dispatch and durable
publications. This establishes execution availability, not a semantic UI conclusion: the evaluator
must inspect rendered-page, UI-state or browser-network evidence. No provider-specific adapter is
required. Built-in browser tools establish or refresh their session identity immediately before use;
HTTP context readiness alone does not establish that browser-session proof.

Subject-only mapping execution requirements use their exact frozen subject reference as the
execution-gap item identifier. Inventory requirements retain their frozen item identifiers.
Use reason `limit_exhausted` for a controller limit, rather than claiming unavailable identity.


New interactive tasks freeze max_duration_minutes=5 and max_elapsed_duration_minutes=30.
The latter opts into latency credit: elapsed time minus the union of measured executor model
and tool waits consumes the base allowance. The elapsed ceiling always applies, including to
in-flight tools, and each admitted tool stream is capped at the base allowance so one hung
call cannot consume the remaining hard ceiling; a per-tool cap timeout does not exhaust the
shared window. Authentication setup precedes the initial clock. Contracts without an elapsed
ceiling retain fixed timing. Actor repair cycles share timing state and become publication-only
after exhaustion; retained controller limit artifacts document incomplete execution.
Native browser navigation depth uses structured current URLs and observed links; sibling routes
do not accumulate depth merely because they are visited sequentially. Unknown destinations remain
conservatively bounded. Trace attributes under interactive record timing and exhaustion.

### Accepted publication repair on continuation

A resumed inventory-resolution task with existing acceptance is reviewed before an executor runs,
including when the task is itself a publication repair. Accepted artifacts remain immutable. If the
review requires a changed publication, the controller queues an idempotent successor with a fresh
acceptance ledger and explicit replacement lineage. Parent evidence remains context; parent acceptance
bindings and execution receipts do not become the successor's proof.

The outcome journal retains absolute output-path candidates before truncating display text. The
controller normalizes those paths, checks current-operation ownership, and requires subject-bound
execution plus a validated linked inventory output. A readable artifact or successful page load alone
cannot establish complete coverage. Cancellation without an already recorded reason is reported as
`cancelled`; its source remains unknown, and cancellation still propagates after final cleanup.

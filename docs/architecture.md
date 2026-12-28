# Agent Architecture

Cyber-AutoAgent implements a **Python-orchestrated multi-agent workflow** using the Strands framework for autonomous security assessment.

Web search uses DDGS with `backend="auto"`, delegating engine selection and fallback to the library.
The application retains its existing retry wrapper, sensitive-query checks, and semantic result cache.

## Design Philosophy: Python-Owned Workflow, Focused Agents

The core design philosophy centers on deterministic Python ownership of workflow state with short-lived agents assigned to narrow, well-defined roles.

### Why Python-Owned Orchestration?

Long-lived autonomous conversations tend to accumulate stale assumptions, lose context, and mutate plan/task state inconsistently. Cyber-AutoAgent keeps the durable operation loop in Python:

- plans, phases, and task statuses are stored in SQLite
- Python chooses the next task globally across non-terminal phases
- Python applies task and phase evaluator decisions
- Python controls phase progression under the global budget limit only
- agents handle reasoning, prompt tailoring, task execution, task creation, and evaluation

### Focused Agent Roles

The controller creates agents for specific jobs:

- **plan_creator**: creates or revises an initial high-level plan and infers operation-wide constraints
- **plan_critic**: reviews an initial plan and either approves it or returns actionable revision feedback
- **task_creator**: creates concrete current-phase tasks with finite acceptance contracts from a deterministic
  controller prompt, except for hypothesis-producing and `hypothesis_dependent` phases that construct tasks in Python
- **task_prompt_builder**: reviews core, optional-tool, and installed shell-command catalogs, then selects applicable
  memory, optional tools, and likely commands for one task
- **task_prompt_critic**: approves a proposed task execution prompt or returns actionable revision feedback
- **task_executor**: executes one active task objective and retains its conversation across critic-guided passes
- **task_evaluator**: reviews semantically complete acceptance ledgers and returns `done`, `partial_failure`, or `blocked`
- **phase_evaluator**: runs as a fresh priority -1 task per drained phase and returns phase status: `continue`,
  `done`, `partial_failure`, or `blocked`

Task-creation repair distinguishes schema validity from controller approval. Proposal-local rejection
diagnostics identify an index or affected index list: those proposals remain editable while unaffected proposals retain their
previous values and positions. Batch-wide or unindexed rejections unlock the complete batch, including
its proposal count. Every retry is fully revalidated before any task is persisted. Repeat detection
compares the current effective submission, including corrections preserved by the repair guard.

Module execution guidance supplies operation intent, explicit access boundaries, domain behavior, and evidence rules to
planning and execution roles. The module termination policy, including any advisory recommended minimum phase contract,
is also supplied directly to plan creation, plan criticism,
plan revision, and phase evaluation so required end states become measurable plan criteria. A controller-owned executor
contract keeps individual workers scoped to one task regardless of module.

Each task also has an immutable acceptance manifest. Procedure bases declare machine-readable limits and whether they
produce a generic artifact or versioned inventory manifest; coverage bases freeze one inventory artifact and its hash.
Executors submit an atomic evidence-backed result for every criterion and, for coverage work, one terminal disposition
per manifest item. Python resolves typed artifact, memory, observation, and finding evidence before semantic
evaluation. This preserves broad, cohesive work under one retained executor without allowing moving completion
targets.

### Global Task Selection and Phase-Evaluator Tasks

There is no current or active phase: phases carry only a `terminal_status` (`done`, `partial_failure`, `blocked`,
or `not_applicable`) once evaluated, and display state is derived from tasks. Each loop iteration selects the next
work globally — the single active task, then the globally best pending task, then the earliest input-ready
creator-eligible phase, then a drainable phase, then the first open phase. Pending tasks are ordered by the
effective work-selection direction (`--work-selection` / `CYBER_WORK_SELECTION`: `coverage` ascending phase,
`impact` descending, or `auto` — coverage until remaining budget drops strictly below 30%, then impact; CTF mode
defaults to `impact` when neither is set), with credential-replacement tasks first, then validation-kind tasks,
then higher task priority first, synthesis tasks last, and oldest first within the same phase. There are no per-phase budget caps; only the
global budget limit terminates the operation.

When a phase drains (no live non-evaluator tasks and creation for its fingerprint is recorded or exhausted),
Python creates a fresh `phase_evaluator` task (kind `phase_evaluator`, priority -1, so it is selected last) and
runs it through the normal task path. The evaluator's terminal verdict marks the phase; a `continue` verdict
reopens creation for a changed fingerprint. Task creation is triggered only for input-ready, non-exhausted
phases with no current non-evaluator tasks, and a persisted creation ledger prevents repeated empty creations
from looping.

### CTF Mode

CTF mode is an operation mode (`--ctf` / `CYBER_CTF`), orthogonal to `--module`. It layers flag-capture
execution, termination, and report guidance over the active module's prompts and adds the
`discover_flag_candidates` tool, which is registered only in CTF mode. Structured `--flag-format` (regular
expression, full match) and `--flag-length` constraints (also `CYBER_FLAG_FORMAT` / `CYBER_FLAG_LENGTH`) are
persisted on the operation and enforced by objective validation; flag values are redacted from reports and logs.
In CTF mode, hypothesis-generation guidance also appends the CTF hypothesis overlay after the module's
hypothesis guidance. A final `objective_dependent` flag-confirmation phase defers until objective candidates exist or every prior
phase is terminal.

### Replacement and Supersession

When a task cannot complete and its remaining intent must be split or retried as new work, replacement tasks declare
`replacement_of` with the parent task UID and identify the parent criteria they resolve in `supersedes_criteria`.
Python reconciles this lineage before phase closure. The parent becomes `superseded` only after every parent criterion is
covered and every linked replacement is `done` or `superseded`. The parent record, evidence, and failure reason remain
available for audit. Unlinked failures remain blocking, and Python does not infer replacement relationships from
similar wording.

```mermaid
flowchart LR
    M[Missing or invalid snapshot] --> R[Reject coverage task batch]
    R --> P[Create bounded prerequisite inventory task]
    P --> V[Validate and hash version-1 manifest]
    V --> C[Create coverage tasks against frozen snapshot]
```

The swarm tool remains available as an execution capability, but it is no longer the top-level orchestration model.

## Core Architecture

```mermaid
graph TB
    A[User Input] --> B[Cyber-AutoAgent]
    B --> C[Python Workflow Controller]
    C --> D[SQLite Plan/Task Store]
    C --> E[Runtime Resources]
    C --> F[Short-Lived Role Agents]
    F --> G[Restricted Tool Registry]
    F --> S[Typed Structured Output]
    F --> H[Memory System]
    F --> I[AI Models]
    
    G --> J[shell]
    G --> K[Typed memory tools / memory_retrieve]
    G --> L[create_tasks for executor follow-up]
    S --> PERSIST[Controller task persistence]
    G --> M[Selected Module Tools]
    G --> N[Selected MCP Tools]
    G --> O[swarm when selected]
    
    J --> P[Security Tools]
    P --> Q[nmap, sqlmap, etc.]
    P --> R[self install package]
 
    style B fill:#f3e5f5,stroke:#333,stroke-width:2px
    style C fill:#fff3e0,stroke:#333,stroke-width:2px
    style F fill:#e8f5e8,stroke:#333,stroke-width:2px
```

## Strands Tools

Agents operate through role-specific restricted tool lists.

### Primary Tools
- **shell**: Execute system commands (nmap, sqlmap, custom scripts)
- **editor**: Create and modify artifact files
- **swarm**: Deploy parallel agents for complex tasks
- **http_request**: Make HTTP requests for web testing
- **memory_list / memory_retrieve**: List or semantically retrieve findings and knowledge
- **create_tasks**: Create durable follow-up tasks from task executors when permitted

Plan/task state transitions are owned by Python workflow code. Task creators return schema-validated `TaskProposal`
payloads, which Python validates and persists without an agent tool call. Task executors may still add contracted
follow-up work with `create_tasks` when permitted. Active task context is injected into the role prompt by the workflow;
agents do not fetch it with a tool.

Planning, prompt-building, evaluation, taxonomy, reporting, and evaluation-policy roles use provider-backed structured
output schemas. Strands lets LiteLLM and Bedrock select native response schemas or their internal tool fallback. When
any provider/model cannot complete that protocol, the controller records an operation-local capability downgrade and
uses bounded, schema-validated JSON repair for later structured roles in the same operation. Schema validation and
ordinary provider failures retain their normal bounded-retry behavior rather than triggering this compatibility path.

There is no agent-callable stop tool. When Python workflow evaluation determines the assessment is complete, the controller emits a `termination_reason` event with reason `complete`.

Generated plan constraints are durable workflow guardrails. Task creation and prompt-building roles must honor them,
and task/phase evaluators prevent successful completion when evidence shows a constraint violation.

Initial plan generation uses a bounded actor/critic cycle before persistence. Critic approval immediately accepts the
current draft; rejection sends feedback to `plan_creator` for revision. The
`CYBER_WORKFLOW_PLAN_REFINEMENT_ITERATIONS` environment variable limits reviews and defaults to seven. A rejection on
the final configured review fails the workflow so an unapproved plan is never persisted or executed.

Task prompt generation uses the same bounded pattern. `CYBER_WORKFLOW_TASK_PROMPT_REFINEMENT_ITERATIONS` defaults to
three critic reviews and accepts `0` to disable critique. After JSON retries, malformed or unavailable builder/critic
output and non-scope prompt defects that survive one bounded repair use a deterministic controller task template.
The template has no model-selected optional tools or shell commands, and selects only canonical memory references.
The controller emits `task_prompt_fallback` for that recovery. Only a valid critic response explicitly identifying a
hard target-scope violation marks the active task `partial_failure` without invoking its executor or evaluator.

Login and provisioning workers discover flows while completing their assigned action. Dedicated flow critics
review staged metadata and current-task evidence; only successful, approved flows are persisted. The worker keeps
its browser progress and identity across corrections. Successful login or registration remains usable if metadata
review cannot approve a reusable mapping. Authentication recovery permits one additional functional worker
pass before recording a gap.
Browser capture tries up to eight distinct observed credential-bearing GET requests and requires an
anonymous/authenticated difference. Repeated failed capture inputs require new browser evidence or corrected
metadata. Successful capture saves a secret-free proof artifact; controller validation supersedes earlier
recorder output in flow reviews. Session freshness remains checked before reuse and requests.
Initial metadata recording precedes up to three critic reviews,
with repairs between rejected reviews. After functional success, repairs use only observation and recording
tools. Review events and persisted gaps include the review count and stopping reason; a completed identity
or session does not imply an approved reusable flow. See [credential workers](#credential-workers) for the execution sequence.

| Variable | Default | Description |
|----------|---------|-------------|
| `CYBER_WORKFLOW_FLOW_REFINEMENT_CYCLES` | `3` | Maximum flow-critic reviews per attempt; minimum one. Initial recording does not consume a review. JSON retries are separate. |
| `CYBER_WORKFLOW_FLOW_REFINEMENT_SEARCH_LIMIT` | `16` | Searches per worker invocation or per distinct authorized artifact for critics; minimum one. |

Artifact errors explain the exhausted read or search allowance. Critics synthesize from returned evidence when
access is exhausted; JSON repair and one transient retry keep artifact access closed. Approval still requires
current-task evidence selected by the critic. These retries do not consume semantic correction cycles.

Task execution then uses a second bounded actor/critic loop:

```mermaid
flowchart LR
    E[Retained task-executor] --> V[Fresh task-evaluator]
    V -->|done| D[Persist done]
    V -->|partial_failure or blocked| F[Persist final verdict]
    E -->|no valid complete ledger; pass remains| E
    E -->|cycle limit reached| F
```

`CYBER_WORKFLOW_TASK_EXECUTION_CYCLES` limits executor attempts to produce a valid atomic ledger, defaults to three,
and has a minimum of one.
while `CYBER_TASK_ACCEPTANCE_MAX_CORRECTIONS` independently limits rejected acceptance repairs to two after the initial
submission. Repairs retain durable task-local evidence, use fresh actor cycles, and stop early when an equivalent
rejected payload is repeated.
Once that ledger exists, the evaluator's semantic verdict is terminal because the ledger cannot
be revised. Python persists `done`, `partial_failure`, or `blocked` without replaying completed acceptance.
For inventory publication corrections requested after acceptance, Python queues one linked replacement
task with the same frozen criteria and source assignments. It has a fresh acceptance ledger and writes
a new artifact copy. The parent remains incomplete until the replacement passes semantic review, then
becomes `superseded`; its original acceptance and evidence remain unchanged. A failed replacement does
not create another publication-repair descendant. Rejected publications without recorded acceptance
can be corrected within the original task.

Publication repair permits one SDK invocation with up to 20 model turns, at most ten inspection calls,
and two `submit_publication_repair` submissions. Its tools support only retained-artifact inspection
(`read_artifact`, `search_artifact`, `get_inventory_item`) and the task-bound submission tool; Python
chooses paths, validates, and records observation acceptance. Reads do not establish completion. The
controller requires a changed publication whose digest matches a successful current-repair validation,
followed by task-bound acceptance. If two submissions fail with `unresolved_request_inputs` or
`request_contract_mismatch` and no inspection evidence was gathered between them, one bounded
gap-rescue cycle allows a single further submission, which must preserve the affected subjects as
explicit gaps unless new inspection evidence supports a concrete binding. Reaching a turn or tool
limit leaves the task incomplete; successful completion on the final allowed call takes precedence.
Ordinary text synthesis retains its own limits.

Mapping review accepts source-declared contracts, schema-supported symbolic inputs, explicitly declared
responses, and justified subject gaps where the frozen criterion permits them. These establish mapping
results without application execution. Runtime behavior, successful responses, and authorization comparisons
require their own execution evidence. Initial, evaluator, and repair guidance share these distinctions;
runtime comparison requirements are omitted from source-mapping reviews.

An invalid optional memory citation is a reference-correction problem when available current-operation evidence
already covers the frozen evidence kinds and minimum counts. The correction turn receives available canonical
references rather than rejected citation candidates. A frozen memory or observation requirement still requires the
appropriate stored record. Evidence-creation turns request evidence only; acceptance resumes in a separately tooled
turn. Structural availability does not establish semantic support or automatically accept the task.

Task creators return one typed proposal batch, after which Python applies the existing preflight, deduplication, and
durable persistence checks. Rejected batches remain correctable within the configured bound. Task executors stop after
a complete `record_task_acceptance` result; rejected calls remain correctable.

The task prompt builder uses the frozen task and acceptance contract to describe only the assigned execution steps.
Python appends the full acceptance contract and operation constraints to the approved executor prompt. Authentication
setup runs between prompt approval and task execution; an assigned unauthenticated baseline remains executor work.
Cookie and Authorization header restrictions follow their stated operation and target scope. The prompt critic reviews
the draft against this assembled context and does not require it to repeat controller-owned rules. The builder and
critic see the controller-supplied task tools, including authenticated-context refresh when authorized; the critic's
tool catalog uses the same resolver as execution. Controller-supplied tools are not optional-tool selections.
Automatic task prompt memories are limited by controller-owned task, target, and frozen inventory-item provenance;
unscoped observations and findings remain available through explicit retrieval rather than appearing in every task
prompt. General unscoped knowledge can still guide task planning. Prompt memory catalogs show provenance alongside
each selected item. Before authentication setup, prompt builders cannot supply credential IDs. After setup, executors
may use controller-validated opaque IDs in authorized tool calls and durable evidence when acceptance requires ID
binding, while keeping secret credential values out of reportable material. For self-registration, the recorder's
legacy `login_url` argument carries the mapped registration URL; a success redirect is recorded only if observed.

Every role invocation also has deterministic safety bounds. Three consecutive responses without a new tool action stop
a required-tool role as stalled, regardless of tool calls or reasoning emitted during an earlier actor cycle. An
absolute controller-to-agent call ceiling bounds repeated invocations, while the Strands SDK `turns` limit bounds model
calls and tool executions inside each invocation. Task-executor actor cycles allow 8 agent calls with 32 SDK turns per
call, bounded tool-recovery runs allow 4 calls with 8 turns, and task creators allow 3 calls with 6 turns.
No-action redirection prompts respect the role policy: roles that disallow text completion are instructed to call an
outstanding required tool and are never offered a text-only final-answer path. Task executors instead receive a
task-progress redirect because their required acceptance tool is a completion condition: they call the next tool needed
for unmet criteria and durable evidence, then submit acceptance after its prerequisites are complete.

Bounded procedure contracts declare whether their output is a generic artifact or a version-1 inventory manifest.
Python rejects mismatched evidence requirements during task creation. Inventory executors receive the canonical JSON
shape in both their task prompt and acceptance-tool description, and acceptance validation evaluates each referenced
artifact independently so an unrelated supporting file cannot invalidate a separate valid inventory.

Each retained task executor also keeps a bounded controller-owned tool-outcome journal. A locally correctable failure
permits prerequisite inspection or creation, independent work, alternative methods, and two changed retries by
default. Structured memory and acceptance validation errors enter the same correction path. Identical failed calls are
blocked locally, and equivalent failures are counted across retained executor cycles so conversation boundaries cannot
restart an unbounded loop. Recovery does not lock unrelated tools or durable evidence operations.
Generic executable startup and dependency failures quarantine only that executable for the current operation; later
task prompts omit it while capability-compatible commands remain available. An unresolved correction is
deterministically `partial_failure`. Evaluators receive the authoritative outcome journal separately from the worker's
final narrative and must prefer it when the two conflict. Failed diagnostic and preflight shell commands remain visible
in the journal but do not start recovery.

Shell-tool discovery first resolves each configured command on `PATH`. A tool may optionally declare a side-effect-free
`canary` object with `args`, `timeout_seconds`, and `accepted_exit_codes`; successful canaries mark tools verified.
Commands without a safe standalone canary remain available but unverified. The Docker tools-image verifier implements
the same configuration contract independently and is not imported by application runtime code.

Task creation similarly has a deterministic structured-output boundary. After an initial rejected proposal, the
controller may request up to `CYBER_TASK_CREATOR_MAX_CORRECTIONS` corrected payloads (six by default). The initial
prompt and every correction retain stable phase context, frozen batch references, prior correction feedback,
and the latest rejected response as untrusted data. Native validation preserves field-level diagnostics internally;
UI and log summaries are bounded and redacted. Duplicate rejection stops require both the same actual response
and the same validation failure; missing response content does not establish repetition. The existing prompt fitter
preserves required context and fails explicitly if it cannot fit. Task-creation events distinguish repeated rejected
submissions from exhausted attempts. The schema advertises planning roles `mapping`, `synthesis`, and
`direct_single_step`; activity names such as `hypothesis` are not planning roles. Agents submit a flat
`TaskProposal` whose optional `limits` object defaults to bounded procedure limits. Python discards it and
`output_kind` for snapshot work,
infers the basis, supplies procedure invariants, derives source references and target scope, and compiles the proposal
before storage. Inventory-wide moving collections are rejected as procedures and must use frozen snapshot references.
Exact frozen-contract duplicates are skipped deterministically within the active phase; completed coverage from one
phase does not suppress work against the same snapshot in a later phase. Unfinished coverage retries remain eligible,
and duplicate-only payloads remain eligible for a bounded corrected submission.

Successful task acceptance populates task evidence with the validated immutable ledger references. Phase
evaluators receive that canonical per-criterion ledger and may read only its resolved artifact paths, preventing stale
predicted filenames from overriding accepted evidence. Task creators use a closed flat schema with explicit limits,
criterion descriptions, snapshot references, and target IDs. Python generates readable unique criterion IDs and
evidence requirements and owns the remaining contract and lifecycle fields.

Before an acceptance ledger is persisted, controller validation copies artifact evidence into a task-owned immutable
path within the operation root. Independent inventory-producing tasks therefore cannot overwrite one another's
accepted outputs. When a following phase consumes multiple completed inventory manifests, Python creates one merged,
provenance-preserving snapshot for fan-out. A manifest is not valid proof for a task frozen to a single inventory
subject; that rejection occurs before ledger persistence. Prompt-memory selectors are advisory: stale IDs or indices
are logged and dropped while valid selected context remains available to the executor.

Hypothesis-producing phases (`produces_hypotheses=true`) create assignments directly in Python from validated
frozen inventories. A single `hypothesis_generation` workstream expands into one task per target and normalized
route group, including that route's parameter entries. Every task requires a hypothesis publication covering its
assigned subjects, including reasoned no-test dispositions. The controller validates all batches before storing
assignments; missing inventory fails explicitly. Continuations reuse existing assignments and create only uncovered
groups. No task-creator model call or correction loop is needed; executor agents still research and reason about
the assigned subjects. Creation events identify `creation_kind=hypothesis_generation` and report task and batch
counts, with zero model attempts. Generic proposal repairs may remove identical duplicates during batch-wide repair;
different intents with the same workstream remain invalid.

A testing phase that depends on hypotheses creates tasks only for inventory groups with completed, validated
hypothesis deliverables. Each `record_hypotheses` call may publish a non-empty subset of assigned subjects. A
resubmitted subject accumulates distinct hypotheses by default (`mode="append"`). Exact duplicates are idempotent,
including repeated entries for a subject within one call. To correct or remove hypotheses, use `mode="replace"`
with that subject's complete corrected list; omitted subjects remain unchanged. Conflicting dispositions in one
submission fail atomically. Appending hypotheses replaces a no-test disposition; clearing existing hypotheses
requires explicit replacement with a reasoned no-test disposition.
Every successful call produces an immutable cumulative `hypothesis_set_v1` artifact. Python supplies operation,
producer, frozen assignment, and hypothesis IDs. The result includes `artifact_ref`, `sha256`, cumulative
`total_published_subject_ids`, `last_updated_subject_ids`, `missing_subject_ids`, `hypothesis_ids_by_subject`,
and `hypothesis_counts`. `subject_ids` remains a legacy alias for cumulative subjects;
`published_subject_ids` remains a legacy alias for subjects submitted by the last call. Agent prompts use only
canonical names and derive cumulative coverage from the validated artifact, including historical bindings.
An unchanged-content call reuses the artifact and updates last-call metadata without adding a digest snapshot.

Task recovery metadata stores ordered `hypothesis_publications` digest bindings in SQLite. The latest cumulative
snapshot is authoritative; older snapshots remain provenance and cannot substitute for missing or corrupt current
output. Publication reloads durable state between calls and actor cycles. Every assigned subject must have testable
hypotheses or a reasoned `no_testable_hypotheses` disposition before successful acceptance. The contract is
protocol-neutral: HTTP endpoints, network services, and source/filesystem subjects use the same reasoning fields.
No supported hypothesis is a successful outcome, not a coverage gap or a claim that no vulnerabilities exist.
Accepted no-hypothesis subjects do not generate downstream testing tasks. If all relevant subjects have accepted
no-hypothesis dispositions, dependent testing is not applicable. Mixed subjects generate tests only where a
hypothesis exists. Missing optional metadata does not require speculation; explicitly required unavailable
evidence remains a prerequisite gap.

Supporting references must be existing current-operation `artifact:` or `artifact_id:` references. Unsupported
kinds and missing files return the subject, field, offending reference, and correction. Memory context is advisory;
cite its underlying artifacts. Availability does not establish semantic support. Positive expectations must
distinguish the suspected weakness from normal functionality; capability discovery alone is not vulnerability
validation. The evaluator assesses that distinction, while Python owns availability and provenance checks.
The evaluator receives every record from the latest validated publication in a controller-generated TOON index.
Historical publications and acceptance summaries cannot establish current coverage. Semantic revisions retain
the publisher and use explicit replacement without executing future tests. Satisfied execution receipts cannot
override a rejected hypothesis review.

The bound `record_task_acceptance` tool automatically attaches the latest complete cumulative artifact to submitted
`evidence_refs`, preserving the actor's status, disposition, summary, and other evidence. Missing subject IDs are
reported directly. Publication alone never invents semantic acceptance. Historical missing-reference rejections
may replay the retained acceptance through the same validation path. Other failures retain the rejected submission,
error, publication reference, and missing subjects across cycles so repair does not restart inventory discovery.

Recovery selects production or acceptance mode from the validated cumulative publication, not successful input
reads or the absence of execution requirements. Missing, partial, or invalid output retains the approved production
tools, including the publisher, during ordinary and tool-policy recovery. Fresh producer cycles carry frozen source
references and subject IDs separately from completion evidence, plus publication state and rejected submissions.
Optional metadata gaps do not require repeated searching: the actor publishes supported hypotheses or a reasoned
no-test disposition. Only complete validated output permits acceptance-only closure. Workflow logs record the mode
and missing subjects. The bounded invocation loop guard also detects interleaved repeats of identical successful
artifact reads/searches; different paging arguments and search patterns remain distinct calls.
Complete assigned inventory records are saved under `artifacts/hypothesis_context/`, keyed by frozen source refs,
digest, and subject IDs. Source fingerprints invalidate changed inputs. Compact records are supplied to builders,
critics, and actors; oversized attributes remain available in the complete saved artifact. A task-local filesystem
ledger retains the last 24 distinct successful inspection arguments and returned references across cycles, without
retaining response bodies. These inputs are investigation context, never execution proof. No new global read limit
or process-wide in-memory cache is introduced.

No database migration is needed. Older unreleased singular bindings are invalidated and use the existing producer
repair path; historical acceptance ledgers are not rewritten.

Consumers receive only bound hypothesis output references, producer IDs, digests, and a compact subject index;
supporting inventory inputs remain separate. `read_hypotheses` validates the binding and frozen assignment on every
bounded subject read. Older producers without valid output get one deduplicated repair task per original producer
and frozen contract. The original completed task and its acceptance ledger remain unchanged. Testing waits for
validated repair output or records an explicit prerequisite coverage gap.

Phases declaring `task_creation_mode: hypothesis_dependent` use controller-owned task construction.
The nearest preceding phase declaring `produces_hypotheses: true` supplies validated publications;
phase numbers and titles do not select this behavior. Python partitions each atomic inventory group by
the hypotheses' explicit `authentication_requirement`, compiles snapshot proposals through the shared
task compiler, validates the complete batch before persistence, and binds each task to its assigned
hypothesis IDs and publication digests. No task-creation agent runs for this mode. Execution prompts,
prompt critics and executors still choose suitable tools and reason about outcomes. Consumers paginate
only assigned hypotheses. Changed or unavailable publications invalidate those bindings. Stable assignment
keys prevent duplicate tasks on continuation. Subjects with reasoned no-hypothesis dispositions create no
testing tasks; a completely assessed inventory with no hypotheses makes testing not applicable.

Every hypothesis declares `authentication_requirement`, using the same contract as task planning:
`{"comparison":"none","roles":[]}` requests unauthenticated execution; one declared role with
`comparison: none` requests one session. Account, role and tenant comparisons request additional identities
only where needed. Roles must be declared for the assigned operation targets. Missing metadata is not
inferred from prose or silently treated as unauthenticated; existing producer repair preserves the original
completed publication and acceptance ledger.

Producer and critic guidance considers unauthenticated attack paths alongside applicable authenticated
and identity-comparison scenarios. Authentication requirements describe execution rather than limiting
hypothesis generation to authenticated work. The critic requests targeted repair when frozen observations
support an overlooked unauthenticated scenario. No additional coverage field or automatic unauthenticated
counterpart is required; a reasoned no-hypothesis outcome remains valid. Unauthenticated assignments
retain empty roles and require no credential sessions.

After 16 successful tool calls without a new publication digest, the after-batch hook returns a normal
publication checkpoint. Failed attempts, exceptions, and canceled calls do not count. All queued calls in
the current model turn finish before checkpoint handoff; a later publication in the batch resets progress.
Immediate completion, rejection, safety, and authorization stops retain precedence. Diagnostics report the
actual successful-call count, including batch overshoot. Other execution and retry limits are unchanged.
Shell and other exploration calls count; duplicate publications and observation
writes do not reset progress. A bounded publication turn reuses retained filesystem inputs and inspection
context. If publication remains incomplete, the critic identifies a frozen criterion, missing required input,
affected subjects and frozen source references. Further inspection is restricted to those input artifacts
through a paginated, source-bound reader. Optional missing metadata does not justify further inspection.
Unrecoverable prerequisites close as blocked. These turns remain inside the configured actor/critic cycles
(three by default); they do not introduce a global artifact quota.

Hypothesis critics return the latest publication digest and exactly one retain, revise or withdraw decision
with reasons for every current subject and hypothesis. Python checks review coverage and provenance; the
critic assesses observed versus conditional preconditions, meaningful controls and security impact.
Availability, versions, absent headers or normal output alone do not establish impact. Revisions use an
explicit publication repair and replace a subject's complete corrected list while preserving unaffected
records. An explicit `repair.kind: none` remains terminal even with explanatory instructions.

The same fields describe each module's native actions; subject identity comes from the frozen inventory:

| Subject | Attacker-controlled input/action | Safe test and control |
|---------|----------------------------------|-----------------------|
| HTTP endpoint | Query parameter | Compare a harmless probe response with an unchanged parameter control. |
| Network service | Protocol frame field | Compare two bounded protocol exchanges and save both responses. |
| Source/filesystem component | Data read from a configuration file | Trace the input to its consumer and compare isolated fixtures. |

```mermaid
flowchart LR
    P[Assigned producer] --> W[record_hypotheses]
    L[Legacy producer without valid output] --> R[Deduplicated repair]
    R --> W
    W --> V[Typed binding validation and semantic review]
    V --> D[Completed producer]
    D --> B[read_hypotheses for assigned subjects]
    B --> T[Dependent testing]
    R --> G[Explicit gap if repair fails]
```
The hypothesis phase persists its verified source inventory manifest in plan metadata.
On older plans, the controller reconstructs that binding from valid task assignments or a completed inventory
producer. This lets the dependent phase measure missing coverage even when the hypothesis phase has no task records.
If a hypothesis phase ends before covering every group, the controller records the uncovered groups,
continues testing covered groups, and reports the remaining coverage as an incomplete assessment. With no completed
hypotheses, the dependent phase closes as a partial failure without creating generic testing tasks. If no verified
source manifest is available, it records a prerequisite gap and also closes as a partial failure.

### Authentication design goals and decisions

This section records the rationale for credential workers and flow review. Future changes should preserve
these goals and use the credential-worker tests as regression checks.

- **Discover through execution.** Provisioning and login workers learn the complete flow while performing
  their assigned action, including multi-step forms. An existing flow is a starting point that can be corrected.
  Separate discovery agents cannot reliably establish that an account was created or a session works.
- **Separate completion, freshness, and mapping approval.** Successful account creation or login is a durable
  fact; session freshness determines whether requests may run; critic approval determines whether a reusable
  mapping may be published. Metadata rejection or expiry during review must not repeat a successful action.
  Historical login completion must never substitute for a fresh session.
- **Keep proof and provenance in Python.** The controller binds task scope and credentials, correlates outcomes,
  saves validation proof, and checks critic references. HTTP success and readable artifacts establish availability,
  not authentication. Reusable HTTP contexts require a credential-dependent difference from anonymous access.
  Visible signed-in SPA controls alone do not prove that replaying their public HTML route authenticates requests.
  Login workers attempt context capture after successful browser navigation and actions. Incomplete capture
  allows multi-step interaction to continue; successful validation stops further authentication actions.
  Navigation saves the rendered DOM, and reviews retain cumulative current-task evidence across worker sessions.
- **Persist instructions independently of artifacts.** SQLite flow descriptors survive across operations.
  Loading a validated flow does not require its original files. Historical references and approval digests
  are excluded from replay instructions and cannot authorize current proof; Qdrant memories remain advisory.
  Reuse requires live execution with current-operation evidence. Approved repairs update the existing flow;
  unsuccessful repairs preserve the previously validated descriptor.
- **Support application-defined credentials.** Cookies, arbitrary named headers, and configured storage bindings
  may be used together; token formats are not restricted to JWT. User-provided API keys and header values use
  direct validation, with no login or self-registration requirement.
- **Preserve credential isolation.** Each worker uses one selected credential or generated registration identity
  throughout retries. Completion and proof from one account cannot establish another account's session.
  Tasks use one account unless their declared comparison requires two independent accounts and sessions.
- **Review the applicable contract.** Critics review the bound recorder's editable fields and observed evidence.
  Controller validation supersedes earlier recorder output and cannot be repaired by an actor. Browser labels
  may contain Unicode or emojis; backend payload names are not mandatory. Unknown transport details remain
  empty, and requiredness needs rendered constraints or observed validation.
  `request_header_names` describes credential transport on authenticated requests, including headers first used
  after login. It is not limited to login-submission headers. Controller-proven header names are authoritative.
- **Bound recovery without weakening proof.** Context capture tries at most eight distinct observed requests.
  Identical failed capture inputs require new relevant browser evidence or corrected metadata before replay.
  Authentication gets one functional recovery pass; completed flows get three critic reviews by default.
  After success, actors receive only observation and recording tools, preventing repeated login or registration.
- **Keep model guidance concise.** Tool errors explain missing evidence, failed replay, and indistinguishable
  responses. Python performs deterministic selection and bookkeeping; agents reason about observed application
  behavior. Avoid target-specific paths, fixed header assumptions, and expanding prompts with incident details.

### Reasoning replay and emergency context recovery

Every model request receives a generation allocation from its assembled input, resolved context capacity,
required answer space, configured reasoning allowance, and a safety margin of the larger of 512 tokens or
2% of context capacity. Numeric allocation fields, including `generation_tokens` and `input_tokens`,
remain visible in logs and structured exports. Only exact allocation field names with nonnegative integer values bypass
secret-key redaction; strings and containers remain redacted, and registered runtime secrets still
pass through final text redaction.

Role `max_tokens` values are preferred targets; explicit `MAX_TOKENS`,
`MAX_COMPLETION_TOKENS`, provider configuration ceilings, and known model output limits remain hard caps.
Required structured records determine answer capacity; an input inventory does not imply one output per item.
Unstructured calls reserve at least the smaller of 1,024 tokens or their preferred target for an answer.

The controller first reduces optional input and eligible conversation content toward the preferred target,
then permits a smaller generation allocation when the complete-answer and reasoning minimum still fits.
Otherwise it raises an explicit capacity error before calling the provider. Allocations are recalculated
after tool results, continuation, repairs, and reduction, so temporary capacity pressure cannot permanently
lower the target. Genuine output truncation can request a bounded 2,048-token retry increase; reasoning-loop
recovery retains its separate policy. These adjustments are local to the invocation.

Final transport adapters cover streaming and native structured output, including direct SDK summaries and
evaluation prompts assembled by Ragas. SDK summaries use a target of at most 4,096 tokens and an independent
answer floor, preserving the parent task's allocation. Provider request settings and output reservations
are applied together on request-local model copies. Diagnostics record capacities, allocations, caps, and
allocation reasons without recording prompt content. Existing operation budget and termination rules apply.

Reasoning generation and reasoning replay are separate behaviors. Ollama may generate fresh thinking, which
remains available in diagnostics, but prior reasoning blocks are excluded from subsequent requests and input
estimates. LiteLLM retains its existing no-replay policy. Replay-enabled providers retain the complete latest
reasoning-bearing assistant message, including signatures or redacted blocks, across a following tool result;
context reduction temporarily pins that turn and preserves its tool exchange.

Recent-message preservation is advisory for oversized tool payloads. If ordinary reduction cannot fit the input,
the controller archives eligible recent tool results under `artifacts/context_reduction/<sha256>.json`, then
replaces inline content with a bounded preview and retrieval reference. The original payload must be saved
successfully before replacement. Structured acceptance and provenance records, task instructions, tool schemas,
and required reasoning remain protected. A preview establishes no semantic evidence conclusion; omitted content
must be retrieved before relying on it. Archiving preserves the current output reservation; the allocator
may subsequently reduce it toward the complete-answer minimum. If protected input still cannot fit, the controller raises an explicit capacity error and logs fixed input, remaining messages, and output reserve.

### Credential workers

Authentication and provisioning workers discover flows during authorized interaction. There is no separate
observation-only discovery prerequisite. A current-version completed flow is supplied as a starting point;
otherwise, the worker uses target-scoped entry-point hints. Workers may correct the mapping and follow observed
connected steps within assigned origins, while retaining the selected credential or registration identity.

Worker-bound recorders stage secret-free descriptors, including ordered `steps` with observed routes, action kinds,
and field names. Python binds the task and operation and checks active task scope on recording. Browser context
capture uses staged header metadata instead of requiring a persisted flow ID. Credential access still requires
one active task, and credentials and session values are never included in reusable descriptors.

Dedicated `authentication_flow_critic` and `registration_flow_critic` agents review current-task observations and
select `supporting_evidence_refs`. Python validates their selection and computes approval digests. Authentication
publication requires completed opaque-context validation, even if that context expires during metadata review;
registration publication requires a successful credential-storage call whose durable metadata confirms a
registered credential for the assigned target and role. Only approved,
successful flows are stored as validated records. Corrections update an applicable existing record instead of
creating duplicate unreviewed descriptors. Authentication version 10 and registration version 4 are accepted;
older versions and discovery settings have no compatibility path.

After functional completion, the flow critic performs up to three reviews, with metadata repairs between
rejections. Initial recording does not consume a review. Authentication permits one functional recovery pass
after an unsuccessful initial worker; failed recovery records a gap without invoking a flow critic.
Corrections continue from the browser and retained outcomes. Every functional repair retains its worker run policy. Invocation-local tool hooks check controller-owned
completion after each result and cancel remaining queued calls before execution. Login ends at a validated
context or definitive credential rejection; provisioning ends when the task-bound registered credential is
durably stored. Metadata repairs end at flow staging, returning control to the critic. Terminal reasons survive
the executor result boundary and appear in worker completion logs.
After functional success, the controller supplies only observation, artifact, and flow-recording tools for repairs,
preventing another login or account creation. A definitive credential rejection stops the attempt. Exhausted flow
review retains functional credentials and contexts and records a mapping gap; provisioning task evaluation remains
separate. Unknown transport details may remain empty for browser mappings, while multi-step mappings retain their
observed sequence.
Task proposals declare `authentication_requirement` separately from established `auth_context`:
`{"comparison": "none", "roles": ["member"]}` requests one account per assigned target and required role.
The default is `none` with no role filter, which selects one eligible account per assigned target.
An unauthenticated baseline adds no credential requirement. Explicit `account`, `role`, or `tenant` comparisons
select a qualifying pair from recorded identity metadata; distinct credential IDs alone do not prove distinct accounts.
Web and web-recon module contracts declare `authentication_matrix_workstreams`. Python expands each scoped
template using target-scoped roles from credential metadata (including unavailable credentials) and structured
registration flows. Role applicability is independent of credential and session availability.

| Comparison | Expansion | Credential requirement |
| --- | --- | --- |
| Unauthenticated versus role | Once per defined role | One account for that role |
| Same role, different accounts | Once per defined role | Two distinct accounts sharing the role |
| Different roles | Once per unordered pair of defined roles | One account from each role |

An application with one defined role has no different-role tasks and no coverage gap for their absence.
Missing credentials for an applicable comparison remain an execution gap. Controller-owned HTTP comparisons
retain anonymous and authenticated responses, reusing matching current-operation baseline evidence when possible;
response differences alone do not establish a vulnerability. Non-HTTP modules can opt into the same declarative
matrix without browser or HTTP assumptions. Explicit tenant comparisons retain their existing selection contract.
On continuation, unfinished inherited templates and contradictory role-selection failures are superseded by
applicable comparison tasks. Frozen inventory subjects are preserved; completed work and frozen validation
credential bindings are retained. Reconciliation is idempotent. Identity availability is checked before executor
prompt construction, and error events retain the requested comparison and roles.
Python persists requirements during task fan-out, prefers valid sessions, and authenticates only selected identities.
Session reuse and authenticated requests enforce a 600-second safety window for known JWT and cookie expiry.
Material with less than 600 seconds remaining requires refresh; unknown expiry still requires behavioral validation.
One alternate selection is allowed after failed setup; frozen finding-replay credentials are never substituted.
The two-account provisioning pool remains available without logging both accounts in for every task.

The controller stores secret-free completion facts in SQLite-backed task recovery context: credential identity,
task and operation provenance, supporting artifacts, and separate functional and mapping states. Registration
acceptance is recorded directly from a successful task-local storage result and the matching persisted credential.
A module-specific reconciliation callback corrects contradictory acceptance submissions before publication to
memory. Fresh continuations and evaluators receive these facts without rereading registration artifacts. Restored
facts are checked against current credential or authenticated-context state. A successful login proves only its
credential setup, not unrelated criteria of its parent task; mapping failures remain separate from functional success.
Classified inventory authentication routes and validated registration redirects are scoped navigation hints,
without inferred flow kinds or authentication proof. Current controller header mappings take precedence over
stored mappings and are shared by prompts, flow staging, and context capture. Provisioning storage binds target,
role, and registered origin in Python. Registration step field names describe observed controls; required and
optional classifications need supporting evidence, with unknown classifications omitted.
Every agent event handler has a passive outcome recorder sharing its journal. SDK priority captures original
results before recovery callbacks rewrite them. Worker sessions expose task-local outcome snapshots, and the
controller retains those outcomes across review corrections.

```mermaid
flowchart LR
    F[Current flow or entry-point hints] --> W[Login or provisioning worker]
    W --> S[Functional success and staged mapping]
    S --> C[Dedicated flow critic]
    C -->|Corrections| R[Resume current attempt]
    R --> W
    C -->|Approved and successful| P[Persist or update validated flow]
    C -->|Exhausted| G[Mapping gap; retain functional result]
```


Task prompt builders and critics receive a compact plan projection, applicable phase metadata, the assigned contract,
and status counts with at most five related task summaries. Their initial requests and retries are measured using
model-aware token estimates, including system instructions, tool/output schemas, and the current output allowance.
Python aims for 80% of input capacity by reducing advisory history, memory candidates, and catalog descriptions in
that order. Runtime tool names remain available, selected memory context and selected input schemas remain intact,
and required scope and acceptance content are never truncated. An irreducible overflow produces a diagnostic before
inference and uses the existing deterministic fallback where eligible.

Authentication analysis keeps route classifications in `candidate_mechanisms` and response-backed structural
indicators in `observed_indicators`. The legacy `summary.mechanisms` field includes only supported protocol
indicators: structured OIDC/JWKS documents, SAML metadata/messages, JWT structure, or OAuth authorization redirects.
Observed indicators link to saved response artifacts. Cached protocol observations are reused only when those
responses are readable within the current operation and their body digests and response metadata still match.
Cookies and password forms remain observed indicators without establishing a protocol or validated flow.
Protocol step descriptions are hypothetical; executable flow approval and login validation remain separate.

Identical inputs reuse both successful approvals and terminal failures across continuations. Changed inputs create a
new prerequisite linked to its predecessor; an explicit failed-task reset makes the existing prerequisite eligible
to run again. Superseded failures remain archived for audit, and successful retries clear the consumer's current gap.
Missing or changed approval artifacts and ineligible flow lifecycle status invalidate reuse. Budget
interruptions leave the prerequisite unfinished rather than caching a failure. Discovery keeps its existing actor/critic
cycles (three by default), transient retry, JSON repair, and bounded artifact-access recovery.

Web authentication coverage and web-recon access-context fan-out omit static asset routes only after a bounded,
credential-free same-service GET confirms a 2xx response with a static media type. The controller records excluded
inventory IDs and response metadata in an operation artifact; uncertain responses stay eligible, and the assets remain
in the frozen inventory for later phases.

Execution requirements remain frozen in the task contract, but execution proof is controller-owned. The controller
matches successful task-local tool capabilities and normalized subjects to durable current-operation artifacts when
the executor submits acceptance. If proof is missing, Python retains the semantic acceptance payload, permits one
bounded repair against the exact missing requirement, and replays acceptance without another model bookkeeping call.
Merged phase inventories use content-addressed immutable paths and union complementary protocol-neutral interaction
metadata so later task creation cannot mutate an earlier frozen snapshot or discard methods and inputs.

Complete task acceptance also publishes one bounded operation observation containing the task objective, criterion
statuses, concrete summaries, evidence references, and aggregate coverage counts. Publication is replay-safe and lets
later task-prompt-builders select accepted information by memory ID. A memory-backend failure is reported in the tool
result but does not invalidate the immutable acceptance ledger or add an undeclared evaluator requirement.

There is also no prompt optimizer tool, prompt rebuild hook, or stalled-loop conversation rebuild fallback. Prompt
adaptation is workflow-native: prompt-builder agents receive current plan state, active phase/task context, compact task
history, memory summaries, and selected optional tool candidates. Python enforces only the global budget limit
before task work; there are no per-phase budget caps or advisory budget checkpoints.

### Security Tool Access

Security utilities are normally reached through the restricted shell capability. The active role receives only the
capabilities allowed for its task, and command output is captured as operation evidence.

### MCP Tool Access

MCP tools can be accessed as direct tools, but they are optional tools. They are selected per worker role and task objective, not included in every worker's core tool list. The controller can also add built-in optional tools from structured task-contract output and evidence requirements. For an inventory-manifest task, this includes the converter and the available direct recon/auth producers. This deterministic selection supplements the prompt-builder's choices and never derives tool access from task prose.

## Execution Flow

```mermaid
sequenceDiagram
    participant User
    participant Controller as Python Controller
    participant State as SQLite Plan/Task Store
    participant PlanActor as Plan Creator Agent
    participant PlanCritic as Plan Critic Agent
    participant TaskCreator as Task Creator Agent
    participant PromptActor as Task Prompt Builder Agent
    participant PromptCritic as Task Prompt Critic Agent
    participant Worker as Task Executor Agent
    participant Eval as Task Evaluator Agent
    participant PhaseEval as Phase Evaluator Agent
    participant ReportActor as Report Actor Agent
    participant ReportCritic as Report Critic Agent
    participant Tools
    participant Memory as Qdrant Semantic Memory

    User->>Controller: Start Assessment

    Controller->>State: Load existing plan
    alt No plan exists
        Controller->>PlanActor: Create structured plan
        PlanActor-->>Controller: Draft phases and acceptance criteria
        loop Bounded plan actor/critic refinement
            Controller->>PlanCritic: Review plan for coverage and constraints
            PlanCritic-->>Controller: Approve or provide feedback
            alt Critic rejects and reviews remain
                Controller->>PlanActor: Revise plan using feedback
                PlanActor-->>Controller: Revised plan
            else Critic approves
                Controller->>State: Persist approved plan
            end
        end
    end

    loop Python-owned assessment cycle
        Controller->>State: Select active phase and task
        alt No actionable task exists
            Controller->>TaskCreator: Propose missing or follow-up tasks
            TaskCreator->>Tools: create_tasks when permitted
            Tools-->>State: Validate and persist tasks
            opt Task-creation correction required
                Controller->>TaskCreator: Correct rejected task proposals
            end
        else Active task exists
            Controller->>PromptActor: Build task-execution prompt
            PromptActor-->>Controller: Draft prompt, memory, and tools
            loop Bounded prompt actor/critic refinement
                Controller->>PromptCritic: Review prompt scope and safety
                PromptCritic-->>Controller: Approve or provide feedback
                alt Critic rejects and reviews remain
                    Controller->>PromptActor: Revise prompt using feedback
                    PromptActor-->>Controller: Revised prompt
                else Critic approves
                    Controller->>Worker: Execute approved task prompt
                end
            end

            loop Bounded task actor/evaluator cycle
                Worker->>Tools: Use restricted shell, HTTP, MCP, or module tools
                Worker->>Memory: Store observations, findings, and evidence
                Controller->>Eval: Evaluate acceptance, evidence, and status
                Eval-->>Controller: done, partial_failure, blocked, or correction
                alt Evaluator requests correction
                    Controller->>Worker: Continue with bounded evaluator guidance
                else Evaluator returns terminal status
                    Controller->>State: Persist task status and evidence
                end
            end
        end

        opt Phase drained
            Controller->>PhaseEval: Evaluate phase evidence and remaining work
            PhaseEval-->>Controller: Continue, close, or partial_failure
            Controller->>State: Advance or close phase
        end
    end

    Controller->>ReportActor: Generate report sections
    ReportActor-->>Controller: Draft section
    loop Bounded report actor/critic refinement per section
        Controller->>ReportCritic: Review report accuracy and requirements
        ReportCritic-->>Controller: Approve or provide feedback
        alt Critic rejects and cycles remain
            Controller->>ReportActor: Revise section using feedback
            ReportActor-->>Controller: Revised section
        else Critic approves or cycle limit is reached
            Controller->>State: Persist final section and critique metadata
        end
    end
    Controller->>User: completion termination_reason event + Final Report
```

The actor/critic loops are bounded by separate configuration values: plan refinement, task-prompt refinement, task
execution cycles plus evaluator corrections, and report refinement cycles. The controller remains the source of truth for
state transitions; agents propose plans, prompts, evidence, evaluations, or revisions but cannot directly activate or
close phases and tasks.

## Role-Agent Reasoning

Focused agents still use the Cyber-AutoAgent methodology, module guidance, confidence updates, and evidence standards. The difference is that role prompts constrain the scope of each agent.

```mermaid
flowchart TD
    A[Controller: Active Phase + Task] --> B[Prompt Builder: Select Memory + Tools]
    B --> C[Task Executor: Analyze Task State]
    C --> D{Confidence Assessment}
    
    D -->|High >80%| E[Direct Specialized Tools]
    D -->|Medium 50-80%| F[Deploy Swarm or Module Tool]
    D -->|Low <50%| G[Gather More Intelligence]
    
    E --> H[Typed memory: Evidence]
    F --> H
    G --> H
    
    H --> I[Task Evaluator]
    I --> J{Task Status}
    J -->|done / partial_failure / blocked| K[Controller Applies State]
    K -->|linked replacements resolve all criteria| X[Mark parent superseded]
    
    style A fill:#e3f2fd,stroke:#333,stroke-width:3px
    style K fill:#e3f2fd,stroke:#333,stroke-width:3px
    style E fill:#e8f5e8
    style F fill:#f3e5f5
    style G fill:#fff3e0
```

**Key Principles:**
- **Python State Authority**: Controller owns phase/task transitions and plan completion
- **Focused Reasoning**: Agents receive narrow role prompts and task-specific context
- **Metacognitive Awareness**: Agents assess confidence within their assigned objective
- **Dynamic Capability Expansion**: Workers can use shell, selected tools, and swarm when appropriate
- **Centralized Memory**: Discoveries flow into Qdrant and reports query operation-scoped evidence

## Tool Hierarchy

Based on confidence, task complexity, and role-specific tool selection:

1. **Specialized Security Tools** (via shell)
   - When vulnerability type is known
   - High confidence scenarios
   - Direct exploitation

2. **Swarm Deployment**  
   - Multiple approaches needed
   - Medium confidence
   - Parallel reconnaissance

3. **Artifact scripts** (via editor and Python execution)
   - Task-specific testing when existing tools lack a required capability
   - Files remain artifacts; dynamic agent-tool loading is disabled

## Environment Discovery

```mermaid
graph LR
    A[Auto Setup] --> B[Tool Discovery]
    B --> C{Tool Available?}
    
    C -->|Yes| D[Add to Available Tools]
    C -->|No| E[Mark Unavailable]
    
    D --> F[Security Tools List]
    E --> F
    
    F --> G[nmap ✓]
    F --> H[nikto ✓]  
    F --> I[sqlmap ✓]
    F --> J[gobuster ✓]
    F --> K[metasploit ○]
    F --> L[iproute2 ○]

    M[MCP Config] --> F
```

Tools discovered via `which` command:
- Available tools accessible via `shell`
- Unavailable tools noted but not usable
- Dynamic discovery adapts to environment

MCP Tools pre-configured:
- Python reads from `CYBER_MCP_CONNECTIONS` environment
- React reads from `config.json`
- MCP Server is assigned or one or more modules

## Memory Integration

```mermaid
graph TB
    A[Agent Actions] --> B[Finding Discovered]
    B --> C[store_finding / store_observation / store_knowledge]
    C --> D[Qdrant Semantic Memory]
    D --> E[Target values always filtered]
    E --> F{Memory mode}
    F -->|operation| H[Target + operation]
    F -->|shared| H[Target across operations]

    H --> I[category: finding]
    H --> J[category: plan]
    H --> K[category: reflection]

    L[Future Decisions] --> M[memory_retrieve]
    M --> N[Historical Context]
    N --> A

    style C fill:#f96,stroke:#333,stroke-width:2px
    style D fill:#e3f2fd,stroke:#333,stroke-width:2px
```

**Memory Storage**:
1. **Plans, Tasks, and Model Metrics**: Stored in `outputs/cyber_autoagent.db`, scoped by exact logical target and
   operation ID. Model metrics are append-only per provider/model capture and include their capture timestamps.
2. **Semantic Memories**: Stored in one Qdrant collection under `outputs/qdrant`, or in the configured Qdrant service.
3. **Scope**: Exact target values are always criteria; operation ID is additionally required in `operation` mode.

**Evidence Storage Format**:
```
[VULNERABILITY] SQL Injection
[WHERE] /login.php?id=1
[IMPACT] Database access, credential extraction
[EVIDENCE] Request/response pairs, command outputs
[STEPS] Reproduction steps
[REMEDIATION] Use parameterized queries
[CONFIDENCE] 95% - Verified
```

## Model Providers

### Bedrock Provider (AWS)
- **Primary**: Claude Sonnet 4.5 (claude-sonnet-4-5-20250929-v1:0)
- **Embeddings**: Titan Text v2 (amazon.titan-embed-text-v2:0)
- **Region**: us-east-1 (default, configurable)
- **Benefits**: Latest models, managed infrastructure, reliable performance

### Ollama Provider (Local)
- **Primary**: qwen3.6:27b (default)
- **Embeddings**: mxbai-embed-large:latest
- **Benefits**: Privacy, offline, no API costs, local control

### LiteLLM Provider (Universal)
- **Primary**: 100+ models supported (OpenAI, Anthropic, Cohere, etc.)
- **Configuration**: Provider-specific API keys
- **Benefits**: Multi-provider flexibility, unified interface

## Event System and UI Integration

**AgentEventHandler** extends the Strands SDK's callback system to emit structured events for UI consumers:

### Event types emitted during operation

- tool_start: Tool invocation with parameters
- tool_end: Tool completion with results
- reasoning: Agent decision-making context
- metrics_update: Token usage, cost, duration, and budget progress
- progress_update: progress updates
- operation_init: Operation metadata and configuration

Events flow from the Python agent through stdout using the `__CYBER_EVENT__` protocol, enabling real-time monitoring without tight coupling between backend and frontend.

## Evaluation System

**Automated Performance Assessment** using Ragas metrics integrated with Langfuse:

| Metric                   | Range   | Purpose                                   |
|--------------------------|---------|-------------------------------------------|
| tool_selection_accuracy  | 0.0-1.0 | Strategic tool choice and sequencing      |
| evidence_quality         | 0.0-1.0 | Comprehensive vulnerability documentation |
| methodology_adherence    | 0.0-1.0 | Defensible methodology alignment          |
| penetration_test_quality | 0.0-1.0 | Holistic assessment quality               |

Evaluation triggers automatically after operation completion when `ENABLE_AUTO_EVALUATION=true`, providing continuous feedback for system improvement.

## Key Design Principles

1. **Python-Owned Orchestration**: Durable workflow state is managed by code, not by prompt instructions.
2. **Focused Role Agents**: Each agent receives a short, defined objective and restricted tools.
3. **Global Budget Only**: Phase progression is based on phase evidence and durable task state; only the global budget limit terminates the operation, and in `auto` work-selection mode remaining budget below 30% switches selection from coverage to impact.
4. **Evidence-Focused Memory**: Findings, observations, and proof references are stored in Qdrant for retrieval and reporting.
5. **Swarm Intelligence as a Capability**: Workers may deploy specialized sub-agents when useful, without giving up controller state authority.
6. **Tool Agnostic Execution**: Shell can access installed tools, while optional MCP/module tools are selected per task.
7. **Continuous Evaluation**: Automated performance metrics support operational improvement.

This architecture enables autonomous operation while keeping workflow control deterministic, inspectable, and resilient to context loss.

# Controller-owned authenticated coverage

For web phase-3 tasks, the controller can execute authenticated credential coverage and account/role comparisons
when their frozen inventory
provides an in-scope HTTP endpoint with a recorded GET or HEAD interaction. The authentication worker establishes or
refreshes an opaque context only when needed. The controller then uses each validated, task-authorized credential ID
to request the endpoint without following redirects and stores the response with a specific gap for failed requests.
Controller comparison captures go directly to the existing semantic evaluator when explicit machine-checkable
assertions cannot establish completion. An execution worker starts only for an evidenced gap, with one bounded
corrective execution. Interactions without a safe recorded method continue through task executors. Capture-only
criteria can still complete without an evaluator. Comparisons never complete from status or body equality alone.

Inventory producers can declare typed `attributes.interaction.extensions.http_comparison` metadata for an
observed HTTP interaction (`operation_provenance: observed`). Recon consolidation validates and preserves it;
conflicting declarations disable deterministic assertion acceptance. Defaults inferred from extracted URLs carry
`operation_provenance: inferred`; neither an inferred method nor a prose success signal establishes suitability.

The version-1 contract declares a concrete `url`, `method` (GET or HEAD), `comparison` (none/account/role), nonempty
`prerequisite_evidence_refs`, and response `assertions`. Each assertion specifies an `identity` selector, `status`,
`content_type`, and nonempty `body_contains`. Selectors are `anonymous`, `account:1`, `account:2`, or `role:ROLE`.
A role selector applies to every selected credential in that role; account slots use controller selection order.
The controller binds selectors to authorized IDs, freezes current-operation prerequisite digests, and checks every
required identity against the same request. Assertions are explicit expected behavior, never synthesized from equal
responses or HTTP status. Missing assertions, changed prerequisites, or mismatches require semantic review.

```json
{
  "interface": "http", "operations": ["GET"], "operation_provenance": "observed",
  "extensions": {"http_comparison": {
    "version": 1, "url": "https://target.test/resource?id=known", "method": "GET",
    "comparison": "none", "prerequisite_evidence_refs": ["artifact:artifacts/resource-proof.json"],
    "assertions": [
      {"identity": "anonymous", "status": 403, "content_type": "text/plain", "body_contains": "Policy denied"},
      {"identity": "role:member", "status": 200, "content_type": "text/plain", "body_contains": "Known resource"}
    ]
  }}
}
```

Pending task activation recalculates execution ownership and binds this metadata without changing frozen criteria.
Active and completed tasks retain their execution assignment. `completion_review` records `capture_only`, `assertions`,
or `semantic` plus its reason; `controller_comparison_review` events expose comparison routing for operation reviews.

Captures persist with operation/task/frozen-contract bindings, selected credential IDs, and a content digest.
Continuation reuses unchanged captures without issuing requests or renewing sessions solely to review evidence.
Changed bindings or unreadable/modified artifacts require recapture. Repair attempts also persist across continuation.

Authenticated task executors can call `refresh_authenticated_context` for a credential already bound to their task.
When only one credential is authorized, credential tools take no credential ID; tasks with multiple authorized
credentials still select an ID. The controller first reuses that credential's session if validation and the expiry safety window pass;
otherwise it runs the authentication worker. It returns only `ready` or `unavailable`.
Authenticated requests distinguish stale context, scope rejection, blocked redirects, and transport failures.
Only stale context or failed session validation warrants refresh. A blocked redirect can be inspected by requesting
`allow_redirects=False`; credentials are never forwarded across their scope boundary. Resource denials and transport
failures do not invalidate sessions.
The executor can retry a failed authenticated request once after `ready`; credential material stays with the worker.
For example, if a token expires during a long task, the executor requests a refresh before retrying its GET.
Each refresh outcome is recorded as a secret-safe operation event with the task and opaque credential IDs.

Each credential worker receives one selected credential and flow. Its checkout and context tools bind those fixed
identifiers, while browser capture still requires the URL observed in authenticated HAR traffic. The worker prompt
contains the existing login route, required header names, and assigned navigation hints. It discovers missing
steps during login and updates the mapping after functional success and dedicated critic approval.

The controller requires at least 10 minutes of known authentication-material lifetime when assigning a context to a
new task. HTTP validation still probes the protected route when less time remains. An active task may use a context
that passes that probe until the material expires; known-expired material cannot be used for an endpoint request.


### Browser authentication verification and partial network evidence

Reusable browser login instructions omit historical verification steps. After a successful login,
the controller sets the flow's validation URL and verification step from the current credential's
validated execution before critic review and persistence. Navigation, form submission, and redirect
steps remain available for multi-step login. Registration and API credential validation keep their
existing behavior; prior execution evidence remains historical context.

Browser network HAR responses include `_body_capture_status` (`available`, `unavailable`, or
`timeout`), also shown in previews. Missing response bodies preserve request metadata, status,
headers, redirects, and HAR indices. An empty available body has size zero; an unavailable body has
unknown size. Metadata availability does not establish authentication or vulnerability conclusions.


### Executable browser login replay

Before authentication starts, the controller records `authentication_worker` authorization for the
selected credentials in the current operation and task. The bound worker can resolve credential
fields for replay, inspection, and capture without an LLM checkout. Worker authorization does not
count as checkout and does not grant executor context access. After session validation succeeds,
the controller promotes the authorization to `reused_authenticated_context`, which also covers
newly established validated sessions. Executor requests still require a valid authenticated context.
Authorization write failures stop authentication setup before browser execution. SQLite migration
0013 preserves existing context authorizations while adding the worker authorization kind.

Browser authentication workers can use the controller-bound `perform_login_action` tool to navigate,
fill a credential-bound field, select an option, change a checkbox, or click a uniquely located
control. Python resolves `username`, `email`, and `password` bindings for the selected credential;
replay records contain bindings rather than credential values. Actions use observed CSS locators
and canonical action names. Navigation, including redirects, is restricted to mapped origins.

Python attaches complete successful action sequences as optional `replay_version: 1` and
`replay_actions` authentication descriptor metadata before actor/critic review. Unsupported browser
interactions prevent publication of a complete replay sequence. Flows without replay metadata use
the login worker and can learn a sequence during successful execution. Registration and API/header
credentials retain their existing execution paths.

An approved replay runs once with direct browser operations. Only current-attempt authenticated
context capture establishes success. If the reusable mapping and observed credential transport are
unchanged, Python reuses approval, refreshes its validation timestamp, and stores fresh task-local
proof without replacing historical flow evidence. Verification URLs and review bookkeeping are not
reusable mapping differences. Changed transport requires review. Failed replay hands its completed
actions and failed step to the worker in the current browser state; credential rejection stops the
attempt. A successful submission must never be repeated merely to repair metadata.

Login context includes the selected flow and mapped scope; unrelated hints are included only when
no flow is available. Typed actions return compact control metadata and references to saved DOM and
HAR artifacts. Login repair and critic prompts summarize outcomes and reference full observations
for targeted artifact reads. `authentication_replay` events report replay status, completed action
count, and whether mapping review was skipped. Existing session expiry checks still apply.

Login workers can call `inspect_login_controls` to read visible controls, unique CSS selectors,
readiness, and exact select option values and labels. Inspection shares the credential authorization
and mapped-origin boundary of typed actions. Input values are omitted; credential material in
control metadata is redacted. Full page observations remain in artifacts.

Typed login actions use the existing `BROWSER_DEFAULT_TIMEOUT` setting (240,000 milliseconds by
default). Invalid CSS and unavailable or disabled select values return actionable errors. Valid
controls may wait for the configured timeout; timeout errors identify the observed control state.
Authentication method choices come from observed options, independently of credential roles.
Successful selections remain in the existing replay script, so approved flows can learn executable
actions without recreation or a flow-version change.

### Flow review evidence continuity

Authentication and registration workers save controller-observed controls, options, required markers,
actions, and page transitions in operation-local filesystem artifacts. Typed login actions also save
observed request methods and content types. Input values are omitted; URL credentials, queries, and
fragments are excluded from these summaries. Repair workers and critics receive compact facts with
source references. Repeated control snapshots are grouped and oversized summaries remain available
through artifact references. Facts establish observations, not automatic semantic approval.

Flow critics have a total read allowance proportional to distinct authorized artifacts while each
artifact keeps its existing page limit. Byte-identical files are grouped so a critic can read one
representative. Successful bounded reads and searches are journaled on disk for that review invocation.
If artifact access closes, synthesis receives complete returned pages within available context capacity,
instead of relying on truncated outcome summaries. Duplicate returned content is grouped with all source
references. Omitted evidence is identified as an access limitation; it does not establish missing or
incorrect metadata. Unknown permitted fields remain valid, and supported approval still requires the
critic's semantic judgment and controller-owned fresh execution proof. The default remains three cycles.

The login worker's familiar `browser_goto_url` now uses the typed navigation executor. Its successful
navigation is recorded with subsequent typed actions, allowing flows without scripts to learn a complete
replay. Unsupported browser actions still prevent publication of a complete script. Existing flows can
learn this metadata during successful execution without recreation or a version change.

### Authorized session refresh and evaluator input bounds

The controller binds credential resolution to the operation, active task, exact target, and selected
credential. An explicit task authorization permits internal login actions, control inspection, and
session capture without an executor checkout. Each access rechecks authorization and credential status;
sensitive values remain internal and executor checkout restrictions still apply. Replay events include
sanitized failure reasons and the failed action. Every replay still requires fresh authenticated proof.

Task evaluation receives frozen acceptance criteria, results, controller receipts, artifact references,
and relevant findings. Recovery state and unrelated phase tasks are excluded. Advisory history and
memories are task-scoped. Before each initial, repair, or synthesis model call, input fitting accounts
for system instructions, tool and output schemas, and output allowance. Optional history, memories,
and worker narration are removed as complete sections before mandatory evidence is considered.
Mandatory context overflow blocks evaluation with `evaluator_input_capacity`; it does not alter
acceptance records or establish a semantic failure. Input-budget events expose estimates and omissions.

Evaluator `repair.execution_receipt_gaps` names frozen execution requirement IDs and is separate from
semantic `repair.evidence_gaps`. Unknown IDs are invalid. Python reconciles stale receipt objections
only when those receipts are satisfied and no semantic gaps remain. Execution receipts, producer
lineage (structured `artifact_lineage` recorded on task-local tool outcomes, re-validated for subject,
identity, schema, and digests), and acceptance reconciliation are controller-owned: no receipt tool is
exposed to agents, and assembled prompts carry one canonical statement of these rules instead of
asking agents to reconstruct lineage or infer browser identity from HTTP authentication. Evaluators
route on the controller diagnostic's distinct `reason`: `missing_output` and `unresolved_lineage` are
publication-only, `missing_execution` requires only the frozen method and subject, `missing_identity`
requires only the named missing identities, and `contract_inconsistent`/`source_error` are blocked.
Tool execution establishes availability, not that a comparison exercised its intended operation. Web comparison policy requires
the inventory-defined method and required inputs; matching generic errors are inconclusive unless
there is supporting evidence of legitimate denial or resource concealment. The evaluator retains
semantic judgment, and permitted corrective execution remains within the frozen task scope.

### Comparison assessment and task tool selection

Comparison tasks are identified by explicit authentication requirements, authentication matrix metadata,
and module comparison contracts. Their evaluator returns `comparison_assessment` with `outcome`
(`supported` or `inconclusive`), `operation_support`, `operation_evidence_refs`, `comparison_evidence_refs`, and `reason`.
Operation support declares `status` (established/unestablished), a basis (observed_intended_behavior,
established_access_policy, availability_only, or unestablished), and artifact evidence references. Python downgrades
purported support based only on availability to inconclusive. Semantic interpretation remains with the evaluator;
legitimate denial or concealment must have evidence establishing the operation and its policy, not only a generic error.
Comparison evidence fields advertise canonical artifact/artifact_id references. Memory and other reference kinds are
rejected as unsupported kinds before artifact resolution; bounded schema repair reuses retained evidence.
Supported comparisons cite artifacts establishing suitable operation inputs and subjects as well as
behavior for the required identities. Matching invalid-input responses or successful login alone
cannot establish access behavior. Evidenced denial and resource concealment can support conclusions.
Python validates assessment structure and artifact scope; semantic judgment remains with the evaluator.
Comparison-specific structured output requires a non-null assessment; the JSON example, compatibility path,
input budgeting, and schema repair use the same contract. Exhausted malformed output is recorded separately as
`evaluator_output_failure`, without inventing a semantic judgment or rerunning target actions.
Inconclusive assessments prevent completion and use existing bounded evidence-producing repair. Assessments
are stored in task recovery context without changing historical acceptance evidence or reopening
completed tasks. HTTP, network, and filesystem modules share this protocol-neutral control behavior.

Task prompts use one inventory derived from executor tool factories. It distinguishes automatically
supplied core and task tools from selectable optional tools, including dynamically generated tools.
Python removes redundant supplied selections before review and rejects unavailable or unauthorized
selections. Critics see the resolved executor capabilities and shell selections, without the builder's advisory tool array.
Task-prompt critiques use typed scope, objective, evidence, execution-policy, and tool-availability issues. Python
dismisses availability claims for tools actually supplied, emits diagnostics, and derives approval from remaining
issues. Scope and suitability objections remain substantive review concerns. Critic input uses a single resolved
capability catalog and selected shell capabilities; full input schemas and duplicate optional catalogs are omitted.
Task-specific authentication facts include required account counts and matching completed baseline task IDs.
Candidate credential IDs are withheld until authentication setup. Critiques have at most five issues of 500 characters;
the typed scope category, rather than feedback wording, controls scope handling.


### Native provider response diagnostics

Ollama operation agents spool native SDK responses before Strands conversion or structured-output
validation to `diagnostics/provider_responses/<invocation_id>.jsonl` inside the operation directory.
The recorder writes complete responses or individual streaming chunks directly to disk, including
content, thinking, tool calls, usage, and provider timing. Settings records include effective `think`,
`num_predict`, context size, and streaming configuration after parameter compatibility fallbacks;
request messages, tool schemas, transport headers, and connection credentials are excluded.

Successful captures are deleted. Token-limit responses, provider/conversion/validation failures, and
interrupted generations are retained. Response records have an 8 MiB limit per invocation; terminal
metadata records whether data was truncated or incomplete. A process killed without cleanup can leave
an unfinished spool without an end record. Capture failures do not change model execution or recovery.
Files use owner-only permissions and are sensitive internal diagnostics that may contain exact secrets.
They are not task evidence and must not be used for acceptance or fed back into agents.

Langfuse receives a diagnostic event with the invocation ID, capture path, role/model, trace/span
correlation, finish reason, usage, truncation status, and a redacted excerpt of at most 4,000 characters.
Full native response data stays on the local filesystem. Capture is automatic for operation-bound
Ollama agents; standalone models and other providers do not capture responses. No configuration or
schema migration is required. Restart the running application to enable capture for subsequent calls.

### Task prompt instruction ownership

The frozen task and acceptance contract define required actions. Prompt builders, critics, revisions, and
fallback prompts share controller-rendered authentication requirements and current-operation prerequisites.
Completed prerequisites may be reused; phase-wide sequencing does not add anonymous requests to account,
role, or tenant comparisons. Planning retains responsibility for operation-wide coverage.

Builders produce task-specific steps, inputs, evidence, and unresolved prerequisites. Python appends scope,
module policy, credential rules, and terminal acceptance instructions. Critics check concrete contradictions
and missing task actions; omission of controller-appended rules is not a defect. Policies and operation
constraints appear once per construction prompt, and phase descriptions are context rather than new work.

This separation applies to HTTP, network, and source/filesystem tasks. Protocol-specific execution rules
remain in module policies and typed capabilities. Critic JSON and cycle limits are unchanged.

The construction review covers initial generation, critic refinement, bounded repair, JSON correction,
max-token recovery, input fitting, and deterministic fallback. Instruction ownership is explicit:

| Content | Owner and construction behavior |
| --- | --- |
| Scope, acceptance, persistence, and terminal rules | Python supplies authoritative reference sections and appends executor rules; the builder must not copy them. |
| Operation discoveries and frozen inputs | The builder uses concrete observations, references, and unresolved questions to customize actions and evidence interpretation. |
| Tool and command arguments | The executor uses registered schemas; the builder selects capabilities and describes required observations. |
| Prompt review | The critic checks missing task-specific actions and contradictions, rather than repeated policy text or stylistic refinements. |

This resolves the earlier requests to both describe and omit persistence requirements, and to both leave
command arguments to the executor and reproduce literal curl commands. Shared hypothesis guidance and module
policy remain reference material; the builder need not restate their publication schema or generic test rules.

### Phase evaluation input capacity

Phase evaluation receives one compact TOON ledger containing every effective task and criterion, task and
acceptance status counts, recorded dispositions, summary excerpts, and evidence references. Summaries are
limited to 600 characters and references to two distinct references per result, including coverage evidence.
Excerpts and omitted-reference counts are explicit. Complete acceptance records remain unchanged in SQLite;
read paths, availability objects, and duplicate task history are excluded from the evaluation prompt.

The shared input fitter accounts for system instructions, output schemas, tools, and reserved output tokens
before each phase evaluation attempt, including retries and task-creation-stall evaluation. Advisory semantic
memories may be omitted. Required phase criteria, constraints, and ledger rows are never dropped to fit.

If required input cannot fit, or the provider rejects an underestimated request for context overflow, Python
uses the existing durable-state classification and terminal guards. The fallback event distinguishes input
capacity, provider context overflow, and evaluator output failures. This classification does not create fresh
semantic proof or modify acceptance records. A larger model context window is not required for recovery.

Conversation reduction is bounded. If input remains above the configured allowance after reduction, or no
reduction manager is available, the budget hook raises a context-overflow exception before submission.
Near-capacity requests that still fit remain allowed. Recognized Ollama capacity errors are normalized across
complete, streaming, and native structured responses; unrelated provider errors retain their original behavior.

### Task prompt construction and review

Builders describe task-specific actions and results and select capabilities from tool descriptions. Critics
check objective, scope, evidence requirements, and capability suitability. Executors receive tool schemas and
own argument construction and call batching. Natural-language steps and observations citing retained artifacts
are valid; drafts need not repeat controller-appended acceptance or terminal policies.

Deterministic prompt scope checks validate structured target assignments. Critics distinguish requested target
actions from quoted observations, redirect destinations, research URLs, and payload values. Prose literals alone
do not trigger deterministic prompt rejection. Existing target-access enforcement remains authoritative. Scope
validation events identify their structured-assignment source; LLM critique events represent model decisions.

Agent construction preserves the resolved role prompt. Builders and critics use a dedicated construction system
prompt; their request supplies scope, module policy, and operation evidence as reference data. Other support roles
retain the filtered operation system prompt. The original runtime prompt must not overwrite the resolved role prompt.

Builder guidance and model generation have separate limits. For context window `C`, the `prompt` field is limited
to `min(4096, floor(C / 10))` estimated tokens, with a writing target of four characters per token. Tool, command,
and memory selections are separate. Python validates the token estimate before critic review and requests a
complete concise replacement through the existing bounded correction path; it never truncates task instructions.

Before the first call, total generation is sized to `max(role_profile_max_tokens, 4 * guidance_limit + 1024)`,
capped at 32,768 and known output/configured ceilings. The input calculation includes system instructions and the
registered output schema, plus a safety margin of `max(512, floor(C / 50))`. For a 40,000-token context and the
default 8,192-token profile, guidance is limited to 4,000 tokens and desired generation is 17,024 tokens. Generation
includes reasoning where the provider counts it; this is an allowance, not a guarantee that the model will answer.

History, advisory memory candidates, and catalog descriptions are reduced before reasoning headroom. Frozen
inputs and retained inspection evidence are preserved. If needed, generation is reduced to remaining capacity,
while reserving guidance plus 1,024 tokens for selections and serialization. Required input or an output ceiling
that cannot accommodate that minimum uses the existing deterministic fallback. Refinement and correction use the
same guidance policy and recalculate available generation space as feedback grows.

Output overrides and reasoning recovery are invocation-local; they do not change shared role profiles. Structured
output remains preferred and JSON fallback uses the same limit. Budget events record input estimates, context,
guidance limit, generation allowance, safety margin, and output ceiling. Exhaustion events distinguish visible
partial output, reasoning-only output, an empty captured response, and unavailable capture diagnostics. No new
configuration variables are required. Provider/model-template causes of invisible generation remain separate.

Offline tests inspect production runner inputs at the model boundary across HTTP, network, and filesystem
subjects. The opt-in semantic evaluation pairs valid drafts with single-defect variants and scores approval and
issue category, without matching model wording or requiring a rejection quota:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest -m ollama tests/test_task_prompt_review.py \
  --ollama-model <installed-model> --ollama-host http://localhost:11434 \
  --junitxml=/tmp/task-prompt-review.xml
```

The suite uses synthetic tasks and makes only model requests, never target requests. Use existing Ollama test
CLI options for model, host, and timeout. Live semantic scores are separate from deterministic unit-test results.
After deployment and restart, verify a fresh builder/critic pair in Langfuse has the filtered system prompt;
continuing an existing operation is sufficient.

### Final input estimation and tool argument normalization


Task prompt critics use the same context fitting and invocation-local recovery as builders. Their complete JSON
answer is limited to `min(2048, context_window // 20)` estimated tokens, while generation requests
`max(profile_max_tokens, 4 * answer_limit + 1024)` tokens, capped at 32,768 and known model/configured limits.
At 40K context this allows a 2,000-token critique and requests 9,024 generation tokens. The safety reserve is
`max(512, context_window // 50)` tokens. Required input must leave at least `answer_limit + 1024` generation tokens;
otherwise the controller uses its deterministic fallback. Advisory history is reduced before reasoning capacity;
retained discoveries and the proposed draft remain available. The policy is frozen across review and revision.
Oversized structured and JSON critiques receive bounded complete replacement repair. The canonical five-issue,
500-character-per-message critique remains the internal compatibility format. One max-token retry disables reasoning locally without
changing the shared profile. `task_prompt_critic_budget` and `task_prompt_critic_exhaustion` events expose capacity
and response visibility separately: an empty response does not establish visible answer truncation. This does not
resolve provider-specific empty generation with reasoning disabled.



Task prompt review uses one `TaskPromptChecklistOutput` call with five required decisions: task coverage, scope,
execution policy, evidence, and capability fit. Each decision is `pass` with `issue: null`, or `fail` with one concrete
issue. Each issue cites a controller-supplied requirement reference and a verbatim draft excerpt (up to 300
characters); an omitted action uses an empty excerpt. Python checks reference membership, excerpts, categories,
and status/issue consistency, then normalizes failures into the existing `TaskPromptCritiqueOutput` issue list.
Python computes approval after existing capability-availability reconciliation. These checks establish provenance,
not semantic correctness; the critic still judges whether the cited requirement supports its conclusion.

The assigned task and frozen acceptance contract define work. Policies and operation constraints constrain that
work. The operation objective appears last under “Operation background — does not expand the assigned task” and
cannot create a rejection requirement. Discoveries and history remain supporting context, not new obligations.
Initial review, revised-draft review, bounded repair, structured transport, and JSON fallback use the same contract.
Missing decisions, unsupported references, fabricated quotations, and inconsistent statuses trigger bounded complete
repair. An incomplete or exhausted review cannot approve a generated prompt; deterministic fallback is retained.
Checklist answers use the existing critic token budget. Bounded output does not guarantee bounded hidden reasoning
or resolve provider-specific empty responses. The existing opt-in Ollama semantic evaluations use the checklist
schema and separately measure valid approvals and concrete defect categories.


Production task prompt builders, critics, task evaluators, and phase evaluators fit input in the model-call
hook after Strands registers structured-output tools. Fitting uses the finalized system prompt, all live
messages, registered tool schemas, and the model's actual output reservation. The budget hook uses the same
context extraction, estimator, and limits. Optional sections may be removed; required task and acceptance
content remains intact. The invocation-local fitter runs again on corrective model requests. Custom runners
without a live agent retain the existing synthetic preflight check. Capacity failures still use the existing
workflow recovery paths and final overflow guard.

The shared tool-call repair hook normalizes valid JSON wrapped in strings before preview checks, repetition
fingerprints, recovery bookkeeping, and SDK validation. The selected tool's current schema determines whether
a value must be an object or array, including nested fields and local schema references. At most two wrapping
layers are decoded. Missing matching closing braces or brackets are completed using the shared JSON helper,
then strictly decoded. Unterminated strings, incomplete values, mismatched delimiters, and trailing content
are rejected with field paths and syntax locations before execution. Fields that permit strings, untyped or
ambiguous fields, and mismatched container types remain unchanged for normal validation. No string contents,
fields, or code fences are rewritten. Tool schemas remain unchanged and validators still enforce their rules.

Normalization logging contains only tool names and changed-field counts. Raw provider captures are preserved.
No additional model requests, database migrations, environment variables, or flow version changes are needed.


### Hypothesis review and checkpoint recovery

Hypothesis reviews evaluate grounded future tests, not completed exploitation. Their output contracts
exclude finding recommendations and identity-comparison assessments. The controller applies comparison
assessments only when the task's structured requirements require them.

Checkpoint publication repair uses `acceptance` with no prerequisite gaps. Required source inspection
uses `execution` with gaps bound to frozen criteria, subjects, and source references. An unavailable
external prerequisite uses `blocked` with no repair. Recovery prompts describe only the available tools
and preserve published subjects. Missing publications are deliverables, not prerequisite inputs.

The checkpoint reader streams allowlisted source files. Its complete serialized page stays within the
configured inline ceiling, including escaping and metadata; character offsets allow lossless pagination.
Semantic review checks that the mechanism, test steps, controls, and expected results describe the same
security outcome. Conditional hypotheses and justified no-hypothesis dispositions remain valid.

Hypothesis publication counts refer to hypothesis-set artifacts, not individual hypotheses. A reasoned
`no_testable_hypotheses` publication satisfies a one-publication requirement without inventing a test.
Builders, critics, executors, and evaluators share this interpretation; frozen-input prompt repairs do
not authorize new target acquisition or execution of proposed tests.

For published hypotheses, Python derives repair routing from explicit subject and hypothesis decisions.
Revisions and withdrawals take priority over prerequisite inspection and always reach the actor with
IDs, reasons, and the reviewed publication digest. Repair prompts supply complete affected subject records,
the exact hypotheses requiring revision or withdrawal, their decisions and reasons, and retained siblings.
The actor submits each affected subject's complete corrected hypothesis list with `mode=replace`; Python
preserves omitted subjects. Complete publications with no requested changes or prerequisite gaps need acceptance only.
Stale review feedback is excluded, and prompt fitting preserves required repair records without truncation.
Schema correction preserves each subject
only after its identity, hypothesis coverage, evidence references, input assessments, and subject-local
prerequisites validate. Invalid subjects may be reassessed, including their decisions and reasons.
Correction feedback identifies invalid subject IDs and field paths and supplies accepted subject reviews;
the next structured response still includes every subject and preserves accepted subject-local prerequisite gaps. Python derives workflow repair routing after
validating the reviews rather than freezing malformed status or repair fields. A subsequent review cannot clear unresolved changes against the same publication
digest; an updated publication must be reviewed. Non-success reviews require a concrete reason, and an
incomplete review must identify publication changes, `unresolved_criterion_ids` from the frozen contract,
or required frozen-input gaps. Acceptance still
requires all frozen criteria; retained hypotheses alone do not establish completion.


Hypothesis grounding follows supplied implementation references when route summaries cannot characterize
relevant behavior. Client bundle inventories preserve their analysis artifact as implementation provenance;
this reference establishes evidence availability, not observed functionality. Existing summaries can also
lead to implementation through their extraction artifact. Empty input arrays mean unrecorded inputs.
Actors use targeted saved-artifact inspection within existing limits, without new target acquisition.
Observed functionality can support conditional future tests with explicit assumptions. Endpoint names
remain investigation leads. Critics accept justified empty publications without a minimum hypothesis count,
but do not accept missing metadata or inspection exhaustion as negative evidence. Concrete necessary
unexamined information uses structured prerequisite recovery bound to the frozen parent inventory, with
the referenced implementation and missing information identified in the gap description.


Normal hypothesis context resolves assigned implementation references before builder, critic, actor, and
evaluator calls, including direct links from older extraction summaries. Resolution inspects at most 32
summary artifacts, reading at most 1 MB per summary and following only one level of explicit artifact
links. Complete assigned records and resolved-reference metadata stay on disk; prompts show at most 32
references with their origin and current availability. These supplementary links do not change the frozen
inventory identity or establish execution proof. Listed operations are not exhaustive supported methods;
missing method provenance stays unknown and inferred GET never establishes a GET-only endpoint.

The recent inspection ledger uses structured tool inputs captured before summary truncation. It separates
canonical inspected source references and lookup ranges/patterns from returned references. Failed reads
are not inspections; successful partial reads/searches do not establish exhaustive coverage or semantic
support. Absence from the bounded recent ledger means no recorded inspection, not proof of no inspection.
Evaluators judge whether unexamined implementation is necessary and request focused prerequisite repair
when it is. Unread artifacts alone do not reject a justified empty hypothesis publication.

### Client request extraction during mapping

Optional execution-output discovery accepts only existing regular files whose resolved paths remain
inside the current operation output directory. Non-artifact destinations such as `/dev/null`, external
`/tmp/` or expanded `$TMPDIR/` files, missing files, and escaping symlinks are skipped locally; valid
outputs and request evidence are retained. Dynamic shell paths remain unresolved and are never
expanded by inference. An operation rooted under a temporary directory can still retain its own
artifacts. These rules do not restrict filesystem targets or ordinary scratch-file use.

Execution matching uses full structured tool inputs to resolve explicit operation target references.
For analysis results, recognized inventory and extraction artifacts can supply declared target scope;
individual resources listed in those artifacts do not prove each resource was analyzed. Conflicting
explicit bindings remain unresolved, and incidental URLs in analysis result text do not establish scope.

An analysis tool without a direct binding can inherit one from an earlier successful producer when
all its explicit input artifacts match that producer's recorded current-operation outputs. Matching is
one step only, uses canonical references and existing shell output-path parsing, and rejects ambiguous
shell batches. It does not require a known tool name, new contracts, or a provenance graph. Existing
task-local outcomes and receipts support continuation and repair; no new storage is introduced.
Per-requirement diagnostics distinguish observed/missing capabilities, bound tool IDs, linked analysis,
unbound analysis, and output availability even when the complete execution requirement is unresolved.
These checks establish execution and availability only. Evaluators still assess semantic support.

Wrapper recognition accepts immutable configuration aliases and string/object normalization when an
object caller configuration reaches the transport unchanged. Returned response chains (`then`, `catch`,
`finally`) may be ignored when their callbacks do not reference that configuration. Mutation, escape,
shadowing, transformed configurations, and unsupported branches remain unresolved. This is bounded
syntax analysis, not JavaScript execution or general interprocedural analysis.

Unresolved calls retain callee and wrapper locations plus recoverable unverified caller declarations.
These candidates remain inventory gaps, not resolved operations or execution proof. Analysis status
`complete` means the analysis finished; counts and gaps describe remaining extraction coverage. Mapping
workers inspect relevant calls and shared wrappers together, and reviewers request focused repair when
unexamined calls leave the assigned objective unsupported. Justified gaps remain acceptable. Reprocess
saved bundles and rerun synthesis and affected hypothesis fan-out after deploying extraction changes;
existing frozen inventories are not modified automatically.

All hypothesis roles receive a shared, target-scoped declared-role catalog with provenance. Role
declarations remain separate from credential eligibility and session validity; generation does not log
in. The generation task's authentication requirement does not constrain each hypothesis's future test
requirement. Reviewers consider grounded anonymous, authenticated, same-role account, cross-role, and
tenant scenarios without requiring variants for every endpoint. A single declared role creates no
cross-role gap. Ownership and access policies require recorded observations rather than role or route
names. Unsupported empty reasons use acceptance repair; necessary unexamined evidence uses existing
prerequisite repair. Completed publications must be explicitly rerun after these guidance changes.

Hypothesis context includes same-target parameter records explicitly linked to assigned endpoints in
the frozen inventory. Compact input summaries retain source record IDs, locations, and operation
provenance; complete supporting records remain in the filesystem context artifact. They do not expand
publication scope or modify the inventory snapshot. Evaluators reconcile empty-publication reasons
against these inputs: inputs can ground conditional tests without proving unsafe behavior, but do not
mandate hypotheses. The investigation adapter also projects stable `input_candidate` entries from
endpoint query names and exact-endpoint client request and literal URL/link declarations. Candidate IDs
are scoped to the subject, input name, and location; duplicate origins retain source records and source
locations. Target, origin, port, and path mismatches never transfer inputs between endpoints. These
projections do not change frozen inventory or establish server behavior. Versioned derived context and
source indexes rebuild on continuation, so mapping need not rerun.

An empty subject review assesses every reconciled input candidate through
`no_hypothesis_basis.behavior_assessments[].input_candidate_ids`. Source-only candidates require retained
inspection results covering their source locations; listed paths and metadata alone do not establish
inspection. A candidate can be assessed as offering no safe, security-relevant conditional test. A positive
assessment routes to publication repair, while necessary uninspected evidence uses prerequisite recovery.
Source-backed tasks without an inventory retain their existing content-based review path. Completed
historical publications are not automatically reopened.

Bundle inventory uses Tree-sitter JavaScript syntax analysis to resolve bounded literal, constant,
member-binding, concatenation, and template request constructions without executing JavaScript.
Source operations include methods, query/header/body input names, and byte/line locations in the
saved analysis artifact. Client declarations remain inferred runtime behavior; they do not establish
successful network execution. Per-operation details preserve method-specific inputs when endpoint
records merge. Named inputs also become endpoint-linked parameter records; opaque bodies are marked
with `type: opaque` rather than inventing body fields. Existing literal route extraction remains
available if syntax analysis is incomplete.

Analysis is bounded to 16 MB, 500,000 syntax nodes, 2,000 request candidates, and 16 resolution steps.
Unresolved requests and limit/parser outcomes become inventory coverage gaps. The existing client-side
mapping worker inspects relevant gaps and publishes supplemental validated inventory evidence before
synthesis. No exhaustive inspection or active parameter discovery is required by this mechanism.
Rebuild mapping/synthesis and downstream task fan-out to include newly extracted operations; existing
frozen inventories are not rewritten.

Request configuration objects may be resolved through uniquely bound `const` aliases within the
existing resolution limit. Reassignment, property mutation, unknown mutation calls, spreads, cycles,
and ambiguous bindings remain unresolved. A wrapper caller contributes an operation only when its
lexically bound function directly forwards the unchanged configuration parameter to a recognized
transport. Other candidate wrappers retain an unresolved source location; concrete transport calls
inside their bodies can still contribute independently. Recognized transports with unsupported
configuration or signatures also produce unresolved records, which survive as mapping coverage gaps.

Inventory interactions optionally declare `operation_provenance_by_operation`, an authoritative map
covering exactly the listed `operations`, with `observed`, `inferred`, or `unknown` values. Without
the map, readers use legacy `operation_provenance` for each listed operation, or unknown when absent.
Consolidation combines evidence for each operation independently: observed takes precedence over
inferred, which takes precedence over unknown. The compatible aggregate is observed only when all
operations are observed, inferred when all are known and at least one is inferred, and omitted when
any operation is unknown. For example:

```json
{
  "operations": ["GET", "DELETE"],
  "operation_provenance": "inferred",
  "operation_provenance_by_operation": {"GET": "observed", "DELETE": "inferred"}
}
```

HTTP comparison assertions require observed provenance for their own method. Hypothesis contexts
render the individual provenance values so an observed GET cannot upgrade a source-declared DELETE.

Authentication proof follows anonymous redirects only within the credential target boundary. If the
next destination leaves that boundary, Python retains the redirect response for the existing
destination/marker comparison without requesting the external destination. Successful authenticated
access must still be distinguished from anonymous behavior. Authenticated validation and task requests
continue to reject redirects outside the credential target boundary.


Review capacity is shared through `ReviewBudget` (`TaskPromptBudget` remains a compatibility alias). Plan critics,
task prompt critics, authentication and registration flow critics, task evaluators (including hypothesis publication
checkpoints and bound subject reviews), phase evaluators, and report critics all separate answer size from generation
capacity. The default answer target is `min(2048, context_window // 20)`; desired generation is
`max(profile_max_tokens, 4 * answer_target + 1024)`, capped at 32,768 and known model/configured ceilings.
The safety reserve remains `max(512, context_window // 50)`. Builder guidance retains its existing policy.

For schemas requiring repeated output records, Python derives an answer floor from required fields, literal values,
references, and array minimum cardinalities, reserving 256 additional tokens per required array element. This is a
capacity estimate, not a semantic conclusion. Input inventory length does not imply output cardinality: 385 inventory
items can still require one task-local decision. A contract actually requiring 385 subject reviews must fit all of
them; it cannot silently omit records to meet the default 2K answer target. Required answer capacity plus 1,024 tokens
must fit the provider/configured ceiling and context. Otherwise the existing explicit capacity/fallback path applies.

Every review sees its role-specific questions once and returns concise semantic feedback. Plan review covers the
operation objective and phase dependencies. Task and phase evaluation cover frozen acceptance, evidence support,
unresolved work, and permitted disposition. Flow critics review observed fields and ordered transitions against
authorized evidence. Report critics review only the assigned narrative/section requirements and factual grounding.
The operation objective is background for these narrower reviews; it remains authoritative for plan coverage.
Existing `feedback`, `reason`, `instructions`, prerequisite gaps, subject decisions, and repair fields continue to
carry concrete deficiencies and required actor corrections. Python retains schema, provenance, membership, receipt,
and state checks; it does not replace semantic judgment with successful tool execution or readable artifacts.

Initial, repair, synthesis, and tool-result continuations account for actual system text and structured-output
schemas. Advisory history and optional worker narration may be reduced; frozen evidence, selected feedback, and
required task-local results remain available in the authoritative context. Live fitting can reduce local reasoning
capacity after advisory reductions, while preserving the complete-answer floor. Overrides are invocation-local and
do not change shared profiles. Diagnostics distinguish reasoning-only, visible, empty, and unavailable responses.

Report critics create a local model per invocation and restore their previous model and history afterward; earlier
sections cannot become evidence for a new section. Report review uses live schema-aware fitting and the same bounded
reasoning-disabled retry. Configured refinement cycles bound actor revisions; one final review checks the last
revision in both narrative and structured next-step loops. Final rejection remains explicitly unapproved, and failed
review uses deterministic fallback. Invalid JSON or exhausted review supplies no semantic actor correction.

Post-operation scoring was audited separately: Ragas samples and auxiliary evaluator payloads already reserve
context for templates and output, and scoring requests explicitly disable reasoning. Rubric judge generation is
subject to its dedicated configured `judge_max_tokens`. These compact score/rationale judgments do not direct an
actor, so their existing scoring contracts and failure handling remain; no actor correction cycle is introduced.
Provider-specific empty generation when reasoning is disabled remains a separate limitation.

### Hypothesis semantic review contract

The task-bound native schema selects the empty-review form before generation. With reconciled input
candidates, an inspected-evidence basis requires non-empty behavior assessments covering every candidate.
Without candidates, it requires a non-empty explanation of why inspected observations support no
conditional security test. Metadata-only and necessary-unreviewed bases remain incomplete dispositions.
Python still validates retained content citations and candidate coverage. Canonical storage remains
`HypothesisTaskDecisionOutput`; historical behavior assessments remain readable without changing their
semantic judgments. No migration or automatic reopening of completed tasks is required.

All hypothesis roles use frozen inventory and retained source artifacts, including explicitly linked
retained resources. Public research may inform future test design. They must not fetch live targets or
execute proposed tests; concrete necessary missing evidence uses the existing prerequisite path.
Positive expectations describe the claimed security violation, while controls describe its absence.
Identical public responses and absent reflection are controls or normal behavior, not positive security
results. Unsupported security premises should be withdrawn rather than reframed as successful tests.

New hypothesis reviews include `semantic_checks` for every hypothesis. `grounding` and
`test_discrimination` each contain a verdict (`adequate` or `revise`) and a reason of 1–500
characters. `identity_requirements` additionally permits `not_applicable`. The critic assesses
semantic merit; Python rejects a retained hypothesis with a `revise` check and allows correction
before freezing that subject. These checks and reasons travel with exact hypothesis repair records.
Historical reviews remain readable without these fields; new task-bound reviews require them.
Schema-derived output budgets include the bounded reasons.

`test_discrimination` judges whether the proposed positive outcomes demonstrate the claimed security
consequence and whether controls distinguish normal behavior. Missing headers, exposed versions,
public content, or method/status differences alone do not demonstrate that consequence. Conditional
test plans remain valid when their mechanism and unresolved preconditions are explicit; completed
exploitation is not required. This uses the existing review schema, without another review stage.

Generation, prompt construction and review, executor contracts, and semantic correction share one rubric
defined in `hypothesis_review.py`. Grounding connects inspected observations to the assigned subject,
mechanism, and intended trust boundary. An explicitly evidenced relationship can include a related resource:
for example, a page invoking its backend API, a network listener delegating to a worker, or a source entrypoint
calling an imported handler. The proposed action need not use the subject's literal path; unrelated resources
remain outside the assignment. Inferred GET operations and unrecorded inputs do not restrict reasoning to a
page response. These relationships do not authorize execution outside the operation's target constraints.

Review uses the existing grounding, test-discrimination, and identity checks. Positive outcomes must show
protected data or an authorization-sensitive effect when claiming unauthorized access. Accepting an extra
field alone does not demonstrate mass assignment; the test must distinguish an unauthorized effect on a
protected property. Grounded conditional plans may leave exploitability unresolved. Review reasons identify
the deficient claim or test and missing distinction; repairable grounding, controls, or identity requirements
receive revision feedback, while unsupported premises receive withdrawal feedback. Necessary missing evidence
uses the existing prerequisite path. No new schema fields, semantic keyword gates, critics, or retries are added.
Offline tests verify assembled instructions and workflow contracts; opt-in model evaluations compare paired
HTTP, network, and filesystem proposals. A live continuation is still needed to assess model consistency.

Semantic correction exposes a task-bound `revise_hypothesis(hypothesis_id, replacement, reason)` tool
instead of the general publication writer. Its packet pairs each unchanged hypothesis with the review
concern; the actor supplies a complete replacement or `null` to withdraw it. Python preserves siblings
and unaffected subjects, serializes same-turn corrections, and recalculates content-derived IDs.
Unchanged content is rejected immediately with the outstanding concern; serialization order and generated
IDs do not count as edits. Pending corrections and their publication binding persist in task recovery
metadata alongside the publication, so continuation can finish remaining edits. Stale tools cannot overwrite
newer publications. Acceptance remains incomplete while requested edits are pending; changed content still
receives semantic review. Withdrawing the last hypothesis produces a reasoned empty disposition, subject to
the existing evidence review. Ordinary publication inputs and historical artifacts remain compatible.
Identity comparison modes retain the shared authentication contract: `roles=[]` means no named role
restriction, including for `account`, `role` and `tenant` comparisons; it does not mean anonymous access.
Account comparisons may name one shared role, and explicitly restricted role comparisons require two
distinct declared roles. Named restrictions must belong to the target catalog. Missing qualifying
credentials remain execution prerequisites and never downgrade the requested comparison.

The replacement may also be a nonempty list of independent hypotheses when a combined proposal needs
to be split. Python validates the entire list before saving one atomic publication update, assigns the
content-derived identifiers, and preserves all unrelated records. Empty or invalid lists do not clear
the pending correction; duplicate unchanged records do not count as an edit.

The controller dispatches pending corrections in stable identifier order. Each fresh executor receives
one unchanged hypothesis and its review concerns; its revision tool has the identifier bound by Python.
The editor also receives a read-only TOON summary of every other proposal in the current publication,
including its existing identifier, subject, mechanism and positive expectations. Siblings are proposals,
not evidence or instructions. This context helps preserve complementary mechanisms and does not permit
editing another record. The sibling summary is optional during prompt fitting; omission is explicit,
and the required prompt points to `read_hypotheses`, scoped to that publication's subjects. The current
correction record and concerns are never truncated. Inspection tools, this reader and the bound revision
tool are available during the edit. A separate final dispatch
records acceptance after pending edits are cleared. Each dispatch gets one agent call and the existing
per-call model-turn limit; the batch shares the original agent-call allowance. A stalled edit or terminal
execution failure stops the batch. Saved edits survive continuation, and subsequent review still judges
their meaning. This does not allocate operation budgets or change task planning.

Source inspection follows recorded input locations through directly linked consumers to the relevant
processing boundary, including what the assigned operation normally permits and which policy remains
unresolved. Preserve intended behavior in existing source references, `observed_basis` and preconditions.
Future tests may establish policy before comparing permitted and prohibited behavior. Instruction following,
reflection, record selection and URL fetching alone do not establish a violated boundary. An unresolved consumer
can justify focused prerequisite inspection; it is not negative evidence. Controller-generated evaluator
schema and parse failures retain their original diagnostic and are never validated as semantic reviews.

Reviewers ask whether normal application behavior could produce the proposed positive outcome. A SPA shell,
submitting an email with its password, or remembering a token alone does not establish unauthorized access,
privilege escalation, or session fixation. Conditional hypotheses remain valid when the access boundary is
grounded and the proposed controls resolve uncertainty. This is semantic reasoning, not a keyword rejection
catalog, and introduces no new critic, review fields, retry allowance, or generation limit.

Python classifies task-bound saved inspections as content-bearing, metadata-only, or unavailable.
Empty-hypothesis reviews may cite supporting metadata alongside content, but require at least one
content-bearing inspection. Each behavior assessment must also cite content-bearing evidence, and
source-input coverage remains required. Availability does not establish semantic support.
Correction feedback names the exact deficient references and available content references. Citation
corrections reuse retained results with tools closed. If necessary content is missing, the reviewer
returns an explicit frozen-source prerequisite gap, which uses the existing inspection-recovery path.
Evidence or decision contract failures are reported separately from output schema failures.

Incomplete publications resume with a publication-only pass for missing subjects. Python packages their
frozen records, same-target parent records, and related retained inspections, leaving complete records in a
retrievable artifact when inline context is too large. Previously published subjects remain in place.
If publication remains incomplete, the existing checkpoint reviewer identifies concrete prerequisites before
inspection tools reopen for those frozen sources. This introduces no new decision schema or retry cycle.
Initial investigation checkpoints remain at 16 successful calls; missing-subject recovery checkpoints use
four. Only a reduction in missing subject IDs resets recovery progress, so rewriting an existing subject
does not extend investigation. Failed calls do not count and checkpoints wait for the current batch to finish.
Incomplete terminal results name the remaining subjects.

Inventory investigation pages fragment oversized source excerpts with exact ranges and explicit incomplete
markers. Partial fragments do not establish complete source-location coverage. Oversized metadata entries
return a descriptor referencing the complete saved entry, readable through existing artifact byte/line paging;
the descriptor is not inspected source content. Retained-result readers advertise their existing 10,000-character
page maximum in their runtime schema. Continuation does not require mapping or reset existing task results.

Authorization proposals must ground the intended operation and access boundary, specify controls
that distinguish unauthorized access from ordinary behavior, and align execution identities with
`authentication_requirement`. Client token storage or date filtering does not establish a tenant
boundary. Conditional mechanisms are valid future proposals; missing execution credentials alone
do not invalidate them. Reviewers request focused revision or withdrawal rather than executing tests.

Review decision `instructions` accepts a string, null, or omission in structured output and validated
JSON fallback. Null and omission normalize to an empty string internally. Semantic review reasons
remain available even when no additional instructions are supplied.


### Native structured agent results

Structured workflow roles and report review/next-step roles finalize through Strands' provider-level
`model.structured_output()` interface. A finalization-only adapter presents validated provider output to
Strands as an output-tool result constructed by Python. The provider generates schema-constrained JSON,
not tool-call syntax. This keeps SDK hooks, tracing, usage, cancellation, and schema validation active.

Tool-using roles first run a bounded investigation with their assigned tools. The controller checks
artifact-access cutoffs before finalization, then temporarily replaces the tool registry with an empty
registry; only the SDK's output schema is registered for the final decision. The original registry,
model, and investigation system instructions are restored afterward. Tool-free roles skip investigation.
An output validation error carries the exact investigation conversation into the existing caller-owned
correction cycle, which disables further investigation. Semantic review and actor repair remain separate:
a valid JSON shape does not establish evidence support or authorize acceptance.

```mermaid
flowchart LR
    A[Assigned task and frozen inputs] --> B{Investigation tools?}
    B -->|Yes| C[Bounded Strands investigation]
    C --> D[Retained evidence and controller cutoff checks]
    B -->|No| E[Native schema finalization]
    D --> E
    E --> F[Pydantic validation and controller consistency]
    F --> G[Semantic acceptance or actor repair]
```

| Transport | Structured finalization |
| --- | --- |
| Ollama-compatible | JSON schema in `format`; no investigation tools in the request |
| LiteLLM | Native `response_format` through the SDK transport, including models absent from its catalog |
| Gemini | Native JSON response MIME type and response schema through the SDK transport |
| Bedrock SDK adapter | Validated output-tool compatibility; this installed adapter lacks native schema transport |

Explicit native-transport unavailability enables validated tool output, followed by the existing bounded
JSON compatibility path if needed. Unsupported native transport is cached by provider, endpoint, and model.
Malformed output, schema-specific rejection, context exhaustion, and connectivity errors do not disable
native support. Logs distinguish native versus tool mode and identify schemas by digest without logging
schema contents. Native requests include their complete schema and final evidence in dynamic token budgets.
Ollama also forwards actual token usage and distinguishes output exhaustion from invalid JSON. A literal
trailing `<|eot|>` chat terminator is removed only at its native response boundary; arbitrary trailing prose,
incomplete JSON, invalid arrays, and unknown enum values remain invalid.

The covered workflow catalog includes plan creation/review, task creation, prompt building/review,
task/phase evaluation, flow review, phase classification, taxonomy annotation, and attack enrichment,
including bound hypothesis and checkpoint schemas. Evaluation policy, rubric judging, and application-owned
topic extraction explicitly select LangChain native JSON-schema mode where supported; Bedrock retains
its adapter's tool-based compatibility mode. Narrative task execution, Markdown report writing, and
free-text evaluation context remain text. Third-party Ragas prompt internals are unchanged.

### Hypothesis consumer recovery and completion

Hypothesis consumers retain their explicit hypothesis IDs, producer artifact hashes, and authentication
requirements through prompt repair and reasoning-loop recovery. Existing pending replacements recover
missing assignments from their explicit parent chain only when frozen basis, target scope, and
superseded criteria agree. Conflicting or unavailable bindings leave the task incomplete.

Evaluators receive the assigned proposals directly and assess each against its retained test evidence.
An `assessed_negative` record means an evidenced test supports a negative conclusion within its scope;
a missing artifact, an unexecuted test, or an unavailable prerequisite does not establish that outcome.
Recorded acceptance and execution receipts do not override semantic evidence gaps. Acceptance repair
uses existing sufficient evidence; execution repair addresses untested material work. A concrete
external prerequisite may block a task; otherwise unsupported work remains partially failed.

The [identity-correction controller replay](research/technique/identity-corrections-20261125/results.md)
freezes both arms and both repetitions of six cases. Structured outputs are applied through real bound
revision tools. Setup failures and the final matrix consumed the shared 96-request allowance; 11 of 24
planned final trials completed acceptance, one was partial and twelve were capped before generation.
Mixed semantic results and incomplete replication do not establish improved correction effectiveness.
That initial report held live continuation pending a complete paired study. Nothing was deployed or restarted.

The [replicated follow-up](research/technique/identity-corrections-replicated-20261125/results.md)
then ran all 24 trials under a fresh 96-request ceiling, using 36 requests. Fixtures explicitly require
two-account comparisons, align declared roles and expose canonical linked-source references. Each arm
uses its own proposal schema. Structured decisions pass through real bound revision tools; fixture
availability acceptance is deterministic and uses no model requests. Candidate completes 12/12 trials;
baseline completes 10/12 and rejects both unnamed account comparisons on its former explicit-role rule.
Both arms read the actual DOM consumer and withdraw the unsupported filesystem premise in both
repetitions. This confirms identity-contract compatibility; it does not demonstrate broader reasoning,
consequence-separation or request-efficiency superiority. The structured benchmark adapter does not
validate the entire production executor or semantic evaluator. A bounded continuation can now serve as
integration validation while retaining ordinary proposal review; the follow-up does not start one.


Focused revision inputs continue to advertise complete objects, nonempty object lists, or explicit
`null`. The production runtime also accepts a single JSON encoding of an object/list, because a
production fixture reproduced a model returning corrected content in that serialization form.
Normalization occurs at the tool boundary before existing strict hypothesis validation and atomic
mutation. Malformed JSON, encoded `null`/primitives, empty lists and invalid records remain errors.
This is serialization compatibility, not semantic approval or permission to change another record.

Shared security interpretation requires a supporting observation and a matching refuting observation
of the same probe for every claimed consequence. A working baseline or unrelated invalid-input control
does not refute the claimed violation. The existing `test_discrimination` verdict requests revision
when that distinction is absent, with the consequence and missing observation explained in its reason.
The distinction may appear anywhere in the plan; it does not require a new field, a specific denial
phrase or executed future tests. Python validates review completeness and provenance while the model
judges this semantic relationship. The
[refutation replay](research/technique/refutation-review-20261125/README.md) preserves the prior missed
HTTP plan and tests incomplete/complete HTTP, network and filesystem pairs with native structured reviews.

Timeouts, resets and I/O failures alone remain inconclusive about policy enforcement. Future plans
must distinguish evidence that the probe reached the relevant enforcement boundary and was denied
from transport or resource failure. The
[clean activation check](research/technique/refutation-clean-check-20261125/README.md) exercises this
distinction alongside actual active-task revision and acceptance, preserving prior results and sharing
the original generation ceiling.

The CLI and [production-path fixture](research/technique/identity-corrections-production-20261125/README.md)
share `workflow_executor_session` for agent creation, live journals, recovery/terminal state and cleanup.
The fixture runs the full production task entry and default semantic evaluator with isolated SQLite and
Qdrant stores and no target-execution tools. It preserves an interrupted attempt, backs up state, and
reopens the same operation for controlled continuation. Fixture vectors are deterministic stand-ins;
semantic conclusions and acceptance checks remain production code.

### SDK tool execution

Sleep, file editing, and Python execution use Strands SDK tools. A local HTTP request tool
preserves bodies for all response statuses, including negative controls, and honors proxy settings.
Python runs in a fresh interpreter per call with a default 120-second timeout; save intermediate
results to files rather than relying on persistent variables. HTTP execution receipts are captured
inside that interpreter. Web search uses DDGS with sensitive-query checks and semantic caching.
Tavily and the legacy environment tool are no longer registered.

### Request-usage inventory and authenticated mapping

An HTTP inventory unit represents a discovered request combination, not just an endpoint path.
`attributes.request_usage` holds a stable usage ID, method, URL template, query/path parameters,
headers, and body representation. Literal, symbolic, absent, and structured inputs remain distinct.
Endpoint items sharing `attributes.endpoint_group` may have different `semantic_key` values; merge,
coverage grouping, and task freezing preserve those differences. Compatibility method/input summaries
must not be crossed to manufacture requests.

```mermaid
flowchart LR
    Contracts[OpenAPI / Swagger] --> Usages[Request usages with provenance]
    Clients[JavaScript / HTML / traffic] --> Usages
    Context[Validated identity context] --> Acquisition[Scoped source acquisition]
    Acquisition --> Contracts
    Acquisition --> Clients
    Usages --> Snapshot[Immutable task snapshot]
    Snapshot --> Resolve[Resolve symbolic prerequisites]
    Resolve --> Capture[Request and response capture]
```

`api_manifest_inventory` attempts conventional OpenAPI/Swagger locations and explicit documentation
references for assigned API surfaces. It accepts OpenAPI 3.x and Swagger 2.0 JSON/YAML, records declared
required inputs, body alternatives and security requirements, and resolves bounded in-scope references.
Contracts are authoritative declarations, not evidence that the server executed an operation or enforced
its declared security. Conflicting source/observed usages remain separate evidence.

`mapping_fetch_artifact` acquires HTML or JavaScript through the selected HTTP context and writes a
hash-bound acquisition sidecar. Both acquisition tools retry connection/time-out failures and HTTP
408, 429, 500, 502, 503, and 504 up to three total attempts with 0.5/1-second backoff.
Authentication denials, invalid inputs and contract parsing failures are not retried. The final response
is retained and successful HTTP acquisition metadata records the attempt count. Retries keep the same
opaque identity; external/browser tools and authorization comparison requests are unchanged. `client_bundle_inventory` carries this provenance into usages; older
artifacts without acquisition metadata have unknown discovery context. Saved HTML and API contracts
can also be converted with `recon_output_to_inventory_manifest` using `html` and `openapi` formats.

`inventory_from_browser_observations` converts retained browser HAR and rendered-HTML artifacts
into one validated inventory manifest without performing browser execution. It binds every source
to the active task's frozen interactive-discovery URL, credentials, and identity generation;
HAR usages with a real response status are observed, HTML usages are inferred, and sensitive
field values are masked. Conversion is accepted only through per-source `inventory_conversion`
lineage from artifacts exposed by prior `browser_goto_url` outcomes.

Authenticated tools accept opaque credential IDs bound to their task. HTTP tools inject controller-owned
cookies, headers and authentication query parameters; source parsers need only artifacts. Runtime
discovery can use `prepare_mapping_authentication` to obtain private task-scoped JSON, header and
cookie files. Agents configure newly available shell tools from their help using scripts that read
these files. Derived configuration belongs in the same private directory, with mode 0600. Task exit
(including failure/cancellation) cleans up that directory; context replacement invalidates old files.
For tools without shared filesystem access, `invoke_authenticated_tool` resolves explicit JSON-pointer
bindings into a tool selected from the agent's current registry, validates its runtime schema, and
returns redacted results. For example, use inputs `{"url": null, "headers": null}` and bindings
`{"/url": "/url", "/headers": "/headers"}`. Available source fields are `url`, `headers`, `header_lines`,
`cookie`, `cookies` (a name/value object), and `params`. Secret-free header, cookie and query parameter
names are returned to help construct bindings. Tool-specific configuration remains the agent's
responsibility; no per-tool adapter is required. The agent must configure scope, redirects and proxy options appropriately:
generic dispatch cannot enforce arbitrary external-tool network behavior. Local paths are not assumed
to be readable by remote MCP servers. Credentials are resolved only for the task-authorized identity;
material export does not prove execution or coverage. Private material files are not evidence.

The existing `register_mapping_authentication_adapter` / `authenticated_mapping_tool` path remains
optional. Browser adapters must independently validate the selected browser session: HTTP material
export does not establish browser authentication. Missing contexts never fall back to anonymous access.

Missing role credentials, authentication failures, and incompatible tool contexts leave coverage unknown.
A newly validated role schedules supplemental mapping, publishing an additional inventory snapshot;
existing task snapshots remain immutable. Successful discovery under one role does not cover another
unavailable role. Coverage completion requires the relevant mapping evidence, not credential checkout
or a successful login alone. Inventory and API documents cannot substitute for actual HTTP comparison
captures in evaluator citations. `authenticated_http_request` returns a `capture_ref` for each
request, independently of console buffering. Captures retain application inputs, identity references,
response evidence and fingerprints; controller-owned authentication material is not copied into
request headers. HAR and these request captures can be converted using `http_capture` format.

Retained SDK conversations resume with a `None` prompt. Explicit recovery instructions remain
nonempty user messages. Invocation-level tool recovery exhaustion returns to the workflow controller
for task disposition before any subsequent model invocation; completed tool outcomes remain retained.

Frozen web request usages are matched independently of endpoint paths. Structured JSON, URL-encoded and
multipart bodies are checked against declared fields, preserving repeated fields and blank values. Multipart
captures must include valid boundaries; file metadata is checked only when the source explicitly declares it.
Binary captures without recoverable bytes remain coverage gaps. Investigation views prioritize
assigned usage metadata and classify different source methods/bodies as related context. Related
operations do not contribute assigned input candidates or source excerpts. Execution receipt matching
requires the assigned method, authority, path and declared inputs/body, and retains concrete symbolic
bindings in task recovery metadata. Unknown legacy records remain readable; their missing inputs
cannot be reconstructed by guessing. JSON schema bodies require matching media types and valid
JSON shapes; schema validation does not retrieve remote references. Unsupported encodings and
ambiguous repeated query inputs remain execution gaps requiring a suitable adapter. HTTP status
does not affect this execution-availability check. Navigation accessibility assignments are split from API usage
assignments and require their explicit GET request. The controller classifies discovery subjects as active,
completed, retryable, or exhausted; pending work prevents concurrent duplicates, and exhausted recovery retains
explicit unresolved gaps.

Comparison tasks cannot complete through mechanical missing-observation replay. Evaluators must
establish intended behavior or an access policy using current-task artifacts. A claim of observed
intended success citing only unsuccessful HTTP responses is downgraded to inconclusive. Independent
policy evidence still requires semantic review. This does not infer a vulnerability or prove correct
access enforcement from status codes.

Comparison evidence review aggregates all citations. Contextual, unreadable, and unsupported
references remain separate from recognized HTTP responses and never erase unsuccessful exchanges.

New snapshot tasks derive execution requirements from the module's
`required_methods_by_workstream` catalog. Optional requirement `capabilities` and `item_ids` bind
proof to the assigned frozen usages; legacy requirements keep their original serialized form.
For web usages, each assigned credential (and an anonymous side when required) must execute the
matching request. Controller-owned read-only captures record receipts directly. These receipts
prove execution availability independently of acceptance or authorization support.

The evaluator may cite optional `operation_support.policy_evidence_refs` when using
`established_access_policy`. These references must be independent of the comparison captures and
come from current-task controller-observed request artifacts. Worker summaries, inventory files,
and cross-task captures do not qualify. The source flag in the evaluator's citation catalog proves
provenance only; the evaluator must still establish an explicit applicable policy. Unsupported
policy claims become inconclusive without another model call. This deliberately leaves a gap
when policy exists only in an unprovenanced document.


### Bounded evaluator citations and structured finalization

Comparison evaluators receive a controller-owned evidence registry with short IDs such as
`ev:<registry-digest>:E1`. The registry binds the operation, task, frozen acceptance manifest and
sorted authorized artifact references. It stays unchanged during bounded retries. Its exact mapping
and binding are retained in task recovery context for internal diagnosis. Persisted comparison
assessments contain canonical artifact paths, not model aliases.

The model-facing schema enumerates exact IDs and bounds each citation array by registry size.
Python independently rejects unknown, foreign or stale IDs, resolves valid IDs, and removes duplicates
before canonical validation. Citation membership establishes source availability only. Relevance,
intended-operation support and independent policy authority remain separate semantic requirements.
Memory references may support general review reasoning but are not comparison artifact citations.

For ordinary task evaluators, investigation receives evidence context and a notes-only contract;
decision instructions are supplied during tool-free finalization. Each stage uses live prompt fitting.
Finalization retries retain successful inspected evidence without repeating investigation. Full worker
technique playbooks are not automatically delivered to evaluators. Web evaluation uses module-owned
review policy; modules without one retain their existing policy constraints.

Native output-limit diagnostics classify the actual failed provider output separately from reasoning.
An unfinished JSON array with repeated complete strings is output repetition, not reasoning exhaustion.
The existing bounded retry requests a minimal selection from the same registry; it does not increase
the output allowance for repetition or publish truncated decisions. Sensitive internal diagnostics
retain bounded excerpts; logs and trace exports retain their existing secret-redaction boundary.

Technique agents inherit operation and task correlation from the active technique event scope.
Standalone calls have no operation session unless explicitly supplied. Native output repetition
recovery retains inspected evidence and retries once without increasing its generation allowance.

Execution recovery takes precedence over missing-output repair. Recovery retains the frozen workstream
and authentication requirement, and web-owned matching records missing input fields and identity gaps
in task recovery context with observed artifact references. These diagnostics do not establish semantic
support or satisfy execution requirements. Authorized request providers remain available during repair.

Web baseline ownership checks every assigned item before issuing a request. Legacy parameter records
with unresolved inputs require executor resolution rather than a bare controller request. Path placeholders
without declared path parameters are contract inconsistencies, including when the same name is declared
in the query. Source declarations and frozen snapshots remain unchanged. Request matching rejects those
inconsistencies; repair diagnostics retain them separately from authorization conclusions.
Builder and critic task views render the typed anonymous baseline scope without changing stored acceptance.
Execution repair records absent capabilities and stops when no supplied provider can execute them;
unknown runtime providers remain eligible for discovery. Failed requests with contradictory source
declarations schedule one bounded, deduplicated inventory investigation per parent contract. Investigation
does not supersede the assessment. After successful investigation, a successor assessment is created only
when every parent item maps uniquely to a source-backed usage in a newly validated snapshot. Ambiguous,
unchanged, or still inconsistent inventories leave the original coverage gap unresolved. Successors retain
replacement lineage while clearing prior receipts, evidence, and authenticated contexts.

Snapshot execution receipts do not require a discovery procedure. Explicit execution requirements
continue to require matched task-local execution and durable current-operation output. Controller
requirement diagnostics are persisted for bounded execution repair.

For active operation tasks, raw `http_request` results include `capture_ref` pointing to an atomic
request/response artifact. Captures bind the task and tool invocation, including HTTP error responses.
Transport failures produce no completed exchange. Raw requests carrying recognizable authentication
material have unknown identity; credential-backed authenticated requests retain their validated identity.
If capture storage fails, the response remains available with `capture_error` so repair can preserve it
without repeating the request.

The controller records `execution_requirement_diagnostics` per requirement, including assigned item IDs,
matched invocations, missing capabilities, output availability, and request/identity mismatches. Repair
prompts render only unresolved rows from that resolution pass. Matching does not run again during prompt
rendering, and mismatches from multiple requirements remain available together. Completed execution with
missing output requires output repair; unavailable inputs, identities, or providers remain coverage gaps.
These diagnostics establish provenance and availability, while semantic acceptance is assessed separately.

### SPA discovery and application request assignments

SPA routes remain inventory evidence even when no browser has visited them. A route declaration
can support a navigation accessibility task; it does not declare the API operation used by that page.
Bundle producers mark these endpoint subjects with `attributes.http_subject_kind=navigation` and
standalone parameters with `discovery_candidate`. Canonical application combinations remain under
`attributes.request_usage`, including their method, URL, parameters, headers, body and source provenance.

Before new web coverage templates are persisted or expanded into identity comparisons, the web adapter
classifies their frozen subjects. Navigation work explicitly requests GET accessibility and retains its
response; a SPA shell establishes accessibility only. Standalone parameters and subjects lacking a
request contract receive scoped source-analysis work that publishes an inventory manifest containing
resolved usages or explicit gaps. They do not inherit an executable request from endpoint summaries.
Assignment diagnostics retain each subject's classification and reason, plus the source snapshot digest.
Equivalent source-resolution work is deduplicated across identity workstreams. Completed resolution
manifests become supplemental inputs to subsequent task creation; existing snapshots stay immutable.

Application authorization tasks use executor-owned sequencing: establish a captured successful owner
request with suitable concrete inputs before replay as another identity. Controller receipts establish
execution only. Neither a transport success nor HTTP 200 proves intended application behavior, and
matching generic errors cannot establish enforcement. Valid OpenAPI/Swagger declarations retain their
authority over declared request formats; conflicting observed usages keep separate provenance. Role
credentials, authentication, and compatible tool contexts remain prerequisites, with missing contexts
recorded as coverage gaps.

Saved bundle analysis includes `extraction_summary` with operation, unresolved-request, API-path and
SPA-route counts plus request-analysis status. This summary is derived from the complete extraction;
it does not establish successful application behavior or exhaustive request resolution. Evaluators use
the frozen mapping criteria and documented limitations without adding a login-execution requirement.
Repair separates missing execution receipts from semantic evidence gaps, names the unmet criterion,
and reuses matched captures when only durable output is missing. Per-requirement recovery diagnostics
are rendered once instead of repeating aggregate request and identity mismatch lists.

Technique feedback remains separate from executor conversation. Technique recommendation updates and
retrieved guidance can still add executor context; this change does not alter that architecture or
claim to eliminate all causes of context reduction.


### Evaluator acquisition facts and repair disposition

Web API acquisition publishes an `acquisition_summary` in both the saved manifest and tool result.
It separates successfully acquired contracts from failed candidate locations and counts declared request
usages. Evaluator review facts are rebuilt from task-local structured acquisition records, including
manifests saved before the summary field existed. Contract provenance establishes declarations, not
successful application behavior. Conflicting worker summaries require review of the cited contract.

Evaluators receive frozen criterion IDs, procedure methods, gap policy, and authentication requirements.
Mapping records discovered interfaces and unresolved roles, tenants, and credentials; successful login
is required only when the frozen task requires it. Missing documentation can be synthesized from
retained evidence without adding authentication execution to the task.

Explicit `repair.kind: none` requires empty executor instructions. Terminal evidence limitations may
remain without repair. `acceptance` repairs closure or synthesizes missing artifacts from retained
evidence; `execution` obtains additional evidence within frozen scope. Contradictory instructions enter
the existing bounded schema correction path, without inferring a repair kind from prose. Investigation
messages and their module policy remain available during structured finalization and retries; prompt
fitting removes advisory history before required review facts.

### Inventory isolation and explicit repair disposition

An evaluator may return `done` with `repair.kind: none` and retained coverage limitations.
The controller preserves that disposition; required execution receipts remain a separate gate.
Inventory synthesis validates sources individually before merging. Rejected sources retain their
reference, hash, and validation diagnostic as coverage gaps while valid inventory stays available.
If no usable inventory remains, one correction task uses retained artifacts to produce a new validated
artifact. Unchanged inputs are not retried. Unavailable prerequisites block dependent phases without
turning an expected evidence failure into an operation exception.

JavaScript extraction locations bind to the analyzed artifact and its SHA-256, with bounded excerpts
from the same bytes. Formatted-source offsets must never be applied to the original minified bundle.
These bindings establish provenance, not whether an unresolved request is application code.

Source validation merges complementary endpoint records before canonical deduplication. Synthesis tracks
provider artifact references per workstream; rejecting its only usable inventory source leaves that
workstream incomplete and requests correction, even when other workstreams provide valid inventory.

When `allow_partial_synthesis` is enabled, valid inventory remains consumable with incomplete workstreams
recorded in `mapping_coverage`. Tasks with an explicit prerequisite on an incomplete workstream are
blocked; other snapshot tasks can assess the available items. Strict synthesis contracts still require
correction before acceptance. Missing identities and suitable request inputs retain their own gates.

Discovery mapping completion requires explicit subject correlation. Resolved usage attributes carry
`source_subject_ids`; structured unresolved gaps carry `item_id`, `target_id`, and `reason`.
Accepted completion records retain per-subject outcomes and the manifest digest. Legacy completion
flags without subject outcomes do not establish investigation completion. Recovery records retain a
stable `inventory_retry_root` and an immediate `replacement_of` link, with at most two replacements.

Discovery publication structure is checked before semantic evaluation. Missing subject identifiers or
blank gap reasons enter the existing bounded acceptance repair without executing target requests.
Evaluator review facts bind field-presence checks and errors to each accepted artifact and digest;
these facts do not establish source support or security impact. Original and frozen copies must be
reviewed separately. Artifact searches default to literal text, including `|`; use `search_regex=true`
for alternation. Results echo `search_pattern` and `search_mode` so empty searches are interpreted
according to the actual query.

### Request contract validation

HTTP request usages retain the canonical structured shape. Both `parameters` and
`headers` are lists of entries with `name`, `location`, and a structured `value`.
Legacy declaration-only entries may omit `value`; omitted locations default to query. These
remain unresolved for direct replay and require suitable captured inputs for evidence matching.
Body declarations also retain the existing `schema` and `structured` states. Symbolic expressions
may be omitted when unknown; an explicitly supplied expression must be a string.
For example, an unknown required header is represented as:

```json
{"name": "Accept", "location": "header", "value": {"state": "symbolic", "expression": "required Accept value"}}
```

A known value uses `{"state": "literal", "value": "application/json"}`.
Dictionary-shaped header mappings and alternate `query` mappings are rejected.
Malformed discovery publications return field diagnostics through bounded acceptance
repair; symbolic inputs remain unresolved and are never replayed as placeholder literals.

Publication repair uses retained evidence, edits a new manifest copy, validates it, and replaces the
acceptance artifact reference. Automatic technique guidance is omitted during evaluator synthesis
repair; normal execution retains it. Tool availability is rendered separately for each cycle.

Inventory conversion reports inventory-schema validity only. Request-contract task acceptance additionally
checks assigned subject linkage, structured usage evidence, and explicit unresolved coverage gaps.

Inventory transformations publish content-addressed copies before task creation or acceptance
freezing. Scope filtering returns an in-memory view and preserves the source. Acceptance checks
never reconcile newly discovered endpoints into evidence. Later discoveries belong in supplemental
publications; they do not rebase existing tasks or their frozen digests. Normalization, including
legacy compatibility handling, never rewrites the source; frozen digest mismatches remain errors.

A typed publication validation rejection routes the next actor cycle to artifact repair. That cycle
uses retained artifacts and supplied read/search/edit/validate/acceptance tools. If an editor or
validator is unavailable, the controller records the capability gap and ends the task partially
failed. Acceptance-only recovery remains available for correcting submissions backed by valid
artifacts. Restricted closure prompts advertise only their selected tools.

### Request input resolution

Web coverage separates a valid request declaration from a concrete request ready for execution.
Controller assignment routes symbolic or schema-only inputs through scoped `request_inputs` resolution
before execution or identity fan-out. Resolution uses existing scoped artifacts, preserves the original
inventory, and publishes a supplemental manifest with source links and `input_binding_evidence` artifact
references. Validated gaps complete resolution while request execution and authorization remain
unassessed. New concrete usages are executed from new frozen snapshots; historical task contracts and
acceptance records are never rewritten. Equivalent unresolved subjects are not repeatedly assigned;
new source or binding evidence can support supplemental resolution.

```mermaid
flowchart LR
    A[Frozen request declaration] --> B{Inputs concrete?}
    B -->|Yes| C[Execution task]
    B -->|No| D[Scoped input resolution]
    D --> E[Supplemental manifest with binding evidence]
    E --> F[New frozen snapshot]
    F --> C
    D --> G[Validated gap: execution unassessed]
```

A resolved usage retains `attributes.source_subject_ids` and `attributes.usage_evidence`, and adds
`attributes.input_binding_evidence`, for example `["artifact:artifacts/owned-fixture.json"]`.
Literal body values represent the captured wire string, including JSON serialization and a matching
Content-Type header when required. A gap retains the source declaration and an `unassessed_gaps`
entry with the assigned `item_id`, `target_id`, and a reason grounded in inspected evidence. The
controller checks structural linkage and request compatibility; semantic review checks suitability
and whether the cited artifacts support the selected bindings.

Artifact references establish operation-local availability, not task dependencies. Explicit `task:`
references require completed tasks, and controller inventory batches select eligible completed producers.
Resetting a consumer phase preserves its evidence and acceptance history without making those consumers
dependencies of replacement tasks using the same immutable snapshot.

Technique feedback evaluators and independent reviewers receive separate bounded artifact readers and searchers.
Each role may perform four reads and four searches, with two of each per artifact and 8,000-character
result limits. Both tools share the task artifact allowlist. Corrections and finalization use retained
evidence without inspection tools; historical worker capabilities do not grant current tool access.

Publication repair allows two submissions and at most ten inspection calls within twenty model turns.
Each attempt receives a unique output path; completion still requires changed validation and acceptance.
A bounded gap-rescue cycle may allow one further submission only after two
`unresolved_request_inputs`/`request_contract_mismatch` failures with no inspection evidence between them.

Technique matching and automatic delivery emit task-correlated stage and exception-category diagnostics
without exporting exception messages. Unchanged failed inputs are suppressed within the hook instance;
changed lookup context can retry. Capture failures are isolated and deduplicated, preserving other
observations and the executor's original input and tool results.

Eligible missing acceptance is reconciled from task-local evidence before requesting worker correction.
Replayed acceptance still passes ordinary evidence guards and task evaluation.

Missing-acceptance replay runs after worker evidence retention and pending-submission reconciliation,
before the missing-criteria decision. Rejected unchanged inputs are suppressed within that task run;
artifact content, contract, or execution-receipt changes permit reconsideration. Explicit semantic
submissions and specialized acceptance owners retain precedence. Replay events identify cycle and
criterion; successful recording does not independently establish semantic completion.

### Mapping observations and authorization verification

Mapping exercises each assigned request and identity independently. Identical responses, denials,
and application errors are valid observations when method, inputs and identity match the frozen
assignment. Missing identities, transport failures and unsafe unexecuted requests leave mapping
partially failed. Knowing intended access policy is not a prerequisite for observing responses.

Python retains mapping assessments with capture references, response status and content type,
body hashes, differences and explicit coverage gaps. Body equality is unknown when a controller
capture is truncated. Assessments do not establish authorization enforcement or a vulnerability.
Hypothesis generation freezes relevant assessments and their capture references as investigation
inputs, including observations from incomplete tasks, and may propose conditional future tests.
Authorization verification still requires appropriate baselines and evidence of the access boundary.

Publication repair exposes one task-bound `submit_publication_repair(items, unassessed_gaps, summary)`
tool plus targeted inspection tools. Python chooses unique candidate and validated artifact paths,
retains rejected submissions, validates schema, assigned coverage, reference availability and freshness,
then records observation acceptance through the existing acceptance service. Validation metadata stays
in the controller; the model does not manage filenames, digests or separate validation receipts.
Independent semantic review still determines whether the evidence supports the publication.

Each repair permits ten inspection calls, two submissions and twenty model turns. Exhausting inspection
blocks further reads while preserving unused submissions. A rejected first submission returns stage,
subject/field diagnostics and the submitted entries for one correction attempt. Unsupported content
remains incomplete. Templates contain only assigned source entries and frozen identifiers; Python does
not invent request inputs, evidence or gap reasons. Existing tool response limits continue to apply.

Repair events distinguish schema validity, assignment coverage, recorded acceptance and pending semantic
review. Completion checks include all recorded outcomes. Task journals still retain artifact references
and digests separately from bounded summaries for other converter-based workflows.

Request repair preserves matching captures, corrects diagnosed method/input/body mismatches, and exercises
missing identities. Mapping scope comes from assigned inventory IDs and targets. Historical evidence and
acceptance remain unchanged; a fresh operation or explicitly requested phase reset can regenerate
contracts. A literal-search miss alone does not contradict a composed source expression; reviewers inspect
bound expressions and preserve unresolved bindings as justified gaps where the criterion permits them.

Gap-only repair submissions retain the exact assigned entries from the frozen snapshot in the new
publication. Missing frozen entries remain errors. Repair submission instructions are supplied only
to the repair cycle; normal task prompts retain their existing publication tools.

Inventory merge rejects invalid source manifests with source-specific coverage gaps instead of
terminating planning. Canonical artifact-reference metadata is validated before publication;
malformed subjects are not executable. Historical evidence is never rewritten to satisfy validation.
Task review uses accepted publication references and current digests, distinct from frozen source
inventories. Explicit unresolved outcomes preserve symbolic declarations without claiming execution.
Comparison investigation and final decision prompts share the same task-scoped citation registry
and artifact-reader catalog. Invalid citations remain errors with eligible IDs supplied for correction.

Phase resets archive tasks as `replanned`. Archived tasks do not suppress fresh inventory
assignments or consume their retry attempts. Task creation checks remaining snapshot subjects
after submission and retains an incomplete result when bounded correction attempts leave gaps.

Creation accounting also checks required mapping workstreams and applicable identity comparisons.
Resolution assignments and validated current resolution outcomes account for discovery subjects
without claiming execution. Correction prompts use the remaining subject batch; snapshot submissions
are idempotent so retained assignments survive correction. The `task_creation_coverage` event reports
eligible, accounted, missing, and newly created counts separately.

Fresh reset assignments use distinct task IDs when the original IDs are archived, preserving
prior task records while keeping assignment deduplication stable within the new workflow.

Phase evaluators receive aggregate acceptance state and optional controller-generated detail files.
The files freeze task and acceptance records and eligible memories for that evaluation. Bounded
read_artifact and search_artifact access is optional; zero reads never prevents completion or incurs
a penalty. Existing coverage and semantic completion rules still apply.

Mapping uses separate anonymous coverage and one authenticated account per declared role for each
inventory partition. Matching responses are valid observations. Missing executions remain coverage
gaps. Hypothesis-driven tests retain anonymous-versus-role, same-role account, and different-role
comparisons and their identity requirements through execution and validation. Two-account provisioning
remains available for those tests.

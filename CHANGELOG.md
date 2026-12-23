# Cyber-AutoAgent-ng Changelog

### Features

- Align assembled builder, critic, executor, continuation, recovery, closure, and evaluator prompts with
  controller-owned lineage and identity rules through one canonical guidance source, except the
  `decision_only` second-stage evaluator prompt, which relies on the preceding investigation prompt's
  helper and restates the distinct reason routing in its decision contract, and except frozen
  interactive-task objective/criterion text, which cannot be rewritten. Prompts now state distinct
  failure reasons (`missing_output`, `unresolved_lineage`, `missing_execution`, and
  `missing_identity`) with their distinct publication-only, execution, and identity repairs, and state
  that browser identity is controller-verified per bound credential rather than inferred from HTTP
  authentication. Verified-identity denial is stated via the canonical denial helper in mapping and
  interactive role prompts, using the structured `attributes.interactive_denial` marker, instead of
  being restated in each policy file (frozen interactive-task objective/criterion text still restates
  it).

### Fixes

- Parse controller decisions from the full, untruncated tool result instead of a 500-character
  bounded summary: `ToolOutcome` now retains a structured payload parsed from the full raw/output
  at construction, and `store_credential` registration, memory-reference, acceptance-replay, and
  web review-facts detection use it. A `store_credential` full-record payload over 500 characters
  now persists a worker completion and reaches `done` instead of re-verifying endlessly. Bounded
  summaries remain for prompt and diagnostic display only, and credential DB validation is unchanged.

- Stop flow re-publication after a stored credential rejection: worker flow
  recorders no longer stage a new candidate (and refinement no longer
  publishes a pre-staged or repair-staged candidate) once a rejection is
  stored for the attempt, and identical re-records in the same attempt are
  deduplicated instead of restaging on every call. Capture-only actions are
  unchanged.

- Make credential rejection durable: persisted `invalid` credential status and
  persisted `exhausted`/`credential_rejected` worker attempts now block login
  replay and second worker runs across process restarts, and a rejection now
  reaches invalidation (with the truthful HTTP status/marker) even when the
  same run's capture validates, instead of being recorded as established.
  Already-invalidated credentials are not invalidated a second time: the
  recovery-context and DB sources are merged, so a credential whose exhausted
  attempt was persisted before invalidation still consults the DB status and
  skips a second invalidation while scheduling a same-role replacement (with
  the status/marker recovered from credential history on the scheduling
  event). A rejected authenticated-context refresh now reaches the same
  invalidation/replacement handling instead of only blocking the replay, and
  a refresh no longer returns `ready`/`reused` on HTTP validity alone when
  the credential's rejection is already persisted; the credential-worker
  entry consults persisted rejection before its exhausted short-circuit.
  History recovery scans past unparseable `invalid` entries for the first
  entry carrying a truthful status/marker. A stale process-local rejection
  attempt (the process-local attempt store is not cleared by invalidation)
  likewise inherits the persisted `already_invalidated` flag, preserving its
  truthful status/marker, so a second refresh does not invalidate again. A
  DB lookup failure still fails open for DB-only invalid credentials, as before.

- Harden action-time rejection termination: the `browser_perform_action` fallback now classifies published
  receipts before capture and blocks further actions after a rejection; a rejection no longer masks a later
  successful POST 2xx or off-login-page 200, and an unchanged replay or validated context cannot record a
  rejected attempt as `established`; classifier failures are recorded in `classification_error` and fail
  closed only on submission (click) actions. The rejected `login_outcome` is not shown in a replay prompt
  because the pre-agent `credential_rejected` return fires first.

- Classify login actions at action time and terminate the authentication worker mid-run on rejection:
  `perform_login_action` now classifies its just-published receipt batch before capture and before the
  next action can replace those receipts, stores the outcome in the controller attempt, and blocks
  further login actions once rejected; a rejection in any matching receipt wins over a later non-rejected
  receipt in the same batch. The replay prompt now carries an explicit `login_outcome` with status and
  marker, and a rejecting click ends the worker as `credential_rejected`/`exhausted` before any further
  select/fill/click or second agent session.

- Classify login-API receipts as credential rejections: a marker-bearing 4xx/5xx or 401 receipt on a
  login-like endpoint (for example `POST /api/auth/login`) on the login page's origin now classifies as
  `credential_rejected` with the actual status and allowlisted marker, not only receipts whose URL equals
  the login page. Non-page acceptance requires a submission-shaped (POST) receipt on the mapped origin
  with a login-like path, so unrelated same-origin API errors do not false-positive; markerless errors
  and non-allowlisted markers on the API endpoint remain retryable.

- Detect credential rejection rendered as HTTP 200 with an error message in the login HTML: after a login
  action returns a 200 response, receipts now carry only the normalized final URL, whether a visible login
  form is still present, and an allowlisted canonical error marker derived from visible rendered-page text
  (the same single allowlist as 4xx/5xx markers; no page HTML, field values, or secrets are retained). The
  attempt classifier rejects only when the mapped login returned 200, the browser is still on the login URL
  with the login form present, and an explicit rejection marker is present; generic error text, navigation
  away, and markers on unrelated pages remain retryable.

- Classify marker-bearing 4xx/5xx login responses as credential rejections: browser interaction receipts now
  capture only a bounded, secret-free allowlisted error marker (e.g. "user not found") from error response
  bodies, and the browser authentication attempt classifier rejects a mapped login response carrying such a
  marker in addition to HTTP 401. Generic 500 and 403 responses without a marker remain retryable.

- Wire marker-classified rejections through controller invalidation and replacement with a truthful reason:
  a rejection now stops the authentication worker during replay and capture failure, invalidates the
  credential with a reason derived from the actual attempt status and error marker (e.g. "mapped login
  endpoint returned HTTP 500 (user not found)" instead of a hardcoded HTTP 401), records failed usage, and
  schedules a same-role credential-replacement task from the validated registration flow, or reports
  replacement unavailable only after invalidation when no such flow exists.

- State in the assembled authentication-worker prompt (including its replay continuation and flow-repair
  continuation) that a controller-detected mapped-login rejection, of any status or marker, ends the worker
  for every authentication type and `op` value: do not retry under a different authentication type, `op`
  value, observed option, or method; only capture and flow-recording actions remain.

- Remove agent-managed bookkeeping from assembled prompts: no role is asked to reconstruct lineage or
  provenance, call a receipt tool (none exists), infer lineage from filenames or URLs, or infer browser
  identity from HTTP authentication. Execution-recovery prompts no longer present corrected-request or
  missing-identity advice for blocked-only requirements, and evaluator prompts route on the controller
  diagnostic's distinct reason instead of collapsing missing inputs, identities, capabilities, and outputs.

- Route evidence repairs deterministically by failure reason: missing output and unresolved lineage go
  to a publication-only turn scoped to the missing requirement, relevant artifact references, and
  permitted publication actions, with the full provenance graph controller-side; missing execution
  re-executes only the frozen method and subject; unavailable identity exercises only the missing
  identities and reuses verified acquisitions. Valid retained evidence is auto-reconciled into
  controller receipts before any repair agent is invoked, and contract or source conflicts leave
  acceptance incomplete instead of asking the agent to guess. Publication repair no longer repeats
  navigation or execution for missing inventory or linkage, and historical evidence is never rewritten.

- Treat verified-identity denial as a mapping observation for interactive discovery: a captured 401/403
  denial with no accessible controls remaining can complete the assigned surface as a satisfied observation
  when Python re-verifies browser identity, executed request, cited denial evidence and non-exhaustion.
  Denial never establishes authorization correctness; remaining controls, missing identity, unexecuted
  requests or exploration exhaustion retain incomplete coverage. Evaluator-facing policy now requires the
  same structured marker, and the denial gate scans every claim in every cited manifest, requires the denial
  evidence to resolve to a current-operation artifact in the same satisfying result, and blocks missing or
  inventory-shaped cited manifests that cannot be loaded while skipping legitimate non-manifest capture and
  extraction evidence for interactive-discovery tasks.

- Validate complete producer chains for inventory evidence: inventory outputs are now accepted only when a
  cycle-safe traversal through successful task-local outcomes links them, via producer-recorded structured
  artifact lineage, to subject- and identity-bound execution evidence with current-operation artifacts,
  matching hashes where recorded, and a valid inventory schema.

- Add optional Arize Phoenix observability alongside Langfuse. Enable with `ENABLE_PHOENIX=true` (opt-in, disabled
  by default) to export the same traces to an independent Phoenix backend with `openinference.project.name` stamped
  as a shared resource attribute. Configure via the `phoenix` Docker Compose profile (`PHOENIX_HOST`,
  `PHOENIX_PROJECT_NAME`, `PHOENIX_API_KEY`) or directly via the environment. Phoenix is disabled by default everywhere;
  an unavailable Phoenix server is reported with a warning and the assessment continues with local telemetry only.
- Configure independent chat and embedding endpoints and credentials.
- Add a web technique for image metadata extraction, manipulation and synthetic fixture creation
  with ImageMagick and ExifTool, including controlled downstream application injection tests.
- Upgrade Stagehand to >=4.5.0,<5 with provider callbacks, schema validation, and JSON repair fallback.
- Add periodic target checks and terminate the operation when failed. Active tasks are marked pending.
- Add 52 general web techniques and four retained specialized methods, with phase-specific
  procedures, independently reviewed sources, controlled comparisons and explicit limitations.
  Preserve the audit, exact review inputs and coverage crosswalk under `docs/research/`.
- Add web technique lookup signals for OAuth, OIDC, SAML, GraphQL, WebSockets, XML,
  multipart forms and CORS, alongside compact JWT/JWE recognition.
- Add a `create-technique` repository skill with collaborative authoring checkpoints, independent
  source selection and critique, and validation against the module technique document contract.
- Add global, source-backed security techniques with Qdrant retrieval, module Markdown imports,
  independent research/selection and actor/critic generation, phase-aware lookup recommendations,
  JWT detection, evaluator-owned sentiment and deactivation, and the `caa-technique` CLI.
- Add credential store with typed login/API/OAuth credentials, lifecycle status history, exact
  resolved-target scoping, explicit aliases, agent checkout tools, password/TOTP generation, objective sanitization,
  authentication context for tasks/findings, interactive email-MFA handoff, operation-managed credential rotation,
  target-scoped authenticated-task binding, and masked credential-use reporting.

### Fixes

- Finish interactive timing cleanup before yielding terminal browser results: the underlying stream
  is closed, final navigation state is observed, and latency accounting completes before any
  terminal or error result on success, timeout, and cancellation paths. Stream deadlines now
  confine only stream advancement, external cancellation propagates as `CancelledError`, and the
  120-second allowance, measured latency credit, and 600-second hard ceiling are unchanged.
- Make the empty-diagnostics execution-gate fallback terminal (`repair_kind="none"`) instead of
  instructing an agent to produce controller execution receipts, which no LLM tool exposes, and judge
  all-blocked routes only on requirements the gate still considers unresolved.
- Preserve publication-only handling when a retained controller-comparison repair reaches the executor:
  its scoped prompt is used verbatim with the restricted publication tool set instead of being embedded
  as a dict repr in an unrestricted prompt, legacy concrete source errors route as blocked, and
  malformed execution-diagnostic rows no longer crash recovery-prompt rendering.
- Route evidence repairs deterministically end to end: the resolver now normalizes concrete source
  failures to `source_error` (preserving the concrete detail), the acceptance publication-only branch
  fires only when every route is publication-only, evaluator reconciliation runs before the execution
  gate and returns no repair when it satisfies all requirements, evaluator publication-only repairs
  carry retained evidence with the restricted publication tool set, and all-blocked acceptance routes
  terminate instead of re-running a stale prompt.
- Parse the raw pre-deduplication inventory manifest in the interactive-denial gate as bytes, mirroring
  the validated loader, so UTF-8 BOM and UTF-16 manifests are scanned on every claim instead of falling
  back to the deduplicated validated view that can hide a conflicting denial claim.
- Fail closed on unloadable cited artifacts in the interactive-denial gate: any parseable dict carrying
  `items` or `unassessed_gaps` in any form, or a `schema_version` other than the
  `client_bundle_inventory_v2` extraction marker, non-dict JSON, and unparsable JSON files now block,
  while capture documents and extraction artifacts remain skipped.
- Retain the minimum producer sequence when validating inventory producer chains, so a downstream hop
  sequenced after an earlier valid producer is not rejected because a later producer first trusted the reference.
- Spool continuous HAR entries to disk, publish atomically, and bound queued captures and retained response bodies.
- Bound shell stdout/stderr previews and saved capture sizes; pretty-print continuous browser HAR output.
- Include Chromium process logs in the forensics skill's browser failure investigation playbook.
- Record controller-owned execution receipts for authenticated HTTP requests so successful,
  subject-matched requests with valid task-local artifacts can satisfy execution requirements.
- Migrate built-in tools to the current Strands SDK, preserving HTTP execution receipts in
  fresh Python interpreters and retaining HTTP error-response bodies. Remove Tavily, the legacy environment tool, and dynamic tool loading.
- Streamline the forensics skill around current technique interpretation rules; move detailed technique lifecycle and calibration references into linked research documentation.
- Allocate generation tokens from each complete request across workflow, executor, report, summary, and
  evaluation calls. Preserve complete-answer space, honor explicit output caps, and isolate retry adjustments
  from shared role profiles.
- Exclude prior Ollama reasoning from requests and context estimates. Preserve the latest reasoning-bearing
  assistant turn for replay-enabled providers, and recover from oversized recent tool results by archiving
  complete payloads before replacing inline content with retrieval references.
- Size task prompt guidance and reasoning allowances from the model context before generation; preserve operation
  discoveries, repair oversized guidance, and remove conflicting executor instructions from builder and critic roles.
- Use the configured browser timeout for typed login actions and explain invalid selectors and unavailable
  select options without waiting for action timeouts.
- Share artifact-reference parsing across discovery, evidence, reporting, and conversation compaction; accept
  spaced browser artifact references so observed flows reach critic review. Distinguish discovery prerequisite
  failures from critic rejection and invalidate shared gaps from the older discovery contract.
- Require validated hypothesis output before dependent testing; inventories and completion prose cannot substitute
  for a hypothesis deliverable. Preserve historical acceptance contracts when repairing missing output.
- Reuse terminal authentication discovery gaps until relevant inputs change or the prerequisite is explicitly reset;
  invalidate approvals when their observation artifacts change or become unavailable.

## v0.10.0

### Features

- Automatically discover intercepting proxies configured in HTTP_PROXY and HTTPS_PROXY and proxy assessment requests
  through it.
- Add a seven-day Qdrant semantic cache for successful web-search responses, shared across operations that use the
  same embedding model and conservatively reused only for high-confidence matches.
- Add `--reset-phases` continuation mode that selectively resets phases, archives prior tasks, and creates fresh task
  proposals from comma-separated phase IDs and ranges such as `3,5-`; existing finding-validation tasks are returned
  to pending so their bound independent verification resumes.
- Add `--reset-failed` continuation mode and interactive `continue ... reset-failed` support to retry partial-failure
  and blocked workflow tasks and phases while retaining their durable evidence.
- Add webcrack and shuji JavaScript reverse-engineering tools.
- Consolidate authoritative workflow state into `outputs/cyber_autoagent.db`.
- Replace semantic-memory backends with Qdrant 1.18, using `outputs/qdrant` by default or a configured service.
- Change memory modes to 'shared' and 'operation' for clarity.
- Format Markdown in the React `/docs` viewer and provide runtime repository links when local documentation is unavailable.
- Render report observations and execution-history/acceptance tables deterministically, reducing report model calls
  while preserving LLM synthesis for executive, finding, methodology, and next-step sections.
- Add a CTF-only artifact scanner that discovers braced and SHA-256/SHA-512-style flag candidates, creates opaque
  objective-validation references, and does not require the objective to repeat a flag format.
- Add deterministic report model execution metrics to Appendix A, including provider/model usage grouped by context
  window, input/output/cache tokens, cost, human-readable inference time, per-model efficiency, and total operation
  time; retain operation metadata, software version, and Git repository provenance in Footer.
- Resolve SecLists once per operation and provide its verified root to wordlist-capable agents through the tools guide.
- Add a final ATT&CK enrichment pass that uses linked terminal task evidence, preserves first-pass CWE mappings,
  persists retryable results, and overlays the merged taxonomy into final and report-only output.
- Add a task-trace taxonomy annotator that catalog-validates and persists CWE and MITRE ATT&CK mappings after finding
  capture, with bundled fallback taxonomy data, optional cached refreshes, confidence labels, executive-summary
  coverage tables, and auditable catalog references.
- Refine generated report sections with a configurable actor/critic cycle, retain the latest actor revision with prose
  critic feedback when review remains unresolved, and add AI-generated-content disclaimers to final reports.
- Validate resolved hosts, IPs, explicit TCP services, CIDRs, and local filesystem targets before assessment startup,
  and emit a pass/fail/skip preflight event for every target.
- Show the latest operation health score, band, and entered target in the terminal title for interactive and headless TTY sessions.
- Add deterministic operation-health scoring to progress events, including inventory-based phase fan-out prediction,
  and show the compact score and band with a distinguishing stethoscope marker in interactive stream output, the
  persistent footer, and headless output.
- Quarantine unavailable or broken shell commands per operation.
- Present shell commands solely by capability and applicability, without ranking metadata.
- Detect exact repeating tool-call cycles, reuse matching completed results, and gracefully stop an agent that ignores
  the cached-result guidance.
- Add executable target registries and per-task target scopes so logical `--target` names can coexist with concrete
  URLs, hosts, CIDRs, and filesystem paths from the objective.
- Rename the React terminal `/plugins` command to `/modules`.
- Replace the persistent main orchestrator loop with a Python-owned multi-agent workflow that creates focused role agents for planning, task execution, and evaluation. Actor/critic refinement for improved quality.
- Add interactive React terminal `continue` and `report` commands for previous operations.
- Add readline-style editing shortcuts to the React terminal command entry.
- Move React thinking/spinner status into a persistent footer line above the existing metrics footer.
- Add recording-aware terminal mode with `--recording` override and automatic parent-process detection for `asciinema`.
- Maintain an `outputs/<target>/latest` pointer to the current operation directory.
- Show indexed progress for each final report agent call in both the React terminal UI and headless output.
- Replace iteration-based operation limits with duration, token, and cost budgets; progress reports the highest utilization across configured budgets.
- Correct token and cost metrics by aggregating usage across multiple agents and apply per-agent model pricing.
- Generalize React event handling for multi-agent workflows with per-agent handlers and operation-wide metric aggregation.
- Add persistent command history recall to the React terminal input, excluding slash commands.
- Add React footer ETA display after duration using progress percentage and formatted remaining time.

### Fixes

- Block credential, payment-card, and high-confidence PII values before either web-search provider receives a query;
  expose both runtime providers through one stable `web_search` wrapper.
- Keep auto-generated finding-validation tasks focused on their assigned endpoint while retaining leaked credentials
  and external service URLs as response-data markers for deterministic evidence verification.
- Retain redacted structured shell inputs in controller tool outcomes so successful artifact-producing commands such
  as Katana can satisfy their task-local execution requirements after acceptance reconciliation.
- Source shell execution-receipt capabilities from the environment catalog while preserving its broader tool-selection
  capability taxonomy.
- Recognize capabilities and declared artifacts from compound Bash shell commands, so wrappers such as `cd` and
  `timeout` no longer hide task-local crawler execution evidence.
- Refine generated executor prompts to keep one controller-owned terminal acceptance protocol, require real registered
  tool calls, and preserve adaptive exploration while honoring controller recovery guidance.
- Preserve the wrapped Strands editor instructions in the relative-path editor wrapper so agents retain its
  command-specific calling guidance.
- Retain existing operation-local files named by successful tool inputs and outputs as canonical artifact evidence,
  so fresh recovery cycles receive durable Katana, browser, and other tool-produced artifacts.
- Classify missing typed task outputs separately from missing execution provenance, give the actor one generic
  output-only repair turn without an unavailable acceptance tool, and let the controller validate and replay the
  retained acceptance submission deterministically.
- Render a bounded active-phase objective for snapshot task creation and route-scoped acceptance criteria without
  mutating the stored operation plan, preventing controller-generated moving-scope rejections.
- Replay complete, repaired task-creator JSON submissions through the bound `create_tasks` tool when a model omits
  its required tool call.
- Resolve relative editor-tool paths against the process current directory before invoking the Strands editor.
- Preserve accepted artifact evidence in task-owned immutable paths, merge independent phase inventory snapshots with
  provenance before downstream fan-out, reject inventory manifests as proof for a single frozen inventory subject,
  and tolerate stale prompt-memory selectors while retaining valid context.
- Resolve procedure execution evidence deterministically from task-local tool outcomes and artifacts, removing the
  model-facing receipt call and replaying retained acceptance after one exact prerequisite repair when needed.
- Report incomplete `record_task_acceptance` submissions that are waiting on execution proof as tool errors while
  still retaining the pending acceptance payload for controller replay.
- Require controller execution receipts to match the frozen target or subject, preserve their artifacts in the
  immutable acceptance ledger, and contain rejected deterministic acceptance replays within the task workflow.
- Normalize crawler aliases in execution receipts and accept target-scoped, validated inventory manifests from
  built-in or MCP evidence producers without requiring a controller-known tool name.
- Reconcile retained acceptance submissions against completed same-cycle tool outcomes before scheduling an
  execution-evidence repair, preventing valid crawl and inventory evidence from being discarded as absent.
- Allow arbitrary URLs in shell commands while rejecting URLs that use a logical operation target ID as the hostname.
- Make merged phase inventories immutable and content-addressed while preserving complementary interaction metadata,
  stable item relationships, source provenance, and conflicting source values.
- Treat a shell command rejected for task-target scope as one bounded, in-session corrective failure with the concrete
  assigned target retained in the repair guidance.
- Format inline React TUI report previews as terminal-friendly Markdown.
- Emit explicit report, log, and artifacts paths so the React TUI populates the ARTIFACTS AND LOGS section reliably.
- Keep the React footer spinner task title within the live terminal width so long task names do not wrap off screen.
- Remove the obsolete unified-output toggle so all output uses the unified filesystem structure.
- Ground executive report narratives with explicitly labeled informational observations, resolve endpoint findings to
  registered targets, remove redundant observation metadata, and simplify task-history report tables.
- Include a unique reportable operational-tool list in methodology reports, including shell executable names while
  excluding bookkeeping and low-value shell utility names.
- Persist operation preflight resolution and route-check facts for taxonomy and later workflow policy checks, clarify
  configured taxonomy refresh URLs in finding reports, and require a globally routable resolved target before T1190
  can be recorded.
- Run verified-finding taxonomy annotation once at terminal workflow completion before final ATT&CK enrichment,
  use compact flattened TOON catalogs and complete mapping schemas, and feed rejected taxonomy responses back to the
  annotator for targeted correction without inheriting assessment or module prompts.
- Harden React terminal event framing against chunk-split and truncated JSON,
  isolate Python stderr from structured stdout events, and show an `output truncated`
  notice instead of attempting to parse discarded frames.
- Make incomplete-operation report budgets recommend continuing the existing operation for missing tasks, unless the
  report explicitly recommends a rerun as a new operation.
- Use the shared workflow activity formatter in the React stream display while preserving status colors.
- Normalize logged taxonomy response envelopes and add opt-in Ollama compatibility tests for taxonomy annotations.
- Seed high-signal CWE candidates for path traversal, SSRF, XXE, CSRF, IDOR/BOLA, SSTI, unsafe deserialization,
  file upload, open redirect, and common injection variants using industry terminology and aliases.
- Seed SQL-injection and XSS taxonomy candidates deterministically and require exact artifact references and confidence
  thresholds in annotator prompts.
- Use short task-scoped ordinal acceptance criterion IDs so detailed acceptance descriptions do not confuse models.
- Rank taxonomy candidates by high-signal technique aliases, retry schema and semantic annotation failures after
  finding validation, and report annotation failures separately from unsupported mappings.
- Replace compound module phase names with distinct, industry-aligned capabilities for hypothesis generation,
  vulnerability testing, exploit-chain analysis, finding validation, impact assessment, and coverage closure.
- Generate canonical next-step guidance for incomplete operations when the Appendix B model output is invalid.
- Prevent objective prose and remote exploit-path hints from being inferred as executable preflight targets.
- Retry transient `httpx.ReadTimeout` failures through the shared model rate-limit backoff policy.
- Clarify that concise plans should avoid redundant phases rather than minimize phase count, and add advisory module
  minimum phase contracts to guide complete phase decomposition without enforcing a fixed plan shape.
- Add module-specific advisory phase contracts for code security, context navigation, CTF, threat emulation, and web
  reconnaissance planning.
- Align CTF planning with inventory, hypothesis testing, and impact/flag-confirmation phases while preserving
  evidence for each vulnerability-chain link and branch.
- Harden model JSON parsing by preserving valid payloads, preventing malformed-response echoing during retries, and
  rejecting unrecoverable truncated responses instead of accepting ambiguous repairs.
- Restore canonical MITRE ATT&CK and CWE mapping headings in finding report prompts.
- Update taxonomy refresh to use MITRE CWE's current XML ZIP feed, parse XML records, and report the actual failed source URL.
- Use the operation output directory as the process working directory so relative files stay in its workspace.
- Mark final reports incomplete when workflow completion gating has not passed, without clamping progress status.
- Keep unverified security claims in a dedicated report section instead of silently downgrading them to observations.
- Stop active XBOW benchmark containers when the benchmark runner is interrupted with Ctrl-C.
- Show final report progress labels as the React terminal thinking task title while reporting.
- Skip public OSINT recon tools for non-public hostnames in `specialized_recon_orchestrator`.
- Bound React inline final-report file reads to a preview so very large reports cannot spike heap on operation completion or exit.
- Harden React terminal early-cancel and exit cleanup so stuck execution shutdown cannot leave the npm process hanging.
- Stop active Python or Docker assessment processes when headless auto-run receives SIGINT/SIGTERM/SIGHUP.

## v0.9.0

- Replace React UI model pricing with model.dev. (Fixes #55)
- Configure Ollama keep-alive for models to avoid extra start up time. Defaults to 30m.
- Add bug bounty header markers. (Fixes #63)
- Add idor_specialist tool. (Fixes #22)
- Publish tools image to `public.ecr.aws/bramblethorn/cyber-autoagent-ng/tools:latest`. (Fixes #20)
- Only pass temperature if the model supports it.
- Refactor output of the following tools to avoid agent misdirection. (Fixes #105)
  - mem0_list, mem0_retrieve, list_uncompleted_tasks, get_plan response, store_plan
- Improve rate limiting with back-off when HTTP responses 429 (rate limit) and 503 (service unavailable) occur. This feature is always enabled.
- Fix mem0_retrieve bug, missing 'cross_operation' reference.
- React UI requires Node.js 22.x or higher.
- Python dependency updates.

## v0.8.1

- Support thinking/reasoning for LiteLLM (#24)
- Activate a new task and return in `create_tasks` tool
- Report generation ensures a blank line before Markdown tables
- advanced_payload_coordinator.py: only do param discovery if no params are provided, limit scans to 5 params

## v0.8.0

Features:
- Task system (#26)
- System prompt optimization
- Rejection of early phase transition or termination (#89)
- Ollama context length set via `OLLAMA_CONTEXT_LENGTH` env var (models do not need to be extended)
- Option for continuing an operation
- Option for re-generate a report (#21)
- Improved reporting with more finding detail
- Add a methodology appendix to the report
- Modules may be nested in directories (#12)
- Add memory model config to React UI (#7)

Bug fixes:
- React UI memory leak fixes
- Workaround agent sending incorrect arguments for shell tool
- Reduce the default temperature of agents
- Limit reasoning content to three messages, prune to one when budget is tight


**NOTE:** Requires rebuilding the cyber-autoagent-tools image

## v0.7.0

Tool calling improvements

**NOTE:** Requires rebuilding the cyber-autoagent-tools image

- fix Dockerfile.tools build, tool check was not working, so several tools were not working
- Rewrite advanced_payload_coordinator.py using dalfox, sstimap and commix, optimize for model usage
- Refactor auth_chain_analyzer.py and specialized_recon_coordinator.py for correctness and optimize for model usage
- Improve tool guidance in system prompt
- Change tool_catalog to include all tool information and help text from shell commands
- Token usage estimation is closer to reality
- Apply reasoning loop workaround to all agents

## v0.6.0

- Module inheritance
- Externalized modules
- Sundry fixes

## v0.5.0

Improved context window management, important system prompt fixes for guidance, improved reporting.

- dependency updates
- add web_recon module for reconnaissance without exploitation
- make reporting work with only observations for non-exploitation use cases
- reporting uses all findings when MEMORY_ISOLATION=shared
- increase PROMPT_TELEMETRY_THRESHOLD to more reasonable value of 85% to allow for more input context
- fix sliding conversation manager to preserve first messages: initial user prompt was getting lost
- improve handling of failure cases
- patch OllamaModel usage reporting: input and output tokens are swapped
- apply CYBER_AGENT_OUTPUT_DIR everywhere instead of hardcoded “outputs” directory
- set context window message limit based on prompt token limit: 100 lines default, 200 lines for >= 128,000, 300 lines for >= 400,000
- use full paths with LLM content, some models prepend hallucinated filesystem roots
- add operation_paths information to system prompt to control LLM filesystem scope
- add reflection_snapshot information to system prompt (was already referenced by execution prompts)
- run execution prompt optimizer before system prompt rebuilding to load the optimized prompt in the same step
- improve agent continuation message with budget, check point and actions
- update bedrock models to global.anthropic.claude-opus-4-5-20251101-v1:0 / us.anthropic.claude-sonnet-4-5-20250929-v1:0

## v0.4.2

Prompt budget consider output tokens (#62)

## v0.4.1

- add back erroneously removed `python_repl` and `sleep` tools
- fix incorrect model parameters (i.e., max output tokens) when swarm model == main model
- validate swarm agent model and fall back to primary model
- fix broken tool calling (ollama, gemini) in report and specialist agents
- relax prompt optimizer validation for line count increase
- minor efficiency updates

## v0.4.0

Context size improvements
- Estimate tokens for system prompt and tools instead of using constants
- Rename 'general' module to 'web'
- swarm tool allows model selection using selected provider or ollama
- Allow modules to specify which built-in tools to use
- Refactor XBOW benchmark script to python

## v0.3.1

I'm not sure what happened here. 😆

## v0.3.0

Browser fixes, web search tools. (#42)

* Add browser instructions for element format. Fix some bad json output. (Fixes #37, #38)
* Add web search tools.

## v0.2.0

- model rate limiting
- add forward and reverse channels
- add out-of-band system testing
- fix evaluation bug that failed converting data to JSON
- improve XBOW benchmark script

## v0.1.5

- Dockerfile optimization
- Add tool `tool_catalog` to list all tools
- Browser tool fixes for concurrency and summarization
- Configure swarm agents with conversation manager and hooks

## v0.1.3

Release v0.1.3: React Terminal UI, Evaluation System, Architecture Refactor

Major release introducing React-based terminal interface, automated evaluation system, and comprehensive architecture refactoring.

Key Features:
- React Terminal UI with guided setup and real-time monitoring
- RAGAS evaluation system with 8 automated metrics
- Self-hosted Langfuse observability
- Prompt optimization system
- Modular architecture refactor (agents/, config/, handlers/)
- Centralized configuration management
- Enhanced memory system

## v0.1.1

Release v0.1.1

Significant architecture improvements with Strands framework integration, enhanced memory management, and local model support.

Key Changes:
- Local Model Support: Added Ollama integration for fully offline operation
- Strands Framework: Integrated swarm tools and migrated to mem0 memory system
- Stop Tool: Added explicit agent termination control with reason tracking
- System Prompts: Overhauled prompts based on failure mode analysis
- CI/CD & Docker: Added GitHub Actions workflows and optimized Docker support

## v0.1

First release of Cyber-AutoAgent

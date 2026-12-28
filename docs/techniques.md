# Security techniques

Techniques are global, reusable Markdown guidance for reconnaissance, hypothesis generation,
verification, source analysis, and execution. They do not belong to a target or operation and cannot
satisfy execution receipts, finding validation, or current-operation evidence requirements.

An agent calls `get_technique(request)` with a generic natural-language description. The shared service
first aligns ambiguous wording with explicitly supplied phase objectives, preserving original mechanisms
and deliverables. With no phase, the request remains unchanged. A structured planner
splits only distinct requested methodologies into a flat list with explicit requirements;
a separate review checks that mechanisms and deliverables were preserved without invented requirements.
A single methodology remains one component, including its supporting steps. Each component resolves independently. The operation-local Markdown
bundle includes complete validated techniques, per-component applicability, and actionable unresolved gaps.
Equivalent components are deduplicated, and repeated revisions appear in full once. Partial bundles are
returned when any component succeeds; total failure returns diagnostics. Only individual validated
techniques enter the global catalog. Direct callers retain `get()` and its `(revision, markdown)` tuple;
operation tools and CLI use the typed `resolve_bundle()` API.

Selection evaluates transferable methodological capabilities using the existing `covered`, `conditional`
and `unmet` judgments. Ordinary adaptation of names, parameters and examples, or use of a relevant
subset of a multi-method document, can support reuse. A rejection identifies a missing essential action
or control. Phase authoring preferences such as illustrative payloads and checklists are optional unless
explicitly requested. Selection retains phase identifiers, module policy and methodology restrictions
without adding the phase authoring rubric. Prompt fingerprints invalidate earlier cached judgments when
these instructions change.

Shared interpretation guidance distinguishes observations, assumptions, legitimate behavior and the
evidence needed to establish a security consequence. Hypothesis fields describe positive outcomes,
controls and prerequisite evidence using their existing shape. Unknown implementation details can be
future checks when observed behavior motivates a proposal. Technique-review counterexample fields
remain in their owning review instructions. When an empty publication has reconciled input candidates,
its bound review schema requires every behavior assessment to provide at least one known
`input_candidate_ids` value. Python still verifies aggregate candidate coverage and corresponding
inspected evidence. Reviews without reconciled candidates retain their existing compatibility path. Execution, finding acceptance and report contracts retain
their existing phase-specific decisions.

Existing active guidance is judged for applicability before reuse. A miss invokes separate researcher, source judge,
author, and critic agents. Research starts with a target of three relevant fetched documents, with no
three-source selection cap. At least one useful retrieved reference is required. Model knowledge and reasoning may supply
other content; mandatory evidence and authority checks apply only to source-required obligations.
Each component has at most three research batches, each with three searches and six fetch attempts.
Later batches target explicit coverage gaps and reject refetches of known documents. Sources are assessed
separately with bounded coverage summaries rather than concatenating all fetched text. Coverage records
contain requirement IDs, supporting URLs, explanations and unresolved gaps. Python validates references;
the judge assesses meaning. Source snippets are discovery leads, not documents. Inputs exceeding the
configured prompt limit fail explicitly, preserving exact-document critique instead of truncating it.
After source validation, authorship uses one author → advisory critic → optional author revision.
The critic returns `summary` and `recommendations`, with no approval or rejection field. An empty list
accepts the initial valid document immediately. Otherwise one revision applies useful suggestions using
the author's technical judgement, then publishes without another critique. Critic feedback cannot reopen
research or attribution repair. The document is reusable guidance that the executor adapts to its case,
not an exhaustive playbook to follow verbatim.
Each author pass allows up to three JSON/schema/document-format corrections. Invalid initial output
remains an error. Unavailable advice accepts the valid initial document; an unavailable or persistently
malformed revision retains that initial document with an explicit diagnostic. Controller-owned source
provenance, active state, phase metadata, privacy and catalog integrity checks remain in force. Identical
inactive revisions cannot reset their stored feedback. Python owns fetched URLs, titles, timestamps,
attribution and coverage; the author does not replace validated source metadata.

During operations, lookup receives the executor-authored methodology request, structured phase
guidance, module technique policy and explicit methodology restrictions. Task objectives, subjects,
observations, available tools and operation-plan constraints remain outside generation.
Request compatibility is assessed independently of catalog candidates. A catalog miss triggers
research, not rejection. A conflict must identify a requested action and reference an explicit
methodology restriction. Independent confirmation checks the same conflict; disagreement returns
uncertain request compatibility. Unknown generic prerequisites remain conditions, not task conflicts.
Malformed assessments receive one correction before an explicit assessment error.

Responses append request compatibility notes and generic prerequisites. The executor determines
how the methodology applies to its task. These notes are excluded from global documents and produced
snapshots. CLI and agent lookups share the same request-compatibility pipeline.
Source-selection metadata is assembled before critique, so the critic reviews the exact final document.

```mermaid
flowchart LR
    O[Observed evidence + phase metadata] --> T[Detectors and semantic trigger matcher]
    T --> R[Lookup recommendation]
    R --> A[Worker chooses get_technique]
    A --> P[Flat component plan + requirement review]
    P --> Q[Per-component global active technique search]
    Q --> J[Applicability judge]
    J -->|miss| W[Researcher + source judge]
    W --> G{Requirement coverage sufficient?}
    G -->|gaps; batches remain| W
    G -->|yes| C[Author / advisory critic / optional revision]
    G -->|exhausted| X[Unresolved component]
    C --> S[Store approved Markdown]
    J -->|match| U[Return guidance]
    S --> U
    U --> B[Operation-local bundle with unresolved components]
    X --> B
    B --> E[Independent per-revision use evaluator]
    E --> F[Sentiment and active status]
```

## CLI

The CLI prints the bundle and exits successfully for partial delivery, with an incompleteness notice.
It exits unsuccessfully when no component resolves and creates no operation-use receipts.

```bash
uv run caa-technique \
  "JWT trust-boundary analysis" --module web --provider ollama \
  --phase hypothesis_generation --constraint "Describe non-destructive validation controls"

uv run caa-technique \
  "Validate the prerequisites and applicability of CVE-YYYY-NNNN" \
  --provider litellm --model your-configured-model --output-dir ./outputs
```

`--phase` is optional and repeatable. Accepted values are `reconnaissance`, `hypothesis_generation`,
`vulnerability_verification`, `execution`, and `analysis`. Explicit phases filter reusable candidates
and require generated guidance to support at least one requested phase. `--module` selects module
imports independently of phase.

Use repeatable `--constraint` options for methodology restrictions such as
`"Describe non-destructive controls"`. These restrict the requested guidance, rather than authorizing
or restricting a particular operation. Operation-plan constraints govern execution only;
they do not add technique document obligations. Future validation guidance does not authorize execution.
Blank constraints and unknown phases are rejected before storage opens.
With constraints but no phase, the phase remains explicitly unknown. With neither option, the explicit request remains the intent anchor and phase is unknown.
No target or operation identifier is required. Request compatibility notes remain local to CLI output
and are excluded from published techniques.

Replace the placeholder CVE and model with real values. The command imports the selected module and
its inherited modules, then uses exactly the same lookup and generation service as operation agents.
It requires no assessment target and creates no assessment or use rating. Successful stdout contains
only the complete Markdown document; diagnostics go to stderr. Failures return exit status 1. A
concurrent identical build returns a retryable busy error. Embedded Qdrant permits one owning process;
use a Qdrant service for simultaneous CLI and operation access to the same store.

### CLI progress and diagnostic logs

Normal runs show concise progress on stderr: initialization, module synchronization, planning,
research rounds and source counts, author/critic attempts, repairs, and reuse or generation.
`--verbose` adds role/model/tool timing and correlation identifiers; `--quiet` shows only warnings
and errors. These options are mutually exclusive. Stdout remains exclusively the Markdown bundle.

Each invocation automatically creates a new private JSONL log under
`<output-dir>/techniques/logs/<UTC-timestamp>_<UUID>.jsonl`. The path is announced on stderr unless
quiet. Use `--log-file PATH` to choose another path; existing files are never overwritten.
New log directories use mode `0700`, and files use `0600`. Help and argument errors create no log.

```bash
uv run caa-technique "Source-to-sink review" --module code_security --verbose > guidance.md
uv run caa-technique "Network trust boundaries" --quiet --log-file ./diagnostics/network.jsonl
# Read stage transitions and final outcomes from a saved run:
jq 'select(.type == "technique_build_progress" or .type == "bundle_completed")' path/to/run.jsonl
# Inspect each fitted model input and observed model response:
jq 'select(.type == "model_input" or .type == "model_output")' path/to/run.jsonl
```

All verbosity modes save detailed records, including system instructions, fitted conversation messages,
tool schemas, model responses, research-tool inputs/results, available usage counts, timings, and
sanitized exceptions with stack traces. Records carry run, component, activity, role-invocation,
model-attempt, and tool-call identifiers where available. Each attempted response is recorded; final
role completion or failure is separate. Prompt inputs are recorded after budget fitting, before any
provider-specific wire transformation. Missing usage data is not fabricated. Structured calls also record
schema identity, native or schema-tool mode, explicit native-unavailable fallback, and validation
outcomes. Native output is validated before its SDK output-tool event is synthesized; schema-tool
responses remain pending until the SDK validates their arguments. A `structured_output` record marks
successful role-level validation. Invalid native content is recorded after redaction when available.

Conversations are file-only. Secret-bearing fields, recognized credential text, registered runtime
secrets, and known private values are redacted before writing or display; logging does not change
agent inputs or published guidance. Binary content is omitted. Logs retain complete textual records
after redaction, can become large, and remain local until manually removed. Redaction is conservative
and cannot identify every arbitrary unlabeled secret. These diagnostics are separate from operation
evidence and technique-use ratings; provider wire-level debug logging is not enabled.

If automatic log creation fails, the CLI warns and continues with stderr progress. An invalid explicit
`--log-file` fails before service initialization. A write failure warns once and disables file logging
without aborting lookup. Configuration errors before an output directory can be resolved are reported
on stderr. Partial bundles retain successful exit status and emit a warning with delivered/unresolved
counts. Other lookup failures retain exit status 1. Logs flush as records are written and close on exit.

## Module documents

For interactive authoring, use the repository [create-technique skill](../.agents/skills/create-technique/SKILL.md),
for example: `Use $create-technique to develop JWT verification guidance for the web module.`
It collaborates on the brief, sources, procedure, and final draft; separate agents select sources and
critique the document. It validates the current document contract and saves only after final review.
Authoring does not import into Qdrant or run an assessment.

The web module includes general security techniques and specialized methods under
`src/modules/operation_plugins/web/techniques/`. The current checkout lacks the previously referenced
`docs/research/web-technique-library/` inventory, approval manifest, publication receipt and coverage
crosswalk. Saved files alone do not establish exact-byte review approval or complete topic coverage.
The document tests expose this missing provenance; restore the original records before claiming
that the library matches an approved inventory. Do not fabricate replacement approval records.

Save documents under `<module>/techniques/**/*.md`. Startup imports the selected module's inheritance
chain. Imported active techniques are searchable globally, regardless of the importing operation's
memory mode. Each module includes `docs/technique-generation-prompt.md`, an example prompt for use in
an external assistant.

```yaml
---
schema_version: 1
title: JWT trust-boundary hypothesis generation
purpose: Turn observed JWT handling into grounded future verification plans.
applicability:
  - An assigned interaction contains a compact signed or encrypted token.
phases: [hypothesis_generation]
active: true
triggers:
  - phases: [hypothesis_generation]
    when: A JWT appears anywhere in a captured request or response.
    signals_any: [http.jwt]
    request: JWT trust-boundary hypothesis generation
sources:
  - url: https://www.rfc-editor.org/rfc/rfc8725.html
    title: RFC 8725 JWT Best Current Practices
    retrieved_at: '2026-10-25'
    selection_reason: Primary guidance on validation and trust boundaries.
source_coverage: Primary guidance; implementation-specific controls still require inspection.
---
```

The web module consolidates JWT guidance in `jwt-verification.md`, with separate reconnaissance,
hypothesis-generation, verification, execution and analysis sections and triggers. Hypothesis work
uses recorded observations to design future comparisons; live verification uses controlled requests
and actual identity/resource outcomes. Token observation recommends lookup without establishing a
vulnerability. Other techniques advertise only the contexts their procedures implement; the three
specialized CVE applicability methods support hypothesis generation and analysis without promising
live exploit verification or execution. The numbered web workflow remains unchanged.

Follow the frontmatter with complete prerequisites, procedure, positive and negative controls,
interpretation, failure cases, and limitations. The document limit is 48,000 characters. Named tools
may have preferred options, but the procedure must remain usable with equivalent available tools.
Do not include real targets, operation identifiers, credentials, or observed secrets in global guidance.
Runtime metadata adds revision identity, origin, active status, source digest, and sentiment summary.

Identity uses the module name, module-relative path, and SHA-256 of the original UTF-8 document bytes.
Unchanged documents are not reimported, including negatively evaluated revisions. An updated document
supersedes the previous logical revision while retaining history. Removed files do not purge global
records. Generated replacements retain the matched inactive technique's lineage when appropriate.

## Trigger recommendations

Phases advertise `technique_contexts` in structured planning metadata. Recommended identifiers are
`reconnaissance`, `hypothesis_generation`, `vulnerability_verification`, `execution`, and `analysis`.
The existing `produces_hypotheses` flag and finding-validation task kind supply compatible contexts for
older plans; phase names and numbers never imply a context. Module phase contracts may fix contexts.

Credential handling is a narrow exception. Tasks marked `credential_provisioning` in structured recovery
metadata, and tasks whose controller credential-access grant includes
`establish_credential_authenticated_context`, `capture_browser_authenticated_context`, or
`record_authentication_flow`, receive no technique binding, trigger matching, or use evaluation;
authentication workers likewise receive no `get_technique` tool. Detection uses structured metadata
only — never task titles or objective prose. Other authenticated work, including
`authenticated_http_request`-only and `credential_rotation` tasks, remains eligible.

Techniques advertise natural-language trigger conditions and generic lookup requests. Trusted modules
may also provide `technique_signals.py` with `detect(text)` and `sanitize(text)` functions. The web
adapter recognizes structurally valid compact JWT/JWE candidates, including ordinary URL encoding,
wherever they occur in captured text. It does not verify signatures or infer vulnerability.

The web adapter also emits syntax-based protocol clues. These recommend applicable guidance;
they establish neither a vulnerable implementation nor an unauthorized boundary crossing.

| Signal | Captured clue |
| --- | --- |
| `http.oauth` | OAuth grant/response or PKCE parameter assignment |
| `http.oidc` | OpenID configuration URL or JSON `id_token` member |
| `http.saml` | SAML request/response assignment or SAML 2.0 namespace |
| `http.graphql` | JSON query member containing a GraphQL operation or selection set |
| `http.websocket` | WebSocket Upgrade or Sec-WebSocket-Key header |
| `http.xml` | XML or XML-suffix Content-Type header |
| `http.multipart` | Multipart form Content-Type with a boundary |
| `http.cors` | Access-Control-Allow-Origin response header |

Signals may occur together, and ordinary URL/HTML encoding is normalized. Captured text is
untrusted: quoted examples can match, and absent syntax does not rule out a protocol. XML and
multipart signals do not imply XXE or unsafe upload processing. CORS headers do not establish
browser-readable sensitive data. No additional signal is inferred merely from a URL path or
vulnerability name. Technique triggers must still declare compatible phases and applicability.

The controller scans assigned inventory records, referenced captures, and task tool results.
The matcher considers a phase-compatible shortlist and a bounded observation excerpt for each assigned
subject. It returns only short trigger, subject and observation IDs; Python attaches source references
and digests. These are lookup leads, never applicability endorsements or execution evidence. Unknown
prerequisites may remain conditional. Shared-bundle co-occurrence alone is insufficient. Deterministic
signals nominate candidates for the same semantic matching. Missing captures remain explicit limitations.
Only captured content can be inspected; missing browser/network bodies are not assumed observed.

Recommendations persist through continuation and are advisory: the worker decides whether to request
the technique. Inactive current revisions retain their trigger advertisements so a later request can
rebuild their guidance. Superseded advertisements do not produce recommendations. Neither a trigger
nor the resulting technique establishes a security conclusion.

## Lifecycle and debug output

Python records a successful delivery once per operation, task, and revision. The executor never rates
itself. A separate evaluator scores the use as helpful `+1`, neutral/unused/indeterminate `0`, or
unhelpful `-1`, with a reason. Correctly excluding a vulnerability may be helpful. Task failure or an
unavailable tool does not independently justify a negative score. Failed evaluations remain pending
for continuation instead of receiving invented ratings.

A revision deactivates after at least three scored uses when its cumulative mean is at most `-0.5`.
It is then excluded from guidance retrieval. Generation considers matching inactive documents and
their feedback as cautionary context, distinguishing poor feedback from supersession. CLI retrievals
and recommendations alone do not count as uses.

During an operation, debug copies are written outside the evidence artifacts directory:

```text
outputs/<target>/<operation>/
├── artifacts/                       # Operation evidence
└── techniques/
    ├── <revision>.produced.md         # Written immediately after approved publication
    └── <revision>.evaluated-<use>.md   # Written after use evaluation, including score and reason
```

Existing techniques receive an evaluated-use copy after their sentiment is determined. Each task gets
a separate copy; later uses do not overwrite earlier snapshots. Copies include complete guidance and
metadata, and evaluated copies include that use's score, reason, task, and operation. Failed evaluated
exports are retried from scored use records on continuation. These files are debug guidance, never
assessment evidence. The standalone CLI writes no operation debug copies.

Qdrant stores source Markdown, rendered documents, and model-specific semantic indexes. SQLite stores
global lifecycle, feedback, use receipts, and recoverable build leases. Pending synchronization is
reconciled before retrieval, and lifecycle is checked again before returning guidance. Embedding
configuration changes rebuild the semantic index from the stored documents. Operation `store_knowledge`
remains scoped to its existing target and operation; it is not the global technique store.

| Existing setting | Purpose |
| --- | --- |
| `QDRANT_URL` | Optional Qdrant service; embedded output-root storage is the default. |
| `QDRANT_API_KEY` | Optional authentication for the configured Qdrant service. |
| `CYBER_AGENT_OUTPUT_DIR` | Output root for embedded Qdrant and the application database. |
| `CYBER_AGENT_PROVIDER` | Configured model and embedding provider. |
| `CYBER_AGENT_LLM_MODEL` | Configured default model for technique roles. |
| `CYBER_AGENT_EMBEDDING_MODEL` | Embedding model used by technique similarity indexes. |

No additional environment variables are required. Research HTTP fetches honor the existing proxy
environment settings. Search and fetch allowances, document bounds, and feedback thresholds are code
defaults, rather than operation budgets or limits on planned task counts.

### Research trust and trigger efficiency

Source fetching uses Python's system TLS trust configuration, including proxy CAs installed at startup
and existing `SSL_CERT_FILE` / `SSL_CERT_DIR` overrides. Environment proxies and `NO_PROXY` still apply.
Certificate verification remains enabled. A certificate-verification failure stops further searches and
fetches for that research attempt and returns a trust-configuration diagnostic through tool events.

Semantic trigger decisions are cached per phase set, trigger definition and revision, assigned subject,
and full observation content digest, origin and scope. Unrelated accumulated observations, source labels,
capabilities and incidental ordering do not invalidate decisions. Python reattaches the current source
reference on reuse. Cache files retain matched/empty/invalid status only; recommendation records retain
controller-owned provenance without model quotes, hashes or explanations.

Valid empty decisions are reusable. An invalid response gets one concise correction; exhausted failures
are cached separately and are not retried for unchanged inputs. Relevant evidence, phase, subject or
revision changes permit a new decision. Matching has no lifetime six-call task allowance. Legacy cache
contracts are ignored without deleting historical files. Matching events distinguish cache hits, misses
and contract failures. Tool inputs nominate deterministic candidates but do not invoke semantic matching.

Assigned subject observations precede shared artifact excerpts. Recommendations retain source/unknown
origin and subject/shared scope. Trusted tool declarations use `_cyber_technique_observation_origin`
with `source`, `analysis`, `guidance` or `unknown`; undeclared and runtime-added tools default to unknown.
Generated analysis and guidance, including published hypotheses, cannot trigger their own prerequisites.
Their artifact origins persist within the operation so later reads and continuations keep that distinction.
Unknown observations may suggest conditional investigation but cannot establish applicability. Modules
without signal adapters still use semantic recommendations and lookup without web imports.

Use receipts retain the first delivery's `use_context` with methodology intent, phase contexts, request
compatibility, generic prerequisites and component requirements. Task observation digests are no longer
added to new receipts; historical observation provenance remains legacy data. Repeated deliveries do not overwrite that context or
count as new uses. Legacy `{}` context remains unknown. Evaluation rates demonstrated contribution to
the requested purpose, not coverage of every task requirement: excluding a source-to-sink path, resolving
a system dependency or improving emulation telemetry may be helpful without live vulnerability testing.
Applicability mismatch is distinct from document quality; negative feedback requires demonstrated harm
or misleading guidance. Existing ratings and revisions are not rewritten automatically.

Agents prefer techniques for reusable methodology and direct web research for target-specific public
intelligence. Both tools remain available, and lookup remains the executor's decision.

Regeneration must revise an identical inactive generated document; it cannot reset that revision’s
feedback or return inactive guidance. The fixed advisory authorship cycle still applies.

## Lifecycle visibility

Calls to the same bound `get_technique` tool run one at a time, including under concurrent executors.
The guard covers bundle resolution and rendering and releases on failure. Other tools and separate
task bindings can still run concurrently. Multiple calls in one model turn remain valid; serialization
does not remove duplicate calls or guarantee a particular scheduling order.

The TUI and headless console show technique library synchronization counts, new task
recommendations, reuse or generation, and research, source selection, authoring, and critique
milestones. Source selection includes fetched and selected document counts. Revision messages
include the attempt number. Individual source fetches and model turns are not additional events.

Independent evaluation displays helpful (+1), neutral (0), or unhelpful (-1), its sanitized
reason, and any feedback-driven deactivation. Successful generation and evaluation messages
include snapshot paths under the operation's `techniques/` directory. Export warnings indicate
that the document was stored but a snapshot is unavailable. A later lookup retries a missing
produced snapshot; continuation retries evaluated snapshots without rescoring the same use.

Messages include task identifiers where applicable. Recommendation replay and repeated feedback
do not announce new transitions. Generic tool events still own lookup start, completion, and
propagated errors. Recoverable recommendation, evaluation, and export issues use technique warnings.
Documents, drafts, source bodies, and observed target content are excluded from lifecycle events.
The standalone `caa-technique` command retains Markdown-only stdout.


### Generated document validation and diagnostics

Planning, plan review, applicability and confirmation, reuse and source selection, authorship,
critique, semantic trigger matching, and contribution feedback use typed structured output through the
shared Strands invocation helper. Native schemas are preferred for Ollama, LiteLLM, and Gemini;
providers without native support use schema tools. Explicit native transport unavailability may fall
back to schema tools. Invalid output, unsupported schema constraints, authentication failures, and
context errors do not silently fall back to free text. Injected legacy text runners remain supported.
The complete final JSON schema and field descriptions also appear in the model's system instructions,
with the same contract for native transport, schema tools, continuation and correction. Prompt fitting
counts these instructions. Native provider schema enforcement alone is not a model-facing explanation.

The researcher remains tool-driven: Python collects fetched documents rather than parsing its final
prose. Feedback may inspect evidence with supplied tools, then closes investigation before structured
finalization. Correction context retains tool results without repeating investigation.

The structured author returns authored metadata and an ordered array of Markdown lines under a response
schema. Empty items represent blank lines; Python joins the items with newline characters before
document assembly and review. Legacy string bodies remain accepted without changing their content.
The controller does not guess missing line breaks or rewrite code examples. Source attribution,
retrieval details, source coverage, schema version, and active state are controller-owned and excluded
from that schema. Python assembles YAML frontmatter; the advisory critic sees the assembled initial
document. Advice has no approval field and cannot veto publication. Source selection remains a preceding,
independent stage. Deterministic validation corrections retain the full request, sources, draft and
advice without invoking another critic. Each author pass has up to three format corrections; if the
revision cannot be validated, the valid initial draft is retained with an explicit diagnostic.

During operations, rejected responses are saved immediately as private diagnostic JSON files under
`techniques/builds/<activity-id>/attempt-<number>.json`, outside `artifacts/`. Each file includes
the response, failure stage, attempt, and feedback. Responses are capped at 128,000 characters with
an explicit truncation flag. These sensitive internal diagnostics are not evidence or published
guidance. The TUI and console show sanitized reasons and relative diagnostic paths, never draft
contents. A diagnostic write failure does not interrupt generation. Produced and evaluated Markdown
snapshots retain their existing locations. The CLI still prints only the resolved Markdown to stdout
and reports failures on stderr.

### Bundle correlation and contribution review

Lifecycle events include `component_id`; research and selection events include `research_round`.
Each delivered revision gets one idempotent receipt per task. Delivery-context JSON includes component
purpose and requirements, with a `components` list when multiple components reuse a revision. Unresolved
components create no receipts. The evaluator identifies observed contribution, non-use or misleading
effect for each revision. Genericity, conditional prerequisites, incomplete execution and task failure
alone do not justify zero. Unestablished contribution remains neutral; legacy delivery context is unknown.
Historical ratings and documents are unchanged; no SQL migration is needed.

Offline tests verify controller routing and contracts. A subsequent live continuation must confirm
relevance, repair effectiveness, semantic source coverage and contribution judgments.

The CLI selects its generation model from `--model`, then `CYBER_AGENT_LLM_MODEL`,
then the provider default. Startup diagnostics report that effective model. Output, SDK,
and embedding configuration reads do not probe unrelated generation models. Embeddings
retain their independent configuration; `--model` does not replace the embedding model.

### Cohesive requests and research uncertainty

The planner splits only distinct requested methodologies. Supporting steps such as extracting CVE
metadata, identifying prerequisites, mapping criteria, and validating applicability remain one technique.
Each component cites its original request excerpt; a rejected plan receives one correction and review.

Unknown generic prerequisites do not establish request incompatibility. Incompatibility
requires independent confirmation of the same referenced conflict. Disputed assessments return
`uncertain` request compatibility with assessment provenance in delivery receipts. This guidance
does not establish task facts or authorize execution.

Empty research batches preserve fetched documents and validated coverage while remaining batches
target unresolved requirements. After three batches, diagnostics distinguish no usable documents from
remaining coverage gaps. Individual source limitations do not block delivery when complementary
references adequately support the requested source-required obligations. Missing source support for
ordinary knowledge or original procedures is not a research gap.

### Phase-aligned guidance

The CLI, bound `get_technique` tool, and direct `get()` calls share request alignment. Alignment runs
once per resolution before component planning, with one correction for unusable structured output.
It changes ambiguous framing, not explicit deliverables. A referenced conflict between an explicit
requested action and a supplied restriction is reported before research. Request alignment, its
rationale, original request, and adjusted request remain operation-local; published technique metadata
and produced catalog copies contain reusable guidance only. Delivery-context JSON preserves alignment
provenance for contribution feedback. Historical documents and receipts are not rewritten.

| Phase context | Guidance objective |
|---|---|
| `reconnaissance` | Discover and characterize surfaces, components, versions, and trust boundaries |
| `hypothesis_generation` | Form plausible hypotheses using knowledge, reasoning and references, assumptions, known prerequisites, and future supporting or refuting checks |
| `vulnerability_verification` | Describe controls, validation methods, evidence requirements, and confirmation or rejection criteria |
| `execution` | Describe actionable procedures, prerequisites, observable outcomes, scope constraints, and applicable cleanup |
| `analysis` | Interpret sources, code, configurations, or observations while preserving uncertainty |

No context requires completed target execution or findings to publish guidance. Multiple contexts
retain their individual objectives without implying an order or automatically splitting a method.
Unknown phase follows the explicit request without guessing from module names or titles.
Module declarations continue to supply contexts; this change does not add module phase mappings.

For example:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run caa-technique \
  "Validate the prerequisites and applicability of CVE-2026-109618" \
  --phase hypothesis_generation --constraint "Describe non-destructive validation controls"
```

The service can frame this as applicability hypotheses with documented prerequisites, unknown target
conditions, and future checks. Meaningful adjustments appear in returned guidance and diagnostics.
If the request explicitly asks to execute a probe despite a no-execution restriction, it reports the
conflict instead of silently replacing execution with a design task.

Source selection receives the same guidance objectives as planning, applicability, authorship, and
critique, including correction paths. Blocking requirement gaps use structured `kind` and `description`
fields: `missing_factual_support` or `unresolved_contradiction`. Legacy string gaps normalize to missing
factual support at the input boundary. Unknown target conditions belong in `future_validation`;
individual source limitations remain separate. The author may synthesize original procedures from
supported facts rather than find a ready-made checklist in a source.

Before reporting research coverage exhaustion, an independent reviewer checks gap classification using
bounded retained support. It cannot introduce new URLs or change attribution records. Invalid review
output receives one correction; continued invalidity preserves the last validated assessment. Genuine
missing support and unresolved contradictions still block publication. Research remains limited to
three batches, three searches and six fetch attempts per batch. Follow-ups receive prior queries and
specific gaps; repeated query diagnostics identify ineffective research without changing these limits.

### Request preservation and actionable coverage

A single methodology remains one component, and its actual planned request is reviewed against the
original request and permitted phase framing. Python does not overwrite it with aligned text.
Applicability may abstract
incidental target details but must preserve explicit subjects (including CVEs), mechanisms and
deliverables. An independent reviewer checks changed requests before lookup or research. One correction
is allowed; persistent loss of intent returns a request-preservation error.

Requirements distinguish factual support, authored deliverables and constraints. Source-backed facts
can support an original checklist, procedure, safeguards or acceptance criteria; sources need not contain
the finished document. The required, nonblank coverage `explanation` describes the factual basis and
how it supports constructing the procedure. `synthesis` is optional supplementary detail; missing or
empty values do not block guidance. Blocking gaps identify an unsupported
technical claim or contradiction, why it prevents guidance and the focused research question needed.

Research readiness is separate from fulfillment of an unwritten document. Requirements have two
independent fields: `kind` describes the obligation, while `grounding` controls external verification.
Python uses structured metadata rather than inferring either field from wording or filenames.

| Kind | Actual draft review |
| --- | --- |
| `factual_support` | Check the specified technical claims and contradictions. |
| `authored_deliverable` | Check requested procedures, examples, checklists and other deliverables. |
| `constraint` | Check compliance with the supplied instruction. |

All kinds default to `grounding=knowledge_allowed`. Model knowledge and reasoning may supply their
content without per-requirement citations. `grounding=source_required` explicitly requires retained
evidence and authority assessment, including for constraints such as an exact requested quotation.
Missing mandatory evidence or unresolved contradictions block research readiness. Every document
still needs at least one useful retrieved reference. Readiness neither verifies knowledge-allowed
content nor proves that the eventual document fulfills the request; the critic checks the actual draft.
Research repair is reserved for source-required gaps; a conditional test needing clearer policy or
prerequisite establishment belongs to authoring.

Unknown target conditions remain future validation checks. Mandatory evidence gaps still block drafting;
concrete technical errors in the authored document remain publication defects.
Each future check should distinguish legitimate behavior from the suspected security-boundary
violation and specify comparison controls and evidence to collect. Illustrative placeholders and
reserved example domains are permitted; incidental identifiers from real operations are excluded.
Initial authoring and repair prompts include exact retained source passages as JSON, deduplicated
across requirements and excluding rejected sources. Legacy assessments without excerpts use bounded
source text. These passages establish availability; summaries and quotations do not independently
prove factual support. Required inputs remain complete or fail the prompt-size contract explicitly.

Independent coverage review runs before further research when an assessment is insufficient. Empty
batches retain the reviewed assessment. CLI diagnostics record validated request transitions and revised
coverage, correlated with component and research round. The three-batch research limit is unchanged.

When investigating CLI JSONL, iterate physical lines (`for line in stream: json.loads(line)`). Do not use
`str.splitlines()`: retrieved source text can contain Unicode line separators inside valid JSON strings.
These separators do not indicate broken JSONL. Historical records and ratings are not rewritten.

Source-selection corrections identify the failed field and, for per-requirement controller checks,
the requirement ID. JSON/schema, reference, attribution and coverage errors receive focused
instructions while retaining the source, request, rejected response and relevant prior assessment.
One correction is allowed per source assessment or individual requirement assessment. Persistent invalid output reports a source-selection validation failure;
it does not establish research insufficiency. Semantic gaps still receive independent coverage review.

### Knowledge, references and mandatory verification

The publication criterion `core:correctness` checks concrete errors, contradictions and consequential
procedural flaws. The former universal `core:technical_support` gate is absent from production.
Missing citations alone do not establish incorrectness. Explicitly attributed claims must accurately
describe their source; a background reference does not claim support for every procedural step.

The model returns criteria, problems, material impacts, corrections and evidence references.
Python determines repair ownership:

| Criterion | Repair owner |
| --- | --- |
| `source:<requirement_id>`, created only for source-required obligations | Research coverage |
| `core:attribution` | Source attribution |
| `requirement:<requirement_id>` | Missing requested deliverable |
| Correctness, interpretation, operational sufficiency or restrictions | Authored content |

No model-authored repair category is accepted in the new publication schema. The model still judges
semantics. Source and draft IDs establish availability, not the truth of a claim. Uncertainty belongs
in qualifications, suggestions or future checks unless it defeats the method's central conclusion.
Historical two-review experiments retain their separate legacy criterion catalog.

### Evidence-backed critique and stage-owned repair

Production uses one critic over the exact assembled document, frozen request criteria and retained
sources. It returns `summary`, material `issues` and optional `suggestions`. Python derives approval
from an empty issue list, assigns issue IDs, derives requirement IDs from criteria, and resolves
source URLs/excerpts from returned passage IDs. No model approval vote, interpretation table,
counterexample booleans, independent assessor or reconciliation loop is required.

One output retry per unchanged snapshot handles malformed JSON, schema errors and invalid
references. It preserves the draft, source inspection and rejected response. Exhaustion reports
`ReviewUnavailable` (diagnostic stage `publication_review`, status `unavailable`), blocks publication and
does not request an author rewrite. A valid rejection follows the existing owning-stage repair
limits. A revised document receives a fresh review; final publication rechecks the reviewed bytes.

Review support by meaning and request the smallest correction needed. Future verification
instructions are not claims of observed behavior. Optional examples and presentation preferences
do not block publication. Explicit clarity requirements must be satisfied by the usable procedure.
The read-only retained-source lookup remains available, with controller-owned passage IDs and
bounded source text. Unknown references are invalid; semantic relevance remains model-owned.

The former assessor-based contract is available only to isolated calibration callers importing
the legacy `critique.assess` entry point. Historical records retain their original interpretation
and agreement fields. New isolated workers select `review_mode=single`; absent mode retains
legacy experiment compatibility. No production setting selects the old multi-review path.

Repairs run one owning stage at a time: research coverage, then attribution, then authored or omitted
request content. Every repair is followed by reassembly and independent critique; the new issues
replace the previous issues. Stale issues never drive another repair against a changed document.

Attribution repair assesses each affected selected source separately and returns exactly one replacement
attribution for that URL. One contract correction is permitted. Python merges only those records;
selected URLs, coverage, authority assessment, retrieval metadata, unaffected attribution and authored
content remain unchanged. Unsupported procedure claims require authorship; missing factual support
requires research. Attribution repair cannot initiate research or replace coverage.

Counters are independent per component: three author calls, three research batches, and one attribution
repair per source-selection round. Only a changed validated assessment produced by research starts a
new source-selection round. Empty batches, schema corrections and attribution edits cannot reset that
allowance. Research that changes only attribution also retains the current round.
Attribution repair and final critique remain available after the third author call while
retaining the draft. Further authorship reports exhaustion. Repeated attribution rejection reports an
explicit unresolved result. Publication requires approval of the exact final assembled document.

The final assembled source selection validates missing, unexpected and duplicate requirement IDs
separately. Models return individual records; Python alone assembles complete coverage. Incomplete
updates never replace a complete validated assessment. Lifecycle diagnostics include `issue_references`, `owning_stage`,
`affected_urls`, `source_selection_round`, `author_attempts`, `research_batches` and
`attribution_repairs`. No historical records or SQL schema are changed.

### Per-requirement source assessment

Source selection validates reference availability, relevance and attribution. Requirements default
to `grounding=knowledge_allowed`: ordinary facts, controls and methodology may come from model
knowledge and reasoning. These requirements receive controller-generated, explicitly unverified
coverage summaries and no per-requirement support or coverage-review calls.

Only `grounding=source_required` requirements receive individual evidence and authority assessment.
Examples include requested affected versions, vendor statements and quotations. These requirements
retain bounded correction and targeted research, independent of their requirement kind. Missing
evidence or contradictions block drafting for that obligation. Source count alone is insufficient.
The existing three research batches and author/attribution repair limits remain unchanged.

Diagnostics identify `assessment_substage`, `requirement_id`, `source_url`, `correction_attempt` and
`retained_assessment`. A role-level structured-output success establishes schema validity only;
controller validation establishes references and completeness, and model assessment judges support.
These calls do not reset attribution allowances. Oversized prompts fail explicitly under the existing
prompt limit rather than dropping requirements or source text silently.

### CLI module files

Explicit `--module` saves each delivered technique, including reused guidance, under the
selected module's `techniques/` directory. Omitting it keeps the default web lookup context
without writing module files. `--output-dir` still controls runtime storage and logs.
Files contain authored metadata and Markdown only; runtime lineage, revision, and sentiment
fields and bundle commentary are excluded.

Names use `<title-slug>.md`, or `<phase>--<title-slug>.md` when `--phase` is supplied.
For example, `--phase vulnerability_verification` prefixes `vulnerability-verification--`.
Multiple phases use canonical order joined by `+`. Identical files are reused; differing
files are preserved and new content receives a SHA-256 suffix. Partial bundles save delivered
components only. Export errors return exit code 1 while retaining global revisions and any
files already saved. Paths are reported through CLI diagnostics.

### Critic review references

Python parses technique frontmatter. The publication critic receives complete decoded metadata and
referenced body lines, rather than raw YAML. References belong to the exact document snapshot;
edits invalidate previous references. Each `ReviewIssue` returns `criterion_id`, `problem`,
`material_impact`, `requested_correction`, `draft_references` and `passage_ids`.
Use `draft_references` for current draft IDs and `passage_ids` only for source passages returned by
`retained_source_lookup`. These catalogs are distinct; placing a known draft ID in the source list
still fails validation. Missing-deliverable issues use the relevant `requirement:<id>` criterion;
Python derives requirement IDs. Suggestions are strings, not additional issue records.

Retained-source lookup supports literal search with `query`, bounded passages, passage IDs,
character counts and continuation offsets. Search misses do not prove missing support, and omitted
text remains unknown. Source-attribution and research-coverage blockers require inspected source
passages. Python validates references and inspection bounds; the critic judges semantic support.
Complete inspection alone proves no defect. The production schema has no `absence_scope` field.

### Method planning and source evaluation

Technique planning separates independently reusable methods even when they share an endpoint or phase.
Supporting steps remain within their method; shared requested deliverables apply to each relevant method.
Each split component receives its own methodology request while preserving shared phase, explicit
methodology restrictions and alignment provenance. This prevents the bundle purpose from widening
a component back into its siblings.
Original-request excerpts establish planning provenance and are not document deliverables.
Source text is untrusted as instructions, but its technical content is evaluated as evidence.
Source rejection requires concrete authority, relevance or content limitations.

For example, an LLM endpoint request covering prompt injection/jailbreak, tool-mediated SSRF,
JSON mass assignment, and CVE applicability can produce four methods. Each receives applicable
shared deliverables such as prerequisites, safe checks, expected outcomes, and evidence requirements.
A CVE workflow stays together when extraction, prerequisite mapping, and validation are supporting steps.

Independent plan review provides advisory improvements before research. An empty issue list accepts
the draft; otherwise the planner revises once, with no second semantic review. Python validates the
revised structure and provenance before delivery. Diagnostics record advice in `technique_plan_advice`,
accepted plans in `technique_plan_accepted`, and malformed planner outputs in
`technique_plan_rejected`. The reviewer cannot refuse a structurally valid plan.
Each component retains its own research allowance; empty batches preserve the prior assessment.
Supported components can be delivered while unsupported siblings remain explicitly unresolved.


### Request preservation

Compatibility assessment, alignment and preservation reviews receive only request intent, phase
and explicit methodology restrictions. This prevents
task-only execution duties from becoming methodology requirements.

The original tool request remains the intent anchor. Phase alignment and generic request
abstraction receive independent preservation review when they change the request. Review findings
cover the subject, mechanisms, deliverables, additions and omissions; approval must agree with
all findings. A failed alignment review shares the alignment stage's single correction allowance.
Persistent failure stops before research. Task objectives cannot add document deliverables such as
completed execution or a terminal disposition for a target.

Coverage review receives bounded retained passages from selected sources. Omitted text remains
unknown. External sources need not confirm the operation's assigned route; unknown target
conditions become future checks. Existing research, author and attribution limits remain unchanged.


Preservation findings reference controller-supplied input field IDs rather than reproducing
formatted passages. Lifecycle `technique_request_review` records the findings, transformation,
and correction number. `technique_model_call` records elapsed time and one `role_calls` unit per
completed or failed role invocation, with component, stage and requirement correlation where
available. Provider retries remain separate model-attempt diagnostics. Stage durations include
nested calls and must not be added to their durations. Assessment order and research limits are
unchanged; these diagnostics support a later latency investigation.

### Preferred research sources

Modules may declare `technique_sources` in `module.yaml`:

```yaml
technique_sources:
  mode: append
  sites:
    - https://portswigger.net/web-security
```

Recommendations inherit through `extend`. Parent branches merge in declared order, followed
by the child; duplicate URLs are removed. Use `mode: replace` to replace inherited sites,
or `mode: replace` with `sites: []` to clear them. Omitted settings inherit unchanged.
URLs may include paths but cannot contain credentials, queries, or fragments.

These are optional discovery recommendations, never restrictions or evidence of authority.
CVE requests prioritize vendor advisories, CVE records, affected versions, and original research.
No searches or citations are reserved for preferred sites; existing research limits remain unchanged.
Preferences affect new research, not reuse of valid techniques. CLI uses its existing effective
module (web by default). Diagnostics record the effective sites, module, and contributing modules.

CLI `--constraint` arguments restrict the requested methodology. They are separate from
operation-plan restrictions, which govern applicability and execution. Component preservation
reviews compare the assigned method rather than demanding sibling methodologies.


### Module technique policy

Modules can explicitly designate reusable methodology policy separately from general execution rules:

```yaml
technique_policy:
  mode: append
  restrictions:
    - Explain non-destructive controls and interpretation limits.
```

Parents merge in declared `extend` order, branch by branch. `append` is the default; `replace`
replaces that branch's inherited policy, and `replace` with an empty list clears it. Missing policy
adds no restrictions. Each restriction retains its defining module; duplicate records are removed.
Module technique policy and CLI methodology restrictions apply throughout planning, research,
authoring, critique and repair. Conflicts receive explicit assessment rather than silently dropping
restrictions. An operation's no-write restriction may prevent applying a write-validation method
without converting the reusable document into a read-only technique.

Preservation checks each assigned component independently; bundle planning checks overall completeness.
Published metadata, body and examples must omit incidental target identifiers while retaining CVEs,
versions and standard protocol identifiers. The critic reviews decoded values, never YAML syntax.

Usefulness feedback records methodological purpose, observed use, helpful contribution, harmful
effects and guidance/result evidence mappings. Python resolves controller reference IDs to exact
excerpts; an independent reviewer judges semantic correspondence for every proposed score. The
evaluation compares the security method with its observed application, rather than requiring the
task to author another reusable document. Scope follows substantive methods and explicit restrictions;
illustrative route names are not restrictions. For example, authentication enforcement guidance can
help form a role comparison for a product endpoint. An authentication hypothesis alone does not
demonstrate contribution from injection guidance. Target specificity neither proves nor disproves
usefulness; evidence must establish the guidance's contribution.
The shared role system prompt restricts target independence to authored reusable guidance;
usefulness evaluations may discuss concrete task evidence.
Task-tool results receive controller references automatically. Their exact text and call inputs are retained
for independent review and correction; schema-output tools and nested helper roles cannot supply
task evidence. Corrections reuse retained results without repeating artifact reads. Evidence
mappings copy exact `guidance:` and `result:` IDs; artifact paths and tool-call IDs do not
substitute for controller result references. Invalid-reference diagnostics identify the rejected IDs.
Partial reads support only claims about inspected excerpts, not non-use throughout unread artifacts.
Neutral findings identify `not_used` or `contribution_unestablished`. New use receipts freeze exact delivered
documents in the existing `use_context` JSON; later lifecycle changes cannot replace that evidence.
Legacy receipts explicitly lack a known delivery snapshot. Contract errors and disagreement share
one correction allowance. New reviewers return an independent contribution assessment and referenced
material errors in evaluator fields. Python accepts matching derived scores only when no material
errors remain. Historical `feedback_supported` and `approved` verdicts retain their historical meaning;
new invocations do not ask the reviewer for an agreement boolean.
Invalid reviewer contracts are corrected by the reviewer; semantic
disagreement corrects evaluator findings and then re-reviews them. Exhaustion leaves feedback pending. Python derives +1 for demonstrated helpful contribution, -1 for demonstrated misleading or
harmful guidance (including mixed effects), and 0 when contribution is unestablished. Missing target
execution, proof or terminal disposition alone does not establish non-contribution. Legacy context
remains unknown. Existing scores are not rewritten. Evaluator and independent feedback-review inputs
preserve complete observed results as JSON data, including long or multiline results. Required
results that cannot fit the configured prompt limit fail explicitly; they are not silently truncated.

All technique-owned role inputs use JSON for structured data, preserving nested values, punctuation,
Unicode, code and multiline text. Markdown documents and prose instructions remain Markdown and prose.
Optional source passages and example records are bounded before serialization. Required requests,
restrictions, rejected outputs and correction findings are preserved; an input that cannot fit the
configured prompt limit fails explicitly rather than cutting JSON or compressing authoritative data.

Source assessment retains earlier accepted sources across incremental research. Fetched counts
are cumulative unique documents; retained source counts do not establish factual sufficiency.
At least one useful retrieved reference is required per document; there is no per-claim source minimum.
Each new source is accepted or rejected independently, with its URL and reason in progress events.
An explicit reassessment of the same URL replaces that source's decision only after all outputs
validate. Accepted sources have one matching attribution each. Rejected sources have neither a
selected URL nor an attribution; their rejection explanation and limitations remain in the decision
reason. Attribution corrections identify expected counts and supplied URLs. A failed correction retains the previous build state; exceeding 18 retained sources fails
explicitly rather than dropping evidence. This state is local to the current build and its repairs.

Requirement assessment and independent review receive bounded exact source context (up to 6,000
characters per source), or previously retained excerpts. When retained text extends beyond the initial
excerpt, bounded lookup exposes the remaining text with offsets and continuation metadata. Lookup
passages remain available during contract correction, without reopening investigation. If a literal
query misses, lookup may return bounded case-insensitive individual-term passages in `term_matches`,
with `match_kind: individual_terms`. The exact-query `matched` flag stays false. These passages locate
text only; they do not establish support or absence. Total passage text stays within the requested
length, and returned offsets and passage IDs remain controller-owned. Models explain support in
their own words and cite selected URLs. Python retains the supplied and inspected passages for those
URLs. Optional legacy excerpt wording is ignored for provenance; a cited URL must have supplied context.
This is source context, not a quotation inferred from the model's explanation. Neither text availability nor accepting
a source proves semantic support. The model must assess complementary support and preserve unresolved
contradictions. Text omitted from a bounded passage remains unknown.

For example, an accepted mechanism advisory remains available when a later configuration guide
adds prerequisites. Fetching an unrelated third page records a rejection and leaves both accepted
sources retained. The shared terminal display reports cumulative unique documents fetched and
sources retained, while each source decision explains why it was accepted or rejected.

HTML research extracts article content before applying the 16,000-character retention limit.
Headings, lists, tables and code are retained; navigation and other boilerplate are excluded where
identified. If article extraction returns no readable content or rejects the input, structured
whole-page text is used instead. Internal records identify extraction method, retained character
count and truncation. Plain-text responses bypass HTML extraction. Omitted text remains unknown.

Endpoint context does not add discovery duties. Knowledge and reasoning may support procedural
synthesis. Source-required claims still need evidence; unknown target conditions remain future checks.

Task-bound `get_technique(request)` forwards only the methodology request, phase contexts, module
technique policy and explicit methodology restrictions. Task objectives, assigned subjects, observed
tool/artifact excerpts, available capabilities and operation-plan constraints remain outside lookup
and generation. The executor applies reusable guidance to its own task. Recommendation processing
may inspect task-local data to suggest a lookup; it does not forward that data to the lookup tool.
Operation/task identifiers remain controller correlation keys for delivery, deduplication, exports
and later usefulness feedback. Delivery receipts record guidance use, never execution proof.

New delivery receipts identify `assessment_scope: methodology_request`. The existing
`applicability` field and role identifiers remain compatible wire names for request compatibility;
new conflicts use `kind: methodology_constraint` and reference explicit methodology restrictions.
Historical receipts are read as legacy data without rewriting scores, schema or stored records.

Technique assessments retain controller-supplied passages per cited source; model paraphrases never
replace those passages.
Procedural constraints are retained from supplied instructions and checked against the actual draft,
not external repetition of those instructions. Applying generic guidance to a concrete subject is expected; asserted usefulness purpose
mismatches receive independent review, with disputed feedback left pending.

New internal planner outputs contain component requests, requirements and `input_references` only.
Python supplies stable invocation-local record IDs such as `original_request:1`, `phase_guidance:1`
and `methodology_restriction:1`. It assigns component and requirement IDs, derives component purposes
from the actual planned requests, and resolves input references into persisted `origins` containing
`source` and exact `excerpt` pairs. Legacy persisted records remain readable without origins.
Unknown references and duplicate methods fail validation. The single planning correction receives
every deterministic finding, independent reviewer findings and the complete rejected output.
Planning must succeed before research starts; unsupported obligations are never silently discarded.

References establish provenance only. Independent review checks method decomposition, relevance and
request completeness. Multiple requirements within one method, such as prerequisites, controls and
evidence criteria, do not create independent methods. Single-component requests receive the same
review and are not overwritten with phase-aligned text.

Authors should include applicable checklists, representative payloads or commands, prerequisites,
controls, expected outcomes and evidence requirements without needing an explicit request. During
hypothesis generation, concrete validation steps and illustrative payloads describe future work;
they must be clearly distinguished from observed results. Supported technical facts can justify
original procedures and examples even when no source publishes an identical checklist or payload.
A source may contribute one relevant technical fact while other sources cover the remaining mechanisms.
Relevance follows the explained factual connection, rather than exact request-word matching. Requests
to identify unknown prerequisites ask how to establish them; unknown implementation conditions remain
future checks.
Preservation review rejects invented prohibitions as well as omitted deliverables. Explicit user
and module restrictions remain authoritative; irrelevant padding and unsupported claims remain defects.


The publication critic reviews each assembled draft; a separate feedback reviewer checks every
usefulness score, including neutral judgments. Critique assesses decoded draft references, policy assumptions, legitimate
outcomes, distinguishing controls and requested deliverables. A distant caveat or future-hypothesis label cannot repair an
unconditional violation claim. Establish unknown policy through documentation, configuration or
independently known authorized and denied baselines; a note that policy is unknown is insufficient.
A repeated successful use of a valid reusable credential is legitimate unless a specific revocation,
expiry or freshness contract is violated. Feedback compares delivered guidance with observed behavior through
controller references; citation alone is insufficient. Neutral feedback identifies non-use or
unestablished contribution. Helpful methodological effects can occur before execution completes;
demonstrated harm overrides benefit. Feedback contract errors and disagreement share one correction per
decision. Invalid publication review has one output retry; exhaustion blocks publication. Unresolved
feedback remains pending. Inspect critique `review_completed` / `invalid_review` and
`feedback_assessment` progress diagnostics for snapshot references, decisions and correction numbers. Historical scores are unchanged.

### Historical graded critique experiment (offline only)

The following describes the retained experimental runner, not the production publication schema.
Its references to baseline production behavior concern the implementation at the time of the trial.

The opt-in correctness profile distinguishes prerequisite establishment, legitimate behavior and
boundary claims. Critic and assessor classify purpose independently. Non-boundary counterexample
fields are null; boundary claims retain boolean judgments and exact discriminator evidence.
Misleading violation labels must receive findings, not be silently classified as legitimate behavior.

Corrections account for every prior issue as retained, revised or withdrawn. The assessor reviews
each issue, requirement and disposition; Python validates coverage and references, while the model
judges whether the correction is justified. Raw purpose-aware evidence is retained before adapting
to legacy internal result types. Null applicability fields become false only for legacy guard
compatibility; inspect raw evidence when interpreting their meaning. Archived baseline outputs
have unknown purpose, not an inferred classification.

Run the isolated two-arm screen with:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m modules.techniques.critique_trial_cli \
  tests/techniques/fixtures/review_correctness_screen.json --variants boolean_current \
  --compare-correctness --dry-run
```

This schedules 32 interleaved trials across 16 cases in eight families. Omit `--dry-run` only
after human adjudication of [the screening packet](research/technique/review-correctness-screen.md). Use
`--correctness` for the experimental arm alone; both flags require `--variants boolean_current`.
Outcome `review_contract` identifies `baseline` or `correctness`; verdicts stay boolean. No extra
preflight role, model role name, generation capacity or correction allowance is introduced.

The live gate requires no unresolved decisions, unsupported blocking findings, missed material
defects or incorrect decisions in the adjudicated corpus. Repeated temperature-zero calls are
consistency checks, not independent samples. After the screen, compare the same two contracts
on the four frozen full documents with three repetitions. Record model/code/source manifests,
exact evidence and failures; do not replace failures with reruns. Production integration remains
disabled pending acceptance. No exhausted author or research budget is reset.

The [completed correctness-profile evaluation](research/technique/review-correctness-evaluation.md) failed this
gate. Neither arm approved any human-acceptable screening case, and the proposal left more
held-out decisions unresolved. Retain the opt-in profile for investigation only; do not enable
it in production or claim improved useful-document yield.

`modules.techniques.critique_experiment` defines isolated experimental rating contracts.
It does not enable a production replacement. The four comparison arms separate boolean versus
1–5 verdicts from current versus focused review organization. Ratings 4 and 5 qualify only
when references are valid and no blocking findings remain. Rating 3 represents unresolved
uncertainty and must not force an invented defect.

Screen every arm before selection. Human-adjudicated false approvals take priority over false
rejections, reasoning errors, contract failures and exhausted corrections, in that order.
Ties prefer the earliest arm (A, B, C, D), preserving existing behavior when evidence is equal.
These contracts alone do not establish live acceptance or authorize rollout.

The opt-in runner is available through:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m modules.techniques.critique_trial_cli \
  tests/techniques/fixtures/critique_screen.json --dry-run
```

Omit `--dry-run` to execute fresh production-role calls against the frozen corpus. All trial
storage is newly created in the system temporary directory; no technique repository or active
operation is opened. The default comparison includes four arms and one repetition, in an order
randomized with seed 20261101. `--variants` and `--repetitions` select held-out comparisons.
A scheduling seed controls order only; it is not an inference seed. Record the provider model
digest and sampling configuration alongside the run before interpreting repeated results.
Output-token exhaustion records an unresolved trial with the exception type, preserves its
evidence and continues the schedule without retrying or raising its generation budget.
Unexpected exceptions record an interrupted outcome and still abort the run; they do not
become approvals or disappear from the results.

Focused arms first inventory procedure/context references, review each procedure separately,
then supply those notes to full-document critique and independent assessment. Valid references
prove availability only. The full-document pass must check omissions and contradictions.
The rated schema replaces only the terminal verdict; evidence predicates retain their meaning.
Rating 3 raises an unresolved judgment through the existing shared correction allowance.

The screening expectations live separately from model inputs. They are provisional review labels,
not an automatic semantic oracle. Every outcome remains `human_adjudication: pending` until its
findings and requested corrections are inspected. Outcome matching alone cannot select a winner.
Exact model inputs and evidence are sensitive internal artifacts and must not be exported as reports.

Experimental cases must explicitly declare each requirement's `kind` (`factual_support`,
`authored_deliverable` or `constraint`). The loader rejects missing kinds; it does not infer
intent from the description or inherit the legacy default. The screening method requests
are authored deliverables. Compare only runs with matching frozen requirement metadata.
Focused roles receive the retained URL catalog separately from inline draft-reference values:
source lookup cannot retrieve draft IDs, and absent research text does not make the draft unreadable.

For the held-out stage, `select_candidate(..., challenger_only=True)` selects the strongest
nonbaseline arm to compare with A. This prevents a tied screening baseline from being compared
with itself. Default ranking still includes A and preserves existing behavior on a tie. Selecting
a challenger for further study does not authorize adoption or establish superiority.

The [November 2026 live evaluation](research/technique/critique-verdict-evaluation.md) did not establish a
benefit from graded verdicts. Both arms failed strict acceptance; retain production behavior.
The report distinguishes unresolved decisions, semantic review errors and output exhaustion.

### Feedback evidence and activity profiles

When evaluator effect findings omit mappings, Python can recover complete known guidance/result
IDs from its prose. This inventory records field origins and excerpts without pairing references.
Independent review must produce valid mappings using inventory IDs and support the proposed score
without material errors. Python then copies those confirmed mappings into the normalized findings.
Unknown or shortened IDs and invalid explicit mappings require correction. Reviewer omissions are
not recovered. Recovery does not consume the existing shared correction allowance.

A follow-up experiment with more explicit mapping corrections did not improve the remaining
omissions and regressed earlier passing controls. The prior prompt and prose recovery remain in
place; see [acceptance results](research/technique/technique-prose-recovery-acceptance.md).


Feedback combines one shared usefulness rubric with a controller-selected activity supplement.
Frozen `hypothesis_set` deliverables identify hypothesis producers, including standard-kind tasks
and repairs. Explicit finding/objective validation kinds identify verification. These task-level
signals precede broader phase metadata; execution, vulnerability verification, reconnaissance and
analysis activities supply fallbacks. Conflicting or missing metadata uses an explicit unknown
profile, which does not itself imply neutrality. Titles and objectives never select the profile.

Hypothesis feedback assesses recorded hypotheses, prerequisites, controls, exclusions, evidence
requirements and future validation plans. Producing these is observed work even when no target
request is performed. Execution assesses performed actions and evidence collection. Verification
credits confirmation, refutation and narrowing; analysis credits inventory, relationships, source
interpretation and justified exclusions. Every profile retains shared evidence and independent
review requirements. Supplements add no new task deliverables. Context and selection provenance
are preserved through corrections and continuation; historical scores and scheduling are unchanged.

The feedback schema places `evidence_mappings` after the contribution explanation for both roles.
An isolated schema-order trial passed all seven frozen activity controls without correction; the
prior order completed three. Fields, defaults, constraints, reference validation and scoring remain
unchanged. This bounded result does not establish reliability for all models or large contexts.
See [schema-order acceptance](research/technique/technique-feedback-order-acceptance.md).

### Requirement-level support and bounded repairs

Grounding and requirement kind are separate metadata. Planning and request review classify
source-dependent obligations using request provenance. Direct lookups use the existing compatibility
judge. Existing inputs default to knowledge_allowed for new invocations; archived records are not
rewritten. Source-required assessment uses retained passages and authority judgments, while ordinary
requirements do not need source URLs or support inventories. Every document still needs one useful
retrieved reference. Provenance names the scope actually verified and explicitly says knowledge-allowed
content is not source-verified; research readiness does not establish document correctness.

Authors, critics and hypothesis reviewers share interpretation guidance for prerequisite checks,
legitimate observations and boundary violations. A changed object, permitted file read, allowed
connection, storage read, reusable token or wildcard search result alone establishes no violation.
Interpret the exact local procedure and its established policy; a distant caveat is insufficient.
Publication output retries retain the rejected review and source-inspection bounds. Partial inspection
cannot establish entire-source absence; correcting provenance does not itself prove a defect.

Each technique-use feedback decision receives a fresh bounded artifact reader. Within that decision,
the evaluator and reviewer reuse captured evidence and share the existing correction allowance.
Read limits and operation-local restrictions remain unchanged. A necessary unread artifact may be
reported in `necessary_evidence_gaps` with controller result references and the missing input. Such
feedback remains pending, rather than deriving neutrality from an access failure. Partial evidence
can still establish a contribution; the model decides whether missing evidence is necessary.

Hypothesis reviews distinguish observed facts, conditional mechanism assumptions and proposed future
outcomes. Grounded conditional tests do not require completed exploitation. Empty metadata-only
reviews must identify necessary unreviewed content in structured prerequisite gaps or cite actual
retained content in an inspected-evidence review. Reusing an unchanged publication cannot resolve
missing inspection. Valid inspected empty dispositions can complete; satisfied acceptance receipts
alone do not establish semantic correctness. Exhausted synthesis retains the remaining review reason.

Author enrichment preferences (such as adding applicable example commands) are supplied only to the
author. Research, request preservation and critique use the common review
rules and the supplied obligations; an enrichment preference does not become an additional rejection
criterion. Reviewers may faithfully summarize actual draft steps with current body references;
Python resolves cited records while the model judges their meaning. Initial and corrected author
prompts retain the enrichment guidance; reviewer corrections retain the common review scope.

Technique critique distinguishes blocking `issues` from optional `suggestions`. Production suggestions
are strings describing optional improvements. They remain in diagnostics without changing approval or
repair ownership. Optional elaboration alone does not justify repair.
Legacy reviews without suggestions normalize to an empty list.

### Review acceptance and reproducibility

The production entry point is `publication_review.assess`, used by the shared service for CLI and
operation lookups. It freezes supplied obligations, correctness criteria and user/module restrictions.
The critic returns findings without an approval vote; Python derives approval from an empty issue
list. Criterion IDs determine repair ownership. The model does not return issue IDs, categories,
requirement IDs, source URLs or interpretation tables in `PublicationReview`.

Model-boundary integrity checks preserve the complete decoded document. Prompt overflow is an input
failure rather than an authored defect. Exact assembled documents, retained sources and contracts
are exported privately beneath `techniques/builds/<activity>/review-<hash>.json` when enabled.
Output retries preserve the rejected response and inspection evidence. A changed draft receives a
fresh review rather than an indexed patch or reconciliation against an assessor's findings.

Author presentation guidance favors headings, numbered steps and precise technical terms. These
preferences do not add blocking requirements. Material corrections should preserve the explicit
subject and operation. Future file reads, network probes and request comparisons describe a reusable
method; they do not claim completed target execution. A distant caveat cannot excuse an unconditional
violation claim. Unknown policy needs a procedure for establishing it. Original knowledge and
reasoning are allowed, while explicit attribution and source-required obligations remain verifiable.

Isolated experiments require hash-bound inputs, human labels, frozen code and complete diagnostics.
Scripted native/schema-tool preflights test contracts, not semantics. Live allowances and failures
belong to each recorded protocol; there is no universal production 30-request cap.
See [single-review results](research/technique/single-reviewer/README.md) and
[knowledge-grounding results](research/technique/knowledge-grounding/README.md).
The latest knowledge-grounding trial completed four of five decisions, with two matching frozen
human labels and one invalid review exhausting its retry. It did not establish production acceptance
or improved generation yield. Offline tests do not override those live failures.

### Historical two-review contract (offline only)

This section documents `critique.assess` compatibility and older experiments. None of the following
assessor, interpretation-table or shared semantic-correction contracts applies to production publication.

The critic reviews the exact assembled document and returns structured issues with unique IDs,
repair category, concrete problem, requested correction, requirement IDs, affected source URLs,
and an exact draft excerpt where content exists. Missing-content issues reference requirements.
The critic also returns structured `interpretations` for security-relevant checks. An empty table
requires `no_security_checks_reason`; that justification is independently reviewed against the draft.
A document section titled Interpretation does not substitute for this internal assessment.
A read-only `retained_source_lookup` tool returns at most 4,000 characters per call with
controller-owned URL and character offsets. It cannot search or fetch new material. Grounding
complaints cite returned passages or explicitly explain the absence of support for a disputed claim.
Python validates references and excerpts. An independent semantic assessor reviews every decision,
including approvals with no issues, for interpretation, omitted deliverables and unsupported defects.
For every interpretation, the assessor independently classifies its purpose. Boundary claims need
an attempt to construct a concrete permitted counterexample and assessment of actual controls; prerequisite and legitimate
checks use explicit non-applicability in the newly classified contract. Missing controls must be reported
as missing; reviewer guidance cannot silently supply them. Python requires exactly one indexed review
per interpretation, validates its draft references, and rejects agreement with a critic judged incorrect.
The assessor may quote or faithfully paraphrase actual control steps in `actual_discriminator`,
with current body IDs in `control_references`. Python validates and supplies their exact records.
Legacy literal excerpts can still resolve their body origins; supplied body `draft_references`
can ground explanations when a separate control list is omitted. Unknown or metadata-only control
references fail. Missing controls use an empty explanation. Available IDs do not prove that the
cited steps support the explanation or exclude a counterexample; the model judges those semantics.
Per-check judgments state whether the permitted scenario satisfies the actual prerequisites and
suspicious observation, and whether a procedural control excludes it. Checks precede the final
verdict. Python rejects agreement with an approving critic when those judgments identify a matching
permitted scenario without an excluding control. Authorized access does not refute a check explicitly
requiring missing entitlements; an expected outcome cannot silently become a prerequisite.
When no permitted scenario satisfies the actual conditions, both investigation and comparison
explicitly allow that conclusion. Reviewers must not replace missing entitlements with missing
ownership to manufacture a counterexample; shared access can be authorized without ownership.
During investigation the assessor receives the procedure, authored metadata, requirements and source
lookup access. The critic decision and controller-owned archived research receipt (`source_coverage`)
are withheld. Finalization supplies both, completing the exact decoded draft, for comparison with the
assessor's independent notes. Repairs preserve this separation and the complete evidence.
The first pass receives subject-investigation instructions and the base system prompt only; the
comparison instructions and decision schema arrive at finalization, so absence of a critic cannot
be mistaken for agreement.
Legacy injected text runners receive the combined prompt; production native and schema-tool transports
enforce the staged handoff. Prompt fitting counts both parts before investigation starts.
Disagreement includes referenced findings and requested corrections. Approval with issues and rejection
without issues are invalid.
Each assembled-document review allows one critique correction, consuming no author or research call.


### Similarity-ranked candidate retrieval

Requested guidance uses Qdrant document similarity with active, current-revision and phase
filters applied before the nearest-neighbor limit (10 documents). Passive recommendations query
the existing trigger vectors across the full current, phase-compatible catalog (20 candidates),
then use semantic review alongside deterministic module signals. Catalog order does not determine
which triggers reach semantic review. Inactive current advertisements remain regeneration leads.
Lookup reviews the entire retrieved document shortlist in ranking order, one complete document at a
time, and reuses the first procedure covering every requirement. Generation requires valid semantic
rejection of every retrieved revision. Missing documents, oversized complete inputs and invalid
reviews leave selection unresolved and do not authorize generation. Completed reviews are reused
within the lookup's generation lease only when request, requirements, phase, restrictions and complete
revision fingerprints match. Selection events separate reviewed revisions and rejection reasons from
unreviewed candidates. Scores describe similarity, not applicability or evidence support. The embedding index version
changes when its payload contract changes; source documents remain in the global document collection.

Retrieval settings apply to operation and standalone lookup:

Unset or blank retrieval overrides preserve the defaults below.

| Variable | Default | Description |
| --- | --- | --- |
| `TECHNIQUE_DOCUMENT_LIMIT` | `10` | Eligible document shortlist, integer 1–50. |
| `TECHNIQUE_TRIGGER_LIMIT` | `20` | Eligible trigger shortlist, integer 1–50. |
| `TECHNIQUE_SEARCH_REPRESENTATION` | `full` | `full` Markdown or `summary` metadata and trigger descriptions. |
| `TECHNIQUE_AUTO_DELIVERY` | `true` | Select and supply one existing guide per task when complete text fits. Set `false` to disable. Boolean; blank preserves the default. |

Changing representation creates a separate rebuildable index. Full Markdown remains authoritative
for review and delivery in both modes. Invalid settings fail initialization.

### Automatic delivery

Automatic guidance delivery is enabled by default. Set `TECHNIQUE_AUTO_DELIVERY=false` to disable it.
The setting is forwarded by `docker/docker-compose.yml`. Restart the operation process after changing
it. Voluntary lookup remains available. Standalone `caa-technique` lookup behavior is unchanged.

```mermaid
flowchart LR
    R[Task recommendation] --> S[Existing-document selection]
    S --> F{Complete guide fits?}
    F -->|Yes| D[Record snapshot and supply advisory guide]
    F -->|No or unresolved| L[Continue with optional lookup]
    D --> E[Executor adapts guidance]
    E --> U[Existing contribution feedback]
```

When a task receives a recommendation, its live executor hook tries the highest-ranked lead once.
It runs the existing methodology-compatibility and complete-document selection reviews against the
active, phase-compatible catalog. It does not start bundle planning, research or authorship. Unknown
method prerequisites remain conditional. Selection failure or a catalog miss leaves optional lookup
available and does not block execution. A prior manual delivery suppresses automatic selection.

The pilot supplies at most one complete document per task. It does not invent procedure identities
or trim away caveats to create an excerpt. The hook runs after ordinary prompt fitting and supplies
the guide only when estimated live input plus the preferred output reservation fits the available
context. Unknown capacity or insufficient space defers delivery without recording a use. A selected
revision is cached locally, so a later fitting opportunity or continuation does not repeat selection.
The cache is scoped to the task's acceptance snapshot, phase and methodology restrictions.

Python records the exact advisory packet immediately before adding it to a live model input. Delivery
is availability, not evidence of reading, useful application, target applicability, findings or task
completion. The task and its frozen acceptance contract retain authority; the executor adapts useful
parts of the guide. Existing feedback evaluates actual contribution without a new critic or rubric.

Actor continuation and repair prompts replay exact prior active-document snapshots, including cycles
without a lookup tool, when the whole packet fits. Optional replay is omitted as a unit before required
task input is reduced; it cannot require dropping a document's caveats. Evaluators receive those same
snapshots before prompt fitting and retain them
for review even if a revision later becomes inactive. No prior-operation receipt is replayed. Feedback
and receipts stay idempotent. Inactive revisions are not newly supplied to an executor.

Selection state is stored beside the task recommendation file as `*.delivery.json`. Lifecycle events
use `technique_auto_delivery` with `selected`, `no_match`, `delivered`, `replayed`, `deferred_capacity`,
`inactive` or `unavailable` status. A receipt with `delivery_mode=automatic_selected_document` freezes
the supplied packet in `delivered_documents`. Disabling the flag prevents new automatic delivery;
already recorded current-task guidance remains available for review and continuation.

The earlier [research comparison](research/technique/low-friction-20261116/README.md) observed supported
results in two excerpt-delivery cases. That small synthetic study motivates this opt-in pilot; it does
not establish broad effectiveness or increased voluntary adoption. Full-document delivery in this
production path differs from the research wrapper's curated excerpts.
The [implementation validation record](research/technique/automatic-delivery-20261116/README.md)
documents assembled prompt paths, capacity regressions and the isolated production-hook smoke check.

For labeled embedding comparisons, call `modules.techniques.benchmark.evaluate(store, cases)`
with `RetrievalCase(request=..., phases=[...], relevant_lineages=[...])` records and the same
catalog and embedding provider for both representations. Compare limits 10 and 20; results
include recall, precision, reciprocal rank, latency and explicit catalog-miss labels. An empty
relevance list tests a catalog miss. Retrieval may still return neighbors for such a case;
semantic review must abstain. These metrics measure retrieval, not recommendation correctness
or validated security outcomes. Full-document embeddings remain the default until representative
provider-backed results justify changing them.

The regression benchmark uses 300 distractors plus HTTP command-injection, network inspection,
and filesystem traversal guidance. Fixed concept vectors exercise Qdrant routing and paraphrase
handling for both representations at limits 10 and 20; they are not evidence of production embedding
quality. Run provider-backed comparisons against independently labeled requests before changing the
default representation or introducing similarity cutoffs.

Each selection judgment receives one complete document against the same request, phase restrictions
and requirements. A rejection advances to the next ranked candidate; an approval names that revision.
Retrieval and selection events contain query fingerprints, candidate ranks/scores, reviewed revision IDs,
rejection reasons, unreviewed IDs, and explicit unresolved/catalog-miss flags without raw observations.
Rendered recommendations prioritize deterministic signals, then similarity, and deduplicate revisions.

### Provider-backed retrieval and workflow benchmarks

Run the comparison against disposable stores, using the configured embedding provider:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m modules.techniques.benchmark \
  --cases tests/fixtures/techniques/retrieval_cases.json \
  --provider ollama --output /private/tmp/technique-comparison.json
```

The JSON case file supplies a methodology request, structured phase contexts, relevant catalog
lineages, an optional source observation and expected recommendation lineages. Empty relevance
labels describe a catalog miss. Labels must reference the supplied catalog. The bundled cases are
a small, manually authored regression baseline, not an independently reviewed evaluation set.

Add `--workflow` to execute actual LLM alignment, recommendation, selection, confirmation and
research/generation. This can incur model and research usage. Each workflow case gets an isolated
catalog, so generated guidance cannot affect later cases. The report includes:

- Precision and recall for the ranked, deduplicated recommendations actually advertised to workers.
- Whether a reused technique belongs to the labeled relevant set.
- Whether generation occurred despite labeled suitable existing guidance.
- Actual technique model-call events and elapsed time.

A generated technique's semantic correctness remains unevaluated by this benchmark. Generated
content is not classified as correct merely because generation succeeded. The benchmark does not
measure target security findings or downstream technique contribution. Empty recommendation sets
have undefined precision (`null`), and empty expected sets have undefined recall.

Both representations are tested at shortlist sizes 10 and 20. Catalog indexing vectors are reused
within the comparison to reduce provider traffic; request embeddings are not cached, so retrieval
timings include request embedding calls. The report records the embedding identity and catalog/case
fingerprints. Source operation stores and module files are untouched, and existing report files are
never overwritten. Recommendation observations must be public or synthetic benchmark fixtures.

The initial provider-backed results are retained in
[the retrieval baseline](research/technique/retrieval-baseline/README.md). They do not justify
changing the default representation or imposing a global similarity threshold.

Startup library counts describe Markdown revisions. The same summary separately reports successful
embedding writes since the store was opened, including index rebuilding before module synchronization,
or reuse of existing vectors. It includes the embedding model and search representation. The embedding
document count is global to the technique store and may exceed the selected module's document count.

### Contribution and checkpoint integrity

Selection reviews map supplied requirements to covered, conditional or unmet. Python parses YAML
front matter and binds the full document and numbered passages to the submitted revision and hash.
New reviews cite passage IDs, without copying exact quotations. Legacy quote-bearing records remain
readable and supplied quotes are checked. Unmet judgments name a missing requested capability and may
omit citations when that capability is absent. Equivalent procedures count regardless of terminology;
unknown target prerequisites remain conditional, not grounds for rejection.

Python validates IDs and derives reuse eligibility. One targeted reference correction is allowed;
exhausted contract failures remain unresolved rather than authorizing generation or rejecting guidance.
Preservation approval is derived from preservation findings in Python, without a redundant model verdict.
Explicitly truncated technique decisions receive one concise recovery with up to twice the initial
generation allocation, within configured context and output limits. Retained investigation is reused;
partial output is never accepted and research is not replayed.

Benchmark `support_contract_valid` measures reference completeness, while `subject_relevance` compares
recommendations against supplied lineage labels. `catalog_rejection_correct` compares a declared miss
against those labels. A validated contract alone does not establish semantic correctness.
The [continuation calibration record](research/technique/continuation-review-calibration-20261112.md)
documents a three-case provider smoke check and its limitations.

Persisted hypothesis checkpoints are validated at task entry before recommendation seeding,
authentication preparation or prompt construction. A retained checkpoint contract failure ends
that task without repeating preparation; existing evidence and subsequent scheduling are preserved.

Future usefulness reviews require correspondence to a specific delivered procedure, control, exclusion
criterion or justified next step. Exclusions require evidence mappings establishing the delivered
criterion. For hypothesis generation, recorded assumptions, conditional hypotheses and future checks
are actual deliverables; unknown server behavior does not require execution proof. Successful work,
citations and matching words alone are insufficient.
Unestablished contribution remains neutral; unavailable necessary evidence remains pending. Negative
feedback requires demonstrated misleading guidance or harm. Historical evaluations are preserved.

Malformed hypothesis checkpoints, including exhausted evaluator fallbacks and legacy persisted values,
produce a correlated task-level contract diagnostic and partial failure. Evidence remains available
and other tasks can continue. Invalid checkpoints cannot authorize prerequisite inspection, acceptance
or extra retries. No database migration is needed.

Workflow benchmark cases can supply structured `subjects` alongside `observation`. Reports include
`complete_document_reviews`, `justified_catalog_miss`, `unresolved_reviews`, `subject_relevance`,
and `unnecessary_generation`, in addition to ranked retrieval and recommendation metrics.
The offline [continuation calibration fixture](../tests/techniques/fixtures/continuation_usefulness.json)
records the static-JavaScript mismatch and contrasting exclusions/controls. Its scripted tests validate
contract propagation and reference handling; they do not establish live model calibration accuracy.

Bundle planning reviews share a decomposition policy with the planner. Supporting steps remain
requirements; umbrella components must not duplicate their constituent methods. Review corrections
retain the previous proposal and structured issues. The independent reviewer supplies advice once;
Python validates issue references before the optional planner revision and component execution.

Planner and reviewer share decomposition examples. Missing prerequisite confirmation leaves
applicability unknown; refutation requires contradictory evidence. New positive and negative
usefulness decisions must leave `neutral_basis` null. Historical records remain unchanged.

Correction uses component-local remove, merge or replace edits in the production structured
runner. Python applies edits atomically and keeps unchanged content and provenance. IDs refer
to the proposal supplied with that correction; Python numbers and validates the resulting
proposal without another semantic review. Exact duplicate method/requirement values collapse while retaining their input references.
Legacy injected text runners still return complete plans. Unknown references, conflicting edits,
or an empty resulting plan fail before delivery. A malformed initial draft may receive one
structural repair before independent advice; advice permits at most one subsequent revision.

Usefulness review presents the frozen guidance and observed results once in an evidence inventory.
The independent reviewer investigates that inventory before receiving the evaluator decision for
comparison. Historical scores and delivered snapshots are not rewritten. Correction events record
component counts and edit kinds; review contract failures remain separate from semantic rejection.

Legacy offline review APIs retain snapshot references and strict evidence validation for historical
experiments. Production authorship uses `AuthorshipAdvice` instead; no issue IDs, approval votes,
blocking categories or inspected-source proofs are required from the advisory critic.

Identical method request strings are grouped with a lossless union of distinct requirements and
provenance. Groups remain separate if combining them exceeds the existing requirement schema bound.
Phase-only alignment exposes framing fields; restriction-conflict decisions are available when
explicit user or module restrictions are supplied.

Usefulness context includes the frozen task acceptance contract as baseline obligations, the
controller evaluation reason with its provenance, and recorded tool-outcome sequence and recovery
roles when available. Legacy missing metadata is labeled unavailable or unknown rather than
reconstructed from prose. An outcome sequence alone does not establish causal contribution.

Source assessment accepts multiple contribution records for the same exact URL and combines their
reasons and limitations into one canonical attribution. It preserves all distinct text and still
rejects unselected or unknown URLs. Existing field bounds remain in force; normalization never
truncates contributions or decides whether their claims are supported.

The advisory critic receives its own packet: the complete initial draft, request/policy improvement
goals once, and selected retained source passages with optional lookup for omitted text. It does not
receive the author's examples or drafting instructions. Sources were validated before authorship;
critique offers improvements rather than another source-validation gate. Author and critic role
instructions are separated from invocation data in production and retained as a complete string for
legacy injected runners. Corrections preserve the same full data and line-oriented author schema.

Planning and plan review send controller instructions as system content and invocation data
(requests, authoritative inputs, proposals and prior reviews) as user content. Corrections keep
the same boundary. Legacy injected text runners retain the complete combined prompt string.
Prompt fitting counts each part once, and integrity checks and truncation recovery retain their
existing behavior. This changes message structure rather than adding review rules or stages.

## Batched task relevance and reuse

Operation executors collect observations during seeding and tool execution. At initial dispatch and after every five new distinct eligible observation contents,
one matching decision ranks relevant lookup leads against the assigned objective, subjects,
phase, restrictions, and bounded observations. Embedding similarity retrieves candidates; it does
not rank the final leads. Shared application membership alone does not establish task relevance.
Automatic delivery uses the first relevant lead and remains an existing-document lookup only.

Identical observation content retains its artifact/tool-output aliases without another matching call.
The packet retains at most six observations of up to 2,000 characters each, preferring assigned-subject
evidence and newer observations. New content advances a persisted five-observation refresh interval; aliases do not.
Changes to objective, subjects, restrictions, phase or trigger definitions refresh immediately.
The interval and content hashes survive continuation. Empty results and exhausted matcher retries
consume the batch; they do not cause retries on every executor response. Older cached decisions are
reused for unchanged inputs and refreshed when inputs differ. Automatic document delivery retains its
existing task-level limit even as recommendations refresh.
Partial batches are not flushed at task completion. Explicit lookup remains available. Unchanged replay skips both matching
and embedding retrieval. Model failures remain unavailable decisions rather than applicability claims.
Low-level synchronous observation callers retain compatibility; operation binding enables dispatch batching.

Complete-document judgments are cached by operation, task, request, required capabilities, phase,
restrictions, module policy and submitted document content. With debug exports enabled, validated
judgments persist under the operation's techniques/selection_cache directory for continuation.
Missing or corrupt caches trigger normal review. Active lifecycle and phase checks still govern
delivery; a cache never supplies an execution receipt or reconstructs missing delivery snapshots.
Request origin and required capabilities are presented separately from optional authoring enrichment.
Explicit payload, control and procedure requirements remain requirements.

The hypothesis evaluator receives a comparison view for each current hypothesis, placing the proposed
mechanism, prerequisites, steps, positive outcomes, negative/control outcomes and evidence requirements
together. Publication IDs and hashes remain authoritative. Views add no observations or semantic
judgments. The existing evaluator reasons about outcome overlap and normal behavior under
test_discrimination, and uses the existing revision path. Conditional future tests do not require
completed exploitation. Technique usefulness remains separate from hypothesis quality.

Matching events expose batch flushes, unchanged cache hits, candidate/observation counts and selected
lead counts. Selection emits task-scoped cache hits. These events do not log observation text.
No configuration or database migration is required; automatic delivery remains opt-in.

See the [implementation and validation record](research/technique/batched-adoption-20261117/README.md).
Focused probes favor the new inputs, but the end-to-end pilot still failed correct classification;
general cost savings and useful adoption are not established.


The [execution follow-up](research/technique/comparison-effect-20261117/README.md) records the failed
format variants, corrected isolated harness, and optional-reference recovery fix. Its corrected
full-controller case completed with a supported accepted result and helpful feedback; broader
effectiveness and adoption remain unproven.

Hypothesis reviewers select inspection evidence through short IDs constrained by the final output
schema. Python resolves those IDs to exact task-local receipts before provenance validation.
The schema refresh includes inspection results added during review; canonical stored review records
continue to use artifact references.

Selection uses the original methodology request and explicit restrictions. Phase framing helps adapt a
method; optional authoring examples and checklists do not become additional selection obligations.
Explicitly requested examples, controls and deliverables remain required.

Hypothesis evaluator contract failures stay with evaluation. They are recorded separately from
actionable publication feedback and do not ask the executor to rewrite an unchanged publication.
Closing investigation still permits assessment correction using already inspected content and receipts.

New selection generations use a request-bound structured schema: requirement IDs come from the
supplied list, and unmet judgments require a nonempty missing-capability explanation. Covered and
conditional judgments require passage references. Python continues to validate complete requirement
coverage and citations. Stored reviews retain their existing format; selection cache fingerprints
include the output schema so old generation contracts cannot satisfy a changed schema.

Agent-facing technique rendering preserves authored procedures, sources, and revision identity while omitting lifecycle feedback and internal source-coverage commentary. Full diagnostic exports retain that history.

Generated revisions carry a controller-owned generation version, separate from Markdown schema
version. Only versions matching `TECHNIQUE_GENERATION_VERSION` are eligible for lookup or executor
replay. Unversioned revisions remain stored for historical review. Module-authored guidance follows
its existing lifecycle. Increment the constant for material authoring changes; replacements are
generated on demand rather than through a bulk rebuild.

### Module source retirement

Successful synchronization reconciles each loaded module against its current Markdown sources.
Removed module revisions become inactive and cease advertising triggers or serving as lookup examples.
Historical documents, exact delivery snapshots and feedback remain available for review. A missing
module directory is skipped; a failed scan does not retire that module's documents. Reintroducing a
source restores its selected revision, while preserving feedback-based deactivation and declared
inactive status. Synchronization reports a retired count separately from source additions and updates.

Startup and lookups reconcile each embedding index independently against repository lifecycle state,
even when another embedding configuration has already synchronized the shared document. Reconciliation
reads document-point payloads in batches of 100 revisions and repairs stale or missing `active`,
`current` and `generation_eligible` fields on all document and trigger points for each revision.
These repairs preserve vectors and phase-specific trigger metadata, preventing stale entries from
consuming retrieval limits. Missing document points rebuild that revision's vectors through normal
indexing. Existing collections are reused; no migration or forced re-embedding is needed.

The shared `pending_sync` flag tracks rendered document lifecycle metadata only. It clears after
those writes succeed and never gates index checks. Failed index or document writes propagate to the
caller and retry on the next reconciliation. Generated-document compatibility version 1 is unchanged.

### Identity requirements in structured outputs

The existing identity fields are unchanged. `comparison: none` means no cross-identity comparison,
not necessarily unauthenticated work. At the general credential-selection boundary, an empty role
list leaves the role unrestricted. In a proposed hypothesis, declare the future test's identity needs:
one role for an authenticated single-session test, one shared role for an account comparison, two
distinct roles for a role comparison, and the required roles for a tenant comparison. Missing future
sessions do not change those needs.

The schemas describe these meanings directly, including the distinction between generation-task
access and future-test access. Existing runtime validators still check cross-field consistency.
Native structured output alone does not encode every Python after-validator relationship.


Unchanged module sources preserve an eligible current generated successor, including its feedback
state. When restoring a source with no eligible current owner, synchronization supersedes any
incompatible owner in the same SQLite transaction before promoting the module revision. This keeps
the single-current-revision lineage constraint intact without deleting or editing historical uses.

Feedback receives the controller-bound current hypothesis publication and digest when available.
Earlier tool outputs remain historical context; they must not replace a missing current publication.
Usefulness concerns substantive methodological adaptation, not reproduction of tables or checklists.

Hypothesis identity declarations describe future test needs rather than the generation task's session.
`comparison=none` does not require a pair of authenticated identities; a single authenticated baseline
can use one declared role and separately scoped anonymous controls. In a hypothesis, an empty role
list requests no authenticated identity. Generic credential selection uses empty roles as unrestricted
selection only after authentication is requested. Missing credential readiness remains a future
prerequisite, and reviewers must not invent role labels absent from the declared role catalog.

### Task-aware automatic delivery

The batched lead matcher assesses task relevance using the assigned objective, subjects and recorded
observations. Existing-document selection then assesses the requested methodological capabilities;
it does not repeat whole-task applicability or require observed target prerequisites for guidance.
Unknown prerequisites remain conditional, and a guide may serve one part of a larger task. Automatic
delivery considers up to three ranked leads without starting research or authorship; explicit lookup
remains available when none fits. Recommendation context changes invalidate pending selections,
while delivered snapshots remain historical receipts. Task-specific context stays outside reusable-
document authoring and methodology selection.

Hypothesis semantic review receives the current publication, frozen inputs, saved inspections and
available identity roles separately from generation-task authentication settings and historical tool
summaries. Controller provenance checks and existing correction limits remain authoritative.

### Existing guidance before manual planning

Manual lookup first aligns the complete methodology request and checks existing eligible documents.
If one document covers its requested mechanisms and explicit deliverables, it returns a one-component
bundle without component planning or authorship. Unknown target prerequisites remain conditional.
A multi-procedure document can cover the request as a whole. Coverage misses use the normal planning
path; selection failures remain explicit errors. Both paths preserve exact delivery snapshots and
per-revision receipts. Automatic delivery and hypothesis review are unchanged.

Direct lookup passes a freshly aligned request through compatibility assessment, selection and
generation while preserving the original request in operation-local provenance. Planned bundle
components retain their own requests and inherit the parent alignment without repeating it or
duplicating alignment notes.

### Preservation and feedback attribution

Compatible phase framing, controls and examples are allowed clarifications, not prohibited additions.
Negative usefulness feedback requires evidence attributing the defect or effect to the guidance.
Worker deviations from correct guidance are recorded separately and do not independently lower its score.
Historical scores and delivered snapshots are preserved.

For scoped traversal verification, prefer marker fixtures when available. Conventional bounded, read-only
system-file probes are also valid unless explicit operation restrictions prohibit them. Establish content
identity and the application access boundary; a successful response alone does not prove a violation.

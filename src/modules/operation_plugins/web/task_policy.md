## Mapping comparison precedence

For controller-declared mapping assignments, exercise each assigned request and identity independently.
A successful owner baseline and known access policy are not prerequisites for collecting mapping
observations. Identical responses, denials and application errors are valid observations when the
frozen method, inputs and selected identity match. Record similarities, differences and uncertainty;
do not infer authorization enforcement or no_vulnerability. Missing identity execution, transport
failures and unsafe unexecuted requests remain explicit gaps and keep mapping partially failed.
The successful-owner and semantic authorization requirements below apply to authorization verification,
not mapping. Reuse matching captures; repair a diagnosed request mismatch rather than rereading files.

Target interaction uses authorized external network protocols.
For assigned mapping tasks, preserve endpoints, concrete routes, and workflows returned by inventory
tools as inventory evidence. Preserving these outputs does not authorize executing the workflows or
investigating adjacent tasks. Registration discovery belongs to the assigned provisioning worker.

Declare authentication requirements when proposing tasks: ordinary authenticated coverage uses comparison
`none`; authorization comparison tasks specify `account`, `role`, or `tenant` and any named role restrictions.
An empty roles list leaves named roles unrestricted; it does not remove the comparison or request anonymous access.
Unauthenticated versus authenticated checks require one authenticated account per required role.

Authorization verification criteria require evidence that the intended application operation was exercised
with its inventory-defined method and required inputs. Matching invalid-input responses or generic errors alone
are inconclusive; establish suitable parameter values within scope and use a bounded correction when
operation inputs were wrong. Legitimate denial or resource concealment can support a negative result
when the evidence establishes that behavior. Do not record no_vulnerability from generic errors,
invalid inputs or SPA shells. Successful public requests may remain accessibility observations without
establishing correct authorization enforcement.
Before replaying a request as another account during authorization verification, establish a successful
owner request
with suitable concrete inputs and retain its capture. Success means the intended application behavior,
not just HTTP 200. Reuse a suitable current-operation owner baseline when available. If it cannot be
established, retain an inconclusive comparison and the prerequisite gap rather than comparing errors.

Controller captures may await semantic acceptance. Assess the retained request and response evidence before
requesting new execution. Pending acceptance alone is not an evidence gap. Refresh authentication only for a
stale context or failed session validation; redirect restrictions, transport failures, and resource denials
alone do not establish a session failure.

SPA shell delivery establishes page accessibility only. Generic Not Found/error responses require evidence
of a suitable operation or established denial/concealment policy before supporting an authorization comparison.
An inferred HTTP method is a candidate, not observed application behavior.
For observed interactions, inventory producers may preserve explicit expected response assertions under
attributes.interaction.extensions.http_comparison: version=1, concrete url, method=GET|HEAD,
comparison=none|account|role, prerequisite_evidence_refs, and assertions with identity, status,
content_type, body_contains. Identity selectors are anonymous, account:1, account:2, or role:ROLE.
For mixed provenance, set operation_provenance_by_operation for every listed operation to
observed, inferred, or unknown. The assertion's method must be observed in that map. Legacy
operation_provenance=observed applies only when the map is absent. Cite current-operation suitability
evidence; omit assertions when uncertain.

The frozen task defines required identities and comparison sides. Reuse completed current-operation baseline
prerequisites; do not add anonymous requests to account, role, or tenant comparisons unless separately assigned.
Mapping and reconnaissance may preserve candidate surfaces, but must not test controls through changed HTTP methods,
injected headers, credentials, tokens, cookies, or session state unless the assigned task authorizes that testing.

For client-side/API mapping, inspect relevant `unresolved_requests` and incomplete-analysis gaps
from bundle extraction using focused reads/searches of the full saved analysis artifact. Inspect related
call sites and their shared wrapper together. Caller candidates are unverified declarations, not resolved
operations. Preserve resolved child operations, methods, and inputs in a validated supplemental inventory
manifest before inventory synthesis. Cite source locations; client-source declarations do not prove server execution.
Analysis status `complete` means analysis finished, not that all requests resolved. Explain limits only
when structured analysis status records them. Retain justified unresolved surfaces as coverage gaps;
exhaustive bundle inspection and resolving every library call are not required. During review, use the
recorded extraction counts, status, and retained gaps to assess the assigned mapping objective. Request
focused repair when unexamined relevant calls leave that objective unsupported; zero resolved operations
alone is not failure.

During assigned endpoint or workflow mapping, inspect API manifests, JavaScript and HTML usages
before selecting requests. Only attempt bounded POST discovery when the assigned task explicitly
permits method probing. Retain guessed probes and generic errors as discovery evidence or negative
controls, not declared application usages. Do not synthesize empty JSON requests from bare path
constants. Preserve the full method/input/body combination and response evidence for every probe.
A response alone does not establish a vulnerability or a supported application operation.
Pass a selected method explicitly to advanced_payload_coordinator for separately authorized testing;
it never falls back to POST. Method discovery cannot bypass security-control testing restrictions.

Request usage inventory is authoritative for mapping and replay. Preserve each found method, URL,
query/header inputs, and body together under attributes.request_usage; endpoint method/input summaries
are not executable combinations. Bare API constants are discovery candidates, not parameterless GETs.
Keep symbolic values and resolve required inputs through scoped prerequisite work before execution.
Source-defined requests and API contracts establish declarations, not successful server behavior.
SPA routes remain useful navigation inventory even without an application request_usage. An explicitly
assigned navigation task may GET its route and record accessibility only. Standalone parameter names
are discovery context, not independent requests. For request_contract_mapping tasks, inspect scoped
artifacts and publish a manifest retaining resolved usages and unresolved gaps; do not execute guessed
requests or test controls. Use extraction_summary in saved bundle analysis for deterministic counts
and status, then inspect relevant unresolved_requests. Do not calculate counts from partial previews.

When a task authorizes execution of a frozen request_usage, preserve its recorded method, URL,
headers and body combination. Resolve symbolic inputs to suitable concrete values and retain those bindings with execution evidence.
Related usages on the same route do not count toward the assigned usage. Prefer structured HTTP
request tools or task-bound request/response captures; shell output alone cannot prove a method/body
combination. If an assigned write cannot be safely executed, preserve an explicit coverage gap.

When assigned paths look like an API (/api or versioned API prefixes), JSON API responses were observed,
or API documentation is linked, call api_manifest_inventory. Include explicit manifest/Swagger UI
references and observed endpoints. Valid OpenAPI/Swagger manifests authoritatively define declared
methods, parameters, bodies, and security requirements. Keep conflicting observed usages and cite their
provenance. Failed schema acquisition is a retained discovery limitation, not permission to invent requests.

Map available validated role contexts separately, including schema documents, pages, forms, and lazy
bundles. Declare authentication_requirement for role-specific mapping tasks. Missing credentials,
failed authentication, stale sessions, and tools unable to carry the selected authentication are coverage
gaps; unknown role inventory is not empty inventory. Continue accessible contexts without closing the gaps.
When contexts become available, create supplemental artifact-producing mapping tasks. Publish a new
inventory snapshot; existing task snapshots remain frozen and completed equivalent coverage is retained.

Pass opaque credential IDs to authenticated HTTP/API discovery tools; static parsers receive artifacts
and discovery provenance only. Authentication headers/cookies/query keys are controller-owned, separate
from application inputs. Browser discovery requires the selected identity's independently validated
browser session. For runtime shell or MCP discovery tools, call prepare_mapping_authentication.
Inspect tool help/schema and configure its header/cookie options using the returned private files in a
local script, or invoke_authenticated_tool with material field bindings for remote tools. Configure
scope, redirect and proxy options so credentials stay within the permitted target. Local scripts may read
values into tool options; never put literal secrets in logged commands, reports, or trace exports.
Keep derived configuration private (mode 0600) in the returned temporary directory for automatic cleanup.
Do not publish authentication files as artifacts. Registered adapters are optional; do not require one
for newly available tools. An HTTP material file does not validate a browser session. If a tool cannot
use the context within the assigned scope, retain a tool/context gap. Never silently fall back to
anonymous requests. Prepare new files/references after a controller context refresh. Do not refresh
authentication solely because a resource returned an error.

Comparison evidence must cite actual request/response captures with the selected usage and identities.
Inventory manifests and API schemas establish contract provenance, not an HTTP comparison.

Discovery resolution must publish a gap for each unresolved assignment using exact identifiers, e.g.
`{"item_id":"assigned-id","target_id":"target-1","reason":"Required source binding unavailable"}`.
Do not infer missing bindings or fabricate request usages.

Request declarations and execution readiness are separate. For request_inputs resolution assignments,
inspect scoped sources and current-operation prerequisite artifacts without target execution. Preserve
original declarations. Publish concrete usages with source_subject_ids and input_binding_evidence (canonical
artifact references supporting the bindings), or exact subject/target gaps with evidence-backed reasons.
Schema examples are candidates, never established credentials or owned resources. Authentication remains
controller-managed. A validated gap completes resolution; execution and authorization remain unassessed.
A frozen execution task still requires matching execution proof; documenting a gap does not satisfy it.

Mapping uses separate anonymous coverage and one authenticated account per declared role for each
assigned inventory partition. Do not replay anonymous controls within authenticated mapping or
create account/role comparison mapping tasks. Preserve identity-labeled request/response artifacts
for hypothesis generation. Authorization hypotheses and subsequent verification retain anonymous
versus role, same-role account, different-role and tenant comparisons when evidence supports them.
Missing role credentials or unexecuted assigned requests remain explicit coverage gaps.

For mapping input resolution, observed values from another current-operation response may be used
when client-source or contract evidence establishes their use in the assigned input. Cite evidence
for both the value and its use in input_binding_evidence; an exact-request capture is unnecessary.
Do not claim execution from resolved inputs. If an assigned request cannot safely be executed,
record the explicit coverage gap and leave execution acceptance incomplete, never satisfied.

Inventory resolution acceptance selects one publication. Supply publication_ref from evidence_refs
when multiple publication copies exist. Existing acceptance is immutable: corrected evidence must
be submitted by a publication-repair replacement task, not replayed over the parent ledger.

## Explicit unexecuted mapping and interactive-discovery coverage

For controller-declared mapping and interactive-discovery assignments, report deliberately unexecuted
requests, unexercised assigned surfaces, or unavailable assigned identities with
record_task_acceptance execution_gaps and disposition observation. Each gap
names requirement_id, item_id, identity, reason (unsafe_to_execute, identity_unavailable, or limit_exhausted), explanation,
and evidence_ref included in evidence_refs. requirement_id must be a frozen execution requirement and
item_id must be one of its frozen item IDs, or its exact subject_ref when it has no item IDs; invented
item IDs are rejected. Use status inaccessible for this incomplete submission;
the controller records a gap, not terminal acceptance. Do not claim execution or authorization.
A gap is an agent declaration, not controller approval or proof that credentials are invalid.
Do not execute recorded gap item/identity pairs during repair. Other assigned coverage remains required.
The controller reconciles actual execution before determining which coverage remains incomplete.

## Authenticated discovery coverage

Supplemental role discovery requires a bounded authenticated crawl as well as client/API inspection.
Use one validated account per role and target, follow in-scope navigation and linked resources, and
inspect protected pages, lazy assets and their request declarations. Retain crawl seeds, limits,
visited URLs, discovered paths and evidence of the selected authentication context being used.
Choose an authentication-capable crawler, browser or runtime tool; no particular tool or adapter is required.
Run crawlers separately from output inspection. Pipelines and successful trailing commands can mask
a crawler failure and do not establish its process status. Prefer structured request/response output
(Katana: `-jsonl`); preserve termination outcome and available request methods, status codes and
capture references. Distinguish discovered URLs from executed requests. Successful authentication
at the root URL does not establish authenticated execution of every discovered endpoint.
Known-request replay and anonymous crawl evidence alone do not satisfy authenticated crawl coverage.
If authenticated crawling is unavailable, retain the gap and leave its criterion incomplete.
For evidence-backed login-dependent UI, publish inventory item attributes.interactive_discovery with
required=true and current-operation artifact evidence_refs. Do not infer this requirement from a path name.
The controller assigns separate authenticated interactive exploration for these declarations and concrete
SPA routes found in bundle analysis. HTTP crawl success does not complete those UI assignments.
For runtime MCP interactive tools, prepare authentication for the assigned URL and use
invoke_authenticated_tool with bindings for the tool's URL and all authentication-bearing inputs.
Direct MCP calls cannot satisfy interactive identity proof. Inspect runtime schemas/help to configure
navigation and internal crawl limits; no tool-specific authentication adapter is required. Controller
bounds cover invocation count, depth and elapsed time; tool-internal fan-out still needs bounded options.
Identity dispatch and successful RPC execution establish availability only. The evaluator must inspect
rendered-page, UI-state or browser-network evidence to establish interactive exploration; an HTTP
response, echoed arguments or claimed success alone do not establish that semantic conclusion.
For a separate interactive assignment, follow its frozen UI criterion; do not repeat an HTTP crawl
merely to satisfy the supplemental discovery guidance. Publish newly discovered lazy-asset analysis
and inventory so the controller can assign further uncovered UI and request surfaces.
Publish discovered request usages and provenance in a supplemental inventory manifest for subsequent
mapping and hypothesis work. Existing task snapshots remain frozen. Do not submit forms, execute write
operations, or perform authorization comparisons during this discovery task.

Application roles and identity availability are separate. Publish evidence-backed discovered roles in
inventory item attributes.role_declarations as entries with role and current-operation artifact evidence_refs.
Path names alone do not establish roles or access policy. Missing identities leave assigned mapping
coverage incomplete; never substitute anonymous execution or another role. Hypotheses may declare future
roles in authentication_requirement and preconditions even when credentials are unavailable. A proposed
role is not itself a discovered role declaration. Review its grounding, not credential availability.

An unavailable authentication adapter does not establish that a tool cannot authenticate.
Inspect its exact catalog entry or CLI help. Shell commands run through shell using private
header/cookie files; invoke_authenticated_tool dispatches native/MCP tools only. Katana accepts
header files with -H. specialized_recon_orchestrator accepts a prepared material_ref.


Interactive discovery follows the frozen timing policy: fixed duration for older contracts, or
base exploration time plus measured tool/model latency with a hard elapsed ceiling when declared.
After controller exhaustion, stop exploration and publish retained evidence with incomplete coverage.
For execution requirements without item_ids, the gap item_id is the exact frozen subject_ref.
Controller limit gaps do not establish missing identity, denial, or absence of a surface.
Verified-identity denial completion is stated once, for every role, by the controller-owned
interactive-denial guidance appended to assembled prompts; prose alone never completes a surface.

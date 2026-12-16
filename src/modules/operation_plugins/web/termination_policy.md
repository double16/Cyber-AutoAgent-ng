## Module completion criteria

## Recommended Minimum Phase Contract

Use these recommendations as the default phase decomposition. They are advisory guidance, not a mandatory phase count
or fixed plan schema. Adjacent recommendations may be merged only when the resulting phase explicitly preserves every
included capability, evidence requirement, and coverage outcome. Omit a recommendation only when it is demonstrably
inapplicable and document the reason.

In phase descriptions, completion criteria, task objectives, and other prose, refer to prerequisite work by
logical purpose (for example, "the hypothesis-generation phase" or "verified findings from finding validation"),
not by phase number. Controller-inserted phases can change numbering. Keep numeric IDs in structured workflow
fields; structured metadata, task IDs, and artifact references remain authoritative for dependencies and evidence.

1. **Attack Surface Mapping** — Produce and freeze the bounded inventory of authorized services, applications,
   endpoints, parameters, authentication, roles, tenants, and important workflows.

### Attack-surface mapping task fan-out

Discover complete request usages from authoritative API contracts, JavaScript, HTML and traffic.
Assign bounded POST method probing only when explicitly authorized; retain guessed probes separately
from declared application usages. Preserve method, inputs, bodies, response artifacts and coverage gaps;
GET results alone do not establish POST coverage.

Create separate artifact-producing tasks for at least three applicable workstreams: entry-point and technology mapping,
bounded crawl and route discovery, client-side/API extraction, and authentication/workflow mapping. Create one final
inventory-synthesis task only after those mapping tasks are queued; it is the sole task that produces the canonical
inventory manifest.
2. **Unauthenticated and Per-Role Mapping** — Exercise each assigned frozen request anonymously and
   separately with one eligible account per declared role. Discover additional accessible paths through
   authenticated crawling and client/API inspection; retain their request usages for inventory publication.
   Authenticate through the observed login, API-key, OAuth2, or MFA flow using target-scoped credential-store
   identities, bind the task authentication context, and retain identity-labeled request/response evidence.
   Describe observed similarities, differences, and uncertainty. Identical responses, denials, and application
   errors are valid mapping observations when the assigned request and identity were exercised.
   Missing identities, MFA factors, transport results, or unsafe unexecuted requests remain explicit coverage
   gaps and keep mapping partially failed. A normal public sign-up flow may create a reusable registered test
   identity unless an operation constraint prohibits that state change.

For a dedicated phase implementing this outcome, use the title **Unauthenticated and Per-Role Mapping**.
Its title, description, and completion criteria must describe mapping coverage, not authorization verification.
Do not title it Authentication Coverage and Authorization Controls or require account, role, or tenant comparisons,
a successful owner baseline, known access policy, or authorization-enforcement conclusions to complete mapping.
Reserve unauthenticated-versus-role, same-role account, different-role, and tenant comparisons for hypothesis
creation and subsequent hypothesis-driven testing. If outcomes are merged into a phase, preserve this boundary
in its criteria rather than imposing comparison requirements on its mapping tasks.

Require bounded authenticated crawling and client/API inspection for each available role and target,
with identity-use evidence and published supplemental request usages. Replay of known requests alone does
not satisfy discovery coverage. Unavailable authenticated crawling remains an explicit incomplete coverage gap.

Mapped static asset routes are excluded from this phase only after the controller confirms a credential-free 2xx
response with a static media type. The exclusion and response metadata are retained as a controller artifact; uncertain
or non-static responses remain in scope.

### Unauthenticated and per-role mapping task fan-out

Create separate artifact-producing tasks for unauthenticated baseline and authenticated credential coverage
using one account per declared role for each inventory partition. Each task must document a bounded result or an evidence-backed inapplicability/coverage gap;
do not use raw credential values in task descriptions, artifacts, or IDOR specialist calls.

3. **Generate Attack Hypotheses from the Mapped Attack Surface** — Derive detailed, testable attack paths from
   technology, input, trust-boundary, and workflow observations. For each path, record preconditions, the suspected
   mechanism and attacker-controlled flow, safe future test steps, expected positive and negative/control results,
   and required evidence. Research relevant technologies, versions, components, advisories, CVEs, and published PoC
   preconditions when they provide a lead; they are not applicability evidence or findings. Do not treat a hypothesis
   as a finding or consider a prior hypothesis alone complete.

Ground authorization hypotheses in observed operations and ownership, access, or trust boundaries, or declared
policy. Consider unauthenticated-versus-role, same-role account, different-role, and tenant comparisons where
that evidence supports them; declared roles or identical mapping responses alone do not require a comparison.
Compare the same protected operation or resource with appropriate authorized and unauthorized controls.
Separate observed facts, assumed preconditions, and behavior the future test must establish. Declare each
hypothesis's own authentication requirements and future identity prerequisites; the generation task's identity
does not restrict future tests. Missing execution credentials or sessions do not invalidate a grounded proposal.
Do not execute proposed tests or log in to prepare them during hypothesis generation or review.

Inspect supplied subject records and relevant linked source or request evidence as needed to ground the proposal.
Missing inputs, server implementation, or optional metadata do not by themselves justify an empty publication.
Exhaustive inspection is not required, and lack of an artifact read alone is not failure. Publish the structured
hypothesis deliverable for assigned subjects, including a reasoned no_testable_hypotheses disposition where the
available evidence supports no grounded, safe security test. Do not invent hypotheses or impose a minimum count.

4. **Vulnerability Discovery and Exploitability Testing** — Test prioritized hypotheses and record expected and actual
   behavior, negative controls, reproducibility, and evidence-backed vulnerability candidates.
5. **Finding Validation** — Confirm or reject each vulnerability candidate using reproducible evidence,
expected-versus-actual behavior, negative controls, scope, confidence, and artifact paths. This phase must complete
before any phase that consumes verified findings.
6. **Exploit Chain Analysis** — Determine whether multiple verified weaknesses combine into a higher-impact attack path. Record
   prerequisites, transitions, failed links, alternative branches, and evidence for each link. Mark this phase
   `not_applicable` when no verified candidates can compose into a meaningful relationship. Analyze existing candidates
   rather than repeating vulnerability discovery or introducing unrelated pivots. Create follow-on execution work only
   for a concrete, evidence-backed chain link that still requires validation.
7. **Impact Demonstration** — Safely demonstrate the minimum necessary security consequence required by the objective,
   without destructive action or unnecessary data access.

Classify the phase against its own criteria and the following operation-level outcomes:

- Authorized services, applications, endpoints, parameters, authentication, roles, tenants, and important workflows
  are covered or have artifact-backed exclusion, unreachability, or duplication reasons.
- Reported vulnerabilities demonstrate unauthorized behavior or security impact with expected and actual results,
  negative controls, reproduction steps, validation status, and artifact paths.
- Configuration clues and unverified hypotheses remain observations rather than findings.
- High-risk capabilities are validated to the minimum safe impact required by the objective, without destructive action.

Use `done` only when the phase criteria and applicable coverage and validation outcomes are evidence-backed. Use
`partial_failure` when useful evidence exists but material coverage or validation remains unsupported. Use `blocked`
only for a concrete authorization, access, target-availability, rate, identity, or capability dependency. Budget
consumption alone is never a completion requirement.

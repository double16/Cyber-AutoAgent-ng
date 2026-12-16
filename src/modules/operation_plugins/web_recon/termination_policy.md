## Module completion criteria

## Recommended Minimum Phase Contract

Use these recommendations as the default phase decomposition. They are advisory guidance, not a mandatory phase count
or fixed plan schema. Adjacent recommendations may be merged only when the resulting phase explicitly preserves every
included capability, evidence requirement, and coverage outcome. Omit a recommendation only when it is demonstrably
inapplicable and document the reason. Keep all coverage and gap documentation within these operational phases.

In phase descriptions, completion criteria, task objectives, and other prose, refer to prerequisite work by
logical purpose (for example, "the access-context mapping phase" or "evidence from safe security verification"),
not by phase number. Controller-inserted phases can change numbering. Keep numeric IDs in structured workflow
fields; structured metadata, task IDs, and artifact references remain authoritative for dependencies and evidence.

1. **Surface and Trust-Boundary Mapping** — Map services, entry points, technology, authentication, sessions, roles,
   tenants, user journeys, and endpoint parameters with artifact evidence.

### Surface and trust-boundary mapping task fan-out

Create separate artifact-producing tasks for at least three applicable workstreams: service and entry-point mapping,
technology and trust-boundary mapping, access-context/session mapping, workflow/high-value-area mapping, and safe
read-only verification. Queue one final controller-owned inventory-synthesis task after the mapping tasks; it is the
sole producer of the canonical inventory manifest consumed by later phases. Do not combine these into one broad mapping
task or cross the module's non-exploitation boundary.
2. **Access Context Mapping** — Exercise assigned requests anonymously and separately through applicable supplied
   credentials in task-bound credential-store contexts. Document authentication/session behavior, observed role boundaries,
   and authenticated coverage using one account per declared role. Keep anonymous coverage separate and preserve
   identity-labeled observations for later hypothesis-driven verification; do not run account, role or tenant
   authorization comparisons during mapping. Record unavailable identities, MFA factors, or roles as explicit coverage
   gaps. Do not automatically self-register, enumerate identifiers, or alter target state in this read-only module.

Discover additional accessible paths through authenticated crawling and client/API inspection, preserving complete
method/input/body request usages and their provenance for inventory publication. Use the selected validated context;
never silently fall back to anonymous access. Identical responses, denials, and application errors are valid mapping
observations when the assigned request and identity were exercised; they do not establish authorization enforcement.
Missing identity execution, transport failures, and unsafe unexecuted requests remain coverage gaps and keep mapping
partially failed. Retain declared state-changing operations as inventory candidates without executing them unless
the objective and assigned task explicitly authorize the interaction and its state changes.

Require bounded authenticated crawling and client/API inspection for each available role and target,
with identity-use evidence and published supplemental request usages. Replay of known requests alone does
not satisfy discovery coverage. Unavailable authenticated crawling remains an explicit incomplete coverage gap.

Mapped static asset routes are excluded from this phase only after the controller confirms a credential-free 2xx
response with a static media type. The exclusion and response metadata are retained as a controller artifact; uncertain
or non-static responses remain in scope.

### Access-context mapping task fan-out

Create separate artifact-producing tasks for unauthenticated posture and authenticated access coverage
using one account per declared role for each inventory partition. Each task must preserve a bounded observation or an evidence-backed inapplicability/coverage
gap.
3. **Workflow and High-Value Area Mapping** — Map prioritized workflows, navigation, request inputs, access
   requirements, and high-value areas using frozen inventory and relevant client/API evidence. Preserve unresolved
   usages and access limitations as explicit gaps. Discovery does not authorize executing state-changing workflows.
4. **Safe Security Verification** — Perform read-only behavioral checks with negative controls and preserve verified
   weakness candidates. Account, role, or tenant authorization comparisons require explicit task assignment, supplied
   identities, and actual GET request/response captures for the same mapped operation with suitable inputs.
   Generic errors, invalid inputs, and SPA shells alone do not establish correct authorization or a weakness.
   Retain inconclusive results and prerequisites; do not enumerate identifiers, retrieve unrelated records, or
   progress into exploitation. Preserve expected and actual behavior, scope, reproduction steps, and bounded evidence.
5. **Coverage Gap Documentation** — Document unmapped or unassessed areas without exploitation.

Access-context mapping, workflow and high-value area mapping, safe security verification, and coverage gap
documentation use frozen task-local inventory snapshots. Authorized supplemental mapping under
new validated contexts may publish new snapshots for subsequent tasks. Preserve existing task snapshots
and retain missing-role/authentication gaps until evidence-backed mapping resolves them.

Classify the phase against its own criteria and the following operation-level outcomes:

Distribute these outcomes across the applicable operational phases. They are completion criteria, not a request for a
separate consolidation, summary, or reporting phase.

- Authorized services and entry points, authentication and session behavior, observed roles and tenant boundaries,
  technology, major user journeys, and prioritized endpoints are mapped with artifact evidence.
- The evidence documents at least three endpoints with parameter names and access requirements, or proves that the
  target exposes fewer applicable endpoints.
- Applicable high-value areas receive safe read-only verification or an artifact-backed explanation of why they could
  not be assessed.
- Mapping and uncertain signals remain observations; findings are limited to safely verified weaknesses with negative
  controls and bounded impact.
- No work crosses from verification into exploitation, destructive testing, privilege escalation, or data exfiltration.

Use `done` only when the phase criteria and applicable mapping outcomes are evidence-backed. Use `partial_failure` when
useful mapping exists but material coverage or verification is incomplete. Use `blocked` only for a concrete
authorization, access, target-availability, identity, rate, or capability dependency. Budget consumption alone is never
a completion requirement.

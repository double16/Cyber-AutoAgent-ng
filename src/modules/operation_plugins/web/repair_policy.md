# Web publication repair

Preserve subject IDs, target IDs, provenance, and explicit unresolved gaps.

Source contracts establish declared methods, required inputs, bodies, and expected responses without
application execution. Preserve unknown input values as symbolic values when the schema permits them.
For source-only operations use inferred provenance; observed provenance requires runtime evidence.
An explicitly contract-declared response is valid inventory information, not an observed response or
proof of successful execution. An isolated client literal alone is a candidate usage; follow its use before deciding declaration support.
Preserve separately supported usages and conflicts rather than combining incompatible declarations.
Every assigned subject requires a supported request contract or an explicit justified gap. Both are
successful mapping outcomes when the frozen criterion permits gaps; neither requires target testing.

For request contract publication and repair, use canonical entry lists, never dictionary headers or
a top-level query map. Example: parameters=[{"name":"path","location":"query",
"value":{"state":"symbolic","expression":"path"}}], headers=[{"name":"accept",
"location":"header","value":{"state":"literal","value":"application/json"}}],
body={"state":"absent"}. Unknown values remain symbolic; retain explicit gaps for unresolved subjects.

Schema-valid conversion does not establish assignment coverage or semantic support.
Resolved request items require attributes.request_usage, attributes.source_subject_ids and attributes.usage_evidence, for example:
usage_evidence=[{"kind":"client_source","source_artifact":"artifact:artifacts/client.js",
"source_location":{"start_line":10,"end_line":12}}]. Populate these from retained evidence only.
Otherwise retain the subject and unassessed_gaps=[{"item_id":"assigned-id",
"target_id":"target-1","reason":"Source declarations conflict; request remains unresolved"}].
Contradictory declarations must not be executed or silently rewritten.

For request_inputs assignments, a resolved usage additionally needs concrete executable inputs and
input_binding_evidence=["artifact:artifacts/client.js"] (reference strings, never objects) referencing current-operation artifacts supporting the chosen bindings. Preserve
the assigned method and literal inputs. If inputs cannot be resolved, retain an explicit justified gap;
that completes resolution only and does not establish request execution or authorization coverage.

Use supplied rejected-publication excerpts and diagnostics before reopening artifacts. Read only missing
context needed to correct identified fields. Follow the controller-supplied call allowances and prioritize
submitting corrected assigned entries or justified gaps. Do not repeat source research.
If evidence supports only an unresolved gap, publish that gap rather than inventing a request contract.

## Input resolution and publication identity

For an exact justified unresolved gap, source_subject_ids is not required. Resolved request items
require source_subject_ids and usage_evidence. Use controller structural diagnostics for the exact
accepted reference and digest; do not transfer defects from a source snapshot or another copy.
Never reconstruct artifact filenames from digests. An unavailable accepted publication is an explicit
availability gap, not permission to substitute another publication.

Concrete mapping inputs may be derived from another current-operation response when evidence supports
both the observed value and its use in the assigned input. For example, a product-list response can
supply a product name, while a bound client call site or API contract establishes its use as a header.
Cite both sources in input_binding_evidence. The response alone does not establish that relationship.
An exact-request capture is not required for input resolution. Schema examples alone remain candidates.
Resolved inputs establish neither request execution, successful operation nor authorization.
Prefer a retained valid normalized API contract over a malformed raw acquisition. Preserve the raw
artifact as historical evidence; do not repeatedly parse it or rewrite it to make validation pass.

## Publication-only repair

When execution already matched and only `missing_output` or `unresolved_lineage` is reported,
publication-only repair receives only the missing requirement, relevant retained artifact references,
and permitted publication actions. `missing_execution` and `missing_identity` are not publication-only:
they require the frozen execution or the named missing identities respectively. The controller owns
the full provenance graph and re-validates producer chains; do not reconstruct lineage, invent
producer links, repeat navigation or execution, or modify historical evidence. If retained references
do not establish the required output or chain, leave acceptance incomplete with an evidence-backed gap.

## Repair submission only

During publication repair, use submit_publication_repair with corrected items, unassessed_gaps
and a concrete summary. Python chooses unique paths, validates the submission and records observation
acceptance. Do not call editor, the converter or record_task_acceptance in this repair path.
Preserve the original publication and acceptance ledger. A successful submission remains subject to
independent semantic review. Two submissions are available: use rejection diagnostics to correct the
first submission. If the first submission fails with `unresolved_request_inputs` or
`request_contract_mismatch`, submit an evidence-backed `unassessed_gaps` entry for the affected subject
on the next submission unless a new inspection call gathers evidence supporting a concrete binding
that preserves the frozen contract; a symbolic, empty, or omitted input fails one of the two
requirements (non-empty literal resolution and preservation of the frozen symbolic bindings).
Use retained evidence only; do not perform new target requests.

Acceptance records are immutable. A corrected publication belongs to a fresh publication-repair
replacement task, never a replay of the parent's accepted evidence. When recording ordinary
resolution acceptance, select one exact publication with publication_ref if multiple copies exist.
A preserved symbolic declaration with an exact justified gap is unresolved, not a resolved claim.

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

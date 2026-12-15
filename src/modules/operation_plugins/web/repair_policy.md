# Web publication repair

Preserve subject IDs, target IDs, provenance, and explicit unresolved gaps.

Source contracts establish declared methods, required inputs, bodies, and expected responses without
application execution. Preserve unknown input values as symbolic values when the schema permits them.
For source-only operations use inferred provenance; observed provenance requires runtime evidence.
An explicitly contract-declared response is valid inventory information, not an observed response or
proof of successful execution. A client literal alone is a candidate usage, not a proven transport call.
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

## Repair submission only

During publication repair, use submit_publication_repair with corrected items, unassessed_gaps
and a concrete summary. Python chooses unique paths, validates the submission and records observation
acceptance. Do not call editor, the converter or record_task_acceptance in this repair path.
Preserve the original publication and acceptance ledger. A successful submission remains subject to
independent semantic review. Two submissions are available: use rejection diagnostics to correct the
first submission. Use retained evidence only; do not perform new target requests.

# Phoenix Workflows

Playbooks for moving from a broad symptom to a concrete root-cause hypothesis in
Phoenix. These assume the MCP server is connected (see `setup.md`); every MCP step
has a REST fallback via `GET` against `{PHOENIX_ENDPOINT}`.

## "Which project are the traces in?"

The app stamps traces with the shared `openinference.project.name` resource attribute
(default `cyber-autoagent`, from `PHOENIX_PROJECT_NAME`).

```
search(query="list projects")
# or REST: GET /v1/projects?limit=10
```

Note the project name/ID — it is the `{project_identifier}` in every query below.

## "What happened in this operation?"

The app stamps `session.id` = the operation ID on its spans, so a session filter maps
one-to-one to an operation.

```
search(query="traces for this operation")
```

confirm the operation via REST:

```bash
curl -fsS \
  -H "Authorization: Bearer ${PHOENIX_API_KEY}" \
  "{PHOENIX_ENDPOINT}/v1/projects/{project_identifier}/traces?session_identifier={operation_id}"
```

Each returned trace summary carries `id`, `trace_id`, `start_time`, `end_time`, and
token counts. To inspect spans for the chosen trace:

```bash
# All spans for the chosen trace (same shape as list-spans; returns full detail)
curl -fsS \
  -H "Authorization: Bearer ${PHOENIX_API_KEY}" \
  "{PHOENIX_ENDPOINT}/v1/projects/{project_identifier}/spans?trace_id={trace_id}&limit=100"

# A single span by Global ID or OTel span_id (same shape as list-spans)
curl -fsS \
  -H "Authorization: Bearer ${PHOENIX_API_KEY}" \
  "{PHOENIX_ENDPOINT}/v1/spans/{span_identifier}"
```

Verify the `session_identifier` filter against a live trace — if it returns nothing,
the operation may have been started before the session attribute was stamped, or the
filter may not match; fall back to `sort=start_time&order=desc` and inspect by
`trace_id`. `include_spans=true` on the list endpoint adds full span details inline but inflates
the response and latency — prefer the spans endpoint filtered by `trace_id` instead.

## "Why is it slow?"

```bash
curl -fsS \
  -H "Authorization: Bearer ${PHOENIX_API_KEY}" \
  "{PHOENIX_ENDPOINT}/v1/projects/{project_identifier}/traces?sort=latency_ms&order=desc&limit=10"
```

Then look at the slow trace's spans:

```bash
curl -fsS \
  -H "Authorization: Bearer ${PHOENIX_API_KEY}" \
  "{PHOENIX_ENDPOINT}/v1/projects/{project_identifier}/spans?trace_id={trace_id}&sort=latency_ms&order=desc&limit=10"
```

Check token counts on the trace (`token_count_prompt`, `token_count_completion`,
`token_count_total`) and per-span `latency_ms` / `status_code`. A trace whose latency
comes from one high-latency LLM span points at the model, not the harness.

## "Where are the errors?"

```bash
curl -fsS \
  -H "Authorization: Bearer ${PHOENIX_API_KEY}" \
  "{PHOENIX_ENDPOINT}/v1/projects/{project_identifier}/traces?filter=error_count%20%3E%200&sort=start_time&order=desc&limit=10"

# and drill into errored spans for the chosen trace
curl -fsS \
  -H "Authorization: Bearer ${PHOENIX_API_KEY}" \
  "{PHOENIX_ENDPOINT}/v1/projects/{project_identifier}/spans?trace_id={trace_id}&status_code=ERROR&sort=start_time&order=asc"
```

Inspect span attributes and events (e.g. `exception.*`) for the concrete failure
mode; `status_message` is available for the short error text.

## "What qualities does this agent produce?" (evaluation data)

Phoenix also stores the datasets and experiments used for evaluation and scoring.

```
search(query="list datasets")
search(query="list experiments")
```

Discover the exact dataset/experiment operations with `search` / `list_tools`, then call
them via `get_schema` → `execute` (or the REST equivalents under `/v1/datasets` and
`/v1/experiments`; the tool reference covers the traces and spans endpoints). Judge
dataset item scores as evidence, never as ground truth.

## "Which skills can I load?" (optional)

The server serves Phoenix's own skills, matching its version. Use them for Phoenix-domain
work instead of inventing Phoenix semantics:

```
load_skill   # the server instructions list each available skill, its description, and its skill:// location
```

Server instructions list each skill with its description and `skill://<name>/...`
location. Use `load_skill_reference` to load reference files from a skill already loaded.

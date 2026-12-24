# Phoenix Tool Reference

Exact parameter names, filters, pagination, and response shapes for the Phoenix MCP server and
REST fallback. Keep findings anchored to the exact IDs/filters used.

## MCP — code-mode tools

| Tool | Purpose |
|------|---------|
| `search` | Find available operations by query, ranked by relevance. First stop for "which operation does this?" |
| `tags` | Browse operations by category (projects, spans, datasets, experiments, …) |
| `list_tools` | List the full operation catalog (what this build exposes) |
| `get_schema` | Fetch parameter schemas for specific operations before calling them |
| `execute` | Run Python that chains operations with `await call_tool(name, params)`; the only tool that accepts code |
| `load_skill` | Load a Phoenix skill's instructions before working in its domain |
| `load_skill_reference` | Load a reference file from a skill already loaded with `load_skill` |

`execute` runs Python in Monty (Pydantic's sandboxed interpreter — no filesystem, network, or
third-party imports; blocks `subprocess`, `socket`, `importlib`). Per run it is capped at 30 s of
code, 100 MB, 50 operation calls, and 5 minutes end to end. On a server started with
`PHOENIX_ENABLE_MCP_CODE_MODE=false`, `execute` is removed and each operation is exposed as its own
tool instead — use the per-operation tools or the REST fallback in that case.

## MCP — query surfaces

| Tool | Purpose |
|------|---------|
| `describeSqlSchema` | Describe the read-only analytics SQL tables/views before a query |
| `executeSql` | Run one read-only analytics SQL statement |
| `describeGraphqlSchema` | Describe the read-only GraphQL schema |
| `executeGraphqlQuery` | Run one read-only GraphQL query (reaching data the REST API does not expose) |
| `executeGraphqlMutation` | Run one GraphQL mutation — **only on read-write deployments; never for diagnostic work** |

## REST — projects

```
GET /v1/projects?limit=10&cursor={cursor}
```

Response: `{"data": [...], "next_cursor": null|"..."}` — the project has `id`,
`name`, `created_at`, ... and is the `{project_identifier}` for every other call.

## REST — traces

```
GET /v1/projects/{project_identifier}/traces
```

| Parameter | Type | Description |
|-----------|------|-------------|
| `session_identifier` | string or array | Filter by one or more `session_id` strings (or session GlobalIDs) — the operation ID |
| `start_time` / `end_time` | ISO 8601 | Inclusive/exclusive bounds on trace start time |
| `sort` | string | `start_time` (default) or `latency_ms` |
| `order` | string | `asc` or `desc` (default `desc`) |
| `limit` | int | 1–1000, default 100 |
| `cursor` | string | Pagination cursor from a previous response |
| `include_spans` | bool | Add full span details inline — inflates response and latency; prefer the spans endpoint |
| `filter` | string | Trace filter expression, e.g. `error_count > 0` (combines with other filters by AND) |

Deprecated: `error`, `min_latency_ms`, `max_latency_ms` — use `filter=error_count > 0` /
`filter=latency_ms >= N` instead.

Response (each trace): `id`, `trace_id`, `project_id`, `start_time`, `end_time`,
`token_count_prompt`, `token_count_completion`, `token_count_total`, `spans` (`null` unless
`include_spans=true`).

## REST — spans

```
GET /v1/projects/{project_identifier}/spans
```

| Parameter | Type | Description |
|-----------|------|-------------|
| `trace_id` | string or array | Filter by one or more trace IDs |
| `span_id` | string or array | Filter by one or more span IDs |
| `parent_id` | string | Filter by parent span ID; `null` for root spans only |
| `name` | string or array | Filter by span name(s) |
| `span_kind` | string or array | `LLM`, `CHAIN`, `TOOL`, `RETRIEVER`, `EMBEDDING`, `AGENT`, `RERANKER`, `GUARDRAIL`, `EVALUATOR`, `DECISION`, `UNKNOWN` |
| `status_code` | string or array | `OK`, `ERROR`, `UNSET` |
| `attribute` | string | Repeat param for `key:value` filters (dot-path key; JSON-parsed value; `k:"12345"` to match a numeric-looking string) |
| `sort` | string | `id` (insertion order), `start_time`, `end_time`, `latency_ms`, `name`, `cumulative_llm_token_count_total`, `status_code` |
| `order` | string | `asc` or `desc` (default `desc`) |
| `limit` | int | 1–1000, default 100 |
| `cursor` | string | Pagination cursor from a previous response |
| `start_time` / `end_time` | ISO 8601 | Inclusive/exclusive bounds |

Response (each span): `id` (Global ID), `name`, `context` (`{trace_id, span_id}`),
`span_kind`, `parent_id`, `start_time`, `end_time`, `status_code`, `status_message`,
`attributes`, `events` (`{name, timestamp, attributes}`).

## REST — single span

```
GET /v1/spans/{span_identifier}
```

`span_identifier` is either a Global ID or an OpenTelemetry span_id. Returns the same span shape
as the list endpoint, in `{"data": {...}}`.

## Optional CLI alternative

`px` (the Phoenix CLI) can also run the same queries: `px trace list --limit 1`,
`px trace get <trace-id>`, etc. Prefer the MCP tools or REST for reproducible findings;
use the CLI in scripts or CI where it is installed.

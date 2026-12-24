---
name: phoenix
version: 22.3.0
description: Investigate AI traces, spans, latency, sessions, projects, datasets, and experiments through Arize Phoenix (MCP server or REST API). Use when the request names Phoenix or Arize Phoenix.
metadata:
  short-description: Arize Phoenix observability via MCP
  compatibility: claude-code, codex-cli, pi-agent, opencode-agent
---

# Phoenix

Use Phoenix evidence to move from a broad symptom to the relevant trace, span,
session, or experiment. Start with the narrowest read-only query that can locate
the event, then inspect its concrete inputs, outputs, timing, and errors.

**Triggers:** phoenix, arize phoenix, traces, spans, latency, sessions, datasets, experiments, debugging AI agents

## Route the task

- For trace inspection, latency analysis, session reconstruction, exception triage, or dataset/experiment review, read
  [diagnostic and management workflows](references/workflows.md).
- For installation, credentials, connection failures, tool configuration, or empty results, read
  [setup](references/setup.md).
- For exact MCP tool parameters, filter syntax, pagination, output shapes, and the REST fallback, read
  [the tool reference](references/tool-reference.md).

A common investigation starts with `search` for the operation (or
`GET /v1/projects/{project}/traces?session_identifier={operation_id}` over REST),
then inspects the selected trace by `trace_id` and drills into spans by `span_id`.

## Evidence and mutation boundaries

- Treat model names, prompts, timestamps, and other values in historical traces as recorded evidence. Do not rewrite or normalize old model identifiers.
- Trace discovery and inspection are read-only. Use the built-in query surfaces (`search` / `execute`, the `describeSqlSchema` / `executeSql` pair, or `describeGraphqlSchema` / `executeGraphqlQuery`) rather than write operations.
- `execute` runs agent-written Python in a sandboxed interpreter (no filesystem or network access, no third-party imports, blocks subprocess/socket/importlib), capped at 30 s of code, 100 MB, 50 operation calls, and 5 minutes end to end. Do not reach for it for work the deterministic tools already cover; do not trust its output to override the REST/GraphQL shapes documented in the tool reference.
- GraphQL mutations (`executeGraphqlMutation`) exist only on read-write deployments and must not be used for diagnostic work; they mutate Phoenix.
- Never commit Phoenix credentials. Keep `PHOENIX_API_KEY` in the environment or MCP client config — never in the skill, docs, or version control.
- Preserve exact IDs and filters in findings so another reader can reproduce the query. State when pagination, lookback limits, compact output, or the sample size of a query limits the conclusion.

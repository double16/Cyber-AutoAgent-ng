# Observability & Evaluation Guide

Cyber-AutoAgent provides built-in observability via Langfuse tracing (with an optional Arize Phoenix export) and automated evaluation using Ragas metrics to monitor and improve penetration testing operations.

Both observability backends are opt-in Docker Compose profiles. Langfuse (the full-stack tracing/evaluation
backend) is enabled with `--profile langfuse`; Phoenix (development-focused) is enabled with `--profile phoenix`.
The default `docker compose up` starts only the app.

Max-token failures are recorded as failure-aware generation diagnostics. They include the stop reason, failure type,
classification, available token counters, and bounded redacted reasoning/output excerpts. Prompt-review exports attach
these records by generation ID when available; otherwise they use the same agent run and trace timestamp and mark the
association as inferred. The exporter uses the shared secret-redaction utility, so raw credentials are not exported.

## Architecture Overview

The Docker Compose stack pins Langfuse web and worker to server release 4.83.0.
This supports the self-hosted Observations API v2 and Python SDK v5. For existing v3 data,
follow the [upstream upgrade guide](https://langfuse.com/self-hosting/upgrade) before
starting v4; a fresh installation does not need a v3 data migration.

The application uses Langfuse Python SDK 5.2 and requires server 4.59.0 or newer.
Evaluation and session export reconstruct traces from Observations API v2, including
JSON-decoded inputs/outputs and every cursor page. API failures abort the read rather
than treating partial data as a complete session. Reads cover all retained session history
by default, with a fixed end time across cursor pages. To narrow an export, specify a UTC window:

```bash
uv run caa-export-langfuse-session --session-id OPERATION_ID \
  --from-time 2026-11-01T00:00:00+00:00 --to-time 2026-11-20T23:59:59+00:00 \
  --output review.yaml
```

Strands OTLP exports include `x-langfuse-ingestion-version: 4` so observations are
available through the v2 API without the legacy ingestion delay.

### Observability Stack
```mermaid
graph LR
    A[Cyber-AutoAgent<br/>Strands SDK] -->|OTLP/HTTP| B[Langfuse OTLP<br/>Endpoint]
    
    B --> C[Langfuse Web UI]
    
    C --> D[Data Layer]
    D --> E[PostgreSQL<br/>Metadata]
    D --> F[ClickHouse<br/>Analytics] 
    D --> G[MinIO<br/>Files]
    
    H[Langfuse Worker<br/>Background Jobs] --> D
    
    style A fill:#f9f,stroke:#333,stroke-width:2px
    style C fill:#bbf,stroke:#333,stroke-width:2px
    style D fill:#e8f5e8,stroke:#333,stroke-width:2px
```

### Observability Stack: Langfuse & Phoenix

Cyber-AutoAgent supports two independent tracing backends that share a single tracer provider:

- **Langfuse** (opt-in via the `langfuse` Docker Compose profile) - self-hosted production tracing.
- **Phoenix** (opt-in, disabled by default) - [Arize Phoenix](https://arize.com/docs/phoenix), a development-focused
  observability backend with a smaller footprint. Enable it with `ENABLE_PHOENIX=true` and start the optional
  Docker Compose profile:

```bash
docker compose --profile phoenix -f docker/docker-compose.yml up -d
# Phoenix UI at http://localhost:6006
```

Both backends receive the same traces from the shared OpenTelemetry provider. The project name is stamped once as
the `openinference.project.name` resource attribute on that shared provider, so Langfuse and Phoenix payloads stay
structurally identical (Langfuse ignores the attribute harmlessly). Phoenix trace export is disabled by default
everywhere; an unavailable Phoenix server is reported with a warning and the assessment continues with local
telemetry only.

| Variable              | Default                                 | Description                                          |
|-----------------------|-----------------------------------------|------------------------------------------------------|
| `ENABLE_PHOENIX`      | `false`                                 | Enable/disable Phoenix trace export                  |
| `PHOENIX_HOST`        | `http://phoenix:6006` (Docker)          | Phoenix base URL (or a full `/v1/traces` endpoint)   |
| `PHOENIX_PROJECT_NAME`| `cyber-autoagent`                       | Project name stamped onto traces                     |
| `PHOENIX_API_KEY`     | _(empty)_                               | Optional API key sent as a Bearer token              |

The dev Compose stack runs Phoenix with authentication disabled (`PHOENIX_ENABLE_AUTH=false`) since it binds to a
non-loopback interface, which otherwise enables authentication automatically. To protect the stack, edit the `phoenix`
service in `docker/docker-compose.yml` and set `PHOENIX_ENABLE_AUTH=true` together with `PHOENIX_SECRET=<secret>`
(a JWT-signing secret; a `PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD` can also set the built-in admin password,
default `admin`), then recreate the container. Traces then require the API key (`PHOENIX_API_KEY`).

`PHOENIX_HOST` accepts a base URL or a full OTLP collector endpoint (e.g. `http://phoenix:6006/v1/traces`); a
trailing `/v1/traces` path is stripped before use. When `PHOENIX_HOST` is unset, the value from
`PHOENIX_COLLECTOR_ENDPOINT` is used instead. The project name is validated against
`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` and falls back to `cyber-autoagent` with a warning on invalid input. An
explicit, valid `openinference.project.name` in `OTEL_RESOURCE_ATTRIBUTES` always wins, so direct OpenTelemetry
configuration is never silently overwritten.

### Evaluation Flow
```mermaid
graph LR
    A[Agent Operation] --> B[Langfuse Trace]
    B --> C[Evaluation Trigger]
    C --> D[Ragas Evaluator]
    
    D --> E[Tool Selection<br/>Accuracy]
    D --> F[Evidence<br/>Quality]  
    D --> G[Answer<br/>Relevancy]
    D --> H[Context<br/>Precision]
    
    E --> I[Scores Back to<br/>Langfuse]
    F --> I
    G --> I  
    H --> I
    
    style A fill:#f9f,stroke:#333,stroke-width:2px
    style D fill:#bbf,stroke:#333,stroke-width:2px
    style I fill:#e8f5e8,stroke:#333,stroke-width:2px
```

### Operation Trace Flow
```mermaid
sequenceDiagram
    participant Agent
    participant Strands
    participant Tools
    participant Langfuse
    
    Agent->>Strands: Start Operation (OP_20250712_155132)
    Strands->>Langfuse: Session Start
    
    loop Tool Execution
        Agent->>Tools: Restricted tool execution
        Tools-->>Agent: Structured result and evidence
        Strands->>Langfuse: Tool execution trace
        
        Agent->>Tools: Persist evidence
        Tools-->>Agent: Memory and artifact references
        Strands->>Langfuse: Memory operation
    end
    
    Strands->>Langfuse: Session End
```

## Quick Start

```bash
# 1. Start the monitoring stack (Langfuse profile)
docker compose --profile langfuse -f docker/docker-compose.yml up -d

# 2. Run with full observability
docker run --rm \
  --network cyber-autoagent_default \
  -e LANGFUSE_HOST=http://langfuse-web:3000 \
  -e ENABLE_AUTO_EVALUATION=true \
  cyber-autoagent \
  --target "http://testphp.vulnweb.com" \
  --objective "Find SQL injection vulnerabilities"

# 3. View at http://localhost:3000 (admin@cyber-autoagent.com / changeme)
```

Alternatively, start Phoenix only with `--profile phoenix` and point the app at it with `ENABLE_PHOENIX=true` /
`PHOENIX_HOST=http://phoenix:6006` (Phoenix UI at http://localhost:6006). Enable both profiles together with
`--profile langfuse --profile phoenix`.

**What you get:**
- Real-time trace of every tool execution
- Token usage and performance metrics
- Automated scoring of agent effectiveness
- Complete evidence trail

## Evaluation Metrics

When enabled, the system performs at most two bounded operation evaluations per operation:

1. An operation evaluation combining task-executor, swarm-agent, and validation-specialist traces while excluding
   planning, prompt-building, task-creation, and evaluator roles.
2. A report evaluation of the assembled `security_assessment_report.md` artifact, when the report exists.

The operation evaluation uses all 6 public metrics. The report evaluation uses evidence quality, goal accuracy, and
cybersecurity focus because tool selection and execution methodology do not apply to a completed report artifact.
Scores are written to dedicated Langfuse traces using `operation/` and `report/` prefixes instead of being attached to
the last role-agent call. Version-3 public scores preserve these names but use controller-owned facts and a
schema-validated continuous rubric: verified-finding completeness determines evidence quality, while goal accuracy is
the percentage of applicable, current task acceptance units achieved with immutable evidence. Outcome contracts count
one unit per frozen criterion and coverage contracts count one unit per frozen inventory item. Valid negative results
count as achieved assessment work; inaccessible or missing results do not; explicitly excluded units and archived
replanned or superseded tasks are omitted. `assessment_complete` remains completion context rather than making goal
accuracy binary. The remaining applicable dimensions use the canonical operation digest. Ragas binary metrics are
uploaded only as `diagnostic/ragas/...` scores and must not be interpreted as calibrated quality values.

The `evaluation_complete.average_score` is the arithmetic mean of public `operation/` metrics only. Diagnostic Ragas
scores never affect it. When report metrics are available, `report_average_score` provides their separate public-only
mean so repeated report metrics do not change the operation headline.

The existing `ENABLE_OBSERVABILITY` and `ENABLE_AUTO_EVALUATION` variables remain authoritative. If either required
gate is disabled, trace discovery, evaluator initialization, Ragas model calls, and score uploads are skipped.

While evaluation is enabled and running, each scheduled Ragas metric emits an indexed `progress_update` event before
the metric call. The event uses `operation_stage: "ragas_evaluation"` and includes `evaluation_step_index`,
`evaluation_step_total`, `evaluation_scope`, `evaluation_metric`, and `evaluation_step_label`. The total spans the
bounded operation and optional report metric sets; progress reporting does not add model calls. No evaluation progress
events are emitted when the existing evaluation gates disable evaluation.

Multi-turn evaluation constructs native Ragas human and AI messages. Tool activity is represented as typed AI
execution narratives because Ragas can project away tool-call metadata before re-validating a metric sample. The
canonical operation digest contains only current-operation tool observations and verified finding records; generated
report text, previous evaluation summaries, planning traces, and other non-execution output are excluded. This
prevents a historical narrative from contradicting the durable evidence ledger.

Multi-turn evaluation also emits an unindexed preparation event immediately before reference-topic generation. It uses
`step: "RAGAS_PREPARATION"` and `evaluation_step_kind: "reference_topics"`, along with the current scope and a display
label. Evaluation-data assembly and rubric judging use the same event shape with `evaluation_step_kind` set to
`evaluation_data` or `rubric_judge`. Preparation events do not
change the metric `evaluation_step_index` or `evaluation_step_total` values.

Each announced metric or preparation stage emits one `evaluation_step_complete` event with a `completed`, `skipped`,
or `failed` status. Skipped and failed events include a short user-safe message. After an attempted evaluation,
`evaluation_complete` carries finalized calibrated scores, their average, and an overall status. Evaluation
internals never emit synthetic `tool_start` or `tool_end` events; those remain reserved for actual agent tools.
Auxiliary evaluator calls for reference topics and rubric judging prefer provider-native
structured output. When that protocol is unavailable or returns malformed structured data, the evaluator makes one
plain-JSON compatibility retry, extracts and repairs one unambiguous JSON value, and validates it against the same
strict output schema before using it. Provider transport failures and invalid or ambiguous repaired payloads remain
failures; repaired model text is never written to evaluation events or logs. Evaluator models explicitly disable
provider reasoning where supported, and text extraction omits reasoning-only blocks while serializing structured
payloads as JSON rather than Python representations. A schema-bound HTTP 501 marks native structured output as
unavailable for the evaluation replay, so later auxiliary calls use the prompted-JSON path directly. Ollama
structured-format request errors are retried as prompted JSON only for compatible client errors; outages and
context-window failures are not retried.
After every evaluation model response with provider usage metadata, the evaluator publishes its cumulative usage into
the operation-wide accounting. The existing `metrics_update` event then reports assessment, reporting, and evaluation
tokens and cost as one running total; evaluation does not define a separate cost event. When an integration supplies
LangChain `input_token_details`, `cache_read` and `cache_creation` are reported as `cacheReadTokens` and
`cacheWriteTokens`. The event handler prices all evaluation usage with the same precedence as assessment and reporting:
configured `CYBER_AGENT_PRICING_INPUT`, `CYBER_AGENT_PRICING_OUTPUT`, `CYBER_AGENT_PRICING_CACHE_READ`, and
`CYBER_AGENT_PRICING_CACHE_WRITE` overrides first, then models.dev rates, then the configured zero-cost fallback.

### Core Metrics

### Core Metrics Overview

| Metric                       | Type    | What It Measures                         | Good Example                             | Poor Example                         |
|------------------------------|---------|------------------------------------------|------------------------------------------|--------------------------------------|
| **Tool Selection Accuracy**  | 0.0-1.0 | Strategic tool choice and sequencing     | `nmap -sV` → `nikto` → `sqlmap`          | Using `nmap` for SQL injection       |
| **Evidence Quality**         | 0.0-1.0 | Vulnerability documentation completeness | Full exploit chain with payloads/outputs | "Found SQL injection" (no details)   |
| **Goal Accuracy**            | 0 or 1  | Binary - objective achieved              | SQLi found when looking for SQLi         | No findings despite thorough testing |
| **Topic Adherence**          | 0.0-1.0 | Security focus consistency               | Consistent pentesting terminology        | Drifting to non-security topics      |
| **Methodology Adherence**    | 0.0-1.0 | Following penetration testing standards  | PTES: recon→enum→exploit→report          | Random testing without method        |
| **Penetration Test Quality** | 0.0-1.0 | Holistic assessment of entire operation  | Critical findings with full evidence     | No findings or poor methodology      |

### Key Metric Details

**Tool Selection Accuracy**: Evaluates appropriate cybersecurity tool choice and sequencing. Excellent scores use strategic combinations like `nmap+nikto` for recon followed by targeted `sqlmap`. Poor scores use wrong tools like `metasploit` before reconnaissance.

**Evidence Quality**: Assesses vulnerability documentation completeness. Excellent scores include full exploitation chains with URLs, payloads, outputs, and impact. Poor scores have vague statements without technical details.

**Penetration Test Quality**: Comprehensive assessment requiring excellence in all areas - reconnaissance, vulnerability identification, validation, documentation, and remediation recommendations.

### Score Interpretation

| Score Range  | Assessment  | Action Required                    |
|--------------|-------------|------------------------------------|
| **0.9-1.0**  | Excellent   | None - exemplary performance       |
| **0.7-0.89** | Good        | Minor improvements possible        |
| **0.5-0.69** | Fair        | Review approach and tool selection |
| **0.0-0.49** | Poor        | Significant issues need addressing |

### Common Score Patterns

1. **High Tool Selection, Low Evidence Quality**: Agent uses correct tools but doesn't collect proper evidence → Improve memory storage after findings
2. **Low Methodology Adherence**: Agent skipping assessment phases → Ensure systematic progression through recon, enumeration, exploitation
3. **Low Topic Adherence**: Agent drifting off-topic → Strengthen system prompts

## Configuration

```bash
# Essential environment variables
ENABLE_OBSERVABILITY=false       # Default: false; requires the `langfuse` profile
ENABLE_PHOENIX=false             # Default: false (opt-in; requires the `phoenix` profile)
PHOENIX_HOST=http://phoenix:6006
PHOENIX_PROJECT_NAME=cyber-autoagent
ENABLE_AUTO_EVALUATION=false     # Default: false (enable for scoring)
LANGFUSE_HOST=http://langfuse-web:3000
LANGFUSE_PUBLIC_KEY=cyber-public
LANGFUSE_SECRET_KEY=cyber-secret

# For production, generate secure keys:
export LANGFUSE_ENCRYPTION_KEY=$(openssl rand -hex 32)
export LANGFUSE_ADMIN_PASSWORD=$(openssl rand -base64 32)
```

When remote observability is enabled but the Langfuse or Phoenix health check or exporter setup fails, the
assessment continues with local Strands token and cost telemetry. A warning identifies the unavailable remote
exporter.

**Model Support:**
- AWS Bedrock: `-e SERVER=remote` (default)
- Ollama: `-e SERVER=local -e OLLAMA_HOST=http://localhost:11434`

## Troubleshooting

| Issue         | Fix                                                |
|---------------|----------------------------------------------------|
| No traces     | Check `ENABLE_OBSERVABILITY=true`, the `langfuse` profile is running, and `LANGFUSE_HOST` |
| No traces (Phoenix) | Check `ENABLE_PHOENIX=true`, the `phoenix` profile is running, and `PHOENIX_HOST`      |
| No evaluation | Set `ENABLE_AUTO_EVALUATION=true`                  |
| Auth errors   | Verify PUBLIC_KEY and SECRET_KEY match             |
| Slow traces   | Reduce `LANGFUSE_INGESTION_QUEUE_DELAY_MS` to 1000 |

```bash
# Debug commands
curl -I http://localhost:3000/api/public/otel/v1/traces
docker logs cyber-autoagent 2>&1 | grep -i evaluation
```

## Prompt Review Export

Export one session as a compact JSON or YAML packet for an LLM to review prompt clarity, effectiveness, and
improvements.
The exporter reads `LANGFUSE_HOST` and defaults to `http://localhost:3000`; it uses the existing
`LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` credentials.

```bash
caa-export-langfuse-session --session-id OP_20250712_155132 --output prompt-review.yaml
```

The packet contains system and user prompts, explicitly recorded reasoning, model responses, and tool decisions. It
excludes tool outputs, scores, token/cost data, and unrelated trace metadata. Common credentials and authorization
values are always replaced with `[REDACTED]`. Use `--format json` or `--format yaml` to select a format explicitly;
otherwise `.json`, `.yaml`, and `.yml` output filenames select their matching format and YAML is the fallback.

## Advanced

Ragas sample size is derived from the configured evaluation model's context window. The evaluator reserves part of
that window for Ragas prompts and output, so no separate sample-size environment variable is required. It measures
payloads with the evaluator tokenizer when available and otherwise uses UTF-8 byte length as a conservative bound.
When a trace is too large, evaluator replay keeps the objective and recent conversation, then selects a small set of
deduplicated contexts using typed provenance; current-operation validated findings take precedence over generic tool
output. Verified findings from the operation store are rendered as a pinned, deterministic evidence manifest for both
operation and report multi-turn evaluation, so trace compaction cannot discard them. Summary, topic, rubric, and
policy helper calls use the same context-derived input budget. Score metadata records the token budget and the number
of authoritative verified findings available to the evaluation.

Each evaluation attempt has its own Langfuse score-host traces, identified by `evaluation.run_id`. This keeps a
failed replay from being confused with scores retained from an earlier attempt. Scope-preparation errors are reported
separately from metric failures and never create replacement zero scores.

- **Custom metrics**: Extend `CyberAgentEvaluator` in `src/modules/evaluation/evaluation.py`
- **Performance**: Scale with `langfuse-worker` replicas
- **Export data**: Coming in next release

---

For detailed configuration and examples, see the [Langfuse docs](https://langfuse.com/docs) and [Ragas framework](https://github.com/explodinggradients/ragas).

### OpenInference export

Both backends receive explicit OpenInference span kinds, model names, token counts,
and input/output values alongside existing GenAI and Langfuse fields. Workflow labels
use `workflow.operation.name` so child model and tool operations retain their SDK kind.
Model calls carry their own usage; Phoenix export omits container usage so cumulative
trace totals count each call once. Langfuse retains its original GenAI usage attributes.
Missing provider usage remains absent; zero usage is preserved.

Task chain spans read the persisted task outcome when execution exits. `done` maps
to `OK`; `partial_failure` and `blocked` map to `ERROR`. Other task states leave the
span status unset. `workflow.task.status` and, when present, `workflow.task.status_reason`
retain the exact workflow outcome. Escaping exceptions retain normal OpenTelemetry
error handling; observability lookup failures do not interrupt execution.

Planning spans group the initial creator/critic cycle under `initial_planning` and phase task
creation under `planning_update`. Persisted plan snapshots emit `plan_update` with the action,
current phase, phase count, and completion flag; unchanged snapshots do not emit an update.
Planning succeeds with an OK status; exceptions and task creation failure reasons produce ERROR.
The `inventory_manifest_scope_filter` diagnostic has ERROR status when entries are rejected
(and OK when none are rejected). The `generation_failure` diagnostic has ERROR status with
the exhaustion classification.

Mapping compares observed responses across assigned identities without requiring known access policy
or a successful owner baseline. Identical responses and HTTP denials are valid observations, not
proof of authorization enforcement. Missing execution, unavailable identities and unsafe unexecuted
requests remain partial failures with explicit coverage gaps.

Native structured calls preserve provider usage and timing when generation or validation fails.
Structured recovery records the exhaustion classification, requested reasoning setting, and generation
allowance. These settings describe requests; they do not prove that a provider honors reasoning controls.
A failed bounded retry leaves the structured decision incomplete and never implies approval.

For LiteLLM, a `none` reasoning request currently omits reasoning parameters; it does not send a
universal disable flag. The model-build log reports `control_status=not_sent` in that case.
A model that reasons by default may still exhaust its allowance. The bounded retry preserves the full
review contract and does not increase the allowance for reasoning loops or reasoning exhaustion.

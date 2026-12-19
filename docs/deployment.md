# Deployment Guide

This guide covers deployment options for Cyber-AutoAgent in various environments.

## How each mode works

The React terminal uses one of three execution profiles. The setup wizard uses friendly display names, while the
configuration and `--deployment-mode` option use the canonical values shown below.

```text
React UI
├── Python / Local CLI (local-cli)
│   └── Local Python agent process
├── Single Container (single-container)
│   └── Docker agent container
└── Full Stack (full-stack)
    └── Docker Compose: agent + supporting services
```

### Python / Local CLI (`local-cli`)

The React UI starts the Python agent directly on the host through the local Python execution service. The host Python
environment supplies the agent runtime, installed dependencies, and host-local security tools. Provider credentials,
model configuration, and output paths are passed to that process, and no Docker services are started.

The Python process emits structured execution events that the React UI consumes for progress, tool activity, metrics,
reports, and terminal completion. This mode has the smallest footprint and is suited to development or environments
where the required Python tools are already installed locally.

### Single Container (`single-container`)

The React UI uses the Docker execution service to start one isolated agent container. The container supplies the Python
runtime and bundled assessment tools, while the UI passes the selected configuration, provider credentials, target
information, and output mounts into the container.

The container runs the assessment and exits when the operation completes. This mode does not start the persistent
observability and evaluation service stack from Docker Compose. If observability is configured for this mode, it must
use an externally available service.

### Full Stack (`full-stack`)

The React UI starts the Docker Compose deployment and communicates with the agent service over the Compose network.
Alongside the agent, the stack provides the supporting services required for the complete platform experience,
including observability, evaluation, service networking, databases, caching, and object storage.

The supporting services remain available across agent processes and provide the infrastructure used for Langfuse
tracing, evaluation workflows, and persisted service data. This mode has the largest disk, memory, startup-time, and
operational requirements, but is the recommended profile when the complete platform is needed.

## Invocation Methods

Cyber-AutoAgent supports **4 invocation methods**, each with different use cases:

### 1. Python CLI (Direct Execution)

Best for: Automation, scripting, CI/CD pipelines

```bash
# Configure via environment variables
export AZURE_API_KEY="your_key"
export AZURE_API_BASE="https://your-endpoint.openai.azure.com/"
export AZURE_API_VERSION="2024-12-01-preview"
export CYBER_AGENT_LLM_MODEL="azure/gpt-5"
export CYBER_AGENT_EMBEDDING_MODEL="azure/text-embedding-3-large"
export REASONING_EFFORT="medium"
export KMP_DUPLICATE_LIB_OK="TRUE"

# Run with uv (recommended)
uv run python src/cyberautoagent.py \
  --target "https://example.com" \
  --objective "Bug bounty assessment" \
  --max-duration 120 \
  --provider litellm
```

### 2. NPM Auto-Run (Config File)

Best for: Repeated testing with saved config, development

```bash
# Uses ~/.cyber-autoagent/config.json for settings
cd src/modules/interfaces/react
npm start -- --auto-run \
  --target "https://example.com" \
  --objective "Security assessment" \
  --max-duration 60
```

**Configure via** `~/.cyber-autoagent/config.json`:
```json
{
  "modelProvider": "litellm",
  "modelId": "azure/gpt-5",
  "embeddingModel": "azure/text-embedding-3-large",
  "azureApiKey": "your_key",
  "azureApiBase": "https://your-endpoint.openai.azure.com/",
  "azureApiVersion": "2024-12-01-preview",
  "reasoningEffort": "medium"
}
```

### 3. Docker (Standalone Container)

Best for: Isolated environments, clean tooling, reproducibility

**With Interactive React Terminal:**
```bash
docker run -it --rm \
  -e AZURE_API_KEY=your_key \
  -e AZURE_API_BASE=https://your-endpoint.openai.azure.com/ \
  -e CYBER_AGENT_LLM_MODEL=azure/gpt-5 \
  -v $(pwd)/outputs:/app/outputs \
  cyber-autoagent:latest
```

**Direct Python Execution (Override Entrypoint):**
```bash
docker run --rm --entrypoint python \
  -e AZURE_API_KEY=your_key \
  -e AZURE_API_BASE=https://your-endpoint.openai.azure.com/ \
  -e AZURE_API_VERSION=2024-12-01-preview \
  -e CYBER_AGENT_LLM_MODEL=azure/gpt-5 \
  -e CYBER_AGENT_EMBEDDING_MODEL=azure/text-embedding-3-large \
  -e REASONING_EFFORT=medium \
  -v $(pwd)/outputs:/app/outputs \
  cyber-autoagent:latest \
  src/cyberautoagent.py \
  --target https://example.com \
  --objective "Security assessment" \
  --max-duration 60 \
  --provider litellm
```

### 4. Docker Compose (Observability Profiles)

Best for: Observability, team deployments, production monitoring

```bash
# Uses docker/.env for configuration
# Langfuse profile: full-stack observability stack
docker compose --profile langfuse -f docker/docker-compose.yml up -d

# Or Phoenix only (development-focused, opt-in)
docker compose --profile phoenix -f docker/docker-compose.yml up -d

# Or both profiles
docker compose --profile langfuse --profile phoenix -f docker/docker-compose.yml up -d
```

## Universal Provider Support

Cyber-AutoAgent supports **300+ LLM providers** via LiteLLM. Examples:

**Azure OpenAI:**
```bash
-e AZURE_API_KEY=your_key
-e AZURE_API_BASE=https://your-endpoint.openai.azure.com/
-e AZURE_API_VERSION=2024-12-01-preview
-e CYBER_AGENT_LLM_MODEL=azure/gpt-5
-e CYBER_AGENT_EMBEDDING_MODEL=azure/text-embedding-3-large
```

**AWS Bedrock:**
```bash
-e AWS_ACCESS_KEY_ID=your_key
-e AWS_SECRET_ACCESS_KEY=your_secret
-e CYBER_AGENT_LLM_MODEL=us.anthropic.claude-sonnet-4-5-20250929-v1:0
-e CYBER_AGENT_EMBEDDING_MODEL=amazon.titan-embed-text-v2:0
```

**OpenRouter:**
```bash
-e OPENROUTER_API_KEY=your_key
-e CYBER_AGENT_LLM_MODEL=openrouter/openrouter/polaris-alpha
-e CYBER_AGENT_EMBEDDING_MODEL=azure/text-embedding-3-large
```

**Moonshot AI:**
```bash
-e MOONSHOT_API_KEY=your_key
-e CYBER_AGENT_LLM_MODEL=moonshot/kimi-k2-thinking
-e CYBER_AGENT_EMBEDDING_MODEL=azure/text-embedding-3-large
-e AZURE_API_KEY=azure_key  # Required for Azure embeddings
-e AZURE_API_BASE=https://your-endpoint.openai.azure.com/
-e AZURE_API_VERSION=2024-12-01-preview
```

**Mixed Providers:** You can combine any LLM with any embedding model!

## Quick Start

### Using Docker

```bash
# Clone the repository
git clone https://github.com/double16/Cyber-AutoAgent-ng.git
cd cyber-autoagent

# Build and run with Docker Compose (observability profiles)
cd docker
docker compose --profile langfuse -f docker-compose.yml up -d

# Run a penetration test
docker run --rm \
  --network cyber-autoagent_default \
  -e AWS_ACCESS_KEY_ID=${AWS_ACCESS_KEY_ID} \
  -e AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY} \
  -e ENABLE_OBSERVABILITY=true \
  -e LANGFUSE_HOST=http://langfuse-web:3000 \
  -e LANGFUSE_PUBLIC_KEY=cyber-public \
  -e LANGFUSE_SECRET_KEY=cyber-secret \
  -v $(pwd)/outputs:/app/outputs \
  cyber-autoagent \
  --target "example.com" \
  --objective "Web application security assessment"
```

### Standalone Docker

For just the agent without observability:

```bash
# Build the image
# (optional) docker build --pull --platform linux/amd64,linux/arm64 --build-arg APT_PROXY=$APT_PROXY -f docker/Dockerfile.tools -t public.ecr.aws/bramblethorn/cyber-autoagent-ng/tools:latest .
docker build -t cyber-autoagent -f docker/Dockerfile .

# Run with AWS Bedrock
docker run --rm \
  -e AWS_ACCESS_KEY_ID=${AWS_ACCESS_KEY_ID} \
  -e AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY} \
  -e AWS_REGION=${AWS_REGION:-us-east-1} \
  -v $(pwd)/outputs:/app/outputs \
  cyber-autoagent \
  --target "192.168.1.100" \
  --objective "Network security assessment" \
  --provider bedrock

# Run with Ollama (local)
docker run --rm \
  -e OLLAMA_HOST=http://host.docker.internal:11434 \
  -e OLLAMA_CONTEXT_LENGTH=32768 \
  -v $(pwd)/outputs:/app/outputs \
  cyber-autoagent \
  --target "testsite.local" \
  --objective "Basic security scan" \
  --provider ollama \
  --model qwen3.6:27b
```

## Production Deployment

### Security Considerations

1. **Network Isolation**: Deploy in an isolated network segment
2. **Resource Limits**: Set memory and CPU limits in docker-compose.yml
3. **Secure Keys**: Generate proper encryption keys for Langfuse:
   ```bash
   # Generate secure keys
   openssl rand -hex 32  # For ENCRYPTION_KEY
   openssl rand -base64 32  # For SALT
   openssl rand -base64 32  # For NEXTAUTH_SECRET
   ```

## Configuration System

### Architecture

Cyber-AutoAgent uses a **modular, three-tier configuration system** with automatic model detection and safe token limit allocation.

**Configuration Modules:**
```
config/
├── manager.py           # Core orchestration (ConfigManager)
├── types.py             # Type definitions and dataclasses
├── models/              # Model creation and capabilities
├── system/              # Environment, logging, validation
└── providers/           # Provider-specific helpers
```

See `src/modules/config/README.md` for complete module documentation.

### Configuration Precedence

Settings are applied in this priority order:

```
1. CLI/API Arguments (Highest)
   └─ Flags: --provider, --model, --max-duration, --max-tokens, --max-cost
   └─ Direct parameters to create_agent()

2. Environment Variables (Override)
   └─ CYBER_AGENT_LLM_MODEL
   └─ CYBER_AGENT_EMBEDDING_MODEL
   └─ REASONING_EFFORT
   └─ Provider-specific: AZURE_API_KEY, AWS_REGION, etc.

3. Provider Defaults (Fallback)
   └─ Safe defaults for all providers
   └─ Automatically selected based on provider
```

**Example:**
```bash
# Default: temperature=0.5 (from provider defaults)
# Override via environment: CYBER_LLM_TEMPERATURE=0.8
# Override via CLI: create_agent(..., temperature=0.7)
# Result: Uses 0.7 (CLI has highest priority)
```

### Models.dev Integration

Token limits are automatically detected using the **models.dev API** with resilient fallback:

**Three-Tier Fallback:**
1. Disk cache (`~/.cache/cyber-autoagent/models.json`, 24h TTL)
2. Live API (`https://models.dev/api.json`)
3. Embedded snapshot (`models_snapshot.json`, 432KB bundled)

**Benefits:**
- Accurate limits for 1,100+ models across 58 providers
- Works offline (embedded snapshot)
- Safe token allocation (50% of actual limit by default)
- Automatic capability detection (reasoning, tools, attachments)

**Safe Token Limits:**
```python
# Specialist tools use 50% of model's output limit for reliability
safe_max = model_output_limit * 0.5

# Example: Bedrock Claude 3.5 Sonnet v2
# Actual limit: 8,192 tokens
# Safe allocation: 4,096 tokens
```

### Token Limit Resolution

Context-window limits use the existing provider-aware precedence:

1. **Explicit override** - `CYBER_PROMPT_LIMIT_FORCE` environment variable
2. **Ollama configuration or runtime detection** - `OLLAMA_CONTEXT_LENGTH`, model metadata, or the loaded model
3. **Models.dev/static model registry** - Authoritative known-model data
4. **LiteLLM provider detection** - Remote-provider model metadata
5. **Context window maximum** - `CYBER_CONTEXT_LIMIT`, used as a clamp or configured fallback
6. **Provider defaults** - Conservative final resolution

The resolved value is written to the Strands model's `context_window_limit` and reused for prompt budgeting and
conversation compression. Ollama also receives the same value as `num_ctx`. Values such as 48,000 are configuration or
detection results, not application defaults. Startup fails when no positive context window can be resolved.

Artifact pages use the same resolved input context window. Each page is limited to 5% of the window at four UTF-8
bytes per token, clamped from 8 KiB through 64 KiB. For example, a 48,000-token context permits 9,600 bytes. Oversized
pages are rejected before their content is materialized.

**Example fallback configuration:**
```bash
export CYBER_CONTEXT_WINDOW_FALLBACKS='[
  {"azure/gpt-5": ["azure/gpt-4o", "azure/gpt-4"]},
  {"anthropic/claude-opus": ["anthropic/claude-sonnet-4-5"]}
]'
```

### Environment Variables

| Variable                                           | Description                                                 | Required                                                        |
|----------------------------------------------------|-------------------------------------------------------------|-----------------------------------------------------------------|
| `CYBER_AGENT_PROVIDER`                             | Provider choice (bedrock/ollama/litellm/gemini)             | No (default: bedrock)                                           |
| `CYBER_AGENT_LLM_MODEL`                            | Main LLM model ID                                          | Yes                                                             |
| `CYBER_AGENT_EMBEDDING_MODEL`                      | Embedding model ID                                         | No (provider default)                                           |
| `CYBER_ASSESSMENT_CREDENTIALS`                      | Sensitive credential JSON imported at operation start      | No                                                              |
| `CYBER_CREDENTIAL_STORE_KEY`                        | URL-safe base64 32-byte AES-256-GCM credential-store key  | No (recommended when credentials persist)                      |
| `CYBER_CREDENTIAL_STORE_PREVIOUS_KEYS`              | Temporary comma-separated prior keys for credential-store rotation | No (remove after startup migrates payloads)             |
| `REASONING_EFFORT`                                 | Reasoning effort (low/medium/high)                         | No (default: medium)                                            |
| `MAX_TOKENS`                                       | Override LLM max (output) tokens                           | No (models.dev default)                                         |
| `CYBER_AGENT_SWARM_MODEL`                          | Swarm tool LLM model ID                                    | No                                                              |
| `CYBER_AGENT_SWARM_MAX_TOKENS`                     | Override specialist max tokens                             | No (models.dev default)                                         |
| `MAX_TOKENS_LIMIT`                                 | Override LLM output token upper bound                      | No (12,000 default)                                             |
| `MAX_TOKENS_REASONING_LIMIT`                       | Override LLM output token upper bound (reasoning)          | No (32,000 default)                                             |
| `CYBER_CONTEXT_LIMIT`                              | Limit detected prompt tokens                               | No (auto-detected)                                              |
| `CYBER_PROMPT_LIMIT_FORCE`                         | Force prompt token limit                                   | No (auto-detected)                                              |
| `CYBER_SDK_CONTEXT_MANAGER`                        | Strands context facade (`auto`, `agentic`, `false`)        | No (default: `false`)                                           |
| `CYBER_WORKFLOW_PLAN_REFINEMENT_ITERATIONS`        | Maximum initial plan critic reviews; `0` disables critique | No (default: `7`)                                               |
| `CYBER_WORKFLOW_TASK_PROMPT_REFINEMENT_ITERATIONS` | Maximum task prompt critic reviews; `0` disables critique  | No (default: `3`)                                               |
| `CYBER_WORKFLOW_TASK_EXECUTION_CYCLES`             | Maximum normal executor passes per task                    | No (default: `3`, minimum `1`)                                  |
| `CYBER_TASK_EVALUATOR_MAX_CORRECTIONS`             | Extra executor passes for actionable evaluator feedback    | No (default: `1`, minimum `0`)                                  |
| `CYBER_TASK_EVALUATOR_ARTIFACT_PAGES_PER_FILE`     | Successful pages per authorized evaluator evidence artifact | No (default: `4`, minimum `1`; 200 lines per page)              |
| `CYBER_WORKFLOW_FLOW_REFINEMENT_CYCLES` | Worker and dedicated flow critic cycles per attempt | No (default: `3`, minimum `1`) |
| `CYBER_WORKFLOW_FLOW_REFINEMENT_SEARCH_LIMIT` | Searches per worker invocation or per authorized critic artifact | No (default: `16`, minimum `1`) |
| `CYBER_SECLISTS_DIR`                               | Absolute SecLists root for wordlist-consuming tools        | No (common locations; container default: `/usr/share/seclists`) |
| `CYBER_REPORT_REFINEMENT_CYCLES`                   | Critic-guided revision cycles per generated report section | No (default: `2`; `0` disables)                                 |
| `CYBER_REPORT_EVIDENCE_GROUPING`                   | Merge corroborating evidence into canonical report findings | No (default: `false`)                                            |
| `CYBER_TAXONOMY_CACHE_DIR`                         | Local cache directory for CWE and ATT&CK catalogs          | No (default: user cache directory)                              |
| `CYBER_TAXONOMY_REFRESH_DAYS`                      | Days before cached taxonomy catalogs are refreshed         | No (default: `30`)                                              |
| `CYBER_TAXONOMY_REFRESH`                           | Fetch current catalogs when the cache is stale             | No (default: `true`)                                            |
| `CYBER_TAXONOMY_OFFLINE`                           | Disable taxonomy catalog network refreshes                 | No (default: `false`)                                           |
| `CYBER_TAXONOMY_CATALOG_URL`                       | Optional normalized taxonomy catalog mirror                | No                                                              |
| `CYBER_TOOL_RECOVERY_MAX_POLICY_VIOLATIONS`        | Repeated blocked recovery calls before stopping execution  | No (default: `2`, minimum `1`)                                  |
| `CYBER_TOOL_RECOVERY_MAX_CORRECTIONS`              | Changed retries allowed for one failed task invocation     | No (default: `2`, minimum `1`)                                  |
| `CYBER_TASK_CREATOR_MAX_CORRECTIONS`               | Retained correction turns after rejected task creation     | No (default: `6`, minimum `0`)                                  |
| `CYBER_TASK_ACCEPTANCE_MAX_CORRECTIONS`            | Retained correction turns after rejected task acceptance   | No (default: `2`, minimum `0`)                                  |
| `AWS_ACCESS_KEY_ID`                                | AWS credentials for Bedrock                                | For Bedrock provider                                            |
| `AWS_SECRET_ACCESS_KEY`                            | AWS credentials for Bedrock                                | For Bedrock provider                                            |
| `AWS_REGION`                                       | AWS region (default: us-east-1)                            | For Bedrock provider                                            |
| `OLLAMA_HOST`                                      | Ollama API endpoint                                        | For Ollama provider                                             |
| `OLLAMA_CONTEXT_LENGTH`                            | Ollama model context length                                | No, Ollama default                                              |
| `OLLAMA_TIMEOUT`                                   | Ollama API timeout in seconds                              | No (default: 120)                                               |
| `OLLAMA_KEEP_ALIVE`                                | Ollama model keep alive                                    | No (default: 30m)                                               |
| `AZURE_API_KEY`                                    | Azure OpenAI API key                                       | For Azure/LiteLLM                                               |
| `AZURE_API_BASE`                                   | Azure endpoint URL                                         | For Azure/LiteLLM                                               |
| `CYBER_AGENT_LLM_API_BASE`                         | Chat endpoint override, also used by Stagehand LiteLLM calls | Optional HTTP(S) URL                                            |
| `CYBER_AGENT_LLM_API_KEY`                          | Chat API key override, also used by Stagehand LiteLLM calls | Optional; independent of embedding credentials                  |
| `AZURE_API_VERSION`                                | Azure API version                                          | For Azure/LiteLLM                                               |
| `CYBER_MEMORY_MODE`                                | Memory query scope: `operation` or `shared`                | No (default: `operation`)                                       |
| `QDRANT_URL`                                       | Qdrant service endpoint; unset uses `outputs/qdrant`       | No                                                              |
| `QDRANT_API_KEY`                                   | Optional Qdrant service API key                            | Only for authenticated services                                 |
| `QDRANT_COLLECTION`                                | Qdrant semantic-memory collection                          | No (default: `cyber_autoagent_memories`)                        |
| `ENABLE_OBSERVABILITY`                             | Enable Langfuse tracing (`true`/`false`)                   | Opt-in via the `langfuse` profile (default: `false`)             |
| `LANGFUSE_HOST`                                    | Langfuse observability endpoint                            | For observability                                               |
| `LANGFUSE_PUBLIC_KEY`                              | Langfuse API public key                                    | For observability                                               |
| `LANGFUSE_SECRET_KEY`                              | Langfuse API secret key                                    | For observability                                               |
| `ENABLE_PHOENIX`                                   | Enable Phoenix trace export (`true`/`false`)               | Optional (opt-in development tracing)                           |
| `PHOENIX_HOST`                                     | Phoenix server URL (base URL or `/v1/traces` endpoint)     | Optional (default: `http://phoenix:6006` in Docker)              |
| `PHOENIX_PROJECT_NAME`                             | Project name stamped on traces                             | Optional (default: `cyber-autoagent`)                           |
| `PHOENIX_API_KEY`                                  | Optional Phoenix API key (Bearer token)                    | Only for authenticated Phoenix deployments                      |

> The dev Compose stack runs Phoenix with authentication disabled. To enable auth, edit the `phoenix` service in
> `docker/docker-compose.yml` (`PHOENIX_ENABLE_AUTH=true` plus `PHOENIX_SECRET=<secret>`) and recreate the container.
| `HTTP_PROXY`, `http_proxy`                         | Outbound HTTP proxy endpoint                                | No                                                              |
| `HTTPS_PROXY`, `https_proxy`                       | Outbound HTTPS proxy endpoint                               | No                                                              |
| `NO_PROXY`, `no_proxy`                             | Comma-separated hosts bypassing outbound proxies            | No (Langfuse hosts automatically bypassed)                      |
| `ENABLE_AUTO_EVALUATION`                           | Enable automatic Ragas evaluation                          | For evaluation                                                  |
| `CYBER_RATE_LIMIT_REQ_PER_MIN`                     | Limit model requests per minute                            | No (no limit)                                                   |
| `CYBER_RATE_LIMIT_TOKENS_PER_MIN`                  | Limit model tokens per minute                              | No (no limit)                                                   |
| `CYBER_RATE_LIMIT_MAX_CONCURRENT`                  | Limit model concurrent requests                            | No (Ollama defaults to 1)                                       |
| `CYBER_HEAP_MONITOR_AUTOSTART`                     | Auto-start heap monitor thread (`0` disables)              | No (default: 1)                                                 |
| `CYBER_AGENT_PRICING_INPUT`                        | Model price per 1M input tokens                            | No (defaults to models.dev)                                     |
| `CYBER_AGENT_PRICING_OUTPUT`                       | Model price per 1M output tokens                           | No (defaults to models.dev)                                     |
| `CYBER_AGENT_PRICING_CACHE_READ`                   | Model price per 1M cache read tokens                       | No (defaults to models.dev)                                     |
| `CYBER_AGENT_PRICING_CACHE_WRITE`                  | Model price per 1M cache write tokens                      | No (defaults to models.dev)                                     |
| `CYBER_SDK_ENABLE_STREAMING`                       | Enable/disable model streaming.                            | No (defaults to `false`)                                        |

### Kubernetes Deployment

Example deployment manifest:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cyber-autoagent
spec:
  replicas: 1
  selector:
    matchLabels:
      app: cyber-autoagent
  template:
    metadata:
      labels:
        app: cyber-autoagent
    spec:
      containers:
      - name: cyber-autoagent
        image: cyber-autoagent:latest
        env:
        - name: AWS_ACCESS_KEY_ID
          valueFrom:
            secretKeyRef:
              name: aws-credentials
              key: access-key-id
        - name: AWS_SECRET_ACCESS_KEY
          valueFrom:
            secretKeyRef:
              name: aws-credentials
              key: secret-access-key
        volumeMounts:
        - name: outputs
          mountPath: /app/outputs
      volumes:
      - name: outputs
        persistentVolumeClaim:
          claimName: outputs-pvc
```

## Monitoring

- Access Langfuse UI at http://localhost:3000
- Default credentials: admin@cyber-autoagent.com / changeme
- View real-time traces of agent operations
- Export results for reporting

## React Interface Deployment

The React terminal interface provides interactive configuration and real-time monitoring:

```bash
# Install and build
cd src/modules/interfaces/react
npm install
npm run build

# Start the interface
npm start

# The interface will guide you through:
# 1. Docker environment setup
# 2. Deployment mode selection (local-cli, single-container, full-stack)
# 3. Model provider configuration (Bedrock, Ollama, LiteLLM, Gemini)
# 4. First assessment execution
```

Access the interface at `http://localhost:3000` when using full-stack deployment with observability.

## Memory Backend Configuration

Qdrant is the semantic-memory backend. With no service variables it uses filesystem storage at `outputs/qdrant`.
Set `QDRANT_URL` and, when required, `QDRANT_API_KEY` to connect to a service. Every point is tagged with exact target
values and operation ID. `CYBER_MEMORY_MODE=operation` queries both fields; `shared` omits only the operation criterion.
See the [memory guide](memory.md) for the complete model.

## Configuration Examples

### Azure OpenAI with Reasoning
```bash
export AZURE_API_KEY=your_key
export AZURE_API_BASE=https://your-endpoint.openai.azure.com/
export AZURE_API_VERSION=2024-12-01-preview
export CYBER_AGENT_LLM_MODEL=azure/gpt-5
export CYBER_AGENT_EMBEDDING_MODEL=azure/text-embedding-3-large
export REASONING_EFFORT=high
export MAX_TOKENS=8000  # Optional: Override default
```

### AWS Bedrock with Memory
```bash
export AWS_REGION=us-east-1
export CYBER_AGENT_LLM_MODEL=us.anthropic.claude-sonnet-4-5-20250929-v1:0
export CYBER_AGENT_EMBEDDING_MODEL=amazon.titan-embed-text-v2:0
export QDRANT_URL=http://localhost:6333  # Optional; omit for filesystem storage
export REASONING_EFFORT=medium
```

### Moonshot AI (Mixed Providers)
```bash
export MOONSHOT_API_KEY=your_key
export CYBER_AGENT_LLM_MODEL=moonshot/kimi-k2-thinking
export CYBER_AGENT_EMBEDDING_MODEL=azure/text-embedding-3-large
export AZURE_API_KEY=your_azure_key  # For embeddings
export AZURE_API_BASE=https://your-endpoint.openai.azure.com/
export AZURE_API_VERSION=2024-12-01-preview
export QDRANT_URL=http://localhost:6333  # Optional memory service
```

### Ollama with Context Window Fallbacks
```bash
export OLLAMA_HOST=http://localhost:11434
export OLLAMA_CONTEXT_LENGTH=32768
export CYBER_AGENT_LLM_MODEL=qwen3.6:27b
export CYBER_AGENT_EMBEDDING_MODEL=nomic-embed-text:latest
export CYBER_CONTEXT_WINDOW_FALLBACKS='[
  {"qwen3-coder:30b": ["qwen3-coder:14b", "llama3.2:3b"]}
]'
```

## Troubleshooting

Common deployment issues:

1. **Container fails to start**: Check Docker logs with `docker logs cyber-autoagent`
2. **AWS credentials error**: Ensure IAM role has Bedrock access and correct region
3. **Ollama connection failed**: Verify Ollama is running and accessible at specified host
4. **Out of memory**: Increase Docker memory limits or reduce token-heavy workloads
5. **React interface issues**: Run `npm run build` after any code changes
6. **Memory backend errors**: Verify environment variables and network connectivity
7. **Model not found**: Check model ID format (use `provider/model` for LiteLLM)
8. **Token limit errors**: Verify models.dev snapshot exists at `src/modules/config/models/models_snapshot.json`
9. **Specialist failures**: Check swarm max_tokens configuration (should be >100 tokens)

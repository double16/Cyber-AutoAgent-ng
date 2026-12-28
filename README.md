<div align="center">

![GitHub License](https://img.shields.io/github/license/double16/Cyber-AutoAgent-ng?style=flat-square)
![GitHub release (latest by date)](https://img.shields.io/github/v/release/double16/Cyber-AutoAgent-ng?style=flat-square)
![GitHub Workflow Status](https://img.shields.io/github/actions/workflow/status/double16/Cyber-AutoAgent-ng/ci.yml?branch=main&style=flat-square)
![GitHub issues](https://img.shields.io/github/issues/double16/Cyber-AutoAgent-ng?style=flat-square)
![GitHub pull requests](https://img.shields.io/github/issues-pr/double16/Cyber-AutoAgent-ng?style=flat-square)
![GitHub commit activity](https://img.shields.io/github/commit-activity/m/double16/Cyber-AutoAgent-ng?style=flat-square)
![GitHub contributors](https://img.shields.io/github/contributors/double16/Cyber-AutoAgent-ng?style=flat-square)
![GitHub stars](https://img.shields.io/github/stars/double16/Cyber-AutoAgent-ng?style=flat-square)
![GitHub forks](https://img.shields.io/github/forks/double16/Cyber-AutoAgent-ng?style=flat-square)

**[!] EXPERIMENTAL SOFTWARE - USE ONLY IN AUTHORIZED, SAFE, SANDBOXED ENVIRONMENTS [!]**

<p>
  <strong>Cyber-AutoAgent</strong> is a proactive security assessment tool that autonomously conducts intelligent penetration testing with natural language reasoning, dynamic tool selection, and evidence collection using AWS Bedrock, Litellm or local Ollama models with the core Strands framework.
</p>

[![Docker](https://img.shields.io/badge/Docker-Ready-blue?logo=docker&style=for-the-badge)](https://hub.docker.com/r/cyberautoagent/cyber-autoagent)
[![Python](https://img.shields.io/badge/Python-3.12+-yellow?logo=python&style=for-the-badge)](https://www.python.org)
[![AWS Bedrock](https://img.shields.io/badge/AWS-Bedrock-orange?logo=amazon-aws&style=for-the-badge)](https://aws.amazon.com/bedrock/)
[![Ollama](https://img.shields.io/badge/Ollama-Local_AI-green?style=for-the-badge)](https://ollama.ai)
[![Discord](https://img.shields.io/badge/Discord-Join_Us-5865F2?logo=discord&logoColor=white&style=for-the-badge)](https://discord.gg/mxtSRhwY)

</div>

---

## Table of Contents

- [Important Disclaimer](#important-disclaimer)
- [Quick Start](#quick-start)
- [Documentation](#documentation)
- [Features](#features)
- [Architecture](#architecture)
- [Model Providers](#model-providers)
- [Observability](#observability--evaluation)
- [Installation & Deployment](#installation--deployment)
- [Configuration](#configuration)
- [Development & Testing](#development--testing)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [License](#license)

## Important Disclaimer

**THIS TOOL IS FOR EDUCATIONAL AND AUTHORIZED SECURITY TESTING PURPOSES ONLY.**

| Requirement           | Description                                                                                           |
|-----------------------|-------------------------------------------------------------------------------------------------------|
| Authorization         | Use only on systems you own or have explicit written permission to test                               |
| Legal Compliance      | Ensure compliance with all applicable laws and regulations                                            |
| Sandboxed Environment | Deploy in safe, sandboxed environments isolated from production systems                               |
| Responsibility        | Never use on unauthorized systems or networks - users are fully responsible for legal and ethical use |

## Quick Start

The React-based terminal interface is now the **default UI**, providing interactive configuration, real-time operation monitoring, and guided setup in all deployment modes.

### Local Development - Recommended

```bash
# Clone and setup
git clone https://github.com/double16/Cyber-AutoAgent-ng.git
cd Cyber-AutoAgent

# Install in editable mode
pip install -e .

# Build React terminal interface
cd src/modules/interfaces/react
npm install
npm run build

# Run interactive terminal (guided setup on first launch)
npm start

# Or run directly with parameters
node dist/index.js \
  --target "http://testphp.vulnweb.com" \
  --objective "Security assessment" \
  --auto-run
```

The React terminal will automatically spawn the Python agent as a subprocess and guide you through configuration on first launch.

> **[Complete User Guide](docs/user-instructions.md)** - Detailed setup, configuration, operation modules, troubleshooting, and examples

### Docker Deployment

#### Single Container

**Interactive Mode (React Terminal UI):**
```bash
docker run -it --rm \
  -e AZURE_API_KEY=your_azure_key \
  -e AZURE_API_BASE=https://your-endpoint.openai.azure.com/ \
  -e AZURE_API_VERSION=2024-12-01-preview \
  -e CYBER_AGENT_LLM_MODEL=azure/gpt-5 \
  -e CYBER_AGENT_EMBEDDING_MODEL=azure/text-embedding-3-large \
  -v $(pwd)/outputs:/app/outputs \
  cyber-autoagent:latest
```

**Direct Python Execution (Non-Interactive):**
```bash
# Override entrypoint for direct Python execution
docker run --rm --entrypoint python \
  -e AZURE_API_KEY=your_azure_key \
  -e AZURE_API_BASE=https://your-endpoint.openai.azure.com/ \
  -e AZURE_API_VERSION=2024-12-01-preview \
  -e CYBER_AGENT_LLM_MODEL=azure/gpt-5 \
  -e CYBER_AGENT_EMBEDDING_MODEL=azure/text-embedding-3-large \
  -e REASONING_EFFORT=medium \
  -v $(pwd)/outputs:/app/outputs \
  cyber-autoagent:latest \
  src/cyberautoagent.py \
  --target "http://testphp.vulnweb.com" \
  --objective "Identify SQL injection vulnerabilities" \
  --max-duration 60 \
  --provider litellm
```

**Works with any LiteLLM provider (300+ supported):**
- Azure OpenAI: `azure/model-name`
- AWS Bedrock: Use AWS credentials instead
- OpenRouter: Set `OPENROUTER_API_KEY`, use `openrouter/model-name`
- Moonshot AI: Set `MOONSHOT_API_KEY`, use `moonshot/model-name`

#### Docker Compose (Full Stack with Observability)

**Setup:** Create `.env` file in project root with your configuration:

```bash
# Copy example and configure
cp .env.example .env
# Edit .env with your provider settings
```

Example `.env` for LiteLLM:
```bash
CYBER_AGENT_PROVIDER=litellm
CYBER_AGENT_LLM_MODEL=gemini/gemini-2.5-flash
GEMINI_API_KEY=your_api_key_here
```

**Run assessments** with the full observability stack:

```bash
# Run with React terminal UI and full observability
docker compose --profile langfuse -f docker/docker-compose.yml run --rm cyber-autoagent

# With root access for dynamic tool installation
docker compose --profile langfuse -f docker/docker-compose.yml run --user root --rm cyber-autoagent
```

**Note:** The `.env` file in the project root is automatically loaded by docker-compose.

The `langfuse` profile automatically provides:
- **Langfuse observability** at http://localhost:3000 (login: admin@cyber-autoagent.com / changeme)
- **Persistent databases** (PostgreSQL, ClickHouse, Redis, MinIO)

The compose stack automatically provides:
- **Network access** to challenge containers
- **React terminal UI** as the default interface

Observability backends are opt-in via profiles: `--profile langfuse` for the Langfuse stack,
`--profile phoenix` for Phoenix, or both.

## Documentation

- **[User Guide](docs/user-instructions.md)** - Complete usage, configuration, and examples
- **[Agent Architecture](docs/architecture.md)** - Strands framework, tools, and metacognitive design
- **[Memory System](docs/memory.md)** - Qdrant storage, query scope, and evidence management
- **[Observability & Evaluation](docs/observability-evaluation.md)** - Langfuse tracing, Ragas metrics, and performance monitoring
- **[Deployment Guide](docs/deployment.md)** - Docker, Kubernetes, and production setup
- **[Terminal Frontend](docs/terminal-frontend.md)** - React interface architecture and event protocol
- **[Prompt Management](docs/prompt_management.md)** - Module system and prompt loading

## Features

- **Autonomous Operation**: Conducts security assessments with minimal human intervention
- **Python-Owned Workflow**: Coordinates short-lived role agents across durable plan phases and tasks
- **Intelligent Tool Selection**: Automatically chooses appropriate security tools (nmap, sqlmap, nikto, etc.)
- **Model Context Protocol (MCP)**: MCP support for local and remote, fine-grained tool selection
- **Natural Language Reasoning**: Uses Strands framework with metacognitive architecture
- **Evidence Collection**: Stores observations and knowledge separately and verifies every finding in its own task
- **Evidence-Grounded Taxonomy**: Seeds CWE candidates from vulnerability terminology, then enriches confirmed findings
  with ATT&CK mappings after terminal workflow evidence is available
- **Adaptive Execution**: Metacognitive assessment guides strategy based on confidence levels
- **Assessment Reporting**: Generates comprehensive reports with findings, remediation, and a discovered
  attack-surface summary grounded in current-operation records
- **Swarm Intelligence**: Deploy parallel agents as an execution capability for complex tasks
- **Real-Time Monitoring**: React interface displays live agent reasoning and tool execution
- **Observability**: Built-in Langfuse tracing (optional Phoenix export) and Ragas evaluation metrics

## Architecture

Reusable security guidance is available through `get_technique` and the standalone
`uv run caa-technique "JWT trust-boundary hypothesis generation"` command. Techniques are global,
source-backed Markdown documents with phase-aware lookup recommendations and independent usefulness
evaluation. See [Techniques](docs/techniques.md) for authoring, lifecycle, and CLI usage.
Operations save produced and evaluated technique copies under their own `techniques/` directory.

> **[Full Architecture Guide](docs/architecture.md)** - Complete technical deep dive into Strands framework, tools, and metacognitive design

### System Architecture

```mermaid
graph LR
    A[User Input<br/>Target & Objective] --> B[Cyber-AutoAgent]
    B --> C[AI Models<br/>Remote/Local]
    B --> D[Agent Tools<br/>shell, swarm, editor, etc.]
    B --> E[Evidence Storage<br/>Memory System]
    B --> O[Observability<br/>Langfuse + Ragas]

    C --> B
    D --> E
    E --> F[Final Report<br/>AI Generated]
    O --> G[Performance<br/>Metrics]

    style A fill:#e3f2fd
    style F fill:#e8f5e8
    style B fill:#f3e5f5
    style C fill:#fff3e0
    style O fill:#e1f5fe
    style G fill:#f1f8e9
```

**Key Components:**
- **User Interface**: React-based terminal interface or command-line with target and objective specification
- **Agent Core**: Strands framework orchestration with metacognitive reasoning and tool selection
- **AI Models**: GenAI tool use models (AWS Bedrock remote) or local models (Ollama)
- **Security Tools**: Pentesting tools (nmap, sqlmap, nikto, metasploit, custom tools, etc.)
- **Evidence Storage**: Qdrant semantic memory plus SQLite workflow state
- **Observability**: Real-time tracing with Langfuse and automated evaluation with Ragas metrics

### Assessment Execution Flow

```mermaid
sequenceDiagram
    participant U as User
    participant A as Agent
    participant M as AI Model
    participant T as Tools
    participant E as Evidence
    participant L as Observability
    participant R as Evaluator
    participant S as Tasks

    U->>A: Start Assessment
    A->>L: Initialize Trace
    A->>E: Initialize Storage

    loop Assessment Steps
        A->>M: Analyze Situation
        M-->>A: Next Action
        A->>L: Log Decision
        A->>T: Execute Tool
        T-->>A: Results
        A->>L: Log Tool Execution
        A->>E: Store Findings
        A->>L: Log Evidence Storage
        A->>S: Create Durable Tasks

        alt Critical Discovery
            A->>S: Create Task
            T-->>A: Access Gained
            A->>E: Store Evidence
            A->>L: Log Exploitation
        end

        A->>A: Check Tasks
        A->>A: Check Progress

        alt Success
            break Complete
                A->>U: Report Success
            end
        end
    end

    A->>M: Generate Report
    M-->>A: Final Analysis
    A->>L: Complete Trace
    A->>R: Trigger Evaluation
    R-->>L: Upload Scores
    A->>U: Deliver Report
```

**Enhanced Execution Pattern:**
- **Real-time Monitoring**: Every action traced for complete visibility
- **Intelligent Analysis**: Focused role agents analyze bounded objectives using metacognitive reasoning
- **Dynamic Tool Selection**: Chooses appropriate tools based on confidence and findings
- **Evidence Collection**: All discoveries stored in persistent memory with categorization
- **Durable Tasks**: Python-managed durable tasks in SQLite, enabling sustained multi-phase operations without losing threads.
- **Automated Evaluation**: System scores tool selection, evidence quality, and methodology
- **Report Generation**: Final analysis combines findings with performance metrics

### Metacognitive Assessment Cycle

```mermaid
flowchart TD
    A[Think: Analyze Current State] --> B{Select Tool Type}

    B --> |Basic Task| C[Shell Commands]
    B --> |Security Task| D[Cyber Tools via Shell]
    B --> |Complex Task| E[Write PoC Script]
    B --> |Parallel Task| P[Swarm Orchestration]

    C --> F[Reflect: Evaluate Results]
    D --> F
    E --> F
    P --> F

    F --> G{Findings?}

    G --> |Critical| H[Exploit Immediately]
    G --> |Informational| I[Store & Continue]
    G --> |None| J[Try Different Approach]

    H --> K[Document Evidence]
    I --> L{Objective Met?}
    J --> A
    K --> L

    L --> |Yes| M[Complete Assessment]
    L --> |No| A

    style A fill:#e3f2fd
    style C fill:#e8f5e8
    style D fill:#fff3e0
    style E fill:#f3e5f5
    style P fill:#fce4ec
    style H fill:#ffcdd2
```

**Metacognitive Process:**

***Design Philosophy: Python-Owned Workflow with Meta Capabilities***

At the core of Cyber-AutoAgent is a Python-owned workflow that creates focused agents for planning, prompt building, task execution, task creation, and evaluation. Meta capabilities remain available inside worker execution:

- **Role Agents**: Short-lived agents work on defined planning, execution, and evaluation objectives
- **Swarm Capability**: The swarm tool can deploy dynamic agents for complex subtasks
- **Artifact Scripts**: The editor and Python execution tools support task-specific scripts and evidence artifacts.
  Generated files are not loaded as agent tools.
- **Meta-Learning**: Continuous memory storage and retrieval enables cross-session learning, building expertise over time
- **Meta-Cognition**: Self-reflection and confidence assessment drives strategic decisions about tool selection and approach

This architecture keeps phase/task state deterministic in Python while preserving adaptive reasoning during execution.

**Process Flow:**
- **Assess Confidence**: Evaluate current knowledge and confidence level (High >80%, Medium 50-80%, Low <50%)
- **Adaptive Strategy**:
  - High confidence: Use specialized tools directly
  - Medium confidence: Deploy swarm for parallel exploration
  - Low confidence: Gather more information, try alternatives
- **Execute**: Tool hierarchy based on confidence:
  - Specialized security tools for known vulnerabilities (sqlmap, nikto, nmap)
  - Swarm deployment when multiple approaches needed (with memory access)
  - Parallel shell for rapid reconnaissance (up to 7 commands)
  - Task-specific scripts only when no existing tool suffices
- **Learn & Store**: Store findings with category="finding" for memory persistence

**Tool Selection Hierarchy (Confidence-Based):**
1. Specialized cyber tools (sqlmap, nikto, metasploit) - when vulnerability type is known
2. Swarm deployment - when confidence <70% or need multiple perspectives (includes memory)
3. Parallel shell execution - for rapid multi-command reconnaissance
4. Task-specific scripts - when existing tools lack a required capability

Shell batches never mask command failures. Sequential batches stop at the first failure; parallel batches report an
error when any command fails while preserving each command's output and exit code. Task executors get one bounded
diagnostic-and-correction opportunity before the task is marked partially failed.

## Model Providers

Cyber-AutoAgent supports multiple model providers for maximum flexibility:

### Bedrock Provider (Direct AWS)
- **Best for**: Production use, high-quality results, no local GPU requirements
- **Requirements**: AWS account with Bedrock access
- **Default Model**: Claude Sonnet 4.5 (claude-sonnet-4-5-20250929-v1:0)
- **Benefits**: Latest models, reliable performance, managed infrastructure

### Ollama Provider (Local)
- **Best for**: Privacy, offline use, cost control, local development
- **Requirements**: Local Ollama installation
- **Default Models**: `qwen3.6:27b` (LLM), `mxbai-embed-large:latest` (embeddings)
- **Benefits**: No cloud dependencies, complete privacy, no API costs

### LiteLLM Provider (Universal)
- **Best for**: Multi-provider flexibility, unified interface
- **Requirements**: API keys for desired providers
- **Supported**: 100+ models from OpenAI, Anthropic, Cohere, Google, Azure, etc.
- **Benefits**: Switch providers easily, fallback support, unified API

**OpenRouter free models**: Use [Cyber-AutoAgent-OpenRouter-CompatCheck](https://github.com/EvanThomasLuke/Cyber-AutoAgent-OpenRouter-CompatCheck) to find free models.
(Note: your prompts are likely saved and/or used for training.)

### Comparison

| Feature         | Bedrock               | Ollama             | LiteLLM              |
|-----------------|-----------------------|--------------------|----------------------|
| Cost            | Pay per call          | Free               | Varies by provider   |
| Performance     | High                  | Hardware dependent | Provider dependent   |
| Privacy         | Shared Responsibility | Yes                | Varies by provider   |
| Offline Use     | No                    | Yes                | No                   |
| Setup           | Easy                  | Higher             | Medium               |
| Model Selection | 100+ models           | Limited            | 100+ models          |

## Observability & Evaluation

> **[Complete Observability & Evaluation Guide](docs/observability-evaluation.md)** - Langfuse tracing, Ragas metrics, and automated performance evaluation

Cyber-AutoAgent includes **built-in observability and evaluation** using self-hosted Langfuse for tracing (with an optional Arize Phoenix export) and Ragas for automated performance metrics. This provides complete visibility into agent operations and continuous assessment of cybersecurity effectiveness.

### Key Features

**Observability (Langfuse, optional Phoenix)**:
- **Complete operation traces**: Every penetration test operation is traced end-to-end
- **Tool execution timeline**: Visual timeline of nmap, sqlmap, nikto usage
- **Token usage metrics**: Track LLM token consumption and costs
- **Memory operations**: Monitor agent memory storage and retrieval patterns
- **Error tracking**: Failed tool executions and error analysis
- **Optional Phoenix export**: Development-focused trace export alongside Langfuse, independently toggleable. The
  dev Compose stack runs Phoenix with authentication disabled; to enable auth, edit the `phoenix` service in
  `docker/docker-compose.yml` and set `PHOENIX_ENABLE_AUTH=true` plus `PHOENIX_SECRET=<secret>`.

**Evaluation (Ragas)**:
- **Tool Selection Accuracy**: How well the agent chooses appropriate cybersecurity tools
- **Evidence Quality**: Assessment of collected security findings and documentation
- **Answer Relevancy**: Alignment of agent actions with stated objectives
- **Context Precision**: Effective use of memory and tool outputs
- **Automated scoring**: Every operation receives performance metrics automatically

### Quick Start

Observability backends are opt-in via Docker Compose profiles:

```bash
# Start with Langfuse tracing (full observability stack)
cd docker
docker compose --profile langfuse -f docker-compose.yml up -d
# Access Langfuse UI at http://localhost:3000
# Login: admin@cyber-autoagent.com / changeme

# Or start Phoenix only (development-focused)
docker compose --profile phoenix -f docker-compose.yml up -d
# Access Phoenix UI at http://localhost:6006
# Enable Phoenix export: export ENABLE_PHOENIX=true

# Or enable both
docker compose --profile langfuse --profile phoenix -f docker-compose.yml up -d

# Enable evaluation for your operations (requires Langfuse)
export ENABLE_AUTO_EVALUATION=true
```

### Configuration

**Essential Environment Variables**:

| Variable                       | Default                                        | Description                                  |
|--------------------------------|------------------------------------------------|----------------------------------------------|
| `ENABLE_OBSERVABILITY`         | `false`                                        | Enable/disable Langfuse tracing (`langfuse` profile) |
| `ENABLE_PHOENIX`               | `false`                                        | Enable/disable Phoenix trace export          |
| `PHOENIX_HOST`                 | `http://phoenix:6006` (Docker)                 | Phoenix server URL                            |
| `PHOENIX_PROJECT_NAME`         | `cyber-autoagent`                              | Project name stamped on traces               |
| `PHOENIX_API_KEY`              | _(empty)_                                      | Optional Phoenix API key                     |
| `ENABLE_AUTO_EVALUATION`       | `false`                                        | Enable automatic Ragas evaluation            |
| `LANGFUSE_HOST`                | `http://langfuse-web:3000`                     | Langfuse server URL                          |
| `CYBER_AGENT_EVALUATION_MODEL` | `us.anthropic.claude-sonnet-4-5-20250929-v1:0` | Model for evaluation                         |

### Evaluation Metrics

The system automatically evaluates four key metrics after each operation:

1. **Tool Selection Accuracy** (0.0-1.0): Strategic tool choice and sequencing
2. **Evidence Quality** (0.0-1.0): Comprehensive vulnerability documentation
3. **Answer Relevancy** (0.0-1.0): Alignment with security objectives
4. **Context Precision** (0.0-1.0): Effective use of previous findings

### Production Security

For production deployments, update security keys:

```bash
LANGFUSE_ENCRYPTION_KEY=$(openssl rand -hex 32)
LANGFUSE_SALT=$(openssl rand -hex 16)
LANGFUSE_ADMIN_PASSWORD=strong-password-here
```

## Installation & Deployment

> **[Complete Deployment Guide](docs/deployment.md)** - Docker, Kubernetes, production setup, and troubleshooting

### Prerequisites

**System Requirements**
- **Node.js**: Version 24+ required for React CLI interface
- **Python**: Version 3.12+ for local installation
- **Docker**: For containerized deployments
- **macOS Users**: Xcode Command Line Tools required

**React CLI Setup (Required for Interactive Mode)**
```bash
# Ensure Node.js 24+ is installed
node --version  # Should show v24.x.x or higher

# macOS users: Update Xcode tools if needed
sudo softwareupdate --install -a
sudo xcode-select --reset

# Install React CLI dependencies
cd src/modules/interfaces/react
npm install

# If installation fails, clear caches:
npm cache clean --force
rm -rf ~/.node-gyp
npm install
```

**Bedrock Provider**
```bash
# Option 1: Configure AWS credentials
aws configure
# Or set environment variables:
export AWS_ACCESS_KEY_ID=your_key
export AWS_SECRET_ACCESS_KEY=your_secret
export AWS_REGION=your_region

# Option 2: Use AWS Bedrock API key (bearer token)
export AWS_BEARER_TOKEN_BEDROCK=your_bearer_token
export AWS_REGION=your_region
```

> **Note**: Bearer token authentication is only supported with the native Bedrock provider. LiteLLM does not currently support AWS bearer tokens - use standard AWS credentials instead.

**LiteLLM Provider (Universal Gateway)**

LiteLLM supports 100+ model providers. Set the appropriate environment variables for your chosen provider:

```bash
# For OpenAI models (GPT-4, GPT-3.5, etc.)
export OPENAI_API_KEY=your_openai_key
# Usage: --model "openai/gpt-4"

# For Google models (Gemini)
export GEMINI_API_KEY=your_gemini_key
# Usage: --model "gemini/gemini-pro"

# For Azure OpenAI
export AZURE_API_KEY=your_azure_key
export AZURE_API_BASE=https://your-resource.openai.azure.com
export AZURE_API_VERSION=2024-02-15-preview
# Usage: --model "azure/your-deployment-name"

# For Hugging Face
export HUGGINGFACE_API_KEY=your_hf_key
# Usage: --model "huggingface/meta-llama/Llama-2-7b-chat-hf"
```

> **Important**: When using LiteLLM with Bedrock models, AWS bearer tokens (AWS_BEARER_TOKEN_BEDROCK) are NOT supported. Use standard AWS credentials only.

**Ollama Provider**
```bash
# Install Ollama
curl -fsSL https://ollama.ai/install.sh | sh

# Start service and pull models
ollama serve
ollama pull qwen3.6:27b
ollama pull llama3.2:3b
ollama pull mxbai-embed-large:latest
```

Ollama defaults to a context window size based on VRAM. This can be set at runtime using the OLLAMA_CONTEXT_LENGTH env
var or the the docker compose `.env` file.

```bash
export OLLAMA_CONTEXT_LENGTH=32768
```

The context window can be specified for a specific model by creating a derived model and setting the `num_ctx` parameter.

```bash
cat > Modelfile <<EOF
FROM qwen3-coder:30b-a3b-q8_0
PARAMETER num_ctx 32768
EOF

ollama create qwen3-coder-30b:32k -f Modelfile
```

Configure the system to use model `qwen3-coder-30b:32k`. Other models can have the context window extended in this way.

The recommended context window is 48KB (49152), 32KB can work. If memory constraints require lower, set the `MAX_TOKENS`
environment variable to 4096 or slightly lower to allow more input tokens.

As of August 2026, these models are known to work with varying degrees of success:
- qwen3.6:27b
- gemma4:26b
- gpt-oss:20b
- glm-4.7-flash (runs slow)
- qwen3-coder:30b
- qwen3:9b

### Docker Deployment (Recommended)

```bash
# Clone repository
git clone https://github.com/double16/Cyber-AutoAgent-ng.git
cd cyber-autoagent

# Build image
# (optional) docker build --pull --build-arg APT_PROXY=$APT_PROXY -f docker/Dockerfile.tools -t public.ecr.aws/bramblethorn/cyber-autoagent-ng/tools:latest .
docker build -f docker/Dockerfile -t cyber-autoagent .

# Using environment variables
docker run --rm \
  -e AWS_ACCESS_KEY_ID=${AWS_ACCESS_KEY_ID} \
  -e AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY} \
  -e AWS_BEARER_TOKEN_BEDROCK=${AWS_BEARER_TOKEN_BEDROCK} \
  -e AWS_REGION=${AWS_REGION:-us-east-1} \
  -v $(pwd)/outputs:/app/outputs \
  -v $(pwd)/tools:/app/tools \
  cyber-autoagent \
  --target "x.x.x.x" \
  --objective "Identify vulnerabilities" \
  --max-duration 60
```

### Local Installation

```bash
# Clone repository
git clone https://github.com/double16/Cyber-AutoAgent-ng.git
cd cyber-autoagent

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install Python dependencies
uv sync

# Install React CLI interface
cd src/modules/interfaces/react
npm install
cd ../../../..

# Optional: Install security tools (non-exhaustive list)
sudo apt install nmap nikto sqlmap gobuster  # Debian/Ubuntu
brew install nmap nikto sqlmap gobuster      # macOS

# Run with React CLI
cd src/modules/interfaces/react
npm start

# Or run Python directly
uv run python src/cyberautoagent.py \
  --target "http://testphp.vulnweb.com" \
  --objective "Comprehensive security assessment"
```

### Data Storage

**Unified Output Structure**:

| Data Type  | Location                            |
|------------|-------------------------------------|
| Evidence   | `./outputs/<target>/OP_<id>/`       |
| Logs       | `./outputs/<target>/OP_<id>/logs/`  |
| Reports    | `./outputs/<target>/OP_<id>/`       |
| Tools      | `./tools/`                          |
| Utils      | `./outputs/<target>/OP_<id>/utils/` |
| Memory     | `./outputs/<target>/memory/`        |

The unified structure organizes all artifacts under operation-specific directories with unique IDs (`OP_YYYYMMDD_HHMMSS`), making it easy to track and manage results from multiple assessment runs. All directories are created automatically.

### Command-Line Arguments

**Required Arguments**:
- `--objective`: Security assessment objective
- `--target`: Target system/network to assess (ensure you have permission!)

**Optional Arguments**:
- `--provider`: Model provider - `bedrock`, `ollama`, `litellm`, or `gemini`, default: bedrock
- `--module`: Security module, default: `web`; bundled modules also include `web_recon`, `threat_emulation`, `context_navigator`, and `code_security`
- `--ctf`: Enable CTF mode (flag capture) orthogonally to `--module`, also settable with `CYBER_CTF`. In CTF mode the default work selection is `impact` unless `--work-selection` or `CYBER_WORK_SELECTION` is set
- `--flag-format`: Python regular expression a flag must fully match (CTF mode)
- `--flag-length`: Exact flag length in characters (CTF mode)
- `--max-duration`: Optional duration budget in minutes
- `--max-tokens`: Optional total token budget
- `--max-cost`: Optional total cost budget
- `--model`: Model ID to use (default: remote=claude-sonnet-4-5, local=qwen3.6:27b)
- `--region`: AWS region for Bedrock, default: us-east-1
- `--verbose`: Enable verbose output with detailed debug logging
- `--confirmations`: Enable tool confirmation prompts (default: disabled)
- `--memory-mode`: Qdrant query scope - `operation` (current operation) or `shared` (same target across operations),
  default: `operation`
- `--keep-memory`: Keep memory data after operation completes (default: true)
- `--output-dir`: Custom output directory (default: ./outputs)
- `--mcp-enabled`: Enable MCP tools
- `--mcp-conns`: Provide JSON of MCP server, the same `mcp.connections` block present in the configuration file
- `--work-selection`: Next-task direction - `auto`, `coverage`, or `impact` (default: `auto`); overrides `CYBER_WORK_SELECTION`
- `--bug-bounty-header NAME=VALUE`: Add an HTTP marker header for authorized bug bounty traffic (repeatable)

### Bug Bounty Traffic Markers

Some programs require every request to include researcher marker headers such as `X-HackerOne-Research`, `X-Bugcrowd`, or a custom `User-Agent`. Configure them at startup:

```bash
python src/cyberautoagent.py \
  --target "https://example.com" \
  --objective "Authorized bug bounty testing" \
  --bug-bounty-header X-HackerOne-Research=username \
  --bug-bounty-header User-Agent=username@wearehackerone.com
```

The agent pre-applies these headers to browser traffic and adds them to tool guidance so `http_request`, shell tools, and MCP tools include the same markers.

### Usage Examples

```bash
# Basic Python Usage (Bedrock Provider)
python src/cyberautoagent.py \
  --target "http://testphp.vulnweb.com" \
  --objective "Find SQL injection vulnerabilities" \
  --provider bedrock \
  --max-duration 60

# Using LiteLLM with OpenAI
export OPENAI_API_KEY=your_key
python src/cyberautoagent.py \
  --target "http://testphp.vulnweb.com" \
  --objective "Security assessment" \
  --provider litellm \
  --model "openai/gpt-4o"

# Docker with full observability, evaluation and root access (for package installation)
docker run --rm \
  --user root \
  --network cyber-autoagent_default \
  -e AWS_ACCESS_KEY_ID=${AWS_ACCESS_KEY_ID} \
  -e AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY} \
  -e AWS_REGION=${AWS_REGION:-us-east-1} \
  -e LANGFUSE_HOST=http://langfuse-web:3000 \
  -e LANGFUSE_PUBLIC_KEY=cyber-public \
  -e LANGFUSE_SECRET_KEY=cyber-secret \
  -e ENABLE_AUTO_EVALUATION=true \
  -v $(pwd)/outputs:/app/outputs \
  -v $(pwd)/tools:/app/tools \
  cyber-autoagent:dev \
  --target "http://testphp.vulnweb.com" \
  --objective "Comprehensive SQL injection and XSS assessment" \
  --max-duration 30

# Using MCP
python src/cyberautoagent.py \
  --target "http://testphp.vulnweb.com" \
  --objective "Find SQL injection vulnerabilities" \
  --provider bedrock \
  --max-duration 60 \
  --mcp-enabled \
  --map-conns '[{"id":"mcp1","transport":"stdio","command":["python","-m","mymcp.server"]}]'
```

## Security

By default, the agent runs as a non-root user (`cyberagent`) for security. This limits the agent's ability to install additional tools on the fly during execution. If you need the agent to install packages dynamically, you can override this at container start:

```bash
# Small example, full command above
docker run --user root cyber-autoagent
```

**Note**: Running as root reduces security isolation but enables full system access for tool installation.

## Configuration

The agent uses a **centralized configuration system** defined in `src/modules/config/`. All settings can be customized through environment variables, with sensible defaults provided.

**Recent Improvements**:
- **Modular architecture** with organized agents/, config/, tools/, prompts/, and evaluation/ directories
- **Langfuse prompt management** for dynamic prompt loading and versioning
- **Unified output structure** for better organization (enabled by default)
- **Standardized paths** for logs, reports, and evidence collection
- **Enhanced memory management** with cross-operation persistence
- **Dedicated report agent** for improved report generation

Copy the example environment file and customize it for your needs:

```bash
cp .env.example .env
```

The `.env.example` file contains detailed configuration options with inline comments for all supported features including model providers, memory systems, and observability settings. Key environment variables include:

- `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_BEARER_TOKEN_BEDROCK`, `AWS_REGION` for remote mode (AWS Bedrock)
- `OLLAMA_HOST` for local mode (Ollama)
- `CYBER_AGENT_OUTPUT_DIR` for output management
- `CYBER_HEAP_MONITOR_AUTOSTART` to control diagnostic heap monitor autostart (`1` by default, set `0` to disable)
- `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` for observability
- `QDRANT_URL` and optional `QDRANT_API_KEY` for service-backed semantic memory

See `.env.example` for complete configuration options and usage examples.

### Workflow Health Configuration

| Variable                       | Default | Description                                                                                                                   |
|--------------------------------|---------|-------------------------------------------------------------------------------------------------------------------------------|
| `CYBER_INCOMPLETE_HEALTH_CAP`  | `0.99`  | Shared score ceiling for incomplete coverage and hard budget-limit termination. Natural health penalties are applied first.   |
| `CYBER_WORK_SELECTION`         | `auto`  | Next-task direction: `coverage` (ascending phases), `impact` (descending), or `auto` (coverage until remaining budget drops below 30%, then impact). Overrides by `--work-selection`; CTF mode defaults to `impact` when neither is set. |
| `CYBER_CTF`                    | `false` | Enable CTF mode, also settable with `--ctf`. Orthogonal to `--module`. |
| `CYBER_FLAG_FORMAT`            | _(unset)_ | Regular expression a flag must fully match in CTF mode, also settable with `--flag-format`. |
| `CYBER_FLAG_LENGTH`            | _(unset)_ | Exact flag length in characters in CTF mode, also settable with `--flag-length`. |

## Development & Testing

### Running Tests

This project uses `uv` for dependency management and testing:

```bash
# Run all tests
uv run pytest

# Run specific test file
uv run pytest tests/test_agent.py

# Run tests with verbose output
uv run pytest -v

# Run branch-aware coverage for Python files changed from main
uv run pytest --cov=src --cov-branch --cov-fail-under=80 --cov-report=json:coverage.json
uv run python .github/scripts/check-python-coverage-floor.py coverage.json \
  --min 80 --branch-min 80 --changed-from origin/main

# Run Stagehand smoke tests with real Chromium (opt-in; no Ollama server or API key needed)
UV_CACHE_DIR="$PWD/.uv-cache" uv run playwright install chromium
KMP_DUPLICATE_LIB_OK=TRUE UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest \
  tests/test_browser_stagehand_smoke.py -m browser --browser -v

# Run opt-in Ollama taxonomy compatibility tests (requires an installed local model)
uv run pytest -m ollama tests/test_taxonomy_ollama.py -v
```

## Project Structure

```
cyber-autoagent/
├── src/                       # Source code
│   ├── cyberautoagent.py      # Main entry point and CLI
│   └── modules/               # Core modules (modular architecture)
│       ├── agents/            # Agent implementations
│       │   ├── cyber_autoagent.py  # Shared runtime resources and Strands agent creation
│       │   ├── multi_agent_workflow.py # Python-owned workflow controller
│       │   └── report_agent.py     # Dedicated report generation
│       ├── config/            # Configuration management
│       │   ├── manager.py     # Centralized configuration system
│       │   └── environment.py # Environment setup and validation
│       ├── tools/             # Tool implementations
│       │   └── memory.py      # Qdrant semantic memory and SQLite workflow state
│       ├── prompts/           # Prompt management
│       │   ├── factory.py      # Prompt construction and module loading
│       │   └── templates/      # Base prompt templates
│       ├── evaluation/        # Evaluation system
│       │   └── evaluation.py  # Ragas evaluation metrics
│       ├── handlers/          # Callback handling and UI utilities
│       │   ├── base.py        # Base classes and constants
│       │   ├── callback.py    # Main ReasoningHandler class
│       │   ├── display.py     # Result display formatting
│       │   ├── tools.py       # Tool execution handling
│       │   ├── reporting.py   # Report generation utilities
│       │   └── utils.py       # UI utilities and analysis
│       ├── interfaces/
│       │   └── react/         # React terminal interface
│       └── operation_plugins/ # Security modules (web, web_recon, …)
├── docs/                      # Documentation
│   ├── architecture.md       # Agent architecture and tools
│   ├── memory.md             # Qdrant memory system
│   ├── observability.md      # Langfuse monitoring setup
│   └── deployment.md         # Docker and production deployment
├── docker/                   # Docker deployment files
│   ├── docker-compose.yml    # Agent + opt-in Langfuse/Phoenix profiles
│   └── Dockerfile            # Agent container build
├── pyproject.toml            # Dependencies and project config
├── uv.lock                   # Dependency lockfile
├── .env.example              # Environment configuration template
├── outputs/                  # Unified output directory (auto-created)
│   ├── qdrant/               # Shared physical semantic-memory database
│   ├── cyber_autoagent.db    # Shared application/workflow database
│   └── <target>/             # Target-specific organization
│       ├── OP_<id>/          # Operation-specific files
│       │   ├── security_assessment_report.md   # Final assessment report (when generated)
│       │   ├── security_assessment_report.json # Final assessment report data (when generated, can be used in other tools)
│       │   ├── cyber_operations.log            # Operation log
│       │   ├── artifacts/  # Ad-hoc files
│       │   └── tools/      # Custom tools created by agent
└── README.md                 # This file
```

Each running operation uses its `outputs/<target>/OP_<id>/` directory as the process working directory, so relative
artifact and tool paths stay inside that operation workspace.

### Key Files

| File                                    | Purpose                                       |
|-----------------------------------------|-----------------------------------------------|
| `src/cyberautoagent.py`                 | CLI entry point, observability setup          |
| `src/modules/agents/cyber_autoagent.py` | Strands agent creation, model configuration   |
| `src/modules/agents/multi_agent_workflow.py` | Python-owned phase/task workflow controller |
| `src/modules/agents/report_agent.py`    | Report generation agent                       |
| `src/modules/config/manager.py`         | Centralized configuration system              |
| `src/modules/tools/memory.py`           | Qdrant semantic memory and SQLite workflow state |
| `src/modules/evaluation/evaluation.py`  | Ragas evaluation system                       |
| `src/modules/prompts/factory.py`        | Prompt construction, module loading, and Langfuse integration |
| `.env.example`                          | Environment configuration template            |
| `docker/docker-compose.yml`             | Agent + opt-in observability profiles        |
| `docker/Dockerfile`                     | Agent container build                         |
| `docs/architecture.md`                  | Technical architecture deep dive              |

## Troubleshooting

### Common Issues

#### React CLI Installation Issues

**Node.js Version**
```bash
# Check Node.js version (must be 24+)
node --version

# Install Node.js 24+ via nvm
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.4/install.sh | bash
nvm install 24
nvm use 24
```

**macOS Build Errors**
```bash
# Update Xcode Command Line Tools
sudo softwareupdate --install -a
sudo xcode-select --reset

# Clear npm and node-gyp caches
npm cache clean --force
rm -rf ~/.node-gyp

# Reinstall
cd src/modules/interfaces/react
npm install
```

**Linux Build Errors**
```bash
# Install build essentials
sudo apt-get update
sudo apt-get install build-essential python3-dev

# Clear caches and reinstall
npm cache clean --force
cd src/modules/interfaces/react
npm install
```

#### AWS Credentials Not Found
```bash
# Option 1: Configure AWS CLI
aws configure

# Option 2: Set traditional environment variables
export AWS_ACCESS_KEY_ID=your_key
export AWS_SECRET_ACCESS_KEY=your_secret
export AWS_REGION=us-east-1

# Option 3: Use AWS Bedrock API key (bearer token)
export AWS_BEARER_TOKEN_BEDROCK=your_bearer_token
export AWS_REGION=us-east-1
```

#### Model Access Denied
```bash
# Request model access in AWS Console
# Navigate to: Amazon Bedrock > Model access > Request model access
```

#### Memory System Errors

> **See [Memory System Guide](docs/memory.md)** for complete storage configuration and troubleshooting.
```bash
# Filesystem-backed Qdrant is the default
ls -la ./outputs/qdrant

# Or configure a Qdrant service
export QDRANT_URL=http://localhost:6333
export QDRANT_API_KEY=optional_secret
```

#### Tool Not Found Errors
```bash
# Install missing security tools
sudo apt install nmap nikto sqlmap gobuster  # Debian/Ubuntu
brew install nmap nikto sqlmap gobuster      # macOS
```

#### Ollama Issues (Local Mode)

**Ollama Server Not Running**
```bash
# Start Ollama service
ollama serve

# Check if running
curl http://localhost:11434/api/version
```

**Required Models Missing**
```bash
# Pull required models
ollama pull qwen3.6:27b
ollama pull mxbai-embed-large:latest

# List available models
ollama list
```

**Connection Errors**
```bash
# Check Ollama is accessible
curl -X POST http://localhost:11434/api/generate \
  -H "Content-Type: application/json" \
  -d '{"model": "qwen3.6:27b", "prompt": "test", "stream": false}'
```

**Docker Networking (Local Mode)**
Cyber-AutoAgent automatically detects the correct Ollama host for your environment:

```bash
# Ensure Ollama is running on your host
ollama serve

# Test connection from host
curl http://localhost:11434/api/version
```


**Performance Issues**
```bash
# Monitor resource usage
htop  # Check CPU/Memory during execution

# For better performance, consider:
# - Using smaller models (e.g., llama3.1:8b instead of 70b)
# - Allocating more RAM to Ollama
# - Using GPU acceleration if available
```

#### macOS duplicate dynamic library loading errors
```bash
# Accept for embedding libraries
export KMP_DUPLICATE_LIB_OK=TRUE

# Diagnose which libraries are loading
export DYLD_PRINT_LIBRARIES=1
export DYLD_PRINT_RPATHS=1
```

## Contributing

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'Add amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Legal Notice

This tool is provided for educational and authorized security testing purposes only. Users are solely responsible for ensuring they have proper authorization before testing any systems. The authors assume no liability for misuse or any damages that may result from using this software.

## Acknowledgments

- [Strands Framework](https://github.com/anthropics/strands) - Agent orchestration & swarm intelligence
- [AWS Bedrock](https://aws.amazon.com/bedrock/) - Foundation model access
- [Ollama](https://ollama.ai) - Local model inference
- [Qdrant](https://qdrant.tech/) - Vector database for semantic memory
---

**Remember: With great power comes great responsibility. Use this tool ethically and legally.**

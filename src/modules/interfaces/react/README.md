# React Terminal Interface

Cyber-AutoAgent's React-based terminal interface provides real-time streaming of agent operations with event-driven architecture and minimal parsing overhead.

## Architecture Overview

The interface implements a thin presentation layer over the Python agent core, maintaining separation between execution logic and user interface concerns.

```mermaid
graph TB
    A[React CLI Layer] --> B[Event Parser]
    B --> C[Docker Service]
    C --> D[Python Agent Container]

    D --> E[stdout Stream]
    E --> F[Event Protocol]
    F --> B

    B --> G[State Manager]
    G --> H[UI Components]

    style A fill:#e3f2fd,stroke:#333,stroke-width:2px
    style D fill:#fff3e0,stroke:#333,stroke-width:2px
    style G fill:#e8f5e8,stroke:#333,stroke-width:2px
```

## Core Components

### Event Protocol

The interface communicates with the Python agent through structured events emitted via stdout:

```typescript
interface CyberEvent {
  type: 'tool_start' | 'tool_output' | 'reasoning' | 'progress_update';
  timestamp: string;
  data: EventData;
}
```

### State Management

Application state follows a unidirectional data flow pattern:

```mermaid
sequenceDiagram
    participant Docker
    participant Parser
    participant Store
    participant UI

    Docker->>Parser: stdout events
    Parser->>Store: dispatch(event)
    Store->>UI: state update
    UI->>UI: re-render
```

### Service Layer

**DirectDockerService**: Spawns and manages Python agent containers
- Process lifecycle management
- Stream buffering and event extraction
- Error handling and recovery

**PythonExecutionService**: Alternative local execution adapter
- Direct Python subprocess execution
- Development mode support
- Identical event protocol

## Installation

```bash
# Install dependencies
npm install

# Build TypeScript
npm run build

# Run interface
npm start
```

## Interactive Commands

```bash
target https://testphp.vulnweb.com
execute focus on OWASP Top 10
continue OP_20260320_101501
continue OP_20260320_101501 reset-phases 3,5-
report OP_20260320_101501
```

`continue` and `report` can omit the operation ID to use the latest previous operation for the configured target.

## Configuration

Configuration persists to `~/.cyber-autoagent/config.json`:

**Provider Options:**
- AWS Bedrock (remote execution)
- Ollama (local models)
- LiteLLM (universal gateway)

**Runtime Parameters:**
- Required maximum duration, with optional token and cost budgets
- Model selection
- Memory persistence mode
- Observability endpoints

## Project Structure

```
src/
├── components/
│   ├── Terminal.tsx          # Event rendering
│   ├── StreamDisplay.tsx     # Output formatting
│   └── ConfigEditor.tsx      # Configuration UI
├── services/
│   ├── DirectDockerService.ts    # Container execution
│   ├── PythonExecutionService.ts # Local execution
│   └── MemoryService.ts          # Memory queries
├── stores/
│   └── configStore.ts        # Persistent configuration
└── types/
    └── events.ts             # Event definitions
```

## Design Principles

**Minimal Parsing**: Events stream from Python with minimal interpretation
- Structured JSON events via `__CYBER_EVENT__` protocol
- Direct passthrough of tool outputs
- No business logic in presentation layer

**State Isolation**: React state limited to UI concerns
- Agent execution state remains in Python
- Interface reflects rather than controls
- Configuration persists independently

**Performance**: Optimized for long-running operations
- Event buffering and batch processing
- Efficient re-render patterns
- Memory-bounded output retention

## Event Protocol

The Python agent emits structured events through stdout:

```
__CYBER_EVENT__{"type":"tool_start","tool_name":"shell","tool_input":{...}}__CYBER_EVENT_END__
```

Event types handled by interface:
- `tool_start`: Tool invocation with parameters
- `tool_output`: Tool execution results
- `task_started` / `task_deferred` / `task_done`: Workflow lifecycle events; deferral keeps work pending for
  continuation, while completion includes finding-validation resolution
- `reasoning`: Agent decision-making context
- `progress_update`: Progress boundary; `step` is internal sequence metadata, `progressPercent` is budget usage, and
  optional `health` supplies a compact colored workflow-health score and band in the stream and persistent footer
- `plan_validation`: Plan draft and critic-validation telemetry with cycle/stage/outcome and bounded feedback
  summaries; prompts, drafts, and raw model responses are excluded
- `metrics_update`: Token usage, costs and budget usage

Typed memory tools are rendered according to their purpose. `store_finding` is shown as a candidate awaiting
verification, while a finding-validation `task_done` event reports either `verified` or `validation_failure`.

## Testing

```bash
# Run test suite
npm test

# Watch mode for development
npm run test:watch

# Coverage report
npm run test:coverage

# Type checking
npm run typecheck
```

## Environment Integration

Environment variables passed to Python container:

| Variable             | Purpose                                |
|----------------------|----------------------------------------|
| `AWS_REGION`         | Bedrock provider region                |
| `PYTHONUNBUFFERED=1` | Immediate stdout flush                 |
| `FORCE_COLOR=1`      | ANSI color preservation                |
| `LANGFUSE_HOST`      | Observability endpoint                 |
| `ENABLE_PHOENIX`     | Enable Phoenix trace export (opt-in)   |
| `PHOENIX_HOST`       | Phoenix server URL                     |
| `PHOENIX_PROJECT_NAME` | Project name stamped on traces       |
| `PHOENIX_API_KEY`    | Optional authenticated Phoenix access  |

## Troubleshooting

**Docker connectivity**: Verify Docker daemon is running and accessible
**Module loading**: Check module paths are correctly mounted to container
**Event parsing**: Ensure Python agent uses matching event protocol version

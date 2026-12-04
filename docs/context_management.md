# Context Management

## Abstract

Language models have finite conversation windows. During long security assessments that run for hours with hundreds of tool executions, the conversation can quickly exceed these limits. Cyber-AutoAgent solves this through automated context management that monitors token usage, compresses large outputs, removes old messages, and saves complete evidence to disk.
The system guarantees operational continuity under context pressure while preserving evidence integrity for forensic reporting.

## System Architecture

### Reduction Layer Hierarchy

The context management system employs a five-layer reduction cascade (Layer 0-4), where each layer activates only when preceding layers prove insufficient:

```mermaid
graph TD
    A[Tool Execution] --> B{Output Size Analysis}
    B -->|"> 10KB"| C["Layer 0: Artifact Externalization<br/>(ToolRouterHook)"]
    B -->|"≤ 10KB"| D[Conversation Integration]

    C --> D
    D --> E{Token Budget Check}

    E -->|"< 65% capacity"| F[Continue Execution]
    E -->|"≥ 65% capacity"| G[Initiate Reduction]

    G --> H["Layer 1: Tool Result Compression<br/>(threshold: 10K chars, aligned with L0)"]
    H --> I["Layer 2: Sliding Window<br/>(window: 100 messages)"]
    I --> J["Layer 3: LLM Summarization<br/>(ratio: 30%)"]
    J --> K["Layer 4: Escalation<br/>(max 2 passes, 30s budget)"]

    K --> F

    style B fill:#fbbf24,stroke:#333,stroke-width:2px
    style C fill:#083344,stroke:#22d3ee,color:#e0f2fe
    style E fill:#fbbf24,stroke:#333,stroke-width:2px
    style G fill:#0f172a,stroke:#818cf8,color:#f8fafc
```

**Layer Summary:**

| Layer | Component                        | Trigger               | Action                                  |
|-------|----------------------------------|-----------------------|-----------------------------------------|
| 0     | ToolRouterHook                   | Output > 10KB         | Externalize; return reference and metadata |
| 1     | LargeToolResultMapper            | Tool result > 10KB    | Compress with metadata                  |
| 2     | SlidingWindowConversationManager | Messages > window     | Remove oldest (preserve tool pairs)     |
| 3     | SummarizingConversationManager   | Layer 2 overflow      | LLM-based summarization                 |
| 4     | PromptBudgetHook                 | > 90% after reduction | Additional reduction passes             |

### Event-Driven Execution Model

Context management integrates with the Strands SDK event loop through hook callbacks:

```mermaid
sequenceDiagram
    participant Tool as Tool Executor
    participant Router as ToolRouterHook
    participant Budget as PromptBudgetHook
    participant Manager as MappingConversationManager
    participant Agent as Agent Instance

    Tool->>Router: AfterToolCallEvent (large output)
    Router->>Router: Evaluate size threshold (>10KB)
    Router->>Router: Persist to artifacts/
    Router->>Agent: Inject summary with artifact reference

    Agent->>Budget: BeforeModelCallEvent
    Budget->>Budget: Strip reasoning content blocks
    Budget->>Manager: apply_management(agent)
    Budget->>Budget: Estimate token consumption

    alt Token usage ≥ 65% of limit
        Budget->>Manager: reduce_context(agent)
        Manager->>Manager: Layer 1: Compress tool results
        Manager->>Manager: Layer 2: Apply sliding window

        alt ContextWindowOverflowException
            Manager->>Manager: Layer 3: Generate summary
        end

        alt Token usage ≥ 90% post-reduction
            Manager->>Manager: Layer 4: Escalation passes
        end

        Manager-->>Agent: Context reduced in-place
    end

    Agent->>Agent: Proceed with model invocation
```

## SDK Contract Compliance

The system implements the Strands SDK `ConversationManager` interface with these key requirements:

| Contract                 | Requirement                                                                                  |
|--------------------------|----------------------------------------------------------------------------------------------|
| **Message Modification** | Must use `agent.messages[:] = new` (in-place), not `agent.messages = new`                    |
| **Removal Tracking**     | `removed_message_count` must reflect total messages removed (used as session restore offset) |
| **State Serialization**  | `get_state()` must include `__name__` for class validation                                   |
| **Hook Events**          | `AfterToolCallEvent.result` must be replaced, not mutated                                    |

## Component Specification

### ToolRouterHook

Intercepts tool execution events to manage output sizes before conversation integration.

| Attribute                | Value                                       |
|--------------------------|---------------------------------------------|
| **Location**             | `modules/handlers/tool_router.py`           |
| **SDK Events**           | `AfterToolCallEvent`                        |
| **Truncation Threshold** | 30,000 characters                           |
| **Artifact Threshold**   | 10,000 characters                           |
| **Artifact Retention**   | 100 most recent per session                 |

**Responsibilities**:
- Bound inline output when artifact persistence is unavailable
- Externalize large outputs to timestamped artifact files
- Return complete artifact references, IDs, and sizes without inline body previews
- Preserve small sibling content blocks and result metadata

Workers reuse the returned artifact directly for processing. For direct inspection, request bounded excerpts
with artifact read or search tools rather than reconstructing source data from tool messages. These tools
carry a code-owned bounded-inline declaration: their excerpts bypass the lower artifact threshold but stay
within the normal maximum character ceiling, including pagination metadata. The router honors declarations
on registered tool objects, so runtime tools can opt in without tool-name exceptions.

### PromptBudgetHook

Enforces token budget constraints through proactive monitoring and reactive reduction.

| Attribute                | Value                                         |
|--------------------------|-----------------------------------------------|
| **Location**             | `modules/handlers/conversation_budget.py`     |
| **SDK Events**           | `BeforeModelCallEvent`, `AfterModelCallEvent` |
| **Reduction Threshold**  | 65% of context limit                          |
| **Escalation Threshold** | 90% of context limit                          |
| **Warning Threshold**    | 80% (no reductions recorded)                  |

**Execution Sequence**:
1. Strip `reasoningContent` blocks for non-reasoning models
2. Invoke `conversation_manager.apply_management(agent)` proactively
3. Execute `_ensure_prompt_within_budget(agent)` for threshold enforcement
4. Clean up transient attributes post-invocation

### MappingConversationManager

Implements the Strands SDK `ConversationManager` interface with multi-layer reduction strategies.

| Attribute        | Value                                               |
|------------------|-----------------------------------------------------|
| **Location**     | `modules/handlers/conversation_budget.py`           |
| **Base Class**   | `SummarizingConversationManager`                    |
| **Pattern**      | Shared singleton across agent hierarchy             |
| **SDK Contract** | In-place modification via `agent.messages[:] = new` |

Cyber-AutoAgent uses this manager as the authoritative conversation manager for stateless models. It also enables
the Strands SDK proactive compression hook and first-message pinning so SDK token projection can trigger reductions
without replacing project-specific behavior.

**Interface Methods**:

```python
def apply_management(self, agent: Agent, **kwargs) -> None:
    """Proactive context management after each event loop cycle."""

def reduce_context(self, agent: Agent, e: Optional[Exception] = None, **kwargs) -> None:
    """Reactive context reduction on overflow or threshold breach."""

def get_state(self) -> dict[str, Any]:
    """Serialize manager state for session persistence."""

def restore_from_session(self, state: dict[str, Any]) -> Optional[list[Message]]:
    """Restore state and optionally return messages to prepend."""
```

### LargeToolResultMapper

Stateless message mapper implementing the SDK `MessageMapper` protocol for tool result compression.

| Attribute                 | Value                                     |
|---------------------------|-------------------------------------------|
| **Location**              | `modules/handlers/conversation_budget.py` |
| **Compression Threshold** | 10,000 characters                         |
| **Truncation Target**     | 8,000 characters                          |
| **Sample Limit**          | 3 key-value pairs for JSON                |

**Compression Metadata Structure**:
```python
@dataclass
class CompressionMetadata:
    compressed: bool
    original_size: int
    compressed_size: int
    compression_ratio: float
    content_type: str  # "text", "json", "mixed"
    n_original_keys: Optional[int]
    sample_data: Optional[dict]
```

## Token Estimation Model

### Overhead Constants

Token estimation must account for content not present in `agent.messages`:

| Component        | Token Overhead    | Rationale                                     |
|------------------|-------------------|-----------------------------------------------|
| System Prompt    | 8,000 tokens      | Execution prompts, tool guides, phase context |
| Tool Definitions | 3,000 tokens      | JSON schema for registered tools              |
| Message Metadata | 50 tokens/message | Role markers, structural tokens               |

**Estimation Formula**:
```
total_tokens = SYSTEM_OVERHEAD + TOOL_OVERHEAD + (N × MESSAGE_OVERHEAD) + (chars / ratio)
             = 8000 + 3000 + (N × 50) + (total_chars / char_token_ratio)
```

### Model-Specific Character-to-Token Ratios

Different tokenizers exhibit varying compression characteristics:

| Model Family  | Provider           | Ratio  | Tokenizer             |
|---------------|--------------------|--------|-----------------------|
| Claude        | Anthropic, Bedrock | 3.7    | Claude tokenizer      |
| GPT-4/5       | OpenAI, Azure      | 4.0    | tiktoken (cl100k)     |
| Kimi K2       | Moonshot           | 3.8    | Custom BPE            |
| Gemini        | Google, Vertex     | 4.2    | SentencePiece         |
| Default       | Other              | 3.7    | Conservative estimate |

Ratios are resolved dynamically via models.dev integration with result caching.

### Proactive vs Reactive Thresholds

| Threshold               | Percentage         | Trigger                          |
|-------------------------|--------------------|----------------------------------|
| Proactive Compression   | 70% of window size | `apply_management()`             |
| Budget Reduction        | 65% of token limit | `_ensure_prompt_within_budget()` |
| Warning (no reductions) | 80% of token limit | Diagnostic logging               |
| Escalation              | 90% of token limit | Additional reduction passes      |
| Maximum                 | 98% of token limit | Hard ceiling                     |

### Output Exhaustion and Reasoning Loops

Prompt-window overflow and output exhaustion are separate conditions:

- `ContextWindowOverflowException` means the model input exceeded its resolved context window. Conversation-budget
  reduction handles this condition.
- `MaxTokensReachedException` means one model response exhausted its configured output allowance. The workflow
  classifies the incomplete response as ordinary truncation or a repetitive reasoning loop.

Incomplete max-token responses are untrusted and are not compressed back into conversation history. JSON-producing
roles retry from the original contract, task creators use bounded turns in one retained conversation, and task executors
retain completed tool interactions while discarding only the incomplete assistant tail. A task executor receives one
controller-directed retry; repeated exhaustion becomes a task `partial_failure` rather than ending the operation.

## Multi-Layer Reduction System

### Layer 0: Artifact Externalization

Intercepts large tool outputs before conversation integration, persisting full output to disk while injecting a preview into the conversation.

**Trigger**: Tool output exceeds 10,000 characters

**Output**: `artifacts/<tool>_<timestamp>_<uuid>.log` with inline preview reference

### Layer 1: Tool Result Compression

Selectively compresses tool results exceeding the compression threshold while preserving semantic content.

**Trigger Conditions**:
- Tool result content exceeds 10,000 characters
- Message resides within the prunable range (excludes preservation zones)

**Compression Operations**:

| Content Type  | Strategy         | Output                                    |
|---------------|------------------|-------------------------------------------|
| Text          | Head truncation  | First 8,000 chars + size indicator        |
| JSON Object   | Key sampling     | First 3 keys (100 char values) + metadata |
| JSON Array    | Element sampling | First 3 elements + length indicator       |

**Preservation Zones**:
- **Initial Zone**: First N messages (`preserve_first`, default: 1)
- **Recent Zone**: Last M messages (`preserve_last`, dynamically scaled)
- **Prunable Range**: Messages between zones eligible for compression

**Dynamic Preservation Scaling**:
```python
preserve_last = max(8, int(window_size * 0.15))  # 15% of window, minimum 8
total_preserved = min(preserve_first + preserve_last, int(window_size * 0.5))  # Cap at 50%
```

### Layer 2: Sliding Window

Maintains bounded conversation length by removing oldest messages while preserving tool execution pairs.

**Configuration**:
- Window size: 100 messages (configurable via `CYBER_CONVERSATION_WINDOW`)
- Prune target: 90% of window (leaves room for new messages)

**Tool Pair Constraint**:
The system ensures `toolUse` blocks are never orphaned from their corresponding `toolResult`:
```
Cannot remove: toolResult without preceding toolUse
Cannot remove: toolUse without following toolResult (unless terminal)
```

The first-message preservation policy is implemented with the SDK `pin_first` mechanism, with custom restoration
logic still applied for active task, evidence, and plan markers.

### Layer 3: LLM Summarization

Condenses historical conversation segments via model-based summarization when sliding window reduction is insufficient.

**Trigger Conditions**:
- `ContextWindowOverflowException` raised by Layer 2
- Conversation exceeds model limits after window application

**Summarization Parameters**:
- Target ratio: 30% of conversation (oldest messages)
- Preservation: Recent messages retained verbatim
- Output: Single summary message prepended to reduced conversation

### Layer 4: Escalation

Emergency reduction protocol when preceding layers fail to achieve target capacity.

**Escalation Parameters**:
- Maximum passes: 2 additional reduction cycles
- Time budget: 30 seconds total
- Target threshold: Below 90% of token limit

**Termination Conditions**:
1. Token usage falls below 90% threshold
2. Maximum passes exhausted
3. Time budget exceeded

## Strands SDK Context Integration

For stateless models, Cyber-AutoAgent passes both its custom `conversation_manager` and a Strands SDK
`context_manager` facade to `Agent`. Strands gives precedence to the supplied conversation manager, so
`MappingConversationManager` continues to enforce Cyber-AutoAgent's preservation, reasoning cleanup, tool-result
compression, telemetry, and escalation rules.

The SDK facade is still useful because it attaches SDK context plugins, including the context offloader used by
`context_manager="auto"`. This provides SDK-native offloading of oversized tool results before they enter model
context, while leaving the Cyber-AutoAgent reduction cascade intact.

Stateful models are different: if a model reports `stateful=True`, Cyber-AutoAgent does not pass either
`conversation_manager` or `context_manager`. Strands uses `NullConversationManager` because the model provider
manages conversation state server-side.

`CYBER_SDK_CONTEXT_MANAGER` controls this integration:

| Value                       | Behavior                                                                     |
|-----------------------------|------------------------------------------------------------------------------|
| `auto`                      | Default. Enables SDK context offloader/plugins while keeping custom manager. |
| `agentic`                   | Enables SDK agentic context tools for experimentation.                       |
| `false`, `none`, `off`, `0` | Disables the SDK context-manager facade; only Cyber-AutoAgent manager runs.  |

## Artifact Externalization

### Storage Hierarchy

```
outputs/<target>/<operation>/
├── artifacts/
│   ├── <tool>_<timestamp>_<uuid>.log
│   ├── <tool>_<timestamp>_<uuid>.log
│   └── ...
├── logs/
│   └── cyber_operations.log
└── security_assessment_report.md
└── security_assessment_report.json
```

### Artifact Lifecycle

| Phase     | Action                                            |
|-----------|---------------------------------------------------|
| Creation  | Atomic write with UUID collision retry            |
| Naming    | `{tool_name}_{YYYYMMDD_HHMMSS}_{uuid6}.log`       |
| Cleanup   | Retain 100 most recent, remove on threshold (150) |
| Reference | Relative path injected into conversation          |

### Inline Preview

Artifact references include immediate context for LLM comprehension:
```
[Tool output: 125,432 chars total | Preview: 25,000 chars below | Full: artifacts/nmap_20241124_143022_a1b2c3.log]

<first 25,000 characters>

[Artifact head - 4000 chars:]
<artifact preview>

[Complete output saved to: artifacts/nmap_20241124_143022_a1b2c3.log]
```

Shell capture drains output in 64 KiB chunks, retaining a 32 KiB preview and at most
16 MiB per stdout/stderr artifact. Excess bytes are discarded with an explicit notice.
Continuous browser HAR output uses two-space indentation. Browser response body APIs
still buffer full bodies before serialization.

## Configuration Reference

### Environment Variables

#### Token Budget Controls

| Variable                            | Default | Description                                                                                                           |
|-------------------------------------|---------|-----------------------------------------------------------------------------------------------------------------------|
| `CYBER_CONTEXT_LIMIT`               | No      | Maximum context window size in tokens. Used to clamp context window or when provider-specific limits are unavailable. |
| `CYBER_PROMPT_TELEMETRY_THRESHOLD`  | 0.85    | Reduction trigger threshold (85%)                                                                                     |
| `CYBER_PROMPT_CACHE_RELAX`          | 0.1     | Threshold relaxation when prompt caching active                                                                       |

#### Tool Result Handling

| Variable                                    | Default        | Description                                                                           |
|---------------------------------------------|----------------|---------------------------------------------------------------------------------------|
| `CYBER_TOOL_COMPRESS_TRUNCATE`              | 8,000          | Compression target size (characters)                                                  |
| `CYBER_TOOL_MAX_RESULT_CHARS`               | 10% of context | Conversation truncation limit                                                         |
| `CYBER_TOOL_RESULT_ARTIFACT_THRESHOLD`      | 10,000         | Artifact externalization trigger                                                      |
| `CYBER_TOOL_REPEAT_THRESHOLD`               | 3              | Reuse results after this many exact cycle repetitions; `0` disables the guard.        |
| `CYBER_TOOL_REPEAT_MAX_CYCLE_LENGTH`        | 8              | Maximum number of calls in a detected repeating cycle; must be at least `1`.          |
| `CYBER_TOOL_RECOVERY_MAX_POLICY_VIOLATIONS` | 2              | Repeated blocked recovery calls before the task executor is stopped; minimum `1`.     |
| `CYBER_TOOL_RECOVERY_MAX_CORRECTIONS`       | 2              | Changed retries allowed for one failed task invocation; minimum `1`.                  |
| `CYBER_TASK_CREATOR_MAX_CORRECTIONS`        | 6              | Retained task-creation correction turns after the initial rejected call; minimum `0`. |
| `CYBER_TASK_ACCEPTANCE_MAX_CORRECTIONS`     | 2              | Retained acceptance correction turns after the initial rejected call; minimum `0`.    |

The repeat guard is scoped to one agent invocation and detects exact contiguous cycles, including a single unchanged
call or alternating calls such as `A, B, A, B, A, B`. It reuses the most recent completed result for the matching call
and allows one model recovery turn. If the model continues the same cycle, the guard reuses the next matching result
and stops only that agent as a normal completion. The workflow carries the exact normalized loop signature across
retained task-executor cycles, permits at most one materially different recovery action, and terminates the task if
another loop occurs. A new task is not created unless Python has a separately justified replacement procedure with
explicit `replacement_of` lineage.

The provider-configured or detected context window is applied directly to every Strands model and is the same value
used by prompt budgeting and proactive compression. There is no application-level 48,000-token default; 48,000 is one
possible configured or detected model capacity. Ollama requests also receive the resolved value as `num_ctx`.

Calls canceled by policy hooks remain in repeat detection but are excluded from cached-result reuse because their error
result describes a controller decision rather than an executed tool. A canceled cycle stops at the configured repeat
threshold; executed cycles retain the cached-result recovery turn. Tool completion events expose `outcome` and
`executed` fields so consumers can distinguish command errors from input validation failures and policy blocks.

#### Conversation Preservation

| Variable                             | Default | Description                                                               |
|--------------------------------------|---------|---------------------------------------------------------------------------|
| `CYBER_CONVERSATION_WINDOW`          | 100     | Sliding window size (messages)                                            |
| `CYBER_CONVERSATION_PRESERVE_FIRST`  | 1       | Initial messages to preserve                                              |
| `CYBER_CONVERSATION_PRESERVE_LAST`   | 5       | Recent messages to preserve (reduced from 12 to prevent pruning deadlock) |
| `CYBER_SDK_CONTEXT_MANAGER`          | `false` | Strands SDK context facade for stateless models.                          |

## Prompt Caching Integration

### Mechanism

The system constructs prompts as `SystemContentBlock[]` with cache point hints for providers supporting prompt caching (Anthropic via LiteLLM, Bedrock):

```json
[
  {"text": "<composed system prompt>"},
  {"cachePoint": {"type": "default"}}
]
```

### Provider Behavior

| Provider            | Caching Support | Fallback            |
|---------------------|-----------------|---------------------|
| Bedrock             | Supported       | N/A                 |
| LiteLLM (Anthropic) | Supported       | N/A                 |
| Other               | Ignored         | Plain string prompt |

### Threshold Relaxation

When prompt caching is active (`_prompt_cache_hit` or `CYBER_PROMPT_CACHE_HINT=true`), the reduction threshold is relaxed by `PROMPT_CACHE_RELAX` (default: 10%) to avoid premature reductions that would invalidate cache entries.

## Session Persistence

The conversation manager state is serialized via `get_state()` and restored via `restore_from_session()`. The `removed_message_count` field is critical—it serves as an offset when the SDK restores messages from session storage, ensuring removed messages are properly skipped.

## Diagnostic Framework

### Log Messages

| Pattern                                                 | Level   | Indicates                                |
|---------------------------------------------------------|---------|------------------------------------------|
| `TOKEN ESTIMATION FAILED: agent.messages is None`       | WARNING | Messages not initialized                 |
| `TOKEN ESTIMATION FAILED: agent.messages is not a list` | WARNING | Invalid message type                     |
| `TOKEN ESTIMATION: agent.messages is empty`             | INFO    | Valid empty state                        |
| `TOKEN ESTIMATION ERROR: Exception during estimation`   | ERROR   | Estimation failure with traceback        |
| `BUDGET CHECK FALLBACK: Using telemetry tokens`         | INFO    | Estimation failed, using telemetry proxy |
| `BUDGET CHECK ABORT: No estimation and no telemetry`    | ERROR   | Complete budget enforcement failure      |
| `THRESHOLD EXCEEDED: context=X, threshold=Y`            | WARNING | Reduction triggered                      |
| `LAYER 2 COMPRESSION: Compressing N tool result(s)`     | INFO    | Compression applied                      |
| `Context reduced via X manager: messages A->B`          | INFO    | Reduction complete                       |

### Fallback Behavior

When token estimation fails, the system degrades gracefully:

1. **Primary**: Character-based estimation with model-specific ratios
2. **Secondary**: SDK telemetry (`event_loop_metrics.accumulated_usage.inputTokens`)
3. **Tertiary**: Operation continues without budget enforcement (logged as ERROR)

## Operational Characteristics

### Performance Bounds

| Operation              | Complexity          | Typical Latency  |
|------------------------|---------------------|------------------|
| Token estimation       | O(n) messages       | < 10ms           |
| Layer 1 compression    | O(n) content blocks | < 50ms           |
| Layer 2 sliding window | O(1) slice          | < 1ms            |
| Layer 3 summarization  | O(tokens) LLM call  | 2-10s            |
| Layer 4 escalation     | O(passes × layers)  | ≤ 30s            |

### Memory Considerations

- Message modification occurs in-place (`agent.messages[:] = new`)
- Deep copy used only for compression to prevent aliasing
- Artifact cleanup prevents unbounded disk growth
- Reduction history capped at 5 events per agent

## Troubleshooting

### Symptoms and Resolutions

| Symptom                  | Likely Cause               | Resolution                                                                                      |
|--------------------------|----------------------------|-------------------------------------------------------------------------------------------------|
| Tokens grow unbounded    | Estimation failure         | Check for `TOKEN ESTIMATION FAILED` logs; verify context window size; set `CYBER_CONTEXT_LIMIT` |
| Reductions ineffective   | Preservation overlap       | Reduce `CYBER_CONVERSATION_PRESERVE_LAST`; verify prunable range exists                         |
| Budget checks not firing | Hook registration failure  | Verify `HOOK REGISTRATION: PromptBudgetHook` in logs                                            |
| Layer 2 never triggers   | Artifact threshold too low | Verify `CYBER_TOOL_RESULT_ARTIFACT_THRESHOLD` (default: 10,000); compression is 4x this value   |
| Excessive log volume     | LiteLLM DEBUG logging      | Verify `logger.py` silences LiteLLM at WARNING level                                            |

### Validation Commands

```bash
# Verify token estimation
grep "TOKEN ESTIMATION" logs/cyber_operations.log | tail -20

# Check reduction activity
grep "Context reduced" logs/cyber_operations.log | wc -l

# Monitor compression triggers
grep "LAYER 2 COMPRESSION" logs/cyber_operations.log

# Verify hook registration
grep "HOOK REGISTRATION" logs/cyber_operations.log
```

## References

- Strands SDK: `ConversationManager` interface, `MessageMapper` protocol, Hook events
- models.dev: Provider-specific token limits and ratios

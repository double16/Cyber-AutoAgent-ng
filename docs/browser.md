# Browser integration

The browser tools combine Stagehand's model-driven interactions with Playwright's browser
control and evidence APIs. Dependency bounds are `stagehand>=4.5.0,<5` and
`playwright>=1.61.0,<2`; these bounds are not a compatibility matrix for arbitrary Chromium builds.

## Components and ownership

```mermaid
flowchart TD
    A[Agent tools and authentication replay] --> B[BrowserService]
    B --> C[Dedicated browser loop and operation lock]
    C --> D[BrowserSession]
    D --> E[Stagehand act and observe]
    D --> F[Playwright over CDP]
    E --> G[Shared Chromium target]
    F --> G
    E --> H[GenerateCallback]
    H --> I[Ollama or LiteLLM]
    F --> J[HTML, screenshots, downloads and HAR]
    H --> K[Redacted diagnostics and usage accounting]
```

| Component | Responsibility |
| --- | --- |
| [`browser.py`](../src/modules/tools/browser.py) | Agent tools, lazy initialization, serialized operations, recovery, metadata and interaction receipts. |
| [`browser_stagehand.py`](../src/modules/tools/browser_stagehand.py) | Chromium lifecycle, shared target, provider callback, inference deadlines and continuous capture. |
| [`browser_har.py`](../src/modules/tools/browser_har.py) | Disk-spooled entries and atomic, indented HAR publication. |
| [`login_replay.py`](../src/modules/tools/login_replay.py) | Typed authentication actions and associated request evidence. |

`BrowserService` owns a dedicated asyncio loop on a background thread. Calls are dispatched
there and serialized with an operation lock. Nested calls already inside an operation run
without reacquiring the lock. This keeps browser objects on their owning loop and prevents
concurrent tools from changing the working page.

`BrowserSession` launches headless Chromium through Stagehand's `local_browser`, using the
executable installed by Playwright. Playwright connects over CDP. The session matches the
Chromium target ID to select exactly the same page in both clients, rather than assuming the
first page is correct. The viewport is explicitly set to 1280 × 720.

With an artifacts directory, the session retains a profile, saved session state, downloads,
Chromium output and network evidence. A specific profile-lock launch failure falls back to
a temporary profile and saved state without deleting the original lock. Proxy settings and
extra HTTP headers are applied at the browser boundary. See the
[user guide](user-instructions.md) for configuration and proxy behavior.

## Execution and recovery

Navigation, JavaScript evaluation, cookies, HTML capture and full-page PNG screenshots use
Playwright directly. `browser_observe_page` and `browser_perform_action` call Stagehand
`observe` and `act` on the shared target. Typed login replay executes deterministic browser
actions rather than asking a model to select every control.

Actions collect before/after control state, browser events and request activity. These
signals help distinguish failure from an action that may already have changed the page.
One newly opened page can become the shared working target; multiple new pages produce an
ambiguity error instead of guessing which page to adopt.

A failed action can receive one further attempt when no observable side effects occurred.
The model is instructed to preserve distinguishing control qualifiers and return
`action: null` if the requested control is absent. These checks reduce incorrect retries;
they cannot prove that a selected control matches the user's semantic intent.

Navigation can reset the browser and retry once after a timeout, then use an HTTP fallback.
Fallback evidence does not establish that the browser rendered or interacted with the page.
A timed-out action has an uncertain outcome: recovery resets the session and reopens an
HTTP(S) URL without replaying the action. Cancelling an RPC wait does not prove remote
execution stopped, so blindly replaying could duplicate side effects.

## Model callback and structured output

Both actions and observations use `GenerateCallback`. Browser initialization receives the
configured provider and model; it does not select a separate fixed Ollama model. Internally,
Ollama identifiers carry an `ollama/` prefix; Bedrock identifiers carry `bedrock/` and are
routed through LiteLLM.

The callback accepts structured Stagehand requests containing text messages. It extracts the
JSON schema, adds schema instructions, and calls Ollama `chat(format=schema, stream=False)`
or LiteLLM with a strict `json_schema` response format. If the provider explicitly reports
structured output as unsupported, it retries without that option and remembers the capability
result for the callback's lifetime. Other provider failures propagate.

Responses are parsed as JSON. Invalid JSON receives local JSON repair, but the resulting value
must still pass JSON Schema validation. The callback returns `LLMStructuredGenerateResult`
with validated content and available usage metadata. Repair does not make schema-invalid
or semantically incorrect actions acceptable.

Each completed provider response sends token counts and inference duration through the
registered usage callback into existing agent accounting, including responses subsequently
rejected by validation. Accounting failures are logged without failing the browser operation.

## Timeout boundaries

| Setting or boundary | Units/default | Applies to |
| --- | --- | --- |
| `BROWSER_DEFAULT_TIMEOUT` | Milliseconds; `240000` | Playwright defaults and Stagehand browser-work deadline. |
| `OLLAMA_TIMEOUT` | Seconds; `120` | Each Ollama provider attempt, using the existing timeout resolver. |
| `LITELLM_TIMEOUT` | Seconds; `600` | Each non-Ollama, non-Bedrock attempt; non-positive values disable this limit. |
| Bedrock inference deadline | Seconds; `1200` | Callback calls for `bedrock/` models. |
| Playwright wrapper | Browser default plus five seconds | Direct operations wrapped by `BrowserService.timeout()`. |
| HAR capture/summary drain | Ten seconds | Individual continuous captures, summary queue wait and shutdown drain. |
| `BROWSER_STAGEHAND_LOG_LEVEL` | `warn` | SDK diagnostics: `off`, `error`, `warn`, `info`, `debug`. |

For Stagehand operations, `BrowserDeadline` pauses the browser-work countdown while the
callback awaits provider generation. Each provider attempt has its own inference deadline.
Message preparation, JSON parsing and schema validation are outside that provider interval.
The SDK wall-clock timeout is omitted so it cannot independently include inference in the
browser deadline. Total tool duration can exceed the browser timeout; capture and page-change
waits have additional, separate boundaries.

## Network and interaction evidence

Continuous capture listens for completed and failed requests across the browser context.
A single worker processes a queue of at most 128 requests. Entries spool to disk and publish
as an atomically replaced, two-space-indented HAR archive. Queue overflow and capture failures
contribute to `_dropped_captures`.

Redirect responses retain status, headers and `Location` without attempting body retrieval.
Bodies larger than 1 MiB are omitted with `_body_capture_status: size_limit`. Playwright still
retrieves the complete response before that check, so the retention limit does not bound
transient full-body allocations. Other capture exceptions are recorded as body capture status
values rather than failing the browser action.

Interaction collectors keep bounded request history and freeze membership into a tuple before
asynchronous processing. Login replay uses the same snapshot for summaries, receipts and
observations. Later requests remain available to continuous capture and subsequent interactions;
they cannot mutate the current iteration.

Per-call summaries select persisted entries by capture sequence instead of fetching bodies
again. If the queue has not drained within ten seconds, the tool returns available evidence
with an incomplete-capture warning while background capture continues. This does not fail or
replay a completed operation. Shutdown also allows ten seconds for pending captures before
recording incomplete capture counts.

## Artifacts and diagnosis

| Artifact or log | Purpose |
| --- | --- |
| `artifacts/browser-chromium.log` | Chromium process output; correlate with tool timestamps before concluding a browser crashed. |
| `artifacts/browser_network.har` | Continuous context-wide network archive. |
| `artifacts/network_calls_*.har` | Network evidence selected for an interaction summary. |
| `artifacts/browser_screenshot_*.png` | Full-page visual evidence captured through Playwright. |
| `artifacts/browser_profile/` and `browser_downloads/` | Persistent browser state and downloaded files. |
| `cyber_operations.log` | Tool outcomes and callback request IDs, model/provider, timing, structured-output mode, repair and validation diagnostics. |

Prompts and responses pass through existing structured/text secret redaction utilities before
logging; SDK diagnostics are redacted too. Internal browser state and non-report artifacts can
retain sensitive values. Treat profiles, downloads and HAR files as sensitive evidence.
Successful execution or a screenshot establishes availability, not proof of a server-side
outcome or authorization conclusion.

## Verification

Unit coverage includes `tests/test_browser_stagehand.py`, `tests/test_browser_har.py`,
`tests/test_login_replay.py` and other browser component tests. Real Chromium smoke tests live
in `tests/test_browser_stagehand_smoke.py` under the opt-in `browser` marker. They use a local
fixture site and controlled inference, so they do not establish compatibility with every live
model or provider.

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest -m browser tests/test_browser_stagehand_smoke.py
```

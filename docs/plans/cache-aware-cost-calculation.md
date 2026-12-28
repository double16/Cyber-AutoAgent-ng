# Cache-aware cost calculation

Saved December 15, 2026. Status: deferred; implementation has not started.

## Goal

Calculate cost from mutually exclusive token buckets: uncached input, cache reads,
cache writes, and output. Prevent cached input from being charged twice.

## Verified findings

- The event reporter calculates total tokens as input plus output and reports cache
  counters separately. It does not add cache counters to total tokens.
- Its cost function currently charges all input at the input rate, then adds cache
  charges. This overcharges when input already includes cached tokens.
- The installed Strands OpenAI adapter reports inclusive prompt tokens. LiteLLM
  inherits this conversion, with additional cache-write handling.
- The installed Strands native Anthropic adapter preserves cache-exclusive input
  tokens and includes cache reads/writes in its reported total.
- Therefore, subtracting cached tokens unconditionally in the existing cost
  function would undercharge native Anthropic usage.
- Reverify adapter behavior against the installed dependency version when resuming.

Primary integration point: `src/modules/handlers/react/agent_event_handler.py`.
Also inspect evaluation usage in `src/modules/evaluation/evaluation.py` and external
browser usage in `src/modules/tools/browser_stagehand.py`.

## Implementation plan

1. Introduce shared usage-normalization and pricing helpers. Canonical input tokens
   include cache tokens. Calculate cost as:

   ```text
   uncached_input = inclusive_input - cache_reads - cache_writes
   cost = (uncached_input * input_rate + cache_reads * read_rate
           + cache_writes * write_rate + output * output_rate) / 1_000_000
   ```

2. Normalize agent SDK, report, evaluation, and browser usage before aggregation.
   Use explicit adapter contracts and structured usage fields, not model-name
   inference. Preserve reported totals for consistency checks. Ensure cumulative
   snapshots and per-call deltas remain correctly distinguished.
3. Route configured overrides, models.dev pricing, and fallback pricing through
   the same calculation. Preserve pricing precedence and explicit zero rates.
   Missing catalog cache rates use the ordinary input rate; omitted configured
   override rates retain their existing zero defaults.
4. Validate nonnegative counts and cache buckets against inclusive input counts.
   For inconsistent breakdowns, fall back to ordinary input pricing and emit a
   diagnostic instead of producing negative costs or overlapping charges.
5. Preserve event fields and the database schema. Define `inputTokens` consistently
   as inclusive input; `totalTokens` remains input plus output. Cache fields are
   informational subsets. Ensure all producers obey this contract.
6. Update pricing documentation, existing configuration examples, and CHANGELOG.md
   to explain semantics, per-million rate units, and fallback behavior.

## Validation

- Equivalent OpenAI-compatible and native Anthropic payloads must yield identical
  normalized totals and costs. Exercise actual adapter boundaries.
- Cover no cache, read-only, write-only, mixed cache, explicit zero rates, missing
  cache rates, configured overrides, lookup failures, and invalid breakdowns.
- Verify agent/report cumulative updates, evaluation usage, external browser calls,
  coordinator aggregation, and emitted events do not double-count usage or cost.
- Run unit tests and Ruff using the repository's preferred Python and project-local
  uv cache. Run repository coverage checks; changed source files must meet 80%
  line and branch coverage. Include positive and negative scenarios.

## Boundaries

Apply to newly recorded usage. Do not rewrite historical metrics, migrate operation
artifacts, reset operations, deploy, or upgrade dependencies. Provider-specific
pricing beyond the supported cache-read/cache-write rates is outside this change.
No implementation or tests for this plan have been completed.

# Mapping evidence: remaining work

Status recorded from the implementation discussion on December 19, 2026.
This checklist records outstanding work; it does not establish completion or validation.

## Completed or partially implemented

- Interactive stream cleanup and deadline checks have focused regression coverage.
- Tool outcomes retain input artifact references.
- Inventory validation has an initial producer-chain traversal.
- Diagnostics distinguish unresolved lineage from missing output.
- Mapping and recovery guidance was updated, including denial semantics.

## Remaining tasks

- [ ] Browser identity recovery: consistent credential binding and browser-generation checks
  across execution and recovery remain outstanding.
- [ ] Provenance validation: task, operation, identity, recorded-hash, and input/output
  separation requirements are not yet fully implemented or verified throughout the chain.
- [ ] Deterministic repair routing: automatic evidence reconciliation and concise targeted
  recovery context remain incomplete; diagnostics and prose alone do not complete this item.
- [ ] Denial handling: controller behavior and positive/negative regression coverage remain
  outstanding. Updated guidance alone does not establish correct behavior.
- [ ] Regression coverage: multi-step lineage, unrelated and cyclic chains, identity recovery,
  denial handling, and complete assembled prompts still need coverage. The added provenance
  test verifies input-reference capture only.
- [ ] Full validation: classify outstanding full-suite failures, resolve environment blockers,
  and rerun the required coverage checks.
- [ ] Live verification: effectiveness in a fresh continuation has not been established.

## Recorded validation and limitations

- Focused workflow, recovery, and interactive suites: 1,454 passed, 19 skipped.
- Interactive tests: 28 passed; approximately 99% line and branch coverage.
- Ruff and scoped diff whitespace checks passed.
- Full coverage run: 10,020 passed, 29 failed, 3 errors; 91% aggregate coverage.
- Sampled failures could not bind localhost sockets under the sandbox. Other failures were
  not conclusively classified, so the full suite must not be described as passing.
- The coverage-floor check reported authentication.py branch coverage at 79.2%.
  Changed-file coverage above the floor does not make that repository-wide check pass.

## Existing decisions to preserve

- Prefer controller-owned bookkeeping over additional semantic work for the LLM.
- A verified identity receiving a captured denial may complete its assigned mapping surface
  when no accessible controls remain. This is an observation, not proof of authorization correctness.
- Missing identity or execution, remaining accessible controls, and exhausted exploration
  continue to represent incomplete coverage.
- Retain the 120-second allowance, measured latency credit, and 600-second ceiling.
- Historical evidence, frozen task settings, and operation state have not been repaired or reset
  as part of this checklist.

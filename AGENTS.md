## Critical rules the agent must follow before doing anything
- Read `README.md` before acting.
- Update `CHANGELOG.md` for user-facing changes. Categorize using `### Features` and `### Fixes`. Each entry should be
  terse, describing at a high level the added feature or bug fixed. Implementation details should be avoided. Bug fixes
  for features added without a release version (with no version heading above) should not be added, they are assumed
  in the feature addition.

## Testing and contribution
- Always write unit tests and check that they pass for new and changed business logic.
- Changed and new code should have at least 80% code and branch coverage per file.
- Always run unit tests to verify changes.
- Test both positive and negative scenarios.
- Keep tests in files based on component or functionality. Use existing test files if applicable.

### Python test performance
- Mock external binaries and network in unit tests: stub `subprocess.run`/`shutil.which` (and HTTP clients) with function-scoped
  fakes, and gate any test needing a real tool or live host behind the `external`/`network` markers. Do not spawn real recon
  tools (e.g. subfinder, httpx) from unit tests.
- Make delays, poll intervals, and timeouts injectable parameters with production defaults preserved; pass 0/small values in
  tests. Do not hard-code `asyncio.sleep`/`time.sleep` waits in production paths exercised by unit tests. Keep at most one
  real-timeout integration test per mechanism.
- Audit xdist safety before marking tests serial: prefer fixing leaks (`monkeypatch.chdir` over raw `os.chdir`, `tmp_path`
  isolation, function-scoped fakes) over marking. Use `serial`/`xdist_group` only for specific shared state — global
  singletons, file locks, fixed ports, or other shared mutable state. Parallel entry points use
  `-n auto --dist loadfile -p no:cacheprovider`; plain `uv run pytest` stays serial.
- Keep `pytest.ini` as the only pytest config source, with strictness as `strict_markers = true` / `strict_config = true`
  booleans, not `--strict-*` addopts flags. Before optimizing fixtures, measure with `--durations`; do not change autouse
  fixtures without evidence they cost time.

## Explicit prohibitions what agents must NOT do
- Do not bump major versions of core dependencies without a dedicated PR and discussion.
- Do not rename files without a valid technical reason.

## Documentation
- Keep documentation up-to-date and accurate.
- Use clear language.
- Follow a consistent style and format for documentation.
- Use examples and diagrams to illustrate concepts.
- Environment variables used for configuration must be documented in a table along-side similar variables.

## Python Best Practices
- Use the `uv` tool for python ecosystem, i.e `uv run ...`
- Use the Python version in `.python-version` for development and validation. Do not override it with an older
  interpreter to bypass a failure. Reproduce and fix failures on the preferred version, distinguishing application,
  test, dependency, and environment defects. Explicit interpreter overrides are appropriate for intentional
  compatibility tests such as the CI matrix, not as workarounds. If older-version support requires compatibility
  machinery, assess deprecating that support rather than automatically adding shims or downgrading the default.
- Follow PEP 8 with a 120-character line limit
- Run `uv run ruff` on new or changed files to validate Python coding standards
- Use double quotes for Python strings
- Sort imports with `isort`
- Use f-strings for string formatting
- If a class member is set in __init__, do not use getattr(), use direct reference.
- For multi-line strings, use triple quotes and limit each line to 100 characters.
- Environment variables used for configuration must be given an example in .env.example and forwarded through docker-compose.yml.

### uv in the sandbox
- Configure `uv` to use the persistent project-local `.uv-cache` directory. The default user cache may be outside the
  sandbox's writable paths and can cause `uv` to fail before Python starts.
- From the repository root, initialize and synchronize the environment with:

  ```bash
  mkdir -p .uv-cache
  UV_CACHE_DIR="$PWD/.uv-cache" uv sync --all-extras
  ```

- Prefix subsequent `uv` commands with the same cache setting. Use the repository's `.venv` through `uv run`; do not
  activate a different virtual environment or invoke tools from a system Python.
- When running coverage or tests that import NumPy on macOS, also set `KMP_DUPLICATE_LIB_OK=TRUE` to avoid the
  duplicate OpenMP-library import error. This setting is unrelated to Python's "cannot load module more than once per
  process" error.
- Examples:

  ```bash
  UV_CACHE_DIR="$PWD/.uv-cache" uv run python3 --version
  KMP_DUPLICATE_LIB_OK=TRUE UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest -q --tb=short
  UV_CACHE_DIR="$PWD/.uv-cache" uv run ruff check src tests
  # Use the repository coverage entry point. It configures pytest-cov correctly.
  UV_CACHE_DIR="$PWD/.uv-cache" uv run ./.github/scripts/run-python-coverage.sh
  # Run after coverage is collected, it reports files that do not pass the python coverage floor.
  UV_CACHE_DIR="$PWD/.uv-cache" uv run ./.github/scripts/check-python-coverage-floor.py coverage.json
  ```

- Do not invoke `coverage run -m pytest` as a replacement for the repository coverage script. In this environment it
  can produce a NumPy "cannot load module more than once per process" error even when the pytest-cov-based script
  completes successfully.

- If `.uv-cache` is not present, create it before running commands. Keep it project-local and persistent between agent
  turns; do not use a temporary directory unless the project-local path is unavailable.

## TypeScript/JavaScript Best Practices
- Follow ESLint and Prettier configurations
- Use ES6+ features (arrow functions, destructuring, etc.)
- Prefer const over let, avoid var
- Use async/await for asynchronous operations
- Use template literals for string concatenation

## Design Choices
- Complexity leans towards deterministic code and away from the LLM where appropriate. Reasoning belongs in the LLM.
- During development, operation artifacts, generated inventories, plans, tasks, and acceptance records are
  reproducible outputs, not data that must survive every implementation change. Prefer regenerating them through
  a fresh operation or an explicitly requested phase reset over adding migrations, backfills, in-place normalization,
  hash rebasing, or legacy repair paths solely to keep an existing development run usable. Persistence within an
  operation does not imply compatibility across code revisions. Fix the producer and preserve evidence provenance;
  do not rewrite historical evidence to make it pass newer validation. Recommend to the user when fresh data or
  operation reset is beneficial, do not perform it.
- Database schema evolution may require migrations to preserve application data. Keep schema migrations separate
  from operation-data compatibility; a schema change does not justify migrating generated task payloads or artifacts.
  Add operation-data migration or cross-revision compatibility only for an explicit requirement, with its scope and
  necessity documented.
- Execution-proof and provenance checks are controller-owned bookkeeping. Do not require an LLM to call a separate
  receipt tool when Python can correlate task-local tool outcomes, frozen subjects, and durable artifacts.
- Generic controller, memory, and acceptance code must be protocol-, target-, tool-, and model-neutral. Put
  module-specific behavior in typed adapters, operation plugins, or declarative catalogs.
- Structured metadata is authoritative for workflow control. Do not infer phase dependencies, task kinds, evidence
  kinds, or scope from titles, filenames, generated prose, or incidental tool-output wording.
- Use logical phase references in prose, including prompts, phase descriptions, completion criteria, and task
  objectives: for example, "the hypothesis-generation phase" or "verified findings from finding validation".
  Do not refer to prerequisite work by phase number; controller-inserted phases can change numbering. Retain numeric
  phase IDs in structured workflow records and diagnostic citations. Dependencies and evidence linkage remain governed
  by structured metadata, task IDs, artifact references, and frozen snapshot hashes, never by prose references.
- Keep evidence availability separate from semantic conclusions. Readability, non-empty content, status codes, and
  successful tool execution establish availability only; they do not independently prove support or contradiction.
- When the controller parses a tool outcome, always parse the full, untruncated output — never a
  bounded summary (such as a 500-character `output_summary`/`raw_output_summary`). Bounded summaries
  are for prompt and diagnostic display only; structured results must be retained and parsed from the
  untruncated source at outcome construction. A truncated JSON string is a defect, not a fallback:
  do not repair or guess from a cut-off payload, and do not raise the bound instead of using the
  full output.
- Available tools are not limited to those available at the time of coding. Tools may be added, such as through MCP, during runtime.
- Tool-schema changes should be additive where practical. Normalize supported legacy inputs at the boundary, use
  canonical forms internally, and reject unknown values.
- Generic workflow tests must cover representative HTTP, network, and source/filesystem cases. Incident fixtures may
  reproduce a particular model, target, or tool failure, but assertions must test the general invariant rather than
  making that model's wording, target's paths, or tool's artifact names universal behavior.
- `src/modules/config/system/finding_validation_guards.yaml` is the declarative catalog for narrow, unambiguous
  finding-validation rules. Update it when a finding class needs either a deterministic rejection based on
  contradiction markers present in every cited artifact, or a required positive validation mode such as response
  comparison or a rate-limit probe. Do not use it for heuristic or uncertain vulnerability inference; preserve its
  small, evidence-backed scope and add tests for both a matching and a non-matching candidate/artifact case.
- Fixed-enum tool schemas must advertise canonical values while pre-processing common semantic synonyms into those canonical values; unknown values remain invalid. Strands tool runtime validation strips `Annotated[BeforeValidator(...)]` metadata when it rebuilds a tool input model, so tool-facing aliased enum parameters must use string runtime annotations, provide an explicit canonical `inputSchema`, and normalize plus strictly validate inside the function. Add runtime-schema tests; Pydantic-only direct-call tests are insufficient.
- Reporting/evaluation budget reserves may reserve tokens and cost only. Duration/time must not be reserved for reporting or evaluation.
- Budget of any kind may be exceeded while required reporting and evaluation completes.
- Planning and task fan-out are independent of operation budget constraints. Budgets govern execution, evaluation, and termination, not the number of planned task records; there should be no budget-aware scheduling.
- The workflow should prefer new task creation to reduce complexity in the LLM as long as losing the LLM context does not reduce precision. Producing artifacts from one task to feed another task is encouraged.
- In shared memory mode, prior-operation memories are advisory investigation context only. Render their origin and do
  not allow them to satisfy current-operation acceptance, findings, proof, completion, or report evidence without
  current-operation revalidation.
- For tools that access HTTP/HTTPS targets, use proxies that may be set in HTTP_PROXY/HTTPS_PROXY/http_proxy/https_proxy. For large volume
  scanners, attempt to only use the proxy for replaying verified endpoints when the tool offers that option. Fall back to using
  available proxy option(s).

## Application Best Practices
- Budget is reporting only after reporting or evaluation stages are reached.

## LLM Best Practices
- When changes affect agent prompts, tool contracts, or output schemas, review the complete assembled instructions
  for affected roles and execution paths, including continuation, repair, retry, and prompt fitting where applicable.
  Resolve conflicting, inconsistent, ambiguous, or unnecessarily duplicated instructions. Ensure required actions match
  available tools, schemas, and controller behavior. Consolidate shared rules at their source. Test representative
  assembled inputs rather than isolated phrases, and summarize what was reviewed and any limitations.
- Design considerations should prefer deterministic actions in Python or Typescript code, reasoning actions in agents/LLM.
- When providing to an LLM a list of data with two or more items that have the same shape, prefer TOON over JSON.
- When an LLM is to return structured data, prefer JSON.
- Primary use-case LLM have ~26b parameters and 48,000 tokens context window.
- Secret redaction boundary: redact secret values in report Markdown/JSON, logs, and trace exports. Agent prompts,
  internal memory, SQLite records, and non-report evidence artifacts are sensitive internal data and may retain exact
  secret values when required for evidence correlation and validation.
- CWE mappings describe software weaknesses and may use deterministic candidate seeds derived from vulnerability
  terminology. MITRE ATT&CK mappings describe observed adversary behavior and should be inferred only from evidence
  such as execution traces, commands, access paths, or post-exploitation activity; a vulnerability alone does not
  imply an ATT&CK technique. Require artifact-backed evidence and confidence thresholds, and omit uncertain ATT&CK
  mappings rather than guessing. Threat-emulation modules may use ATT&CK-first reasoning because their workflows
  explicitly produce behavioral evidence.

## User Interface
- When considering user interface changes, there is a React Terminal UI and a headless/console UI in index.tsx.

## SQL Schema Updates
- When the SQL schema is changed, make sure the existing SELECT statements in the skill `.agents/skills/forensics/SKILL.md` are updated accordingly.

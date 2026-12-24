import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace

import pytest
from conftest import critique_result, review_response
from pydantic import ValidationError

from modules.techniques.documents import TechniqueDocument


@pytest.mark.parametrize("first_fails", [False, True])
def test_bound_lookup_serializes_calls_and_releases_after_failure(scripted_service, monkeypatch, first_fails):
    first_entered, release_first, second_started, second_entered = (Event() for _ in range(4))
    order = []

    def resolve(request, *args, **kwargs):
        order.append(request)
        if request == "first":
            first_entered.set()
            assert release_first.wait(5)
            if first_fails:
                raise ValueError("Research unavailable")
        else:
            second_entered.set()
        return SimpleNamespace(render=lambda: request)

    monkeypatch.setattr(scripted_service.service, "resolve_bundle", resolve)
    lookup = scripted_service.service.tool("operation", "task")

    def second():
        second_started.set()
        return lookup(request="second")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_result = pool.submit(lookup, request="first")
        try:
            assert first_entered.wait(5)
            second_result = pool.submit(second)
            assert second_started.wait(5)
            assert not second_entered.wait(0.1)
        finally:
            release_first.set()
        if first_fails:
            with pytest.raises(ValueError, match="Research unavailable"):
                first_result.result(timeout=5)
        else:
            assert first_result.result(timeout=5) == "first"
        assert second_result.result(timeout=5) == "second"
    assert order == ["first", "second"]


def test_distinct_task_bindings_can_resolve_concurrently(scripted_service, monkeypatch):
    entered = Barrier(2)

    def resolve(request, *args, **kwargs):
        entered.wait(timeout=5)
        return SimpleNamespace(render=lambda: request)

    monkeypatch.setattr(scripted_service.service, "resolve_bundle", resolve)
    first = scripted_service.service.tool("operation", "first-task")
    second = scripted_service.service.tool("operation", "second-task")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(first, request="first"), pool.submit(second, request="second")]
        assert [future.result(timeout=5) for future in futures] == ["first", "second"]


def test_runtime_tool_streams_serialize_without_blocking_the_event_loop(scripted_service, monkeypatch):
    first_entered, release_first, second_entered = (Event() for _ in range(3))

    def resolve(request, *args, **kwargs):
        if request == "first":
            first_entered.set()
            assert release_first.wait(5)
        else:
            second_entered.set()
        return SimpleNamespace(render=lambda: request)

    monkeypatch.setattr(scripted_service.service, "resolve_bundle", resolve)
    lookup = scripted_service.service.tool("operation", "task")

    async def invoke(request):
        return [event async for event in lookup.stream({
            "toolUseId": request, "name": "get_technique", "input": {"request": request},
        }, {})]

    async def run():
        first = asyncio.create_task(invoke("first"))
        try:
            assert await asyncio.to_thread(first_entered.wait, 5)
            second = asyncio.create_task(invoke("second"))
            assert not await asyncio.to_thread(second_entered.wait, 0.1)
        finally:
            release_first.set()
        return await asyncio.gather(first, second)

    results = asyncio.run(run())
    assert second_entered.is_set()
    assert all(events[-1].tool_result["status"] == "success" for events in results)


def test_active_match_reuses_complete_document_without_research(scripted_service):
    state = scripted_service
    revision = state.publish()
    state.selection = revision
    selected, markdown = state.service.get("JWT handling")
    assert selected == revision
    assert "Check assumptions and controls" in markdown
    assert not state.research_calls
    assert all(role == "technique_judge" for role, _, _ in state.calls)


def test_missing_technique_runs_separate_research_selection_author_and_critic(scripted_service):
    state = scripted_service
    revision, markdown = state.service.get("JWT handling")
    assert "revision_id:" in markdown
    assert state.service.repository.get(revision)["active"]
    assert len(state.research_calls) == 1 and state.research_calls[0].startswith("JWT handling\n")
    assert [role for role, _, _ in state.calls] == [
        "technique_judge", "technique_source_assessor",
        "technique_author", "technique_critic",
    ]
    assert all(bool(tools) == (role in {"technique_critic", "technique_critique_assessor"}) for role, _, tools in state.calls)
    author_prompt = next(prompt for role, prompt, _ in state.calls if role == "technique_author")
    critic_prompt = next(prompt for role, prompt, _ in state.calls if role == "technique_critic")
    assert "Return only JSON" in author_prompt
    assert "body is Markdown without YAML frontmatter" in author_prompt
    assert "Return Markdown only" not in critic_prompt
    assert "Return only JSON" in critic_prompt


@pytest.mark.parametrize("query", ["", " ", "x" * 2001, "password=secret-value"])
def test_invalid_requests_never_reach_research(scripted_service, query):
    with pytest.raises(ValueError):
        scripted_service.service.get(query)
    assert not scripted_service.calls
    assert not scripted_service.research_calls


def test_unknown_revision_and_source_selections_are_rejected(scripted_service):
    state = scripted_service
    state.publish()
    state.selection = "not-a-candidate"
    with pytest.raises(ValueError, match="quote the submitted revision"):
        state.service.get("JWT")
    state.selection = None
    state.source_urls = ["https://unfetched.example/advisory"]
    with pytest.raises(ValueError, match="not fetched"):
        state.service.get("JWT")



def test_source_validation_still_blocks_but_critic_advice_does_not(scripted_service):
    state = scripted_service
    state.grounding = "source_required"
    state.authoritative = False
    with pytest.raises(ValueError, match="coverage exhausted"):
        state.service.get("JWT")
    assert not state.service.repository.revisions()
    assert not any(role == "technique_author" for role, _, _ in state.calls)
    state.authoritative = True
    state.approve = False
    revision, _ = state.service.get("JWT")
    assert state.service.repository.get(revision)["active"]
    assert sum(role == "technique_author" for role, _, _ in state.calls) == 2
    assert sum(role == "technique_critic" for role, _, _ in state.calls) == 1


def test_invalid_authored_document_and_sources_do_not_publish(scripted_service, markdown):
    state = scripted_service
    state.bad_document = True
    with pytest.raises(ValueError):
        state.service.get("JWT")
    state.bad_document = False
    original = state.service.runner
    state.service.runner = lambda role, prompt, tools: (
        json.dumps(
            {
                "metadata": TechniqueDocument(markdown()).metadata.model_dump()
                | {"sources": [{"url": "https://invented.example/advisory", "title": "Invented"}]},
                "body": "Guidance",
            }
        )
        if role == "technique_author"
        else original(role, prompt, tools)
    )
    revision, _ = state.service.get("JWT")
    assert state.service.store.document(revision).metadata.sources[0].url == state.source_urls[0]


def test_inactive_example_is_used_as_negative_context_and_rebuilt(scripted_service):
    state = scripted_service
    old = state.publish(active=False)
    original = state.service.runner

    def runner(role, prompt, tools):
        if role == "technique_judge" and "inactive technique address" in prompt:
            return json.dumps({"selected_id": old, "reason": "Same method"})
        return original(role, prompt, tools)

    state.service.runner = runner
    new, _ = state.service.get("JWT")
    assert old != new
    assert state.service.repository.get(old)["inactive_reason"] == "superseded"
    assert state.service.repository.get(new)["lineage"] == state.service.repository.get(old)["lineage"]
    assert any("negative_or_inactive" in prompt for role, prompt, _ in state.calls if role == "technique_author")


def test_bound_tool_records_use_and_independent_evaluator_scores_once(scripted_service):
    state = scripted_service
    revision = state.publish()
    state.selection = revision
    selected_tool = state.service.tool("op", "task")
    assert set(selected_tool.tool_spec["inputSchema"]["json"]["properties"]) == {"request"}
    assert "revision_id" in selected_tool(request="JWT handling")
    selected_tool(request="JWT handling")
    assert len(state.service.repository.pending_uses("op", "task")) == 1
    state.service.evaluate("op", "task", "A controlled test ruled out the suspected weakness")
    state.service.evaluate("op", "task", "Retry")
    assert state.service.repository.get(revision)["score_count"] == 1
    assert [role for role, _, _ in state.calls].count("technique_evaluator") == 1
    state.service.tool()(request="JWT handling")
    assert state.service.repository.get(revision)["score_count"] == 1


def test_strict_model_outputs_do_not_accept_truthy_strings(scripted_service):
    state = scripted_service
    state.service.runner = lambda *args: json.dumps({"approved": "yes", "reason": "bad"})
    from modules.techniques.service import Critique

    with pytest.raises(ValidationError):
        state.service._json("technique_critic", "Prompt", Critique)


def test_module_chain_imports_once_handles_missing_and_rejects_symlink_escape(scripted_service, markdown, tmp_path):
    root = tmp_path / "module"
    directory = root / "techniques"
    directory.mkdir(parents=True)
    (directory / "one.md").write_text(markdown())
    loader = SimpleNamespace(
        _get_extend_list=lambda root: [],
        _read_module_yaml=lambda root: {},
        _inheritance_chain=lambda name: [name, "missing"],
        _find_module_dir=lambda name: root if name == "module" else None,
    )
    service = scripted_service.service
    service.synchronize_module(loader, "module")
    service.synchronize_module(loader, "module")
    assert len(service.repository.revisions()) == 1
    outside = tmp_path / "outside.md"
    outside.write_text(markdown())
    (directory / "escape.md").symlink_to(outside)
    with pytest.raises(ValueError, match="escapes"):
        service.synchronize_module(loader, "module")


def test_every_bundled_starter_is_valid_and_has_external_authoring_prompt():
    root = Path("src/modules/operation_plugins")
    files = list(root.glob("*/techniques/*.md"))
    assert len(files) >= 6
    for path in files:
        document = TechniqueDocument(path.read_text())
        assert document.metadata.triggers
        assert (path.parent.parent / "docs" / "technique-generation-prompt.md").is_file()


def test_build_lease_is_released_after_error_and_excludes_other_owners(scripted_service):
    service = scripted_service.service
    with service._build_lease("JWT"):
        with pytest.raises(RuntimeError, match="being built"):
            with service._build_lease("JWT"):
                pass
    with service._build_lease("JWT"):
        pass


def test_regeneration_rejects_unchanged_inactive_generated_revision(scripted_service):
    state = scripted_service
    revision, _ = state.service.get("JWT handling")
    state.score = -1
    for task in ["one", "two", "three"]:
        state.service.repository.use("op", task, revision)
        state.service.evaluate("op", task, "Not useful")
    original = state.service.runner

    def runner(role, prompt, tools):
        if role == "technique_judge" and "inactive technique address" in prompt:
            return json.dumps({"selected_id": revision, "reason": "Same method"})
        return original(role, prompt, tools)

    state.service.runner = runner
    with pytest.raises(ValueError, match="repeats an inactive revision"):
        state.service.get("JWT handling")
    assert not state.service.repository.get(revision)["active"]


@pytest.mark.parametrize(
    ("failure", "stage", "reason"),
    [
        ("not JSON", "author_json", "Invalid JSON"),
        ('{"metadata": {}, "body": "guidance"}', "author_schema", "metadata.title"),
        ('{"metadata": {}, "body": ""}', "author_schema", "body"),
        ("empty_body", "document_validation", "body is empty"),
        ("oversized", "document_validation", "48,000"),
        ("inactive", "document_validation", "must be active"),
        ("private", "document_validation", "operation-specific"),
    ],
)
def test_invalid_author_responses_are_diagnosed_and_never_critiqued(scripted_service, tmp_path, failure, stage, reason):
    from modules.techniques.debug import TechniqueExports

    state = scripted_service
    runner = state.service.runner
    payload = json.loads(runner("technique_author", "", []))
    if failure == "empty_body":
        payload["body"] = "   "
    elif failure == "oversized":
        payload["body"] = "x" * 129_000
    elif failure == "inactive":
        payload["metadata"]["active"] = False
    elif failure == "private":
        payload["body"] = "internal-target.example"
        state.service.private_values = ("internal-target.example",)
    else:
        payload = None
    response = json.dumps(payload) if payload is not None else failure
    state.service.runner = lambda role, prompt, tools: (
        response if role == "technique_author" else runner(role, prompt, tools)
    )
    state.service.exports = TechniqueExports(str(tmp_path))
    events = []
    state.service.events.callback = events.append
    with pytest.raises(ValueError, match=f"3 attempts at {stage}") as error:
        state.service.get("generic guidance")
    assert reason in str(error.value)
    assert "internal-target.example" not in str(error.value)
    assert not state.service.repository.revisions()
    assert not any(role == "technique_critic" for role, _, _ in state.calls)
    paths = sorted((tmp_path / "techniques" / "builds").glob("*/attempt-*.json"))
    assert len(paths) == 3
    record = json.loads(paths[-1].read_text())
    assert record["stage"] == stage
    assert record["attempt"] == 3
    assert record["response"] == response[:128_000]
    assert record["truncated"] == (len(response) > 128_000)
    assert paths[0].stat().st_mode & 0o777 == 0o600
    assert paths[0].parent.stat().st_mode & 0o777 == 0o700
    assert events[-1]["status"] == "failed"
    assert events[-1]["stage"] == stage
    assert all("response" not in event and "document" not in event for event in events)


def test_schema_feedback_never_exposes_invalid_values(scripted_service):
    state = scripted_service
    runner = state.service.runner
    payload = json.loads(runner("technique_author", "", []))
    payload["body"] = {"sensitive": "RAW-INVALID-VALUE"}
    state.service.runner = lambda role, prompt, tools: (
        json.dumps(payload) if role == "technique_author" else runner(role, prompt, tools)
    )
    with pytest.raises(ValueError, match="body: string_type") as error:
        state.service.get("JWT")
    assert "RAW-INVALID-VALUE" not in str(error.value)


def test_author_repairs_json_and_preserves_original_markdown(scripted_service, tmp_path):
    from modules.techniques.debug import TechniqueExports

    state = scripted_service
    runner = state.service.runner
    payload = json.loads(runner("technique_author", "", []))
    body = '# Guidance\n\n\x60\x60\x60javascript\nconst value = "quoted";\n\x60\x60\x60\n'
    payload["body"] = body
    prompts = []
    state.service.exports = TechniqueExports(str(tmp_path))

    def run(role, prompt, tools):
        if role == "technique_author":
            prompts.append(prompt)
            return "invalid draft" if len(prompts) == 1 else json.dumps(payload)
        return runner(role, prompt, tools)

    state.service.runner = run
    _, rendered = state.service.get("JWT")
    assert body.strip() in rendered
    assert "invalid draft" in prompts[1] and "Invalid JSON" in prompts[1]
    from modules.techniques.roles import SYSTEM

    assembled = SYSTEM + prompts[1]
    assert "return JSON metadata and a Markdown body" in assembled
    assert "The body is Markdown without YAML frontmatter" in assembled
    assert "Return Markdown only" not in assembled
    assert [role for role, _, _ in state.calls].count("technique_critic") == 1
    assert len(list((tmp_path / "techniques" / "builds").glob("*/attempt-*.json"))) == 1



def test_format_repair_and_advisory_revision_redact_critic_context(scripted_service, tmp_path):
    from modules.techniques.debug import TechniqueExports

    state = scripted_service
    original = state.service.runner
    attempts = []
    state.service.private_values = ("internal-target.example",)
    state.service.exports = TechniqueExports(str(tmp_path))

    def run(role, prompt, tools):
        if role == "technique_author":
            attempts.append(prompt)
            if len(attempts) == 1:
                return "bad JSON"
        if role == "technique_critic":
            return critique_result(reason="Fix internal-target.example controls")
        return original(role, prompt, tools)

    state.service.runner = run
    revision, _ = state.service.get("JWT")
    assert revision and len(attempts) == 3
    assert "internal-target.example" not in attempts[-1]
    assert "[operation-specific]" in attempts[-1]
    assert len(list((tmp_path / "techniques" / "builds").glob("*/attempt-*.json"))) == 1



@pytest.mark.parametrize("category", ["authored_content", "request_coverage", "source_attribution", "research_coverage"])
def test_all_critic_categories_are_advice_without_reopening_sources(scripted_service, category):
    state = scripted_service
    original = state.service.runner
    critics = []
    def runner(role, prompt, tools):
        if role == "technique_critic":
            critics.append(prompt)
            return critique_result(False, category, "Useful improvement", state.source_urls)
        return original(role, prompt, tools)
    state.service.runner = runner
    revision, text = state.service.get("JWT handling")
    assert revision and "Check assumptions" in text
    assert sum(role == "technique_author" for role, _, _ in state.calls) == 2
    assert len(critics) == len(state.research_calls) == 1
    assert not any(role == "technique_attribution_repair" for role, _, _ in state.calls)



@pytest.mark.parametrize("category", ["source_attribution", "research_coverage"])
def test_legacy_refusal_without_suggestions_accepts_initial(scripted_service, category):
    state = scripted_service
    original = state.service.runner
    def runner(role, prompt, tools):
        if role == "technique_critic":
            return json.dumps({"approved": False, "category": category, "reason": "I refuse", "issues": []})
        return original(role, prompt, tools)
    state.service.runner = runner
    revision, _ = state.service.get("JWT handling")
    assert state.service.repository.get(revision)["active"]
    assert sum(role == "technique_author" for role, _, _ in state.calls) == 1
    assert len(state.research_calls) == 1



def test_advice_cannot_replace_controller_owned_provenance(scripted_service):
    state = scripted_service
    original = state.service.runner
    authors = []
    def runner(role, prompt, tools):
        if role == "technique_critic":
            return critique_result(False, "source_attribution", "Revise attribution", state.source_urls)
        output = original(role, prompt, tools)
        if role == "technique_author":
            authors.append(prompt)
            payload = json.loads(output)
            payload["metadata"]["sources"] = [{"url": "https://invented.example/source", "title": "Invented"}]
            return json.dumps(payload)
        return output
    state.service.runner = runner
    revision, _ = state.service.get("JWT")
    assert len(authors) == 2
    assert [s.url for s in state.service.store.document(revision).metadata.sources] == state.source_urls
    assert len(state.research_calls) == 1


def test_repairs_on_third_author_attempt_still_receive_exact_final_critique(scripted_service):
    state = scripted_service
    original = state.service.runner
    authors = []
    critics = []

    def runner(role, prompt, tools):
        if role == "technique_author":
            authors.append(prompt)
            if len(authors) < 3:
                return "invalid JSON"
        if role == "technique_critic":
            critics.append(prompt)
            return critique_result(len(critics) > 1, "source_attribution", "Clarify", state.source_urls)
        return original(role, prompt, tools)

    state.service.runner = runner
    _, markdown = state.service.get("JWT handling")
    assert len(authors) == 4 and len(critics) == 1
    assert "Check assumptions" in markdown


def test_controller_ignores_author_provenance_and_critiques_assembled_metadata(scripted_service):
    state = scripted_service
    original = state.service.runner
    critiques = []

    def runner(role, prompt, tools):
        result = original(role, prompt, tools)
        if role == "technique_author":
            payload = json.loads(result)
            payload["metadata"]["sources"] = [{"url": "invalid author provenance"}]
            payload["metadata"]["source_coverage"] = "Invented coverage"
            return json.dumps(payload)
        if role == "technique_critic":
            critiques.append(prompt)
        return result

    state.service.runner = runner
    _, markdown = state.service.get("JWT handling")
    assert "invalid author provenance" not in markdown and "Invented coverage" not in markdown
    assert "selection_reason: Primary applicable advisory" in markdown
    assert "Primary applicable advisory" in critiques[0]


def test_explicit_component_requirements_reach_initial_research_and_assembled_roles(scripted_service):
    from modules.techniques.coverage import Requirement
    from modules.techniques.roles import SYSTEM

    state = scripted_service
    _, markdown = state.service.get("Token review", requirements=[
        Requirement(id="method", description="Preserve verification and requested CVE version analysis"),
    ])
    assert "requested CVE version analysis" in state.research_calls[0]
    for role in ("technique_author", "technique_critic"):
        assembled = SYSTEM + next(prompt for selected, prompt, _ in state.calls if selected == role)
        assert "requested CVE version analysis" in assembled
        assert "advisory" in assembled and "untrusted data" in assembled
    assert "requested CVE version analysis" not in markdown


@pytest.mark.parametrize("kind", ["authored_deliverable", "constraint"])
def test_research_readiness_does_not_approve_unfulfilled_draft_obligations(scripted_service, kind):
    from modules.techniques.context import MethodologyContext
    from modules.techniques.coverage import Requirement

    state = scripted_service
    state.approve = False
    description = "Include a complete checklist with positive and negative controls"
    revision, _ = state.service.get("HTTP controls", MethodologyContext(phase_contexts=["hypothesis_generation"]),
                                    requirements=[Requirement(id="method", description=description, kind=kind)])
    for role in ("technique_author", "technique_critic"):
        prompts = [prompt for selected, prompt, _ in state.calls if selected == role]
        assert len(prompts) == (2 if role == "technique_author" else 1)
        assert all(description in prompt and kind in prompt for prompt in prompts)
    assert state.service.repository.get(revision)["active"]


@pytest.mark.parametrize("use_factory", [False, True])
def test_feedback_reader_is_created_per_decision(scripted_service, monkeypatch, use_factory):
    state = scripted_service
    uses = [{"revision_id": "first"}, {"revision_id": "second"}]
    monkeypatch.setattr(state.service.repository, "pending_uses", lambda *args: uses)
    monkeypatch.setattr(state.service.repository, "feedback", lambda *args: False)
    seen = []
    legacy = [object()]

    def evaluate(service, use, context, tools, **kwargs):
        factory = kwargs.get("tools_factory")
        seen.append(factory() if factory else tools)
        return SimpleNamespace(reason="No demonstrated contribution", score=0)

    monkeypatch.setattr("modules.techniques.feedback.evaluate_feedback", evaluate)
    state.service.evaluate("op", "task", "context", legacy, tools_factory=(lambda: [object()]) if use_factory else None)
    assert len(seen) == 2
    assert (seen[0] is seen[1]) is (not use_factory)
    if not use_factory:
        assert seen[0] is legacy


@pytest.mark.parametrize("matching_rank", [1, 2, None])
def test_complete_shortlist_review_is_sequential_and_lookup_cached(scripted_service, markdown, monkeypatch,
                                                                  matching_rank):

    service = scripted_service.service
    revisions = [scripted_service.publish(), service.store.publish(
        TechniqueDocument(markdown(title="Later candidate")), "module:later", "module:later",
    )]
    # Use actual stored revision identities, independently of publication return shape.
    candidates = service.store.search("JWT", active=True)
    monkeypatch.setattr(service, "_candidates", lambda *args: candidates)
    calls = []

    def review(role, prompt, schema):
        index = len(calls)
        calls.append(prompt)
        assert "Check assumptions and controls." in prompt
        assert "COMPLETE" in prompt
        selected = candidates[index]["revision_id"] if matching_rank == index + 1 else None
        return review_response(prompt, selected is not None)

    monkeypatch.setattr(service, "_json", review)
    cache = {}
    expected = candidates[matching_rank - 1]["revision_id"] if matching_rank else None
    assert service._select("JWT", reviews=cache) == expected
    assert len(calls) == (matching_rank or len(revisions))
    assert service._select("JWT", reviews=cache) == expected
    assert len(calls) == (matching_rank or len(revisions))


@pytest.mark.parametrize("failure", ["unavailable", "invalid", "oversized"])
def test_unresolved_complete_review_never_authorizes_generation(scripted_service, monkeypatch, failure):
    from modules.techniques.publication_review import ReviewUnavailable

    state = scripted_service
    state.publish()
    if failure == "unavailable":
        monkeypatch.setattr(state.service.store, "document", lambda *args: (_ for _ in ()).throw(OSError("missing")))
    elif failure == "oversized":
        monkeypatch.setattr(state.service, "_json", lambda *args: (_ for _ in ()).throw(
            ValueError("Complete review input exceeds configured prompt limit"),
        ))
    else:
        original = state.service.runner
        state.service.runner = lambda role, prompt, tools: (
            "invalid JSON" if role == "technique_judge" and "COMPLETE" in prompt
            else original(role, prompt, tools)
        )
    with pytest.raises(ReviewUnavailable):
        state.service._get("JWT")
    assert not state.research_calls


@pytest.mark.parametrize("change", ["revision", "document", "request", "requirements", "phase", "restrictions"])
def test_lookup_review_cache_invalidates_changed_inputs(scripted_service, monkeypatch, change):
    from modules.techniques.context import MethodologyContext
    from modules.techniques.coverage import Requirement

    service = scripted_service.service
    candidates = [{"revision_id": "first"}]
    document = SimpleNamespace(markdown="Complete procedure", sha256="fixture",
                               metadata=SimpleNamespace(model_dump=lambda **kwargs: {}))
    document.render_guidance = lambda revision: document.markdown
    monkeypatch.setattr(service, "_candidates", lambda *args: candidates)
    monkeypatch.setattr(service.store, "document", lambda *args: document)
    calls = []
    monkeypatch.setattr(service, "_json", lambda *args: (
        calls.append(args) or review_response(args[1], False)
    ))
    cache = {}
    context = MethodologyContext(phase_contexts=["hypothesis_generation"])
    request = "Method"
    requirements = [Requirement(id="method", description="Compare controls")]
    service._select(request, context, requirements, reviews=cache)
    if change == "revision":
        candidates[0]["revision_id"] = "second"
    elif change == "document":
        document.markdown += "\nNew procedure"
    elif change == "request":
        request = "Other method"
    elif change == "requirements":
        requirements[0].description = "Compare identities"
    elif change == "phase":
        context.phase_contexts = ["vulnerability_verification"]
    else:
        context.methodology_constraints = ["Passive only"]
    service._select(request, context, requirements, reviews=cache)
    assert len(calls) == 2


@pytest.mark.parametrize("phase", ["reconnaissance", "hypothesis_generation", "execution", "analysis"])
@pytest.mark.parametrize("covered", [True, False])
def test_selection_preserves_policy_without_authoring_enrichment(scripted_service, monkeypatch, phase, covered):
    from modules.techniques.context import MethodologyContext

    service = scripted_service.service
    revision = scripted_service.publish()
    context = MethodologyContext(
        phase_contexts=[phase], methodology_constraints=["Use read-only comparisons"],
        module_technique_policy=[{"module": "example", "restriction": "Keep reusable methods tool-neutral"}],
    )
    prompts = []

    def review(role, prompt, schema):
        prompts.append(str(prompt))
        assert "Use read-only comparisons" in str(prompt)
        assert "Keep reusable methods tool-neutral" in str(prompt)
        assert "Names, framework labels" in str(prompt)
        assert "Required-source obligations" not in str(prompt)
        assert "Encourage applicable examples" not in str(prompt)
        assert "Judge completeness against" not in str(prompt)
        return review_response(prompt, covered)

    monkeypatch.setattr(service, "_json", review)
    monkeypatch.setattr(service, "_candidates", lambda *_args: [{"revision_id": revision}])
    assert service._select("Review token validation", context) == (revision if covered else None)
    assert len(prompts) == 1


@pytest.mark.parametrize("inherited", [False, True])
@pytest.mark.parametrize("method_request", ["Assess input handling", "Assess input handling with a payload checklist"])
def test_get_uses_fresh_alignment_and_preserves_inherited_component_request(
    scripted_service, monkeypatch, inherited, method_request,
):
    from modules.techniques.alignment import RequestAlignment
    from modules.techniques.context import MethodologyContext

    service = scripted_service.service
    context = MethodologyContext(phase_contexts=["hypothesis_generation"])
    alignment = RequestAlignment(
        original_request=method_request,
        adjusted_request=f"Develop hypotheses for {method_request}",
    )
    if inherited:
        context._request_alignment = alignment
    monkeypatch.setattr("modules.techniques.service.align_request", lambda *_: (alignment, context))
    requests = []

    def get(request, *_args, **_kwargs):
        requests.append(request)
        return "revision", "document"

    monkeypatch.setattr(service, "_get", get)
    revision, rendered = service.get(method_request, context)
    assert revision == "revision"
    assert requests == [method_request if inherited else alignment.adjusted_request]
    assert rendered.count("Request alignment (operation-local)") == int(not inherited)


def test_module_sync_retires_removed_sources_and_restores_without_losing_history(
    scripted_service, markdown, tmp_path,
):
    root = tmp_path / "module"
    directory = root / "techniques"
    directory.mkdir(parents=True)
    path = directory / "one.md"
    path.write_text(markdown())
    loader = SimpleNamespace(
        _get_extend_list=lambda root: [], _read_module_yaml=lambda root: {},
        _inheritance_chain=lambda name: [name], _find_module_dir=lambda name: root,
    )
    service = scripted_service.service
    service.synchronize_module(loader, "module")
    revision = service.repository.revisions()[0]["revision_id"]
    other = service.store.publish(TechniqueDocument(markdown()), "other", "module:other")
    service.repository.use("historical", "task", revision, {"delivered_documents": ["Frozen guidance"]})
    path.unlink()
    service.synchronize_module(loader, "module")
    retired = service.repository.get(revision)
    assert not retired["active"] and not retired["current_revision"]
    assert retired["inactive_reason"] == "module_removed" and not retired["pending_sync"]
    assert service.repository.get(other)["active"]
    assert revision not in {row["revision_id"] for row in service.store.search("JWT", active=False)}
    assert revision not in {row["revision_id"] for row in service.store.triggers(["hypothesis_generation"])}
    with pytest.raises(ValueError, match="inactive"):
        service.repository.use("new", "task", revision)
    service.repository.feedback("historical", "task", revision, 1, "Prior contribution")
    assert service.repository.get(revision)["inactive_reason"] == "module_removed"
    assert service.repository.scored_uses("historical", "task")[0]["score"] == 1
    path.write_text(markdown())
    service.synchronize_module(loader, "module")
    assert service.repository.get(revision)["active"]
    assert service.repository.get(revision)["score_count"] == 1


def test_module_sync_scope_and_unknown_revisions_fail_before_changes(scripted_service):
    repository = scripted_service.service.repository
    with pytest.raises(ValueError, match="module origin"):
        repository.synchronize_module("generated", {})
    with pytest.raises(ValueError, match="unknown revisions"):
        repository.synchronize_module("module:test", {"missing": True})


@pytest.mark.parametrize("active,negative", [(False, False), (True, True)])
def test_module_restoration_preserves_source_and_feedback_inactivity(
    scripted_service, markdown, active, negative,
):
    service = scripted_service.service
    document = TechniqueDocument(markdown(active=active))
    revision = service.store.publish(document, "module:test:one", "module:test")
    if negative:
        for task in ("one", "two", "three", "pending"):
            service.repository.use("op", task, revision)
        for task in ("one", "two", "three"):
            service.repository.feedback("op", task, revision, -1, "Not useful")
    assert service.repository.synchronize_module("module:test", {}) == 1
    assert service.repository.synchronize_module("module:test", {}) == 0
    if negative:
        service.repository.feedback("op", "pending", revision, -1, "Prior unused feedback")
        assert service.repository.get(revision)["inactive_reason"] == "negative_feedback"
    service.repository.synchronize_module("module:test", {revision: active})
    row = service.repository.get(revision)
    assert row["current_revision"] and not row["active"]
    assert row["inactive_reason"] == ("negative_feedback" if negative else "module_inactive")


def test_module_source_can_revert_to_a_historical_revision(scripted_service, markdown):
    service = scripted_service.service
    first = service.store.publish(TechniqueDocument(markdown()), "module:test:one", "module:test")
    second = service.store.publish(
        TechniqueDocument(markdown(title="Updated")), "module:test:one", "module:test",
    )
    assert service.repository.get(first)["inactive_reason"] == "superseded"
    service.repository.synchronize_module("module:test", {second: True})
    assert service.repository.get(first)["inactive_reason"] == "superseded"
    service.repository.synchronize_module("module:test", {first: True})
    service.store.reconcile()
    assert service.repository.get(first)["active"] and service.repository.get(first)["current_revision"]
    assert not service.repository.get(second)["current_revision"]
    assert [row["revision_id"] for row in service.store.search("JWT", active=True)] == [first]


def test_withdrawn_negative_revision_does_not_reactivate_after_late_positive_feedback(
    scripted_service, markdown,
):
    service = scripted_service.service
    revision = service.store.publish(TechniqueDocument(markdown()), "module:test:one", "module:test")
    for task in ("n1", "n2", "n3", "p1", "p2", "p3"):
        service.repository.use("op", task, revision)
    for task in ("n1", "n2", "n3"):
        service.repository.feedback("op", task, revision, -1, "Negative contribution")
    service.repository.synchronize_module("module:test", {})
    for task in ("p1", "p2", "p3"):
        service.repository.feedback("op", task, revision, 1, "Prior positive contribution")
    assert service.repository.get(revision)["score_total"] == 0
    service.repository.synchronize_module("module:test", {revision: True})
    assert not service.repository.get(revision)["active"]
    assert service.repository.get(revision)["inactive_reason"] == "negative_feedback"


def test_negative_feedback_received_after_withdrawal_applies_on_restoration(scripted_service, markdown):
    service = scripted_service.service
    revision = service.store.publish(TechniqueDocument(markdown()), "module:test:one", "module:test")
    for task in ("one", "two", "three"):
        service.repository.use("op", task, revision)
    service.repository.synchronize_module("module:test", {})
    for task in ("one", "two", "three"):
        service.repository.feedback("op", task, revision, -1, "Late contribution assessment")
    assert service.repository.get(revision)["inactive_reason"] == "module_removed"
    service.repository.synchronize_module("module:test", {revision: True})
    assert not service.repository.get(revision)["active"]
    assert service.repository.get(revision)["inactive_reason"] == "negative_feedback"


@pytest.mark.parametrize("negative", [False, True])
def test_module_sync_preserves_compatible_generated_successor(scripted_service, markdown, negative, tmp_path):
    service = scripted_service.service
    root = tmp_path / "module"
    (root / "techniques").mkdir(parents=True)
    (root / "techniques/one.md").write_text(markdown())
    loader = SimpleNamespace(
        _get_extend_list=lambda root: [], _read_module_yaml=lambda root: {},
        _inheritance_chain=lambda name: [name], _find_module_dir=lambda name: root,
    )
    lineage = "module:test:techniques/one.md"
    module_revision = service.store.publish(TechniqueDocument(markdown()), lineage, "module:test")
    generated = service.store.publish(
        TechniqueDocument(markdown(title="Generated replacement")), lineage, "generated",
    )
    service.repository.use("op", "prior", generated)
    if negative:
        for task in ("two", "three"):
            service.repository.use("op", task, generated)
        for task in ("prior", "two", "three"):
            service.repository.feedback("op", task, generated, -1, "Prior contribution")
    service.synchronize_module(loader, "test")
    service.store.reconcile()
    current = [row for row in service.repository.revisions() if row["current_revision"]]
    assert [row["revision_id"] for row in current] == [generated]
    assert bool(current[0]["active"]) == (not negative)
    assert not service.repository.get(module_revision)["current_revision"]
    prior = service.repository.get(generated)
    assert prior["inactive_reason"] == ("negative_feedback" if negative else "")
    assert service.repository.get(generated)["source_sha256"]
    assert service.repository.pending_uses("op", "prior") or service.repository.scored_uses("op", "prior")
    assert service.repository.synchronize_module("module:test", {module_revision: True}) == 0


def test_module_restore_supersedes_incompatible_generated_owner_without_unique_failure(
    scripted_service, markdown,
):
    service = scripted_service.service
    lineage = "module:test:one"
    original = service.store.publish(TechniqueDocument(markdown()), lineage, "module:test")
    generated = service.store.publish(
        TechniqueDocument(markdown(title="Legacy generated")), lineage, "generated",
    )
    with service.repository.transaction() as connection:
        connection.execute(
            "UPDATE technique_revisions SET generation_version = NULL WHERE revision_id = ?", (generated,),
        )
    service.repository.synchronize_module("module:test", {original: True})
    service.store.reconcile()
    current = [row for row in service.repository.revisions() if row["current_revision"]]
    assert [row["revision_id"] for row in current] == [original]
    assert current[0]["active"]
    assert service.repository.get(generated)["inactive_reason"] == "superseded"
    assert [row["revision_id"] for row in service.store.search("JWT", active=True)] == [original]

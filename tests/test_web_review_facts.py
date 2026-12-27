"""Acquisition facts preserve declaration provenance, not behavioral conclusions."""

import json
from types import SimpleNamespace

import pytest

from modules.operation_plugins.web.review_facts import acquisition_summary, review_facts


@pytest.mark.parametrize("scenario", ["valid", "failed", "malformed", "unreadable", "changed_after_validation",
                                      "unchanged", "wrong_publication", "unrelated_tool", "missing_digest",
                                      "incomplete_new"])
def test_repair_requires_changed_exact_digest_from_current_validation(scenario):
    from modules.operation_plugins.web.review_facts import validate_repair_publication
    from modules.tools.memory import PublicationValidationError

    task = SimpleNamespace(recovery_context={"inventory_resolution": True,
        "inventory_assignment": [{"item_id": "subject", "target_id": "target-1"}]})
    doc = {"items": [], "unassessed_gaps": [
        {"item_id": "subject", "target_id": "target-1", "reason": "Source binding unavailable"}]}
    result = {"artifact_ref": "artifact:validated", "sha256": "new"}
    if scenario == "missing_digest":
        result.pop("sha256")
    outcome = SimpleNamespace(success=scenario != "failed",
        tool_name="read_artifact" if scenario == "unrelated_tool" else "recon_output_to_inventory_manifest",
        artifact_digest=None, raw_output_summary="",
        output_summary="narration" if scenario == "malformed" else json.dumps(result),
        structured_output=None if scenario == "malformed" else result)

    def load(reference):
        if scenario == "unreadable" and reference == "artifact:validated":
            raise OSError("unavailable")
        if scenario == "incomplete_new" and reference == "artifact:old":
            return doc, "old"
        return {} if scenario == "incomplete_new" else doc, (
            "mutated" if scenario == "changed_after_validation" else "new")

    references = ["artifact:other"] if scenario == "wrong_publication" else ["artifact:accepted-copy"]
    if scenario == "incomplete_new":
        references.insert(0, "artifact:old")
    if scenario == "wrong_publication":
        def load(reference):
            return doc, "other" if reference == "artifact:other" else "new"
    rejected = {"new"} if scenario == "unchanged" else {"old"}
    if scenario == "valid":
        validate_repair_publication(task, references, [outcome], rejected, load)
    else:
        with pytest.raises(PublicationValidationError, match="Publication incomplete|changed copy validated"):
            validate_repair_publication(task, references, [outcome], rejected, load)


@pytest.mark.parametrize("mode", ["runtime", "inventory", "procedure", "mapping_role", "recon_role"])
def test_mapping_review_omits_runtime_comparisons_and_includes_shared_semantics(mode):
    from modules.operation_plugins.web.review_facts import review_policy

    mapping = mode != "runtime"
    task = SimpleNamespace(acceptance=SimpleNamespace(basis=SimpleNamespace(
        procedure=SimpleNamespace(output_kind="inventory_manifest") if mode == "procedure" else None)),
        recovery_context={"inventory_resolution": mode == "inventory", "phase_task_contract": {
            "task_role": {"mapping_role": "mapping", "recon_role": "recon"}.get(mode, "execution")}})
    policy = "Shared\n## Runtime comparison review\nRequire successful owner execution\n## Mapping and shared review\nMap"
    rendered = review_policy(task, policy, "Declared inputs can remain symbolic")
    assert ("Require successful owner execution" in rendered) is not mapping
    assert ("Declared inputs can remain symbolic" in rendered) is mapping


def manifest():
    return {"items": [{"attributes": {"request_usage": {"method": "GET"}}}, {}],
            "mapping_coverage": [{"workstream": "api_contracts", "attempts": [
                {"outcome": "contract", "url": "https://target.test/spec", "artifact_ref": "artifact:spec"},
                {"outcome": "unavailable"}, {"outcome": "reference_document"},
            ]}, {"workstream": "other", "attempts": [{"outcome": "unavailable"}]}]}


@pytest.mark.parametrize("procedure", [None, SimpleNamespace(methods=("analyze",), gap_policy="record_unassessed")])
def test_review_facts_use_saved_records_and_frozen_scope(procedure):
    task = SimpleNamespace(acceptance=SimpleNamespace(
        basis=SimpleNamespace(procedure=procedure), criteria=[SimpleNamespace(id="criterion-1")]),
        recovery_context={"authentication_requirement": {"comparison": "none", "roles": []}})
    outcome = SimpleNamespace(success=True, tool_name="api_manifest_inventory", raw_output_summary="", artifact_refs=(),
                              output_summary=json.dumps({"artifact_ref": "artifact:inventory"}),
                              structured_output={"artifact_ref": "artifact:inventory"})
    facts = review_facts(task, [outcome], lambda ref: (manifest(), "digest"))
    assert '"criterion_ids": ["criterion-1"]' in facts
    assert "contracts=1, request_usages=1, failed_candidates=1" in facts
    assert "https://target.test/spec,artifact:spec" in facts
    assert "acquired_contracts[1]" in facts


@pytest.mark.parametrize("kind", ["failed", "other", "malformed", "unreadable"])
def test_review_facts_do_not_promote_unavailable_or_unstructured_output(kind):
    task = SimpleNamespace(acceptance=SimpleNamespace(basis=SimpleNamespace(procedure=None), criteria=[]),
                           recovery_context={})
    outcome = SimpleNamespace(success=kind != "failed", tool_name="other" if kind == "other"
                              else "api_manifest_inventory", raw_output_summary="", artifact_refs=(),
                              output_summary="narration" if kind == "malformed"
                              else json.dumps({"artifact_ref": "artifact:inventory"}),
                              structured_output=None if kind == "malformed"
                              else {"artifact_ref": "artifact:inventory"})

    def unavailable(ref):
        raise OSError("missing")

    assert "API acquisition" not in review_facts(task, [outcome], unavailable)


def test_empty_manifest_does_not_invent_contracts():
    assert acquisition_summary({}) == {"contracts": [], "contract_count": 0,
                                       "request_usage_count": 0, "failed_candidate_count": 0}


def test_journal_artifact_refs_survive_truncated_output_and_deduplicate():
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    task = SimpleNamespace(acceptance=SimpleNamespace(basis=SimpleNamespace(procedure=None), criteria=[]),
                           recovery_context={})
    result = {"artifact_ref": "artifact:inventory", "acquisition_summary": {"padding": "x" * 2000}}
    outcome = ToolOutcomeJournal().append(tool_use_id="fetch", tool_name="api_manifest_inventory",
        success=True, correctable=False, tool_input={}, output={"content": [{"text": json.dumps(result)}]})
    assert len(outcome.output_summary) <= 500
    assert "artifact:inventory" in outcome.artifact_refs
    facts = review_facts(task, [outcome, outcome], lambda _: (manifest(), "digest"))
    assert facts.count("API acquisition") == 1


def test_review_facts_use_structured_result_when_summary_is_truncated():
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    task = SimpleNamespace(acceptance=SimpleNamespace(basis=SimpleNamespace(procedure=None), criteria=[]),
                           recovery_context={})
    result = {"artifact_ref": "artifact:inventory", "detail": "x" * 600}
    outcome = ToolOutcomeJournal().append(
        tool_use_id="fetch", tool_name="api_manifest_inventory", success=True, correctable=False,
        tool_input={}, output=json.dumps(result), raw_output=json.dumps(result))
    assert len(outcome.output_summary) <= 500 and outcome.output_summary.endswith("...")
    assert outcome.structured_output == result
    facts = review_facts(task, [outcome], lambda _: (manifest(), "digest"))
    assert "contracts=1, request_usages=1, failed_candidates=1" in facts


def test_repair_fallback_uses_structured_result_when_summary_is_truncated():
    from modules.handlers.tool_recovery import ToolOutcome
    from modules.operation_plugins.web.review_facts import validate_repair_publication

    task = SimpleNamespace(recovery_context={"inventory_resolution": True,
        "inventory_assignment": [{"item_id": "subject", "target_id": "target-1"}]})
    result = {"artifact_ref": "artifact:validated", "sha256": "new", "detail": "x" * 600}
    full = json.dumps(result)
    outcome = ToolOutcome(sequence=1, tool_use_id="validation",
        tool_name="recon_output_to_inventory_manifest", success=True, correctable=False,
        input_summary="", output_summary=full[:497] + "...", raw_output_summary=full[:497] + "...",
        structured_output=result)
    document = {"items": [], "unassessed_gaps": [
        {"item_id": "subject", "target_id": "target-1", "reason": "Source binding unavailable"}]}
    validate_repair_publication(task, ["artifact:accepted-copy"], [outcome], {"old"},
                                lambda _: (document, "new"))


def test_unrelated_manifests_do_not_become_api_acquisition():
    task = SimpleNamespace(acceptance=SimpleNamespace(basis=SimpleNamespace(procedure=None), criteria=[]),
                           recovery_context={})
    outcome = SimpleNamespace(success=True, tool_name="api_manifest_inventory", artifact_refs=("artifact:other",),
                              raw_output_summary="", output_summary="", structured_output=None)
    assert "API acquisition" not in review_facts(task, [outcome], lambda _: ({"items": []}, "digest"))


def test_discovery_reviews_keep_exact_copy_diagnostics():
    from modules.operation_plugins.web.review_facts import discovery_reviews

    task = SimpleNamespace(recovery_context={"inventory_resolution": True, "inventory_assignment": [
        {"item_id": "subject", "target_id": "target-1"}]})
    gap = {"item_id": "subject", "reason": "Missing binding"}
    doc = {"items": [{"id": "subject", "target_id": "target-1",
                       "attributes": {"resolution_status": "unresolved_gap"}}], "unassessed_gaps": [gap]}
    reviews = discovery_reviews(task, ["artifact:frozen", "artifact:frozen", "memory:unrelated"],
                                lambda ref: (doc, "digest"))
    assert len(reviews) == 1
    assert reviews[0]["subjects"][0]["resolution_status_present"] is True
    assert reviews[0]["subjects"][0]["gap_present"] is True
    assert reviews[0]["validated"] is False
    assert reviews[0]["errors"][0]["target_id"] == "target-1"
    gap["target_id"] = "target-1"
    assert discovery_reviews(task, ["artifact:fixed"], lambda _: (doc, "new"))[0]["validated"] is True


def test_discovery_review_facts_render_subjects_errors_and_unavailable_copy():
    task = SimpleNamespace(acceptance=SimpleNamespace(basis=SimpleNamespace(procedure=None), criteria=[]),
        recovery_context={"inventory_resolution": True, "inventory_assignment": [
            {"item_id": "subject", "target_id": "target-1"}]})
    results = [SimpleNamespace(status="satisfied", evidence_refs=["artifact:published", "artifact:missing"])]

    def load(ref):
        if ref.endswith("missing"):
            raise OSError("missing")
        return {"items": []}, "digest"

    facts = review_facts(task, [], load, results)
    assert "subjects[1]" in facts and "errors[1]" in facts
    assert "artifact:published,digest,false" in facts
    assert "manifest_unavailable" in facts
    assert "semantic support remains for review" in facts


def test_publication_validator_rejects_missing_evidence_and_accepts_gap():
    from types import SimpleNamespace

    import pytest

    from modules.operation_plugins.web.review_facts import validate_publication

    task = SimpleNamespace(recovery_context={
        "inventory_resolution": True,
        "inventory_assignment": [{"item_id": "subject", "target_id": "target-1"}],
    })
    manifest = {"items": [{"id": "subject", "target_id": "target-1", "attributes": {
        "source_subject_ids": ["subject"],
        "request_usage": {"method": "GET", "url": "https://target.test/resource",
                          "parameters": [], "headers": [], "body": {"state": "absent"}},
    }}]}
    def loader(reference):
        return manifest, "digest"

    with pytest.raises(ValueError, match="attributes.usage_evidence"):
        validate_publication(task, ["artifact:manifest.json"], loader)
    manifest["unassessed_gaps"] = [{
        "item_id": "subject", "target_id": "target-1", "reason": "No source binding",
    }]
    validate_publication(task, ["artifact:manifest.json"], loader)


@pytest.mark.parametrize("mode", ["normal", "truncated", "changed", "unavailable"])
def test_publication_repair_excerpts_are_bounded_and_digest_bound(mode):
    from modules.operation_plugins.web.review_facts import publication_repair_context

    def load(ref):
        assert ref == "artifact:rejected"
        if mode == "unavailable":
            raise OSError("not readable")
        return {"items": [{"id": "subject", "value": "x" * 200}],
                "unassessed_gaps": []}, "changed" if mode == "changed" else "digest"

    rendered = publication_repair_context([{"artifact_ref": "artifact:rejected", "sha256": "digest", "subjects": [{"item_id": "subject"}]}], load,
                                        max_chars=100 if mode == "truncated" else 8000)
    if mode == "changed":
        assert "changed since rejection" in rendered
        assert "subject" not in rendered
    elif mode == "unavailable":
        assert "Unavailable publication" in rendered
    elif mode == "truncated":
        assert "Excerpt truncated" in rendered
        assert len(rendered) < 200
    else:
        assert "items[1]{entry}" in rendered
        assert "subject" in rendered


def test_repair_excerpt_selects_assigned_subject_at_end_of_large_manifest():
    from modules.operation_plugins.web.review_facts import publication_repair_context

    document = {"items": [
        {"id": f"unrelated-{index}", "value": "x" * 1000} for index in range(750)
    ] + [{"id": "assigned", "value": "required correction"}],
        "unassessed_gaps": [{"item_id": "assigned", "reason": "missing input"}]}
    excerpt = publication_repair_context([
        {"artifact_ref": "artifact:large", "sha256": "digest", "subjects": [{"item_id": "assigned"}]},
    ], lambda _: (document, "digest"))
    assert len(excerpt) < 8000
    assert "required correction" in excerpt
    assert "missing input" in excerpt
    assert "unrelated-" not in excerpt


def test_publication_repair_excerpt_skips_non_dict_manifest_rows():
    from modules.operation_plugins.web.review_facts import publication_repair_context

    document = {"items": ["stale-note", {"id": "assigned", "value": "required correction"}],
                "unassessed_gaps": [{"item_id": "assigned", "reason": "missing input"},
                                    ("Controller filtered 1 invalid or out-of-scope inventory item(s); "
                                     "manifest remains usable with retained items.")]}
    excerpt = publication_repair_context([
        {"artifact_ref": "artifact:rejected", "sha256": "digest", "subjects": [{"item_id": "assigned"}]},
    ], lambda _: (document, "digest"))
    assert "required correction" in excerpt
    assert "missing input" in excerpt
    assert "Controller filtered" not in excerpt
    assert "stale-note" not in excerpt


def test_publication_repair_excerpt_skips_non_dict_review_rows():
    from modules.operation_plugins.web.review_facts import publication_repair_context

    document = {"items": [{"id": "assigned", "value": "required correction"}],
                "unassessed_gaps": [{"item_id": "assigned", "reason": "missing input"}]}
    excerpt = publication_repair_context([
        {"artifact_ref": "artifact:rejected", "sha256": "digest",
         "subjects": ["stale-note", {"item_id": "assigned"}],
         "errors": ["stale-note", {"item_id": "assigned", "reason": "unresolved"}]},
    ], lambda _: (document, "digest"))
    assert "required correction" in excerpt
    assert "missing input" in excerpt


@pytest.mark.parametrize("scenario", ["valid", "failed", "mutated", "unchanged", "unrelated", "incomplete"])
def test_repair_uses_journal_digest_when_validation_summary_is_truncated(scenario):
    from modules.handlers.tool_recovery import ToolOutcomeJournal
    from modules.operation_plugins.web.review_facts import validate_repair_publication
    from modules.tools.memory import PublicationValidationError

    task = SimpleNamespace(recovery_context={"inventory_resolution": True,
        "inventory_assignment": [{"item_id": "subject", "target_id": "target-1"}]})
    reference = "artifact:artifacts/" + "publication_" * 60 + ".json"
    digest = "a" * 64
    result = json.dumps({"path": "x" * 600, "artifact_ref": reference, "sha256": digest})
    outcome = ToolOutcomeJournal().append(
        tool_use_id="validation", tool_name="read_artifact" if scenario == "unrelated"
        else "recon_output_to_inventory_manifest", success=scenario != "failed", correctable=False,
        tool_input={}, output=result,
    )
    assert len(outcome.raw_output_summary) == 500
    with pytest.raises(ValueError):
        json.loads(outcome.raw_output_summary)
    assert outcome.artifact_digest == (reference, digest)
    document = {"items": [], "unassessed_gaps": [] if scenario == "incomplete" else [
        {"item_id": "subject", "target_id": "target-1", "reason": "Required input unavailable"}]}

    def load(ref):
        assert ref == reference
        return document, "b" * 64 if scenario == "mutated" else digest

    rejected = {digest} if scenario == "unchanged" else {"old"}
    if scenario == "valid":
        validate_repair_publication(task, [reference], [outcome], rejected, load)
    else:
        with pytest.raises(PublicationValidationError):
            validate_repair_publication(task, [reference], [outcome], rejected, load)


def test_review_facts_bind_accepted_publication_and_unresolved_outcomes():
    task = SimpleNamespace(acceptance=SimpleNamespace(criteria=[], basis=SimpleNamespace(procedure=None)),
                           recovery_context={"inventory_resolution": True, "inventory_assignment": [
                               {"item_id": "subject", "target_id": "target"}]})
    accepted = SimpleNamespace(status="satisfied", evidence_refs=["artifact:repair.json"])
    manifest = {"items": [], "unassessed_gaps": [
        {"item_id": "subject", "target_id": "target", "reason": "Missing source binding"}]}
    text = review_facts(task, [], lambda reference: (manifest, "digest"), [accepted])
    assert "artifact:repair.json,digest,true" in text
    assert "subject_outcomes" in text
    assert "unresolved" in text
    assert "unrelated mutable inventory_manifest.json need not contain these subjects" in text


@pytest.mark.parametrize("valid_gap", [True, False])
def test_gap_producer_to_assessor_preserves_exact_publication_semantics(valid_gap):
    from modules.operation_plugins.web.review_facts import validate_publication
    from modules.tools.memory import PublicationValidationError

    task = SimpleNamespace(
        acceptance=SimpleNamespace(basis=SimpleNamespace(procedure=None), criteria=[]),
        recovery_context={"inventory_resolution": True, "inventory_assignment": [
            {"item_id": "subject", "target_id": "target-1"}]},
    )
    publication = {"items": [], "unassessed_gaps": [
        {"item_id": "subject", "target_id": "target-1" if valid_gap else "other",
         "reason": "Source inputs unavailable"}]}

    def load(reference):
        assert reference == "artifact:accepted"
        return publication, "exact-digest"

    if valid_gap:
        validate_publication(task, ["artifact:accepted"], load)
    else:
        with pytest.raises(PublicationValidationError):
            validate_publication(task, ["artifact:accepted"], load)
    facts = review_facts(task, [], load, [SimpleNamespace(
        status="satisfied", evidence_refs=["artifact:accepted"])])
    assert "exact-digest" in facts
    assert "A valid exact gap does not require source_subject_ids" in facts
    assert "Review its evidence-backed reason instead" in facts


@pytest.mark.parametrize("different", [True, False])
def test_discovery_review_selects_one_digest_or_rejects_ambiguity(different):
    from modules.operation_plugins.web.review_facts import discovery_reviews

    task = SimpleNamespace(recovery_context={"inventory_resolution": True, "inventory_assignment": [
        {"item_id": "subject", "target_id": "target"}]})
    manifest = {"items": [], "unassessed_gaps": [
        {"item_id": "subject", "target_id": "target", "reason": "No binding"}]}

    def load(reference):
        if reference == "artifact:missing":
            raise OSError("missing")
        return manifest, reference if different else "same"

    reviews = discovery_reviews(task, ["artifact:a", "artifact:b", "artifact:missing"], load)
    assert len(reviews) == 1
    assert reviews[0]["validated"] is not different
    if different:
        assert reviews[0]["error"] == "ambiguous_publication"

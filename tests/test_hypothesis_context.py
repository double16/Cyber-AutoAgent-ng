"""Durable hypothesis inputs, inspection reuse, and current publication review."""

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from modules.agents import hypothesis_context as context
from modules.handlers.tool_recovery import ToolOutcome, ToolOutcomeJournal
from modules.tools import memory
from tests.test_hypotheses import hypothesis, no_test, publish
from tests.test_hypotheses import producer as producer


def test_missing_subject_packet_selects_records_and_retained_sources(producer, tmp_path):
    items = [
        {"id": "parent", "kind": "endpoint", "target_id": "target-1", "value": "https://target.test", "attributes": {}},
        {"id": "missing", "kind": "parameter", "target_id": "target-1", "value": "query", "attributes": {
            "endpoint_id": "parent", "source_artifact_refs": ["artifact:implementation.js"],
        }},
        {"id": "complete", "kind": "parameter", "target_id": "target-1", "value": "unrelated-subject", "attributes": {}},
    ]
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"schema_version": 1, "items": items, "unassessed_gaps": []}))
    _, digest = memory._load_inventory_manifest("artifact:inventory.json", persist_normalization=False)
    task = replace(producer, acceptance=replace(producer.acceptance, manifest_hash="", basis=replace(
        producer.acceptance.basis, snapshot_hash=digest, item_ids=("parent", "missing", "complete"),
        source_refs=("artifact:inventory.json",),
    )))
    journal = context.hypothesis_inspection_journal(task, "OP_TEST", str(tmp_path))
    journal.record_inspection("get_inventory_item", "lookup", {"item_id": "missing"}, '{"item":{}}', ())
    journal.record_inspection("read_artifact", "read", {}, '{"content":"relevant implementation"}',
                              ("artifact:implementation.js",))
    journal.record_inspection("read_artifact", "other", {}, '{"content":"unrelated evidence"}', ("artifact:other.js",))
    unavailable = journal.record_inspection("read_artifact", "deleted", {}, '{"content":"deleted"}', ())
    (tmp_path / unavailable.removeprefix("artifact:")).unlink()
    result = context.missing_subject_context(task, "OP_TEST", str(tmp_path), ["missing"])
    assert "relevant implementation" in result and "unrelated evidence" not in result
    assert "unrelated-subject" not in result and "parent" in result
    packet = next((tmp_path / "artifacts/hypothesis_context").glob("*-missing.json"))
    saved = json.loads(packet.read_text())
    assert [row["id"] for row in saved["assigned"]] == ["missing"]
    assert [row["id"] for row in saved["linked"]] == ["parent"]
    items[1]["attributes"]["large"] = "x" * 10000
    path.write_text(json.dumps({"schema_version": 1, "items": items, "unassessed_gaps": []}))
    _, digest = memory._load_inventory_manifest("artifact:inventory.json", persist_normalization=False)
    task = replace(task, acceptance=replace(task.acceptance, manifest_hash="", basis=replace(
        task.acceptance.basis, snapshot_hash=digest,
    )))
    result = context.missing_subject_context(task, "OP_TEST", str(tmp_path), ["missing"])
    assert "x" * 1000 not in result and "Omitted attributes" in result
    stale = replace(task, acceptance=replace(task.acceptance, manifest_hash="", basis=replace(
        task.acceptance.basis, snapshot_hash="stale",
    )))
    assert "Frozen inventory snapshot changed" in context.missing_subject_context(stale, "OP_TEST", str(tmp_path), ["missing"])


@pytest.mark.parametrize("content", ["HTTP response", "Network banner", "Filesystem configuration"])
def test_missing_subject_packet_preserves_noninventory_frozen_evidence(producer, tmp_path, content):
    (tmp_path / "source.txt").write_text(content)
    producer = replace(producer, acceptance=replace(producer.acceptance, manifest_hash="", basis=replace(
        producer.acceptance.basis, source_refs=("artifact:source.txt",),
    )))
    journal = context.hypothesis_inspection_journal(producer, "OP_TEST", str(tmp_path))
    reference = producer.acceptance.basis.source_refs[0]
    journal.record_inspection("read_artifact", "read", {}, json.dumps({"content": content}), (reference,))
    result = context.missing_subject_context(producer, "OP_TEST", str(tmp_path), ["subject"])
    assert content in result
    assert "Unavailable frozen records" in result


@pytest.mark.parametrize("value,kind", [
    ("https://target.test/resource", "endpoint"), ("tcp://target.test:9000", "service"),
    ("/workspace/source", "workflow"),
])
def test_frozen_records_reused_across_cycles_without_parsing_again(producer, tmp_path, monkeypatch, value, kind):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"schema_version": 1, "unassessed_gaps": [], "items": [{
        "id": "subject", "target_id": "target-1", "kind": kind, "value": value, "attributes": {},
    }]}))
    _manifest, digest = memory._load_inventory_manifest("artifact:inventory.json", persist_normalization=False)
    producer = replace(producer, acceptance=replace(producer.acceptance, manifest_hash="", basis=replace(
        producer.acceptance.basis, snapshot_hash=digest,
    )))
    loader = Mock(wraps=context._load_inventory_manifest)
    monkeypatch.setattr(context, "_load_inventory_manifest", loader)
    first = context.frozen_input_context(producer, str(tmp_path))
    assert value in first and "not completion evidence" in first
    assert context.frozen_input_context(producer, str(tmp_path)) == first
    assert loader.call_count == 1
    artifact_path = next(path for path in (tmp_path / "artifacts" / "hypothesis_context").glob("*.json")
                         if "-" not in path.stem)
    assert json.loads(artifact_path.read_text())["items"][0]["attributes"] == {}
    path.write_text(path.read_text().replace(value, value + "-changed"))
    assert "snapshot changed" in context.frozen_input_context(producer, str(tmp_path))
    assert loader.call_count == 2


def test_oversized_inventory_attributes_remain_complete_on_disk(producer, tmp_path, monkeypatch):
    monkeypatch.setattr(context, "_load_inventory_manifest", lambda *_args, **_kwargs: ({"items": [{
        "id": "subject", "kind": "service", "value": "service", "attributes": {"large": "x" * 20_000},
    }]}, producer.acceptance.basis.snapshot_hash))
    rendered = context.frozen_input_context(producer, str(tmp_path))
    assert "x" * 100 not in rendered
    path = next(path for path in (tmp_path / "artifacts" / "hypothesis_context").glob("*.json")
                         if "-" not in path.stem)
    assert len(json.loads(path.read_text())["items"][0]["attributes"]["large"]) == 20_000


def test_invalid_inventory_context_is_not_invented(producer, tmp_path):
    (tmp_path / "inventory.json").write_text("{}")
    rendered = context.frozen_input_context(producer, str(tmp_path))
    assert "unavailable" in rendered
    assert "do not invent" in rendered


def test_hypothesis_context_renders_authoritative_provenance_for_each_operation(producer, tmp_path, monkeypatch):
    interaction = {
        "operations": ["GET", "POST"], "operation_provenance": "observed",
        "operation_provenance_by_operation": {"GET": "observed", "POST": "inferred"},
    }
    monkeypatch.setattr(context, "_load_inventory_manifest", lambda *_args, **_kwargs: ({"items": [{
        "id": "subject", "kind": "endpoint", "value": "https://target.test/resource",
        "attributes": {"interaction": interaction},
    }]}, producer.acceptance.basis.snapshot_hash))
    rendered = context.frozen_input_context(producer, str(tmp_path))
    operations = rendered.split("recorded_operations", 1)[1].split("recorded_inputs", 1)[0]
    assert "POST" in operations and "inferred" in operations and "observed" in operations
    assert "recorded_operations" in rendered and "recorded_inputs" in rendered


@pytest.mark.parametrize("parent_kind,parent_target,child_target,link,child_kind,included", [
    ("endpoint", "one", "one", "subject", "parameter", True),
    ("endpoint", "one", "two", "subject", "parameter", False),
    ("endpoint", None, None, "subject", "parameter", False),
    ("endpoint", "one", "one", "other", "parameter", False),
    ("endpoint", "one", "one", None, "parameter", False),
    ("service", "one", "one", "subject", "parameter", False),
    ("workflow", "one", "one", "subject", "parameter", False),
    ("endpoint", "one", "one", "subject", "endpoint", False),
])
def test_supporting_parameters_require_explicit_same_target_endpoint(
    producer, parent_kind, parent_target, child_target, link, child_kind, included,
):
    parent = {"id": "subject", "kind": parent_kind, "target_id": parent_target}
    child = {"id": "input", "kind": child_kind, "target_id": child_target,
             "attributes": {"endpoint_id": link}}
    assigned, supporting = context._subject_records(producer, [parent, child, child])
    assert assigned == [parent]
    assert supporting == ([child] if included else [])


def test_linked_inputs_render_with_provenance_without_expanding_assignment(producer, tmp_path, monkeypatch):
    items = [{"id": "subject", "kind": "endpoint", "target_id": "one", "value": "https://target.test/object",
              "attributes": {"interaction": {"inputs": [], "operations": ["GET"]}}}]
    for name in ("path", "format"):
        items.append({"id": name, "kind": "parameter", "target_id": "one", "value": name,
                      "attributes": {"endpoint_id": "subject", "interaction": {
                          "inputs": [{"name": name, "location": "query"}], "operations": ["PUT"],
                          "operation_provenance": "inferred", "evidence_refs": ["artifact:observation.txt"],
                      }}})
    monkeypatch.setattr(context, "_load_inventory_manifest", lambda *_a, **_kw: (
        {"items": items}, producer.acceptance.basis.snapshot_hash,
    ))
    rendered = context.frozen_input_context(producer, str(tmp_path))
    assert "recorded_inputs[3]" in rendered
    assert "path" in rendered and "format" in rendered and "query" in rendered
    assert "PUT" in rendered and "GET" in rendered and "inferred" in rendered
    assert "artifact:observation.txt" in rendered
    assert "not additional publication subjects" in rendered
    saved = next(p for p in (tmp_path / "artifacts/hypothesis_context").glob("*.json") if "-" not in p.stem)
    payload = json.loads(saved.read_text())
    assert [i["id"] for i in payload["items"]] == ["subject"]
    assert len(payload["supporting_items"]) == 2
    assert tuple(producer.acceptance.basis.item_ids) == ("subject",)
    assert "artifact:observation.txt" in context.prerequisite_input_sources(producer, {"artifact:inventory.json"})
    payload["identity"]["context_version"] = 1
    payload["supporting_items"] = []
    saved.write_text(json.dumps(payload))
    assert "path" in context.frozen_input_context(producer, str(tmp_path))
    assert len(json.loads(saved.read_text())["supporting_items"]) == 2


def test_oversized_input_summary_retains_complete_supporting_records(producer, tmp_path, monkeypatch):
    items = [{"id": "subject", "kind": "endpoint", "target_id": "one", "value": "subject", "attributes": {}},
             {"id": "input", "kind": "parameter", "target_id": "one", "value": "input", "attributes": {
                 "endpoint_id": "subject", "interaction": {"inputs": [{"name": "x" * 13_000}]},
             }}]
    monkeypatch.setattr(context, "_load_inventory_manifest", lambda *_a, **_kw: (
        {"items": items}, producer.acceptance.basis.snapshot_hash,
    ))
    rendered = context.frozen_input_context(producer, str(tmp_path))
    assert "Input summary exceeds prompt limit" in rendered
    assert "x" * 100 not in rendered
    saved = next(p for p in (tmp_path / "artifacts/hypothesis_context").glob("*.json") if "-" not in p.stem)
    assert json.loads(saved.read_text())["supporting_items"] == [items[1]]


def test_inspection_ledger_is_bounded_durable_and_distinguishes_pages(producer, tmp_path):
    assert context.inspection_context(producer, str(tmp_path)) == ""
    outcomes = [ToolOutcome(
        sequence=index, tool_use_id=str(index), tool_name="read_artifact", success=True, correctable=False,
        input_summary=json.dumps({"path": "artifact:inventory.json", "start_line": index}),
        output_summary="not retained", artifact_refs=("artifact:inventory.json",),
    ) for index in range(30)]
    outcomes += [replace(outcomes[0], success=False), replace(outcomes[0], tool_name="unrelated")]
    context.retain_inspections(producer, outcomes, str(tmp_path))
    path = next((tmp_path / "artifacts" / "hypothesis_context").glob("*-inspections.json"))
    entries = json.loads(path.read_text())
    assert len(entries) == 24
    assert len({entry["input"] for entry in entries}) == 24
    context.retain_inspections(producer, [outcomes[12]], str(tmp_path))
    assert len(json.loads(path.read_text())) == 24
    rendered = context.inspection_context(replace(producer, recovery_context={}), str(tmp_path))
    assert "Already inspected" in rendered and "artifact:inventory.json" in rendered
    assert "not retained" not in path.read_text()


def test_review_contains_latest_records_and_no_hypothesis_dispositions(producer, tmp_path):
    first, writer = publish(producer, tmp_path)
    second = json.loads(writer(subjects=[{
        "item_id": "subject", "disposition": "supplied", "hypotheses": [hypothesis("Second path")],
    }]))
    rendered = context.publication_review(producer, "OP_TEST")
    assert second["artifact_ref"] in rendered and first["artifact_ref"] not in rendered
    assert rendered.count("### Hypothesis ") == 2 and "Second path" in rendered
    assert "Comparison views" in rendered and "comparison[10]" in rendered
    assert "negative_expectations" in rendered and "Older snapshots" in rendered
    assert rendered.index("authentication_requirement") < rendered.index("safe_test_steps")
    assert rendered.endswith("\n")
    assembled = rendered + "Keep observed facts distinct from conclusions.\n## Semantic rubric"
    assert assembled.splitlines()[-2] == "Keep observed facts distinct from conclusions."
    writer(subjects=[no_test(reason="This item has no supported security implication")], mode="replace")
    rendered = context.publication_review(producer, "OP_TEST")
    assert "no_testable_hypotheses" in rendered and "### Hypothesis " not in rendered
    assert "no supported security implication" in rendered


def test_review_rejects_corrupt_latest_without_using_history(producer, tmp_path):
    binding, _writer = publish(producer, tmp_path)
    from modules.tools.artifact import resolve_operation_artifact_path

    Path(resolve_operation_artifact_path(binding["artifact_ref"])).write_text("corrupt")
    with pytest.raises(ValueError, match="digest changed"):
        context.publication_review(producer, "OP_TEST")


@pytest.mark.parametrize("subject", ["https://target.test/hidden-upload", "tcp://target.test:9000", "/source/upload.py"])
def test_prerequisite_reader_follows_only_assigned_provenance(producer, tmp_path, monkeypatch, subject):
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"implementation": "artifact:implementation.txt"}))
    (tmp_path / "implementation.txt").write_text("file and fileName; preview renderer")
    monkeypatch.setattr(context, "resolve_operation_artifact_path", lambda ref: str(tmp_path / ref[9:]))
    monkeypatch.setattr(context, "_load_inventory_manifest", lambda *_args, **_kwargs: ({"items": [
        {"id": "subject", "kind": "workflow", "target_id": "one", "value": subject,
         "attributes": {"source_artifact_refs": [
            "artifact:summary.json", "artifact:missing.json", "artifact:invalid.json",
            "artifact:large.json", "artifact:list.json", 7,
        ]}},
        {"id": "unassigned", "kind": "workflow", "target_id": "one", "value": "unassigned",
         "attributes": {"implementation_refs": ["artifact:unrelated.txt"]}},
    ]}, producer.acceptance.basis.snapshot_hash))
    (tmp_path / "invalid.json").write_text("not JSON")
    (tmp_path / "large.json").write_text("x" * 1_000_001)
    (tmp_path / "list.json").write_text("[]")
    sources = context.prerequisite_input_sources(producer, {"artifact:inventory.json"})
    assert "artifact:implementation.txt" in sources
    assert "artifact:unrelated.txt" not in sources
    from modules.tools import hypotheses as reader
    result = json.loads(reader.build_hypothesis_input_reader(sources)(source_ref="artifact:implementation.txt"))
    assert "fileName" in result["text"]
    assert "artifact:implementation.txt" in sources


@pytest.mark.parametrize("failure", ["changed", "unavailable"])
def test_prerequisite_sources_do_not_expand_invalid_frozen_inputs(producer, monkeypatch, failure):
    def load(*_args, **_kwargs):
        if failure == "unavailable":
            raise ValueError("missing")
        return {"items": []}, "changed"
    monkeypatch.setattr(context, "_load_inventory_manifest", load)
    assert context.prerequisite_input_sources(producer, {"artifact:inventory.json"}) == {"artifact:inventory.json"}


@pytest.mark.parametrize("provenance", ["observed", "inferred", None])
@pytest.mark.parametrize("value,kind", [
    ("https://target.test/hidden-upload", "endpoint"),
    ("tcp://target.test:9000", "service"), ("/workspace/upload.py", "workflow"),
])
def test_normal_context_resolves_old_summary_links_and_preserves_provenance(
    producer, tmp_path, provenance, value, kind,
):
    interaction = {"operations": ["GET"], "inputs": []}
    if provenance is not None:
        interaction["operation_provenance"] = provenance
    manifest = {"schema_version": 1, "unassessed_gaps": [], "items": [{
        "id": "subject", "target_id": "target-1", "kind": kind, "value": value,
        "attributes": {"interaction": interaction, "source_artifact_refs": ["artifact:summary.json"]},
    }]}
    (tmp_path / "inventory.json").write_text(json.dumps(manifest))
    _, digest = memory._load_inventory_manifest("artifact:inventory.json", persist_normalization=False)
    producer = replace(producer, acceptance=replace(producer.acceptance, manifest_hash="", basis=replace(
        producer.acceptance.basis, snapshot_hash=digest,
    )))
    (tmp_path / "summary.json").write_text(json.dumps({"analysis_artifact": "artifact:implementation.js"}))
    implementation = tmp_path / "implementation.js"
    implementation.write_text('const fileName = input; renderHtml(fileName); upload(file, fileName);')
    rendered = context.frozen_input_context(producer, str(tmp_path))
    assert "artifact:implementation.js" in rendered and "artifact:summary.json" in rendered
    assert "availability is not inspection or semantic support" in rendered
    assert (provenance or "unknown") in rendered
    assert "renderHtml" not in rendered
    implementation.unlink()
    assert "unavailable" in context.frozen_input_context(producer, str(tmp_path))
    assert producer.acceptance.basis.snapshot_hash == digest


@pytest.mark.parametrize("tool,field,lookup", [
    ("read_artifact", "path", {"start_line": 10, "max_lines": 20}),
    ("search_artifact", "path", {"search_pattern": "upload", "context_lines": 3}),
    ("get_inventory_item", "manifest_ref", {"item_id": "subject"}),
    ("read_hypothesis_input", "source_ref", {"offset": 4000, "max_chars": 2000}),
])
def test_inspected_inputs_are_independent_of_truncated_inputs_and_returned_references(
    producer, tmp_path, tool, field, lookup,
):
    journal = ToolOutcomeJournal()
    outcome = journal.append(tool_use_id="inspect", tool_name=tool, success=True, correctable=False,
                             tool_input={"padding": "x" * 700, field: str(tmp_path / "observation.txt"), **lookup},
                             output={"artifact_ref": "artifact:returned-only.txt"})
    assert "observation.txt" not in outcome.input_summary
    context.retain_inspections(producer, [outcome, replace(outcome, success=False)], str(tmp_path))
    path = context._inspection_path(producer, str(tmp_path))
    entries = json.loads(path.read_text())
    assert len(entries) == 1
    assert entries[0]["inspected_reference"] == "artifact:observation.txt"
    assert entries[0]["lookup"] == lookup
    assert entries[0]["returned_references"] == ["artifact:returned-only.txt"]
    rendered = context.inspection_context(producer, str(tmp_path))
    assert "Returned references alone are not inspected" in rendered
    assert "may cover only part" in rendered


@pytest.mark.parametrize("inputs", [None, {}, {"path": 4}, {"path": "https://remote.test/code"}])
def test_missing_or_invalid_structured_inputs_do_not_prove_inspection(producer, tmp_path, inputs):
    outcome = ToolOutcome(sequence=1, tool_use_id="read", tool_name="read_artifact", success=True,
                          correctable=False, input_summary="truncated", output_summary="returned",
                          artifact_refs=("artifact:returned-only.txt",), structured_input=inputs)
    context.retain_inspections(producer, [outcome], str(tmp_path))
    entry = json.loads(context._inspection_path(producer, str(tmp_path)).read_text())[0]
    assert not entry["inspected_reference"]
    assert entry["returned_references"] == ["artifact:returned-only.txt"]


def test_investigation_inspection_retains_only_ranges_returned_to_worker(producer, tmp_path):
    output = {"view": "investigation", "context_entries": [
        {"type": "source_reference", "reference": "artifact:listed-only.js"},
        {"type": "source_excerpt", "reference": "artifact:inspected.js", "line": 5, "column": 1,
         "sha256": "digest", "text": "fetch(input)"},
    ]}
    lookup = {"item_id": "subject", "view": "investigation", "context_offset": 20, "context_limit": 5}
    outcome = ToolOutcomeJournal().append(
        tool_use_id="context", tool_name="get_inventory_item", success=True, correctable=False,
        tool_input={"manifest_ref": "artifact:inventory.json", **lookup},
        output={"content": [{"text": json.dumps(output)}]},
    )
    context.retain_inspections(producer, [outcome], str(tmp_path))
    entry = json.loads(context._inspection_path(producer, str(tmp_path)).read_text())[0]
    assert entry["lookup"] == lookup
    assert entry["inspected_source_ranges"] == [{"reference": "artifact:inspected.js", "line": 5,
                                                 "column": 1, "sha256": "digest", "characters": 12}]
    assert "inspected_source_ranges" in context.inspection_context(producer, str(tmp_path))


def test_frozen_candidates_rebuild_old_context_and_survive_summary_omission(producer, tmp_path):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"schema_version": 1, "items": [{
        "id": "subject", "kind": "endpoint", "target_id": "target-1",
        "value": "https://target.test/file?path=example", "attributes": {"interaction": {"inputs": []}},
    }], "unassessed_gaps": []}))
    _, digest = memory._load_inventory_manifest("artifact:inventory.json", persist_normalization=False)
    task = replace(producer, acceptance=replace(producer.acceptance, manifest_hash="", basis=replace(
        producer.acceptance.basis, snapshot_hash=digest,
    )))
    text = context.frozen_input_context(task, str(tmp_path))
    assert "input_candidates[1]" in text and "inventory_url" in text
    assert "path" in text
    cache = next(file for file in (tmp_path / "artifacts" / "hypothesis_context").glob("*.json")
                 if "-" not in file.stem)
    old = json.loads(cache.read_text())
    assert old["identity"]["context_version"] == 4
    old["identity"]["context_version"] = 3
    old["investigation_entries"] = []
    cache.write_text(json.dumps(old))
    assert context.frozen_input_context(task, str(tmp_path)) == text
    assert context.review_input_candidates(task)["subject"][0]["name"] == "path"
    path.write_text(path.read_text().replace("example", "changed"))
    with pytest.raises(ValueError, match="snapshot changed"):
        context.review_input_candidates(task)


def test_review_candidates_include_exact_literal_source_links_without_claiming_inspection(producer, tmp_path):
    source = tmp_path / "client.js"
    source.write_text('const links = [{url: "/file?path=canary"}, {url: "/other?foreign=value"}];')
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"schema_version": 1, "items": [{
        "id": "subject", "kind": "endpoint", "target_id": "target-1", "value": "https://target.test/file",
        "attributes": {"implementation_refs": ["artifact:client.js"]},
    }], "unassessed_gaps": []}))
    _, digest = memory._load_inventory_manifest("artifact:inventory.json", persist_normalization=False)
    task = replace(producer, acceptance=replace(producer.acceptance, manifest_hash="", basis=replace(
        producer.acceptance.basis, snapshot_hash=digest,
    )))
    rows = context.review_input_candidates(task)["subject"]
    assert len(rows) == 1 and rows[0]["name"] == "path"
    assert rows[0]["origins"][0]["kind"] == "client_link"
    assert not context.hypothesis_inspection_journal(task, "OP_TEST", str(tmp_path)).index.exists()


@pytest.mark.parametrize("source", ["plain source text", "[]", "{}"])
def test_source_only_legacy_tasks_do_not_require_inventory_schema(producer, tmp_path, source):
    (tmp_path / "inventory.json").write_text(source)
    assert context.review_input_candidates(producer) == {}


@pytest.mark.parametrize("mechanism", ["HTTP token exposure", "Network service access", "Filesystem access"])
def test_comparison_view_preserves_ambiguous_outcomes_for_semantic_review(producer, tmp_path, mechanism):
    item = hypothesis(mechanism)
    item["positive_expectations"] = ["Normal observable result", "Protected effect without authority"]
    item["negative_expectations"] = ["Normal observable result"]
    item["required_evidence"] = ["Control comparison and causal effect"]
    _binding, writer = publish(producer, tmp_path)
    writer(subjects=[{"item_id": "subject", "disposition": "supplied", "hypotheses": [item]}], mode="replace")
    rendered = context.publication_review(producer, "OP_TEST")
    assert "Normal observable result" in rendered
    assert rendered.index("positive_expectations") < rendered.index("negative_expectations")
    assert "Protected effect without authority" in rendered and "Control comparison and causal effect" in rendered
    assert "add no evidence or judgments" in rendered
    assert "sha256=" in rendered and "### Hypothesis " in rendered


def test_assembled_generation_and_review_share_authenticated_comparison_meaning(producer, tmp_path):
    from types import SimpleNamespace

    from modules.agents.hypothesis_review import HYPOTHESIS_SEMANTIC_GUIDANCE
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.authentication_requirements import AuthenticationRequirement

    publish(producer, tmp_path)
    current = context.publication_review(producer, "OP_TEST")
    meaning = AuthenticationRequirement.model_fields["comparison"].description
    controller = SimpleNamespace(runtime=SimpleNamespace(config=SimpleNamespace(module="")))
    phase = SimpleNamespace(produces_hypotheses=True)
    generation = MultiAgentWorkflowController._hypothesis_phase_guidance(controller, phase)
    review = current + HYPOTHESIS_SEMANTIC_GUIDANCE
    assert generation.count(meaning) == 1
    assert review.count(meaning) == 1
    assert "comparison=none with roles=[]" in generation
    assert "unauthenticated execution" in generation
    assert "authenticated identities" in generation
    assert "\nKeep observed facts" in review


def test_frozen_mapping_assessments_and_captures_are_readable_hypothesis_sources(producer, tmp_path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text('{"authorization":"unassessed","execution_complete":false}')
    capture = tmp_path / "capture.json"
    capture.write_text('{"response":{"status_code":403,"body":"denied"}}')
    task = replace(producer, recovery_context={**producer.recovery_context, "mapping_sources": [{
        "task_uid": "prior-mapping", "artifact_ref": "artifact:mapping.json",
        "evidence_refs": ["artifact:capture.json"],
    }]})
    sources = context.prerequisite_input_sources(task, {"artifact:inventory.json"})
    assert {"artifact:mapping.json", "artifact:capture.json"} <= sources
    assert "artifact:unrelated.json" not in sources

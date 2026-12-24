import json
from types import SimpleNamespace

import pytest

from modules.handlers.utils import get_tool_spec
from modules.prompts.factory import ModulePromptLoader
from modules.tools import artifact, memory
from modules.tools import recon_inventory_manifest as manifest_tool
from modules.tools.recon_inventory_manifest import recon_output_to_inventory_manifest


@pytest.mark.parametrize(
    ("payload", "detected"),
    [
        ({"schema_version": "client_bundle_inventory_v2"}, "client_bundle_inventory"),
        ({"items": [], "unassessed_gaps": []}, "inventory_manifest"),
        ({"meta": {"format": "recon_result_v1"}, "endpoints": []}, None),
        ({"unrecognized": True}, None),
    ],
)
def test_converter_empty_parse_recommends_only_a_different_detected_format(tmp_path, monkeypatch, payload, detected):
    source = tmp_path / "source.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    output = tmp_path / "inventory.json"
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(manifest_tool, "resolve_inventory_target", lambda *args: ("https://target.test", "target-1"))

    with pytest.raises(ValueError, match="No inventory candidates") as error:
        recon_output_to_inventory_manifest(str(source), str(output), source_format="specialized_recon")

    if detected:
        assert f'detected source format {detected}' in str(error.value)
        assert f'source_format="{detected}"' in str(error.value)
        assert 'source_format="auto"' in str(error.value)
    else:
        assert str(error.value) == "No inventory candidates were parsed from specialized_recon output"
    assert not output.exists()


@pytest.mark.parametrize("difference", ["endpoint", "location", "target", "unbound", "none"])
def test_parameter_consolidation_preserves_parent_and_location_identity(difference):
    def parameter(uid, endpoint_id="endpoint-a", location="query", target="target-1"):
        return {"id": uid, "kind": "parameter", "target_id": target, "value": "path",
                "attributes": {"endpoint_id": endpoint_id, "interaction": {
                    "inputs": [{"name": "path", "location": location}],
                    "operations": ["GET"], "operation_provenance": "inferred",
                }}}

    first = parameter("first", endpoint_id=None if difference == "unbound" else "endpoint-a")
    second = parameter("second", endpoint_id=(None if difference == "unbound" else
                                             "endpoint-b" if difference == "endpoint" else "endpoint-a"),
                       location="header" if difference == "location" else "query",
                       target="target-2" if difference == "target" else "target-1")
    second["attributes"]["extra"] = "complementary"
    merged = manifest_tool._merge_inventory_manifests([
        ("artifact:first.json", {"items": [first]}), ("artifact:second.json", {"items": [second]}),
    ])
    assert len(merged["items"]) == (1 if difference == "none" else 2)
    if difference == "none":
        assert merged["items"][0]["id"] == "first"
        assert merged["items"][0]["attributes"]["extra"] == "complementary"
        assert merged["items"][0]["attributes"]["source_artifact_refs"] == ["artifact:first.json", "artifact:second.json"]
    else:
        assert {item["id"] for item in merged["items"]} == {"first", "second"}


@pytest.mark.parametrize("payload,expected", [
    ({"schema_version": "client_bundle_inventory_v2", "target_id": "target-1",
      "target": "https://target.test", "api_paths": ["/child"], "spa_routes": []},
     {"target-1": "https://target.test/"}),
    ({"schema_version": 1, "items": [{"id": "child", "kind": "endpoint", "target_id": "target-1",
      "value": "https://target.test/child", "attributes": {}}], "unassessed_gaps": []}, {"target-1": None}),
    ([], None), ({}, None),
    ({"schema_version": "client_bundle_inventory_v2", "target_id": "target-1", "target": "invalid",
      "api_paths": [], "spa_routes": []}, None),
    ({"schema_version": "client_bundle_inventory_v2", "target": "https://target.test",
      "api_paths": [], "spa_routes": []}, None),
])
def test_inventory_scope_loader_uses_declared_targets_not_endpoint_urls(tmp_path, monkeypatch, payload, expected):
    path = tmp_path / "scope.json"
    path.write_text(json.dumps(payload))
    monkeypatch.setattr(memory, "_artifact_path_from_ref", lambda _reference: str(path))
    before = path.read_bytes()
    if expected is None:
        with pytest.raises(ValueError):
            manifest_tool.load_inventory_target_bindings("artifact:scope.json")
    else:
        assert manifest_tool.load_inventory_target_bindings("artifact:scope.json") == expected
    assert path.read_bytes() == before


def test_inventory_scope_loader_bounds_artifact_reads(tmp_path, monkeypatch):
    path = tmp_path / "large.json"
    path.write_text(" " * 16_000_001)
    monkeypatch.setattr(memory, "_artifact_path_from_ref", lambda _reference: str(path))
    with pytest.raises(ValueError, match="inspection limit"):
        manifest_tool.load_inventory_target_bindings("artifact:large.json")


def test_nested_adapter_metadata_is_not_treated_as_an_inventory_interaction():
    first = {"extensions": {"interaction": {"value": "first"}}}
    second = {"extensions": {"interaction": {"other": "second"}}}
    assert manifest_tool._merge_inventory_value(first, second) == {
        "extensions": {"interaction": {"value": "first", "other": "second"}},
    }


@pytest.mark.parametrize(("route", "classification"), [
    ("/", "concrete"), ("/usersignup", "concrete"), ("/api/search?q=a$b", "concrete"),
    ("/foo$", "concrete"), ("/*", "pattern"), ("/foo/*", "pattern"),
    ("/${user}/login", "template"), ("/:id/signup", "template"),
    ("/$", "fragment"), ("/>", "fragment"), ("//other/login", "fragment"),
    (None, "fragment"), ("login", "fragment"),
])
def test_client_route_classification(route, classification):
    assert manifest_tool.classify_client_route(route) == classification


def test_existing_bundle_extraction_and_manifest_filter_non_concrete_routes():
    payload = {
        "schema_version": "client_bundle_inventory_v2", "target": "https://target.test",
        "api_paths": ["/api/users", "/api/${id}"],
        "spa_routes": ["/userlogin", "/usersignup", "/*", "/$", "/>", "/:id/signup"],
    }
    records = manifest_tool._parse_client_bundle_inventory(json.dumps(payload))
    assert {record["url"] for record in records} == {
        "https://target.test/",
        "https://target.test/userlogin", "https://target.test/usersignup",
    }
    workflows = manifest_tool.client_bundle_workflows(payload)
    assert len(workflows) == 2
    raw = {
        "schema_version": 1, "unassessed_gaps": [], "items": [
            {"id": "valid", "target_id": "target-1", "kind": "endpoint", "value": "https://target.test/login"},
            {"id": "pattern", "target_id": "target-1", "kind": "endpoint", "value": "https://target.test/*"},
            {"id": "fragment", "target_id": "target-1", "kind": "endpoint", "value": "https://target.test/>"},
            {"id": "param", "target_id": "target-1", "kind": "parameter", "value": "id",
             "attributes": {"endpoint_id": "pattern"}},
            {"id": "workflow", "target_id": "target-1", "kind": "workflow", "value": "Signup",
             "attributes": {"registration": {"url": "https://target.test/${id}/signup"}}},
        ],
    }
    normalized = manifest_tool._canonicalize_inventory_manifest_source(raw, target_id="target-1")
    assert [item["id"] for item in normalized["items"]] == ["valid"]
    assert {candidate["classification"] for candidate in normalized["route_candidates"]} == {"pattern", "template"}
    assert len(raw["items"]) == 5
    merged = manifest_tool._merge_inventory_manifests([("artifact:a", normalized), ("artifact:b", normalized)])
    assert merged["route_candidates"] == normalized["route_candidates"]


def test_consolidation_persists_mapping_gaps_and_registration_workflow(monkeypatch, tmp_path):
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    source = tmp_path / "bundle.json"
    source.write_text(json.dumps({
        "schema_version": "client_bundle_inventory_v2", "target": "https://target.test",
        "api_paths": [], "spa_routes": ["/usersignup", "/userlogin"],
    }))
    coverage = [{"workstream": "crawl", "complete": False, "tasks": [
        {"task_uid": "crawl-task", "status": "partial_failure", "reason": "Prompt rejected"},
    ]}]
    manifest_tool.consolidate_recon_artifacts(
        [str(source)], "artifacts/inventory.json", target="https://target.test", mapping_coverage=coverage,
    )
    manifest = json.loads((tmp_path / "artifacts/inventory.json").read_text())
    assert manifest["mapping_coverage"] == coverage
    assert "Prompt rejected" in manifest["unassessed_gaps"][0]
    assert any(item["kind"] == "workflow" and item["attributes"].get("registration") for item in manifest["items"])


@pytest.mark.parametrize(
    ("source_format", "text", "expected_url", "expected_status"),
    [
        (
            "katana",
            ('{"request":{"endpoint":"https://target.test/a","method":"POST"},'
            '"response":{"status_code":201}}'),
            "https://target.test/a",
            201,
        ),
        ("feroxbuster", '{"url":"https://target.test/admin","status":403}', "https://target.test/admin", 403),
        (
            "ffuf",
            '{"results":[{"url":"https://target.test/api","status":200}]}',
            "https://target.test/api",
            200,
        ),
        ("gobuster", "https://target.test/backup Status: 301", "https://target.test/backup", 301),
        ("dirsearch", "[200] https://target.test/login", "https://target.test/login", None),
        (
            "httpx",
            '{"url":"https://target.test/","status_code":200,"tech":["nginx"]}',
            "https://target.test/",
            200,
        ),
        ("gospider", "[url] - https://target.test/assets/app.js", "https://target.test/assets/app.js", None),
        ("url_list", "https://target.test/plain", "https://target.test/plain", None),
    ],
)
def test_supported_recon_parsers_extract_urls(source_format, text, expected_url, expected_status):
    records = manifest_tool.PARSERS[source_format](text)

    assert records[0]["url"] == expected_url
    assert records[0]["status"] == expected_status


def test_httpx_content_type_is_preserved_as_endpoint_response_metadata():
    records = manifest_tool._parse_httpx(
        '{"url":"https://target.test/assets/font","status_code":200,"content_type":"font/woff2; charset=binary"}'
    )
    manifest = manifest_tool.records_to_inventory_manifest(records, target_id="target-1")
    endpoint = next(item for item in manifest["items"] if item["kind"] == "endpoint")

    assert endpoint["attributes"]["response"] == {"content_type": "font/woff2", "status": 200}


def test_ffuf_parser_accepts_csv_and_rejects_relative_fuzz_input():
    csv_records = manifest_tool._parse_ffuf("url,status\nhttps://target.test/csv,204\n")
    relative_records = manifest_tool._parse_ffuf('{"results":[{"input":{"FUZZ":"admin"},"status":200}]}')

    assert csv_records[0]["url"] == "https://target.test/csv"
    assert csv_records[0]["status"] == 204
    assert relative_records == []


def test_ffuf_wildcard_responses_become_auditable_gaps_not_endpoints():
    payload = {
        "results": [
            {
                "url": f"https://target.test/missing-{index}",
                "status": 200,
                "length": 3031,
                "words": 353,
                "lines": 66,
            }
            for index in range(8)
        ]
        + [{"url": "https://target.test/api/config", "status": 200, "length": 794, "words": 1, "lines": 48}],
    }

    records = manifest_tool._parse_ffuf(json.dumps(payload))
    manifest_tool._mark_ffuf_wildcard_records(records)
    manifest = manifest_tool.records_to_inventory_manifest(
        records,
        target_id="target-1",
        target="https://target.test",
    )

    endpoints = {item["value"] for item in manifest["items"] if item["kind"] == "endpoint"}
    assert endpoints == {"https://target.test/api/config"}
    assert len([gap for gap in manifest["unassessed_gaps"] if gap["reason"] == "wildcard_response"]) == 8


def test_gobuster_parser_extracts_default_relative_path_output():
    records = manifest_tool._parse_gobuster("/admin (Status: 301) [Size: 0]")

    assert records == [{"url": "/admin", "method": "GET", "operation_provenance": "inferred",
                        "status": 301, "technologies": []}]


def test_format_inference_handles_structured_formats_and_url_lists():
    assert manifest_tool._infer_format('{"request":{"endpoint":"https://target.test"}}') == "katana"
    assert manifest_tool._infer_format('{"results":[],"ffufhash":"x"}') == "ffuf"
    assert manifest_tool._infer_format('{"input":"target.test","status_code":200,"tech":[]}') == "httpx"
    assert manifest_tool._infer_format('{"type":"response","url":"https://target.test"}') == "feroxbuster"
    assert manifest_tool._infer_format("https://target.test/a\nhttps://target.test/b\n") == "url_list"
    assert manifest_tool._infer_format(
        '{"meta":{"format":"recon_result_v1"},"endpoints":["https://target.test/a"]}'
    ) == "specialized_recon"
    assert manifest_tool._infer_format(
        '{"auth_endpoints":[{"full_url":"https://target.test/login"}],"flow_analysis":{}}'
    ) == "auth_chain"
    with pytest.raises(ValueError, match="Unable to infer"):
        manifest_tool._infer_format("not recon output")


@pytest.mark.parametrize(
    ("source_format", "payload", "expected_kind"),
    [
        (
            "specialized_recon",
            {
                "meta": {"format": "recon_result_v1"},
                "live_hosts": ["https://target.test"],
                "endpoints": ["https://target.test/app?q=1"],
                "technologies": ["nginx"],
                "parameters": ["csrf"],
            },
            "technology",
        ),
        (
            "auth_chain",
            {
                "auth_endpoints": [{"full_url": "https://target.test/login", "status": 200}],
                "auth_mechanisms": [{"type": "Session-based"}],
                "flow_analysis": {"authentication_steps": ["Submit credentials"]},
            },
            "workflow",
        ),
    ],
)
def test_native_recon_formats_preserve_structured_inventory_context(source_format, payload, expected_kind):
    records = manifest_tool.PARSERS[source_format](json.dumps(payload))
    workflows, technologies, parameters = manifest_tool._structured_inventory_fields(json.dumps(payload), source_format)
    manifest = manifest_tool.records_to_inventory_manifest(
        records,
        target_id="target-1",
        target="https://target.test",
        workflows=workflows,
        technologies=technologies,
        parameters=parameters,
    )

    assert any(item["kind"] == "endpoint" for item in manifest["items"])
    assert any(item["kind"] == expected_kind for item in manifest["items"])


@pytest.mark.parametrize(
    "text",
    [
        "https://target.test/one",
        "\nhttps://target.test/one\n\nhttp://target.test/two\n",
        "\n".join(f"https://target.test/{index}" for index in range(5)),
    ],
)
def test_url_list_auto_detection_accepts_one_through_five_non_empty_lines(text):
    assert manifest_tool._infer_format(text) == "url_list"


def test_url_list_auto_detection_checks_only_first_five_non_empty_lines():
    first_five = [f"https://target.test/{index}" for index in range(5)]
    text = "\n\n".join([*first_five, "not-a-url", "https://target.test/later"])

    assert manifest_tool._infer_format(text) == "url_list"
    records = manifest_tool._parse_url_list(text)
    manifest = manifest_tool.records_to_inventory_manifest(records, target_id="target-1")
    assert manifest["extraction"]["candidate_count"] == 7
    assert manifest["unassessed_gaps"] == [{"reason": "unparseable_url", "value": "not-a-url"}]


@pytest.mark.parametrize(
    "text",
    [
        "https://target.test/one\nnot-a-url\nhttps://target.test/three",
        "https://target.test/one extra",
        "/relative/path\nhttps://target.test/two",
        "\n\n",
    ],
)
def test_url_list_auto_detection_rejects_invalid_sample_lines(text):
    with pytest.raises(ValueError, match="Unable to infer"):
        manifest_tool._infer_format(text)


def test_manifest_builder_deduplicates_and_records_parameters_scope_and_gaps():
    records = [
        {
            "url": "HTTPS://TARGET.TEST:443/search?q=one&q=two#fragment",
            "method": "POST",
            "status": 200,
            "technologies": ["nginx", "nginx"],
        },
        {"url": "https://target.test/search?q=one", "method": "GET"},
        {"url": "https://other.test/out", "method": "GET"},
        {"url": "not-a-url", "method": "GET"},
    ]

    first = manifest_tool.records_to_inventory_manifest(
        records,
        target_id="target-7",
        target="https://target.test",
        source_ref="artifact:artifacts/recon.json",
        workflows=[{"value": "Sign in"}, {"description": "Sign in"}],
        technologies=["Python"],
        parameters=[{"name": "csrf"}, "state"],
    )
    second = manifest_tool.records_to_inventory_manifest(
        records,
        target_id="target-7",
        target="https://target.test",
    )

    kinds = [item["kind"] for item in first["items"]]
    assert kinds.count("service") == 1
    assert kinds.count("endpoint") == 1
    assert kinds.count("parameter") == 3
    assert kinds.count("technology") == 2
    assert kinds.count("workflow") == 1
    assert {gap["reason"] for gap in first["unassessed_gaps"]} == {"out_of_scope", "unparseable_url"}
    assert first["items"][0]["target_id"] == "target-7"
    assert [item["id"] for item in second["items"]] == [
        item["id"] for item in first["items"] if item["kind"] not in {"workflow"} and item["value"] != "Python"
        and item["value"] not in {"csrf", "state"}
    ]


@pytest.mark.parametrize(
    "value",
    [
        "https://target.test/assets/vendor/venobox/'+name+'",
        "https://target.test/path with spaces",
        "https://target.test/invalid%zz",
    ],
)
def test_manifest_builder_rejects_non_url_text_fragments(value):
    manifest = manifest_tool.records_to_inventory_manifest(
        [{"url": value, "method": "GET"}], target_id="target-1", target="https://target.test"
    )

    assert manifest["items"] == []
    assert manifest["unassessed_gaps"] == [{"reason": "unparseable_url", "value": value}]


def test_manifest_builder_preserves_valid_unusual_path():
    value = "https://target.test/usr/src/app/dist/app.controller.js"
    manifest = manifest_tool.records_to_inventory_manifest(
        [{"url": value, "method": "GET"}], target_id="target-1", target="https://target.test"
    )

    assert any(item["kind"] == "endpoint" and item["value"] == value for item in manifest["items"])


def test_converter_tool_schema_advertises_canonical_formats():
    schema = get_tool_spec(manifest_tool.recon_output_to_inventory_manifest)["inputSchema"]["json"]

    assert schema["properties"]["source_format"]["enum"] == ["auto", *manifest_tool.SUPPORTED_RECON_FORMATS]
    assert "inventory_manifest" in manifest_tool.SUPPORTED_RECON_FORMATS
    assert set(schema["required"]) == {"source_artifact", "output_file"}


def test_converter_reads_artifact_normalizes_alias_and_writes_valid_manifest(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    source = artifact_dir / "ffuf.json"
    source.write_text(
        json.dumps({"results": [{"url": "https://target.test/admin?debug=1", "status": 200}]}),
        encoding="utf-8",
    )
    output = artifact_dir / "inventory.json"
    plan = SimpleNamespace(
        targets=[
            SimpleNamespace(target_id="target-1", value="https://target.test")
        ]
    )
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    result = json.loads(
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/ffuf.json",
            str(output),
            source_format="ffuf-json",
        )
    )

    written = json.loads(output.read_text(encoding="utf-8"))
    assert result["validation_status"] == "valid"
    assert result["validation_scope"] == "inventory_schema"
    assert result["source_format"] == "ffuf"
    assert result["artifact_ref"] == "artifact:artifacts/inventory.json"
    assert {item["kind"] for item in written["items"]} == {"service", "endpoint", "parameter"}
    assert memory._load_inventory_manifest(result["artifact_ref"])[0]["schema_version"] == 1


def test_consolidation_merges_detected_sources_preserves_provenance_and_skips_unknown_artifacts(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    ffuf = artifact_dir / "ffuf.json"
    ffuf.write_text(
        json.dumps({"ffufhash": "fixture", "results": [{"url": "https://target.test/admin", "status": 200}]}),
        encoding="utf-8",
    )
    manifest = artifact_dir / "source-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "items": [
                    {
                        "id": "endpoint-admin",
                        "target_id": "target-1",
                        "kind": "endpoint",
                        "value": "https://target.test/admin",
                        "attributes": {"source": "existing"},
                    },
                    {
                        "id": "endpoint-api",
                        "target_id": "target-1",
                        "kind": "endpoint",
                        "value": "https://target.test/api",
                        "attributes": {},
                    },
                ],
                "unassessed_gaps": ["requires authenticated crawl"],
            }
        ),
        encoding="utf-8",
    )
    unknown = artifact_dir / "notes.txt"
    unknown.write_text("not a supported recon artifact", encoding="utf-8")
    output = artifact_dir / "consolidated.json"
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    result = manifest_tool.consolidate_recon_artifacts(
        ["artifact:artifacts/ffuf.json", "artifact:artifacts/source-manifest.json", "artifact:artifacts/notes.txt"],
        str(output),
        target_id="target-1",
        target="https://target.test",
    )

    written = json.loads(output.read_text(encoding="utf-8"))
    endpoints = [item for item in written["items"] if item["kind"] == "endpoint"]
    admin = next(item for item in endpoints if item["value"] == "https://target.test/admin")
    assert {item["value"] for item in endpoints} == {"https://target.test/admin", "https://target.test/api"}
    assert set(admin["attributes"]["source_artifact_refs"]) == {
        "artifact:artifacts/ffuf.json",
        "artifact:artifacts/source-manifest.json",
    }
    assert written["unassessed_gaps"] == ["requires authenticated crawl"]
    assert result["skipped_artifacts"][0]["code"] == "unsupported_recon_source"
    assert result["validation_status"] == "valid"
    assert result["validation_scope"] == "inventory_schema"
    assert result["skipped_artifacts"][0]["source_artifact"] == "artifact:artifacts/notes.txt"


def test_consolidation_merges_case_variant_technologies_with_one_stable_id(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    technology_id = manifest_tool._stable_id("technology", "target-1", "jquery")
    for filename, value in (("recon-manifest.json", "jquery"), ("httpx-manifest.json", "jQuery")):
        (artifact_dir / filename).write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "items": [
                        {
                            "id": technology_id,
                            "target_id": "target-1",
                            "kind": "technology",
                            "value": value,
                            "attributes": {},
                        }
                    ],
                    "unassessed_gaps": [],
                }
            ),
            encoding="utf-8",
        )
    output = artifact_dir / "consolidated.json"
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    result = manifest_tool.consolidate_recon_artifacts(
        ["artifact:artifacts/recon-manifest.json", "artifact:artifacts/httpx-manifest.json"],
        str(output),
        target_id="target-1",
        target="https://target.test",
    )

    written = json.loads(output.read_text(encoding="utf-8"))
    technologies = [item for item in written["items"] if item["kind"] == "technology"]
    assert result["validation_status"] == "valid"
    assert result["validation_scope"] == "inventory_schema"
    assert len(technologies) == 1
    assert technologies[0]["id"] == technology_id
    assert technologies[0]["value"] == "jquery"
    assert set(technologies[0]["attributes"]["source_artifact_refs"]) == {
        "artifact:artifacts/recon-manifest.json",
        "artifact:artifacts/httpx-manifest.json",
    }


def test_consolidation_normalizes_document_target_id_and_technology_inventory(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    auth = artifact_dir / "auth-inventory.json"
    auth.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "target_id": "target-1",
                "items": [
                    {
                        "id": "endpoint-login",
                        "kind": "endpoint",
                        "value": "https://target.test/login",
                        "attributes": {},
                    }
                ],
                "unassessed_gaps": [{"reason": "post_not_tested"}],
            }
        ),
        encoding="utf-8",
    )
    technology = artifact_dir / "technology-inventory.json"
    technology.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "url": "https://target.test/login",
                        "method": "GET",
                        "response_status": 200,
                        "technology_clues": ["Example Server"],
                        "version_strings": ["1.2.3"],
                        "research_notes": ["Observed in response headers."],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    output = artifact_dir / "consolidated.json"
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    result = manifest_tool.consolidate_recon_artifacts(
        ["artifact:artifacts/auth-inventory.json", "artifact:artifacts/technology-inventory.json"],
        str(output),
        target_id="target-1",
        target="https://target.test",
    )

    manifest = json.loads(output.read_text(encoding="utf-8"))
    login = next(item for item in manifest["items"] if item["kind"] == "endpoint" and item["value"].endswith("/login"))
    technology_item = next(item for item in manifest["items"] if item["kind"] == "technology")
    assert result["validation_status"] == "valid"
    assert result["validation_scope"] == "inventory_schema"
    assert not result["skipped_artifacts"]
    assert all(item["target_id"] == "target-1" for item in manifest["items"])
    assert login["attributes"]["technology"] == {
        "clues": ["Example Server"],
        "version_strings": ["1.2.3"],
        "research_notes": ["Observed in response headers."],
    }
    assert technology_item["attributes"]["entrypoints"] == ["https://target.test/login"]


def test_consolidation_skips_inventory_fragment_with_a_conflicting_target_id(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    valid = artifact_dir / "valid.json"
    valid.write_text("https://target.test/", encoding="utf-8")
    invalid = artifact_dir / "invalid.json"
    invalid.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "target_id": "target-2",
                "items": [{"id": "endpoint-admin", "kind": "endpoint", "value": "https://target.test/admin"}],
                "unassessed_gaps": [],
            }
        ),
        encoding="utf-8",
    )
    output = artifact_dir / "consolidated.json"
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    result = manifest_tool.consolidate_recon_artifacts(
        ["artifact:artifacts/valid.json", "artifact:artifacts/invalid.json"],
        str(output),
        target_id="target-1",
        target="https://target.test",
    )

    assert result["validation_status"] == "valid"
    assert result["validation_scope"] == "inventory_schema"
    assert [{key: value for key, value in entry.items() if key in {"source_artifact", "reason"}}
            for entry in result["skipped_artifacts"]] == [{
        "source_artifact": "artifact:artifacts/invalid.json",
        "reason": "inventory_manifest source target_id does not match the resolved synthesis target",
    }]


def test_consolidation_rejects_when_every_source_is_unsupported(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    source = artifact_dir / "notes.txt"
    source.write_text("not a supported recon artifact", encoding="utf-8")
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))

    with pytest.raises(ValueError, match="No valid in-scope inventory items"):
        manifest_tool.consolidate_recon_artifacts(
            ["artifact:artifacts/notes.txt"],
            "artifacts/consolidated.json",
        )


@pytest.mark.parametrize(
    "source_format",
    ["auto", "client_bundle_inventory", "client-bundle-inventory"],
)
def test_converter_recognizes_client_bundle_inventory_extraction(
    tmp_path, monkeypatch, source_format
):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    source = artifact_dir / "bundle-inventory.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": "client_bundle_inventory_v2",
                "target": "https://target.test",
                "target_id": "target-1",
                "analysis_artifact": "artifact:artifacts/implementation.js",
                "api_paths": ["/api/products"],
                "spa_routes": ["/usersignup", "/userlogin", "/newuserlogin"],
                "auth_indicators": [],
                "auth_storage_keys": [],
                "external_origins": [],
                "source_map_references": [],
            }
        ),
        encoding="utf-8",
    )
    output = artifact_dir / f"inventory-{source_format}.json"
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    result = json.loads(
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/bundle-inventory.json",
            str(output),
            source_format=source_format,
        )
    )

    manifest = json.loads(output.read_text(encoding="utf-8"))
    assert result["source_format"] == "client_bundle_inventory"
    assert all(item["attributes"]["implementation_refs"] == [
        "artifact:artifacts/implementation.js"
    ] for item in manifest["items"])
    assert {
        item["value"]
        for item in manifest["items"]
        if item["kind"] == "endpoint"
    } == {
        "https://target.test/",
        "https://target.test/usersignup",
        "https://target.test/userlogin",
        "https://target.test/newuserlogin",
    }
    workflows = {item["value"]: item["attributes"] for item in manifest["items"] if item["kind"] == "workflow"}
    assert workflows["Self-registration route: https://target.test/usersignup"]["registration"] == {
        "enabled": True,
        "target": "https://target.test",
        "url": "https://target.test/usersignup",
        "roles": ["user"],
        "evidence_refs": ["artifact:artifacts/bundle-inventory.json"],
    }
    assert workflows["Authentication route: https://target.test/userlogin"]["client_route"]["classification"] == "authentication"
    assert "registration" not in workflows["Authentication route: https://target.test/newuserlogin"]


def test_converter_rejects_malformed_client_bundle_inventory_extraction(
    tmp_path, monkeypatch
):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    source = artifact_dir / "bundle-inventory.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": "client_bundle_inventory_v2",
                "target": "https://target.test",
                "api_paths": "/api/products",
                "spa_routes": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))

    with pytest.raises(ValueError, match="No inventory candidates"):
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/bundle-inventory.json",
            "artifacts/inventory.json",
            source_format="client_bundle_inventory",
        )


@pytest.mark.parametrize("source_format", ["auto", "inventory_manifest", "inventory", "manifest"])
def test_converter_validates_copies_inventory_manifest_without_mutating_source(tmp_path, monkeypatch, source_format):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    source = artifact_dir / "source-manifest.json"
    source_manifest = {
        "items": [{
            "id": "endpoint-login",
            "target_id": "target-1",
            "kind": "endpoint",
            "value": "https://target.test/login",
            "attributes": {},
        }],
        "unassessed_gaps": [],
    }
    source.write_text(json.dumps(source_manifest, indent=2), encoding="utf-8")
    source_bytes = source.read_bytes()
    output = artifact_dir / f"validated-{source_format}.json"
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    result = json.loads(
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/source-manifest.json",
            str(output),
            source_format=source_format,
        )
    )

    assert source.read_bytes() == source_bytes
    assert result["source_artifact"] == "artifact:artifacts/source-manifest.json"
    assert result["source_format"] == "inventory_manifest"
    assert result["artifact_ref"] == f"artifact:artifacts/{output.name}"
    assert memory._load_inventory_manifest(result["artifact_ref"])[0]["schema_version"] == 1


def test_converter_rejects_invalid_or_overwriting_inventory_manifest_source(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    invalid = artifact_dir / "invalid-manifest.json"
    invalid.write_text("[]", encoding="utf-8")
    valid = artifact_dir / "valid-manifest.json"
    valid.write_text(
        json.dumps({
            "schema_version": 1,
            "items": [{
                "id": "endpoint-login",
                "target_id": "target-1",
                "kind": "endpoint",
                "value": "https://target.test/login",
                "attributes": {},
            }],
            "unassessed_gaps": [],
        }),
        encoding="utf-8",
    )
    valid_bytes = valid.read_bytes()
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    with pytest.raises(ValueError, match="JSON object"):
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/invalid-manifest.json",
            "artifacts/validated.json",
            source_format="inventory_manifest",
        )
    with pytest.raises(ValueError, match="must differ"):
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/valid-manifest.json",
            "artifacts/valid-manifest.json",
            source_format="inventory_manifest",
        )

    assert valid.read_bytes() == valid_bytes


@pytest.mark.parametrize("source_format", ["auto", "url_list", "url-list"])
def test_converter_supports_auto_explicit_and_hyphenated_url_list_formats(tmp_path, monkeypatch, source_format):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    source = artifact_dir / "urls.txt"
    source.write_text(
        "https://target.test/one\n\nhttps://target.test/search?q=value\n",
        encoding="utf-8",
    )
    output = artifact_dir / f"inventory-{source_format}.json"
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)
    monkeypatch.setattr(
        memory,
        "resolve_bound_executable_target",
        lambda target: "https://target.test" if target == "target-1" else target,
    )

    result = json.loads(
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/urls.txt",
            str(output),
            source_format=source_format,
        )
    )

    written = json.loads(output.read_text(encoding="utf-8"))
    assert result["source_format"] == "url_list"
    assert {item["kind"] for item in written["items"]} == {"endpoint", "parameter", "service"}


def test_converter_resolves_relative_gobuster_paths_against_registered_target(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    source = artifact_dir / "gobuster.txt"
    source.write_text("/admin (Status: 301) [Size: 0]", encoding="utf-8")
    output = artifact_dir / "inventory.json"
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)
    monkeypatch.setattr(
        memory,
        "resolve_bound_executable_target",
        lambda target: "https://target.test" if target == "target-1" else target,
    )

    manifest_tool.recon_output_to_inventory_manifest(
        "artifact:artifacts/gobuster.txt",
        "artifacts/inventory.json",
        source_format="gobuster",
    )

    manifest = json.loads(output.read_text(encoding="utf-8"))
    endpoint = next(item for item in manifest["items"] if item["kind"] == "endpoint")
    assert endpoint["value"] == "https://target.test/admin"


@pytest.mark.parametrize("module_name", ["web", "web_recon"])
def test_web_modules_do_not_expose_plugin_local_tools(module_name):
    tools, missing = ModulePromptLoader().discover_module_tools(module_name)

    assert tools == []
    assert missing is not None


def test_inventory_converter_is_exported_as_a_general_tool():
    assert recon_output_to_inventory_manifest is manifest_tool.recon_output_to_inventory_manifest


def test_converter_rejects_unknown_format_empty_output_and_out_of_scope_records(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    source = artifact_dir / "recon.txt"
    source.write_text("nothing useful", encoding="utf-8")
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))

    with pytest.raises(ValueError, match="source_format"):
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/recon.txt",
            str(artifact_dir / "inventory.json"),
            source_format="unknown",
        )
    with pytest.raises(ValueError, match="No inventory candidates"):
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/recon.txt",
            str(artifact_dir / "inventory.json"),
            source_format="gobuster",
        )

    source.write_text("https://other.test/admin", encoding="utf-8")
    monkeypatch.setattr(
        manifest_tool,
        "resolve_inventory_target",
        lambda target, target_id="target-1": ("https://target.test", target_id),
    )
    with pytest.raises(ValueError, match="no in-scope"):
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/recon.txt",
            str(artifact_dir / "inventory.json"),
            source_format="gobuster",
            target="target-1",
        )


def test_manifest_writer_rejects_missing_and_outside_output_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))

    with pytest.raises(ValueError, match="output path is required"):
        manifest_tool.write_inventory_manifest("", {"items": []})
    with pytest.raises(ValueError, match="inside the operation output root"):
        manifest_tool.write_inventory_manifest(str(tmp_path.parent / "outside.json"), {"items": []})


def test_converter_source_artifact_resolves_relative_paths_and_prefers_artifacts(tmp_path, monkeypatch):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    (artifact_dir / "urls.txt").write_text("https://target.test/artifact", encoding="utf-8")
    (tmp_path / "urls.txt").write_text("https://target.test/root", encoding="utf-8")
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    result = json.loads(
        manifest_tool.recon_output_to_inventory_manifest("urls.txt", "artifacts/inventory.json", source_format="url_list")
    )

    assert result["source_artifact"] == "artifact:artifacts/urls.txt"


def test_converter_source_artifact_falls_back_to_operation_root_and_accepts_safe_absolute_path(tmp_path, monkeypatch):
    source = tmp_path / "recon" / "urls.txt"
    source.parent.mkdir()
    source.write_text("https://target.test/root", encoding="utf-8")
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)

    relative = json.loads(
        manifest_tool.recon_output_to_inventory_manifest("recon/urls.txt", "artifacts/relative.json", source_format="url_list")
    )
    absolute = json.loads(
        manifest_tool.recon_output_to_inventory_manifest(
            str(source), "artifacts/absolute.json", source_format="url_list"
        )
    )

    assert relative["source_artifact"] == "artifact:recon/urls.txt"
    assert absolute["source_artifact"] == "artifact:recon/urls.txt"


def test_converter_source_artifact_rejects_operation_root_escapes(tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside-urls.txt"
    outside.write_text("https://target.test/outside", encoding="utf-8")
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "escaped-link.txt").symlink_to(outside)
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))

    with pytest.raises(ValueError, match="outside"):
        manifest_tool.recon_output_to_inventory_manifest(str(outside), "artifacts/inventory.json", source_format="url_list")
    with pytest.raises(ValueError, match="outside"):
        manifest_tool.recon_output_to_inventory_manifest("../outside-urls.txt", "artifacts/inventory.json", source_format="url_list")
    with pytest.raises(ValueError, match="outside"):
        manifest_tool.recon_output_to_inventory_manifest(
            "artifact:artifacts/escaped-link.txt", "artifacts/inventory.json", source_format="url_list"
        )


@pytest.mark.parametrize("reference", [None, 7, "https://remote.test/code", "artifact:artifacts/implementation.js"])
def test_bundle_implementation_provenance_is_explicit_and_deduplicated(reference):
    manifest = {"items": [{"kind": "endpoint", "value": "https://target.test/hidden-upload"}]}
    payload = {"analysis_artifact": reference}
    manifest_tool.attach_client_bundle_evidence(manifest, payload)
    manifest_tool.attach_client_bundle_evidence(manifest, payload)
    if isinstance(reference, str) and reference.startswith("artifact:"):
        assert manifest["items"][0]["attributes"] == {
            "source_artifact_refs": [reference], "implementation_refs": [reference],
        }
    else:
        assert "attributes" not in manifest["items"][0]


@pytest.mark.parametrize("url,valid", [("/api/example", False), ("https://example.test/api/example", True)])
def test_manifest_source_requires_absolute_endpoint_urls(url, valid):
    payload = {"schema_version": 1, "items": [{"id": "endpoint", "kind": "endpoint",
               "target_id": "target-1", "value": url}], "unassessed_gaps": []}
    if valid:
        result = manifest_tool._canonicalize_inventory_manifest_source(payload, target_id="target-1")
        assert result["items"][0]["value"] == url
    else:
        with pytest.raises(ValueError, match=r"items\[0\].value.*absolute HTTP"):
            manifest_tool._canonicalize_inventory_manifest_source(payload, target_id="target-1")


@pytest.mark.parametrize("valid_source", [True, False])
def test_consolidation_isolates_invalid_supplemental_source(tmp_path, monkeypatch, valid_source):
    import hashlib

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    plan = SimpleNamespace(targets=[SimpleNamespace(target_id="target-1", value="https://target.test")])
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(memory, "_get_active_plan", lambda: plan)
    payload = {"schema_version": 1, "items": [{"id": "bad", "kind": "endpoint", "target_id": "target-1",
               "value": "/api/relative"}], "unassessed_gaps": []}
    bad = artifacts / "bad.json"
    bad.write_text(json.dumps(payload))
    refs = ["artifact:artifacts/bad.json"]
    if valid_source:
        payload["items"][0].update(id="good", value="https://target.test/api/valid")
        (artifacts / "good.json").write_text(json.dumps(payload))
        refs.append("artifact:artifacts/good.json")
        result = manifest_tool.consolidate_recon_artifacts(refs, "artifacts/merged.json", target="https://target.test")
        written = json.loads((artifacts / "merged.json").read_text())
        assert [item["id"] for item in written["items"]] == ["good"]
        diagnostics = result["skipped_artifacts"]
        assert written["unassessed_gaps"] == diagnostics
    else:
        with pytest.raises(manifest_tool.InventorySynthesisError) as error:
            manifest_tool.consolidate_recon_artifacts(refs, "artifacts/merged.json", target="https://target.test")
        diagnostics = error.value.rejected_sources
        assert not (artifacts / "merged.json").exists()
    assert diagnostics[0]["source_sha256"] == hashlib.sha256(bad.read_bytes()).hexdigest()
    assert "$.items[0].value" in diagnostics[0]["reason"]
    assert not list(tmp_path.glob(".inventory-source-*"))


@pytest.mark.parametrize("fallback", [True, False])
def test_source_validation_merges_evidence_and_reconciles_coverage(tmp_path, monkeypatch, fallback):
    root = str(tmp_path)
    (tmp_path / "artifacts").mkdir()
    monkeypatch.setattr(artifact, "_operation_output_root", lambda: root)
    monkeypatch.setattr(memory, "_operation_output_root", lambda: root)
    monkeypatch.setattr(memory, "_get_active_plan", lambda: SimpleNamespace(
        targets=[SimpleNamespace(target_id="target-1", value="https://target.test")]))
    rows = [{"id": name, "kind": "endpoint", "target_id": "target-1", "value": "https://target.test/api",
             "attributes": {"tags": [name]}} for name in ["first", "second"]]
    (tmp_path / "artifacts/good.json").write_text(json.dumps(
        {"schema_version": 1, "items": rows, "unassessed_gaps": []}))
    (tmp_path / "artifacts/bad.json").write_text(json.dumps(
        {"schema_version": 1, "items": [dict(rows[0], value="/relative")], "unassessed_gaps": []}))
    refs = ["artifact:artifacts/bad.json"] + (["artifact:artifacts/good.json"] if fallback else [])
    coverage = [{"workstream": "required", "complete": True, "tasks": [], "source_artifact_refs": refs}]
    manifest_tool.consolidate_recon_artifacts(
        ["artifact:artifacts/good.json", "artifact:artifacts/bad.json"], "artifacts/result.json",
        target="https://target.test", mapping_coverage=coverage)
    saved = json.loads((tmp_path / "artifacts/result.json").read_text())
    assert saved["items"][0]["attributes"]["tags"] == ["first", "second"]
    assert saved["mapping_coverage"][0]["complete"] == fallback
    assert coverage[0]["complete"] is True

"""API contracts preserve request combinations rather than path guesses."""

import json

import pytest
import yaml

from modules.tools.api_contract_inventory import contract_inventory, external_references, parse_api_document
from modules.tools.http_request_usages import attach_usage, literal, request_usage, resolve_request, symbolic
from modules.tools.recon_inventory_manifest import _infer_format, _merge_inventory_manifests

TARGET = "https://target.test"


def inventory(document, **kwargs):
    return contract_inventory(
        json.dumps(document),
        document_url=TARGET + "/openapi.json",
        target=TARGET,
        target_id="target-1",
        source_ref="artifact:artifacts/spec.json",
        **kwargs,
    )


def test_contract_file_get_requires_inputs_and_never_invents_post():
    document = {
        "openapi": "3.1.0",
        "paths": {
            "/api/file": {
                "get": {
                    "parameters": [
                        {"name": "path", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "type", "in": "query", "required": True},
                        {"name": "accept", "in": "header", "required": True},
                    ]
                }
            }
        },
    }
    result = inventory(document)
    assert len(result["items"]) == 1
    attrs = result["items"][0]["attributes"]
    usage = attrs["request_usage"]
    assert usage["method"] == "GET"
    assert [p["name"] for p in usage["parameters"]] == ["path", "type"]
    assert all(p["required"] for p in usage["parameters"])
    assert attrs["api_contract"]["authoritative"]
    with pytest.raises(ValueError, match="resolution"):
        resolve_request(usage)
    assert _infer_format(yaml.safe_dump(document)) == "openapi"


def test_swagger_bodies_servers_security_and_path_parameter():
    result = inventory(
        {
            "swagger": "2.0",
            "host": "target.test",
            "basePath": "/api",
            "schemes": ["https"],
            "securityDefinitions": {"key": {"type": "apiKey", "in": "header", "name": "X-Key"}},
            "security": [{"key": []}],
            "paths": {
                "/files/{id}": {
                    "post": {
                        "consumes": ["application/json", "text/plain"],
                        "parameters": [
                            {"in": "path", "name": "id", "required": True},
                            {"in": "body", "name": "data", "schema": {"type": "object"}},
                        ],
                    },
                    "get": {"security": []},
                }
            },
        }
    )
    assert len(result["items"]) == 3
    assert all(i["value"].startswith(TARGET + "/api/files/") for i in result["items"])
    get = next(i for i in result["items"] if i["attributes"]["request_usage"]["method"] == "GET")
    assert get["attributes"]["api_contract"]["security"] == []
    with pytest.raises(ValueError, match="path"):
        resolve_request(get["attributes"]["request_usage"])


def test_references_overrides_alternatives_and_cycles():
    document = {
        "openapi": "3.0.3",
        "servers": [{"url": "/api"}],
        "components": {
            "parameters": {
                "q": {"in": "query", "name": "q", "required": False},
                "cycle": {"$ref": "#/components/parameters/cycle"},
            }
        },
        "paths": {
            "/file": {
                "parameters": [{"$ref": "#/components/parameters/q"}],
                "get": {
                    "parameters": [
                        {"name": "q", "in": "query", "required": True},
                        {"$ref": "missing.json#/Thing"},
                        {"$ref": "#/components/parameters/cycle"},
                    ]
                },
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"type": "object"}}, "text/plain": {}},
                    }
                },
            }
        },
    }
    result = inventory(document)
    assert len(result["items"]) == 3
    assert any(g["reason"] == "unresolved_api_reference" for g in result["unassessed_gaps"])
    get = result["items"][0]["attributes"]["request_usage"]
    assert get["parameters"][0]["required"] is True
    assert get["url"] == TARGET + "/api/file"
    assert external_references(document) == ["missing.json"]


@pytest.mark.parametrize("text", ["<html>SPA</html>", "[]", "openapi: 4.0\npaths: {}", "openapi: [", "{}"])
def test_rejects_non_contracts(text):
    with pytest.raises(ValueError):
        parse_api_document(text)


def test_external_reference_scope_and_missing_pointer():
    document = {
        "openapi": "3.0.0",
        "paths": {
            "/x": {"get": {"parameters": [{"$ref": "parts.json#/p"}, {"$ref": "#/absent"}, {"$ref": "#invalid"}]}}
        },
    }
    result = inventory(document, documents={TARGET + "/parts.json": {"p": {"name": "x", "in": "query"}}})
    usage = result["items"][0]["attributes"]["request_usage"]
    assert usage["parameters"][0]["name"] == "x"
    assert len(result["unassessed_gaps"]) == 2


def test_usage_identity_preserves_combinations_and_merges_provenance():
    manifest = {"items": [], "unassessed_gaps": []}
    for method, value in [("GET", "a"), ("GET", "b"), ("PUT", "a")]:
        usage = request_usage(method, TARGET + "/x?q=" + value)
        attach_usage(
            manifest,
            usage,
            target=TARGET,
            target_id="target-1",
            evidence={"kind": "client_source", "source_artifact": "artifact:artifacts/app.js"},
        )
        attach_usage(
            manifest,
            usage,
            target=TARGET,
            target_id="target-1",
            evidence={"kind": "observed", "source_artifact": "artifact:artifacts/traffic.json"},
        )
    assert len(manifest["items"]) == 3
    merged = _merge_inventory_manifests([("a", manifest), ("b", manifest)])
    assert len(merged["items"]) == 3
    assert all(len(item["attributes"]["usage_evidence"]) == 2 for item in merged["items"])
    assert all(item["attributes"]["interaction"]["operation_provenance"] == "observed" for item in merged["items"])
    attach_usage(
        manifest, request_usage("GET", "https://outside.test/x"), target=TARGET, target_id="target-1", evidence={}
    )
    assert manifest["unassessed_gaps"][-1]["reason"] == "out_of_scope_usage"


def test_resolve_literal_empty_and_unresolved_inputs():
    usage = request_usage(
        "POST",
        TARGET + "/x?q=",
        headers=[{"name": "Accept", "location": "header", "value": literal("text/plain")}],
        body=literal(""),
    )
    assert resolve_request(usage) == (TARGET + "/x?q=", {"Accept": "text/plain"}, "")
    usage["body"] = symbolic("runtime")
    with pytest.raises(ValueError, match="body"):
        resolve_request(usage)
    usage["body"] = {"state": "absent"}
    usage["parameters"][0]["location"] = "cookie"
    with pytest.raises(ValueError, match="adapter"):
        resolve_request(usage)


def test_inventory_captures_cannot_substitute_for_comparison_evidence(tmp_path, monkeypatch):
    from modules.operation_plugins.web.comparison import reject_inventory_comparison_evidence

    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"items": [], "unassessed_gaps": []}))
    monkeypatch.setattr("modules.tools.artifact.resolve_operation_artifact_path", lambda _: str(path))
    with pytest.raises(ValueError, match="HTTP captures"):
        reject_inventory_comparison_evidence(["artifact:inventory.json"])
    path.write_text(json.dumps({"responses": [{"status": 200}]}))
    reject_inventory_comparison_evidence(["artifact:capture.json"])
    path.write_text("non-json evidence")
    reject_inventory_comparison_evidence(["artifact:plain.txt"])


def test_parser_limits_yaml_cycles_and_server_variables(monkeypatch):
    import modules.tools.api_contract_inventory as api

    with pytest.raises(ValueError, match="Recursive"):
        api.parse_schema_document("a: &a [*a]")
    monkeypatch.setattr(api, "_MAX_DOCUMENT_BYTES", 2)
    with pytest.raises(ValueError, match="size"):
        api.parse_schema_document("paths: {}")
    monkeypatch.setattr(api, "_MAX_DOCUMENT_BYTES", 4_000_000)
    result = inventory(
        {
            "openapi": "3.1.0",
            "servers": [{"url": "https://{host}/api", "variables": {"host": {"default": "target.test"}}}],
            "paths": {"/x": {"get": {}}},
        }
    )
    assert result["items"][0]["value"] == "https://target.test/api/x"


def test_literal_request_body_is_retained_as_an_input():
    manifest = {"items": []}
    usage = request_usage("POST", TARGET + "/api/x", body=literal("{}"))
    attach_usage(manifest, usage, target=TARGET, target_id="target-1", evidence={"kind": "observed"})
    assert manifest["items"][0]["attributes"]["interaction"]["inputs"] == [
        {"name": "body", "location": "body", "type": "opaque"}
    ]
    attach_usage(manifest, usage, target=TARGET, target_id="target-2", evidence={"kind": "observed"})
    assert len(manifest["items"]) == 2


def test_yaml_date_examples_remain_json_serializable_strings():
    from modules.tools.api_contract_inventory import parse_schema_document

    value = parse_schema_document("example: 2026-12-04\nvalues: [2026-12-04]\n")
    assert value == {"example": "2026-12-04", "values": ["2026-12-04"]}
    json.dumps(value)


@pytest.mark.parametrize("field,value", [
    ("headers", {"accept": "<required>"}),
    ("parameters", ["q"]),
    ("body", "unknown"),
    ("headers", [{"name": "Accept", "location": "header", "value": {"state": "literal"}}]),
])
def test_malformed_request_contract_is_actionable(field, value):
    usage = request_usage("GET", TARGET + "/x")
    usage[field] = value
    with pytest.raises(ValueError, match=field):
        resolve_request(usage)


@pytest.mark.parametrize("change,field", [
    ({"method": None}, "method"),
    ({"url": " "}, "url"),
    ({"parameters": {}}, "parameters"),
    ({"headers": [None]}, "headers[0]"),
    ({"headers": [{"name": "", "location": "header"}]}, "headers[0].name"),
    ({"parameters": [{"name": "q", "location": None}]}, "parameters[0].location"),
    ({"parameters": [{"name": "q", "value": None}]}, "parameters[0].value"),
    ({"body": {"state": []}}, "body"),
    ({"body": {"state": {}}}, "body"),
    ({"body": {"state": "unknown"}}, "body"),
    ({"body": {"state": "literal"}}, "body.value"),
    ({"body": {"state": "symbolic", "expression": 7}}, "body.expression"),
    ({"body": {"state": "schema", "schema": []}}, "body.schema"),
    ({"body": {"state": "structured", "fields": "invalid"}}, "body.fields"),
])
def test_request_contract_shape_errors_are_deterministic(change, field):
    from modules.tools.http_request_usages import request_structure_errors

    usage = {**request_usage("POST", TARGET), **change}
    assert any(field in error for error in request_structure_errors(usage))
    with pytest.raises(ValueError, match="Invalid request contract"):
        resolve_request(usage)


@pytest.mark.parametrize("usage", [None, [], "request"])
def test_request_contract_requires_object(usage):
    from modules.tools.http_request_usages import request_structure_errors

    assert request_structure_errors(usage) == ["request_usage must be an object"]


@pytest.mark.parametrize("body", [
    {"state": "schema", "schema": {}, "media_type": "application/json"},
    {"state": "structured", "encoding": "urlencoded", "fields": []},
    {"state": "structured", "encoding": "json", "fields": {}},
    {"state": "symbolic"},
    {"state": "symbolic", "expression": ""},
])
def test_supported_body_declarations_are_valid_but_not_directly_replayable(body):
    from modules.operation_plugins.web.request_usage import request_contract_diagnostics

    usage = request_usage("POST", TARGET, body=body)
    assert request_contract_diagnostics(usage) == []
    with pytest.raises(ValueError, match="body requires resolution"):
        resolve_request(usage)


def test_declaration_only_inputs_remain_unresolved_and_defaults_are_compatible():
    from modules.tools.http_request_usages import request_structure_errors

    usage = request_usage("GET", TARGET, parameters=[{"name": "q"}])
    original = json.dumps(usage, sort_keys=True)
    assert request_structure_errors(usage) == []
    assert json.dumps(usage, sort_keys=True) == original
    with pytest.raises(ValueError, match="input requires resolution"):
        resolve_request(usage)
    usage["parameters"][0]["value"] = literal("")
    assert resolve_request(usage) == (TARGET + "?q=", {}, None)

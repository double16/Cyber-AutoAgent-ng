"""API acquisition uses exactly the bound context and preserves failures."""

import json
from types import SimpleNamespace

import pytest

from modules.handlers.utils import get_tool_spec
from modules.tools import api_manifest_discovery as discovery
from modules.tools.api_contract_inventory import parse_api_document


@pytest.fixture
def acquisition(monkeypatch):
    saved = {}
    monkeypatch.setattr(discovery, "resolve_inventory_target", lambda *_: ("https://target.test", "target-1"))
    monkeypatch.setattr(
        discovery,
        "mapping_auth_context",
        lambda credential: {"mode": "authenticated" if credential else "anonymous", "credential_id": credential},
    )
    monkeypatch.setattr(discovery, "_write_json_artifact", lambda path, document: "artifact:" + path)

    def write(path, manifest):
        saved.update(manifest)
        return {"artifact_ref": "artifact:" + path}

    monkeypatch.setattr(discovery, "write_inventory_manifest", write)
    return saved


@pytest.mark.asyncio
async def test_anonymous_discovery_follows_ui_references_and_resolves_external_schema(monkeypatch, acquisition):
    calls = []

    async def fetch(method, url):
        calls.append(url)
        if url.endswith("swagger.json"):
            return {
                "status": 200,
                "body": json.dumps(
                    {"openapi": "3.0.0", "paths": {"/x": {"get": {"parameters": [{"$ref": "parts.json#/parameter"}]}}}}
                ),
            }
        if url.endswith("parts.json"):
            # External reference documents need not be API root documents.
            return {"status": 200, "body": '{"parameter":{"name":"q","in":"query"}}'}
        if url.endswith("docs"):
            return {"status": 200, "body": 'SwaggerUIBundle({url:"/swagger.json"})'}
        return {"status": 404, "body": "Not Found"}

    monkeypatch.setattr(discovery, "http_request", fetch)
    await discovery.api_manifest_inventory("artifacts/api.json", endpoints=["/api/x"], references=["/docs"])
    assert len(calls) == len(set(calls))
    assert any(i.get("attributes", {}).get("api_contract") for i in acquisition["items"])
    assert acquisition["mapping_coverage"][0]["discovery_context"]["mode"] == "anonymous"


@pytest.mark.asyncio
async def test_authenticated_discovery_never_falls_back(monkeypatch, acquisition):
    calls = []

    def authenticated(method, url, credential_id, **kwargs):
        calls.append((credential_id, url))
        raise ValueError("secret must not appear in capture")

    monkeypatch.setattr("modules.tools.authentication.authenticated_http_request", authenticated)

    async def forbidden(*args, **kwargs):
        pytest.fail("Anonymous fallback")

    monkeypatch.setattr(discovery, "http_request", forbidden)
    await discovery.api_manifest_inventory("artifacts/api.json", credential_id="A")
    assert calls and all(credential == "A" for credential, _ in calls)
    assert all(g["outcome"] == "acquisition_failed" for g in acquisition["unassessed_gaps"])
    assert "secret" not in json.dumps(acquisition)


@pytest.mark.asyncio
async def test_denied_out_of_scope_and_fetch_errors_are_retained(monkeypatch, acquisition):
    async def fetch(method, url):
        return {"status": 403, "body": "denied"}

    monkeypatch.setattr(discovery, "http_request", fetch)
    await discovery.api_manifest_inventory("artifacts/api.json", references=["https://outside.test/spec.json"])
    outcomes = {gap["outcome"] for gap in acquisition["unassessed_gaps"]}
    assert outcomes == {"denied", "out_of_scope"}


def test_runtime_schema_advertises_opaque_credential():
    properties = get_tool_spec(discovery.api_manifest_inventory)["inputSchema"]["json"]["properties"]
    assert "credential_id" in properties
    assert not {"password", "cookie", "token"} & properties.keys()


@pytest.mark.parametrize(
    "context,requirement,selected,valid",
    [
        ({}, {}, "", True),
        ({}, {"roles": ["admin"]}, "", False),
        ({"mode": "authenticated", "credential_ids": ["A"]}, {}, "", True),
        ({"mode": "authenticated", "credential_ids": ["A", "B"]}, {}, "", False),
        ({"mode": "authenticated", "credential_ids": ["A"]}, {}, "B", False),
    ],
)
def test_context_requires_task_binding_and_no_implicit_anonymous(monkeypatch, context, requirement, selected, valid):
    task = SimpleNamespace(
        auth_context=context, task_uid="task", recovery_context={"authentication_requirement": requirement}
    )
    monkeypatch.setattr("modules.tools.memory._active_finding_source_task", lambda *_: task)
    monkeypatch.setattr("modules.tools.memory._get_database_store", lambda: None)
    monkeypatch.setattr("modules.tools.memory._operation_id", lambda: "OP")
    if valid:
        result = discovery.mapping_auth_context(selected)
        assert result["mode"] == ("authenticated" if context else "anonymous")
    else:
        with pytest.raises(ValueError):
            discovery.mapping_auth_context(selected)


def test_discovery_candidates_include_version_prefix_and_deduplicate():
    urls = discovery.manifest_candidates("https://target.test", ["/api/v2/files", "/v1/products"], ["/openapi.json"])
    assert "https://target.test/api/v2/openapi.json" in urls
    assert "https://target.test/v1/swagger.json" in urls
    assert len(urls) == len(set(urls))
    with pytest.raises(ValueError):
        parse_api_document("openapi: 3.0\npaths: []")


@pytest.mark.asyncio
async def test_mapping_source_capture_and_failures(monkeypatch, acquisition):
    writes = {}
    monkeypatch.setattr(
        "modules.tools.client_bundle_inventory._write_binary_artifact",
        lambda path, content: writes.setdefault(path, content) and "artifact:" + path,
    )
    monkeypatch.setattr(
        discovery, "_write_json_artifact", lambda path, value: writes.setdefault(path, value) and "artifact:" + path
    )

    async def fetch(*args):
        return {"status": 200, "body": "fetch('/api/x')"}

    monkeypatch.setattr(discovery, "http_request", fetch)
    result = json.loads(await discovery.mapping_fetch_artifact("https://target.test/app.js", "artifacts/app.js"))
    assert result["artifact_ref"] == "artifact:artifacts/app.js"
    assert writes["artifacts/app.js.context.json"]["discovery_context"]["mode"] == "anonymous"
    with pytest.raises(ValueError, match="outside"):
        await discovery.mapping_fetch_artifact("https://outside.test/app.js", "artifacts/app.js")

    async def denied(*args):
        return {"status": 403, "body": "Denied"}

    monkeypatch.setattr(discovery, "http_request", denied)
    with pytest.raises(ValueError, match="HTTP 403"):
        await discovery.mapping_fetch_artifact("https://target.test/app.js", "artifacts/app.js")
    monkeypatch.setattr(
        "modules.tools.authentication.authenticated_http_request",
        lambda *_args, **_kwargs: json.dumps({"status_code": 200, "body": "authenticated source"}),
    )
    result = await discovery.mapping_fetch_artifact("https://target.test/app.js", "artifacts/auth.js", "A")
    assert json.loads(result)["status"] == 200


@pytest.mark.asyncio
async def test_discovery_reference_document_and_limit_are_explicit(monkeypatch, acquisition):
    async def fetch(method, url):
        if url.endswith("/openapi.json"):
            return {
                "status": 200,
                "body": json.dumps(
                    {"openapi": "3.1.0", "paths": {"/x": {"get": {"parameters": [{"$ref": "parts.json#/p"}]}}}}
                ),
            }
        if url.endswith("parts.json"):
            return {"status": 200, "body": '{"p":{"name":"q","in":"query"}}'}
        return {"status": 404, "body": "Not Found"}

    monkeypatch.setattr(discovery, "http_request", fetch)
    await discovery.api_manifest_inventory("artifacts/api.json")
    usage = next(i["attributes"]["request_usage"] for i in acquisition["items"] if i["kind"] == "endpoint")
    assert usage["parameters"][0]["name"] == "q"
    assert not any(g.get("reason") == "unresolved_api_reference" for g in acquisition["unassessed_gaps"])
    await discovery.api_manifest_inventory("artifacts/api.json", references=[f"/spec-{i}.json" for i in range(40)])
    assert acquisition["unassessed_gaps"][-1]["reason"] == "api_manifest_discovery_limit"


@pytest.mark.asyncio
async def test_unresolved_target_never_allows_unscoped_discovery(monkeypatch):
    monkeypatch.setattr(discovery, "resolve_inventory_target", lambda *_: ("", "target-1"))
    with pytest.raises(ValueError, match="registered HTTP target"):
        await discovery.api_manifest_inventory("artifacts/api.json")
    with pytest.raises(ValueError, match="registered HTTP target"):
        await discovery.mapping_fetch_artifact("https://outside.test/source.js", "artifacts/source.js")


@pytest.mark.asyncio
async def test_malformed_operations_do_not_hide_other_valid_contracts(monkeypatch, acquisition):
    async def fetch(method, url):
        if url.endswith("/openapi.json"):
            return {"status": 200, "body": '{"openapi":"3.1.0","paths":{"/bad":{"get":{"parameters":null}}}}'}
        if url.endswith("/swagger.json"):
            return {"status": 200, "body": '{"openapi":"3.1.0","paths":{"/good":{"get":{}}}}'}
        return {"status": 404, "body": "Not Found"}

    monkeypatch.setattr(discovery, "http_request", fetch)
    await discovery.api_manifest_inventory("artifacts/api.json")
    assert any(item["value"] == "https://target.test/good" for item in acquisition["items"])
    assert any(gap.get("outcome") == "malformed_contract" for gap in acquisition["unassessed_gaps"])
    assert acquisition["mapping_coverage"][0]["contracts"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("authenticated", [False, True])
async def test_acquisition_retries_keep_identity_and_record_count(monkeypatch, acquisition, authenticated):
    from collections import Counter
    from unittest.mock import AsyncMock

    from modules.tools import mapping_http_retry

    monkeypatch.setattr(mapping_http_retry.asyncio, "sleep", AsyncMock())
    calls = Counter()

    def response(url):
        calls[url] += 1
        if calls[url] == 1:
            return {"status_code": 503, "body": "temporary"}
        return {"status_code": 200, "body": '{"openapi":"3.1.0","paths":{"/x":{"get":{}}}}'}

    async def anonymous(method, url):
        assert not authenticated
        return response(url)

    def authorized(method, url, credential_id, **kwargs):
        assert authenticated and credential_id == "A"
        assert kwargs == {"allow_redirects": False}
        return json.dumps(response(url))

    monkeypatch.setattr(discovery, "http_request", anonymous)
    monkeypatch.setattr("modules.tools.authentication.authenticated_http_request", authorized)
    credential = "A" if authenticated else ""
    await discovery.api_manifest_inventory("artifacts/api.json", credential_id=credential)
    assert all(capture["acquisition_attempts"] == 2 for capture in acquisition["mapping_coverage"][0]["attempts"])
    assert all(count == 2 for count in calls.values())
    monkeypatch.setattr("modules.tools.client_bundle_inventory._write_binary_artifact", lambda *_: "artifact:source")
    sidecars = []
    monkeypatch.setattr(
        discovery, "_write_json_artifact", lambda path, value: sidecars.append(value) or "artifact:context"
    )
    await discovery.mapping_fetch_artifact("https://target.test/app.js", "artifacts/app.js", credential)
    assert sidecars[0]["acquisition_attempts"] == 2
    assert sidecars[0]["discovery_context"]["credential_id"] == credential


@pytest.mark.asyncio
async def test_acquisition_summary_retains_success_despite_failed_alternatives(monkeypatch, acquisition):
    async def fetch(method, url):
        if url.endswith("swagger.json"):
            return {"status": 200, "body": json.dumps({
                "openapi": "3.0.0", "paths": {"/x": {"get": {}}}
            })}
        return {"status": 404, "body": ""}

    monkeypatch.setattr(discovery, "http_request", fetch)
    result = json.loads(await discovery.api_manifest_inventory(output_file="out.json"))
    summary = result["acquisition_summary"]
    assert summary == acquisition["acquisition_summary"]
    assert summary["contract_count"] == 1
    assert summary["request_usage_count"] == 1
    assert summary["failed_candidate_count"] > 0
    assert summary["contracts"][0]["url"].endswith("swagger.json")


@pytest.mark.asyncio
async def test_acquisition_summary_all_failed(monkeypatch, acquisition):
    async def fetch(method, url):
        return {"status": 404, "body": ""}

    monkeypatch.setattr(discovery, "http_request", fetch)
    result = json.loads(await discovery.api_manifest_inventory(output_file="out.json"))
    assert result["acquisition_summary"]["contract_count"] == 0
    assert result["acquisition_summary"]["request_usage_count"] == 0
    assert result["acquisition_summary"]["contracts"] == []

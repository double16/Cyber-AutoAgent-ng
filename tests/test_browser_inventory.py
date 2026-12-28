"""Session-bound browser-observation inventory conversion."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from modules.handlers.utils import get_tool_spec
from modules.tools import browser_inventory as tool_module
from modules.tools.browser_inventory import (
    bound_discovery_context,
    build_browser_observation_inventory,
)


def _har(entries):
    return json.dumps({"log": {"entries": entries}})


def _entry(url, status=200, *, method="GET", headers=None, post_data=None):
    request = {"method": method, "url": url}
    if headers is not None:
        request["headers"] = headers
    if post_data is not None:
        request["postData"] = post_data
    return {"request": request, "response": {"status": status}}


def _contexts(manifest):
    return [
        evidence.get("discovery_context")
        for item in manifest["items"]
        for evidence in item["attributes"].get("usage_evidence", [])
    ]


def _build(har_sources=(), html_sources=(), **overrides):
    kwargs = {
        "target": "https://target.test",
        "target_id": "target-1",
        "subject_ref": "https://target.test/private",
        "credential_ids": ["cred-1", "cred-2"],
        "browser_identity_generation": 3,
    }
    kwargs.update(overrides)
    return build_browser_observation_inventory(har_sources, html_sources, **kwargs)


def test_bound_discovery_context_shape():
    assert bound_discovery_context(
        subject_ref="https://target.test/private",
        credential_ids=["cred-1"],
        browser_identity_generation=7,
    ) == {
        "mode": "authenticated",
        "credential_ids": ["cred-1"],
        "subject_ref": "https://target.test/private",
        "browser_identity_generation": 7,
    }


def test_har_only_is_observed_and_bound():
    result = _build([("artifact:artifacts/a.har", _har([_entry("https://target.test/private", 200)]))])
    assert len(result["items"]) == 1
    assert result["items"][0]["attributes"]["interaction"]["operation_provenance"] == "observed"
    assert _contexts(result) == [
        {
            "mode": "authenticated",
            "credential_ids": ["cred-1", "cred-2"],
            "subject_ref": "https://target.test/private",
            "browser_identity_generation": 3,
        }
    ]


def test_html_only_is_inferred_and_bound():
    result = _build(html_sources=[("artifact:artifacts/a.html", '<a href="/private">Private</a>')])
    assert len(result["items"]) == 1
    assert result["items"][0]["attributes"]["interaction"]["operation_provenance"] == "inferred"
    assert all(context["mode"] == "authenticated" for context in _contexts(result))
    assert all(context["credential_ids"] == ["cred-1", "cred-2"] for context in _contexts(result))


def test_mixed_merge_upgrades_provenance_per_operation_only():
    result = _build(
        [("artifact:artifacts/a.har", _har([_entry("https://target.test/private", 200)]))],
        [
            (
                "artifact:artifacts/a.html",
                (
                    '<a href="/private">Private</a>'
                    '<form action="/private" method="post"><input name="note" value="x"></form>'
                ),
            )
        ],
    )
    by_method = {
        item["attributes"]["request_usage"]["method"]: item["attributes"]["interaction"]["operation_provenance"]
        for item in result["items"]
    }
    assert by_method == {"GET": "observed", "POST": "inferred"}
    get_item = next(item for item in result["items"] if item["attributes"]["request_usage"]["method"] == "GET")
    assert set(get_item["attributes"]["source_artifact_refs"]) == {
        "artifact:artifacts/a.har",
        "artifact:artifacts/a.html",
    }


@pytest.mark.parametrize(
    "har_sources,html_sources",
    [
        ([], []),
        ([("artifact:artifacts/a.har", _har([]))], []),
        ([], [("artifact:artifacts/a.html", "<html><body>no controls</body></html>")]),
    ],
)
def test_empty_aggregate_raises(har_sources, html_sources):
    with pytest.raises(ValueError, match="no in-scope inventory items"):
        _build(har_sources, html_sources)


@pytest.mark.parametrize("status", [0, 600, "200"])
def test_non_real_status_is_gap_not_observed(status):
    result = _build([("artifact:artifacts/a.har", _har([_entry("https://target.test/private", status)]))])
    assert result["items"][0]["attributes"]["interaction"]["operation_provenance"] == "inferred"
    assert any(gap.get("reason") == "unobserved_response_status" for gap in result["unassessed_gaps"])
    assert result["items"][0]["attributes"]["usage_evidence"][0]["kind"] == "unobserved_http_capture"


def test_missing_response_status_is_gap_not_observed():
    entry = {"request": {"method": "GET", "url": "https://target.test/private"}}
    result = _build([("artifact:artifacts/a.har", _har([entry]))])
    assert result["items"][0]["attributes"]["interaction"]["operation_provenance"] == "inferred"
    assert any(gap.get("reason") == "unobserved_response_status" for gap in result["unassessed_gaps"])


def test_denial_candidate_only_for_denial_status_with_control_free_html():
    har = _har([_entry("https://target.test/private", 403)])
    result = _build(
        [("artifact:artifacts/a.har", har)],
        [("artifact:artifacts/a.html", "<html><body><p>Forbidden</p></body></html>")],
    )
    item = result["items"][0]
    assert item["attributes"]["denial_candidate"]["status"] == 403
    assert item["attributes"]["denial_candidate"]["accessible_controls_remaining"] is False
    assert "interactive_denial" not in item["attributes"]


@pytest.mark.parametrize(
    "status,html",
    [
        (401, '<form action="/private" method="post"><input name="q"></form>'),
        (200, '<form action="/private" method="post"><input type="password" name="password"></form>'),
    ],
)
def test_denial_candidate_rejected_with_controls_or_non_denial_status(status, html):
    result = _build(
        [("artifact:artifacts/a.har", _har([_entry("https://target.test/private", status)]))],
        [("artifact:artifacts/a.html", html)],
    )
    assert all("denial_candidate" not in item["attributes"] for item in result["items"])


def test_denial_candidate_rejected_for_other_url():
    result = _build(
        [("artifact:artifacts/a.har", _har([_entry("https://target.test/other", 401)]))],
        [("artifact:artifacts/a.html", "<html><body>no controls</body></html>")],
    )
    assert all("denial_candidate" not in item["attributes"] for item in result["items"])


def test_out_of_scope_is_gap_not_item():
    result = _build(
        [
            (
                "artifact:artifacts/a.har",
                _har(
                    [
                        _entry("https://target.test/private", 200),
                        _entry("https://outside.test/private", 200),
                    ]
                ),
            )
        ]
    )
    assert [item["value"] for item in result["items"]] == ["https://target.test/private"]
    assert any(gap.get("reason") == "out_of_scope_usage" for gap in result["unassessed_gaps"])


def test_secret_masking_in_har_and_html():
    har = _har(
        [
            _entry(
                "https://target.test/api?token=secret-query&path=a",
                200,
                method="POST",
                headers=[
                    {"name": "X-Api-Key", "value": "header-secret"},
                    {"name": "Accept", "value": "application/json"},
                ],
                post_data={"text": '{"password": "json-secret", "filename": "a.txt"}', "mimeType": "application/json"},
            ),
            _entry(
                "https://target.test/login",
                200,
                method="POST",
                post_data={"text": "password=form-secret&user=bob", "mimeType": "application/x-www-form-urlencoded"},
            ),
        ]
    )
    html = (
        '<a href="/api?access_token=link-secret">x</a>'
        '<form action="/login" method="post">'
        '<input type="password" name="pw" value="html-secret">'
        '<input name="api_secret" value="field-secret">'
        '<input name="user" value="bob"></form>'
    )
    result = _build([("artifact:artifacts/a.har", har)], [("artifact:artifacts/a.html", html)])
    serialized = json.dumps(result)
    for secret in (
        "secret-query",
        "header-secret",
        "json-secret",
        "form-secret",
        "link-secret",
        "html-secret",
        "field-secret",
    ):
        assert secret not in serialized
    assert "a.txt" in serialized and '"bob"' in serialized
    har_item = next(
        item
        for item in result["items"]
        if item["attributes"]["request_usage"]["url"].endswith("/api")
        and item["attributes"]["source_artifact_refs"] == ["artifact:artifacts/a.har"]
    )
    usage = har_item["attributes"]["request_usage"]
    assert usage["parameters"][0]["value"] == {"state": "symbolic", "expression": "masked_sensitive"}
    assert '"password": "[masked]"' in usage["body"]["value"]
    assert '"filename": "a.txt"' in usage["body"]["value"]


def test_post_form_action_query_masked_in_browser_inventory():
    result = _build(
        html_sources=[
            (
                "artifact:artifacts/a.html",
                (
                    '<form action="/login?access_token=LEAK1&user=bob" method="post">'
                    '<input name="note" value="x"></form>'
                ),
            )
        ]
    )
    serialized = json.dumps(result)
    assert "LEAK1" not in serialized
    assert '"bob"' in serialized
    usage = result["items"][0]["attributes"]["request_usage"]
    assert usage["parameters"][0]["value"] == {"state": "symbolic", "expression": "masked_sensitive"}
    assert usage["parameters"][1]["value"] == {"state": "literal", "value": "bob"}


def test_per_source_skipping_with_one_good_source():
    result = _build(
        [("artifact:artifacts/bad.har", "not json")],
        [("artifact:artifacts/a.html", '<a href="/private">Private</a>')],
    )
    assert len(result["items"]) == 1
    assert any(
        gap.get("reason") == "browser_observation_source_skipped"
        and gap.get("source_ref") == "artifact:artifacts/bad.har"
        for gap in result["unassessed_gaps"]
    )


def test_html_base_and_canonical_drive_relative_resolution():
    result = _build(
        html_sources=[("artifact:artifacts/a.html", '<base href="https://target.test/sub/"><a href="page">x</a>')],
        subject_ref="https://target.test/private",
    )
    assert result["items"][0]["value"] == "https://target.test/sub/page"
    result = _build(
        html_sources=[
            (
                "artifact:artifacts/a.html",
                '<link rel="canonical" href="https://target.test/canonical"><a href="page">x</a>',
            )
        ],
        subject_ref="",
    )
    assert result["items"][0]["value"] == "https://target.test/page"


def test_html_without_page_url_is_page_url_unknown_gap():
    result = _build(
        [("artifact:artifacts/a.har", _har([_entry("https://target.test/private", 200)]))],
        [("artifact:artifacts/a.html", '<a href="/private">Private</a>')],
        subject_ref="",
    )
    assert any(gap.get("reason") == "page_url_unknown" for gap in result["unassessed_gaps"])


def test_explicit_discovery_context_overrides_bound_default():
    custom = {"mode": "authenticated", "credential_ids": ["explicit"], "subject_ref": "https://target.test/private"}
    result = _build(
        [("artifact:artifacts/a.har", _har([_entry("https://target.test/private", 200)]))],
        discovery_context=custom,
    )
    assert _contexts(result) == [custom]


def test_bare_text_and_content_dict_sources_are_normalized():
    result = _build(html_sources=['<a href="/private">x</a>'])
    assert result["items"][0]["attributes"]["source_artifact_refs"] == ["artifact:html_0"]
    result = _build(html_sources=[{"artifact_ref": "artifact:artifacts/a.html", "content": '<a href="/private">x</a>'}])
    assert result["items"][0]["attributes"]["source_artifact_refs"] == ["artifact:artifacts/a.html"]


def test_malformed_source_is_rejected():
    with pytest.raises(ValueError, match=r"har source 0 must be a \(source_ref, text\) pair"):
        _build([123])


def test_html_converter_failure_is_skipped(monkeypatch):
    monkeypatch.setattr(tool_module, "html_inventory", Mock(side_effect=ValueError("boom")))
    result = _build(
        [("artifact:artifacts/a.har", _har([_entry("https://target.test/private", 200)]))],
        [("artifact:artifacts/a.html", '<a href="/private">x</a>')],
    )
    assert len(result["items"]) == 1
    assert any(
        gap.get("reason") == "browser_observation_source_skipped" and gap.get("source_kind") == "html"
        for gap in result["unassessed_gaps"]
    )


def test_active_task_lookup_returns_none_on_store_failure(monkeypatch):
    monkeypatch.setattr(
        "modules.tools.memory._get_database_store",
        Mock(side_effect=RuntimeError("unavailable")),
    )
    assert tool_module._active_interactive_task() is None


def test_bound_context_falls_back_to_no_generation(monkeypatch):
    monkeypatch.setattr(tool_module, "_active_interactive_task", lambda: _fake_task())
    monkeypatch.setattr(
        tool_module, "resolve_inventory_target",
        lambda target, target_id="target-1": ("https://target.test", target_id),
    )
    monkeypatch.setattr(
        "modules.tools.browser.browser_identity_generation",
        Mock(side_effect=RuntimeError("unavailable")),
    )
    subject, target_id, target, credentials, generation = tool_module._bound_context()
    assert (subject, target_id, target, credentials, generation) == (
        "https://target.test/private", "target-1", "https://target.test", ["cred-1", "cred-2"], None)


def test_tool_accepts_single_string_and_none_source_lists(bound_tool):
    (bound_tool / "artifacts" / "a.har").write_text(
        _har([_entry("https://target.test/private", 200)]), encoding="utf-8")
    result = json.loads(tool_module.inventory_from_browser_observations(
        har_artifacts="artifact:artifacts/a.har", html_artifacts=None,
        output_file="artifacts/inventory.json",
    ))
    assert result["item_count"] == 1


def test_tool_requires_at_least_one_source():
    with pytest.raises(ValueError, match="at least one"):
        tool_module.inventory_from_browser_observations([], [], "artifacts/i.json")


def test_dict_and_bare_text_sources_are_normalized():
    result = _build(
        html_sources=[{"source_ref": "artifact:artifacts/a.html", "text": '<a href="/private">x</a>'}],
        subject_ref="https://target.test/private",
    )
    assert result["items"][0]["attributes"]["source_artifact_refs"] == ["artifact:artifacts/a.html"]


def _fake_task():
    return SimpleNamespace(
        recovery_context={"interactive_discovery": {"url": "https://target.test/private"}},
        auth_context={"mode": "authenticated", "credential_ids": ["cred-1", "cred-2"]},
        target_ids=["target-1"],
    )


@pytest.fixture
def bound_tool(monkeypatch, tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setattr("modules.tools.artifact._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(
        tool_module,
        "resolve_inventory_target",
        lambda target, target_id="target-1": (target if "://" in str(target) else "https://target.test", target_id),
    )
    monkeypatch.setattr(tool_module, "_active_interactive_task", lambda: _fake_task())
    monkeypatch.setattr(
        "modules.tools.browser.browser_identity_generation",
        lambda: 7,
        raising=False,
    )
    return tmp_path


def test_tool_returns_summary_only_with_one_lineage_link_per_input(bound_tool):
    artifacts = bound_tool / "artifacts"
    (artifacts / "a.har").write_text(_har([_entry("https://target.test/private", 200)]), encoding="utf-8")
    (artifacts / "a.html").write_text('<a href="/private">Private</a>', encoding="utf-8")
    result = json.loads(
        tool_module.inventory_from_browser_observations(
            har_artifacts=["artifact:artifacts/a.har"],
            html_artifacts=["artifact:artifacts/a.html"],
            output_file="artifacts/inventory.json",
            subject_ref="https://evil.test/",
            target_id="target-99",
            credential_ids=["wrong"],
        )
    )
    assert result["item_count"] == 1
    assert result["per_source_counts"] == {"artifact:artifacts/a.har": 1, "artifact:artifacts/a.html": 1}
    assert result["provenance_counts"] == {"observed": 1}
    assert "items" not in result and "log" not in result and "<a" not in json.dumps(result)
    assert result["subject_ref"] == "https://target.test/private"
    assert result["target_id"] == "target-1"
    assert result["credential_ids"] == ["cred-1", "cred-2"]
    assert len(result["artifact_lineage"]) == 2
    for link in result["artifact_lineage"]:
        assert link["producer_role"] == "inventory_conversion"
        assert link["subject"] == "https://target.test/private"
        assert link["output_digest"] == result["sha256"]
        assert (
            link["input_digest"]
            == hashlib.sha256(
                (bound_tool / "artifacts" / link["input_ref"].removeprefix("artifact:artifacts/")).read_bytes()
            ).hexdigest()
        )
    manifest = json.loads((bound_tool / "artifacts" / "inventory.json").read_text(encoding="utf-8"))
    contexts = _contexts(manifest)
    assert contexts and all(context["credential_ids"] == ["cred-1", "cred-2"] for context in contexts)
    assert all(context["browser_identity_generation"] == 7 for context in contexts)
    assert all(context["mode"] == "authenticated" for context in contexts)


def test_tool_empty_aggregate_writes_no_file(bound_tool):
    (bound_tool / "artifacts" / "empty.har").write_text(_har([]), encoding="utf-8")
    with pytest.raises(ValueError, match="no in-scope inventory items"):
        tool_module.inventory_from_browser_observations(
            har_artifacts=["artifact:artifacts/empty.har"],
            html_artifacts=[],
            output_file="artifacts/inventory.json",
        )
    assert not (bound_tool / "artifacts" / "inventory.json").exists()


def test_tool_skips_missing_source_and_keeps_good_source(bound_tool):
    (bound_tool / "artifacts" / "a.html").write_text('<a href="/private">Private</a>', encoding="utf-8")
    result = json.loads(
        tool_module.inventory_from_browser_observations(
            har_artifacts=["artifact:artifacts/missing.har"],
            html_artifacts=["artifact:artifacts/a.html"],
            output_file="artifacts/inventory.json",
        )
    )
    assert result["item_count"] == 1
    assert result["skipped_sources"][0]["source_artifact"] == "artifact:artifacts/missing.har"
    assert [link["input_ref"] for link in result["artifact_lineage"]] == ["artifact:artifacts/a.html"]


def test_tool_requires_interactive_discovery(monkeypatch, bound_tool):
    monkeypatch.setattr(
        tool_module,
        "_active_interactive_task",
        lambda: SimpleNamespace(recovery_context={}, auth_context={}, target_ids=[]),
    )
    (bound_tool / "artifacts" / "a.html").write_text('<a href="/private">x</a>', encoding="utf-8")
    with pytest.raises(ValueError, match="interactive_discovery"):
        tool_module.inventory_from_browser_observations([], ["artifact:artifacts/a.html"], "artifacts/i.json")


def test_tool_requires_active_task(monkeypatch, bound_tool):
    monkeypatch.setattr(tool_module, "_active_interactive_task", lambda: None)
    with pytest.raises(ValueError, match="sole active task"):
        tool_module.inventory_from_browser_observations([], ["artifact:artifacts/a.html"], "artifacts/i.json")


def test_tool_denial_candidate_persisted_without_fabricated_interactive_denial(bound_tool):
    artifacts = bound_tool / "artifacts"
    (artifacts / "a.har").write_text(_har([_entry("https://target.test/private", 403)]), encoding="utf-8")
    (artifacts / "a.html").write_text("<html><body><p>Forbidden</p></body></html>", encoding="utf-8")
    result = json.loads(
        tool_module.inventory_from_browser_observations(
            har_artifacts=["artifact:artifacts/a.har"],
            html_artifacts=["artifact:artifacts/a.html"],
            output_file="artifacts/inventory.json",
        )
    )
    assert result["item_count"] == 1
    manifest = json.loads((bound_tool / "artifacts" / "inventory.json").read_text(encoding="utf-8"))
    assert len(manifest["items"]) == 1
    attributes = manifest["items"][0]["attributes"]
    assert attributes["denial_candidate"]["status"] == 403
    assert attributes["denial_candidate"]["subject_ref"] == "https://target.test/private"
    assert attributes["denial_candidate"]["requires_controller_reverification"] is True
    assert "interactive_denial" not in attributes
    assert "interactive_denial" not in json.dumps(manifest)


def test_tool_caller_target_override_is_ignored(bound_tool):
    artifacts = bound_tool / "artifacts"
    (artifacts / "a.html").write_text('<a href="/private">Private</a>', encoding="utf-8")
    result = json.loads(
        tool_module.inventory_from_browser_observations(
            har_artifacts=[],
            html_artifacts=["artifact:artifacts/a.html"],
            output_file="artifacts/inventory.json",
            target="https://evil.test",
            target_id="target-99",
            subject_ref="https://evil.test/private",
        )
    )
    assert result["target_id"] == "target-1"
    assert result["subject_ref"] == "https://target.test/private"
    manifest = json.loads((bound_tool / "artifacts" / "inventory.json").read_text(encoding="utf-8"))
    assert manifest["items"][0]["value"] == "https://target.test/private"
    assert "evil.test" not in json.dumps(manifest)


def test_bound_context_falls_back_to_subject_origin_when_target_unresolved(monkeypatch):
    monkeypatch.setattr(tool_module, "_active_interactive_task", lambda: _fake_task())
    monkeypatch.setattr(
        tool_module,
        "resolve_inventory_target",
        lambda target, target_id="target-1": (target, target_id),
    )
    monkeypatch.setattr(
        "modules.tools.browser.browser_identity_generation",
        Mock(side_effect=RuntimeError("unavailable")),
    )
    subject, target_id, target, _credentials, _generation = tool_module._bound_context(target="https://evil.test")
    assert subject == "https://target.test/private"
    assert target_id == "target-1"
    assert target == "https://target.test"


def test_bound_context_requires_non_empty_task_target_ids(monkeypatch, bound_tool):
    monkeypatch.setattr(
        tool_module,
        "_active_interactive_task",
        lambda: SimpleNamespace(
            recovery_context={"interactive_discovery": {"url": "https://target.test/private"}},
            auth_context={"credential_ids": ["cred-1"]},
            target_ids=[],
        ),
    )
    (bound_tool / "artifacts" / "a.html").write_text('<a href="/private">x</a>', encoding="utf-8")
    with pytest.raises(ValueError, match="bound target_id"):
        tool_module.inventory_from_browser_observations(
            [], ["artifact:artifacts/a.html"], "artifacts/inventory.json", target="https://target.test"
        )


def test_tool_input_schema_is_explicit():
    schema = get_tool_spec(tool_module.inventory_from_browser_observations)["inputSchema"]["json"]
    assert schema["required"] == ["output_file"]
    assert set(schema["properties"]) == {
        "har_artifacts",
        "html_artifacts",
        "output_file",
        "subject_ref",
        "target_id",
        "target",
        "credential_ids",
    }
    assert schema["properties"]["har_artifacts"]["type"] == "array"
    assert schema["properties"]["credential_ids"]["type"] == "array"


@pytest.mark.asyncio
async def test_browser_get_page_html_stamps_http_subject(monkeypatch):
    import modules.tools.browser as browser_module

    captured = {}

    async def fake_save(browser, subject=""):
        captured["subject"] = subject
        return "saved"

    class FakePage:
        url = "https://target.test/private"

    class FakeBrowser:
        page = FakePage()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def run_in_browser_loop(self, fn):
            return await fn()

    monkeypatch.setattr(browser_module, "get_browser", lambda: FakeBrowser())
    monkeypatch.setattr(browser_module, "_save_rendered_page", fake_save)
    assert await browser_module.browser_get_page_html() == "saved"
    assert captured["subject"] == "https://target.test/private"

    class NonHttpPage:
        url = "about:blank"

    class NonHttpBrowser(FakeBrowser):
        page = NonHttpPage()

    monkeypatch.setattr(browser_module, "get_browser", lambda: NonHttpBrowser())
    assert await browser_module.browser_get_page_html() == "saved"
    assert captured["subject"] == ""

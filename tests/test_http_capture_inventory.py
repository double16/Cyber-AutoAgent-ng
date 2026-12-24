"""Observed traffic retains distinct request bodies, headers and identity provenance."""

import json

import pytest

from modules.tools.http_capture_inventory import http_capture_inventory
from modules.tools.recon_inventory_manifest import _infer_format


def test_har_preserves_distinct_bodies_and_authentication_bindings():
    entries = []
    for body in ("{}", '{"filename":"a.txt"}'):
        entries.append(
            {
                "request": {
                    "method": "POST",
                    "url": "https://target.test/api/file?q=1",
                    "headers": [
                        {"name": "Authorization", "value": "secret"},
                        {"name": "Accept", "value": "application/json"},
                    ],
                    "postData": {"text": body, "mimeType": "application/json"},
                },
                "response": {"status": 404},
                "discovery_context": {"credential_id": "A"},
            }
        )
    text = json.dumps({"log": {"entries": entries}})
    assert _infer_format(text) == "http_capture"
    result = http_capture_inventory(
        text, target="https://target.test", target_id="target-1", source_ref="artifact:traffic.har"
    )
    assert len(result["items"]) == 2
    for item in result["items"]:
        attrs = item["attributes"]
        assert attrs["request_usage"]["headers"][0]["value"]["state"] == "symbolic"
        assert attrs["interaction"]["operation_provenance"] == "observed"
        assert attrs["usage_evidence"][0]["response_status"] == 404
    assert "secret" not in json.dumps(result)


@pytest.mark.parametrize("value", [[], {"entries": 1}])
def test_invalid_capture_shape(value):
    with pytest.raises(ValueError):
        http_capture_inventory(
            json.dumps(value), target="https://target.test", target_id="target-1", source_ref="artifact:x"
        )


def test_missing_capture_values_and_structured_body():
    value = {
        "entries": [
            {},
            {
                "request": {
                    "method": "PUT",
                    "url": "https://target.test/api/file",
                    "postData": {"params": [{"name": "file", "fileName": "a.txt"}]},
                }
            },
        ]
    }
    result = http_capture_inventory(
        json.dumps(value), target="https://target.test", target_id="target-1", source_ref="artifact:x"
    )
    assert result["unassessed_gaps"][0]["reason"] == "incomplete_http_capture"
    assert result["items"][0]["attributes"]["request_usage"]["body"]["state"] == "structured"
    result = http_capture_inventory(
        json.dumps({"request": {"method": "GET", "url": "https://target.test/x"}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
    )
    assert result["items"][0]["attributes"]["request_usage"]["body"]["state"] == "absent"


def test_tool_capture_is_a_reusable_observed_request_usage():
    capture = {
        "authentication_context": {"mode": "authenticated", "credential_id": "A"},
        "request": {
            "method": "POST",
            "url": "https://target.test/api/file",
            "headers": {"Content-Type": "application/json"},
            "body": "{}",
        },
        "response": {"status_code": 404, "body": "Not Found"},
    }
    assert _infer_format(json.dumps(capture)) == "http_capture"
    manifest = http_capture_inventory(
        json.dumps(capture),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:artifacts/http_captures/a.json",
    )
    attrs = manifest["items"][0]["attributes"]
    assert attrs["request_usage"]["body"]["value"] == "{}"
    assert attrs["usage_evidence"][0]["response_status"] == 404
    assert attrs["usage_evidence"][0]["discovery_context"]["credential_id"] == "A"


@pytest.mark.parametrize("response", [{"status": 0}, {"status": 600}, {"status": "200"}, {}])
def test_non_real_status_is_inferred_with_gap(response):
    entry = {"request": {"method": "GET", "url": "https://target.test/x"}, "response": response}
    result = http_capture_inventory(
        json.dumps({"log": {"entries": [entry]}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
    )
    assert result["items"][0]["attributes"]["interaction"]["operation_provenance"] == "inferred"
    assert result["items"][0]["attributes"]["usage_evidence"][0]["kind"] == "unobserved_http_capture"
    assert any(gap.get("reason") == "unobserved_response_status" for gap in result["unassessed_gaps"])


def test_bound_discovery_context_overrides_entry_and_top_level_context():
    entry = {
        "request": {"method": "GET", "url": "https://target.test/x"},
        "response": {"status": 200},
        "discovery_context": {"mode": "unknown"},
    }
    bound = {
        "mode": "authenticated",
        "credential_ids": ["cred-1"],
        "subject_ref": "https://target.test/x",
        "browser_identity_generation": 2,
    }
    result = http_capture_inventory(
        json.dumps({"log": {"entries": [entry]}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
        discovery_context=bound,
        subject_ref="https://target.test/x",
    )
    evidence = result["items"][0]["attributes"]["usage_evidence"][0]
    assert evidence["discovery_context"] == bound
    assert evidence["subject_ref"] == "https://target.test/x"
    assert "unknown" not in json.dumps(result)


def test_sensitive_query_body_and_header_values_are_masked():
    entry = {
        "request": {
            "method": "POST",
            "url": "https://target.test/login?access_token=query-secret",
            "headers": [{"name": "X-Api-Key", "value": "header-secret"}],
            "postData": {
                "mimeType": "application/x-www-form-urlencoded",
                "params": [{"name": "password", "value": "param-secret"}, {"name": "user", "value": "bob"}],
            },
        },
        "response": {"status": 200},
    }
    result = http_capture_inventory(
        json.dumps({"log": {"entries": [entry]}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
    )
    serialized = json.dumps(result)
    assert "query-secret" not in serialized and "header-secret" not in serialized
    assert "param-secret" not in serialized and '"bob"' in serialized
    usage = result["items"][0]["attributes"]["request_usage"]
    assert usage["parameters"][0]["value"] == {"state": "symbolic", "expression": "masked_sensitive"}
    assert usage["body"]["fields"][0]["value"] == "[masked]"


def test_json_body_sensitive_keys_are_masked():
    entry = {
        "request": {
            "method": "POST",
            "url": "https://target.test/login",
            "postData": {
                "mimeType": "application/json",
                "text": '{"username": "bob", "password": "json-secret", "nested": {"api_token": "nested-secret"}}',
            },
        },
        "response": {"status": 200},
    }
    result = http_capture_inventory(
        json.dumps({"log": {"entries": [entry]}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
    )
    serialized = json.dumps(result)
    assert "json-secret" not in serialized and "nested-secret" not in serialized
    assert "bob" in serialized


@pytest.mark.parametrize(
    "body,expected",
    [
        (
            {"password": "LEAK2", "user": "bob", "nested": {"ssn": "LEAK4", "note": "kept"}},
            {"password": "[masked]", "user": "bob", "nested": {"ssn": "[masked]", "note": "kept"}},
        ),
        (
            [{"otp": "LEAK5", "mfa_code": "LEAK6"}, {"position": "home"}],
            [{"otp": "[masked]", "mfa_code": "[masked]"}, {"position": "home"}],
        ),
    ],
)
def test_non_string_bodies_are_masked(body, expected):
    entry = {
        "request": {"method": "POST", "url": "https://target.test/login", "body": body},
        "response": {"status": 200},
    }
    result = http_capture_inventory(
        json.dumps({"log": {"entries": [entry]}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
    )
    serialized = json.dumps(result)
    for leak in ("LEAK2", "LEAK4", "LEAK5", "LEAK6"):
        assert leak not in serialized
    assert result["items"][0]["attributes"]["request_usage"]["body"] == {"state": "literal", "value": expected}
    assert "kept" in serialized or "home" in serialized


def test_non_string_scalar_body_is_preserved():
    entry = {
        "request": {"method": "POST", "url": "https://target.test/count", "body": 42},
        "response": {"status": 200},
    }
    result = http_capture_inventory(
        json.dumps({"log": {"entries": [entry]}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
    )
    assert result["items"][0]["attributes"]["request_usage"]["body"] == {"state": "literal", "value": 42}


def test_empty_capture_reports_no_items_and_read_source_identifies_it(monkeypatch, tmp_path):
    result = http_capture_inventory(
        json.dumps({"log": {"entries": []}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
    )
    assert result["items"] == []
    from modules.tools import recon_inventory_manifest as recon

    monkeypatch.setattr("modules.tools.artifact._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(recon, "resolve_inventory_target", lambda *_: ("https://target.test", "target-1"))
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "empty.har").write_text(json.dumps({"log": {"entries": []}}), encoding="utf-8")
    with pytest.raises(
        ValueError, match=r"http_capture source produced no in-scope inventory items: artifact:artifacts/empty\.har"
    ):
        recon._read_inventory_source("artifact:artifacts/empty.har", source_format="http_capture")
